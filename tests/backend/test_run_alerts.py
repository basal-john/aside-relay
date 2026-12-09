"""Lock-screen run alerts over APNs only, Web Push switch, and sliding login regression tests."""
import asyncio
import time
from http.cookies import SimpleCookie
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from tests.backend import support

from fastapi.testclient import TestClient

import apns
import config
import run_alerts
import runner
import server

ROOT = Path(__file__).resolve().parents[2]
DEVICE = "a1" * 32


def accepted(*_args, **_kwargs):
    return [apns.Result(DEVICE, 200, "APNS-ID")]


class RunAlertTests(support.IsolatedBackendTest):
    def setUp(self):
        """Isolate APNs and Web Push while exercising the real run watcher."""
        super().setUp()
        self.enterContext(patch.object(server.config, "JSONL_POLL_SEC", 0))
        self.enterContext(patch.object(server, "_SUSPENSION_POLL_SEC", .001))
        self.web = self.enterContext(patch.object(server.push_notifications, "complete", new_callable=AsyncMock))
        self.apns = Mock(active=True, send=AsyncMock(side_effect=accepted))
        self.spawn = self.enterContext(patch("asyncio.create_subprocess_exec", new_callable=AsyncMock,
                                             side_effect=AssertionError("Run alerts must not spawn a process.")))
        self.hub = server.Hub()
        self.hub.run_alerts.apns = self.apns
        self.native_call.side_effect = None
        self.native_call.return_value = {"title": "Travel", "status": "idle"}

    def run_record(self, text: str, **fields) -> runner.Run:
        """Build a finished, identified run as seen by Hub.watch_run."""
        return runner.Run(support.SESSION_ID, "prompt", Mock(), -1, "unused", stream_complete=True,
                          stream_snapshot={"done": True, "text": text}, finished_at=time.time(), **fields)

    def deliveries(self):
        """Read only the title and body that would appear on the iPhone."""
        return [(call.args[0], call.args[1]) for call in self.apns.send.await_args_list]

    async def settle(self):
        await asyncio.gather(*self.hub.run_alerts._tasks)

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
        await self.settle()

    async def test_duplicate_terminal_events_send_once_per_session_run_and_event(self):
        """Duplicate watchers race on one outcome, and a later run can still notify."""
        done = self.run_record("  All clear  \nDetail")
        failed = self.run_record("ignore", exit_code=1, error=runner.BROWSER_DISCONNECTED_MESSAGE)
        draft = self.run_record('Review:\n```slack-message-draft\n{"draft":"hello"}\n```')
        for run in (done, failed, draft):
            await asyncio.gather(self.hub.watch_run(run), self.hub.watch_run(run))
        await self.settle()
        self.assertEqual(self.deliveries(), [
            ("Done: Travel", "All clear"), ("Failed: Travel", runner.BROWSER_DISCONNECTED_MESSAGE),
            ("Needs you: Travel", "A draft is ready for approval."),
        ])
        self.assertEqual(self.apns.send.await_args_list[0].kwargs,
                         {"session_id": support.SESSION_ID, "run_id": done.stream_id, "event": "Done"})
        self.assertEqual(self.web.await_count, 6)
        done.session_id = "another-session"
        await self.hub.watch_run(done)
        await self.settle()
        self.assertEqual(len(self.deliveries()), 4)
        self.spawn.assert_not_awaited()

    async def test_live_suspension_notifies_before_exit_then_completion_notifies(self):
        """The locked phone can act on a pending native question before the CLI exits."""
        run = self.run_record("Answer saved")
        run.finished_at = None
        started = asyncio.Event()
        self.native_call.side_effect = [{"status": "running"},
                                        {"title": "Travel", "suspension": {"kind": "ask-user-question"}}]

        async def sending(*args, **kwargs):
            """Signal the APNs send while the run is waiting for input."""
            started.set()
            return accepted()

        self.apns.send.side_effect = sending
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
        await self.settle()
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
        tracker = run_alerts.SuspensionTracker()
        tracker.observe({"status": "running"})
        with patch.object(runner, "get_run", return_value=following):
            await self.hub._push_answer(first.session_id, first, tracker)
            await self.settle()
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
        await self.settle()
        self.assertEqual(self.deliveries(), [("Needs you: New response", "A draft is ready for approval.")])
        self.web.assert_awaited_once_with(support.SESSION_ID, run.stream_id, text=draft,
                                          title="New response", has_error=False)

    async def test_no_registered_iphone_and_owner_abort_stay_quiet(self):
        """Without a registered iPhone nothing is sent, and manually stopped runs stay quiet."""
        self.apns.active = False
        self.assertFalse(self.hub.run_alerts.enabled)
        self.assertFalse(run_alerts.RunAlerts().enabled)
        await self.hub.watch_run(self.run_record("Complete"))
        self.apns.active = True
        await self.hub.watch_run(self.run_record("Stopped", is_aborted=True))
        await self.settle()
        self.apns.send.assert_not_awaited()
        self.web.assert_awaited_once()

    async def test_apns_failure_is_logged_once_and_nothing_else_is_tried(self):
        """Rejected or raising APNs sends are logged once per event, with no other transport."""
        for failure in (RuntimeError("boom"), [apns.Result(DEVICE, 403, None, "InvalidProviderToken")], []):
            with self.subTest(failure=failure):
                self.apns.send.reset_mock()
                self.apns.send.side_effect = failure if isinstance(failure, Exception) else None
                self.apns.send.return_value = failure
                run = self.run_record("Complete")
                with self.assertLogs("aside-relay.run-alerts", "WARNING") as logs:
                    await asyncio.gather(self.hub.watch_run(run), self.hub.watch_run(run))
                    await self.settle()
                self.assertEqual(len(logs.records), 1)
                self.assertIn("APNs alert not delivered", logs.output[0])
                self.apns.send.assert_awaited_once()
        self.spawn.assert_not_awaited()

    async def test_hung_apns_send_does_not_hold_completion(self):
        """A slow APNs request neither delays the completion broadcast nor Web Push."""
        release = asyncio.Event()

        async def hang(*_args, **_kwargs):
            await release.wait()
            return accepted()

        self.apns.send.side_effect = hang
        await asyncio.wait_for(self.hub.watch_run(self.run_record("Complete")), 1)
        self.web.assert_awaited_once()
        self.assertEqual(len(self.hub.run_alerts._tasks), 1)
        release.set()
        await asyncio.wait_for(self.settle(), 1)
        self.assertEqual(self.deliveries(), [("Done: Travel", "Complete")])

    async def test_sensitive_previews_and_limits_apply_before_sending(self):
        """Never put raw credentials or secret links on the lock screen."""
        for value in (support.TEST_TOKEN, "Cookie: other=private", "Set-Cookie: id=private",
                      "See https://example.test/private/path", "example.test?auth=private",
                      "x" * 200 + support.TEST_TOKEN):
            self.assertEqual(run_alerts.render(value, value), ("Conversation", "Open Aside Relay."))
        title, body = "Travel plans " * 10, "All clear " * 25
        self.native_call.return_value = {"title": title}
        await self.hub.watch_run(self.run_record(body))
        await self.settle()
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

    async def test_alert_exception_still_delivers_web_push(self):
        """The Web Push path survives a failure while preparing the APNs alert."""
        run = self.run_record("Finished writing")
        with patch.object(self.hub.run_alerts, "notify", side_effect=ValueError("test")), \
                self.assertLogs("aside-relay", "WARNING"):
            await self.hub.watch_run(run)
        self.web.assert_awaited_once_with(support.SESSION_ID, run.stream_id, text="Finished writing",
                                          title="Travel", has_error=False)

    async def test_web_push_switch_off_skips_completion_and_refuses_subscriptions(self):
        """With Web Push off, APNs still alerts and a PWA cannot subscribe again."""
        with patch.object(server.config, "WEB_PUSH", False):
            await self.hub.watch_run(self.run_record("Complete"))
            await self.settle()
            async with support.api_client() as client:
                response = await client.put("/api/push/subscriptions", json={"subscription": {}, "origin": "x"})
        self.assertEqual(response.status_code, 410)
        self.web.assert_not_awaited()
        self.assertEqual(self.deliveries(), [("Done: Travel", "Complete")])

    async def test_missing_answer_and_token_like_preview_words(self):
        """Only answer text can supply a Done preview, and token words are removed before truncation."""
        run = self.run_record("", output="private CLI diagnostics")
        with patch.object(server.sessions, "load_messages", new_callable=AsyncMock, return_value=([], 0)):
            await self.hub.watch_run(run)
        await self.settle()
        self.assertEqual(self.deliveries(), [("Done: Travel", "Finished")])
        for token in ("0123456789abcdef01234567", "ghp_abc", "sk-abc", "xoxb-abc"):
            self.assertEqual(run_alerts.render(f"Travel {token} plans", f"All {token} clear"),
                             ("Travel plans", "All clear"))

    async def test_replayed_failure_retries_once(self):
        """Release failures for one retry, then suppress replays after either retry outcome."""
        rejected = [apns.Result(DEVICE, 500, None, "InternalServerError")]
        for retry in (accepted(), rejected):
            run = self.run_record("Answer")
            self.apns.send.reset_mock()
            self.apns.send.side_effect = None
            self.apns.send.return_value = rejected
            with self.assertLogs("aside-relay.run-alerts", "WARNING"):
                await self.hub.watch_run(run)
                await self.settle()
            self.apns.send.return_value = retry
            for _ in range(2):
                await self.hub.watch_run(run)
                await self.settle()
            self.assertEqual(self.apns.send.await_count, 2)

    def test_examples_and_read_only_cards_do_not_request_approval(self):
        """Only completed, actionable draft cards represent an approval."""
        for text in ('```gmail-draft\n{}\n', '````md\n```gmail-draft\n{}\n```\n````',
                     '```gmail-draft\nbad json\n```', '```x-post\n{}\n```'):
            self.assertFalse(run_alerts.has_draft(text))


class NoBbPushTests(support.IsolatedBackendTest):
    def test_no_code_path_can_send_a_bb_push(self):
        """bb is gone as a notification channel: no module, setting, or CLI call remains."""
        self.assertFalse((ROOT / "bb_push.py").exists())
        for name in ("BB_PUSH", "BB_BIN"):
            self.assertFalse(hasattr(config, name), name)
        for path in [*ROOT.glob("*.py"), *ROOT.glob("scripts/**/*.py"), *ROOT.glob("deploy/**/*"),
                     ROOT / "README.md"]:
            if path.is_file():
                text = path.read_text(errors="ignore")
                for marker in ("bb_push", "push-notifications", "AR_BB_"):
                    self.assertNotIn(marker, text, f"{path.relative_to(ROOT)} mentions {marker}")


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
