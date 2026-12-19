"""Collector invariant: retain the approved project-owned bulk exclusions."""
from pathlib import Path
import unittest


class CollectorPolicyTests(unittest.TestCase):
    def test_bounded_collector_configuration(self):
        """TestId=TC-INV-001-001: default Focused and permanent large-tree pruning."""
        root = Path(__file__).resolve().parents[1]
        content = (root / "scripts" / "collect_context.ps1").read_text(encoding="utf-8-sig")
        self.assertIn('[string]$Mode = "Focused"', content)
        for expected in (
            'Input_BIR/BKB/brands/**',
            'Input_BIR/brand_labeled/bkb_found/**',
            'Input_BIR/brand_labeled/bkb_not_found/**',
            'BIR_Training_Review (3).zip',
        ):
            self.assertIn("'" + expected + "'", content)
        self.assertIn('$Forward["Exclude"] = @(@($DefaultBulkExcludes) + @($Exclude)', content)


if __name__ == "__main__":
    unittest.main()
