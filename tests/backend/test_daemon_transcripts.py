"""Aside 2.0 keeps transcripts in the daemon database instead of messages.jsonl."""
from tests.backend import support

import asyncio
import json
from unittest.mock import AsyncMock, patch

import config
import server
import sessions
from tests.backend.test_completion_regressions import FakeSocket, wait_for_payloads


SESSION_ID = support.SESSION_ID


def _entry(role, text, ts):
    return {"role": role, "content": [{"type": "text", "text": text}], "timestamp": ts}


class DaemonTranscriptTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.sessions_root = self.root / "sessions"
        self.session_path = self.sessions_root / f"2026-12-05_{SESSION_ID}"
        self.session_path.mkdir(parents=True)
        self.enterContext(patch.object(config, "SESSIONS_DIR", self.sessions_root))
        self.enterContext(patch.object(config, "JSONL_POLL_SEC", 0.01))
        sessions._dir_index_at = 0.0
        self.entries = [
            {"role": "turn-lifecycle", "event": "started", "timestamp": 1},
            _entry("user", "Open example.com", 2),
            _entry("assistant", "The title is Example Domain.", 3),
        ]
        self.calls = []

        async def dispatch(procedure, value, *, mutation=False):
            self.calls.append((procedure, value))
            if procedure != "sessions.messages":
                raise AssertionError(procedure)
            return json.loads(json.dumps(self.entries))

        self.native_call.side_effect = dispatch

    async def test_reads_daemon_transcript_when_jsonl_is_missing(self):
        messages, offset = await sessions.load_messages(SESSION_ID)

        self.assertEqual([m["seq"] for m in messages], [1, 2])
        self.assertEqual([m["role"] for m in messages], ["user", "assistant"])
        self.assertEqual(messages[1]["blocks"][0]["text"], "The title is Example Domain.")
        self.assertEqual(offset, 0)
        self.assertEqual(self.calls[0], ("sessions.messages", {"accountId": 0, "sessionId": SESSION_ID}))

    async def test_tail_limits_daemon_transcript(self):
        messages, _ = await sessions.load_messages(SESSION_ID, tail=1)

        self.assertEqual([m["seq"] for m in messages], [2])

    async def test_daemon_failure_returns_empty_transcript(self):
        self.native_call.side_effect = RuntimeError("daemon down")

        self.assertEqual(await sessions.load_messages(SESSION_ID), ([], 0))

    async def test_stream_emits_only_new_daemon_entries(self):
        seen = []

        async def consume():
            async for message in sessions.tail_messages(SESSION_ID, 0, 2):
                seen.append(message["seq"])

        task = asyncio.create_task(consume())
        await asyncio.sleep(0.1)
        self.entries.append(_entry("user", "Thanks", 4))
        await asyncio.sleep(0.1)
        task.cancel()

        self.assertEqual(seen, [2, 3])

    async def test_websocket_delivers_reused_sequence_after_observed_transcript_rewind(self):
        self.entries[0] = _entry("user", "First retained row", 1)
        hub = server.Hub()
        original, reconnect = FakeSocket(), FakeSocket()
        observed_rewind, live_read, release_live = asyncio.Event(), asyncio.Event(), asyncio.Event()
        call = self.native_call.side_effect
        broadcast = hub.broadcast

        async def read_transcript(*args, **kwargs):
            entries = await call(*args, **kwargs)
            if len(entries) == 1:
                observed_rewind.set()
            return entries

        async def hold_live(session_id, payload):
            if payload["message"]["ts"] == 4:
                live_read.set()
                await release_live.wait()
            await broadcast(session_id, payload)

        self.native_call.side_effect = read_transcript
        with patch.object(hub, "broadcast", hold_live):
            await hub.subscribe(original, SESSION_ID, 0, 0)
            pump = hub._tasks[SESSION_ID]
            try:
                await wait_for_payloads(original, 3)
                del self.entries[1:]
                await asyncio.wait_for(observed_rewind.wait(), 1)
                self.entries.append(_entry("assistant", "Fresh row at sequence one", 4))
                await asyncio.wait_for(live_read.wait(), 1)
                await hub.subscribe(reconnect, SESSION_ID, 1, 0)
                await wait_for_payloads(reconnect, 1)
                release_live.set()
                await wait_for_payloads(original, 4)
                async with hub._subscription_locks[SESSION_ID]:
                    self.assertEqual(reconnect.payloads, original.payloads[-1:])
                    self.assertEqual(original.payloads[-1]["message"]["seq"], 1)
                    self.assertEqual(original.payloads[-1]["message"]["blocks"][0]["text"],
                                     "Fresh row at sequence one")
            finally:
                hub.unsubscribe(original)
                hub.unsubscribe(reconnect)
                await asyncio.gather(pump, return_exceptions=True)

    async def test_live_delta_does_not_wait_for_daemon_transcript_poll(self):
        hub = server.Hub()
        socket = FakeSocket()
        reading, release_read = asyncio.Event(), asyncio.Event()
        call = self.native_call.side_effect

        async def hold_transcript(*args, **kwargs):
            reading.set()
            await release_read.wait()
            return await call(*args, **kwargs)

        self.native_call.side_effect = hold_transcript
        await hub.subscribe(socket, SESSION_ID, 3, 0)
        pump = hub._tasks[SESSION_ID]
        try:
            await asyncio.wait_for(reading.wait(), 1)
            delta = {"op": "msg.delta", "sessionId": SESSION_ID, "text": "Streaming"}
            await asyncio.wait_for(hub.broadcast(SESSION_ID, delta), 1)
            self.assertEqual(socket.payloads, [delta])
        finally:
            release_read.set()
            hub.unsubscribe(socket)
            await asyncio.gather(pump, return_exceptions=True)

    async def test_jsonl_transcript_still_wins_when_present(self):
        lines = [_entry("user", "From disk", 5), _entry("assistant", "Disk answer", 6)]
        (self.session_path / "messages.jsonl").write_text(
            "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")

        messages, offset = await sessions.load_messages(SESSION_ID)

        self.assertEqual([m["blocks"][0]["text"] for m in messages], ["From disk", "Disk answer"])
        self.assertGreater(offset, 0)
        self.assertEqual(self.calls, [])

    async def test_messages_api_serves_daemon_transcript(self):
        self.enterContext(patch("server._is_running", new_callable=AsyncMock, return_value=False))
        async with support.api_client() as client:
            response = await client.get(f"/api/sessions/{SESSION_ID}/messages")

        body = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(body["nextSeq"], 3)
        self.assertIn("Example Domain", json.dumps(body["messages"]))
