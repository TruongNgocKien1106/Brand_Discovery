"""Opt-in, read-only BIR Review (3) checkpoint diagnostics for a website URL.

The released training package is research-only and its original input was a
website screenshot, not an HTML logo. Even when both CatBoost checkpoints run,
its outputs are *hints*, never calibrated production recognitions.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import math
import sys
import time
import types
from pathlib import Path, PurePosixPath

from .recognition import ModelError, _sha256
from .embedding_cache import CachedDinoEncoder, EmbeddingCache
from .metrics import start_ns, elapsed_ms
from .bir_explanation import decision_explanation

# Identity of the actual BIR Training Review (3) package inspected for this
# integration. This pins its Python modules before they can be imported.
_PINNED_BIR_MANIFEST = "a4f728d350e485e76beef98a99ed5fe662c4ca019fae90e019ac6893651d346e"
_REQUIRED = frozenset({
    "code/src/bir/retrieval.py", "code/src/bir/ranker.py", "code/src/bir/runtime.py",
    "code/src/bir/logo.py", "code/src/bir/multimodal.py",
    "code/src/bir/visual_reference.py", "code/src/bir/visual_verifier.py",
    "code/src/bir/bkb_relations.py", "code/src/bir/open_set_decision.py",
    "results/bir_zip_open_brand_library.csv", "results/bir_zip_open_model.cbm",
    "results/bir_zip_open_decision_model.cbm", "results/bir_zip_open_feature_schema.json",
    "results/bir_zip_open_decision_policy.json", "results/bir_zip_open_logo_index.npz",
    "results/bir_zip_open_dinov2_reference.npz",
})


def _reference_collision_summary(vectors, brand_ids) -> dict:
    """Exact duplicate frozen reference rows across different Brand IDs.

    Uses raw stored bytes, not high cosine scores, as the collision criterion.
    It only diagnoses the immutable BIR reference; it never drops vectors.
    """
    counts = {}
    for vector, brand_id in zip(vectors, brand_ids):
        key = hashlib.sha256(vector.tobytes()).digest()
        if key not in counts:
            counts[key] = [0, set()]
        counts[key][0] += 1
        counts[key][1].add(brand_id)
    cross = [item for item in counts.values() if len(item[1]) > 1]
    return {"exact_cross_brand_groups": len(cross),
            "exact_cross_brand_rows": sum(item[0] for item in cross)}


def _retrieval_quality(top_candidates: list[dict]) -> str:
    """Flag a near-unit multi-brand plateau without treating cosine as trust."""
    if len(top_candidates) >= 3 and all(
        float(item["cosine_similarity"]) >= 0.99999 for item in top_candidates[:3]
    ):
        return "SUSPECT_NEAR_UNIT_MULTIBRAND_PLATEAU"
    return "UNVALIDATED_SIMILARITY"


def _json_file(path: Path, maximum: int) -> dict:
    if path.stat().st_size > maximum:
        raise ModelError("BIR_METADATA_TOO_LARGE")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise ModelError("BIR_METADATA_INVALID") from exc
    if not isinstance(value, dict):
        raise ModelError("BIR_METADATA_INVALID")
    return value


def _verify_package(root: Path) -> None:
    if root.is_symlink() or bool(getattr(root, "is_junction", lambda: False)()) or not root.is_dir():
        raise ModelError("BIR_PACKAGE_DIRECTORY_INVALID")
    manifest_path = root / "MANIFEST.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ModelError("BIR_PACKAGE_MANIFEST_MISSING")
    if _sha256(manifest_path) != _PINNED_BIR_MANIFEST:
        raise ModelError("BIR_PACKAGE_MANIFEST_SHA256_MISMATCH")
    manifest = _json_file(manifest_path, 128 * 1024)
    records = manifest.get("files")
    if not isinstance(records, list) or len(records) != 34:
        raise ModelError("BIR_PACKAGE_INVENTORY_INVALID")
    paths: set[str] = set()
    verified: set[str] = set()
    for item in records:
        if not isinstance(item, dict):
            raise ModelError("BIR_PACKAGE_INVENTORY_INVALID")
        name, size, digest = item.get("path"), item.get("size"), item.get("sha256")
        if (not isinstance(name, str) or not isinstance(size, int) or not 0 < size < 30 * 1024 * 1024
                or not isinstance(digest, str) or len(digest) != 64 or
                any(c not in "0123456789abcdef" for c in digest)):
            raise ModelError("BIR_PACKAGE_INVENTORY_INVALID")
        relative = PurePosixPath(name)
        if (relative.is_absolute() or ".." in relative.parts or len(relative.parts) < 2
                or name in paths):
            raise ModelError("BIR_PACKAGE_PATH_UNSAFE")
        paths.add(name)
        current = root
        for part in relative.parts:
            current = current / part
            if current.is_symlink() or bool(getattr(current, "is_junction", lambda: False)()):
                raise ModelError("BIR_PACKAGE_LINK_DENIED")
        # The deployed inference subset keeps the original pinned manifest.
        # Training-only artifacts may be absent; any supplied member must match.
        if name not in _REQUIRED and not current.exists():
            continue
        if not current.is_file() or current.stat().st_size != size or _sha256(current) != digest:
            raise ModelError("BIR_PACKAGE_MEMBER_MISMATCH")
        verified.add(name)
    if not _REQUIRED.issubset(verified):
        raise ModelError("BIR_PACKAGE_INCOMPLETE")
    code_dir = root / "code" / "src" / "bir"
    # A previously unlisted module can run during an ordinary package import.
    if any(f"code/src/bir/{p.name}" not in verified for p in code_dir.glob("*.py")):
        raise ModelError("BIR_PACKAGE_UNLISTED_CODE_DENIED")


def _load_original_modules(root: Path, *, names=None):
    """Import only BIR modules whose bytes were checked against the frozen ZIP.

    BIR's own imports have legacy absolute-module fallbacks. Pin those aliases
    during import so that an unrelated installed `logo` or `runtime` package
    cannot become part of the model pipeline.
    """
    src = (root / "code" / "src").resolve()
    package_path = str(src / "bir")
    package = sys.modules.get("bir")
    if package is None:
        package = types.ModuleType("bir")
        package.__path__ = [package_path]
        package.__package__ = "bir"
        sys.modules["bir"] = package
    elif list(getattr(package, "__path__", [])) != [package_path]:
        raise ModelError("BIR_PACKAGE_NAMESPACE_CONFLICT")
    names = names or ("retrieval", "ranker", "runtime", "logo", "bkb_relations",
                      "multimodal", "open_set_decision", "visual_reference", "visual_verifier")
    loaded = {}
    missing = object()
    original_aliases = {}
    try:
        for name in names:
            module = importlib.import_module("bir." + name)
            expected = src / "bir" / (name + ".py")
            if Path(module.__file__).resolve() != expected:
                raise ModelError("BIR_PACKAGE_MODULE_ORIGIN_MISMATCH")
            loaded[name] = module
            original_aliases[name] = sys.modules.get(name, missing)
            sys.modules[name] = module
    finally:
        for name, original in original_aliases.items():
            if original is missing:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original
    return loaded


def _verified_dino_hashes(directory: Path, reference_module) -> dict:
    """Verify the same local encoder inputs before loading or session reuse."""
    folder = Path(directory)
    if folder.is_symlink() or not folder.is_dir():
        raise ModelError("BIR_DINO_DIRECTORY_INVALID")
    manifest_path = folder / "encoder_manifest.json"
    files = (folder / "config.json", folder / "preprocessor_config.json", folder / "model.safetensors")
    if (manifest_path.is_symlink() or not manifest_path.is_file() or
            any(f.is_symlink() or not f.is_file() for f in files)):
        raise ModelError("BIR_DINO_FILES_OR_MANIFEST_MISSING")
    record = _json_file(manifest_path, 32 * 1024)
    if (record.get("model_id") != reference_module.MODEL_ID or
            record.get("revision") != reference_module.MODEL_REVISION):
        raise ModelError("BIR_DINO_REVISION_MISMATCH")
    hashes = record.get("sha256")
    if not isinstance(hashes, dict) or set(hashes) != {x.name for x in files}:
        raise ModelError("BIR_DINO_HASH_MANIFEST_INVALID")
    for f in files:
        expected = hashes.get(f.name)
        if (not isinstance(expected, str) or len(expected) != 64 or
                any(c not in "0123456789abcdef" for c in expected) or
                f.stat().st_size > 500 * 1024 * 1024 or _sha256(f) != expected):
            raise ModelError("BIR_DINO_SHA256_MISMATCH")
    return dict(hashes)


def _dino_fingerprint(reference_module, hashes: dict) -> str:
    material = json.dumps({"model_id": reference_module.MODEL_ID, "revision": reference_module.MODEL_REVISION,
                           "sha256": hashes, "bir_manifest": _PINNED_BIR_MANIFEST},
                          sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


class _LocalDinoEncoder:
    """Use only locally present safetensors, never a network model download."""

    def __init__(self, directory: Path, reference_module):
        folder = Path(directory)
        hashes = _verified_dino_hashes(folder, reference_module)
        try:
            import torch
            from transformers import AutoImageProcessor, AutoModel
            processor = AutoImageProcessor.from_pretrained(
                str(folder), local_files_only=True, trust_remote_code=False)
            model = AutoModel.from_pretrained(
                str(folder), local_files_only=True, trust_remote_code=False, use_safetensors=True)
        except (ImportError, OSError, ValueError, RuntimeError) as exc:
            raise ModelError("BIR_DINO_LOCAL_LOAD_FAILED") from exc
        if int(getattr(model.config, "hidden_size", 0)) != reference_module.VECTOR_SIZE:
            raise ModelError("BIR_DINO_VECTOR_SIZE_MISMATCH")
        self.torch = torch
        self.processor = processor
        self.model = model.to("cpu").eval()
        self.reference = reference_module
        self.model_id = reference_module.MODEL_ID
        self.revision = reference_module.MODEL_REVISION
        # Changes to any model, processor or BIR feature builder invalidate cache.
        self.fingerprint = _dino_fingerprint(reference_module, hashes)

    def embed(self, images, batch_size=8):
        import numpy as np
        chunks = []
        for position in range(0, len(images), batch_size):
            prepared = [self.reference._prepared(image) for image in images[position:position + batch_size]]
            values = self.processor(images=prepared, return_tensors="pt")
            with self.torch.inference_mode():
                output = self.model(**values).last_hidden_state[:, 0]
            chunks.append(output.detach().float().cpu().numpy())
        if not chunks:
            return np.empty((0, self.reference.VECTOR_SIZE), dtype=np.float32)
        return self.reference._normalized(np.concatenate(chunks))


class BirResearchModel:
    """Runs the frozen ranker + decision model as explicitly non-production evidence.

    Input is either a logo hint or a locally isolated HTML screenshot (with
    optional OCR). Neither is pixel-equivalent to the original training page.
    Original thresholds and scores cannot certify website ownership.
    """

    role = "BIR"

    def __init__(self, directory: Path, *, catalog, relations_csv: Path,
                 dinov2_dir: Path | None = None, encoder=None, visual_capture: bool = False,
                 project_root: Path | None = None):
        root = Path(directory)
        _verify_package(root)
        result_root = root / "results"
        snapshot = _json_file(result_root / "bir_zip_open_decision_policy.json", 256 * 1024)
        schema = _json_file(result_root / "bir_zip_open_feature_schema.json", 128 * 1024)
        bkb = snapshot.get("bkb_snapshot") or {}
        components = bkb.get("components") or {}
        if (bkb.get("mode") != "frozen_read_only" or
                (components.get("identity") or {}).get("sha256") != catalog.snapshot_sha256 or
                (components.get("relations") or {}).get("sha256") != _sha256(Path(relations_csv))):
            raise ModelError("BIR_BKB_SNAPSHOT_DRIFT")
        if (snapshot.get("release_ready") is not False or
                snapshot.get("decision_readiness") != "RESEARCH_ONLY_FIXED_DATASET" or
                snapshot.get("retrieval_mode") != schema.get("retrieval_mode") or
                snapshot.get("meta_features") != schema.get("selected_meta_features")):
            raise ModelError("BIR_RESEARCH_POLICY_MISMATCH")
        library = result_root / "bir_zip_open_brand_library.csv"
        modules = _load_original_modules(root)
        retrieval, multimodal = modules["retrieval"], modules["multimodal"]
        records = retrieval.B(library)
        if (len(records) != catalog.brand_count or
                any(not catalog.has_brand_id(record[0]) for record in records)):
            raise ModelError("BIR_LIBRARY_NOT_BKB")
        if schema.get("feature_names") != multimodal.FEATURE_NAMES or len(schema["feature_names"]) != 31:
            raise ModelError("BIR_RANK_FEATURES_MISMATCH")
        if (schema.get("meta_features") != list(modules["open_set_decision"].ALL_META_FEATURES) or
                schema.get("brand_identity_feature_used") is not False):
            raise ModelError("BIR_DECISION_FEATURES_MISMATCH")
        logo_cache = modules["logo"].LogoIndex.from_cache(
            result_root / "bir_zip_open_logo_index.npz", {record[0] for record in records})
        if logo_cache.source_hash != bkb.get("logo_reference_sha256"):
            raise ModelError("BIR_LOGO_REFERENCE_DRIFT")
        relations = modules["bkb_relations"].RelationIndex(Path(relations_csv), library_csv=library)
        if relations.sha256 != snapshot.get("reference_relation_sha256"):
            raise ModelError("BIR_RELATIONS_REFERENCE_DRIFT")
        if encoder is not None and dinov2_dir is not None:
            raise ModelError("BIR_DINO_ENCODER_ARGUMENT_CONFLICT")
        embedding_cache = None
        if dinov2_dir is not None:
            encoder = _LocalDinoEncoder(dinov2_dir, modules["visual_reference"])
            if project_root is None:
                raise ModelError("BIR_EMBEDDING_PROJECT_ROOT_REQUIRED")
            embedding_cache = EmbeddingCache(project_root, encoder_fingerprint=encoder.fingerprint)
            encoder = CachedDinoEncoder(encoder, embedding_cache, modules["visual_reference"])
        if encoder is not None:
            import numpy as np
            with np.load(result_root / "bir_zip_open_dinov2_reference.npz", allow_pickle=False) as store:
                if set(store.files) != {"vectors", "brand_ids", "checksum", "model_id", "model_revision"}:
                    raise ModelError("BIR_DINO_REFERENCE_SCHEMA_INVALID")
                if (str(store["model_id"].item()) != modules["visual_reference"].MODEL_ID or
                        str(store["model_revision"].item()) != modules["visual_reference"].MODEL_REVISION):
                    raise ModelError("BIR_DINO_REFERENCE_REVISION_MISMATCH")
                identifiers = tuple(str(x) for x in store["brand_ids"])
                if not identifiers or any(not catalog.has_brand_id(x) for x in identifiers):
                    raise ModelError("BIR_DINO_REFERENCE_NOT_BKB")
                collision_summary = _reference_collision_summary(store["vectors"], identifiers)
                class TimedDinoReference(modules["visual_verifier"].DinoReference):
                    def __init__(self, *args):
                        super().__init__(*args)
                        self.query_elapsed_ms = 0.0

                    def scores(self, screenshot):
                        started = start_ns()
                        try:
                            return super().scores(screenshot)
                        finally:
                            self.query_elapsed_ms += elapsed_ms(started)

                reference = TimedDinoReference(
                    encoder, store["vectors"], identifiers, str(store["checksum"].item()))
                self.embedding_reference_collision_summary = collision_summary
                self.dino_reference = reference
                self.embedding_reference_vectors = len(identifiers)
                self.embedding_reference_brands = len(set(identifiers))
            fusion = modules["visual_verifier"].CombinedIndex(logo_cache, reference)
            builder = modules["visual_verifier"].FeatureBuilder(
                library, fusion, relations=relations, retrieval_mode=snapshot["retrieval_mode"])
        else:
            builder = multimodal.FeatureBuilder(
                library, logo_cache, relations=relations, retrieval_mode=snapshot["retrieval_mode"])
        try:
            from catboost import CatBoostRanker, CatBoostClassifier
            ranker = CatBoostRanker()
            ranker.load_model(str(result_root / "bir_zip_open_model.cbm"))
            classifier = CatBoostClassifier()
            classifier.load_model(str(result_root / "bir_zip_open_decision_model.cbm"))
        except (ImportError, OSError, ValueError, RuntimeError) as exc:
            raise ModelError("BIR_CATBOOST_RUNTIME_OR_WEIGHTS_INVALID") from exc
        if list(ranker.feature_names_) != schema["feature_names"]:
            raise ModelError("BIR_RANKER_FEATURE_COUNT_MISMATCH")
        if len(classifier.feature_names_) != len(snapshot["meta_features"]):
            raise ModelError("BIR_DECISION_FEATURE_COUNT_MISMATCH")
        self.builder = builder
        self.ranker = ranker
        self.decision_model = classifier
        self.decision_policy = snapshot
        self.bir_modules = modules
        self.has_dino = encoder is not None
        self.embedding_cache = embedding_cache
        self.visual_capture = bool(visual_capture)
        self.hash = _sha256(result_root / "bir_zip_open_model.cbm")
        self.decision_hash = _sha256(result_root / "bir_zip_open_decision_model.cbm")

    @staticmethod
    def _rank(model, record):
        import numpy as np
        features = [item["features"] for item in record["candidates"]]
        scores = np.asarray(model.predict(features), dtype=np.float64).reshape(-1)
        if len(scores) != len(features) or not np.isfinite(scores).all():
            raise ModelError("BIR_RANK_SCORES_INVALID")
        indices = sorted(range(len(scores)), key=lambda idx: (-float(scores[idx]), idx))
        margin = (float(scores[indices[0]] - scores[indices[1]]) if len(indices) > 1
                  else abs(float(scores[indices[0]])))
        return scores, indices, margin

    def predict_page(self, image_bytes: bytes, *, url: str, html_bytes: bytes,
                     visual=None) -> dict:
        """Use the frozen BIR builders. Offline screenshot is research-only."""
        if not isinstance(image_bytes, bytes) or len(image_bytes) > 2 * 1024 * 1024:
            raise ModelError("BIR_IMAGE_BYTES_INVALID")
        html = html_bytes[:800_000].decode("utf-8-sig", "replace")
        screenshot = visual.screenshot_bytes if visual and visual.screenshot_bytes else image_bytes
        if not screenshot:
            raise ModelError("BIR_NO_IMAGE_FOR_INFERENCE")
        ocr_text = visual.ocr_text if visual and visual.screenshot_bytes else ""
        using_render = bool(visual and visual.screenshot_bytes)
        cache = self.embedding_cache
        cache_hits_before = cache.hits if cache else 0
        cache_misses_before = cache.misses if cache else 0
        started = start_ns()
        encode_ms_before = self.builder.logo_index.neural.encoder.encoder_elapsed_ms if self.has_dino and cache else 0.0
        cache_ms_before = self.builder.logo_index.neural.encoder.cache_io_elapsed_ms if self.has_dino and cache else 0.0
        query_ms_before = self.dino_reference.query_elapsed_ms if self.has_dino else 0.0
        try:
            page = self.bir_modules["runtime"].PageInput(
                url=url, html=html, screenshot_bytes=screenshot, ocr_text=ocr_text)
            candidates, tokens, context = self.builder.build(page)
            feature_build_ms = elapsed_ms(started)
            encoder_ms = (self.builder.logo_index.neural.encoder.encoder_elapsed_ms - encode_ms_before
                          if self.has_dino and cache else 0.0)
            cache_io_ms = (self.builder.logo_index.neural.encoder.cache_io_elapsed_ms - cache_ms_before
                           if self.has_dino and cache else 0.0)
            query_ms = (self.dino_reference.query_elapsed_ms - query_ms_before
                        if self.has_dino else 0.0)
            embedding_retrieval = None
            if self.has_dino:
                visual_top = self.builder.logo_index.last_visual_top50
                top_candidates = [{"brand_id": brand_id, "cosine_similarity": score}
                                  for brand_id, score in list(visual_top.items())[:5]]
                embedding_retrieval = {
                    "status": "ACTIVE_LOCAL_REFERENCE",
                    "reference_vectors": self.embedding_reference_vectors,
                    "reference_brands": self.embedding_reference_brands,
                    "retrieval_limit": 50,
                    "top_candidates": top_candidates,
                    "quality_status": _retrieval_quality(top_candidates),
                    "reference_collisions": self.embedding_reference_collision_summary,
                    "cache_hits": cache.hits - cache_hits_before if cache else 0,
                    "cache_misses": cache.misses - cache_misses_before if cache else 0,
                    "feature_build_ms": feature_build_ms,
                    "encoder_ms": round(encoder_ms, 3),
                    "cache_io_ms": round(cache_io_ms, 3),
                    "dino_query_ms_including_encoder": round(query_ms, 3),
                    "dino_query_overhead_ms": round(max(0.0, query_ms - encoder_ms - cache_io_ms), 3),
                    "identity_verified": False,
                }
            if not candidates:
                return {"role": self.role, "status": "UNKNOWN", "reason": "BIR_NO_CANDIDATES",
                        "research_only": True, "model_sha256": self.hash, "candidate_count": 0}
            rank_ms = 0.0
            observation_start = start_ns()

            def measured_rank(model, record):
                nonlocal rank_ms
                rank_start = start_ns()
                try:
                    return self._rank(model, record)
                finally:
                    rank_ms += elapsed_ms(rank_start)

            observation, scores, order = self.bir_modules["open_set_decision"].observation(
                self.ranker, {"candidates": candidates}, measured_rank)
            observation_ms = elapsed_ms(observation_start)
            decision_start = start_ns()
            research_state, research_probability = self.bir_modules["open_set_decision"].decide(
                self.decision_model, self.decision_policy, observation)
            decision_ms = elapsed_ms(decision_start)
            if (not isinstance(research_probability, (int, float)) or
                    not math.isfinite(research_probability)):
                raise ModelError("BIR_DECISION_SCORE_INVALID")
            # Reuse the frozen policy's exact feature projection, without
            # changing its calibration, thresholds, ranking or verdict.
            explanation_start = start_ns()
            try:
                projected = self.bir_modules["open_set_decision"]._policy_features(
                    observation, self.decision_policy)
                explanation = decision_explanation(self.decision_model, self.decision_policy, projected)
            except (RuntimeError, ValueError, TypeError, KeyError, ImportError):
                explanation = {"status": "UNAVAILABLE", "reason": "BIR_DECISION_EXPLANATION_FAILED"}
            explanation_ms = elapsed_ms(explanation_start)
            top = order[0]
            hints = [{"brand_id": candidates[i]["brand_id"],
                      "brand": candidates[i]["brand"],
                      "ranker_score": round(float(scores[i]), 6)} for i in order[:5]]
            return {
                "role": self.role, "status": "UNKNOWN", "research_only": True,
                "reason": ("BIR_RESEARCH_ONLY_ISOLATED_HTML_SCREENSHOT" if using_render
                           else "BIR_RESEARCH_ONLY_LOGO_NOT_SCREENSHOT"),
                "brand_id_hint": candidates[top]["brand_id"],
                "brand_name_hint": candidates[top]["brand"],
                "research_decision": research_state,
                "research_probability_not_validated_for_url": round(float(research_probability), 6),
                "decision_explanation": explanation,
                "top_candidates": hints, "candidate_count": len(candidates),
                "feature_mode": ("DINOV2_AND_CLASSIC_LOGO" if self.has_dino else
                                 "CLASSIC_LOGO_ONLY_NO_DINOV2"),
                "dinov2_status": "ACTIVE_LOCAL_WEIGHTS" if self.has_dino else "NOT_CONFIGURED",
                "embedding_retrieval": embedding_retrieval,
                "timings_ms": {"feature_build_ms": feature_build_ms,
                               "catboost_rank_ms": round(rank_ms, 3),
                               "observation_ms_including_rank": observation_ms,
                               "catboost_decision_ms": decision_ms,
                               "decision_explanation_ms": explanation_ms,
                               "total_model_ms": elapsed_ms(started)},
                "ocr_used": bool(ocr_text),
                "ocr_backend": visual.ocr_backend if using_render else "NOT_RUN",
                "screenshot_used": using_render,
                "screenshot_mode": visual.render_mode if using_render else "NONE",
                "screenshot_sha256": visual.screenshot_sha256 if using_render else None,
                "screenshot_error": visual.render_error if visual else None,
                "ocr_error": visual.ocr_error if visual else None,
                "model_sha256": self.hash, "decision_model_sha256": self.decision_hash,
                "reference_bkb_sha256": self.decision_policy["bkb_snapshot"]["components"]["identity"]["sha256"],
                "input_disclaimer": ("The screenshot is an offline rendering with all external assets "
                                     "blocked; it is NOT a live website screenshot or identity verification"
                                     if using_render else
                                     "HTML + a website-advertised logo are not the training screenshot; "
                                     "no model-level match/identity signoff"),
            }
        except ModelError:
            raise
        except (RuntimeError, ValueError, TypeError, KeyError, IndexError, OSError) as exc:
            raise ModelError("BIR_RESEARCH_INFERENCE_FAILED") from exc
