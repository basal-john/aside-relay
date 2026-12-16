"""Work away mode: while the user is on holiday, Work Home shows only a calm away screen.

The window comes from the trips in the profile's compass plan marked ``workAway`` (one
place for the dates; no plan in the profile means no away mode). Days are calendar days
in the plan's home time zone (``homeTz``), the way an employer counts them: the window
starts at 00:00 home time on the trip's first day and Work is back on the day after the
trip ends, with a one-day "Welcome back." banner.

During the window ``home_snapshot.format_response`` drops every Work item (the snapshot
itself keeps refreshing so a catch-up is possible), and the response carries
``workAway`` so the web app renders the away screen. Zero tokens, deterministic.

Test-only date override: a local JSON file (``AS_OF_ENV``, default under
``~/.local/state/aside-relay``) with ``{"asOf": "<ISO datetime>"}``. It is honoured for
at most ``AS_OF_MAX_AGE_S`` after the file was written, only when it is owned by this
user and not writable by others. No HTTP request can set it.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import stat
import time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import compass
import user_profile

log = logging.getLogger("aside-relay.work-away")

# The home calendar: the plan's home time zone.
HOME_TZ = ZoneInfo(str(compass.PLAN.get("homeTz") or "UTC"))
ENABLED_ENV = "ASIDE_RELAY_WORK_AWAY"  # "0" turns away mode off (kill switch; the test suite default)
AS_OF_ENV = "ASIDE_RELAY_HOME_AS_OF_FILE"
AS_OF_DEFAULT = "~/.local/state/aside-relay/home-as-of.json"
AS_OF_MAX_AGE_S = 3600

SUMMARY_LABEL = "What happened at work today?"
SUMMARY_PROMPT = (
    "Give me a short summary of what happened at work today. Only what I would want to know, "
    "in plain words, and say clearly if nothing needs me."
)


def _short(day: dt.date) -> str:
    return f"{day.day} {day.strftime('%b')}"


def _catch_up_prompt(start: dt.date, back: dt.date) -> str:
    return (
        f"Catch me up on work since {_short(start)}: what changed, what was decided, "
        f"and what needs me on {_short(back)}. Keep it short."
    )


def _with_family() -> str:
    """' with <partner>, <child> and your parents' from the profile, or '' without family names."""
    names = [n for n in (user_profile.text("family", "partner"), user_profile.text("family", "child")) if n]
    return f" with {compass._join([*names, 'your parents'])}" if names else ""


def _trips(plan: dict[str, Any]) -> list[dict[str, Any]]:
    return [t for t in plan.get("away") or () if t.get("workAway")]


def work_away(now_dt: dt.datetime, plan: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Away screen or welcome-back banner for this home day, else None (Work as usual)."""
    if os.environ.get(ENABLED_ENV, "1").strip() == "0":
        return None
    plan = plan or compass.PROFILE_PLAN
    if not plan:
        return None
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=HOME_TZ)
    day = now_dt.astimezone(HOME_TZ).date()
    for trip in _trips(plan):
        start, end = trip["start"], trip["end"]
        back = end + dt.timedelta(days=1)
        catch_up = {"label": f"Catch me up before {_short(back)}", "prompt": _catch_up_prompt(start, back)}
        if start <= day <= end:
            place = trip.get("place") or "your time off"
            actions = [{"label": SUMMARY_LABEL, "prompt": SUMMARY_PROMPT}]
            if day >= end - dt.timedelta(days=1):
                actions.append(catch_up)
            return {
                "state": "away",
                "date": day.isoformat(),
                "from": start.isoformat(),
                "until": back.isoformat(),
                "headline": f"Work can wait until {_short(back)}.",
                "line": f"The team has it. Enjoy {place}{_with_family()}.",
                "actions": actions,
            }
        if day == back:
            return {
                "state": "welcomeBack",
                "date": day.isoformat(),
                "from": start.isoformat(),
                "until": back.isoformat(),
                "headline": "Welcome back.",
                "line": "",
                "actions": [{**catch_up, "label": "Catch me up"}],
            }
    return None


def away_window(now_dt: dt.datetime, plan: dict[str, Any] | None = None) -> dict[str, str] | None:
    """The current or next away window as home dates [from, until), so the app can pick
    Personal before its first paint on the first away day. None when no window is ahead."""
    if os.environ.get(ENABLED_ENV, "1").strip() == "0":
        return None
    plan = plan or compass.PROFILE_PLAN
    if not plan:
        return None
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=HOME_TZ)
    day = now_dt.astimezone(HOME_TZ).date()
    ahead = sorted((t for t in _trips(plan) if t["end"] >= day), key=lambda t: t["start"])
    if not ahead:
        return None
    trip = ahead[0]
    return {"from": trip["start"].isoformat(), "until": (trip["end"] + dt.timedelta(days=1)).isoformat()}


def as_of_file() -> Path:
    return Path(os.environ.get(AS_OF_ENV) or AS_OF_DEFAULT).expanduser()


def as_of_override(path: Path | None = None, *, now_epoch: float | None = None) -> dt.datetime | None:
    """The local test date, if a fresh, private override file exists. Never raises."""
    path = path or as_of_file()
    try:
        info = path.stat()
    except OSError:
        return None
    now_epoch = time.time() if now_epoch is None else now_epoch
    try:
        if info.st_uid != os.getuid() or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            log.warning("home date override ignored: %s is not private", path)
            return None
        if not 0 <= now_epoch - info.st_mtime <= AS_OF_MAX_AGE_S:
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        value = dt.datetime.fromisoformat(str(raw["asOf"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return value if value.tzinfo else value.replace(tzinfo=HOME_TZ)


def blank_work_scope(work: dict[str, Any]) -> dict[str, Any]:
    """Same keys, no content: lists empty, counts zero, no briefing line or sweep metadata."""
    def blank(value: Any) -> Any:
        if isinstance(value, list):
            return []
        if isinstance(value, dict):
            return {k: blank(v) for k, v in value.items()}
        if isinstance(value, bool):
            return False
        if isinstance(value, (int, float)):
            return 0
        if isinstance(value, str):
            return ""
        return None

    return {key: blank(value) for key, value in work.items()}
