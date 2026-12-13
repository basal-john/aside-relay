"""Lock-screen run alerts (Done, Failed, Needs you) for the native iPhone app over APNs.

APNs is the only transport. A failed or unaccepted alert is logged, never rerouted.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import OrderedDict

import config

log = logging.getLogger("aside-relay.run-alerts")
_DRAFT_LANGUAGES = {
    "calendar-draft", "calendar-event-draft", "gmail-draft", "imessage-draft",
    "linkedin-draft", "linkedin-message-draft", "linkedin-post-draft",
    "slack-draft", "slack-message-draft", "tweet-draft", "x-post-draft", "x-tweet-draft",
}
_SENSITIVE = re.compile(
    r"[/\\=]|[?#]\S|%[0-9a-f]{2}|\bwww\.|\b(?:set-cookie|cookie|bearer|authorization)\b|"
    r"(?:token|password|secret|api[-_ ]?key)[\"']?\s*:", re.IGNORECASE,
)
_TOKEN_WORD = re.compile(r"(?:[a-z0-9_-]{24,}|(?:ghp_|sk-|xox)[a-z0-9_-]+)", re.IGNORECASE | re.ASCII)


def waiting(session: dict | None) -> bool:
    """Recognize the daemon's pending user input independently of CLI process state."""
    if not isinstance(session, dict):
        return False
    if session.get("status") in ("suspended", "waiting") or session.get("waiting") is True:
        return True
    suspension = session.get("suspension")
    return isinstance(suspension, dict) and suspension.get("kind") in (
        "approval", "permission-approval", "action-confirmation", "ask-user-question",
    )


def waiting_identity(session: dict) -> str | None:
    """Return the daemon's stable identity for a suspension when available."""
    suspension = session.get("suspension")
    if not isinstance(suspension, dict):
        return None
    identity = suspension.get("id") or suspension.get("toolCallId")
    return str(identity) if identity else None


class SuspensionTracker:
    """Distinguish a run's new input requests from the session state it inherited."""

    def __init__(self) -> None:
        """Start without a baseline until the first successful daemon observation."""
        self.observed = False
        self.previous: str | None = None
        self.event_id: str | None = None
        self.sequence = 0

    def observe(self, session: dict | None) -> str | None:
        """Return a stable event key for a new suspension, including repeated polls."""
        if not isinstance(session, dict) or not session:
            return None
        if waiting(session):
            identity = waiting_identity(session)
            pending = f"suspension:{identity}" if identity is not None else self.previous or "anonymous"
            if self.observed and pending != self.previous and self.previous != "anonymous":
                self.sequence += 1
                self.event_id = pending if pending != "anonymous" else f"transition:{self.sequence}"
            self.previous = pending
        else:
            self.event_id = None
            self.previous = None
        self.observed = True
        return self.event_id


def has_draft(text: str) -> bool:
    """Recognize completed actionable draft cards rendered by web/src/drafts.ts."""
    if "-draft" not in text:
        return False
    fence = None
    content = None
    for line in text.splitlines():
        stripped = line.lstrip(" ")
        if len(line) - len(stripped) <= 3 and stripped.startswith(("```", "~~~")):
            marker = stripped[0]
            width = len(stripped) - len(stripped.lstrip(marker))
            info = stripped[width:].strip()
            if fence is None:
                fence = marker * width
                content = [] if info in _DRAFT_LANGUAGES else None
                continue
            if stripped.startswith(fence) and not info:
                if content is not None:
                    try:
                        if isinstance(json.loads("\n".join(content)), dict):
                            return True
                    except (ValueError, RecursionError):
                        pass
                fence = content = None
                continue
        if content is not None:
            content.append(line)
    return False


def _preview(value: str, limit: int, fallback: str) -> str:
    """Omit credential- or URL-bearing lines before truncating a notification."""
    line = next(iter(value.strip().splitlines()), "").strip()
    if not line or (config.BEARER and config.BEARER in line) or _SENSITIVE.search(line):
        return fallback
    return " ".join(_TOKEN_WORD.sub("", line).split())[:limit] or fallback


def render(title: str, body: str, *, prefix: str = "") -> tuple[str, str]:
    """Produce the lock-screen title and body shared by every alert transport."""
    return (prefix + _preview(title, 80 - len(prefix), "Conversation"),
            _preview(body, 180, "Open Aside Relay."))


class RunAlerts:
    """Schedule each event once, including concurrent observations of the same run."""

    def __init__(self, apns_sender=None) -> None:
        """Keep recent event receipts and strong references to in-flight sends."""
        self.apns = apns_sender
        self._can_retry: OrderedDict[tuple[str, str, str, str], bool] = OrderedDict()
        self._pending: set[tuple[str, str, str, str]] = set()
        self._tasks: set[asyncio.Task] = set()

    @property
    def enabled(self) -> bool:
        """Alerts run only when APNs is configured and at least one iPhone has registered."""
        return bool(self.apns is not None and self.apns.active)

    async def _deliver_apns(self, session_id: str, run_id: str, event: str, title: str,
                            body: str) -> str | None:
        """Any accepted device counts as delivered. Failures are logged, with no other transport."""
        if self.apns is None or not self.apns.active:
            log.warning("APNs alert not sent: no registered iPhone (event=%s session=%s).", event, session_id)
            return None
        try:
            title, body = render(title, body, prefix=event + ": ")
            results = await self.apns.send(title, body, session_id=session_id, run_id=run_id, event=event)
        except Exception as exc:
            log.warning("APNs alert not delivered: sender error %s (event=%s session=%s).",
                        type(exc).__name__, event, session_id)
            return None
        accepted = [result.apns_id or "" for result in results if result.ok]
        if accepted:
            return json.dumps({"apns": accepted})
        log.warning("APNs alert not delivered (event=%s session=%s results=%s).", event, session_id,
                    ", ".join(f"{result.status}:{result.reason}" for result in results) or "none")
        return None

    def notify(self, session_id: str, run_id: str, event: str, title: str, body: str,
               *, event_id: str = "") -> None:
        """Reserve the event before yielding and deliver outside the run watcher."""
        key = (session_id, run_id, event, event_id)
        if not self.enabled or key in self._pending or not self._can_retry.get(key, True):
            return
        self._pending.add(key)
        first_attempt = key not in self._can_retry

        async def deliver() -> None:
            """Release the first failed attempt for one later observation to retry."""
            result = None
            try:
                result = await self._deliver_apns(session_id, run_id, event, title, body)
            finally:
                self._pending.discard(key)
                self._can_retry[key] = first_attempt and result is None
                self._can_retry.move_to_end(key)
                if len(self._can_retry) > 4096:
                    self._can_retry.popitem(last=False)

        task = asyncio.create_task(deliver())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
