"""The ready pool behind "A little inspiration": which card an open shows, and when to make more.

Opening Home only reads and writes one small file. Cards are made in the background when the
pool runs low, never on a clock.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import datetime as dt
import json
import logging
import os
from pathlib import Path
import time

import config
import home_proactive
import home_vetting

log = logging.getLogger("aside-relay.inspiration")

VERSION = 1
POOL_FILE = "home-inspiration-pool.json"
TARGET = 24
LOW_WATER = 12
MAX_BATCHES = 8
DOUBLE_OPEN_SEC = 2.0
# A skipped card may come back once, after this many other cards and this long.
RETURN_GAP = 40
RETURN_AFTER_SEC = 7 * 86_400
SKIPPED_KEPT = 60
OPENS_KEPT = 50
# Unseen cards from one show, channel or author.
SHOW_LIMIT = 2
SERVED_KEPT = 40
PAST_KEPT = 3000
CLAIM_STALE_SEC = 86_400
BACKOFF_SEC = 60
MAX_BACKOFF_SEC = 3600

MODALITY_WEIGHTS = {"read": 4, "watch": 4, "listen": 4, "understand": 3, "do": 1}
DOMAINS = {
    "personal growth": 3, "body and health": 3, "psychology": 3, "work craft": 2, "family and relationships": 3,
    "general knowledge": 2, "history": 3, "science": 2, "politics": 1, "philosophy": 2,
}
DO_DOMAINS = ("body and health", "family and relationships")

_tasks: set[asyncio.Task] = set()


def _path() -> Path:
    return config.HOME_PROACTIVE_FILE.expanduser().with_name(POOL_FILE)


def _rows(state: dict, key: str) -> list[dict]:
    value = state.get(key)
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _load(path: Path) -> dict:
    """Read the pool. Raises ValueError when the file is damaged."""
    try:
        raw = json.loads(path.read_bytes())
    except FileNotFoundError:
        raw = {"version": VERSION}
    except RecursionError as exc:
        raise ValueError("Inspiration pool is damaged") from exc
    if not isinstance(raw, dict) or raw.get("version") != VERSION:
        raise ValueError("Inspiration pool is damaged")
    cards = []
    for row in _rows(raw, "cards"):
        try:
            card = home_proactive.parse_card(row)
        except home_vetting.VettingError:
            continue
        cards.append({**card, "shows": _count(row, "shows"), "shownSeq": _count(row, "shownSeq"),
                      "shownAt": _number(row, "shownAt"), **({"retry": True} if row.get("retry") is True else {})})
    refill = raw.get("refill")
    return {
        "version": VERSION, "seq": _count(raw, "seq"), "cards": cards,
        **{key: _rows(raw, key) for key in ("opens", "served", "past")},
        "refill": refill if isinstance(refill, dict) else {},
    }


def _number(row: dict, key: str) -> float:
    value = row.get(key)
    return value if type(value) in (int, float) else 0


def _count(row: dict, key: str) -> int:
    return max(0, int(_number(row, key)))


@contextmanager
def _edit():
    """Change the pool under one lock shared by every device and process."""
    path = _path()
    with home_proactive._cache_lock(path):
        try:
            state = _load(path)
        except ValueError:
            log.error("Inspiration pool was damaged. It was set aside and will refill.")
            os.replace(path, path.with_name(path.name + ".corrupt"))
            state = _load(path)
        before = json.dumps(state, sort_keys=True)
        yield state
        state["opens"] = state["opens"][-OPENS_KEPT:]
        state["served"] = state["served"][-SERVED_KEPT:]
        state["past"] = state["past"][-PAST_KEPT:]
        if json.dumps(state, sort_keys=True) != before:
            home_vetting.write_vetting_atomic(path, state)


def _used_rows() -> list[dict] | None:
    """Started cards, or None when the list cannot be read."""
    try:
        return home_proactive.read_used()["personal"]
    except (OSError, ValueError):
        log.error("The list of started inspiration cards could not be read.")
        return None


def _is_used(card: dict, used: list[dict]) -> bool:
    return any(row.get("id") == card["id"] or home_proactive.concept(row["title"]) == home_proactive.concept(card["title"])
               for row in used)


def _retire(state: dict, card: dict, outcome: str) -> None:
    state["cards"].remove(card)
    state["past"].append({"title": card["title"], "domain": card["domain"], "modality": card["modality"], "outcome": outcome})


def _tidy(state: dict, used: list[dict], now: float) -> None:
    """Move started cards out for good, and forget the oldest skipped ones."""
    def settled(row: dict) -> bool:
        if "claim" not in row:
            return True
        try:
            return now - dt.datetime.fromisoformat(row.get("at", "")).timestamp() > CLAIM_STALE_SEC
        except ValueError:
            return True

    settled_rows = [row for row in used if settled(row)]
    for card in list(state["cards"]):
        if _is_used(card, settled_rows):
            _retire(state, card, "started")
    skipped = sorted((card for card in state["cards"] if card["shows"]), key=lambda card: card["shownSeq"])
    for card in skipped[:-SKIPPED_KEPT]:
        _retire(state, card, "skipped")


def _fresh(state: dict, used: list[dict]) -> list[dict]:
    return [card for card in state["cards"] if not card["shows"] and not _is_used(card, used)]


def _pick(state: dict, used: list[dict], now: float) -> dict | None:
    """The best next card: a fresh one, then a long-skipped one, varied against what was just shown."""
    ready = _fresh(state, used)
    if not ready:
        ready = [card for card in state["cards"] if card["shows"] == 1 and not _is_used(card, used)
                 and state["seq"] - card["shownSeq"] >= RETURN_GAP and now - card["shownAt"] >= RETURN_AFTER_SEC]
    recent = state["served"][::-1]

    def repeats(key: str, card: dict, last: int) -> bool:
        wanted = str(card[key]).casefold()
        return len(recent) >= last and all(str(row.get(key) or "").casefold() == wanted for row in recent[:last])

    def closeness(card: dict) -> float:
        domain, modality = str(card["domain"]).casefold(), str(card["modality"]).casefold()
        return sum((2 * (str(row.get("domain") or "").casefold() == domain) + (str(row.get("modality") or "").casefold() == modality)) / (age + 1)
                   for age, row in enumerate(recent[:10]))

    return min(ready, default=None, key=lambda card: (
        not card.get("retry"), repeats("domain", card, 1), repeats("modality", card, 2), closeness(card)))


def open_card(open_id: str, now: float | None = None) -> dict:
    """The card for one Home open. The same open always gets the same card until that card is started."""
    now = time.time() if now is None else now
    listed = _used_rows()
    used = listed or []
    with _edit() as state:
        _tidy(state, used, now)
        alive = {card["id"]: card for card in state["cards"] if not _is_used(card, used)}
        entry = next((row for row in state["opens"] if row.get("id") == open_id), None)
        card = alive.get(entry.get("card")) if entry else None
        last = state["opens"][-1] if state["opens"] else None
        if card is None and entry is None and last and abs(now - _number(last, "at")) < DOUBLE_OPEN_SEC:
            card = alive.get(last.get("card"))  # A double tap or two devices at once is one open.
        if card is None and (card := _pick(state, used, now)):
            state["seq"] += 1
            card.update(shows=card["shows"] + 1, shownSeq=state["seq"], shownAt=now)
            card.pop("retry", None)
            state["served"].append({"domain": card["domain"], "modality": card["modality"]})
        if card is None and alive:
            # Nothing new could be made: keep the last good unstarted card.
            card = max(alive.values(), key=lambda row: row["shownSeq"])
            log.warning("Inspiration pool has no new card. Showing the last unstarted one again.")
        if card and (entry is None or entry.get("card") != card["id"]):
            if entry:
                state["opens"].remove(entry)
            state["opens"].append({"id": open_id, "card": card["id"], "at": now})
        return {"card": home_proactive.public_card(card) if card else None, "fresh": len(_fresh(state, used)),
                "used": None if listed is None else [row["title"] for row in listed]}


def offer_again(card: dict) -> None:
    """A failed start puts its card first in line."""
    if card["scope"] != "personal":
        return
    with _edit() as state:
        for row in state["cards"]:
            if _is_used(row, [card]):
                row.update(shows=0, retry=True)


def _share(counts: dict[str, float], weights: dict[str, float]) -> str:
    return min(weights, key=lambda name: (counts.get(name, 0) + 1) / weights[name])


def plan(state: dict, size: int) -> list[dict]:
    """Decide the subject and form of each new card from what the pool and recent opens lack."""
    seen = [*state["served"], *(card for card in state["cards"] if not card["shows"])]
    domains = {name: float(sum(str(row.get("domain") or "").casefold() == name for row in seen)) for name in DOMAINS}
    modalities = {name: float(sum(str(row.get("modality") or "").casefold() == name for row in seen)) for name in MODALITY_WEIGHTS}
    slots = []
    for index in range(size):
        domain = _share(domains, DOMAINS)
        allowed = {name: weight for name, weight in MODALITY_WEIGHTS.items() if name != "do" or domain in DO_DOMAINS}
        modality = _share(modalities, allowed)
        domains[domain] += 1
        modalities[modality] += 1
        slots.append({"slot": index + 1, "domain": domain, "modality": modality,
                      "basis": "surprise" if index % 5 in (2, 4) else "gap"})
    return slots


def _refill_block(state: dict, now: float) -> str | None:
    """Why no batch may start now, or None. Expects the pool lock."""
    if not config.VET_ENABLED or not config.VET_PROJECT:
        return "off"
    refill = state["refill"]
    if now < _number(refill, "notBefore"):
        return "backoff"
    if _calls_today(refill, now) >= config.INSPIRATION_DAILY_CALLS:
        day = _day(now)
        if refill.get("ceilingDay") != day:
            refill["ceilingDay"] = day
            log.warning("Inspiration reached its daily ceiling of %d model calls.", config.INSPIRATION_DAILY_CALLS)
        return "ceiling"
    return None


def _day(now: float) -> str:
    return dt.datetime.fromtimestamp(now).date().isoformat()


def _calls_today(refill: dict, now: float) -> int:
    return _count(refill, "calls") if refill.get("day") == _day(now) else 0


def _count_call(tokens_in: int = 0, tokens_out: int = 0, *, started: bool = False) -> None:
    now = time.time()
    with _edit() as state:
        refill = state["refill"]
        if refill.get("day") != _day(now):
            refill.update(day=_day(now), calls=0, inputTokens=0, outputTokens=0, made=0)
        refill["calls"] = _count(refill, "calls") + started
        refill["inputTokens"] = _count(refill, "inputTokens") + tokens_in
        refill["outputTokens"] = _count(refill, "outputTokens") + tokens_out


def _settle(cards: list[dict], rejected: list[str], error: str | None) -> int:
    """Save a batch. A batch without one usable card counts as a failure and waits longer each time."""
    now = time.time()
    used = _used_rows() or []
    with _edit() as state:
        known = {home_proactive.concept(row["title"]) for row in [*state["cards"], *state["past"], *used]
                 if isinstance(row.get("title"), str)}
        added = 0
        for card in cards:
            key = home_proactive.concept(card["title"])
            if key not in known:
                known.add(key)
                state["cards"].append({**card, "shows": 0, "shownSeq": 0, "shownAt": 0})
                added += 1
        # A rejected idea must not be thought up again in the next batch.
        state["past"].extend({"title": title, "outcome": "rejected"} for title in rejected
                             if home_proactive.concept(title) not in known)
        refill = state["refill"]
        if added:
            refill.update(failures=0, notBefore=0, lastSuccess=now, made=_count(refill, "made") + added)
            refill.pop("lastError", None)
        else:
            failures = _count(refill, "failures") + 1
            wait = min(BACKOFF_SEC * 2 ** min(failures - 1, 10), MAX_BACKOFF_SEC)
            refill.update(failures=failures, notBefore=now + wait, lastError=error or "no card passed the checks",
                          lastErrorAt=now)
            log.warning("Inspiration refill failed (%s). Next try in %d s at the earliest.", refill["lastError"], wait)
        return added


async def refill() -> None:
    """Fill the pool to its target. Only one refill runs at a time, across processes."""
    import inspiration_generate

    with home_proactive._cache_lock(_path().with_suffix(".refill"), wait=False) as locked:
        if not locked:
            return
        evidence = None
        for _ in range(MAX_BATCHES):
            used = await asyncio.to_thread(_used_rows) or []
            with _edit() as state:
                _tidy(state, used, time.time())
                missing = TARGET - len(_fresh(state, used))
                if missing <= 0 or _refill_block(state, time.time()):
                    return
                slots = plan(state, inspiration_generate.BATCH)
            cards, rejected, error = [], [], None
            try:
                evidence = evidence or await inspiration_generate.gather()
                cards, rejected = await asyncio.to_thread(
                    inspiration_generate.make_cards, evidence, slots, _history(state, used), _count_call)
            except Exception as exc:
                # Model and network errors can quote private text, so only their kind is kept.
                error = str(exc) if isinstance(exc, home_vetting.VettingError) else type(exc).__name__
            added = await asyncio.to_thread(_settle, cards, rejected, error)
            if not added:
                return
            log.info("Inspiration pool gained %d cards from %d ideas.", added, len(slots))


def _history(state: dict, used: list[dict]) -> dict:
    past = state["past"]
    shows: dict[str, int] = {}
    for card in state["cards"]:
        if not card["shows"] and card.get("creator"):
            shows[card["creator"]] = shows.get(card["creator"], 0) + 1
    return {
        "full": [name for name, count in shows.items() if count >= SHOW_LIMIT],
        "prompts": [card["prompt"] for card in state["cards"]][-10:],
        "started": [row["title"] for row in used][-40:],
        "skipped": [row["title"] for row in [*past, *state["cards"]]
                    if row.get("outcome") == "skipped" or row.get("shows")][-40:],
        "suggested": [row["title"] for row in [*past, *used, *state["cards"]] if isinstance(row.get("title"), str)][-400:],
    }


def kick(fresh: int | None = None) -> bool:
    """Start a refill in the background when the pool is low. Returns whether one is running."""
    if _tasks:
        return True
    now = time.time()
    try:
        if fresh is None or fresh < LOW_WATER:
            used = _used_rows() or []
            with _edit() as state:
                if len(_fresh(state, used)) >= LOW_WATER or _refill_block(state, now):
                    return False
        else:
            return False
    except OSError as exc:
        log.warning("Inspiration pool could not be checked (%s)", type(exc).__name__)
        return False
    task = asyncio.get_running_loop().create_task(refill())
    _tasks.add(task)

    def done(finished: asyncio.Task) -> None:
        _tasks.discard(finished)
        if not finished.cancelled() and (error := finished.exception()):
            log.error("Inspiration refill stopped (%s)", type(error).__name__)

    task.add_done_callback(done)
    return True


async def close() -> None:
    for task in list(_tasks):
        task.cancel()
    await asyncio.gather(*_tasks, return_exceptions=True)


def health() -> dict:
    """Counts and the last error only, because /api/health needs no login."""
    now = time.time()
    if not config.VET_ENABLED or not config.VET_PROJECT:
        return {"ok": True, "state": "off"}
    try:
        state = _load(_path())
    except (OSError, ValueError):
        return {"ok": False, "state": "unreadable"}
    refill_state = state["refill"]
    fresh = len(_fresh(state, _used_rows() or []))
    failures = _count(refill_state, "failures")
    calls = _calls_today(refill_state, now)
    return {
        "ok": fresh > 0 and not failures,
        "state": "refilling" if _tasks else "failing" if failures else "ready" if fresh else "empty",
        "fresh": fresh,
        "failures": failures,
        "lastError": refill_state.get("lastError"),
        "lastSuccess": refill_state.get("lastSuccess"),
        "callsToday": calls,
        "dailyCallCeiling": config.INSPIRATION_DAILY_CALLS,
    }
