"""Realtime authentication, request idempotency, and stream fidelity tests."""
import asyncio
import json
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import AsyncMock, Mock, patch

from tests.backend import support

from fastapi.testclient import TestClient
from starlette import websockets
from starlette.websockets import WebSocketDisconnect

import server


SESSION_ID = support.SESSION_ID


class FakeSocket:
    def __init__(self, *, fail=False):
        self.fail = fail
        self.payloads = []

    async def send_text(self, value):
        if self.fail:
            raise ConnectionError("socket closed")
        self.payloads.append(json.loads(value))


class WebSocketCleanupTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.hub = server.Hub()
        self.enterContext(patch.object(server, "hub", self.hub))
        self.socket = Mock(spec=server.WebSocket)
        self.socket.headers = {"authorization": f"Bearer {support.TEST_TOKEN}"}
        self.hub._subs[SESSION_ID] = {self.socket}

    def assert_socket_removed(self):
        self.assertNotIn(self.socket, self.hub.clients)
        self.assertNotIn(self.socket, self.hub.socket_digests)
        self.assertNotIn(SESSION_ID, self.hub._subs)
        self.socket.close.assert_awaited_once()

    @skipUnless(hasattr(websockets, "WebSocketDisconnected"), "requires WebSocketDisconnected")
    async def test_receive_disconnected_exits_quietly(self):
        self.socket.receive_text.side_effect = websockets.WebSocketDisconnected("closed")
        with self.assertNoLogs(server.log, level="ERROR"):
            await server.ws_endpoint(self.socket)
        self.socket.receive_text.assert_awaited_once()
        self.assert_socket_removed()

    async def test_unexpected_handler_error_is_logged(self):
        self.socket.receive_text.return_value = "{}"
        error = RuntimeError("boom")
        with patch.object(server, "_handle_ws", side_effect=error), self.assertLogs(
            server.log, level="ERROR"
        ) as logs:
            await server.ws_endpoint(self.socket)
        self.assertEqual([record.getMessage() for record in logs.records], ["ws error"])
        self.assertIs(logs.records[0].exc_info[1], error)
        self.assert_socket_removed()


class RealtimeWebSocketTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        server._run_requests.clear()
        server.hub.clients.clear()
        server.hub._subs.clear()
        server.hub._tasks.clear()
        server.hub._stream_tasks.clear()
        server.hub._committed_assistants.clear()
        self.client = TestClient(server.app)
        self.addCleanup(self.client.close)
        self.enterContext(patch("server.log.exception"))

    async def test_unauthorized_socket_closes_with_4401_without_lifespan(self):
        with self.assertRaises(WebSocketDisconnect) as raised:
            with self.client.websocket_connect("/ws") as socket:
                socket.receive_json()

        self.assertEqual(raised.exception.code, 4401)
        self.assertEqual(server.hub.clients, set())

    async def test_bearer_header_and_signed_cookie_each_receive_hello(self):
        with patch("server.runner.running_ids", return_value=[SESSION_ID]):
            with self.client.websocket_connect(
                "/ws", headers={"authorization": f"Bearer {support.TEST_TOKEN}"}
            ) as socket:
                self.assertEqual(socket.receive_json(), {
                    "op": "hello", "running": [SESSION_ID],
                })

            self.client.cookies.set(server.COOKIE, support.TEST_TOKEN)
            with self.client.websocket_connect("/ws") as socket:
                self.assertEqual(socket.receive_json(), {
                    "op": "hello", "running": [SESSION_ID],
                })

    async def test_client_ping_gets_pong_and_server_pong_gets_no_reply(self):
        with self.client.websocket_connect(
            "/ws", headers={"authorization": f"Bearer {support.TEST_TOKEN}"}
        ) as socket:
            socket.receive_json()
            socket.send_json({"op": "pong"})
            socket.send_json({"op": "ping"})
            self.assertEqual(socket.receive_json(), {"op": "pong"})

    async def test_invalid_payload_and_subscription_positions_do_not_disconnect(self):
        subscribe = AsyncMock()
        with patch("server._require_session"), patch.object(server.hub, "subscribe", subscribe):
            with self.client.websocket_connect(
                "/ws", headers={"authorization": f"Bearer {support.TEST_TOKEN}"}
            ) as socket:
                socket.receive_json()
                socket.send_json(["not", "an", "object"])
                self.assertEqual(socket.receive_json()["message"], "Invalid message")

                socket.send_json({
                    "op": "sub", "sessionId": SESSION_ID, "fromSeq": True,
                    "requestId": "bool-cursor",
                })
                bool_error = socket.receive_json()
                socket.send_json({
                    "op": "sub", "sessionId": SESSION_ID, "fromOffset": -1,
                    "requestId": "negative-cursor",
                })
                negative_error = socket.receive_json()
                socket.send_json({"op": "unknown", "requestId": "still-open"})
                still_open = socket.receive_json()

        self.assertEqual(bool_error["message"], "Invalid subscription position")
        self.assertEqual(negative_error["message"], "Invalid subscription position")
        self.assertEqual(still_open["requestId"], "still-open")
        subscribe.assert_not_awaited()

    async def test_duplicate_run_request_starts_once_and_replays_same_receipt(self):
        run = SimpleNamespace(session_id=SESSION_ID, stream_id="run-1", error=None)
        start = AsyncMock(return_value=run)
        subscribe = AsyncMock()
        watch_run = AsyncMock()
        with patch("server.runner.start_run", new=start), \
                patch.object(server.hub, "subscribe", subscribe), \
                patch.object(server.hub, "ensure_stream"), \
                patch.object(server.hub, "watch_run", new=watch_run):
            with self.client.websocket_connect(
                "/ws", headers={"authorization": f"Bearer {support.TEST_TOKEN}"}
            ) as socket:
                socket.receive_json()
                request = {"op": "run", "requestId": "same-request", "prompt": "Hello"}
                socket.send_json(request)
                first = socket.receive_json()
                socket.send_json(request)
                second = socket.receive_json()

        self.assertEqual(first, second)
        self.assertEqual(first, {
            "op": "run.started", "requestId": "same-request",
            "sessionId": SESSION_ID, "runId": "run-1",
        })
        start.assert_awaited_once()
        subscribe.assert_awaited_once()

    async def test_invalid_websocket_start_options_never_launch_and_connection_stays_open(self):
        start = AsyncMock()
        with patch("server.runner.start_run", new=start):
            with self.client.websocket_connect(
                "/ws", headers={"authorization": f"Bearer {support.TEST_TOKEN}"}
            ) as socket:
                socket.receive_json()
                socket.send_json({
                    "op": "run", "requestId": "bad-mode", "prompt": "Hello",
                    "mode": "private",
                })
                bad_mode = socket.receive_json()
                socket.send_json({
                    "op": "run", "requestId": "bad-project", "prompt": "Hello",
                    "projectId": True,
                })
                bad_project = socket.receive_json()
                socket.send_json({"op": "unknown", "requestId": "still-open"})
                still_open = socket.receive_json()

        self.assertEqual(bad_mode["message"], "invalid conversation mode")
        self.assertEqual(bad_project["message"], "invalid project")
        self.assertEqual(still_open["requestId"], "still-open")
        start.assert_not_awaited()


class HubStreamTests(support.IsolatedBackendTest):
    async def test_unsubscribe_during_send_does_not_restore_watermark(self):
        hub = server.Hub()
        socket = FakeSocket()
        sending = asyncio.Event()
        resume_send = asyncio.Event()
        send_text = socket.send_text

        async def hold_send(text):
            sending.set()
            await resume_send.wait()
            await send_text(text)

        payload = {"op": "msg", "sessionId": SESSION_ID, "message": {"seq": 5}}
        with patch.object(hub, "_pump", return_value=None):
            await hub.subscribe(socket, SESSION_ID, 5, 0)
            task = asyncio.create_task(hub.broadcast(SESSION_ID, payload))
            with patch.object(socket, "send_text", side_effect=hold_send):
                await asyncio.wait_for(sending.wait(), timeout=1)
                hub.unsubscribe(socket, SESSION_ID)
                resume_send.set()
                await task
            self.assertNotIn(SESSION_ID, hub._last_seq)

            await hub.subscribe(socket, SESSION_ID, 5, 0)
            await hub.broadcast(SESSION_ID, {**payload, "message": {"seq": 4}})
            await hub.broadcast(SESSION_ID, payload)
            await hub.broadcast(SESSION_ID, payload)
            await hub.forget_session(SESSION_ID)

        self.assertEqual(socket.payloads, [payload, payload])
        self.assertNotIn(SESSION_ID, hub._last_seq)

    async def test_incremental_delta_precedes_canonical_and_committed_delta_is_suppressed(self):
        hub = server.Hub()
        socket = FakeSocket()
        canonical_ready = asyncio.Event()

        async def tail_messages(_session_id, _offset, _seq, **_):
            await canonical_ready.wait()
            yield {
                "role": "assistant", "seq": 3, "ts": 123,
                "responseId": "response-1", "blocks": [{"type": "text", "text": "Done"}],
            }

        async def first_stream(_run):
            yield {
                "runId": "run-1", "streamId": "stream-1", "revision": 1,
                "text": "Do", "done": False, "messageTs": 123,
                "responseId": "response-1",
            }

        await hub.subscribe(socket, SESSION_ID, 0, 0)
        with patch("server.sessions.tail_messages", new=tail_messages), \
                patch("server.runner.stream_events", new=first_stream):
            await hub.watch_stream(SimpleNamespace(session_id=SESSION_ID))
            canonical_ready.set()
            await hub._tasks[SESSION_ID]

        async def committed_stream(_run):
            yield {
                "runId": "run-1", "streamId": "stream-1", "revision": 2,
                "text": "Done", "done": True, "messageTs": 123,
                "responseId": "response-1",
            }

        with patch("server.runner.stream_events", new=committed_stream):
            await hub.watch_stream(SimpleNamespace(session_id=SESSION_ID))

        self.assertEqual([value["op"] for value in socket.payloads], ["msg.delta", "msg"])
        self.assertEqual(socket.payloads[0]["text"], "Do")
        self.assertEqual(socket.payloads[1]["message"]["blocks"][0]["text"], "Done")
        hub.unsubscribe(socket)

    async def test_reconnect_receives_latest_snapshot_without_replaying_old_queue(self):
        hub = server.Hub()
        socket = FakeSocket()
        stream_queue = asyncio.Queue()
        stream_queue.put_nowait({"revision": 1, "text": "old"})
        run = SimpleNamespace(
            session_id=SESSION_ID,
            running=True,
            stream_snapshot={
                "runId": "run-1", "streamId": "stream-1", "revision": 2,
                "text": "latest", "done": False,
            },
            stream_queue=stream_queue,
        )

        with patch("server.runner.get_run", return_value=run):
            await hub.send_stream_snapshot(socket, SESSION_ID)

        self.assertEqual(len(socket.payloads), 1)
        self.assertEqual(socket.payloads[0]["op"], "msg.delta")
        self.assertEqual(socket.payloads[0]["revision"], 2)
        self.assertEqual(socket.payloads[0]["text"], "latest")
        self.assertTrue(stream_queue.empty())

    async def test_activity_only_snapshot_is_delivered_after_canonical_and_on_reconnect(self):
        hub = server.Hub()
        first = FakeSocket()
        reconnected = FakeSocket()
        hub._subs[SESSION_ID] = {first}
        hub._committed_assistants[SESSION_ID] = [(123, "response")]
        activity = {
            "runId": "run", "streamId": "stream", "revision": 3,
            "text": "", "done": False, "messageTs": 123, "responseId": "response",
            "thinking": "**Checking**", "thinkingPhases": ["Planning", "**Checking**"],
            "tools": [{"id": "shell", "name": "bash", "status": "error", "errorText": "Test failed"}],
            "todos": [{"content": "Check result", "status": "in_progress"}],
        }

        async def frames(_run):
            yield activity

        run = SimpleNamespace(session_id=SESSION_ID, running=True, stream_snapshot=activity, stream_queue=asyncio.Queue())
        with patch("server.runner.stream_events", new=frames), patch("server.runner.get_run", return_value=run):
            await hub.watch_stream(run)
            await hub.send_stream_snapshot(reconnected, SESSION_ID)

        expected = {"op": "msg.delta", "sessionId": SESSION_ID, **activity}
        self.assertEqual(first.payloads, [expected])
        self.assertEqual(reconnected.payloads, [expected])

    async def test_reconnect_does_not_restore_finished_or_aborted_activity(self):
        hub = server.Hub()
        socket = FakeSocket()
        run = SimpleNamespace(running=False, stream_queue=asyncio.Queue(), stream_snapshot={
            "runId": "run", "streamId": "stream", "revision": 9,
            "text": "", "done": True, "stopReason": "aborted", "thinking": "Old activity",
        })

        with patch("server.runner.get_run", return_value=run):
            await hub.send_stream_snapshot(socket, SESSION_ID)
            run.stream_snapshot["stopReason"] = "stop"
            await hub.send_stream_snapshot(socket, SESSION_ID)

        self.assertEqual(socket.payloads, [])

    async def test_shared_timestamp_does_not_hide_another_response(self):
        hub = server.Hub()
        socket = FakeSocket()
        hub._subs[SESSION_ID] = {socket}
        hub._committed_assistants[SESSION_ID] = [(123, "earlier")]
        snapshot = {"done": True, "text": "New reply", "messageTs": 123}

        async def frames(_run):
            yield snapshot
            yield {**snapshot, "responseId": "later"}

        with patch("server.runner.stream_events", new=frames):
            await hub.watch_stream(SimpleNamespace(session_id=SESSION_ID))

        self.assertEqual(socket.payloads, [{
            "op": "msg.delta", "sessionId": SESSION_ID, **snapshot, "responseId": "later",
        }])

    async def test_run_done_preserves_the_aborted_status(self):
        hub = server.Hub()
        socket = FakeSocket()
        hub._subs[SESSION_ID] = {socket}
        run = SimpleNamespace(session_id=SESSION_ID, running=False, stream_id="run",
                              is_aborted=True, exit_code=0, error=None)
        with patch("server.push_ntfy", new=AsyncMock()), patch("server.config.JSONL_POLL_SEC", new=0):
            await hub.watch_run(run)
        self.assertEqual(socket.payloads, [{
            "op": "run.done", "sessionId": SESSION_ID, "runId": "run", "exitCode": 0, "aborted": True,
        }])

    async def test_broadcast_removes_dead_socket_and_cancels_unused_subscription(self):
        hub = server.Hub()
        dead = FakeSocket(fail=True)
        cancelled = asyncio.Event()

        async def wait_forever():
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        task = asyncio.create_task(wait_forever())
        await asyncio.sleep(0)
        hub._subs[SESSION_ID] = {dead}
        hub._tasks[SESSION_ID] = task

        await hub.broadcast(SESSION_ID, {"op": "msg"})
        await asyncio.gather(task, return_exceptions=True)

        self.assertNotIn(SESSION_ID, hub._subs)
        self.assertNotIn(SESSION_ID, hub._tasks)
        self.assertTrue(cancelled.is_set())

    async def test_broadcast_respects_ws_send_timeout_and_delivers_concurrently(self):
        hub = server.Hub()
        healthy = FakeSocket()
        healthy_received = asyncio.Event()
        release_slow = asyncio.Event()
        slow = FakeSocket()

        async def healthy_send(value):
            healthy.payloads.append(json.loads(value))
            healthy_received.set()

        async def slow_send(value):
            await release_slow.wait()
            slow.payloads.append(json.loads(value))

        healthy.send_text = healthy_send
        slow.send_text = slow_send
        hub._subs[SESSION_ID] = {healthy, slow}

        payload = {"op": "msg", "sessionId": SESSION_ID, "message": {"seq": 1}}
        with patch.object(server.config, "WS_SEND_TIMEOUT_SEC", 0.25):
            broadcast_task = asyncio.create_task(hub.broadcast(SESSION_ID, payload))
            # Healthy sibling receives immediately even while slow socket is still draining.
            await asyncio.wait_for(healthy_received.wait(), timeout=0.05)
            await asyncio.sleep(0.06)
            release_slow.set()
            await broadcast_task

        self.assertEqual(healthy.payloads, [payload])
        self.assertEqual(slow.payloads, [payload])
        self.assertEqual(hub._subs[SESSION_ID], {healthy, slow})

        # A socket that stalls past WS_SEND_TIMEOUT_SEC is evicted without dropping healthy peers.
        stalled = FakeSocket()

        async def stalled_send(_value):
            await asyncio.Event().wait()

        stalled.send_text = stalled_send
        hub._subs[SESSION_ID] = {healthy, stalled}
        payload_two = {"op": "msg", "sessionId": SESSION_ID, "message": {"seq": 2}}
        with patch.object(server.config, "WS_SEND_TIMEOUT_SEC", 0.05):
            await hub.broadcast(SESSION_ID, payload_two)

        self.assertEqual(healthy.payloads, [payload, payload_two])
        self.assertEqual(hub._subs[SESSION_ID], {healthy})

    async def test_subscribe_replay_uses_ws_send_timeout_config(self):
        hub = server.Hub()
        slow = FakeSocket()
        stalled = FakeSocket()
        replay_message = {"role": "assistant", "seq": 1, "ts": 1, "blocks": [{"type": "text", "text": "hi"}]}
        stop_pump = asyncio.Event()

        async def running_pump():
            await stop_pump.wait()

        async def slow_send(value):
            await asyncio.sleep(0.05)
            slow.payloads.append(json.loads(value))

        async def stalled_send(_value):
            await asyncio.Event().wait()

        slow.send_text = slow_send
        stalled.send_text = stalled_send
        pump_task = asyncio.create_task(running_pump())
        hub._tasks[SESSION_ID] = pump_task

        try:
            with patch("server.sessions.load_messages", new=AsyncMock(return_value=([replay_message], 10))), \
                    patch.object(server.config, "WS_SEND_TIMEOUT_SEC", 0.25):
                await hub.subscribe(slow, SESSION_ID, 0, 0)

            self.assertEqual(len(slow.payloads), 1)
            self.assertEqual(slow.payloads[0]["message"], replay_message)
            self.assertIn(slow, hub._subs[SESSION_ID])

            with patch("server.sessions.load_messages", new=AsyncMock(return_value=([replay_message], 10))), \
                    patch.object(server.config, "WS_SEND_TIMEOUT_SEC", 0.03):
                await hub.subscribe(stalled, SESSION_ID, 0, 0)

            self.assertNotIn(stalled, hub._subs[SESSION_ID])
            self.assertIn(slow, hub._subs[SESSION_ID])
        finally:
            hub.unsubscribe(slow)
            stop_pump.set()
            await asyncio.gather(pump_task, return_exceptions=True)


class ChatListActivityTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.marks = []
        self.enterContext(patch.object(server.sessions, "_ACTIVITY_INTERVAL_SEC", 0.2))
        self.enterContext(patch.object(server.sessions, "_activity_marked_at", 0.0))
        self.enterContext(patch.object(server.sessions, "_activity_trailing", None))

    async def test_replayed_transcript_marks_the_list_stale_once_plus_one_trailing_mark(self):
        hub = server.Hub()
        socket = FakeSocket()

        async def tail_messages(_session_id, _offset, _seq, **_):
            for seq in range(60):
                yield {"role": "user" if seq % 2 == 0 else "assistant", "seq": seq, "ts": seq,
                       "blocks": [{"type": "text", "text": str(seq)}]}
                await asyncio.sleep(0)

        real_mark = server.sessions._mark_list_stale

        def mark():
            self.marks.append(asyncio.get_running_loop().time())
            real_mark()

        with patch("server.sessions.tail_messages", new=tail_messages), \
                patch.object(server.sessions, "_mark_list_stale", mark), \
                patch.object(server.sessions, "invalidate_index") as invalidate:
            await hub.subscribe(socket, SESSION_ID, 0, 0)
            await hub._tasks[SESSION_ID]
            self.assertEqual(len(self.marks), 1)
            await asyncio.sleep(0.35)
        hub.unsubscribe(socket)
        self.assertEqual(len([p for p in socket.payloads if p["op"] == "msg"]), 60)
        self.assertEqual(len(self.marks), 2)
        invalidate.assert_not_called()

    async def test_activity_mark_keeps_folder_and_transcript_caches(self):
        folder = self.root / "folder"
        server.sessions._dir_index = {"kept": folder}
        server.sessions._dir_index_at = 123.0
        server.sessions._index_at = 50.0
        server.sessions.note_session_activity()
        self.assertEqual(server.sessions._dir_index, {"kept": folder})
        self.assertEqual(server.sessions._dir_index_at, 123.0)
        self.assertEqual(server.sessions._index_at, 0.0)
