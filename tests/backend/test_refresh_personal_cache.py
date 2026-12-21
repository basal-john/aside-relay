"""Offline unit tests for zero-token Personal cache feeder (Gmail + Apple Notes)."""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import sqlite3
import stat
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

from tests.backend import support

import config
import home_snapshot
import home_vetting
from scripts import refresh_personal_cache as feeder


FIXED_NOW = dt.datetime(2026, 12, 15, 13, 0, 0, tzinfo=dt.timezone(dt.timedelta(hours=1)))


class RefreshPersonalCacheTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.personal_cache = self.root / "state" / "personal-cache.json"
        self.personal_calendar_db = self.root / "Calendar.sqlitedb"
        self.snapshot_file = self.root / "state" / "home-snapshot.json"
        self.vetting_file = self.root / "state" / "home-vetting.json"
        self.enterContext(patch.object(config, "PERSONAL_CACHE_PATH", self.personal_cache))
        self.enterContext(patch.object(config, "PERSONAL_CALENDAR_DB", self.personal_calendar_db))
        self.enterContext(patch.object(config, "HOME_SNAPSHOT_FILE", self.snapshot_file))
        self.enterContext(patch.object(config, "HOME_VETTING_FILE", self.vetting_file))

    def test_render_gmail_repl_script_dynamically_resolves_slots_never_hardcodes_uids(self):
        script = feeder.render_gmail_repl_script()
        self.assertIn("mail.google.com/mail/u/${uid}/feed/atom", script)
        self.assertIn("for (let uid = 0; uid < maxSlots; uid++)", script)
        self.assertIn("alex@example.com", script)
        self.assertIn("alex.family@example.com", script)
        self.assertIn("newer_than:14d -category:promotions -category:social", script)
        self.assertIn("gmail.search(uid, query)", script)
        self.assertNotIn("gmail.search(0,", script)
        self.assertNotIn("gmail.search(1,", script)

    def test_fetch_personal_gmail_parses_marker_redacts_secrets_and_fails_safe_offline(self):
        fake_payload = {
            "accounts": {"alex@example.com": 0, "alex.family@example.com": 2},
            "threads": [
                {
                    "id": "t-1",
                    "account": "alex@example.com",
                    "date": "2026-12-15T09:00:00Z",
                    "timestamp": int(FIXED_NOW.timestamp() - 3600),
                    "unread": True,
                    "from": "dm <service@dm.de>",
                    "subject": "Bestätigung der Rückgabe des Teppichreinigers",
                    "snippet": "Token Bearer supersecrettoken123456 confirmed",
                }
            ],
        }
        ok_proc = home_snapshot.KillableResult(
            returncode=0,
            stdout=f"noise line\n{feeder.GMAIL_MARKER}{json.dumps(fake_payload)}\n",
            stderr="",
            timed_out=False,
        )
        with patch.object(feeder, "_run_killable", return_value=ok_proc) as run_mock:
            result = feeder.fetch_personal_gmail(aside_bin="/usr/local/bin/aside", account="u0")
        self.assertEqual(run_mock.call_count, 1)
        cmd = run_mock.call_args[0][0]
        self.assertEqual(cmd, ["/usr/local/bin/aside", "repl", "--account", "u0", "--file", "-"])
        self.assertIn("gmail.search(uid, query)", run_mock.call_args.kwargs["input_text"])
        self.assertEqual(result["accounts"], {"alex@example.com": 0, "alex.family@example.com": 2})
        self.assertEqual(len(result["threads"]), 1)
        self.assertNotIn("supersecrettoken123456", result["threads"][0]["snippet"])
        self.assertIn("[REDACTED]", result["threads"][0]["snippet"])

        # Offline / non-zero exit fails safe to {}
        err_proc = home_snapshot.KillableResult(1, "", "Aside browser offline", False)
        with patch.object(feeder, "_run_killable", return_value=err_proc):
            self.assertEqual(feeder.fetch_personal_gmail(), {})

        # Timeout fails safe to {}
        timed_out = home_snapshot.KillableResult(None, "", "", True)
        with patch.object(feeder, "_run_killable", return_value=timed_out), \
                patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(feeder.fetch_personal_gmail(timeout=3), {})
        self.assertIn("WARN: personal gmail source timed out after 3.0s", err.getvalue())

    def test_classify_personal_emails_buckets_and_delivered_suppression(self):
        now_ts = FIXED_NOW.timestamp()
        threads = [
            # Active delivery today (should stay in deliveries)
            {
                "id": "d-active",
                "account": "alex.family@example.com",
                "timestamp": now_ts - 3600,
                "from": "Amazon.de <shipment-tracking@amazon.de>",
                "subject": "Out for delivery: CeraVe SA Smoothing Cleanser",
                "snippet": "Arriving today by 20:00. Order 305-0254558-4322757",
            },
            # Earlier out-for-delivery superseded by newer Delivered email for same order
            {
                "id": "d-old-out",
                "account": "alex.family@example.com",
                "timestamp": now_ts - 14400,
                "from": "Amazon.de <shipment-tracking@amazon.de>",
                "subject": "Out for delivery: INIU Power Bank",
                "snippet": "Order 302-9731087-0230743 arriving today",
            },
            {
                "id": "d-delivered",
                "account": "alex.family@example.com",
                "timestamp": now_ts - 7200,
                "from": "Amazon.de <shipment-tracking@amazon.de>",
                "subject": "Delivered: INIU Power Bank",
                "snippet": "Your order 302-9731087-0230743 was delivered to your mailbox",
            },
            # Old delivery (> 2 days) excluded from active deliveries
            {
                "id": "d-stale",
                "account": "alex@example.com",
                "timestamp": now_ts - 4 * 86400,
                "from": "DHL <noreply@dhl.de>",
                "subject": "DHL Paket abholbereit",
                "snippet": "Ready for pickup at Packstation",
            },
            # Return & refund watches + complaint
            {
                "id": "r-label",
                "account": "alex.family@example.com",
                "timestamp": now_ts - 5 * 3600,
                "from": "Amazon Rückgabe <rueckgabe@amazon.de>",
                "subject": "Your return label for Paco Home Rug",
                "snippet": "Print DHL label and send back by 16 Jan",
            },
            {
                "id": "r-refund",
                "account": "alex.family@example.com",
                "timestamp": now_ts - 2 * 86400,
                "from": "Amazon.de <payments@amazon.de>",
                "subject": "Refund on order 302-7944227-1226738",
                "snippet": "Refund of €186.96 issued to Amex 1003",
            },
            {
                "id": "r-hm",
                "account": "alex@example.com",
                "timestamp": now_ts - 3 * 86400,
                "from": "H&M Kundenservice <kundenservice@hm.com>",
                "subject": "Reklamation: H&M Kids Jeans",
                "snippet": "Wir prüfen Ihre Gewährleistung Anfrage",
            },
            # Return completion confirmation -> completionSignals (clears dm carpet cleaner!)
            {
                "id": "c-dm",
                "account": "alex@example.com",
                "timestamp": now_ts - 1800,
                "from": "dm-drogerie markt <service@dm.de>",
                "subject": "Bestätigung der Rückgabe des Teppichreinigers",
                "snippet": "Vielen Dank für die Rückgabe in der Filiale Käppelestraße",
            },
            # Payment confirmation -> completionSignals
            {
                "id": "c-pay",
                "account": "alex@example.com",
                "timestamp": now_ts - 86400,
                "from": "PayPal <service@paypal.de>",
                "subject": "Du hast eine Zahlung gesendet an DB Vertrieb",
                "snippet": "€37.48 sent",
            },
            # School digest (recent + older than 3d)
            {
                "id": "s-recent",
                "account": "alex@example.com",
                "timestamp": now_ts - 86400,
                "from": "School <digest@example.org>",
                "subject": "[Leo] School digest — Wed Deutsch Klassenarbeit",
                "snippet": "Medienprävention Wed 08:45, Elternabend Thu 18:00",
            },
            {
                "id": "s-old",
                "account": "alex@example.com",
                "timestamp": now_ts - 5 * 86400,
                "from": "School <digest@example.org>",
                "subject": "[Leo] School digest — Last week",
                "snippet": "Old digest",
            },
            # Travel & admin
            {
                "id": "ta-flight",
                "account": "alex@example.com",
                "timestamp": now_ts - 6 * 3600,
                "from": "Sky Air <noreply@skyair.example>",
                "subject": "Flight reminder — Booking Reference ABCXYZ",
                "snippet": "Online check-in opens 24 hours before departure",
            },
            {
                "id": "ta-cert",
                "account": "alex@example.com",
                "timestamp": now_ts - 2 * 86400,
                "from": "TaxPortal <info@taxportal.example>",
                "subject": "Ihr TaxPortal Zertifikat läuft bald ab",
                "snippet": "Bitte verlängern Sie Ihr Zertifikat vor dem 12.01.2027",
            },
        ]

        classified = feeder.classify_personal_emails(threads, now_dt=FIXED_NOW)

        self.assertEqual([d["id"] for d in classified["deliveries"]], ["d-active"])
        self.assertEqual(
            {r["id"] for r in classified["returnsAndClaims"]},
            {"r-label", "r-refund", "r-hm"},
        )
        self.assertEqual([s["id"] for s in classified["schoolDigest"]], ["s-recent"])
        self.assertEqual(
            {t["id"] for t in classified["travelAndAdmin"]},
            {"ta-flight", "ta-cert"},
        )
        self.assertEqual(
            {c["id"] for c in classified["completionSignals"]},
            {"c-dm", "d-delivered", "r-refund", "c-pay"},
        )

    def test_fetch_recent_apple_notes_skips_private_folders_and_extracts_only_unchecked(self):
        raw_notes = [
            {
                "folder": "Private Records",
                "title": "Bank PINs",
                "modifiedAt": "2026-12-15T10:00:00Z",
                "plaintext": "- [ ] secret item",
            },
            {
                "folder": "Notes",
                "title": "Packing reminders",
                "modifiedAt": "2026-12-15T08:00:00Z",
                "plaintext": "Header\n- [x] Done item\n- [ ] Pack adapter\n☐ Buy ibuprofen\nNormal line password=secretval",
            },
        ]
        ok_proc = home_snapshot.KillableResult(0, json.dumps(raw_notes), "", False)
        with patch.object(feeder, "_run_killable", return_value=ok_proc) as run_mock:
            notes = feeder.fetch_recent_apple_notes(now_dt=FIXED_NOW)
        jxa = run_mock.call_args[0][0][-1]
        self.assertIn("notes.modificationDate()", jxa)
        self.assertNotIn("for (const note of folder.notes())", jxa)
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["folder"], "Notes")
        self.assertEqual(notes[0]["title"], "Packing reminders")
        self.assertEqual(notes[0]["uncheckedItems"], ["Pack adapter", "Buy ibuprofen"])

        # Timeout fails safe to []
        with patch.object(feeder, "_run_killable", return_value=home_snapshot.KillableResult(None, "", "", True)), \
                patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(feeder.fetch_recent_apple_notes(now_dt=FIXED_NOW), [])

    def test_cli_writes_atomic_0600_and_honors_no_vet_and_force_vet(self):
        fake_gmail = {"accounts": {"alex@example.com": 0}, "threads": []}
        vet_mock = MagicMock(return_value={"ok": True})
        snap_mock = MagicMock()
        proactive_mock = MagicMock(return_value=True)

        with patch.object(feeder, "fetch_personal_gmail", return_value=fake_gmail), \
                patch.object(feeder, "fetch_recent_apple_notes", return_value=[]), \
                patch.object(feeder, "fetch_personal_calendar_events", return_value=[]), \
                patch.object(feeder, "_run_vetting_pass", vet_mock), \
                patch.object(feeder, "_refresh_home_snapshot", snap_mock), \
                patch.object(feeder.home_proactive, "run_offline_pass", proactive_mock):
            rc = feeder.main([
                "--output", str(self.personal_cache),
                "--snapshot-output", str(self.snapshot_file),
                "--vetting-output", str(self.vetting_file),
                "--force",
            ])

        self.assertEqual(rc, 0)
        self.assertTrue(self.personal_cache.is_file())
        self.assertEqual(stat.S_IMODE(self.personal_cache.stat().st_mode), 0o600)
        vet_mock.assert_called_once()
        self.assertTrue(vet_mock.call_args.kwargs["force_vet"])
        snap_mock.assert_called_once()
        proactive_mock.assert_called_once()
        self.assertEqual(proactive_mock.call_args.kwargs["snapshot_path"], self.snapshot_file)
        self.assertTrue(proactive_mock.call_args.kwargs["force"])

        vet_mock.reset_mock()
        snap_mock.reset_mock()
        proactive_mock.reset_mock()
        with patch.object(feeder, "fetch_personal_gmail", return_value=fake_gmail), \
                patch.object(feeder, "fetch_recent_apple_notes", return_value=[]), \
                patch.object(feeder, "fetch_personal_calendar_events", return_value=[]), \
                patch.object(feeder, "_run_vetting_pass", vet_mock), \
                patch.object(feeder, "_refresh_home_snapshot", snap_mock), \
                patch.object(feeder.home_proactive, "run_offline_pass", proactive_mock):
            rc2 = feeder.main([
                "--output", str(self.personal_cache),
                "--snapshot-output", str(self.snapshot_file),
                "--force-vet",
                "--no-vet",
            ])
        self.assertEqual(rc2, 0)
        vet_mock.assert_not_called()
        proactive_mock.assert_not_called()
        snap_mock.assert_called_once()

    def test_cli_no_vet_preserves_expired_cache_until_enabled_run(self):
        snapshot = {"scopes": {"personal": {"todo": [{"id": "rem:fixture", "title": "Review warranty notice"}]}}}
        candidates = home_vetting.extract_candidates(snapshot)
        self.assertEqual(len(candidates), 1)
        verdict = {
            "version": home_vetting.VETTING_VERSION,
            "promptVersion": home_vetting.VETTING_PROMPT_VERSION,
            "inputHash": home_vetting.compute_input_hash(candidates, {}),
            "vettedAtEpoch": FIXED_NOW.timestamp() - config.VET_TTL_SEC - 1,
            "candidateCount": 1,
            "items": {},
        }
        home_vetting.write_vetting_atomic(self.vetting_file, verdict)
        original = self.vetting_file.read_bytes()
        with (
            patch.object(config, "VET_ENABLED", True),
            patch.object(config, "VET_PROJECT", "fixture-project"),
            patch.object(feeder, "_local_now", return_value=FIXED_NOW),
            patch.object(feeder, "fetch_personal_gmail", return_value={"accounts": {}, "threads": []}),
            patch.object(feeder, "fetch_recent_apple_notes", return_value=[]),
            patch.object(feeder, "fetch_personal_calendar_events", return_value=[]),
            patch.object(feeder, "_refresh_home_snapshot"),
            patch.object(home_snapshot, "collect_home_snapshot", AsyncMock(return_value=snapshot)),
            patch.object(home_vetting, "gather_vetting_evidence", return_value={}),
            patch.object(home_vetting, "call_vertex_vetting", return_value=("fixture-model", [], {})) as vet,
            patch.object(feeder.home_proactive, "run_offline_pass", return_value=True) as proactive,
        ):
            self.assertEqual(feeder.main(["--no-vet", "--force-vet"]), 0)
            self.assertEqual(self.vetting_file.read_bytes(), original)
            vet.assert_not_called()
            proactive.assert_not_called()

            self.assertEqual(feeder.main([]), 0)
            vet.assert_called_once()
            proactive.assert_called_once_with(
                output=config.HOME_PROACTIVE_FILE, snapshot_path=self.snapshot_file, force=False,
            )

        refreshed = home_vetting.read_vetting_sync(self.vetting_file)
        self.assertEqual(refreshed["inputHash"], verdict["inputHash"])
        self.assertEqual(refreshed["vettedAtEpoch"], FIXED_NOW.timestamp())

    def test_fetch_personal_calendar_events_caches_personal_events_and_fails_gracefully(self):
        cal_db = self.root / "Calendar.sqlitedb"
        conn = sqlite3.connect(cal_db)
        conn.execute("CREATE TABLE Calendar (ROWID INTEGER PRIMARY KEY, title TEXT)")
        conn.execute(
            "CREATE TABLE CalendarItem ("
            "ROWID INTEGER PRIMARY KEY, UUID TEXT, summary TEXT, description TEXT, "
            "start_date REAL, start_tz TEXT, end_date REAL, all_day INTEGER, calendar_id INTEGER, "
            "hidden INTEGER DEFAULT 0, status INTEGER DEFAULT 0)"
        )
        conn.executemany(
            "INSERT INTO Calendar (ROWID, title) VALUES (?, ?)",
            [(1, "Alex Example"), (2, "Family"), (3, "alex@work.example")],
        )
        apple_off = home_snapshot._APPLE_EPOCH_OFFSET
        tz = FIXED_NOW.tzinfo
        rows = [
            ("u-med", "[Leo] Medienprävention (6. Klasse), 08:45", "Token Bearer supersecret12345678", dt.datetime(2026, 12, 16, 8, 45, tzinfo=tz).timestamp() - apple_off, 0, 2),
            ("u-train", "Train to Central Airport", "Train 05:59", dt.datetime(2026, 12, 18, 5, 59, tzinfo=tz).timestamp() - apple_off, 0, 1),
            ("u-xy101", "Flight to Doha (XY 101)", "ABCXYZ", dt.datetime(2026, 12, 18, 10, 25, tzinfo=tz).timestamp() - apple_off, 0, 1),
            ("u-xy202", "Flight to Kandy (XY 202)", "ABCXYZ", dt.datetime(2026, 12, 18, 19, 5, tzinfo=tz).timestamp() - apple_off, 0, 1),
            ("u-work", "Work sync", "", dt.datetime(2026, 12, 16, 11, 0, tzinfo=tz).timestamp() - apple_off, 0, 3),
        ]
        for uid, summary, desc, start_s, all_day, cal_id in rows:
            conn.execute(
                "INSERT INTO CalendarItem (UUID, summary, description, start_date, end_date, all_day, calendar_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (uid, summary, desc, start_s, start_s + 3600, all_day, cal_id),
            )
        conn.commit()
        conn.close()

        events = feeder.fetch_personal_calendar_events(now_dt=FIXED_NOW, db_path=cal_db)
        self.assertEqual(
            [e["summary"] for e in events],
            [
                "[Leo] Medienprävention (6. Klasse), 08:45",
                "Train to Central Airport",
                "Flight to Doha (XY 101)",
                "Flight to Kandy (XY 202)",
            ],
        )
        self.assertNotIn("supersecret12345678", events[0]["description"])
        self.assertIn("[REDACTED]", events[0]["description"])

        # Persists calendarEvents inside personal-cache.json payload
        payload = feeder.build_personal_cache_payload(
            {"accounts": {}, "threads": []},
            [],
            calendar_events=events,
            now_dt=FIXED_NOW,
        )
        self.assertEqual(payload["counts"]["calendarEvents"], 4)
        self.assertEqual(len(payload["calendarEvents"]), 4)
        feeder.write_json_atomic(self.personal_cache, payload)

        # Verify home_snapshot fallback reads the exact cached events when Calendar.sqlitedb is TCC-denied
        fallback = home_snapshot._read_personal_calendar_sync(
            self.root / "missing-or-denied.sqlitedb",
            FIXED_NOW,
            cache_path=self.personal_cache,
        )
        self.assertTrue(fallback["ok"])
        self.assertEqual(fallback.get("source"), "cache")
        self.assertEqual(len(fallback["comingUp"]), 4)

        # Missing or TCC-denied Calendar.sqlitedb fails gracefully to []
        with patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(
                feeder.fetch_personal_calendar_events(now_dt=FIXED_NOW, db_path=self.root / "missing.sqlitedb"),
                [],
            )
            with patch.object(
                home_snapshot,
                "read_personal_calendar_events_sync",
                return_value=(None, "sqlite:OperationalError"),
            ):
                self.assertEqual(feeder.fetch_personal_calendar_events(now_dt=FIXED_NOW, db_path=cal_db), [])
        self.assertIn("failed (missing)", err.getvalue())
        self.assertIn("failed (sqlite:OperationalError)", err.getvalue())

    def test_main_preserves_cached_calendar_events_under_12h_when_calendar_returns_empty(self):
        cached_events = [
            {
                "uuid": "ev-1",
                "calendar": "Family",
                "summary": "[Leo] Medienprävention (6. Klasse), 08:45",
                "description": "",
                "date": "2026-12-16",
                "startAt": "2026-12-16T08:45:00+01:00",
                "startTimestamp": dt.datetime(2026, 12, 16, 8, 45, tzinfo=FIXED_NOW.tzinfo).timestamp(),
                "allDay": False,
            },
        ]
        # 1. Existing cache is 4 hours old (< 12h) -> calendarEvents MUST be preserved when TCC blocks Calendar.sqlitedb
        fresh_cache_time = FIXED_NOW - dt.timedelta(hours=4)
        feeder.write_json_atomic(
            self.personal_cache,
            feeder.build_personal_cache_payload(
                {"accounts": {}, "threads": []},
                [],
                calendar_events=cached_events,
                now_dt=fresh_cache_time,
            ),
        )

        with (
            patch.object(feeder, "_local_now", return_value=FIXED_NOW),
            patch.object(feeder, "fetch_personal_gmail", return_value={"accounts": {}, "threads": []}),
            patch.object(feeder, "fetch_recent_apple_notes", return_value=[]),
            patch.object(feeder, "fetch_personal_calendar_events", return_value=[]),
        ):
            rc = feeder.main([
                "--output", str(self.personal_cache),
                "--no-vet",
                "--no-snapshot",
            ])

        self.assertEqual(rc, 0)
        written = json.loads(self.personal_cache.read_text(encoding="utf-8"))
        self.assertEqual(len(written["calendarEvents"]), 1)
        self.assertEqual(written["counts"]["calendarEvents"], 1)
        self.assertEqual(written["calendarEvents"][0]["uuid"], "ev-1")
        # Original calendarUpdatedAt is preserved so the 12h freshness window doesn't drift forever
        self.assertEqual(written["calendarUpdatedAt"], fresh_cache_time.isoformat(timespec="seconds"))

        # 2. Existing cache is 14 hours old (> 12h) -> stale calendarEvents are NOT carried over
        stale_cache_time = FIXED_NOW - dt.timedelta(hours=14)
        feeder.write_json_atomic(
            self.personal_cache,
            feeder.build_personal_cache_payload(
                {"accounts": {}, "threads": []},
                [],
                calendar_events=cached_events,
                now_dt=stale_cache_time,
            ),
        )

        with (
            patch.object(feeder, "_local_now", return_value=FIXED_NOW),
            patch.object(feeder, "fetch_personal_gmail", return_value={"accounts": {}, "threads": []}),
            patch.object(feeder, "fetch_recent_apple_notes", return_value=[]),
            patch.object(feeder, "fetch_personal_calendar_events", return_value=[]),
        ):
            rc2 = feeder.main([
                "--output", str(self.personal_cache),
                "--no-vet",
                "--no-snapshot",
            ])

        self.assertEqual(rc2, 0)
        written2 = json.loads(self.personal_cache.read_text(encoding="utf-8"))
        self.assertEqual(written2["calendarEvents"], [])
        self.assertEqual(written2["counts"]["calendarEvents"], 0)


class FeederHangGuardTests(support.IsolatedBackendTest):
    """The feeder must never block on a TCC-held path or overrun bb's 120 s automation timeout."""

    def setUp(self):
        super().setUp()
        self.personal_cache = self.root / "state" / "personal-cache.json"
        self.enterContext(patch.object(config, "PERSONAL_CACHE_PATH", self.personal_cache))
        self.enterContext(patch.object(config, "PERSONAL_CALENDAR_DB", self.root / "Calendar.sqlitedb"))
        self.cached_events = [{
            "uuid": "ev-cached",
            "calendar": "Family",
            "summary": "Flight to Singapore (QR 944)",
            "description": "",
            "date": "2026-12-18",
            "startAt": "2026-12-18T19:05:00+01:00",
            "startTimestamp": dt.datetime(2026, 12, 18, 19, 5, tzinfo=FIXED_NOW.tzinfo).timestamp(),
            "allDay": False,
        }]
        feeder.write_json_atomic(
            self.personal_cache,
            feeder.build_personal_cache_payload(
                {"accounts": {}, "threads": []},
                [],
                calendar_events=self.cached_events,
                now_dt=FIXED_NOW - dt.timedelta(hours=1),
            ),
        )

    def _write_fake_db(self):
        db = self.root / "fake.sqlitedb"
        db.write_bytes(b"")
        return db

    def test_run_killable_sync_kills_process_group_when_grandchild_holds_pipes(self):
        started = time.monotonic()
        result = home_snapshot.run_killable_sync(["/bin/sh", "-c", "sleep 30 & sleep 30"], timeout=0.5)
        elapsed = time.monotonic() - started
        self.assertTrue(result.timed_out)
        self.assertIsNone(result.returncode)
        self.assertLess(elapsed, 3.0)

        ok = home_snapshot.run_killable_sync(["/bin/cat"], timeout=5.0, input_text="hello")
        self.assertFalse(ok.timed_out)
        self.assertEqual((ok.returncode, ok.stdout), (0, "hello"))

    def test_hanging_calendar_child_returns_within_deadline_and_main_uses_cached_events(self):
        db = self._write_fake_db()
        with patch.object(home_snapshot, "_CALENDAR_CHILD_SCRIPT", "import time\ntime.sleep(30)\n"), \
                patch("sys.stderr", new_callable=io.StringIO) as err:
            started = time.monotonic()
            events, reason = home_snapshot.read_personal_calendar_events_sync(db, FIXED_NOW, timeout=0.5)
            self.assertLess(time.monotonic() - started, 3.0)
            self.assertIsNone(events)
            self.assertEqual(reason, "timeout")

            with patch.object(config, "PERSONAL_CALENDAR_DB", db), \
                    patch.object(feeder, "_local_now", return_value=FIXED_NOW), \
                    patch.object(feeder, "fetch_personal_gmail", return_value={"accounts": {}, "threads": []}), \
                    patch.object(feeder, "fetch_recent_apple_notes", return_value=[]):
                started = time.monotonic()
                rc = feeder.main([
                    "--output", str(self.personal_cache),
                    "--no-vet",
                    "--no-snapshot",
                    "--calendar-timeout", "0.5",
                ])
                elapsed = time.monotonic() - started

        self.assertEqual(rc, 0)
        self.assertLess(elapsed, 3.0)
        warn_lines = [line for line in err.getvalue().splitlines() if line.startswith("WARN:")]
        self.assertEqual(len(warn_lines), 1)
        self.assertIn("personal calendar source fake.sqlitedb timed out after 0.5s", warn_lines[0])
        self.assertIn("TCC/AppData approval pending?", warn_lines[0])
        written = json.loads(self.personal_cache.read_text(encoding="utf-8"))
        self.assertEqual([ev["uuid"] for ev in written["calendarEvents"]], ["ev-cached"])

    def test_blocking_fifo_calendar_db_times_out_in_child_and_bridge_serves_cache(self):
        fifo = self.root / "Calendar.fifo"
        os.mkfifo(fifo)
        started = time.monotonic()
        result = home_snapshot._read_personal_calendar_sync(
            fifo,
            FIXED_NOW,
            cache_path=self.personal_cache,
            timeout=0.5,
        )
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertEqual(result.get("source"), "cache")
        self.assertEqual([item["title"] for item in result["comingUp"]], ["Flight to Singapore (QR 944)"])

    def test_run_budget_clamps_sources_and_skips_them_once_spent(self):
        clock = [100.0]
        budget = feeder.RunBudget(90.0, reserve=20.0, clock=lambda: clock[0])
        self.assertEqual(budget.source_timeout(45.0), 45.0)
        clock[0] += 60.0
        self.assertAlmostEqual(budget.source_timeout(45.0), 10.0)
        self.assertAlmostEqual(budget.remaining(), 30.0)
        clock[0] += 15.0
        self.assertEqual(budget.source_timeout(45.0), 0.0)

        fake_clock = [0.0]

        class FakeBudget(feeder.RunBudget):
            def __init__(self, total, **_kwargs):
                super().__init__(total, reserve=20.0, clock=lambda: fake_clock[0])

        seen: dict[str, float] = {}

        def slow_gmail(*, timeout):
            seen["gmail"] = timeout
            fake_clock[0] += 80.0
            return {"accounts": {}, "threads": []}

        notes_mock = MagicMock(return_value=[])
        calendar_mock = MagicMock(return_value=[])
        with patch.object(feeder, "RunBudget", FakeBudget), \
                patch.object(feeder, "_local_now", return_value=FIXED_NOW), \
                patch.object(feeder, "fetch_personal_gmail", side_effect=slow_gmail), \
                patch.object(feeder, "fetch_recent_apple_notes", notes_mock), \
                patch.object(feeder, "fetch_personal_calendar_events", calendar_mock), \
                patch("sys.stderr", new_callable=io.StringIO) as err:
            rc = feeder.main(["--output", str(self.personal_cache), "--no-vet", "--no-snapshot", "--budget", "90"])

        self.assertEqual(rc, 0)
        self.assertEqual(seen["gmail"], 45.0)
        notes_mock.assert_not_called()
        calendar_mock.assert_not_called()
        self.assertIn("skipping apple notes source", err.getvalue())
        self.assertIn("skipping personal calendar source", err.getvalue())
        written = json.loads(self.personal_cache.read_text(encoding="utf-8"))
        self.assertEqual([ev["uuid"] for ev in written["calendarEvents"]], ["ev-cached"])

    def test_budget_watchdog_hard_exits_with_status_reflecting_cache_write(self):
        fired = threading.Event()
        codes: list[int] = []

        def fake_exit(code):
            codes.append(code)
            fired.set()

        with patch.object(feeder.os, "_exit", side_effect=fake_exit), \
                patch("sys.stderr", new_callable=io.StringIO) as err:
            timer = feeder._start_budget_watchdog(1.0, {"stage": "home snapshot refresh", "cache_written": True})
            self.assertTrue(fired.wait(5.0))
            timer.cancel()
        self.assertEqual(codes, [0])
        self.assertIn("budget 1s exhausted during home snapshot refresh", err.getvalue())
