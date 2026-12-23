"""Inspiration cards: their safe text fields, and the list of started cards every device shares."""

from __future__ import annotations

from contextlib import contextmanager
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import uuid
from typing import Any
from urllib.parse import urlsplit

import config
import home_vetting

VERSION = 1
SCOPES = ("work", "personal")
MODALITIES = ("read", "watch", "listen", "understand", "do")
LINKED = ("read", "watch", "listen")
USED_LIMIT = 200
USED_FILE = "home-inspiration-used.json"
_CARD_TEXT = {"title": 90, "detail": 260, "domain": 45, "reason": 220, "prompt": 600}
_CARD_OPTIONAL = {"creator": 90, "duration": 32, "source": 60}
_URL_PATTERN = r"https?://\S+"
_URL = re.compile(_URL_PATTERN, re.IGNORECASE)
_PROTECTED_TEXT = re.compile(
    r"""-----BEGIN [^-\n]*PRIVATE KEY-----.*?(?:-----END [^-\n]*PRIVATE KEY-----|\Z)"""
    r"""|```.*?(?:```|\Z)"""
    rf"""|{_URL_PATTERN}|[\w.+-]+@[\w.-]+\.[A-Za-z]{{2,}}"""
    r"""|(?:/Users/|/home/)[^\s'"<>]+""",
    re.IGNORECASE | re.DOTALL,
)


def safe_text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    value = value.encode("utf-8", errors="replace").decode("utf-8")
    redacted = _PROTECTED_TEXT.sub("[redacted]", value)
    return home_vetting.sanitize_text(redacted, limit=limit)


def parse_card(row: Any) -> dict:
    """Keep only the known, redacted fields of one card. A named work needs its checked link."""
    if not isinstance(row, dict):
        raise home_vetting.VettingError("Inspiration card is not an object")
    fields = {key: safe_text(row.get(key), limit) for key, limit in {**_CARD_TEXT, **_CARD_OPTIONAL}.items()}
    if any(not fields[key] or "[redacted]" in fields[key].casefold() for key in _CARD_TEXT):
        raise home_vetting.VettingError("Inspiration card is missing required text")
    modality, link, stamp = row.get("modality"), row.get("link"), row.get("generatedAt")
    if modality not in MODALITIES or not concept(fields["title"]):
        raise home_vetting.VettingError("Inspiration card has an invalid modality or title")
    if modality in LINKED and not (isinstance(link, str) and len(link) <= 500 and urlsplit(link).scheme == "https"):
        raise home_vetting.VettingError("Inspiration card has no checked link")
    try:
        if not isinstance(stamp, str) or len(stamp) > 40 or dt.datetime.fromisoformat(stamp).tzinfo is None:
            raise ValueError
    except ValueError:
        raise home_vetting.VettingError("Inspiration card has an invalid time") from None
    identity = json.dumps([concept(fields["title"]), modality], ensure_ascii=False)
    return {
        "id": hashlib.sha256(identity.encode()).hexdigest()[:20],
        **{key: value for key, value in fields.items() if value}, "modality": modality, "generatedAt": stamp,
        **({"link": link} if modality in LINKED else {}),
    }


def public_card(card: dict) -> dict:
    return {key: card[key] for key in ("id", *_CARD_TEXT, *_CARD_OPTIONAL, "modality", "generatedAt", "link") if key in card}


def read_used() -> dict[str, list[dict]]:
    """Started cards per scope. Raises when the list cannot be read, because unknown is not empty."""
    return _read_used(config.HOME_PROACTIVE_FILE.expanduser().with_name(USED_FILE))


def concept(text: str) -> str:
    return "".join(re.findall(r"\w+", text.casefold()))


def redact_text(value: str, limit: int) -> str:
    from sessions import strip_injected

    return safe_text(strip_injected(_PROTECTED_TEXT.sub("[redacted]", value)), limit)


def evidence_scope(text: str, *, explicit: Any = None) -> str:
    from home_snapshot import _PERSONAL_TEXT_RE, _WORK_STRONG_RE, classify_scope
    from sessions import strip_injected

    text = strip_injected(text)
    scopes = {
        classify_scope(explicit=explicit, default=""),
        classify_scope(text=_URL.sub("", text), default=""),
        *(classify_scope(link=match.group(), default="") for match in _URL.finditer(text)),
    }
    scopes.discard("")
    if len(scopes) > 1 or (_PERSONAL_TEXT_RE.search(text) and _WORK_STRONG_RE.search(text)):
        return "mixed"
    return scopes.pop() if scopes else ""


@contextmanager
def _cache_lock(path: Path, *, wait: bool = True):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path.with_name(path.name + ".lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def run_card(payload: dict) -> dict | None:
    """The inspiration card a run request starts, or None. A bad card never blocks the chat."""
    card = payload.get("inspiration")
    if card is None:
        # Bundles cached before runs carried their card still name it in the prompt.
        prompt = payload.get("prompt")
        match = re.match(r"Start this (work|personal) task for ", prompt) if isinstance(prompt, str) else None
        if not match:
            return None
        try:
            task = json.loads(prompt.rstrip().rsplit("\n", 1)[-1])
        except (ValueError, RecursionError):
            return None
        if not isinstance(task, dict) or task.get("source") != "A little inspiration":
            return None
        card = {"scope": match[1], "title": task.get("title")}
    if not isinstance(card, dict) or card.get("scope") not in SCOPES:
        return None
    title, card_id = card.get("title"), card.get("id")
    title = _card_title(title)
    if not title:
        return None
    has_id = isinstance(card_id, str) and re.fullmatch(r"[\w-]{1,64}", card_id)
    return {"scope": card["scope"], "title": title, **({"id": card_id} if has_id else {})}


def _card_title(value: Any) -> str:
    limit = _CARD_TEXT["title"]
    if not isinstance(value, str) or len(value) > limit:
        return ""
    title = safe_text(value, limit)
    return title if concept(title) else ""


def _read_used(path: Path) -> dict[str, list[dict]]:
    """Started cards per scope, oldest first. Raises ValueError when the file is damaged."""
    try:
        record = json.loads(path.read_bytes())
    except FileNotFoundError:
        return {scope: [] for scope in SCOPES}
    except RecursionError as exc:
        raise ValueError("Used card file is damaged") from exc
    scopes = record.get("scopes") if isinstance(record, dict) and record.get("version") == VERSION else None
    if not isinstance(scopes, dict):
        raise ValueError("Used card file is damaged")
    used = {}
    for scope in SCOPES:
        rows = scopes.get(scope)
        used[scope] = [
            {**{key: row[key] for key in ("at", "id", "claim") if isinstance(row.get(key), str)}, "title": title}
            for row in (rows if isinstance(rows, list) else [])
            if isinstance(row, dict) and (title := _card_title(row.get("title")))
        ]
    return used


@contextmanager
def _edit_used(output: Path | None):
    path = (output or config.HOME_PROACTIVE_FILE).expanduser().with_name(USED_FILE)
    with _cache_lock(path):
        try:
            used = _read_used(path)
        except ValueError:
            os.replace(path, path.with_name(path.name + ".corrupt"))
            used = {scope: [] for scope in SCOPES}
        before = json.dumps(used)
        yield used
        if json.dumps(used) != before:
            home_vetting.write_vetting_atomic(path, {
                "version": VERSION, "scopes": {scope: rows[-USED_LIMIT:] for scope, rows in used.items()},
            })


def _find_used(rows: list[dict], title: str) -> dict | None:
    return next((row for row in rows if concept(row["title"]) == concept(title)), None)


def _used_row(card: dict) -> dict:
    return {**{key: card[key] for key in ("title", "id") if key in card},
            "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}


def claim_card(card: dict, *, output: Path | None = None) -> str:
    """Hide a card durably before its slow start, so a crash or reload midway cannot bring it back."""
    claim = uuid.uuid4().hex
    with _edit_used(output) as used:
        rows = used[card["scope"]]
        if not _find_used(rows, card["title"]):
            rows.append({**_used_row(card), "claim": claim})
    return claim


def confirm_card(card: dict, *, output: Path | None = None) -> None:
    """Keep a card used for good once its chat exists, whoever claimed it first."""
    with _edit_used(output) as used:
        rows = used[card["scope"]]
        row = _find_used(rows, card["title"])
        if row:
            row.pop("claim", None)
        else:
            rows.append(_used_row(card))


def release_card(card: dict, claim: str | None, *, output: Path | None = None) -> None:
    """Offer the card again after a failed start, unless another start already used it."""
    if not claim:
        return
    with _edit_used(output) as used:
        rows = used[card["scope"]]
        kept = [row for row in rows if row.get("claim") != claim]
        released = len(kept) < len(rows)
        rows[:] = kept
    if released:
        import inspiration_pool

        inspiration_pool.offer_again(card)


def merge_used(scope: str, titles: list[str], *, output: Path | None = None) -> list[str]:
    """Add cards a device marked before the bridge kept this list. They count as the oldest."""
    with _edit_used(output) as used:
        rows = used[scope]
        added: list[dict] = []
        for title in titles:
            title = _card_title(title)
            if title and not _find_used(rows, title) and not _find_used(added, title):
                added.append(_used_row({"title": title}))
        used[scope] = [*added, *rows][-USED_LIMIT:]
        return [row["title"] for row in used[scope]]
