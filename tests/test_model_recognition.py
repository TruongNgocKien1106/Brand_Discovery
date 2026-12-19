"""Approved UC-002 behaviors: optional local model inference, no identity overclaim."""

from __future__ import annotations

import csv
import io
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from brand_discovery.__main__ import main
from brand_discovery.catalog import BrandCatalog
from brand_discovery.pipeline import inspect_website
from brand_discovery.recognition import ModelError, OnnxBrandModel, recognize_logo
from brand_discovery.web import PublicHttpsFetcher, WebResponse, WebSafetyError, WebFetchError


class _PageFetcher:
    def __init__(self, *, image_fails: bool = False):
        self.images: list[str] = []
        self.image_fails = image_fails

    def fetch_html(self, url):
        html = '''<title>Unknown Studio</title><meta property="og:site_name" content="Unknown Studio">
                  <img alt="company logo" src="https://cdn.example.org/logo.png">
                  <meta property="og:image" content="https://example.org/preview.png">'''
        return WebResponse(url, html.encode("utf-8"), "text/html", 200)

    def fetch_image(self, url):
        self.images.append(url)
        if self.image_fails and "logo.png" in url:
            raise WebFetchError("IMAGE_HTTP_STATUS_404")
        return WebResponse(url, b"image-fixture-bytes", "image/png", 200)


class _Model:
    def __init__(self, role, status, brand_id="lookup:Q1"):
        self.role, self.status, self.brand_id = role, status, brand_id
        self.inputs: list[bytes] = []

    def predict(self, value):
        self.inputs.append(value)
        if self.status == "ERROR":
            raise ModelError("MODEL_INFERENCE_FAILED")
        return {"role": self.role, "status": self.status, "brand_id_hint": self.brand_id,
                "probability_within_model": 0.96, "model_sha256": "a" * 64}


class ModelRecognitionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.csv = self.root / "brands_summary.csv"
        with self.csv.open("w", newline="", encoding="utf-8") as out:
            writer = csv.DictWriter(out, fieldnames=["brand_id", "name", "logo_count", "logo_files"])
            writer.writeheader()
            writer.writerows([
                {"brand_id": "lookup:Q1", "name": "Alpha", "logo_count": "1", "logo_files": "[]"},
                {"brand_id": "lookup:Q2", "name": "Beta", "logo_count": "1", "logo_files": "[]"},
            ])
        self.catalog = BrandCatalog(self.csv)

    def _manifest_dir(self, **overrides):
        folder = self.root / "model"
        folder.mkdir(exist_ok=True)
        (folder / "model.onnx").write_bytes(b"fake-onnx-binary-for-manifest-validation-only")
        sha = hashlib.sha256((folder / "model.onnx").read_bytes()).hexdigest()
        manifest = {
            "format": "BRAND_ONNX_CLASSIFIER_V1",
            "model_sha256": sha,
            "brand_ids": ["lookup:Q1", "lookup:Q2"],
            "image_size": [224, 224],
            "mean": [0.485, 0.456, 0.406],
            "std": [0.229, 0.224, 0.225],
        }
        manifest.update(overrides)
        (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return folder

    def test_unconfigured_model_has_no_image_network_access(self):
        """TestId=TC-UC-002-S01-001: missing weights remain UNAVAILABLE, do not fetch logos."""
        fetcher = _PageFetcher()
        result = inspect_website("https://example.org/", catalog=self.catalog, fetcher=fetcher)
        self.assertEqual(result["recognition"]["status"], "UNAVAILABLE")
        self.assertEqual(fetcher.images, [])
        self.assertFalse(result["handoff"]["ready_for_staging"])

    def test_models_agree_without_ever_confirming_website_identity(self):
        """TestId=TC-UC-002-S02-001: same calibrated model ID is model-level MATCHED only."""
        first, second = _Model("BIR", "MATCHED"), _Model("LOGO", "MATCHED")
        before = self.csv.read_bytes()
        result = inspect_website("https://example.org/", catalog=self.catalog,
                                 fetcher=_PageFetcher(), models=[first, second])
        self.assertEqual(result["recognition"]["status"], "MATCHED")
        self.assertFalse(result["recognition"]["identity_verified"])
        self.assertEqual(result["precheck"]["status"], "POSSIBLE_EXISTING")
        self.assertEqual(result["precheck"]["candidates"][0]["brand_id"], "lookup:Q1")
        self.assertIsNone(result["discovery"]["candidate_profile"])
        self.assertFalse(result["handoff"]["ready_for_staging"])
        self.assertEqual(self.csv.read_bytes(), before)

    def test_models_disagree_without_score_fusion(self):
        """TestId=TC-UC-002-S03-001: contradictory IDs stay AMBIGUOUS and unverified."""
        result = inspect_website("https://example.org/", catalog=self.catalog,
                                 fetcher=_PageFetcher(), models=[_Model("BIR", "MATCHED"), _Model("LOGO", "MATCHED", "lookup:Q2")])
        self.assertEqual(result["recognition"]["status"], "AMBIGUOUS")
        self.assertEqual({c["brand_id"] for c in result["precheck"]["candidates"]}, {"lookup:Q1", "lookup:Q2"})
        self.assertFalse(result["handoff"]["ready_for_staging"])

    def test_unavailable_peer_does_not_become_model_match(self):
        """TestId=TC-UC-002-S03-002: one broken model blocks consensus; not counterfeit PASS."""
        result = inspect_website("https://example.org/", catalog=self.catalog,
                                 fetcher=_PageFetcher(), models=[_Model("BIR", "MATCHED"), _Model("LOGO", "ERROR")])
        self.assertEqual(result["recognition"]["status"], "UNKNOWN")
        self.assertEqual(result["recognition"]["models"][1]["status"], "UNAVAILABLE")
        self.assertFalse(result["handoff"]["ready_for_staging"])

    def test_logo_fallback_preserves_network_error_provenance(self):
        """TestId=TC-UC-002-S04-001: failed first image tries bounded next hint."""
        fetcher = _PageFetcher(image_fails=True)
        result = inspect_website("https://example.org/", catalog=self.catalog, fetcher=fetcher,
                                 models=[_Model("BIR", "MATCHED")])
        self.assertEqual(fetcher.images, ["https://cdn.example.org/logo.png", "https://example.org/preview.png"])
        self.assertEqual(result["recognition"]["fetch_errors"][0]["error"], "IMAGE_HTTP_STATUS_404")

    def test_no_logo_remains_unknown_without_model_call(self):
        """TestId=TC-UC-002-S04-002: no image is UNKNOWN, not a guessed brand match."""
        fetcher = _PageFetcher()
        model = _Model("BIR", "MATCHED")
        result = recognize_logo({"logo_url_hints": [], "field_evidence": []}, fetcher=fetcher, models=[model])
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertFalse(model.inputs)
        self.assertFalse(fetcher.images)

    def test_model_manifest_checks_provenance_and_bkb_ids(self):
        """TestId=TC-UC-002-S05-001: invalid hash/label/preprocess fail closed."""
        model = OnnxBrandModel(self._manifest_dir(), role="BIR", catalog=self.catalog)
        self.assertIsNone(model.calibration_reference)
        (self.root / "model" / "model.onnx").write_bytes(b"modified")
        with self.assertRaisesRegex(ModelError, "MODEL_SHA256_MISMATCH"):
            OnnxBrandModel(self.root / "model", role="BIR", catalog=self.catalog)
        with self.assertRaisesRegex(ModelError, "MODEL_LABELS_INVALID"):
            OnnxBrandModel(self._manifest_dir(brand_ids=["not-a-bkb-id"]), role="BIR", catalog=self.catalog)
        with self.assertRaisesRegex(ModelError, "MODEL_CALIBRATION_INVALID"):
            OnnxBrandModel(self._manifest_dir(calibration={"min_probability": 1.9}), role="BIR", catalog=self.catalog)

    def test_model_directory_opt_in_does_not_invoke_untrusted_imports(self):
        """TestId=TC-UC-002-S05-002: explicit CLI path missing is an error, not fallback."""
        with patch("brand_discovery.__main__._PROJECT_ROOT", self.root), patch("sys.stderr", new_callable=io.StringIO) as messages:
            code = main(["https://example.org/", "--bkb", "brands_summary.csv",
                         "--bir-model-dir", str(self.root / "does-not-exist")])
        self.assertEqual(code, 2)
        self.assertIn("MODEL_DIRECTORY_NOT_FOUND", messages.getvalue())

    def test_image_fetch_enforces_https_and_same_host_redirect(self):
        """TestId=TC-UC-002-S05-003: image SSRF and redirect follow the HTML safety boundary."""
        fetcher = PublicHttpsFetcher(delay_seconds=0)
        with self.assertRaisesRegex(WebSafetyError, "URL_IP_LITERAL_DENIED"):
            fetcher.fetch_image("https://127.0.0.1/secret.png")
        with patch.object(fetcher, "_allow_by_robots") as robots, patch.object(fetcher, "_request") as request:
            request.return_value = WebResponse("https://example.org/a.png", b"", "image/png", 302,
                                               "https://internal.example.net/secret.png")
            with self.assertRaisesRegex(WebSafetyError, "IMAGE_CROSS_HOST_REDIRECT_DENIED"):
                fetcher.fetch_image("https://example.org/a.png")
            self.assertEqual(request.call_count, 1)
            self.assertEqual(robots.call_count, 1)

    def test_image_fetch_rejects_non_raster_data(self):
        """TestId=TC-UC-002-S05-004: SVG and HTML cannot be passed to model."""
        fetcher = PublicHttpsFetcher(delay_seconds=0)
        with patch.object(fetcher, "_allow_by_robots"), patch.object(fetcher, "_request") as request:
            request.return_value = WebResponse("https://example.org/logo.svg", b"<svg/>", "image/svg+xml", 200)
            with self.assertRaisesRegex(WebFetchError, "IMAGE_CONTENT_TYPE_UNSUPPORTED"):
                fetcher.fetch_image("https://example.org/logo.svg")


if __name__ == "__main__":
    unittest.main()
