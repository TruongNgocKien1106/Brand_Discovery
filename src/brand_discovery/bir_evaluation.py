"""Read the pinned training package's historical, group-held-out predictions.

No model execution on read. Historical evidence and complete new outer-fold
replays are kept distinct; the final refitted checkpoints never score old folds.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import zipfile
from pathlib import Path

from .review_assets import ReviewAssetStore

ARCHIVE = "BIR_Training_Review (3).zip"
LABEL_INDEX = Path("Input_BIR/brand_labeled/labels.csv")
REPLAY_REPORT = Path("output/bir_outer_test_explained.json")
_REPLAY_LIMIT = 32 * 1024 * 1024
_LABEL_SHA = "ff2855e93996e53cbd7da84621bbef4adbc03c2dc217df4ebb4a6e5e304b6e7d"
_FILES = {
    "summary": ("edd3089e3e9f1cf5c327a340ffed82957e91249090895a4f9252c7332c1b095e", 251485),
    "split_manifest": ("a881b76109eb7e5d339a723bef5c42cd23c62e6d78d28ef2ccd55ed9c57b86aa", 283082),
    "predictions": ("c4ae6f90a56499eb1220d2fd5b249537e4117d061ed263ecae770ae1e805a187", 2718121),
}
_ID = re.compile(r"[0-9a-f]{12}")
_SHA_PREFIX = re.compile(r"[0-9a-f]{20}")
_STATUSES = ("MATCHED", "UNKNOWN", "AMBIGUOUS", "EVALUATION_ERROR")


def _guard(root: Path, relative: Path) -> Path:
    target = root / relative
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("BIR_EVAL_PATH_INVALID")
    for path in [target, *target.parents]:
        if path == root:
            break
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError("BIR_EVAL_PATH_REDIRECT")
    if target.resolve() != target:
        raise ValueError("BIR_EVAL_PATH_REDIRECT")
    return target


def _read(path: Path, cap: int) -> bytes:
    if not path.is_file() or path.stat().st_size > cap:
        raise ValueError("BIR_EVAL_RESOURCE_MISSING_OR_OVERSIZED")
    with path.open("rb") as file:
        payload = file.read(cap + 1)
    if len(payload) > cap:
        raise ValueError("BIR_EVAL_RESOURCE_OVERSIZED")
    return payload


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _artifact(archive: zipfile.ZipFile, key: str) -> bytes:
    digest, size = _FILES[key]
    name = "results/bir_zip_open_" + key + (".jsonl" if key == "predictions" else ".json")
    matches = [entry for entry in archive.infolist() if entry.filename == name]
    if len(matches) != 1 or matches[0].file_size != size:
        raise ValueError("BIR_EVAL_ARTIFACT_SIZE_OR_IDENTITY")
    with archive.open(matches[0]) as stream:
        data = stream.read(size + 1)
    if len(data) != size or _digest(data) != digest:
        raise ValueError("BIR_EVAL_ARTIFACT_HASH_MISMATCH")
    return data


def _ratio(num: int, den: int) -> dict:
    return {"numerator": num, "denominator": den, "value": num / den if den else None}


def _outcome(label: dict, prediction: dict | None) -> str:
    if prediction is None or prediction["error"] or prediction["status"] in {"AMBIGUOUS", "EVALUATION_ERROR"}:
        return "uncertain"
    if label["label"] == "bkb_found":
        if prediction["top1_correct"] is None:
            return "uncertain"
        return "correct" if prediction["status"] == "MATCHED" and prediction["top1_correct"] else "wrong"
    return "correct" if prediction["status"] == "UNKNOWN" else "wrong"


def summarize(rows: list[dict]) -> dict:
    admitted = [r for r in rows if r["prediction"] is not None]
    known = [r["prediction"] for r in admitted if r["label"] == "bkb_found"]
    absent = [r["prediction"] for r in admitted if r["label"] == "bkb_not_found"]
    mapped = [p for p in known if type(p["top1_correct"]) is bool and not p["error"]]
    matrix = {truth: {s: sum(p["status"] == s and not p["error"] for p in group) for s in _STATUSES[:3]}
              for truth, group in (("known", known), ("absent", absent))}
    for truth, group in (("known", known), ("absent", absent)):
        matrix[truth]["EVALUATION_ERROR"] = len(group) - sum(matrix[truth].values())
    tp, fp = matrix["known"]["MATCHED"], matrix["absent"]["MATCHED"]
    tn = matrix["absent"]["UNKNOWN"]
    accepted_correct = sum(p["status"] == "MATCHED" and p["top1_correct"] is True for p in mapped)
    evaluable = len(mapped) + len(absent)
    return {
        "total": len(rows), "admitted": len(admitted), "excluded": len(rows) - len(admitted),
        "mapped_known": len(mapped), "unmapped_known": len(known) - len(mapped),
        "matrix": matrix, "top1": _ratio(sum(p["top1_correct"] is True for p in mapped), len(mapped)),
        "top5": _ratio(sum(p["top5_correct"] is True for p in mapped), len(mapped)),
        "known_correct_acceptance": _ratio(accepted_correct, len(mapped)),
        "unknown_false_match": _ratio(fp, len(absent)),
        "binary_accuracy": _ratio(tp + tn, len(admitted)),
        "identity_accuracy": _ratio(accepted_correct + tn, evaluable),
        "precision": _ratio(tp, tp + fp), "recall": _ratio(tp, len(known)),
        "f1": _ratio(2 * tp, 2 * tp + fp + len(known) - tp),
        "coverage": _ratio(tp + fp + tn + matrix["known"]["UNKNOWN"], len(admitted)),
        "counts": {state: sum(r["outcome"] == state for r in rows) for state in ("correct", "wrong", "uncertain")},
    }


def _ranking_outcome(label: dict, prediction: dict | None) -> str:
    # Ranking cannot identify out-of-BKB membership. Keep those samples visible
    # without treating a retrieved candidate as a false acceptance or rejection.
    if (prediction is None or label["label"] != "bkb_found" or
            prediction["top1_correct"] is None):
        return "uncertain"
    return "correct" if prediction["top1_correct"] else "wrong"


def _reciprocal_rank(top, truth):
    return next((1 / i for i, c in enumerate(top[:5], 1) if c["brand_id"] in truth), 0.0)


def _rank_metrics(rows):
    admitted = [r for r in rows if r["prediction"] is not None]
    known = [r for r in admitted if r["label"] == "bkb_found"]
    mapped = [r for r in known if type(r["prediction"]["top1_correct"]) is bool]
    stats = {"total": len(rows), "admitted": len(admitted), "excluded": len(rows)-len(admitted),
             "mapped_known": len(mapped), "unmapped_known": len(known)-len(mapped),
             "outside_bkb": len(admitted)-len(known),
             "counts": {state: sum(r["outcome"] == state for r in rows)
                        for state in ("correct", "wrong", "uncertain")}}
    for key in ("top1", "top5"):
        stats[key] = _ratio(sum(r["prediction"][key+"_correct"] is True for r in mapped), len(mapped))
    stats["mrr5"] = _ratio(math.fsum(_reciprocal_rank(r["prediction"]["top5_candidates"], r["prediction"]["expected_brand_ids"]) for r in mapped), len(mapped))
    stats["candidate_coverage"] = _ratio(sum(bool(r["prediction"]["top5_candidates"]) for r in admitted), len(admitted))
    return stats


def load_historical_evaluation(project_root: Path) -> dict:
    root = project_root.resolve()
    label_bytes = _read(_guard(root, LABEL_INDEX), 512 * 1024)
    if _digest(label_bytes) != _LABEL_SHA:
        raise ValueError("BIR_EVAL_LABEL_INDEX_HASH_MISMATCH")
    labels = {}
    for row in csv.DictReader(io.StringIO(label_bytes.decode("utf-8-sig"))):
        ident, truth = row["sample_id"], row["label"]
        if (not _ID.fullmatch(ident) or truth not in {"bkb_found", "bkb_not_found"} or
                row["relative_dir"] != truth + "/" + ident or row["relative_dir"] in labels):
            raise ValueError("BIR_EVAL_LABEL_IDENTITY_INVALID")
        labels[row["relative_dir"]] = dict(row)
    archive_path = _guard(root, Path(ARCHIVE))
    if not archive_path.is_file() or archive_path.stat().st_size > 30 * 1024 * 1024:
        raise ValueError("BIR_EVAL_TRAINING_ARCHIVE_MISSING_OR_OVERSIZED")
    try:
        with zipfile.ZipFile(archive_path) as archive:
            summary = json.loads(_artifact(archive, "summary"))
            split = json.loads(_artifact(archive, "split_manifest"))
            predictions = [json.loads(line) for line in _artifact(archive, "predictions").splitlines()]
    except (zipfile.BadZipFile, KeyError, UnicodeError) as exc:
        raise ValueError("BIR_EVAL_ARCHIVE_INVALID") from exc
    if (split["protocol"] != "grouped_nested_cv" or split["outer_folds"] != 5 or split["inner_folds"] != 3 or
            summary["corpus_fingerprint"] != split["corpus_identity_sha256"] or len(labels) != summary["admission"]["total"]):
        raise ValueError("BIR_EVAL_PROTOCOL_MISMATCH")
    index, group_folds = {}, {}
    for sample in split["samples"]:
        ident, group, fold = sample["sample_id"], sample["group_id"], sample["outer_fold"]
        if ident in index or type(fold) is not int or not 0 <= fold < 5 or group_folds.setdefault(group, fold) != fold:
            raise ValueError("BIR_EVAL_SPLIT_LEAKAGE_OR_DUPLICATE")
        index[ident] = sample
    matched = {}
    for prediction in predictions:
        source = prediction["source_sample_id"]
        cohort, relative = source.split("/", 1)
        label, sample = labels.get(relative), index.get(source)
        if (not label or not sample or relative in matched or cohort != sample["source_group"] or
                cohort != prediction["source_group"] or cohort != ("benign" if label["label"] == "bkb_found" else "bkb_not_found") or
                prediction["outer_fold"] != sample["outer_fold"] or prediction["group_id"] != sample["group_id"] or
                prediction["status"] not in _STATUSES or prediction["decision_status_source"] != "GROUPED_INNER_OOF_META" or
                not _SHA_PREFIX.fullmatch(prediction["sample_id"]) or len(prediction["top5_candidates"]) > 5 or
                not math.isfinite(prediction["decision_signal"]) or not 0 <= prediction["decision_signal"] <= 1):
            raise ValueError("BIR_EVAL_PREDICTION_ALIGNMENT_INVALID")
        matched[relative] = prediction
    if ({p["source_sample_id"] for p in matched.values()} != set(index) or
            len(matched) != summary["admission"]["admitted"] or len(group_folds) != split["unique_groups"]):
        raise ValueError("BIR_EVAL_COVERAGE_MISMATCH")
    rows = []
    for relative, label in labels.items():
        prediction = matched.get(relative)
        rows.append({**label, "prediction": prediction, "outcome": _outcome(label, prediction)})
    stats = summarize(rows)
    # Cross-check recomputed counts against the pinned original evaluation.
    historical = summary["evaluation"]["benign_test"]
    if (stats["mapped_known"] != historical["mapped_and_scored"] or
            stats["known_correct_acceptance"]["numerator"] != historical["matched_correct"] or
            stats["unknown_false_match"]["numerator"] != summary["evaluation"]["bkb_not_found"]["false_matched"]):
        raise ValueError("BIR_EVAL_METRIC_MISMATCH")
    return {"rows": rows, "metrics": stats, "exclusions": summary["admission"]["benign_excluded"],
            "outer_folds": 5, "inner_folds": 3, "protocol": "HISTORICAL_GROUPED_OUTER_TEST",
            "corpus_fingerprint": split["corpus_identity_sha256"],
            "original_numeric_sha256": summary["input_reproducibility"]["sha256"]}


def validate_replay(historical: dict, replay: dict, *, text_only: bool = False) -> dict:
    """Join only a complete new replay of the pinned split, never mix runs."""
    from .bir_research import _PINNED_BIR_MANIFEST
    from .bir_cv_explanation import validate_prediction_explanation

    if text_only:
        from .bir_text_model import TEXT_PROTOCOL, RECIPE
        protocol, numeric_schema = TEXT_PROTOCOL, "BIR-TEXT-NUMERIC-INPUT-V1"
    else:
        protocol, numeric_schema = "REPLAYED_GROUPED_OUTER_TEST", "BIR-CV-NUMERIC-INPUT-V1"
    if (not isinstance(replay, dict) or replay.get("version") != 1 or
            replay.get("protocol") != protocol or
            replay.get("label_sha256") != _LABEL_SHA or
            replay.get("training_manifest_sha256") != _PINNED_BIR_MANIFEST or
            replay.get("corpus_fingerprint") != historical["corpus_fingerprint"] or
            not isinstance(replay.get("runtime"), dict) or
            (text_only and (replay.get("recipe") != RECIPE or replay["runtime"].get("image_features") is not False or replay["runtime"].get("decision_model") is not False or replay["runtime"].get("inner_fits") != 0)) or
            (not text_only and replay.get("iteration_cap") != 450)):
        raise ValueError("BIR_EVAL_REPLAY_PROVENANCE_INVALID")
    numeric = replay.get("numeric_input") or {}
    digest = numeric.get("sha256")
    if (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest) or
            numeric.get("schema") != numeric_schema or
            numeric.get("input_rows") != historical["metrics"]["admitted"] or
            replay.get("numeric_input_matches") is not (not text_only and digest == historical["original_numeric_sha256"])):
        raise ValueError("BIR_EVAL_REPLAY_NUMERIC_PROVENANCE_INVALID")
    originals = {r["prediction"]["source_sample_id"]: r["prediction"]
                 for r in historical["rows"] if r["prediction"] is not None}
    predictions = replay.get("predictions")
    if not isinstance(predictions, list) or len(predictions) != len(originals):
        raise ValueError("BIR_EVAL_REPLAY_COVERAGE_INVALID")
    accepted = {}
    explained = 0
    for pred in predictions:
        if not isinstance(pred, dict):
            raise ValueError("BIR_EVAL_REPLAY_PREDICTION_INVALID")
        source = pred.get("source_sample_id")
        old = originals.get(source)
        if (old is None or source in accepted or
                any(pred.get(k) != old[k] for k in ("source_group", "group_id", "outer_fold", "sample_id",
                                                   "expected_brands", "unmapped_names")) or
                pred.get("error") != ""):
            raise ValueError("BIR_EVAL_REPLAY_PREDICTION_ALIGNMENT_INVALID")
        if text_only:
            if (pred.get("ranking_status_source") != "GROUPED_OUTER_RANKER" or
                    pred.get("status") not in ("RANKED", "NO_CANDIDATES") or
                    "decision_status_source" in pred or "decision_signal" in pred):
                raise ValueError("BIR_TEXT_RANK_ONLY_REQUIRED")
        elif (pred.get("decision_status_source") != "GROUPED_INNER_OOF_META" or
              pred.get("status") not in _STATUSES[:3] or
              type(pred.get("decision_signal")) not in (int, float) or
              not math.isfinite(pred["decision_signal"]) or not 0 <= pred["decision_signal"] <= 1):
            raise ValueError("BIR_EVAL_REPLAY_PREDICTION_ALIGNMENT_INVALID")
        top = pred.get("top5_candidates")
        truth = pred.get("expected_brand_ids")
        if (not isinstance(top, list) or len(top) > 5 or not isinstance(truth, list) or
                any(not isinstance(v, str) or not v for v in truth) or len(set(truth)) != len(truth) or
                bool(truth) != (old["top1_correct"] is not None)):
            raise ValueError("BIR_EVAL_REPLAY_CANDIDATE_INVALID")
        if any(not isinstance(c, dict) or not isinstance(c.get("brand_id"), str) or not c["brand_id"] or
               not isinstance(c.get("brand"), str) or type(c.get("score")) not in (int, float) or
               not math.isfinite(c["score"]) for c in top):
            raise ValueError("BIR_EVAL_REPLAY_CANDIDATE_INVALID")
        if (len({c["brand_id"] for c in top}) != len(top) or
                any(a["score"] < b["score"] for a, b in zip(top, top[1:])) or
                pred.get("predicted_brand_id") != (top[0]["brand_id"] if top else "") or
                pred.get("predicted_brand") != (top[0]["brand"] if top else "") or
                pred.get("top1_correct") is not (pred["predicted_brand_id"] in truth if truth else None) or
                pred.get("top5_correct") is not (any(c["brand_id"] in truth for c in top) if truth else None)):
            raise ValueError("BIR_EVAL_REPLAY_CANDIDATE_INVALID")
        if text_only and any(not set(c.get("sources", [])) <= {"url", "html", "ocr"} for c in top):
            raise ValueError("BIR_TEXT_VISUAL_EVIDENCE_DENIED")
        if text_only and (type(pred.get("candidate_count")) is not int or pred["candidate_count"] < 0 or
                          len(top) != min(5, pred["candidate_count"]) or
                          pred["status"] != ("RANKED" if top else "NO_CANDIDATES")):
            raise ValueError("BIR_TEXT_RANK_COVERAGE_INVALID")
        validate_prediction_explanation(pred, pred.get("explanation"), text_only=text_only)
        explained += pred["explanation"]["status"] == "AVAILABLE"
        accepted[source] = pred
    if set(accepted) != set(originals):
        raise ValueError("BIR_EVAL_REPLAY_COVERAGE_INVALID")
    rows = []
    for original in historical["rows"]:
        old = original["prediction"]
        new = accepted[old["source_sample_id"]] if old else None
        rows.append({**original, "prediction": new, "outcome": (_ranking_outcome(original, new) if text_only else _outcome(original, new)),
                     **({"baseline_prediction": old} if text_only else {})})
    baseline = historical["metrics"]
    if text_only:
        # Compare only rank metrics. The original classifier's acceptance metrics
        # remain historical; no new decision model means no comparable values.
        baseline = dict(baseline)
        paired = [r for r in rows if r["prediction"] and r["label"] == "bkb_found" and r["prediction"]["expected_brand_ids"]]
        reciprocals = []
        for r in paired:
            old, truth = r["baseline_prediction"], r["prediction"]["expected_brand_ids"]
            rr = _reciprocal_rank(old["top5_candidates"], truth)
            if (old["top1_correct"] is not (rr == 1.0) or old["top5_correct"] is not (rr > 0)):
                raise ValueError("BIR_TEXT_BASELINE_TRUTH_MISMATCH")
            reciprocals.append(rr)
        baseline["mrr5"] = _ratio(math.fsum(reciprocals), len(paired))
    return {**historical, "rows": rows, "metrics": _rank_metrics(rows) if text_only else summarize(rows),
            "protocol": replay["protocol"], "explained": explained,
            "numeric_input_matches": replay["numeric_input_matches"], "runtime": replay["runtime"],
            **({"baseline_metrics": baseline, "recipe": replay["recipe"], "inner_folds": 0} if text_only else {})}


def load_evaluation(project_root: Path) -> dict:
    root = project_root.resolve()
    historical = load_historical_evaluation(root)
    from .bir_text_model import TEXT_DIR, read_manifest
    if _guard(root, TEXT_DIR).exists():
        try:
            read_manifest(root)
            return validate_replay(historical, json.loads(_read(_guard(root, TEXT_DIR / 'evaluation.json'), _REPLAY_LIMIT)), text_only=True)
        except (OSError, KeyError, TypeError, OverflowError, UnicodeError, ValueError) as exc:
            raise ValueError("BIR_EVAL_TEXT_REPORT_INVALID") from exc
    path = _guard(root, REPLAY_REPORT)
    if not path.exists():
        return historical
    try:
        return validate_replay(historical, json.loads(_read(path, _REPLAY_LIMIT)))
    except (KeyError, TypeError, OverflowError, UnicodeError, ValueError) as exc:
        # A damaged new report must not silently present old metrics as fresh.
        raise ValueError("BIR_EVAL_REPLAY_REPORT_INVALID") from exc


def local_sample_url(root: Path, row: dict) -> str:
    """Display only local URL text; not used in the recorded prediction."""
    try:
        path = _guard(root.resolve(), LABEL_INDEX.parent / row["relative_dir"] / "url.txt")
        return _read(path, 16384).decode("utf-8-sig").strip()[:2048]
    except (OSError, ValueError, UnicodeError):
        return ""


def sample_screenshot(root: Path, row: dict) -> bytes | None:
    """Serve only bounded original raster evidence matching the recorded digest prefix."""
    prediction = row.get("prediction")
    if not prediction:
        return None
    try:
        path = _guard(root.resolve(), LABEL_INDEX.parent / row["relative_dir"] / "screenshot.png")
        raw = _read(path, 2 * 1024 * 1024)
        if not _digest(raw).startswith(prediction["sample_id"]):
            return None
        return ReviewAssetStore._raster(raw, "screenshot")
    except (OSError, ValueError):
        return None
