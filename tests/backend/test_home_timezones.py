"""Home dates and wall-clock labels follow the reference clock."""
import datetime as dt
import json
import os
import sqlite3
from unittest.mock import patch
from zoneinfo import ZoneInfo

from tests.backend import support

import home_freshness
import home_snapshot
import home_vetting
from scripts import refresh_personal_cache


STAMP = "2026-12-16T00:30:00Z"
INSTANT = dt.datetime.fromisoformat(STAMP)
CASES = (
    ("UTC", "2026-12-16T00:30:00+00:00", "16 Dec 00:30", "Tomorrow · 00:30"),
    ("Europe/Berlin", "2026-12-16T01:30:00+01:00", "16 Dec 01:30", "Tomorrow · 01:30"),
    ("Asia/Kolkata", "2026-12-16T06:00:00+05:30", "16 Dec 06:00", "06:00"),
    ("America/New_York", "2026-12-15T19:30:00-05:00", "15 Dec 19:30", "19:30"),
)


STAY_UUID = "00000000-0000-4000-8000-000000000007"


def _apple(moment: dt.datetime) -> float:
    """Return `moment` as Calendar.sqlitedb seconds since 2001-01-01T00:00:00Z."""
    return moment.timestamp() - home_snapshot._APPLE_EPOCH_OFFSET


def _open_calendar(path) -> sqlite3.Connection:
    """Create an empty Calendar.sqlitedb copy with one personal calendar (ROWID 1)."""
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE Calendar (ROWID INTEGER PRIMARY KEY, title TEXT)")
    conn.execute(
        "CREATE TABLE CalendarItem (ROWID INTEGER PRIMARY KEY, UUID TEXT, summary TEXT, description TEXT, "
        "start_date REAL, start_tz TEXT, end_date REAL, all_day INTEGER, calendar_id INTEGER, "
        "hidden INTEGER DEFAULT 0, status INTEGER DEFAULT 0, has_recurrences INTEGER)"
    )
    conn.execute(
        "CREATE TABLE OccurrenceCache (day REAL, event_id INTEGER, calendar_id INTEGER, store_id INTEGER, "
        "occurrence_date REAL, occurrence_start_date REAL, occurrence_end_date REAL)"
    )
    conn.execute("INSERT INTO Calendar (ROWID, title) VALUES (1, ?)", (home_snapshot.PERSONAL_CALENDAR_TITLES[0],))
    return conn


def _add_event(conn, rowid: int, uuid: str, summary: str, start: float, end: float, *, all_day: bool, start_tz: str) -> None:
    """Insert one `CalendarItem` row on the personal calendar with Calendar.sqlitedb `start`/`end` seconds."""
    conn.execute(
        "INSERT INTO CalendarItem (ROWID, UUID, summary, description, start_date, start_tz, end_date, all_day, calendar_id) "
        "VALUES (?, ?, ?, '', ?, ?, ?, ?, 1)",
        (rowid, uuid, summary, start, start_tz, end, int(all_day)),
    )


def _add_first_day_occurrence(conn, rowid: int, start: dt.datetime, end: dt.datetime, cache_zone: ZoneInfo) -> None:
    """Insert an occurrence's first-day `OccurrenceCache` row as macOS writes it.

    `day` is local midnight of `cache_zone`, the start sits in `occurrence_date`, and
    `occurrence_start_date` stays NULL.
    """
    local = start.astimezone(cache_zone)
    day = dt.datetime(local.year, local.month, local.day, tzinfo=cache_zone)
    conn.execute(
        "INSERT INTO OccurrenceCache VALUES (?, ?, 1, 5, ?, NULL, ?)",
        (_apple(day), rowid, _apple(start), _apple(end)),
    )


def _write_stay_calendar(path, cache_zone: str) -> None:
    """Write a synthetic 22-23 Dec all-day booking.

    `CalendarItem` holds the floating UTC-midnight start, and `OccurrenceCache` holds one
    row per covered day at local midnight of `cache_zone`, with `occurrence_start_date`
    only on the continuation day, as macOS Calendar stores it.
    """
    zone = ZoneInfo(cache_zone)
    utc = dt.timezone.utc
    first = dt.datetime(2026, 12, 22, tzinfo=zone)
    second = dt.datetime(2026, 12, 23, tzinfo=zone)
    end = dt.datetime(2026, 12, 23, 23, 59, 59, tzinfo=zone)
    conn = _open_calendar(path)
    conn.execute(
        "INSERT INTO CalendarItem (ROWID, UUID, summary, description, start_date, start_tz, end_date, all_day, calendar_id) "
        "VALUES (7, ?, 'Stay at arriving', 'Automatically created events like this one', ?, '_float', ?, 1, 1)",
        (STAY_UUID, _apple(dt.datetime(2026, 12, 22, tzinfo=utc)), _apple(dt.datetime(2026, 12, 23, 23, 59, 59, tzinfo=utc))),
    )
    conn.execute("UPDATE CalendarItem SET has_recurrences = 0 WHERE ROWID = 7")
    conn.executemany(
        "INSERT INTO OccurrenceCache VALUES (?, 7, 1, 5, ?, ?, ?)",
        [
            (_apple(first), _apple(first), None, _apple(end)),
            (_apple(second), _apple(second), _apple(first), _apple(end)),
        ],
    )
    conn.commit()
    conn.close()


class HomeTimezoneTests(support.IsolatedBackendTest):
    def test_all_day_calendar_events_land_on_their_own_days_in_every_zone(self):
        cases = (
            ("Asia/Kolkata", "Asia/Kolkata"),
            ("Europe/Berlin", "Europe/Berlin"),
            ("America/Los_Angeles", "America/Los_Angeles"),
            ("Pacific/Auckland", "Pacific/Auckland"),
            ("UTC", "UTC"),
            ("Europe/Berlin", "Asia/Kolkata"),
            ("Europe/Berlin", "Pacific/Auckland"),
        )
        for reference, cache_zone in cases:
            with self.subTest(reference=reference, cache_zone=cache_zone):
                db = self.root / f"Calendar-{reference.replace('/', '-')}-{cache_zone.replace('/', '-')}.sqlitedb"
                _write_stay_calendar(db, cache_zone)
                now = dt.datetime(2026, 12, 21, 10, 0, tzinfo=ZoneInfo(reference))
                events, reason = home_snapshot.read_personal_calendar_events_sync(db, now, timeout=10)
                self.assertIsNone(reason)
                today, upcoming = home_snapshot._build_personal_calendar_buckets(events, now)
                self.assertEqual(today, [])
                self.assertEqual(len(upcoming), 1, 'A continuation day must not become a second checkbox')
                self.assertEqual(upcoming[0]['age'], '22–23 Dec')
                self.assertEqual(upcoming[0]['title'], 'Hotel stay')
                self.assertEqual(upcoming[0]['occurrenceDate'], '2026-12-22')
                self.assertEqual([(ev['date'], ev['endDate']) for ev in events], [('2026-12-22', '2026-12-23')])

    async def test_one_calendar_check_survives_refresh_restart_fallback_and_last_day(self):
        db = self.root / 'calendar.db'
        cache = self.root / 'cache.json'
        now = dt.datetime(2026, 12, 21, 10, tzinfo=ZoneInfo('Asia/Kolkata'))
        _write_stay_calendar(db, 'Europe/Berlin')
        events = refresh_personal_cache.fetch_personal_calendar_events(now, db_path=db)
        cache.write_text(json.dumps({'calendarEvents': events}))
        paths = dict(snapshot_path=self.root / 'home.json', dismissed_path=self.root / 'checks.json')
        store = home_snapshot.HomeSnapshotStore(**paths)

        def snapshot_for(moment, database):
            result = home_snapshot._read_personal_calendar_sync(database, moment, cache_path=cache)
            self.assertTrue(result['ok'])
            snap = home_snapshot._empty_snapshot(moment, stale=False)
            snap['generatedAtEpoch'] = moment.timestamp()
            snap['scopes']['personal'].update(needsMe=result['today'], comingUp=result['comingUp'])
            return snap

        first = snapshot_for(now, db)
        self.assertEqual(len(first['scopes']['personal']['comingUp']), 1)
        row = first['scopes']['personal']['comingUp'][0]
        paths['snapshot_path'].write_text(json.dumps(first))
        with patch.object(home_snapshot, '_local_now', return_value=now):
            checked = await store.dismiss(row['id'], scope='personal')
            self.assertEqual(checked['comingUp'], [])
        for day in (22, 23, 24):
            moment = now.replace(day=day)
            for database in (self.root / 'unavailable.db', db):
                with self.subTest(day=day, database=database), patch.object(home_snapshot, '_local_now', return_value=moment):
                    snap = snapshot_for(moment, database)
                    personal = snap['scopes']['personal']
                    self.assertEqual(personal['comingUp'], [])
                    self.assertEqual([item['id'] for item in personal['needsMe']], [row['id']] if day <= 23 else [])
                    paths['snapshot_path'].write_text(json.dumps(snap))
                    restarted = home_snapshot.HomeSnapshotStore(**paths)
                    self.assertEqual((await restarted.get('personal', auto_refresh=False))['needsMe'], [])

    def test_distinct_all_day_instances_are_not_combined_or_cross_dismissed(self):
        now = dt.datetime(2026, 12, 21, 10, tzinfo=dt.timezone.utc)
        events = [dict(summary='Stay at River Lodge', uuid=uid, date=day, endDate=day, allDay=True)
                  for uid, day in [('a', '2026-12-22'), ('b', '2026-12-22'), ('a', '2026-12-23')]]
        _, rows = home_snapshot._build_personal_calendar_buckets(events, now)
        kept = home_snapshot._dedup_personal_by_date_and_title([], rows)
        self.assertEqual(len(kept), 3)
        self.assertTrue(all(row['title'] == 'Stay at River Lodge' for row in kept))
        matcher = home_snapshot._build_dismissed_matcher({rows[0]['id']: dict(
            scope='personal', title=rows[0]['title'], sourceKeys=[rows[0]['sourceKey']], occurrenceDate='2026-12-22')})
        self.assertEqual([home_snapshot._is_item_dismissed('personal', 'comingUp', row, matcher) for row in rows],
                         [True, False, False])

    def test_legacy_cache_imported_booking_uses_one_start_before_filtering_days(self):
        now = dt.datetime(2026, 12, 21, 10, tzinfo=dt.timezone.utc)
        events = [dict(summary='Stay at arriving', description='Automatically created events like this one',
                       uuid='booking', allDay=True, date=f'2026-12-{day}') for day in (23, 22)]
        _, upcoming = home_snapshot._build_personal_calendar_buckets(events, now)
        self.assertEqual([item['age'] for item in upcoming], ['22–23 Dec'])
        today, _ = home_snapshot._build_personal_calendar_buckets(events, now.replace(day=23))
        self.assertEqual([item['id'] for item in today], [upcoming[0]['id']])

    async def test_restart_replaces_pre_range_snapshot_before_serving_checkboxes(self):
        now = dt.datetime(2026, 12, 21, 10, tzinfo=dt.timezone.utc)
        path = self.root / 'home.json'
        store = home_snapshot.HomeSnapshotStore(snapshot_path=path, dismissed_path=self.root / 'checks.json')
        old = home_snapshot._empty_snapshot(now, stale=False)
        old.update(version=5, generatedAtEpoch=now.timestamp())
        old['scopes']['personal']['comingUp'] = [{'id': 'cal:a'}, {'id': 'cal:b'}]
        path.write_text(json.dumps(old))
        fresh = home_snapshot._empty_snapshot(now, stale=False)
        fresh['generatedAtEpoch'] = now.timestamp()
        fresh['scopes']['personal']['comingUp'] = [{'id': 'cal:a', 'age': '22–23 Dec'}]
        with patch.object(home_snapshot, '_local_now', return_value=now), \
                patch.object(home_snapshot, 'collect_snapshot', return_value=fresh) as collect:
            first = await store.get('personal')
            self.assertEqual(first['comingUp'], [])
            self.assertTrue(first['refreshing'])
            await store._refresh_task
            store.reset_memory()
            loaded = await store.get('personal')
            self.assertEqual([item['age'] for item in loaded['comingUp']], ['22–23 Dec'])
            self.assertFalse(loaded['stale'])
            collect.assert_awaited_once()

    def test_recurring_ranges_use_occurrence_start_even_when_master_is_outside_window(self):
        zone = ZoneInfo('Asia/Kolkata')
        db = self.root / 'recurring.db'
        _write_stay_calendar(db, 'Asia/Kolkata')
        conn = sqlite3.connect(db)
        conn.execute("UPDATE CalendarItem SET start_date = 0, end_date = 172799, has_recurrences = 1, summary = 'Open studio'")
        second = dt.datetime(2026, 12, 24, tzinfo=zone)
        _add_first_day_occurrence(conn, 7, second, second + dt.timedelta(days=2, seconds=-1), zone)
        conn.commit()
        conn.close()
        now = dt.datetime(2026, 12, 23, 11, tzinfo=zone)
        events, err = home_snapshot.read_personal_calendar_events_sync(db, now)
        self.assertIsNone(err)
        today, coming = home_snapshot._build_personal_calendar_buckets(events, now)
        self.assertEqual([item['age'] for item in today], ['22–23 Dec'])
        self.assertEqual([item['age'] for item in coming], ['24–25 Dec'])
        self.assertNotEqual(today[0]['id'], coming[0]['id'])

    def test_all_day_range_across_dst_without_occurrence_cache(self):
        db = self.root / 'dst.db'
        zone = ZoneInfo('America/New_York')
        start = dt.datetime(2026, 3, 7, tzinfo=zone)
        end = dt.datetime(2026, 3, 9, tzinfo=zone)
        conn = _open_calendar(db)
        _add_event(conn, 7, 'weekend', 'Open studio', _apple(start), _apple(end), all_day=True, start_tz='_float')
        conn.commit()
        conn.close()
        now = dt.datetime(2026, 3, 8, 12, tzinfo=zone)
        events, err = home_snapshot.read_personal_calendar_events_sync(db, now)
        self.assertIsNone(err)
        today, coming = home_snapshot._build_personal_calendar_buckets(events, now)
        self.assertEqual([item['age'] for item in today], ['7–8 Mar'])
        self.assertEqual(coming, [])

    def test_recurring_occurrence_first_day_rows_reach_home_once(self):
        utc = dt.timezone.utc
        berlin = ZoneInfo("Europe/Berlin")
        cases = (
            ("Asia/Kolkata", "Asia/Kolkata"),
            ("Europe/Berlin", "Europe/Berlin"),
            ("America/Los_Angeles", "America/Los_Angeles"),
            ("Pacific/Auckland", "Pacific/Auckland"),
            ("Europe/Berlin", "Asia/Kolkata"),
        )
        choir = dt.datetime(2026, 12, 23, 18, 0, tzinfo=berlin)
        pottery = dt.datetime(2026, 12, 22, 10, 0, tzinfo=berlin)
        for reference, cache_name in cases:
            with self.subTest(reference=reference, cache_zone=cache_name):
                zone, cache_zone = ZoneInfo(reference), ZoneInfo(cache_name)
                db = self.root / f"Recurring-{reference.replace('/', '-')}-{cache_name.replace('/', '-')}.sqlitedb"
                conn = _open_calendar(db)
                _add_event(conn, 11, "0A11CE00-0000-4000-8000-000000000011", "Ada Example birthday",
                           _apple(dt.datetime(1990, 12, 23, tzinfo=utc)),
                           _apple(dt.datetime(1990, 12, 23, 23, 59, 59, tzinfo=utc)), all_day=True, start_tz="_float")
                birthday = dt.datetime(2026, 12, 23, tzinfo=cache_zone)
                _add_first_day_occurrence(conn, 11, birthday, birthday + dt.timedelta(days=1, seconds=-1), cache_zone)
                _add_event(conn, 12, "0A11CE00-0000-4000-8000-000000000012", "Choir practice",
                           _apple(dt.datetime(2026, 9, 2, 18, 0, tzinfo=berlin)),
                           _apple(dt.datetime(2026, 9, 2, 19, 30, tzinfo=berlin)), all_day=False, start_tz="Europe/Berlin")
                _add_first_day_occurrence(conn, 12, choir, choir + dt.timedelta(minutes=90), cache_zone)
                _add_event(conn, 13, "0A11CE00-0000-4000-8000-000000000013", "Pottery class",
                           _apple(pottery), _apple(pottery + dt.timedelta(hours=2)), all_day=False, start_tz="Europe/Berlin")
                _add_first_day_occurrence(conn, 13, pottery, pottery + dt.timedelta(hours=2), cache_zone)
                conn.commit()
                conn.close()

                now = dt.datetime(2026, 12, 21, 10, 0, tzinfo=zone)
                events, reason = home_snapshot.read_personal_calendar_events_sync(db, now, timeout=10)
                self.assertIsNone(reason)
                self.assertEqual(
                    sorted((ev["summary"], ev["date"], ev["startAt"]) for ev in events),
                    [
                        ("Ada Example birthday", "2026-12-23", dt.datetime(2026, 12, 23, tzinfo=zone).isoformat()),
                        ("Choir practice", choir.astimezone(zone).date().isoformat(), choir.astimezone(zone).isoformat()),
                        ("Pottery class", pottery.astimezone(zone).date().isoformat(), pottery.astimezone(zone).isoformat()),
                    ],
                )
                today, upcoming = home_snapshot._build_personal_calendar_buckets(events, now)
                birthday_rows = [r for r in today + upcoming if r["title"] == "Ada Example birthday"]
                self.assertEqual([(r["age"], r["occurrenceDate"]) for r in birthday_rows], [("Wed 23 Dec", "2026-12-23")])

    def test_floating_timed_events_keep_their_wall_clock_in_the_reference_zone(self):
        utc = dt.timezone.utc
        berlin = ZoneInfo("Europe/Berlin")
        cases = (
            ("Asia/Kolkata", "Asia/Kolkata"),
            ("Europe/Berlin", "Europe/Berlin"),
            ("America/Los_Angeles", "America/Los_Angeles"),
            ("Pacific/Auckland", "Pacific/Auckland"),
            ("Europe/Berlin", "Asia/Kolkata"),
        )
        call = dt.datetime(2026, 12, 22, 15, 0, tzinfo=berlin)
        for reference, cache_name in cases:
            with self.subTest(reference=reference, cache_zone=cache_name):
                zone, cache_zone = ZoneInfo(reference), ZoneInfo(cache_name)
                db = self.root / f"Floating-{reference.replace('/', '-')}-{cache_name.replace('/', '-')}.sqlitedb"
                conn = _open_calendar(db)
                _add_event(conn, 21, "0A11CE00-0000-4000-8000-000000000021", "Dentist check-up",
                           _apple(dt.datetime(2026, 12, 22, 9, 30, tzinfo=utc)),
                           _apple(dt.datetime(2026, 12, 22, 10, 15, tzinfo=utc)), all_day=False, start_tz="_float")
                _add_event(conn, 22, "0A11CE00-0000-4000-8000-000000000022", "Swim lesson",
                           _apple(dt.datetime(2026, 10, 6, 17, 15, tzinfo=utc)),
                           _apple(dt.datetime(2026, 10, 6, 18, 0, tzinfo=utc)), all_day=False, start_tz="_float")
                swim = dt.datetime(2026, 12, 23, 17, 15, tzinfo=cache_zone)
                _add_first_day_occurrence(conn, 22, swim, swim + dt.timedelta(minutes=45), cache_zone)
                _add_event(conn, 23, "0A11CE00-0000-4000-8000-000000000023", "Video call",
                           _apple(call), _apple(call + dt.timedelta(hours=1)), all_day=False, start_tz="Europe/Berlin")
                conn.commit()
                conn.close()

                now = dt.datetime(2026, 12, 21, 10, 0, tzinfo=zone)
                events, reason = home_snapshot.read_personal_calendar_events_sync(db, now, timeout=10)
                self.assertIsNone(reason)
                self.assertEqual(
                    sorted((ev["summary"], ev["startAt"]) for ev in events),
                    [
                        ("Dentist check-up", dt.datetime(2026, 12, 22, 9, 30, tzinfo=zone).isoformat()),
                        ("Swim lesson", dt.datetime(2026, 12, 23, 17, 15, tzinfo=zone).isoformat()),
                        ("Video call", call.astimezone(zone).isoformat()),
                    ],
                )
                today, upcoming = home_snapshot._build_personal_calendar_buckets(events, now)
                labels = {r["title"]: r["age"] for r in today + upcoming}
                self.assertEqual(labels["Dentist check-up"], "Tomorrow · 09:30")
                self.assertEqual(labels["Swim lesson"], "Wed 23 Dec · 17:15")

    def test_all_day_calendar_date_reads_floating_and_local_midnights(self):
        kolkata = ZoneInfo("Asia/Kolkata")
        floating = dt.datetime(2026, 12, 22, tzinfo=dt.timezone.utc).timestamp()
        local = dt.datetime(2026, 12, 22, tzinfo=kolkata).timestamp()
        for zone in (kolkata, ZoneInfo("Europe/Berlin"), ZoneInfo("America/Los_Angeles"), dt.timezone.utc):
            with self.subTest(zone=str(zone)):
                self.assertEqual(home_snapshot._all_day_calendar_date(floating, zone), dt.date(2026, 12, 22))
                self.assertEqual(home_snapshot._all_day_calendar_date(local, zone), dt.date(2026, 12, 22))

    def test_default_clock_applies_local_dst_rules_for_the_event_date(self):
        with patch.dict(os.environ, {"TZ": "America/New_York"}):
            zone = home_snapshot._local_now().tzinfo
        for month, expected in ((1, "07:00 -0500"), (7, "08:00 -0400")):
            with self.subTest(month=month):
                event = home_snapshot._parse_iso(f"2026-{month:02d}-15T12:00:00Z", tz=zone)
                self.assertEqual(event.strftime("%H:%M %z"), expected)

    def test_snapshot_calendar_buckets_and_slack_cache_label(self):
        path = self.root / "slack.json"
        path.write_text(json.dumps({"updatedAt": STAMP}))
        for zone, iso, label, age in CASES:
            with self.subTest(zone=zone):
                now = (INSTANT - dt.timedelta(hours=2)).astimezone(ZoneInfo(zone))
                slack = home_snapshot._read_slack_cache_sync(path, now)
                self.assertEqual(slack["updatedAt"], label)
                today, upcoming = home_snapshot._build_personal_calendar_buckets(
                    [{"summary": "Piano lesson", "startAt": STAMP}], now
                )
                self.assertEqual([r["age"] for r in today], [] if "Tomorrow" in age else [age])
                self.assertEqual([r["age"] for r in upcoming], [age] if "Tomorrow" in age else [])
                self.assertEqual((today + upcoming)[0]["_dueDate"], iso[:10])

    def test_counterparty_reply_uses_ledger_clock(self):
        for zone, _, label, _ in CASES:
            with self.subTest(zone=zone):
                verdict = home_freshness.counterparty_update(
                    {"summary": "Piano lesson"}, person_key="morgan",
                    baseline_epoch=INSTANT.timestamp() - 60,
                    inbound=[{"author": "Morgan", "ts": INSTANT.timestamp(), "text": "Piano lesson"}],
                    jira={}, tickets=set(), tokenize=lambda text: set(text.lower().split()),
                    normalize_person=str.lower, tz=ZoneInfo(zone),
                )
                self.assertEqual(verdict["reason"], f'Morgan wrote in Slack on {label}: "Piano lesson"')

    def test_vetting_dates_and_offsetless_evidence_follow_cutoff(self):
        path = self.root / "brief.jsonl"
        path.write_text(json.dumps({"ts": STAMP, "done": "Booked lesson"}) + "\n"
                        + json.dumps({"ts": "2026-12-15T12:00:00", "done": "Earlier note"}))
        for zone, iso, _, _ in CASES:
            with self.subTest(zone=zone):
                cutoff = dt.datetime(2026, 12, 15, 12, 1, tzinfo=ZoneInfo(zone))
                evidence = home_vetting._read_basal_brief_evidence(path, cutoff)
                self.assertEqual([r["date"] for r in evidence], [iso[:10]])

    def test_cached_calendar_preserves_update_in_reference_zone(self):
        path = self.root / "personal.json"
        events = [{"summary": "Piano lesson"}]
        path.write_text(json.dumps({"calendarUpdatedAt": STAMP, "calendarEvents": events}))
        for zone, iso, _, _ in CASES:
            with self.subTest(zone=zone):
                now = (INSTANT + dt.timedelta(hours=1)).astimezone(ZoneInfo(zone))
                self.assertEqual(refresh_personal_cache.preserve_cached_calendar_events(path, now),
                                 (events, iso))

    def test_calendar_cache_age_uses_elapsed_hours_across_dst(self):
        zone = ZoneInfo("America/New_York")
        cases = (
            ("2026-03-07T22:00:00-05:00", dt.datetime(2026, 3, 8, 10, 30, tzinfo=zone), True),
            ("2026-10-31T22:00:00-04:00", dt.datetime(2026, 11, 1, 9, 30, tzinfo=zone), False),
        )
        path = self.root / "personal.json"
        events = [{"summary": "Piano lesson"}]
        for updated, now, fresh in cases:
            with self.subTest(updated=updated):
                path.write_text(json.dumps({"calendarUpdatedAt": updated, "calendarEvents": events}))
                self.assertEqual(refresh_personal_cache.preserve_cached_calendar_events(path, now),
                                 (events, updated) if fresh else ([], None))
