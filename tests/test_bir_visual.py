"""Optional visual BIR evidence must stay bounded, network-isolated and advisory."""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sys
import types

from PIL import Image

from brand_discovery.__main__ import format_live_case, main
from brand_discovery.bir_research import BirResearchModel
from brand_discovery.catalog import BrandCatalog
from brand_discovery.pipeline import inspect_website
from brand_discovery.visual_capture import VisualCapture, capture_visual
from brand_discovery.web import WebResponse

_ROOT = Path(__file__).resolve().parents[1]


def _jpeg():
    output = io.BytesIO()
    Image.new("RGB", (640, 360), "white").save(output, format="JPEG")
    return output.getvalue()


class _Website:
    def fetch_html(self, url):
        return WebResponse(url, b'<html><head><title>Cvent</title><meta property="og:image" '
                                b'content="https://www.cvent.com/logo.jpg"></head><body><h1>Cvent</h1></body></html>',
                           "text/html", 200)

    def fetch_image(self, url):
        return WebResponse(url, _jpeg(), "image/jpeg", 200)


class _Model:
    role = "BIR"
    visual_capture = True

    def predict_page(self, image_bytes, *, url, html_bytes, visual):
        assert visual.screenshot_bytes and visual.ocr_text == "Cvent"
        return {"role": "BIR", "status": "UNKNOWN", "research_only": True,
                "research_decision": "MATCHED", "screenshot_used": True,
                "ocr_used": True, "dinov2_status": "NOT_CONFIGURED",
                "brand_id_hint": "lookup:Q5197142"}


class VisualEvidenceTests(unittest.TestCase):
    def test_visual_capture_bounded_and_ocr_source(self):
        """TestId=TC-UC-002-S06-001: render bounded JPEG and use real screenshot OCR channel."""
        screenshot = _jpeg()
        result = capture_visual(b"<h1>Cvent</h1>", renderer=lambda _: screenshot,
                                ocr=lambda _: "  Cvent   Event ")
        self.assertEqual(result.screenshot_sha256, hashlib.sha256(screenshot).hexdigest())
        self.assertEqual(result.ocr_text, "Cvent Event")
        self.assertEqual(result.ocr_backend, "INJECTED")
        self.assertIn("ISOLATED_HTML", result.render_mode)

    def test_render_errors_and_missing_ocr_visible(self):
        """TestId=TC-UC-002-S06-002: no fake screenshot and explicit OCR failure."""
        large = capture_visual(b"a" * (2 * 1024 * 1024 + 1), renderer=lambda _: _jpeg())
        self.assertEqual(large.render_error, "BIR_RENDER_HTML_INVALID")
        bad = capture_visual(b"hello", renderer=lambda _: b"not-image")
        self.assertIsNone(bad.screenshot_bytes)
        self.assertEqual(bad.render_error, "BIR_RENDER_IMAGE_INVALID")
        def broken_ocr(_):
            raise RuntimeError("BIR_TESSERACT_UNAVAILABLE")
        result = capture_visual(b"<h1>hello</h1>", renderer=lambda _: _jpeg(), ocr=broken_ocr)
        self.assertTrue(result.screenshot_bytes)
        self.assertEqual(result.ocr_backend, "UNAVAILABLE")
        self.assertEqual(result.ocr_error, "BIR_TESSERACT_UNAVAILABLE")
        self.assertFalse(result.ocr_text)

    def test_pipeline_passes_visual_without_modifying_bkb(self):
        """TestId=TC-UC-002-S06-003: BIR remains advisory despite logo/screenshot/OCR."""
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "bkb.csv"
            file.write_text("brand_id,name,logo_count,logo_files\nlookup:Q5197142,Cvent,0,[]\n", encoding="utf-8")
            catalog = BrandCatalog(file)
            before = file.read_bytes()
            capture = VisualCapture(_jpeg(), "Cvent", "INJECTED")
            with patch("brand_discovery.visual_capture.capture_visual", return_value=capture):
                result = inspect_website("https://www.cvent.com/", catalog=catalog,
                                         fetcher=_Website(), models=[_Model()])
            self.assertEqual(result["recognition"]["visual_capture"]["status"], "CAPTURED")
            self.assertEqual(result["recognition"]["models"][0]["research_decision"], "MATCHED")
            self.assertEqual(result["recognition"]["status"], "UNKNOWN")
            self.assertFalse(result["recognition"]["identity_verified"])
            self.assertFalse(result["handoff"]["ready_for_staging"])
            self.assertEqual(file.read_bytes(), before)
            report_line = format_live_case(1, 1, {"url": "https://www.cvent.com/", "status": "FETCHED", "result": result})
            self.assertIn("BIRScreenshot=true", report_line)
            self.assertIn("BIROCR=true", report_line)
            self.assertIn("BIRDino=NOT_CONFIGURED", report_line)

    def test_no_logo_can_use_visual_screenshot(self):
        """TestId=TC-UC-002-S06-004: screenshot can carry research evidence without logo URL."""
        class NoLogo:
            def fetch_html(self, url):
                return WebResponse(url, b"<h1>Cvent</h1>", "text/html", 200)
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "bkb.csv"
            file.write_text("brand_id,name,logo_count,logo_files\nlookup:Q5197142,Cvent,0,[]\n", encoding="utf-8")
            with patch("brand_discovery.visual_capture.capture_visual", return_value=VisualCapture(_jpeg(), "Cvent", "INJECTED")):
                result = inspect_website("https://www.cvent.com/", catalog=BrandCatalog(file),
                                         fetcher=NoLogo(), models=[_Model()])
            self.assertIsNone(result["recognition"]["image_url_hint"])
            self.assertEqual(result["recognition"]["visual_capture"]["status"], "CAPTURED")

    def test_visual_requires_explicit_trained_bir(self):
        """TestId=TC-UC-002-S06-005: visual mode never silently enables an unconfigured model."""
        with self.assertRaises(SystemExit) as err:
            with patch("sys.stderr", new_callable=io.StringIO):
                main(["https://www.cvent.com/", "--bir-visual"])
        self.assertEqual(err.exception.code, 2)

    def test_browser_never_navigates_and_blocks_all_network_requests(self):
        """TestId=TC-UC-002-S06-007: offline render disables script/network and never calls goto."""
        from brand_discovery.visual_capture import _offline_render
        class Page:
            def set_default_timeout(self, value):
                assert value == 12000
            def set_content(self, html, **kwargs):
                assert "Cvent" in html
            def screenshot(self, **kwargs):
                assert kwargs["full_page"] is False
                return _jpeg()
        class Context:
            def __init__(self):
                self.calls = []
            def route(self, pattern, handler):
                assert pattern == "**/*"
                class Route:
                    def abort(self):
                        self.blocked = True
                r = Route();handler(r)
                assert r.blocked
                self.calls.append("blocked")
            def new_page(self):
                assert "blocked" in self.calls
                return Page()
            def close(self):
                self.calls.append("closed")
        class Browser:
            def __init__(self):
                self.context = Context()
            def new_context(self, **kwargs):
                assert kwargs["java_script_enabled"] is False
                assert kwargs["offline"] is True
                assert kwargs["service_workers"] == "block"
                assert kwargs["accept_downloads"] is False
                return self.context
            def close(self):
                pass
        class Driver:
            def __enter__(self):
                return types.SimpleNamespace(chromium=types.SimpleNamespace(
                    launch=lambda **kwargs: Browser()))
            def __exit__(self, *args):
                return False
        playwright = types.ModuleType("playwright")
        sync_api = types.ModuleType("playwright.sync_api")
        sync_api.sync_playwright = Driver
        with patch.dict(sys.modules, {"playwright": playwright, "playwright.sync_api": sync_api}):
            self.assertEqual(_offline_render("<h1>Cvent</h1>"), _jpeg())

    def test_dino_builder_remains_research_only_with_injected_encoder(self):
        """TestId=TC-UC-002-S06-008: reference DINO path keeps model verdict advisory."""
        import numpy as np
        class FixedEncoder:
            def embed(self, images, batch_size=8):
                vector = np.ones((len(images), 384), dtype=np.float32)
                return vector / np.linalg.norm(vector, axis=1, keepdims=True)
        try:
            model = BirResearchModel(_ROOT / "models" / "bir",
                                     catalog=BrandCatalog(_ROOT / "Input_BIR/BKB/brands_summary.csv"),
                                     relations_csv=_ROOT / "Input_BIR/BKB/brands.csv",
                                     encoder=FixedEncoder(), visual_capture=True)
        except (ImportError, OSError, ValueError):
            self.skipTest("CatBoost checkpoint/runtime is unavailable")
        result = model.predict_page(b"", url="https://www.cvent.com/",
                                    html_bytes=b"<h1>Cvent</h1>",
                                    visual=VisualCapture(_jpeg(), "Cvent", "INJECTED"))
        self.assertEqual(result["dinov2_status"], "ACTIVE_LOCAL_WEIGHTS")
        self.assertEqual(result["feature_mode"], "DINOV2_AND_CLASSIC_LOGO")
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertTrue(result["research_only"])

    def test_real_checkpoint_receives_visual_features_without_acceptance(self):
        """TestId=TC-UC-002-S06-006: real CatBoost uses screenshot+OCR in research only."""
        try:
            model = BirResearchModel(_ROOT / "models" / "bir",
                                     catalog=BrandCatalog(_ROOT / "Input_BIR/BKB/brands_summary.csv"),
                                     relations_csv=_ROOT / "Input_BIR/BKB/brands.csv",
                                     visual_capture=True)
        except (ImportError, OSError, ValueError):
            self.skipTest("CatBoost checkpoint/runtime is unavailable")
        capture = VisualCapture(_jpeg(), "Cvent", "INJECTED")
        result = model.predict_page(_jpeg(), url="https://www.cvent.com/",
                                    html_bytes=b"<html><title>Cvent</title><h1>Cvent</h1></html>",
                                    visual=capture)
        self.assertTrue(result["screenshot_used"])
        self.assertTrue(result["ocr_used"])
        self.assertEqual(result["dinov2_status"], "NOT_CONFIGURED")
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertTrue(result["research_only"])


if __name__ == "__main__":
    unittest.main()
