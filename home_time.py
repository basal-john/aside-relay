"""Reference clocks for Home collectors and cache feeders."""
import datetime as dt
import os
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def local_now() -> dt.datetime:
    """Keep the OS zone's transition rules for events on either side of a DST change."""
    setting = os.environ.get("TZ")
    key = setting.removeprefix(":") if setting is not None else "/etc/localtime"
    try:
        if not os.path.isabs(key):
            zone = ZoneInfo(key or "UTC")
        else:
            with open(key, "rb") as source:
                zone = ZoneInfo.from_file(source)
    except (OSError, ValueError, ZoneInfoNotFoundError):
        return dt.datetime.now().astimezone()
    return dt.datetime.now(zone)


def parse_iso(value: Any, tz: dt.tzinfo | None = None) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None and tz is not None:
        return parsed.replace(tzinfo=tz)
    return parsed.astimezone(tz)
