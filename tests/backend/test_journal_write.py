from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

from tests.backend import support

import compass  # noqa: E402
import journal_write  # noqa: E402

BERLIN = ZoneInfo("Europe/Berlin")
TRIP_TZ = ZoneInfo("Asia/Colombo")
REPO = Path(__file__).resolve().parents[2]
HEADER = (
    "# An Ordinary Tuesday | Journal\n\n"
    "Private daily entries for Alex. Keep one entry per reported day, grouped by the Monday of its week. "
    "Use the local date. Leave unreported days blank.\n\n## Week of 2027-12-06\n"
)


class JournalWriterTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.journal = self.root / "handover" / "Journal.md"
        self.journal.parent.mkdir(parents=True, exist_ok=True)
        self.journal.write_text(HEADER, encoding="utf-8")

    def run_cli(self, *argv: str) -> tuple[int, dict]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = journal_write.main(["--journal", str(self.journal), *argv])
        return code, json.loads(out.getvalue())

    def text(self) -> str:
        return self.journal.read_text(encoding="utf-8")

    def test_new_day_is_added_under_its_week_and_header_is_untouched(self):
        code, result = self.run_cli("add", "--date", "2027-12-08", "--kv", "Leo=watched his Roblox build",
                                    "--kv", "Phone=away at dinner")
        self.assertEqual(code, 0)
        self.assertTrue(result["ok"])
        self.assertEqual(result["parsed"], {"child": {"done": True}, "phoneAway": {"done": True}})
        self.assertEqual(
            self.text(),
            HEADER + "\n### 2027-12-08 (Wed)\n- Leo: watched his Roblox build\n- Phone: away at dinner\n",
        )
        self.assertTrue(self.text().startswith(HEADER))

    def test_merge_replaces_a_key_and_never_duplicates_the_day(self):
        self.run_cli("add", "--date", "2027-12-08", "--kv", "Leo=no", "--kv", "Pulled away=pb build")
        code, result = self.run_cli("add", "--date", "2027-12-08", "--kv", "leo=Lego after dinner",
                                    "--kv", "Can wait=relay polish")
        self.assertEqual(code, 0)
        self.assertEqual(self.text().count("2027-12-08"), 1)
        self.assertEqual(self.text().count("Leo:"), 1)
        self.assertIn("- Leo: Lego after dinner", self.text())
        self.assertEqual(result["parsed"]["child"], {"done": True})
        self.assertEqual(result["parsed"]["pulledAway"], {"text": "pb build"})
        self.assertEqual(result["parsed"]["canWait"], {"text": "relay polish"})

    def test_later_value_in_one_call_wins_and_separators_stay_one_field(self):
        code, result = self.run_cli("add", "--date", "2027-12-08", "--kv", "Phone=no", "--kv",
                                    "Phone=away; at dinner | mostly")
        self.assertEqual(code, 0)
        self.assertIn("- Phone: away, at dinner, mostly", self.text())
        self.assertEqual(result["parsed"], {"phoneAway": {"done": True}})

    def test_days_are_ordered_and_missing_week_heading_is_created(self):
        self.run_cli("add", "--date", "2027-12-09", "--kv", "Jordan=tea")
        self.run_cli("add", "--date", "2027-12-07", "--kv", "Jordan=no")
        self.run_cli("add", "--date", "2027-12-14", "--kv", "Parents=long lunch")
        text = self.text()
        self.assertLess(text.index("### 2027-12-07"), text.index("### 2027-12-09"))
        self.assertIn("## Week of 2027-12-13\n\n### 2027-12-14 (Tue)\n- Parents: long lunch\n", text)
        self.assertLess(text.index("### 2027-12-09"), text.index("## Week of 2027-12-13"))
        days = compass.parse_journal(text, default_year=2027)
        self.assertEqual(sorted(days), [dt.date(2027, 12, 7), dt.date(2027, 12, 9), dt.date(2027, 12, 14)])

    def test_unknown_key_and_unreadable_value_are_rejected_without_writing(self):
        code, result = self.run_cli("add", "--date", "2027-12-08", "--kv", "Mood=great")
        self.assertEqual(code, 1)
        self.assertIn("unknown key", result["error"])
        code, result = self.run_cli("add", "--date", "2027-12-08", "--kv", "After agent=hmm")
        self.assertEqual(code, 1)
        self.assertIn("could not read After agent", result["error"])
        code, _ = self.run_cli("add", "--date", "2027-12-08", "--kv", "Leo=?")
        self.assertEqual(code, 1)
        self.assertEqual(self.text(), HEADER)

    def test_hand_written_inline_entry_is_merged_not_duplicated(self):
        self.journal.write_text(HEADER + "\n- 2027-12-09: Leo: yes; Free 20: no\n", encoding="utf-8")
        code, result = self.run_cli("add", "--date", "2027-12-09", "--kv", "Leo=no")
        self.assertEqual(code, 0)
        self.assertEqual(result["parsed"], {"child": {"done": False}, "free20": {"done": False}})
        self.assertEqual(self.text().count("2027-12-09"), 1)

    def test_show_and_remove_day_or_key(self):
        self.run_cli("add", "--date", "2027-12-08", "--kv", "Leo=Lego", "--kv", "Phone=away")
        self.run_cli("add", "--date", "2027-12-09", "--kv", "Jordan=tea")
        code, shown = self.run_cli("show", "--date", "2027-12-08")
        self.assertEqual(code, 0)
        self.assertEqual(shown["entry"], "### 2027-12-08 (Wed)\n- Leo: Lego\n- Phone: away")
        code, removed = self.run_cli("remove", "--date", "2027-12-08", "--key", "Phone")
        self.assertTrue(removed["removed"])
        self.assertEqual(removed["parsed"], {"child": {"done": True}})
        code, removed = self.run_cli("remove", "--date", "2027-12-08")
        self.assertEqual(code, 0)
        self.assertTrue(removed["removed"])
        self.assertIsNone(removed["parsed"])
        self.assertEqual(self.text(), HEADER + "\n### 2027-12-09 (Thu)\n- Jordan: tea\n")
        code, again = self.run_cli("remove", "--date", "2027-12-08")
        self.assertFalse(again["removed"])

    def test_file_mode_atomic_write_and_one_backup_per_day(self):
        os.chmod(self.journal, 0o644)
        self.run_cli("--now", "2027-12-08T21:00:00+01:00", "add", "--kv", "Leo=Lego")
        self.run_cli("--now", "2027-12-08T22:00:00+01:00", "add", "--kv", "Jordan=tea")
        self.assertEqual(stat.S_IMODE(self.journal.stat().st_mode), 0o600)
        backups = sorted((self.journal.parent / ".backups").iterdir())
        self.assertEqual([b.name for b in backups], ["Journal-2027-12-08.md"])
        self.assertEqual(backups[0].read_text(encoding="utf-8"), HEADER)  # before the first write of the day
        self.assertEqual(stat.S_IMODE(backups[0].stat().st_mode), 0o600)
        leftovers = [p.name for p in self.journal.parent.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_default_date_uses_the_local_day_rule(self):
        cases = {
            "2027-12-08T21:00:00+01:00": ("2027-12-08", "Europe/Berlin"),
            "2027-12-09T02:30:00+01:00": ("2027-12-08", "Europe/Berlin"),  # before 04:00 is yesterday
            "2027-12-09T23:45:00+01:00": ("2027-12-09", "Europe/Berlin"),  # still home the night before
            "2027-12-12T22:30:00+05:30": ("2027-12-12", "Asia/Colombo"),
            "2027-12-13T01:30:00+05:30": ("2027-12-12", "Asia/Colombo"),
            "2027-12-13T04:15:00+05:30": ("2027-12-13", "Asia/Colombo"),  # Berlin still says 12 Dec
            "2028-01-04T20:00:00+01:00": ("2028-01-04", "Europe/Berlin"),
        }
        for now, (day, zone) in cases.items():
            code, result = self.run_cli("--now", now, "date")
            self.assertEqual((result["date"], result["zone"]), (day, zone), now)
        self.run_cli("--now", "2027-12-13T01:30:00+05:30", "add", "--kv", "Parents=the farm story")
        self.assertIn("### 2027-12-12 (Sun)\n- Parents: the farm story", self.text())

    def test_journal_path_matches_config(self):
        import config

        self.assertEqual(compass.journal_file(), config.COMPASS_JOURNAL_FILE)

    def test_cli_runs_isolated_like_the_skill(self):
        proc = subprocess.run(
            [sys.executable, "-I", str(REPO / "journal_write.py"), "--journal", str(self.journal),
             "add", "--date", "2027-12-08", "--kv", "Leo=Lego"],
            capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(json.loads(proc.stdout)["ok"])
        bad = subprocess.run(
            [sys.executable, "-I", str(REPO / "journal_write.py"), "--journal", str(self.journal),
             "add", "--kv", "Nope=1"],
            capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(bad.returncode, 1)


class CompassLocalDayTests(support.IsolatedBackendTest):
    def test_card_and_writer_agree_on_the_day_in_lanka(self):
        for local, day in (
            (dt.datetime(2027, 12, 12, 22, 30, tzinfo=TRIP_TZ), dt.date(2027, 12, 12)),
            (dt.datetime(2027, 12, 13, 1, 30, tzinfo=TRIP_TZ), dt.date(2027, 12, 12)),
        ):
            card = compass.build_compass(local, {}, None)
            self.assertEqual(card["date"], day.isoformat())
            self.assertEqual(compass.local_day(local), day)
            # Same instant, expressed in Berlin time, gives the same day.
            self.assertEqual(compass.build_compass(local.astimezone(BERLIN), {}, None)["date"], day.isoformat())

    def test_written_entry_changes_the_week_sentence(self):
        journal = self.root / "Journal.md"
        journal.write_text(HEADER, encoding="utf-8")
        now = dt.datetime(2027, 12, 8, 22, 0, tzinfo=BERLIN)
        before = compass.compass_for_personal({}, now, journal_path=journal)
        self.assertEqual(before["week"], "You haven't told me about this week yet.")
        with contextlib.redirect_stdout(io.StringIO()):
            code = journal_write.main(["--journal", str(journal), "--now", now.isoformat(), "add",
                                       "--kv", "Leo=watched his Roblox build", "--kv", "Phone=away at dinner"])
        self.assertEqual(code, 0)
        after = compass.compass_for_personal({}, now, journal_path=journal)
        self.assertEqual(after["reportedDays"], 1)
        self.assertEqual(after["week"], "You had time with Leo. The phone stayed away.")
