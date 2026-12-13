"""APNs alerts for turns started outside the relay (desktop Aside, aside CLI, agent reports)."""
import asyncio
import time
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock, patch

from tests.backend import support

import apns
import run_alerts
import runner
import server
import turn_alerts

DEVICE = "c3" * 32
NOW = 1_800_000_000.0


def iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


def item(session="S1", run_id=1, status="idle", finished=True, text="All clear", waiting=False,
         abort=None, started=NOW + 5, title="Travel"):
    run = {"id": run_id, "startedAt": iso(started),
           "finalAssistantMessage": [{"role": "assistant", "content": [{"type": "text", "text": text}]}]}
    if finished:
        run["finishedAt"] = iso(started + 10)
    if abort is not None:
        run["abortReason"] = abort
    return {"id": session, "title": title, "status": status, "waiting": waiting, "latestRun": run}


class TurnWatcherTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.apns = Mock(active=True, send=AsyncMock(return_value=[apns.Result(DEVICE, 200, "ID")]))
        self.alerts = run_alerts.RunAlerts(self.apns)
        self.owned = Mock(return_value=False)
        self.watcher = turn_alerts.TurnWatcher(self.alerts, AsyncMock(), self.owned, clock=lambda: NOW)

    async def see(self, *items):
        self.watcher.observe(list(items))
        await asyncio.gather(*self.alerts._tasks)

    def deliveries(self):
        return [(call.args[0], call.args[1], call.kwargs["event"]) for call in self.apns.send.await_args_list]

    async def test_baseline_is_quiet_then_a_finished_turn_alerts_once(self):
        await self.see(item(finished=False, status="running"), item("S2", 7))
        await self.see(item(), item("S2", 7))
        await self.see(item(), item("S2", 7))
        self.assertEqual(self.deliveries(), [("Done: Travel", "All clear", "Done")])
        self.assertEqual(self.apns.send.await_args.kwargs["session_id"], "S1")
        self.assertEqual(self.apns.send.await_args.kwargs["run_id"], "turn-1")

    async def test_short_turn_between_polls_and_new_chat_alert(self):
        await self.see(item())
        await self.see(item(run_id=2, text="Second"), item("NEW", 9, text="Fresh chat"))
        self.assertEqual(self.deliveries(), [("Done: Travel", "Second", "Done"),
                                             ("Done: Travel", "Fresh chat", "Done")])

    async def test_failed_draft_and_user_stop(self):
        await self.see(item(finished=False, status="running"), item("S2", 1, finished=False, status="running"),
                       item("S3", 1, finished=False, status="running"))
        await self.see(item(status="errored", abort={"kind": "error", "error": "Request timed out."}),
                       item("S2", 1, text='Here:\n```gmail-draft\n{"subject":"Hi"}\n```'),
                       item("S3", 1, status="interrupted", abort={"kind": "aborted-by-user"}))
        self.assertEqual(self.deliveries(), [("Failed: Travel", "Request timed out.", "Failed"),
                                             ("Needs you: Travel", "A draft is ready for approval.", "Needs you")])

    async def test_waiting_then_finish_each_alert(self):
        await self.see(item(finished=False, status="running"))
        await self.see(item(finished=False, status="running", waiting=True))
        await self.see(item(finished=False, status="running", waiting=True))
        await self.see(item(text="Booked"))
        self.assertEqual(self.deliveries(), [("Needs you: Travel", "Your input is needed.", "Needs you"),
                                             ("Done: Travel", "Booked", "Done")])

    async def test_distinct_approval_id_alerts_within_the_same_turn(self):
        awaiting = item(finished=False, status="running")
        first = {**awaiting, "suspension": {"kind": "approval", "id": "first"}}
        second = {**awaiting, "suspension": {"kind": "approval", "toolCallId": "second"}}
        await self.see(awaiting)
        await self.see(first)
        await self.see(second)
        await self.see(second)
        self.assertEqual(self.deliveries(),
                         [("Needs you: Travel", "Your input is needed.", "Needs you")] * 2)

    async def test_approval_id_survives_a_suspended_poll_without_metadata(self):
        running = item(finished=False, status="running")
        suspended = item(finished=False, status="suspended")
        approval = {"kind": "approval", "id": "same"}
        await self.see(running)
        await self.see({**suspended, "suspension": approval})
        await self.see(suspended)
        await self.see({**item(run_id=2, finished=False, status="suspended"), "suspension": approval})

        self.assertEqual([call.kwargs["run_id"] for call in self.apns.send.await_args_list], ["turn-1"])

    async def test_approval_metadata_arriving_during_a_wait_does_not_alert_again(self):
        running = item(finished=False, status="running")
        suspended = item(finished=False, status="suspended")
        first = {**suspended, "suspension": {"kind": "approval", "id": "first"}}
        second = {**suspended, "suspension": {"kind": "approval", "id": "second"}}
        await self.see(running)
        await self.see(suspended)
        await self.see(first)

        self.assertEqual([call.kwargs["run_id"] for call in self.apns.send.await_args_list], ["turn-1"])

        await self.see(second)

        self.assertEqual([call.kwargs["run_id"] for call in self.apns.send.await_args_list],
                         ["turn-1", "turn-1"])

    async def test_anonymous_wait_alerts_after_leaving_wait_and_on_a_new_turn(self):
        running = item(finished=False, status="running")
        awaiting = {**running, "waiting": True}
        await self.see(running)
        await self.see(awaiting)
        await self.see(awaiting)
        await self.see(running)
        await self.see(awaiting)
        await self.see(item(run_id=2, finished=False, status="running", waiting=True))
        self.assertEqual([call.kwargs["run_id"] for call in self.apns.send.await_args_list],
                         ["turn-1", "turn-1", "turn-2"])

    async def test_relay_runs_are_skipped_and_unknown_ownership_waits(self):
        await self.see(item(finished=False, status="running"), item("S2", 1, finished=False, status="running"))
        self.owned.side_effect = lambda session, _started: True if session == "S1" else None
        await self.see(item(), item("S2", 1))
        self.assertEqual(self.deliveries(), [])
        self.owned.side_effect = None
        self.owned.return_value = False
        await self.see(item(), item("S2", 1))
        self.assertEqual(self.deliveries(), [("Done: Travel", "All clear", "Done")])
        self.assertEqual(self.apns.send.await_args.kwargs["session_id"], "S2")

    async def test_provisional_turn_and_idle_without_finish_stay_quiet(self):
        """A new chat's placeholder run (id 0) and an idle row without finishedAt are not answers."""
        await self.see(item())
        await self.see(item(), item("NEW", 0), item("S2", 5, finished=False, status="idle"))
        self.assertEqual(self.deliveries(), [])
        await self.see(item(), item("NEW", 12, text="Real answer"), item("S2", 5, text="Later"))
        self.assertEqual(self.deliveries(), [("Done: Travel", "Real answer", "Done"),
                                             ("Done: Travel", "Later", "Done")])

    async def test_old_chat_reentering_the_window_stays_quiet(self):
        await self.see(item())
        await self.see(item(), item("OLD", 3, started=NOW - 3600))
        self.assertEqual(self.deliveries(), [])

    async def test_no_registered_iphone_sends_nothing(self):
        self.apns.active = False
        await self.see(item(finished=False, status="running"))
        await self.see(item())
        self.apns.send.assert_not_awaited()

    async def test_poll_uses_the_phone_chat_filter(self):
        await self.watcher.poll()
        value = self.watcher.list_items.await_args.args[0]
        self.assertEqual({key: value[key] for key in ("parent", "archived", "ephemeral", "routines", "coders")},
                         {"parent": "root", "archived": "exclude", "ephemeral": "exclude",
                          "routines": "exclude", "coders": "exclude"})


class RelayOwnershipTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(runner._runs, clear=True))
        self.enterContext(patch.object(runner, "_orphans", []))

    def relay_run(self, started, finished=None):
        run = runner.Run(support.SESSION_ID, "prompt", Mock(), -1, "unused", started_at=started,
                         finished_at=finished)
        runner._runs[support.SESSION_ID] = run
        return run

    def test_turn_inside_a_relay_run_belongs_to_the_relay(self):
        now = time.time()
        self.relay_run(now - 60, now - 30)
        self.assertTrue(server._relay_owns_turn(support.SESSION_ID, now - 59))
        self.assertFalse(server._relay_owns_turn(support.SESSION_ID, now - 10))
        self.assertFalse(server._relay_owns_turn("other", now - 59))

    def test_unresolved_relay_run_defers(self):
        runner._orphans.append(runner.Run(None, "prompt", Mock(), -1, "unused"))
        self.assertIsNone(server._relay_owns_turn("any", time.time()))

    def test_displaced_ownership_is_bounded_and_cleared_on_forget(self):
        def finish(session_id, started):
            runner._runs[session_id] = runner.Run(
                session_id, "prompt", Mock(), -1, "unused", started_at=started, finished_at=started + 1,
            )

        sid = support.SESSION_ID
        with patch.object(runner, "_RUN_HISTORY_PER_SESSION", 2), patch.object(runner, "_RUN_HISTORY_SESSIONS", 1):
            for started in (10, 20, 30, 40):
                finish(sid, started)
            self.assertFalse(server._relay_owns_turn(sid, 10))
            self.assertTrue(server._relay_owns_turn(sid, 20))
            with patch.dict(runner._runs, clear=True):
                self.assertFalse(server._relay_owns_turn(sid, 20))
            self.assertFalse(server._relay_owns_turn(sid, 20))
            self.assertTrue(server._relay_owns_turn(sid, 40))
            finish(sid, 50)
            finish("other", 60)
            finish("other", 70)
            self.assertFalse(server._relay_owns_turn(sid, 40))
            self.assertTrue(server._relay_owns_turn("other", 60))
            runner._runs.forget("other")
            self.assertFalse(server._relay_owns_turn("other", 60))
            self.assertFalse(server._relay_owns_turn("other", 70))

    async def test_relay_run_and_daemon_watcher_alert_once(self):
        """Hub alerts the relay run; the watcher sees the same daemon turn and stays quiet."""
        self.enterContext(patch.object(server.config, "JSONL_POLL_SEC", 0))
        self.enterContext(patch.object(server.push_notifications, "complete", new_callable=AsyncMock))
        device = Mock(active=True, send=AsyncMock(return_value=[apns.Result(DEVICE, 200, "ID")]))
        hub = server.Hub()
        hub.run_alerts.apns = device
        self.native_call.side_effect = None
        self.native_call.return_value = {"title": "Travel", "status": "idle"}
        started = time.time() - 1
        watcher = turn_alerts.TurnWatcher(hub.run_alerts, AsyncMock(), server._relay_owns_turn,
                                          clock=lambda: started - 30)
        watcher.observe([item(support.SESSION_ID, 40, finished=False, status="running", started=started)])
        run = self.relay_run(started)
        run.stream_complete = True
        run.stream_snapshot = {"done": True, "text": "All clear"}
        run.finished_at = time.time()
        await hub.watch_run(run)
        watcher.observe([item(support.SESSION_ID, 40, started=started)])
        await asyncio.gather(*hub.run_alerts._tasks)
        self.assertEqual([call.args[0] for call in device.send.await_args_list], ["Done: Travel"])
        self.assertNotEqual(device.send.await_args.kwargs["run_id"], "turn-40")
