"""Embedding caching, pinned download and BIR retrieval are advisory only."""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

from brand_discovery.__main__ import embedding_batch_counts, format_live_case, main
from brand_discovery.bir_research import BirResearchModel
from brand_discovery.catalog import BrandCatalog
from brand_discovery.embedding_cache import CachedDinoEncoder, EmbeddingCache
from brand_discovery.model_setup import MODEL_ID, REVISION, prepare_local_encoder
from brand_discovery.recognition import ModelError

_ROOT = Path(__file__).resolve().parents[1]


class _Reference:
    VECTOR_SIZE = 384

    @staticmethod
    def _prepared(image):
        return image.convert("RGB")

    @staticmethod
    def _normalized(vectors):
        arr = np.asarray(vectors, dtype=np.float32)
        return arr / np.linalg.norm(arr, axis=1, keepdims=True)


class _Encoder:
    model_id = MODEL_ID
    revision = REVISION

    def __init__(self):
        self.calls = 0
        self.images_seen = 0

    def embed(self, images, batch_size=8):
        self.calls += 1
        self.images_seen += len(images)
        vectors = []
        for image in images:
            mean = np.asarray(image, dtype=np.float32).mean() / 255
            vector = np.zeros(384, dtype=np.float32)
            vector[0], vector[1] = 1, mean
            vectors.append(vector / np.linalg.norm(vector))
        return np.stack(vectors)


class EmbeddingRetrievalTests(unittest.TestCase):
    def test_cache_hits_repeat_and_recomputes_changed_pixels(self):
        """TestId=TC-UC-002-S07-001: repeated pixels reuse vectors, different pixels rerun encoder."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            encoder = _Encoder()
            cache = EmbeddingCache(root, encoder_fingerprint="a" * 64)
            wrapper = CachedDinoEncoder(encoder, cache, _Reference)
            white = Image.new("RGB", (10, 10), "white")
            black = Image.new("RGB", (10, 10), "black")
            first = wrapper.embed([white, white])
            self.assertEqual(encoder.calls, 1)
            self.assertEqual(encoder.images_seen, 1)
            self.assertEqual(cache.misses, 1)
            self.assertEqual(first.shape, (2, 384))
            np.testing.assert_array_equal(first[0], first[1])
            np.testing.assert_array_equal(wrapper.embed([white])[0], first[0])
            self.assertEqual(cache.hits, 1)
            wrapper.embed([black])
            self.assertEqual(encoder.images_seen, 2)
            self.assertEqual(cache.misses, 2)
            self.assertTrue((root / "output" / "embedding_cache").is_dir())
            self.assertFalse((root / "Input_BIR").exists())

    def test_cache_invalidates_on_model_version_and_rejects_corrupt_entries(self):
        """TestId=TC-UC-002-S07-002: cache is model-addressed and rejects untrusted vectors."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            image = Image.new("RGB", (10, 10), "white")
            first = EmbeddingCache(root, encoder_fingerprint="a" * 64)
            CachedDinoEncoder(_Encoder(), first, _Reference).embed([image])
            different = EmbeddingCache(root, encoder_fingerprint="b" * 64)
            alternative = _Encoder()
            CachedDinoEncoder(alternative, different, _Reference).embed([image])
            self.assertEqual(alternative.images_seen, 1)
            for file in (root / "output" / "embedding_cache").glob("*.npy"):
                file.write_bytes(b"invalid-numpy-array")
                with self.assertRaisesRegex(ModelError, "BIR_EMBEDDING_CACHE_INVALID"):
                    first.read(file)

    def test_cache_does_not_follow_redirected_output(self):
        """TestId=TC-UC-002-S07-003: derived cache stays outside frozen BKB input."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            frozen = root / "Input_BIR"
            frozen.mkdir()
            try:
                (root / "output").symlink_to(frozen, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("OS does not permit creating test symlinks")
            with self.assertRaisesRegex(ModelError, "BIR_EMBEDDING_CACHE_PATH_UNSAFE"):
                EmbeddingCache(root, encoder_fingerprint="a" * 64)

    def test_explicit_model_download_is_pinned_and_untouched_on_repeat(self):
        """TestId=TC-UC-002-S07-004: explicit bootstrap downloads only pinned public model files."""
        with tempfile.TemporaryDirectory() as folder:
            paths = []
            def fake_download(*, repo_id, filename, revision, local_dir):
                paths.append((repo_id, filename, revision))
                target = Path(local_dir) / filename
                if filename == "config.json":
                    target.write_text(json.dumps({"model_type": "dinov2", "hidden_size": 384}))
                elif filename == "preprocessor_config.json":
                    target.write_text(json.dumps({"do_normalize": True, "do_center_crop": True}))
                else:
                    target.write_bytes(b"synthetic-weight-test-only")
                return str(target)
            first = prepare_local_encoder(Path(folder), download=fake_download)
            self.assertEqual(first["status"], "PREPARED")
            self.assertEqual({x[1] for x in paths},
                             {"config.json", "preprocessor_config.json", "model.safetensors"})
            self.assertTrue(all(x[0] == MODEL_ID and x[2] == REVISION for x in paths))
            second = prepare_local_encoder(Path(folder), download=lambda **_: self.fail("redownload"))
            self.assertEqual(second["status"], "ALREADY_PREPARED")
            self.assertEqual(first["manifest"], second["manifest"])

    def test_prepare_cli_is_standalone_and_never_runs_network_in_normal_url(self):
        """TestId=TC-UC-002-S07-005: opt-in prepare cannot be combined with a URL or BKB lookup."""
        result = {"status": "PREPARED", "directory": "models/dinov2-small"}
        with patch("brand_discovery.__main__.prepare_local_encoder", return_value=result) as setup:
            with patch("sys.stdout", new_callable=io.StringIO) as stdout:
                self.assertEqual(main(["--prepare-bir-dinov2"]), 0)
            self.assertIn('"PREPARED"', stdout.getvalue())
            setup.assert_called_once()
        with self.assertRaises(SystemExit) as error:
            with patch("sys.stderr", new_callable=io.StringIO):
                main(["https://example.com/", "--prepare-bir-dinov2"])
        self.assertEqual(error.exception.code, 2)

    def test_batch_gate_rejects_missing_neural_results_even_after_fetch(self):
        """TestId=TC-UC-002-S07-008: fetch PASS cannot disguise failed configured DINO inference."""
        report = {"entries": [{"status": "FETCHED", "result": {"recognition": {"models": [
            {"role": "BIR", "research_only": True, "dinov2_status": "ACTIVE_LOCAL_WEIGHTS",
             "embedding_retrieval": {"status": "ACTIVE_LOCAL_REFERENCE", "cache_hits": 1, "cache_misses": 2}}
        ]}}}, {"status": "FETCHED", "result": {"recognition": {"models": [
            {"role": "BIR", "research_only": True, "status": "UNAVAILABLE"}
        ]}}}]}
        self.assertEqual(embedding_batch_counts(report), (2, 1, 1, 2))
        report["entries"][1]["result"]["recognition"]["models"][0].update({
            "dinov2_status": "ACTIVE_LOCAL_WEIGHTS",
            "embedding_retrieval": {"status": "ACTIVE_LOCAL_REFERENCE", "cache_hits": 3, "cache_misses": 0}})
        self.assertEqual(embedding_batch_counts(report), (2, 2, 4, 2))

    def test_real_bir_reference_retrieves_without_promoting_identity(self):
        """TestId=TC-UC-002-S07-006: existing DINO reference Top-K is advisory and within BKB."""
        try:
            from catboost import CatBoostRanker
        except ImportError:
            self.skipTest("Advisory: CatBoost runtime not installed")
        class FixedEncoder:
            def embed(self, images, batch_size=8):
                vectors = np.ones((len(images), 384), dtype=np.float32)
                return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)
        catalog_path = _ROOT / "Input_BIR" / "BKB" / "brands_summary.csv"
        catalog = BrandCatalog(catalog_path)
        before = hashlib.sha256(catalog_path.read_bytes()).hexdigest()
        model = BirResearchModel(_ROOT / "models" / "bir", catalog=catalog,
                                 relations_csv=_ROOT / "Input_BIR/BKB/brands.csv",
                                 encoder=FixedEncoder(), visual_capture=False)
        frame = io.BytesIO()
        Image.new("RGB", (160, 110), "white").save(frame, "PNG")
        result = model.predict_page(frame.getvalue(), url="https://www.cvent.com/",
                                    html_bytes=b"<title>Cvent</title><h1>Cvent</h1>")
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertTrue(result["research_only"])
        retrieval = result["embedding_retrieval"]
        self.assertEqual(retrieval["status"], "ACTIVE_LOCAL_REFERENCE")
        self.assertGreater(retrieval["reference_vectors"], 0)
        self.assertLessEqual(len(retrieval["top_candidates"]), 5)
        self.assertFalse(retrieval["identity_verified"])
        self.assertTrue(all(catalog.has_brand_id(item["brand_id"])
                            for item in retrieval["top_candidates"]))
        self.assertEqual(hashlib.sha256(catalog_path.read_bytes()).hexdigest(), before)
        entry = {"url": "https://www.cvent.com/", "status": "FETCHED",
                 "result": {"precheck": {"status": "POSSIBLE_EXISTING", "candidates": []},
                            "recognition": {"status": "UNKNOWN", "models": [result]},
                            "discovery": {"status": "NOT_STARTED"},
                            "handoff": {"ready_for_staging": False}}}
        line = format_live_case(1, 1, entry)
        self.assertIn("BIRVectorTop1=", line)
        self.assertIn("BIRCacheHits=0", line)
    def test_real_bir_cached_encoder_hits_on_repeat(self):
        """TestId=TC-UC-002-S07-007: real BIR builder consumes cached neural features on repeat."""
        try:
            import catboost
        except ImportError:
            self.skipTest("Advisory: CatBoost runtime not installed")
        class FakeLocal(_Encoder):
            fingerprint = "f" * 64
            def __init__(self, directory, reference_module):
                super().__init__()
        catalog = BrandCatalog(_ROOT / "Input_BIR/BKB/brands_summary.csv")
        with tempfile.TemporaryDirectory() as folder:
            with patch("brand_discovery.bir_research._LocalDinoEncoder", FakeLocal):
                model = BirResearchModel(_ROOT / "models" / "bir",
                                         catalog=catalog,
                                         relations_csv=_ROOT / "Input_BIR/BKB/brands.csv",
                                         dinov2_dir=Path("test-local-only"),
                                         project_root=Path(folder))
            frame = io.BytesIO()
            Image.new("RGB", (160, 110), "white").save(frame, "PNG")
            first = model.predict_page(frame.getvalue(), url="https://www.cvent.com/",
                                       html_bytes=b"<title>Cvent</title><h1>Cvent</h1>")
            second = model.predict_page(frame.getvalue(), url="https://www.cvent.com/",
                                        html_bytes=b"<title>Cvent</title><h1>Cvent</h1>")
            self.assertGreater(first["embedding_retrieval"]["cache_misses"], 0)
            self.assertEqual(second["embedding_retrieval"]["cache_misses"], 0)
            self.assertGreater(second["embedding_retrieval"]["cache_hits"], 0)
            self.assertEqual(first["top_candidates"], second["top_candidates"])
            self.assertEqual(second["research_decision"], first["research_decision"])
            self.assertEqual(second["status"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
