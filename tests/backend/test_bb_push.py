"""Lock-screen notification delivery and sliding login regression tests."""
import asyncio
import os
import time
from http.cookies import SimpleCookie
from unittest.mock import AsyncMock, Mock, patch

from tests.backend import support

from fastapi.testclient import TestClient

import bb_push
import runner
import server


class RunAlertTests(support.IsolatedBackendTest):
    def setUp(self):
        """Isolate both notification transports while exercising the real run watcher."""
        super().setUp()
        self.enterContext(patch.object(server.config, "BB_PUSH", True))
        self.enterContext(patch.object(server.config, "BB_BIN", "/mock/bb"))
        self.enterContext(patch.object(server.config, "JSONL_POLL_SEC", 0))
        self.enterContext(patch.object(server, "_SUSPENSION_POLL_SEC", .001))
        self.web = self.enterContext(patch.object(server.push_notifications, "complete", new_callable=AsyncMock))
        self.proc = Mock(returncode=0, communicate=AsyncMock(return_value=(b'{"sent":true}', b"")))
        self.spawn = self.enterContext(patch("bb_push.asyncio.create_subprocess_exec",
                                             new_callable=AsyncMock, return_value=self.proc))
        self.hub = server.Hub()
        self.native_call.side_effect = None
        self.native_call.return_value = {"title": "Travel", "status": "idle"}

    def run_record(self, text: str, **fields) -> runner.Run:
        """Build a finished, identified run as seen by Hub.watch_run."""
        return runner.Run(support.SESSION_ID, "prompt", Mock(), -1, "unused", stream_complete=True,
                          stream_snapshot={"done": True, "text": text}, finished_at=time.time(), **fields)

    def deliveries(self):
        """Read only the CLI arguments that would appear on the device."""
        return [(call.args[3].removeprefix("--title="), call.args[4].removeprefix("--body="))
                for call in self.spawn.await_args_list]

    async def watch_states(self, run, live, terminal):
        """Drive a real watcher through successive daemon replies and process exit."""
        observations = iter(live)
        run.finished_at = None

        def session(*_args):
            """End the fake process after its last live observation."""
            value = next(observations, None)
            if value is None:
                run.finished_at = time.time()
                value = terminal
            return {"title": "Travel", **value}

        self.native_call.side_effect = session
        await asyncio.wait_for(self.hub.watch_run(run), 2)

    async def test_duplicate_terminal_events_send_once_per_session_run_and_event(self):
        """Duplicate watchers race on one outcome, and a later run can still notify."""
        done = self.run_record("  All clear  \nDetail")
        failed = self.run_record("ignore", exit_code=1, error=runner.BROWSER_DISCONNECTED_MESSAGE)
        draft = self.run_record('Review:\n```slack-message-draft\n{"draft":"hello"}\n```')
        for run in (done, failed, draft):
            await asyncio.gather(self.hub.watch_run(run), self.hub.watch_run(run))
        self.assertEqual(self.deliveries(), [
            ("Done: Travel", "All clear"), ("Failed: Travel", runner.BROWSER_DISCONNECTED_MESSAGE),
            ("Needs you: Travel", "A draft is ready for approval."),
        ])
        self.assertEqual(self.web.await_count, 6)
        done.session_id = "another-session"
        await self.hub.watch_run(done)
        self.assertEqual(len(self.deliveries()), 4)
        self.assertEqual(self.spawn.await_args.args[:3], ("/mock/bb", "push-notifications", "send"))

    async def test_live_suspension_notifies_before_exit_then_completion_notifies(self):
        """The locked phone can act on a pending native question before the CLI exits."""
        run = self.run_record("Answer saved")
        run.finished_at = None
        started = asyncio.Event()
        self.native_call.side_effect = [{"status": "running"},
                                        {"title": "Travel", "suspension": {"kind": "ask-user-question"}}]

        async def sending(*_args, **_kwargs):
            """Signal actual CLI invocation while the run is waiting for input."""
            started.set()
            return self.proc

        self.spawn.side_effect = sending
        watcher = asyncio.create_task(self.hub.watch_run(run))
        try:
            await asyncio.wait_for(started.wait(), 1)
            self.assertTrue(run.running)
            self.assertEqual(self.deliveries(), [("Needs you: Travel", "Your input is needed.")])
        finally:
            run.finished_at = time.time()
            self.native_call.side_effect = None
            self.native_call.return_value = {"title": "Travel", "status": "idle"}
            await watcher
        self.assertEqual(self.deliveries()[-1], ("Done: Travel", "Answer saved"))
        self.assertEqual(len(self.deliveries()), 2)

    async def test_terminal_suspension_uses_native_state_even_without_a_draft(self):
        """All native owner-input kinds win over an otherwise successful completion."""
        for kind in ("ask-user-question", "action-confirmation", "approval"):
            run = self.run_record("Paused")
            await self.watch_states(run, [{"status": "running"}], {"suspension": {"kind": kind}})
        self.assertEqual(self.deliveries(), [("Needs you: Travel", "Your input is needed.")] * 3)

    async def test_next_runs_suspension_does_not_change_previous_completion(self):
        """A follow-up can already be waiting during the previous run's JSONL grace period."""
        first = self.run_record("First answer")
        following = self.run_record("Next")
        self.native_call.return_value = {"title": "Travel", "status": "suspended"}
        tracker = bb_push.SuspensionTracker()
        tracker.observe({"status": "running"})
        with patch.object(runner, "get_run", return_value=following):
            await self.hub._push_answer(first.session_id, first, tracker)
            await asyncio.gather(*self.hub.bb_alerts._tasks)
        self.assertEqual(self.deliveries(), [("Done: Travel", "First answer")])

    async def test_canonical_draft_fallback_with_unavailable_session_metadata(self):
        """The JSONL-only completion path can still recognize the run's actionable draft."""
        draft = '~~~gmail-draft\n{"subject":"Hello"}\n~~~'
        run = self.run_record("")
        self.native_call.side_effect = ConnectionError()
        messages = [{"role": "assistant", "seq": 0, "ts": run.started_at * 1000 - 1,
                     "blocks": [{"type": "text", "text": draft}]}]
        with patch.object(server.sessions, "load_messages", new_callable=AsyncMock, return_value=(messages, 0)), \
                self.assertLogs("aside-relay", "WARNING"):
            await self.hub.watch_run(run)
        self.assertEqual(self.deliveries(), [("Needs you: New response", "A draft is ready for approval.")])
        self.web.assert_awaited_once_with(support.SESSION_ID, run.stream_id, text=draft,
                                          title="New response", has_error=False)

    async def test_flag_and_owner_abort(self):
        """Disabled bb delivery preserves Web Push, and manually stopped runs stay quiet."""
        with patch.object(server.config, "BB_PUSH", False):
            await self.hub.watch_run(self.run_record("Complete"))
            await bb_push.send("direct", "disabled")
        await self.hub.watch_run(self.run_record("Stopped", is_aborted=True))
        self.spawn.assert_not_awaited()
        self.web.assert_awaited_once()

    async def test_unavailable_cli_and_failed_exit_warn_once(self):
        """Simultaneous duplicate observers share one attempt and one warning."""
        for missing in (True, False):
            with self.subTest(missing=missing):
                self.spawn.side_effect = FileNotFoundError() if missing else None
                self.proc.returncode = 1
                run = self.run_record("Complete")
                with self.assertLogs("aside-relay.bb-push", "WARNING") as logs:
                    await asyncio.gather(self.hub.watch_run(run), self.hub.watch_run(run))
                self.assertEqual(len(logs.records), 1)
        self.assertEqual(self.spawn.await_count, 2)

    async def test_hung_cli_does_not_hold_completion_and_is_reaped(self):
        """Bound child lifetime without delaying completion broadcasts or Web Push."""
        self.proc.returncode = None
        self.proc.wait = AsyncMock()

        async def hang():
            """Keep the CLI open until its deadline."""
            await asyncio.Event().wait()

        self.proc.communicate.side_effect = hang
        with patch.object(bb_push, "_TIMEOUT", .05), self.assertLogs("aside-relay.bb-push", "WARNING"):
            await self.hub.watch_run(self.run_record("Complete"))
            self.web.assert_awaited_once()
            self.proc.kill.assert_not_called()
            await asyncio.wait_for(asyncio.gather(*self.hub.bb_alerts._tasks), 1)
        self.proc.kill.assert_called_once()
        self.proc.wait.assert_awaited_once()

    async def test_sensitive_previews_and_limits_apply_before_spawn(self):
        """Never pass raw credentials or secret links in either CLI argument."""
        for value in (support.TEST_TOKEN, "Cookie: other=private", "Set-Cookie: id=private",
                      "See https://example.test/private/path", "example.test?auth=private",
                      "x" * 200 + support.TEST_TOKEN):
            await bb_push.send(value, value)
            self.assertEqual(self.deliveries()[-1], ("Conversation", "Open Aside Relay."))
        title, body = "Travel plans " * 10, "All clear " * 25
        self.native_call.return_value = {"title": title}
        await self.hub.watch_run(self.run_record(body))
        self.assertEqual(self.deliveries()[-1], (("Done: " + title)[:80], body[:180]))

    async def test_stale_suspension_at_start_and_completion_is_ignored(self):
        """A previous turn's approval must not page the owner during this turn."""
        stale = {"status": "suspended", "suspension": {"kind": "approval", "id": "previous"}}
        await self.watch_states(self.run_record("New answer"), [stale, {"status": "suspended"}, stale], stale)
        self.assertEqual(self.deliveries(), [("Done: Travel", "New answer")])

    async def test_changed_approval_ids_and_final_draft_each_notify(self):
        """Two distinct live approvals and the final draft have independent receipts."""
        previous, first, second = [
            {"suspension": {"kind": "approval", "id": identity}} for identity in ("old", "first", "second")
        ]
        run = self.run_record('~~~gmail-draft\n{"subject":"Hello"}\n~~~')
        await self.watch_states(run, [previous, first, first, second, second], second)
        self.assertEqual(self.deliveries(), [
            ("Needs you: Travel", "Your input is needed."),
            ("Needs you: Travel", "Your input is needed."),
            ("Needs you: Travel", "A draft is ready for approval."),
        ])

    async def test_bb_exception_still_delivers_web_push(self):
        """Exercise the existing Web Push path when bb preparation raises."""
        run = self.run_record("Finished writing")
        with patch.object(self.hub.bb_alerts, "notify", side_effect=ValueError("test")), \
                self.assertLogs("aside-relay", "WARNING"):
            await self.hub.watch_run(run)
        self.web.assert_awaited_once_with(support.SESSION_ID, run.stream_id, text="Finished writing",
                                          title="Travel", has_error=False)

    async def test_missing_answer_and_token_like_preview_words(self):
        """Only answer text can supply a Done preview, and token words are removed before truncation."""
        run = self.run_record("", output="private CLI diagnostics")
        with patch.object(server.sessions, "load_messages", new_callable=AsyncMock, return_value=([], 0)):
            await self.hub.watch_run(run)
        self.assertEqual(self.deliveries(), [("Done: Travel", "Finished")])
        for token in ("0123456789abcdef01234567", "ghp_abc", "sk-abc", "xoxb-abc"):
            await bb_push.send(f"Travel {token} plans", f"All {token} clear")
            self.assertEqual(self.deliveries()[-1], ("Travel plans", "All clear"))

    async def test_replayed_failure_retries_once(self):
        """Release failures for one retry, then suppress replays after either retry outcome."""
        for retry_code in (0, 1):
            run = self.run_record("Answer")
            self.spawn.reset_mock()
            self.proc.returncode = 1
            with self.assertLogs("aside-relay.bb-push", "WARNING"):
                await self.hub.watch_run(run)
            self.proc.returncode = retry_code
            await self.hub.watch_run(run)
            await self.hub.watch_run(run)
            self.assertEqual(self.spawn.await_count, 2)

    async def test_sender_extends_only_the_child_path(self):
        """Find Node under launchd and preserve path precedence with custom directories."""
        defaults = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
        for parent, expected in (
            ({}, defaults),
            ({"PATH": ""}, defaults),
            ({"PATH": "/bin:/opt/homebrew/bin:/bin"}, "/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin"),
            ({"PATH": "/first:/bin", "AR_BB_PATH_EXTRA": "/custom:/bin:/custom"}, "/first:/bin:/custom"),
        ):
            with self.subTest(parent=parent), patch.dict(os.environ, {"HOME": "/example", **parent}, clear=True):
                await bb_push.send("Title", "Body")
                self.assertEqual(self.spawn.await_args.kwargs["env"], {**os.environ, "PATH": expected})
                self.assertEqual(os.environ.get("PATH"), parent.get("PATH"))

    async def test_option_like_title_and_body_are_single_cli_arguments(self):
        """Text beginning with a dash stays attached to its named CLI option."""
        await bb_push.send("--help", "- list item test")
        self.assertEqual(self.spawn.await_args.args, (
            "/mock/bb", "push-notifications", "send", "--title=--help", "--body=- list item test", "--json",
        ))

    def test_examples_and_read_only_cards_do_not_request_approval(self):
        """Only completed, actionable draft cards represent an approval."""
        for text in ('```gmail-draft\n{}\n', '````md\n```gmail-draft\n{}\n```\n````',
                     '```gmail-draft\nbad json\n```', '```x-post\n{}\n```'):
            self.assertFalse(bb_push.has_draft(text))


class SlidingCookieTests(support.IsolatedBackendTest):
    async def test_renewal_preserves_immutable_media_and_upload_cache_lifetimes(self):
        """File responses remain privately cacheable and unmarked responses get no-store."""
        path = self.root / "image.png"
        path.write_bytes(b"test image")
        self.enterContext(patch.object(server.sessions, "media_path", return_value=path))
        self.enterContext(patch.object(server.uploads, "path_of", return_value=path))
        self.enterContext(patch.object(server.uploads, "metadata", return_value={"mime": "image/png"}))
        self.enterContext(patch.object(server.push_notifications, "public_key", return_value="public"))
        async with support.api_client() as client:
            client.headers.clear()
            client.cookies.set(server.COOKIE, support.TEST_TOKEN)
            for url, policy in (("/api/media/image", "private, max-age=31536000, immutable"),
                                ("/api/upload/image", "private, max-age=31536000, immutable"),
                                ("/api/push/config", "private, no-store")):
                response = await client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["cache-control"], policy)
                self.assertIn("Max-Age=15552000", response.headers["set-cookie"])

    async def test_cookie_requests_refresh_same_credential_on_http_and_https(self):
        """Cookie login slides on repeated requests with the original security attributes."""
        async with support.api_client() as client:
            client.headers.clear()
            self.enterContext(patch.object(server.push_notifications, "public_key", return_value="public"))
            for scheme in ("http", "https", "https"):
                response = await client.get(f"{scheme}://isolated-tests.local/api/push/config",
                                            headers={"cookie": f"ar_token={support.TEST_TOKEN}"})
                self.assertEqual(response.status_code, 200)
                cookie = SimpleCookie(response.headers["set-cookie"])["ar_token"]
                self.assertEqual(cookie.value, support.TEST_TOKEN)
                self.assertEqual(cookie["max-age"], "15552000")
                self.assertEqual(cookie["samesite"], "lax")
                self.assertEqual(cookie["path"], "/")
                self.assertTrue(cookie["httponly"])
                self.assertEqual(bool(cookie["secure"]), scheme == "https")
            response = await client.post("/api/auth", headers={"cookie": f"ar_token={support.TEST_TOKEN}"})
            self.assertEqual(len(response.headers.get_list("set-cookie")), 1)

    async def test_cookie_renewal_requires_cookie_authentication(self):
        """A valid cookie cannot override a rejected bearer or renew a bearer-only request."""
        async with support.api_client() as client:
            for auth, expected in ((support.TEST_TOKEN, 404), ("invalid", 401)):
                response = await client.get("/api/run-requests/missing", headers={
                    "authorization": "Bearer " + auth, "cookie": f"ar_token={support.TEST_TOKEN}"})
                self.assertEqual(response.status_code, expected)
                if expected == 401:
                    self.assertEqual(SimpleCookie(response.headers["set-cookie"])["ar_token"]["max-age"], "0")
                else:
                    self.assertNotIn("set-cookie", response.headers)

    def test_secure_websocket_cookie_renewal(self):
        """A cookie-authenticated secure WebSocket renews at its handshake."""
        client = TestClient(server.app)
        self.addCleanup(client.close)
        client.cookies.set(server.COOKIE, support.TEST_TOKEN)
        with client.websocket_connect("wss://testserver/ws") as socket:
            cookie = SimpleCookie(dict(socket.extra_headers)[b"set-cookie"].decode())["ar_token"]
            self.assertEqual(cookie["max-age"], "15552000")
            self.assertTrue(cookie["secure"])
