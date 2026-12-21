#!/usr/bin/env python3
"""Zero-LLM-token Personal cache feeder for Aside Relay's homepage snapshot.

Collects read-only personal operational signals at 0 LLM tokens from:
  1. The personal Gmail accounts (profile `personalEmails`) in
     ONE batched read-only `aside repl --account u0 --file -` call, dynamically
     verifying each account's `/u/N` slot from Gmail's atom feed `<title>`
     (checking `N = 0..4`, never hardcoding UIDs).
  2. Recent Apple Notes (last 7 days) via one bulk-property `osascript` JXA call
     (timeout 10s), skipping private/archive folders and extracting only
     unchecked checklist lines (`- [ ]` / `☐`), sanitized and capped at 10 notes.
  3. Upcoming personal Calendar.sqlitedb events, read in a killable child process
     with a hard deadline so a pending TCC/AppData consent prompt can never hang
     the run (falls back to the cached events in personal-cache.json).

Every external source runs as a killable child (own process group, SIGKILL on
timeout) and the whole run is bounded by a total budget below bb's 120 s
automation timeout, enforced by a last-resort watchdog.

Classifies emails deterministically into compact operational buckets
(`deliveries`, `returnsAndClaims`, `schoolDigest`, `travelAndAdmin`,
`completionSignals`), writes `~/.local/state/aside-relay/personal-cache.json`
atomically (`0o600`), and triggers hash-gated `home_vetting.vet_home_snapshot()`
+ `home-snapshot.json` refresh by default.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
from home_time import local_now as _local_now
import home_proactive
import home_snapshot
import home_vetting
import user_profile

CACHE_VERSION = 1
CACHE_SOURCE = "aside-relay-personal-feeder"

ASIDE_BIN = str(Path.home() / ".local/bin/aside")
ASIDE_ACCOUNT = "u0"

# Gmail accounts to read: the profile's personalEmails. None configured: Gmail is skipped.
TARGET_ACCOUNTS: tuple[str, ...] = tuple(user_profile.personal_emails())
GMAIL_QUERY = "newer_than:14d -category:promotions -category:social"
MAX_THREADS_PER_ACCOUNT = 25
MAX_GMAIL_SLOTS = 5  # N = 0..4
GMAIL_MARKER = "ASIDE_RELAY_PERSONAL_GMAIL_JSON "
GMAIL_TIMEOUT_SEC = 45

# Apple Notes folders never read: the trash plus the profile's feeders.skipNoteFolders.
SKIP_NOTE_FOLDERS: frozenset[str] = frozenset({
    "Recently Deleted",
    *user_profile.strings("feeders", "skipNoteFolders"),
})
NOTES_WINDOW_DAYS = 7
MAX_NOTES = 10
MAX_UNCHECKED_PER_NOTE = 15
NOTES_TIMEOUT_SEC = 10

DELIVERY_WINDOW_DAYS = 2
SCHOOL_DIGEST_WINDOW_DAYS = 3
CALENDAR_WINDOW_DAYS = 5
MAX_CALENDAR_EVENTS = 30
CALENDAR_CACHE_MAX_AGE_HOURS = 12.0
CALENDAR_TIMEOUT_SEC = 5.0

RUN_BUDGET_SEC = 90.0
FINAL_STAGE_RESERVE_SEC = 20.0
MIN_SOURCE_TIMEOUT_SEC = 0.5

# --- Classification patterns -----------------------------------------------
_DELIVERED_RE = re.compile(
    r"(?:\bdelivered\s*:|\bhas\s+been\s+delivered\b|\bwas\s+delivered\b|"
    r"\bzugestellt\b|\berfolgreich\s+zugestellt\b|\babgeholt\b|"
    r"\bist\s+angekommen\b|\bwurde\s+zugestellt\b)",
    re.IGNORECASE,
)
_DELIVERY_ACTIVE_RE = re.compile(
    r"(?:\bout\s+for\s+delivery\b|\barriving\s+today\b|\bin\s+zustellung\b|"
    r"\b(?:dpd|dhl|gls)\s+paket\b|\bwird\s+heute\s+zugestellt\b|"
    r"\babholbereit\b|\bzur\s+abholung\s+bereit\b|\bready\s+for\s+pick-?up\b|"
    r"\bheute\s+geliefert\b|\bzustellung\s+heute\b)",
    re.IGNORECASE,
)
_RETURN_SENDER_RE = re.compile(
    r"(?:rueckgabe@amazon|devolucion@amazon|returns?@amazon)",
    re.IGNORECASE,
)
_RETURN_CLAIM_RE = re.compile(
    r"(?:\breturn\s+label\b|\bgls\s+return\b|\bdhl\s+(?:return\s+)?label\b|"
    r"\brücksendeetikett\b|\brücksendung\b|\breturn\s+by\b|\breturn\s+window\b|"
    r"\brefund\s+on\s+order\b|\brückerstattung\b|\berstattung\b|"
    r"\breklamation\b|\bgewährleistung\b|\bwarranty\b|"
    r"\bh&m\b.*(?:order|return|complaint|reklamation|refund|jeans|damage|defect|exchange)|"
    r"(?:order|return|complaint|reklamation|refund|jeans|damage|defect|exchange).*\bh&m\b)",
    re.IGNORECASE,
)
# "[<child>] School digest" mails (child name from the profile's family.child).
_SCHOOL_DIGEST_TAG = user_profile.text("family", "child")
_SCHOOL_DIGEST_RE = re.compile(
    rf"\[{re.escape(_SCHOOL_DIGEST_TAG)}\]\s*school\s+digest" if _SCHOOL_DIGEST_TAG else user_profile.NEVER,
    re.IGNORECASE,
)
# Private travel/admin words (airlines, booking refs, banks, insurers, tax portal): feeders.travelAdminTerms.
_TRAVEL_ADMIN_TERMS = user_profile.term_alternation(user_profile.strings("feeders", "travelAdminTerms"))
_TRAVEL_ADMIN_RE = re.compile(
    rf"(?:\b(?:{_TRAVEL_ADMIN_TERMS})\b|\bflight\b|\btrain\b|\bbooking\s+reference\b|"
    r"\bthefork\b|\bdb\s+navigator\b|\bdeutsche\s+bahn\b|"
    r"\bzertifikat.*(?:ablauf|expir|renew)|(?:ablauf|expir|renew).*\bzertifikat\b|"
    r"\bcertificate.*(?:expir|renew))",
    re.IGNORECASE,
)
_COMPLETION_SIGNAL_RE = re.compile(
    r"(?:bestätigung\s+der\s+rückgabe|\bdelivered\s*:|"
    r"\breturn\s+drop-?off\s+confirmation\b|\brefund\s+on\s+order\b|"
    r"du\s+hast\s+eine\s+zahlung\s+gesendet|\brückgabebestätigung\b|"
    r"\breturn\s+received\b|\bhas\s+been\s+delivered\b|\bzugestellt\b|"
    r"\babgeholt\b|\babholbestätigung\b)",
    re.IGNORECASE,
)
_RETURN_COMPLETION_RE = re.compile(
    r"(?:bestätigung\s+der\s+rückgabe|\breturn\s+drop-?off\s+confirmation\b|"
    r"\brückgabebestätigung\b|\breturn\s+received\b)",
    re.IGNORECASE,
)
_ORDER_ID_RE = re.compile(r"\b\d{3}-\d{7}-\d{7}\b|\b(?:order|bestellung)\s*#?\s*([A-Z0-9-]{6,22})\b", re.IGNORECASE)
_TRACKING_ID_RE = re.compile(r"\b(?:[A-Z]{2}\d{9,14}[A-Z]{0,2}|\d{12,20})\b")
_ITEM_STOPWORDS = frozenset({
    "your", "order", "amazon", "package", "paket", "delivery", "delivered", "arriving",
    "today", "out", "for", "with", "from", "the", "and", "your", "item", "items",
    "dhl", "dpd", "gls", "hermes", "ups", "fedex", "sendung", "zustellung", "heute",
    "abholbereit", "ready", "pickup", "pick", "has", "been", "was", "will", "arrive",
    "return", "label", "confirmation", "bestätigung", "rückgabe", "der", "des", "die",
    "das", "und", "für", "bei", "von", "mit", "eine", "einen", "ihre", "ihr",
})
_UNCHECKED_LINE_RE = re.compile(r"^\s*(?:[-*•]\s*\[\s*\]|☐|◯)\s*(.+?)\s*$")


def _parse_ts(value: Any, tz: dt.tzinfo | None = None) -> tuple[float, dt.datetime | None]:
    """Parse epoch seconds/ms or ISO string into (epoch_seconds, aware_dt)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        epoch = float(value)
        if epoch > 1e12:
            epoch /= 1000.0
        try:
            return epoch, dt.datetime.fromtimestamp(epoch, tz=dt.timezone.utc).astimezone(tz)
        except (OSError, OverflowError, ValueError):
            return 0.0, None
    if isinstance(value, str) and value.strip():
        parsed = home_vetting._parse_iso(value.strip(), tz=tz)
        if parsed is not None:
            return parsed.timestamp(), parsed
    return 0.0, None


def _extract_item_keys(subject: str, snippet: str = "") -> tuple[set[str], set[str]]:
    """Return (order_or_tracking_ids, distinctive_tokens) for delivery/return matching."""
    combined = f"{subject} {snippet}"
    ids: set[str] = set()
    for match in _ORDER_ID_RE.finditer(combined):
        val = (match.group(1) or match.group(0)).strip().lower()
        if val:
            ids.add(val)
    for match in _TRACKING_ID_RE.finditer(combined):
        ids.add(match.group(0).strip().lower())
    raw_words = re.findall(r"[a-zA-ZäöüÄÖÜß0-9]{3,}", subject.lower())
    tokens = {w for w in raw_words if w not in _ITEM_STOPWORDS and not w.isdigit()}
    return ids, tokens


def _matches_same_item(
    cand_subject: str,
    cand_snippet: str,
    other_subject: str,
    other_snippet: str,
) -> bool:
    """Return True if two emails clearly refer to the same order/package/item."""
    cand_ids, cand_tokens = _extract_item_keys(cand_subject, cand_snippet)
    other_ids, other_tokens = _extract_item_keys(other_subject, other_snippet)
    if cand_ids and other_ids and (cand_ids & other_ids):
        return True
    if cand_tokens and other_tokens:
        overlap = cand_tokens & other_tokens
        min_len = min(len(cand_tokens), len(other_tokens))
        if len(overlap) >= 2:
            return True
        if len(overlap) == 1 and min_len == 1 and len(next(iter(overlap))) >= 5:
            return True
    return False


def _sanitize_thread(raw: Any, fallback_account: str = "", *, tz: dt.tzinfo | None = None) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    account = home_vetting.sanitize_text(raw.get("account") or fallback_account, limit=80).lower()
    thread_id = home_vetting.sanitize_text(raw.get("id") or raw.get("threadId") or "", limit=120)
    subject = home_vetting.sanitize_text(raw.get("subject") or "", limit=180)
    snippet = home_vetting.sanitize_text(raw.get("snippet") or "", limit=240)
    sender = home_vetting.sanitize_text(raw.get("from") or "", limit=120)
    if not subject and not snippet:
        return None
    epoch, parsed_dt = _parse_ts(raw.get("timestamp") or raw.get("date"), tz=tz)
    date_iso = parsed_dt.isoformat(timespec="seconds") if parsed_dt else home_vetting.sanitize_text(raw.get("date") or "", limit=40)
    return {
        "id": thread_id,
        "account": account,
        "date": date_iso,
        "timestamp": round(epoch, 3),
        "unread": bool(raw.get("unread") or raw.get("isUnread")),
        "from": sender,
        "subject": subject,
        "snippet": snippet,
    }


def render_gmail_repl_script(
    target_accounts: tuple[str, ...] = TARGET_ACCOUNTS,
    *,
    query: str = GMAIL_QUERY,
    max_threads: int = MAX_THREADS_PER_ACCOUNT,
    max_slots: int = MAX_GMAIL_SLOTS,
) -> str:
    """Render a strictly read-only batched script for `aside repl --account u0 --file -`."""
    accounts_json = json.dumps([a.lower() for a in target_accounts])
    query_json = json.dumps(query)
    marker_json = json.dumps(GMAIL_MARKER)
    return (
        f"const targetAccounts = new Set({accounts_json});\n"
        f"const query = {query_json};\n"
        f"const maxThreads = {int(max_threads)};\n"
        f"const maxSlots = {int(max_slots)};\n"
        "const resolved = {};\n"
        "for (let uid = 0; uid < maxSlots; uid++) {\n"
        "  try {\n"
        "    const resp = await fetch(`https://mail.google.com/mail/u/${uid}/feed/atom`);\n"
        "    if (!resp.ok) continue;\n"
        "    const xml = await resp.text();\n"
        "    const titleMatch = xml.match(/<title>([^<]+)<\\/title>/i);\n"
        "    if (!titleMatch) continue;\n"
        "    const emailMatch = titleMatch[1].match(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{2,}/);\n"
        "    if (!emailMatch) continue;\n"
        "    const email = emailMatch[0].toLowerCase();\n"
        "    if (targetAccounts.has(email) && !(email in resolved)) {\n"
        "      resolved[email] = uid;\n"
        "    }\n"
        "  } catch (_err) {}\n"
        "}\n"
        "const threads = [];\n"
        "for (const [account, uid] of Object.entries(resolved)) {\n"
        "  try {\n"
        "    const res = await gmail.search(uid, query);\n"
        "    const rows = Array.isArray(res) ? res : (Array.isArray(res?.results) ? res.results : []);\n"
        "    for (const r of rows.slice(0, maxThreads)) {\n"
        "      const parts = Array.isArray(r?.participants) ? r.participants : [];\n"
        "      const first = parts[0] || {};\n"
        "      const fromStr = first.email\n"
        "        ? (first.name && first.name !== first.email ? `${first.name} <${first.email}>` : first.email)\n"
        "        : (typeof r?.from === 'string' ? r.from : '');\n"
        "      const rawTs = r?.timestamp;\n"
        "      let epochSec = 0;\n"
        "      let dateIso = '';\n"
        "      if (rawTs instanceof Date && !Number.isNaN(rawTs.getTime())) {\n"
        "        epochSec = Math.floor(rawTs.getTime() / 1000);\n"
        "        dateIso = rawTs.toISOString();\n"
        "      } else if (typeof rawTs === 'number' && Number.isFinite(rawTs)) {\n"
        "        epochSec = rawTs > 1e12 ? Math.floor(rawTs / 1000) : Math.floor(rawTs);\n"
        "        dateIso = new Date(epochSec * 1000).toISOString();\n"
        "      } else if (typeof rawTs === 'string' && rawTs) {\n"
        "        const d = new Date(rawTs);\n"
        "        if (!Number.isNaN(d.getTime())) {\n"
        "          epochSec = Math.floor(d.getTime() / 1000);\n"
        "          dateIso = d.toISOString();\n"
        "        }\n"
        "      }\n"
        "      threads.push({\n"
        "        id: String(r?.threadId || r?.id || ''),\n"
        "        account,\n"
        "        date: dateIso,\n"
        "        timestamp: epochSec,\n"
        "        unread: Boolean(r?.isUnread || r?.unread),\n"
        "        from: String(fromStr || ''),\n"
        "        subject: String(r?.subject || ''),\n"
        "        snippet: String(r?.snippet || ''),\n"
        "      });\n"
        "    }\n"
        "  } catch (_err) {}\n"
        "}\n"
        f"console.log({marker_json} + JSON.stringify({{ accounts: resolved, threads }}));\n"
    )


class RunBudget:
    """Total wall-clock budget for one feeder run.

    Sources ask `source_timeout()` for their deadline, which is their own timeout clamped
    to what is left after reserving `reserve` seconds for the cache write and snapshot refresh.
    """

    def __init__(
        self,
        total: float = RUN_BUDGET_SEC,
        *,
        reserve: float = FINAL_STAGE_RESERVE_SEC,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.total = max(1.0, float(total))
        self.reserve = max(0.0, min(float(reserve), self.total / 2.0))
        self._clock = clock
        self._start = clock()

    def elapsed(self) -> float:
        """Seconds since the run started."""
        return self._clock() - self._start

    def remaining(self) -> float:
        """Seconds left in the total budget (never negative)."""
        return max(0.0, self.total - self.elapsed())

    def source_timeout(self, wanted: float) -> float:
        """Clamp a source's own timeout to the budget left before the final-stage reserve."""
        return max(0.0, min(float(wanted), self.remaining() - self.reserve))


def _warn(message: str) -> None:
    """Print one WARN line to stderr."""
    print(message, file=sys.stderr, flush=True)


def _run_killable(
    cmd: list[str],
    *,
    timeout: float,
    input_text: str | None = None,
) -> home_snapshot.KillableResult:
    """Run a source command in its own process group, SIGKILLed on timeout (see `home_snapshot.run_killable_sync`)."""
    return home_snapshot.run_killable_sync(cmd, timeout=timeout, input_text=input_text)


def fetch_personal_gmail(
    *,
    target_accounts: tuple[str, ...] = TARGET_ACCOUNTS,
    query: str = GMAIL_QUERY,
    max_threads: int = MAX_THREADS_PER_ACCOUNT,
    aside_bin: str | None = None,
    account: str | None = None,
    timeout: float = GMAIL_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Fetch recent threads for the personal Gmails in ONE read-only `aside repl` call (fail-safe `{}`)."""
    if not target_accounts:
        return {}
    binary = aside_bin or config.ASIDE_BIN or ASIDE_BIN
    acct = account if account is not None else (config.ASIDE_ACCOUNT or ASIDE_ACCOUNT)
    cmd = [binary, "repl"]
    if acct:
        cmd.extend(["--account", acct])
    cmd.extend(["--file", "-"])
    script = render_gmail_repl_script(
        target_accounts=target_accounts,
        query=query,
        max_threads=max_threads,
    )
    proc = _run_killable(cmd, timeout=timeout, input_text=script)
    if proc.timed_out:
        _warn(f"WARN: personal gmail source timed out after {float(timeout):.1f}s; using empty Gmail data")
        return {}
    if proc.returncode != 0:
        return {}

    for line in (proc.stdout or "").splitlines():
        if line.startswith(GMAIL_MARKER):
            raw_json = line[len(GMAIL_MARKER):].strip()
            try:
                parsed = json.loads(raw_json)
            except json.JSONDecodeError:
                return {}
            if not isinstance(parsed, dict):
                return {}
            raw_accounts = parsed.get("accounts")
            accounts = (
                {
                    str(k).lower(): int(v)
                    for k, v in raw_accounts.items()
                    if isinstance(k, str) and isinstance(v, int)
                }
                if isinstance(raw_accounts, dict)
                else {}
            )
            raw_threads = parsed.get("threads")
            threads: list[dict[str, Any]] = []
            if isinstance(raw_threads, list):
                for row in raw_threads:
                    clean = _sanitize_thread(row)
                    if clean is not None:
                        threads.append(clean)
            return {"accounts": accounts, "threads": threads}
    return {}


def classify_personal_emails(
    threads: list[dict[str, Any]],
    now_dt: dt.datetime | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Deterministically classify sanitized personal Gmail threads into operational buckets."""
    current = now_dt or _local_now()
    if current.tzinfo is None:
        current = current.astimezone()
    delivery_cutoff = current - dt.timedelta(days=DELIVERY_WINDOW_DAYS)
    school_cutoff = current - dt.timedelta(days=SCHOOL_DIGEST_WINDOW_DAYS)

    # Deduplicate by (account, id or subject) and sort newest first
    deduped: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    cleaned_threads: list[dict[str, Any]] = []
    for raw in threads:
        clean = _sanitize_thread(raw, tz=current.tzinfo)
        if clean is not None:
            cleaned_threads.append(clean)
    cleaned_threads.sort(key=lambda t: (-float(t.get("timestamp") or 0.0), t.get("id") or ""))
    for t in cleaned_threads:
        key = (t["account"], t["id"] or t["subject"].lower())
        if key in seen_keys:
            continue
        seen_keys.add(key)
        deduped.append(t)

    # First pass: collect delivery confirmations and return drop-off confirmations
    delivered_confirmations: list[dict[str, Any]] = []
    return_confirmations: list[dict[str, Any]] = []
    completion_signals: list[dict[str, Any]] = []

    for t in deduped:
        combined = f"{t['subject']} {t['snippet']}"
        if _COMPLETION_SIGNAL_RE.search(combined):
            completion_signals.append(t)
        if _DELIVERED_RE.search(combined):
            delivered_confirmations.append(t)
        if _RETURN_COMPLETION_RE.search(combined):
            return_confirmations.append(t)

    deliveries: list[dict[str, Any]] = []
    returns_and_claims: list[dict[str, Any]] = []
    school_digest: list[dict[str, Any]] = []
    travel_and_admin: list[dict[str, Any]] = []

    for t in deduped:
        subject = t["subject"]
        snippet = t["snippet"]
        sender = t["from"]
        combined = f"{subject} {snippet}"
        ts = float(t.get("timestamp") or 0.0)
        _, parsed_dt = _parse_ts(ts or t.get("date"), tz=current.tzinfo)

        # 1. School digest (latest 3 days)
        if _SCHOOL_DIGEST_RE.search(subject):
            if parsed_dt is None or parsed_dt >= school_cutoff:
                school_digest.append(t)
            continue

        # 2. Returns, refund watches, warranty & store complaints
        is_return_or_claim = bool(
            _RETURN_SENDER_RE.search(sender) or _RETURN_CLAIM_RE.search(combined)
        )
        if is_return_or_claim:
            # Skip if this email itself is solely a completed return confirmation (already in completionSignals)
            # or if a newer return drop-off confirmation exists for the exact same item (except Refund watches)
            is_refund_watch = bool(re.search(r"\brefund\s+on\s+order\b|\brückerstattung\b|\berstattung\b", combined, re.IGNORECASE))
            if not is_refund_watch and _RETURN_COMPLETION_RE.search(combined):
                continue
            superseded_by_dropoff = False
            if not is_refund_watch:
                for conf in return_confirmations:
                    if float(conf.get("timestamp") or 0.0) >= ts and _matches_same_item(
                        subject, snippet, conf["subject"], conf["snippet"]
                    ):
                        superseded_by_dropoff = True
                        break
            if not superseded_by_dropoff:
                returns_and_claims.append(t)
            continue

        # 3. Active deliveries (last 2 days, excluding already-delivered items)
        if _DELIVERY_ACTIVE_RE.search(combined) and not _DELIVERED_RE.search(combined):
            if parsed_dt is None or parsed_dt >= delivery_cutoff:
                already_delivered = False
                for conf in delivered_confirmations:
                    if float(conf.get("timestamp") or 0.0) >= ts and _matches_same_item(
                        subject, snippet, conf["subject"], conf["snippet"]
                    ):
                        already_delivered = True
                        break
                if not already_delivered:
                    deliveries.append(t)
            continue

        # 4. Travel & admin reminders/expiries
        if _TRAVEL_ADMIN_RE.search(combined):
            travel_and_admin.append(t)

    return {
        "deliveries": deliveries[:10],
        "returnsAndClaims": returns_and_claims[:12],
        "schoolDigest": school_digest[:5],
        "travelAndAdmin": travel_and_admin[:12],
        "completionSignals": completion_signals[:20],
        "recentEmails": deduped[:40],
    }


def extract_unchecked_checklist_items(text: str, *, limit: int = MAX_UNCHECKED_PER_NOTE) -> list[str]:
    """Extract only unchecked checklist lines (`- [ ]` or `☐`) from note plaintext."""
    if not text:
        return []
    out: list[str] = []
    for raw_line in text.splitlines():
        m = _UNCHECKED_LINE_RE.match(raw_line)
        if not m:
            continue
        cleaned = home_vetting.sanitize_text(m.group(1), limit=140)
        if cleaned:
            out.append(cleaned)
            if len(out) >= limit:
                break
    return out


def render_notes_jxa(cutoff_ms: int, skip_json: str, max_notes: int) -> str:
    """Render the Notes JXA that bulk-fetches `modificationDate` per folder in one Apple Event.

    Calling `note.modificationDate()` on every note costs one Apple Event per note (~35 s for
    ~300 notes), so the script reads `folder.notes.modificationDate()` as a single array and only
    touches individual notes (name, plaintext) that fall inside the cutoff window.
    """
    return (
        'const app = Application("Notes");\n'
        f"const cutoff = {int(cutoff_ms)};\n"
        f"const skip = new Set({skip_json});\n"
        "const out = [];\n"
        "for (const acct of app.accounts()) {\n"
        "  const folders = acct.folders;\n"
        "  const names = folders.name();\n"
        "  for (let fi = 0; fi < names.length; fi++) {\n"
        "    const fname = String(names[fi] || '');\n"
        "    if (skip.has(fname)) continue;\n"
        "    const notes = folders[fi].notes;\n"
        "    const mods = notes.modificationDate();\n"
        "    for (let i = 0; i < mods.length; i++) {\n"
        "      const mod = mods[i];\n"
        "      if (!mod || mod.getTime() < cutoff) continue;\n"
        "      const note = notes[i];\n"
        "      out.push({\n"
        "        folder: fname,\n"
        "        title: String(note.name() || ''),\n"
        "        modifiedAt: mod.toISOString(),\n"
        "        modifiedMs: mod.getTime(),\n"
        "        plaintext: String(note.plaintext() || ''),\n"
        "      });\n"
        "    }\n"
        "  }\n"
        "}\n"
        "out.sort((a, b) => b.modifiedMs - a.modifiedMs);\n"
        f"JSON.stringify(out.slice(0, {int(max_notes) * 2}));\n"
    )


def fetch_recent_apple_notes(
    now_dt: dt.datetime | None = None,
    *,
    timeout: float = NOTES_TIMEOUT_SEC,
    skip_folders: frozenset[str] = SKIP_NOTE_FOLDERS,
    max_notes: int = MAX_NOTES,
) -> list[dict[str, Any]]:
    """Fetch recent Apple Notes (last 7 days) via one killable bulk JXA osascript call (fail-safe `[]`)."""
    current = now_dt or _local_now()
    if current.tzinfo is None:
        current = current.astimezone()
    cutoff_ms = int((current - dt.timedelta(days=NOTES_WINDOW_DAYS)).timestamp() * 1000)
    skip_json = json.dumps(sorted(skip_folders))
    jxa = render_notes_jxa(cutoff_ms, skip_json, max_notes)
    proc = _run_killable(["/usr/bin/osascript", "-l", "JavaScript", "-e", jxa], timeout=timeout)
    if proc.timed_out:
        _warn(f"WARN: apple notes source timed out after {float(timeout):.1f}s; using empty notes")
        return []
    if proc.returncode != 0:
        return []
    raw_out = (proc.stdout or "").strip()
    if not raw_out:
        return []
    try:
        parsed = json.loads(raw_out)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []

    notes: list[dict[str, Any]] = []
    for row in parsed:
        if not isinstance(row, dict):
            continue
        folder = home_vetting.sanitize_text(row.get("folder") or "", limit=60)
        if not folder or folder in skip_folders:
            continue
        title = home_vetting.sanitize_text(row.get("title") or "", limit=120)
        if not title:
            continue
        modified_at = home_vetting.sanitize_text(row.get("modifiedAt") or "", limit=40)
        unchecked = extract_unchecked_checklist_items(str(row.get("plaintext") or ""))
        notes.append({
            "folder": folder,
            "title": title,
            "modifiedAt": modified_at,
            "uncheckedItems": unchecked,
        })
        if len(notes) >= max_notes:
            break
    return notes


def fetch_personal_calendar_events(
    now_dt: dt.datetime | None = None,
    *,
    db_path: Path | None = None,
    days_ahead: int = CALENDAR_WINDOW_DAYS,
    max_events: int = MAX_CALENDAR_EVENTS,
    timeout: float | None = None,
) -> list[dict[str, Any]]:
    """Read upcoming personal Calendar.sqlitedb events in a killable child (fail-safe `[]`).

    The read is bounded by `timeout` seconds (default `config.PERSONAL_CALENDAR_READ_TIMEOUT`).
    On timeout or error one WARN line is printed to stderr and `[]` is returned so the caller
    falls back to `preserve_cached_calendar_events`.
    """
    current = now_dt or _local_now()
    if current.tzinfo is None:
        current = current.astimezone()
    target = db_path or config.PERSONAL_CALENDAR_DB
    deadline = config.PERSONAL_CALENDAR_READ_TIMEOUT if timeout is None else float(timeout)
    try:
        events, err = home_snapshot.read_personal_calendar_events_sync(
            target,
            current,
            days_ahead=days_ahead,
            timeout=deadline,
        )
    except Exception as exc:
        events, err = None, type(exc).__name__
    if not isinstance(events, list):
        detail = f"timed out after {deadline:.1f}s" if err == "timeout" else f"failed ({err or 'unknown'})"
        _warn(
            f"WARN: personal calendar source {target.name} {detail}; using cached events "
            "(TCC/AppData approval pending?)"
        )
        return []

    sanitized: list[dict[str, Any]] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        summary = home_vetting.sanitize_text(ev.get("summary") or "", limit=110)
        if not summary:
            continue
        sanitized.append({
            "uuid": home_vetting.sanitize_text(ev.get("uuid") or "", limit=80),
            "calendar": home_vetting.sanitize_text(ev.get("calendar") or "Calendar", limit=40),
            "summary": summary,
            "description": home_vetting.sanitize_text(ev.get("description") or "", limit=200),
            "date": home_vetting.sanitize_text(ev.get("date") or "", limit=16),
            **({"endDate": home_vetting.sanitize_text(ev["endDate"], limit=16)} if ev.get("endDate") else {}),
            "startAt": home_vetting.sanitize_text(ev.get("startAt") or "", limit=40),
            "startTimestamp": round(float(ev.get("startTimestamp") or 0.0), 3),
            "allDay": bool(ev.get("allDay")),
        })
        if len(sanitized) >= max_events:
            break
    return sanitized


def preserve_cached_calendar_events(
    cache_path: Path,
    now_dt: dt.datetime | None = None,
    *,
    max_age_hours: float = CALENDAR_CACHE_MAX_AGE_HOURS,
) -> tuple[list[dict[str, Any]], str | None]:
    """Read existing personal-cache.json and return cached calendarEvents if fresher than max_age_hours."""
    if not cache_path.is_file():
        return [], None
    current = now_dt or _local_now()
    if current.tzinfo is None:
        current = current.astimezone()
    try:
        existing = json.loads(cache_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return [], None
    if not isinstance(existing, dict):
        return [], None
    raw_events = existing.get("calendarEvents")
    if not isinstance(raw_events, list) or not raw_events:
        return [], None
    ts_str = str(existing.get("calendarUpdatedAt") or existing.get("updatedAt") or "").strip()
    _, parsed_dt = _parse_ts(ts_str, tz=current.tzinfo)
    if parsed_dt is None:
        return [], None
    age_seconds = current.timestamp() - parsed_dt.timestamp()
    if age_seconds < -300 or age_seconds > max_age_hours * 3600.0:
        return [], None
    preserved = [ev for ev in raw_events if isinstance(ev, dict)][:MAX_CALENDAR_EVENTS]
    return preserved, parsed_dt.isoformat(timespec="seconds")


def build_personal_cache_payload(
    gmail_raw: dict[str, Any],
    notes: list[dict[str, Any]],
    *,
    calendar_events: list[dict[str, Any]] | None = None,
    calendar_updated_at: str | None = None,
    now_dt: dt.datetime | None = None,
) -> dict[str, Any]:
    """Assemble the sanitized personal-cache.json payload."""
    current = now_dt or _local_now()
    if current.tzinfo is None:
        current = current.astimezone()
    accounts = gmail_raw.get("accounts") if isinstance(gmail_raw.get("accounts"), dict) else {}
    threads = gmail_raw.get("threads") if isinstance(gmail_raw.get("threads"), list) else []
    classified = classify_personal_emails(threads, now_dt=current)
    clean_notes = notes[:MAX_NOTES] if isinstance(notes, list) else []
    clean_calendar = (
        [ev for ev in calendar_events if isinstance(ev, dict)][:MAX_CALENDAR_EVENTS]
        if isinstance(calendar_events, list)
        else []
    )
    now_iso = current.isoformat(timespec="seconds")
    resolved_cal_updated = calendar_updated_at or (now_iso if clean_calendar else "")
    payload: dict[str, Any] = {
        "version": CACHE_VERSION,
        "updatedAt": now_iso,
        "source": CACHE_SOURCE,
        "accounts": accounts,
        "counts": {
            "threads": len(classified["recentEmails"]),
            "deliveries": len(classified["deliveries"]),
            "returnsAndClaims": len(classified["returnsAndClaims"]),
            "schoolDigest": len(classified["schoolDigest"]),
            "travelAndAdmin": len(classified["travelAndAdmin"]),
            "completionSignals": len(classified["completionSignals"]),
            "notes": len(clean_notes),
            "calendarEvents": len(clean_calendar),
        },
        "deliveries": classified["deliveries"],
        "returnsAndClaims": classified["returnsAndClaims"],
        "schoolDigest": classified["schoolDigest"],
        "travelAndAdmin": classified["travelAndAdmin"],
        "completionSignals": classified["completionSignals"],
        "recentEmails": classified["recentEmails"],
        "notes": clean_notes,
        "calendarEvents": clean_calendar,
    }
    if resolved_cal_updated:
        payload["calendarUpdatedAt"] = resolved_cal_updated
    return payload


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write JSON with `0o600` permissions."""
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


def _refresh_home_snapshot(
    cache_output: Path,
    snapshot_output: Path,
    *,
    vetting_output: Path | None = None,
    skip_live_calendar: bool = False,
) -> None:
    """Rebuild home-snapshot.json from the fresh cache.

    With `skip_live_calendar`, the snapshot's personalCalendar source is pointed at a path
    that does not exist so it serves the cached events instead of re-probing a Calendar.sqlitedb
    that just timed out.
    """
    prev_cache_path = config.PERSONAL_CACHE_PATH
    prev_vetting_path = config.HOME_VETTING_FILE
    prev_calendar_db = config.PERSONAL_CALENDAR_DB
    try:
        if cache_output != prev_cache_path:
            config.PERSONAL_CACHE_PATH = cache_output
        if vetting_output is not None and vetting_output != prev_vetting_path:
            config.HOME_VETTING_FILE = vetting_output
        if skip_live_calendar:
            config.PERSONAL_CALENDAR_DB = cache_output.parent / ".calendar-unavailable.sqlitedb"
        asyncio.run(home_snapshot.collect_and_save(snapshot_output))
    finally:
        config.PERSONAL_CACHE_PATH = prev_cache_path
        config.HOME_VETTING_FILE = prev_vetting_path
        config.PERSONAL_CALENDAR_DB = prev_calendar_db


def _start_budget_watchdog(total: float, state: dict[str, Any]) -> threading.Timer:
    """Arm a last-resort timer that hard-exits the process when the run budget is spent.

    A thread blocked in a TCC-held `open()` cannot be interrupted, so the only guaranteed
    way to finish before bb's 120 s kill is `os._exit`. Exits 0 when the personal cache was
    already written (the run degraded but produced data), otherwise 1.
    """

    def _expire() -> None:
        _warn(
            f"WARN: feeder run budget {total:.0f}s exhausted during {state.get('stage') or 'run'}; exiting"
        )
        try:
            sys.stdout.flush()
        except (OSError, ValueError):
            pass
        os._exit(0 if state.get("cache_written") else 1)

    timer = threading.Timer(max(1.0, float(total)), _expire)
    timer.daemon = True
    timer.start()
    return timer


def _source_timeout(budget: RunBudget, wanted: float, label: str) -> float | None:
    """Return a budget-clamped timeout for a source, or None (with a WARN) when no budget is left."""
    allowed = budget.source_timeout(wanted)
    if allowed < MIN_SOURCE_TIMEOUT_SEC:
        _warn(f"WARN: run budget exhausted; skipping {label} source")
        return None
    return allowed


def _run_vetting_pass(
    *,
    cache_output: Path,
    vetting_output: Path,
    force_vet: bool = False,
) -> dict[str, Any]:
    prev_cache_path = config.PERSONAL_CACHE_PATH
    try:
        if cache_output != prev_cache_path:
            config.PERSONAL_CACHE_PATH = cache_output
        return asyncio.run(
            home_vetting.vet_home_snapshot(
                now_dt=_local_now(),
                vetting_path=vetting_output,
                personal_cache_path=cache_output,
                force=force_vet,
            )
        )
    finally:
        config.PERSONAL_CACHE_PATH = prev_cache_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Zero-token Personal cache feeder (Gmail + Apple Notes) for Aside Relay.",
    )
    parser.add_argument(
        "--output",
        type=lambda value: Path(value).expanduser(),
        default=config.PERSONAL_CACHE_PATH,
        help="Destination personal-cache.json path.",
    )
    parser.add_argument(
        "--snapshot-output",
        type=lambda value: Path(value).expanduser(),
        default=config.HOME_SNAPSHOT_FILE,
        help="Destination home-snapshot.json path to refresh immediately.",
    )
    parser.add_argument(
        "--vetting-output",
        type=lambda value: Path(value).expanduser(),
        default=config.HOME_VETTING_FILE,
        help="Destination home-vetting.json path for Vertex AI vetting.",
    )
    parser.add_argument(
        "--proactive-output",
        type=lambda value: Path(value).expanduser(),
        default=config.HOME_PROACTIVE_FILE,
        help="Destination home-proactive.json path.",
    )
    parser.add_argument(
        "--no-vet",
        action="store_true",
        help="Skip Vertex AI vetting and proactive generation.",
    )
    parser.add_argument(
        "--force-vet",
        "--force",
        action="store_true",
        help="Force fresh Vertex AI vetting and proactive generation.",
    )
    parser.add_argument(
        "--no-snapshot",
        action="store_true",
        help="Skip refreshing home-snapshot.json after writing the personal cache.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Collect and build the personal cache payload without writing files.",
    )
    parser.add_argument(
        "--stdout",
        action="store_true",
        help="Print the built personal cache JSON to stdout.",
    )
    parser.add_argument(
        "--gmail-timeout",
        type=float,
        default=GMAIL_TIMEOUT_SEC,
        help="Timeout in seconds for the batched `aside repl` Gmail call.",
    )
    parser.add_argument(
        "--notes-timeout",
        type=float,
        default=NOTES_TIMEOUT_SEC,
        help="Timeout in seconds for Apple Notes osascript.",
    )
    parser.add_argument(
        "--calendar-timeout",
        type=float,
        default=config.PERSONAL_CALENDAR_READ_TIMEOUT,
        help="Hard deadline in seconds for the killable Calendar.sqlitedb read.",
    )
    parser.add_argument(
        "--budget",
        type=float,
        default=RUN_BUDGET_SEC,
        help="Total run budget in seconds (keep below the 120 s bb automation timeout).",
    )
    args = parser.parse_args(argv)

    budget = RunBudget(args.budget)
    state: dict[str, Any] = {"stage": "collect", "cache_written": False}
    watchdog = _start_budget_watchdog(budget.total, state)
    try:
        return _run(args, budget, state)
    finally:
        watchdog.cancel()


def _run(args: argparse.Namespace, budget: RunBudget, state: dict[str, Any]) -> int:
    """Collect sources within `budget`, write the cache, then vet and refresh the snapshot."""
    now_dt = _local_now()
    state["stage"] = "gmail"
    gmail_timeout = _source_timeout(budget, args.gmail_timeout, "personal gmail")
    if not TARGET_ACCOUNTS:
        print("SKIP: Gmail (no personalEmails in the profile)", file=sys.stderr)
        gmail_raw = {}
    else:
        gmail_raw = fetch_personal_gmail(timeout=gmail_timeout) if gmail_timeout is not None else {}
    state["stage"] = "notes"
    notes_timeout = _source_timeout(budget, args.notes_timeout, "apple notes")
    notes = (
        fetch_recent_apple_notes(now_dt=now_dt, timeout=notes_timeout)
        if notes_timeout is not None
        else []
    )
    state["stage"] = "calendar"
    calendar_timeout = _source_timeout(budget, args.calendar_timeout, "personal calendar")
    calendar_events = (
        fetch_personal_calendar_events(now_dt=now_dt, timeout=calendar_timeout)
        if calendar_timeout is not None
        else []
    )
    live_calendar_ok = bool(calendar_events)
    calendar_updated_at: str | None = None
    if not calendar_events:
        calendar_events, calendar_updated_at = preserve_cached_calendar_events(
            args.output,
            now_dt=now_dt,
        )
    payload = build_personal_cache_payload(
        gmail_raw,
        notes,
        calendar_events=calendar_events,
        calendar_updated_at=calendar_updated_at,
        now_dt=now_dt,
    )

    if args.stdout:
        print(json.dumps(payload, ensure_ascii=False, indent=2))

    if args.dry_run:
        if not args.stdout:
            c = payload["counts"]
            print(
                f"DRY-RUN: threads={c['threads']} deliveries={c['deliveries']} "
                f"returnsAndClaims={c['returnsAndClaims']} travelAndAdmin={c['travelAndAdmin']} "
                f"completionSignals={c['completionSignals']} notes={c['notes']} "
                f"calendarEvents={c['calendarEvents']}"
            )
        return 0

    state["stage"] = "cache write"
    try:
        write_json_atomic(args.output, payload)
    except OSError as exc:
        print(f"ERROR: could not write personal cache file: {type(exc).__name__}", file=sys.stderr)
        return 1
    state["cache_written"] = True

    run_vet = not args.no_vet and budget.remaining() > budget.reserve
    if args.no_vet:
        _warn("SKIP: home vetting and proactive generation (--no-vet)")
    elif not run_vet:
        _warn(f"WARN: run budget low ({budget.remaining():.0f}s left); skipping home vetting and proactive generation")
    else:
        state["stage"] = "home vetting"
        try:
            vet_result = _run_vetting_pass(
                cache_output=args.output,
                vetting_output=args.vetting_output,
                force_vet=args.force_vet,
            )
            if not vet_result.get("ok"):
                print(
                    f"WARN: home vetting failed: {vet_result.get('error') or 'unknown error'}",
                    file=sys.stderr,
                )
        except Exception as exc:
            print(f"WARN: home vetting failed: {type(exc).__name__}", file=sys.stderr)

    if not args.no_snapshot:
        state["stage"] = "home snapshot refresh"
        try:
            _refresh_home_snapshot(
                args.output,
                args.snapshot_output,
                vetting_output=args.vetting_output,
                skip_live_calendar=not live_calendar_ok,
            )
        except Exception as exc:
            print(f"ERROR: home snapshot refresh failed: {type(exc).__name__}", file=sys.stderr)
            return 1

    if run_vet:
        if budget.remaining() > budget.reserve:
            state["stage"] = "home proactive generation"
            home_proactive.run_offline_pass(
                output=args.proactive_output, snapshot_path=args.snapshot_output, force=args.force_vet,
            )
        else:
            _warn(f"WARN: run budget low ({budget.remaining():.0f}s left); skipping home proactive generation")

    c = payload["counts"]
    print(
        f"OK: personal-cache updated (accounts={len(payload['accounts'])}, "
        f"deliveries={c['deliveries']}, returnsAndClaims={c['returnsAndClaims']}, "
        f"travelAndAdmin={c['travelAndAdmin']}, completionSignals={c['completionSignals']}, "
        f"notes={c['notes']}, calendarEvents={c['calendarEvents']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
