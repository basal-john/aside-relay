"""Send lock-screen alerts through the local bb CLI."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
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
    return " ".join(line.split())[:limit]


async def send(title: str, body: str, *, prefix: str = "") -> str | None:
    """Return CLI JSON on success and isolate transport failures from the run."""
    if not config.BB_PUSH:
        return None
    proc = None
    try:
        title = prefix + _preview(title, 80 - len(prefix), "Conversation")
        body = _preview(body, 180, "Open Aside Relay.")
        async with asyncio.timeout(_TIMEOUT):
            proc = await asyncio.create_subprocess_exec(
                config.BB_BIN, "push-notifications", "send", "--title", title,
                "--body", body, "--json", stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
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

    def __init__(self) -> None:
        """Keep recent event receipts and strong references to in-flight sends."""
        self._seen: OrderedDict[tuple[str, str, str], None] = OrderedDict()
        self._tasks: set[asyncio.Task] = set()

    def notify(self, session_id: str, run_id: str, event: str, title: str, body: str) -> None:
        """Reserve the event before yielding and deliver outside the run watcher."""
        key = (session_id, run_id, event)
        if not config.BB_PUSH or key in self._seen:
            return
        self._seen[key] = None
        if len(self._seen) > 4096:
            self._seen.popitem(last=False)
        task = asyncio.create_task(send(title, body, prefix=event + ": "))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
