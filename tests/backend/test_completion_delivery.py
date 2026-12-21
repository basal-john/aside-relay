"""Exercise final transcript delivery through the WebSocket route with isolated transcripts."""
import asyncio
import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from tests.backend import support

import server


SESSION_ID = support.SESSION_ID
OTHER_SESSION_ID = "TEST_SESSION-00000002"


class RelaySocket:
    """Exchange ASGI frames with the real WebSocket route without opening a port."""

    def __init__(self, test, before_send=None):
        self.test = test
        self.before_send = before_send
        self.incoming = asyncio.Queue()
        self.outgoing = asyncio.Queue()

    @asynccontextmanager
    async def connect(self):
        scope = {
            "type": "websocket", "asgi": {"version": "3.0"}, "scheme": "ws",
            "path": "/ws", "root_path": "", "query_string": b"",
            "headers": [(b"authorization", f"Bearer {support.TEST_TOKEN}".encode())],
        }
        await self.incoming.put({"type": "websocket.connect"})
        task = asyncio.create_task(server.app(scope, self.incoming.get, self.send))
        try:
            accepted = await asyncio.wait_for(self.outgoing.get(), timeout=2)
            self.test.assertEqual(accepted["type"], "websocket.accept")
            self.test.assertEqual((await self.next_event())["op"], "hello")
            yield self
        finally:
            await self.incoming.put({"type": "websocket.disconnect", "code": 1000})
            await asyncio.wait_for(task, timeout=2)

    async def send(self, frame):
        if self.before_send and frame["type"] == "websocket.send":
            await self.before_send(json.loads(frame["text"]))
        await self.outgoing.put(frame)

    async def next_event(self):
        frame = await asyncio.wait_for(self.outgoing.get(), timeout=2)
        self.test.assertEqual(frame["type"], "websocket.send")
        return json.loads(frame["text"])

    async def subscribe(self, session_id):
        await self.incoming.put({"type": "websocket.receive", "text": json.dumps({
            "op": "sub", "sessionId": session_id,
        })})
        self.test.assertEqual(await self.next_event(), {
            "op": "sub.ok", "sessionId": session_id, "requestId": None,
        })

    async def completion_events(self, session_id):
        events = []
        async with asyncio.timeout(2):
            while True:
                event = await self.next_event()
                if event.get("sessionId") == session_id and event["op"] in ("msg", "run.done"):
                    events.append(event)
                    if event["op"] == "run.done":
                        return events


class CompletionDeliveryTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.hub = server.Hub()
        self.entries = {SESSION_ID: [], OTHER_SESSION_ID: []}
        self.reads = {session_id: asyncio.Queue() for session_id in self.entries}
        for session_id in self.entries:
            (self.root / session_id).mkdir()
        self.enterContext(patch.object(server, "hub", self.hub))
        self.enterContext(patch.object(server.sessions, "session_dir", side_effect=lambda sid: self.root / sid))
        self.ntfy = self.enterContext(patch.object(server, "push_ntfy", new_callable=AsyncMock))
        self.answer = self.enterContext(patch.object(self.hub, "_push_answer", new_callable=AsyncMock))

        async def read_transcript(method, payload):
            self.assertEqual(method, "sessions.messages")
            session_id = payload["sessionId"]
            entries = self.entries[session_id][:]
            self.reads[session_id].put_nowait(len(entries))
            return entries

        self.native_call.side_effect = read_transcript

    async def next_read(self, session_id=SESSION_ID):
        return await asyncio.wait_for(self.reads[session_id].get(), timeout=2)

    def make_run(self, session_id=SESSION_ID, *, legacy=False, start_seq=0, stop="stop",
                 raw_event="message_end"):
        path = self.root / session_id / "stream.jsonl"
        run = server.runner.Run(
            session_id=session_id, prompt="Fixture prompt", proc=SimpleNamespace(), master_fd=-1,
            stream_log_path=str(path), canonical_start_seq=start_seq,
        )
        message = {
            "role": "assistant", "timestamp": round(time.time() * 1000), "stopReason": stop,
            "content": [{"type": "text", "text": "Fixture answer"}],
        }
        if not legacy:
            message["responseId"] = "fixture-response"
        path.write_text(json.dumps({"type": raw_event, "message": message}) + "\n")
        return run, message

    async def finish(self, run, *, exit_code=0, aborted=False):
        run.exit_code = exit_code
        run.is_aborted = aborted
        run.finished_at = time.time()
        raw_tail = asyncio.create_task(server.runner._tail_stream_log(run))
        self.addAsyncCleanup(raw_tail.cancel)
        self.hub.monitor_run(run)
        return time.monotonic()

    def assert_completion(self, events, run, *, messages=()):
        self.assertEqual([event["op"] for event in events], ["msg"] * len(messages) + ["run.done"])
        self.assertEqual([event["message"] for event in events[:-1]], list(messages))
        self.assertEqual(events[-1]["runId"], run.stream_id)
        self.assertEqual(events[-1]["exitCode"], run.exit_code)
        self.assertEqual(events[-1]["aborted"], run.is_aborted)

    async def completion_case(self, case):
        """Return elapsed exit-to-completion time for the regression and the baseline measurement."""
        legacy = case in ("legacy", "already sent", "partial")
        late = case == "late"
        missing = case == "missing"
        partial = case == "partial"
        transcript = self.root / SESSION_ID / "messages.jsonl"
        if legacy:
            transcript.touch()

        async with RelaySocket(self).connect() as socket:
            await socket.subscribe(SESSION_ID)
            if not legacy:
                self.assertEqual(await self.next_read(), 0)
            if late:
                await asyncio.sleep(0.36)
            run, message = self.make_run(legacy=legacy, raw_event="message_start" if partial else "message_end")
            canonical = server.sessions.normalize(message, 0)
            if legacy:
                transcript.write_text(json.dumps(message) + "\n")
            elif not late and not missing:
                self.entries[SESSION_ID].append(message)
            if case == "already sent":
                self.assertEqual((await socket.next_event())["message"], canonical)
            started = await self.finish(run)
            if late:
                await asyncio.sleep(0.46)
                self.entries[SESSION_ID].append(message)
            events = await socket.completion_events(SESSION_ID)
            elapsed = time.monotonic() - started
        self.assert_completion(events, run, messages=[] if missing or case == "already sent" else [canonical])
        self.ntfy.assert_awaited_once_with(SESSION_ID, run)
        self.answer.assert_awaited_once()
        return elapsed

    async def test_daemon_completion_reads_once_and_follows_final_message(self):
        self.assertLess(await self.completion_case("daemon"), 0.8)
        self.assertEqual(self.reads[SESSION_ID].qsize(), 1)

    async def test_legacy_completion_follows_final_message_without_response_id(self):
        self.assertLess(await self.completion_case("legacy"), 0.8)

    async def test_final_message_sent_before_exit_is_not_sent_twice(self):
        self.assertLess(await self.completion_case("already sent"), 0.8)

    async def test_late_daemon_message_precedes_completion_on_scheduled_read(self):
        elapsed = await self.completion_case("late")
        self.assertGreaterEqual(elapsed, 0.46)
        self.assertLess(elapsed, 0.98)
        self.assertEqual(self.reads[SESSION_ID].qsize(), 2)

    async def test_missing_daemon_message_waits_only_for_the_bounded_fallback(self):
        elapsed = await self.completion_case("missing")
        self.assertGreaterEqual(elapsed, 1.0)
        self.assertLess(elapsed, 1.35)

    async def test_partial_raw_message_does_not_end_the_grace_period(self):
        self.assertGreaterEqual(await self.completion_case("partial"), 1.0)

    async def check_unsuccessful_run(self, *, exit_code, aborted):
        async with RelaySocket(self).connect() as socket:
            await socket.subscribe(SESSION_ID)
            self.assertEqual(await self.next_read(), 0)
            run, message = self.make_run()
            self.entries[SESSION_ID].append(message)
            self.assertEqual((await socket.next_event())["message"], server.sessions.normalize(message, 0))
            started = await self.finish(run, exit_code=exit_code, aborted=aborted)
            events = await socket.completion_events(SESSION_ID)
            elapsed = time.monotonic() - started

        self.assertGreaterEqual(elapsed, 1.0)
        self.assertLess(elapsed, 1.35)
        self.assert_completion(events, run)
        self.ntfy.assert_awaited_once_with(SESSION_ID, run)
        if aborted:
            self.answer.assert_not_awaited()
        else:
            self.answer.assert_awaited_once()

    async def test_failed_run_keeps_completion_grace_even_if_message_was_sent(self):
        await self.check_unsuccessful_run(exit_code=1, aborted=False)

    async def test_aborted_run_keeps_completion_grace_even_if_message_was_sent(self):
        await self.check_unsuccessful_run(exit_code=0, aborted=True)

    async def test_run_without_transcript_watcher_keeps_notification_grace(self):
        run, _ = self.make_run()
        run.exit_code = 0
        run.finished_at = time.time()
        await server.runner._tail_stream_log(run)

        started = time.monotonic()
        await asyncio.wait_for(self.hub.watch_run(run), timeout=2)
        elapsed = time.monotonic() - started

        self.assertGreaterEqual(elapsed, 1.0)
        self.assertLess(elapsed, 1.35)
        self.assertTrue(self.reads[SESSION_ID].empty())
        self.ntfy.assert_awaited_once_with(SESSION_ID, run)
        self.answer.assert_awaited_once()

    async def test_stale_tool_and_other_session_messages_cannot_release_completion(self):
        async with RelaySocket(self).connect() as waiting, RelaySocket(self).connect() as other:
            await waiting.subscribe(SESSION_ID)
            await other.subscribe(OTHER_SESSION_ID)
            self.assertEqual(await self.next_read(), 0)
            self.assertEqual(await self.next_read(OTHER_SESSION_ID), 0)
            stalled, message = self.make_run(start_seq=1)
            ready, ready_message = self.make_run(OTHER_SESSION_ID)
            self.entries[SESSION_ID].extend([
                message, {**message, "stopReason": "toolUse"}, {**message, "responseId": "different"},
            ])
            self.entries[OTHER_SESSION_ID].append(ready_message)
            started = await self.finish(stalled)
            await self.finish(ready)
            self.assert_completion(await other.completion_events(OTHER_SESSION_ID), ready, messages=[
                server.sessions.normalize(ready_message, 0),
            ])
            self.assertLess(time.monotonic() - started, 0.8)
            events = await waiting.completion_events(SESSION_ID)
            self.assertGreaterEqual(time.monotonic() - started, 1.0)
            self.assert_completion(events, stalled, messages=[
                server.sessions.normalize(entry, seq) for seq, entry in enumerate(self.entries[SESSION_ID])
            ])

    async def test_any_subscriber_still_sending_final_message_holds_completion(self):
        sending = asyncio.Event()
        release = asyncio.Event()

        async def hold_message(event):
            if event["op"] == "msg":
                sending.set()
                await release.wait()

        async with RelaySocket(self, hold_message).connect() as slow, RelaySocket(self).connect() as fast:
            await slow.subscribe(SESSION_ID)
            self.assertEqual(await self.next_read(), 0)
            await fast.subscribe(SESSION_ID)
            run, message = self.make_run()
            self.entries[SESSION_ID].append(message)
            await self.finish(run)
            try:
                await asyncio.wait_for(sending.wait(), timeout=0.8)
                while (event := await fast.next_event())["op"] == "msg.delta":
                    pass
                self.assertEqual(event["op"], "msg")
                with self.assertRaises(TimeoutError):
                    await asyncio.wait_for(fast.next_event(), timeout=0.1)
                self.ntfy.assert_not_awaited()
            finally:
                release.set()
            self.assert_completion(await fast.completion_events(SESSION_ID), run)
            self.assert_completion(await slow.completion_events(SESSION_ID), run, messages=[
                server.sessions.normalize(message, 0),
            ])
