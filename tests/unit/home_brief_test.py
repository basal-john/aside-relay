import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import home_brief


class HomeBriefTest(unittest.TestCase):
    def test_rank_prefers_needs_you_and_skips_seen(self):
        day = date(2026, 11, 30)
        entries = [
            {
                "id": "a1",
                "ts": "2026-11-30T10:00:00+01:00",
                "done": "Merged the draft PR",
                "know": "CI still running on master",
                "remember": "",
                "agent": "bb · Claude",
                "people": ["Alex"],
                "link": "https://example.com/pr/1",
            }
        ]
        sessions = [{"id": "sess1", "title": "Slack chase", "status": "interrupted", "preview": "Waiting on reply", "updatedAt": "2026-11-30T11:00:00Z"}]
        routines = [{"id": "r1", "name": "Nightly brief", "status": "paused", "pausedAt": "2026-11-30T08:00:00Z"}]
        brief = home_brief.build_brief(entries=entries, sessions=sessions, routines=routines, seen=set(), day=day)
        self.assertEqual(brief["focus"]["kind"], "needs_you")
        self.assertEqual(brief["counts"]["total"], 4)
        seen = {brief["focus"]["id"]}
        brief2 = home_brief.build_brief(entries=entries, sessions=sessions, routines=routines, seen=seen, day=day)
        self.assertNotEqual(brief2["focus"]["id"], brief["focus"]["id"])

    def test_seen_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "brief-seen.json"
            home_brief.save_seen(path, ["a", "b"])
            self.assertEqual(home_brief.load_seen(path), {"a", "b"})
            data = json.loads(path.read_text())
            self.assertEqual(data["version"], 1)


if __name__ == "__main__":
    unittest.main()
