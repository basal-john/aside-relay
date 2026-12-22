"""Zero-token live home snapshot collector, cache, and HTTP routes.

Collects local non-coding leadership and personal state at 0 LLM tokens from:
  1. Slack sweep ledger (~/.local/state/slack-sweep/ledger.md)
  2. Optional cached Slack sweep JSON (~/.local/state/aside-relay/slack-sweep-cache.json)
  3. Hex meeting action reports (~/.local/share/hex/action-reports/*.md)
  4. Recent Hex meeting transcripts (~/Documents/Hex Meetings/*.md)
  5. 1:1 automation state (config.ONE_ON_ONE_STATE_FILE)
  6. Apple Reminders via remindctl (overdue, today, upcoming week)
  7. The user's brief log (config.BASAL_BRIEF_FILE) for 14-day completion cross-checking
  8. Active/pending Aside sessions & paused follow-up queue

PR review details are intentionally excluded everywhere so Aside focuses 100%
on the user's non-coding leadership work (follow-ups, commitments & timelines,
Slack actions, and 1:1 preparations).

All disk I/O runs off the asyncio event loop via asyncio.to_thread, and all CLI
probes run as bounded async subprocesses so the bridge event loop never blocks.

Names, accounts, ticket prefixes and work/personal vocabularies come from the local
personal profile (user_profile.py, profile.example.json); only generic words live here.
"""
from __future__ import annotations

import asyncio
import contextlib
from contextlib import closing
import datetime as dt
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

import config
from home_time import local_now as _local_now, parse_iso as _parse_iso
import compass
import work_away
import home_freshness
import home_proactive
import home_vetting
import user_profile

log = logging.getLogger("aside-relay.home_snapshot")

SNAPSHOT_VERSION = 6  # all-day events are occurrences, not one action per covered day
DISMISSED_VERSION = 1
VALID_SCOPES = ("work", "personal")

WORK_BUCKET_DISPLAY_LIMIT = 12
WORK_BUCKET_STORED_LIMIT = 24
WORK_BUCKET_UNVETTED_LIMIT = 50
DAILY_OTHER_MAX_WORKING_DAYS = 3

_LEGACY_LEDGER_ID_RE = re.compile(r"^ledger:(?:wait|unv):\d+:([a-z0-9_-]+)$", re.IGNORECASE)


_UNICODE_PUNCT_TRANS = str.maketrans({
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2014": " ",
    "\u2013": " ",
    "\u00a0": " ",
})


def _norm_stable_part(value: Any) -> str:
    """Normalize a text field for deterministic ID/title matching (Unicode/punctuation/relative-age invariant)."""
    text = unicodedata.normalize("NFKC", str(value or "")).translate(_UNICODE_PUNCT_TRANS)
    text = re.sub(r"\s+", " ", text).strip().casefold()
    text = re.sub(r"\b\d+\s*(?:sec(?:ond)?|min(?:ute)?|hr|hour|day|wk|week)s?\s+ago\b", "", text)
    text = re.sub(r"\s+", " ", text).strip(" .,:;-–—")
    return text


def _stable_content_hash(*parts: Any) -> str:
    """Return a deterministic 10-char SHA-256 hex digest over normalized stable fields."""
    canonical = "|".join(_norm_stable_part(p) for p in parts)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:10]

def _alias_map(people: list[dict[str, Any]]) -> dict[str, str]:
    """Lower-case alias -> canonical name, in profile order (the name itself counts as an alias)."""
    out: dict[str, str] = {}
    for person in people:
        name = str(person.get("name") or "").strip()
        if not name:
            continue
        aliases = [str(a).strip().lower() for a in person.get("aliases") or [] if str(a).strip()]
        if name.lower() not in aliases:
            aliases.insert(0, name.lower())
        for alias in aliases:
            out.setdefault(alias, name)
    return out


# Profile "team.roster": the user's directs and manager ({"name", "role", "aliases"}).
_LEADERSHIP_ROSTER: tuple[tuple[str, str], ...] = tuple(
    (str(r["name"]).strip(), str(r.get("role") or "Direct").strip())
    for r in user_profile.records("team", "roster")
    if str(r.get("name") or "").strip()
)
# Roster aliases first, then other colleagues worth recognising (profile "team.people").
_PERSON_ALIASES: dict[str, str] = _alias_map(
    [*user_profile.records("team", "roster"), *user_profile.records("team", "people")]
)
# The user's own first names (never counted as another person).
_SELF_NAMES: frozenset[str] = home_freshness.SELF_NAMES
_MANAGER_NAMES: tuple[str, ...] = tuple(
    name.lower() for name, role in _LEADERSHIP_ROSTER if role.lower() == "manager"
)

# The 1:1 shown when no report or meeting names one: the first direct on the roster.
_DEFAULT_ONE_ON_ONE = next((name for name, role in _LEADERSHIP_ROSTER if role.lower() == "direct"), "")
# Trailing "(Aside)", "(<user>)", "(<partner>)", "(<user>/<partner>)" or "(Aside/<user>)" owner notes.
_USER_FIRST = user_profile.user_name("").split(" ", 1)[0]
_PARTNER = user_profile.text("family", "partner")
_OWNER_NOTE_RE = re.compile(
    r"\s*\((?:"
    + "|".join(
        re.escape(note)
        for note in ("Aside", _USER_FIRST, _PARTNER, f"{_USER_FIRST}/{_PARTNER}", f"Aside/{_USER_FIRST}")
        if note and not note.startswith("/") and not note.endswith("/")
    )
    + r"|Aside can [^)]+)\)\s*$",
    re.IGNORECASE,
)

_WORK_PEERS = user_profile.lower_set("team", "peers")
# Family and friends (profile "family"): a mention makes an item personal.
_PERSONAL_PEOPLE = frozenset(name.lower() for name in user_profile.family_names())
_WORK_REMINDER_LISTS = frozenset({"work", "office", "team", "work tasks"}) | user_profile.lower_set("work", "reminderLists")
_PERSONAL_REMINDER_LISTS = frozenset({
    "family", "grocery", "shopping", "relationships", "things to take", "books to read",
}) | user_profile.lower_set("personal", "reminderLists")

_WORK_URL_PATTERNS = user_profile.strings("work", "urlPatterns")
_WORK_URL_RE = re.compile(
    rf"(?:app\.notion\.com|{user_profile.term_alternation(_WORK_URL_PATTERNS)})",
    re.IGNORECASE,
)
_PERSONAL_URL_RE = re.compile(
    r"(?:mail\.google\.com|trakt\.tv|discord\.com|youtube\.com|"
    rf"{user_profile.term_alternation(user_profile.strings('personal', 'urlPatterns'))})",
    re.IGNORECASE,
)
_TICKET_KEY_PATTERN = home_freshness.TICKET_KEY_PATTERN
_WORK_STRONG_RE = re.compile(
    rf"(?:{_TICKET_KEY_PATTERN}|"
    r"\b(?:work\s+out-of-office|team\s+handover|shift-?left|testing\s+standard|"
    r"backlog\s+tickets?|1:1|1on1|one-on-one|"
    r"tech\s+management|management\s+weekly|sprint\s+(?:planning|review|retro(?:spective)?)|"
    r"all-?hands|town\s+hall|engineering\s+sync|"
    r"shout-?outs?|colleagues?|claim\s+hours|inbox\s+triage|"
    # Company, team, channel, repo and tool names (profile "work.terms").
    rf"{user_profile.term_alternation(user_profile.strings('work', 'terms'))})\b)",
    re.IGNORECASE,
)
_PERSONAL_TEXT_RE = re.compile(
    r"\b(?:gmail\.com|aside-relay|"
    r"h&m|warranty|trakt|jellyfin|discord|grocery|family|pill|klassenarbeit|"
    r"klassenfahrt|amazon\.de|sepa|banking\s+tan|"
    # Trips, own projects, banks and insurers (profile "personal.terms").
    rf"{user_profile.term_alternation(user_profile.strings('personal', 'terms'))})\b",
    re.IGNORECASE,
)

# Strict filter to strip pure PR-review noise from all Work lists.
# Repositories whose "<repo> #123" mentions are PR noise (profile "work.repos").
_WORK_REPOS = user_profile.term_alternation(user_profile.strings("work", "repos"))
_PR_URL_RE = re.compile(r"github\.com/[^/\s]+/[^/\s]+/pull/\d+", re.IGNORECASE)
_PR_NOISE_RE = re.compile(
    r"(?:"
    rf"#?(?:{user_profile.term_alternation(user_profile.strings('work', 'prReviewChannels'))})\b|"
    r"\bpr[-_\s]?reviews\b|"
    r"\breview\s+(?:this|my|our|the)\s+pr\b|"
    r"\bcode\s*owners?\s+review\b|"
    rf"\b(?:{_WORK_REPOS})\s*#\d+\b|"
    rf"\b(?:{_WORK_REPOS})\s+PRs?\b|"
    r"\bPR\s*#\d+\b|"
    r"\bPR\s+\d{4,6}\b|"
    r"\bREVIEW_REQUIRED\b|"
    r"\bPR\s+open\b|"
    r"\bPR\s+review(?:s|ed|ing)?\b|"
    r"\bpr-review-sweep\b|"
    r"\breview\s+of\s+\S+#\d+\b|"
    r"\bre-?review(?:ed|ing)?\b|"
    r"\binline\s+(?:review\s+)?comments?\s+on\b|"
    r"\bbare\s+approval\b|"
    r"\bapproved\s+(?:[\w'’]+\s+)?PR\b|"
    r"\bapproved\s+#\d+\b|"
    r"\bclosed\s+[^.\n]*\bPRs?\b|"
    r"\bmerge\s+(?:the\s+|his\s+|her\s+)?PRs?\b|"
    r"\bgive\s+the\s+PR\s+for\s+review\b|"
    r"\bremaining\s+PRs?\b|"
    r"\brenovate\s+PRs?\b|"
    r"\bQE_REVIEWER_DRY_RUN\b|"
    r"\breviewer\s+job\s+on\s+#\d+\b|"
    r"\baddress(?:ed|ing)?\s+(?:the\s+)?(?:last\s+)?copilot\s+comments?\b|"
    r"\bwait\s+for\s+\w+\s+to\s+review\s+comments\s+and\s+merge\b|"
    r"\b\w+['’]s\s+PR\b|"
    r"\bon\s+a\s+PR\b|"
    r"\breview\s+handoff\b"
    r")",
    re.IGNORECASE,
)

_TODO_KIND_PRIORITY = {
    "decision": 0,
    "delivery": 1,
    "reply": 2,
    "due": 3,
    "event": 4,
    "project": 5,
    "action": 6,
    "mail": 7,
    "routine": 8,
}
_TIMELINE_KIND_PRIORITY = {"overdue": 0, "today": 1, "soon": 2, "transcript": 3, "timeline": 4}
_EPHEMERAL_DAILY_REMARK_RE = re.compile(
    r"\b(?:after\s+(?:the\s+)?daily|"
    r"in\s+today['’]?s\s+(?:one-on-one|1:1|1on1|meeting|daily|huddle)|"
    r"today['’]?s\s+(?:one-on-one|1:1|1on1)|"
    r"short\s+chat\s+(?:with\b.*?\bafter|after\s+(?:the\s+)?daily)|"
    r"quick\s+chat\s+after\s+(?:the\s+)?daily|"
    r"right\s+after\s+(?:this|the)\s+(?:call|daily|meeting))\b",
    re.IGNORECASE,
)
_DAILY_STANDUP_RE = re.compile(r"(?<![a-z0-9])daily(?![a-z0-9])", re.IGNORECASE)
_DAILY_ESCALATION_RE = re.compile(
    r"\b(?:blocked|blockers?|escalat\w*|stuck|urgent|p0|p1|incidents?|"
    rf"waiting\s+on\s+(?:{user_profile.term_alternation(sorted(_SELF_NAMES))}))\b",
    re.IGNORECASE,
)


def _working_days_between(start_date: dt.date, end_date: dt.date) -> int:
    """Count Mon-Fri working days elapsed from start_date to end_date."""
    if end_date <= start_date:
        return 0
    days = 0
    cursor = start_date
    while cursor < end_date:
        cursor += dt.timedelta(days=1)
        if cursor.weekday() < 5:
            days += 1
    return days

_REMINDCTL_CANDIDATES = ("/opt/homebrew/bin/remindctl", "remindctl")
_ONE_ON_ONE_AGENDA_TITLE_RE = re.compile(
    r"^\s*(?:[A-Za-z]+(?:\s+[A-Za-z]+)?\s+)?(?:1:1|1on1|1-on-1|one-on-one)\b(?:\s+[A-Za-z]+)?\s*[:\-–—]",
    re.IGNORECASE,
)

_TICKET_KEY_RE = re.compile(_TICKET_KEY_PATTERN, re.IGNORECASE)
_SLACK_ARCHIVE_URL_RE = re.compile(r"slack\.com/archives/([CDGW][A-Z0-9]+)/p(\d{10,})", re.IGNORECASE)
_SLACK_THREAD_TS_RE = re.compile(r"\b(?:thread\s+|thread_ts=)?(1[6-9]\d{8}\.\d{6})\b")

_COMPLETION_VERB_RE = re.compile(
    r"\b(?:sent|scheduled|approved|accepted|confirmed|reassigned|closed|created|posted|"
    r"replied|updated|done|completed|merged|resolved|booked|emailed|shared|added|moved|"
    r"cleared|marked|dms?)\b",
    re.IGNORECASE,
)
_FOLLOWUP_VERB_RE = re.compile(
    r"\b(?:sent|dms?|replied|nudged|emailed|posted|messaged|follow-?up|followed|asked|"
    r"asking|scheduled|pinged|tagging|tagged|chased|reminded)\b",
    re.IGNORECASE,
)
_HIGH_SPECIFICITY_TOKENS = frozenset({
    "handover", "vacation", "backlog", "checkmark", "year-end",
}) | user_profile.lower_set("work", "specificTokens")
_DIRECT_ACTION_TOKENS = frozenset({
    "dm", "ticket", "invite", "deck", "email",
})
_SHORT_DOMAIN_TOKENS = frozenset({
    "dm", "kt", "q1", "q2", "q3", "q4", "ci", "ac", "db", "ui", "ux",
})
_JIRA_STATUS_WORDS = frozenset({
    "backlog", "review", "ready", "open", "closed", "progress", "todo", "live", "comment",
})
_TOKEN_STEM_MAP: dict[str, str] = {
    "dms": "dm",
    "tickets": "ticket",
    "reviews": "review",
    "reviewed": "review",
    "reviewing": "review",
    "updates": "update",
    "updated": "update",
    "updating": "update",
    "checkmarks": "checkmark",
    "backlogs": "backlog",
    "vacations": "vacation",
    "handovers": "handover",
    "works": "work",
    "working": "work",
    "worked": "work",
    "details": "detail",
    "examples": "example",
    "emails": "email",
    "emailed": "email",
    "emailing": "email",
    "messages": "message",
    "messaged": "message",
    "messaging": "message",
    "replies": "reply",
    "replied": "reply",
    "replying": "reply",
    "requests": "request",
    "requested": "request",
    "topics": "topic",
    "comments": "comment",
    "meetings": "meeting",
    "calls": "call",
    "prioritizing": "prioritize",
    "prioritized": "prioritize",
    "submits": "submit",
    "submitted": "submit",
    "submitting": "submit",
    "approved": "approve",
    "approving": "approve",
    "accepted": "accept",
    "confirmed": "confirm",
    "confirming": "confirm",
    "scheduled": "schedule",
    "scheduling": "schedule",
    "reassigned": "reassign",
    "bills": "bill",
    "tests": "test",
}
_STOPWORDS = frozenset({
    "the", "and", "for", "that", "with", "from", "this", "about", "into", "your",
    "their", "his", "her", "once", "before", "after", "when", "what", "will",
    "would", "should", "could", "have", "has", "had", "been", "being", "are",
    "was", "were", "not", "only", "also", "still", "just", "now", "all", "any",
    "some", "more", "most", "very", "too", "out", "off", "over", "under", "then",
    "than", "them", "they", "she", "him", "its", "our", "you", "who", "whom",
    "which", "where", "how", "why", "can", "may", "must", "let", "make", "get",
    "got", "put", "set", "see", "seen", "say", "said", "tell", "told", "telling",
    "ask", "asked", "asking", "give", "take", "keep", "hold", "come", "going",
    "leaving", "submits", "submit", "today", "tomorrow", "yesterday", "monday",
    "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "mon",
    "tue", "wed", "thu", "fri", "sat", "sun", "jan", "feb", "mar", "apr", "jun",
    "jul", "aug", "sep", "sept", "oct", "nov", "dec", "week", "month", "year",
    "day", "days", "next", "last", "here", "there", "far", "one", "two", "three",
    "new", "old", "good", "great", "short", "quick", "small", "long", "high",
    "open", "close", "closed", "ready", "start", "end", "part", "status",
    "promised", "already", "other", "such", "even", "back", "down", "around",
    "through", "during", "without", "within", "between", "against", "along",
    "until", "since", "doing", "done", "getting", "looking", "trying", "using",
    "need", "needs", "want", "wants", "like", "know", "think", "find", "found",
    "left", "right", "time", "please", "thing", "things", "sure", "each", "both",
    "same", "still", "while", "team", "slack", "jira", "notion",
    "cet", "eod", "check", "follow", "followup", "follow-up", "note", "notes",
    "draft", "handle", "live", "waiting", "waiting-on", "recheck", "re-check",
    "nudge", "nudged", "speak", "talk", "send", "sent", "post", "posted",
    "add", "added", "create", "created", "move", "moved", "share", "shared",
    "continue", "consider", "missing", "worth", "company", "him", "she'd", "he'd",
}) | _SELF_NAMES | user_profile.lower_set("work", "stopwords")
_COMMON_DEDUP_TOKENS = frozenset({
    "update", "review", "meeting", "daily", "huddle", "call", "message", "reply",
    "email", "item", "task", "reminder", "work", "backlog", "plan", "thread",
    "chat", "prep", "agenda", "summary", "report", "transcript", "action",
})
_PERSON_NAME_NOISE_TOKENS = frozenset(
    token
    for name in (*_PERSON_ALIASES, *_PERSON_ALIASES.values(), *_WORK_PEERS, *_PERSONAL_PEOPLE)
    for token in re.split(r"[\s-]+", name.lower())
    if token
) | user_profile.lower_set("team", "nameNoiseTokens")

_SLACK_ID_RE = re.compile(
    r"\s*\((?=[A-Z0-9,\s.]*\d)[CDUW][A-Z0-9]{8,}(?:[,\s]+(?:thread\s+)?[\d.]+)?\)"
    r"|\s*\b(?=[A-Z0-9]*\d)[CDUW][A-Z0-9]{8,}\b(?:\s+thread\s+[\d.]+)?"
    r"|\s*thread\s+[\d.]+"
)
_TIMELINE_COMMITMENT_RE = re.compile(
    r"\b(?:I\s+will|I'll|I’ll|let\s+me)\s+"
    r"(?:send|share|check|message|dm|follow\s+up|schedule|create|update|ask|talk|confirm|"
    r"prepare|set\s+up|approve|provide|discuss|bring|add|invite|write|book|post|email|mail|ping|nudge)\b"
    r"[^.!?\n]{3,120}\b(?:"
    r"today|tomorrow|tonight|EOD|end\s+of\s+(?:the\s+)?day|this\s+week|next\s+week|"
    r"Monday|Tuesday|Wednesday|Thursday|Friday|before\s+(?:vacation|Friday|leaving|Thursday|Wednesday|Tuesday|Monday)|"
    r"in\s+January|next\s+year|Q1"
    r")\b",
    re.IGNORECASE,
)
_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6,
    "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}


def _date_label(now_dt: dt.datetime) -> str:
    return f"{now_dt.strftime('%A, %b')} {now_dt.day}"


_SLACK_SHORTCODE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9]):(?:\+1|-1|[a-z][a-z0-9_+-]{1,31}):?(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_INTERNAL_MD_FILE_RE = re.compile(
    r"(?:\(\s*(?:see|in|from)\s+[\w ._-]+\.md\s*\)|\b(?:see|in|from)\s+[\w._-]+\.md\b|\b[\w._-]+\.md\b)",
    re.IGNORECASE,
)
_EXPLICIT_HHMM_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
_DISTANT_MONTH_YEAR_RE = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\s+(20\d{2})\b",
    re.IGNORECASE,
)
_DISTANT_END_OF_MONTH_RE = re.compile(
    r"\b(?:end|start|beginning|mid)\s+of\s+(january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\b",
    re.IGNORECASE,
)
_DISTANT_MONTH_EVENT_RE = re.compile(
    r"\b(january|february|march|april|may|june|july|august|september|october|november|december)\s+(?:retro(?:spective)?|goals?|probation|kickoff|planning|review)\b",
    re.IGNORECASE,
)
_DISTANT_QUARTER_RE = re.compile(r"\bQ([1-4])(?:\s*(20\d{2}))?\b", re.IGNORECASE)
_NUMBER_WORDS = {
    1: "One",
    2: "Two",
    3: "Three",
    4: "Four",
    5: "Five",
    6: "Six",
    7: "Seven",
    8: "Eight",
    9: "Nine",
    10: "Ten",
}


def _clean_slack_shortcodes(text: str) -> str:
    """Replace raw Slack reaction/emoji shortcodes with plain human English."""
    if not text:
        return ""
    out = re.sub(
        r"\bReacted\s+(?:with\s+)?:thankyou:?(?:\s+to\b)?",
        lambda m: "Thanked in Slack for" if m.group(0).lower().endswith("to") else "Thanked in Slack",
        text,
        flags=re.IGNORECASE,
    )
    out = re.sub(
        r"\bReacted\s+(?:with\s+)?:(?:white_check_mark|heavy_check_mark|check):?",
        "Confirmed in Slack",
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(
        r"\bReacted\s+(?:with\s+)?:(?:thumbsup|\+1):?",
        "Acknowledged in Slack",
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(
        r"\bReacted\s+(?:with\s+)?:[a-z0-9_+-]{2,32}:?",
        "Reacted in Slack",
        out,
        flags=re.IGNORECASE,
    )
    out = _SLACK_SHORTCODE_TOKEN_RE.sub("", out)
    out = re.sub(r"\s+([,.;:])", r"\1", out)
    return re.sub(r"\s+", " ", out).strip()


def _clean_display_title(
    raw_title: str,
    *,
    active_project_title: str = "",
    person: str = "",
) -> str:
    """Deterministic human-friendly displayTitle scrubbing when vetting hasn't supplied one."""
    text = _clean_slack_shortcodes(_clean_text(raw_title, limit=240))
    if not text:
        return ""

    # Normalize common German e-commerce / claim boilerplate into plain English
    if re.search(r"\bdeine\s+bestellung\s+ist\s+abholbereit\b", text, re.IGNORECASE):
        text = "dm order ready for pickup"
    elif re.search(r"\breklamation\b|\bgewährleistung\b", text, re.IGNORECASE):
        if re.search(r"\bh&m\b", text, re.IGNORECASE) and re.search(r"\bjeans\b", text, re.IGNORECASE):
            text = "H&M torn jeans claim"
        else:
            cleaned_claim = re.sub(
                r"^\s*reklamation(?:\s*/\s*gewährleistung)?\s*[:\-–—]\s*",
                "",
                text,
                flags=re.IGNORECASE,
            ).strip()
            text = f"Claim: {cleaned_claim}" if cleaned_claim else "Store claim"

    # Strip bracket tags like "[Family] Foo" -> "Family Foo"
    text = re.sub(r"^\s*\[([^\]]{1,24})\]\s*", r"\1 ", text)

    # Strip redundant activeProject prefix (e.g., "Summer trip: ..." when activeProject is "Summer trip")
    if active_project_title:
        proj_esc = re.escape(active_project_title.strip())
        text = re.sub(rf"^\s*{proj_esc}\s*[:\-–—]\s*", "", text, flags=re.IGNORECASE)

    # Strip internal markdown file references (e.g., "trip.md")
    text = _INTERNAL_MD_FILE_RE.sub("", text)

    # Replace em dashes with clean punctuation (zero em dashes in editorial UI)
    text = re.sub(r"\s*—\s*", ", ", text).replace("—", ", ")

    # Strip trailing redundant ", HH:MM" when timing is shown separately in displayMeta
    text = re.sub(r",\s*\d{1,2}:\d{2}\s*$", "", text)

    text = re.sub(r"\(\s*\)", "", text)
    text = re.sub(r"\s+([,.;:])", r"\1", text)
    text = re.sub(r"\s+", " ", text).strip(" ,;:-")

    if person and not text.lower().startswith(person.lower()):
        # Keep displayTitle concise and natural when person is passed for follow-ups
        pass

    if len(text) > 68:
        cut = text[:67].rsplit(" ", 1)[0].rstrip(" ,;:-")
        text = (cut or text[:67]).rstrip() + "…"
    return text


def _clean_display_meta(item: dict[str, Any], *, bucket: str = "") -> str:
    """Deterministic crisp 1-3 word timing/context cue (max 24 chars, zero em dashes)."""
    raw_title = str(item.get("summary") or item.get("title") or "")
    kind = str(item.get("kind") or "").lower()
    source = str(item.get("source") or "")

    # Live chat / open decision
    if kind == "decision" or source == "Decision" or (item.get("sessionId") and source in ("Chat", "Aside", "Live")):
        timeline = str(item.get("timeline") or "").strip()
        if timeline.lower() in ("needs reply", "paused"):
            return timeline
        return "Open chat"

    # Deliveries: crisp store or readiness cue
    if kind == "delivery" or source == "Delivery":
        combined = f"{raw_title} {item.get('prefill') or ''}"
        if re.search(r"\babholbereit\b|\bready\s+for\s+pick-?up\b", combined, re.IGNORECASE):
            return "Ready"
        if re.search(r"\bamazon\b", combined, re.IGNORECASE):
            return "Amazon"
        if re.search(r"\bdhl\b", combined, re.IGNORECASE):
            return "DHL"
        if re.search(r"\bdpd\b", combined, re.IGNORECASE):
            return "DPD"
        return _clean_text(item.get("age") or "Today", limit=24)

    # Work follow-ups: person + timing cue
    if bucket == "followups" or (item.get("person") and item.get("summary")):
        person = str(item.get("person") or "").strip()
        timing = _clean_text(item.get("timing") or "", limit=24)
        timing = re.sub(r"^Asked\s+", "Since ", timing, flags=re.IGNORECASE)
        timing = re.sub(r"^Overdue\s*·\s*", "Since ", timing, flags=re.IGNORECASE)
        if person and timing and len(f"{person} · {timing}") <= 24:
            return f"{person} · {timing}"
        return (timing or person)[:24]

    raw_meta = str(item.get("timeline") or item.get("timing") or item.get("age") or "").strip()

    # Conflicting times guard: if title has explicit HH:MM (e.g. 18:00) and reminder alarm has different HH:MM (19:00)
    if re.fullmatch(r"\d{1,2}:\d{2}", raw_meta):
        m_time = _EXPLICIT_HHMM_RE.search(raw_title)
        if m_time:
            event_time = f"{int(m_time.group(1)):02d}:{m_time.group(2)}"
            if event_time != raw_meta:
                return event_time

    # Compact coming-up dates: "Tomorrow · 08:45" -> "Tomorrow 08:45", "Thu 17 Dec · 10:25" -> "Thu 10:25"
    m_coming = re.match(
        r"^(Tomorrow|Mon|Tue|Wed|Thu|Fri|Sat|Sun)(?:\s+\d{1,2}\s+[A-Za-z]{3})?\s*·\s*(\d{1,2}:\d{2})$",
        raw_meta,
    )
    if m_coming:
        return f"{m_coming.group(1)} {m_coming.group(2)}"

    meta = re.sub(r"\s*—\s*", ", ", raw_meta).replace("—", ", ").strip()
    if len(meta) > 24:
        meta = meta[:23].rstrip(" ,;:-·") + "…"
    return meta


def _month_start_is_distant(month: int, year: int | None, today: dt.date, horizon_end: dt.date) -> bool:
    resolved_year = year if year is not None else today.year
    if year is None:
        if today.month == 12 and month <= 6:
            resolved_year = today.year + 1
        elif month < today.month:
            resolved_year = today.year + 1
    try:
        month_start = dt.date(resolved_year, month, 1)
    except ValueError:
        return False
    return month_start > horizon_end


def _is_distant_work_item(
    item: dict[str, Any],
    today: dt.date,
    *,
    is_followup: bool = False,
    tz: dt.tzinfo | None = None,
) -> bool:
    """Return True when a Work commitment/follow-up is explicitly scheduled > 7 days out."""
    if item.get("sessionId"):
        return False
    timeline_kind = str(item.get("timelineKind") or "").lower()
    if timeline_kind in ("overdue", "today", "transcript"):
        return False

    horizon_end = today + dt.timedelta(days=7)
    timing_text = str(item.get("timeline") or item.get("timing") or "").strip()
    title_text = str(item.get("summary") or item.get("title") or "").strip()

    # 0. Authoritative future due timestamp on `soon` commitments (e.g. from ISO date "2027-03-24" -> "Due 24 Mar")
    if not is_followup and timeline_kind == "soon":
        raw_ts = item.get("ts")
        if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool) and raw_ts > 0:
            try:
                due_date = dt.datetime.fromtimestamp(float(raw_ts), tz=tz).date()
                if due_date > horizon_end:
                    return True
            except (OSError, OverflowError, ValueError):
                pass

    # 1. Explicit date in timing/timeline field (e.g. "Due 24 Mar", "Due 15 Jan")
    if timing_text and not re.match(r"^(?:Asked|Promised|Since|Overdue)\b", timing_text, re.IGNORECASE):
        parsed = _parse_date_from_text(timing_text, today)
        if parsed is not None:
            # Handle Dec -> Feb/Mar/Apr year wrap for future "Due <D Mon>" labels
            if parsed < today and re.match(r"^Due\s+", timing_text, re.IGNORECASE):
                try:
                    parsed = parsed.replace(year=parsed.year + 1)
                except ValueError:
                    pass
            if parsed > horizon_end:
                return True

    # 2. Explicit future month+year, quarter, end-of-month, or next-month retro in timing or title
    combined = f"{timing_text} {title_text}"
    m_my = _DISTANT_MONTH_YEAR_RE.search(combined)
    if m_my:
        month = _MONTHS.get(m_my.group(1).lower()[:3])
        year = int(m_my.group(2))
        if month and _month_start_is_distant(month, year, today, horizon_end):
            return True

    m_end = _DISTANT_END_OF_MONTH_RE.search(combined)
    if m_end:
        month = _MONTHS.get(m_end.group(1).lower()[:3])
        if month and _month_start_is_distant(month, None, today, horizon_end):
            return True

    m_ev = _DISTANT_MONTH_EVENT_RE.search(combined)
    if m_ev:
        month = _MONTHS.get(m_ev.group(1).lower()[:3])
        if month and _month_start_is_distant(month, None, today, horizon_end):
            return True

    if not is_followup:
        # Check explicit "Due <date>" embedded in commitment title
        m_due_title = re.search(r"\bdue\s+(\d{1,2}\s+[A-Za-z]{3,9}|\d{4}-\d{2}-\d{2})\b", title_text, re.IGNORECASE)
        if m_due_title:
            parsed_t = _parse_date_from_text(m_due_title.group(1), today)
            if parsed_t is not None and parsed_t > horizon_end:
                return True
        m_q = _DISTANT_QUARTER_RE.search(timing_text)
        if m_q:
            q_num = int(m_q.group(1))
            q_year = int(m_q.group(2)) if m_q.group(2) else (today.year + 1 if q_num == 1 and today.month >= 11 else today.year)
            q_start_month = (q_num - 1) * 3 + 1
            if _month_start_is_distant(q_start_month, q_year, today, horizon_end):
                return True

    return False


def _fallback_briefing_line(
    scope: str,
    *,
    work_followups: list[dict[str, Any]] | None = None,
    work_commitments: list[dict[str, Any]] | None = None,
    work_slack_actions: list[dict[str, Any]] | None = None,
    personal_overdue: list[dict[str, Any]] | None = None,
    personal_needs_me: list[dict[str, Any]] | None = None,
    personal_coming_up: list[dict[str, Any]] | None = None,
    personal_active_project: dict[str, Any] | None = None,
) -> str:
    """Generate a calm, grounded 1-2 sentence fallback lead (<= 165 chars, no em dashes/exclamations)."""
    if scope == "work":
        fu = len([f for f in (work_followups or []) if not f.get("away")])
        cm = len(work_commitments or [])
        sl = len(work_slack_actions or [])
        total = fu + cm + sl
        if total == 0:
            return "All clear on work follow-ups and commitments for now."
        parts: list[str] = []
        if sl:
            parts.append(f"{sl} Slack {'reply' if sl == 1 else 'replies'}")
        if fu:
            parts.append(f"{fu} team {'follow-up' if fu == 1 else 'follow-ups'}")
        if cm:
            parts.append(f"{cm} {'commitment' if cm == 1 else 'commitments'}")
        joined = ", ".join(parts[:-1]) + f", and {parts[-1]}" if len(parts) > 2 else " and ".join(parts)
        return _clean_text(f"{total} {'item' if total == 1 else 'items'} need you today across {joined}.", limit=165)

    # Personal scope
    prefix = ""
    if isinstance(personal_active_project, dict) and personal_active_project.get("badge"):
        badge = str(personal_active_project["badge"])
        m_days = re.search(r"^(.*?)\s*·\s*(\d+)d$", badge)
        if m_days:
            proj = m_days.group(1).strip()
            days = int(m_days.group(2))
            num_word = _NUMBER_WORDS.get(days, str(days))
            proj_short = re.sub(r"\s+trip$", "", proj, flags=re.IGNORECASE)
            prefix = f"{num_word} {'day' if days == 1 else 'days'} to {proj_short}. "
        else:
            prefix = f"{badge}. "

    ov = len(personal_overdue or [])
    nm = len(personal_needs_me or [])
    cu = len(personal_coming_up or [])
    today_total = ov + nm
    if today_total == 0 and cu == 0:
        return _clean_text(f"{prefix}All clear for today.", limit=165)
    if today_total == 0:
        return _clean_text(
            f"{prefix}Nothing due today, with {cu} {'milestone' if cu == 1 else 'milestones'} coming up next.",
            limit=165,
        )
    if cu > 0:
        return _clean_text(
            f"{prefix}{today_total} {'thing' if today_total == 1 else 'things'} need attention today and {cu} coming up in the next 48 hours.",
            limit=165,
        )
    return _clean_text(
        f"{prefix}{today_total} {'thing' if today_total == 1 else 'things'} need attention today.",
        limit=165,
    )


def _short_date(d: dt.date) -> str:
    return f"{d.day} {d.strftime('%b')}"


def _clean_text(value: Any, limit: int = 160) -> str:
    if value is None:
        return ""
    text = re.sub(r"\s+", " ", str(value)).strip()
    if len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text


def _short_done_title(text: str, limit: int = 56) -> str:
    cleaned = _clean_text(text, limit=240)
    if len(cleaned) <= limit:
        return cleaned
    for sep in (": ", " (", " — ", " - ", ". ", ", "):
        idx = cleaned.find(sep)
        if 14 <= idx <= limit:
            return cleaned[:idx].rstrip()
    cut = cleaned[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:-")
    return (cut or cleaned[: limit - 1]).rstrip() + "…"


def _short_agent(raw: Any) -> str:
    text = _clean_text(raw, limit=40)
    if not text:
        return "Agent"
    low = text.lower()
    if low.startswith("bb"):
        return "bb"
    if low.startswith("aside"):
        return "Aside"
    if low.startswith("claude"):
        return "Claude"
    if low.startswith("codex"):
        return "Codex"
    if low.startswith("gemini"):
        return "Gemini"
    return text.split(" ", 1)[0][:12]


def _relative_age(ts: float | None, now_epoch: float) -> str:
    if ts is None or ts <= 0:
        return "now"
    delta = max(0, int(now_epoch - ts))
    if delta < 60:
        return "now"
    if delta < 3600:
        return f"{delta // 60}m"
    if delta < 86400:
        return f"{delta // 3600}h"
    return f"{delta // 86400}d"


def normalize_person(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z\s-]", " ", raw or "").strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        return ""
    low = cleaned.lower()
    if low in _PERSON_ALIASES:
        return _PERSON_ALIASES[low]
    first = low.split(" ", 1)[0]
    if first in _PERSON_ALIASES:
        return _PERSON_ALIASES[first]
    return cleaned.split(" ", 1)[0].capitalize()


def is_pr_review_item(text: str, link: str = "") -> bool:
    """Return True if an entry is pure PR-review noise that does not belong on Aside Home."""
    if link and _PR_URL_RE.search(link):
        return True
    if text and _PR_NOISE_RE.search(text):
        return True
    return False


def classify_scope(
    *,
    explicit: Any = None,
    link: str = "",
    text: str = "",
    people: list[str] | None = None,
    list_name: str = "",
    roster: set[str] | None = None,
    default: str = "work",
) -> str:
    if isinstance(explicit, str) and explicit.strip().lower() in VALID_SCOPES:
        return explicit.strip().lower()
    if list_name:
        low_list = list_name.strip().lower()
        if low_list in _WORK_REMINDER_LISTS:
            return "work"
        if low_list in _PERSONAL_REMINDER_LISTS:
            return "personal"
    if link:
        if _WORK_URL_RE.search(link):
            return "work"
        if _PERSONAL_URL_RE.search(link):
            return "personal"
    if text and _WORK_STRONG_RE.search(text):
        return "work"
    people_lower = {p.strip().split(" ", 1)[0].lower() for p in (people or []) if isinstance(p, str) and p.strip()}
    if people_lower & _PERSONAL_PEOPLE:
        return "personal"
    work_names = (roster or set(_PERSON_ALIASES.keys())) | _WORK_PEERS
    if people_lower & work_names:
        return "work"
    if text:
        if _PERSONAL_TEXT_RE.search(text):
            return "personal"
        # Check work roster names mentioned directly in text
        low_text = text.lower()
        for name in work_names:
            if len(name) >= 4 and re.search(rf"\b{re.escape(name)}\b", low_text):
                return "work"
    return default


def _resolve_binary(candidates: tuple[str, ...]) -> str | None:
    for item in candidates:
        if "/" in item:
            if os.path.isfile(item) and os.access(item, os.X_OK):
                return item
        else:
            found = shutil.which(item)
            if found:
                return found
    return None


async def _run_json_cmd(cmd: list[str], timeout: float) -> tuple[Any | None, str | None]:
    """Run an external CLI command asynchronously without blocking the event loop."""
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        if proc is not None and proc.returncode is None:
            proc.kill()
            try:
                await asyncio.wait_for(proc.wait(), timeout=1.0)
            except Exception:
                pass
        return None, "timeout"
    except FileNotFoundError:
        return None, "missing"
    except OSError as exc:
        return None, f"error:{exc.__class__.__name__}"
    if proc.returncode != 0:
        err = stderr.decode("utf-8", errors="replace").strip().splitlines()
        return None, f"exit:{proc.returncode}" + (f":{err[0][:60]}" if err else "")
    raw = stdout.decode("utf-8", errors="replace").strip()
    if not raw:
        return [], None
    try:
        return json.loads(raw), None
    except json.JSONDecodeError:
        return None, "invalid_json"


def _parse_date_from_text(text: str, today: dt.date) -> dt.date | None:
    if not text:
        return None
    iso = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text)
    if iso:
        try:
            return dt.date.fromisoformat(iso.group(1))
        except ValueError:
            pass
    dm = re.search(r"\b(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\b", text, re.IGNORECASE)
    if dm:
        day = int(dm.group(1))
        month = _MONTHS.get(dm.group(2).lower()[:3])
        if month:
            year = today.year
            # Handle Dec -> Jan wrap cleanly
            if today.month == 12 and month == 1:
                year += 1
            elif today.month == 1 and month == 12:
                year -= 1
            try:
                return dt.date(year, month, day)
            except ValueError:
                pass
    return None


def _format_overdue_label(due_dt: dt.datetime | None, today: dt.date, *, all_day: bool = False) -> str:
    if due_dt is None:
        return "Overdue"
    if due_dt.date() == today and not all_day:
        return f"Overdue · {due_dt.strftime('%H:%M')}"
    return f"Overdue · {_short_date(due_dt.date())}"


def _classify_timeline(
    due_raw: str,
    today: dt.date,
    *,
    default_label: str = "Timeline",
    default_kind: str = "timeline",
    ref_date: dt.date | None = None,
    tz: dt.tzinfo | None = None,
) -> tuple[str, str, float]:
    """Return (timeline_badge, timeline_kind, sort_ts) for a due/timeline expression."""
    def epoch_on(day: dt.date, time: dt.time = dt.time(12)) -> float:
        return dt.datetime.combine(day, time, tzinfo=tz).timestamp()

    due = _clean_text(due_raw, limit=60)
    low = due.lower()
    if not due or low in ("not stated", "none", "n/a", "tbd"):
        return default_label, default_kind, epoch_on(today + dt.timedelta(days=30), dt.time.min)

    parsed_date = _parse_date_from_text(due, today)
    if parsed_date is not None:
        ts = epoch_on(parsed_date)
        if parsed_date < today:
            return f"Overdue · {_short_date(parsed_date)}", "overdue", ts
        if parsed_date == today:
            return "Due today", "today", ts
        return f"Due {_short_date(parsed_date)}", "soon", ts

    if "today" in low or "eod" in low or "tonight" in low:
        if ref_date is not None and ref_date < today:
            return (
                f"Overdue · {_short_date(ref_date)}",
                "overdue",
                epoch_on(ref_date, dt.time(18, 0)),
            )
        return "Due today", "today", epoch_on(today, dt.time(18, 0))
    if "tomorrow" in low:
        target = (ref_date or today) + dt.timedelta(days=1)
        ts = epoch_on(target)
        if target < today:
            return f"Overdue · {_short_date(target)}", "overdue", ts
        if target == today:
            return "Due today", "today", ts
        return f"Due {_short_date(target)}", "soon", ts
    if "friday" in low or "before leaving" in low:
        # Anchor "by Friday" to the day it was said, not to today, so it cannot roll forward forever.
        anchor = ref_date or today
        friday = anchor + dt.timedelta(days=(4 - anchor.weekday()) % 7)
        ts = epoch_on(friday)
        if friday < today:
            return f"Overdue · {_short_date(friday)}", "overdue", ts
        if friday == today:
            return "Due today", "today", ts
        return f"Due Fri {_short_date(friday)}", "soon", ts
    if "january" in low or "jan 2027" in low:
        return "Jan 2027", "timeline", epoch_on(today + dt.timedelta(days=25))
    if "q1" in low:
        return "Q1 2027", "timeline", epoch_on(today + dt.timedelta(days=35))
    if "weekly" in low:
        return "Weekly", "timeline", epoch_on(today + dt.timedelta(days=7))
    if "vacation" in low:
        return "Before OOO", "soon", epoch_on(today + dt.timedelta(days=2))
    if len(due) > 24:
        return default_label, default_kind, epoch_on(today + dt.timedelta(days=14))
    return _clean_text(due, limit=18), "timeline", epoch_on(today + dt.timedelta(days=14))


def _extract_meeting_date(filename: str, text: str = "") -> dt.date | None:
    m = re.match(r"(\d{4}-\d{2}-\d{2})", filename)
    if m:
        try:
            return dt.date.fromisoformat(m.group(1))
        except ValueError:
            pass
    if text:
        m2 = re.search(r'"date"\s*:\s*"(\d{4}-\d{2}-\d{2})"', text)
        if m2:
            try:
                return dt.date.fromisoformat(m2.group(1))
            except ValueError:
                pass
    return None


def _extract_meeting_datetime(filename: str, text: str = "", tz: dt.tzinfo | None = None) -> tuple[dt.date | None, dt.datetime | None]:
    """Return (date, aware_datetime_or_None) parsed from Hex filenames like '2026-12-10 1459 ...'."""
    d = _extract_meeting_date(filename, text)
    if d is None:
        return None, None
    tz = tz or _local_now().tzinfo
    m_time = re.match(r"\d{4}-\d{2}-\d{2}[ _](\d{2})[-:]?(\d{2})(?:[-:]?(\d{2}))?\b", filename)
    if m_time:
        hh, mm = int(m_time.group(1)), int(m_time.group(2))
        ss = int(m_time.group(3) or 0)
        if 0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59:
            return d, dt.datetime(d.year, d.month, d.day, hh, mm, ss, tzinfo=tz)
    return d, None


def _extract_tickets(text: str) -> set[str]:
    if not text:
        return set()
    return {m.group(0).upper() for m in _TICKET_KEY_RE.finditer(text)}


def _extract_people(text: str, explicit_people: list[str] | None = None) -> set[str]:
    """Extract lowercase canonical person names (excluding the user) from explicit lists and text."""
    people: set[str] = set()
    for p in explicit_people or []:
        if not isinstance(p, str) or not p.strip():
            continue
        canon = normalize_person(p).lower()
        if canon and canon not in _SELF_NAMES:
            people.add(canon)
    if text:
        low = text.lower()
        for alias, canonical in _PERSON_ALIASES.items():
            if len(alias) >= 3 and re.search(rf"\b{re.escape(alias)}\b", low):
                c_low = canonical.lower()
                if c_low not in _SELF_NAMES:
                    people.add(c_low)
        for peer in _WORK_PEERS | _PERSONAL_PEOPLE:
            if len(peer) >= 3 and re.search(rf"\b{re.escape(peer)}\b", low):
                canon = normalize_person(peer).lower()
                if canon and canon not in _SELF_NAMES:
                    people.add(canon)
    return people


def _extract_tokens(text: str, *, exclude_people: set[str] | None = None) -> set[str]:
    """Extract normalized non-stopword content tokens, preserving key hyphenated and 2-letter terms."""
    if not text:
        return set()
    low = text.lower()
    # Remove Jira ticket keys before tokenizing so numbers / prefixes don't leak as generic words
    low = _TICKET_KEY_RE.sub(" ", low)
    # Remove URLs so host/path noise doesn't pollute tokens
    low = re.sub(r"https?://\S+", " ", low)
    tokens: set[str] = set()
    # Preserve key hyphenated domain words first
    for hyph in re.findall(r"\b[a-z][a-z0-9]+-[a-z][a-z0-9-]+\b", low):
        if hyph in ("year-end", "shift-left", "out-of-office", "pre-vacation", "follow-up"):
            if hyph not in _STOPWORDS:
                tokens.add(hyph)
    for raw in re.findall(r"[a-z0-9]{2,}", low):
        if raw.isdigit():
            continue
        tok = _TOKEN_STEM_MAP.get(raw, raw)
        if len(tok) < 3 and tok not in _SHORT_DOMAIN_TOKENS:
            continue
        if tok in _STOPWORDS or tok in _PERSON_NAME_NOISE_TOKENS:
            continue
        if exclude_people and tok in exclude_people:
            continue
        tokens.add(tok)
    return tokens


def _extract_slack_thread_ts(text: str, url: str | None = None) -> str | None:
    """Normalize Slack archive URLs or raw thread timestamps to a comparable digit string."""
    for candidate in (url or "", text or ""):
        if not candidate:
            continue
        m_arc = _SLACK_ARCHIVE_URL_RE.search(candidate)
        if m_arc:
            return f"{m_arc.group(1).upper()}:{m_arc.group(2)}"
        m_ts = _SLACK_THREAD_TS_RE.search(candidate)
        if m_ts:
            return m_ts.group(1).replace(".", "")
    return None


def _normalize_url(url: str | None) -> str | None:
    if not url or not isinstance(url, str):
        return None
    cleaned = url.strip().rstrip("/").lower()
    return cleaned or None


# "<user> x <manager>" meeting titles are 1:1s too (names from the profile).
_SELF_MANAGER_RE = (
    re.compile(
        rf"(?:(?:{user_profile.term_alternation(sorted(_SELF_NAMES))})\s*[-/x]\s*(?:{user_profile.term_alternation(_MANAGER_NAMES)})|"
        rf"(?:{user_profile.term_alternation(_MANAGER_NAMES)})\s*[-/x]\s*(?:{user_profile.term_alternation(sorted(_SELF_NAMES))}))"
    )
    if _SELF_NAMES and _MANAGER_NAMES
    else None
)


def _meeting_one_on_one_person(title_or_name: str) -> str | None:
    low = title_or_name.lower()
    is_1on1 = bool(re.search(r"(?:1\s*on\s*1|1on1|1-on-1|1:1)", low)) or bool(
        _SELF_MANAGER_RE and _SELF_MANAGER_RE.search(low)
    )
    if not is_1on1:
        return None
    for alias, canonical in _PERSON_ALIASES.items():
        if len(alias) >= 4 and re.search(rf"\b{re.escape(alias)}\b", low):
            return canonical
    return None


def _meeting_source_label(title_or_name: str, *, is_transcript: bool = False) -> str:
    person = _meeting_one_on_one_person(title_or_name)
    if person:
        return f"1:1 {person}"
    low = title_or_name.lower()
    if "daily" in low:
        return "Daily transcript" if is_transcript else "Daily"
    if "huddle" in low:
        return "Huddle"
    return "Meeting"


# ---------------------------------------------------------------------------
# Collector 1: Slack Sweep Ledger (~/.local/state/slack-sweep/ledger.md)
# ---------------------------------------------------------------------------
def _compact_sweep_timestamp(raw: str) -> str:
    m = re.search(r"(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})", raw)
    if not m:
        return _clean_text(raw, limit=28)
    try:
        d = dt.date.fromisoformat(m.group(1))
        return f"{_short_date(d)} {m.group(2)}"
    except ValueError:
        return f"{m.group(1)} {m.group(2)}"


def _clean_ledger_summary(raw: str) -> str:
    cleaned = _SLACK_ID_RE.sub("", raw)
    cleaned = re.sub(r"\(\s*\)", "", cleaned)
    cleaned = re.sub(r"\s+([,.;:])", r"\1", cleaned)
    return _clean_text(cleaned, limit=120)


def _read_slack_ledger_sync(ledger_path: Path, today: dt.date, tz: dt.tzinfo | None = None) -> dict[str, Any]:
    if not ledger_path.is_file():
        return {
            "ok": False,
            "reason": "missing",
            "followups": [],
            "slackActions": [],
            "closedItems": [],
            "lastSweep": "",
            "openTodos": 0,
            "nudged": {},
            "away": {},
            "count": 0,
        }
    try:
        raw_text = ledger_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {
            "ok": False,
            "reason": "read_error",
            "followups": [],
            "slackActions": [],
            "closedItems": [],
            "lastSweep": "",
            "openTodos": 0,
            "nudged": {},
            "away": {},
            "count": 0,
        }

    last_sweep = ""
    baseline_dt: dt.datetime | None = None
    m_sweep = re.search(r"^Last sweep:\s*(.+)$", raw_text, re.MULTILINE | re.IGNORECASE)
    if m_sweep:
        m_base = re.match(r"\s*(\d{4}-\d{2}-\d{2})(?:[ T](\d{1,2}):(\d{2}))?", m_sweep.group(1))
        if m_base:
            try:
                base_date = dt.date.fromisoformat(m_base.group(1))
                base_time = dt.time(int(m_base.group(2)), int(m_base.group(3))) if m_base.group(2) else dt.time(23, 59)
                baseline_dt = dt.datetime.combine(base_date, base_time, tzinfo=tz)
            except ValueError:
                baseline_dt = None
        # Strip trailing "(Aside: ...). Leads only..." commentary
        first_part = m_sweep.group(1).split("(", 1)[0].split(".", 1)[0].strip()
        last_sweep = _compact_sweep_timestamp(first_part)

    # Split into ## sections
    sections: dict[str, list[str]] = {}
    current_heading = ""
    for line in raw_text.splitlines():
        if line.startswith("## "):
            current_heading = line[3:].strip()
            sections.setdefault(current_heading, [])
        elif current_heading:
            sections[current_heading].append(line)

    nudged: dict[str, str] = {}
    away: dict[str, str] = {}
    open_todos = 0
    slack_actions: list[dict[str, Any]] = []
    closed_items: list[dict[str, Any]] = []

    for heading, lines in sections.items():
        low_head = heading.lower()
        if low_head.startswith("closed"):
            for line in lines:
                bullet = line.strip()
                if not bullet.startswith("- "):
                    continue
                body = bullet[2:].strip()
                if not body:
                    continue
                for clause in re.split(r"(?:\.\s+|;\s+)", body):
                    clause = clause.strip().rstrip(".")
                    if not clause:
                        continue
                    c_people = _extract_people(clause)
                    c_tickets = _extract_tickets(clause)
                    c_tokens = _extract_tokens(clause, exclude_people=c_people)
                    if c_tickets or c_people or c_tokens:
                        closed_items.append({
                            "text": clause,
                            "people": c_people,
                            "tickets": c_tickets,
                            "tokens": c_tokens,
                        })
        elif low_head.startswith("nudged"):
            week_match = re.search(r"(W\d{1,2})", heading)
            label = f"Nudged {week_match.group(1)}" if week_match else "Nudged"
            joined = " ".join(lines)
            for alias, canonical in _PERSON_ALIASES.items():
                if len(alias) >= 4 and re.search(rf"\b{re.escape(alias)}\b", joined, re.IGNORECASE):
                    nudged[canonical.lower()] = label
        elif low_head.startswith("away"):
            for line in lines:
                for chunk in re.split(r"\.\s+", line.lstrip("- ").strip()):
                    m_away = re.match(r"([A-Za-z]+)\s*:\s*(.+)", chunk.strip())
                    if not m_away:
                        continue
                    person = normalize_person(m_away.group(1))
                    if person.lower() in _SELF_NAMES:
                        continue
                    detail = m_away.group(2).strip().rstrip(".")
                    end_dates = re.findall(r"\d{4}-\d{2}-\d{2}", detail)
                    if len(end_dates) >= 2:
                        try:
                            end_d = dt.date.fromisoformat(end_dates[-1])
                            away[person.lower()] = f"Away until {_short_date(end_d)}"
                            continue
                        except ValueError:
                            pass
                    away[person.lower()] = f"Away ({_clean_text(detail, limit=28)})"
        elif "to-do" in low_head or "todo" in low_head:
            for line in lines:
                bullet = line.strip()
                if not bullet.startswith("- "):
                    continue
                body = bullet[2:].strip()
                m_count = re.search(r"Slack\s+To-?dos?\s*:\s*(\d+)\s+open", body, re.IGNORECASE)
                if m_count:
                    open_todos = int(m_count.group(1))
                    continue
                if re.match(r"Voice\s+drift", body, re.IGNORECASE):
                    continue
                if is_pr_review_item(body):
                    continue
                summary = _clean_ledger_summary(body)
                if summary:
                    slack_actions.append({
                        "id": f"ledger-todo:{_stable_content_hash('ledger-todo', summary)}",
                        "_legacyId": f"ledger-todo:{len(slack_actions)}",
                        "source": "Slack",
                        "title": summary,
                        "age": last_sweep or "ledger",
                        "kind": "action",
                        "prefill": f"Handle Slack to-do: {summary}",
                        "url": None,
                        "ts": float(dt.datetime.combine(today, dt.time(8, 0), tzinfo=tz).timestamp()),
                        "_rawText": body,
                    })

    followups: list[dict[str, Any]] = []
    for heading, lines in sections.items():
        low_head = heading.lower()
        is_waiting = "waiting on" in low_head
        is_unverified = "unverified" in low_head
        if not (is_waiting or is_unverified):
            continue
        for idx, raw_line in enumerate(lines):
            stripped = raw_line.strip()
            if not stripped.startswith("- "):
                continue
            body = stripped[2:].strip()
            if not body or is_pr_review_item(body):
                continue

            # Parse leading person: e.g. "Sel DM (D...): ..." or "Nolan 26 Nov: ..."
            person = ""
            rest = body
            lead = re.match(r"^([A-Za-z]+)(?:\s+DM)?(?:\s*\([^)]*\))?(?:\s+(\d{1,2}\s+[A-Za-z]{3,9}))?\s*:\s*(.+)$", body)
            if lead:
                person = normalize_person(lead.group(1))
                rest = lead.group(3).strip()
                explicit_date_token = lead.group(2) or ""
            else:
                explicit_date_token = ""
                for alias, canonical in _PERSON_ALIASES.items():
                    if len(alias) >= 4 and re.search(rf"\b{re.escape(alias)}\b", body, re.IGNORECASE):
                        person = canonical
                        break

            summary = _clean_ledger_summary(rest)
            if not summary:
                continue

            # Derive crisp waiting/due timing
            timing = ""
            recheck_m = re.search(r"re-?check\s+((?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)(?:\s+\d{1,2}\s+[A-Za-z]{3})?)", body, re.IGNORECASE)
            promised_m = re.search(r"promised\s+(?:EOD\s+)?(\d{1,2}\s+[A-Za-z]{3})", body, re.IGNORECASE)
            said_m = re.search(r"said\s+(\d{1,2}\s+[A-Za-z]{3})", body, re.IGNORECASE)
            if recheck_m:
                # Resolve "Re-check Mon" against the sweep day so it can never render after Monday passed.
                timing = home_freshness.resolve_recheck_timing(
                    f"Re-check {recheck_m.group(1)}",
                    baseline_dt.date() if baseline_dt else None,
                    today,
                )
            elif promised_m:
                timing = f"Promised {promised_m.group(1)}"
            elif explicit_date_token:
                timing = f"Since {explicit_date_token}"
            elif said_m:
                timing = f"Asked {said_m.group(1)}"
            elif is_unverified:
                timing = "Unverified"
            else:
                timing = "Waiting"

            person_key = person.lower()
            nudged_label = nudged.get(person_key, "")
            if not nudged_label:
                nudge_inline = re.search(r"nudged\s+(W\d{1,2})", body, re.IGNORECASE)
                if nudge_inline:
                    nudged_label = f"Nudged {nudge_inline.group(1)}"
            away_label = away.get(person_key)

            parsed_d = _parse_date_from_text(body, today)
            item_ts = float(dt.datetime.combine(parsed_d or today, dt.time(9, 0), tzinfo=tz).timestamp())
            urgency = "high" if (is_waiting and (promised_m or recheck_m or (parsed_d and parsed_d <= today))) else "normal"

            short_summary = _short_done_title(summary, limit=86)
            nudge_note = f" (note: {nudged_label} — verify live status before nudging again)" if nudged_label else ""
            prefill = (
                f"Check live Slack/Jira status for {person or 'this follow-up'}: {short_summary}. "
                f"Draft a follow-up if still waiting{nudge_note}."
            )
            kind_tag = "unv" if is_unverified else "wait"
            person_slug = (person or "item").lower()
            followups.append({
                "id": f"ledger:{kind_tag}:{person_slug}:{_stable_content_hash(kind_tag, person_slug, short_summary)}",
                "_legacyId": f"ledger:{kind_tag}:{idx}:{person_slug}",
                "person": person or "Team",
                "summary": short_summary,
                "source": "Slack",
                "timing": timing,
                "nudged": bool(nudged_label),
                "nudgedLabel": nudged_label or None,
                "away": away_label,
                "urgency": urgency,
                "prefill": prefill,
                "ts": item_ts,
                "_rawText": body,
                "_baselineEpoch": baseline_dt.timestamp() if baseline_dt else None,
            })

    return {
        "ok": True,
        "baselineEpoch": baseline_dt.timestamp() if baseline_dt else None,
        "followups": followups,
        "slackActions": slack_actions,
        "closedItems": closed_items,
        "lastSweep": last_sweep,
        "openTodos": max(open_todos, len(slack_actions)),
        "nudged": nudged,
        "away": away,
        "count": len(followups) + len(slack_actions),
    }


async def collect_slack_ledger(now_dt: dt.datetime, ledger_path: Path | None = None) -> dict[str, Any]:
    path = ledger_path or config.SLACK_SWEEP_LEDGER_FILE
    return await asyncio.to_thread(_read_slack_ledger_sync, path, now_dt.date(), now_dt.tzinfo)


# ---------------------------------------------------------------------------
# Collector 2: Optional Slack Sweep Cache (~/.local/state/aside-relay/slack-sweep-cache.json)
# ---------------------------------------------------------------------------
def _read_slack_cache_sync(cache_path: Path, now_dt: dt.datetime) -> dict[str, Any]:
    if not cache_path.is_file():
        return {
            "ok": False,
            "reason": "missing",
            "followups": [],
            "commitments": [],
            "slackActions": [],
            "personal": [],
            "updatedAt": "",
            "count": 0,
        }
    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return {
            "ok": False,
            "reason": "invalid_json",
            "followups": [],
            "commitments": [],
            "slackActions": [],
            "personal": [],
            "updatedAt": "",
            "count": 0,
        }
    if not isinstance(payload, dict):
        return {
            "ok": False,
            "reason": "invalid_schema",
            "followups": [],
            "commitments": [],
            "slackActions": [],
            "personal": [],
            "updatedAt": "",
            "count": 0,
        }

    now_epoch = now_dt.timestamp()
    today = now_dt.date()
    followups: list[dict[str, Any]] = []
    commitments: list[dict[str, Any]] = []
    slack_actions: list[dict[str, Any]] = []
    personal: list[dict[str, Any]] = []

    updated_dt = _parse_iso(payload.get("updatedAt"), tz=now_dt.tzinfo)
    updated_label = f"{_short_date(updated_dt.date())} {updated_dt.strftime('%H:%M')}" if updated_dt else ""

    # 1. Structured waitingOn / followUps
    for key in ("waitingOn", "followUps", "followups"):
        rows = payload.get(key)
        if not isinstance(rows, list):
            continue
        for idx, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            summary = _clean_text(row.get("summary") or row.get("title"), limit=110)
            url = _clean_text(row.get("url"), limit=300)
            if not summary or is_pr_review_item(summary, url):
                continue
            person = normalize_person(str(row.get("person") or row.get("owner") or "")) or "Team"
            timing = _clean_text(row.get("timing") or row.get("age") or row.get("due") or "Waiting", limit=24)
            nudged_label = _clean_text(row.get("nudgedLabel") or ("Nudged" if row.get("nudged") else ""), limit=20)
            parsed_ts = _parse_iso(row.get("ts"), tz=now_dt.tzinfo)
            ts = parsed_ts.timestamp() if parsed_ts else now_epoch
            followups.append({
                "id": str(row.get("id") or f"slack-fu:{_stable_content_hash('slack-fu', person, summary)}"),
                "person": person,
                "summary": summary,
                "source": _clean_text(row.get("source") or "Slack", limit=18) or "Slack",
                "timing": timing,
                "nudged": bool(row.get("nudged") or nudged_label),
                "nudgedLabel": nudged_label or None,
                "away": None,
                "urgency": "high" if str(row.get("urgency", "")).lower() == "high" else "normal",
                "prefill": _clean_text(row.get("prefill") or f"Check live status for {person}: {summary}", limit=240),
                "ts": ts,
            })

    # 2. Structured commitments
    if isinstance(payload.get("commitments"), list):
        for idx, row in enumerate(payload["commitments"]):
            if not isinstance(row, dict):
                continue
            title = _clean_text(row.get("title") or row.get("action"), limit=110)
            url = _clean_text(row.get("url"), limit=300)
            if not title or is_pr_review_item(title, url):
                continue
            timeline, timeline_kind, due_ts = _classify_timeline(
                str(row.get("due") or row.get("timeline") or ""),
                today,
                default_label="Timeline",
                tz=now_dt.tzinfo,
            )
            commitments.append({
                "id": str(row.get("id") or f"slack-com:{_stable_content_hash('slack-com', title)}"),
                "title": title,
                "source": _clean_text(row.get("source") or "Slack", limit=24) or "Slack",
                "timeline": timeline,
                "timelineKind": timeline_kind,
                "quote": _clean_text(row.get("quote"), limit=120) or None,
                "prefill": _clean_text(row.get("prefill") or f"Check my commitment from Slack: {title}", limit=240),
                "sessionId": None,
                "ts": due_ts,
            })

    # 3. Actionable Slack messages (items / actionItems / work / personal)
    raw_rows: list[tuple[str | None, Any]] = []
    for key in ("actionItems", "items"):
        if isinstance(payload.get(key), list):
            raw_rows.extend((None, item) for item in payload[key])
    for scope_key in VALID_SCOPES:
        if isinstance(payload.get(scope_key), list):
            raw_rows.extend((scope_key, item) for item in payload[scope_key])

    for default_scope, row in raw_rows:
        if not isinstance(row, dict):
            continue
        title = _clean_text(row.get("title"), limit=110)
        url = _clean_text(row.get("url"), limit=300) or None
        full_text = _clean_text(row.get("text"), limit=400)
        thread_context = _clean_text(row.get("threadContext"), limit=260)
        channel = _clean_text(row.get("channel"), limit=60)
        if not title or is_pr_review_item(f"{title} {channel} {full_text} {thread_context}", url or ""):
            continue
        kind = str(row.get("kind") or "reply").strip().lower()
        if kind not in _TODO_KIND_PRIORITY:
            kind = "reply"
        parsed_ts = _parse_iso(row.get("ts"), tz=now_dt.tzinfo)
        ts = parsed_ts.timestamp() if parsed_ts else (
            float(row["ts"]) if isinstance(row.get("ts"), (int, float)) else now_epoch
        )
        age = _clean_text(row.get("age"), limit=16) or _relative_age(ts, now_epoch)
        prefill = _clean_text(row.get("prefill") or f"Handle Slack message: {title}", limit=240)
        scope = classify_scope(
            explicit=row.get("scope") or default_scope,
            link=url or "",
            text=title,
            default=default_scope or "work",
        )
        item = {
            "id": str(row.get("id") or f"slack:{_stable_content_hash('slack', title, url or '')}"),
            "source": "Slack",
            "title": title,
            "age": age,
            "kind": kind,
            "prefill": prefill,
            "url": url,
            "sessionId": None,
            "ts": ts,
        }
        if full_text:
            item["text"] = full_text
        if thread_context:
            item["threadContext"] = thread_context
        if scope == "work":
            slack_actions.append(item)
        else:
            personal.append(item)

    # Live-source context for the freshness rules (newest messages from others, Jira state).
    recent = payload.get("recentActivity") if isinstance(payload.get("recentActivity"), dict) else {}
    inbound = [row for row in (recent.get("inboundMessages") or []) if isinstance(row, dict)]
    jira_statuses = {
        str(k).upper(): v
        for k, v in (payload.get("jiraStatuses") or {}).items()
        if isinstance(v, dict)
    } if isinstance(payload.get("jiraStatuses"), dict) else {}

    total = len(followups) + len(commitments) + len(slack_actions) + len(personal)
    return {
        "ok": True,
        "followups": followups,
        "commitments": commitments,
        "slackActions": slack_actions,
        "personal": personal,
        "updatedAt": updated_label,
        "inboundMessages": inbound,
        "jiraStatuses": jira_statuses,
        "count": total,
    }


async def collect_slack_sweep_cache(now_dt: dt.datetime, cache_path: Path | None = None) -> dict[str, Any]:
    path = cache_path or config.SLACK_SWEEP_CACHE_FILE
    return await asyncio.to_thread(_read_slack_cache_sync, path, now_dt)


# ---------------------------------------------------------------------------
# Collector 3: Hex Action Reports (~/.local/share/hex/action-reports/*.md)
# ---------------------------------------------------------------------------
def _extract_done_override_ids(markdown_text: str) -> set[str]:
    """Detect item IDs (e.g. A2, A5) marked DONE in report prose or ## Update sections."""
    done_ids: set[str] = set()
    for match in re.finditer(r"(?m)^(?:\s*-\s*)?(A\d+)\b[^\n]*\bDONE\b", markdown_text):
        done_ids.add(match.group(1))
    return done_ids


def _read_hex_reports_sync(reports_dir: Path, today: dt.date, tz: dt.tzinfo | None = None) -> dict[str, Any]:
    if not reports_dir.is_dir():
        return {
            "ok": False,
            "reason": "missing",
            "followups": [],
            "commitments": [],
            "oneOnOneMeta": {},
            "processedMeetings": set(),
            "count": 0,
        }

    cutoff_active = today - dt.timedelta(days=14)
    cutoff_recent_undated = today - dt.timedelta(days=7)
    cutoff_1on1 = today - dt.timedelta(days=35)

    followups: list[dict[str, Any]] = []
    commitments: list[dict[str, Any]] = []
    one_on_one_meta: dict[str, dict[str, Any]] = {}
    processed_meetings: set[str] = set()

    try:
        files = sorted(
            reports_dir.glob("*.md"),
            key=lambda p: (_extract_meeting_date(p.name) or dt.date.min, p.name),
            reverse=True,
        )
    except OSError:
        return {
            "ok": False,
            "reason": "read_error",
            "followups": [],
            "commitments": [],
            "oneOnOneMeta": {},
            "processedMeetings": set(),
            "count": 0,
        }

    for path in files:
        file_date, file_dt = _extract_meeting_datetime(path.name, tz=tz)
        if file_date and file_date < cutoff_1on1:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        # Record processed meeting stems/keys
        processed_meetings.add(path.stem.lower())
        if file_date:
            processed_meetings.add(f"{file_date.isoformat()}:{re.sub(r'[^a-z0-9]+', '', path.stem[10:].lower())[:18]}")

        json_blocks = re.findall(r"```json\s*(\{.*?\})\s*```", text, re.DOTALL)
        if not json_blocks:
            # Still capture 1:1 date from filename if applicable
            p_1on1 = _meeting_one_on_one_person(path.stem)
            if p_1on1 and file_date:
                meta = one_on_one_meta.setdefault(p_1on1, {"lastDate": None, "reportDate": None, "topics": []})
                if meta["lastDate"] is None or file_date > meta["lastDate"]:
                    meta["lastDate"] = file_date
            continue

        try:
            payload = json.loads(json_blocks[-1])
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue

        meeting_id = str(payload.get("meeting") or path.stem)
        processed_meetings.add(meeting_id.lower())
        for part in payload.get("parts") or []:
            if isinstance(part, str) and part.strip():
                processed_meetings.add(part.strip().lower())

        meeting_title = _clean_text(payload.get("title") or path.stem, limit=80)
        meeting_date = _parse_date_from_text(str(payload.get("date") or ""), today) or file_date or today
        if meeting_date:
            if "daily" in (meeting_title + " " + path.stem).lower():
                processed_meetings.add(f"daily:{meeting_date.isoformat()}")

        # Track 1:1 last date and whether this file is the person's most recent 1:1 report
        one_on_one_person = _meeting_one_on_one_person(f"{meeting_title} {path.stem}")
        is_latest_1on1_report = False
        if one_on_one_person:
            meta = one_on_one_meta.setdefault(one_on_one_person, {"lastDate": None, "reportDate": None, "topics": []})
            if meta["lastDate"] is None or meeting_date > meta["lastDate"]:
                meta["lastDate"] = meeting_date
            if meta["reportDate"] is None or meeting_date >= meta["reportDate"]:
                if meta["reportDate"] is not None and meeting_date > meta["reportDate"]:
                    meta["topics"] = []
                meta["reportDate"] = meeting_date
                is_latest_1on1_report = True

        if meeting_date < cutoff_active:
            continue

        done_overrides = _extract_done_override_ids(text)
        items = payload.get("items")
        if not isinstance(items, list):
            continue

        source_label = _meeting_source_label(f"{meeting_title} {path.stem}")
        is_1on1_report = source_label.startswith("1:1 ")
        is_daily_standup = (
            not is_1on1_report
            and not one_on_one_person
            and bool(_DAILY_STANDUP_RE.search(f"{meeting_title} {path.stem}"))
        )
        fu_source = "1:1" if is_1on1_report else ("Daily" if source_label == "Daily" else "Meeting")
        meeting_age_days = (today - meeting_date).days
        meeting_working_days = _working_days_between(meeting_date, today)

        for item in items:
            if not isinstance(item, dict):
                continue
            item_id = str(item.get("id") or "")
            if item_id and item_id in done_overrides:
                continue
            execution = item.get("execution") if isinstance(item.get("execution"), dict) else {}
            if str(execution.get("state") or "").strip().lower() == "done":
                continue

            action = _clean_text(item.get("action"), limit=130)
            status = _clean_text(item.get("status"), limit=120)
            if not action:
                continue
            if is_pr_review_item(f"{action} {status}"):
                continue

            group = str(item.get("group") or "").strip().lower()
            due_raw = str(item.get("due") or "").strip()
            move = str(item.get("move") or "").strip().lower()
            evidence = item.get("evidence") if isinstance(item.get("evidence"), dict) else {}
            quote = _clean_text(evidence.get("quote"), limit=110) or None

            # Age out generic same-day daily remarks older than 5 days
            if meeting_age_days > 5 and _EPHEMERAL_DAILY_REMARK_RE.search(f"{action} {quote or ''}"):
                continue

            if group == "you":
                # Skip trivial social notes (e.g. birthday wish)
                if status.lower() == "social" or "birthday" in action.lower():
                    continue
                # Hex marks a commitment `no_nudge` when nothing is left to do (done in the call,
                # superseded, or personal), e.g. "Arlo already took the queue at 10:36".
                if move == "no_nudge":
                    continue
                has_due = bool(due_raw and due_raw.lower() not in ("not stated", "none", "n/a"))
                if not has_due and meeting_date < cutoff_recent_undated:
                    continue
                timeline, timeline_kind, sort_ts = _classify_timeline(
                    due_raw, today, default_label="Open", ref_date=meeting_date,
                    tz=tz,
                )
                title = action[0].upper() + action[1:] if action else action
                short_title = _short_done_title(title, limit=92)
                commitments.append({
                    "id": f"hex-you:{path.stem}:{item_id or _stable_content_hash('hex-you', path.stem, short_title)}",
                    "title": short_title,
                    "source": source_label,
                    "timeline": timeline,
                    "timelineKind": timeline_kind,
                    "quote": quote,
                    "prefill": f"Check status and follow through on my commitment from {meeting_title} ({_short_date(meeting_date)}): {title}",
                    "sessionId": None,
                    "ts": sort_ts,
                    "_itemDate": meeting_date,
                    "_itemDt": file_dt,
                    "_meetingTitle": f"{meeting_title} {path.stem}",
                })
                if one_on_one_person and is_latest_1on1_report:
                    meta = one_on_one_meta[one_on_one_person]
                    meta["topics"].append(_short_done_title(title, limit=64))

            elif group == "others":
                owner = normalize_person(str(item.get("owner") or ""))
                if not owner:
                    continue
                has_due = bool(due_raw and due_raw.lower() not in ("not stated", "none", "n/a"))
                # Count 1:1 open items ONLY from each person's most recent 1:1 report
                if one_on_one_person and is_latest_1on1_report:
                    meta = one_on_one_meta[one_on_one_person]
                    meta["topics"].append(_short_done_title(action[0].upper() + action[1:], limit=64))

                # Historical 1:1 action-report archive items belong in /one-on-one-prep, NOT daily Work Follow-ups
                if is_1on1_report or one_on_one_person:
                    continue

                if move == "no_nudge":
                    continue
                if (
                    is_daily_standup
                    and meeting_working_days > DAILY_OTHER_MAX_WORKING_DAYS
                    and not _DAILY_ESCALATION_RE.search(f"{action} {status} {quote or ''}")
                ):
                    continue
                if not has_due and meeting_date < cutoff_recent_undated:
                    continue

                timeline, timeline_kind, sort_ts = _classify_timeline(
                    due_raw, today, default_label=f"From {_short_date(meeting_date)}", ref_date=meeting_date,
                    tz=tz,
                )
                summary = _short_done_title(action[0].upper() + action[1:], limit=88)
                followups.append({
                    "id": f"hex-oth:{path.stem}:{item_id or _stable_content_hash('hex-oth', path.stem, owner, summary)}",
                    "person": owner,
                    "summary": summary,
                    "source": fu_source,
                    "timing": timeline,
                    "nudged": False,
                    "nudgedLabel": None,
                    "away": None,
                    "urgency": "high" if timeline_kind in ("overdue", "today") else "normal",
                    "prefill": f"Check live status on {owner}'s commitment from {meeting_title} ({_short_date(meeting_date)}): {summary}. Draft a follow-up if still open.",
                    "ts": sort_ts,
                    "_itemDate": meeting_date,
                    "_itemDt": file_dt,
                    "_meetingTitle": f"{meeting_title} {path.stem}",
                })

    return {
        "ok": True,
        "followups": followups,
        "commitments": commitments,
        "oneOnOneMeta": one_on_one_meta,
        "processedMeetings": processed_meetings,
        "count": len(followups) + len(commitments),
    }


async def collect_hex_reports(now_dt: dt.datetime, reports_dir: Path | None = None) -> dict[str, Any]:
    path = reports_dir or config.HEX_ACTION_REPORTS_DIR
    return await asyncio.to_thread(_read_hex_reports_sync, path, now_dt.date(), now_dt.tzinfo)


# ---------------------------------------------------------------------------
# Collector 4: Unprocessed Recent Hex Meetings (~/Documents/Hex Meetings/*.md)
# ---------------------------------------------------------------------------
def _extract_you_transcript_commitments(text: str) -> list[str]:
    """Deterministic zero-token scan of You: / **You** transcript lines for explicit timeline promises."""
    transcript_idx = text.find("## Transcript")
    if transcript_idx < 0:
        return []
    body = text[transcript_idx:]
    matches: list[str] = []
    seen: set[str] = set()

    # Format A: "**You** · 01:41\n<speech>"
    # Format B: "You: <speech>"
    lines = body.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        speech = ""
        if line.startswith("**You**"):
            # Collect following non-empty lines until next speaker header
            chunks: list[str] = []
            j = i + 1
            while j < len(lines) and not lines[j].strip().startswith("**"):
                if lines[j].strip():
                    chunks.append(lines[j].strip())
                j += 1
            speech = " ".join(chunks)
            i = j
        elif line.startswith("You:"):
            speech = line[4:].strip()
            i += 1
        else:
            i += 1
            continue

        if not speech or "?" in speech:
            continue
        for m in _TIMELINE_COMMITMENT_RE.finditer(speech):
            snippet = _clean_text(m.group(0), limit=105)
            if not snippet or is_pr_review_item(snippet):
                continue
            key = re.sub(r"[^a-z0-9]+", "", snippet.lower())[:36]
            if key in seen:
                continue
            seen.add(key)
            matches.append(snippet)
            if len(matches) >= 3:
                return matches
    return matches


def _read_hex_meetings_sync(
    meetings_dir: Path,
    today: dt.date,
    processed_meetings: set[str],
    tz: dt.tzinfo | None = None,
) -> dict[str, Any]:
    if not meetings_dir.is_dir():
        return {
            "ok": False,
            "reason": "missing",
            "commitments": [],
            "oneOnOneMeta": {},
            "count": 0,
        }

    cutoff_recent = today - dt.timedelta(days=7)
    cutoff_1on1 = today - dt.timedelta(days=35)

    commitments: list[dict[str, Any]] = []
    one_on_one_meta: dict[str, dict[str, Any]] = {}

    try:
        files = sorted(
            meetings_dir.glob("*.md"),
            key=lambda p: (_extract_meeting_date(p.name) or dt.date.min, p.name),
            reverse=True,
        )
    except OSError:
        return {
            "ok": False,
            "reason": "read_error",
            "commitments": [],
            "oneOnOneMeta": {},
            "count": 0,
        }

    for path in files:
        meeting_date, meeting_dt = _extract_meeting_datetime(path.name, tz=tz)
        if not meeting_date or meeting_date < cutoff_1on1:
            continue

        # Track 1:1 last date across all recent 1:1 / manager meetings
        p_1on1 = _meeting_one_on_one_person(path.stem)
        is_latest_1on1_meeting = False
        if p_1on1:
            meta = one_on_one_meta.setdefault(p_1on1, {"lastDate": None, "reportDate": None, "topics": []})
            if meta["lastDate"] is None or meeting_date > meta["lastDate"]:
                meta["lastDate"] = meeting_date
            if meta["reportDate"] is None or meeting_date >= meta["reportDate"]:
                if meta["reportDate"] is not None and meeting_date > meta["reportDate"]:
                    meta["topics"] = []
                meta["reportDate"] = meeting_date
                is_latest_1on1_meeting = True

        if meeting_date < cutoff_recent:
            continue

        # Check if already processed in action-reports
        stem_low = path.stem.lower()
        slug_key = f"{meeting_date.isoformat()}:{re.sub(r'[^a-z0-9]+', '', path.stem[10:].lower())[:18]}"
        is_daily = "daily" in stem_low
        already_processed = (
            stem_low in processed_meetings
            or slug_key in processed_meetings
            or (is_daily and f"daily:{meeting_date.isoformat()}" in processed_meetings)
        )
        if already_processed:
            continue

        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        source_label = _meeting_source_label(path.stem, is_transcript=True)
        meeting_items: list[dict[str, Any]] = []
        seen_norms: set[str] = set()

        # 1. Extract structured `- (You)` items from `### Next Steps`
        next_steps_m = re.search(r"### Next Steps\s*\n(.*?)(?:\n### |\n## |\Z)", text, re.DOTALL)
        if next_steps_m:
            for line in next_steps_m.group(1).splitlines():
                m_you = re.match(r"^\s*-\s*\(You\)\s+(.+)$", line)
                if not m_you:
                    continue
                step = re.sub(r"\s*\[(?:decided|proposed|open)[^\]]*\]\s*$", "", m_you.group(1)).strip()
                if not step or is_pr_review_item(step):
                    continue
                if (today - meeting_date).days > 5 and _EPHEMERAL_DAILY_REMARK_RE.search(step):
                    continue
                # Prioritize items with explicit timelines or decided commitments
                has_timeline = bool(re.search(
                    r"\b(?:today|tomorrow|Friday|Monday|Tuesday|Wednesday|Thursday|before\s+\w+|until\s+\w+|in\s+January|next\s+year|Q1|each\s+morning|once\s+\w+\s+submits|probation)\b",
                    step,
                    re.IGNORECASE,
                ))
                if not has_timeline and "[decided" not in line.lower():
                    continue
                timeline, timeline_kind, sort_ts = _classify_timeline(
                    step if has_timeline else "",
                    today,
                    default_label="Transcript",
                    default_kind="transcript",
                    ref_date=meeting_date,
                    tz=tz,
                )
                if timeline_kind == "transcript":
                    sort_ts = float(dt.datetime.combine(meeting_date, dt.time(9, 0), tzinfo=tz).timestamp())
                norm = re.sub(r"[^a-z0-9]+", "", step.lower())[:32]
                if norm in seen_norms:
                    continue
                seen_norms.add(norm)
                short_step = _short_done_title(step, limit=90)
                slot_key = f"hex-meet:{path.stem}:ns:{len(meeting_items)}"
                meeting_items.append({
                    "id": f"hex-meet:{path.stem}:ns:{_stable_content_hash('hex-meet-ns', path.stem, short_step)}",
                    "_legacyId": slot_key,
                    "title": short_step,
                    "source": source_label,
                    "timeline": timeline,
                    "timelineKind": timeline_kind,
                    "quote": None,
                    "prefill": f"Review my commitment from {path.stem}: {short_step}",
                    "sessionId": None,
                    "ts": sort_ts,
                    "_itemDate": meeting_date,
                    "_itemDt": meeting_dt,
                    "_meetingTitle": path.stem,
                })
                if p_1on1 and is_latest_1on1_meeting:
                    meta = one_on_one_meta[p_1on1]
                    meta["topics"].append(_short_done_title(short_step, limit=64))
                if len(meeting_items) >= 2:
                    break

        # 2. If still room, scan **You** / You: transcript lines for explicit timeline promises
        if len(meeting_items) < 2:
            for quote in _extract_you_transcript_commitments(text):
                norm = re.sub(r"[^a-z0-9]+", "", quote.lower())[:32]
                if norm in seen_norms:
                    continue
                seen_norms.add(norm)
                timeline, timeline_kind, sort_ts = _classify_timeline(
                    quote, today, default_label="Transcript", default_kind="transcript", ref_date=meeting_date,
                    tz=tz,
                )
                short_quote = _short_done_title(quote, limit=90)
                slot_key = f"hex-meet:{path.stem}:tr:{len(meeting_items)}"
                meeting_items.append({
                    "id": f"hex-meet:{path.stem}:tr:{_stable_content_hash('hex-meet-tr', path.stem, short_quote)}",
                    "_legacyId": slot_key,
                    "title": short_quote,
                    "source": source_label,
                    "timeline": timeline,
                    "timelineKind": timeline_kind,
                    "quote": quote,
                    "prefill": f"Verify timeline commitment from transcript '{path.stem}': \"{quote}\"",
                    "sessionId": None,
                    "ts": sort_ts,
                    "_itemDate": meeting_date,
                    "_itemDt": meeting_dt,
                    "_meetingTitle": path.stem,
                })
                if len(meeting_items) >= 2:
                    break

        commitments.extend(meeting_items)

    return {
        "ok": True,
        "commitments": commitments,
        "oneOnOneMeta": one_on_one_meta,
        "count": len(commitments),
    }


async def collect_hex_meetings(
    now_dt: dt.datetime,
    processed_meetings: set[str],
    meetings_dir: Path | None = None,
) -> dict[str, Any]:
    path = meetings_dir or config.HEX_MEETINGS_DIR
    return await asyncio.to_thread(_read_hex_meetings_sync, path, now_dt.date(), processed_meetings, now_dt.tzinfo)


# ---------------------------------------------------------------------------
# Collector 5: 1:1 Automation State (config.ONE_ON_ONE_STATE_FILE)
# ---------------------------------------------------------------------------
def _read_one_on_one_state_sync(state_path: Path) -> dict[str, Any]:
    if not state_path.is_file():
        return {"ok": False, "reason": "missing", "lastRun": None, "count": 0}
    last_run: str | None = None
    count = 0
    try:
        for line in state_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict):
                continue
            count += 1
            ts = row.get("finish") or row.get("start")
            if isinstance(ts, str) and ts.strip():
                last_run = ts.strip()
    except OSError:
        return {"ok": False, "reason": "read_error", "lastRun": None, "count": 0}
    return {"ok": True, "lastRun": last_run, "count": count}


async def collect_one_on_one_state(state_path: Path | None = None) -> dict[str, Any]:
    path = state_path or config.ONE_ON_ONE_STATE_FILE
    return await asyncio.to_thread(_read_one_on_one_state_sync, path)


# ---------------------------------------------------------------------------
# Collector 6: The user's brief log (config.BASAL_BRIEF_FILE)
# ---------------------------------------------------------------------------
def _parse_brief_clauses(done_text: str, entry_people: set[str]) -> list[dict[str, Any]]:
    """Split multi-action brief entries on '; ' to prevent cross-clause person/topic leakage."""
    raw_clauses = [c.strip() for c in re.split(r"\s*;\s+", done_text) if c.strip()]
    if not raw_clauses:
        return []
    first_has_comp = bool(_COMPLETION_VERB_RE.search(raw_clauses[0]))
    first_has_fu = bool(_FOLLOWUP_VERB_RE.search(raw_clauses[0]))
    parsed_clauses: list[dict[str, Any]] = []
    for idx, clause in enumerate(raw_clauses):
        explicit_in_clause = _extract_people(clause)
        clause_people = explicit_in_clause if explicit_in_clause else set(entry_people)
        clause_tickets = _extract_tickets(clause)
        clause_tokens = _extract_tokens(clause, exclude_people=clause_people)
        has_comp = bool(_COMPLETION_VERB_RE.search(clause)) or (idx > 0 and not explicit_in_clause and first_has_comp)
        has_fu = bool(_FOLLOWUP_VERB_RE.search(clause)) or (idx > 0 and not explicit_in_clause and first_has_fu)
        parsed_clauses.append({
            "text": clause,
            "people": clause_people,
            "tickets": clause_tickets,
            "tokens": clause_tokens,
            "hasCompletionVerb": has_comp,
            "hasFollowupVerb": has_fu,
        })
    return parsed_clauses


def _read_basal_brief_sync(brief_path: Path, today: dt.date, tz: dt.tzinfo | None = None) -> dict[str, Any]:
    if not brief_path.is_file():
        return {
            "ok": False,
            "reason": "missing",
            "recentEntries": [],
            "count": 0,
        }
    recent_entries: list[dict[str, Any]] = []
    recent_cutoff = today - dt.timedelta(days=14)

    try:
        raw_lines = brief_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {
            "ok": False,
            "reason": "read_error",
            "recentEntries": [],
            "count": 0,
        }

    for line in raw_lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        parsed = _parse_iso(row.get("ts"), tz=tz)
        if parsed is None:
            continue
        if not (recent_cutoff <= parsed.date() <= today):
            continue
        done_full = _clean_text(row.get("done"), limit=500)
        if not done_full:
            continue
        raw_people = [p.strip() for p in (row.get("people") or []) if isinstance(p, str) and p.strip()]

        # Build recent 14-day completion cross-check index across ALL agents (Aside, bb, etc.)
        entry_people = _extract_people(done_full, raw_people)
        clauses = _parse_brief_clauses(done_full, entry_people)
        if clauses:
            recent_entries.append({
                "id": str(row.get("id") or f"brief-{int(parsed.timestamp())}-{len(recent_entries)}"),
                "dt": parsed,
                "date": parsed.date(),
                "ts": parsed.timestamp(),
                "agent": _short_agent(row.get("agent")),
                "done": done_full,
                "people": entry_people,
                "clauses": clauses,
            })

    return {
        "ok": True,
        "recentEntries": recent_entries,
        "count": len(recent_entries),
    }


async def collect_basal_brief(now_dt: dt.datetime, brief_path: Path | None = None) -> dict[str, Any]:
    path = brief_path or config.BASAL_BRIEF_FILE
    return await asyncio.to_thread(_read_basal_brief_sync, path, now_dt.date(), now_dt.tzinfo)


# ---------------------------------------------------------------------------
# Collector 7: Apple Reminders via remindctl (with DueHandoffReminders.app fallback)
# ---------------------------------------------------------------------------
def _normalize_due_handoff_row(row: dict[str, Any]) -> dict[str, Any]:
    """Map a DueHandoffReminders.app JSON row to the remindctl row schema."""
    due_raw = row.get("due_iso") or row.get("due_date")
    has_time = row.get("has_time")
    if isinstance(has_time, bool):
        all_day = not has_time
    elif isinstance(due_raw, str):
        all_day = "T" not in due_raw and " " not in due_raw.strip()
    else:
        all_day = False
    return {
        "id": row.get("id") or "",
        "title": row.get("title") or "",
        "listName": row.get("list") or "",
        "dueDate": due_raw,
        "dueDateIsAllDay": all_day,
        "notes": row.get("notes") or "",
        "isCompleted": False,
        "url": row.get("url"),
        "recurrenceRule": row.get("recurrenceRule") or row.get("recurrence_rule"),
    }


def _partition_due_handoff_rows(
    rows: list[Any],
    *,
    today: dt.date,
    now_epoch: float,
    tz: dt.tzinfo | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Split DueHandoffReminders.app rows into overdue, today, and upcoming buckets."""
    overdue_data: list[dict[str, Any]] = []
    today_data: list[dict[str, Any]] = []
    week_data: list[dict[str, Any]] = []
    for raw_row in rows:
        if not isinstance(raw_row, dict):
            continue
        mapped = _normalize_due_handoff_row(raw_row)
        due_dt = _parse_iso(mapped.get("dueDate"), tz=tz)
        all_day = bool(mapped.get("dueDateIsAllDay"))
        if due_dt is not None:
            is_row_overdue = (
                due_dt.date() < today
                or (not all_day and due_dt.timestamp() < now_epoch)
            )
            is_row_today = due_dt.date() == today
        else:
            is_row_overdue = bool(raw_row.get("is_overdue"))
            is_row_today = bool(raw_row.get("is_due_today"))
        if is_row_overdue:
            overdue_data.append(mapped)
        elif is_row_today:
            today_data.append(mapped)
        else:
            week_data.append(mapped)
    return overdue_data, today_data, week_data


async def _run_due_handoff_reminders(
    app_bundle: Path,
    timeout: float,
) -> tuple[list[Any] | None, str | None]:
    """Invoke pre-authorized DueHandoffReminders.app via background open -g -W -n."""
    if not app_bundle.exists():
        return None, "fallback_missing"
    out_path: Path | None = None
    proc: asyncio.subprocess.Process | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix="aside-relay-rem-",
            suffix=".json",
            delete=False,
        ) as tmp:
            out_path = Path(tmp.name)
        os.chmod(out_path, 0o600)
        cmd = [
            "/usr/bin/open",
            "-g",
            "-W",
            "-n",
            "-a",
            str(app_bundle),
            "--args",
            "--out",
            str(out_path),
            "list",
            "--days",
            "30",
            "--all-lists",
            "--all-due",
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        if proc.returncode != 0:
            err_lines = stderr.decode("utf-8", errors="replace").strip().splitlines()
            return None, f"fallback_exit:{proc.returncode}" + (f":{err_lines[0][:60]}" if err_lines else "")
        raw = (await asyncio.to_thread(out_path.read_text, encoding="utf-8", errors="replace")).strip()
        if not raw:
            return None, "fallback_empty"
        parsed = json.loads(raw)
        if not isinstance(parsed, list):
            return None, "fallback_invalid_json"
        return parsed, None
    except asyncio.TimeoutError:
        if proc is not None and proc.returncode is None:
            proc.kill()
            try:
                await asyncio.wait_for(proc.wait(), timeout=1.0)
            except Exception:
                pass
        return None, "fallback_timeout"
    except json.JSONDecodeError:
        return None, "fallback_invalid_json"
    except FileNotFoundError:
        return None, "fallback_missing"
    except OSError as exc:
        return None, f"fallback_error:{exc.__class__.__name__}"
    finally:
        if out_path is not None:
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass


_DAILY_ROUTINE_TITLE_RE = re.compile(
    r"^(?:pill|clean\s+nose|vitamins?|meds?)$",
    re.IGNORECASE,
)
_PERSONAL_PHYSICAL_ERRAND_RE = re.compile(
    r"(?:"
    r"\b(?:pack(?:ing)?|weigh(?:ing)?|drop[- ]?off|shut\s*down|home\s+shutdown|"
    r"clean(?:ed|ing)?|pill|vitamins?|meds?|call\s+home|pick\s+up|bring\s+to|take\s+to|"
    r"stage\s+passports?|buy\s+grocer)\b|"
    r"\breturn\s+(?!label\b)(?:.{1,45}\bto\s+\S+|dm\b|carpet\s+cleaner\b)"
    r")",
    re.IGNORECASE,
)
_PERSONAL_EMAIL_CHECK_RE = re.compile(
    r"(?:\bcheck\s+h&m\b|\brefund\b|\breturn\s+label\b|"
    # Tax, bank and insurance portals (profile "personal.adminTerms").
    rf"\b(?:{user_profile.term_alternation(user_profile.strings('personal', 'adminTerms'))})\b|"
    r"\breklamation\b|\bwarranty\b|\bpre-?schedule\b|"
    r"\bcheck\s+(?:[^\n]{0,30}\b)?(?:email|gmail|reply|status|banking|tan|2fa)\b)",
    re.IGNORECASE,
)
# Airlines the user flies (profile "personal.airlines").
_AIRLINES = user_profile.term_alternation(user_profile.strings("personal", "airlines"))
_PERSONAL_TRAVEL_CHECKIN_RE = re.compile(
    r"(?:\bonline\s+check-?in\b|\bcheck-?in\s+(?:opens?|for|reminder|flight)\b|"
    rf"\b(?:{_AIRLINES})\b[^\n]{{0,30}}\bcheck-?in\b)",
    re.IGNORECASE,
)
# School items: the child's name (profile "family.child") or a German school subject.
_CHILD_NAME = user_profile.text("family", "child")
_PERSONAL_SCHOOL_RE = re.compile(
    (rf"\[{re.escape(_CHILD_NAME)}\]|\b{re.escape(_CHILD_NAME)}\b|" if _CHILD_NAME else "")
    + r"(?:\bdeutsch\b|\bmathematik\b|\benglisch\b|"
    r"\bethik\b|\belternabend\b|\bklassenarbeit\b|\bklassenfahrt\b|"
    r"\bmedienprävention\b)",
    re.IGNORECASE,
)
_PERSONAL_ACTIONABLE_VERB_RE = re.compile(
    r"\b(?:revise|pack|check|return|book|send|pay|buy|pick\s+up|call|renew|"
    r"confirm|prepare|weigh|drop\s+off|schedule|cancel)\b",
    re.IGNORECASE,
)
_PERSONAL_REM_REF_STEM_RE = re.compile(
    r"\bRef:\s*(?:companion|exam-eve|eve|reminder)-([a-z0-9-]+)",
    re.IGNORECASE,
)
_PERSONAL_DEDUP_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "this", "that", "today", "tomorrow",
    "mon", "tue", "wed", "thu", "fri", "sat", "sun", "jan", "feb", "mar",
    "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec",
    "klassenarbeit", "info", "evening", "reminder", "test", "exam",
})
_REMINDER_UUID_RE = re.compile(r"^[A-Za-z0-9._:-]{4,128}$")

# Personal calendars: profile "personal.calendars" (default: the user's full name) plus generic ones.
PERSONAL_CALENDAR_TITLES: tuple[str, ...] = tuple(dict.fromkeys([
    *(user_profile.strings("personal", "calendars") or [n for n in [user_profile.user_full_name()] if n]),
    "Family",
    "Home",
    "Calendar",
    "Birthdays",
]))
_APPLE_EPOCH_OFFSET = 978307200  # 2001-01-01T00:00:00Z
_PROJECT_DATE_RANGE_RE = re.compile(
    r"\b(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\s+(20\d{2})\b",
    re.IGNORECASE,
)
_PROJECT_LINE_DATE_RE = re.compile(
    r"(?:\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+)?"
    r"\b(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*"
    r"(?:\s+(20\d{2}))?"
    r"(?:\s+(\d{1,2}:\d{2}))?\b",
    re.IGNORECASE,
)
_UNCHECKED_MD_RE = re.compile(r"^\s*[-*]\s*\[\s*\]\s+(.+)$")
_DECISION_NEED_RE = re.compile(
    r"\*\*What\s+I\s+need\s+from\s+you:\*\*\s*([^\n]+)",
    re.IGNORECASE,
)
_DECISION_NOTHING_RE = re.compile(
    r"^(?:nothing|none|no\s+action|n/?a)(?:[\s.!—–-]|$)",
    re.IGNORECASE,
)
_META_CODING_SESSION_RE = re.compile(
    r"(?:\baside-relay\b|\brelay\s+homepage\b|\bworktree\b|\baside\s+code\b|"
    r"\baside\s+retro\b|\bpr-review\b|\bpytest\b|\bplaywright\b|"
    # The work code host (the "github.com/<org>" entries of profile "work.urlPatterns").
    rf"\b(?:{user_profile.term_alternation([u for u in _WORK_URL_PATTERNS if u.lower().startswith('github.com/')])})\b)",
    re.IGNORECASE,
)


def _reminder_occurrence_fields(row: dict[str, Any], due_dt: dt.datetime | None) -> dict[str, Any]:
    """Return public `recurring`/`occurrenceDate` fields for a recurring Apple Reminder row.

    The item id (`due:<uuid>`, `rem:<uuid>`) stays the same across recurrences, so a dismissal
    keyed on it would hide every later occurrence. These fields survive internal-field
    stripping and let a dismissal apply only to the occurrence that was due. Non-recurring
    rows and rows without a due date return an empty dict.
    """
    if not row.get("recurrenceRule") or due_dt is None:
        return {}
    return {"recurring": True, "occurrenceDate": due_dt.date().isoformat()}


def _is_daily_routine_reminder(row: dict[str, Any], title: str) -> bool:
    """Return True if a personal Apple Reminder is a daily recurring habit."""
    recurrence = row.get("recurrenceRule")
    if isinstance(recurrence, dict):
        freq = str(recurrence.get("frequency") or "").strip().lower()
        try:
            interval = int(recurrence.get("interval") or 1)
        except (TypeError, ValueError):
            interval = 1
        if freq == "daily" and interval == 1:
            return True
    return bool(_DAILY_ROUTINE_TITLE_RE.match((title or "").strip()))


def _is_personal_agent_ready(title: str, notes: str = "", source: str = "") -> bool:
    """Return True only for genuine online/email/check-in tasks an agent can execute (never physical errands)."""
    raw_title = (title or "").strip()
    if not raw_title:
        return False
    if _PERSONAL_PHYSICAL_ERRAND_RE.search(raw_title):
        return False
    combined = f"{raw_title} {notes}".strip()
    if _PERSONAL_EMAIL_CHECK_RE.search(combined):
        return True
    if _PERSONAL_TRAVEL_CHECKIN_RE.search(combined):
        return True
    return False


def _personal_prompt_meta(title: str, notes: str = "", source: str = "") -> tuple[bool, str]:
    """Return `(agentReady, tailored_prefill)` for a personal reminder/event/project item."""
    combined = f"{title} {notes}".strip()
    if _is_personal_agent_ready(title, notes=notes, source=source):
        if _PERSONAL_TRAVEL_CHECKIN_RE.search(combined):
            return (
                True,
                f"Prepare check-in and travel status for: {title}. Verify booking details, schedule, and any action needed from me.",
            )
        return (
            True,
            f"Check {user_profile.personal_emails_phrase()} for updates on: {title}. Report current status and any next step needed.",
        )
    if _PERSONAL_SCHOOL_RE.search(combined):
        template = user_profile.text(
            "personal", "schoolPrompt", default="Check the school digest and study plan for: {title}"
        )
        return False, template.replace("{title}", title)
    if source == "Calendar":
        return False, f"Prepare for personal calendar event: {title}"
    if source == "Project":
        return False, f"Review and act on project item: {title}"
    return False, f"Review reminder: {title}"


def _format_coming_up_badge(due_dt: dt.datetime, today: dt.date, *, all_day: bool = False) -> str:
    """Format compact coming-up badge (`Tomorrow · 09:00`, `Thu 17 Dec · 10:25`, `Fri 18 Dec`)."""
    day = due_dt.date()
    time_suffix = "" if all_day else f" · {due_dt.strftime('%H:%M')}"
    if day == today + dt.timedelta(days=1):
        return f"Tomorrow{time_suffix}"
    return f"{due_dt.strftime('%a')} {day.day} {due_dt.strftime('%b')}{time_suffix}"


def _personal_near_dup_tokens(title: str) -> set[str]:
    cleaned = re.sub(r"\b\d{1,2}\.\d{1,2}(?:\.\d{2,4})?\b", " ", (title or "").lower())
    cleaned = re.sub(r"\b\d{1,2}:\d{2}\b", " ", cleaned)
    words = re.findall(r"[a-zäöüß0-9]{3,}", cleaned)
    return {w for w in words if w not in _PERSONAL_DEDUP_STOPWORDS and not w.isdigit()}


def _personal_item_date_key(item: dict[str, Any], tz: dt.tzinfo | None = None) -> str:
    explicit = str(item.get("_dueDate") or "").strip()
    if explicit:
        return explicit
    ts = item.get("ts")
    if isinstance(ts, (int, float)) and ts > 0:
        try:
            return dt.datetime.fromtimestamp(float(ts), tz=tz).date().isoformat()
        except (OSError, OverflowError, ValueError):
            pass
    return ""


def _personal_items_near_duplicate(a: dict[str, Any], b: dict[str, Any], *, require_same_day: bool = True, tz: dt.tzinfo | None = None) -> bool:
    """Return True if two personal items represent the same task/event."""
    # Two independent calendar occurrences can have identical names and times.
    if all(str(item.get("sourceKey") or "").startswith("cal-uuid:") for item in (a, b)):
        return a["sourceKey"] == b["sourceKey"]
    if require_same_day:
        date_a = _personal_item_date_key(a, tz=tz)
        date_b = _personal_item_date_key(b, tz=tz)
        if date_a and date_b and date_a != date_b:
            return False

    norm_a = _normalize_dedup_text(str(a.get("title") or ""))
    norm_b = _normalize_dedup_text(str(b.get("title") or ""))
    if norm_a and norm_a == norm_b:
        return True

    ref_a = str(a.get("_refStem") or "").strip().lower()
    ref_b = str(b.get("_refStem") or "").strip().lower()
    if ref_a and ref_b and ref_a == ref_b:
        return True

    tok_a = _personal_near_dup_tokens(str(a.get("title") or ""))
    tok_b = _personal_near_dup_tokens(str(b.get("title") or ""))
    if not tok_a or not tok_b:
        return False
    overlap = tok_a & tok_b
    min_len = min(len(tok_a), len(tok_b))
    if len(overlap) >= 2 and (len(overlap) / max(1, min_len)) >= 0.65:
        return True
    if len(overlap) >= 3:
        return True
    return False


def _personal_actionability_score(item: dict[str, Any]) -> tuple[int, int, int]:
    """Rank near-duplicate personal reminders to keep the cleaner/more actionable one."""
    title = str(item.get("title") or "")
    has_action_verb = 1 if _PERSONAL_ACTIONABLE_VERB_RE.search(title) else 0
    is_agent_ready = 1 if item.get("agentReady") else 0
    # Prefer reminder over passive date-stamped duplicate; tie-break by cleaner length
    no_parenthetical_date = 0 if re.search(r",\s*\d{1,2}\.\d{1,2}\s*$", title) else 1
    return (has_action_verb, is_agent_ready, no_parenthetical_date)


def _collapse_same_day_personal_reminders(items: list[dict[str, Any]], tz: dt.tzinfo | None = None) -> list[dict[str, Any]]:
    """Collapse near-duplicate personal reminders on the same day, keeping the most actionable."""
    kept: list[dict[str, Any]] = []
    for item in items:
        replaced = False
        matched = False
        for idx, existing in enumerate(kept):
            if _personal_items_near_duplicate(existing, item, require_same_day=True, tz=tz):
                matched = True
                if _personal_actionability_score(item) > _personal_actionability_score(existing):
                    kept[idx] = item
                    replaced = True
                break
        if not matched and not replaced:
            kept.append(item)
    return kept


async def collect_reminders(now_dt: dt.datetime, timeout: float | None = None) -> dict[str, Any]:
    now_epoch = now_dt.timestamp()
    today = now_dt.date()
    coming_up_ceil = today + dt.timedelta(days=3)
    remindctl_timeout = timeout if timeout is not None else config.HOME_SNAPSHOT_SOURCE_TIMEOUT
    fallback_timeout = (
        timeout
        if timeout is not None
        else max(config.HOME_SNAPSHOT_SOURCE_TIMEOUT, 15.0)
    )

    binary = _resolve_binary(_REMINDCTL_CANDIDATES)
    overdue_data: Any = None
    today_data: Any = None
    week_data: Any = None
    remindctl_err: str | None = None

    if not binary:
        remindctl_err = "missing"
    else:
        (overdue_data, overdue_err), (today_data, today_err), (week_data, week_err) = await asyncio.gather(
            _run_json_cmd([binary, "show", "overdue", "--json"], remindctl_timeout),
            _run_json_cmd([binary, "show", "today", "--json"], remindctl_timeout),
            _run_json_cmd([binary, "show", "week", "--json"], remindctl_timeout),
        )
        if overdue_data is None and today_data is None and week_data is None:
            remindctl_err = overdue_err or today_err or week_err or "failed"

    if overdue_data is None and today_data is None and week_data is None:
        app_bundle = Path(config.REMINDERS_APP).expanduser()
        fallback_rows, fallback_err = await _run_due_handoff_reminders(app_bundle, fallback_timeout)
        if fallback_rows is None:
            reason = remindctl_err or fallback_err or "failed"
            if remindctl_err and fallback_err and fallback_err != remindctl_err:
                reason = f"{remindctl_err}; {fallback_err}"
            return {
                "ok": False,
                "reason": reason,
                "workCommitments": [],
                "oneOnOneReminders": {},
                "personal": [],
                "personalComingUp": [],
                "personalRoutines": [],
                "count": 0,
            }
        overdue_data, today_data, week_data = _partition_due_handoff_rows(
            fallback_rows,
            today=today,
            now_epoch=now_epoch,
            tz=now_dt.tzinfo,
        )

    seen: set[str] = set()
    work_commitments: list[dict[str, Any]] = []
    one_on_one_reminders: dict[str, list[str]] = {}
    personal: list[dict[str, Any]] = []
    personal_coming_up: list[dict[str, Any]] = []
    personal_routines: list[dict[str, Any]] = []

    def _add(rows: Any, *, bucket: str) -> None:
        if not isinstance(rows, list):
            return
        for row in rows:
            if not isinstance(row, dict) or row.get("isCompleted"):
                continue
            rid = str(row.get("id") or "")
            title = _clean_text(row.get("title"), limit=110)
            if not title:
                continue
            dedup_key = rid or title.lower()
            if dedup_key in seen:
                continue
            seen.add(dedup_key)

            list_name = _clean_text(row.get("listName"), limit=60)
            notes = _clean_text(row.get("notes"), limit=240)
            url = _clean_text(row.get("url"), limit=300) or None
            combined = f"{title} {notes}".strip()
            due_dt = _parse_iso(row.get("dueDate"), tz=now_dt.tzinfo)
            all_day = bool(row.get("dueDateIsAllDay"))
            occurrence_fields = _reminder_occurrence_fields(row, due_dt)

            # Check HANDOFF block + work keywords + list name
            scope = classify_scope(
                link=url or "",
                list_name=list_name,
                text=combined,
                default="personal",
            )

            is_overdue = (
                bucket == "overdue"
                or (due_dt is not None and due_dt.date() < today)
                or (due_dt is not None and not all_day and due_dt.timestamp() < now_epoch)
            )

            if scope == "work":
                if is_pr_review_item(combined, url or ""):
                    continue
                if is_overdue:
                    timeline, timeline_kind = _format_overdue_label(due_dt, today, all_day=all_day), "overdue"
                elif due_dt is not None and due_dt.date() == today:
                    timeline, timeline_kind = (due_dt.strftime("%H:%M") if not all_day else "Due today"), "today"
                elif due_dt is not None:
                    timeline, timeline_kind = f"Due {_short_date(due_dt.date())}", "soon"
                else:
                    timeline, timeline_kind = "Due today", "today"

                # Check if this reminder belongs to a 1:1 prep
                one_on_one_person = _meeting_one_on_one_person(combined)
                if not one_on_one_person and re.search(r"\b1:1\b|\b1on1\b", combined, re.IGNORECASE):
                    for alias, canonical in _PERSON_ALIASES.items():
                        if len(alias) >= 4 and re.search(rf"\b{re.escape(alias)}\b", combined, re.IGNORECASE):
                            one_on_one_person = canonical
                            break
                if one_on_one_person:
                    one_on_one_reminders.setdefault(one_on_one_person, []).append(_short_done_title(title, limit=64))

                # 1:1 agenda reminders (e.g. "Nolan 1:1: ABC-4636 is now in review") belong in /one-on-one-prep, not daily Commitments
                if _ONE_ON_ONE_AGENDA_TITLE_RE.match(title):
                    continue

                work_commitments.append({
                    "id": f"rem:{dedup_key}",
                    "title": title,
                    "source": f"1:1 {one_on_one_person}" if one_on_one_person else "Reminder",
                    "timeline": timeline,
                    "timelineKind": timeline_kind,
                    "quote": None,
                    "prefill": f"Review and act on work reminder: {title}",
                    "sessionId": None,
                    "ts": due_dt.timestamp() if due_dt else now_epoch,
                    "_dueDate": due_dt.date() if due_dt else None,
                    **occurrence_fields,
                })
            else:
                ref_match = _PERSONAL_REM_REF_STEM_RE.search(notes)
                ref_stem = ref_match.group(1).lower() if ref_match else ""
                is_routine = _is_daily_routine_reminder(row, title)

                if is_routine:
                    # Only fold today/overdue occurrences of daily routines; never crowd comingUp with future Pill rows
                    if bucket == "week":
                        continue
                    if is_overdue:
                        age = _format_overdue_label(due_dt, today, all_day=all_day)
                    elif due_dt is not None and not all_day:
                        age = due_dt.strftime("%H:%M")
                    else:
                        age = "Today"
                    personal_routines.append({
                        "id": f"due:{dedup_key}",
                        "source": "Routine",
                        "title": title,
                        "age": age,
                        "kind": "routine",
                        "overdue": is_overdue,
                        "allDay": all_day,
                        "agentReady": False,
                        "prefill": f"Mark routine reminder handled: {title}",
                        "url": url,
                        "sessionId": None,
                        "ts": due_dt.timestamp() if due_dt else now_epoch,
                        "_dueDate": (due_dt.date() if due_dt else today).isoformat(),
                    })
                    continue

                agent_ready, prefill = _personal_prompt_meta(title, notes=notes, source="Due")

                if bucket == "week":
                    if due_dt is None:
                        continue
                    due_day = due_dt.date()
                    if not (today < due_day <= coming_up_ceil):
                        continue
                    personal_coming_up.append({
                        "id": f"due:{dedup_key}",
                        "source": "Due",
                        "title": title,
                        "age": _format_coming_up_badge(due_dt, today, all_day=all_day),
                        "kind": "due",
                        "overdue": False,
                        "allDay": all_day,
                        "agentReady": agent_ready,
                        "prefill": prefill,
                        "url": url,
                        "sessionId": None,
                        "ts": due_dt.timestamp(),
                        "_dueDate": due_day.isoformat(),
                        "_refStem": ref_stem,
                        **occurrence_fields,
                    })
                    continue

                if is_overdue:
                    age = _format_overdue_label(due_dt, today, all_day=all_day)
                elif due_dt is not None and not all_day:
                    age = due_dt.strftime("%H:%M")
                else:
                    age = "Today"
                personal.append({
                    "id": f"due:{dedup_key}",
                    "source": "Due",
                    "title": title,
                    "age": age,
                    "kind": "due",
                    "overdue": is_overdue,
                    "allDay": all_day,
                    "agentReady": agent_ready,
                    "prefill": prefill,
                    "url": url,
                    "sessionId": None,
                    "ts": due_dt.timestamp() if due_dt else now_epoch,
                    "_dueDate": (due_dt.date() if due_dt else today).isoformat(),
                    "_refStem": ref_stem,
                    **occurrence_fields,
                })

    _add(overdue_data, bucket="overdue")
    _add(today_data, bucket="today")
    _add(week_data, bucket="week")

    personal = _collapse_same_day_personal_reminders(personal, tz=now_dt.tzinfo)
    personal_coming_up = _collapse_same_day_personal_reminders(personal_coming_up, tz=now_dt.tzinfo)
    personal_coming_up.sort(key=lambda item: float(item.get("ts") or 0.0))

    return {
        "ok": True,
        "workCommitments": work_commitments,
        "oneOnOneReminders": one_on_one_reminders,
        "personal": personal,
        "personalComingUp": personal_coming_up,
        "personalRoutines": personal_routines,
        "count": len(work_commitments) + len(personal) + len(personal_coming_up) + len(personal_routines),
    }


async def complete_apple_reminder(item_id: str, *, timeout: float = 5.0) -> bool:
    """Best-effort complete an Apple Reminder when dismissed via `✓` (fail-safe)."""
    if not isinstance(item_id, str) or not item_id.startswith(("due:", "rem:")):
        return False
    raw_uuid = item_id.split(":", 1)[1].strip()
    if not _REMINDER_UUID_RE.match(raw_uuid):
        return False

    # 1. Try remindctl complete <UUID>
    binary = _resolve_binary(_REMINDCTL_CANDIDATES)
    if binary:
        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                binary,
                "complete",
                raw_uuid,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await asyncio.wait_for(proc.communicate(), timeout=timeout)
            if proc.returncode == 0:
                return True
        except asyncio.TimeoutError:
            if proc is not None and proc.returncode is None:
                proc.kill()
                try:
                    await proc.wait()
                except Exception:
                    pass
        except OSError:
            pass

    # 2. Fallback to AppleScript via osascript (passing UUID via argv to avoid injection)
    osascript_bin = "/usr/bin/osascript"
    if not os.path.isfile(osascript_bin):
        return False
    proc2: asyncio.subprocess.Process | None = None
    try:
        proc2 = await asyncio.create_subprocess_exec(
            osascript_bin,
            "-e",
            "on run argv",
            "-e",
            "set targetId to item 1 of argv",
            "-e",
            'tell application "Reminders" to set completed of (first reminder whose id contains targetId) to true',
            "-e",
            "end run",
            "--",
            raw_uuid,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await asyncio.wait_for(proc2.communicate(), timeout=timeout)
        return proc2.returncode == 0
    except asyncio.TimeoutError:
        if proc2 is not None and proc2.returncode is None:
            proc2.kill()
            try:
                await proc2.wait()
            except Exception:
                pass
        return False
    except OSError:
        return False


async def uncomplete_apple_reminder(item_id: str, *, timeout: float = 5.0) -> bool:
    """Best-effort reopen an Apple Reminder when unchecked via Undo (fail-safe)."""
    if not isinstance(item_id, str) or not item_id.startswith(("due:", "rem:")):
        return False
    raw_uuid = item_id.split(":", 1)[1].strip()
    if not _REMINDER_UUID_RE.match(raw_uuid):
        return False

    # 1. Try remindctl edit <UUID> --incomplete (remindctl 0.3.x CLI)
    binary = _resolve_binary(_REMINDCTL_CANDIDATES)
    if binary:
        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                binary,
                "edit",
                raw_uuid,
                "--incomplete",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await asyncio.wait_for(proc.communicate(), timeout=timeout)
            if proc.returncode == 0:
                return True
        except asyncio.TimeoutError:
            if proc is not None and proc.returncode is None:
                proc.kill()
                try:
                    await proc.wait()
                except Exception:
                    pass
        except OSError:
            pass

    # 2. Fallback to AppleScript via osascript
    osascript_bin = "/usr/bin/osascript"
    if not os.path.isfile(osascript_bin):
        return False
    proc2: asyncio.subprocess.Process | None = None
    try:
        proc2 = await asyncio.create_subprocess_exec(
            osascript_bin,
            "-e",
            "on run argv",
            "-e",
            "set targetId to item 1 of argv",
            "-e",
            'tell application "Reminders" to set completed of (first reminder whose id contains targetId) to false',
            "-e",
            "end run",
            "--",
            raw_uuid,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await asyncio.wait_for(proc2.communicate(), timeout=timeout)
        return proc2.returncode == 0
    except asyncio.TimeoutError:
        if proc2 is not None and proc2.returncode is None:
            proc2.kill()
            try:
                await proc2.wait()
            except Exception:
                pass
        return False
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Killable child processes for reads that macOS TCC can block indefinitely
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class KillableResult:
    """Outcome of `run_killable_sync`.

    `returncode` is None when the child could not be started or was killed on timeout;
    `timed_out` is True only when the deadline expired and the process group was killed.
    """

    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool


def _kill_process_group(proc: subprocess.Popen) -> None:
    """SIGKILL the child's whole process group (it was started with `start_new_session=True`)."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def run_killable_sync(
    cmd: list[str],
    *,
    timeout: float,
    input_text: str | None = None,
    reap_grace: float = 1.0,
) -> KillableResult:
    """Run `cmd` in its own session with a hard deadline and never block past it.

    `subprocess.run(timeout=...)` can hang in `communicate()` when grandchildren keep the
    pipes open, and a thread blocked in `open()` on a TCC-protected path cannot be cancelled.
    This helper starts the child with `start_new_session=True`, and on timeout SIGKILLs the
    whole process group, waits at most `reap_grace` seconds to reap it, then abandons it.
    """
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except (OSError, ValueError) as exc:
        return KillableResult(None, "", type(exc).__name__, False)
    try:
        stdout, stderr = proc.communicate(input_text, timeout=max(0.01, float(timeout)))
        return KillableResult(proc.returncode, stdout or "", stderr or "", False)
    except subprocess.TimeoutExpired:
        _kill_process_group(proc)
        try:
            proc.communicate(timeout=max(0.01, float(reap_grace)))
        except (subprocess.TimeoutExpired, OSError, ValueError):
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass
        return KillableResult(None, "", "", True)
    except (OSError, ValueError) as exc:
        _kill_process_group(proc)
        return KillableResult(None, "", type(exc).__name__, False)


_CALENDAR_CHILD_SCRIPT = r'''
import json, os, sqlite3, sys
from contextlib import closing
from urllib.parse import quote
req = json.loads(sys.stdin.read())
path = req["path"]
if not os.path.exists(path):
    print(json.dumps({"error": "missing"}))
    raise SystemExit(0)
uri = "file:" + quote(os.path.realpath(path), safe="/") + "?mode=ro"
rows = []
try:
    with closing(sqlite3.connect(uri, uri=True, timeout=1.0)) as conn:
        columns = {col[1] for col in conn.execute('PRAGMA table_info(CalendarItem)')}
        for q in req["queries"]:
            try:
                sql = q["sql"]
                if "has_recurrences" in columns:
                    sql += q.get("with_recurrence_flag", "")
                rows.extend(list(r) for r in conn.execute(sql, q["params"]).fetchall())
            except sqlite3.Error:
                if not q.get("optional"):
                    raise
except (sqlite3.Error, OSError) as exc:
    print(json.dumps({"error": "sqlite:" + type(exc).__name__}))
    raise SystemExit(0)
print(json.dumps({"rows": rows}, default=str))
'''


def _query_calendar_rows_in_child(
    db_path: Path,
    queries: list[dict[str, Any]],
    *,
    timeout: float,
) -> tuple[list[list[Any]] | None, str | None]:
    """Run read-only Calendar.sqlitedb queries in a short-lived child with a hard deadline.

    Opening `~/Library/Group Containers/group.com.apple.calendar/...` can block forever in
    `open()` while macOS waits for a kTCCServiceSystemPolicyAppData consent answer, so the
    open happens in a killable child instead of the caller's thread. Returns `(rows, None)`
    or `(None, reason)` where reason is `missing`, `timeout`, `sqlite:<Error>` or `child:<why>`.
    """
    request = json.dumps({"path": str(db_path), "queries": queries})
    result = run_killable_sync(
        [sys.executable, "-I", "-S", "-c", _CALENDAR_CHILD_SCRIPT],
        timeout=timeout,
        input_text=request,
    )
    if result.timed_out:
        return None, "timeout"
    if result.returncode is None:
        return None, f"child:{result.stderr or 'spawn'}"
    if result.returncode != 0:
        return None, f"child:exit{result.returncode}"
    try:
        parsed = json.loads((result.stdout or "").strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        return None, "child:invalid"
    if not isinstance(parsed, dict):
        return None, "child:invalid"
    if parsed.get("error"):
        return None, str(parsed["error"])
    rows = parsed.get("rows")
    if not isinstance(rows, list):
        return None, "child:invalid"
    return [row for row in rows if isinstance(row, list) and len(row) in (7, 8, 9)], None


def _all_day_calendar_date(epoch: float, tz: dt.tzinfo | None) -> dt.date:
    """Return the calendar day an all-day Calendar.sqlitedb timestamp stands for, in any zone.

    `CalendarItem` keeps floating all-day starts at UTC midnight, while `OccurrenceCache`
    keeps them at local midnight of the zone the cache was built in (21 Dec 18:30Z for
    22 Dec at UTC+05:30). A timestamp that is local midnight in the reference zone or the
    system zone resolves to that local day. Anything else resolves to the nearest UTC
    midnight, which covers floating rows and caches built in any zone within 12 hours of UTC.
    """
    midnight = dt.time(0, 0)
    for zone in (tz, None):
        try:
            local = dt.datetime.fromtimestamp(epoch, tz=zone) if zone else dt.datetime.fromtimestamp(epoch).astimezone()
        except (OSError, OverflowError, ValueError):
            continue
        if local.time() == midnight:
            return local.date()
    nearest_midnight = round(epoch / 86400.0) * 86400.0
    return dt.datetime.fromtimestamp(nearest_midnight, tz=dt.timezone.utc).date()


_FLOATING_TZ = "_float"


def _floating_wall_clock(start_epoch: float, day_epoch: float | None, tz: dt.tzinfo | None) -> dt.datetime:
    """Return a floating timed event's start as the same wall-clock time in `tz`.

    Floating events (`start_tz == "_float"`) have no zone of their own. `CalendarItem`
    stores their wall-clock start as if it were UTC (`day_epoch` is None). `OccurrenceCache`
    stores the instant of that wall-clock time in the zone the cache was built in, and its
    `day` column is local midnight of that zone. The cache zone is the reference or system
    zone whose midnight `day_epoch` is, else the zone implied by the nearest UTC midnight.
    """
    if day_epoch is None:
        wall = dt.datetime.fromtimestamp(start_epoch, tz=dt.timezone.utc).replace(tzinfo=None)
        return wall.replace(tzinfo=tz)
    midnight = dt.time(0, 0)
    for zone in (tz, None):
        try:
            day_local = (
                dt.datetime.fromtimestamp(day_epoch, tz=zone) if zone else dt.datetime.fromtimestamp(day_epoch).astimezone()
            )
            if day_local.time() != midnight:
                continue
            start_local = dt.datetime.fromtimestamp(start_epoch, tz=day_local.tzinfo)
        except (OSError, OverflowError, ValueError):
            continue
        return start_local.replace(tzinfo=None).replace(tzinfo=tz)
    offset = round(day_epoch / 86400.0) * 86400.0 - day_epoch
    wall = dt.datetime.fromtimestamp(start_epoch + offset, tz=dt.timezone.utc).replace(tzinfo=None)
    return wall.replace(tzinfo=tz)


# ---------------------------------------------------------------------------
# Collector 7b: Personal Calendar via read-only Calendar.sqlitedb + cache fallback
# ---------------------------------------------------------------------------
def read_personal_calendar_events_sync(
    db_path: Path,
    now_dt: dt.datetime,
    *,
    days_ahead: int = 3,
    timeout: float | None = None,
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Read raw personal calendar events from Calendar.sqlitedb (returns `(events, None)` or `(None, reason)`).

    The database is opened in a killable child process bounded by `timeout` seconds
    (default `config.PERSONAL_CALENDAR_READ_TIMEOUT`), so a pending TCC/AppData consent
    prompt yields `(None, "timeout")` instead of blocking the caller forever.

    All-day dates come from `_all_day_calendar_date`. The occurrence start is its stable
    identity, even on continuation days. `endDate` is the last covered date (inclusive).

    macOS leaves `occurrence_start_date` NULL on an occurrence's first-day row and keeps its
    start in `occurrence_date`; continuation-day rows carry the start in
    `occurrence_start_date`. Each row therefore starts at their COALESCE, which brings in
    recurring events whose `CalendarItem` master lies outside the window. A row that
    repeats a `CalendarItem` event on the same day is dropped by its `(UUID, date)` key.

    Timed events with `start_tz == "_float"` keep their wall-clock time in the reference
    zone (see `_floating_wall_clock`); zone-bound timed events keep their instant.
    """
    deadline = config.PERSONAL_CALENDAR_READ_TIMEOUT if timeout is None else float(timeout)
    tz = now_dt.tzinfo or _local_now().tzinfo
    today = now_dt.date()
    ceil_date = today + dt.timedelta(days=max(1, int(days_ahead)))
    today_start = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    # Allow the DB cache zone and the viewing zone to be on opposite sides of UTC.
    window_start_apple = (today_start - dt.timedelta(hours=27)).timestamp() - _APPLE_EPOCH_OFFSET
    window_end_apple = (
        today_start + dt.timedelta(days=max(1, int(days_ahead)) + 1, hours=27)
    ).timestamp() - _APPLE_EPOCH_OFFSET

    placeholders = ",".join("?" for _ in PERSONAL_CALENDAR_TITLES)
    params = [*PERSONAL_CALENDAR_TITLES, window_start_apple, window_end_apple]
    queries = [
        {
            "sql": f"""
                SELECT ci.UUID, ci.summary, ci.description, ci.start_date, ci.end_date,
                       ci.all_day, c.title, NULL, ci.start_tz
                FROM CalendarItem ci
                JOIN Calendar c ON c.ROWID = ci.calendar_id
                WHERE c.title IN ({placeholders})
                  AND ci.start_date IS NOT NULL
                  AND COALESCE(ci.end_date, ci.start_date) >= ? AND ci.start_date < ?
                  AND COALESCE(ci.hidden, 0) = 0
                  AND COALESCE(ci.status, 0) != 3
                ORDER BY ci.start_date ASC
                """,
            "params": params,
            "optional": False,
        },
        {
            "sql": f"""
                SELECT ci.UUID, ci.summary, ci.description,
                       COALESCE(oc.occurrence_start_date, oc.occurrence_date),
                       oc.occurrence_end_date, ci.all_day, c.title, oc.day, ci.start_tz
                FROM OccurrenceCache oc
                JOIN CalendarItem ci ON ci.ROWID = oc.event_id
                JOIN Calendar c ON c.ROWID = oc.calendar_id
                WHERE c.title IN ({placeholders})
                  AND COALESCE(oc.occurrence_start_date, oc.occurrence_date) IS NOT NULL
                  AND COALESCE(oc.day, oc.occurrence_start_date, oc.occurrence_date) >= ?
                  AND COALESCE(oc.day, oc.occurrence_start_date, oc.occurrence_date) < ?
                  AND COALESCE(ci.hidden, 0) = 0
                  AND COALESCE(ci.status, 0) != 3
                """,
            # For one-off all-day events the master already carries authoritative
            # floating dates. A stale +13/+14 cache from before travel can otherwise
            # look like a second, earlier range. Older schemas still use both reads.
            "with_recurrence_flag": " AND (ci.all_day != 1 OR ci.has_recurrences IS NOT 0 OR ci.start_date IS NULL)",
            "params": params,
            "optional": True,
        },
    ]
    raw_rows, query_err = _query_calendar_rows_in_child(db_path, queries, timeout=deadline)
    if raw_rows is None:
        return None, query_err or "error"

    events: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    for row in raw_rows:
        uuid_raw, summary_raw, desc_raw, start_raw, end_raw, all_day_raw, cal_title_raw = row[:7]
        day_raw = row[7] if len(row) > 7 else None
        floating = (row[8] if len(row) > 8 else None) == _FLOATING_TZ
        summary = _clean_text(summary_raw, limit=110)
        if not summary:
            continue
        desc = _clean_text(desc_raw, limit=200)
        cal_title = _clean_text(cal_title_raw, limit=40)
        if classify_scope(text=f"{summary} {desc}".strip(), default="personal") == "work":
            continue
        if is_pr_review_item(summary):
            continue
        try:
            start_epoch = float(start_raw) + _APPLE_EPOCH_OFFSET
        except (TypeError, ValueError):
            continue
        all_day = bool(all_day_raw)
        if all_day:
            # oc.day indexes the cache, not the event. Both the master and every
            # continuation must resolve to the same start, including after midnight.
            event_date = _all_day_calendar_date(start_epoch, tz)
            end_date = event_date
            if end_raw is not None:
                try:
                    # Calendar uses 23:59:59 or an exclusive midnight. Normalize to
                    # the boundary before resolving its civil date (including DST).
                    boundary = round((float(end_raw) + _APPLE_EPOCH_OFFSET) / 60) * 60
                    end_date = max(event_date, _all_day_calendar_date(boundary, tz) - dt.timedelta(days=1))
                except (OSError, OverflowError, TypeError, ValueError):
                    pass
            event_dt = dt.datetime(event_date.year, event_date.month, event_date.day, 0, 0, tzinfo=tz)
        elif floating:
            day_epoch: float | None = None
            if day_raw is not None:
                try:
                    day_epoch = float(day_raw) + _APPLE_EPOCH_OFFSET
                except (TypeError, ValueError):
                    day_epoch = None
            try:
                event_dt = _floating_wall_clock(start_epoch, day_epoch, tz)
            except (OSError, OverflowError, ValueError):
                continue
            event_date = event_dt.date()
        else:
            event_dt = dt.datetime.fromtimestamp(start_epoch, tz=tz)
            event_date = event_dt.date()

        if (end_date if all_day else event_date) < today or event_date > ceil_date:
            continue

        dedup_key = (str(uuid_raw or summary.lower()).strip().lower(), event_date.isoformat())
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)

        events.append({
            "uuid": _clean_text(uuid_raw, limit=80),
            "calendar": cal_title,
            "summary": summary,
            "description": desc,
            "date": event_date.isoformat(),
            **({"endDate": end_date.isoformat()} if all_day else {}),
            "startAt": event_dt.isoformat(timespec="seconds"),
            "startTimestamp": round(event_dt.timestamp(), 3),
            "allDay": all_day,
        })

    events.sort(key=lambda ev: float(ev.get("startTimestamp") or 0.0))
    return events, None


def _is_imported_stay(ev: dict[str, Any]) -> bool:
    return bool(ev.get("allDay") and str(ev.get("summary") or "").startswith("Stay at ")
                and "automatically created events" in str(ev.get("description") or "").lower())


def _calendar_occurrences(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Bridge pre-range personal caches until the next successful calendar read.

    Old rows lack endDate, so adjacent days might be real repeats. Only reconstruct
    one-off imported lodging reservations, never ordinary calendar series. A new
    cache writes endDate even for one-day occurrences and needs no inference.
    """
    result = []
    legacy: dict[str, list[dict[str, Any]]] = {}
    for ev in events:
        if not isinstance(ev, dict):
            continue
        if ("endDate" not in ev and ev.get("uuid") and _is_imported_stay(ev)
                and _valid_iso_day(ev.get("date"))):
            legacy.setdefault(str(ev["uuid"]).lower(), []).append(ev)
        else:
            result.append(ev)
    for rows in legacy.values():
        previous = None
        for row in sorted(rows, key=lambda r: r["date"]):
            day = dt.date.fromisoformat(_valid_iso_day(row["date"]))
            if previous is None or (day - previous).days > 1:
                result.append(dict(row))
            result[-1]["endDate"] = day.isoformat()
            previous = day
    return result


def _build_personal_calendar_buckets(
    events: list[dict[str, Any]],
    now_dt: dt.datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Project raw personal calendar event dicts into `(today_items, coming_up_items)`."""
    tz = now_dt.tzinfo or _local_now().tzinfo
    today = now_dt.date()
    ceil_date = today + dt.timedelta(days=3)

    today_items: list[dict[str, Any]] = []
    coming_up_items: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()

    for ev in _calendar_occurrences(events):
        summary = _clean_text(ev.get("summary") or ev.get("title"), limit=110)
        if not summary:
            continue
        desc = _clean_text(ev.get("description") or ev.get("notes"), limit=200)
        cal_title = _clean_text(ev.get("calendar") or ev.get("calendarTitle") or "Calendar", limit=40)
        if classify_scope(text=f"{summary} {desc}".strip(), default="personal") == "work":
            continue
        if is_pr_review_item(summary):
            continue

        all_day = bool(ev.get("allDay") or ev.get("all_day"))
        event_dt: dt.datetime | None = None
        event_date: dt.date | None = None

        raw_date = str(ev.get("date") or "").strip()[:10]
        if all_day and raw_date:
            try:
                event_date = dt.date.fromisoformat(raw_date)
                event_dt = dt.datetime(event_date.year, event_date.month, event_date.day, 0, 0, tzinfo=tz)
            except ValueError:
                event_date = None

        if event_dt is None:
            raw_ts = ev.get("startTimestamp")
            if raw_ts is None:
                raw_ts = ev.get("ts")
            if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool) and raw_ts > 0:
                try:
                    epoch = float(raw_ts)
                    if epoch > 1e12:
                        epoch /= 1000.0
                    if all_day:
                        event_date = dt.datetime.fromtimestamp(epoch, tz=tz).date()
                        event_dt = dt.datetime(event_date.year, event_date.month, event_date.day, 0, 0, tzinfo=tz)
                    else:
                        event_dt = dt.datetime.fromtimestamp(epoch, tz=tz)
                        event_date = event_dt.date()
                except (OSError, OverflowError, ValueError):
                    event_dt = None

        if event_dt is None and isinstance(ev.get("startAt"), str):
            parsed = _parse_iso(ev["startAt"], tz=tz)
            if parsed is not None:
                event_dt = parsed
                event_date = event_dt.date()

        if event_dt is None or event_date is None:
            continue
        last_day = _valid_iso_day(ev.get("endDate")) if all_day else ""
        end_date = max(event_date, dt.date.fromisoformat(last_day)) if last_day else event_date
        in_transit_grace = (not all_day) and (event_dt >= now_dt - dt.timedelta(hours=3))
        if (end_date < today and not in_transit_grace) or event_date > ceil_date:
            continue

        uuid_raw = str(ev.get("uuid") or "").strip()
        dedup_key = ((uuid_raw or summary).lower(), event_date.isoformat())
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)

        legacy_cal_id = f"cal:{_stable_content_hash(cal_title, summary, event_date.isoformat())}"
        # An email importer can mistake a lower-case gerund in a greeting for
        # a venue. Don't invent a property name or rewrite user-authored events.
        if _is_imported_stay(ev) and re.fullmatch(r"Stay at [a-z]+ing", summary):
            summary = "Hotel stay"
        agent_ready, prefill = _personal_prompt_meta(summary, notes=desc, source="Calendar")
        if uuid_raw:
            item_id = f"cal:{_stable_content_hash(cal_title, uuid_raw, event_date.isoformat())}"
            source_key: str | None = f"cal-uuid:{uuid_raw.lower()}:{event_date.isoformat()}"
        else:
            item_id = legacy_cal_id
            source_key = None
        if end_date > event_date:
            same_month = (event_date.year, event_date.month) == (end_date.year, end_date.month)
            start = str(event_date.day) if same_month else _short_date(event_date)
            age = f"{start}–{_short_date(end_date)}"
        elif event_date <= today:
            age = "Today" if all_day else event_dt.strftime("%H:%M")
        else:
            age = _format_coming_up_badge(event_dt, today, all_day=all_day)
        row_dict: dict[str, Any] = {
            "id": item_id,
            "source": "Calendar",
            "title": summary,
            "age": age,
            "kind": "event",
            "overdue": False,
            "allDay": all_day,
            "agentReady": agent_ready,
            "prefill": prefill,
            "url": None,
            "sessionId": None,
            "ts": event_dt.timestamp(),
            "_dueDate": event_date.isoformat(),
            "occurrenceDate": event_date.isoformat(),
        }
        if source_key:
            row_dict["sourceKey"] = source_key
            row_dict["_legacyId"] = legacy_cal_id
        bucket = today_items if event_date <= today else coming_up_items
        bucket.append(row_dict)

    today_items.sort(key=lambda item: float(item.get("ts") or 0.0))
    coming_up_items.sort(key=lambda item: float(item.get("ts") or 0.0))
    return today_items, coming_up_items


def _read_cached_personal_calendar_sync(cache_path: Path) -> list[dict[str, Any]] | None:
    """Read cached `calendarEvents` from personal-cache.json (returns None if unavailable)."""
    if not cache_path.is_file():
        return None
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    raw = data.get("calendarEvents")
    if not isinstance(raw, list):
        return None
    return [row for row in raw if isinstance(row, dict)]


def _read_personal_calendar_sync(
    db_path: Path,
    now_dt: dt.datetime,
    *,
    cache_path: Path | None = None,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Build personal calendar buckets from the live DB (killable child read) or the personal-cache fallback."""
    live_events, live_err = read_personal_calendar_events_sync(db_path, now_dt, days_ahead=3, timeout=timeout)
    if live_err == "timeout":
        log.warning(
            "personal calendar read timed out; serving cached events (TCC/AppData approval pending?) path=%s",
            db_path,
        )
    if live_events is not None:
        today_items, coming_up_items = _build_personal_calendar_buckets(live_events, now_dt)
        if today_items or coming_up_items:
            return {
                "ok": True,
                "today": today_items,
                "comingUp": coming_up_items,
                "count": len(today_items) + len(coming_up_items),
            }
        # Live DB returned empty: check personal-cache.json fallback if it has active events
        cached_events = _read_cached_personal_calendar_sync(cache_path or config.PERSONAL_CACHE_PATH)
        if cached_events:
            c_today, c_coming_up = _build_personal_calendar_buckets(cached_events, now_dt)
            if c_today or c_coming_up:
                return {
                    "ok": True,
                    "source": "cache",
                    "today": c_today,
                    "comingUp": c_coming_up,
                    "count": len(c_today) + len(c_coming_up),
                }
        return {
            "ok": True,
            "today": [],
            "comingUp": [],
            "count": 0,
        }

    # Live Calendar.sqlitedb failed (e.g. TCC-denied under launchd): fall back to personal-cache.json
    cached_events = _read_cached_personal_calendar_sync(cache_path or config.PERSONAL_CACHE_PATH)
    if cached_events is not None:
        c_today, c_coming_up = _build_personal_calendar_buckets(cached_events, now_dt)
        return {
            "ok": True,
            "source": "cache",
            "today": c_today,
            "comingUp": c_coming_up,
            "count": len(c_today) + len(c_coming_up),
        }

    return {"ok": False, "reason": live_err or "missing", "today": [], "comingUp": [], "count": 0}


async def collect_personal_calendar(
    now_dt: dt.datetime,
    *,
    db_path: Path | None = None,
    cache_path: Path | None = None,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Collect personal calendar buckets off the event loop; the DB read is bounded by `timeout` seconds."""
    target = db_path or config.PERSONAL_CALENDAR_DB
    resolved_cache = cache_path or config.PERSONAL_CACHE_PATH
    return await asyncio.to_thread(
        _read_personal_calendar_sync,
        target,
        now_dt,
        cache_path=resolved_cache,
        timeout=timeout,
    )


# ---------------------------------------------------------------------------
# Collector 7c: Active iCloud Project Pulse (~/Library/Mobile Documents/.../Projects/*.md)
# ---------------------------------------------------------------------------
def _parse_project_line_datetime(
    text: str,
    today: dt.date,
    tz: dt.tzinfo | None,
) -> tuple[dt.date, dt.datetime, bool] | None:
    m = _PROJECT_LINE_DATE_RE.search(text)
    if not m:
        return None
    day_num = int(m.group(1))
    month_num = _MONTHS.get(m.group(2).lower())
    if not month_num:
        return None
    year_num = int(m.group(3)) if m.group(3) else today.year
    try:
        parsed_date = dt.date(year_num, month_num, day_num)
    except ValueError:
        return None
    # Handle year wraparound (e.g. Dec looking at Jan)
    if not m.group(3) and (today - parsed_date).days > 180:
        try:
            parsed_date = dt.date(today.year + 1, month_num, day_num)
        except ValueError:
            return None
    time_raw = m.group(4)
    if time_raw:
        hh_str, mm_str = time_raw.split(":", 1)
        hh, mm = int(hh_str), int(mm_str)
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return parsed_date, dt.datetime(parsed_date.year, parsed_date.month, parsed_date.day, hh, mm, tzinfo=tz), False
    return parsed_date, dt.datetime(parsed_date.year, parsed_date.month, parsed_date.day, 0, 0, tzinfo=tz), True


def _clean_project_task_title(raw_line: str) -> str:
    """Strip markdown emphasis and leading bold date prefix from an unchecked project line."""
    text = re.sub(r"[*_`]+", "", raw_line).strip()
    # Strip leading "Tue 15 Dec 10:00:" / "Wed 16 Dec 09:00 CET:" prefix
    text = re.sub(
        r"^(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+)?"
        r"\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*"
        r"(?:\s+20\d{2})?"
        r"(?:\s+\d{1,2}:\d{2}(?:\s*(?:CET|CEST|IST|UTC))?)?\s*[:\-–—]\s*",
        "",
        text,
        flags=re.IGNORECASE,
    )
    # Trim trailing parenthetical notes like "(Alex/Jordan)" or long explanatory sub-clauses
    text = _OWNER_NOTE_RE.sub("", text)
    return _clean_text(text, limit=110)


def _read_personal_projects_sync(
    projects_dir: Path,
    now_dt: dt.datetime,
) -> dict[str, Any]:
    if not projects_dir.is_dir():
        return {"ok": False, "reason": "missing", "today": [], "comingUp": [], "activeProject": None, "count": 0}

    tz = now_dt.tzinfo or _local_now().tzinfo
    today = now_dt.date()
    ceil_date = today + dt.timedelta(days=3)
    cutoff_epoch = (now_dt - dt.timedelta(days=14)).timestamp()

    try:
        md_files = sorted(
            projects_dir.glob("*.md"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return {"ok": False, "reason": "unreadable", "today": [], "comingUp": [], "activeProject": None, "count": 0}

    today_items: list[dict[str, Any]] = []
    coming_up_items: list[dict[str, Any]] = []
    best_project: tuple[int, dict[str, Any]] | None = None

    for md_path in md_files:
        try:
            st = md_path.stat()
            if st.st_mtime < cutoff_epoch:
                continue
            content = md_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        heading_match = re.search(r"^#\s+(.+)$", content, re.MULTILINE)
        raw_title = heading_match.group(1).strip() if heading_match else md_path.stem
        if classify_scope(text=f"{md_path.stem} {raw_title}", default="personal") == "work":
            continue
        short_title = _clean_text(raw_title.split(",", 1)[0].strip() or md_path.stem, limit=40)

        open_count = 0
        for line in content.splitlines():
            m = _UNCHECKED_MD_RE.match(line)
            if not m:
                continue
            open_count += 1
            body = m.group(1).strip()
            # Only look at explicit date prefix near the start of the checklist item (first 48 chars)
            parsed = _parse_project_line_datetime(body[:48], today, tz)
            if parsed is None:
                continue
            item_date, item_dt, all_day = parsed
            if item_date < today or item_date > ceil_date:
                continue
            clean_title = _clean_project_task_title(body)
            if not clean_title:
                continue
            # Skip work-scoped sub-bullets inside a personal trip checklist (e.g. "Work out-of-office & team handover")
            if classify_scope(text=clean_title, default="personal") == "work":
                continue

            agent_ready, prefill = _personal_prompt_meta(clean_title, source="Project")
            item_id = f"proj:{_stable_content_hash(md_path.stem, item_date.isoformat(), clean_title)}"
            if item_date == today:
                today_items.append({
                    "id": item_id,
                    "source": "Project",
                    "title": clean_title,
                    "age": "Today" if all_day else item_dt.strftime("%H:%M"),
                    "kind": "project",
                    "overdue": False,
                    "allDay": all_day,
                    "agentReady": agent_ready,
                    "prefill": prefill,
                    "url": None,
                    "sessionId": None,
                    "ts": item_dt.timestamp(),
                    "_dueDate": item_date.isoformat(),
                })
            else:
                coming_up_items.append({
                    "id": item_id,
                    "source": "Project",
                    "title": clean_title,
                    "age": _format_coming_up_badge(item_dt, today, all_day=all_day),
                    "kind": "project",
                    "overdue": False,
                    "allDay": all_day,
                    "agentReady": agent_ready,
                    "prefill": prefill,
                    "url": None,
                    "sessionId": None,
                    "ts": item_dt.timestamp(),
                    "_dueDate": item_date.isoformat(),
                })

        # Compute countdown badge if heading/filename has a start date within [today, today+14d]
        badge = ""
        sort_rank = 999
        date_match = _PROJECT_DATE_RANGE_RE.search(f"{raw_title} {md_path.stem}")
        if date_match:
            d_day = int(date_match.group(1))
            d_mon = _MONTHS.get(date_match.group(2).lower())
            d_yr = int(date_match.group(3))
            if d_mon:
                try:
                    start_date = dt.date(d_yr, d_mon, d_day)
                    delta = (start_date - today).days
                    if 0 <= delta <= 14:
                        badge = f"{short_title} · Today" if delta == 0 else f"{short_title} · {delta}d"
                        sort_rank = delta
                except ValueError:
                    pass
        if not badge and open_count > 0:
            badge = f"{short_title} · {open_count} open"
            sort_rank = 50

        if badge:
            proj_meta = {
                "title": short_title,
                "badge": badge,
                "openCount": open_count,
                "path": str(md_path),
            }
            # Date range in the heading ("18 Dec 2026 to 11 Jan 2027") feeds the compass travel mode
            range_dates: list[dt.date] = []
            for rm in _PROJECT_DATE_RANGE_RE.finditer(raw_title):
                r_mon = _MONTHS.get(rm.group(2).lower())
                if not r_mon:
                    continue
                try:
                    range_dates.append(dt.date(int(rm.group(3)), r_mon, int(rm.group(1))))
                except ValueError:
                    continue
            if len(range_dates) >= 2 and range_dates[0] <= range_dates[1]:
                proj_meta["startDate"] = range_dates[0].isoformat()
                proj_meta["endDate"] = range_dates[1].isoformat()
            if best_project is None or sort_rank < best_project[0]:
                best_project = (sort_rank, proj_meta)

    today_items.sort(key=lambda item: float(item.get("ts") or 0.0))
    coming_up_items.sort(key=lambda item: float(item.get("ts") or 0.0))
    return {
        "ok": True,
        "today": today_items,
        "comingUp": coming_up_items,
        "activeProject": best_project[1] if best_project else None,
        "count": len(today_items) + len(coming_up_items),
    }


async def collect_personal_projects(
    now_dt: dt.datetime,
    *,
    projects_dir: Path | None = None,
) -> dict[str, Any]:
    target = projects_dir or config.PERSONAL_PROJECTS_DIR
    return await asyncio.to_thread(_read_personal_projects_sync, target, now_dt)


# ---------------------------------------------------------------------------
# Collector 7d: Open Personal Aside Decisions via read-only state.db
# ---------------------------------------------------------------------------
def _read_personal_decisions_sync(
    state_db_path: Path,
    now_dt: dt.datetime,
    *,
    limit: int = 3,
) -> dict[str, Any]:
    if not state_db_path.is_file():
        return {"ok": False, "reason": "missing", "decisions": [], "count": 0}

    now_epoch = now_dt.timestamp()
    cutoff_epoch = int((now_dt - dt.timedelta(days=7)).timestamp())
    try:
        resolved = state_db_path.resolve()
    except OSError:
        resolved = state_db_path
    uri = f"file:{quote(str(resolved), safe='/')}?mode=ro"

    rows: list[tuple[Any, Any, Any, Any]] = []
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=1.0)) as conn:
            # Select ONLY the latest turn of each non-archived root session so any newer user turn supersedes it
            rows = conn.execute(
                """
                SELECT s.id, s.title, t.finished_at, t.final_assistant_message
                FROM sessions s
                JOIN session_turns t ON t.session_id = s.id
                WHERE s.parent_id IS NULL
                  AND s.archived_at IS NULL
                  AND t.id = (
                    SELECT t2.id
                    FROM session_turns t2
                    WHERE t2.session_id = s.id
                    ORDER BY COALESCE(t2.finished_at, t2.started_at, t2.id) DESC, t2.id DESC
                    LIMIT 1
                  )
                  AND t.finished_at IS NOT NULL
                  AND t.final_assistant_message IS NOT NULL
                  AND t.finished_at >= ?
                ORDER BY t.finished_at DESC
                LIMIT 40
                """,
                (cutoff_epoch,),
            ).fetchall()
    except (sqlite3.Error, OSError) as exc:
        return {"ok": False, "reason": f"sqlite:{type(exc).__name__}", "decisions": [], "count": 0}

    decisions: list[dict[str, Any]] = []
    for sid_raw, title_raw, finished_raw, msg_raw in rows:
        sid = str(sid_raw or "").strip()
        if not sid:
            continue
        asst_text = home_vetting._extract_turn_message_text(msg_raw, preferred_role="assistant")
        if not asst_text:
            continue
        match = _DECISION_NEED_RE.search(asst_text)
        if not match:
            continue
        need_text = re.sub(r"[*_`]+", "", match.group(1)).strip()
        if not need_text or _DECISION_NOTHING_RE.match(need_text):
            continue

        session_title = _clean_text(title_raw or "Aside chat", limit=60)
        combined = f"{session_title} {need_text}"
        if _META_CODING_SESSION_RE.search(combined) or is_pr_review_item(combined):
            continue
        if classify_scope(text=combined, default="personal") == "work":
            continue

        try:
            fin_epoch = float(finished_raw)
            if fin_epoch > 1e12:
                fin_epoch /= 1000.0
        except (TypeError, ValueError):
            fin_epoch = now_epoch

        compact_need = _clean_text(need_text, limit=85)
        full_title = _clean_text(f"{session_title} — {compact_need}", limit=120)
        decisions.append({
            "id": f"dec:{_stable_content_hash(sid, need_text)}",
            "source": "Decision",
            "title": full_title,
            "age": _relative_age(fin_epoch, now_epoch),
            "kind": "decision",
            "overdue": False,
            "allDay": False,
            "agentReady": False,
            "prefill": "",
            "url": None,
            "sessionId": sid,
            "ts": fin_epoch,
        })
        if len(decisions) >= limit:
            break

    return {
        "ok": True,
        "decisions": decisions,
        "count": len(decisions),
    }


async def collect_personal_decisions(
    now_dt: dt.datetime,
    *,
    state_db_path: Path | None = None,
) -> dict[str, Any]:
    target = state_db_path or config.ASIDE_STATE_DB
    return await asyncio.to_thread(_read_personal_decisions_sync, target, now_dt)


# ---------------------------------------------------------------------------
# Collector 7e: Personal Email & Delivery Signals (personal-cache.json, 0 tokens)
# ---------------------------------------------------------------------------
# Airlines and booking references (profile "personal.bookingRefs") mark travel mail.
_MAIL_TRAVEL_RE = re.compile(
    rf"\b(?:{_AIRLINES})\b|\bflight\b|\btrain\b|\bbooking\b|\bthefork\b|"
    rf"\b(?:{user_profile.term_alternation(user_profile.strings('personal', 'bookingRefs'))})\b",
    re.IGNORECASE,
)


def _mail_watch_source_label(item: dict[str, Any], bucket: str) -> str:
    combined = f"{item.get('subject') or ''} {item.get('snippet') or ''}"
    if bucket == "returnsAndClaims":
        if re.search(r"\brefund\b|\berstattung\b|\brückerstattung\b", combined, re.IGNORECASE):
            return "Refund"
        if re.search(r"\breklamation\b|\bgewährleistung\b|\bwarranty\b|\bh&m\b", combined, re.IGNORECASE):
            return "Claim"
        return "Return"
    if _MAIL_TRAVEL_RE.search(combined):
        return "Travel"
    return "Admin"


def _read_personal_cache_sync(
    cache_path: Path,
    now_dt: dt.datetime,
) -> dict[str, Any]:
    if not cache_path.is_file():
        return {
            "ok": False,
            "reason": "missing",
            "deliveries": [],
            "mailWatch": [],
            "schoolDigest": [],
            "count": 0,
        }
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return {
            "ok": False,
            "reason": "corrupt",
            "deliveries": [],
            "mailWatch": [],
            "schoolDigest": [],
            "count": 0,
        }
    if not isinstance(data, dict):
        return {
            "ok": False,
            "reason": "invalid",
            "deliveries": [],
            "mailWatch": [],
            "schoolDigest": [],
            "count": 0,
        }

    today = now_dt.date()
    tz = now_dt.tzinfo or _local_now().tzinfo
    now_epoch = now_dt.timestamp()

    def _row_ts_and_age(row: dict[str, Any]) -> tuple[float, str, float | None]:
        raw_ts = row.get("timestamp")
        parsed_dt: dt.datetime | None = None
        if isinstance(raw_ts, (int, float)) and raw_ts > 0:
            epoch = float(raw_ts)
            if epoch > 1e12:
                epoch /= 1000.0
            try:
                parsed_dt = dt.datetime.fromtimestamp(epoch, tz=tz)
            except (OSError, OverflowError, ValueError):
                parsed_dt = None
        if parsed_dt is None and isinstance(row.get("date"), str):
            parsed_dt = _parse_iso(row["date"], tz=tz)
        if parsed_dt is None:
            return now_epoch, "Today", None
        timestamp = parsed_dt.timestamp()
        if parsed_dt.date() == today:
            return timestamp, "Today", timestamp
        return timestamp, _short_date(parsed_dt.date()), timestamp

    deliveries: list[dict[str, Any]] = []
    for row in data.get("deliveries") or []:
        if not isinstance(row, dict):
            continue
        subject = _clean_text(row.get("subject"), limit=100)
        if not subject:
            continue
        account = _clean_text(row.get("account"), limit=60).lower()
        tid = str(row.get("id") or "").strip()
        ts, age, _ = _row_ts_and_age(row)
        deliveries.append({
            "id": f"deliv:{_stable_content_hash(account, tid or subject)}",
            **({"sourceKey": f"gmail:{account}:{tid.lower()}"} if tid else {}),
            "source": "Delivery",
            "title": subject,
            "age": age,
            "kind": "delivery",
            "overdue": False,
            "allDay": True,
            "agentReady": False,
            "account": account or None,
            "prefill": f"Check delivery tracking in {account or 'personal Gmail'} for: {subject}",
            "url": None,
            "sessionId": None,
            "ts": ts,
        })

    mail_watch: list[dict[str, Any]] = []
    seen_mail_ids: set[str] = set()
    for bucket_key in ("returnsAndClaims", "travelAndAdmin"):
        for row in data.get(bucket_key) or []:
            if not isinstance(row, dict):
                continue
            subject = _clean_text(row.get("subject"), limit=100)
            if not subject:
                continue
            account = _clean_text(row.get("account"), limit=60).lower()
            tid = str(row.get("id") or "").strip()
            item_id = f"mail:{_stable_content_hash(account, tid or subject)}"
            if item_id in seen_mail_ids:
                continue
            seen_mail_ids.add(item_id)
            ts, age, source_ts = _row_ts_and_age(row)
            source_label = _mail_watch_source_label(row, bucket_key)
            mail_watch.append({
                "id": item_id,
                **({"sourceKey": f"gmail:{account}:{tid.lower()}"} if tid else {}),
                "source": source_label,
                "title": subject,
                "age": age,
                "kind": "mail",
                "_mailCategory": bucket_key,
                "_mailText": home_vetting.sanitize_text(row.get("snippet"), limit=300),
                "_mailTimestamp": source_ts,
                "overdue": False,
                "allDay": True,
                "agentReady": True,
                "account": account or None,
                "prefill": f"Check {account or user_profile.personal_emails_phrase()} for email '{subject}' and tell me what action is needed.",
                "url": None,
                "sessionId": None,
                "ts": ts,
            })

    mail_watch.sort(key=lambda item: -float(item.get("ts") or 0.0))
    school_digest = [
        {
            "subject": _clean_text(row.get("subject"), limit=100),
            "date": _clean_text(row.get("date"), limit=30),
        }
        for row in (data.get("schoolDigest") or [])
        if isinstance(row, dict) and row.get("subject")
    ][:3]

    return {
        "ok": True,
        "updatedAt": str(data.get("updatedAt") or ""),
        "deliveries": deliveries[:6],
        "mailWatch": mail_watch[:10],
        "schoolDigest": school_digest,
        "count": len(deliveries) + len(mail_watch),
    }


async def collect_personal_cache(
    now_dt: dt.datetime,
    *,
    cache_path: Path | None = None,
) -> dict[str, Any]:
    target = cache_path or config.PERSONAL_CACHE_PATH
    return await asyncio.to_thread(_read_personal_cache_sync, target, now_dt)


# ---------------------------------------------------------------------------
# Collector 8: Active/Pending Aside Sessions & Paused Follow-ups
# ---------------------------------------------------------------------------
def _read_paused_followups_sync(followups_path: Path) -> list[dict[str, Any]]:
    if not followups_path.is_file():
        return []
    try:
        raw = json.loads(followups_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return []
    sessions_map = raw.get("sessions") if isinstance(raw, dict) else None
    if not isinstance(sessions_map, dict):
        return []
    out: list[dict[str, Any]] = []
    for session_id, state in sessions_map.items():
        if not isinstance(session_id, str) or not isinstance(state, dict):
            continue
        items = state.get("items")
        if not isinstance(items, list) or not items:
            continue
        has_error = any(isinstance(it, dict) and it.get("status") == "error" for it in items)
        if state.get("paused") or has_error:
            first_prompt = next((it.get("prompt", "") for it in items if isinstance(it, dict) and it.get("prompt")), "")
            out.append({"sessionId": session_id, "prompt": _clean_text(first_prompt, limit=90), "hasError": has_error})
    return out


async def collect_aside_pending(
    now_dt: dt.datetime,
    *,
    list_sessions_fn: Callable[[], Awaitable[dict[str, Any]]] | None = None,
    followup_queue: Any = None,
) -> dict[str, Any]:
    now_epoch = now_dt.timestamp()
    work_commitments: list[dict[str, Any]] = []
    personal: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    source_ok = False

    if list_sessions_fn is not None:
        try:
            listing = await asyncio.wait_for(list_sessions_fn(), timeout=config.HOME_SNAPSHOT_SOURCE_TIMEOUT)
            source_ok = True
        except Exception:
            listing = None
        items = listing.get("items") if isinstance(listing, dict) else None
        if isinstance(items, list):
            for session in items:
                if not isinstance(session, dict) or session.get("archived"):
                    continue
                sid = session.get("id")
                if not isinstance(sid, str) or not sid or sid in seen_ids:
                    continue
                status = str(session.get("status") or "")
                suspension = session.get("suspensionKind")
                unread = bool(session.get("unread"))
                if suspension or status in ("waiting", "suspended"):
                    kind = "reply"
                    timeline = "Needs reply"
                    t_kind = "today"
                elif unread:
                    kind = "action"
                    timeline = "Open chat"
                    t_kind = "timeline"
                else:
                    continue
                seen_ids.add(sid)
                title = _clean_text(session.get("title") or session.get("lastPrompt") or "Aside session", limit=90)
                mtime = session.get("mtime")
                ts = float(mtime) if isinstance(mtime, (int, float)) else now_epoch
                scope = classify_scope(text=title, default="work")
                if scope == "work":
                    if is_pr_review_item(title):
                        continue
                    # Work "Needs you" counts only chats waiting on the user's input or approval.
                    # An unread chat whose last turn finished is a result to read, not a request.
                    if kind != "reply":
                        continue
                    work_commitments.append({
                        "id": f"aside:{sid}",
                        "title": title,
                        "source": "Chat",
                        "timeline": timeline,
                        "timelineKind": t_kind,
                        "quote": None,
                        "prefill": "",
                        "sessionId": sid,
                        "ts": ts,
                    })
                else:
                    personal.append({
                        "id": f"aside:{sid}",
                        "source": "Aside",
                        "title": title,
                        "age": _relative_age(ts, now_epoch),
                        "kind": kind,
                        "prefill": "",
                        "url": None,
                        "sessionId": sid,
                        "ts": ts,
                    })

    paused_rows: list[dict[str, Any]] = []
    if followup_queue is not None and isinstance(getattr(followup_queue, "_sessions", None), dict):
        source_ok = True
        for sid, state in list(followup_queue._sessions.items()):
            items = state.get("items") if isinstance(state, dict) else None
            if not isinstance(items, list) or not items:
                continue
            has_error = any(isinstance(it, dict) and it.get("status") == "error" for it in items)
            if state.get("paused") or has_error:
                first_prompt = next((it.get("prompt", "") for it in items if isinstance(it, dict) and it.get("prompt")), "")
                paused_rows.append({"sessionId": sid, "prompt": _clean_text(first_prompt, limit=90), "hasError": has_error})
    elif list_sessions_fn is None:
        paused_rows = await asyncio.to_thread(_read_paused_followups_sync, config.FOLLOWUPS_FILE)
        source_ok = True

    for row in paused_rows:
        sid = row["sessionId"]
        if sid in seen_ids:
            continue
        seen_ids.add(sid)
        title = row["prompt"] or "Paused follow-up in Aside"
        scope = classify_scope(text=title, default="work")
        if scope == "work":
            if is_pr_review_item(title):
                continue
            work_commitments.append({
                "id": f"followup:{sid}",
                "title": f"Follow-up paused: {title}" if not title.startswith("Paused") else title,
                "source": "Chat",
                "timeline": "Paused",
                "timelineKind": "today",
                "quote": None,
                "prefill": "",
                "sessionId": sid,
                "ts": now_epoch,
            })
        else:
            personal.append({
                "id": f"followup:{sid}",
                "source": "Aside",
                "title": f"Follow-up paused: {title}" if not title.startswith("Paused") else title,
                "age": "now",
                "kind": "reply",
                "prefill": "",
                "url": None,
                "sessionId": sid,
                "ts": now_epoch,
            })

    return {
        "ok": source_ok,
        "workCommitments": work_commitments,
        "personal": personal,
        "count": len(work_commitments) + len(personal),
    }


# ---------------------------------------------------------------------------
# Completion Cross-Check, Deduplication, Sorting, and Synthesis
# ---------------------------------------------------------------------------
def _dedup_key(person: str, text: str) -> str:
    ticket = _TICKET_KEY_RE.search(text)
    if ticket:
        return f"{person.lower()}:{ticket.group(0).upper()}"
    words = re.findall(r"[a-z0-9]{3,}", text.lower())
    return f"{person.lower()}:{' '.join(words[:5])}"


def _strip_internal_fields(
    items: list[dict[str, Any]],
    *,
    keep_legacy_id: bool = False,
) -> list[dict[str, Any]]:
    if keep_legacy_id:
        return [
            {k: v for k, v in item.items() if not k.startswith("_") or k == "_legacyId"}
            for item in items
        ]
    return [{k: v for k, v in item.items() if not k.startswith("_")} for item in items]


def _strip_snapshot_internal_fields(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of snapshot with all private `_`-prefixed keys (including `_legacyId`) stripped."""
    scopes = snapshot.get("scopes")
    if not isinstance(scopes, dict):
        return snapshot
    next_scopes: dict[str, Any] = {}
    work = scopes.get("work")
    if isinstance(work, dict):
        next_work = {
            **work,
            "followups": _strip_internal_fields([it for it in (work.get("followups") or []) if isinstance(it, dict)]),
            "commitments": _strip_internal_fields([it for it in (work.get("commitments") or []) if isinstance(it, dict)]),
            "slackActions": _strip_internal_fields([it for it in (work.get("slackActions") or []) if isinstance(it, dict)]),
            "later": _strip_internal_fields([it for it in (work.get("later") or []) if isinstance(it, dict)]),
            "todo": _strip_internal_fields([it for it in (work.get("todo") or []) if isinstance(it, dict)]),
        }
        if "comingUp" in work:
            next_work["comingUp"] = _strip_internal_fields([it for it in (work.get("comingUp") or []) if isinstance(it, dict)])
        next_scopes["work"] = next_work
    personal = scopes.get("personal")
    if isinstance(personal, dict):
        next_scopes["personal"] = {
            **personal,
            "overdue": _strip_internal_fields([it for it in (personal.get("overdue") or []) if isinstance(it, dict)]),
            "needsMe": _strip_internal_fields([it for it in (personal.get("needsMe") or []) if isinstance(it, dict)]),
            "comingUp": _strip_internal_fields([it for it in (personal.get("comingUp") or []) if isinstance(it, dict)]),
            "routines": _strip_internal_fields([it for it in (personal.get("routines") or []) if isinstance(it, dict)]),
            "mailWatch": _strip_internal_fields([it for it in (personal.get("mailWatch") or []) if isinstance(it, dict)]),
            "later": _strip_internal_fields([it for it in (personal.get("later") or []) if isinstance(it, dict)]),
            "todo": _strip_internal_fields([it for it in (personal.get("todo") or []) if isinstance(it, dict)]),
        }
    return {**snapshot, "scopes": {**scopes, **next_scopes}}


def _normalize_dedup_text(text: str) -> str:
    stripped = re.sub(r"^[A-Za-z]+\s*[:\-–—]\s*", "", (text or "").strip())
    return re.sub(r"[^a-z0-9]+", "", (stripped or text or "").lower())


def _item_signature(item: dict[str, Any], *, is_followup: bool = False) -> dict[str, Any]:
    primary_text = str(item.get("summary") if is_followup else item.get("title") or "")
    raw_text = str(item.get("_rawText") or "")
    meeting_title = str(item.get("_meetingTitle") or "")
    url = _normalize_url(item.get("url"))
    explicit_people = [str(item.get("person"))] if is_followup and item.get("person") else []
    combined_for_people = " ".join(part for part in (primary_text, raw_text, meeting_title) if part)
    people = _extract_people(combined_for_people, explicit_people)
    tickets = _extract_tickets(f"{primary_text} {raw_text}")
    tokens = _extract_tokens(primary_text, exclude_people=people)
    rare_tokens = tokens - _COMMON_DEDUP_TOKENS - _JIRA_STATUS_WORDS
    return {
        "normText": _normalize_dedup_text(primary_text),
        "url": url,
        "slackThreadTs": _extract_slack_thread_ts(f"{primary_text} {raw_text}", url),
        "tickets": tickets,
        "people": people,
        "tokens": tokens,
        "rareTokens": rare_tokens,
    }


def _signatures_are_duplicate(sig_a: dict[str, Any], sig_b: dict[str, Any]) -> bool:
    """Return True when two items represent the same underlying task or thread."""
    # 1. Exact normalized text match (or substantial prefix match)
    na, nb = sig_a["normText"], sig_b["normText"]
    if na and nb:
        if na == nb:
            return True
        shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
        if len(shorter) >= 24 and longer.startswith(shorter):
            return True

    # 2. Shared Slack URL or thread timestamp
    if sig_a["url"] and sig_b["url"] and sig_a["url"] == sig_b["url"]:
        return True
    if sig_a["slackThreadTs"] and sig_b["slackThreadTs"] and sig_a["slackThreadTs"] == sig_b["slackThreadTs"]:
        return True

    # Disjoint-ticket guard: explicitly different Jira tickets are distinct items
    ta, tb = sig_a["tickets"], sig_b["tickets"]
    if ta and tb and ta.isdisjoint(tb):
        return False

    pa, pb = sig_a["people"], sig_b["people"]
    shared_people = pa & pb

    # 3. Shared Jira ticket key + same person (or compatible missing person)
    if ta and tb and (ta & tb):
        if shared_people or not pa or not pb:
            return True

    # 4. Same person + high token overlap (>= 0.5 Jaccard or >= 2 shared rare content tokens)
    tok_a, tok_b = sig_a["tokens"], sig_b["tokens"]
    inter = tok_a & tok_b
    union = tok_a | tok_b
    jaccard = (len(inter) / len(union)) if union else 0.0
    rare_inter = sig_a["rareTokens"] & sig_b["rareTokens"]

    if shared_people:
        if (jaccard >= 0.5 and len(inter) >= 2) or len(rare_inter) >= 2:
            return True
        return False

    # Same-scope items with no named person (e.g. Personal reminders or undated tasks)
    if not pa and not pb:
        if (jaccard >= 0.5 and len(inter) >= 3) or (len(rare_inter) >= 3 and jaccard >= 0.4):
            return True

    return False


def _dedup_items(
    items: list[dict[str, Any]],
    *,
    is_followup: bool = False,
    existing_sigs: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Deduplicate items within the list and against higher-priority existing signatures."""
    accepted: list[dict[str, Any]] = []
    accepted_sigs: list[dict[str, Any]] = list(existing_sigs or [])
    for item in items:
        sig = _item_signature(item, is_followup=is_followup)
        if any(_signatures_are_duplicate(sig, prev) for prev in accepted_sigs):
            continue
        accepted.append(item)
        accepted_sigs.append(sig)
    return accepted, accepted_sigs


def _is_commitment_completed(
    item: dict[str, Any],
    brief_entries: list[dict[str, Any]],
    closed_items: list[dict[str, Any]],
    tz: dt.tzinfo | None = None,
) -> bool:
    """Zero-token check: suppress already-completed meeting/huddle commitments via the brief log & ledger."""
    item_id = str(item.get("id") or "")
    # Never suppress live Aside chat sessions or unprocessed transcript placeholders
    if item.get("sessionId") or item_id.endswith(":unprocessed"):
        return False

    title = str(item.get("title") or "")
    meeting_title = str(item.get("_meetingTitle") or "")
    source = str(item.get("source") or "")
    item_people = _extract_people(f"{title} {source} {meeting_title}")
    item_tickets = _extract_tickets(title)
    item_tokens = _extract_tokens(title, exclude_people=item_people)

    # IMPORTANT guard: NEVER suppress future-dated remindctl reminders based on earlier brief entries.
    if item_id.startswith("rem:"):
        due_date = item.get("_dueDate")
        if due_date is None and isinstance(item.get("ts"), (int, float)):
            due_date = dt.datetime.fromtimestamp(float(item["ts"]), tz=tz).date()
        # Reminders are managed directly by Apple Reminders completion status; only suppress if
        # due_date <= entry_date AND brief explicitly closed the exact Jira ticket or marked it complete.
        for entry in brief_entries:
            if due_date is not None and due_date > entry["date"]:
                continue
            for clause in entry["clauses"]:
                if not clause["hasCompletionVerb"]:
                    continue
                if item_tickets and (item_tickets & clause["tickets"]):
                    if re.search(r"\b(?:closed|done|completed|marked[^.\n]*complete)\b", clause["text"], re.IGNORECASE):
                        return True
        return False

    # Meeting / Huddle / Hex commitments (hex-you:*, hex-meet:*)
    if not (item_id.startswith("hex-you:") or item_id.startswith("hex-meet:")):
        return False

    item_date = item.get("_itemDate")
    item_dt = item.get("_itemDt")
    if item_date is None:
        item_date = _extract_meeting_date(item_id.split(":", 1)[-1])

    for entry in brief_entries:
        if item_dt is not None:
            if entry["dt"] < item_dt:
                continue
        elif item_date is not None:
            if entry["date"] < item_date:
                continue

        for clause in entry["clauses"]:
            if not clause["hasCompletionVerb"]:
                continue
            # Disjoint-ticket guard
            if item_tickets and clause["tickets"] and item_tickets.isdisjoint(clause["tickets"]):
                continue
            # Match A: shared Jira ticket + completion verb
            if item_tickets and (item_tickets & clause["tickets"]):
                return True
            # Match B: shared person + high-specificity domain token, >= 2 content words, or direct action object
            shared_people = item_people & clause["people"]
            if not shared_people:
                continue
            shared_tokens = item_tokens & clause["tokens"]
            if shared_tokens & _HIGH_SPECIFICITY_TOKENS:
                return True
            if len(shared_tokens) >= 2:
                return True
            if shared_tokens & _DIRECT_ACTION_TOKENS:
                return True

    # Also check ledger.md "## Closed this sweep"
    for closed in closed_items:
        if item_tickets and closed["tickets"] and item_tickets.isdisjoint(closed["tickets"]):
            continue
        if item_tickets and (item_tickets & closed["tickets"]):
            return True
        if item_people & closed["people"]:
            shared = (item_tokens & closed["tokens"]) - _JIRA_STATUS_WORDS
            if len(shared) >= 2 or (not item_tickets and bool(shared & _HIGH_SPECIFICITY_TOKENS)):
                return True

    return False


def _is_followup_completed_or_cooled_down(
    item: dict[str, Any],
    brief_entries: list[dict[str, Any]],
    closed_items: list[dict[str, Any]],
    now_dt: dt.datetime,
) -> bool:
    """Suppress follow-ups closed in ledger.md or already nudged/followed up in the brief log within 24h."""
    person = str(item.get("person") or "")
    summary = str(item.get("summary") or "")
    raw_text = str(item.get("_rawText") or "")
    fu_people = _extract_people(f"{person} {summary}", [person] if person else None)
    fu_tickets = _extract_tickets(f"{summary} {raw_text}")
    fu_tokens = _extract_tokens(summary, exclude_people=fu_people)

    # 1. Ledger "## Closed this sweep"
    for closed in closed_items:
        if fu_tickets and closed["tickets"] and fu_tickets.isdisjoint(closed["tickets"]):
            continue
        if fu_tickets and (fu_tickets & closed["tickets"]):
            return True
        if fu_people & closed["people"]:
            shared = (fu_tokens & closed["tokens"]) - _JIRA_STATUS_WORDS
            if len(shared) >= 2 or (not fu_tickets and bool(shared & _HIGH_SPECIFICITY_TOKENS)):
                return True

    # 2. 24-hour nudge/follow-up cooldown against the brief log
    cooldown_cutoff = now_dt - dt.timedelta(hours=24)
    upper_bound = now_dt + dt.timedelta(minutes=5)
    for entry in brief_entries:
        if entry["dt"] < cooldown_cutoff or entry["dt"] > upper_bound:
            continue
        for clause in entry["clauses"]:
            if not (clause["hasFollowupVerb"] or clause["hasCompletionVerb"]):
                continue
            if is_pr_review_item(clause["text"]):
                continue
            if fu_tickets and clause["tickets"] and fu_tickets.isdisjoint(clause["tickets"]):
                continue
            if not (fu_people & clause["people"]):
                continue
            if fu_tickets and (fu_tickets & clause["tickets"]):
                return True
            shared_topic = (fu_tokens & clause["tokens"]) - _JIRA_STATUS_WORDS
            if not fu_tickets and bool(shared_topic & _HIGH_SPECIFICITY_TOKENS):
                return True
            if len(shared_topic) >= 2:
                return True

    return False


def _merge_followups(
    ledger_items: list[dict[str, Any]],
    cache_items: list[dict[str, Any]],
    hex_items: list[dict[str, Any]],
    nudged_map: dict[str, str],
    away_map: dict[str, str],
    *,
    brief_entries: list[dict[str, Any]] | None = None,
    closed_items: list[dict[str, Any]] | None = None,
    now_dt: dt.datetime | None = None,
    existing_sigs: list[dict[str, Any]] | None = None,
    limit: int | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ref_now = now_dt or _local_now()
    entries = brief_entries or []
    closed = closed_items or []
    candidates: list[dict[str, Any]] = []
    for item in [*cache_items, *ledger_items, *hex_items]:
        person = item.get("person") or "Team"
        summary = item.get("summary") or ""
        if not summary or is_pr_review_item(summary):
            continue
        if _is_followup_completed_or_cooled_down(item, entries, closed, ref_now):
            continue
        p_low = person.lower()
        row = dict(item)
        if not row.get("nudgedLabel") and p_low in nudged_map:
            row["nudged"] = True
            row["nudgedLabel"] = nudged_map[p_low]
        if not row.get("away") and p_low in away_map:
            row["away"] = away_map[p_low]
        candidates.append(row)

    # Sort before dedup so highest-priority representation wins
    src_rank = {"Slack": 0, "1:1": 1, "Daily": 2, "Meeting": 3}
    candidates.sort(key=lambda r: (
        1 if r.get("away") else 0,
        0 if r.get("urgency") == "high" else 1,
        src_rank.get(str(r.get("source")), 4),
        -float(r.get("ts") or 0.0),
    ))
    merged, sigs = _dedup_items(candidates, is_followup=True, existing_sigs=existing_sigs)
    sliced = merged[:limit] if limit is not None else merged
    return _strip_internal_fields(sliced, keep_legacy_id=True), sigs


def _commitment_sort_key(item: dict[str, Any], today: dt.date, tz: dt.tzinfo | None = None) -> tuple[int, float]:
    """Rank Due today -> Recent overdue (<=3d) -> Due within 48h -> This week -> Stale overdue (>3d) -> Transcript -> Timeline."""
    kind = str(item.get("timelineKind") or "timeline")
    ts = float(item.get("ts") or 0.0)
    recent_overdue_floor = float(dt.datetime.combine(today - dt.timedelta(days=3), dt.time.min, tzinfo=tz).timestamp())
    soon_48h_ceil = float(dt.datetime.combine(today + dt.timedelta(days=2), dt.time(23, 59, 59), tzinfo=tz).timestamp())
    if kind == "today":
        return (0, ts)
    if kind == "overdue":
        if ts >= recent_overdue_floor:
            return (1, ts)
        # Demote stale (>3 days old) overdue items below upcoming this-week timelines; newest stale first
        return (4, -ts)
    if kind == "soon":
        if ts <= soon_48h_ceil:
            return (2, ts)
        return (3, ts)
    if kind == "transcript":
        return (5, -ts)
    return (6, -ts)


def _merge_commitments(
    reminder_items: list[dict[str, Any]],
    hex_report_items: list[dict[str, Any]],
    hex_meeting_items: list[dict[str, Any]],
    slack_commitments: list[dict[str, Any]],
    aside_items: list[dict[str, Any]],
    *,
    today: dt.date | None = None,
    brief_entries: list[dict[str, Any]] | None = None,
    closed_items: list[dict[str, Any]] | None = None,
    existing_sigs: list[dict[str, Any]] | None = None,
    limit: int | None = None,
    tz: dt.tzinfo | None = None,
) -> list[dict[str, Any]]:
    ref_today = today or _local_now().astimezone(tz).date()
    entries = brief_entries or []
    closed = closed_items or []
    candidates: list[dict[str, Any]] = []
    for item in [*reminder_items, *slack_commitments, *aside_items, *hex_report_items, *hex_meeting_items]:
        title = item.get("title") or ""
        if not title or is_pr_review_item(title):
            continue
        if _is_commitment_completed(item, entries, closed, tz=tz):
            continue
        candidates.append(item)

    merged, _ = _dedup_items(candidates, is_followup=False, existing_sigs=existing_sigs)
    merged.sort(key=lambda r: _commitment_sort_key(r, ref_today, tz=tz))
    sliced = merged[:limit] if limit is not None else merged
    return _strip_internal_fields(sliced, keep_legacy_id=True)


def _build_one_on_ones(
    ledger_followups: list[dict[str, Any]],
    report_meta: dict[str, dict[str, Any]],
    meeting_meta: dict[str, dict[str, Any]],
    reminder_meta: dict[str, list[str]],
    away_map: dict[str, str],
) -> list[dict[str, Any]]:
    """Build 1:1 prep entries counting ONLY each person's most recent 1:1 report + active ledger waiting + 1:1 reminders (deduped)."""
    ledger_topics_by_person: dict[str, list[str]] = {}
    for fu in ledger_followups:
        p = fu.get("person") or ""
        summary = fu.get("summary") or ""
        if p and summary:
            ledger_topics_by_person.setdefault(p, []).append(summary)

    rows: list[dict[str, Any]] = []
    for name, role in _LEADERSHIP_ROSTER:
        r_meta = report_meta.get(name, {})
        m_meta = meeting_meta.get(name, {})
        rem_topics = reminder_meta.get(name, [])

        r_date = r_meta.get("lastDate") if isinstance(r_meta.get("lastDate"), dt.date) else None
        m_date = m_meta.get("lastDate") if isinstance(m_meta.get("lastDate"), dt.date) else None
        last_date: dt.date | None = None
        for d in (r_date, m_date):
            if d is not None and (last_date is None or d > last_date):
                last_date = d

        # Take open items ONLY from the person's most recent 1:1 source (latest report, or newer unprocessed transcript)
        latest_1on1_topics: list[str] = []
        if r_date is not None and (m_date is None or r_date >= m_date):
            latest_1on1_topics = list(r_meta.get("topics") or [])
        elif m_date is not None:
            latest_1on1_topics = list(m_meta.get("topics") or [])

        # Combine upcoming 1:1 reminders + latest 1:1 report items + active ledger waiting items, deduplicated
        deduped_topics: list[str] = []
        seen_keys: set[str] = set()
        person_prefix_re = re.compile(rf"^(?:{re.escape(name)}\s+)?1:1\s*[:\-–—]\s*", re.IGNORECASE)
        for raw_topic in [*rem_topics, *latest_1on1_topics, *ledger_topics_by_person.get(name, [])]:
            topic = _clean_text(raw_topic, limit=80)
            if not topic or is_pr_review_item(topic):
                continue
            comparable = person_prefix_re.sub("", topic).strip() or topic
            dkey = _dedup_key(name, comparable)
            norm = re.sub(r"[^a-z0-9]+", "", comparable.lower())[:28]
            if dkey in seen_keys or (norm and norm in seen_keys):
                continue
            seen_keys.add(dkey)
            if norm:
                seen_keys.add(norm)
            deduped_topics.append(topic)

        next_topic = _clean_text(deduped_topics[0], limit=64) if deduped_topics else None
        away_label = away_map.get(name.lower())

        rows.append({
            "id": f"1on1:{name.lower()}",
            "person": name,
            "role": role,
            "openItems": len(deduped_topics),
            "lastDate": _short_date(last_date) if last_date else "",
            "nextTopic": next_topic,
            "away": away_label,
            "prefill": f"/one-on-one-prep {name}",
            "_lastOrdinal": last_date.toordinal() if last_date else 0,
        })

    rows.sort(key=lambda r: (
        1 if r.get("away") else 0,
        -int(r["openItems"]),
        -int(r["_lastOrdinal"]),
        r["person"],
    ))
    for r in rows:
        r.pop("_lastOrdinal", None)
    return rows


def _sort_todo(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def _key(item: dict[str, Any]) -> tuple[int, float]:
        kind = item.get("kind", "action")
        ts = float(item.get("ts") or 0.0)
        return (_TODO_KIND_PRIORITY.get(kind, 9), ts if kind == "due" else -ts)
    return sorted(items, key=_key)


def _work_counts(
    followups: list[dict[str, Any]],
    commitments: list[dict[str, Any]],
    slack_actions: list[dict[str, Any]],
    one_on_ones: list[dict[str, Any]],
    later: list[dict[str, Any]] | None = None,
) -> dict[str, int]:
    active_followups = [f for f in followups if not f.get("away")]
    active_1on1 = sum(1 for r in one_on_ones if not r.get("away") and (r.get("openItems", 0) > 0 or r.get("lastDate")))
    lt = later or []
    return {
        "followups": len(active_followups),
        "commitments": len(commitments),
        "slack": len(slack_actions),
        "oneOnOnes": active_1on1,
        "later": len(lt),
        "due": sum(1 for item in commitments if item.get("source") == "Reminder"),
        "aside": sum(1 for item in commitments if item.get("source") == "Chat"),
        "open": len(active_followups) + len(commitments) + len(slack_actions),
    }


def _personal_counts(
    overdue: list[dict[str, Any]],
    needs_me: list[dict[str, Any]],
    coming_up: list[dict[str, Any]] | None = None,
    routines: list[dict[str, Any]] | None = None,
    mail_watch: list[dict[str, Any]] | None = None,
    later: list[dict[str, Any]] | None = None,
) -> dict[str, int]:
    combined = [*overdue, *needs_me]
    cu = coming_up or []
    rt = routines or []
    mw = mail_watch or []
    lt = later if later is not None else mw
    return {
        "followups": 0,
        "commitments": 0,
        "slack": sum(1 for item in combined if item.get("source") == "Slack"),
        "oneOnOnes": 0,
        "overdue": len(overdue),
        "needsMe": len(needs_me),
        "comingUp": len(cu),
        "routines": len(rt),
        "mailWatch": len(mw),
        "later": len(lt),
        "due": sum(1 for item in combined if item.get("source") == "Due"),
        "aside": sum(1 for item in combined if item.get("source") in ("Aside", "Decision")),
        "open": len(combined),
    }


def _empty_snapshot(now_dt: dt.datetime, *, stale: bool = True, refreshing: bool = False) -> dict[str, Any]:
    return {
        "version": SNAPSHOT_VERSION,
        "generatedAt": None,
        "generatedAtEpoch": 0.0,
        "date": now_dt.date().isoformat(),
        "dateLabel": _date_label(now_dt),
        "stale": stale,
        "refreshing": refreshing,
        "sources": {},
        "vetting": {
            "ok": False,
            "model": "",
            "vettedAt": "",
            "suppressedWork": 0,
            "suppressedPersonal": 0,
            "suppressed": [],
        },
        "scopes": {
            "work": {
                "followups": [],
                "commitments": [],
                "slackActions": [],
                "later": [],
                "slackMeta": {"lastSweep": "", "openTodos": 0, "cached": False},
                "oneOnOnes": [],
                "oneOnOneLastRun": None,
                "briefingLine": "",
                "todo": [],
                "counts": _work_counts([], [], [], [], []),
                "oneOnOne": _DEFAULT_ONE_ON_ONE,
            },
            "personal": {
                "overdue": [],
                "needsMe": [],
                "comingUp": [],
                "routines": [],
                "mailWatch": [],
                "later": [],
                "activeProject": None,
                "briefingLine": "",
                "todo": [],
                "counts": _personal_counts([], [], [], [], [], []),
                "compass": None,
            },
        },
    }


def _dedup_personal_by_date_and_title(
    primary: list[dict[str, Any]],
    additions: list[dict[str, Any]],
    *,
    require_same_day: bool = True,
    tz: dt.tzinfo | None = None,
) -> list[dict[str, Any]]:
    """Append items from `additions` that are not near-duplicates of `primary` (or earlier additions)."""
    accepted = list(primary)
    seen_ids = {str(it.get("id") or "") for it in accepted if it.get("id")}
    seen_sessions = {str(it.get("sessionId") or "") for it in accepted if it.get("sessionId")}
    for cand in additions:
        cid = str(cand.get("id") or "")
        csid = str(cand.get("sessionId") or "")
        if (cid and cid in seen_ids) or (csid and csid in seen_sessions):
            continue
        if any(
            _personal_items_near_duplicate(existing, cand, require_same_day=require_same_day, tz=tz)
            for existing in accepted
        ):
            continue
        if cid:
            seen_ids.add(cid)
        if csid:
            seen_sessions.add(csid)
        accepted.append(cand)
    return accepted


def _apply_freshness_rules(results: dict[str, dict[str, Any]], now_dt: dt.datetime) -> dict[str, Any]:
    """Zero-token freshness pass over raw Work leads before merge, dedup and LLM vetting.

    Expired leads never reach the phone or the vetting prompt (so they cost no tokens).
    See `home_freshness` for rules a-c.
    """
    today = now_dt.date()
    inbound = results["slackCache"].get("inboundMessages") or []
    jira = results["slackCache"].get("jiraStatuses") or {}
    expired: list[dict[str, Any]] = []
    relabelled: list[dict[str, Any]] = []

    def _record(bucket: str, item: dict[str, Any], verdict: dict[str, str]) -> None:
        expired.append({
            "id": str(item.get("id") or ""),
            "scope": "work",
            "bucket": bucket,
            "title": str(item.get("summary") or item.get("title") or ""),
            **({"person": str(item["person"])} if item.get("person") else {}),
            **verdict,
        })

    def _fresh_followups(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        kept: list[dict[str, Any]] = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            person_key = normalize_person(str(item.get("person") or "")).lower()
            tickets = _extract_tickets(f"{item.get('summary') or ''} {item.get('_rawText') or ''}")
            baseline = item.get("_baselineEpoch")
            if baseline is None and isinstance(item.get("_itemDt"), dt.datetime):
                baseline = item["_itemDt"].timestamp()
            verdict = home_freshness.counterparty_update(
                item,
                person_key=person_key,
                baseline_epoch=float(baseline) if isinstance(baseline, (int, float)) else None,
                inbound=inbound,
                jira=jira,
                tickets=tickets,
                tokenize=_extract_tokens,
                normalize_person=normalize_person,
                tz=now_dt.tzinfo,
            )
            if verdict:
                _record("followups", item, verdict)
                continue
            baseline_day = (
                dt.datetime.fromtimestamp(float(baseline), tz=now_dt.tzinfo).date()
                if isinstance(baseline, (int, float))
                else None
            )
            moved = home_freshness.jira_moved_label(tickets, jira, baseline_day)
            if moved and moved != item.get("timing"):
                relabelled.append({"id": str(item.get("id") or ""), "from": str(item.get("timing") or ""), "to": moved})
                item = {**item, "timing": moved}
            kept.append(item)
        return kept

    meeting_rows = [
        *(results["hexReports"].get("commitments") or []),
        *(results["hexMeetings"].get("commitments") or []),
    ]

    def _fresh_commitments(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        kept: list[dict[str, Any]] = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            verdict = home_freshness.aged_meeting_item(
                item, today=today, todays_items=meeting_rows, tokenize=_extract_tokens,
            )
            if verdict:
                _record("commitments", item, verdict)
                continue
            kept.append(item)
        return kept

    return {
        "ledgerFollowups": _fresh_followups(results["slackLedger"].get("followups") or []),
        "cacheFollowups": _fresh_followups(results["slackCache"].get("followups") or []),
        "hexFollowups": _fresh_followups(results["hexReports"].get("followups") or []),
        "hexReportCommitments": _fresh_commitments(results["hexReports"].get("commitments") or []),
        "hexMeetingCommitments": _fresh_commitments(results["hexMeetings"].get("commitments") or []),
        "expired": expired,
        "relabelled": relabelled,
    }


async def collect_snapshot(
    *,
    now_dt: dt.datetime | None = None,
    list_sessions_fn: Callable[[], Awaitable[dict[str, Any]]] | None = None,
    followup_queue: Any = None,
    brief_path: Path | None = None,
    slack_cache_path: Path | None = None,
    slack_ledger_path: Path | None = None,
    personal_cache_path: Path | None = None,
    personal_calendar_db: Path | None = None,
    personal_projects_dir: Path | None = None,
    state_db_path: Path | None = None,
    hex_reports_dir: Path | None = None,
    hex_meetings_dir: Path | None = None,
    one_on_one_state_path: Path | None = None,
    vetting_path: Path | None = None,
    apply_vetting: bool = True,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Collect a fresh zero-token home snapshot across all local sources concurrently."""
    current = now_dt or _local_now()
    per_source_timeout = timeout or config.HOME_SNAPSHOT_SOURCE_TIMEOUT
    reminders_timeout = (
        timeout
        if timeout is not None
        else max(config.HOME_SNAPSHOT_SOURCE_TIMEOUT, 15.0)
    )
    reminders_guard_timeout = (
        timeout
        if timeout is not None
        else reminders_timeout + config.HOME_SNAPSHOT_SOURCE_TIMEOUT
    )

    async def _guard(
        name: str,
        coro: Awaitable[dict[str, Any]],
        *,
        source_timeout: float | None = None,
    ) -> tuple[str, dict[str, Any]]:
        effective_timeout = source_timeout if source_timeout is not None else per_source_timeout
        try:
            result = await asyncio.wait_for(coro, timeout=effective_timeout + 1.0)
            return name, result
        except asyncio.TimeoutError:
            log.warning("home snapshot source timed out source=%s", name)
            return name, {"ok": False, "reason": "timeout", "count": 0}
        except Exception as exc:
            log.warning("home snapshot source failed source=%s error=%s", name, exc)
            return name, {"ok": False, "reason": "error", "count": 0}

    # Phase 1: run independent collectors concurrently
    phase1 = dict(await asyncio.gather(
        _guard("basalBrief", collect_basal_brief(current, brief_path=brief_path)),
        _guard("slackLedger", collect_slack_ledger(current, ledger_path=slack_ledger_path)),
        _guard("slackCache", collect_slack_sweep_cache(current, cache_path=slack_cache_path)),
        _guard("hexReports", collect_hex_reports(current, reports_dir=hex_reports_dir)),
        _guard("oneOnOneState", collect_one_on_one_state(state_path=one_on_one_state_path)),
        _guard("reminders", collect_reminders(current, timeout=timeout), source_timeout=reminders_guard_timeout),
        _guard("asideSessions", collect_aside_pending(current, list_sessions_fn=list_sessions_fn, followup_queue=followup_queue)),
        _guard(
            "personalCalendar",
            collect_personal_calendar(
                current,
                db_path=personal_calendar_db,
                cache_path=personal_cache_path,
                timeout=min(config.PERSONAL_CALENDAR_READ_TIMEOUT, per_source_timeout),
            ),
        ),
        _guard("personalProjects", collect_personal_projects(current, projects_dir=personal_projects_dir)),
        _guard("personalDecisions", collect_personal_decisions(current, state_db_path=state_db_path)),
        _guard("personalCache", collect_personal_cache(current, cache_path=personal_cache_path)),
    ))

    # Phase 2: scan recent Hex meeting transcripts knowing which reports are already processed
    processed_set = phase1["hexReports"].get("processedMeetings")
    if not isinstance(processed_set, set):
        processed_set = set()
    _, hex_meetings_res = await _guard(
        "hexMeetings",
        collect_hex_meetings(current, processed_set, meetings_dir=hex_meetings_dir),
    )
    results = {**phase1, "hexMeetings": hex_meetings_res}

    # Synthesize Work leadership pillars with zero-token completion filtering & strict cross-section dedup
    # Priority order for cross-section dedup: Slack actions > Follow-ups > Commitments
    nudged_map = results["slackLedger"].get("nudged") or {}
    away_map = results["slackLedger"].get("away") or {}
    brief_recent = results["basalBrief"].get("recentEntries") or []
    ledger_closed = results["slackLedger"].get("closedItems") or []

    freshness = _apply_freshness_rules(results, current)

    raw_slack_actions = _sort_todo([
        *results["slackCache"].get("slackActions", []),
        *results["slackLedger"].get("slackActions", []),
    ])
    work_slack_actions_raw, work_sigs = _dedup_items(raw_slack_actions, is_followup=False)
    work_slack_actions = _strip_internal_fields(work_slack_actions_raw, keep_legacy_id=True)

    active_ledger_followups = [
        *results["slackCache"].get("followups", []),
        *results["slackLedger"].get("followups", []),
    ]
    work_followups, work_sigs = _merge_followups(
        freshness["ledgerFollowups"],
        freshness["cacheFollowups"],
        freshness["hexFollowups"],
        nudged_map,
        away_map,
        brief_entries=brief_recent,
        closed_items=ledger_closed,
        now_dt=current,
        existing_sigs=work_sigs,
    )
    work_commitments = _merge_commitments(
        results["reminders"].get("workCommitments", []),
        freshness["hexReportCommitments"],
        freshness["hexMeetingCommitments"],
        results["slackCache"].get("commitments", []),
        results["asideSessions"].get("workCommitments", []),
        today=current.date(),
        brief_entries=brief_recent,
        closed_items=ledger_closed,
        existing_sigs=work_sigs,
        tz=current.tzinfo,
    )
    # Personal V6 scope: Overdue + Needs me + Coming up (72h) + Routines + Mail watch + Active project
    # 1. Overdue reminders
    personal_rem_all = results["reminders"].get("personal", [])
    personal_overdue_raw = sorted(
        [item for item in personal_rem_all if item.get("overdue")],
        key=lambda item: float(item.get("ts") or 0.0),
    )
    personal_overdue_deduped, personal_sigs = _dedup_items(personal_overdue_raw, is_followup=False)

    # 2. Today / Needs me: Decisions > Deliveries > Today Reminders > Today Calendar > Today Project > Aside/Slack
    personal_rem_today = [item for item in personal_rem_all if not item.get("overdue")]
    personal_decisions = results["personalDecisions"].get("decisions", [])
    personal_deliveries = results["personalCache"].get("deliveries", [])
    personal_cal_today = results["personalCalendar"].get("today", [])
    personal_proj_today = results["personalProjects"].get("today", [])
    personal_other_today = [
        *results["slackCache"].get("personal", []),
        *results["asideSessions"].get("personal", []),
    ]

    # Deduplicate same-day calendar/project items against reminders (preferring reminders so `✓` completes them)
    today_merged = _dedup_personal_by_date_and_title(personal_rem_today, personal_cal_today, require_same_day=True, tz=current.tzinfo)
    today_merged = _dedup_personal_by_date_and_title(today_merged, personal_proj_today, require_same_day=True, tz=current.tzinfo)
    today_merged = _dedup_personal_by_date_and_title(
        [*personal_decisions, *personal_deliveries, *today_merged],
        personal_other_today,
        require_same_day=False,
    )
    personal_needs_me_raw = _sort_todo(today_merged)
    personal_needs_me_deduped, personal_sigs = _dedup_items(
        personal_needs_me_raw, is_followup=False, existing_sigs=personal_sigs,
    )

    # 3. Coming up (tomorrow through +3 days): Reminders > Calendar > Project countdown
    coming_up_rem = results["reminders"].get("personalComingUp", [])
    coming_up_cal = results["personalCalendar"].get("comingUp", [])
    coming_up_proj = results["personalProjects"].get("comingUp", [])
    coming_up_merged = _dedup_personal_by_date_and_title(coming_up_rem, coming_up_cal, require_same_day=True, tz=current.tzinfo)
    coming_up_merged = _dedup_personal_by_date_and_title(coming_up_merged, coming_up_proj, require_same_day=True, tz=current.tzinfo)
    coming_up_merged.sort(key=lambda item: float(item.get("ts") or 0.0))

    # 4. Daily routines (quiet fold)
    personal_routines_raw = sorted(
        results["reminders"].get("personalRoutines", []),
        key=lambda item: float(item.get("ts") or 0.0),
    )

    # 5. Mail watch (returns/claims/refunds/travel/admin; up to 4 high-signal items, deduped against reminders/calendar)
    personal_known_for_mail = [*personal_overdue_deduped, *personal_needs_me_deduped, *coming_up_merged]
    personal_mail_candidates = results["personalCache"].get("mailWatch", [])
    personal_mail_watch_deduped = [
        m for m in personal_mail_candidates
        if not any(
            _personal_items_near_duplicate(existing, m, require_same_day=False)
            for existing in personal_known_for_mail
        )
    ]

    personal_overdue = _strip_internal_fields(personal_overdue_deduped, keep_legacy_id=True)
    personal_needs_me = _strip_internal_fields(personal_needs_me_deduped, keep_legacy_id=True)
    personal_coming_up = _strip_internal_fields(coming_up_merged, keep_legacy_id=True)
    personal_routines = _strip_internal_fields(personal_routines_raw, keep_legacy_id=True)
    personal_mail_watch = personal_mail_watch_deduped
    personal_active_project = results["personalProjects"].get("activeProject")

    # Time-horizon honesty (Work): separate distant (> 7 days out) follow-ups & commitments into work.later
    today_date = current.date()
    work_followups_near: list[dict[str, Any]] = []
    work_commitments_near: list[dict[str, Any]] = []
    work_later: list[dict[str, Any]] = []
    for fu in work_followups:
        if _is_distant_work_item(fu, today_date, is_followup=True, tz=current.tzinfo):
            work_later.append({**fu, "bucketKind": "followup"})
        else:
            work_followups_near.append(fu)
    for cm in work_commitments:
        if _is_distant_work_item(cm, today_date, is_followup=False, tz=current.tzinfo):
            work_later.append({**cm, "bucketKind": "commitment"})
        else:
            work_commitments_near.append(cm)
    work_followups = work_followups_near
    work_commitments = work_commitments_near

    # Apply persisted Vertex AI vetting verdicts (pure disk read; 0 tokens) across Work + Personal
    vetting_data = (
        await asyncio.to_thread(home_vetting.read_vetting_sync, vetting_path)
        if apply_vetting
        else None
    )
    verdict_items = (
        vetting_data.get("items")
        if isinstance(vetting_data, dict) and isinstance(vetting_data.get("items"), dict)
        else {}
    )
    suppressed_work: list[dict[str, Any]] = []
    suppressed_personal: list[dict[str, Any]] = []
    vetted_day = None
    vetted_at = _parse_iso((vetting_data or {}).get("vettedAt"), tz=current.tzinfo) if isinstance(vetting_data, dict) else None
    if vetted_at is not None:
        vetted_day = vetted_at.date()
    active_project_title = (
        str(personal_active_project.get("title") or "")
        if isinstance(personal_active_project, dict)
        else ""
    )

    def _apply_vetting_and_editorial(
        scope_name: str,
        bucket_name: str,
        rows: list[dict[str, Any]],
        sink: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        kept: list[dict[str, Any]] = []
        proj_title = active_project_title if scope_name == "personal" else ""
        for item in rows:
            # IMPORTANT: Compute fingerprint from raw fields BEFORE adding displayTitle/displayMeta!
            raw_fp = home_vetting.item_fingerprint(scope_name, bucket_name, item)
            item_id = str(item.get("id") or "")
            verdict = verdict_items.get(item_id) if (verdict_items and item_id) else None
            if verdict and home_vetting.should_suppress_item(scope_name, bucket_name, item, verdict):
                sink.append({
                    "id": item_id,
                    "scope": scope_name,
                    "bucket": bucket_name,
                    "title": str(item.get("summary") or item.get("title") or ""),
                    "decision": str(verdict.get("decision") or ""),
                    "confidence": str(verdict.get("confidence") or ""),
                    "reason": str(verdict.get("reason") or ""),
                    "evidence": str(verdict.get("evidence") or "none"),
                })
                continue

            verdict_matches = home_vetting.verdict_matches_item(
                scope_name, bucket_name, item, raw_fp, verdict,
            )
            vet_title = (
                str(verdict.get("displayTitle") or "").strip()
                if (apply_vetting and verdict_matches)
                else ""
            )
            vet_meta = (
                str(verdict.get("displayMeta") or "").strip()
                if (apply_vetting and verdict_matches)
                else ""
            )
            # Rule b: an LLM label like "Re-check Mon" or yesterday's "Tomorrow" is only true on the
            # day it was written. Work rows fall back to the deterministic, absolute label instead.
            if vet_meta and scope_name == "work" and home_freshness.meta_is_stale(
                vet_meta, written_on=vetted_day, today=current.date(),
            ):
                vet_meta = ""
            raw_primary = str(item.get("summary") or item.get("title") or "")
            fallback_title = _clean_display_title(
                raw_primary,
                active_project_title=proj_title,
                person=str(item.get("person") or ""),
            )
            fallback_meta = _clean_display_meta(item, bucket=bucket_name)

            enriched = dict(item)
            enriched["fingerprint"] = raw_fp
            enriched["displayTitle"] = vet_title or fallback_title or raw_primary
            enriched["displayMeta"] = vet_meta or fallback_meta
            if apply_vetting and verdict_matches and scope_name == "personal" and bucket_name == "mailWatch":
                action_label = home_vetting.mail_action_label(item, verdict)
                if action_label:
                    enriched["vettedOpen"] = True
                    enriched["actionLabel"] = action_label
            kept.append(enriched)
        return kept

    work_followups = _apply_vetting_and_editorial("work", "followups", work_followups, suppressed_work)
    work_commitments = _apply_vetting_and_editorial("work", "commitments", work_commitments, suppressed_work)
    work_slack_actions = _apply_vetting_and_editorial("work", "slackActions", work_slack_actions, suppressed_work)
    work_later = _apply_vetting_and_editorial("work", "later", work_later, suppressed_work)
    personal_overdue = _apply_vetting_and_editorial("personal", "overdue", personal_overdue, suppressed_personal)
    personal_needs_me = _apply_vetting_and_editorial("personal", "todo", personal_needs_me, suppressed_personal)
    personal_coming_up = _apply_vetting_and_editorial("personal", "comingUp", personal_coming_up, suppressed_personal)
    personal_routines = _apply_vetting_and_editorial("personal", "routines", personal_routines, suppressed_personal)
    personal_mail_watch = _apply_vetting_and_editorial("personal", "mailWatch", personal_mail_watch, suppressed_personal)

    # Cap mailWatch to 4 high-signal items after vetting; mirror non-urgent admin/mail items under personal.later
    if apply_vetting:
        personal_mail_watch.sort(key=lambda item: not item.get("vettedOpen"))
        personal_mail_watch = _strip_internal_fields(personal_mail_watch[:4], keep_legacy_id=True)
    personal_later = [item for item in personal_mail_watch if not item.get("vettedOpen")]

    # Cap ONLY after vetting: unvetted collection keeps a deep candidate pool so items
    # beyond slot #12 are vetted in the same pass; vetted snapshots keep a 24-item buffer
    # on disk so serve-time dismissals refill from already-vetted items (display capped at 12).
    bucket_cap = WORK_BUCKET_STORED_LIMIT if apply_vetting else WORK_BUCKET_UNVETTED_LIMIT
    work_followups = work_followups[:bucket_cap]
    work_commitments = work_commitments[:bucket_cap]
    work_later = work_later[:bucket_cap]

    personal_todo = [*personal_overdue, *personal_needs_me]

    vet_briefings = (
        vetting_data.get("briefings")
        if (apply_vetting and isinstance(vetting_data, dict) and isinstance(vetting_data.get("briefings"), dict))
        else {}
    )
    work_briefing_line = (
        str(vet_briefings.get("work") or "").strip()
        or _fallback_briefing_line(
            "work",
            work_followups=work_followups,
            work_commitments=work_commitments,
            work_slack_actions=work_slack_actions,
        )
    )
    personal_briefing_line = (
        str(vet_briefings.get("personal") or "").strip()
        or _fallback_briefing_line(
            "personal",
            personal_overdue=personal_overdue,
            personal_needs_me=personal_needs_me,
            personal_coming_up=personal_coming_up,
            personal_active_project=personal_active_project,
        )
    )

    slack_meta = {
        "lastSweep": results["slackCache"].get("updatedAt") or results["slackLedger"].get("lastSweep") or "",
        "openTodos": max(len(work_slack_actions), int(results["slackLedger"].get("openTodos") or 0)),
        "cached": bool(results["slackCache"].get("ok")),
    }
    work_one_on_ones = _build_one_on_ones(
        active_ledger_followups,
        results["hexReports"].get("oneOnOneMeta") or {},
        results["hexMeetings"].get("oneOnOneMeta") or {},
        results["reminders"].get("oneOnOneReminders") or {},
        away_map,
    )
    top_1on1 = next((r["person"] for r in work_one_on_ones if not r.get("away")), _DEFAULT_ONE_ON_ONE)

    # Lightweight PR-free compatibility projection for work.todo (post-vetting)
    work_todo_compat: list[dict[str, Any]] = [
        {
            "id": fu["id"],
            "source": fu["source"],
            "title": f"{fu['person']}: {fu['summary']}",
            "age": fu["timing"],
            "kind": "reply",
            "prefill": fu["prefill"],
            "url": None,
            "sessionId": None,
            "ts": fu.get("ts"),
        }
        for fu in work_followups[:4]
    ] + [
        {
            "id": cm["id"],
            "source": cm["source"],
            "title": cm["title"],
            "age": cm["timeline"],
            "kind": "due",
            "prefill": cm["prefill"],
            "url": None,
            "sessionId": cm.get("sessionId"),
            "ts": cm.get("ts"),
            **{key: cm[key] for key in ("recurring", "occurrenceDate") if key in cm},
        }
        for cm in work_commitments[:4]
    ]

    vetting_meta = {
        "ok": vetting_data is not None,
        "model": str((vetting_data or {}).get("model") or ""),
        "vettedAt": str((vetting_data or {}).get("vettedAt") or ""),
        "suppressedWork": len(suppressed_work),
        "suppressedPersonal": len(suppressed_personal),
        "suppressed": [*suppressed_work, *suppressed_personal][:30],
    }

    sources_meta = {
        name: {
            "ok": bool(res.get("ok")),
            "count": int(res.get("count", 0)),
            **({"reason": res["reason"]} if res.get("reason") else {}),
        }
        for name, res in results.items()
    }

    return {
        "version": SNAPSHOT_VERSION,
        "generatedAt": current.isoformat(timespec="seconds"),
        "generatedAtEpoch": round(current.timestamp(), 3),
        "date": current.date().isoformat(),
        "dateLabel": _date_label(current),
        "stale": False,
        "refreshing": False,
        "sources": sources_meta,
        "vetting": vetting_meta,
        "freshness": {
            "expiredWork": len(freshness["expired"]),
            "expired": freshness["expired"][:30],
            "relabelled": freshness["relabelled"][:30],
        },
        "scopes": {
            "work": {
                "followups": work_followups,
                "commitments": work_commitments,
                "slackActions": work_slack_actions,
                "later": work_later,
                "slackMeta": slack_meta,
                "oneOnOnes": work_one_on_ones,
                "oneOnOneLastRun": results["oneOnOneState"].get("lastRun"),
                "briefingLine": work_briefing_line,
                "todo": work_todo_compat,
                "counts": _work_counts(
                    work_followups,
                    work_commitments,
                    work_slack_actions,
                    work_one_on_ones,
                    work_later,
                ),
                "oneOnOne": top_1on1,
            },
            "personal": {
                "overdue": personal_overdue,
                "needsMe": personal_needs_me,
                "comingUp": personal_coming_up,
                "routines": personal_routines,
                "mailWatch": personal_mail_watch,
                "later": personal_later,
                "activeProject": personal_active_project,
                "briefingLine": personal_briefing_line,
                "todo": personal_todo,
                "counts": _personal_counts(
                    personal_overdue,
                    personal_needs_me,
                    personal_coming_up,
                    personal_routines,
                    personal_mail_watch,
                    personal_later,
                ),
                "compass": await asyncio.to_thread(
                    compass.compass_for_personal,
                    {
                        "overdue": personal_overdue,
                        "needsMe": personal_needs_me,
                        "activeProject": personal_active_project,
                    },
                    current,
                ),
            },
        },
    }


collect_home_snapshot = collect_snapshot


class DismissedStoreError(RuntimeError):
    """Raised when home-dismissed.json exists on disk but cannot be safely read."""


@contextlib.contextmanager
def _locked_file(path: Path):
    """Cross-process exclusive advisory lock matching journal_write.py."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.parent / f".{path.name}.lock"
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _write_snapshot_atomic_sync(path: Path, payload: dict[str, Any]) -> int | None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
        raise
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
    with contextlib.suppress(OSError):
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _write_snapshot_if_newer_sync(
    path: Path,
    payload: dict[str, Any],
) -> tuple[bool, int | None, dict[str, Any]]:
    """Atomically write snapshot only if its generatedAtEpoch is not older than disk."""
    new_epoch = float(payload.get("generatedAtEpoch") or 0.0)
    with _locked_file(path):
        if path.is_file():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
                if (
                    isinstance(existing, dict)
                    and isinstance(existing.get("scopes"), dict)
                    and float(existing.get("generatedAtEpoch") or 0.0) > new_epoch > 0.0
                ):
                    try:
                        mtime_ns = path.stat().st_mtime_ns
                    except OSError:
                        mtime_ns = None
                    return False, mtime_ns, existing
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                pass
        mtime_ns = _write_snapshot_atomic_sync(path, payload)
        return True, mtime_ns, payload


def _read_snapshot_sync(
    path: Path, cached_mtime_ns: int | None, *, max_bytes: int | None = None,
) -> tuple[str, int | None, dict[str, Any] | None]:
    """Check file mtime and read JSON off the event loop."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return "missing", None, None
    except OSError:
        return "error", cached_mtime_ns, None
    if cached_mtime_ns is not None and st.st_mtime_ns == cached_mtime_ns:
        return "unchanged", cached_mtime_ns, None
    if not stat.S_ISREG(st.st_mode) or (max_bytes is not None and st.st_size > max_bytes):
        return "invalid", st.st_mtime_ns, None
    try:
        with path.open("rb") as stream:
            payload = stream.read(max_bytes + 1 if max_bytes is not None else -1)
        if max_bytes is not None and len(payload) > max_bytes:
            return "invalid", st.st_mtime_ns, None
        data = json.loads(payload.decode("utf-8"))
    except (OSError, UnicodeError, ValueError, RecursionError):
        return "invalid", st.st_mtime_ns, None
    if not isinstance(data, dict) or not isinstance(data.get("scopes"), dict):
        return "invalid", st.st_mtime_ns, None
    return "loaded", st.st_mtime_ns, data


def _prune_cleared_legs(
    cleared_legs: dict[str, dict[str, Any]],
    *,
    today: dt.date | None = None,
    now_epoch: float | None = None,
) -> bool:
    """Drop travel-leg clearances older than 2 days past their eventDate (or >7 days old)."""
    ref_today = today or _local_now().date()
    ref_epoch = now_epoch if now_epoch is not None else _local_now().timestamp()
    removed_any = False
    for leg_id in list(cleared_legs.keys()):
        meta = cleared_legs.get(leg_id)
        if not isinstance(meta, dict):
            cleared_legs.pop(leg_id, None)
            removed_any = True
            continue
        raw_ev_date = str(meta.get("eventDate") or "").strip()[:10]
        if raw_ev_date:
            try:
                ev_date = dt.date.fromisoformat(raw_ev_date)
                if ev_date < ref_today - dt.timedelta(days=2):
                    cleared_legs.pop(leg_id, None)
                    removed_any = True
                    continue
            except ValueError:
                pass
        cleared_epoch = meta.get("clearedAtEpoch")
        if isinstance(cleared_epoch, (int, float)) and (ref_epoch - float(cleared_epoch)) > 7 * 86400:
            cleared_legs.pop(leg_id, None)
            removed_any = True
    return removed_any


def _read_dismissed_state_sync(
    path: Path,
    *,
    strict: bool = False,
) -> tuple[int, dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Read (revision, items, cleared_legs) from home-dismissed.json."""
    if not path.is_file():
        return 0, {}, {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        if strict:
            raise DismissedStoreError(f"cannot read dismissed store {path}: {exc}") from exc
        log.warning("failed to read dismissed store path=%s err=%s", path, exc)
        return 0, {}, {}
    if not isinstance(data, dict):
        if strict:
            raise DismissedStoreError(f"invalid dismissed store shape at {path}")
        return 0, {}, {}
    raw_items = data.get("items")
    if raw_items is None:
        raw_items = {}
    if not isinstance(raw_items, dict):
        if strict:
            raise DismissedStoreError(f"invalid dismissed items map at {path}")
        return 0, {}, {}
    items = {
        str(k): v
        for k, v in raw_items.items()
        if isinstance(k, str) and k.strip() and isinstance(v, dict)
    }
    raw_legs = data.get("clearedLegs")
    cleared_legs = (
        {
            str(k): v
            for k, v in raw_legs.items()
            if isinstance(k, str) and k.strip() and isinstance(v, dict)
        }
        if isinstance(raw_legs, dict)
        else {}
    )
    raw_rev = data.get("revision")
    revision = int(raw_rev) if isinstance(raw_rev, int) and not isinstance(raw_rev, bool) and raw_rev >= 0 else 0
    return revision, items, cleared_legs


def _read_dismissed_sync(path: Path) -> dict[str, dict[str, Any]]:
    """Read local dismissed item map keyed by item id."""
    _, items, _ = _read_dismissed_state_sync(path, strict=False)
    return items


def _write_dismissed_state_atomic_sync(
    path: Path,
    items: dict[str, dict[str, Any]],
    *,
    revision: int = 0,
    cleared_legs: dict[str, dict[str, Any]] | None = None,
) -> None:
    payload: dict[str, Any] = {
        "version": DISMISSED_VERSION,
        "revision": max(0, int(revision)),
        "items": items,
    }
    if cleared_legs:
        payload["clearedLegs"] = cleared_legs
    _write_snapshot_atomic_sync(path, payload)


def _mutate_dismissed_sync(
    path: Path,
    mutator: Callable[[dict[str, dict[str, Any]], dict[str, dict[str, Any]]], bool],
) -> tuple[int, dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Cross-process locked read-modify-write for home-dismissed.json."""
    with _locked_file(path):
        revision, items, cleared_legs = _read_dismissed_state_sync(path, strict=True)
        pruned = _prune_cleared_legs(cleared_legs)
        changed = bool(mutator(items, cleared_legs))
        if changed or pruned:
            revision += 1
            _write_dismissed_state_atomic_sync(
                path,
                items,
                revision=revision,
                cleared_legs=cleared_legs,
            )
        return revision, items, cleared_legs


def _canonical_dismiss_fingerprint(scope: str, item: dict[str, Any]) -> str:
    """Bucket-and-day-independent fingerprint surviving Today->16 Dec and bucket rollovers."""
    norm_scope = str(scope or "").strip().lower()
    primary = _norm_stable_part(item.get("summary") or item.get("title") or "")
    person = _norm_stable_part(item.get("person") or "")
    source = _norm_stable_part(item.get("source") or "")
    if not primary:
        return ""
    canonical = json.dumps([norm_scope, primary, person, source], separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _extract_source_keys(item: dict[str, Any]) -> list[str]:
    """Extract canonical upstream source keys that survive title rewrites or bucket changes."""
    keys: list[str] = []

    def _add(val: str) -> None:
        cleaned = val.strip().lower()
        if cleaned and cleaned not in keys:
            keys.append(cleaned)

    explicit = item.get("sourceKey")
    if isinstance(explicit, str) and explicit.strip():
        _add(explicit)

    item_id = str(item.get("id") or "").strip()
    if item_id.startswith(("due:", "rem:")):
        raw_uuid = item_id.split(":", 1)[1].strip()
        if _REMINDER_UUID_RE.match(raw_uuid):
            _add(f"reminder-uuid:{raw_uuid}")
    elif item_id.startswith(("slack-todo:", "slack-dm:", "slack-mention:")):
        parts = item_id.split(":")
        if len(parts) >= 3 and parts[1] and parts[2]:
            ts_digits = re.sub(r"[^0-9]", "", parts[2])
            if parts[1][0].upper() in ("C", "D", "G", "W") and len(ts_digits) >= 10:
                _add(f"slack-msg:{parts[1].upper()}:{ts_digits[:16]}")
    elif item_id.startswith(("hex-you:", "hex-oth:")):
        parts = item_id.split(":")
        if len(parts) >= 3 and parts[1] and parts[2]:
            _add(f"hex-report:{parts[1]}:{parts[2]}")

    url = str(item.get("url") or "").strip()
    for candidate_text in (url, str(item.get("title") or ""), str(item.get("summary") or "")):
        if not candidate_text:
            continue
        m_slack = _SLACK_ARCHIVE_URL_RE.search(candidate_text)
        if m_slack:
            _add(f"slack-msg:{m_slack.group(1).upper()}:{m_slack.group(2)[:16]}")

    return keys


def _entry_dismissed_date(meta: dict[str, Any], tz: dt.tzinfo | None = None) -> str:
    explicit = str(meta.get("dismissedDate") or "").strip()[:10]
    if len(explicit) == 10 and explicit[4] == "-" and explicit[7] == "-":
        return explicit
    raw_iso = str(meta.get("dismissedAt") or "").strip()
    parsed = _parse_iso(raw_iso, tz=tz)
    if parsed is not None:
        return parsed.date().isoformat()
    epoch = meta.get("dismissedAtEpoch")
    if isinstance(epoch, (int, float)) and epoch > 0:
        try:
            return dt.datetime.fromtimestamp(float(epoch), tz=tz).date().isoformat()
        except (OSError, OverflowError, ValueError):
            pass
    return ""


def _find_item_in_snapshot(
    snapshot: dict[str, Any] | None,
    item_id: str,
) -> tuple[str, str, dict[str, Any]] | None:
    """Locate an item by exact id in a snapshot and return (scope, vetting_bucket, item)."""
    if not isinstance(snapshot, dict) or not item_id:
        return None
    scopes = snapshot.get("scopes")
    if not isinstance(scopes, dict):
        return None

    work = scopes.get("work")
    if isinstance(work, dict):
        for bucket in ("followups", "commitments", "slackActions", "comingUp", "later"):
            for it in work.get(bucket) or []:
                if isinstance(it, dict) and str(it.get("id") or "") == item_id:
                    return ("work", bucket, it)

    personal = scopes.get("personal")
    if isinstance(personal, dict):
        for it in personal.get("overdue") or []:
            if isinstance(it, dict) and str(it.get("id") or "") == item_id:
                return ("personal", "overdue", it)
        for it in personal.get("needsMe") or []:
            if isinstance(it, dict) and str(it.get("id") or "") == item_id:
                return ("personal", "todo", it)
        for bucket in ("comingUp", "routines", "mailWatch", "later"):
            for it in personal.get(bucket) or []:
                if isinstance(it, dict) and str(it.get("id") or "") == item_id:
                    return ("personal", "mailWatch" if bucket == "later" else bucket, it)
        for it in personal.get("todo") or []:
            if isinstance(it, dict) and str(it.get("id") or "") == item_id:
                bucket = "overdue" if it.get("overdue") else "todo"
                return ("personal", bucket, it)

    if isinstance(work, dict):
        for it in work.get("todo") or []:
            if isinstance(it, dict) and str(it.get("id") or "") == item_id:
                return ("work", "todo", it)

    return None


@dataclass
class _DismissedMatcher:
    dismissed_ids: set[str]
    routine_ids_by_date: dict[str, set[str]]
    bare_legacy_ids: set[str]
    dismissed_fps: set[str]
    canonical_fps_by_scope: dict[str, set[str]]
    source_keys_by_scope: dict[str, set[str]]
    session_watermarks: dict[tuple[str, str], float]
    scoped_title_person: dict[str, set[tuple[str, str]]]
    unscoped_title_person: set[tuple[str, str]]
    scoped_titles_only: dict[str, set[str]]
    unscoped_titles_only: set[str]
    today_iso: str
    all_ids: set[str] = field(default_factory=set)
    occurrence_ids: set[str] = field(default_factory=set)
    occurrence_matchers: dict[str, "_DismissedMatcher"] = field(default_factory=dict)
    cutoff_matchers: dict[str, "_DismissedMatcher"] = field(default_factory=dict)


_OPEN_ENDED_CUTOFF = "9999-12-31"


def _valid_iso_day(raw: Any) -> str:
    """Return `raw` cut to `YYYY-MM-DD` when it parses as a calendar date, else an empty string."""
    text = str(raw or "").strip()[:10]
    try:
        return dt.date.fromisoformat(text).isoformat() if len(text) == 10 else ""
    except ValueError:
        return ""


def _item_occurrence_date(item: dict[str, Any]) -> str:
    """Return the occurrence day a dismissal of `item` should be limited to, or an empty string.

    Calendar events (`cal:` ids or `kind == "event"`) and recurring reminders
    (`recurring is True`) carry a public `occurrenceDate`. Every other item is
    occurrence-independent and keeps whole-item dismissal.
    """
    occurrence = _valid_iso_day(item.get("occurrenceDate"))
    if not occurrence:
        return ""
    item_id = str(item.get("id") or "")
    if item.get("recurring") is True or item_id.startswith("cal:") or item.get("kind") == "event":
        return occurrence
    return ""


def _entry_occurrence_date(meta: dict[str, Any]) -> str:
    """Return the occurrence day a stored dismissal applies to, or an empty string when unscoped.

    New entries store `occurrenceDate` explicitly. Older calendar entries are recovered from
    their dated `cal-uuid:<uuid>:<YYYY-MM-DD>` source key.
    """
    explicit = _valid_iso_day(meta.get("occurrenceDate"))
    if explicit:
        return explicit
    raw_skeys = meta.get("sourceKeys")
    candidates = list(raw_skeys) if isinstance(raw_skeys, list) else []
    if isinstance(meta.get("sourceKey"), str):
        candidates.append(meta["sourceKey"])
    for sk in candidates:
        parts = str(sk or "").strip().lower().split(":")
        if len(parts) >= 3 and parts[0] == "cal-uuid" and parts[1]:
            day = _valid_iso_day(parts[2])
            if day:
                return day
    return ""


def _build_dismissed_matcher(
    dismissed: dict[str, dict[str, Any]] | set[str],
    *,
    today_iso: str | None = None,
    tz: dt.tzinfo | None = None,
) -> _DismissedMatcher:
    """Build exact-id, routine-day, canonical-fp, source-key, session, and scoped title match sets.

    Entries scoped to one occurrence (see `_entry_occurrence_date`) go into per-day
    `occurrence_matchers`, so dismissing a recurring reminder or a dated calendar event hides
    only that occurrence. Unscoped entries also feed `cutoff_matchers`, keyed by the day they
    were dismissed, so an older unscoped dismissal hides occurrences due up to that day only.
    """
    ref_today = today_iso or _local_now().astimezone(tz).date().isoformat()
    if isinstance(dismissed, set):
        dismissed = {key: None for key in dismissed}
    occurrence_groups: dict[str, dict[str, dict[str, Any]]] = {}
    cutoff_groups: dict[str, dict[str, Any]] = {}
    unscoped: dict[str, Any] = {}
    for key, meta in dismissed.items():
        if not isinstance(key, str) or not key.strip():
            continue
        is_routine = isinstance(meta, dict) and str(meta.get("bucket") or "").strip().lower() == "routines"
        occurrence = _entry_occurrence_date(meta) if isinstance(meta, dict) and not is_routine else ""
        if occurrence:
            occurrence_groups.setdefault(occurrence, {})[key] = meta
            continue
        unscoped[key] = meta
        if is_routine:
            continue
        cutoff = (_entry_dismissed_date(meta, tz=tz) if isinstance(meta, dict) else "") or _OPEN_ENDED_CUTOFF
        cutoff_groups.setdefault(cutoff, {})[key] = meta
    matcher = _build_unscoped_dismissed_matcher(unscoped, today_iso=ref_today, tz=tz)
    matcher.all_ids = {key for key in dismissed if isinstance(key, str) and key.strip()}
    matcher.occurrence_ids = {key for group in occurrence_groups.values() for key in group}
    matcher.occurrence_matchers = {
        day: _build_unscoped_dismissed_matcher(group, today_iso=ref_today, tz=tz)
        for day, group in occurrence_groups.items()
    }
    matcher.cutoff_matchers = {
        day: _build_unscoped_dismissed_matcher(group, today_iso=ref_today, tz=tz)
        for day, group in cutoff_groups.items()
    }
    return matcher


def _build_unscoped_dismissed_matcher(
    dismissed: dict[str, Any] | set[str],
    *,
    today_iso: str,
    tz: dt.tzinfo | None = None,
) -> _DismissedMatcher:
    """Build the flat match sets for `dismissed` without any occurrence scoping."""
    ref_today = today_iso
    if isinstance(dismissed, set):
        return _DismissedMatcher(
            dismissed_ids=set(dismissed),
            routine_ids_by_date={},
            bare_legacy_ids=set(dismissed),
            dismissed_fps=set(),
            canonical_fps_by_scope={},
            source_keys_by_scope={},
            session_watermarks={},
            scoped_title_person={},
            unscoped_title_person=set(),
            scoped_titles_only={},
            unscoped_titles_only=set(),
            today_iso=ref_today,
        )

    dismissed_ids: set[str] = set()
    routine_ids_by_date: dict[str, set[str]] = {}
    bare_legacy_ids: set[str] = set()
    dismissed_fps: set[str] = set()
    canonical_fps_by_scope: dict[str, set[str]] = {}
    source_keys_by_scope: dict[str, set[str]] = {}
    session_watermarks: dict[tuple[str, str], float] = {}
    scoped_title_person: dict[str, set[tuple[str, str]]] = {}
    unscoped_title_person: set[tuple[str, str]] = set()
    scoped_titles_only: dict[str, set[str]] = {}
    unscoped_titles_only: set[str] = set()

    for key, meta in dismissed.items():
        if not isinstance(key, str) or not key.strip():
            continue
        if not isinstance(meta, dict):
            dismissed_ids.add(key)
            bare_legacy_ids.add(key)
            continue

        entry_scope = str(meta.get("scope") or "").strip().lower()
        entry_bucket = str(meta.get("bucket") or "").strip().lower()
        if entry_bucket == "routines":
            entry_day = _entry_dismissed_date(meta, tz=tz)
            if entry_day:
                routine_ids_by_date.setdefault(entry_day, set()).add(key)
            continue

        dismissed_ids.add(key)
        fp = str(meta.get("fingerprint") or "").strip()
        if fp:
            dismissed_fps.add(fp)

        cfp = str(meta.get("canonicalFingerprint") or "").strip()
        if not cfp and entry_scope and meta.get("title"):
            cfp = _canonical_dismiss_fingerprint(
                entry_scope,
                {"title": meta.get("title"), "person": meta.get("person"), "source": meta.get("source")},
            )
        if cfp:
            canonical_fps_by_scope.setdefault(entry_scope or "*", set()).add(cfp)

        raw_skeys = meta.get("sourceKeys")
        skeys: list[str] = []
        if isinstance(raw_skeys, list):
            skeys.extend(str(s).strip().lower() for s in raw_skeys if isinstance(s, str) and s.strip())
        elif isinstance(meta.get("sourceKey"), str) and meta["sourceKey"].strip():
            skeys.append(meta["sourceKey"].strip().lower())
        for inferred in _extract_source_keys({"id": key, "title": meta.get("title")}):
            if inferred not in skeys:
                skeys.append(inferred)
        if skeys:
            target_set = source_keys_by_scope.setdefault(entry_scope or "*", set())
            target_set.update(skeys)

        sid = str(meta.get("sessionId") or "").strip()
        if not sid and key.startswith(("aside:", "followup:")):
            sid = key.split(":", 1)[1].strip()
        if sid:
            raw_ts = meta.get("sessionTs")
            if not isinstance(raw_ts, (int, float)) or raw_ts <= 0:
                raw_ts = meta.get("dismissedAtEpoch") or 0.0
            ts_val = float(raw_ts or 0.0)
            wm_key = (entry_scope or "*", sid)
            prev_ts = session_watermarks.get(wm_key, -1.0)
            if ts_val > prev_ts:
                session_watermarks[wm_key] = ts_val

        norm_title = _norm_stable_part(meta.get("title") or "")
        if norm_title:
            norm_person = _norm_stable_part(meta.get("person") or "")
            if not norm_person:
                m_legacy = _LEGACY_LEDGER_ID_RE.match(key)
                if m_legacy:
                    norm_person = _norm_stable_part(m_legacy.group(1))
            if norm_person:
                if entry_scope:
                    scoped_title_person.setdefault(entry_scope, set()).add((norm_title, norm_person))
                else:
                    unscoped_title_person.add((norm_title, norm_person))
            elif len(norm_title) >= 8:
                if entry_scope:
                    scoped_titles_only.setdefault(entry_scope, set()).add(norm_title)
                else:
                    unscoped_titles_only.add(norm_title)
        if not fp and not norm_title and not skeys and not sid:
            bare_legacy_ids.add(key)

    return _DismissedMatcher(
        dismissed_ids=dismissed_ids,
        routine_ids_by_date=routine_ids_by_date,
        bare_legacy_ids=bare_legacy_ids,
        dismissed_fps=dismissed_fps,
        canonical_fps_by_scope=canonical_fps_by_scope,
        source_keys_by_scope=source_keys_by_scope,
        session_watermarks=session_watermarks,
        scoped_title_person=scoped_title_person,
        unscoped_title_person=unscoped_title_person,
        scoped_titles_only=scoped_titles_only,
        unscoped_titles_only=unscoped_titles_only,
        today_iso=ref_today,
    )


def _source_key_namespace(sk: str) -> str:
    return sk.split(":", 1)[0].strip().lower() if ":" in sk else ""


def _cal_uuid_prefix(sk: str) -> str:
    """Return `cal-uuid:<uuid>` without trailing date so midnight flight delays stay matched."""
    cleaned = sk.strip().lower()
    if not cleaned.startswith("cal-uuid:"):
        return ""
    parts = cleaned.split(":")
    return f"{parts[0]}:{parts[1]}" if len(parts) >= 2 and parts[1] else ""


def _is_item_dismissed(
    scope: str,
    bucket: str,
    item: dict[str, Any],
    matcher: _DismissedMatcher,
) -> bool:
    """Return True if `item` in `scope`/`bucket` is hidden by a stored dismissal.

    Daily routines stay dismissed only on the day they were checked off. Calendar events and
    recurring reminders (see `_item_occurrence_date`) match only dismissals of the same
    occurrence day, plus unscoped dismissals made on or after that day. Calendar ids already
    embed the event day, so an exact calendar id always matches.
    """
    norm_bucket = str(bucket or "").strip().lower()
    item_id = str(item.get("id") or "")

    if norm_bucket == "routines":
        today_routines = matcher.routine_ids_by_date.get(matcher.today_iso)
        if item_id and today_routines and item_id in today_routines:
            return True
        if item_id and item_id in matcher.dismissed_ids:
            return True
        return False

    occurrence = _item_occurrence_date(item)
    if not occurrence:
        if item_id and item_id in matcher.occurrence_ids:
            return True
        return _matches_dismissal(scope, bucket, item, matcher)

    if item_id.startswith("cal:"):
        legacy_id = str(item.get("_legacyId") or "")
        if item_id in matcher.all_ids or (legacy_id and legacy_id in matcher.all_ids):
            return True
    same_day = matcher.occurrence_matchers.get(occurrence)
    if same_day is not None and _matches_dismissal(scope, bucket, item, same_day):
        return True
    return any(
        cutoff >= occurrence and _matches_dismissal(scope, bucket, item, cutoff_matcher)
        for cutoff, cutoff_matcher in matcher.cutoff_matchers.items()
    )


def _matches_dismissal(
    scope: str,
    bucket: str,
    item: dict[str, Any],
    matcher: _DismissedMatcher,
) -> bool:
    """Return True if `item` matches the flat id, source-key, fingerprint, session or title sets of `matcher`."""
    norm_scope = str(scope or "").strip().lower()
    item_id = str(item.get("id") or "")

    if item_id and item_id in matcher.dismissed_ids:
        return True
    legacy_id = str(item.get("_legacyId") or "")
    if legacy_id and legacy_id in matcher.bare_legacy_ids:
        return True
    if legacy_id and legacy_id in matcher.dismissed_ids:
        return True
    skeys = _extract_source_keys(item)
    if skeys:
        scoped_keys = matcher.source_keys_by_scope.get(norm_scope, ())
        any_keys = matcher.source_keys_by_scope.get("*", ())
        for sk in skeys:
            if sk in scoped_keys or sk in any_keys:
                return True
    # Calendar identity includes the occurrence start; a different event with the
    # same title on that date must not disappear with it.
    if any(sk.startswith("cal-uuid:") for sk in skeys):
        return False
    # Avoid cross-suppressing two distinct upstream Gmail threads (distinct `gmail:` source keys)
    # solely via fingerprint, canonical fingerprint, or title fallback.
    has_distinct_gmail_key = any(sk.startswith("gmail:") for sk in skeys)
    if not has_distinct_gmail_key and matcher.dismissed_fps:
        fp = home_vetting.item_fingerprint(scope, bucket, item)
        if fp in matcher.dismissed_fps:
            return True
    if not has_distinct_gmail_key:
        cfp = _canonical_dismiss_fingerprint(scope, item)
        if cfp:
            if cfp in matcher.canonical_fps_by_scope.get(norm_scope, ()):
                return True
            if cfp in matcher.canonical_fps_by_scope.get("*", ()):
                return True
    sid = str(item.get("sessionId") or "").strip()
    if sid and (item_id.startswith(("dec:", "aside:", "followup:")) or item.get("kind") in ("decision", "reply", "action")):
        wm = matcher.session_watermarks.get((norm_scope, sid))
        if wm is None:
            wm = matcher.session_watermarks.get(("*", sid))
        if wm is not None:
            item_ts = float(item.get("ts") or 0.0)
            if item_ts <= 0.0 or wm <= 0.0 or item_ts <= wm + 5.0:
                return True
    if not has_distinct_gmail_key:
        norm_title = _norm_stable_part(item.get("summary") or item.get("title") or "")
        if norm_title:
            norm_person = _norm_stable_part(item.get("person") or "")
            if norm_person:
                if (norm_title, norm_person) in matcher.scoped_title_person.get(norm_scope, ()):
                    return True
                if (norm_title, norm_person) in matcher.unscoped_title_person:
                    return True
            elif len(norm_title) >= 8:
                if norm_title in matcher.scoped_titles_only.get(norm_scope, ()):
                    return True
                if norm_title in matcher.unscoped_titles_only:
                    return True
    return False


def _migrate_legacy_dismissed_sync(
    snapshot: dict[str, Any],
    dismissed_path: Path,
) -> dict[str, dict[str, Any]]:
    """Auto-migrate legacy positional dismissed keys matching `_legacyId` to stable id + fingerprint (cross-process locked)."""
    scopes = snapshot.get("scopes")
    if not isinstance(scopes, dict):
        return _read_dismissed_sync(dismissed_path)

    candidates: list[tuple[str, str, dict[str, Any]]] = []
    work = scopes.get("work")
    if isinstance(work, dict):
        for bucket in ("followups", "commitments", "slackActions", "comingUp", "later"):
            for it in work.get(bucket) or []:
                if isinstance(it, dict) and it.get("_legacyId"):
                    candidates.append(("work", bucket, it))
    personal = scopes.get("personal")
    if isinstance(personal, dict):
        for it in personal.get("overdue") or []:
            if isinstance(it, dict) and it.get("_legacyId"):
                candidates.append(("personal", "overdue", it))
        for it in personal.get("needsMe") or []:
            if isinstance(it, dict) and it.get("_legacyId"):
                candidates.append(("personal", "todo", it))
        for bucket in ("comingUp", "routines", "mailWatch"):
            for it in personal.get(bucket) or []:
                if isinstance(it, dict) and it.get("_legacyId"):
                    candidates.append(("personal", bucket, it))

    if not candidates:
        return _read_dismissed_sync(dismissed_path)

    with _locked_file(dismissed_path):
        revision, items, cleared_legs = _read_dismissed_state_sync(dismissed_path, strict=False)
        if not items:
            return items

        bare_legacy_keys = {
            k
            for k, meta in items.items()
            if isinstance(meta, dict)
            and not str(meta.get("fingerprint") or "").strip()
            and not str(meta.get("title") or "").strip()
        }
        if not bare_legacy_keys:
            return items

        changed = False
        for scope_name, bucket_name, it in candidates:
            legacy_id = str(it.get("_legacyId") or "")
            new_id = str(it.get("id") or "")
            if not legacy_id or not new_id or legacy_id not in bare_legacy_keys or legacy_id not in items:
                continue
            old_meta = items.pop(legacy_id)
            fp = home_vetting.item_fingerprint(scope_name, bucket_name, it)
            cfp = _canonical_dismiss_fingerprint(scope_name, it)
            title = str(it.get("summary") or it.get("title") or "").strip()
            person = str(it.get("person") or "").strip()
            skeys = _extract_source_keys(it)
            migrated: dict[str, Any] = {
                "dismissedAt": old_meta.get("dismissedAt") or _local_now().isoformat(timespec="seconds"),
                "dismissedAtEpoch": old_meta.get("dismissedAtEpoch") or round(_local_now().timestamp(), 3),
                "fingerprint": fp,
                "scope": scope_name,
                "bucket": bucket_name,
                "migratedFromLegacyId": legacy_id,
            }
            if cfp:
                migrated["canonicalFingerprint"] = cfp
            if title:
                migrated["title"] = title
            if person:
                migrated["person"] = person
            if skeys:
                migrated["sourceKeys"] = skeys
            items[new_id] = migrated
            bare_legacy_keys.discard(legacy_id)
            changed = True

        if changed:
            try:
                _write_dismissed_state_atomic_sync(
                    dismissed_path,
                    items,
                    revision=revision + 1,
                    cleared_legs=cleared_legs,
                )
            except OSError:
                log.warning("failed to persist migrated legacy dismissed entries path=%s", dismissed_path)
        return items


def _apply_dismissed(
    snapshot: dict[str, Any],
    dismissed: dict[str, dict[str, Any]] | set[str],
    tz: dt.tzinfo | None = None,
) -> dict[str, Any]:
    """Return a copy of snapshot with dismissed items removed and counts + slackMeta recomputed."""
    if not dismissed:
        return snapshot
    scopes = snapshot.get("scopes")
    if not isinstance(scopes, dict):
        return snapshot

    snap_date = str(snapshot.get("date") or "").strip()[:10] or _local_now().astimezone(tz).date().isoformat()
    matcher = _build_dismissed_matcher(dismissed, today_iso=snap_date, tz=tz)
    suppressed_work_ids: set[str] = set()

    next_scopes: dict[str, Any] = {}
    work = scopes.get("work")
    if isinstance(work, dict):
        followups: list[dict[str, Any]] = []
        for it in work.get("followups") or []:
            if not isinstance(it, dict):
                continue
            if _is_item_dismissed("work", "followups", it, matcher):
                if it.get("id"):
                    suppressed_work_ids.add(str(it["id"]))
                continue
            followups.append(it)

        commitments: list[dict[str, Any]] = []
        for it in work.get("commitments") or []:
            if not isinstance(it, dict):
                continue
            if _is_item_dismissed("work", "commitments", it, matcher):
                if it.get("id"):
                    suppressed_work_ids.add(str(it["id"]))
                continue
            commitments.append(it)

        raw_slack_actions = [it for it in (work.get("slackActions") or []) if isinstance(it, dict)]
        slack_actions: list[dict[str, Any]] = []
        dismissed_slack_count = 0
        for it in raw_slack_actions:
            if _is_item_dismissed("work", "slackActions", it, matcher):
                dismissed_slack_count += 1
                if it.get("id"):
                    suppressed_work_ids.add(str(it["id"]))
                continue
            slack_actions.append(it)

        work_coming_up = [
            it
            for it in (work.get("comingUp") or [])
            if isinstance(it, dict) and not _is_item_dismissed("work", "comingUp", it, matcher)
        ]

        work_later: list[dict[str, Any]] = []
        for it in work.get("later") or []:
            if not isinstance(it, dict):
                continue
            if _is_item_dismissed("work", "later", it, matcher):
                if it.get("id"):
                    suppressed_work_ids.add(str(it["id"]))
                continue
            work_later.append(it)

        todo = [
            it
            for it in (work.get("todo") or [])
            if isinstance(it, dict)
            and str(it.get("id") or "") not in suppressed_work_ids
            and not _is_item_dismissed("work", "todo", it, matcher)
        ]
        one_on_ones = work.get("oneOnOnes") or []
        next_slack_meta = work.get("slackMeta")
        if isinstance(next_slack_meta, dict) and dismissed_slack_count > 0:
            raw_open = int(next_slack_meta.get("openTodos") or 0)
            adjusted_open = max(len(slack_actions), raw_open - dismissed_slack_count)
            if len(raw_slack_actions) > 0 and len(slack_actions) == 0 and raw_open <= len(raw_slack_actions):
                adjusted_open = 0
            next_slack_meta = {**next_slack_meta, "openTodos": adjusted_open}
        next_work: dict[str, Any] = {
            **work,
            "followups": followups,
            "commitments": commitments,
            "slackActions": slack_actions,
            "later": work_later,
            "todo": todo,
            "counts": _work_counts(followups, commitments, slack_actions, one_on_ones, work_later),
        }
        if "comingUp" in work:
            next_work["comingUp"] = work_coming_up
        if next_slack_meta is not None:
            next_work["slackMeta"] = next_slack_meta
        next_scopes["work"] = next_work

    personal = scopes.get("personal")
    if isinstance(personal, dict):
        overdue = [
            it
            for it in (personal.get("overdue") or [])
            if isinstance(it, dict) and not _is_item_dismissed("personal", "overdue", it, matcher)
        ]
        needs_me = [
            it
            for it in (personal.get("needsMe") or [])
            if isinstance(it, dict) and not _is_item_dismissed("personal", "todo", it, matcher)
        ]
        coming_up = [
            it
            for it in (personal.get("comingUp") or [])
            if isinstance(it, dict) and not _is_item_dismissed("personal", "comingUp", it, matcher)
        ]
        routines = [
            it
            for it in (personal.get("routines") or [])
            if isinstance(it, dict) and not _is_item_dismissed("personal", "routines", it, matcher)
        ]
        mail_watch = [
            it
            for it in (personal.get("mailWatch") or [])
            if isinstance(it, dict) and not _is_item_dismissed("personal", "mailWatch", it, matcher)
        ]
        personal_later = [
            it
            for it in (personal.get("later") if isinstance(personal.get("later"), list) else mail_watch)
            if isinstance(it, dict)
            and not _is_item_dismissed("personal", "mailWatch", it, matcher)
            and not _is_item_dismissed("personal", "later", it, matcher)
        ]
        todo = [
            it
            for it in (personal.get("todo") or [])
            if isinstance(it, dict)
            and not _is_item_dismissed("personal", "overdue" if it.get("overdue") else "todo", it, matcher)
        ]
        if not overdue and not needs_me and todo:
            overdue = [it for it in todo if it.get("overdue")]
            needs_me = [it for it in todo if not it.get("overdue")]
        next_scopes["personal"] = {
            **personal,
            "overdue": overdue,
            "needsMe": needs_me,
            "comingUp": coming_up,
            "routines": routines,
            "mailWatch": mail_watch,
            "later": personal_later,
            "todo": todo,
            "counts": _personal_counts(overdue, needs_me, coming_up, routines, mail_watch, personal_later),
        }

    return {**snapshot, "scopes": {**scopes, **next_scopes}}


def _resolve_cleared_leg_ids(
    snapshot: dict[str, Any] | None,
    cleared_legs: dict[str, dict[str, Any]],
) -> list[str]:
    """Return active cleared leg IDs (matching exact sourceKey and Calendar UUID across renames/midnight delays)."""
    if not cleared_legs:
        return []
    out: list[str] = []
    seen: set[str] = set()
    cleared_skeys: set[str] = set()
    cleared_cal_uuids: set[str] = set()
    for leg_id, meta in cleared_legs.items():
        if leg_id not in seen:
            seen.add(leg_id)
            out.append(leg_id)
        if isinstance(meta, dict):
            sk = str(meta.get("sourceKey") or "").strip().lower()
            if sk:
                cleared_skeys.add(sk)
                cal_prefix = _cal_uuid_prefix(sk)
                if cal_prefix:
                    cleared_cal_uuids.add(cal_prefix)
    if (cleared_skeys or cleared_cal_uuids) and isinstance(snapshot, dict):
        personal = (snapshot.get("scopes") or {}).get("personal")
        if isinstance(personal, dict):
            for bucket in ("comingUp", "needsMe", "overdue", "todo"):
                for it in personal.get(bucket) or []:
                    if not isinstance(it, dict):
                        continue
                    item_id = str(it.get("id") or "")
                    if not item_id or item_id in seen:
                        continue
                    sk = str(it.get("sourceKey") or "").strip().lower()
                    cal_prefix = _cal_uuid_prefix(sk) if sk else ""
                    if (sk and sk in cleared_skeys) or (cal_prefix and cal_prefix in cleared_cal_uuids):
                        seen.add(item_id)
                        out.append(item_id)
    return out


_CLIENT_ITEM_BUCKETS: tuple[str, ...] = (
    "followups", "commitments", "slackActions", "overdue", "needsMe",
    "comingUp", "routines", "mailWatch", "later", "todo",
)


def _visible_occurrence_item_ids(snapshot: dict[str, Any] | None) -> set[str]:
    """Return ids of occurrence-scoped items (see `_item_occurrence_date`) still shown in `snapshot`."""
    visible: set[str] = set()
    scopes = snapshot.get("scopes") if isinstance(snapshot, dict) else None
    if not isinstance(scopes, dict):
        return visible
    for scope_data in scopes.values():
        if not isinstance(scope_data, dict):
            continue
        for bucket in _CLIENT_ITEM_BUCKETS:
            for it in scope_data.get(bucket) or []:
                if isinstance(it, dict) and it.get("id") and _item_occurrence_date(it):
                    visible.add(str(it["id"]))
    return visible


def _collect_client_dismissed_meta(
    dismissed: dict[str, dict[str, Any]],
    scope: str | None,
    *,
    today_iso: str,
    redact_work: bool = False,
    tz: dt.tzinfo | None = None,
    visible_snapshot: dict[str, Any] | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Return (dismissedIds, dismissedSessions) safe for client live-session suppression.

    The client hides items by id. A recurring reminder keeps its id across occurrences, so
    ids of occurrence-scoped items still shown in `visible_snapshot` (the server-filtered
    snapshot) are left out, otherwise the client would hide the next occurrence again.
    """
    shown_occurrence_ids = _visible_occurrence_item_ids(visible_snapshot)
    ids: list[str] = []
    seen_ids: set[str] = set()
    sessions_map: dict[tuple[str, str], float] = {}
    for key, meta in dismissed.items():
        if not isinstance(key, str) or not key.strip() or not isinstance(meta, dict):
            continue
        entry_scope = str(meta.get("scope") or "").strip().lower()
        entry_bucket = str(meta.get("bucket") or "").strip().lower()
        if entry_bucket == "routines" and _entry_dismissed_date(meta, tz=tz) != today_iso:
            continue
        if redact_work and (
            entry_scope == "work"
            or (
                not entry_scope
                and key.startswith(("ledger:", "ledger-todo:", "hex-", "rem:", "slack-", "slack:", "1on1:"))
            )
        ):
            continue
        if scope in VALID_SCOPES and entry_scope and entry_scope != scope:
            continue
        if key in shown_occurrence_ids:
            continue
        if key not in seen_ids:
            seen_ids.add(key)
            ids.append(key)
        sid = str(meta.get("sessionId") or "").strip()
        if not sid and key.startswith(("aside:", "followup:")):
            sid = key.split(":", 1)[1].strip()
        if sid:
            raw_ts = meta.get("sessionTs")
            if not isinstance(raw_ts, (int, float)) or raw_ts <= 0:
                raw_ts = meta.get("dismissedAtEpoch") or 0.0
            ts_val = float(raw_ts or 0.0)
            s_key = (entry_scope or (scope or "*"), sid)
            if ts_val > sessions_map.get(s_key, -1.0):
                sessions_map[s_key] = ts_val
    dismissed_sessions = [
        {"sessionId": sid, "ts": ts_val, **({"scope": sc} if sc in VALID_SCOPES else {})}
        for (sc, sid), ts_val in sessions_map.items()
    ]
    return ids, dismissed_sessions


def _apply_display_caps(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Apply display caps to work buckets after vetting/dismissal and keep counts consistent."""
    scopes = snapshot.get("scopes")
    if not isinstance(scopes, dict):
        return snapshot
    work = scopes.get("work")
    if not isinstance(work, dict):
        return snapshot
    raw_followups = work.get("followups")
    raw_commitments = work.get("commitments")
    needs_fu_cap = isinstance(raw_followups, list) and len(raw_followups) > WORK_BUCKET_DISPLAY_LIMIT
    needs_cm_cap = isinstance(raw_commitments, list) and len(raw_commitments) > WORK_BUCKET_DISPLAY_LIMIT
    if not needs_fu_cap and not needs_cm_cap:
        return snapshot

    followups = raw_followups[:WORK_BUCKET_DISPLAY_LIMIT] if isinstance(raw_followups, list) else []
    commitments = raw_commitments[:WORK_BUCKET_DISPLAY_LIMIT] if isinstance(raw_commitments, list) else []
    slack_actions = work.get("slackActions") if isinstance(work.get("slackActions"), list) else []
    one_on_ones = work.get("oneOnOnes") if isinstance(work.get("oneOnOnes"), list) else []
    work_later = work.get("later") if isinstance(work.get("later"), list) else []
    next_work = {
        **work,
        "followups": followups,
        "commitments": commitments,
        "counts": _work_counts(followups, commitments, slack_actions, one_on_ones, work_later),
    }
    return {**snapshot, "scopes": {**scopes, "work": next_work}}


def format_response(
    snapshot: dict[str, Any],
    scope: str | None,
    *,
    stale: bool,
    refreshing: bool,
    dismiss_revision: int = 0,
    dismissed_ids: list[str] | None = None,
    dismissed_sessions: list[dict[str, Any]] | None = None,
    cleared_leg_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Project a stored snapshot into the HTTP response shape (scoped or full)."""
    clean_snapshot = _apply_display_caps(_strip_snapshot_internal_fields(snapshot))
    # Local test override (a private file on this Mac, never a request parameter) moves the date
    # for the per-request parts only: the compass and Work away mode.
    local_now = _local_now()
    now_dt = work_away.as_of_override() or local_now
    away = work_away.work_away(now_dt)
    is_away_active = bool(away and away["state"] == "away")
    redact_work = bool(is_away_active and scope in (None, "work"))

    vetting_block = clean_snapshot.get("vetting") or {
        "ok": False,
        "model": "",
        "vettedAt": "",
        "suppressedWork": 0,
        "suppressedPersonal": 0,
        "suppressed": [],
    }
    freshness_block = clean_snapshot.get("freshness") or {"expiredWork": 0, "expired": [], "relabelled": []}
    sources_block = dict(clean_snapshot.get("sources") or {})
    if is_away_active:
        vetting_block = {
            **vetting_block,
            "suppressedWork": 0,
            "suppressed": [
                s for s in (vetting_block.get("suppressed") or [])
                if isinstance(s, dict) and s.get("scope") != "work"
            ],
        }
        freshness_block = {"expiredWork": 0, "expired": [], "relabelled": []}
        for work_source_key in (
            "basalBrief",
            "slackLedger",
            "slackCache",
            "hexReports",
            "hexMeetings",
            "oneOnOneState",
        ):
            sources_block.pop(work_source_key, None)

    base = {
        "version": clean_snapshot.get("version", SNAPSHOT_VERSION),
        "generatedAt": clean_snapshot.get("generatedAt"),
        "generatedAtEpoch": clean_snapshot.get("generatedAtEpoch", 0.0),
        "date": clean_snapshot.get("date") or now_dt.date().isoformat(),
        "dateLabel": clean_snapshot.get("dateLabel") or _date_label(now_dt),
        "stale": stale,
        "refreshing": refreshing,
        "dismissRevision": max(0, int(dismiss_revision)),
        "dismissedIds": [] if (redact_work and scope == "work") else list(dismissed_ids or []),
        "dismissedSessions": [] if (redact_work and scope == "work") else list(dismissed_sessions or []),
        **({} if scope == "work" else {"clearedLegIds": list(cleared_leg_ids or [])}),
        "sources": sources_block,
        "vetting": vetting_block,
        "freshness": freshness_block,
        "workAway": away,
        "workAwayWindow": work_away.away_window(now_dt),
    }
    scopes = clean_snapshot.get("scopes") if isinstance(clean_snapshot.get("scopes"), dict) else {}
    if redact_work:
        # Away: nothing from Work is shown. The stored snapshot keeps refreshing for a later catch-up.
        scopes = {**scopes, "work": work_away.blank_work_scope(_empty_snapshot(now_dt)["scopes"]["work"])}
    if scope in (None, "personal"):
        # Ordinary Tuesday compass is rebuilt per request (journal + today's date), Personal only.
        personal = scopes.get("personal")
        if not isinstance(personal, dict):
            personal = _empty_snapshot(now_dt)["scopes"]["personal"]
        scopes = {**scopes, "personal": {**personal, "compass": compass.compass_for_personal(personal, now_dt)}}
    proactive = home_proactive.read_proactive_sync(now_dt=local_now)
    for name in VALID_SCOPES if scope is None else (scope,):
        if name in proactive:
            baseline = scopes.get(name)
            if not isinstance(baseline, dict):
                baseline = _empty_snapshot(now_dt)["scopes"][name]
            fields = proactive[name]
            used = fields.get("usedInspirations")
            if name == "work" and redact_work:
                # Generated cards carry an id and can name work topics. The built-in ones are public.
                fields = {"inspiration": None}
                used = [row for row in used if "id" not in row] if used is not None else None
            if used is not None:
                fields = {**fields, "usedInspirations": [row["title"] for row in used]}
            scopes = {**scopes, name: {**baseline, **fields}}
    if scope in VALID_SCOPES:
        empty = _empty_snapshot(now_dt)["scopes"][scope]
        scoped = scopes.get(scope) if isinstance(scopes.get(scope), dict) else empty
        return {
            **base,
            "scope": scope,
            **scoped,
            "scopes": {scope: scoped},
        }
    return {**base, "scopes": scopes}


class HomeSnapshotStore:
    """In-memory + disk-backed home snapshot store with coalesced background refreshes and locked dismiss persistence."""

    def __init__(
        self,
        *,
        snapshot_path: Path | None = None,
        dismissed_path: Path | None = None,
        list_sessions_fn: Callable[[], Awaitable[dict[str, Any]]] | None = None,
        followup_queue: Any = None,
    ) -> None:
        self._path_override = snapshot_path
        self._dismissed_path_override = dismissed_path
        self._list_sessions_fn = list_sessions_fn
        self._followup_queue = followup_queue
        self._cached: dict[str, Any] | None = None
        self._cached_mtime_ns: int | None = None
        self._refresh_task: asyncio.Task[dict[str, Any]] | None = None
        self._reminder_locks: dict[str, asyncio.Lock] = {}

    @property
    def snapshot_path(self) -> Path:
        return self._path_override or config.HOME_SNAPSHOT_FILE

    @property
    def dismissed_path(self) -> Path:
        return self._dismissed_path_override or config.HOME_DISMISSED_FILE

    def reset_memory(self) -> None:
        self._cached = None
        self._cached_mtime_ns = None

    def _reminder_lock(self, item_id: str) -> asyncio.Lock:
        key = item_id.split(":", 1)[1].strip().lower() if ":" in item_id else item_id
        lock = self._reminder_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._reminder_locks[key] = lock
        return lock

    def _is_stale(self, snapshot: dict[str, Any] | None, now_dt: dt.datetime) -> bool:
        if not snapshot:
            return True
        if snapshot.get("version") != SNAPSHOT_VERSION:
            return True
        epoch = snapshot.get("generatedAtEpoch")
        if not isinstance(epoch, (int, float)) or epoch <= 0:
            return True
        if snapshot.get("date") != now_dt.date().isoformat():
            return True
        return (now_dt.timestamp() - float(epoch)) > config.HOME_SNAPSHOT_TTL_SEC

    def _is_refreshing(self) -> bool:
        return self._refresh_task is not None and not self._refresh_task.done()

    def _ensure_refresh_task(self) -> asyncio.Task[dict[str, Any]]:
        if self._refresh_task is None or self._refresh_task.done():
            self._refresh_task = asyncio.create_task(self._run_refresh())
        return self._refresh_task

    async def _run_refresh(self) -> dict[str, Any]:
        snapshot = await collect_snapshot(
            list_sessions_fn=self._list_sessions_fn,
            followup_queue=self._followup_queue,
        )
        try:
            await asyncio.to_thread(_migrate_legacy_dismissed_sync, snapshot, self.dismissed_path)
        except OSError:
            log.warning("legacy dismissed migration skipped path=%s", self.dismissed_path)
        clean_snapshot = _strip_snapshot_internal_fields(snapshot)
        try:
            _, mtime_ns, winning = await asyncio.to_thread(
                _write_snapshot_if_newer_sync, self.snapshot_path, clean_snapshot
            )
            clean_snapshot = winning
        except OSError:
            log.exception("failed to write home snapshot cache path=%s", self.snapshot_path)
            mtime_ns = None
        self._cached = clean_snapshot
        if mtime_ns is not None:
            self._cached_mtime_ns = mtime_ns
        return clean_snapshot

    async def _load_cached_from_disk(self) -> None:
        status, mtime_ns, disk_data = await asyncio.to_thread(
            _read_snapshot_sync, self.snapshot_path, self._cached_mtime_ns
        )
        if status == "loaded" and disk_data is not None:
            # A pre-range snapshot can contain two actionable IDs for one event.
            # Treat that schema as a cold start, not stale-while-revalidate data.
            self._cached = None if disk_data.get("version") == 5 else disk_data
            self._cached_mtime_ns = mtime_ns
        elif status == "missing":
            self._cached = None
            self._cached_mtime_ns = None

    async def _load_dismissed_state(
        self,
    ) -> tuple[int, dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        return await asyncio.to_thread(_read_dismissed_state_sync, self.dismissed_path, strict=False)

    def _project_response(
        self,
        snapshot: dict[str, Any],
        scope: str | None,
        *,
        stale: bool,
        refreshing: bool,
        revision: int,
        dismissed_items: dict[str, dict[str, Any]],
        cleared_legs: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        now_dt = work_away.as_of_override() or _local_now()
        away = work_away.work_away(now_dt)
        redact_work = bool(away and away["state"] == "away")
        snap_date = str(snapshot.get("date") or "").strip()[:10] or now_dt.date().isoformat()
        filtered = _apply_dismissed(snapshot, dismissed_items, tz=now_dt.tzinfo)
        pruned_legs = dict(cleared_legs)
        _prune_cleared_legs(pruned_legs, today=now_dt.date(), now_epoch=now_dt.timestamp())
        dismissed_ids, dismissed_sessions = _collect_client_dismissed_meta(
            dismissed_items,
            scope,
            today_iso=snap_date,
            redact_work=redact_work,
            tz=now_dt.tzinfo,
            visible_snapshot=filtered,
        )
        cleared_leg_ids = _resolve_cleared_leg_ids(filtered, pruned_legs)
        return format_response(
            filtered,
            scope,
            stale=stale,
            refreshing=refreshing,
            dismiss_revision=revision,
            dismissed_ids=dismissed_ids,
            dismissed_sessions=dismissed_sessions,
            cleared_leg_ids=cleared_leg_ids,
        )

    async def get(self, scope: str | None = None, *, auto_refresh: bool = True) -> dict[str, Any]:
        await self._load_cached_from_disk()
        now_dt = _local_now()
        stale = self._is_stale(self._cached, now_dt)
        if stale and auto_refresh:
            self._ensure_refresh_task()
        refreshing = self._is_refreshing()
        snapshot = self._cached or _empty_snapshot(now_dt, stale=True, refreshing=refreshing)
        revision, dismissed_items, cleared_legs = await self._load_dismissed_state()
        return self._project_response(
            snapshot,
            scope,
            stale=stale,
            refreshing=refreshing,
            revision=revision,
            dismissed_items=dismissed_items,
            cleared_legs=cleared_legs,
        )

    async def refresh(self, scope: str | None = None) -> dict[str, Any]:
        task = self._ensure_refresh_task()
        snapshot = await task
        revision, dismissed_items, cleared_legs = await self._load_dismissed_state()
        return self._project_response(
            snapshot,
            scope,
            stale=False,
            refreshing=False,
            revision=revision,
            dismissed_items=dismissed_items,
            cleared_legs=cleared_legs,
        )

    async def dismiss(
        self,
        item_id: str,
        scope: str | None = None,
        *,
        fingerprint: str | None = None,
        title: str | None = None,
        session_id: str | None = None,
        source_key: str | None = None,
        bucket: str | None = None,
        ts: float | None = None,
    ) -> dict[str, Any]:
        now_dt = _local_now()
        await self._load_cached_from_disk()
        found = _find_item_in_snapshot(self._cached, item_id)
        entry: dict[str, Any] = {
            "dismissedAt": now_dt.isoformat(timespec="seconds"),
            "dismissedAtEpoch": round(now_dt.timestamp(), 3),
            "dismissedDate": now_dt.date().isoformat(),
        }
        effective_scope = scope or ""
        effective_bucket = str(bucket or "").strip()
        effective_fp = str(fingerprint or "").strip()
        effective_cfp = ""
        effective_title = str(title or "").strip()
        effective_person = ""
        effective_source = ""
        effective_sid = str(session_id or "").strip()
        effective_session_ts: float | None = ts if isinstance(ts, (int, float)) and ts > 0 else None
        effective_skeys: list[str] = []

        if source_key and source_key.strip():
            effective_skeys.append(source_key.strip().lower())

        if found is not None:
            found_scope, found_bucket, found_item = found
            effective_scope = found_scope
            effective_bucket = found_bucket
            effective_fp = home_vetting.item_fingerprint(found_scope, found_bucket, found_item) or effective_fp
            effective_cfp = _canonical_dismiss_fingerprint(found_scope, found_item)
            effective_title = str(found_item.get("summary") or found_item.get("title") or "").strip() or effective_title
            effective_person = str(found_item.get("person") or "").strip()
            effective_source = str(found_item.get("source") or "").strip()
            if not effective_sid and found_item.get("sessionId"):
                effective_sid = str(found_item.get("sessionId")).strip()
            if effective_session_ts is None and isinstance(found_item.get("ts"), (int, float)):
                effective_session_ts = float(found_item["ts"])
            for sk in _extract_source_keys(found_item):
                if sk not in effective_skeys:
                    effective_skeys.append(sk)
            if found_bucket != "routines":
                found_occurrence = _item_occurrence_date(found_item)
                if found_occurrence:
                    entry["occurrenceDate"] = found_occurrence
        else:
            for sk in _extract_source_keys({"id": item_id, "title": effective_title, "sourceKey": source_key}):
                if sk not in effective_skeys:
                    effective_skeys.append(sk)
            if effective_title and effective_scope:
                effective_cfp = _canonical_dismiss_fingerprint(effective_scope, {"title": effective_title})

        if not effective_sid and item_id.startswith(("aside:", "followup:")):
            effective_sid = item_id.split(":", 1)[1].strip()

        if effective_scope:
            entry["scope"] = effective_scope
        if effective_bucket:
            entry["bucket"] = effective_bucket
        if effective_fp:
            entry["fingerprint"] = effective_fp
        if effective_cfp:
            entry["canonicalFingerprint"] = effective_cfp
        if effective_title:
            entry["title"] = effective_title
        if effective_person:
            entry["person"] = effective_person
        if effective_source:
            entry["source"] = effective_source
        if effective_skeys:
            entry["sourceKeys"] = effective_skeys
        if effective_sid:
            entry["sessionId"] = effective_sid
            entry["sessionTs"] = round(effective_session_ts or now_dt.timestamp(), 3)

        def _apply_add(items: dict[str, dict[str, Any]], _legs: dict[str, dict[str, Any]]) -> bool:
            items[item_id] = entry
            return True

        try:
            revision, items, cleared_legs = await asyncio.to_thread(
                _mutate_dismissed_sync, self.dismissed_path, _apply_add
            )
        except DismissedStoreError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        reminder_completed = False
        if item_id.startswith(("due:", "rem:")):
            async with self._reminder_lock(item_id):
                # Re-check whether item is still dismissed (in case an Undo arrived while waiting)
                _, current_items, _ = await self._load_dismissed_state()
                if item_id in current_items:
                    reminder_completed = await complete_apple_reminder(item_id)
                    if reminder_completed:
                        still_dismissed = False

                        def _mark_completed(
                            cur: dict[str, dict[str, Any]], _legs: dict[str, dict[str, Any]]
                        ) -> bool:
                            nonlocal still_dismissed
                            if item_id in cur and isinstance(cur[item_id], dict):
                                cur[item_id]["reminderCompleted"] = True
                                still_dismissed = True
                                return True
                            still_dismissed = False
                            return False

                        try:
                            revision, items, cleared_legs = await asyncio.to_thread(
                                _mutate_dismissed_sync, self.dismissed_path, _mark_completed
                            )
                        except DismissedStoreError:
                            still_dismissed = True
                        if not still_dismissed:
                            # An inter-tab Undo removed the dismissal while Apple completion was running:
                            # immediately reopen the Apple Reminder under the same per-UUID lock!
                            await uncomplete_apple_reminder(item_id)
                            reminder_completed = False

        stale = self._is_stale(self._cached, now_dt)
        refreshing = self._is_refreshing()
        snapshot = self._cached or _empty_snapshot(now_dt, stale=True, refreshing=refreshing)
        resp = self._project_response(
            snapshot,
            scope,
            stale=stale,
            refreshing=refreshing,
            revision=revision,
            dismissed_items=items,
            cleared_legs=cleared_legs,
        )
        resp["reminderCompleted"] = reminder_completed
        return resp

    async def undismiss(
        self,
        item_id: str | None = None,
        *,
        clear_all: bool = False,
        scope: str | None = None,
    ) -> dict[str, Any]:
        now_dt = _local_now()
        await self._load_cached_from_disk()
        found = _find_item_in_snapshot(self._cached, item_id) if (item_id and not clear_all) else None
        reopen_ids: list[str] = []

        def _apply_remove(items: dict[str, dict[str, Any]], _legs: dict[str, dict[str, Any]]) -> bool:
            if clear_all:
                if not items:
                    return False
                for key, meta in items.items():
                    if isinstance(meta, dict) and meta.get("reminderCompleted") and key not in reopen_ids:
                        reopen_ids.append(key)
                items.clear()
                return True
            if item_id is None:
                return False

            removed = items.pop(item_id, None)
            if isinstance(removed, dict) and removed.get("reminderCompleted"):
                reopen_ids.append(item_id)
            changed = removed is not None

            target_fps: set[str] = set()
            target_cfps: set[str] = set()
            target_skeys: set[str] = set()
            target_scope = (scope or "").strip().lower()
            target_norm_title = ""
            target_norm_person = ""

            if isinstance(removed, dict):
                if removed.get("fingerprint"):
                    target_fps.add(str(removed["fingerprint"]))
                if removed.get("canonicalFingerprint"):
                    target_cfps.add(str(removed["canonicalFingerprint"]))
                for sk in removed.get("sourceKeys") or []:
                    if isinstance(sk, str) and sk.strip():
                        target_skeys.add(sk.strip().lower())
                if removed.get("scope"):
                    target_scope = str(removed["scope"]).strip().lower()
                if removed.get("title"):
                    target_norm_title = _norm_stable_part(removed["title"])
                if removed.get("person"):
                    target_norm_person = _norm_stable_part(removed["person"])

            if found is not None:
                found_scope, found_bucket, found_item = found
                target_scope = found_scope
                target_fps.add(home_vetting.item_fingerprint(found_scope, found_bucket, found_item))
                cfp = _canonical_dismiss_fingerprint(found_scope, found_item)
                if cfp:
                    target_cfps.add(cfp)
                target_skeys.update(_extract_source_keys(found_item))
                target_norm_title = _norm_stable_part(found_item.get("summary") or found_item.get("title") or "") or target_norm_title
                target_norm_person = _norm_stable_part(found_item.get("person") or "") or target_norm_person

            for key in list(items.keys()):
                meta = items.get(key)
                if not isinstance(meta, dict):
                    continue
                meta_scope = str(meta.get("scope") or "").strip().lower()
                scope_ok = not target_scope or not meta_scope or meta_scope == target_scope
                match = False
                if target_fps and str(meta.get("fingerprint") or "") in target_fps:
                    match = True
                elif scope_ok and target_cfps and str(meta.get("canonicalFingerprint") or "") in target_cfps:
                    match = True
                elif scope_ok and target_skeys:
                    meta_skeys = {
                        str(sk).strip().lower()
                        for sk in (meta.get("sourceKeys") or [])
                        if isinstance(sk, str) and sk.strip()
                    }
                    if meta_skeys & target_skeys:
                        match = True
                elif scope_ok and target_norm_title and len(target_norm_title) >= 8:
                    meta_title = _norm_stable_part(meta.get("title") or "")
                    meta_person = _norm_stable_part(meta.get("person") or "")
                    if meta_title == target_norm_title and (not target_norm_person or meta_person == target_norm_person):
                        match = True
                if match:
                    popped = items.pop(key, None)
                    if isinstance(popped, dict) and popped.get("reminderCompleted") and key not in reopen_ids:
                        reopen_ids.append(key)
                    changed = True

            return changed

        try:
            revision, items, cleared_legs = await asyncio.to_thread(
                _mutate_dismissed_sync, self.dismissed_path, _apply_remove
            )
        except DismissedStoreError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        reminder_reopened = False
        for rid in reopen_ids:
            if rid.startswith(("due:", "rem:")):
                async with self._reminder_lock(rid):
                    _, current_items, _ = await self._load_dismissed_state()
                    if rid not in current_items:
                        if await uncomplete_apple_reminder(rid):
                            reminder_reopened = True

        stale = self._is_stale(self._cached, now_dt)
        refreshing = self._is_refreshing()
        snapshot = self._cached or _empty_snapshot(now_dt, stale=True, refreshing=refreshing)
        resp = self._project_response(
            snapshot,
            scope,
            stale=stale,
            refreshing=refreshing,
            revision=revision,
            dismissed_items=items,
            cleared_legs=cleared_legs,
        )
        if reopen_ids:
            resp["reminderReopened"] = reminder_reopened
        return resp

    async def set_cleared_leg(
        self,
        leg_id: str,
        *,
        cleared: bool,
        event_date: str | None = None,
        source_key: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        """Persist or clear travel-leg completion state WITHOUT filtering the leg from the itinerary."""
        now_dt = _local_now()
        await self._load_cached_from_disk()
        found = _find_item_in_snapshot(self._cached, leg_id)
        effective_event_date = str(event_date or "").strip()[:10]
        effective_skey = str(source_key or "").strip().lower()
        if found is not None:
            _, _, found_item = found
            if not effective_skey and isinstance(found_item.get("sourceKey"), str):
                effective_skey = found_item["sourceKey"].strip().lower()
            if not effective_event_date and isinstance(found_item.get("ts"), (int, float)) and found_item["ts"] > 0:
                try:
                    effective_event_date = dt.datetime.fromtimestamp(float(found_item["ts"]), tz=now_dt.tzinfo).date().isoformat()
                except (OSError, OverflowError, ValueError):
                    pass

        def _apply_leg(_items: dict[str, dict[str, Any]], legs: dict[str, dict[str, Any]]) -> bool:
            if cleared:
                entry: dict[str, Any] = {
                    "clearedAt": now_dt.isoformat(timespec="seconds"),
                    "clearedAtEpoch": round(now_dt.timestamp(), 3),
                }
                if effective_event_date:
                    entry["eventDate"] = effective_event_date
                if effective_skey:
                    entry["sourceKey"] = effective_skey
                legs[leg_id] = entry
                return True
            removed = legs.pop(leg_id, None) is not None
            if effective_skey:
                target_cal_prefix = _cal_uuid_prefix(effective_skey)
                for key in list(legs.keys()):
                    meta = legs.get(key)
                    if not isinstance(meta, dict):
                        continue
                    meta_sk = str(meta.get("sourceKey") or "").strip().lower()
                    if meta_sk == effective_skey or (
                        target_cal_prefix and _cal_uuid_prefix(meta_sk) == target_cal_prefix
                    ):
                        legs.pop(key, None)
                        removed = True
            return removed

        try:
            revision, items, cleared_legs = await asyncio.to_thread(
                _mutate_dismissed_sync, self.dismissed_path, _apply_leg
            )
        except DismissedStoreError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        stale = self._is_stale(self._cached, now_dt)
        refreshing = self._is_refreshing()
        snapshot = self._cached or _empty_snapshot(now_dt, stale=True, refreshing=refreshing)
        return self._project_response(
            snapshot,
            scope,
            stale=stale,
            refreshing=refreshing,
            revision=revision,
            dismissed_items=items,
            cleared_legs=cleared_legs,
        )


def _validate_scope(scope: str | None) -> str | None:
    if scope is None or scope == "":
        return None
    normalized = scope.strip().lower()
    if normalized not in VALID_SCOPES:
        raise HTTPException(status_code=400, detail="scope must be 'work' or 'personal'")
    return normalized


def _validate_dismiss_id(raw: Any) -> str:
    if not isinstance(raw, str):
        raise HTTPException(status_code=400, detail="id must be a non-empty string")
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > 300:
        raise HTTPException(status_code=400, detail="id must be a non-empty string")
    return cleaned


async def _parse_json_body(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="invalid JSON body") from exc
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=400, detail="JSON body must be an object")
    return parsed


store = HomeSnapshotStore()


def attach(
    auth_dependency,
    *,
    list_sessions_fn: Callable[[], Awaitable[dict[str, Any]]] | None = None,
    followup_queue: Any = None,
) -> APIRouter:
    """Register /api/home-snapshot endpoints with the same Auth dependency as /api/*."""
    store._list_sessions_fn = list_sessions_fn
    store._followup_queue = followup_queue
    router = APIRouter()

    @router.get("/api/home-snapshot", dependencies=[Depends(auth_dependency)])
    async def api_home_snapshot(response: Response, scope: str | None = Query(default=None)):
        response.headers["Cache-Control"] = "private, no-store"
        normalized = _validate_scope(scope)
        return await store.get(normalized)

    refill_tasks: set[asyncio.Task] = set()

    async def run_refill(scope, now, path):
        try:
            await home_proactive.refill_inspiration(scope, now, path)
        except Exception as exc:
            log.warning("Home inspiration refill failed (%s)", type(exc).__name__)

    @router.post("/api/home-snapshot/inspiration/advance", dependencies=[Depends(auth_dependency)])
    async def api_advance_inspiration(request: Request, response: Response, scope: str = Query(...)):
        response.headers["Cache-Control"] = "private, no-store"
        normalized = _validate_scope(scope)
        body = await _parse_json_body(request)
        limits = {"id": 64, "title": 90}
        if not normalized or not body or any(
            key not in limits or not isinstance(value, str) or not value.strip() or len(value) > limits[key]
            for key, value in body.items()
        ):
            raise HTTPException(status_code=400, detail="A scope and valid card id or title are required")
        now = _local_now()
        path = config.HOME_PROACTIVE_FILE.expanduser()
        result = await asyncio.to_thread(home_proactive.advance_inspiration, normalized, now_dt=now,
                                         output=path, card_id=body.get("id"), title=body.get("title"))
        snapshot = await store.get(normalized)
        if result["remaining"] == 0:
            try:
                if await asyncio.to_thread(home_proactive.reserve_refill, normalized, now, path):
                    task = asyncio.create_task(run_refill(normalized, now, path))
                    refill_tasks.add(task)
                    task.add_done_callback(refill_tasks.discard)
            except OSError as exc:
                log.warning("Home inspiration refill reservation failed (%s)", type(exc).__name__)
        return snapshot

    @router.post("/api/home-snapshot/inspiration/used", dependencies=[Depends(auth_dependency)])
    async def api_used_inspirations(request: Request, response: Response, scope: str = Query(...)):
        response.headers["Cache-Control"] = "private, no-store"
        normalized = _validate_scope(scope)
        titles = (await _parse_json_body(request)).get("titles")
        if not normalized or not isinstance(titles, list) or not 0 < len(titles) <= home_proactive.USED_LIMIT \
                or not all(isinstance(title, str) for title in titles):
            raise HTTPException(status_code=400, detail="A scope and a list of card titles are required")
        return {"usedInspirations": await asyncio.to_thread(
            home_proactive.merge_used, normalized, titles, output=config.HOME_PROACTIVE_FILE)}

    @router.post("/api/home-snapshot/refresh", dependencies=[Depends(auth_dependency)])
    async def api_home_snapshot_refresh(response: Response, scope: str | None = Query(default=None)):
        response.headers["Cache-Control"] = "private, no-store"
        normalized = _validate_scope(scope)
        return await store.refresh(normalized)

    @router.post("/api/home-snapshot/dismiss", dependencies=[Depends(auth_dependency)])
    async def api_home_snapshot_dismiss(request: Request, response: Response, scope: str | None = Query(default=None)):
        response.headers["Cache-Control"] = "private, no-store"
        normalized = _validate_scope(scope)
        body = await _parse_json_body(request)
        item_id = _validate_dismiss_id(body.get("id"))
        raw_fp = body.get("fingerprint")
        raw_title = body.get("title")
        raw_sid = body.get("sessionId")
        raw_skey = body.get("sourceKey")
        raw_bucket = body.get("bucket")
        raw_ts = body.get("ts")
        fingerprint = raw_fp.strip()[:64] if isinstance(raw_fp, str) and raw_fp.strip() else None
        title = raw_title.strip()[:240] if isinstance(raw_title, str) and raw_title.strip() else None
        session_id = raw_sid.strip()[:120] if isinstance(raw_sid, str) and raw_sid.strip() else None
        source_key = raw_skey.strip()[:240] if isinstance(raw_skey, str) and raw_skey.strip() else None
        bucket = raw_bucket.strip()[:40] if isinstance(raw_bucket, str) and raw_bucket.strip() else None
        ts = float(raw_ts) if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool) and raw_ts > 0 else None
        return await store.dismiss(
            item_id,
            scope=normalized,
            fingerprint=fingerprint,
            title=title,
            session_id=session_id,
            source_key=source_key,
            bucket=bucket,
            ts=ts,
        )

    @router.delete("/api/home-snapshot/dismiss", dependencies=[Depends(auth_dependency)])
    async def api_home_snapshot_undismiss(
        request: Request,
        response: Response,
        scope: str | None = Query(default=None),
        id: str | None = Query(default=None),
        all: bool = Query(default=False),
    ):
        response.headers["Cache-Control"] = "private, no-store"
        normalized = _validate_scope(scope)
        body = await _parse_json_body(request)
        clear_all = bool(body.get("all")) or all
        if clear_all:
            return await store.undismiss(clear_all=True, scope=normalized)
        item_id = _validate_dismiss_id(body.get("id") if "id" in body else id)
        return await store.undismiss(item_id, scope=normalized)

    @router.post("/api/home-snapshot/travel-leg", dependencies=[Depends(auth_dependency)])
    async def api_home_snapshot_clear_leg(request: Request, response: Response, scope: str | None = Query(default=None)):
        response.headers["Cache-Control"] = "private, no-store"
        normalized = _validate_scope(scope)
        body = await _parse_json_body(request)
        leg_id = _validate_dismiss_id(body.get("id"))
        raw_ev_date = body.get("eventDate")
        raw_skey = body.get("sourceKey")
        event_date = raw_ev_date.strip()[:10] if isinstance(raw_ev_date, str) and raw_ev_date.strip() else None
        source_key = raw_skey.strip()[:240] if isinstance(raw_skey, str) and raw_skey.strip() else None
        return await store.set_cleared_leg(
            leg_id,
            cleared=True,
            event_date=event_date,
            source_key=source_key,
            scope=normalized,
        )

    @router.delete("/api/home-snapshot/travel-leg", dependencies=[Depends(auth_dependency)])
    async def api_home_snapshot_unclear_leg(
        request: Request,
        response: Response,
        scope: str | None = Query(default=None),
        id: str | None = Query(default=None),
    ):
        response.headers["Cache-Control"] = "private, no-store"
        normalized = _validate_scope(scope)
        body = await _parse_json_body(request)
        leg_id = _validate_dismiss_id(body.get("id") if "id" in body else id)
        raw_skey = body.get("sourceKey")
        source_key = raw_skey.strip()[:240] if isinstance(raw_skey, str) and raw_skey.strip() else None
        return await store.set_cleared_leg(
            leg_id,
            cleared=False,
            source_key=source_key,
            scope=normalized,
        )

    return router


async def collect_and_save(output_path: Path | None = None) -> dict[str, Any]:
    """Standalone zero-token collection entry point (used by scripts/collect_home_snapshot.py)."""
    snapshot = await collect_snapshot()
    try:
        await asyncio.to_thread(_migrate_legacy_dismissed_sync, snapshot, config.HOME_DISMISSED_FILE)
    except OSError:
        log.warning("legacy dismissed migration skipped in standalone collect path=%s", config.HOME_DISMISSED_FILE)
    clean_snapshot = _strip_snapshot_internal_fields(snapshot)
    target = output_path or config.HOME_SNAPSHOT_FILE
    _, _, winning = await asyncio.to_thread(_write_snapshot_if_newer_sync, target, clean_snapshot)
    return winning
