"""`aside exec` 실행 관리.

실측 사실:
  - 파이프로 실행하면 stdout 0바이트. TTY 가 있어야 동작한다 → pty 필수.
  - PTY 를 주면 최종 답변만 깔끔하게 나온다. 중간 과정(thinking/tool)은 안 나온다.
  - 중간 과정은 messages.jsonl 에 실시간으로 쌓인다 → 스트리밍은 sessions.tail_messages 담당.
  - Live assistant events come from the CLI's hidden --log-dump raw-event stream.
  - exec 는 자기 session id 를 출력하지 않는다. 새로 생긴 세션 디렉토리로 역추적해야 한다.
    그래서 신규 실행은 뮤텍스로 직렬화한다. (데스크탑에서 동시에 Aside 를 쓰면 오탐 가능 —
    이 설계의 유일한 취약점이라 로그를 남긴다.)

CLI 인터페이스(2026-09-09 실측, `aside --help`):
  - 새 실행:  aside exec [--account/--host/-m/-p/-s/--effort/--permission] <prompt>
  - 이어하기: aside session resume <id> [prompt]      ← `exec --session` 은 삭제됐다
  - 중단:     aside session stop <id>                  ← 데몬 쪽 에이전트를 실제로 멈춘다
  - 그 외:    session list/steer/queue/archive/delete
  resume/stop 계열은 --account 만 받는다. 모델·effort·speed 옵션은 exec 에만 있다.
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import os
import pty
import re
import shutil
import signal
import struct
import tempfile
import termios
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from pathlib import Path

import config
from daemon import ACCOUNT_ID, daemon, model_to_client, model_to_daemon, repair_browser_binding
import sessions

log = logging.getLogger("aside-relay.runner")
SESSION_NOT_FOUND_MESSAGE = "Conversation not found"
RUN_ALREADY_RUNNING_MESSAGE = "This conversation is already running"
RUN_FAILED_MESSAGE = "The response could not start. Please try again."
BROWSER_DISCONNECTED_MESSAGE = "Connect the Aside browser on your Mac, then try again."
_STREAM_POLL_SEC = 0.05
_BROWSER_START_RETRY_DELAYS = (1, 2)

session_lock = asyncio.Lock()


@dataclass
class Run:
    session_id: str | None
    prompt: str
    proc: asyncio.subprocess.Process
    master_fd: int
    stream_log_path: str
    stream_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    exit_code: int | None = None
    output: str = ""
    error: str | None = None
    is_aborted: bool = False
    canonical_start_seq: int = 0
    stream_snapshot: dict | None = None
    stream_complete: bool = False
    stream_queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=256))
    stream_finished: asyncio.Event = field(default_factory=asyncio.Event)
    stream_has_final_message: bool = False

    @property
    def running(self) -> bool:
        return self.finished_at is None


_RUN_HISTORY_PER_SESSION = 16
_RUN_HISTORY_SESSIONS = 4096


class _RunRegistry(dict[str, Run]):
    """Keep the current runs and a bounded history of displaced ownership intervals."""

    def __init__(self) -> None:
        super().__init__()
        self._history: OrderedDict[str, deque[tuple[float, float]]] = OrderedDict()

    def __setitem__(self, session_id: str, run: Run) -> None:
        previous = self.get(session_id)
        if previous is not None and previous is not run and previous.finished_at is not None:
            history = self._history.get(session_id)
            if history is None:
                history = self._history[session_id] = deque(maxlen=_RUN_HISTORY_PER_SESSION)
            history.append((previous.started_at, previous.finished_at))
            self._history.move_to_end(session_id)
            if len(self._history) > _RUN_HISTORY_SESSIONS:
                self._history.popitem(last=False)
        super().__setitem__(session_id, run)

    def intervals(self, session_id: str) -> tuple[tuple[float, float | None], ...]:
        current = self.get(session_id)
        history = tuple(self._history.get(session_id, ()))
        return (*history, (current.started_at, current.finished_at)) if current else history

    def forget(self, session_id: str) -> None:
        self.pop(session_id, None)
        self._history.pop(session_id, None)

    def clear(self) -> None:
        super().clear()
        self._history.clear()


_runs = _RunRegistry()
_orphans: list[Run] = []            # session_id 미확정 상태의 실행


def get_run(session_id: str) -> Run | None:
    return _runs.get(session_id)


def run_intervals(session_id: str) -> tuple[tuple[float, float | None], ...]:
    """Return recent relay ownership intervals, including the current run."""
    return _runs.intervals(session_id)


def running_ids() -> list[str]:
    return [sid for sid, r in _runs.items() if r.running]


def _open_pty() -> tuple[int, int]:
    master, slave = pty.openpty()
    # TUI 가 좁은 폭으로 줄바꿈하지 않도록 넉넉히
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 200, 0, 0))
    except OSError:
        pass
    return master, slave


async def _drain(run: Run) -> None:
    """PTY master 를 끝까지 읽어 최종 답변을 모은다."""
    loop = asyncio.get_running_loop()
    chunks: list[bytes] = []
    fd = run.master_fd

    def _read() -> bytes | None:
        try:
            return os.read(fd, 65536)
        except OSError:
            return None

    while True:
        data = await loop.run_in_executor(None, _read)
        if not data:
            break
        chunks.append(data)
    raw = b"".join(chunks).decode("utf-8", "replace")
    run.output = _strip_ansi(raw).strip()
    try:
        os.close(fd)
    except OSError:
        pass
    run.exit_code = await run.proc.wait()
    run.finished_at = time.time()
    if run.exit_code:
        run.error = safe_run_error(run.output)
        log.error("run failed session=%s exit=%s output=%s",
                  run.session_id, run.exit_code, run.output)
    log.info("run finished session=%s exit=%s len=%d",
             run.session_id, run.exit_code, len(run.output))


def safe_run_error(error: object = None) -> str:
    detail = _strip_ansi(str(error or "")).lower()
    if detail == BROWSER_DISCONNECTED_MESSAGE.lower():
        return BROWSER_DISCONNECTED_MESSAGE
    if detail == RUN_FAILED_MESSAGE.lower():
        return RUN_FAILED_MESSAGE
    if (("browser profile" in detail or "chrome extension" in detail) and
            ("not connected" in detail or "disconnected" in detail)):
        return BROWSER_DISCONNECTED_MESSAGE
    return RUN_FAILED_MESSAGE


def _assistant_text(message: object) -> str:
    if not isinstance(message, dict):
        return ""
    return "".join(
        block.get("text", "")
        for block in message.get("content") or []
        if isinstance(block, dict) and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    )


def _publish_stream(run: Run, snapshot: dict) -> None:
    run.stream_snapshot = snapshot
    while run.stream_queue.full():
        try:
            run.stream_queue.get_nowait()
        except asyncio.QueueEmpty:
            break
    run.stream_queue.put_nowait(snapshot)


_TOOL_TEXT_KEYS = (
    "title", "command", "path", "file_path", "query", "url",
    "description", "action", "session_id",
)
_THINKING_LIMIT = 12_000


def _live_diff(name: str, args: dict) -> dict | None:
    """Summarize a replacement or new file, with a bounded unified preview."""
    path = args.get("path") or args.get("file_path")
    if name not in ("edit_file", "write_file") or not isinstance(path, str) or not path:
        return None
    old = args.get("old_string", "") if name == "edit_file" else ""
    new = args.get("new_string") if name == "edit_file" else args.get("content")
    if not isinstance(old, str) or not isinstance(new, str):
        return None
    removed = old.count("\n") + int(bool(old) and not old.endswith("\n"))
    added = new.count("\n") + int(bool(new) and not new.endswith("\n"))
    lines = [f"--- {path[:300]}", f"+++ {path[:300]}", f"@@ -{int(bool(removed))},{removed} +{int(bool(added))},{added} @@"]
    lines.extend("-" + line for line in old[:1000].splitlines()[:12])
    lines.extend("+" + line for line in new[:1000].splitlines()[:12])
    if max(len(old), len(new)) > 1000 or max(added, removed) > 12:
        lines.append("…")
    return {"path": path[:500], "added": added, "removed": removed, "preview": "\n".join(lines)}


def _live_tool_args(args: dict) -> dict:
    """Only keep bounded display fields from a tool invocation."""
    preview = {key: args[key][:500] for key in _TOOL_TEXT_KEYS if isinstance(args.get(key), str)}
    if isinstance(args.get("queries"), list):
        preview["queries"] = [query[:180] for query in args["queries"][:6] if isinstance(query, str)]
    return preview


def _tool_error(result: object) -> str:
    """Read the first displayable error line without forwarding the tool result."""
    if isinstance(result, dict):
        result = result.get("content") or result.get("error") or result.get("message")
    parts = result if isinstance(result, list) else [result]
    for part in parts:
        value = part.get("text") if isinstance(part, dict) else part
        if isinstance(value, str):
            for line in _strip_ansi(value[:4096]).splitlines():
                if line.strip():
                    return line.strip()[:200]
    return ""


class _StreamState:
    """Retain activity across the assistant messages that make up a CLI run."""

    def __init__(self, run: Run):
        self.run = run
        self.index = 0
        self.current: dict = {}
        self.phases: list[str] = []
        self.phase_positions: dict[int, int] = {}
        self.phase_index = 0
        self.tools: dict[str, dict] = {}
        self.todos: list[dict] | None = None

    def _identity(self, message: dict) -> None:
        if isinstance(message.get("timestamp"), (int, float)):
            self.current["messageTs"] = message["timestamp"]
        if isinstance(message.get("responseId"), str):
            self.current["responseId"] = message["responseId"]

    def _start(self, message: dict) -> None:
        self.index += 1
        self.current = {
            "runId": self.run.stream_id,
            "streamId": f"{self.run.stream_id}:{self.index}",
            "revision": 0,
            "text": "",
            "done": False,
        }
        self.phase_positions.clear()
        self.phase_index = 0
        self._identity(message)

    def _publish(self) -> None:
        self.current["revision"] += 1
        snapshot = dict(self.current)
        if len(self.phases) == 1 and self.phases[0]:
            snapshot["thinking"] = self.phases[0]
        elif self.phases:
            snapshot["thinkingPhases"] = list(self.phases)
        if self.tools:
            snapshot["tools"] = list(self.tools.values())
        if self.todos is not None:
            snapshot["todos"] = self.todos
        _publish_stream(self.run, snapshot)

    def _thinking(self, index: int, text: str, append: bool = False) -> bool:
        position = self.phase_positions.get(index)
        if position is None:
            self.phase_positions[index] = len(self.phases)
            self.phases.append(text[:_THINKING_LIMIT])
            return True
        previous = self.phases[position]
        remaining = _THINKING_LIMIT - len(previous)
        next_text = previous + text[:remaining] if append else text[:_THINKING_LIMIT]
        if next_text == previous:
            return False
        self.phases[position] = next_text
        return True

    def _tool(self, tool_id: object, name: object, args: object,
              status: str | None = None, error: str = "") -> bool:
        if not isinstance(tool_id, str) or not tool_id:
            return False
        previous = self.tools.get(tool_id, {})
        entry = {"id": tool_id, "name": "", "status": "running", **previous}
        if isinstance(name, str) and name:
            entry["name"] = name[:120]
        if isinstance(args, dict):
            entry["args"] = {**entry.get("args", {}), **_live_tool_args(args)}
            diff = _live_diff(entry["name"], args)
            if diff is not None:
                entry["diff"] = diff
            todos = args.get("todos")
            if entry["name"] == "write_todos" and isinstance(todos, list):
                self.todos = [
                    {"content": item["content"][:300], "status": item["status"][:40]}
                    for item in todos[:100] if isinstance(item, dict)
                    and isinstance(item.get("content"), str) and isinstance(item.get("status"), str)
                ]
        if status:
            entry["status"] = status
        if error:
            entry["errorText"] = error
        self.tools[tool_id] = entry
        return True

    def _update(self, update: dict) -> bool:
        kind = update.get("type")
        delta = update.get("delta")
        if kind == "text_delta" and isinstance(delta, str) and delta:
            self.current["text"] += delta
            return True
        index = update.get("contentIndex")
        if kind in ("thinking_start", "thinking_delta", "thinking_end"):
            if not isinstance(index, int):
                if kind == "thinking_start" and self.phase_index in self.phase_positions:
                    self.phase_index += 1
                index = self.phase_index
            self.phase_index = index
            value = delta if kind == "thinking_delta" else update.get("content")
            if isinstance(value, str) and value:
                return self._thinking(index, value, kind == "thinking_delta")
            return kind == "thinking_start" and self._thinking(index, "", append=True)
        if kind in ("toolcall_start", "toolcall_end"):
            tool = update.get("toolCall")
            if not isinstance(tool, dict):
                partial = update.get("partial")
                blocks = partial.get("content") if isinstance(partial, dict) else None
                if isinstance(blocks, list) and isinstance(index, int) and 0 <= index < len(blocks):
                    tool = blocks[index]
            if isinstance(tool, dict):
                return self._tool(tool.get("id"), tool.get("name"), tool.get("arguments", tool.get("args")))
        return False

    def _end(self, message: dict) -> None:
        self._identity(message)
        self.current["text"] = _assistant_text(message) or self.current["text"]
        stop = message.get("stopReason")
        if isinstance(stop, str):
            error = message.get("errorMessage")
            if stop == "error" and isinstance(error, str) and re.search(r"\b(?:aborted|stopped)\b", error, re.I):
                stop = "aborted"
            self.current["stopReason"] = stop
        blocks = message.get("content")
        if isinstance(blocks, list):
            canonical_phases: dict[int, str] = {}
            for index, block in enumerate(blocks):
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "thinking":
                    value = block.get("thinking", block.get("text"))
                    position = self.phase_positions.get(index)
                    if not isinstance(value, str) or not value:
                        value = self.phases[position] if position is not None else ""
                    canonical_phases[index] = value[:_THINKING_LIMIT]
                if block.get("type") == "toolCall":
                    self._tool(block.get("id"), block.get("name"), block.get("arguments", block.get("args")))
            if canonical_phases:
                start = len(self.phases) - len(self.phase_positions)
                self.phases[start:] = canonical_phases.values()
                self.phase_positions = {index: start + position for position, index in enumerate(canonical_phases)}
        self.current["done"] = stop in ("aborted", "error") or (bool(self.current["text"]) and stop != "toolUse")

    def consume(self, event: dict) -> None:
        """Apply one raw event and publish an independent snapshot when it changes."""
        kind = event.get("type")
        message = event.get("message")
        if kind in ("message_start", "message_end"):
            if not isinstance(message, dict) or message.get("role") != "assistant":
                return
            if kind == "message_start" or not self.current:
                self._start(message)
            if kind == "message_end":
                self._end(message)
        elif kind == "message_update":
            update = event.get("assistantMessageEvent")
            if not self.current or not isinstance(update, dict) or not self._update(update):
                return
        elif kind in ("tool_execution_start", "tool_execution_end"):
            if not self.current:
                self._start({})
            status = None
            if kind == "tool_execution_end":
                status = "error" if event.get("isError") else "done"
            if not self._tool(event.get("toolCallId"), event.get("toolName"), event.get("args"),
                              status, _tool_error(event.get("result")) if status == "error" else ""):
                return
            if self.current.get("stopReason") not in ("aborted", "error"):
                self.current["done"] = False
        else:
            return
        self._publish()

    def finish(self) -> None:
        """Settle a partial message when the CLI exits without a final event."""
        if not self.current:
            if not self.run.is_aborted:
                return
            self._start({})
        if self.run.is_aborted:
            self.current["stopReason"] = "aborted"
        elif self.current["done"] or not (self.current["text"] or self.tools or self.phases):
            return
        self.current["done"] = True
        self._publish()


async def _tail_stream_log(run: Run) -> None:
    """Read the CLI raw-event dump and publish a live assistant timeline."""
    offset, buf = 0, b""
    state = _StreamState(run)
    stable_after_finish = 0
    try:
        while run.running or stable_after_finish < 3:
            changed = False
            try:
                size = os.path.getsize(run.stream_log_path)
                if size < offset:
                    offset, buf = 0, b""
                if size > offset or (not run.running and buf):
                    if size > offset:
                        with open(run.stream_log_path, "rb") as fh:
                            fh.seek(offset)
                            chunk = fh.read(size - offset)
                        offset = size
                    else:
                        chunk = b"\n"
                    buf += chunk
                    changed = True
                    *lines, buf = buf.split(b"\n")
                    for raw in lines:
                        try:
                            event = json.loads(raw)
                        except (json.JSONDecodeError, UnicodeDecodeError):
                            continue
                        if isinstance(event, dict):
                            state.consume(event)
            except OSError:
                pass
            if run.running:
                await asyncio.sleep(_STREAM_POLL_SEC)
                continue
            stable_after_finish = 0 if changed else stable_after_finish + 1
            await asyncio.sleep(_STREAM_POLL_SEC)
        snapshot = run.stream_snapshot
        run.stream_has_final_message = bool(
            snapshot and snapshot.get("done") and snapshot.get("stopReason") not in ("aborted", "error")
        )
        state.finish()
    finally:
        run.stream_complete = True
        run.stream_finished.set()
        _remove_stream_log(run.stream_log_path)


async def stream_events(run: Run):
    while not run.stream_complete or not run.stream_queue.empty():
        try:
            yield await asyncio.wait_for(run.stream_queue.get(), timeout=0.2)
        except TimeoutError:
            continue


def _strip_ansi(s: str) -> str:
    import re
    s = re.sub(r"\x1b\][^\x07\x1b]*(\x07|\x1b\\)", "", s)
    s = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", s)
    s = re.sub(r"\x1b[=>()][A-Za-z0-9]?", "", s)
    return s.replace("\r\n", "\n").replace("\r", "\n")


async def _spawn(args: list[str]) -> tuple[asyncio.subprocess.Process, int]:
    master, slave = _open_pty()
    env = dict(os.environ)
    env["TERM"] = "xterm-256color"
    try:
        proc = await asyncio.create_subprocess_exec(
            config.ASIDE_BIN, *args,
            stdin=slave, stdout=slave, stderr=slave,
            env=env, start_new_session=True,
        )
    except BaseException:
        os.close(master)
        raise
    finally:
        os.close(slave)
    return proc, master


def _stream_log() -> str:
    fd, path = tempfile.mkstemp(prefix="aside-relay-stream-", suffix=".jsonl")
    os.close(fd)
    return path


def _remove_stream_log(path: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError:
        log.exception("stream log deletion failed path=%s", path)


def _account_args() -> list[str]:
    return ["--account", config.ASIDE_ACCOUNT] if config.ASIDE_ACCOUNT else []


def _exec_opts(*, model: str | None = None, effort: str | None = None,
               speed: str | None = None, provider: str | None = None,
               permission: str | None = None, host: str | None = None) -> list[str]:
    """`aside exec` 전용 옵션. resume/stop 은 이걸 못 받는다."""
    args = _account_args()
    if host:
        args += ["--host", host]
    if model:
        args += ["-m", model]
    if provider:
        args += ["-p", provider]
    if speed:
        args += ["-s", speed]
    if effort:
        args += ["--effort", effort]
    if permission:
        args += ["--permission", permission]
    return args


async def list_session_ids() -> list[str]:
    """`aside session list` 의 id 목록(최신순). 실패하면 빈 리스트."""
    try:
        return [s["id"] for s in await sessions.live_sessions()]
    except Exception:
        log.warning("session list failed", exc_info=True)
        return []


def _newest_real_dir(names: set[str]) -> str | None:
    """디렉토리 fallback. messages.jsonl 이 있는 것만 진짜 세션으로 친다.

    데몬이 5~6초마다 빈 세션 디렉토리를 만들어 두는 게 관측된다(2026-09-09).
    빈 껍데기를 잡으면 존재하지 않는 세션 id 를 물게 되므로 반드시 걸러야 한다.
    """
    real = [n for n in names
            if "_" in n and (config.SESSIONS_DIR / n / "messages.jsonl").exists()]
    if not real:
        return None
    return max(real, key=lambda n: (config.SESSIONS_DIR / n).stat().st_mtime)


async def start_run(prompt: str, *, model: str | None = None, effort: str | None = None,
                    speed: str | None = None, provider: str | None = None,
                    permission: str | None = None, host: str | None = None,
                    incognito: bool = False, project_id: str | None = None) -> Run:
    if incognito or project_id is not None:
        return await _start_native_run(
            prompt, model=model, effort=effort, speed=speed, provider=provider,
            permission=permission, host=host, incognito=incognito, project_id=project_id,
        )
    options = dict(model=model, effort=effort, speed=speed, provider=provider,
                   permission=permission, host=host)
    async with session_lock:
        run = await _start_run(prompt, **options)
        if host not in (None, "local") or not _can_recover_browser_start(run):
            return run
        if not await _reopen_browser_profile():
            return run
        for delay in _BROWSER_START_RETRY_DELAYS:
            await asyncio.sleep(delay)
            log.info("retrying conversation start after reopening browser profile")
            run = await _start_run(prompt, **options)
            if not _can_recover_browser_start(run):
                break
        return run


async def _start_native_run(prompt: str, *, model: str | None, effort: str | None,
                            speed: str | None, provider: str | None,
                            permission: str | None, host: str | None,
                            incognito: bool, project_id: str | None) -> Run:
    if host not in (None, "local"):
        raise ValueError("Incognito and project conversations can only start on the local host")
    model_config, permission_mode, browser_binding = await asyncio.gather(
        _native_model(model=model, effort=effort, speed=speed, provider=provider),
        _native_permission(permission),
        _browser_binding_with_recovery(),
    )
    created = await daemon.call("sessions.create", {
        "accountId": ACCOUNT_ID,
        "projectId": project_id,
        "browserBinding": browser_binding,
        "model": model_config,
        "permissionMode": permission_mode,
        "runtimeConfig": {
            "memoryExtractionDisabled": False,
            "proactiveMode": False,
            "finalConfirm": False,
            "workingDirs": [],
        },
        "incognito": incognito,
    }, mutation=True)
    session_id = created.get("id") if isinstance(created, dict) else None
    if not isinstance(session_id, str) or not session_id:
        raise RuntimeError("Aside did not return a conversation id")
    try:
        return await _resume_run(session_id, prompt)
    except (Exception, asyncio.CancelledError):
        try:
            await daemon.call("sessions.delete", {
                "accountId": ACCOUNT_ID,
                "sessionId": session_id,
            }, mutation=True)
        except Exception:
            log.warning("empty native conversation cleanup failed session=%s",
                        session_id, exc_info=True)
        raise


async def _native_model(*, model: str | None, effort: str | None,
                        speed: str | None, provider: str | None) -> dict:
    current, available = await asyncio.gather(
        daemon.call("settings.get", {"accountId": ACCOUNT_ID, "key": "defaultModel"}),
        daemon.call("models.listAvailable", {"accountId": ACCOUNT_ID}),
    )
    if not isinstance(current, dict) or not isinstance(available, list):
        raise RuntimeError("Aside model settings are unavailable")
    selected_provider = provider
    selected_model = model
    if model and "/" in model:
        selected_provider, selected_model = model.split("/", 1)
    selected_provider = selected_provider or current.get("provider")
    selected_model = selected_model or current.get("modelId")
    selected = next((value for value in available
                     if isinstance(value, dict) and value.get("provider") == selected_provider
                     and value.get("id") == selected_model), None)
    if selected is None:
        raise ValueError("The selected model is not available")
    levels = selected.get("availableThinkingLevels")
    if not isinstance(levels, list) or not all(isinstance(value, str) for value in levels):
        raise RuntimeError("Aside returned invalid model capabilities")
    thinking_level = effort or current.get("thinkingLevel")
    if thinking_level not in levels:
        raise ValueError("The selected reasoning effort is not available for this model")
    supports_fast = selected.get("supportsFastMode") is True
    if speed not in (None, "default", "fast"):
        raise ValueError("The selected model speed is invalid")
    fast_mode = speed == "fast" if speed is not None else model_to_client(current)["fastMode"]
    return model_to_daemon({
        "provider": selected_provider,
        "modelId": selected_model,
        "thinkingLevel": thinking_level,
        "fastMode": fast_mode and supports_fast,
    })


async def _native_permission(permission: str | None) -> str:
    if permission in ("ask", "guard"):
        return "guard"
    if permission == "full-access":
        return permission
    if permission is not None:
        raise ValueError("The selected access permission is invalid")
    current = await daemon.call("settings.get", {
        "accountId": ACCOUNT_ID,
        "key": "defaultPermissionMode",
    })
    if current not in ("guard", "full-access"):
        raise RuntimeError("Aside permission settings are unavailable")
    return current


async def _current_browser_binding() -> dict:
    resolver = await daemon.call("cli.replStart", {"accountId": ACCOUNT_ID}, mutation=True)
    resolver_id = resolver.get("id") if isinstance(resolver, dict) else None
    if not isinstance(resolver_id, str):
        raise ConnectionError("Aside browser binding is unavailable")
    try:
        value = await daemon.call("cli.replRun", {
            "accountId": ACCOUNT_ID,
            "id": resolver_id,
            "code": "console.log(JSON.stringify(aside.sessions.current().id));",
        }, mutation=True)
        content = value.get("content") if isinstance(value, dict) else None
        text = next((block.get("text") for block in content or []
                     if isinstance(block, dict) and isinstance(block.get("text"), str)), None)
        session_id = json.loads(text) if isinstance(text, str) else None
        if not isinstance(session_id, str):
            raise ConnectionError("Aside browser binding is unavailable")
        current = await daemon.call("sessions.get", {
            "accountId": ACCOUNT_ID,
            "sessionId": session_id,
        })
        binding = current.get("browserBinding") if isinstance(current, dict) else None
        if not isinstance(binding, dict):
            raise ConnectionError("Aside browser binding is unavailable")
        return binding
    finally:
        await daemon.call("cli.replClose", {
            "accountId": ACCOUNT_ID,
            "id": resolver_id,
        }, mutation=True)


async def _browser_binding_with_recovery() -> dict:
    try:
        return await _current_browser_binding()
    except Exception:
        log.warning("native conversation browser binding unavailable", exc_info=True)
    if not await _reopen_browser_profile():
        raise ConnectionError(BROWSER_DISCONNECTED_MESSAGE) from None
    for delay in _BROWSER_START_RETRY_DELAYS:
        await asyncio.sleep(delay)
        try:
            return await _current_browser_binding()
        except Exception:
            log.warning("native conversation browser binding retry failed", exc_info=True)
    raise ConnectionError(BROWSER_DISCONNECTED_MESSAGE) from None


def _can_recover_browser_start(run: Run) -> bool:
    if run.session_id or run.running or not run.exit_code or run.stream_snapshot:
        return False
    detail = "\n".join(line for line in _strip_ansi(run.output).lower().splitlines()
                       if not line.startswith("aside cli ")).strip()
    return ((detail.startswith("aside browser profile for account ") and
             "is not connected to the daemon." in detail) or
            detail == "chrome extension not connected for the requested browser profile" or
            detail.startswith("no browser window is open for account ") or
            (detail.startswith("aside browser reports ") and
             "tabs may be parked in a background window after a profile switch" in detail))


async def _reopen_browser_profile() -> bool:
    try:
        registry = json.loads((Path.home() / ".aside/accounts.json").read_text())
        if not isinstance(registry, dict):
            return False
        account = config.ASIDE_ACCOUNT
        account_id = int(account.removeprefix("u")) if account else registry["currentAccountId"]
        profile_bindings = registry.get("profileAccountBindings", {})
        if not isinstance(profile_bindings, dict):
            return False
        bindings = [binding for binding in profile_bindings.values()
                    if isinstance(binding, dict) and binding.get("accountId") == account_id]
        if len(bindings) != 1:
            return False
        profile_path = Path(bindings[0]["profilePath"])
        if not profile_path.is_absolute() or not profile_path.is_dir():
            return False
        preferences = json.loads((profile_path / "Preferences").read_text())
        if not isinstance(preferences, dict):
            return False
        aside = preferences.get("aside", {})
        if not isinstance(aside, dict) or aside.get("profile_id") != bindings[0]["profileId"]:
            return False
        proc = await asyncio.create_subprocess_exec(
            "/usr/bin/open", "-g", "-n", "-a", "Aside", "--args",
            f"--user-data-dir={profile_path.parent}",
            f"--profile-directory={profile_path.name}", "chrome://newtab/",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        return await proc.wait() == 0
    except (OSError, ValueError, KeyError, TypeError):
        log.warning("could not reopen the account's existing browser profile", exc_info=True)
        return False


async def _start_run(prompt: str, *, model: str | None = None, effort: str | None = None,
                     speed: str | None = None, provider: str | None = None,
                     permission: str | None = None, host: str | None = None) -> Run:
    """새 세션 실행. 세션 id 가 확정될 때까지 기다렸다가 Run 을 돌려준다.

    id 확정은 `aside session list` 의 diff 가 1순위다. 디렉토리 diff 는 데몬이
    5~6 초마다 만드는 빈 세션 디렉토리 때문에 단독으로는 못 믿는다.
    """
    before_ids = set(await list_session_ids())
    before_dirs = sessions.snapshot_dirs()
    stream_log_path = _stream_log()
    args = ["--log-dump", stream_log_path, "exec",
            *_exec_opts(model=model, effort=effort, speed=speed,
                        provider=provider, permission=permission, host=host), prompt]
    try:
        proc, master = await _spawn(args)
    except (Exception, asyncio.CancelledError):
        _remove_stream_log(stream_log_path)
        raise
    run = Run(session_id=None, prompt=prompt, proc=proc, master_fd=master,
              stream_log_path=stream_log_path)
    _orphans.append(run)
    asyncio.create_task(_drain(run))
    asyncio.create_task(_tail_stream_log(run))

    loop = asyncio.get_running_loop()
    deadline = loop.time() + config.RUN_SESSION_DETECT_SEC
    sid = None
    while loop.time() < deadline:
        await asyncio.sleep(0.5)
        if not run.running and run.exit_code:
            break
        for cand in await list_session_ids():      # 최신순
            if cand not in before_ids:
                sid = cand
                break
        if sid:
            break
        new_dirs = sessions.snapshot_dirs() - before_dirs
        hit = _newest_real_dir(new_dirs) if new_dirs else None
        if hit:
            sid = hit.split("_", 1)[1]
            log.info("session id resolved by dir fallback: %s", sid)
            break
        if not run.running:
            break

    if sid:
        run.session_id = sid
        # exec 세션은 ephemeral=1 로 태어나 데몬 재시작 때 퍼지된다.
        # 태어나자마자 영속화해 두면 재시작 후에도 이어쓰기가 된다.
        try:
            import daemondb
            await asyncio.to_thread(daemondb.persist, sid)
        except Exception:
            pass
        sessions._reindex()
        _orphans.remove(run)
        _runs[sid] = run
        log.info("run started session=%s", sid)
        return run

    if run in _orphans:
        _orphans.remove(run)
    run.error = run.error or safe_run_error(run.output)
    log.error("conversation start failed · exit=%s output=%s", run.exit_code, run.output)
    return run


async def continue_run(session_id: str, prompt: str) -> Run:
    """Resume a conversation with its existing model and permission settings."""
    return await _resume_run(session_id, prompt)


async def resume_queue(session_id: str) -> Run:
    """Resume an interrupted native queue without adding another user message."""
    return await _resume_run(session_id, None)


async def _resume_run(session_id: str, prompt: str | None) -> Run:
    async with session_lock:
        import daemondb
        has_native_session = await asyncio.to_thread(daemondb.has_row, session_id)
        if sessions.session_dir(session_id) is None and has_native_session is not True:
            raise FileNotFoundError(SESSION_NOT_FOUND_MESSAGE)
        existing = _runs.get(session_id)
        if existing and existing.running:
            raise FileExistsError(RUN_ALREADY_RUNNING_MESSAGE)
        stream_log_path = _stream_log()
        args = ["--log-dump", stream_log_path,
                "session", "resume", *_account_args(), "--", session_id]
        if prompt is not None:
            args.append(prompt)
        try:
            await repair_browser_binding(session_id)
            messages, _offset = await sessions.load_messages(session_id)
            next_seq = messages[-1]["seq"] + 1 if messages else 0
            proc, master = await _spawn(args)
        except (Exception, asyncio.CancelledError):
            _remove_stream_log(stream_log_path)
            raise
        run = Run(session_id=session_id, prompt=prompt or "", proc=proc, master_fd=master,
                  stream_log_path=stream_log_path, canonical_start_seq=next_seq)
        _runs[session_id] = run
        asyncio.create_task(_drain(run))
        asyncio.create_task(_tail_stream_log(run))
    log.info("run continued session=%s", session_id)
    return run


async def abort(session_id: str) -> bool:
    """세션을 실제로 중단한다.

    2026-08-24 실측 당시엔 로컬 CLI 프로세스를 죽여도 데몬 쪽 에이전트 루프가 살아 있어서
    진짜 중단은 앱 UI 에서만 가능했다. 지금 CLI 에는 `aside session stop <id>` 가 있고
    데몬에 중단을 시킨다 → 그걸 먼저 부르고, 그 다음 붙어 있던 로컬 PTY 클라이언트를 정리한다.
    stop 은 이미 끝난 세션에도 안전하다(상태 문자열만 찍고 exit 0).
    """
    async with session_lock:
        run = _runs.get(session_id)
        was_running = bool(run and run.running)
        stopped = await stop_session(session_id)

        run = _runs.get(session_id)
        is_terminated = False
        if stopped and run and run.running:
            try:
                os.killpg(os.getpgid(run.proc.pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                try:
                    run.proc.terminate()
                except ProcessLookupError:
                    pass
                else:
                    is_terminated = True
            else:
                is_terminated = True
        if was_running and run and stopped:
            run.is_aborted = True
        if is_terminated:
            log.info("local run client terminated session=%s", session_id)
        return stopped


async def stop_session(session_id: str) -> bool:
    """`aside session stop` 로 데몬 쪽 에이전트를 멈춘다."""
    try:
        proc = await asyncio.create_subprocess_exec(
            config.ASIDE_BIN, "session", "stop", *_account_args(), "--", session_id,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await _communicate(proc, timeout=15)
    except Exception:
        log.warning("session stop failed session=%s", session_id, exc_info=True)
        return False
    text = _strip_ansi(out.decode("utf-8", "replace")).strip()
    log.info("session stop session=%s rc=%s out=%s", session_id, proc.returncode, text[:120])
    return proc.returncode == 0


async def delete_session(session_id: str) -> bool:
    directory = sessions.session_dir(session_id)
    if directory is None or directory.resolve().parent != config.SESSIONS_DIR.resolve():
        return False
    proc = await asyncio.create_subprocess_exec(
        config.ASIDE_BIN, "session", "delete", "--yes", *_account_args(), "--", session_id,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await _communicate(proc, timeout=30)
    text = _strip_ansi(out.decode("utf-8", "replace")).strip()
    log.info("session delete session=%s rc=%s out=%s", session_id, proc.returncode, text[:120])
    if proc.returncode != 0 and text != "Session not found":
        return False
    try:
        await asyncio.to_thread(shutil.rmtree, directory)
    except FileNotFoundError:
        pass
    except OSError:
        log.exception("session files deletion failed session=%s", session_id)
        return False
    _runs.forget(session_id)
    sessions.invalidate_index()
    return True


async def _communicate(proc: asyncio.subprocess.Process, *, timeout: float) -> tuple[bytes, bytes | None]:
    try:
        return await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (TimeoutError, asyncio.CancelledError):
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.communicate()
        raise


async def steer(session_id: str, prompt: str) -> bool:
    """진행 중인 스텝을 끊고 새 지시를 넣는다 (`aside session steer`)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            config.ASIDE_BIN, "session", "steer", *_account_args(), "--", session_id, prompt,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await _communicate(proc, timeout=15)
    except Exception:
        log.warning("session steer failed session=%s", session_id, exc_info=True)
        return False
    log.info("session steer session=%s rc=%s out=%s", session_id, proc.returncode,
             _strip_ansi(out.decode("utf-8", "replace")).strip()[:120])
    return proc.returncode == 0


async def queue(session_id: str, prompt: str) -> bool:
    """Add a prompt to Aside's native queuedMessages list."""
    try:
        proc = await asyncio.create_subprocess_exec(
            config.ASIDE_BIN, "session", "queue", *_account_args(), "--", session_id, prompt,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await _communicate(proc, timeout=15)
    except Exception:
        log.warning("session queue failed session=%s", session_id, exc_info=True)
        return False
    log.info("session queue session=%s rc=%s out=%s", session_id, proc.returncode,
             _strip_ansi(out.decode("utf-8", "replace")).strip()[:120])
    return proc.returncode == 0
