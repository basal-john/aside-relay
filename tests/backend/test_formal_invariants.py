"""Lock bounded proof coverage, including minimal known discrepancies at the audited base."""

import json
from pathlib import Path
import subprocess
import sys
import unittest

from tests.formal.model_checker import check_state_machine


class FormalInvariants(unittest.TestCase):
    def test_production_domains(self):
        suite = Path(__file__).resolve().parents[1] / "formal" / "verify_invariants.py"
        run = subprocess.run([sys.executable, suite], text=True, capture_output=True, timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        witnesses = {
            "06": ([["hub", "next", "poll"], False], 6),
            "08": ([1, 2], 2),
            "09b": (4096, 1),
            "10b": ("second", 1),
            "12b": (256, 1),
            "18": (["unknown", None], 3),
            "19": ("a", 5),
            "20": ([["F", "V"], 0], 19),
            "21b": ([True, 0, 40000], 6),
            "20c": (["subscribe-during", "assistant"], 2),
        }
        catalog = (suite.parents[2] / "docs" / "invariants.md").read_text()
        documented = {}
        for line in catalog.splitlines():
            if line.startswith("| ") and line[2].isdigit():
                key, _, _, _, count, verdict, _ = (cell.strip() for cell in line.strip("|").split("|"))
                self.assertNotIn(key, documented)
                documented[key] = (int(count), verdict)
        measured = {
            row["name"]: (row.get("states_explored", row.get("inputs_checked")), row["verdict"])
            for row in report["invariants"]
        }
        self.assertEqual(documented, measured)
        ids = [row["name"] for row in report["invariants"]]
        self.assertCountEqual(
            ids,
            [f"{i:02}" for i in range(1, 26)]
            + ["01b", "07b", "09b", "10b", "12b", "15b", "20b", "20c", "21b"],
        )
        for row in report["invariants"]:
            with self.subTest(id=row["name"]):
                self.assertTrue(row["complete"])
                if row["name"] in witnesses:
                    witness, count = witnesses[row["name"]]
                    self.assertEqual(row["verdict"], "COUNTEREXAMPLE")
                    self.assertEqual(row["trace"], [{"input": witness}])
                    self.assertEqual(row["counterexamples"], count)
                else:
                    self.assertEqual(row["verdict"], "PROVED")
                    self.assertEqual(row["counterexamples"], 0)
                    self.assertIsNone(row["trace"])
        seed = report["seed"]
        self.assertEqual(seed["verdict"], "COUNTEREXAMPLE")
        self.assertEqual(seed["trace"], [{"state": "start"}, {"action": "shortcut", "state": "bad"}])

    def test_production_oracles_detect_seeded_observation_errors(self):
        import asyncio
        import tempfile
        from contextlib import nullcontext
        from unittest.mock import patch
        from tests.formal import verify_invariants as suite

        with tempfile.TemporaryDirectory(dir=suite.support.TEST_ROOT) as tmp:
            root = Path(tmp).resolve()
            with patch.object(suite.devices.DeviceStore, "claim", side_effect=suite.devices.InvalidCode):
                self.assertEqual(suite.lockout(root)["verdict"], "COUNTEREXAMPLE")
            with patch.object(suite.followups.FollowupQueue, "_native_mutation", return_value=nullcontext()):
                for operation in ("edit", "consume"):
                    self.assertFalse(asyncio.run(suite.sync_order(root, (operation, "after-capture"))))
            tree = root / "files"
            tree.mkdir()
            outside = root / "regular"
            outside.write_text("fixture")
            self.assertTrue(suite.contained(tree, "regular"))
            with patch.object(suite.uploads, "path_of", return_value=outside):
                self.assertFalse(suite.contained(tree, "regular"))

    def test_cutoff_cannot_prove_and_multiple_starts_have_depth_zero(self):
        actions = lambda s: [("increment", min(3, s + 1))]
        result = check_state_machine("cut", [0], actions, lambda _: True, max_states=2)
        self.assertFalse(result["complete"])
        self.assertEqual(result["verdict"], "INCOMPLETE")
        result = check_state_machine("initial", [0, 3], actions, lambda s: s < 3)
        self.assertEqual(result["trace"], [{"state": 3}])
