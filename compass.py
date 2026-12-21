"""Personal home card: tonight's one move and the week in plain words (zero tokens, deterministic).

Builds ``personal.compass`` for ``GET /api/home-snapshot`` from three local inputs:

* The plan: goals, trial dates, known trips and the names used in the copy. It lives in the
  private profile (``user_profile``, section ``compass``; family names from ``family``), never in
  the repository. No ``compass`` section means no card.
* The evening check-in journal (``config.COMPASS_JOURNAL_FILE``), read here, written only by journal_write.py. Only
  explicit ``key: value`` lines count. Unreported days stay unknown, never zero.
* The already collected Personal rail (today's items, the active project) for the
  mode (ordinary, busy, or a trip mode from the plan) and the day's one move.

The card shows a title, one sentence, up to three short lines and one sentence
about the week. To-dos stay in Reminders and the Today rail. No model calls, no
streaks, no catch-up debt. Calendar blocks never count as practice, and nothing
here guesses hours, sleep or how the family feels. Journal format:
docs/ordinary-tuesday-compass.md.
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import re
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import user_profile

log = logging.getLogger("aside-relay.compass")

# ---------------------------------------------------------------------------
# The plan: built-in shape and neutral defaults, personal values from the profile
# ---------------------------------------------------------------------------
_DEFAULT_GOALS: dict[str, dict[str, Any]] = {
    "german": {"label": "German", "sessions": 5, "minutes": 45},
    "parents": {"label": "Time with your parents", "perWeek": 1},
    "child": {"label": "Time {child} chose", "perWeek": 1},
    "partner": {"label": "{partner}, just for fun", "perWeek": 1},
    "gym": {"label": "Gym and running", "min": 4, "max": 5, "detail": "push, pull, legs"},
    "projects": {"label": "Active personal projects", "max": 1},
    "afterAgent": {"label": "New task right after an agent finished"},
    "free20": {"label": "First 20 minutes free", "minutes": 20},
    "phoneAway": {"label": "Phone and laptop away"},
}
_DEFAULT_PLAN: dict[str, Any] = {
    "name": "Compass",
    "trialStart": None,
    "trialEnd": None,
    "reviewOn": None,
    # The one project to stay with, and the side projects that wait while away (copy only).
    "keepProject": "",
    "sideProjects": "",
    "ordinaryKeys": ("german", "child", "partner", "gym", "projects", "afterAgent", "free20"),
    # Away weeks only look at people.
    "awayKeys": ("parents", "child", "partner", "phoneAway"),
    # Known trips. Also the fallback when the feed no longer shows the trip.
    # prepFrom: first evening the card switches to the trip (default: the evening before).
    # workAway: Work Home shows only the away screen from start to end (work_away.py).
    "away": (),
    # A weekly once goal turns "doing less" after this many reported evenings without it.
    "weeklyLessAfterDays": 3,
    # Busy day: this many timed items on today's rail.
    "busyTimedItems": 3,
    # The user's day: home time zone, and the hour before which a late check-in still counts as the day before.
    "homeTz": "UTC",
    "dayStartsAtHour": 4,
}
_PLAN_DATES = ("chosenOn", "trialStart", "trialEnd", "reviewOn")
_TRIP_DATES = ("prepFrom", "start", "end")


def _as_date(value: Any) -> dt.date | None:
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def child_name() -> str:
    return user_profile.text("family", "child", default="your child")


def partner_name() -> str:
    return user_profile.text("family", "partner", default="your partner")


def load_plan(raw: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The plan from the profile's ``compass`` section (dates as ISO strings), or None without one."""
    raw = user_profile.get("compass") if raw is None else raw
    if not isinstance(raw, dict) or not raw:
        return None
    plan: dict[str, Any] = {**_DEFAULT_PLAN, **{k: v for k, v in raw.items() if not k.startswith("_")}}
    for key in _PLAN_DATES:
        plan[key] = _as_date(plan.get(key))
    names = {"child": child_name(), "partner": partner_name()}
    goals: dict[str, dict[str, Any]] = {}
    custom = raw.get("goals") if isinstance(raw.get("goals"), dict) else {}
    for key, base in _DEFAULT_GOALS.items():
        goal = {**base, **(custom.get(key) or {})}
        goal["label"] = str(goal.get("label") or key).format(**names)
        if "startOn" in goal:
            goal["startOn"] = _as_date(goal["startOn"])
        goals[key] = goal
    plan["goals"] = goals
    plan["ordinaryKeys"] = tuple(k for k in plan["ordinaryKeys"] if k in goals)
    plan["awayKeys"] = tuple(k for k in plan["awayKeys"] if k in goals)
    trips = []
    for trip in plan.get("away") or ():
        if not isinstance(trip, dict):
            continue
        trip = dict(trip)
        for key in _TRIP_DATES:
            trip[key] = _as_date(trip.get(key))
        if trip["start"] and trip["end"]:
            trips.append(trip)
    plan["away"] = tuple(trips)
    return plan


# None when the profile has no compass section: the card stays hidden and work-away stays off.
PROFILE_PLAN: dict[str, Any] | None = load_plan()
PLAN: dict[str, Any] = PROFILE_PLAN or load_plan({"name": _DEFAULT_PLAN["name"]}) or {}

JOURNAL_ENV = "ASIDE_RELAY_COMPASS_JOURNAL_FILE"
JOURNAL_DEFAULT = "~/.aside-relay/compass-journal.md"


def journal_file() -> Path:
    """The check-in journal path (same rule as config.COMPASS_JOURNAL_FILE, without loading config)."""
    configured = os.environ.get(JOURNAL_ENV) or user_profile.text("compass", "journalFile") or JOURNAL_DEFAULT
    return Path(configured).expanduser()


def local_zone(now_dt: dt.datetime, plan: dict[str, Any] | None = None) -> ZoneInfo:
    """Where the user is: a known trip's time zone while the home date is inside that trip, else home."""
    plan = plan or PLAN
    home = ZoneInfo(str(plan.get("homeTz") or "UTC"))
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=home)
    home_day = (now_dt.astimezone(home) - dt.timedelta(hours=int(plan.get("dayStartsAtHour", 4)))).date()
    for trip in plan.get("away") or ():
        if trip.get("tz") and trip["start"] <= home_day <= trip["end"]:
            return ZoneInfo(str(trip["tz"]))
    return home


def local_day(now_dt: dt.datetime, plan: dict[str, Any] | None = None) -> dt.date:
    """The user's day for the card and the check-in: local where they are, and before 04:00 is still yesterday."""
    plan = plan or PLAN
    zone = local_zone(now_dt, plan)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=ZoneInfo(str(plan.get("homeTz") or "UTC")))
    return (now_dt.astimezone(zone) - dt.timedelta(hours=int(plan.get("dayStartsAtHour", 4)))).date()

CHECKIN_PROMPT = (
    "Who got my attention today? What pulled me away? What can I leave unfinished tomorrow?"
)
CHECKIN_PROMPT_AWAY = (
    "Who did I spend time with today? What pulled me away? What can wait until I'm back?"
)
# Aside skill that saves the answers to the journal (journal_write.py); the relay adds it as a chip.
CHECKIN_SKILL = "evening-checkin"
MODE_LABELS = {"ordinary": "Ordinary week", "busy": "Busy day", "travel": "Travel"}
STATE_LABELS = {"over": "Overdoing", "less": "Doing less", "ok": "On track", "unknown": "Unknown"}
_STATE_ORDER = {"over": 0, "less": 1, "ok": 2, "unknown": 3}

# ---------------------------------------------------------------------------
# Journal parsing
# ---------------------------------------------------------------------------
_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}
_WEEKDAY_PREFIX_RE = re.compile(
    r"^(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)[a-z]*\.?,?\s+", re.IGNORECASE
)
_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})\b")
_DMY_RE = re.compile(r"^(\d{1,2})\.?\s+([A-Za-z]{3,9})\.?(?:\s+(\d{4}))?\b")
_MDY_RE = re.compile(r"^([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\b")
_WEEK_HEADING_RE = re.compile(r"^#{1,6}\s*week\b", re.IGNORECASE)
_FIELD_SPLIT_RE = re.compile(r"\s*(?:;|\s·\s|\s\|\s)\s*")
_FIELD_RE = re.compile(r"^\s*(?:[-*+]\s+)?(?:\[[ xX]\]\s+)?\**([A-Za-z][A-Za-z0-9 /&'-]{0,30}?)\**\s*:\s*(.*)$")

_CHILD, _PARTNER = child_name().lower(), partner_name().lower()
_KEY_ALIASES: dict[str, tuple[str, ...]] = {
    "german": ("german", "deutsch", "b1", "german b1"),
    "parents": (
        "parents", "mum and dad", "mom and dad", "my parents", "family visit",
        *(a.lower() for a in user_profile.strings("compass", "parentAliases")),
    ),
    "child": ("child", _CHILD, f"time {_CHILD} chose", f"{_CHILD} time"),
    "partner": ("partner", _PARTNER, f"{_PARTNER} time", f"{_PARTNER} just for fun"),
    "gym": ("gym", "run", "running", "gym and running", "workout", "training", "exercise", "sport"),
    "projects": ("projects", "project", "coding", "repos"),
    "afterAgent": (
        "after agent", "after an agent", "agent finished", "after agent finished",
        "new task", "new task after agent", "agent",
    ),
    "free20": ("free 20", "free20", "first 20", "first 20 min", "first 20 minutes", "laptop closed"),
    "phoneAway": (
        "phone", "phone away", "phone and laptop", "phone and laptop away", "laptop away",
        "screens", "screens away", "no phone",
    ),
    # Free text kept for the user; not counted anywhere.
    "pulledAway": ("pulled away", "pulled me away", "what pulled me away"),
    "canWait": ("can wait", "what can wait", "waits"),
}
_TEXT_KEYS = frozenset({"pulledAway", "canWait"})
_ALIAS_TO_KEY = {alias: key for key, aliases in _KEY_ALIASES.items() for alias in aliases}

_UNKNOWN_VALUE_RE = re.compile(r"^(?:\?+|(?:unknown|n/?a|not sure|dunno)\b)", re.IGNORECASE)
_NEGATIVE_VALUE_RE = re.compile(
    r"^(?:(?:no|none|nope|nothing|not|never|skipped|skip|missed|zero|didn'?t|did not)\b|0(?![\d.:])|-+$|x$)",
    re.IGNORECASE,
)
_STARTED_RE = re.compile(r"^(?:yes|y|started|start|new|began|opened|jumped|did|again)\b", re.IGNORECASE)
_WAITED_RE = re.compile(
    r"^(?:no|n|waited|wait|left|parked|closed|stopped|didn'?t|did not|nothing|none)\b", re.IGNORECASE
)
_DURATION_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(h|hr|hrs|hour|hours|m|min|mins|minute|minutes)\b", re.IGNORECASE
)
_BARE_NUMBER_RE = re.compile(r"^(\d+(?:[.,]\d+)?)\s*$")
_PROJECT_SPLIT_RE = re.compile(r"\s*(?:,|\+|/|&|\band\b)\s*", re.IGNORECASE)


def _resolve_month(token: str) -> int | None:
    return _MONTHS.get(token.strip(".").lower()[:4]) or _MONTHS.get(token.strip(".").lower()[:3])


def _date_from_text(text: str, default_year: int) -> tuple[dt.date, str] | None:
    """Parse a leading date ("2026-12-15", "Tue 15 Dec", "Dec 15, 2026"). Returns (date, rest)."""
    body = _WEEKDAY_PREFIX_RE.sub("", text.strip(), count=1)
    try:
        m = _ISO_DATE_RE.match(body)
        if m:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))), body[m.end():]
        m = _DMY_RE.match(body)
        if m and _resolve_month(m.group(2)):
            year = int(m.group(3)) if m.group(3) else default_year
            return dt.date(year, _resolve_month(m.group(2)) or 1, int(m.group(1))), body[m.end():]
        m = _MDY_RE.match(body)
        if m and _resolve_month(m.group(1)):
            year = int(m.group(3)) if m.group(3) else default_year
            return dt.date(year, _resolve_month(m.group(1)) or 1, int(m.group(2))), body[m.end():]
    except ValueError:
        return None
    return None


def _day_heading(line: str, default_year: int) -> tuple[dt.date, str] | None:
    """A day starts at a heading/bold/bullet line whose text begins with a date."""
    stripped = line.strip()
    if not stripped or _WEEK_HEADING_RE.match(stripped):
        return None
    is_heading = stripped.startswith("#")
    body = stripped.lstrip("#").strip()
    body = re.sub(r"^[-*+]\s+", "", body)
    body = body.strip("*_ ").strip()
    parsed = _date_from_text(body, default_year)
    if not parsed:
        return None
    day, rest = parsed
    rest = rest.strip().strip("*_").strip()
    # Accept "date", "date (Tue)", "date: inline fields", "date - inline fields".
    rest = re.sub(r"^\([^)]*\)", "", rest).strip()
    if rest and not is_heading and not re.match(r"^[:\u2013\u2014-]", rest):
        return None
    rest = re.sub(r"^[:\u2013\u2014-]\s*", "", rest)
    return day, rest


def _canonical_key(raw: str) -> str | None:
    norm = re.sub(r"\s+", " ", raw.replace("-", " ").strip().lower())
    return _ALIAS_TO_KEY.get(norm)


def _minutes(value: str) -> float | None:
    m = _DURATION_RE.search(value)
    if m:
        amount = float(m.group(1).replace(",", "."))
        return amount * 60 if m.group(2).lower().startswith("h") else amount
    bare = _BARE_NUMBER_RE.match(value)
    return float(bare.group(1).replace(",", ".")) if bare else None


def parse_journal(text: str | None, *, default_year: int) -> dict[dt.date, dict[str, Any]]:
    """Parse journal text into {date: {key: parsed value}}; days without a valid field stay reported."""
    days: dict[dt.date, dict[str, Any]] = {}
    if not text:
        return days
    current: dt.date | None = None
    year = default_year
    for raw_line in text.splitlines():
        week = re.match(r"^\s*#+\s*week of\s+(\d{4})-\d{2}-\d{2}", raw_line, re.IGNORECASE)
        if week:
            year = int(week.group(1))
            current = None
            continue
        heading = _day_heading(raw_line, year)
        if heading:
            current, rest = heading
            days.setdefault(current, {})
            if rest:
                _parse_fields(rest, days[current])
            continue
        if raw_line.lstrip().startswith("#"):
            current = None
            continue
        if current is not None:
            _parse_fields(raw_line, days[current])
    return days


def _parse_fields(line: str, sink: dict[str, Any]) -> None:
    for chunk in _FIELD_SPLIT_RE.split(line.strip()):
        m = _FIELD_RE.match(chunk)
        if not m:
            continue
        key = _canonical_key(m.group(1))
        value = m.group(2).strip().strip("*_").strip()
        if not key or not value or _UNKNOWN_VALUE_RE.match(value):
            continue
        parsed = _parse_value(key, value)
        if parsed is not None:
            sink[key] = parsed


def _parse_value(key: str, value: str) -> dict[str, Any] | None:
    if key in _TEXT_KEYS:
        return {"text": value}
    negative = bool(_NEGATIVE_VALUE_RE.match(value))
    if key == "german":
        if negative:
            return {"done": False, "minutes": 0.0}
        return {"done": True, "minutes": _minutes(value)}
    if key == "projects":
        if negative:
            return {"names": []}
        names: list[str] = []
        for part in _PROJECT_SPLIT_RE.split(re.sub(r"\([^)]*\)", "", value)):
            name = part.strip(" .")
            if name and name.lower() not in {n.lower() for n in names}:
                names.append(name)
        return {"names": names}
    if key == "afterAgent":
        low = value.lower()
        if _WAITED_RE.match(value) or re.search(r"\b(wait|waited|left it|parked|tomorrow)\b", low):
            return {"started": False}
        if _STARTED_RE.match(value) or re.search(r"\bstart(ed)?\b", low):
            return {"started": True}
        return None
    return {"done": not negative}


# ---------------------------------------------------------------------------
# Rail helpers (today's items from the already collected Personal scope)
# ---------------------------------------------------------------------------
_HHMM_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
_SHUTDOWN_RE = re.compile(r"\bshut\s*-?\s*down\b", re.IGNORECASE)
_TRIP_TITLE_RE = re.compile(r"\b(trip|travel|holiday|vacation)\b", re.IGNORECASE)


def _item_time(item: dict[str, Any]) -> str | None:
    if item.get("allDay"):
        return None
    for field in ("displayMeta", "age", "timeline"):
        raw = str(item.get(field) or "")
        if raw.lower().startswith(("tomorrow", "mon ", "tue ", "wed ", "thu ", "fri ", "sat ", "sun ")):
            return None
        m = _HHMM_RE.search(raw)
        if m:
            return f"{int(m.group(1)):02d}:{m.group(2)}"
    return None


def _item_title(item: dict[str, Any]) -> str:
    title = str(item.get("displayTitle") or item.get("title") or "").strip()
    return re.sub(r"\s*[\u2013\u2014]\s*", ", ", title)


def _today_rail(personal: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for bucket in ("overdue", "needsMe"):
        for item in personal.get(bucket) or []:
            if isinstance(item, dict) and str(item.get("kind") or "") not in ("decision",):
                rows.append(item)
    return rows


def _iso_date(raw: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(raw)[:10]) if raw else None
    except ValueError:
        return None


def _travel_window(personal: dict[str, Any], today: dt.date, plan: dict[str, Any]) -> dict[str, Any] | None:
    """Trip window from the feed's active project, else from the plan's known trips.

    A feed trip with the same label as a plan trip keeps the plan's extras (mode, home, place, prepFrom).
    """
    known = {str(t.get("label", "")).lower(): t for t in plan.get("away") or ()}
    windows: list[dict[str, Any]] = []
    project = personal.get("activeProject")
    if isinstance(project, dict) and _TRIP_TITLE_RE.search(str(project.get("title") or "")):
        start, end = _iso_date(project.get("startDate")), _iso_date(project.get("endDate"))
        if start and end and start <= end:
            label = str(project.get("title"))
            extras = {k: v for k, v in known.get(label.lower(), {}).items() if k not in ("start", "end", "label")}
            windows.append({**extras, "label": label, "start": start, "end": end, "source": "feed"})
    for trip in plan.get("away") or ():
        windows.append({**trip, "source": "plan"})
    for window in windows:
        # Default: the evening before departure already belongs to the trip (shutdown, bags).
        prep = window.get("prepFrom") or window["start"] - dt.timedelta(days=1)
        if min(prep, window["start"]) <= today <= window["end"]:
            return window
    return None


def _short_day(day: dt.date) -> str:
    return f"{day.day} {day.strftime('%b')}"


# ---------------------------------------------------------------------------
# Balance
# ---------------------------------------------------------------------------
def _week_entries(days: dict[dt.date, dict[str, Any]], monday: dt.date, today: dt.date) -> dict[dt.date, dict[str, Any]]:
    return {d: fields for d, fields in sorted(days.items()) if monday <= d <= today}


def _bar(fill: float, mark: float) -> dict[str, float]:
    return {"fill": round(max(0.0, min(1.0, fill)), 3), "mark": round(max(0.0, min(1.0, mark)), 3)}


def _balance_item(
    key: str,
    entries: dict[dt.date, dict[str, Any]],
    *,
    mode: str,
    plan: dict[str, Any],
) -> dict[str, Any]:
    goal = plan["goals"][key]
    dates = [d for d, fields in entries.items() if key in fields]
    values = [entries[d][key] for d in dates]
    rd = len(dates)
    travel = mode not in ("ordinary", "busy")
    item: dict[str, Any] = {
        "key": key,
        "label": goal["label"],
        "value": None,
        "target": None,
        "unit": "",
        "state": "unknown",
        "stateLabel": STATE_LABELS["unknown"],
        "note": "not reported",
        "evidence": ",".join(f"journal:{d.isoformat()}" for d in dates[-3:]) if dates else "",
        "reportedDays": rd,
    }

    def finish(state: str, note: str, *, value: Any, target: Any, unit: str, bar: dict[str, float] | None = None,
               label: str | None = None) -> dict[str, Any]:
        item.update({
            "value": value,
            "target": None if travel else target,
            "unit": unit,
            "state": state,
            "stateLabel": label or STATE_LABELS[state],
            "note": note,
        })
        if bar and not travel:
            item["bar"] = bar
        return item

    if key == "german":
        sessions = sum(1 for v in values if v.get("done"))
        known = [float(v["minutes"]) for v in values if v.get("minutes") is not None]
        minutes = int(round(sum(known)))
        target_sessions = int(goal["sessions"])
        target_minutes = target_sessions * int(goal["minutes"])
        if rd == 0:
            item.update({"unit": "min", "target": None if travel else target_minutes})
            return item
        if travel:
            note = f"{minutes} min reported, relaxed, no catch-up" if minutes else (
                f"{sessions} session{'s' if sessions != 1 else ''}, relaxed, no catch-up")
            return finish("ok", note, value=minutes, target=None, unit="min")
        expected = target_sessions * rd / 7
        state = "less" if sessions < expected - 0.5 else "ok"
        note = f"{sessions} of {target_sessions} sessions"
        if known:
            note += f" · {minutes} of {target_minutes} min"
        result = finish(state, note, value=minutes, target=target_minutes, unit="min",
                        bar=_bar(sessions / target_sessions, expected / target_sessions))
        result["sessions"] = sessions
        return result

    if key in ("child", "partner", "parents"):
        count = sum(1 for v in values if v.get("done"))
        per_week = int(goal["perWeek"])
        if rd == 0:
            item.update({"unit": "times", "target": None if travel else per_week})
            return item
        if count >= per_week:
            when = ", ".join(d.strftime("%a") for d, v in zip(dates, values) if v.get("done"))
            return finish("ok", f"{count} this week · {when}", value=count, target=per_week, unit="times",
                          label="Done")
        state = "less" if rd >= int(plan["weeklyLessAfterDays"]) else "ok"
        return finish(state, f"0 this week · goal: {per_week}", value=0, target=per_week, unit="times")

    if key == "gym":
        count = sum(1 for v in values if v.get("done"))
        lo, hi = int(goal["min"]), int(goal["max"])
        if rd == 0:
            item.update({"unit": "days", "target": None if travel else lo})
            return item
        if travel:
            return finish("ok", f"{count} day{'s' if count != 1 else ''} · no target while away",
                          value=count, target=None, unit="days")
        expected = lo * rd / 7
        state = "over" if count > hi else ("less" if count < expected - 0.5 else "ok")
        note = f"{count} day{'s' if count != 1 else ''} · goal: {lo} to {hi} ({goal['detail']})"
        return finish(state, note, value=count, target=lo, unit="days", bar=_bar(count / hi, lo / hi))

    if key == "projects":
        names: list[str] = []
        for v in values:
            for name in v.get("names") or []:
                if name.lower() not in {n.lower() for n in names}:
                    names.append(name)
        limit = int(goal["max"])
        if rd == 0:
            item.update({"unit": "projects", "target": None if travel else limit})
            return item
        n = len(names)
        state = "over" if n > limit else "ok"
        listed = ", ".join(names) if names else "none"
        note = f"{n} open: {listed} · goal: {limit}" if n != 1 else f"{listed} only · goal: {limit}"
        result = finish(state, note, value=n, target=limit, unit="projects",
                        bar=_bar(1.0 if n else 0.0, limit / max(n, limit)))
        result["names"] = names
        return result

    if key == "afterAgent":
        started = sum(1 for v in values if v.get("started"))
        if rd == 0:
            item.update({"unit": "evenings", "target": None if travel else 0})
            return item
        state = "over" if started * 2 > rd else "ok"
        note = f"{started} of {rd} evening{'s' if rd != 1 else ''} · goal: leave it till tomorrow"
        return finish(state, note, value=started, target=0, unit="evenings")

    if key in ("free20", "phoneAway"):
        kept = sum(1 for v in values if v.get("done"))
        if rd == 0:
            item.update({"unit": "evenings", "target": None if travel else rd})
            return item
        state = "less" if kept * 2 < rd else "ok"
        goal = "phone and laptop away" if key == "phoneAway" else "after the laptop closes"
        note = f"{kept} of {rd} evening{'s' if rd != 1 else ''} · goal: {goal}"
        return finish(state, note, value=kept, target=rd, unit="evenings")

    return item


# ---------------------------------------------------------------------------
# Copy: one voice, a friend talking to the user. Each thing said once. No em dashes.
# Names, the project to stay with and the side projects come from the profile.
# ---------------------------------------------------------------------------
_C, _P = child_name(), partner_name()
_PRONOUN = user_profile.text("compass", "partnerPronoun", default="they")
_KEEP_PROJECT = str(PLAN.get("keepProject") or "").strip()
_SIDE_PROJECTS = str(PLAN.get("sideProjects") or "").strip() or "Side projects"
ORDINARY_MOVE = f"Close the laptop when work ends. The first 20 minutes are for {_P} and {_C}."
BUSY_MOVE = "A full day. Being there is enough tonight."
CHILD_LINE = f"If {_C} comes looking for you, turn around."
GERMAN_LINE = "A quiet 45 minutes? One timed B1 task before any coding."
VISIT_MOVE = "A day of visits. Being there is enough."
TRAVEL_DAY_MOVE = "A travel day. Getting there together is the whole plan."
AWAY_MOVES = (
    "Sit with your parents and let them tell the familiar story. You came for the person telling it.",
    f"Let {_C} pick what you do together today.",
    f"Do one thing with {_P} just because you both like it. A walk, tea, music after dinner.",
    "Keep the phone in the room for one meal.",
)
_FAMILY_EVENT_TERMS = user_profile.strings("compass", "familyEventTerms")
_FAMILY_EVENT_RE = re.compile(
    r"\b(wedding|christmas|xmas|church|mass|visit|visiting|birthday|engagement|baptism|reception|"
    r"funeral|feast|new year|relatives|cousin|uncle|aunt|grandparents?"
    + (f"|{user_profile.term_alternation(_FAMILY_EVENT_TERMS)}" if _FAMILY_EVENT_TERMS else "")
    + r")\b",
    re.IGNORECASE,
)
_NUMBER_WORDS = {1: "One", 2: "Two", 3: "Three", 4: "Four", 5: "Five", 6: "Six", 7: "Seven"}

_GAP_PRIORITY = (
    ("child", "less"), ("afterAgent", "over"), ("german", "less"), ("partner", "less"),
    ("projects", "over"), ("gym", "less"), ("free20", "less"), ("gym", "over"),
)

# Ordinary weeks at home: the biggest reported gap decides the move (presence first).
_MOVES = {
    ("child", "less"): f"Let {_C} pick something to do together tonight, even for 20 minutes.",
    ("afterAgent", "over"): "When the next agent finishes, close the laptop. The new idea can wait for tomorrow.",
    ("german", "less"): "Before any coding tonight, one timed B1 task. 45 minutes is enough.",
    ("partner", "less"): f"Ask {_P} what {_PRONOUN} would enjoy this week. A walk, a coffee, music after dinner.",
    ("projects", "over"): f"Stay with {_KEEP_PROJECT or 'one project'} tonight. The other ideas can wait.",
    ("gym", "less"): "Fit in a gym session or a run today.",
    ("free20", "less"): ORDINARY_MOVE,
    ("gym", "over"): "Give yourself a rest day from the gym.",
}


def _join(names: list[str]) -> str:
    if not names:
        return ""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _times(n: int) -> str:
    return {1: "once", 2: "twice"}.get(n, f"{n} times")


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _home_plan(
    mode: str, balance: list[dict[str, Any]], german_active: bool,
) -> tuple[dict[str, str], list[str]]:
    """Ordinary or busy day at home: the move and up to three open lines."""
    if mode == "busy":
        return {"text": BUSY_MOVE, "gap": ""}, [CHILD_LINE]
    by_key = {b["key"]: b for b in balance}
    gap = next(((k, st) for k, st in _GAP_PRIORITY if by_key.get(k, {}).get("state") == st), None)
    move = {"text": _MOVES[gap] if gap else ORDINARY_MOVE, "gap": f"{gap[0]}:{gap[1]}" if gap else ""}
    lines = [] if gap == ("child", "less") else [CHILD_LINE]
    if german_active and gap != ("german", "less"):
        lines.append(GERMAN_LINE)
    return move, lines[:3]


def _away_plan(
    rail: list[dict[str, Any]], window: dict[str, Any], today: dt.date,
) -> tuple[str, dict[str, str], list[str]]:
    """The trip, from the first prep evening to the last day away: title, move and open lines."""
    start, end = window["start"], window["end"]
    place, home = window.get("place"), window.get("home")
    if today < start - dt.timedelta(days=1):
        title = "Tonight"
        evenings = (start - today).days
        left = f"{_NUMBER_WORDS.get(evenings, str(evenings))} evenings left" + (f" in {home}" if home else " at home")
        text = f"{left}. Close the laptop when work ends and spend it with {_P} and {_C}."
    elif today < start:
        title = "Tonight"
        shutdown = next((r for r in rail if _SHUTDOWN_RE.search(_item_title(r))), None)
        at = _item_time(shutdown) if shutdown else None
        lead = f"After the {at} shutdown" if at else "After the last check"
        text = f"{lead} the laptop goes in the bag. The evening is for {_P} and {_C}."
    else:
        title = f"Today in {place}" if place else "Today"
        if today == start:
            text = TRAVEL_DAY_MOVE
        elif any(_FAMILY_EVENT_RE.search(f"{r.get('title') or ''} {r.get('displayTitle') or ''}") for r in rail):
            text = VISIT_MOVE
        else:
            # Same day, same sentence: rotate from the first full day away.
            text = AWAY_MOVES[((today - start).days - 1) % len(AWAY_MOVES)]
    lines = [
        f"If something at home breaks, fix it. Everything else waits until {_short_day(end + dt.timedelta(days=1))}.",
        f"{_SIDE_PROJECTS} wait until you're back. Nothing is broken.",
        "An empty hour is fine. Let it stay empty.",
    ]
    return title, {"text": text, "gap": ""}, lines


_OK_NAMES = {"german": "German", "child": _C, "partner": _P, "gym": "gym", "free20": "your free 20 minutes"}
_PEOPLE_NAMES = {"parents": "your parents", "child": _C, "partner": _P}


def _week_sentence(balance: list[dict[str, Any]], reported: int, away: bool) -> str:
    """The week in plain sentences: only what is off, then what is fine in one clause."""
    if reported == 0:
        return "You haven't told me about this week yet."
    by_key = {b["key"]: b for b in balance}

    def state(key: str) -> str:
        return str(by_key.get(key, {}).get("state") or "unknown")

    gaps: list[str] = []
    if away:
        if state("parents") == "less":
            gaps.append("No unhurried time with your parents yet.")
        if state("child") == "less":
            gaps.append(f"{_C} hasn't picked anything yet.")
        if state("partner") == "less":
            gaps.append(f"Nothing just for fun with {_P} yet.")
        if state("phoneAway") == "less":
            row = by_key["phoneAway"]
            out = int(row.get("reportedDays") or 0) - int(row.get("value") or 0)
            gaps.append(f"The phone stayed out on {out} of {row.get('reportedDays')} days.")
        people = [name for key, name in _PEOPLE_NAMES.items() if by_key.get(key, {}).get("stateLabel") == "Done"]
        parts = gaps[:3]
        if people:
            parts.append(f"You had time with {_join(people)}.")
        if state("phoneAway") == "ok":
            parts.append("The phone stayed away.")
        return " ".join(parts) or "Nothing to worry about in what you told me."

    if state("german") == "less":
        n = int(by_key["german"].get("sessions") or 0)
        gaps.append("No German yet." if n == 0 else f"German {_times(n)} so far.")
    if state("child") == "less":
        gaps.append(f"{_C} hasn't picked anything yet.")
    if state("partner") == "less":
        gaps.append(f"Nothing just for fun with {_P} yet.")
    if state("gym") == "less":
        n = int(by_key["gym"].get("value") or 0)
        gaps.append("No gym or run yet." if n == 0 else f"Gym {_times(n)} so far.")
    if state("free20") == "less":
        row = by_key["free20"]
        slipped = int(row.get("reportedDays") or 0) - int(row.get("value") or 0)
        gaps.append(f"The first 20 minutes slipped on {slipped} of {row.get('reportedDays')} evenings.")
    if state("afterAgent") == "over":
        row = by_key["afterAgent"]
        rd = int(row.get("reportedDays") or 0)
        gaps.append(
            f"You started something new right after an agent finished on {row.get('value')} of "
            f"{rd} evening{'s' if rd != 1 else ''}."
        )
    if state("projects") == "over":
        gaps.append(f"{_join(by_key['projects'].get('names') or [])} were all open.")
    if state("gym") == "over":
        gaps.append(f"You trained {by_key['gym'].get('value')} days. A rest day is fine.")

    on_track = [
        _OK_NAMES[key] for key in ("child", "partner", "german", "gym", "free20")
        if by_key.get(key, {}).get("state") == "ok"
        and (key not in ("child", "partner") or by_key[key].get("stateLabel") == "Done")
    ]
    parts = gaps[:3]
    if on_track:
        verb = "are" if len(on_track) > 1 or on_track[0].startswith("your") else "is"
        parts.append(f"{_cap(_join(on_track))} {verb} on track.")
    return " ".join(parts) or "Nothing to worry about in what you told me."


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------
def build_compass(
    now_dt: dt.datetime,
    personal: dict[str, Any] | None,
    journal_text: str | None,
    *,
    plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Pure builder: same inputs give the same compass. Never raises on odd inputs."""
    plan = plan or PLAN
    personal = personal if isinstance(personal, dict) else {}
    today = local_day(now_dt, plan)
    monday = today - dt.timedelta(days=today.weekday())

    days = parse_journal(journal_text, default_year=today.year)
    entries = _week_entries(days, monday, today)
    reported = len(entries)

    rail = _today_rail(personal)
    window = _travel_window(personal, today, plan)
    timed_today = [r for r in rail if _item_time(r)]
    if window:
        mode = str(window.get("mode") or "travel")
    elif len(timed_today) >= int(plan["busyTimedItems"]):
        mode = "busy"
    else:
        mode = "ordinary"
    away = window is not None

    german_start = (plan["goals"].get("german") or {}).get("startOn")
    german_active = not german_start or today >= german_start
    keys = plan["awayKeys"] if away else tuple(
        k for k in plan["ordinaryKeys"] if k != "german" or german_active
    )
    balance = [_balance_item(k, entries, mode=mode, plan=plan) for k in keys]
    balance.sort(key=lambda b: _STATE_ORDER.get(b["state"], 9))

    if away and window:
        title, move, lines = _away_plan(rail, window, today)
    else:
        title = "Tonight"
        move, lines = _home_plan(mode, balance, german_active)

    counts = {st: sum(1 for b in balance if b["state"] == st) for st in ("over", "less", "ok", "unknown")}
    if reported == 0:
        status_line = "Nothing reported yet"
    else:
        parts = [f"{counts['over']} overdoing"] if counts["over"] else []
        if counts["less"]:
            parts.append(f"{counts['less']} doing less")
        if counts["ok"]:
            parts.append(f"{counts['ok']} on track")
        status_line = " · ".join(parts) or "Nothing counted yet"

    trial_day = None
    trial_start, trial_end = plan.get("trialStart"), plan.get("trialEnd")
    if trial_start and trial_end and trial_start <= today <= trial_end:
        trial_day = (today - trial_start).days + 1

    review_on: dt.date | None = plan.get("reviewOn")
    if review_on is None or today > review_on:
        review_on = today + dt.timedelta(days=(6 - today.weekday()))

    return {
        "title": title,
        "oneMove": move,
        "lines": lines[:3],
        "week": _week_sentence(balance, reported, away),
        "checkIn": {
            "label": "How was today?",
            "prompt": CHECKIN_PROMPT_AWAY if away else CHECKIN_PROMPT,
            "skill": CHECKIN_SKILL,
        },
        # Data behind the copy (not shown as such): mode, plan dates and the week's balance.
        "mode": mode,
        "modeLabel": MODE_LABELS.get(mode, mode.title()),
        "trip": (
            {"label": window["label"], "start": window["start"].isoformat(), "end": window["end"].isoformat(),
             "source": window["source"]}
            if window else None
        ),
        "trialDay": trial_day,
        "reviewOn": review_on.isoformat(),
        "date": today.isoformat(),
        "balance": balance,
        "counts": counts,
        "statusLine": status_line,
        "reportedDays": reported,
    }


def read_journal_sync(path: Path) -> str | None:
    """Read the journal (read-only). Missing or unreadable means nothing reported."""
    try:
        path = path.expanduser()
        if not path.is_file() or path.stat().st_size > 512_000:
            return None
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            return stream.read(512_000)
    except OSError:
        return None


def compass_for_personal(
    personal: dict[str, Any] | None,
    now_dt: dt.datetime,
    *,
    journal_path: Path | None = None,
) -> dict[str, Any] | None:
    """Serve-time entry point. Returns None (card hidden) without a plan or if anything goes wrong."""
    import config  # local import keeps the builder importable without env side effects

    if PROFILE_PLAN is None:
        return None  # no plan in the profile: no card
    try:
        text = read_journal_sync(journal_path or config.COMPASS_JOURNAL_FILE)
        return build_compass(now_dt, personal, text)
    except Exception:  # noqa: BLE001 - the card must never break the home snapshot
        log.exception("compass build failed")
        return None
