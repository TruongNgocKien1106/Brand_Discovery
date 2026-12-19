"""Human-review queue is a report, never implicit brand activation."""

from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from brand_discovery.__main__ import format_live_case, main
from brand_discovery.review_queue import (APPROVED, PENDING, REJECTED,
                                         PendingBrandReviews)


def _result(host="python.org", *, status="NOT_FOUND", name="Python.org"):
    return {
        "retrieved_url": f"https://{host}/",
        "retrieved_at_utc": "2026-11-20T01:24:00+00:00",
        "website_html_sha256": "a" * 64,
        "reference_bkb": {"csv_sha256": "b" * 64},
        "precheck": {"status": status, "candidates": []},
        "recognition": {"status": "UNKNOWN", "identity_verified": False, "models": []},
        "handoff": {"ready_for_staging": False},
        "discovery": {
            "status": "EVIDENCE_COLLECTED_NEEDS_INDEPENDENT_VERIFICATION",
            "candidate_profile": {"name_hint": name, "description_hint": "Official Python website"},
        },
        "online_search": {
            "status": "SEARCHED",
            "entity_resolution": {"primary_entity_qid": "Q28865"},
            "entities": [{"wikidata_id": "Q28865", "label": "Python",
                          "official_website_claims": ["https://python.org/"]}],
        },
    }


class ReviewQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = PendingBrandReviews(self.root)
        # A tracked stand-in for immutable frozen BKB data.
        self.bkb = self.root / "Input_BIR" / "BKB" / "brands.csv"
        self.bkb.parent.mkdir(parents=True)
        self.bkb.write_bytes(b"reference-content-frozen")

    def test_bkb_not_found_creates_only_pending_review_not_a_brand(self):
        """TestId=TC-UC-005-S01-001: unmatched page queues unverified evidence; never BKB writes."""
        before = self.bkb.read_bytes()
        unknown = _result()
        present = _result("mozilla.org", status="POSSIBLE_EXISTING", name="Mozilla")
        report = {"entries": [{"status": "FETCHED", "result": unknown},
                              {"status": "FETCHED", "result": present},
                              {"status": "NOT_VERIFIED", "url": "https://bad.example/"}]}
        summary = self.store.collect(report)
        self.assertEqual((summary["total"], summary["pending"], summary["added"]), (1, 1, 1))
        self.assertTrue(self.store.path.is_file())
        row = self.store.pending()["candidates"][0]
        self.assertEqual(row["name_hint"], "Python.org")
        self.assertEqual(row["wikidata_primary_qid_hint"], "Q28865")
        self.assertEqual(row["review_status"], PENDING)
        self.assertFalse(row["identity_verified"])
        self.assertFalse(row["ready_for_staging"])
        self.assertFalse(summary["auto_publish"])
        self.assertEqual(before, self.bkb.read_bytes())
        self.assertNotIn("review_queue", present)
        self.assertEqual(unknown["review_queue"]["review_status"], PENDING)

    def test_repeated_site_deduplicates_even_with_changed_name_and_keeps_review_decision(self):
        """TestId=TC-UC-005-S01-002: repeated live crawl cannot undo operator review."""
        self.store.collect(_result(name="Python.org"))
        row = self.store.pending()["candidates"][0]
        key = row["candidate_id"]
        self.store.decide(key, "approve", "Operator reviewed brand, source still unverified")
        self.store.collect(_result(name="A different injected name"))
        queue = self.store.load()["candidates"]
        self.assertEqual(len(queue), 1)
        self.assertEqual(queue[0]["candidate_id"], key)
        self.assertEqual(queue[0]["review_status"], APPROVED)
        self.assertEqual(queue[0]["name_hint"], "Python.org")
        self.assertEqual(queue[0]["observations"], 2)
        self.assertEqual(self.store.pending()["summary"]["pending"], 0)

    def test_operator_can_reject_but_neither_decision_verifies_or_publishes(self):
        """TestId=TC-UC-005-S01-003: manual decisions do not become staging permissions."""
        self.store.collect(_result())
        key = self.store.pending()["candidates"][0]["candidate_id"]
        with self.assertRaisesRegex(ValueError, "NOTE_REQUIRED"):
            self.store.decide(key, "approve", "  ")
        decision = self.store.decide(key, "reject", "Name is ambiguous")
        self.assertEqual(decision["review_status"], REJECTED)
        self.assertFalse(decision["ready_for_staging"])
        self.assertFalse(decision["bkb_mutated"])
        with self.assertRaisesRegex(ValueError, "ALREADY_RECORDED"):
            self.store.decide(key, "approve", "Try to override")
        self.assertEqual(self.bkb.read_bytes(), b"reference-content-frozen")

    def test_symlink_and_corrupt_queue_fail_closed(self):
        """TestId=TC-UC-005-S01-004: queue file cannot redirect into frozen source."""
        self.root.joinpath("output").mkdir()
        self.store.path.symlink_to(self.bkb)
        with self.assertRaisesRegex(ValueError, "REDIRECT_DENIED"):
            self.store.collect(_result())
        self.assertEqual(self.bkb.read_bytes(), b"reference-content-frozen")
        self.store.path.unlink()
        self.store.path.write_text('{"schema_version": "1.0", "candidates": [1]}', encoding="utf8")
        with self.assertRaisesRegex(ValueError, "ENTRY_INVALID"):
            self.store.collect(_result())

    def test_cli_manual_review_is_standalone_and_offline(self):
        """TestId=TC-UC-005-S01-005: explicit CLI approves queue only, without loading model."""
        self.store.collect(_result())
        key = self.store.pending()["candidates"][0]["candidate_id"]
        with patch("brand_discovery.__main__._PROJECT_ROOT", self.root):
            printed = StringIO()
            with redirect_stdout(printed):
                self.assertEqual(main(["--list-reviews"]), 0)
            self.assertIn(key, printed.getvalue())
            printed = StringIO()
            with redirect_stdout(printed):
                self.assertEqual(main(["--review-id", key, "--review-decision", "approve",
                                       "--review-note", "Confirmed for further verification"]), 0)
            result = json.loads(printed.getvalue())
            self.assertEqual(result["review_status"], APPROVED)
            self.assertFalse(result["auto_publish"])
            with redirect_stdout(StringIO()) as out:
                self.assertEqual(main(["--list-reviews"]), 0)
            self.assertEqual(json.loads(out.getvalue())["summary"]["pending"], 0)
        self.assertEqual(self.bkb.read_bytes(), b"reference-content-frozen")

    def test_live_case_shows_review_id_without_marking_stage_ready(self):
        """TestId=TC-UC-005-S01-006: terminal exposes review candidate only."""
        record = _result()
        line = format_live_case(1, 1, {"status": "FETCHED", "url": "https://python.org/",
                                       "result": record})
        self.assertIn("ReviewCandidateId=review-", line)
        self.assertIn("Staging=false", line)
        self.assertNotIn("IdentityVerified=true", line)


if __name__ == "__main__":
    unittest.main()
