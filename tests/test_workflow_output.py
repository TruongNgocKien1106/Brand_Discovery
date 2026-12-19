"""Check actual native test accounting, including failure and Required skip."""
import unittest
from pathlib import Path

from _suite_results import advisory_ids, summarize


class WorkflowOutputTests(unittest.TestCase):
    def test_native_batch_counts_and_gate_use_documented_test_status(self):
        """TestId=TC-INV-003-001: real native results, distinct counts, Required skips block."""
        class Cases(unittest.TestCase):
            def test_pass(self):
                print("transient per-case noise")
            def test_fail(self):
                self.fail("expected diagnostic")
            def test_required_skip(self):
                self.skipTest("Advisory text cannot change a Required gate")
            def test_advisory_skip(self):
                """TC-INV-002-006"""
                self.skipTest("optional fixture unavailable")
        tests_dir = Path(__file__).resolve().parent
        advisory = advisory_ids(tests_dir)
        self.assertIn("TC-INV-002-006", advisory)
        self.assertNotIn("TC-UC-002-S07-006", advisory)
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(Cases)
        report = summarize(suite, advisory)
        self.assertEqual([report[k] for k in ("total", "passed", "failed", "skipped", "blocked")],
                         [4, 1, 1, 1, 1])
        self.assertEqual((report["required_failed"], report["required_blocked"]), (1, 1))
        self.assertFalse(report["gate_passed"])
        self.assertEqual(len(report["diagnostics"]), 3)
        self.assertIn("expected diagnostic", str(report["diagnostics"]))
        self.assertNotIn("transient per-case noise", str(report))
