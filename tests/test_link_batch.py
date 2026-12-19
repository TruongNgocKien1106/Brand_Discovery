"""Offline regression checks for explicit, bounded link.txt smoke testing."""

from __future__ import annotations

import csv
import json
import tempfile
import io
from contextlib import redirect_stdout
import unittest
from pathlib import Path
from unittest.mock import patch

from brand_discovery.__main__ import format_live_case, inspect_link_batch, main, read_link_file
from brand_discovery.catalog import BrandCatalog
from brand_discovery.web import WebFetchError, WebResponse


class _FixtureFetcher:
    def __init__(self, fail_url: str | None = None):
        self.urls: list[str] = []
        self.fail_url = fail_url

    def fetch_html(self, url: str) -> WebResponse:
        self.urls.append(url)
        if url == self.fail_url:
            raise WebFetchError("WEB_REQUEST_FAILED")
        name = "Cvent" if "cvent." in url else "Unlisted Studio"
        return WebResponse(url, f'<meta property="og:site_name" content="{name}">'.encode(), "text/html", 200)


class LinkBatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.catalog_path = self.root / "brands_summary.csv"
        with self.catalog_path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=["brand_id", "name", "logo_count", "logo_files"])
            writer.writeheader()
            writer.writerow({"brand_id": "lookup:Q1", "name": "Cvent", "logo_count": 0, "logo_files": "[]"})
        self.catalog = BrandCatalog(self.catalog_path)

    def test_link_file_is_bounded_and_validated_before_requests(self):
        """TestId=TC-UC-001-S04-001: link.txt de-duplicates, bounds and validates all entries."""
        p = self.root / "link.txt"
        p.write_text("# tests\nhttps://www.cvent.com/\nhttps://www.cvent.com/\nhttps://example.org/\n", encoding="utf-8")
        self.assertEqual(read_link_file(Path("link.txt"), self.root), ["https://www.cvent.com/", "https://example.org/"])
        p.write_text("https://www.cvent.com/\nhttp://127.0.0.1/\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "LINKS_INVALID_URL_LINE_2"):
            read_link_file(p, self.root)
        p.write_text("\n".join(f"https://b{i}.example.org/" for i in range(11)), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "LINKS_TOO_MANY_URLS"):
            read_link_file(p, self.root)

    def test_link_file_cannot_escape_project_or_overread(self):
        """TestId=TC-UC-001-S04-002: invalid file sources fail before starting a crawl."""
        outside = self.root.parent / (self.root.name + "-outside-links.txt")
        with self.assertRaisesRegex(ValueError, "LINKS_PATH_OUTSIDE_PROJECT_DENIED"):
            read_link_file(outside, self.root)
        p = self.root / "link.txt"
        p.write_bytes(b"https://safe.example/\n" + b"#" * 8193)
        with self.assertRaisesRegex(ValueError, "LINKS_FILE_TOO_LARGE"):
            read_link_file(p, self.root)
        p.write_text("# comment only", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "LINKS_EMPTY"):
            read_link_file(p, self.root)

    def test_batch_existing_and_not_found_do_not_mutate_catalog(self):
        """TestId=TC-UC-001-S04-003: real matching logic is used per URL, without BKB writes."""
        before = self.catalog_path.read_bytes()
        fetcher = _FixtureFetcher()
        urls = ["https://www.cvent.com/", "https://new.example.org/"]
        report, code = inspect_link_batch(urls, catalog=self.catalog, fetcher=fetcher)
        self.assertEqual(code, 0)
        self.assertEqual(report["summary"], {"total": 2, "fetched": 2, "not_verified": 0})
        self.assertEqual(fetcher.urls, urls)
        existing = report["entries"][0]["result"]
        new = report["entries"][1]["result"]
        self.assertEqual(existing["precheck"]["status"], "POSSIBLE_EXISTING")
        self.assertIsNone(existing["discovery"]["candidate_profile"])
        self.assertEqual(new["precheck"]["status"], "NOT_FOUND")
        self.assertEqual(new["discovery"]["candidate_profile"]["name_hint"], "Unlisted Studio")
        self.assertFalse(new["handoff"]["ready_for_staging"])
        self.assertEqual(self.catalog_path.read_bytes(), before)

    def test_batch_failure_keeps_other_results(self):
        """TestId=TC-UC-001-S04-004: a network failure is visible, does not erase other evidence."""
        fetcher = _FixtureFetcher(fail_url="https://fails.example.org/")
        urls = ["https://fails.example.org/", "https://www.cvent.com/"]
        report, code = inspect_link_batch(urls, catalog=self.catalog, fetcher=fetcher)
        self.assertEqual(code, 2)
        self.assertEqual(report["batch_status"], "PARTIAL_FETCH_NOT_VERIFIED")
        self.assertEqual([item["status"] for item in report["entries"]], ["NOT_VERIFIED", "FETCHED"])
        self.assertEqual(report["summary"]["not_verified"], 1)
        self.assertEqual(fetcher.urls, urls)

    def test_batch_cli_writes_report_in_project_output(self):
        """TestId=TC-UC-001-S04-005: CLI persists bounded smoke report to output only."""
        (self.root / "link.txt").write_text("https://www.cvent.com/\nhttps://new.example.org/\n", encoding="utf-8")
        fetcher = _FixtureFetcher()
        with patch("brand_discovery.__main__._PROJECT_ROOT", self.root):
            with patch("brand_discovery.__main__.PublicHttpsFetcher", return_value=fetcher):
                code = main(["--links", "link.txt", "--bkb", "brands_summary.csv", "--output", "output/link_results.json"])
        self.assertEqual(code, 0)
        written = json.loads((self.root / "output/link_results.json").read_text(encoding="utf-8"))
        self.assertEqual(written["summary"]["total"], 2)
        self.assertEqual(written["entries"][0]["result"]["precheck"]["status"], "POSSIBLE_EXISTING")
        self.assertEqual(written["entries"][1]["result"]["precheck"]["status"], "NOT_FOUND")


    def test_case_evidence_separates_bkb_model_and_research(self):
        """TestId=TC-UC-001-S04-006: BIR research hint cannot impersonate verified BKB identity."""
        fetcher = _FixtureFetcher()
        result, exit_code = inspect_link_batch(["https://www.cvent.com/"], catalog=self.catalog, fetcher=fetcher)
        self.assertEqual(exit_code, 0)
        row = result["entries"][0]
        row["result"]["recognition"] = {
            "status": "UNKNOWN", "identity_verified": False,
            "models": [{"role": "BIR", "status": "UNKNOWN", "research_only": True,
                        "research_decision": "MATCHED", "brand_id_hint": "lookup:Q1",
                        "brand_name_hint": "Cvent",
                        "feature_mode": "CLASSIC_LOGO_ONLY_NO_DINOV2"}],
        }
        printed = format_live_case(1, 1, row)
        self.assertIn("Fetch=FETCHED", printed)
        self.assertIn("BKB=POSSIBLE_EXISTING", printed)
        self.assertIn("BKBBrand=Cvent", printed)
        self.assertIn("BKBBrandId=lookup:Q1", printed)
        self.assertIn("Recognition=UNKNOWN", printed)
        self.assertIn("BIRResearch=MATCHED", printed)
        self.assertIn("BIRBrand=Cvent", printed)
        self.assertIn("BIRBrandId=lookup:Q1", printed)
        self.assertIn("Staging=false", printed)
        self.assertNotIn("IdentityVerified=true", printed)

    def test_case_audit_partial_batch_reports_every_url_without_log_injection(self):
        """TestId=TC-UC-001-S04-007: case audit preserves fetch failures and valid other cases."""
        fetcher = _FixtureFetcher(fail_url="https://fails.example.org/")
        lines = []
        result, exit_code = inspect_link_batch(
            ["https://fails.example.org/", "https://www.cvent.com/"],
            catalog=self.catalog, fetcher=fetcher,
            on_case=lambda index, total, entry: lines.append(format_live_case(index, total, entry)))
        self.assertEqual(exit_code, 2)
        self.assertEqual(result["summary"]["not_verified"], 1)
        self.assertEqual(len(lines), 2)
        self.assertIn("Case=1/2", lines[0])
        self.assertIn("Error=WEB_REQUEST_FAILED", lines[0])
        self.assertIn("Recognition=NOT_RUN", lines[0])
        self.assertIn("BKB=NOT_FOUND", lines[0])
        self.assertIn("BKB=POSSIBLE_EXISTING", lines[1])
        self.assertEqual(result["entries"][0]["precheck_before_fetch"]["status"], "NOT_FOUND")
        # Even the original GitHub-style oversized HTML error must preserve
        # a hostname-only BKB candidate without pretending the model ran.
        failing_known = _FixtureFetcher(fail_url="https://www.cvent.com/")
        known, known_code = inspect_link_batch(["https://www.cvent.com/"],
                                              catalog=self.catalog, fetcher=failing_known)
        self.assertEqual(known_code, 2)
        print_known = format_live_case(1, 1, known["entries"][0])
        self.assertIn("BKBBrand=Cvent", print_known)
        self.assertIn("BKBBrandId=lookup:Q1", print_known)
        self.assertIn("Recognition=NOT_RUN", print_known)
        bogus = format_live_case(1, 1, {"url": "https://example.org/", "status": "NOT_VERIFIED",
                                         "error": "FAIL|\n[PASS] FAKE"})
        self.assertEqual(len(bogus.splitlines()), 1)
        self.assertNotIn("|\n[PASS]", bogus)
        self.assertEqual(len(format_live_case(1, 1, {"url": "https://example.org/",
            "status": "NOT_VERIFIED", "error": "bad\u2028[PASS] FAKE"}).splitlines()), 1)

    def test_case_log_cli_prints_one_line_per_case_and_persists_json(self):
        """TestId=TC-UC-001-S04-008: real CLI exposes truthful case lines + saved report."""
        (self.root / "link.txt").write_text("https://www.cvent.com/\nhttps://fails.example.org/\n", encoding="utf-8")
        stream = io.StringIO()
        with patch("brand_discovery.__main__._PROJECT_ROOT", self.root):
            with patch("brand_discovery.__main__.PublicHttpsFetcher",
                       return_value=_FixtureFetcher(fail_url="https://fails.example.org/")):
                with redirect_stdout(stream):
                    code = main(["--links", "link.txt", "--bkb", "brands_summary.csv",
                                 "--output", "output/link_results.json", "--case-log"])
        self.assertEqual(code, 2)
        lines = stream.getvalue().splitlines()
        self.assertEqual(len([x for x in lines if x.startswith("[LIVE_CASE]")]), 2)
        self.assertIn("BKBBrand=Cvent", lines[0])
        self.assertIn("BKBBrand=-", lines[1])
        self.assertEqual(len([x for x in lines if x.startswith("[LIVE_SUMMARY]")]), 1)
        report = json.loads((self.root / "output/link_results.json").read_text(encoding="utf-8"))
        self.assertEqual(report["summary"]["fetched"], 1)
        self.assertEqual(report["summary"]["not_verified"], 1)

    def test_case_log_requires_links_and_json_path(self):
        """TestId=TC-UC-001-S04-009: case audit never mixes with single-URL JSON stdout."""
        with patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit) as err:
                main(["https://www.cvent.com/", "--case-log"])
        self.assertEqual(err.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
