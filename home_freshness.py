"""Zero-token freshness rules for the Work "Needs you" list.

Every Work item is a lead taken from a source that ages: the Slack sweep ledger
is written once and then sits for days, meeting transcripts are extracted once,
and labels like "Re-check Mon" are relative to the day they were written. These
rules re-check each lead against the newest local copy of its live source and
drop it (or re-label it) before it reaches the phone or the LLM vetting pass:

a) The counterparty moved after the ledger entry: a newer Slack message from
   that person on the same topic (or in the referenced thread), a newer Jira
   comment by someone other than the user, or every referenced ticket is closed.
b) A date or relative label lies in the past: weekday-only labels are resolved
   against the day they were written and rendered as absolute dates.
c) A meeting-extracted item with no date is older than the current working day
   and no meeting today repeated it.

Rule d (finished Aside chats) lives in `collect_aside_pending` and the web
client: only chats waiting on the user's input or approval count.

Everything here is pure and deterministic: no network, no model calls.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Any, Callable, Iterable

import user_profile

# First names that mean the user (profile "user.name" and "user.aliases"), lower-case.
SELF_NAMES: frozenset[str] = frozenset(
    name for name in (
        (user_profile.user_name("").split(" ", 1)[0]).lower(),
        *(alias.lower() for alias in user_profile.strings("user", "aliases")),
    ) if name
)
# Ticket keys such as ABC-123, for the prefixes in profile "work.ticketPrefixes".
TICKET_PREFIXES: tuple[str, ...] = tuple(p.upper() for p in user_profile.strings("work", "ticketPrefixes"))
TICKET_KEY_PATTERN = rf"\b(?:{user_profile.term_alternation(TICKET_PREFIXES)})-\d+\b"

JIRA_DONE_STATUSES = frozenset({
    "closed", "done", "resolved", "live", "cancelled", "canceled", "released", "won't do", "wont do",
})

_WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
# A weekday with no day-of-month after it ("Mon", "Re-check Monday"); "Thu 17 Dec" is absolute.
_BARE_WEEKDAY_RE = re.compile(
    r"\b(mon|tue|wed|thu|fri|sat|sun)(?:day|sday|nesday|rsday|urday)?\b(?!\s*\d{1,2}\s+[A-Za-z]{3})",
    re.IGNORECASE,
)
_RELATIVE_WORD_RE = re.compile(
    r"\b(?:today|tonight|tomorrow|yesterday|this\s+week|next\s+week|last\s+week|eod)\b",
    re.IGNORECASE,
)
_DAY_MONTH_RE = re.compile(r"\b(\d{1,2})\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b", re.IGNORECASE)
_RECHECK_RE = re.compile(
    r"^re-?check\s+(mon|tue|wed|thu|fri|sat|sun)[a-z]*(?:\s+(\d{1,2}\s+[A-Za-z]{3}))?\s*$",
    re.IGNORECASE,
)
# Slack refs written into ledger lines: "C000TEST1 thread 1796208715.000100", "D000TEST1"
LEDGER_THREAD_REF_RE = re.compile(r"\b([CDG][A-Z0-9]{8,})\b(?:\s+thread)?\s+(\d{10}\.\d{6})\b")
LEDGER_CHANNEL_REF_RE = re.compile(r"\b([CDG][A-Z0-9]{8,})\b")
# Topic words too generic to prove two texts are about the same thing.
_GENERIC_TOPIC_TOKENS = frozenset({
    "review", "check", "ticket", "tickets", "update", "status", "comment", "comments", "message",
    "today", "tomorrow", "week", "said", "promised", "seen", "far", "still", "asked", "nudged",
    "re-check", "recheck", "follow-up", "followup", "details", "eod", "work", "team", "please",
    "jira", "slack", "done", "open", "backlog", "ready", "closed", "live", "since",
}) | SELF_NAMES
UNDATED_MEETING_TIMELINES = frozenset({"open", "transcript", ""})


def _short_date(d: dt.date) -> str:
    return f"{d.day} {d.strftime('%b')}"


def parse_day_month(text: str, anchor: dt.date) -> dt.date | None:
    """Parse "14 Dec" into the date nearest to `anchor` (handles the Dec/Jan wrap)."""
    m = _DAY_MONTH_RE.search(text or "")
    if not m:
        return None
    month = _MONTHS.get(m.group(2).lower()[:3])
    if not month:
        return None
    best: dt.date | None = None
    for year in (anchor.year - 1, anchor.year, anchor.year + 1):
        try:
            cand = dt.date(year, month, int(m.group(1)))
        except ValueError:
            continue
        if best is None or abs((cand - anchor).days) < abs((best - anchor).days):
            best = cand
    return best


def next_weekday_after(anchor: dt.date, weekday: int) -> dt.date:
    """The first `weekday` strictly after `anchor` ("re-check Mon" written on a Monday means next Monday)."""
    delta = (weekday - anchor.weekday()) % 7
    return anchor + dt.timedelta(days=delta or 7)


def has_relative_day_label(text: Any) -> bool:
    """True when a label only makes sense on the day it was written ("Re-check Mon", "Tomorrow")."""
    raw = str(text or "")
    return bool(_BARE_WEEKDAY_RE.search(raw) or _RELATIVE_WORD_RE.search(raw))


def resolve_recheck_timing(timing: str, written_on: dt.date | None, today: dt.date) -> str:
    """Turn a ledger "Re-check Mon" into an absolute label that cannot go stale.

    Past: "Re-check since 14 Dec". Today: "Re-check today". Future: "Re-check Thu 17 Dec".
    Labels that are not re-check labels come back unchanged.
    """
    m = _RECHECK_RE.match((timing or "").strip())
    if not m:
        return timing
    anchor = written_on or today
    target = parse_day_month(m.group(2) or "", anchor) if m.group(2) else None
    if target is None:
        target = next_weekday_after(anchor, _WEEKDAYS[m.group(1).lower()[:3]])
    if target < today:
        return f"Re-check since {_short_date(target)}"
    if target == today:
        return "Re-check today"
    return f"Re-check {target.strftime('%a')} {_short_date(target)}"


def meta_is_stale(meta: Any, *, written_on: dt.date | None, today: dt.date) -> bool:
    """An editorial meta (from the LLM pass) is stale when it is relative or names a past date
    that is not labelled as past ("Due 15 Dec" on 16 Dec), or when it was written on an earlier day
    and says today/tomorrow."""
    text = str(meta or "").strip()
    if not text:
        return False
    if _BARE_WEEKDAY_RE.search(text):
        return True
    if _RELATIVE_WORD_RE.search(text) and (written_on is None or written_on != today):
        return True
    when = parse_day_month(text, today)
    if when is not None and when < today and not re.search(r"\b(?:since|overdue|from|promised|asked|nudged)\b", text, re.IGNORECASE):
        return True
    return False


def ledger_refs(raw_text: str) -> tuple[set[tuple[str, str]], set[str]]:
    """Slack (channel, thread_ts) pairs and bare channel ids referenced by a ledger line."""
    threads = {(m.group(1), m.group(2)) for m in LEDGER_THREAD_REF_RE.finditer(raw_text or "")}
    channels = {m.group(1) for m in LEDGER_CHANNEL_REF_RE.finditer(raw_text or "")}
    return threads, channels


def _msg_epoch(msg: dict[str, Any]) -> float | None:
    try:
        return float(str(msg.get("ts") or "").strip())
    except ValueError:
        return None


def _topic_tokens(text: str, tokenize: Callable[[str], set[str]]) -> set[str]:
    return {t for t in tokenize(text) if t not in _GENERIC_TOPIC_TOKENS}


def counterparty_update(
    item: dict[str, Any],
    *,
    person_key: str,
    baseline_epoch: float | None,
    inbound: Iterable[dict[str, Any]],
    jira: dict[str, dict[str, Any]],
    tickets: set[str],
    tokenize: Callable[[str], set[str]],
    normalize_person: Callable[[str], str],
    tz: dt.tzinfo | None = None,
    self_names: frozenset[str] | None = None,
) -> dict[str, str] | None:
    """Rule a: return an expiry reason when the live source moved past the ledger entry."""
    if self_names is None:
        self_names = SELF_NAMES
    # Every referenced ticket closed: nothing left to wait for.
    known = [jira.get(t) for t in tickets if isinstance(jira.get(t), dict)]
    if tickets and len(known) == len(tickets) and all(
        str(info.get("status") or "").strip().lower() in JIRA_DONE_STATUSES for info in known
    ):
        first = sorted(tickets)[0]
        info = jira[first]
        return {
            "rule": "source-closed",
            "reason": f"Jira {first} is {info.get('status')}",
            "evidence": f"Jira {first}: {info.get('status')} ({info.get('updated') or '?'})",
        }
    if baseline_epoch is None:
        return None
    baseline_day = dt.datetime.fromtimestamp(baseline_epoch, tz=tz).date()

    # A Jira comment by anyone but the user after the ledger entry answers "no comments yet".
    for ticket in sorted(tickets):
        info = jira.get(ticket)
        if not isinstance(info, dict):
            continue
        last = info.get("lastComment")
        if not isinstance(last, dict):
            continue
        author = str(last.get("author") or "").strip()
        created = str(last.get("created") or "")[:10]
        try:
            created_day = dt.date.fromisoformat(created)
        except ValueError:
            continue
        if created_day < baseline_day or not author:
            continue
        if normalize_person(author).lower() in self_names:
            continue
        return {
            "rule": "counterparty-replied",
            "reason": f"{author} commented on {ticket} on {_short_date(created_day)}",
            "evidence": f"Jira {ticket} comment {created}",
        }

    raw_text = f"{item.get('summary') or ''} {item.get('_rawText') or ''}"
    item_topic = _topic_tokens(raw_text, tokenize)
    thread_refs, _ = ledger_refs(str(item.get("_rawText") or ""))
    for msg in inbound:
        if not isinstance(msg, dict):
            continue
        epoch = _msg_epoch(msg)
        if epoch is None or epoch <= baseline_epoch:
            continue
        author = normalize_person(str(msg.get("author") or "")).lower()
        if not author or author != person_key or author in self_names:
            continue
        text = str(msg.get("text") or "")
        channel = str(msg.get("channel_id") or "")
        thread_ts = str(msg.get("threadTs") or "")
        # A reply inside the thread the ledger points at counts on its own; a bare channel ref does not,
        # because a later chat in the same DM may be about anything.
        same_thread = bool(thread_ts) and (channel, thread_ts) in thread_refs
        shared_tickets = tickets & {t.upper() for t in re.findall(TICKET_KEY_PATTERN, text, re.IGNORECASE)}
        shared_topic = item_topic & _topic_tokens(text, tokenize)
        if not (same_thread or shared_tickets or shared_topic):
            continue
        when = dt.datetime.fromtimestamp(epoch, tz=tz)
        where = "the thread" if same_thread else (str(msg.get("channel") or "Slack"))
        snippet = re.sub(r"\s+", " ", text).strip()
        if len(snippet) > 90:
            snippet = snippet[:89].rstrip() + "…"
        return {
            "rule": "counterparty-replied",
            "reason": f"{msg.get('author')} wrote in {where} on {_short_date(when.date())} {when.strftime('%H:%M')}: \"{snippet}\"",
            "evidence": f"Slack {channel} {msg.get('ts')}",
        }
    return None


def jira_moved_label(tickets: set[str], jira: dict[str, dict[str, Any]], baseline_day: dt.date | None) -> str:
    """Rule a, weaker form: the ticket changed after the ledger entry but nobody else commented."""
    if baseline_day is None:
        return ""
    for ticket in sorted(tickets):
        info = jira.get(ticket)
        if not isinstance(info, dict):
            continue
        try:
            updated = dt.date.fromisoformat(str(info.get("updated") or "")[:10])
        except ValueError:
            continue
        if updated > baseline_day:
            return f"{ticket} moved {_short_date(updated)}"
    return ""


def is_undated_meeting_item(item: dict[str, Any]) -> bool:
    item_id = str(item.get("id") or "")
    if not item_id.startswith(("hex-meet:", "hex-you:")):
        return False
    kind = str(item.get("timelineKind") or "").strip().lower()
    timeline = str(item.get("timeline") or "").strip().lower()
    return kind == "transcript" or (kind == "timeline" and timeline in UNDATED_MEETING_TIMELINES)


def aged_meeting_item(
    item: dict[str, Any],
    *,
    today: dt.date,
    todays_items: Iterable[dict[str, Any]],
    tokenize: Callable[[str], set[str]],
) -> dict[str, str] | None:
    """Rule c: an undated meeting item from before today, not repeated by any meeting today."""
    if not is_undated_meeting_item(item):
        return None
    item_date = item.get("_itemDate")
    if not isinstance(item_date, dt.date) or item_date >= today:
        return None
    topic = _topic_tokens(str(item.get("title") or ""), tokenize)
    for other in todays_items:
        if other is item or not isinstance(other, dict):
            continue
        other_date = other.get("_itemDate")
        if not isinstance(other_date, dt.date) or other_date < today:
            continue
        if len(topic & _topic_tokens(str(other.get("title") or ""), tokenize)) >= 2:
            return None
    meeting = str(item.get("_meetingTitle") or item.get("source") or "meeting").strip()
    return {
        "rule": "meeting-aged",
        "reason": f"Undated item from {meeting} ({_short_date(item_date)}); no meeting today repeated it",
        "evidence": f"meeting {item_date.isoformat()}",
    }
