"""Zero-token home brief for Aside Relay's Briefing Deck.

Builds Act / Know / Done cards from basal-brief entries, interrupted sessions,
and paused routines. No model calls.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

KIND_NEEDS = "needs_you"
KIND_KNOW = "worth_knowing"
KIND_MOVED = "moved_today"
KIND_ORDER = (KIND_NEEDS, KIND_KNOW, KIND_MOVED)
KIND_LABEL = {
    KIND_NEEDS: "Needs you",
    KIND_KNOW: "Worth knowing",
    KIND_MOVED: "Moved today",
}


@dataclass(frozen=True)
class BriefItem:
    id: str
    kind: str
    title: str
    detail: str
    primary_label: str
    action: str
    prefill: str = ""
    session_id: str | None = None
    link: str | None = None
    source: str = ""
    people: tuple[str, ...] = ()
    ts: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "kindLabel": KIND_LABEL.get(self.kind, self.kind),
            "title": self.title,
            "detail": self.detail,
            "primaryLabel": self.primary_label,
            "action": self.action,
            "prefill": self.prefill,
            "sessionId": self.session_id,
            "link": self.link,
            "source": self.source,
            "people": list(self.people),
            "ts": self.ts,
        }


def _parse_day(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().date()
    except ValueError:
        return None


def _clip(text: str, limit: int = 160) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: max(0, limit - 1)].rstrip() + "…"


def _entry_day(entry: dict[str, Any]) -> date | None:
    return _parse_day(entry.get("ts") if isinstance(entry.get("ts"), str) else None)


def load_entries(path: Path, *, day: date, lookback_days: int = 0) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    earliest = day - timedelta(days=max(0, lookback_days))
    out: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        entry_day = _entry_day(entry)
        if entry_day is None or entry_day < earliest or entry_day > day:
            continue
        out.append(entry)
    out.sort(key=lambda item: str(item.get("ts") or ""), reverse=True)
    return out


def load_seen(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    ids = data.get("ids") if isinstance(data, dict) else None
    if not isinstance(ids, list):
        return set()
    return {str(item) for item in ids if item}


def save_seen(path: Path, ids: Iterable[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    unique = sorted({str(item) for item in ids if item})
    path.write_text(json.dumps({"version": 1, "ids": unique}, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)


def items_from_entries(entries: Iterable[dict[str, Any]], *, day: date) -> list[BriefItem]:
    items: list[BriefItem] = []
    for entry in entries:
        entry_id = str(entry.get("id") or "").strip()
        if not entry_id or _entry_day(entry) != day:
            continue
        done = str(entry.get("done") or "").strip()
        know = str(entry.get("know") or "").strip()
        remember = str(entry.get("remember") or "").strip()
        agent = str(entry.get("agent") or "").strip()
        link = str(entry.get("link") or "").strip() or None
        people = tuple(str(person) for person in (entry.get("people") or []) if person)
        ts = str(entry.get("ts") or "")
        source = agent or "basal-brief"

        if know:
            items.append(BriefItem(
                id=f"brief:{entry_id}:know",
                kind=KIND_KNOW,
                title=_clip(know, 90),
                detail=_clip(remember or done or "From today's brief.", 180),
                primary_label="Follow up",
                action="prefill",
                prefill=f"Follow up on this: {know}",
                link=link,
                source=source,
                people=people,
                ts=ts,
            ))
        elif remember and not done:
            items.append(BriefItem(
                id=f"brief:{entry_id}:remember",
                kind=KIND_KNOW,
                title=_clip(remember, 90),
                detail=_clip(done or "Remember this from today.", 180),
                primary_label="Follow up",
                action="prefill",
                prefill=f"Remember this: {remember}",
                link=link,
                source=source,
                people=people,
                ts=ts,
            ))

        if done:
            items.append(BriefItem(
                id=f"brief:{entry_id}:done",
                kind=KIND_MOVED,
                title=_clip(done, 90),
                detail=_clip(know or remember or "Logged as done today.", 180),
                primary_label="Review",
                action="prefill",
                prefill=f"Review this: {done}",
                link=link,
                source=source,
                people=people,
                ts=ts,
            ))
    return items


def items_from_sessions(sessions: Iterable[dict[str, Any]]) -> list[BriefItem]:
    items: list[BriefItem] = []
    for session in sessions:
        if not isinstance(session, dict):
            continue
        status = str(session.get("status") or "")
        if status != "interrupted":
            continue
        session_id = str(session.get("id") or "").strip()
        if not session_id:
            continue
        title = str(session.get("title") or "Interrupted chat").strip() or "Interrupted chat"
        preview = str(session.get("preview") or session.get("lastPrompt") or "").strip()
        items.append(BriefItem(
            id=f"session:{session_id}:interrupted",
            kind=KIND_NEEDS,
            title=_clip(title, 90),
            detail=_clip(preview or "This chat stopped mid-run.", 180),
            primary_label="Open chat",
            action="open_session",
            session_id=session_id,
            source="Aside",
            ts=str(session.get("updatedAt") or ""),
        ))
    return items


def items_from_routines(routines: Iterable[dict[str, Any]]) -> list[BriefItem]:
    items: list[BriefItem] = []
    for routine in routines:
        if not isinstance(routine, dict):
            continue
        if str(routine.get("status") or "") != "paused":
            continue
        routine_id = str(routine.get("id") or "").strip()
        if not routine_id:
            continue
        name = str(routine.get("name") or "Paused routine").strip() or "Paused routine"
        items.append(BriefItem(
            id=f"routine:{routine_id}:paused",
            kind=KIND_NEEDS,
            title=_clip(name, 90),
            detail="This routine is paused.",
            primary_label="Unpause",
            action="prefill",
            prefill=f"Unpause my Aside routine named {name}",
            source="Aside routines",
            ts=str(routine.get("pausedAt") or routine.get("updatedAt") or ""),
        ))
    return items


def rank_items(items: Iterable[BriefItem], *, seen: set[str]) -> list[BriefItem]:
    visible = [item for item in items if item.id not in seen]
    kind_rank = {kind: index for index, kind in enumerate(KIND_ORDER)}
    visible.sort(key=lambda item: item.ts or "", reverse=True)
    visible.sort(key=lambda item: kind_rank.get(item.kind, 99))
    return visible


def build_brief(
    *,
    entries: Iterable[dict[str, Any]],
    sessions: Iterable[dict[str, Any]],
    routines: Iterable[dict[str, Any]],
    seen: set[str],
    day: date | None = None,
    max_know: int = 8,
    max_moved: int = 8,
) -> dict[str, Any]:
    today = day or datetime.now(timezone.utc).astimezone().date()
    ranked = rank_items(
        [
            *items_from_sessions(sessions),
            *items_from_routines(routines),
            *items_from_entries(entries, day=today),
        ],
        seen=seen,
    )
    needs = [item for item in ranked if item.kind == KIND_NEEDS]
    know = [item for item in ranked if item.kind == KIND_KNOW][:max_know]
    moved = [item for item in ranked if item.kind == KIND_MOVED][:max_moved]
    items = [*needs, *know, *moved]
    counts = {kind: 0 for kind in KIND_ORDER}
    for item in items:
        counts[item.kind] = counts.get(item.kind, 0) + 1
    focus = items[0] if items else None
    return {
        "day": today.isoformat(),
        "focus": focus.as_dict() if focus else None,
        "items": [item.as_dict() for item in items],
        "counts": {
            "needsYou": counts[KIND_NEEDS],
            "worthKnowing": counts[KIND_KNOW],
            "movedToday": counts[KIND_MOVED],
            "total": len(items),
        },
        "generatedAt": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
    }
