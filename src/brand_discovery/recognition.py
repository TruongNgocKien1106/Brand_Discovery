"""Optional, local-only ONNX image classifiers and conservative model consensus.

The frozen BIR/Logo weights are NOT packaged with this project. A supplied
model must explicitly declare its preprocessing, label IDs and calibration.
Model predictions are not independent evidence of website ownership.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .web import WebFetchError, WebSafetyError
from .metrics import start_ns, elapsed_ms


class ModelError(ValueError):
    """A configured model is unusable; never silently convert it to a match."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _vector(value, *, length: int, min_value: float, max_value: float) -> tuple[float, ...]:
    if not isinstance(value, list) or len(value) != length:
        raise ModelError("MODEL_PREPROCESS_INVALID")
    if any(isinstance(x, bool) or not isinstance(x, (int, float)) for x in value):
        raise ModelError("MODEL_PREPROCESS_INVALID")
    values = tuple(float(x) for x in value)
    if any(not math.isfinite(x) or not min_value <= x <= max_value for x in values):
        raise ModelError("MODEL_PREPROCESS_INVALID")
    return values


class OnnxBrandModel:
    """A strictly specified [1,3,H,W] RGB -> [1,N] logits classifier."""

    def __init__(self, directory: Path, *, role: str, catalog):
        if role not in {"BIR", "LOGO"}:
            raise ModelError("MODEL_ROLE_INVALID")
        root = Path(directory)
        if root.is_symlink() or not root.is_dir():
            raise ModelError("MODEL_DIRECTORY_NOT_FOUND")
        manifest_file = root / "manifest.json"
        model_file = root / "model.onnx"
        if any(p.is_symlink() or not p.is_file() for p in (manifest_file, model_file)):
            raise ModelError("MODEL_FILES_NOT_FOUND_OR_LINKED")
        if manifest_file.stat().st_size > 128 * 1024 or model_file.stat().st_size > 2 * 1024**3:
            raise ModelError("MODEL_FILE_TOO_LARGE")
        try:
            manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ModelError("MODEL_MANIFEST_INVALID") from exc
        if not isinstance(manifest, dict) or manifest.get("format") != "BRAND_ONNX_CLASSIFIER_V1":
            raise ModelError("MODEL_MANIFEST_INVALID")
        labels = manifest.get("brand_ids")
        if not isinstance(labels, list) or not 1 <= len(labels) <= 20000:
            raise ModelError("MODEL_LABELS_INVALID")
        if (any(not isinstance(x, str) or not catalog.has_brand_id(x) for x in labels)
                or len(set(labels)) != len(labels)):
            raise ModelError("MODEL_LABELS_INVALID")
        model_hash = manifest.get("model_sha256")
        if not isinstance(model_hash, str) or len(model_hash) != 64 or any(c not in "0123456789abcdef" for c in model_hash):
            raise ModelError("MODEL_HASH_INVALID")
        if _sha256(model_file) != model_hash:
            raise ModelError("MODEL_SHA256_MISMATCH")
        dimensions = manifest.get("image_size")
        if (not isinstance(dimensions, list) or len(dimensions) != 2
                or any(type(x) is not int or not 32 <= x <= 512 for x in dimensions)):
            raise ModelError("MODEL_PREPROCESS_INVALID")
        self.image_size = tuple(dimensions)
        self.mean = _vector(manifest.get("mean"), length=3, min_value=0, max_value=1)
        self.std = _vector(manifest.get("std"), length=3, min_value=1e-7, max_value=1)
        self.brand_ids = tuple(labels)
        self.hash = model_hash
        self.role = role
        self.path = model_file
        self._session = None
        self._input_name = None
        self._output_name = None
        self.min_probability = None
        self.min_margin = None
        self.calibration_reference = None
        calibration = manifest.get("calibration")
        if calibration is not None:
            if not isinstance(calibration, dict):
                raise ModelError("MODEL_CALIBRATION_INVALID")
            reference = calibration.get("reference")
            probability = calibration.get("min_probability")
            margin = calibration.get("min_margin")
            if (not isinstance(reference, str) or not reference.strip()
                    or len(reference) > 240 or type(probability) not in {float, int}
                    or type(margin) not in {float, int}
                    or not math.isfinite(float(probability)) or not math.isfinite(float(margin))
                    or not 0 < probability <= 1 or not 0 <= margin <= 1):
                raise ModelError("MODEL_CALIBRATION_INVALID")
            self.min_probability = float(probability)
            self.min_margin = float(margin)
            self.calibration_reference = reference.strip()

    def _get_session(self):
        if self._session is None:
            try:
                import onnxruntime as ort
            except ImportError as exc:
                raise ModelError("MODEL_RUNTIME_MISSING_ONNXRUNTIME") from exc
            try:
                options = ort.SessionOptions()
                options.intra_op_num_threads = 1
                session = ort.InferenceSession(str(self.path), sess_options=options, providers=["CPUExecutionProvider"])
                inputs = session.get_inputs()
                outputs = session.get_outputs()
                width, height = self.image_size
                if (len(inputs) != 1 or len(outputs) != 1
                        or inputs[0].type != "tensor(float)"
                        or tuple(inputs[0].shape[-3:]) != (3, height, width)
                        or len(inputs[0].shape) != 4
                        or len(outputs[0].shape) != 2):
                    raise ModelError("MODEL_ONNX_INTERFACE_MISMATCH")
                self._session = session
                self._input_name = inputs[0].name
                self._output_name = outputs[0].name
            except ModelError:
                raise
            except Exception as exc:
                raise ModelError("MODEL_ONNX_LOAD_FAILED") from exc
        return self._session

    def predict(self, image_bytes: bytes) -> dict:
        """Inference runs with pinned local weights, explicit preprocessing and labels."""
        try:
            import numpy as np
            from PIL import Image, UnidentifiedImageError
        except ImportError as exc:
            raise ModelError("MODEL_RUNTIME_MISSING_PILLOW_NUMPY") from exc
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(image_bytes)) as original:
                    if original.format not in {"PNG", "JPEG", "WEBP"} or original.width * original.height > 4_000_000:
                        raise ModelError("MODEL_IMAGE_UNSUPPORTED")
                    rgb = original.convert("RGB")
                    width, height = self.image_size
                    array = np.asarray(rgb.resize((width, height), Image.Resampling.BICUBIC), dtype=np.float32) / 255.0
        except ModelError:
            raise
        except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombWarning, Image.DecompressionBombError) as exc:
            raise ModelError("MODEL_IMAGE_INVALID") from exc
        data = ((array - np.asarray(self.mean, dtype=np.float32)) / np.asarray(self.std, dtype=np.float32))
        batch = np.ascontiguousarray(data.transpose(2, 0, 1)[None, :, :, :], dtype=np.float32)
        session = self._get_session()
        try:
            raw = np.asarray(session.run([self._output_name], {self._input_name: batch})[0], dtype=np.float64)
        except Exception as exc:
            raise ModelError("MODEL_INFERENCE_FAILED") from exc
        if raw.shape != (1, len(self.brand_ids)) or not np.isfinite(raw).all():
            raise ModelError("MODEL_LOGITS_INVALID")
        scores = raw[0] - raw[0].max()
        probabilities = np.exp(scores)
        probabilities /= probabilities.sum()
        indices = probabilities.argsort()[::-1]
        top = int(indices[0])
        probability = float(probabilities[top])
        margin = probability - (float(probabilities[int(indices[1])]) if len(indices) > 1 else 0.0)
        matched = (self.calibration_reference is not None
                   and probability >= self.min_probability and margin >= self.min_margin)
        return {
            "role": self.role,
            "status": "MATCHED" if matched else "UNKNOWN",
            "brand_id_hint": self.brand_ids[top],
            "probability_within_model": round(probability, 6),
            "margin_within_model": round(margin, 6),
            "calibration_reference": self.calibration_reference,
            "calibration_is_independently_verified": False,
            "model_sha256": self.hash,
        }


def recognize_logo(hints: dict, *, fetcher, models: list[object],
                   page_url: str = "", page_html: bytes = b"",
                   evidence_callback=None, progress=None) -> dict:
    """Run configured models on at most one safely fetched logo; never enrich BKB."""
    begin = start_ns()
    if not models:
        return {"status": "UNAVAILABLE", "reason": "No BIR/Logo model configured",
                "timings_ms": {"total_ms": elapsed_ms(begin)}}
    # Trusted as hints only. Prefer explicit logo over generic page-preview imagery.
    evidence = hints.get("field_evidence", [])
    logo_sources = ("img:logo_alt", "jsonld:organization.logo", "meta:og:image", "link:icon")
    choices: list[str] = []
    for source in logo_sources:
        for record in evidence:
            if record.get("field") == "logo_url_hint" and record.get("source") == source:
                url = record.get("value")
                if isinstance(url, str) and url in hints.get("logo_url_hints", []) and url not in choices:
                    choices.append(url)
    errors = []
    if progress:
        progress("FETCH_LOGO")
    image_fetch_start = start_ns()
    image_data = None
    source_url = None
    for logo_url in choices[:4]:
        try:
            response = fetcher.fetch_image(logo_url)
            image_data = response.body
            source_url = response.url
            break
        except (WebSafetyError, WebFetchError, ValueError, OSError) as exc:
            errors.append({"url": logo_url, "error": str(exc)})
    logo_fetch_ms = elapsed_ms(image_fetch_start)
    visual = None
    if any(getattr(model, "visual_capture", False) for model in models):
        # Render already validated HTML offline. The browser MUST NOT fetch
        # page resources; its screenshot is only a research approximation.
        from .visual_capture import capture_visual
        if progress:
            progress("RENDER_OCR")
        visual = capture_visual(page_html)
    if evidence_callback is not None:
        # The callback only retains transient bytes. The queue persists them
        # after BKB postcheck and discovery confirm this is a review candidate.
        evidence_callback(page_url, logo_bytes=image_data,
                          logo_source_url=source_url,
                          screenshot_bytes=visual.screenshot_bytes if visual else None)
    if image_data is None and not (visual and visual.screenshot_bytes):
        return {"status": "UNKNOWN", "reason": "NO_USABLE_IMAGE_FOR_MODEL",
                "fetch_errors": errors,
                "visual_error": visual.render_error if visual else None,
                "timings_ms": {"logo_fetch_ms": logo_fetch_ms,
                               "render_ms": visual.render_ms if visual else None,
                               "ocr_ms": visual.ocr_ms if visual else None,
                               "total_ms": elapsed_ms(begin)}}

    def invoke(model):
        try:
            if callable(getattr(model, "predict_page", None)):
                if getattr(model, "visual_capture", False):
                    return model.predict_page(image_data or b"", url=page_url,
                                              html_bytes=page_html, visual=visual)
                return model.predict_page(image_data, url=page_url, html_bytes=page_html)
            if image_data is None:
                return {"role": model.role, "status": "UNKNOWN", "reason": "NO_USABLE_LOGO_IMAGE"}
            return model.predict(image_data)
        except (ModelError, ValueError, OSError) as exc:
            return {"role": model.role, "status": "UNAVAILABLE", "error": str(exc)}

    if progress:
        progress("BIR_INFERENCE_SHAP")
    model_start = start_ns()
    if len(models) == 1:
        outcomes = [invoke(models[0])]
    else:
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(invoke, models))
    model_inference_ms = elapsed_ms(model_start)
    matches = [r for r in outcomes if r["status"] == "MATCHED"]
    unknown = any(r["status"] == "UNKNOWN" for r in outcomes)
    unavailable = any(r["status"] == "UNAVAILABLE" for r in outcomes)
    unique_ids = {r["brand_id_hint"] for r in matches}
    if len(unique_ids) > 1:
        status = "AMBIGUOUS"
    elif len(unique_ids) == 1 and not (unknown or unavailable):
        status = "MATCHED"
    elif unknown or matches:
        status = "UNKNOWN"
    else:
        status = "UNAVAILABLE"
    return {
        "status": status,
        "identity_verified": False,
        "evidence_type": "LOCAL_IMAGE_MODEL_UNVERIFIED_WEBSITE_OWNERSHIP",
        "image_url_hint": source_url,
        "image_sha256": hashlib.sha256(image_data).hexdigest() if image_data is not None else None,
        "visual_capture": ({"mode": visual.render_mode,
                            "status": "CAPTURED" if visual.screenshot_bytes else "UNAVAILABLE",
                            "screenshot_sha256": visual.screenshot_sha256,
                            "ocr_status": ("USED" if visual.ocr_text else visual.ocr_backend),
                            # Literal, bounded operator evidence; not a ranker feature.
                            "ocr_excerpt": " ".join(visual.ocr_text.split())[:400] if visual.ocr_text else "",
                            "render_error": visual.render_error,
                            "ocr_error": visual.ocr_error,
                            "render_ms": visual.render_ms,
                            "ocr_ms": visual.ocr_ms} if visual else None),
        "models": outcomes,
        "fetch_errors": errors,
        "timings_ms": {"logo_fetch_ms": logo_fetch_ms,
                       "render_ms": visual.render_ms if visual else None,
                       "ocr_ms": visual.ocr_ms if visual else None,
                       "model_inference_ms": model_inference_ms,
                       "total_ms": elapsed_ms(begin)},
        "note": "Do not compare probabilities across models or override BKB precheck from this output",
    }
