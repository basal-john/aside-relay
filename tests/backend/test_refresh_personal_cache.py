"""Offline unit tests for zero-token Personal cache feeder (Gmail + Apple Notes)."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
import stat
import subprocess
from unittest.mock import MagicMock, patch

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
        ok_proc = MagicMock(
            returncode=0,
            stdout=f"noise line\n{feeder.GMAIL_MARKER}{json.dumps(fake_payload)}\n",
            stderr="",
        )
        with patch.object(subprocess, "run", return_value=ok_proc) as run_mock:
            result = feeder.fetch_personal_gmail(aside_bin="/usr/local/bin/aside", account="u0")
        self.assertEqual(run_mock.call_count, 1)
        cmd = run_mock.call_args[0][0]
        self.assertEqual(cmd, ["/usr/local/bin/aside", "repl", "--account", "u0", "--file", "-"])
        self.assertEqual(result["accounts"], {"alex@example.com": 0, "alex.family@example.com": 2})
        self.assertEqual(len(result["threads"]), 1)
        self.assertNotIn("supersecrettoken123456", result["threads"][0]["snippet"])
        self.assertIn("[REDACTED]", result["threads"][0]["snippet"])

        # Offline / non-zero exit fails safe to {}
        err_proc = MagicMock(returncode=1, stdout="", stderr="Aside browser offline")
        with patch.object(subprocess, "run", return_value=err_proc):
            self.assertEqual(feeder.fetch_personal_gmail(), {})

        # Timeout fails safe to {}
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("aside", 45)):
            self.assertEqual(feeder.fetch_personal_gmail(), {})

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
        ok_proc = MagicMock(returncode=0, stdout=json.dumps(raw_notes), stderr="")
        with patch.object(subprocess, "run", return_value=ok_proc):
            notes = feeder.fetch_recent_apple_notes(now_dt=FIXED_NOW)
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["folder"], "Notes")
        self.assertEqual(notes[0]["title"], "Packing reminders")
        self.assertEqual(notes[0]["uncheckedItems"], ["Pack adapter", "Buy ibuprofen"])

        # Timeout fails safe to []
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("osascript", 10)):
            self.assertEqual(feeder.fetch_recent_apple_notes(now_dt=FIXED_NOW), [])

    def test_cli_writes_atomic_0600_and_honors_no_vet_and_force_vet(self):
        fake_gmail = {"accounts": {"alex@example.com": 0}, "threads": []}
        vet_mock = MagicMock(return_value={"ok": True})
        snap_mock = MagicMock()

        with patch.object(feeder, "fetch_personal_gmail", return_value=fake_gmail), \
                patch.object(feeder, "fetch_recent_apple_notes", return_value=[]), \
                patch.object(feeder, "fetch_personal_calendar_events", return_value=[]), \
                patch.object(feeder, "_run_vetting_pass", vet_mock), \
                patch.object(feeder, "_refresh_home_snapshot", snap_mock):
            rc = feeder.main([
                "--output", str(self.personal_cache),
                "--snapshot-output", str(self.snapshot_file),
                "--vetting-output", str(self.vetting_file),
                "--force-vet",
            ])

        self.assertEqual(rc, 0)
        self.assertTrue(self.personal_cache.is_file())
        self.assertEqual(stat.S_IMODE(self.personal_cache.stat().st_mode), 0o600)
        vet_mock.assert_called_once()
        self.assertTrue(vet_mock.call_args.kwargs["force_vet"])
        snap_mock.assert_called_once()

        # --no-vet skips vetting
        vet_mock.reset_mock()
        snap_mock.reset_mock()
        with patch.object(feeder, "fetch_personal_gmail", return_value=fake_gmail), \
                patch.object(feeder, "fetch_recent_apple_notes", return_value=[]), \
                patch.object(feeder, "fetch_personal_calendar_events", return_value=[]), \
                patch.object(feeder, "_run_vetting_pass", vet_mock), \
                patch.object(feeder, "_refresh_home_snapshot", snap_mock):
            rc2 = feeder.main([
                "--output", str(self.personal_cache),
                "--no-vet",
                "--no-snapshot",
            ])
        self.assertEqual(rc2, 0)
        vet_mock.assert_not_called()
        snap_mock.assert_not_called()

    def test_fetch_personal_calendar_events_caches_personal_events_and_fails_gracefully(self):
        cal_db = self.root / "Calendar.sqlitedb"
        conn = sqlite3.connect(cal_db)
        conn.execute("CREATE TABLE Calendar (ROWID INTEGER PRIMARY KEY, title TEXT)")
        conn.execute(
            "CREATE TABLE CalendarItem ("
            "ROWID INTEGER PRIMARY KEY, UUID TEXT, summary TEXT, description TEXT, "
            "start_date REAL, end_date REAL, all_day INTEGER, calendar_id INTEGER, "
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

