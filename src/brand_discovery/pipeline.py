"""URL -> conservative BKB recognition -> limited discovery for unmatched sites."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from .catalog import BrandCatalog, normalized_name
from .inspection import extract_site_hints
from .recognition import recognize_logo
from .web import validate_https_url
from .metrics import start_ns, elapsed_ms


def inspect_website(url: str, *, catalog: BrandCatalog, fetcher, models=None,
                    unknown_search=None, evidence_callback=None, progress=None) -> dict:
    case_start = start_ns()
    canonical = validate_https_url(url)
    # The BKB has no verified official-domain mapping. A positive hostname
    # match is only a candidate; we still inspect one page for supporting hints.
    preflight = catalog.precheck(canonical, [])
    if progress:
        progress("FETCH_HTML")
    fetch_start = start_ns()
    response = fetcher.fetch_html(canonical)
    fetch_html_ms = elapsed_ms(fetch_start)
    if progress:
        progress("HTML_BKB_PRECHECK")
    extract_start = start_ns()
    hints = extract_site_hints(response.body, response.url)
    extract_ms = elapsed_ms(extract_start)
    lookup_start = start_ns()
    precheck = catalog.precheck(response.url, hints["name_hints"])
    lookup_ms = elapsed_ms(lookup_start)
    recognize_start = start_ns()
    recognition = recognize_logo(hints, fetcher=fetcher, models=models or [],
                                 page_url=response.url, page_html=response.body,
                                 evidence_callback=evidence_callback,
                                 **({"progress": progress} if progress else {}))
    recognition_ms = elapsed_ms(recognize_start)
    # Visual model output is another untrusted candidate, never a verified brand.
    # Do not start new-brand discovery if a calibrated model points to a BKB ID.
    for outcome in recognition.get("models", []):
        if outcome.get("status") != "MATCHED":
            continue
        brand = catalog.get_brand(outcome.get("brand_id_hint", ""))
        if brand is None:
            continue
        found = next((c for c in precheck["candidates"] if c["brand_id"] == brand.brand_id), None)
        if found is None:
            precheck["candidates"].append({"brand_id": brand.brand_id, "name": brand.name,
                                           "logo_count": brand.logo_count, "match_sources": ["model_hint"]})
        elif "model_hint" not in found["match_sources"]:
            found["match_sources"].append("model_hint")
        precheck["status"] = "POSSIBLE_EXISTING"
        precheck["basis"] = "Website claims and local image-model hints; no independently verified ownership"
    if len(precheck["candidates"]) > 20:
        precheck["candidates_truncated"] = True
    precheck["candidates"] = sorted(precheck["candidates"], key=lambda c: c["brand_id"])[:20]
    # Only the *actual* BIR outcome triggers online search. BIR CatBoost is
    # research-only: its effective recognition.status is UNKNOWN even when its
    # research_decision is MATCHED. The latter must not waste an API lookup.
    online_evidence = None
    if unknown_search is not None:
        configured_bir = any(getattr(model, "role", None) == "BIR" for model in (models or []))
        bir_outcomes = [item for item in recognition.get("models", [])
                        if item.get("role") == "BIR"]
        should_search = any(
            ((outcome.get("research_decision") == "UNKNOWN" or
              (not outcome.get("research_decision") and outcome.get("status") == "UNKNOWN"))
             if outcome.get("research_only") else outcome.get("status") == "UNKNOWN")
            for outcome in bir_outcomes)
        # A text-only ranker has no acceptance/rejection head. Request the
        # existing independent lookup when precheck cannot corroborate rank 1.
        for outcome in bir_outcomes:
            if outcome.get("feature_mode") == "TEXT_RANKING" and outcome.get("research_only") is True:
                from .bir_text_model import valid_rank_observation
                if valid_rank_observation(outcome):
                    ids = [c["brand_id"] for c in precheck["candidates"]]
                    should_search = should_search or not (
                        outcome.get("research_decision") == "RANKED" and
                        precheck["status"] == "POSSIBLE_EXISTING" and not precheck.get("candidates_truncated") and
                        ids == [outcome.get("brand_id_hint")])
        # No usable image gives no BIR decision at all. Treat that as an
        # unresolved BIR input and still provide a bounded search fallback.
        if (configured_bir and not bir_outcomes and
                recognition.get("reason") == "NO_USABLE_IMAGE_FOR_MODEL"):
            should_search = True
        if should_search:
            if progress:
                progress("INDEPENDENT_LOOKUP")
            online_evidence = unknown_search.search(website_url=response.url,
                                                    name_hints=hints["name_hints"])
        else:
            online_evidence = {"status": "NOT_TRIGGERED", "reason": "BIR_NOT_UNKNOWN",
                               "identity_verified": False, "total_ms": 0.0}
    if progress:
        progress("BKB_CLASSIFICATION")
    # Reconcile a Wikidata QID with the *existing* BKB only when both the
    # label and independently claimed official hostname agree. Still a
    # POSSIBLE_EXISTING hint: Wikidata statements are editable and do not
    # prove website ownership.
    if online_evidence is not None and online_evidence.get("status") in {"SEARCHED", "PARTIAL"}:
        for entity in online_evidence.get("entities", []):
            if not entity.get("official_domain_matches_input"):
                continue
            # Same hostname with a different P856 resource path (e.g. a
            # license or legal document) is not a direct site identity.
            if entity.get("website_path_relation") not in {
                    "EXACT_PATH", "SITE_ROOT", "CLAIMED_SECTION"}:
                continue
            if entity.get("entity_role_hint") in {
                    "LICENSE_OR_LEGAL_RESOURCE", "WEBSITE_RESOURCE"}:
                continue
            brand = catalog.get_brand(entity.get("bkb_brand_id_candidate") or "")
            if not brand or normalized_name(entity.get("label", "")) != normalized_name(brand.name):
                continue
            found = next((entry for entry in precheck["candidates"]
                          if entry["brand_id"] == brand.brand_id), None)
            if found is None:
                precheck["candidates"].append({"brand_id": brand.brand_id,
                                               "name": brand.name,
                                               "logo_count": brand.logo_count,
                                               "match_sources": ["wikidata_p856_domain_hint"]})
            elif "wikidata_p856_domain_hint" not in found["match_sources"]:
                found["match_sources"].append("wikidata_p856_domain_hint")
            precheck["status"] = "POSSIBLE_EXISTING"
            precheck["basis"] = ("Website name hints and independent Wikidata QID/P856 claim; "
                                  "website ownership NOT verified")
        precheck["candidates"] = sorted(precheck["candidates"],
                                         key=lambda entry: entry["brand_id"])
        if len(precheck["candidates"]) > 20:
            precheck["candidates_truncated"] = True
            precheck["candidates"] = precheck["candidates"][:20]
    needs_discovery = precheck["status"] == "NOT_FOUND"
    profile = None
    if needs_discovery:
        profile = {
            "name_hint": hints["name_hints"][0] if hints["name_hints"] else None,
            "website_url": response.url,
            "canonical_url_hint": hints["canonical_url_hint"],
            "description_hint": hints["description"] or None,
            "industry_hint": hints["industry_hint"] or None,
            "organization_type_hints": hints["organization_type_hints"],
            "social_url_hints": hints["social_url_hints"],
            "logo_url_hints": hints["logo_url_hints"],
            "field_evidence": hints["field_evidence"],
            "identity_verification": "PENDING_INDEPENDENT_SOURCES",
            "brand_id": None,
        }
    if profile is not None and online_evidence is not None and online_evidence.get("status") != "NOT_TRIGGERED":
        profile["online_search_evidence"] = online_evidence
    return {
        "schema_version": "0.2.0",
        "input_url": canonical,
        "retrieved_url": response.url,
        "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
        "website_html_sha256": hashlib.sha256(response.body).hexdigest(),
        "reference_bkb": {"csv_sha256": catalog.snapshot_sha256, "brand_count": catalog.brand_count},
        "precheck_before_fetch": preflight,
        "recognition": recognition,
        "precheck": precheck,
        "online_search": online_evidence,
        "site_hints": hints,
        "discovery": {
            "status": "NOT_STARTED" if not needs_discovery else "EVIDENCE_COLLECTED_NEEDS_INDEPENDENT_VERIFICATION",
            "reason": "Website claims cannot independently verify brand identity",
            "candidate_profile": profile,
        },
        "handoff": {"status": "INSUFFICIENT_EVIDENCE", "ready_for_staging": False},
        "timings_ms": {"fetch_html_ms": fetch_html_ms,
                       "html_extraction_ms": extract_ms,
                       "bkb_postcheck_ms": lookup_ms,
                       "recognition_ms": recognition_ms,
                       "total_case_ms": elapsed_ms(case_start)},
    }
