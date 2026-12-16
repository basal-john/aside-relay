import datetime as dt
import json
import os
from unittest.mock import patch

from tests.backend import support

import compass
import config
import home_snapshot

TZ = dt.timezone(dt.timedelta(hours=1))
THU_13_JAN = dt.datetime(2028, 1, 13, 8, 0, tzinfo=TZ)
THU_9_DEC = dt.datetime(2027, 12, 9, 8, 0, tzinfo=TZ)

FIXTURE_WEEK = """# An Ordinary Tuesday | Journal

## Week of 2028-01-03

### 2028-01-07
- German: 45 min
- Leo: built a Roblox track together

## Week of 2028-01-10

### 2028-01-10 (Mon)
- German: 45 min, Hören Teil 3
- Leo: no
- Gym: pull day
- Projects: Pebble, pb
- After agent: started a pb change
- Free 20: yes
Long dinner, nothing else to note.

### Tue 11 Jan
German: no; Leo: no; Jordan: coffee walk; Gym: legs; After agent: started a relay tweak; Projects: relay

- 2028-01-12: German: none; Leo: no; Gym: 5 km run; After agent: started; Free 20: no

### 2028-01-14
- German: 90 min
"""


def personal_rail(*items, active_project=None):
    return {"overdue": [], "needsMe": list(items), "activeProject": active_project}


def rail_item(title, when, *, display=None, kind="due", source="Due"):
    return {
        "id": f"due:{abs(hash(title))}",
        "title": title,
        "displayTitle": display or title,
        "displayMeta": when,
        "kind": kind,
        "source": source,
        "allDay": False,
    }


TUE_7_DEC = dt.datetime(2027, 12, 7, 8, 0, tzinfo=TZ)
WED_8_DEC = dt.datetime(2027, 12, 8, 8, 0, tzinfo=TZ)
FRI_10_DEC = dt.datetime(2027, 12, 10, 8, 0, tzinfo=TZ)
TUE_4_JAN = dt.datetime(2028, 1, 4, 8, 0, tzinfo=TZ)
BANNED_UI_WORDS = (
    "Ordinary Tuesday", "trial day", "Ordinary week", "TODAY'S ONE MOVE", "Unknown", "not reported",
    "Journal.md", "Active personal projects", "How to get a real picture", "Do today", "Leave for tomorrow",
)
LANKA_LINES = [
    "If something at home breaks, fix it. Everything else waits until 4 Jan.",
    "Pebble, pb and relay wait until you're back. Nothing is broken.",
    "An empty hour is fine. Let it stay empty.",
]
LANKA_PROMPT = "Who did I spend time with today? What pulled me away? What can wait until I'm back?"


def visible_text(card):
    return " ".join([card["title"], card["oneMove"]["text"], *card["lines"], card["week"], card["checkIn"]["label"]])


def shutdown_rail():
    return personal_rail(
        rail_item("Lanka trip: Sky Air online check-in opens (ABCXYZ)", "10:25",
                  display="Sky Air online check-in opens (ABCXYZ)"),
        rail_item("Lanka trip: Home shutdown before 05:59 train", "19:00",
                  display="Home shutdown before 05:59 train"),
        rail_item("Medicine", "21:00", display="Take medicine"),
    )


class CompassBuilderTests(support.IsolatedBackendTest):
    def test_empty_journal_is_all_unknown_and_says_so_once(self):
        for journal in (None, "", "# Journal\n\n## Week of 2028-01-10\n"):
            card = compass.build_compass(THU_13_JAN, personal_rail(), journal)
            self.assertEqual(card["reportedDays"], 0)
            self.assertEqual(card["statusLine"], "Nothing reported yet")
            self.assertEqual(card["week"], "You haven't told me about this week yet.")
            self.assertEqual(card["mode"], "ordinary")
            self.assertEqual(card["title"], "Tonight")
            self.assertEqual(card["oneMove"]["text"], compass.ORDINARY_MOVE)
            for row in card["balance"]:
                self.assertEqual(row["state"], "unknown", row["key"])
                self.assertIsNone(row["value"], row["key"])  # unknown, never zero
            self.assertEqual(card["counts"]["unknown"], len(card["balance"]))
            self.assertNotIn("doToday", card)
            self.assertNotIn("leaveForLater", card)
            self.assertEqual(card["checkIn"]["prompt"], compass.CHECKIN_PROMPT)

    def test_fixture_week_classifies_over_less_ok_and_names_only_the_gaps(self):
        card = compass.build_compass(THU_13_JAN, personal_rail(), FIXTURE_WEEK)
        rows = {row["key"]: row for row in card["balance"]}
        self.assertEqual(card["reportedDays"], 3)  # 7 Jan (last week) and 14 Jan (future) are ignored
        self.assertEqual(rows["german"]["state"], "less")
        self.assertEqual(rows["german"]["value"], 45)
        self.assertEqual(rows["german"]["sessions"], 1)
        self.assertIn("journal:2028-01-10", rows["german"]["evidence"])
        self.assertEqual(rows["child"]["state"], "less")
        self.assertEqual(rows["partner"]["stateLabel"], "Done")
        self.assertEqual(rows["gym"]["state"], "ok")
        self.assertEqual(rows["projects"]["state"], "over")
        self.assertEqual(rows["projects"]["names"], ["Pebble", "pb", "relay"])
        self.assertEqual(rows["afterAgent"]["state"], "over")
        self.assertEqual(rows["free20"]["state"], "ok")
        self.assertEqual(card["counts"], {"over": 2, "less": 2, "ok": 3, "unknown": 0})

        # Presence first: the biggest gap is Leo, and the Leo line is not repeated.
        self.assertEqual(card["oneMove"]["text"], "Let Leo pick something to do together tonight, even for 20 minutes.")
        self.assertEqual(card["lines"], [compass.GERMAN_LINE])
        self.assertEqual(
            card["week"],
            "German once so far. Leo hasn't picked anything yet. "
            "You started something new right after an agent finished on 3 of 3 evenings. "
            "Jordan, gym and your free 20 minutes are on track.",
        )

    def test_unreported_signal_never_appears_in_the_week(self):
        card = compass.build_compass(THU_13_JAN, personal_rail(), "### 2028-01-11\n- Gym: legs\n")
        rows = {row["key"]: row for row in card["balance"]}
        self.assertEqual(rows["gym"]["state"], "ok")
        self.assertEqual(rows["german"]["state"], "unknown")
        self.assertEqual(card["week"], "Gym is on track.")

    def test_calendar_placeholder_never_counts_as_german_practice(self):
        placeholder = rail_item("German B1 practice", "19:30", kind="calendar", source="Calendar")
        card = compass.build_compass(THU_13_JAN, personal_rail(placeholder), None)
        german = next(row for row in card["balance"] if row["key"] == "german")
        self.assertEqual(german["state"], "unknown")
        self.assertIsNone(german["value"])

    def test_german_is_hidden_until_4_jan(self):
        before = compass.build_compass(TUE_7_DEC, personal_rail(), "### 2027-12-06\n- German: 45 min\n")
        self.assertEqual(before["mode"], "ordinary")
        self.assertNotIn("german", [b["key"] for b in before["balance"]])
        self.assertNotIn("German", visible_text(before))
        self.assertNotIn("B1", visible_text(before))

    def test_8_dec_pre_trip_evening(self):
        card = compass.build_compass(WED_8_DEC, personal_rail(), "## Week of 2027-12-06\n")
        self.assertEqual(card["mode"], "lanka")
        self.assertEqual(card["title"], "Tonight")
        self.assertEqual(
            card["oneMove"]["text"],
            "Two evenings left in Springfield. Close the laptop when work ends and spend it with Jordan and Leo.",
        )
        self.assertEqual(card["lines"], LANKA_LINES)
        self.assertEqual(card["week"], "You haven't told me about this week yet.")
        self.assertEqual(card["checkIn"]["prompt"], LANKA_PROMPT)
        self.assertEqual([b["key"] for b in card["balance"]], ["parents", "child", "partner", "phoneAway"])

    def test_9_dec_travel_eve_from_plan_fallback(self):
        card = compass.build_compass(THU_9_DEC, shutdown_rail(), "## Week of 2027-12-06\n")
        self.assertEqual(card["mode"], "lanka")
        self.assertEqual(card["title"], "Tonight")
        self.assertEqual(card["trip"]["source"], "plan")
        self.assertEqual(card["trialDay"], 4)
        self.assertEqual(
            card["oneMove"]["text"],
            "After the 19:00 shutdown the laptop goes in the bag. The evening is for Jordan and Leo.",
        )
        self.assertEqual(card["lines"], LANKA_LINES)
        self.assertTrue(all(b["target"] is None and b["state"] == "unknown" for b in card["balance"]))

    def test_10_dec_travel_day(self):
        project = {"title": "Lanka trip", "badge": "Lanka trip · Today", "startDate": "2027-12-10", "endDate": "2028-01-03"}
        card = compass.build_compass(FRI_10_DEC, personal_rail(active_project=project), None)
        self.assertEqual(card["mode"], "lanka")
        self.assertEqual(card["trip"]["source"], "feed")
        self.assertEqual(card["title"], "Today in Galle")
        self.assertEqual(card["oneMove"]["text"], "A travel day. Getting there together is the whole plan.")

    def test_galle_days_rotate_by_date(self):
        moves = [
            compass.build_compass(dt.datetime(2027, 12, day, 9, tzinfo=TZ), personal_rail(), None)["oneMove"]["text"]
            for day in (11, 12, 13, 14, 15)
        ]
        self.assertEqual(moves[:4], list(compass.AWAY_MOVES))
        self.assertEqual(moves[4], moves[0])
        same_day_again = compass.build_compass(dt.datetime(2027, 12, 11, 21, tzinfo=TZ), personal_rail(), None)
        self.assertEqual(same_day_again["oneMove"]["text"], moves[0])
        last_day = compass.build_compass(dt.datetime(2028, 1, 3, 9, tzinfo=TZ), personal_rail(), None)
        self.assertEqual(last_day["mode"], "lanka")
        self.assertEqual(last_day["title"], "Today in Galle")

    def test_visit_day_overrides_the_rotation(self):
        rail = personal_rail(rail_item("Cousin's wedding in Ella", "11:00", kind="calendar", source="Calendar"))
        card = compass.build_compass(dt.datetime(2027, 12, 19, 8, tzinfo=TZ), rail, None)
        self.assertEqual(card["oneMove"]["text"], "A day of visits. Being there is enough.")

    def test_lanka_week_uses_only_people_signals(self):
        journal = (
            "### 2027-12-13\n- Parents: long lunch, the story about the farm\n- Leo: no\n- Phone: away at dinner\n"
            "- German: 45 min\n- After agent: started\n- Gym: run\n"
            "### 2027-12-14\n- Leo: no\n- Phone: no\n"
            "### 2027-12-15\n- Leo: no\n- Jordan: tea on the veranda\n- Phone: away\n"
        )
        card = compass.build_compass(dt.datetime(2027, 12, 16, 9, tzinfo=TZ), personal_rail(), journal)
        self.assertEqual(
            card["week"],
            "Leo hasn't picked anything yet. You had time with your parents and Jordan. The phone stayed away.",
        )
        for word in ("German", "gym", "agent", "20 minutes"):
            self.assertNotIn(word, visible_text(card))

    def test_4_jan_reverts_to_ordinary_with_german(self):
        card = compass.build_compass(TUE_4_JAN, personal_rail(), None)
        self.assertEqual(card["mode"], "ordinary")
        self.assertIsNone(card["trip"])
        self.assertEqual(card["title"], "Tonight")
        self.assertEqual(card["oneMove"]["text"], compass.ORDINARY_MOVE)
        self.assertIn("german", [b["key"] for b in card["balance"]])
        self.assertEqual(card["lines"], [compass.CHILD_LINE, compass.GERMAN_LINE])
        self.assertEqual(card["checkIn"]["prompt"], compass.CHECKIN_PROMPT)

    def test_other_feed_trip_without_plan_extras(self):
        project = {"title": "Lisbon trip", "badge": "Lisbon trip · 0d", "startDate": "2028-03-01", "endDate": "2028-03-05"}
        now = dt.datetime(2028, 3, 2, 9, 0, tzinfo=TZ)
        card = compass.build_compass(now, personal_rail(active_project=project), "### 2028-02-29\n- Gym: no\n")
        self.assertEqual(card["mode"], "travel")
        self.assertEqual(card["trip"]["source"], "feed")
        self.assertEqual(card["title"], "Today")
        self.assertNotIn("gym", [b["key"] for b in card["balance"]])

    def test_busy_day_switches_to_smaller_plan(self):
        rail = personal_rail(
            rail_item("Dentist", "08:30"),
            rail_item("Pick up Leo", "15:30"),
            rail_item("Parents' evening", "18:00"),
        )
        card = compass.build_compass(THU_13_JAN, rail, None)
        self.assertEqual(card["mode"], "busy")
        self.assertEqual(card["oneMove"]["text"], "A full day. Being there is enough tonight.")
        self.assertEqual(card["lines"], [compass.CHILD_LINE])

    def test_visible_copy_has_no_system_words_or_em_dashes(self):
        days = [TUE_7_DEC, WED_8_DEC, THU_9_DEC, FRI_10_DEC, TUE_4_JAN, THU_13_JAN]
        days += [dt.datetime(2027, 12, d, 9, tzinfo=TZ) for d in range(11, 24)]
        for now in days:
            for journal in (None, FIXTURE_WEEK):
                card = compass.build_compass(now, shutdown_rail(), journal)
                text = visible_text(card)
                for word in BANNED_UI_WORDS:
                    self.assertNotIn(word, text, f"{now.date()} {word}")
                self.assertNotIn("\u2014", text)
                self.assertNotIn("\u2013", text)
                self.assertLessEqual(len(card["lines"]), 3)

    def test_trial_day_and_review(self):
        self.assertEqual(compass.build_compass(dt.datetime(2027, 12, 6, 9, tzinfo=TZ), {}, None)["trialDay"], 1)
        self.assertEqual(compass.build_compass(dt.datetime(2027, 12, 12, 9, tzinfo=TZ), {}, None)["trialDay"], 7)
        later = compass.build_compass(dt.datetime(2028, 1, 5, 9, tzinfo=TZ), {}, None)
        self.assertIsNone(later["trialDay"])
        self.assertEqual(later["reviewOn"], "2028-01-09")

    def test_read_journal_missing_file_returns_none(self):
        self.assertIsNone(compass.read_journal_sync(self.root / "missing.md"))
        card = compass.compass_for_personal({}, THU_13_JAN, journal_path=self.root / "missing.md")
        self.assertEqual(card["statusLine"], "Nothing reported yet")

    def test_question_mark_means_not_reported(self):
        days = compass.parse_journal("### 2027-12-16\n- Leo: ?\n- Jordan: ??\n- Parents: unknown\n", default_year=2027)
        self.assertEqual(days[dt.date(2027, 12, 16)], {})

    def test_parents_key_parses(self):
        days = compass.parse_journal("### 2027-12-16\n- Parents: yes\n- Phone away: no\n", default_year=2027)
        self.assertEqual(days[dt.date(2027, 12, 16)], {"parents": {"done": True}, "phoneAway": {"done": False}})


class CompassSnapshotTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.journal = self.root / "Journal.md"
        self.journal.write_text(FIXTURE_WEEK, encoding="utf-8")
        self.enterContext(patch.object(config, "COMPASS_JOURNAL_FILE", self.journal))
        self.enterContext(patch.object(home_snapshot, "_local_now", return_value=THU_13_JAN))
        now = THU_13_JAN
        self.snapshot = home_snapshot._empty_snapshot(now, stale=False)
        self.snapshot["generatedAt"] = now.isoformat()
        self.snapshot["generatedAtEpoch"] = now.timestamp()

    def test_personal_scope_has_compass_and_work_scope_has_none(self):
        personal = home_snapshot.format_response(self.snapshot, "personal", stale=False, refreshing=False)
        self.assertEqual(personal["compass"]["statusLine"], "2 overdoing · 2 doing less · 3 on track")
        self.assertEqual(personal["compass"]["title"], "Tonight")
        self.assertEqual(personal["scopes"]["personal"]["compass"]["reportedDays"], 3)

        work = home_snapshot.format_response(self.snapshot, "work", stale=False, refreshing=False)
        self.assertNotIn("compass", work)
        self.assertNotIn("compass", work["scopes"]["work"])
        self.assertNotIn("personal", work["scopes"])

        full = home_snapshot.format_response(self.snapshot, None, stale=False, refreshing=False)
        self.assertIn("compass", full["scopes"]["personal"])
        self.assertNotIn("compass", full["scopes"]["work"])

    def test_compass_is_rebuilt_per_request_from_the_journal(self):
        self.snapshot["scopes"]["personal"]["compass"] = {"statusLine": "stale cached value"}
        first = home_snapshot.format_response(self.snapshot, "personal", stale=False, refreshing=False)
        self.assertEqual(first["compass"]["reportedDays"], 3)
        self.journal.write_text("# Journal\n", encoding="utf-8")
        second = home_snapshot.format_response(self.snapshot, "personal", stale=False, refreshing=False)
        self.assertEqual(second["compass"]["statusLine"], "Nothing reported yet")

    def test_builder_failure_hides_card_without_breaking_snapshot(self):
        with patch.object(compass, "build_compass", side_effect=RuntimeError("boom")):
            resp = home_snapshot.format_response(self.snapshot, "personal", stale=False, refreshing=False)
        self.assertIsNone(resp["compass"])
        self.assertIn("needsMe", resp)

    async def test_api_work_scope_has_no_compass(self):
        snapshot_file = self.root / "state" / "home-snapshot.json"
        self.enterContext(patch.object(home_snapshot.store, "_path_override", snapshot_file))
        self.enterContext(patch.object(home_snapshot.store, "_dismissed_path_override", self.root / "state" / "dismissed.json"))
        home_snapshot.store.reset_memory()
        self.addCleanup(home_snapshot.store.reset_memory)
        snapshot = dict(self.snapshot, version=home_snapshot.SNAPSHOT_VERSION, date=THU_13_JAN.date().isoformat())
        home_snapshot._write_snapshot_atomic_sync(snapshot_file, snapshot)
        with patch.object(config, "HOME_SNAPSHOT_TTL_SEC", 10**9):
            async with support.api_client() as client:
                work = (await client.get("/api/home-snapshot?scope=work")).json()
                personal = (await client.get("/api/home-snapshot?scope=personal")).json()
        self.assertNotIn("compass", work)
        self.assertEqual(personal["compass"]["mode"], "ordinary")
        self.assertEqual(personal["compass"]["reportedDays"], 3)


class ProjectDateRangeTests(support.IsolatedBackendTest):
    def test_active_project_exposes_trip_dates(self):
        projects = self.root / "Projects"
        projects.mkdir()
        (projects / "Lanka Trip Dec 2027.md").write_text(
            "# Lanka trip, 10 Dec 2027 to 3 Jan 2028\n\n- [ ] 9 Dec 19:00 Home shutdown\n", encoding="utf-8"
        )
        now = dt.datetime(2027, 12, 8, 9, tzinfo=TZ)
        os.utime(projects / "Lanka Trip Dec 2027.md", (now.timestamp(), now.timestamp()))  # recently edited
        result = home_snapshot._read_personal_projects_sync(projects, now)
        self.assertEqual(result["activeProject"]["startDate"], "2027-12-10")
        self.assertEqual(result["activeProject"]["endDate"], "2028-01-03")
