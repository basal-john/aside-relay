from __future__ import annotations

import datetime as dt
import json
import os
import time
from unittest.mock import patch
from zoneinfo import ZoneInfo

from tests.backend import support

import compass  # noqa: E402
import home_snapshot  # noqa: E402
import work_away  # noqa: E402

BERLIN = ZoneInfo("Europe/Berlin")
TRIP_TZ = ZoneInfo("Asia/Colombo")


def berlin(y, m, d, hh=9, mm=0):
    return dt.datetime(y, m, d, hh, mm, tzinfo=BERLIN)


def busy_work_snapshot(now):
    snap = home_snapshot._empty_snapshot(now, stale=False)
    snap["generatedAt"] = now.isoformat()
    snap["generatedAtEpoch"] = now.timestamp()
    work = snap["scopes"]["work"]
    work["followups"] = [{"id": "f1", "title": "Reply to Morgan about the ABC roadmap", "who": "Morgan"}]
    work["commitments"] = [{"id": "c1", "title": "Review NC-1234 test plan"}]
    work["slackActions"] = [{"id": "s1", "title": "Answer Dax in #team-alpha"}]
    work["oneOnOnes"] = [{"id": "o1", "title": "1:1 with Nolan"}]
    work["later"] = [{"id": "l1", "title": "Quarterly OKR draft"}]
    work["briefingLine"] = "Three follow-ups and a 1:1 with Nolan today."
    work["counts"] = {**work["counts"], "followups": 1, "commitments": 1, "slack": 1, "oneOnOnes": 1, "later": 1}
    work["slackMeta"] = {"lastSweep": now.isoformat(), "openTodos": 4, "cached": True}
    snap["scopes"]["personal"]["needsMe"] = [{"id": "p1", "title": "Pack Leo's bag", "kind": "todo"}]
    return snap


class AwayOn(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {work_away.ENABLED_ENV: "1"}))


WORK_WORDS = ("Morgan", "NC-1234", "Dax", "Nolan", "OKR", "follow-ups", "team-alpha")


class WorkAwayWindowTests(AwayOn):
    def test_window_boundaries(self):
        self.assertIsNone(work_away.work_away(berlin(2027, 12, 9, 23, 59)))
        away = work_away.work_away(berlin(2027, 12, 10, 0, 0))
        self.assertEqual(away["state"], "away")
        self.assertEqual(away["headline"], "Work can wait until 4 Jan.")
        self.assertEqual(away["line"], "The team has it. Enjoy Galle with Jordan, Leo and your parents.")
        self.assertEqual(work_away.work_away(berlin(2028, 1, 3, 23, 59))["state"], "away")
        back = work_away.work_away(berlin(2028, 1, 4, 0, 0))
        self.assertEqual(back["state"], "welcomeBack")
        self.assertEqual(back["headline"], "Welcome back.")
        self.assertEqual([a["label"] for a in back["actions"]], ["Catch me up"])
        self.assertIsNone(work_away.work_away(berlin(2028, 1, 5, 0, 0)))

    def test_days_are_berlin_days_even_from_lanka(self):
        # 04:00 TRIP_TZ on 10 Dec is still 9 Dec in Berlin: Work as usual.
        self.assertIsNone(work_away.work_away(dt.datetime(2027, 12, 10, 4, 0, tzinfo=TRIP_TZ)))
        self.assertEqual(work_away.work_away(dt.datetime(2027, 12, 10, 4, 30, tzinfo=TRIP_TZ))["state"], "away")

    def test_catch_up_button_only_on_the_last_two_days(self):
        summary = "Give me a short summary of what happened at work today. Only what I would want to know, " \
                  "in plain words, and say clearly if nothing needs me."
        catch_up = "Catch me up on work since 10 Dec: what changed, what was decided, and what needs me on 4 Jan. " \
                   "Keep it short."
        for day in (dt.date(2027, 12, 10), dt.date(2027, 12, 17), dt.date(2028, 1, 1)):
            actions = work_away.work_away(berlin(day.year, day.month, day.day))["actions"]
            self.assertEqual(actions, [{"label": "What happened at work today?", "prompt": summary}], day)
        for day in (2, 3):
            actions = work_away.work_away(berlin(2028, 1, day))["actions"]
            self.assertEqual([a["label"] for a in actions], ["What happened at work today?", "Catch me up before 4 Jan"])
            self.assertEqual(actions[1]["prompt"], catch_up)

    def test_window_is_sent_ahead_so_the_app_can_choose_personal_before_paint(self):
        expected = {"from": "2027-12-10", "until": "2028-01-04"}
        self.assertEqual(work_away.away_window(berlin(2027, 12, 8)), expected)
        self.assertEqual(work_away.away_window(berlin(2028, 1, 3, 23, 59)), expected)
        self.assertIsNone(work_away.away_window(berlin(2028, 1, 4, 0, 0)))

    def test_kill_switch(self):
        with patch.dict(os.environ, {work_away.ENABLED_ENV: "0"}):
            self.assertIsNone(work_away.work_away(berlin(2027, 12, 12)))

    def test_window_comes_from_the_plan_trip(self):
        trip = next(t for t in compass.PLAN["away"] if t.get("workAway"))
        self.assertEqual((trip["start"], trip["end"]), (dt.date(2027, 12, 10), dt.date(2028, 1, 3)))
        plan = {**compass.PLAN, "away": ({**trip, "workAway": False},)}
        self.assertIsNone(work_away.work_away(berlin(2027, 12, 12), plan))


class WorkAwaySnapshotTests(AwayOn):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {work_away.AS_OF_ENV: str(self.root / "no-override.json")}))
        self.enterContext(patch.object(compass, "read_journal_sync", return_value=None))

    def respond(self, now, scope):
        with patch.object(home_snapshot, "_local_now", return_value=now):
            return home_snapshot.format_response(busy_work_snapshot(now), scope, stale=False, refreshing=False)

    def test_away_response_carries_no_work_content_or_counts(self):
        now = berlin(2027, 12, 10, 0, 0)
        for scope in ("work", None):
            resp = self.respond(now, scope)
            self.assertEqual(resp["workAway"]["state"], "away")
            work = resp["scopes"]["work"]
            text = json.dumps(work)
            for word in WORK_WORDS:
                self.assertNotIn(word, text, (scope, word))
            self.assertTrue(all(v == 0 for v in work["counts"].values()), work["counts"])
            self.assertEqual(work["briefingLine"], "")
            self.assertEqual(work["slackMeta"]["openTodos"], 0)
            for key in ("followups", "commitments", "slackActions", "oneOnOnes", "later", "todo"):
                self.assertEqual(work[key], [], key)
        work_resp = self.respond(now, "work")
        self.assertEqual(work_resp["followups"], [])
        self.assertEqual(work_resp["counts"]["followups"], 0)

    def test_personal_is_unchanged_while_away(self):
        resp = self.respond(berlin(2027, 12, 12), "personal")
        self.assertEqual(resp["workAway"]["state"], "away")
        self.assertEqual(resp["needsMe"][0]["title"], "Pack Leo's bag")
        self.assertEqual(resp["compass"]["title"], "Today in Galle")
        self.assertEqual(resp["workAwayWindow"], {"from": "2027-12-10", "until": "2028-01-04"})
        before = self.respond(berlin(2027, 12, 8), "work")
        self.assertIsNone(before["workAway"])
        self.assertEqual(before["workAwayWindow"], {"from": "2027-12-10", "until": "2028-01-04"})

    def test_before_and_after_the_window_work_is_as_usual(self):
        for now, state in ((berlin(2027, 12, 9, 23, 59), None), (berlin(2028, 1, 4, 8), "welcomeBack"),
                           (berlin(2028, 1, 5, 8), None)):
            resp = self.respond(now, "work")
            self.assertEqual((resp["workAway"] or {}).get("state"), state, now)
            self.assertEqual(resp["followups"][0]["title"], "Reply to Morgan about the ABC roadmap")
            self.assertEqual(resp["counts"]["followups"], 1)


class AsOfOverrideTests(AwayOn):
    def write(self, payload, mode=0o600):
        path = self.root / "home-as-of.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        os.chmod(path, mode)
        return path

    def test_fresh_private_file_moves_the_date(self):
        path = self.write({"asOf": "2027-12-10T09:00:00+01:00"})
        self.assertEqual(work_away.as_of_override(path), berlin(2027, 12, 10, 9))
        naive = self.write({"asOf": "2028-01-04T09:00:00"})
        self.assertEqual(work_away.as_of_override(naive), berlin(2028, 1, 4, 9))

    def test_stale_shared_missing_or_broken_files_are_ignored(self):
        path = self.write({"asOf": "2027-12-10T09:00:00+01:00"})
        self.assertIsNone(work_away.as_of_override(path, now_epoch=time.time() + work_away.AS_OF_MAX_AGE_S + 5))
        self.assertIsNone(work_away.as_of_override(self.write({"asOf": "2027-12-10"}, mode=0o666)))
        self.assertIsNone(work_away.as_of_override(self.root / "missing.json"))
        self.assertIsNone(work_away.as_of_override(self.write({"when": "x"})))
        self.assertIsNone(work_away.as_of_override(self.write({"asOf": "not a date"})))

    def test_format_response_uses_the_override(self):
        path = self.write({"asOf": "2027-12-10T09:00:00+01:00"})
        today = berlin(2027, 12, 8, 9)
        with patch.dict(os.environ, {work_away.AS_OF_ENV: str(path)}), \
                patch.object(home_snapshot, "_local_now", return_value=today), \
                patch.object(compass, "read_journal_sync", return_value=None):
            resp = home_snapshot.format_response(busy_work_snapshot(today), "work", stale=False, refreshing=False)
        self.assertEqual(resp["workAway"]["state"], "away")
        self.assertEqual(resp["followups"], [])

    async def test_request_parameters_cannot_move_the_date(self):
        import config

        today = berlin(2027, 12, 8, 9)
        snapshot_file = self.root / "state" / "home-snapshot.json"
        self.enterContext(patch.object(home_snapshot.store, "_path_override", snapshot_file))
        self.enterContext(patch.object(home_snapshot.store, "_dismissed_path_override", self.root / "state" / "d.json"))
        self.enterContext(patch.dict(os.environ, {work_away.AS_OF_ENV: str(self.root / "none.json")}))
        self.enterContext(patch.object(home_snapshot, "_local_now", return_value=today))
        home_snapshot.store.reset_memory()
        self.addCleanup(home_snapshot.store.reset_memory)
        snapshot = dict(busy_work_snapshot(today), version=home_snapshot.SNAPSHOT_VERSION, date="2027-12-08")
        home_snapshot._write_snapshot_atomic_sync(snapshot_file, snapshot)
        with patch.object(config, "HOME_SNAPSHOT_TTL_SEC", 10**9):
            async with support.api_client() as client:
                for query in ("asOf=2027-12-10", "as_of=2027-12-10T09:00", "now=2027-12-10", "date=2027-12-10"):
                    resp = (await client.get(f"/api/home-snapshot?scope=work&{query}",
                                             headers={"x-aside-as-of": "2027-12-10"})).json()
                    self.assertIsNone(resp["workAway"], query)
                    self.assertEqual(resp["counts"]["followups"], 1, query)
