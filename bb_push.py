"""Send lock-screen run alerts: native APNs first, then the local bb CLI as fallback."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
from collections import OrderedDict

import config

log = logging.getLogger("aside-relay.bb-push")
_TIMEOUT = 10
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
            suspension = session.get("suspension")
            identity = None
            if isinstance(suspension, dict):
                identity = suspension.get("id") or suspension.get("toolCallId")
            pending = f"suspension:{identity}" if identity else self.previous or "anonymous"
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


def _cli_env() -> dict[str, str]:
    """Append Node search directories to the bb child's inherited PATH."""
    env = os.environ.copy()
    extra = env.get("AR_BB_PATH_EXTRA", "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin")
    paths = env.get("PATH", "").split(os.pathsep) + extra.split(os.pathsep)
    env["PATH"] = os.pathsep.join(dict.fromkeys(path for path in paths if path))
    return env


def render(title: str, body: str, *, prefix: str = "") -> tuple[str, str]:
    """Produce the lock-screen title and body shared by every alert transport."""
    return (prefix + _preview(title, 80 - len(prefix), "Conversation"),
            _preview(body, 180, "Open Aside Relay."))


async def send(title: str, body: str, *, prefix: str = "") -> str | None:
    """Return CLI JSON on success and isolate transport failures from the run."""
    if not config.BB_PUSH:
        return None
    proc = None
    try:
        title, body = render(title, body, prefix=prefix)
        async with asyncio.timeout(_TIMEOUT):
            proc = await asyncio.create_subprocess_exec(
                config.BB_BIN, "push-notifications", "send", f"--title={title}",
                f"--body={body}", "--json", stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=_cli_env(),
            )
            output, _ = await proc.communicate()
            if proc.returncode:
                log.warning("bb push failed (exit %s)", proc.returncode)
                return None
            return output.decode().strip()
    except Exception as exc:
        log.warning("bb push unavailable (%s)", type(exc).__name__)
        return None
    finally:
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(OSError):
                proc.kill()
            with contextlib.suppress(OSError):
                await proc.wait()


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
        """Run alerts need at least one transport: native APNs or the bb CLI."""
        return config.BB_PUSH or bool(self.apns is not None and self.apns.active)

    async def _deliver_apns(self, session_id: str, run_id: str, event: str, title: str,
                            body: str) -> str | None:
        """Prefer the native app. Any accepted device counts as delivered."""
        if self.apns is None or not self.apns.active:
            return None
        try:
            title, body = render(title, body, prefix=event + ": ")
            results = await self.apns.send(title, body, session_id=session_id, run_id=run_id, event=event)
        except Exception as exc:
            log.warning("APNs alert unavailable (%s)", type(exc).__name__)
            return None
        accepted = [result.apns_id or "" for result in results if result.ok]
        if accepted:
            return json.dumps({"apns": accepted})
        if results:
            log.warning("APNs alert failed, falling back to bb (%s)",
                        ", ".join(f"{result.status}:{result.reason}" for result in results))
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
                if result is None:
                    result = await send(title, body, prefix=event + ": ")
            finally:
                self._pending.discard(key)
                self._can_retry[key] = first_attempt and result is None
                self._can_retry.move_to_end(key)
                if len(self._can_retry) > 4096:
                    self._can_retry.popitem(last=False)

        task = asyncio.create_task(deliver())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
