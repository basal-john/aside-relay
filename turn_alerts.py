"""APNs alerts for assistant turns that the relay did not start.

Turns typed in desktop Aside, started by the `aside` CLI, or woken by an agent report never pass
through runner, so Hub.watch_run cannot see them. This watcher polls the daemon's chat list (the
same root chats the phone shows: no archived, ephemeral, routine or Aside Code sessions) and sends
Done, Failed and Needs you through the shared RunAlerts, which dedupes every (turn, event).
Turns that overlap a relay-started run are left to Hub.watch_run so nothing alerts twice.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

import run_alerts

log = logging.getLogger("aside-relay.turn-alerts")

LIST_FILTER = {"order": "desc", "parent": "root", "archived": "exclude", "ephemeral": "exclude",
               "routines": "exclude", "coders": "exclude"}
WINDOW = 20          # most recently updated chats checked per poll
SEEN_LIMIT = 4096
OWNERSHIP_SLACK_SEC = 3.0


@dataclass(frozen=True)
class Seen:
    run_id: object
    done: bool
    waiting: bool
    wait_id: str | None


def _timestamp(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value / 1000 if value > 1e11 else float(value)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def final_text(run: dict) -> str:
    """Text blocks of the turn's last assistant message."""
    messages = run.get("finalAssistantMessage")
    if isinstance(messages, dict):
        messages = [messages]
    if not isinstance(messages, list):
        return ""
    for message in reversed(messages):
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            text = "\n".join(block.get("text", "") for block in content
                             if isinstance(block, dict) and block.get("type") == "text")
            if text.strip():
                return text.strip()
    return ""


def outcome(item: dict, run: dict) -> tuple[str, str, str] | None:
    """(event, body, event_id) for a finished turn, or None when it should stay quiet."""
    reason = run.get("abortReason")
    kind = reason.get("kind") if isinstance(reason, dict) else None
    if item.get("status") == "interrupted" or kind == "aborted-by-user":
        return None
    if item.get("status") == "errored" or kind == "error":
        error = reason.get("error") if isinstance(reason, dict) else None
        return "Failed", str(error or "The response could not finish."), ""
    text = final_text(run)
    if run_alerts.has_draft(text):
        return "Needs you", "A draft is ready for approval.", "draft"
    return "Done", text or "Finished", ""


class TurnWatcher:
    def __init__(self, alerts: run_alerts.RunAlerts, list_items: Callable[[dict], Awaitable[list]],
                 owned: Callable[[str, float | None], bool | None], *, poll_sec: float = 3.0,
                 clock=time.time) -> None:
        """owned(session_id, started_at) is True for relay runs, None while that is still unknown."""
        self.alerts = alerts
        self.list_items = list_items
        self.owned = owned
        self.poll_sec = poll_sec
        self.clock = clock
        self.started = clock()
        self.seen: OrderedDict[str, Seen] = OrderedDict()
        self._wait_sequence = 0
        self.ready = False
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        failures = 0
        while True:
            try:
                await self.poll()
                failures = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failures += 1
                if failures == 1 or failures % 100 == 0:
                    log.warning("Turn alert poll unavailable (%s, %d in a row).", type(exc).__name__, failures)
            await asyncio.sleep(self.poll_sec * (1 if failures < 3 else 5))

    async def poll(self) -> None:
        items = await self.list_items({**LIST_FILTER, "limit": WINDOW, "cursor": 0})
        self.observe(items if isinstance(items, list) else [])

    def _remember(self, session_id: str, seen: Seen) -> None:
        self.seen[session_id] = seen
        self.seen.move_to_end(session_id)
        while len(self.seen) > SEEN_LIMIT:
            self.seen.popitem(last=False)

    def observe(self, items: list) -> None:
        """Compare with the previous poll and alert each new finish or wait once."""
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            session_id = item["id"]
            run = item.get("latestRun") if isinstance(item.get("latestRun"), dict) else {}
            run_id = run.get("id")
            if not run_id:
                continue        # No turn yet, or the daemon's provisional row (id 0) for a starting turn.
            done = (bool(run.get("finishedAt")) or bool(run.get("abortReason"))
                    or item.get("status") in ("errored", "interrupted"))
            waiting = run_alerts.waiting(item)
            previous = self.seen.get(session_id)
            new_turn = previous is None or previous.run_id != run_id
            wait_id = run_alerts.waiting_identity(item) if waiting else None
            if waiting and wait_id is None and not new_turn:
                wait_id = previous.wait_id
            current = Seen(run_id, done, waiting, wait_id)
            if not self.ready or previous == current:
                self._remember(session_id, current)
                continue
            started_at = _timestamp(run.get("startedAt"))
            if previous is None and (started_at is None or started_at < self.started - OWNERSHIP_SLACK_SEC):
                # An older chat re-entering the window, not a new turn.
                self._remember(session_id, current)
                continue
            alert_wait = waiting and (new_turn or not previous.waiting)
            if wait_id is not None and previous is not None and previous.wait_id is not None:
                alert_wait = wait_id != previous.wait_id
            alert_done = done and (new_turn or not previous.done)
            if alert_wait or alert_done:
                owner = self.owned(session_id, started_at)
                if owner is None:
                    continue        # A relay run without a session id yet: decide on the next poll.
                if not owner:
                    self._notify(session_id, item, run, alert_wait, alert_done, wait_id)
                else:
                    log.debug("Turn %s in %s belongs to a relay run.", run_id, session_id)
            self._remember(session_id, current)
        self.ready = True

    def _notify(self, session_id: str, item: dict, run: dict, alert_wait: bool, alert_done: bool,
                wait_id: str | None) -> None:
        title = item.get("title") or "Conversation"
        turn = f"turn-{run.get('id')}"
        if alert_wait:
            if wait_id is None:
                self._wait_sequence += 1
                event_id = f"waiting:{self._wait_sequence}"
            else:
                event_id = f"suspension:{wait_id}"
            log.info("Turn alert: Needs you (session=%s %s).", session_id, turn)
            self.alerts.notify(session_id, turn, "Needs you", title, "Your input is needed.",
                               event_id=event_id)
        if alert_done:
            result = outcome(item, run)
            if result is None:
                return
            event, body, event_id = result
            log.info("Turn alert: %s (session=%s %s).", event, session_id, turn)
            self.alerts.notify(session_id, turn, event, title, body, event_id=event_id)
