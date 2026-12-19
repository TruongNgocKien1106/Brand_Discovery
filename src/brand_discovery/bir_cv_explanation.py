"""Additive explanations for the actual outer-fold ranker and decision models."""
from __future__ import annotations

import math

# Mixed retrieval, rank, relation and cross-source interactions remain combined.
GROUPS = ("url", "html", "ocr", "combined")
_DIRECT = {
    "url": {"url_phrase", "url_domain_exact", "official_host_match", "url_support"},
    "html": {"token_overlap", "structured_token_overlap", "html_phrase", "structured_phrase",
             "linked_domain_matches", "html_support"},
    "ocr": {"logo_similarity", "logo_candidate", "logo_support", "logo_scored",
            "ocr_support", "ocr_coverage", "dinov2_similarity", "competing_ocr_support",
            "competing_logo_support"},
    "combined": {"candidate_rank", "retrieval_score", "legacy_retrieval_score", "legacy_score_missing",
                 "extended_retrieval_score", "extended_score_missing", "char_similarity", "is_legacy_anchor",
                 "matched_variant_is_alias", "source_agreement", "rank1_score", "rank2_score", "rank_margin",
                 "retrieval_candidate_count", "retrieval_rank", "support_count", "url_html_joint",
                 "url_html_uncorroborated", "url_html_corroborated", "official_host_uncorroborated",
                 "rank1_relative", "rank2_relative", "rank_margin_relative", "bkb_corporate_link_text",
                 "bkb_history_link_text", "bkb_brand_link_text", "bkb_operated_by_text",
                 "bkb_context_link_text", "bkb_unverified_text", "bkb_same_entity_claim_text"},
}
_BY_FEATURE = {name: group for group, names in _DIRECT.items() for name in names}
_RELATIONS = {name for name in _DIRECT["combined"] if name.startswith("bkb_")}
RANK_SCHEMA = frozenset({"candidate_rank", "retrieval_score", "legacy_retrieval_score", "legacy_score_missing",
    "extended_retrieval_score", "extended_score_missing", "token_overlap", "structured_token_overlap", "html_phrase",
    "structured_phrase", "url_phrase", "char_similarity", "url_domain_exact", "linked_domain_matches", "is_legacy_anchor",
    "matched_variant_is_alias", "logo_similarity", "logo_candidate", "logo_support", "ocr_support", "ocr_coverage",
    "html_support", "url_support", "source_agreement"} | _RELATIONS)
_BASE_META = {"rank1_score", "rank2_score", "rank_margin", "retrieval_candidate_count", "retrieval_rank",
    "logo_similarity", "logo_scored", "dinov2_similarity", "official_host_match", "url_support", "html_support",
    "ocr_support", "logo_support", "support_count", "ocr_coverage", "source_agreement"} | _RELATIONS
META_SCHEMAS = (frozenset(_BASE_META), frozenset(_BASE_META | {"url_html_joint", "url_html_uncorroborated",
    "url_html_corroborated", "competing_ocr_support", "competing_logo_support", "official_host_uncorroborated"}),
    frozenset((_BASE_META - {"rank1_score", "rank2_score", "rank_margin"}) |
              {"rank1_relative", "rank2_relative", "rank_margin_relative"}))


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _close(a, b):
    return math.isclose(a, b, abs_tol=1e-6, rel_tol=1e-7)


def _group(values):
    if not values or not set(values) <= set(_BY_FEATURE):
        raise ValueError("BIR_EVAL_EXPLANATION_FEATURE_SCHEMA")
    return {group: math.fsum(v for name, v in values.items() if _BY_FEATURE[name] == group)
            for group in GROUPS}


def validate_additive(record):
    if not isinstance(record, dict) or record.get("method") not in {"CATBOOST_SHAP", "LINEAR_CENTERED_LOGIT"}:
        raise ValueError("BIR_EVAL_EXPLANATION_METHOD")
    values = record.get("features")
    groups = record.get("groups")
    if (not isinstance(values, dict) or not isinstance(groups, dict) or set(groups) != set(GROUPS)
            or not all(_number(v) for v in [record.get("base_raw"), record.get("raw_score"),
                                             *values.values(), *groups.values()])):
        raise ValueError("BIR_EVAL_EXPLANATION_VALUES")
    inputs = record.get("input_values")
    if "input_values" in record and (not isinstance(inputs, dict) or set(inputs) != set(values)
                                     or not all(_number(v) for v in inputs.values())):
        raise ValueError("BIR_EVAL_EXPLANATION_INPUT_VALUES")
    excerpts = record.get("source_excerpts")
    if "source_excerpts" in record and (not isinstance(excerpts, dict) or not set(excerpts) <= {"url", "html", "ocr"}
                                       or any(not isinstance(v, str) or len(v) > 240 for v in excerpts.values())):
        raise ValueError("BIR_EVAL_EXPLANATION_SOURCE_EXCERPTS")
    expected = _group(values)
    if (any(not _close(groups[k], expected[k]) for k in GROUPS) or
            not _close(math.fsum([record["base_raw"], *groups.values()]), record["raw_score"])):
        raise ValueError("BIR_EVAL_EXPLANATION_ADDITIVITY")


def additive(model, names, vector, *, family="catboost"):
    """Raw rank/logit contributions; linear baseline is the fitted scaler mean."""
    import numpy as np
    names = list(names)
    data = np.asarray(vector, dtype=float).reshape(1, -1)
    if len(set(names)) != len(names) or data.shape[1] != len(names) or not np.isfinite(data).all():
        raise ValueError("BIR_EVAL_EXPLANATION_INPUT")
    if family == "catboost":
        from catboost import CatBoostRanker, Pool
        # Ranker was fitted with named features; decision models use positional features.
        if len(model.feature_names_) != len(names):
            raise ValueError("BIR_EVAL_EXPLANATION_MODEL_SCHEMA")
        pool = Pool(data, feature_names=list(model.feature_names_))
        shap = np.asarray(model.get_feature_importance(pool, type="ShapValues", thread_count=1), dtype=float)
        raw = np.asarray(model.predict(pool, thread_count=1) if isinstance(model, CatBoostRanker)
                         else model.predict(pool, prediction_type="RawFormulaVal", thread_count=1), dtype=float)
        if shap.shape != (1, len(names) + 1) or raw.shape != (1,):
            raise ValueError("BIR_EVAL_EXPLANATION_SHAPE")
        values, base, score = shap[0, :-1], shap[0, -1], raw[0]
        method = "CATBOOST_SHAP"
    elif family == "logistic":
        scaler, linear = model.named_steps["standardscaler"], model.named_steps["logisticregression"]
        if list(linear.classes_) != [0, 1] or linear.coef_.shape != (1, len(names)):
            raise ValueError("BIR_EVAL_EXPLANATION_MODEL_SCHEMA")
        values = scaler.transform(data)[0] * linear.coef_[0]
        base = linear.intercept_[0]
        score = model.decision_function(data)[0]
        method = "LINEAR_CENTERED_LOGIT"
    else:
        raise ValueError("BIR_EVAL_EXPLANATION_METHOD")
    values = dict(zip(names, map(float, values)))
    record = dict(method=method, base_raw=float(base), raw_score=float(score), features=values, groups=_group(values))
    validate_additive(record)
    return record


def _sigmoid(value):
    return 1 / (1 + math.exp(-value)) if value >= 0 else math.exp(value) / (1 + math.exp(value))


def calibrated_score(raw, calibration):
    if not _number(raw) or not isinstance(calibration, dict):
        raise ValueError("BIR_EVAL_EXPLANATION_CALIBRATION")
    probability = _sigmoid(raw)
    if calibration.get("method") == "identity":
        return probability
    if calibration.get("method") == "sigmoid" and all(_number(calibration.get(k)) for k in ("slope", "intercept")):
        p = min(1 - 1e-6, max(1e-6, probability))
        return _sigmoid(calibration["slope"] * math.log(p / (1 - p)) + calibration["intercept"])
    raise ValueError("BIR_EVAL_EXPLANATION_CALIBRATION")


def explain_outer(cv, decision, ranker, classifier, policy, row, prediction):
    """Explain exactly the winner and policy inputs of this held-out prediction."""
    features, scores, order = decision.observation(ranker, row, cv._ranking)
    if not order:
        explanation = {"status": "NO_CANDIDATES"}
    else:
        winner = order[0]
        if row["candidate_ids"][winner] != prediction["predicted_brand_id"]:
            raise ValueError("BIR_EVAL_EXPLANATION_WINNER")
        ranking = additive(ranker, cv.multimodal.FEATURE_NAMES, row["features"][winner])
        if not _close(ranking["raw_score"], scores[winner]):
            raise ValueError("BIR_EVAL_EXPLANATION_RANK_SCORE")
        if policy.get("meta_feature_set") == "rank_scale_v1" and len(features) == len(decision.META_FEATURES):
            features = tuple(features) + decision.relative_rank_features(scores, order)
        projected = decision._policy_features(features, policy)
        names = policy["meta_features"]
        family = policy["model_family"]
        if family == "two_gate_logistic":
            parts = {}
            for key, submodel in (("known", classifier.known), ("correct_given_known", classifier.correct)):
                record = additive(submodel, names, projected, family="logistic")
                record["calibration"] = policy["gate_calibrations"][key]
                record["score"] = calibrated_score(record["raw_score"], record["calibration"])
                parts[key] = record
            low = policy["gate_a_known_below"]
        else:
            record = additive(classifier, names, projected, family=family)
            record["calibration"] = policy.get("probability_calibration") or {"method": "identity"}
            record["score"] = calibrated_score(record["raw_score"], record["calibration"])
            parts = {"decision": record}
            low = policy["unknown_below"]
        explanation = {"status": "AVAILABLE", "ranking": ranking, "decision_parts": parts,
                       "unknown_below": float(low), "matched_at": float(policy["matched_at"])}
    validate_prediction_explanation(prediction, explanation)
    return explanation


def validate_prediction_explanation(prediction, explanation, *, text_only=False):
    if text_only:
        from .bir_text_model import RANK_NAMES
        rank_schema = frozenset(RANK_NAMES)
    else:
        rank_schema, meta_schemas = RANK_SCHEMA, META_SCHEMAS
    if not isinstance(explanation, dict):
        raise ValueError("BIR_EVAL_EXPLANATION_MISSING")
    top = prediction["top5_candidates"]
    if explanation.get("status") == "NO_CANDIDATES":
        if top or (text_only and (prediction["status"] != "NO_CANDIDATES" or set(explanation) != {"status"} or "decision_signal" in prediction)) or (not text_only and (prediction["status"] != "UNKNOWN" or prediction["decision_signal"] != 0)):
            raise ValueError("BIR_EVAL_EXPLANATION_NO_CANDIDATES")
        return
    if explanation.get("status") != "AVAILABLE" or not top:
        raise ValueError("BIR_EVAL_EXPLANATION_MISSING")
    ranking = explanation["ranking"]
    validate_additive(ranking)
    if (ranking["method"] != "CATBOOST_SHAP" or set(ranking["features"]) != rank_schema or top[0]["brand_id"] != prediction["predicted_brand_id"] or
            not _close(ranking["raw_score"], top[0]["score"])):
        raise ValueError("BIR_EVAL_EXPLANATION_RANK_SCORE")
    if text_only:
        if (prediction["status"] != "RANKED" or set(explanation) != {"status", "ranking"}
                or "decision_signal" in prediction):
            raise ValueError("BIR_TEXT_RANK_ONLY_REQUIRED")
        return
    parts = explanation["decision_parts"]
    if set(parts) not in ({"decision"}, {"known", "correct_given_known"}):
        raise ValueError("BIR_EVAL_EXPLANATION_DECISION_SCHEMA")
    for record in parts.values():
        validate_additive(record)
        if frozenset(record["features"]) not in meta_schemas:
            raise ValueError("BIR_EVAL_EXPLANATION_DECISION_SCHEMA")
        if not _number(record.get("score")) or not _close(record["score"], calibrated_score(record["raw_score"], record["calibration"])):
            raise ValueError("BIR_EVAL_EXPLANATION_DECISION_SCORE")
    low, high = explanation["unknown_below"], explanation["matched_at"]
    if not all(_number(x) and 0 <= x <= 1 for x in (low, high)):
        raise ValueError("BIR_EVAL_EXPLANATION_THRESHOLD")
    if "decision" in parts:
        if low > high:
            raise ValueError("BIR_EVAL_EXPLANATION_THRESHOLD")
        score = parts["decision"]["score"]
        status = "MATCHED" if score >= high else "UNKNOWN" if score < low else "AMBIGUOUS"
    else:
        if any(record["method"] != "LINEAR_CENTERED_LOGIT" for record in parts.values()) or set(parts["known"]["features"]) != set(parts["correct_given_known"]["features"]):
            raise ValueError("BIR_EVAL_EXPLANATION_DECISION_SCHEMA")
        known = parts["known"]["score"]
        score = known * parts["correct_given_known"]["score"]
        status = "UNKNOWN" if known < low else "MATCHED" if score >= high else "AMBIGUOUS"
    if not _close(score, prediction["decision_signal"]) or status != prediction["status"]:
        raise ValueError("BIR_EVAL_EXPLANATION_VERDICT")
