"""Personal profile: the names, accounts, IDs, vocabularies and plans that make Home personal.

None of it lives in the repository. Resolution order (first existing file wins):
  1. ``ASIDE_RELAY_PROFILE_FILE`` (real environment or ~/.aside-relay/env)
  2. ``~/.aside-relay/profile.json``
  3. ``<repo>/profile.json`` (gitignored)

``profile.example.json`` documents every key with placeholder values. A missing or invalid
file means an empty profile: every personal rule matches nothing, personal copy falls back
to neutral wording, and personal-only features (the compass card, work-away mode, the Slack
and Gmail feeders) stay off. The file is read once per process; restart the relay after
editing it.
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Iterable

log = logging.getLogger("aside-relay.profile")

PROFILE_ENV = "ASIDE_RELAY_PROFILE_FILE"
BASE_DIR = Path(__file__).resolve().parent
# A regex alternative that never matches: keeps "(?:a|b|<this>)" valid when a list is empty.
NEVER = r"(?!)"

_cache: tuple[str, dict[str, Any]] | None = None


def candidates() -> list[Path]:
    explicit = os.environ.get(PROFILE_ENV, "").strip()
    if explicit:
        return [Path(explicit).expanduser()]
    return [Path.home() / ".aside-relay/profile.json", BASE_DIR / "profile.json"]


def path() -> Path | None:
    """The profile file in use, or None when there is none."""
    for candidate in candidates():
        if candidate.is_file():
            return candidate
    return None


def load() -> dict[str, Any]:
    """The whole profile (cached per resolved path). Never raises."""
    global _cache
    found = path()
    key = str(found or "")
    if _cache is not None and _cache[0] == key:
        return _cache[1]
    data: dict[str, Any] = {}
    if found is not None:
        try:
            raw = json.loads(found.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = raw
            else:
                log.warning("profile %s ignored: top level is not an object", found)
        except (OSError, ValueError) as exc:
            log.warning("profile %s ignored: %s", found, exc)
    _cache = (key, data)
    return data


def reload() -> dict[str, Any]:
    """Forget the cached profile (tests switch files at runtime)."""
    global _cache
    _cache = None
    return load()


def get(*keys: str, default: Any = None) -> Any:
    """Nested lookup: get("slack", "host"). Missing or wrong type on the way gives default."""
    node: Any = load()
    for key in keys:
        if not isinstance(node, dict) or key not in node:
            return default
        node = node[key]
    return node


def text(*keys: str, default: str = "") -> str:
    value = get(*keys)
    return value.strip() if isinstance(value, str) and value.strip() else default


def strings(*keys: str) -> list[str]:
    """A list of non-empty strings (a single string counts as a one-item list)."""
    value = get(*keys)
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def lower_set(*keys: str) -> frozenset[str]:
    return frozenset(item.lower() for item in strings(*keys))


def records(*keys: str) -> list[dict[str, Any]]:
    value = get(*keys)
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def term_alternation(terms: Iterable[str]) -> str:
    """Escaped regex alternatives for literal terms; spaces match any whitespace. Empty: NEVER."""
    parts = []
    for term in terms:
        term = term.strip()
        if term:
            parts.append(re.escape(term).replace(r"\ ", r"\s+"))
    return "|".join(parts) or NEVER


# --- common accessors ------------------------------------------------------
def user_name(default: str = "the user") -> str:
    return text("user", "name", default=default)


def user_full_name(default: str = "") -> str:
    return text("user", "fullName", default=default)


def self_names() -> frozenset[str]:
    """Lower-case names that mean the user (never counted as another person)."""
    names = {n.lower() for n in strings("user", "aliases")}
    for value in (user_name(""), user_full_name("")):
        if value:
            names.add(value.lower())
            names.add(value.split()[0].lower())
    return frozenset(names)


def personal_emails() -> list[str]:
    return strings("personalEmails")


def personal_emails_phrase(default: str = "my personal email") -> str:
    """'a@x and b@y' for prompts, or a neutral phrase when none is configured."""
    emails = personal_emails()
    if not emails:
        return default
    return emails[0] if len(emails) == 1 else f"{', '.join(emails[:-1])} and {emails[-1]}"


def family_names() -> list[str]:
    """Partner, child and other family members, as written in the profile."""
    out = [text("family", "partner"), text("family", "child"), *strings("family", "others")]
    return [name for name in out if name]


def web_profile() -> dict[str, Any]:
    """The web app's slice (GET /api/profile): vocabulary and prompts, plus the child's name."""
    web = get("web")
    out = {k: v for k, v in web.items() if not k.startswith("_")} if isinstance(web, dict) else {}
    child = text("family", "child")
    if child:
        out["childName"] = child
    return out
