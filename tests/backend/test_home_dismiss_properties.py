from __future__ import annotations

import asyncio
import datetime as dt
import json
import random
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

import home_snapshot
import home_vetting


def _sample_snapshot(
    *,
    date_str: str = "2026-12-17",
    epoch: float = 1797498000.0,
    personal_needs: list[dict] | None = None,
    personal_coming_up: list[dict] | None = None,
    personal_routines: list[dict] | None = None,
    personal_mail: list[dict] | None = None,
    work_commitments: list[dict] | None = None,
    work_slack: list[dict] | None = None,
    work_slack_meta: dict | None = None,
    work_coming_up: list[dict] | None = None,
) -> dict:
    return {
        "version": home_snapshot.SNAPSHOT_VERSION,
        "generatedAt": f"{date_str}T10:00:00+01:00",
        "generatedAtEpoch": epoch,
        "date": date_str,
        "dateLabel": "Thursday, Dec 17",
        "stale": False,
        "refreshing": False,
        "sources": {},
        "vetting": {
            "ok": True,
            "model": "test",
            "vettedAt": f"{date_str}T10:00:00+01:00",
            "suppressedWork": 1,
            "suppressedPersonal": 0,
            "suppressed": [{"scope": "work", "id": "secret-work-id", "title": "Confidential work task"}],
        },
        "freshness": {
            "expiredWork": 1,
            "expired": [{"id": "secret-work-expired", "title": "Confidential expired"}],
            "relabelled": [],
        },
        "scopes": {
            "work": {
                "followups": [],
                "commitments": list(work_commitments or []),
                "slackActions": list(work_slack or []),
                **({"slackMeta": work_slack_meta} if work_slack_meta is not None else {}),
                **({"comingUp": list(work_coming_up)} if work_coming_up is not None else {}),
                "oneOnOnes": [],
                "later": [],
                "todo": [],
                "counts": {},
            },
            "personal": {
                "overdue": [],
                "needsMe": list(personal_needs or []),
                "comingUp": list(personal_coming_up or []),
                "routines": list(personal_routines or []),
                "mailWatch": list(personal_mail or []),
                "later": list(personal_mail or []),
                "todo": list(personal_needs or []),
                "counts": {},
            },
        },
    }


class HomeDismissPropertiesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="home-dismiss-pbt-")
        self.root = Path(self._tmp.name)
        self.snap_path = self.root / "home-snapshot.json"
        self.dismiss_path = self.root / "home-dismissed.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def test_concurrent_dismiss_and_undismiss_never_lose_updates(self) -> None:
        snap = _sample_snapshot(
            personal_needs=[
                {"id": f"due:item-{i}", "source": "Due", "title": f"Task number {i}", "age": "Today", "kind": "due"}
                for i in range(12)
            ]
        )
        home_snapshot._write_snapshot_atomic_sync(self.snap_path, snap)
        store = home_snapshot.HomeSnapshotStore(snapshot_path=self.snap_path, dismissed_path=self.dismiss_path)

        with mock.patch.object(home_snapshot, "complete_apple_reminder", new=mock.AsyncMock(return_value=False)):
            await asyncio.gather(*(store.dismiss(f"due:item-{i}", scope="personal") for i in range(12)))

        rev, items, _ = home_snapshot._read_dismissed_state_sync(self.dismiss_path, strict=True)
        self.assertEqual(set(items.keys()), {f"due:item-{i}" for i in range(12)})
        self.assertGreaterEqual(rev, 12)

        # Interleave concurrent dismiss of new items + undismiss of even items + legacy migration!
        legacy_snap = _sample_snapshot(
            work_commitments=[
                {
                    "id": "ledger-todo:abc",
                    "_legacyId": "ledger-todo:0",
                    "title": "Send Q1 plan",
                    "source": "Ledger",
                    "timeline": "Today",
                    "timelineKind": "today",
                }
            ]
        )
        with mock.patch.object(home_snapshot, "complete_apple_reminder", new=mock.AsyncMock(return_value=False)):
            await asyncio.gather(
                store.dismiss("due:item-100", scope="personal"),
                store.dismiss("due:item-101", scope="personal"),
                store.undismiss("due:item-0", scope="personal"),
                store.undismiss("due:item-2", scope="personal"),
                asyncio.to_thread(home_snapshot._migrate_legacy_dismissed_sync, legacy_snap, self.dismiss_path),
            )
        _, final_items, _ = home_snapshot._read_dismissed_state_sync(self.dismiss_path, strict=True)
        self.assertIn("due:item-100", final_items)
        self.assertIn("due:item-101", final_items)
        self.assertNotIn("due:item-0", final_items)
        self.assertNotIn("due:item-2", final_items)
        for odd in range(1, 12, 2):
            self.assertIn(f"due:item-{odd}", final_items)

    async def test_source_key_and_canonical_fingerprint_survive_rephrase_and_bucket_rollover(self) -> None:
        slack_url = "https://example.slack.com/archives/C01ABCDE/p1765900123456789"
        snap1 = _sample_snapshot(
            work_slack=[
                {
                    "id": "slack-todo:T1:1765900123.456789",
                    "source": "Slack",
                    "title": "Reply to Morgan about Q1 QA budget",
                    "age": "Today",
                    "kind": "reply",
                    "url": slack_url,
                }
            ],
            personal_coming_up=[
                {
                    "id": "due:11111111-2222-3333-4444-555555555555",
                    "source": "Due",
                    "title": "Pack passport and boarding passes",
                    "age": "Tomorrow",
                    "kind": "due",
                    "ts": 1797580000,
                }
            ],
        )
        home_snapshot._write_snapshot_atomic_sync(self.snap_path, snap1)
        store = home_snapshot.HomeSnapshotStore(snapshot_path=self.snap_path, dismissed_path=self.dismiss_path)

        with mock.patch.object(home_snapshot, "complete_apple_reminder", new=mock.AsyncMock(return_value=False)):
            await store.dismiss("slack-todo:T1:1765900123.456789", scope="work")
            await store.dismiss("due:11111111-2222-3333-4444-555555555555", scope="personal")

        # Now feed switches Slack representation + rephrases title, and moves reminder from comingUp/Tomorrow -> needsMe/Today with new ID!
        snap2 = _sample_snapshot(
            epoch=1797499000.0,
            work_slack=[
                {
                    "id": "slack-dm:C01ABCDE:1765900999.000000",
                    "source": "Slack",
                    "title": "Follow up with Morgan on revised budget numbers",
                    "age": "16 Dec",
                    "kind": "reply",
                    "url": slack_url,
                }
            ],
            personal_needs=[
                {
                    "id": "due:rebuilt-id-999",
                    "source": "Due",
                    "title": "Pack passport and boarding passes",
                    "age": "Today",
                    "kind": "due",
                    "ts": 1797580000,
                }
            ],
        )
        home_snapshot._write_snapshot_atomic_sync(self.snap_path, snap2)
        store.reset_memory()

        w_resp = await store.get("work", auto_refresh=False)
        self.assertEqual(w_resp["slackActions"], [], "Slack item with same archive URL sourceKey must stay dismissed even after ID + title rewrite")
        p_resp = await store.get("personal", auto_refresh=False)
        self.assertEqual(p_resp["needsMe"], [], "Item moving comingUp/Tomorrow -> needsMe/Today must stay dismissed via canonical fingerprint")

    async def test_scope_isolation_and_routine_next_day_recurrence(self) -> None:
        snap_day1 = _sample_snapshot(
            date_str="2026-12-17",
            work_commitments=[
                {"id": "wc:shared", "source": "Notes", "title": "Renew annual passport photo", "timeline": "Today", "timelineKind": "today"}
            ],
            personal_needs=[
                {"id": "due:shared", "source": "Due", "title": "Renew annual passport photo", "age": "Today", "kind": "due"}
            ],
            personal_routines=[
                {"id": "due:pill-uid", "source": "Routine", "title": "Pill", "age": "Today", "kind": "routine"}
            ],
        )
        home_snapshot._write_snapshot_atomic_sync(self.snap_path, snap_day1)
        store = home_snapshot.HomeSnapshotStore(snapshot_path=self.snap_path, dismissed_path=self.dismiss_path)

        fixed_day1 = dt.datetime(2026, 12, 17, 10, 0, tzinfo=dt.timezone.utc)
        with mock.patch.object(home_snapshot, "_local_now", return_value=fixed_day1), \
             mock.patch.object(home_snapshot, "complete_apple_reminder", new=mock.AsyncMock(return_value=False)):
            await store.dismiss("wc:shared", scope="work")
            await store.dismiss("due:pill-uid", scope="personal")
            p_day1 = await store.get("personal", auto_refresh=False)

        # Work dismissal MUST NOT cross-suppress identically titled Personal item!
        self.assertEqual([i["id"] for i in p_day1["needsMe"]], ["due:shared"])
        # Pill IS suppressed on Dec 17!
        self.assertEqual(p_day1["routines"], [])

        # Next day (Dec 18): Pill MUST return!
        snap_day2 = _sample_snapshot(
            date_str="2026-12-18",
            epoch=1797584400.0,
            personal_routines=[
                {"id": "due:pill-uid", "source": "Routine", "title": "Pill", "age": "Today", "kind": "routine"}
            ],
        )
        home_snapshot._write_snapshot_atomic_sync(self.snap_path, snap_day2)
        store.reset_memory()
        fixed_day2 = dt.datetime(2026, 12, 18, 9, 0, tzinfo=dt.timezone.utc)
        with mock.patch.object(home_snapshot, "_local_now", return_value=fixed_day2):
            p_day2 = await store.get("personal", auto_refresh=False)
        self.assertEqual([i["id"] for i in p_day2["routines"]], ["due:pill-uid"], "Recurring daily Pill must reappear next day")

    async def test_session_watermark_suppresses_dec_to_aside_alias_until_newer_turn(self) -> None:
        base_ts = 1797498000.0
        snap = _sample_snapshot(
            personal_needs=[
                {
                    "id": "dec:abc123",
                    "source": "Decision",
                    "title": "Singtel SIM recharge choice",
                    "age": "2h",
                    "kind": "decision",
                    "sessionId": "sess-singtel-1",
                    "ts": base_ts,
                }
            ]
        )
        home_snapshot._write_snapshot_atomic_sync(self.snap_path, snap)
        store = home_snapshot.HomeSnapshotStore(snapshot_path=self.snap_path, dismissed_path=self.dismiss_path)
        await store.dismiss("dec:abc123", scope="personal")

        # Now snapshot emits aside:sess-singtel-1 with same timestamp -> MUST stay suppressed!
        snap_alias = _sample_snapshot(
            epoch=base_ts + 10,
            personal_needs=[
                {
                    "id": "aside:sess-singtel-1",
                    "source": "Aside",
                    "title": "Singtel chat",
                    "age": "2h",
                    "kind": "action",
                    "sessionId": "sess-singtel-1",
                    "ts": base_ts,
                }
            ],
        )
        home_snapshot._write_snapshot_atomic_sync(self.snap_path, snap_alias)
        store.reset_memory()
        resp_same = await store.get("personal", auto_refresh=False)
        self.assertEqual(resp_same["needsMe"], [], "aside:<sid> alias at same ts must stay suppressed")
        self.assertTrue(any(s["sessionId"] == "sess-singtel-1" for s in resp_same["dismissedSessions"]))

        # Newer turn (+120s) on the same session SHOULD appear!
        snap_newer = _sample_snapshot(
            epoch=base_ts + 200,
            personal_needs=[
                {
                    "id": "dec:newer999",
                    "source": "Decision",
                    "title": "New question in Singtel chat",
                    "age": "now",
                    "kind": "decision",
                    "sessionId": "sess-singtel-1",
                    "ts": base_ts + 120,
                }
            ],
        )
        home_snapshot._write_snapshot_atomic_sync(self.snap_path, snap_newer)
        store.reset_memory()
        resp_newer = await store.get("personal", auto_refresh=False)
        self.assertEqual([i["id"] for i in resp_newer["needsMe"]], ["dec:newer999"])

    async def test_undismiss_reopens_completed_apple_reminder_and_clears_aliases(self) -> None:
        uid = "8ECBD0E4-A122-4162-932F-2321AD4FF6A1"
        snap = _sample_snapshot(
            personal_needs=[
                {"id": f"due:{uid}", "source": "Due", "title": "Book airport taxi van", "age": "Today", "kind": "due"}
            ]
        )
        home_snapshot._write_snapshot_atomic_sync(self.snap_path, snap)
        store = home_snapshot.HomeSnapshotStore(snapshot_path=self.snap_path, dismissed_path=self.dismiss_path)

        complete_mock = mock.AsyncMock(return_value=True)
        uncomplete_mock = mock.AsyncMock(return_value=True)
        with mock.patch.object(home_snapshot, "complete_apple_reminder", new=complete_mock), \
             mock.patch.object(home_snapshot, "uncomplete_apple_reminder", new=uncomplete_mock):
            d_resp = await store.dismiss(f"due:{uid}", scope="personal")
            self.assertTrue(d_resp["reminderCompleted"])
            complete_mock.assert_awaited_once_with(f"due:{uid}")

            u_resp = await store.undismiss(f"due:{uid}", scope="personal")
            self.assertTrue(u_resp.get("reminderReopened"))
            uncomplete_mock.assert_awaited_once_with(f"due:{uid}")
            self.assertEqual([i["id"] for i in u_resp["needsMe"]], [f"due:{uid}"])

    async def test_travel_leg_clearance_persists_without_filtering_itinerary_or_completing_reminders(self) -> None:
        snap = _sample_snapshot(
            personal_coming_up=[
                {
                    "id": "cal:train",
                    "source": "Calendar",
                    "title": "Train to Frankfurt(M) Flughafen Fernbf",
                    "sourceKey": "cal-uid:train-uuid-1",
                    "age": "Tomorrow · 05:59",
                    "kind": "event",
                    "ts": 1797569940,
                },
                {
                    "id": "cal:qr70",
                    "source": "Calendar",
                    "title": "Flight to Doha (QR 70)",
                    "sourceKey": "cal-uid:qr70-uuid-2",
                    "age": "Tomorrow · 10:25",
                    "kind": "event",
                    "ts": 1797585900,
                },
            ]
        )
        home_snapshot._write_snapshot_atomic_sync(self.snap_path, snap)
        store = home_snapshot.HomeSnapshotStore(snapshot_path=self.snap_path, dismissed_path=self.dismiss_path)

        tomorrow_iso = (dt.date.today() + dt.timedelta(days=1)).isoformat()
        day_after_iso = (dt.date.today() + dt.timedelta(days=2)).isoformat()
        complete_mock = mock.AsyncMock(return_value=True)
        with mock.patch.object(home_snapshot, "complete_apple_reminder", new=complete_mock):
            resp = await store.set_cleared_leg(
                "cal:train",
                cleared=True,
                event_date=tomorrow_iso,
                source_key=f"cal-uuid:train-uuid-1:{tomorrow_iso}",
                scope="personal",
            )
            complete_mock.assert_not_called()
            # Leg remains in comingUp so Travel Hero does NOT collapse!
            self.assertEqual([i["id"] for i in resp["comingUp"]], ["cal:train", "cal:qr70"])
            self.assertIn("cal:train", resp["clearedLegIds"])

        # Even if the Calendar event is renamed AND delayed across midnight (next date, same Calendar UUID):
        snap_renamed = _sample_snapshot(
            epoch=1797500000.0,
            personal_coming_up=[
                {
                    "id": "cal:train-renamed",
                    "source": "Calendar",
                    "title": "ICE Train to Frankfurt Airport (Platform 4)",
                    "sourceKey": f"cal-uuid:train-uuid-1:{day_after_iso}",
                    "age": "Today · 05:59",
                    "kind": "event",
                    "ts": 1797569940,
                }
            ],
        )
        home_snapshot._write_snapshot_atomic_sync(self.snap_path, snap_renamed)
        store.reset_memory()
        resp2 = await store.get("personal", auto_refresh=False)
        self.assertIn("cal:train-renamed", resp2["clearedLegIds"], "sourceKey match preserves cleared leg across Calendar renames")
        # Unclearing the renamed/midnight-delayed leg MUST remove the original cal:train entry too!
        resp3 = await store.set_cleared_leg(
            "cal:train-renamed",
            cleared=False,
            source_key=f"cal-uuid:train-uuid-1:{day_after_iso}",
            scope="personal",
        )
        self.assertNotIn("cal:train-renamed", resp3["clearedLegIds"])
        self.assertNotIn("cal:train", resp3["clearedLegIds"])

    async def test_slack_meta_open_todos_decrements_when_last_slack_action_dismissed(self) -> None:
        snap = _sample_snapshot(
            work_slack=[{"id": "slack-dm:D1:1765900001", "source": "Slack", "title": "Reply to Morgan", "age": "10m", "kind": "reply"}],
            work_slack_meta={"lastSweep": "17 Dec", "openTodos": 1, "cached": True},
        )
        home_snapshot._write_snapshot_atomic_sync(self.snap_path, snap)
        store = home_snapshot.HomeSnapshotStore(snapshot_path=self.snap_path, dismissed_path=self.dismiss_path)
        resp = await store.dismiss("slack-dm:D1:1765900001", scope="work")
        self.assertEqual(resp["slackActions"], [])
        self.assertEqual(resp["slackMeta"]["openTodos"], 0)

    def test_http_routes_cache_control_corrupt_store_503_and_work_away_redaction(self) -> None:
        now_dt = home_snapshot._local_now()
        snap = _sample_snapshot(
            date_str=now_dt.date().isoformat(),
            epoch=time.time(),
            work_commitments=[{"id": "wc:1", "source": "Huddle", "title": "Secret work deliverable", "timeline": "Today", "timelineKind": "today"}],
            personal_needs=[{"id": "due:1", "source": "Due", "title": "Buy milk", "age": "Today", "kind": "due"}],
        )
        home_snapshot._write_snapshot_atomic_sync(self.snap_path, snap)

        app = FastAPI()
        orig_store = home_snapshot.store
        test_store = home_snapshot.HomeSnapshotStore(snapshot_path=self.snap_path, dismissed_path=self.dismiss_path)
        home_snapshot.store = test_store
        try:
            app.include_router(home_snapshot.attach(lambda: None))
            client = TestClient(app)

            r_get = client.get("/api/home-snapshot?scope=personal")
            self.assertEqual(r_get.status_code, 200)
            self.assertEqual(r_get.headers.get("cache-control"), "private, no-store")

            with mock.patch.object(home_snapshot, "complete_apple_reminder", new=mock.AsyncMock(return_value=False)):
                r_dis = client.post("/api/home-snapshot/dismiss?scope=work", json={"id": "wc:1"})
                self.assertEqual(r_dis.status_code, 200)
                self.assertEqual(r_dis.headers.get("cache-control"), "private, no-store")
                self.assertGreaterEqual(r_dis.json()["dismissRevision"], 1)

            # Work Away redaction: zero Work dismissedIds, freshness, or vetting.suppressed leak!
            away_dt = dt.datetime(2027, 12, 12, 10, 0, tzinfo=dt.timezone.utc)
            with mock.patch.object(home_snapshot.work_away, "as_of_override", return_value=away_dt), \
                 mock.patch.dict("os.environ", {"ASIDE_RELAY_WORK_AWAY": "1"}):
                r_away = client.get("/api/home-snapshot?scope=work")
                body = r_away.json()
                self.assertEqual(body["workAway"]["state"], "away")
                self.assertEqual(body["dismissedIds"], [])
                self.assertEqual(body["dismissedSessions"], [])
                self.assertEqual(body["freshness"]["expired"], [])
                self.assertEqual(body["vetting"]["suppressed"], [])

            # Travel leg routes
            tomorrow_iso = (dt.date.today() + dt.timedelta(days=1)).isoformat()
            r_leg = client.post("/api/home-snapshot/travel-leg?scope=personal", json={"id": "cal:train", "eventDate": tomorrow_iso})
            self.assertEqual(r_leg.status_code, 200)
            self.assertIn("cal:train", r_leg.json()["clearedLegIds"])
            r_unleg = client.delete("/api/home-snapshot/travel-leg?scope=personal&id=cal:train")
            self.assertEqual(r_unleg.status_code, 200)
            self.assertNotIn("cal:train", r_unleg.json()["clearedLegIds"])

            # Corrupt dismissed file MUST return 503 instead of overwriting with a 1-item map!
            self.dismiss_path.write_text("{corrupt json", encoding="utf-8")
            r_corrupt = client.post("/api/home-snapshot/dismiss?scope=personal", json={"id": "due:1"})
            self.assertEqual(r_corrupt.status_code, 503)
            self.assertEqual(self.dismiss_path.read_text(encoding="utf-8"), "{corrupt json")
        finally:
            home_snapshot.store = orig_store

    async def test_pbt_300_randomized_backend_sequences(self) -> None:
        rng = random.Random(20261217)
        pool = [
            ("personal", "due:p1", "Book airport taxi"),
            ("personal", "mail:p2", "Check Insure24 portal"),
            ("personal", "dec:p3", "Singtel SIM plan"),
            ("work", "wc:w1", "Send Felix handover"),
            ("work", "slack-dm:D1:1765900111", "Reply to Morgan"),
        ]
        legs_pool = ["cal:train", "cal:qr70", "cal:qr944"]

        for trial in range(60):
            snap_p = self.root / f"snap-{trial}.json"
            dis_p = self.root / f"dis-{trial}.json"
            store = home_snapshot.HomeSnapshotStore(snapshot_path=snap_p, dismissed_path=dis_p)
            expected_dismissed: set[str] = set()
            expected_legs: set[str] = set()
            last_rev = 0
            epoch = 1797498000.0

            def write_snap(ep: float, suffix: str = "") -> None:
                snap = _sample_snapshot(
                    epoch=ep,
                    personal_needs=[
                        {"id": iid, "source": "Due", "title": title + suffix, "age": "Today", "kind": "due"}
                        for sc, iid, title in pool
                        if sc == "personal"
                    ],
                    personal_coming_up=[
                        {"id": lid, "source": "Calendar", "title": f"Flight {lid}", "age": "Tomorrow", "kind": "event", "ts": 1797580000}
                        for lid in legs_pool
                    ],
                    work_commitments=[
                        {"id": iid, "source": "Huddle", "title": title + suffix, "timeline": "Today", "timelineKind": "today"}
                        for sc, iid, title in pool
                        if sc == "work"
                    ],
                )
                home_snapshot._write_snapshot_atomic_sync(snap_p, snap)

            write_snap(epoch)
            with mock.patch.object(home_snapshot, "complete_apple_reminder", new=mock.AsyncMock(return_value=False)), \
                 mock.patch.object(home_snapshot, "uncomplete_apple_reminder", new=mock.AsyncMock(return_value=False)):
                for step in range(8):
                    op = rng.choice(["dismiss", "undismiss", "leg_on", "leg_off", "rephrase_get"])
                    if op == "dismiss":
                        sc, iid, _ = rng.choice(pool)
                        resp = await store.dismiss(iid, scope=sc)
                        expected_dismissed.add(iid)
                        self.assertGreaterEqual(resp["dismissRevision"], last_rev)
                        last_rev = resp["dismissRevision"]
                    elif op == "undismiss":
                        sc, iid, _ = rng.choice(pool)
                        resp = await store.undismiss(iid, scope=sc)
                        expected_dismissed.discard(iid)
                        self.assertGreaterEqual(resp["dismissRevision"], last_rev)
                        last_rev = resp["dismissRevision"]
                    elif op == "leg_on":
                        lid = rng.choice(legs_pool)
                        tomorrow_iso = (dt.date.today() + dt.timedelta(days=1)).isoformat()
                        resp = await store.set_cleared_leg(lid, cleared=True, event_date=tomorrow_iso, scope="personal")
                        expected_legs.add(lid)
                        self.assertGreaterEqual(resp["dismissRevision"], last_rev)
                        last_rev = resp["dismissRevision"]
                    elif op == "leg_off":
                        lid = rng.choice(legs_pool)
                        resp = await store.set_cleared_leg(lid, cleared=False, scope="personal")
                        expected_legs.discard(lid)
                        self.assertGreaterEqual(resp["dismissRevision"], last_rev)
                        last_rev = resp["dismissRevision"]
                    else:
                        epoch += 10.0
                        write_snap(epoch, suffix=f" (rephrased {step})")
                        store.reset_memory()

                    # Verify invariants after EVERY step (480 total checked states!)
                    p_now = await store.get("personal", auto_refresh=False)
                    w_now = await store.get("work", auto_refresh=False)
                    visible_p = {i["id"] for i in p_now["needsMe"]}
                    visible_w = {i["id"] for i in w_now["commitments"]}
                    for sc, iid, _ in pool:
                        if iid in expected_dismissed:
                            self.assertNotIn(iid, visible_p, f"trial={trial} step={step} {iid} resurrected in personal")
                            self.assertNotIn(iid, visible_w, f"trial={trial} step={step} {iid} resurrected in work")
                        elif sc == "personal":
                            self.assertIn(iid, visible_p, f"trial={trial} step={step} undismissed {iid} missing in personal")
                        else:
                            self.assertIn(iid, visible_w, f"trial={trial} step={step} undismissed {iid} missing in work")
                    self.assertEqual(set(p_now["clearedLegIds"]), expected_legs)
                    # All 3 travel legs MUST still be present in comingUp!
                    self.assertEqual({i["id"] for i in p_now["comingUp"]}, set(legs_pool))

    async def test_round2_intertab_reminder_race_and_clear_all_and_gmail_isolation(self) -> None:
        uid = "8ECBD0E4-A122-4162-932F-2321AD4FF6A2"
        rem_id = f"due:{uid}"
        snap = _sample_snapshot(
            personal_needs=[
                {"id": rem_id, "source": "Due", "title": "Book taxi", "age": "Today", "kind": "due"},
            ],
            personal_mail=[
                {"id": "mail:t1", "source": "Admin", "title": "Invoice #101 — Action required", "age": "Today", "kind": "mail", "sourceKey": "gmail:acct:thread-1"},
                {"id": "mail:t2", "source": "Admin", "title": "Invoice #101 - Action required", "age": "Today", "kind": "mail", "sourceKey": "gmail:acct:thread-2"},
            ],
        )
        home_snapshot._write_snapshot_atomic_sync(self.snap_path, snap)
        store = home_snapshot.HomeSnapshotStore(snapshot_path=self.snap_path, dismissed_path=self.dismiss_path)

        # 1. Distinct Gmail threads with identical subjects + "Today" timing MUST NOT cross-suppress each other!
        await store.dismiss("mail:t1", scope="personal")
        p_after = await store.get("personal", auto_refresh=False)
        self.assertEqual([m["id"] for m in p_after["mailWatch"]], ["mail:t2"])

        # 5. Work Away redacts actual Work sources keys on BOTH Work and Personal scopes
        away_snap = _sample_snapshot()
        away_snap["sources"] = {
            "basalBrief": {"ok": True},
            "slackLedger": {"ok": True},
            "slackCache": {"ok": True},
            "hexReports": {"ok": True},
            "hexMeetings": {"ok": True},
            "oneOnOneState": {"ok": True},
            "personalCache": {"ok": True},
        }
        away_payload = {
            "state": "away",
            "date": "2026-12-22",
            "until": "2027-01-12",
            "headline": "Work can wait until 12 Jan.",
            "line": "Enjoy Galle.",
            "actions": [{"label": "What happened at work today?", "prompt": "Summary"}],
        }
        with mock.patch.object(home_snapshot.work_away, "work_away", return_value=away_payload):
            resp_w = home_snapshot.format_response(away_snap, "work", stale=False, refreshing=False)
            resp_p = home_snapshot.format_response(away_snap, "personal", stale=False, refreshing=False)
            for k in ("basalBrief", "slackLedger", "slackCache", "hexReports", "hexMeetings", "oneOnOneState"):
                self.assertNotIn(k, resp_w["sources"])
                self.assertNotIn(k, resp_p["sources"])
            self.assertIn("personalCache", resp_p["sources"])

        # 2. Inter-tab DELETE arriving while POST awaits complete_apple_reminder MUST trigger immediate reopen!
        uncomplete_mock = mock.AsyncMock(return_value=True)
        undo_happened = asyncio.Event()

        async def slow_complete(target_id: str) -> bool:
            await store.undismiss(target_id, scope="personal")
            undo_happened.set()
            return True

        with mock.patch.object(home_snapshot, "complete_apple_reminder", side_effect=slow_complete), \
             mock.patch.object(home_snapshot, "uncomplete_apple_reminder", new=uncomplete_mock):
            resp = await store.dismiss(rem_id, scope="personal")
            self.assertTrue(undo_happened.is_set())
            self.assertFalse(resp["reminderCompleted"])
            uncomplete_mock.assert_awaited_once_with(rem_id)

        # 3. clear_all MUST reopen completed Apple Reminders!
        uncomplete_mock2 = mock.AsyncMock(return_value=True)
        with mock.patch.object(home_snapshot, "complete_apple_reminder", new=mock.AsyncMock(return_value=True)), \
             mock.patch.object(home_snapshot, "uncomplete_apple_reminder", new=uncomplete_mock2):
            await store.dismiss(rem_id, scope="personal")
            clear_resp = await store.undismiss(clear_all=True, scope="personal")
            self.assertTrue(clear_resp.get("reminderReopened"))
            uncomplete_mock2.assert_awaited_once_with(rem_id)

        # 4. uncomplete_apple_reminder uses `remindctl edit <UUID> --incomplete`
        captured_cmd: list[str] = []

        class _FakeProc:
            returncode = 0
            async def communicate(self):
                return b"", b""

        async def _fake_exec(*args, **kwargs):
            captured_cmd.extend(str(a) for a in args)
            return _FakeProc()

        with mock.patch.object(home_snapshot, "_resolve_binary", return_value="/opt/homebrew/bin/remindctl"), \
             mock.patch.object(asyncio, "create_subprocess_exec", side_effect=_fake_exec):
            ok = await home_snapshot.uncomplete_apple_reminder(rem_id)
            self.assertTrue(ok)
            self.assertEqual(captured_cmd, ["/opt/homebrew/bin/remindctl", "edit", uid, "--incomplete"])


    async def test_recurring_reminder_dismissal_hides_only_that_occurrence(self) -> None:
        uid = "51B0B85C-8174-407E-B383-7278DEB4804D"
        item_id = f"due:{uid}"

        def call_home(due_day: str, age: str = "21:30") -> dict:
            return {
                "id": item_id, "source": "Due", "title": "Call home", "age": age, "kind": "due",
                "recurring": True, "occurrenceDate": due_day,
            }

        kolkata = dt.timezone(dt.timedelta(hours=5, minutes=30))
        home_snapshot._write_snapshot_atomic_sync(
            self.snap_path, _sample_snapshot(date_str="2026-12-15", personal_needs=[call_home("2026-12-15")])
        )
        store = home_snapshot.HomeSnapshotStore(snapshot_path=self.snap_path, dismissed_path=self.dismiss_path)
        with mock.patch.object(home_snapshot, "_local_now", return_value=dt.datetime(2026, 12, 15, 20, 0, tzinfo=kolkata)), \
             mock.patch.object(home_snapshot, "complete_apple_reminder", new=mock.AsyncMock(return_value=False)):
            day15 = await store.dismiss(item_id, scope="personal")
        self.assertEqual(day15["needsMe"], [])
        self.assertIn(item_id, day15["dismissedIds"])
        _, stored, _ = home_snapshot._read_dismissed_state_sync(self.dismiss_path, strict=True)
        self.assertEqual(stored[item_id]["occurrenceDate"], "2026-12-15")

        for date_str, occurrence, visible in (("2026-12-16", "2026-12-15", False), ("2026-12-21", "2026-12-21", True)):
            with self.subTest(date=date_str, occurrence=occurrence):
                home_snapshot._write_snapshot_atomic_sync(
                    self.snap_path, _sample_snapshot(date_str=date_str, personal_needs=[call_home(occurrence)])
                )
                store.reset_memory()
                now = dt.datetime.fromisoformat(f"{date_str}T09:00:00+05:30")
                with mock.patch.object(home_snapshot, "_local_now", return_value=now):
                    resp = await store.get("personal", auto_refresh=False)
                self.assertEqual([i["id"] for i in resp["needsMe"]], [item_id] if visible else [])
                self.assertEqual(item_id in resp["dismissedIds"], not visible)

    async def test_non_recurring_reminder_dismissal_still_hides_for_good(self) -> None:
        item = {"id": "due:one-off-uid", "source": "Due", "title": "Renew annual passport photo", "age": "Today", "kind": "due"}
        home_snapshot._write_snapshot_atomic_sync(self.snap_path, _sample_snapshot(date_str="2026-12-15", personal_needs=[item]))
        store = home_snapshot.HomeSnapshotStore(snapshot_path=self.snap_path, dismissed_path=self.dismiss_path)
        with mock.patch.object(home_snapshot, "_local_now", return_value=dt.datetime(2026, 12, 15, 10, 0, tzinfo=dt.timezone.utc)), \
             mock.patch.object(home_snapshot, "complete_apple_reminder", new=mock.AsyncMock(return_value=False)):
            await store.dismiss("due:one-off-uid", scope="personal")
        _, stored, _ = home_snapshot._read_dismissed_state_sync(self.dismiss_path, strict=True)
        self.assertNotIn("occurrenceDate", stored["due:one-off-uid"])
        home_snapshot._write_snapshot_atomic_sync(
            self.snap_path, _sample_snapshot(date_str="2026-12-21", personal_needs=[{**item, "id": "due:renamed-uid"}])
        )
        store.reset_memory()
        with mock.patch.object(home_snapshot, "_local_now", return_value=dt.datetime(2026, 12, 21, 10, 0, tzinfo=dt.timezone.utc)):
            resp = await store.get("personal", auto_refresh=False)
        self.assertEqual(resp["needsMe"], [])

    def test_unscoped_legacy_dismissal_of_recurring_reminder_expires_after_its_day(self) -> None:
        item_id = "due:51B0B85C-8174-407E-B383-7278DEB4804D"
        legacy = {item_id: {
            "dismissedAt": "2026-12-15T20:00:00+05:30", "dismissedDate": "2026-12-15", "scope": "personal",
            "bucket": "todo", "title": "Call home", "sourceKeys": [f"reminder-uuid:{item_id[4:].lower()}"],
        }}
        for occurrence, hidden in (("2026-12-11", True), ("2026-12-15", True), ("2026-12-21", False)):
            with self.subTest(occurrence=occurrence):
                item = {"id": item_id, "source": "Due", "title": "Call home", "kind": "due",
                        "recurring": True, "occurrenceDate": occurrence}
                snap = _sample_snapshot(date_str="2026-12-21", personal_needs=[item])
                filtered = home_snapshot._apply_dismissed(snap, legacy)
                self.assertEqual(filtered["scopes"]["personal"]["needsMe"] == [], hidden)
                ids, _ = home_snapshot._collect_client_dismissed_meta(
                    legacy, "personal", today_iso="2026-12-21", visible_snapshot=filtered
                )
                self.assertEqual(item_id in ids, hidden)

    def test_calendar_dismissal_hides_only_its_dated_occurrence(self) -> None:
        uuid = "58f0517d-578e-4bf6-9736-7f0997c1fc73"

        def stay(day: str, suffix: str) -> dict:
            return {
                "id": f"cal:{suffix}", "source": "Calendar", "title": "Stay at coming", "age": day, "kind": "event",
                "allDay": True, "sourceKey": f"cal-uuid:{uuid}:{day}", "occurrenceDate": day,
            }

        snap = _sample_snapshot(date_str="2026-12-21", personal_coming_up=[stay("2026-12-22", "a"), stay("2026-12-23", "b")])
        entries = {
            "explicit": {"cal:a": {
                "dismissedDate": "2026-12-21", "scope": "personal", "bucket": "comingUp", "title": "Stay at coming",
                "sourceKeys": [f"cal-uuid:{uuid}:2026-12-22"], "occurrenceDate": "2026-12-22",
            }},
            "legacy": {"cal:a": {
                "dismissedDate": "2026-12-25", "scope": "personal", "bucket": "comingUp", "title": "Stay at coming",
                "sourceKeys": [f"cal-uuid:{uuid}:2026-12-22"],
            }},
        }
        for label, dismissed in entries.items():
            with self.subTest(entry=label):
                filtered = home_snapshot._apply_dismissed(snap, dismissed)
                self.assertEqual([i["id"] for i in filtered["scopes"]["personal"]["comingUp"]], ["cal:b"])

    def test_recurring_work_reminder_returns_in_commitments_and_todo(self) -> None:
        item = {"id": "rem:weekly-uid", "source": "Reminder", "title": "Weekly report to Morgan", "timeline": "Today",
                "timelineKind": "today", "recurring": True, "occurrenceDate": "2026-12-21"}
        snap = _sample_snapshot(date_str="2026-12-21", work_commitments=[item])
        snap["scopes"]["work"]["todo"] = [{**item, "kind": "due"}]
        dismissed = {"rem:weekly-uid": {"dismissedDate": "2026-12-14", "scope": "work", "bucket": "commitments",
                                        "title": "Weekly report to Morgan", "occurrenceDate": "2026-12-14"}}
        work = home_snapshot._apply_dismissed(snap, dismissed)["scopes"]["work"]
        self.assertEqual([i["id"] for i in work["commitments"]], ["rem:weekly-uid"])
        self.assertEqual([i["id"] for i in work["todo"]], ["rem:weekly-uid"])


if __name__ == "__main__":
    unittest.main()
