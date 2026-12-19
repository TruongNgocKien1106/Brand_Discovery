"""Diagnostic-only timing, render error and frozen reference quality tests."""

from __future__ import annotations

import hashlib
import io
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

from brand_discovery.__main__ import format_live_case, inspect_link_batch
from brand_discovery.bir_research import _reference_collision_summary, _retrieval_quality
from brand_discovery.catalog import BrandCatalog
from brand_discovery.pipeline import inspect_website
from brand_discovery.visual_capture import capture_visual
from brand_discovery.web import WebResponse

_ROOT = Path(__file__).resolve().parents[1]


class _Fetcher:
    def fetch_html(self, url):
        return WebResponse(url, b"<title>Cvent</title><h1>Cvent</h1>", "text/html", 200)

    def fetch_image(self, url):
        raise AssertionError("No model requires a logo")


def _jpeg():
    out = io.BytesIO()
    Image.new("RGB", (320, 200), "white").save(out, "JPEG")
    return out.getvalue()


class DiagnosticTests(unittest.TestCase):
    def test_per_url_stage_times_and_read_only_catalog(self):
        """TestId=TC-UC-002-S08-001: timings do not change BKB or recognition contract."""
        with tempfile.TemporaryDirectory() as folder:
            catalog_file = Path(folder) / "bkb.csv"
            catalog_file.write_text("brand_id,name,logo_count,logo_files\nlookup:Q5197142,Cvent,0,[]\n", encoding="utf-8")
            before = hashlib.sha256(catalog_file.read_bytes()).hexdigest()
            catalog = BrandCatalog(catalog_file)
            inspected = inspect_website("https://www.cvent.com/", catalog=catalog, fetcher=_Fetcher())
            timings = inspected["timings_ms"]
            for key in ("fetch_html_ms", "html_extraction_ms", "bkb_postcheck_ms", "recognition_ms", "total_case_ms"):
                self.assertIsInstance(timings[key], float)
                self.assertGreaterEqual(timings[key], 0.0)
            self.assertEqual(inspected["precheck"]["status"], "POSSIBLE_EXISTING")
            self.assertFalse(inspected["handoff"]["ready_for_staging"])
            report, code = inspect_link_batch(["https://www.cvent.com/"], catalog=catalog, fetcher=_Fetcher())
            self.assertEqual(code, 0)
            self.assertGreaterEqual(report["entries"][0]["case_elapsed_ms"], 0)
            self.assertEqual(hashlib.sha256(catalog_file.read_bytes()).hexdigest(), before)

    def test_visual_failure_is_stage_specific_and_bounded(self):
        """TestId=TC-UC-002-S08-002: rendering failure keeps safe stage code and timing."""
        class Driver:
            def __enter__(self):
                def reject(**kwargs):
                    raise ValueError("sensitive external page message must not leak")
                return types.SimpleNamespace(chromium=types.SimpleNamespace(launch=reject))
            def __exit__(self, *args):
                return False
        playwright = types.ModuleType("playwright")
        api = types.ModuleType("playwright.sync_api")
        api.sync_playwright = Driver
        with patch.dict(sys.modules, {"playwright": playwright, "playwright.sync_api": api}):
            result = capture_visual(b"<h1>Cvent</h1>")
        self.assertIsNone(result.screenshot_bytes)
        self.assertEqual(result.render_error, "BIR_RENDER_BROWSER_LAUNCH_FAILED")
        self.assertNotIn("sensitive", result.render_error)
        self.assertIsInstance(result.render_ms, float)
        self.assertIsNone(result.ocr_ms)

    def test_browser_launch_retries_once_only_for_transient_error(self):
        """TestId=TC-UC-002-S08-003: one bounded transient retry, no extra network."""
        class TimeoutError(Exception):
            pass
        launches = []
        class Page:
            def set_default_timeout(self, *_):
                pass
            def set_content(self, *_args, **_kwargs):
                pass
            def screenshot(self, **_kwargs):
                return _jpeg()
        class Context:
            def route(self, pattern, abort):
                self.assert_route = pattern
                class Route:
                    def abort(self):
                        pass
                abort(Route())
            def new_page(self):
                return Page()
            def close(self):
                pass
        class Browser:
            def new_context(self, **settings):
                assert settings["offline"] and settings["java_script_enabled"] is False
                return Context()
            def close(self):
                pass
        def launch(**_kwargs):
            launches.append(True)
            if len(launches) == 1:
                raise TimeoutError("transient startup")
            return Browser()
        class Driver:
            def __enter__(self):
                return types.SimpleNamespace(chromium=types.SimpleNamespace(launch=launch))
            def __exit__(self, *args):
                return False
        playwright = types.ModuleType("playwright")
        api = types.ModuleType("playwright.sync_api")
        api.sync_playwright = Driver
        with patch.dict(sys.modules, {"playwright": playwright, "playwright.sync_api": api}):
            result = capture_visual(b"<h1>Cvent</h1>", ocr=lambda _: "Cvent")
        self.assertEqual(len(launches), 2)
        self.assertIsNotNone(result.screenshot_sha256)
        self.assertEqual(result.ocr_text, "Cvent")
        self.assertIsNone(result.render_error)

    def test_frozen_reference_exact_cross_brand_duplicates(self):
        """TestId=TC-UC-002-S08-004: explain near-unit ties from immutable BIR vectors."""
        target = _ROOT / "models" / "bir" / "results" / "bir_zip_open_dinov2_reference.npz"
        before = hashlib.sha256(target.read_bytes()).hexdigest()
        with np.load(target, allow_pickle=False) as bundle:
            summary = _reference_collision_summary(bundle["vectors"], tuple(str(x) for x in bundle["brand_ids"]))
        self.assertGreater(summary["exact_cross_brand_rows"], 0)
        self.assertGreater(summary["exact_cross_brand_groups"], 0)
        self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), before)

    def test_near_unit_plateau_is_diagnostic_not_a_match(self):
        """TestId=TC-UC-002-S08-005: cosine collisions never imply verified identity."""
        close = [{"brand_id": "a", "cosine_similarity": 1.0},
                 {"brand_id": "b", "cosine_similarity": 0.999999},
                 {"brand_id": "c", "cosine_similarity": 1.0}]
        self.assertEqual(_retrieval_quality(close), "SUSPECT_NEAR_UNIT_MULTIBRAND_PLATEAU")
        self.assertEqual(_retrieval_quality(close[:1]), "UNVALIDATED_SIMILARITY")

    def test_terminal_exposes_timings_without_promoting_brand(self):
        """TestId=TC-UC-002-S08-006: terminal distinguishes model timing and identity."""
        entry = {"url": "https://www.cvent.com/", "status": "FETCHED", "case_elapsed_ms": 123.4,
                 "result": {"precheck": {"status": "POSSIBLE_EXISTING", "candidates": [{"name": "Cvent", "brand_id": "lookup:Q5197142"}]},
                            "recognition": {"status": "UNKNOWN", "identity_verified": False,
                                            "visual_capture": {"render_ms": 50.1, "ocr_ms": 4.2},
                                            "models": [{"role": "BIR", "research_only": True, "status": "UNKNOWN",
                                                        "research_decision": "MATCHED", "timings_ms": {"total_model_ms": 23.3},
                                                        "embedding_retrieval": {"status": "ACTIVE_LOCAL_REFERENCE",
                                                                                "top_candidates": [{"brand_id": "bad", "cosine_similarity": 1.0}],
                                                                                "quality_status": "SUSPECT_NEAR_UNIT_MULTIBRAND_PLATEAU",
                                                                                "feature_build_ms": 21.0, "encoder_ms": 18.0}}]},
                            "discovery": {"status": "NOT_STARTED"},
                            "handoff": {"ready_for_staging": False}}}
        line = format_live_case(1, 1, entry)
        for required in ("CaseMs=123.4", "BIRVectorQuality=SUSPECT_NEAR_UNIT_MULTIBRAND_PLATEAU",
                         "BIREncoderMs=18.0", "BIROcrMs=4.2", "IdentityVerified=false", "Staging=false"):
            self.assertIn(required, line)


if __name__ == "__main__":
    unittest.main()
