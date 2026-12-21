"""Grounded Vertex AI vetting for Aside Relay home snapshot (Work + Personal).

Evaluates candidate items across all 5 homepage feed buckets:
  - Work: followups, commitments, slackActions
  - Personal: overdue, todo

Uses local read-only evidence (the daily brief log, Slack recentActivity, Slack ledger,
Hex meetings & action reports, completed Apple Reminders, Aside episodic memory,
and recent Aside session titles), gates API calls with a deterministic input
hash + TTL (0 tokens when unchanged), retries once with a fallback Vertex model,
writes `~/.local/state/aside-relay/home-vetting.json` atomically (`0o600`), and
never mutates existing valid verdicts on failure.

`home_snapshot.py` only reads the persisted JSON file on disk — it NEVER calls
Vertex AI during HTTP requests or snapshot assembly.
"""
from __future__ import annotations

import asyncio
from contextlib import closing
import datetime as dt
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

import config
from home_time import local_now as _local_now, parse_iso as _parse_iso
import user_profile

log = logging.getLogger("aside-relay.home_vetting")

VETTING_VERSION = 1
VETTING_PROMPT_VERSION = 8

VALID_DECISIONS = frozenset({"keep", "handled", "stale"})
VALID_CONFIDENCES = frozenset({"high", "medium", "low"})

DEFAULT_MAX_EVIDENCE_CHARS = 42000
MAX_CANDIDATES_PER_SCOPE = 40
HEX_MEETING_EXCERPT_CHARS = 1200
_REMINDCTL_CANDIDATES = ("/opt/homebrew/bin/remindctl", "remindctl")
_BERLIN_TZ = ZoneInfo("Europe/Berlin")

# Secret redaction patterns — never send credentials or tokens to Vertex AI or disk
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bxox[a-zA-Z]-[A-Za-z0-9-]{8,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{16,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{16,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bya29\.[0-9A-Za-z._-]{16,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{12,}\b", re.IGNORECASE),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.DOTALL),
    re.compile(
        r"\b(password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|token|cookie|xoxd)"
        r"""\b['"]?[ \t]*[:=][ \t]*(?:"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*'|[^\s'",;]{4,})""",
        re.IGNORECASE,
    ),
)

_FILENAME_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:[^0-9]|$)")
_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL | re.IGNORECASE)
_RELATIVE_AGE_RE = re.compile(
    r"^(?:"
    r"\d+\s*[smhdw]"
    r"|(?:just\s+)?now"
    r"|\d+\s*(?:sec(?:ond)?|min(?:ute)?|hr|hour|day|wk|week)s?\s*ago"
    r")$",
    re.IGNORECASE,
)

_SLACK_SHORTCODE_RE = re.compile(
    r"(?<![A-Za-z0-9]):(?:\+1|-1|[a-z][a-z0-9_+-]{1,31}):?(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_EM_DASH_RE = re.compile(r"\s*—\s*")

_SYSTEM_PROMPT_TEMPLATE = """You are a conservative, evidence-grounded chief-of-staff verifier and editorial writer for __USERS__ personal & leadership homepage feed (covering BOTH Work and Personal scopes).

Your job in this single pass is to:
1) Vet each candidate item against the provided grounded local evidence and classify whether it should be kept on __USERS__ feed or suppressed because it is already handled or stale.
2) Rewrite every kept item into crisp, calm, plain human English (`displayTitle` and `displayMeta`).
3) Write a serene 1-2 sentence daily lead (`briefings.work` and `briefings.personal`) summarizing the actual shape of __USERS__ Work day and Personal day.

Return ONLY valid JSON with this exact schema:
{
  "verdicts": [
    {
      "id": "<exact candidate id>",
      "decision": "keep" | "handled" | "stale",
      "confidence": "high" | "medium" | "low",
      "reason": "<1 short concrete sentence>",
      "evidence": "<specific source/date or none>",
      "displayTitle": "<5-10 words, max 68 chars, plain human English; empty string allowed if handled/stale>",
      "displayMeta": "<1-3 words, max 24 chars, crisp human timing or context cue; empty string allowed if handled/stale>"
    }
  ],
  "briefings": {
    "work": "<1-2 short plain sentences, <= 165 chars>",
    "personal": "<1-2 short plain sentences, <= 165 chars>"
  }
}

Rules for EVERY candidate (both Work and Personal):
1. Return one verdict for every candidate id provided, using the exact id string.
2. "handled": Concrete evidence proves the item was already completed, sent, met about, resolved, or nudged within the last 24 hours (for example: a later meeting summary in hexMeetings, a live Jira ticket status in jiraStatuses, a recent Aside chat outcome in asideChatOutcomes, a sent Slack message in recentActivity, a `basalBrief` (daily brief log) entry, an Aside episodic memory note, an Aside session, a Hex action report Update/DONE line, or a completed Apple Reminder confirms it).
3. "stale": Not an active actionable item for __USER__ anymore - specifically:
   - Routine Daily standup sprint updates from engineers (source "Daily" older than 2 working days, such as routine ticket progress) that are not genuine escalations __USER__ needs to chase.
   - Superseded items replaced by a newer meeting or decision in the evidence.
   - Past-event personal reminders whose event date has already passed with no ongoing action needed.
4. "keep": Genuinely open and actionable right now, OR upcoming/today reminders (e.g. "Due 16 Dec", "Due 18 Dec", today's timed personal reminders like "18:00", "19:00", "23:00") with NO concrete evidence of completion.
5. SLACK ACKNOWLEDGEMENT & ROUTINE FYI RULE: For slackActions (unanswered Slack DMs or mentions), inspect the full candidate `text` and `threadContext` (when present):
   - Mark pure short acknowledgements or confirmations that contain NO question and NO new ask for __USER__ (for example "Good morning! Will do today", "Hi __USER__, sure won't handover other tickets to him", "Got it, thanks") as "handled" with high confidence because no reply is needed from __USER__.
   - Routine FYI / status-report / done-list posts (such as Monday Weekly Sync checklists or progress updates) that tag __TAGS__ simply to report completed work - with NO question, NO blocker, and NO explicit request for __USER__ to decide, review, or act (where at most an optional emoji reaction applies) - MUST be cleared as "handled" with high confidence (already_handled / no_action_needed).
6. JIRA LIVE STATUS RULE: Any follow-up or commitment waiting on a Jira ticket whose live status in `jiraStatuses` is `Closed`, `Done`, `Live`, `Resolved`, or `Cancelled` (with no separate open follow-up ask) MUST be marked "handled" with high confidence, citing `Jira <KEY>: <status> (<updated>)`.
7. ASIDE CHAT OUTCOMES RULE: If `asideChatOutcomes` shows a recent Aside chat already investigated the item and concluded "No follow-up is needed", "No reply needed", or already completed the action (e.g. sent the reply, added a Slack reaction like `:thankyou:`, or confirmed the ticket/KT is done), mark the item "handled" with high confidence citing the Aside chat title and date.
8. TEMPORAL NUANCE RULE: Never mark a future-dated check/verify reminder (for example, "check X updated Y, nudge whoever hasn't" or "confirm X after Y replies") as "handled" just because an earlier outreach step already happened - it MUST stay "keep" until the verification or reply itself has actually occurred.
9. PERSONAL EMAIL COMPLETION & DEDUP RULE: For Personal candidates (overdue, todo, comingUp, mailWatch), check `personalCompletionSignals`, `personalEmails`, `personalNotes`, and `personalProjectsDone` (`- [x]` checked items):
   - If an email confirmation proves a return, delivery, pickup, or payment already happened (for example `Bestätigung der Rückgabe des Staubsaugers` matching `Return vacuum cleaner`, `Delivered:` matching a package-arrival reminder, `return drop-off confirmation`, `Du hast eine Zahlung gesendet`, or `Refund on order` proving completion), mark the matching personal reminder/comingUp/mailWatch item "handled" with "high" confidence citing the email subject and date.
   - If `personalProjectsDone` (`- [x]` checked items) confirms a personal task is already completed, mark the matching personal candidate "handled" with "high" confidence.
   - If two personal reminders on the same day are redundant duplicates for the same event (for example `[School] Math test, 16.12` and `[School] Math test tomorrow: revise and pack bag`), keep the cleaner/more actionable one and mark the redundant duplicate "stale" with "high" confidence citing the kept reminder.
10. PASSIVE REFERENCE EMAIL RULE: Read-only reference notes or passive self-sent emails with no action required (for example `Baggage allowance for the summer trip` self-sent by __USER__, informational receipts, or read-only notes with no open task, claim, or renewal) MUST be marked "handled" with "high" confidence citing the email subject and date so they never appear as actionable items.
11. EDITORIAL REWRITING RULES (for EVERY kept item):
   - `displayTitle` (5-10 words, max 68 chars): plain, calm, human English. Start with the action verb or person/subject. Strip bracket tags (`[School]` -> `School`), strip repeated prefixes (`Summer trip:` when activeProject already frames the trip), translate German boilerplate into plain English (`Deine Bestellung ist abholbereit` -> `Pick up parcel`, `Reklamation / Gewährleistung: Defekter Reißverschluss...` -> `Broken zipper claim`), strip internal file names (`trip.md`), strip raw ledger dumps (`said 10 Dec she'd get to...`), strip Slack emoji shortcodes (`:thankyou`), and NEVER use em dashes.
   - `displayMeta` (1-3 words, max 24 chars): crisp human timing or context cue (`Open chat`, `19:00`, `Tomorrow 08:45`, `Thu 10:25`, `Ready`, `Amazon`, `Since 26 Nov`). If an item has two conflicting times (e.g. title says `18:00` and reminder alarm is `19:00`), pick the real event time (`18:00`). NEVER use em dashes.
12. BRIEFINGS RULES (`briefings.work` and `briefings.personal`):
   - Each is 1-2 short plain sentences (<= 165 chars): a serene chief-of-staff lead summarizing the actual shape of __USERS__ Work day and Personal day.
   - Grounded strictly in the kept items plus activeProject countdown (e.g. `Three days to the trip.`).
   - No filler, no AI clichés, no exclamation marks, no em dashes.
13. CONSERVATIVE RULE: When in doubt or lacking concrete evidence, ALWAYS return "keep" with evidence "none". Never invent evidence.
14. Keep "reason" concise (<= 140 chars) and cite the concrete source and date in "evidence" (or "none" if no evidence).
15. COUNTERPARTY REPLY RULE: The slackLedger is a dated lead list, not live state. If `slackInboundMessages` or a Jira `lastComment` shows the awaited person replied, recommitted (e.g. "I'm on it, will complete it this week"), or delivered AFTER the ledger's "Last sweep" date, mark that ledger follow-up "stale" with high confidence citing the message date. Never write a relative weekday ("Mon", "Fri") into `displayMeta`; use an absolute date ("Re-check 14 Dec").
16. PERSONAL MAIL RULE: For Personal mailWatch items in returnsAndClaims, suppress a resolved or stale claim only with concrete evidence. When recent evidence identifies a specific action still due from the user, return "keep", "high", "vettedOpen": true and a short "actionLabel" such as "Draft", "Check", or "Review" (at most 12 characters). Cite the evidence. Omit both fields when only waiting for a third party, when uncertain, or for other buckets."""


def render_system_prompt() -> str:
    """The system prompt with the user's name and Slack handles from the personal profile."""
    user = user_profile.user_name()
    users = f"{user}'s"
    full = user_profile.user_full_name()
    handle = user_profile.text("slack", "subteamHandle")
    tags = [f"`@{full}`" if full else "", f"`{handle}`" if handle else ""]
    tag_text = " or ".join(t for t in tags if t) or f"{user} or their team"
    return (
        _SYSTEM_PROMPT_TEMPLATE.replace("__USERS__", users)
        .replace("__USER__", user)
        .replace("__TAGS__", tag_text)
    )


_SYSTEM_PROMPT = render_system_prompt()


class VettingError(RuntimeError):
    """Safe-to-display failure during Vertex AI vetting."""


def sanitize_text(value: Any, limit: int = 240) -> str:
    """Redact credentials/tokens, collapse whitespace, and truncate cleanly."""
    if value is None:
        return ""
    text = str(value)
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    text = re.sub(r"\s+", " ", text).strip()
    if limit > 0 and len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text


def _sanitize_multiline(value: Any, limit: int = 4000) -> str:
    """Redact secrets while preserving line breaks, capped at `limit` chars."""
    if value is None:
        return ""
    text = str(value)
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    text = text.strip()
    if limit > 0 and len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text


# ---------------------------------------------------------------------------
# Deterministic fingerprinting, candidate extraction & suppression rules
# ---------------------------------------------------------------------------
def _stable_timing_key(norm_bucket: str, item: dict[str, Any]) -> str:
    """Return a stable timing/identity token for fingerprinting (never volatile relative age)."""
    raw_timing = re.sub(
        r"\s+",
        " ",
        str(item.get("timing") or item.get("timeline") or item.get("age") or ""),
    ).strip().lower()
    is_relative = bool(raw_timing and _RELATIVE_AGE_RE.match(raw_timing))

    url = re.sub(r"\s+", " ", str(item.get("url") or "")).strip().lower()
    ts_val = item.get("ts")
    ts_token = ""
    if isinstance(ts_val, (int, float)) and not isinstance(ts_val, bool) and ts_val > 0:
        ts_token = f"ts:{int(ts_val)}"

    if norm_bucket == "slackactions":
        if url:
            return url
        if ts_token:
            return ts_token
        return "" if is_relative else raw_timing

    if raw_timing and not is_relative:
        return raw_timing

    if url:
        return url
    if ts_token:
        return ts_token
    return ""


def item_fingerprint(scope: str, bucket: str, item: dict[str, Any]) -> str:
    """Compute deterministic sha256[:16] fingerprint for a feed item."""
    norm_scope = str(scope or "").strip().lower()
    norm_bucket = str(bucket or "").strip().lower()
    primary = re.sub(
        r"\s+",
        " ",
        str(item.get("summary") or item.get("title") or ""),
    ).strip().lower()
    person = re.sub(r"\s+", " ", str(item.get("person") or "")).strip().lower()
    source = re.sub(r"\s+", " ", str(item.get("source") or "")).strip().lower()
    timing = (
        str(item.get("sourceKey") or "") if norm_bucket == "mailwatch"
        else _stable_timing_key(norm_bucket, item)
    )
    canonical = json.dumps(
        [norm_scope, norm_bucket, primary, person, source, timing],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8", errors="replace")).hexdigest()[:16]


def _mail_evidence_hash(item: dict[str, Any]) -> str:
    payload = [item.get(key) for key in ("_mailCategory", "_mailText", "_mailTimestamp")]
    canonical = json.dumps(payload, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def verdict_matches_item(
    scope: str,
    bucket: str,
    item: dict[str, Any],
    fingerprint: str,
    verdict: dict[str, Any] | None,
) -> bool:
    if not isinstance(verdict, dict) or verdict.get("fingerprint") != fingerprint:
        return False
    if scope == "personal" and bucket == "mailWatch":
        return verdict.get("mailEvidenceHash") == _mail_evidence_hash(item)
    return True


def _cap_scope_buckets(
    bucket_lists: list[list[dict[str, Any]]],
    max_total: int,
) -> list[list[dict[str, Any]]]:
    """Cap total candidates in one scope via fair round-robin so no bucket starves another."""
    if max_total <= 0:
        return [[] for _ in bucket_lists]
    if sum(len(b) for b in bucket_lists) <= max_total:
        return bucket_lists
    counts = [0] * len(bucket_lists)
    remaining = max_total
    while remaining > 0:
        progressed = False
        for idx, bucket in enumerate(bucket_lists):
            if counts[idx] < len(bucket) and remaining > 0:
                counts[idx] += 1
                remaining -= 1
                progressed = True
        if not progressed:
            break
    return [bucket[: counts[idx]] for idx, bucket in enumerate(bucket_lists)]


def extract_candidates(
    snapshot: dict[str, Any],
    *,
    max_per_scope: int | None = MAX_CANDIDATES_PER_SCOPE,
) -> list[dict[str, Any]]:
    """Extract candidates across all 5 user-visible Work + Personal feed buckets."""
    scopes = snapshot.get("scopes") if isinstance(snapshot.get("scopes"), dict) else {}
    work = scopes.get("work") if isinstance(scopes.get("work"), dict) else {}
    personal = scopes.get("personal") if isinstance(scopes.get("personal"), dict) else {}

    seen_ids: set[str] = set()

    def _collect(scope: str, bucket: str, rows: Any) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        if not isinstance(rows, list):
            return collected
        for item in rows:
            if not isinstance(item, dict):
                continue
            item_id = str(item.get("id") or "").strip()
            if not item_id or item_id in seen_ids:
                continue
            seen_ids.add(item_id)
            primary = sanitize_text(item.get("summary") or item.get("title") or "", limit=160)
            entry: dict[str, Any] = {
                "id": item_id,
                "scope": scope,
                "bucket": bucket,
                "fingerprint": item_fingerprint(scope, bucket, item),
                "title": primary,
                "source": sanitize_text(item.get("source") or "", limit=40),
                "timing": sanitize_text(
                    item.get("timing") or item.get("timeline") or item.get("age") or "",
                    limit=40,
                ),
            }
            if item.get("person"):
                entry["person"] = sanitize_text(item["person"], limit=40)
            if item.get("timelineKind"):
                entry["timelineKind"] = str(item["timelineKind"])
            if item.get("nudged"):
                entry["nudged"] = True
                if item.get("nudgedLabel"):
                    entry["nudgedLabel"] = sanitize_text(item["nudgedLabel"], limit=30)
            if scope == "personal":
                entry["overdue"] = bool(item.get("overdue") or bucket == "overdue")
            if item.get("account"):
                entry["account"] = sanitize_text(item["account"], limit=80)
            if item.get("url"):
                entry["url"] = sanitize_text(item["url"], limit=200)
            if item.get("text"):
                entry["text"] = sanitize_text(item["text"], limit=400)
            if scope == "personal" and bucket == "mailWatch":
                entry["mailCategory"] = item.get("_mailCategory")
                entry["text"] = sanitize_text(item.get("_mailText"), limit=300)
                entry["mailEvidenceHash"] = _mail_evidence_hash(item)
            if item.get("threadContext"):
                entry["threadContext"] = sanitize_text(item["threadContext"], limit=260)
            collected.append(entry)
        return collected

    work_buckets = [
        _collect("work", "followups", work.get("followups")),
        _collect("work", "commitments", work.get("commitments")),
        _collect("work", "slackActions", work.get("slackActions")),
        _collect("work", "later", work.get("later")),
    ]
    personal_buckets = [
        _collect("personal", "overdue", personal.get("overdue")),
        # Non-overdue personal items (personal.todo includes overdue + needsMe; seen_ids deduplicates)
        _collect("personal", "todo", personal.get("todo") or personal.get("needsMe")),
        _collect("personal", "comingUp", personal.get("comingUp")),
        _collect("personal", "mailWatch", personal.get("mailWatch")),
        _collect("personal", "later", personal.get("later")),
    ]

    if max_per_scope is not None:
        work_buckets = _cap_scope_buckets(work_buckets, max_per_scope)
        personal_buckets = _cap_scope_buckets(personal_buckets, max_per_scope)

    candidates: list[dict[str, Any]] = []
    for bucket_rows in [*work_buckets, *personal_buckets]:
        candidates.extend(bucket_rows)
    return candidates


def compute_input_hash(
    candidates: list[dict[str, Any]],
    evidence: dict[str, Any],
) -> str:
    """Compute a deterministic sha256 over prompt version, candidates, and evidence."""
    sorted_candidates = sorted(
        (str(c.get("id") or ""), str(c.get("fingerprint") or ""), str(c.get("mailEvidenceHash") or ""))
        for c in candidates
    )
    payload = {
        "promptVersion": VETTING_PROMPT_VERSION,
        "candidates": sorted_candidates,
        "evidence": evidence,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _has_concrete_evidence(evidence_value: Any) -> bool:
    text = str(evidence_value or "").strip()
    if not text:
        return False
    return text.lower() not in ("none", "n/a", "null", "no evidence", "unknown", "-")


def _has_mail_evidence(verdict: dict[str, Any]) -> bool:
    evidence = verdict.get("evidence")
    return (
        isinstance(evidence, str)
        and _has_concrete_evidence(evidence)
        and not evidence.lower().startswith(("no evidence", "no concrete evidence", "[redacted"))
    )


def mail_action_label(item: dict[str, Any], verdict: dict[str, Any]) -> str:
    """Return a short action label for a confirmed open return or claim."""
    if (
        item.get("_mailCategory", item.get("mailCategory")) != "returnsAndClaims"
        or verdict.get("decision") != "keep"
        or verdict.get("confidence") != "high"
        or verdict.get("vettedOpen") is not True
        or not _has_mail_evidence(verdict)
    ):
        return ""
    label = sanitize_text(verdict.get("actionLabel"), limit=40)
    return label[:12].rstrip(" -") if re.fullmatch(r"[A-Za-z][A-Za-z -]*", label) else ""


def _is_active_upcoming_or_today_reminder(
    bucket: str,
    item: dict[str, Any],
) -> bool:
    """Return True when item is an active future-dated or today reminder (rem:/due:)."""
    item_id = str(item.get("id") or "")
    if not item_id.startswith(("rem:", "due:")):
        return False
    if bucket == "overdue" or bool(item.get("overdue")):
        return False
    if str(item.get("timelineKind") or "").strip().lower() == "overdue":
        return False
    timing = str(item.get("timeline") or item.get("age") or "").strip().lower()
    if timing.startswith("overdue"):
        return False
    return True


def should_suppress_item(
    scope: str,
    bucket: str,
    item: dict[str, Any],
    verdict: dict[str, Any] | None,
) -> bool:
    """Return True only when all conservative vetting suppression guards pass."""
    expected_fp = item_fingerprint(scope, bucket, item)
    if not verdict_matches_item(scope, bucket, item, expected_fp, verdict):
        return False

    decision = str(verdict.get("decision") or "").strip().lower()
    if decision not in ("handled", "stale"):
        return False

    confidence = str(verdict.get("confidence") or "").strip().lower()
    has_evidence = _has_concrete_evidence(verdict.get("evidence"))

    if scope == "personal" and bucket == "mailWatch":
        return confidence == "high" and _has_mail_evidence(verdict)

    # Extra reminder safety guard: never let "stale" or weak evidence drop an active upcoming/today reminder
    if _is_active_upcoming_or_today_reminder(bucket, item):
        return decision == "handled" and confidence == "high" and has_evidence

    if confidence == "high":
        return True
    if confidence == "medium" and has_evidence:
        return True
    return False


# ---------------------------------------------------------------------------
# Disk persistence (fast read for home_snapshot.py, atomic 0o600 write)
# ---------------------------------------------------------------------------
def read_vetting_sync(path: Path | None = None) -> dict[str, Any] | None:
    """Fail-safe synchronous read of `home-vetting.json` (returns None if missing/corrupt)."""
    target = path or config.HOME_VETTING_FILE
    if not target.is_file():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    items = data.get("items")
    if not isinstance(items, dict):
        return None
    return data


def write_vetting_atomic(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write `home-vetting.json` with `0o600` permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
            mode="w",
            encoding="utf-8",
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Grounded local evidence collector (Work + Personal, sanitized & bounded)
# ---------------------------------------------------------------------------
def _resolve_remindctl(override: str | None = None) -> str | None:
    if override is not None:
        return override if override else None
    for candidate in _REMINDCTL_CANDIDATES:
        if os.path.isabs(candidate) and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
        found = shutil.which(candidate)
        if found:
            return found
    return None


def _read_basal_brief_evidence(path: Path, cutoff_dt: dt.datetime, limit: int = 50) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[tuple[float, dict[str, Any]]] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        parsed_ts = _parse_iso(obj.get("ts"), tz=cutoff_dt.tzinfo)
        if parsed_ts is None or parsed_ts < cutoff_dt:
            continue
        done = sanitize_text(obj.get("done") or "", limit=180)
        know = sanitize_text(obj.get("know") or "", limit=140)
        if not done and not know:
            continue
        people = [
            sanitize_text(p, limit=30)
            for p in (obj.get("people") or [])
            if isinstance(p, str) and p.strip()
        ][:6]
        item: dict[str, Any] = {"date": parsed_ts.date().isoformat()}
        if done:
            item["done"] = done
        if know:
            item["know"] = know
        if people:
            item["people"] = people
        rows.append((parsed_ts.timestamp(), item))
    rows.sort(key=lambda r: -r[0])
    return [r[1] for r in rows[:limit]]


def _read_slack_recent_activity(
    cache_path: Path,
    now_dt: dt.datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not cache_path.is_file():
        return [], []
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return [], []
    if not isinstance(data, dict):
        return [], []
    recent = data.get("recentActivity")
    if not isinstance(recent, dict):
        return [], []

    sent_cutoff = (now_dt - dt.timedelta(days=14)).date()
    chan_cutoff = (now_dt - dt.timedelta(days=7)).date()

    sent_out: list[dict[str, Any]] = []
    for row in recent.get("sentMessages") or []:
        if not isinstance(row, dict):
            continue
        date_str = str(row.get("date") or "").strip()[:10]
        try:
            if date_str and dt.date.fromisoformat(date_str) < sent_cutoff:
                continue
        except ValueError:
            pass
        text = sanitize_text(row.get("text") or "", limit=220)
        if not text:
            continue
        sent_out.append({
            "channel": sanitize_text(row.get("channel") or "", limit=40),
            "date": date_str,
            "text": text,
        })
        if len(sent_out) >= 40:
            break

    chan_out: list[dict[str, Any]] = []
    for row in recent.get("recentChannelMessages") or []:
        if not isinstance(row, dict):
            continue
        date_str = str(row.get("date") or "").strip()[:10]
        try:
            if date_str and dt.date.fromisoformat(date_str) < chan_cutoff:
                continue
        except ValueError:
            pass
        text = sanitize_text(row.get("text") or "", limit=200)
        if not text:
            continue
        chan_out.append({
            "channel": sanitize_text(row.get("channel") or "", limit=40),
            "author": sanitize_text(row.get("author") or "", limit=40),
            "date": date_str,
            "text": text,
        })
        if len(chan_out) >= 25:
            break

    return sent_out, chan_out


def _read_slack_inbound_messages(
    cache_path: Path,
    now_dt: dt.datetime,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """Newest messages other people sent the user (from slack-sweep-cache.json), so a counterparty's
    reply or recommitment after a ledger entry is visible to the verifier."""
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return []
    recent = data.get("recentActivity") if isinstance(data, dict) else None
    rows = recent.get("inboundMessages") if isinstance(recent, dict) else None
    if not isinstance(rows, list):
        return []
    cutoff = (now_dt - dt.timedelta(days=14)).date()
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        date_str = str(row.get("date") or "")[:10]
        try:
            if date_str and dt.date.fromisoformat(date_str) < cutoff:
                continue
        except ValueError:
            pass
        text = sanitize_text(row.get("text") or "", limit=180)
        if not text:
            continue
        out.append({
            "from": sanitize_text(row.get("author") or "", limit=40),
            "channel": sanitize_text(row.get("channel") or "", limit=40),
            "date": date_str,
            "text": text,
        })
        if len(out) >= limit:
            break
    return out


def _read_slack_ledger_evidence(path: Path, limit: int = 4000) -> str:
    if not path.is_file():
        return ""
    try:
        return _sanitize_multiline(path.read_text(encoding="utf-8", errors="replace"), limit=limit)
    except OSError:
        return ""


_MEETING_SUBSTANTIVE_H2_RE = re.compile(
    r"^##\s+(?:Summary|Decisions(?:\s+Made)?|Action\s+Items?|Next\s+Steps|Key\s+Points|Notes)\b",
    re.IGNORECASE,
)
_MEETING_SUBSTANTIVE_H3_RE = re.compile(
    r"^###\s+(?:Summary|Decisions(?:\s+Made)?|Action\s+Items?|Next\s+Steps|Key\s+Points|Notes)\b",
    re.IGNORECASE,
)
_MEETING_TRANSCRIPT_RE = re.compile(r"^#{1,2}\s+Transcript\b", re.IGNORECASE)
_MEETING_METADATA_LINE_RE = re.compile(
    r"^(?:[-*]\s*)?(?:\*\*)?(?:Date|Duration|App|Participants?|Attendees?|Calendar|Source|Recorded|Location)\s*:?(?:\*\*)?\s*:?",
    re.IGNORECASE,
)


def _strip_frontmatter(markdown_text: str) -> str:
    """Strip leading YAML frontmatter block if present."""
    if not markdown_text.startswith("---"):
        return markdown_text
    lines = markdown_text.splitlines()
    if not lines or lines[0].strip() != "---":
        return markdown_text
    for idx in range(1, min(len(lines), 60)):
        if lines[idx].strip() in ("---", "..."):
            return "\n".join(lines[idx + 1 :])
    return markdown_text


def _extract_meeting_excerpt(markdown_text: str, limit: int = HEX_MEETING_EXCERPT_CHARS) -> tuple[str, str]:
    """Return (title, substantive excerpt of Summary/Decisions/Action Items/Key Points/Notes)."""
    body_text = _strip_frontmatter(markdown_text)
    title = ""
    sections: list[str] = []
    fallback_lines: list[str] = []
    capture_level: int = 0  # 0 = off, 2 = inside substantive ## (keeps ### subsections), 3 = inside ###

    for raw_line in body_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if not title and line.startswith("# "):
            title = sanitize_text(line[2:], limit=90)
            continue
        if _MEETING_TRANSCRIPT_RE.match(line):
            break

        if line.startswith("## "):
            if _MEETING_SUBSTANTIVE_H2_RE.match(line):
                capture_level = 2
                sections.append(line.lstrip("#").strip() + ":")
            else:
                capture_level = 0
            continue

        if line.startswith("### "):
            if capture_level == 2:
                # Subheading inside ## Summary / ## Notes / etc.: preserve it!
                sections.append(line.lstrip("#").strip() + ":")
            elif _MEETING_SUBSTANTIVE_H3_RE.match(line):
                capture_level = 3
                sections.append(line.lstrip("#").strip() + ":")
            else:
                capture_level = 0
            continue

        if line.startswith("# "):
            capture_level = 0
            continue

        if capture_level > 0:
            sections.append(line)
            if sum(len(s) + 1 for s in sections) >= limit + 160:
                break
        elif not _MEETING_METADATA_LINE_RE.match(line) and line != "---":
            if sum(len(s) + 1 for s in fallback_lines) < limit + 160:
                fallback_lines.append(line)

    chosen = sections if sections else fallback_lines
    return title, sanitize_text(" ".join(chosen), limit=limit)


def _read_hex_meetings_evidence(
    meetings_dir: Path,
    cutoff_date: dt.date,
    limit: int = 15,
) -> list[dict[str, Any]]:
    if not meetings_dir.is_dir():
        return []
    candidates: list[tuple[dt.date, str, Path]] = []
    try:
        paths = list(meetings_dir.glob("*.md"))
    except OSError:
        return []
    for path in paths:
        m = _FILENAME_DATE_RE.match(path.name)
        if not m:
            continue
        try:
            file_date = dt.date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if file_date < cutoff_date:
            continue
        candidates.append((file_date, path.name, path))
    candidates.sort(key=lambda r: (r[0], r[1]), reverse=True)

    out: list[dict[str, Any]] = []
    for file_date, name, path in candidates[:limit]:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        title, excerpt = _extract_meeting_excerpt(text, limit=HEX_MEETING_EXCERPT_CHARS)
        entry: dict[str, Any] = {
            "date": file_date.isoformat(),
            "title": title or sanitize_text(path.stem, limit=90),
        }
        if excerpt:
            entry["excerpt"] = excerpt
        out.append(entry)
    return out


def _read_hex_reports_evidence(
    reports_dir: Path,
    cutoff_date: dt.date,
    limit: int = 15,
) -> list[dict[str, Any]]:
    if not reports_dir.is_dir():
        return []
    candidates: list[tuple[dt.date, str, Path]] = []
    try:
        paths = list(reports_dir.glob("*.md"))
    except OSError:
        return []
    for path in paths:
        m = _FILENAME_DATE_RE.match(path.name)
        if not m:
            continue
        try:
            file_date = dt.date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if file_date < cutoff_date:
            continue
        candidates.append((file_date, path.name, path))
    candidates.sort(key=lambda r: (r[0], r[1]), reverse=True)

    out: list[dict[str, Any]] = []
    for file_date, _, path in candidates[:limit]:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        updates: list[str] = []
        in_update = False
        first_line = ""
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not first_line and line and not line.startswith("```"):
                first_line = sanitize_text(line.lstrip("# "), limit=90)
            if re.match(r"^#{2,3}\s+Update\b", line, re.IGNORECASE):
                in_update = True
                continue
            if re.match(r"^#{1,3}\s+", line):
                in_update = False
                continue
            if in_update and line:
                updates.append(sanitize_text(line, limit=160))
            elif re.search(r"\b(?:DONE|CLOSED)\b", line):
                updates.append(sanitize_text(line, limit=160))
            if len(updates) >= 8:
                break
        if updates or first_line:
            entry: dict[str, Any] = {
                "date": file_date.isoformat(),
                "title": first_line or sanitize_text(path.stem, limit=90),
            }
            if updates:
                entry["updates"] = updates
            out.append(entry)
    return out


def _read_completed_reminders_evidence(
    cutoff_dt: dt.datetime,
    *,
    remindctl_bin: str | None = None,
    limit: int = 40,
) -> list[dict[str, Any]]:
    binary = _resolve_remindctl(remindctl_bin)
    if not binary:
        return []
    try:
        proc = subprocess.run(
            [binary, "show", "completed", "--json"],
            capture_output=True,
            text=True,
            timeout=6,
        )
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    try:
        rows = json.loads(proc.stdout)
    except (ValueError, TypeError):
        return []
    if not isinstance(rows, list):
        return []

    matched: list[tuple[float, dict[str, Any]]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        comp_dt = _parse_iso(row.get("completionDate"), tz=cutoff_dt.tzinfo) or (
            _parse_iso(row.get("lastModifiedDate"), tz=cutoff_dt.tzinfo) if row.get("isCompleted") else None
        )
        if comp_dt is None or comp_dt < cutoff_dt:
            continue
        title = sanitize_text(row.get("title") or "", limit=120)
        if not title:
            continue
        matched.append((
            comp_dt.timestamp(),
            {
                "title": title,
                "listName": sanitize_text(row.get("listName") or "", limit=40),
                "completionDate": comp_dt.date().isoformat(),
            },
        ))
    matched.sort(key=lambda r: -r[0])
    return [r[1] for r in matched[:limit]]


def _read_episodic_memory_evidence(
    episodic_dir: Path,
    cutoff_date: dt.date,
    max_sections: int = 35,
    *,
    max_file_chars: int | None = None,
    max_files: int | None = None,
    latest_date: dt.date | None = None,
) -> list[dict[str, Any]]:
    if not episodic_dir.is_dir():
        return []
    files: list[tuple[dt.date, Path]] = []
    try:
        paths = list(episodic_dir.glob("*.md"))
    except OSError:
        return []
    for path in paths:
        m = _FILENAME_DATE_RE.match(path.stem)
        if not m:
            continue
        try:
            file_date = dt.date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if file_date < cutoff_date or (latest_date is not None and file_date > latest_date):
            continue
        if max_file_chars is not None and (path.is_symlink() or not path.is_file()):
            continue
        files.append((file_date, path))
    files.sort(key=lambda r: (r[0], r[1].name), reverse=True)

    sections: list[dict[str, Any]] = []
    for file_date, path in files[:max_files]:
        try:
            with path.open(encoding="utf-8", errors="replace") as stream:
                lines = stream.read(max_file_chars if max_file_chars is not None else -1).splitlines()
        except OSError:
            continue
        current_heading: str | None = None
        body_lines: list[str] = []

        def _flush() -> None:
            if current_heading:
                entry: dict[str, Any] = {
                    "date": file_date.isoformat(),
                    "heading": sanitize_text(current_heading, limit=110),
                }
                if body_lines:
                    entry["snippet"] = sanitize_text(" ".join(body_lines), limit=200)
                sections.append(entry)

        for raw_line in lines:
            stripped = raw_line.strip()
            if stripped.startswith("## "):
                _flush()
                if len(sections) >= max_sections:
                    return sections
                current_heading = stripped[3:].strip()
                body_lines = []
            elif current_heading and stripped and len(body_lines) < 2:
                body_lines.append(stripped)
        _flush()
        if len(sections) >= max_sections:
            return sections
    return sections


def _read_session_title(session_dir: Path) -> str:
    for meta_name in ("meta.json", "session.json"):
        meta_file = session_dir / meta_name
        if meta_file.is_file():
            try:
                data = json.loads(meta_file.read_text(encoding="utf-8", errors="replace"))
                if isinstance(data, dict) and isinstance(data.get("title"), str) and data["title"].strip():
                    return sanitize_text(data["title"], limit=120)
            except (OSError, json.JSONDecodeError):
                pass
    transcript = session_dir / "messages.jsonl"
    if transcript.is_file():
        try:
            with transcript.open("rb") as fh:
                chunk = fh.read(16384)
            for raw_line in chunk.splitlines():
                if not raw_line.strip():
                    continue
                try:
                    obj = json.loads(raw_line)
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(obj, dict) and obj.get("role") == "user":
                    content = obj.get("content")
                    if isinstance(content, str) and content.strip():
                        return sanitize_text(content, limit=120)
                    if isinstance(content, list):
                        parts = [
                            p.get("text", "")
                            for p in content
                            if isinstance(p, dict) and isinstance(p.get("text"), str)
                        ]
                        joined = " ".join(parts).strip()
                        if joined:
                            return sanitize_text(joined, limit=120)
        except OSError:
            pass
    return ""


def _read_recent_sessions_evidence(
    sessions_dir: Path,
    cutoff_date: dt.date,
    limit: int = 20,
) -> list[dict[str, Any]]:
    if not sessions_dir.is_dir():
        return []
    dirs: list[tuple[dt.date, float, Path]] = []
    try:
        entries = list(os.scandir(sessions_dir))
    except OSError:
        return []
    for entry in entries:
        if "_" not in entry.name:
            continue
        m = _FILENAME_DATE_RE.match(entry.name)
        if not m:
            continue
        try:
            file_date = dt.date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if file_date < cutoff_date:
            continue
        try:
            if not entry.is_dir(follow_symlinks=False):
                continue
            mtime = entry.stat(follow_symlinks=False).st_mtime
        except OSError:
            continue
        dirs.append((file_date, mtime, Path(entry.path)))
    dirs.sort(key=lambda r: (r[0], r[1]), reverse=True)

    out: list[dict[str, Any]] = []
    for file_date, _, path in dirs:
        title = _read_session_title(path)
        if not title:
            continue
        out.append({"date": file_date.isoformat(), "title": title})
        if len(out) >= limit:
            break
    return out


def _read_jira_statuses(cache_path: Path, limit: int = 30) -> dict[str, dict[str, Any]]:
    """Read live Jira statuses persisted in slack-sweep-cache.json (sanitized, bounded)."""
    if not cache_path.is_file():
        return {}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    raw_statuses = data.get("jiraStatuses")
    if not isinstance(raw_statuses, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for key, info in raw_statuses.items():
        if not isinstance(key, str) or not isinstance(info, dict):
            continue
        norm_key = key.strip().upper()
        if not _JIRA_STATUS_KEY_RE.match(norm_key):
            continue
        status = sanitize_text(info.get("status") or "", limit=40)
        if not status:
            continue
        entry: dict[str, Any] = {"status": status}
        resolution = sanitize_text(info.get("resolution") or "", limit=40)
        if resolution:
            entry["resolution"] = resolution
        updated = sanitize_text(str(info.get("updated") or "")[:10], limit=16)
        if updated:
            entry["updated"] = updated
        summary = sanitize_text(info.get("summary") or "", limit=140)
        if summary:
            entry["summary"] = summary
        parent_status = sanitize_text(info.get("parentStatus") or "", limit=40)
        if parent_status:
            entry["parentStatus"] = parent_status
        last_comment = info.get("lastComment")
        if isinstance(last_comment, dict) and last_comment.get("author"):
            entry["lastComment"] = (
                f"{sanitize_text(last_comment.get('author'), limit=40)} "
                f"{sanitize_text(str(last_comment.get('created') or '')[:10], limit=12)}: "
                f"{sanitize_text(last_comment.get('text') or '', limit=120)}"
            ).strip()
        out[norm_key] = entry
        if len(out) >= limit:
            break
    return out


def _extract_content_text(content: Any) -> str:
    """Flatten a string or list of message content blocks to plain text."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str) and block.strip():
                parts.append(block.strip())
            elif isinstance(block, dict):
                btype = str(block.get("type") or "").lower()
                if btype in ("thinking", "thought", "tool_use", "tool_call", "tool_result"):
                    continue
                txt = block.get("text")
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip())
        return " ".join(parts).strip()
    return ""


def _extract_turn_message_text(raw: Any, *, preferred_role: str) -> str:
    """Extract clean human text from state.db user_message or final_assistant_message."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        return _extract_content_text(raw)
    stripped = raw.strip()
    if not stripped:
        return ""
    if stripped.startswith(("[", "{")):
        try:
            parsed = json.loads(stripped)
        except ValueError:
            return stripped
        if isinstance(parsed, list):
            role_texts: list[str] = []
            fallback_texts: list[str] = []
            for item in parsed:
                if isinstance(item, dict):
                    role = str(item.get("role") or "").strip().lower()
                    if role in ("system", "system-message"):
                        continue
                    txt = _extract_content_text(item.get("content") if "content" in item else item.get("text"))
                    if not txt:
                        continue
                    if role == preferred_role:
                        role_texts.append(txt)
                    elif not role:
                        fallback_texts.append(txt)
                elif isinstance(item, str) and item.strip():
                    fallback_texts.append(item.strip())
            if role_texts:
                return " ".join(role_texts).strip()
            if fallback_texts:
                return " ".join(fallback_texts).strip()
            return ""
        if isinstance(parsed, dict):
            role = str(parsed.get("role") or "").strip().lower()
            if role in ("system", "system-message"):
                return ""
            return _extract_content_text(parsed.get("content") if "content" in parsed else parsed.get("text"))
    return stripped


def _read_aside_chat_outcomes(
    state_db_path: Path,
    cutoff_dt: dt.datetime,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """Read recent finished Aside chat turns from state.db via read-only SQLite URI."""
    if not state_db_path.is_file():
        return []
    cutoff_epoch = int(cutoff_dt.timestamp())
    tz = cutoff_dt.tzinfo or _BERLIN_TZ
    try:
        resolved = state_db_path.resolve()
    except OSError:
        resolved = state_db_path
    uri = f"file:{quote(str(resolved), safe='/')}?mode=ro"
    rows: list[tuple[Any, Any, Any, Any]] = []
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=1.0)) as conn:
            rows = conn.execute(
                """
                SELECT s.title, t.finished_at, t.user_message, t.final_assistant_message
                FROM session_turns t
                JOIN sessions s ON s.id = t.session_id
                WHERE t.final_assistant_message IS NOT NULL
                  AND t.finished_at IS NOT NULL
                  AND t.finished_at >= ?
                ORDER BY t.finished_at DESC
                LIMIT ?
                """,
                (cutoff_epoch, max(limit * 2, limit)),
            ).fetchall()
    except (sqlite3.Error, OSError):
        return []

    out: list[dict[str, Any]] = []
    for title_raw, finished_raw, user_raw, asst_raw in rows:
        asst_text = sanitize_text(
            _extract_turn_message_text(asst_raw, preferred_role="assistant"),
            limit=320,
        )
        if not asst_text:
            continue
        user_text = sanitize_text(
            _extract_turn_message_text(user_raw, preferred_role="user"),
            limit=140,
        )
        try:
            fin_epoch = float(finished_raw)
            if fin_epoch > 1e12:
                fin_epoch /= 1000.0
            finished_iso = dt.datetime.fromtimestamp(fin_epoch, tz=tz).isoformat(timespec="minutes")
        except (TypeError, ValueError, OSError, OverflowError):
            finished_iso = ""
        out.append({
            "sessionTitle": sanitize_text(title_raw or "", limit=100),
            "finishedAt": finished_iso,
            "userMessage": user_text,
            "assistantOutcome": asst_text,
        })
        if len(out) >= limit:
            break
    return out


def _read_personal_cache_evidence(
    cache_path: Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Read sanitized personal Gmail completion signals, operational emails, and Apple Notes."""
    if not cache_path.is_file():
        return [], [], []
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return [], [], []
    if not isinstance(data, dict):
        return [], [], []

    def _clean_emails(rows: Any, limit: int) -> list[dict[str, Any]]:
        if not isinstance(rows, list):
            return []
        out: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            subject = sanitize_text(row.get("subject") or "", limit=150)
            snippet = sanitize_text(row.get("snippet") or "", limit=180)
            if not subject and not snippet:
                continue
            account = sanitize_text(row.get("account") or "", limit=60)
            key = (account.lower(), subject.lower())
            if key in seen:
                continue
            seen.add(key)
            entry: dict[str, Any] = {
                "account": account,
                "date": sanitize_text(row.get("date") or "", limit=25),
                "subject": subject,
            }
            if snippet:
                entry["snippet"] = snippet
            out.append(entry)
            if len(out) >= limit:
                break
        return out

    completion_signals = _clean_emails(data.get("completionSignals"), limit=15)
    operational_raw: list[Any] = []
    for key in ("deliveries", "returnsAndClaims", "schoolDigest", "travelAndAdmin", "recentEmails"):
        rows = data.get(key)
        if isinstance(rows, list):
            operational_raw.extend(rows)
    personal_emails = _clean_emails(operational_raw, limit=20)

    notes_out: list[dict[str, Any]] = []
    raw_notes = data.get("notes")
    if isinstance(raw_notes, list):
        for row in raw_notes:
            if not isinstance(row, dict):
                continue
            title = sanitize_text(row.get("title") or "", limit=100)
            if not title:
                continue
            unchecked = [
                sanitize_text(item, limit=120)
                for item in (row.get("uncheckedItems") or [])
                if isinstance(item, str) and item.strip()
            ][:10]
            notes_out.append({
                "folder": sanitize_text(row.get("folder") or "", limit=50),
                "title": title,
                "modifiedAt": sanitize_text(row.get("modifiedAt") or "", limit=25),
                "uncheckedItems": unchecked,
            })
            if len(notes_out) >= 10:
                break

    return completion_signals, personal_emails, notes_out


# Jira keys whose cached live status is evidence (profile jira.ticketPrefixes).
_JIRA_STATUS_KEY_RE = re.compile(
    rf"^(?:{user_profile.term_alternation(p.upper() for p in user_profile.strings('jira', 'ticketPrefixes') if re.fullmatch(r'[A-Za-z][A-Za-z0-9]*', p))})-\d+$"
)
_CHECKED_MD_ITEM_RE = re.compile(r"^\s*[-*]\s*\[[xX]\]\s+(.+)$")
# Project notes about work (skipped as personal evidence): "work plan" plus the profile's vetting.workProjectHints.
_WORK_PROJECT_HINT_RE = re.compile(
    rf"\b(?:{user_profile.term_alternation(user_profile.strings('vetting', 'workProjectHints'))}|work\s+plan)\b",
    re.IGNORECASE,
)


def _read_personal_projects_done_evidence(
    projects_dir: Path,
    cutoff_dt: dt.datetime,
    limit: int = 35,
) -> list[dict[str, Any]]:
    """Read checked `- [x]` items from recent non-work iCloud project markdown files."""
    if not projects_dir.is_dir():
        return []
    cutoff_epoch = cutoff_dt.timestamp()
    out: list[dict[str, Any]] = []
    try:
        candidates = sorted(
            projects_dir.glob("*.md"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return []
    for md_path in candidates:
        try:
            st = md_path.stat()
            if st.st_mtime < cutoff_epoch:
                continue
            content = md_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if _WORK_PROJECT_HINT_RE.search(f"{md_path.stem} {content[:240]}"):
            continue
        project_name = sanitize_text(md_path.stem, limit=80)
        for line in content.splitlines():
            m = _CHECKED_MD_ITEM_RE.match(line)
            if not m:
                continue
            cleaned = sanitize_text(re.sub(r"[*_`]+", "", m.group(1)), limit=180)
            if cleaned:
                out.append({"project": project_name, "done": cleaned})
                if len(out) >= limit:
                    return out
    return out


_EVIDENCE_PRIORITY_KEY_ORDER: tuple[str, ...] = (
    "personalCompletionSignals",
    "jiraStatuses",
    "personalEmails",
    "personalProjectsDone",
    "completedReminders",
    "asideChatOutcomes",
    "slackSentMessages",
    "slackInboundMessages",
    "slackLedger",
    "hexActionReports",
    "hexMeetings",
    "basalBrief",
    "episodicMemory",
    "slackChannelMessages",
    "personalNotes",
    "asideSessions",
)


def _trim_evidence_to_budget(evidence: dict[str, Any], max_chars: int) -> dict[str, Any]:
    """Deterministically shrink verbose logs first so high-priority compact signals stay intact."""
    if max_chars <= 0:
        return evidence

    # Always serialize high-priority compact signals before verbose logs
    ordered_keys = [k for k in _EVIDENCE_PRIORITY_KEY_ORDER if k in evidence] + [
        k for k in evidence if k not in _EVIDENCE_PRIORITY_KEY_ORDER
    ]
    trimmed = {
        k: (list(evidence[k]) if isinstance(evidence[k], list) else (dict(evidence[k]) if isinstance(evidence[k], dict) else evidence[k]))
        for k in ordered_keys
    }

    # Strict tiered trimming: drain verbose logs completely BEFORE touching medium/high-priority signals.
    tier1_verbose = (
        "asideSessions",
        "personalNotes",
        "slackChannelMessages",
        "episodicMemory",
        "hexMeetings",
        "hexActionReports",
        "basalBrief",
    )
    tier2_secondary = (
        "slackSentMessages",
        "slackInboundMessages",
        "asideChatOutcomes",
        "completedReminders",
        "personalEmails",
        "personalProjectsDone",
    )

    def _size() -> int:
        return len(json.dumps(trimmed, ensure_ascii=False))

    def _drain_list_tier(keys: tuple[str, ...]) -> bool:
        """Shrink list buckets in `keys` down to 1 item each, then empty if still over budget."""
        while _size() > max_chars:
            changed = False
            for key in keys:
                items = trimmed.get(key)
                if isinstance(items, list) and len(items) > 1:
                    del items[-max(1, len(items) // 4):]
                    changed = True
                    if _size() <= max_chars:
                        return True
            if not changed:
                break
        while _size() > max_chars:
            dropped = False
            for key in keys:
                items = trimmed.get(key)
                if isinstance(items, list) and items:
                    items.pop()
                    dropped = True
                    if _size() <= max_chars:
                        return True
            if not dropped:
                break
        return _size() <= max_chars

    if _size() <= max_chars:
        return trimmed

    # Phase 1: shrink verbose lists (keeping at least 1 each first)
    while _size() > max_chars:
        changed = False
        for key in tier1_verbose:
            items = trimmed.get(key)
            if isinstance(items, list) and len(items) > 1:
                del items[-max(1, len(items) // 4):]
                changed = True
                if _size() <= max_chars:
                    return trimmed
        if not changed:
            break

    # Phase 2: shrink verbose slackLedger string
    while _size() > max_chars:
        ledger = trimmed.get("slackLedger")
        if isinstance(ledger, str) and len(ledger) > 400:
            trimmed["slackLedger"] = ledger[: len(ledger) // 2].rstrip() + "…"
            continue
        break

    # Phase 3: drain remaining verbose tier1 items & slackLedger completely before touching high-priority signals
    if _drain_list_tier(tier1_verbose):
        return trimmed
    if _size() > max_chars and isinstance(trimmed.get("slackLedger"), str) and trimmed["slackLedger"]:
        trimmed["slackLedger"] = ""
    if _size() <= max_chars:
        return trimmed

    # Phase 4: shrink medium-priority signals only after all verbose logs are exhausted
    if _drain_list_tier(tier2_secondary):
        return trimmed

    # Phase 5: absolute last resort (only for impossibly tiny synthetic budgets)
    while _size() > max_chars:
        jira = trimmed.get("jiraStatuses")
        if isinstance(jira, dict) and jira:
            jira.pop(next(reversed(jira)))
            continue
        completions = trimmed.get("personalCompletionSignals")
        if isinstance(completions, list) and completions:
            completions.pop()
            continue
        break

    return trimmed


def gather_vetting_evidence(
    now_dt: dt.datetime | None = None,
    *,
    brief_path: Path | None = None,
    slack_cache_path: Path | None = None,
    slack_ledger_path: Path | None = None,
    personal_cache_path: Path | None = None,
    personal_projects_dir: Path | None = None,
    hex_meetings_dir: Path | None = None,
    hex_reports_dir: Path | None = None,
    episodic_dir: Path | None = None,
    sessions_dir: Path | None = None,
    state_db_path: Path | None = None,
    remindctl_bin: str | None = None,
    include_completed_reminders: bool = True,
    max_chars: int = DEFAULT_MAX_EVIDENCE_CHARS,
) -> dict[str, Any]:
    """Collect sanitized, bounded local evidence across Work and Personal sources."""
    current = now_dt or _local_now()
    if current.tzinfo is None:
        current = current.astimezone()
    cutoff_14d_dt = current - dt.timedelta(days=14)
    cutoff_14d_date = cutoff_14d_dt.date()
    cutoff_7d_dt = current - dt.timedelta(days=7)
    cutoff_7d_date = cutoff_7d_dt.date()

    resolved_cache_path = slack_cache_path or config.SLACK_SWEEP_CACHE_FILE
    sent_msgs, channel_msgs = _read_slack_recent_activity(
        resolved_cache_path,
        current,
    )
    personal_completions, personal_emails, personal_notes = _read_personal_cache_evidence(
        personal_cache_path or config.PERSONAL_CACHE_PATH,
    )
    personal_projects_done = _read_personal_projects_done_evidence(
        personal_projects_dir or config.PERSONAL_PROJECTS_DIR,
        cutoff_14d_dt,
        limit=35,
    )

    evidence: dict[str, Any] = {
        # High-priority compact completion & status signals first (never starved by verbose logs)
        "personalCompletionSignals": personal_completions,
        "jiraStatuses": _read_jira_statuses(
            resolved_cache_path,
            limit=30,
        ),
        "personalEmails": personal_emails,
        "personalProjectsDone": personal_projects_done,
        "completedReminders": (
            _read_completed_reminders_evidence(
                cutoff_14d_dt,
                remindctl_bin=remindctl_bin,
                limit=40,
            )
            if include_completed_reminders
            else []
        ),
        "asideChatOutcomes": _read_aside_chat_outcomes(
            state_db_path or config.ASIDE_STATE_DB,
            cutoff_7d_dt,
            limit=25,
        ),
        "slackSentMessages": sent_msgs,
        "slackInboundMessages": _read_slack_inbound_messages(resolved_cache_path, current, limit=30),
        # Verbose / secondary logs after compact high-priority signals
        "slackLedger": _read_slack_ledger_evidence(
            slack_ledger_path or config.SLACK_SWEEP_LEDGER_FILE,
            limit=4000,
        ),
        "hexActionReports": _read_hex_reports_evidence(
            hex_reports_dir or config.HEX_ACTION_REPORTS_DIR,
            cutoff_14d_date,
            limit=15,
        ),
        "hexMeetings": _read_hex_meetings_evidence(
            hex_meetings_dir or config.HEX_MEETINGS_DIR,
            cutoff_14d_date,
            limit=15,
        ),
        "basalBrief": _read_basal_brief_evidence(
            brief_path or config.BASAL_BRIEF_FILE,
            cutoff_14d_dt,
            limit=50,
        ),
        "episodicMemory": _read_episodic_memory_evidence(
            episodic_dir or (config.ASIDE_USER_DIR / "memory" / "episodic"),
            cutoff_7d_date,
            max_sections=35,
        ),
        "slackChannelMessages": channel_msgs,
        "personalNotes": personal_notes,
        "asideSessions": _read_recent_sessions_evidence(
            sessions_dir or config.SESSIONS_DIR,
            cutoff_7d_date,
            limit=20,
        ),
    }
    return _trim_evidence_to_budget(evidence, max_chars=max_chars)


# ---------------------------------------------------------------------------
# Vertex AI request / response handling
# ---------------------------------------------------------------------------
def _vertex_endpoint(project: str, location: str, model: str) -> str:
    return (
        f"https://aiplatform.googleapis.com/v1/projects/{project}"
        f"/locations/{location}/publishers/google/models/{model}:generateContent"
    )


def _sanitize_editorial_text(
    value: Any,
    *,
    limit: int,
    strip_exclamations: bool = False,
) -> str:
    """Clean editorial rewrite text: redact secrets, strip em dashes & Slack shortcodes, cap cleanly."""
    text = sanitize_text(value, limit=0)
    if not text:
        return ""
    text = _SLACK_SHORTCODE_RE.sub("", text)
    text = _EM_DASH_RE.sub(", ", text)
    text = text.replace("—", ", ")
    if strip_exclamations:
        text = re.sub(r"!+", ".", text)
    text = re.sub(r"\s+([,.;:])", r"\1", text)
    text = re.sub(r"\s+", " ", text).strip()
    if limit > 0 and len(text) > limit:
        return text[: limit - 1].rstrip(" ,;:-") + "…"
    return text


_VERTEX_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "verdicts": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "id": {"type": "STRING"},
                    "decision": {
                        "type": "STRING",
                        "enum": ["keep", "handled", "stale"],
                    },
                    "confidence": {
                        "type": "STRING",
                        "enum": ["high", "medium", "low"],
                    },
                    "reason": {"type": "STRING"},
                    "evidence": {"type": "STRING"},
                    "displayTitle": {"type": "STRING"},
                    "displayMeta": {"type": "STRING"},
                    "vettedOpen": {"type": "BOOLEAN"},
                    "actionLabel": {"type": "STRING"},
                },
                "required": [
                    "id",
                    "decision",
                    "confidence",
                    "reason",
                    "evidence",
                    "displayTitle",
                    "displayMeta",
                ],
            },
        },
        "briefings": {
            "type": "OBJECT",
            "properties": {
                "work": {"type": "STRING"},
                "personal": {"type": "STRING"},
            },
            "required": ["work", "personal"],
        },
    },
    "required": ["verdicts", "briefings"],
}


def _generation_config(model: str) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "temperature": 0,
        "maxOutputTokens": 16384,
        "responseMimeType": "application/json",
        "responseSchema": _VERTEX_RESPONSE_SCHEMA,
    }
    if re.match(r"^gemini-[34](?:[.\-]|$)", model, re.IGNORECASE):
        cfg["thinkingConfig"] = {"thinkingLevel": "low"}
    elif model.lower().startswith("gemini-2.5"):
        cfg["thinkingConfig"] = {"thinkingBudget": 1024}
    return cfg


def build_vertex_request(
    candidates: list[dict[str, Any]],
    evidence: dict[str, Any],
    now_dt: dt.datetime,
    model: str,
    *,
    active_project: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the Vertex AI generateContent request payload."""
    berlin_now = now_dt.astimezone(_BERLIN_TZ)
    user_payload: dict[str, Any] = {
        "currentLocalTime": berlin_now.strftime("%Y-%m-%d %H:%M %Z (%A)"),
        "candidates": [
            {key: value for key, value in candidate.items() if key != "mailEvidenceHash"}
            for candidate in candidates
        ],
        "evidence": evidence,
    }
    if isinstance(active_project, dict) and active_project.get("title"):
        user_payload["activeProject"] = {
            "title": sanitize_text(active_project.get("title"), limit=60),
            "badge": sanitize_text(active_project.get("badge") or "", limit=60),
        }
    return {
        "systemInstruction": {
            "parts": [{"text": _SYSTEM_PROMPT}],
        },
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "text": (
                            "Vet every candidate below using the grounded evidence, rewrite kept items cleanly, and return ONLY the JSON object.\n\n"
                            + json.dumps(user_payload, ensure_ascii=False)
                        )
                    }
                ],
            }
        ],
        "generationConfig": _generation_config(model),
    }


def parse_vertex_json(body: dict[str, Any]) -> Any:
    """Read the JSON from a Vertex response, omitting thought parts."""
    if not isinstance(body, dict):
        raise VettingError("Vertex response is not a JSON object")
    candidates = body.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise VettingError("Vertex response missing candidates")
    content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list) or not parts:
        raise VettingError("Vertex response missing content parts")

    text_chunks: list[str] = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        if part.get("thought") is True:
            continue
        text = part.get("text")
        if isinstance(text, str) and text.strip():
            text_chunks.append(text)

    combined = "\n".join(text_chunks).strip()
    if not combined:
        raise VettingError("Vertex response had no non-thought text")

    fence_match = _CODE_FENCE_RE.match(combined)
    if fence_match:
        combined = fence_match.group(1).strip()

    try:
        return json.loads(combined)
    except (ValueError, RecursionError):
        raise VettingError("Vertex response text is not valid JSON") from None


def parse_vertex_payload(body: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Extract and strictly validate vetting verdicts and editorials."""
    parsed = parse_vertex_json(body)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("verdicts"), list):
        raise VettingError("Vertex JSON missing verdicts array")

    validated: list[dict[str, Any]] = []
    for row in parsed["verdicts"]:
        if not isinstance(row, dict):
            raise VettingError("Vertex verdict entry is not an object")
        vid = str(row.get("id") or "").strip()
        decision = str(row.get("decision") or "").strip().lower()
        confidence = str(row.get("confidence") or "").strip().lower()
        if not vid or decision not in VALID_DECISIONS or confidence not in VALID_CONFIDENCES:
            raise VettingError("Vertex verdict entry failed schema validation")
        validated.append({
            "id": vid,
            "decision": decision,
            "confidence": confidence,
            "reason": sanitize_text(row.get("reason") or "", limit=180),
            "evidence": sanitize_text(row.get("evidence") or "none", limit=140) or "none",
            "vettedOpen": row.get("vettedOpen") is True,
            "actionLabel": sanitize_text(row.get("actionLabel"), limit=40),
            "displayTitle": _sanitize_editorial_text(row.get("displayTitle") or "", limit=68),
            "displayMeta": _sanitize_editorial_text(row.get("displayMeta") or "", limit=24),
        })

    raw_briefings = parsed.get("briefings")
    briefings = {
        "work": _sanitize_editorial_text(
            raw_briefings.get("work") if isinstance(raw_briefings, dict) else "",
            limit=165,
            strip_exclamations=True,
        ),
        "personal": _sanitize_editorial_text(
            raw_briefings.get("personal") if isinstance(raw_briefings, dict) else "",
            limit=165,
            strip_exclamations=True,
        ),
    }
    return validated, briefings


def parse_vertex_response(body: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract and strictly validate verdicts from a Vertex AI generateContent response."""
    verdicts, _ = parse_vertex_payload(body)
    return verdicts


def _fetch_vertex_token(token_bin: str | None = None) -> str:
    binary = token_bin or config.VET_TOKEN_BIN
    try:
        proc = subprocess.run(
            [binary],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise VettingError("vertex-token unavailable") from None
    token = proc.stdout.strip()
    if not token:
        raise VettingError("vertex-token returned empty token")
    return token


def call_vertex_vetting(
    candidates: list[dict[str, Any]],
    evidence: dict[str, Any],
    now_dt: dt.datetime,
    *,
    project: str | None = None,
    location: str | None = None,
    model: str | None = None,
    fallback_model: str | None = None,
    token_bin: str | None = None,
    timeout: float | None = None,
    active_project: dict[str, Any] | None = None,
) -> tuple[str, list[dict[str, Any]], dict[str, str]]:
    """Call Vertex AI with primary model and retry once with fallback model on error."""
    used_model, (verdicts, briefings) = call_vertex_json(
        lambda selected: build_vertex_request(
            candidates, evidence, now_dt, selected, active_project=active_project
        ),
        parse_vertex_payload,
        project=project, location=location, model=model, fallback_model=fallback_model,
        token_bin=token_bin, timeout=timeout,
    )
    return used_model, verdicts, briefings


def call_vertex_json(
    build_request,
    parse_response,
    *,
    project: str | None = None,
    location: str | None = None,
    model: str | None = None,
    fallback_model: str | None = None,
    token_bin: str | None = None,
    timeout: float | None = None,
) -> tuple[str, Any]:
    """Use the configured Vertex transport and fallback for a validated JSON response."""
    proj = project or config.VET_PROJECT
    if not proj:
        raise VettingError("Vertex AI project is not configured (ASIDE_RELAY_VERTEX_PROJECT)")
    loc = location or config.VET_LOCATION
    primary = model or config.VET_MODEL
    fallback = fallback_model if fallback_model is not None else config.VET_FALLBACK_MODEL
    req_timeout = float(timeout if timeout is not None else config.VET_TIMEOUT_SEC)

    token = _fetch_vertex_token(token_bin)
    models_to_try = [primary]
    if fallback and fallback != primary:
        models_to_try.append(fallback)

    last_error = "Vertex AI request failed"
    for attempt_model in models_to_try:
        url = _vertex_endpoint(proj, loc, attempt_model)
        request_body = build_request(attempt_model)
        try:
            response = httpx.post(
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                json=request_body,
                timeout=req_timeout,
            )
            if response.status_code != 200:
                last_error = f"Vertex AI HTTP {response.status_code} ({attempt_model})"
                continue
            body = response.json()
            return attempt_model, parse_response(body)
        except VettingError as exc:
            last_error = f"{exc} ({attempt_model})"
            continue
        except (httpx.HTTPError, ValueError) as exc:
            last_error = f"Vertex AI transport error ({attempt_model}): {type(exc).__name__}"
            continue

    raise VettingError(last_error)


async def vet_home_snapshot(
    *,
    now_dt: dt.datetime | None = None,
    snapshot: dict[str, Any] | None = None,
    vetting_path: Path | None = None,
    dismissed_path: Path | None = None,
    brief_path: Path | None = None,
    slack_cache_path: Path | None = None,
    slack_ledger_path: Path | None = None,
    personal_cache_path: Path | None = None,
    personal_projects_dir: Path | None = None,
    hex_meetings_dir: Path | None = None,
    hex_reports_dir: Path | None = None,
    episodic_dir: Path | None = None,
    sessions_dir: Path | None = None,
    state_db_path: Path | None = None,
    remindctl_bin: str | None = None,
    include_completed_reminders: bool = True,
    force: bool = False,
    dry_run: bool = False,
    model: str | None = None,
    fallback_model: str | None = None,
    token_bin: str | None = None,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Run hash-gated Vertex AI vetting across Work and Personal candidates."""
    current = now_dt or _local_now()
    if current.tzinfo is None:
        current = current.astimezone()
    now_epoch = current.timestamp()
    target_path = vetting_path or config.HOME_VETTING_FILE

    if not config.VET_ENABLED and not force:
        return {
            "ok": True,
            "skipped": True,
            "reason": "disabled",
            "vettedAt": "",
            "items": {},
        }
    if not config.VET_PROJECT:
        # No Vertex project configured: vetting is off and the snapshot shows unvetted items.
        return {
            "ok": True,
            "skipped": True,
            "reason": "not_configured",
            "vettedAt": "",
            "items": {},
        }

    import home_snapshot

    if snapshot is None:
        snapshot = await home_snapshot.collect_home_snapshot(
            now_dt=current,
            brief_path=brief_path,
            slack_cache_path=slack_cache_path,
            slack_ledger_path=slack_ledger_path,
            personal_cache_path=personal_cache_path,
            personal_projects_dir=personal_projects_dir,
            hex_reports_dir=hex_reports_dir,
            hex_meetings_dir=hex_meetings_dir,
            state_db_path=state_db_path,
            apply_vetting=False,
        )

    # Exclude already-dismissed items BEFORE vetting so we never spend tokens on dismissed items
    resolved_dismissed_path = dismissed_path or config.HOME_DISMISSED_FILE
    dismissed_items = await asyncio.to_thread(
        home_snapshot._read_dismissed_sync, resolved_dismissed_path
    )
    if dismissed_items:
        snapshot = home_snapshot._apply_dismissed(snapshot, dismissed_items, tz=current.tzinfo)

    candidates = extract_candidates(snapshot)
    existing = await asyncio.to_thread(read_vetting_sync, target_path)

    if not candidates:
        empty_payload = {
            "version": VETTING_VERSION,
            "promptVersion": VETTING_PROMPT_VERSION,
            "model": model or config.VET_MODEL,
            "vettedAt": current.isoformat(timespec="seconds"),
            "vettedAtEpoch": round(now_epoch, 3),
            "inputHash": compute_input_hash([], {}),
            "candidateCount": 0,
            "briefings": {"work": "", "personal": ""},
            "items": {},
        }
        if not dry_run:
            await asyncio.to_thread(write_vetting_atomic, target_path, empty_payload)
        return {**empty_payload, "ok": True, "skipped": True, "reason": "no_candidates"}

    evidence = await asyncio.to_thread(
        gather_vetting_evidence,
        current,
        brief_path=brief_path,
        slack_cache_path=slack_cache_path,
        slack_ledger_path=slack_ledger_path,
        personal_cache_path=personal_cache_path,
        personal_projects_dir=personal_projects_dir,
        hex_meetings_dir=hex_meetings_dir,
        hex_reports_dir=hex_reports_dir,
        episodic_dir=episodic_dir,
        sessions_dir=sessions_dir,
        state_db_path=state_db_path,
        remindctl_bin=remindctl_bin,
        include_completed_reminders=include_completed_reminders,
    )
    input_hash = compute_input_hash(candidates, evidence)

    # Zero-waste hash gate
    if not force and isinstance(existing, dict):
        prev_hash = str(existing.get("inputHash") or "")
        prev_epoch = existing.get("vettedAtEpoch")
        if (
            prev_hash == input_hash
            and isinstance(prev_epoch, (int, float))
            and 0 <= now_epoch - float(prev_epoch) <= config.VET_TTL_SEC
        ):
            return {
                **existing,
                "ok": True,
                "skipped": True,
                "reason": "unchanged",
            }

    active_project = (
        (snapshot.get("scopes") or {}).get("personal", {}).get("activeProject")
        if isinstance(snapshot, dict)
        else None
    )

    try:
        vet_res = await asyncio.to_thread(
            call_vertex_vetting,
            candidates,
            evidence,
            current,
            model=model,
            fallback_model=fallback_model,
            token_bin=token_bin,
            timeout=timeout,
            active_project=active_project,
        )
    except VettingError as exc:
        return {
            "ok": False,
            "skipped": False,
            "error": str(exc),
            "preservedExisting": existing is not None,
        }

    if isinstance(vet_res, tuple) and len(vet_res) == 3:
        used_model, verdicts, raw_briefings = vet_res
    else:
        used_model, verdicts = vet_res
        raw_briefings = {}

    briefings = {
        "work": _sanitize_editorial_text(
            raw_briefings.get("work") if isinstance(raw_briefings, dict) else "",
            limit=165,
            strip_exclamations=True,
        ),
        "personal": _sanitize_editorial_text(
            raw_briefings.get("personal") if isinstance(raw_briefings, dict) else "",
            limit=165,
            strip_exclamations=True,
        ),
    }

    cand_by_id = {c["id"]: c for c in candidates}
    items_map: dict[str, dict[str, Any]] = {}
    for row in verdicts:
        cand = cand_by_id.get(row["id"])
        if not cand:
            continue
        item_entry: dict[str, Any] = {
            "id": row["id"],
            "scope": cand["scope"],
            "bucket": cand["bucket"],
            "fingerprint": cand["fingerprint"],
            "title": cand["title"],
            "decision": row["decision"],
            "confidence": row["confidence"],
            "reason": row["reason"],
            "evidence": row["evidence"],
        }
        if "mailEvidenceHash" in cand:
            item_entry["mailEvidenceHash"] = cand["mailEvidenceHash"]
        disp_title = _sanitize_editorial_text(row.get("displayTitle") or "", limit=68)
        disp_meta = _sanitize_editorial_text(row.get("displayMeta") or "", limit=24)
        if disp_title:
            item_entry["displayTitle"] = disp_title
        if disp_meta:
            item_entry["displayMeta"] = disp_meta
        action_label = mail_action_label(cand, row)
        if action_label:
            item_entry["vettedOpen"] = True
            item_entry["actionLabel"] = action_label
        items_map[row["id"]] = item_entry

    payload = {
        "version": VETTING_VERSION,
        "promptVersion": VETTING_PROMPT_VERSION,
        "model": used_model,
        "vettedAt": current.isoformat(timespec="seconds"),
        "vettedAtEpoch": round(now_epoch, 3),
        "inputHash": input_hash,
        "candidateCount": len(candidates),
        "briefings": briefings,
        "items": items_map,
    }

    if not dry_run:
        await asyncio.to_thread(write_vetting_atomic, target_path, payload)

    return {**payload, "ok": True, "skipped": False}
