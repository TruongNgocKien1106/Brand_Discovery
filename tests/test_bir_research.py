"""Frozen BIR research adapter invariants; never certify a website owner."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from brand_discovery.__main__ import main
from brand_discovery.bir_research import BirResearchModel, _LocalDinoEncoder, _verify_package
from brand_discovery.catalog import BrandCatalog
from brand_discovery.pipeline import inspect_website
from brand_discovery.recognition import ModelError
from brand_discovery.web import WebResponse

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_BIR_ROOT = _PROJECT_ROOT / "models" / "bir"
_HAS_CHECKPOINT_RUNTIME = (
    _BIR_ROOT.is_dir() and
    all(importlib.util.find_spec(name) is not None for name in ("catboost", "numpy", "PIL"))
)


class _Website:
    def __init__(self, image):
        self.image = image
        self.images = 0

    def fetch_html(self, url):
        html = (b'<html><head><title>Cvent | Event Platform</title>'
                b'<meta property="og:image" content="https://www.cvent.com/logo.png">'
                b'</head><body><h1>Cvent</h1></body></html>')
        return WebResponse(url, html, "text/html", 200)

    def fetch_image(self, url):
        self.images += 1
        return WebResponse(url, self.image, "image/png", 200)


class _ResearchDouble:
    role = "BIR"
    def predict_page(self, image_bytes, *, url, html_bytes):
        return {"role": "BIR", "status": "UNKNOWN", "research_only": True,
                "research_decision": "MATCHED", "brand_id_hint": "lookup:Q5197142"}


class BIRAdapterSafetyTests(unittest.TestCase):
    def test_tampered_package_manifest_rejected_before_import(self):
        """TestId=TC-INV-002-001: only pinned BIR source package may execute."""
        with tempfile.TemporaryDirectory() as root:
            p = Path(root)
            (p / "MANIFEST.json").write_text(json.dumps({"files": []}), encoding="utf-8")
            with self.assertRaisesRegex(ModelError, "BIR_PACKAGE_MANIFEST_SHA256_MISMATCH"):
                _verify_package(p)

    def test_missing_package_never_silently_falls_back(self):
        """TestId=TC-INV-002-002: missing trained model is a visible error."""
        with self.assertRaisesRegex(ModelError, "BIR_PACKAGE_DIRECTORY_INVALID"):
            _verify_package(Path("this-should-never-exist-BIR"))

    def test_research_match_is_not_identity_or_staging(self):
        """TestId=TC-INV-002-003: BIR raw decision cannot authorize ownership."""
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "brands.csv"
            csv_path.write_text('brand_id,name,logo_count,logo_files\nlookup:Q5197142,Cvent,0,[]\n', encoding="utf-8")
            catalog = BrandCatalog(csv_path)
            img = _Website(b"test-logo-image")
            initial = csv_path.read_bytes()
            result = inspect_website("https://www.cvent.com/", catalog=catalog, fetcher=img,
                                     models=[_ResearchDouble()])
            self.assertEqual(result["recognition"]["status"], "UNKNOWN")
            self.assertEqual(result["recognition"]["models"][0]["research_decision"], "MATCHED")
            self.assertEqual(result["precheck"]["status"], "POSSIBLE_EXISTING")
            self.assertFalse(result["handoff"]["ready_for_staging"])
            self.assertEqual(initial, csv_path.read_bytes())

    def test_cli_never_coerces_wrong_package_into_onnx(self):
        """TestId=TC-INV-002-004: package and ONNX role require explicit routes."""
        with self.assertRaises(SystemExit) as err:
            with patch("sys.stderr", new_callable=io.StringIO):
                main(["https://example.com/", "--bir-review-dir", "example-review",
                      "--bir-model-dir", "example-onnx"])
        self.assertEqual(err.exception.code, 2)

    def test_untrusted_encoder_path_does_not_download_weights(self):
        """TestId=TC-INV-002-005: missing local encoder fails before transformers import."""
        class _Reference:
            MODEL_ID = "facebook/dinov2-small"
            MODEL_REVISION = "ed25f3a31f01632728cabb09d1542f84ab7b0056"
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(ModelError, "BIR_DINO_FILES_OR_MANIFEST_MISSING"):
                _LocalDinoEncoder(Path(root), _Reference)

    @unittest.skipUnless(_HAS_CHECKPOINT_RUNTIME, "Advisory: real CatBoost checkpoint/runtime unavailable")
    def test_authentic_catboost_models_run_without_auto_acceptance(self):
        """TestId=TC-INV-002-006: frozen ranker and decision CBMs execute, but only as research."""
        from PIL import Image, ImageDraw
        image = Image.new("RGB", (240, 130), "white")
        ImageDraw.Draw(image).text((10, 35), "Cvent", fill="black")
        frame = io.BytesIO()
        image.save(frame, format="PNG")
        before = (_PROJECT_ROOT / "Input_BIR/BKB/brands_summary.csv").read_bytes()
        catalog = BrandCatalog(_PROJECT_ROOT / "Input_BIR/BKB/brands_summary.csv")
        model = BirResearchModel(_BIR_ROOT, catalog=catalog,
                                 relations_csv=_PROJECT_ROOT / "Input_BIR/BKB/brands.csv")
        result = inspect_website("https://www.cvent.com/", catalog=catalog,
                                 fetcher=_Website(frame.getvalue()), models=[model])
        evidence = result["recognition"]["models"][0]
        self.assertTrue(evidence["research_only"])
        self.assertEqual(evidence["status"], "UNKNOWN")
        self.assertEqual(result["recognition"]["status"], "UNKNOWN")
        self.assertEqual(evidence["brand_id_hint"], "lookup:Q5197142")
        self.assertIn(evidence["research_decision"], ("MATCHED", "AMBIGUOUS", "UNKNOWN"))
        self.assertFalse(result["handoff"]["ready_for_staging"])
        self.assertEqual(before, (_PROJECT_ROOT / "Input_BIR/BKB/brands_summary.csv").read_bytes())

    @unittest.skipUnless(_HAS_CHECKPOINT_RUNTIME, "Advisory: real CatBoost checkpoint/runtime unavailable")
    def test_bkb_drifts_fail_before_any_prediction(self):
        """TestId=TC-INV-002-007: trained BIR cannot silently use a different BKB snapshot."""
        with tempfile.TemporaryDirectory() as folder:
            other = Path(folder) / "other.csv"
            other.write_text('brand_id,name,logo_count,logo_files\nlookup:Q5197142,Cvent,0,[]\n', encoding="utf-8")
            with self.assertRaisesRegex(ModelError, "BIR_BKB_SNAPSHOT_DRIFT"):
                BirResearchModel(_BIR_ROOT, catalog=BrandCatalog(other),
                                 relations_csv=_PROJECT_ROOT / "Input_BIR/BKB/brands.csv")


if __name__ == "__main__":
    unittest.main()
