"""Local, additive explanation of the pinned BIR correctness classifier.

The four groups partition the decision-model inputs, not the raw source
modalities of the upstream ranker. Never call the OCR group OCR-only.
"""
from __future__ import annotations

import math

DECISION_SHAP_METHOD = "CATBOOST_DECISION_SHAP_V1"
GROUP_FEATURES = {
    "url": ("official_host_match", "url_support"),
    "html": ("html_support",),
    "ocr": ("ocr_support", "ocr_coverage", "logo_similarity", "logo_scored",
            "dinov2_similarity", "logo_support"),
    "combined": ("rank1_score", "rank2_score", "rank_margin",
                 "retrieval_candidate_count", "retrieval_rank", "support_count",
                 "source_agreement", "bkb_corporate_link_text", "bkb_history_link_text",
                 "bkb_brand_link_text", "bkb_operated_by_text", "bkb_context_link_text",
                 "bkb_unverified_text", "bkb_same_entity_claim_text"),
}
_FEATURE_GROUP = {name: group for group, names in GROUP_FEATURES.items() for name in names}


def _finite_number(value) -> bool:
    # Reject booleans, strings, non-finite and unrepresentable JSON values.
    try:
        return type(value) in (float, int) and math.isfinite(value)
    except OverflowError:
        return False


def valid_decision_explanation(value) -> bool:
    """Check saved data before showing it; missing or invalid is never zero."""
    if (not isinstance(value, dict) or value.get("status") != "AVAILABLE" or
            value.get("method") != DECISION_SHAP_METHOD):
        return False
    groups = value.get("groups")
    if not isinstance(groups, dict) or set(groups) != set(GROUP_FEATURES):
        return False
    values = [value.get(key) for key in ("base_raw", "raw_score", "unknown_below", "matched_at")]
    if not all(_finite_number(x) for x in [*values, *groups.values()]):
        return False
    base, raw, low, high = values
    try:
        return 0 <= low <= high <= 1 and math.isclose(
            math.fsum([base, *groups.values()]), raw, rel_tol=1e-7, abs_tol=1e-6)
    except (OverflowError, ValueError):
        return False


def decision_explanation(model, policy, projected_features) -> dict:
    """Compute local SHAP on the exact vector passed to the binary classifier.

    Raw log-odds add up before the frozen probability calibration and policy
    thresholds. Failure here must not change an already obtained verdict.
    """
    from catboost import CatBoostError, Pool
    import numpy as np

    try:
        names = policy["meta_features"]
        if (policy.get("model_family") != "catboost" or
                len(names) != len(_FEATURE_GROUP) or set(names) != set(_FEATURE_GROUP) or
                list(model.classes_) != [0, 1]):
            raise ValueError("Unrecognized decision schema")
        data = np.asarray(projected_features, dtype=float)
        if data.shape != (len(names),) or not np.isfinite(data).all():
            raise ValueError("Invalid decision vector")
        # Pool is built from the same ordered data as the pinned decide().
        pool = Pool(data.reshape(1, -1))
        shap = np.asarray(model.get_feature_importance(
            pool, type="ShapValues", thread_count=1, verbose=False), dtype=float)
        raw = np.asarray(model.predict(pool, prediction_type="RawFormulaVal", thread_count=1), dtype=float)
        if shap.shape != (1, len(names) + 1) or raw.shape != (1,) or not np.isfinite(shap).all():
            raise ValueError("Unexpected SHAP shape")
        by_feature = dict(zip(names, map(float, shap[0, :-1])))
        result = {"status": "AVAILABLE", "method": DECISION_SHAP_METHOD,
                  "base_raw": float(shap[0, -1]), "raw_score": float(raw[0]),
                  "groups": {group: math.fsum(by_feature[name] for name in members)
                             for group, members in GROUP_FEATURES.items()},
                  "unknown_below": float(policy["unknown_below"]), "matched_at": float(policy["matched_at"])}
        if not valid_decision_explanation(result):
            raise ValueError("SHAP does not reconstruct raw prediction")
        return result
    except (CatBoostError, ArithmeticError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        return {"status": "UNAVAILABLE", "reason": "BIR_DECISION_EXPLANATION_FAILED"}
