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
            "18": (["unknown", None], 3),
            "19": ("a", 5),
            "20": ([["F", "V"], 0], 19),
            "21b": ([True, 0, 40000], 6),
            "20c": (["subscribe-during", "assistant"], 2),
        }
        ids = [row["name"] for row in report["invariants"]]
        self.assertCountEqual(ids, [f"{i:02}" for i in range(1, 26)] + ["01b","07b","15b","20b","20c","21b"])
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
        self.assertEqual(seed["trace"], [{"state":"start"},{"action":"shortcut","state":"bad"}])

    def test_cutoff_cannot_prove_and_multiple_starts_have_depth_zero(self):
        actions = lambda s: [("increment",min(3,s+1))]
        result = check_state_machine("cut", [0], actions, lambda _:True, max_states=2)
        self.assertFalse(result["complete"])
        self.assertEqual(result["verdict"], "INCOMPLETE")
        result = check_state_machine("initial", [0,3], actions, lambda s:s < 3)
        self.assertEqual(result["trace"], [{"state":3}])
