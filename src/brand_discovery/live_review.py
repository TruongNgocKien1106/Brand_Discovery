"""One explicit URL inspection for the local dashboard; no automatic review or BKB write."""
from __future__ import annotations

import hashlib
import os
import re
import secrets
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .bir_research import BirResearchModel, _verify_package, _verified_dino_hashes, _dino_fingerprint
from .metrics import start_ns, elapsed_ms
from .recognition import ModelError, _sha256
from .catalog import BrandCatalog, normalized_name
from .entity_resolution import BkbRelationIndex, website_path_relation
from .online_search import UnknownBrandSearch
from .pipeline import inspect_website
from .review_assets import ReviewAssetStore, ReviewEvidenceBuffer
from .review_queue import PendingBrandReviews
from .search_cache import WikidataP856Cache
from .web import PublicHttpsFetcher, validate_https_url


def configured_unknown_search(root: Path, catalog: BrandCatalog, *,
                              fetcher_factory=PublicHttpsFetcher,
                              allow_paid_fallback: bool = True) -> UnknownBrandSearch:
    """Use the same bounded, evidence-only fallback for CLI and dashboard."""
    contact = os.environ.get("BRAND_DISCOVERY_CONTACT", "").strip()
    if contact and (len(contact) > 160 or any(ord(c) < 33 or ord(c) > 126 for c in contact)):
        raise ValueError("SEARCH_CONTACT_INVALID")
    agent = ("BrandDiscoveryResearchBot/0.2 (" + contact + ")" if contact
             else "BrandDiscoveryResearchBot/0.2 (local educational research)")
    api = fetcher_factory(timeout_seconds=8, delay_seconds=0.75 if contact else 6.2,
                          user_agent=agent)
    relations = root / "Input_BIR/BKB/brands.csv"
    return UnknownBrandSearch(catalog=catalog, api_fetcher=api,
                              brave_api_key=os.environ.get("BRAVE_SEARCH_API_KEY") if allow_paid_fallback else None,
                              p856_cache=WikidataP856Cache(root),
                              relation_index=BkbRelationIndex(relations) if relations.is_file() else None)


def host_key(host: str) -> str:
    return host.lower().rstrip(".").removeprefix("www.")


BIR_BKB_CONTRACT = "BIR_BKB_V1"
_BIR_VERDICTS = {"MATCHED", "UNKNOWN", "AMBIGUOUS"}


RANK_LOOKUP_EXISTING = "BIR_RANK_LOOKUP_IN_BKB"
RANK_LOOKUP_OUTSIDE = "BIR_RANK_LOOKUP_OUTSIDE_BKB"
_DIRECT_SITE_PATHS = {"EXACT_PATH", "SITE_ROOT", "CLAIMED_SECTION"}


def _bounded_text(value: object, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _valid_lookup_hint(url: str, hint: object) -> bool:
    if not isinstance(hint, dict):
        return False
    qid = hint.get("qid")
    claim = hint.get("p856")
    return (isinstance(qid, str) and re.fullmatch(r"Q[1-9][0-9]{0,11}", qid) is not None
            and bool(_bounded_text(hint.get("label"), 160))
            and isinstance(claim, str) and website_path_relation(url, [claim]) in _DIRECT_SITE_PATHS
            and "bkb_brand_id" in hint and hint["bkb_brand_id"] in (None, "lookup:" + qid))


def _complete_lookup_hint(result: dict, catalog: BrandCatalog) -> dict | None:
    """A unique, name-supported P856 claim, not verified website ownership."""
    search = result.get("online_search") or {}
    resolution = search.get("entity_resolution") or {}
    if (search.get("status") != "SEARCHED" or search.get("errors") or search.get("error_count")
            or resolution.get("status") != "PRIMARY_CANDIDATE_UNVERIFIED"
            or resolution.get("candidate_count") != 1):
        return None
    qid = resolution.get("primary_entity_qid")
    ranked = [c for c in resolution.get("candidates", []) if c.get("eligible_primary")]
    if len(ranked) != 1 or ranked[0].get("wikidata_id") != qid:
        return None
    entities = [e for e in search.get("entities", []) if e.get("wikidata_id") == qid]
    if len(entities) != 1 or not isinstance(qid, str):
        return None
    entity = entities[0]
    if (entity.get("official_domain_matches_input") is not True
            or entity.get("entity_role_hint") in {"LICENSE_OR_LEGAL_RESOURCE", "WEBSITE_RESOURCE"}):
        return None
    url = result.get("retrieved_url", "")
    # Support literal spacing differences such as Sirius XM / siriusxm;
    # do not treat fuzzy name similarity as identity evidence.
    label = _bounded_text(entity.get("label"), 160)
    compact_label = normalized_name(label).replace(" ", "")
    host_label = normalized_name(host_key(urlsplit(url).hostname or "").split(".")[0]).replace(" ", "")
    if ranked[0].get("name_matches_site_hint") is not True and (not compact_label or compact_label != host_label):
        return None
    claim = next((v for v in entity.get("official_website_claims", [])[:3]
                  if isinstance(v, str) and website_path_relation(url, [v]) in _DIRECT_SITE_PATHS), None)
    brand_id = "lookup:" + qid
    hint = {"qid": qid, "label": label, "p856": claim,
            "bkb_brand_id": brand_id if catalog.has_brand_id(brand_id) else None}
    return hint if _valid_lookup_hint(url, hint) else None


def _has_discovery_evidence(result: dict) -> bool:
    discovery = result.get("discovery") or {}
    visual = (result.get("recognition") or {}).get("visual_capture") or {}
    return (discovery.get("status") == "EVIDENCE_COLLECTED_NEEDS_INDEPENDENT_VERIFICATION"
            and isinstance(discovery.get("candidate_profile"), dict)
            and bool(re.fullmatch(r"[a-f0-9]{64}", result.get("website_html_sha256") or ""))
            and visual.get("status") == "CAPTURED" and not visual.get("ocr_error")
            and not visual.get("render_error")
            and bool(re.fullmatch(r"[a-f0-9]{64}", visual.get("screenshot_sha256") or "")))


def _has_saved_screenshot(row: dict) -> bool:
    assets = row.get("visual_assets")
    screenshot = assets.get("screenshot") if isinstance(assets, dict) else None
    digest = screenshot.get("sha256") if isinstance(screenshot, dict) else None
    return isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest) is not None


def assert_rank_lookup_review_current(row: dict, catalog: BrandCatalog) -> None:
    """Revalidate the new ranked-outside-BKB review at every decision boundary."""
    if row.get("classification_reason") != RANK_LOOKUP_OUTSIDE:
        return
    hint = row.get("lookup_primary")
    if (row.get("bkb_snapshot_sha256") != catalog.snapshot_sha256
            or row.get("search_status") != "SEARCHED"
            or not _valid_lookup_hint(row.get("site_url", ""), hint)
            or hint["bkb_brand_id"] is not None
            or catalog.has_brand_id("lookup:" + hint["qid"])
            or catalog.precheck(row["site_url"], [hint["label"]])["status"] != "NOT_FOUND"
            or not _has_saved_screenshot(row)
            or (row.get("website_evidence") or {}).get("ocr_status") != "CAPTURED"
            or not re.fullmatch(r"[a-f0-9]{64}", row.get("website_html_sha256") or "")):
        raise ValueError("RANK_LOOKUP_REVIEW_EVIDENCE_OR_BKB_CHANGED")


def _website_evidence(hints: dict, rec: dict) -> dict:
    visual = rec.get("visual_capture") or {}
    return {"html_title": _bounded_text(hints.get("title"), 240),
            "html_h1": _bounded_text(hints.get("h1"), 160),
            "ocr_excerpt": _bounded_text(visual.get("ocr_excerpt"), 400),
            "ocr_status": ("ERROR" if visual.get("ocr_error") else
                           "CAPTURED" if visual.get("status") == "CAPTURED" else "UNAVAILABLE")}


def bir_verdict(row: dict) -> str | None:
    """A fetched page or effective research UNKNOWN is not a model verdict."""
    bir = row.get("bir")
    if (row.get("recognition_contract") != BIR_BKB_CONTRACT or
            row.get("sample_status") != "FETCHED" or not isinstance(bir, dict) or
            bir.get("role") != "BIR" or bir.get("research_only") is not True or
            bir.get("status") != "UNKNOWN" or bir.get("error")):
        return None
    decision = bir.get("research_decision")
    if bir.get("feature_mode") == "TEXT_RANKING":
        from .bir_text_model import valid_rank_observation
        return decision if valid_rank_observation(bir) else None
    return decision if isinstance(decision, str) and decision in _BIR_VERDICTS else None


def observed_bkb_status(row: dict) -> str:
    """Consume only BIR-backed results; legacy metadata is never a verdict."""
    verdict = bir_verdict(row)
    candidates = row.get("bkb_candidates")
    if not isinstance(candidates, list):
        return "NOT_CHECKED"
    if verdict == "RANKED" and row.get("classification_reason") in {RANK_LOOKUP_EXISTING, RANK_LOOKUP_OUTSIDE}:
        hint = row.get("lookup_primary")
        precheck = row.get("precheck_candidates")
        if (not _valid_lookup_hint(row.get("site_url", ""), hint)
                or row.get("search_status") != "SEARCHED"
                or row.get("search_resolution") != "PRIMARY_CANDIDATE_UNVERIFIED"
                or row.get("identity_verified") is not False or row.get("ready_for_staging") is not False
                or not isinstance(precheck, list)):
            return "NOT_CHECKED"
        brand_id = hint["bkb_brand_id"]
        if (row.get("classification_reason") == RANK_LOOKUP_EXISTING
                and row.get("bkb_status") == "POSSIBLE_EXISTING" and brand_id
                and len(candidates) == 1 and isinstance(candidates[0], dict) and candidates[0].get("brand_id") == brand_id
                and all(isinstance(c, dict) and c.get("brand_id") == brand_id for c in precheck)):
            return "POSSIBLE_EXISTING"
        if (row.get("classification_reason") == RANK_LOOKUP_OUTSIDE
                and row.get("bkb_status") == "NOT_FOUND" and brand_id is None
                and not candidates and not precheck and row.get("precheck_status") == "NOT_FOUND"
                and _has_saved_screenshot(row)
                and re.fullmatch(r"[a-f0-9]{64}", row.get("website_html_sha256") or "")):
            return "NOT_FOUND"
        return "NOT_CHECKED"
    if (verdict == "RANKED" and row.get("bkb_status") == "POSSIBLE_EXISTING" and
            row.get("classification_reason") == "BIR_RANK_BKB_CORROBORATED" and len(candidates) == 1 and
            isinstance(candidates[0], dict) and candidates[0].get("brand_id") == row["bir"].get("brand_id_hint") and
            row.get("precheck_status") == "POSSIBLE_EXISTING" and
            isinstance(row.get("precheck_candidates"), list) and len(row["precheck_candidates"]) == 1 and
            isinstance(row["precheck_candidates"][0], dict) and
            row["precheck_candidates"][0].get("brand_id") == row["bir"].get("brand_id_hint")):
        return "POSSIBLE_EXISTING"
    if (verdict == "MATCHED" and row.get("bkb_status") == "POSSIBLE_EXISTING" and
            row.get("classification_reason") == "BIR_MATCH_IN_BKB" and len(candidates) == 1 and
            isinstance(candidates[0], dict) and candidates[0].get("brand_id") and
            candidates[0]["brand_id"] == row["bir"].get("brand_id_hint")):
        return "POSSIBLE_EXISTING"
    if ((verdict, row.get("classification_reason")) in {("UNKNOWN", "BIR_UNKNOWN_NO_BKB_CANDIDATE"), ("NO_CANDIDATES", "BIR_RANK_NO_BKB_CANDIDATE")} and row.get("bkb_status") == "NOT_FOUND" and not candidates and
            row.get("precheck_status") == "NOT_FOUND" and row.get("search_status") == "SEARCHED" and
            row.get("search_resolution") != "AMBIGUOUS" and
            row.get("identity_verified") is False and row.get("ready_for_staging") is False):
        return "NOT_FOUND"
    return "NOT_CHECKED"


def classify_bir_bkb(result: dict, catalog: BrandCatalog) -> tuple[str, str, list[dict]]:
    """Shared conservative dashboard classification after actual BIR inference.

    The pinned CatBoost research verdict is separate from verified identity.
    The raw model result and metadata evidence are not rewritten by this policy.
    """
    check = result.get("precheck") or {}
    rec = result.get("recognition") or {}
    outcomes = [m for m in rec.get("models", []) if m.get("role") == "BIR"]
    bir = outcomes[0] if len(outcomes) == 1 else {}
    search = result.get("online_search") or {}
    candidates = check.get("candidates") or []
    decision = bir.get("research_decision")
    text_rank = bir.get("feature_mode") == "TEXT_RANKING"
    if text_rank:
        from .bir_text_model import valid_rank_observation
        valid = valid_rank_observation(bir)
    else:
        valid = decision in _BIR_VERDICTS
    if (bir.get("research_only") is not True or bir.get("status") != "UNKNOWN" or
            not valid or bir.get("error")):
        return "NOT_CHECKED", "BIR_NO_VERDICT", []
    if ((result.get("reference_bkb") or {}).get("csv_sha256") != catalog.snapshot_sha256 or
            bir.get("reference_bkb_sha256", catalog.snapshot_sha256) != catalog.snapshot_sha256):
        return "NOT_CHECKED", "BIR_BKB_SNAPSHOT_MISMATCH", []
    if decision == "AMBIGUOUS" or rec.get("status") == "AMBIGUOUS":
        return "NOT_CHECKED", "BIR_AMBIGUOUS", []
    if rec.get("identity_verified") or (result.get("handoff") or {}).get("ready_for_staging"):
        return "NOT_CHECKED", "BIR_UNEXPECTED_AUTHORITY", []
    if text_rank and decision == "RANKED":
        # Rank one is always relative to the retrieved candidates, not a
        # probability of BKB membership. Require independent precheck agreement.
        brand = catalog.get_brand(bir.get("brand_id_hint") or "")
        if (brand and check.get("status") == "POSSIBLE_EXISTING" and
                not check.get("candidates_truncated") and len(candidates) == 1 and
                candidates[0].get("brand_id") == brand.brand_id):
            sources = list(candidates[0].get("match_sources", []))
            return "POSSIBLE_EXISTING", "BIR_RANK_BKB_CORROBORATED", [{"brand_id": brand.brand_id,
                "name": brand.name, "logo_count": brand.logo_count, "match_sources": [*sources, "bir_ranking_hint"]}]
        if check.get("candidates_truncated") or check.get("status") not in {"NOT_FOUND", "POSSIBLE_EXISTING"}:
            return "NOT_CHECKED", "BIR_BKB_CONFLICT", []
        lookup = _complete_lookup_hint(result, catalog)
        if lookup is None:
            return "NOT_CHECKED", "BIR_RANK_NOT_CORROBORATED", []
        # A relative ranking is not contradictory identity evidence. Check the
        # independent candidate against both the actual QID and name/URL hints.
        brand = catalog.get_brand(lookup["bkb_brand_id"] or "")
        label_check = catalog.precheck(result["retrieved_url"], [lookup["label"]])
        combined = candidates + label_check["candidates"]
        if label_check.get("candidates_truncated") or any(c.get("brand_id") != lookup["bkb_brand_id"] for c in combined):
            return "NOT_CHECKED", "BIR_BKB_CONFLICT", []
        if brand:
            return "POSSIBLE_EXISTING", RANK_LOOKUP_EXISTING, [{"brand_id": brand.brand_id,
                "name": brand.name, "logo_count": brand.logo_count, "match_sources": ["wikidata_p856_domain_hint"]}]
        if check.get("status") != "NOT_FOUND" or combined:
            return "NOT_CHECKED", "BIR_BKB_CONFLICT", []
        if not _has_discovery_evidence(result):
            return "NOT_CHECKED", "BIR_DISCOVERY_INCOMPLETE", []
        return "NOT_FOUND", RANK_LOOKUP_OUTSIDE, []
    # A ranker with no candidates can still yield a business-level NOT_FOUND
    # only after the existing bounded lookup and discovery evidence gates.
    if decision == "MATCHED":
        brand = catalog.get_brand(bir.get("brand_id_hint") or "")
        if not brand:
            return "NOT_CHECKED", "BIR_BRAND_ID_NOT_IN_BKB", []
        if (check.get("candidates_truncated") or
                any(item.get("brand_id") != brand.brand_id for item in candidates)):
            return "NOT_CHECKED", "BIR_BKB_CONFLICT", []
        sources = ["bir_research_hint"]
        for item in candidates:
            sources.extend(source for source in item.get("match_sources", []) if source not in sources)
        return "POSSIBLE_EXISTING", "BIR_MATCH_IN_BKB", [{"brand_id": brand.brand_id,
            "name": brand.name, "logo_count": brand.logo_count, "match_sources": sources}]
    if check.get("status") != "NOT_FOUND" or candidates or check.get("candidates_truncated"):
        return "NOT_CHECKED", "BIR_BKB_CONFLICT", []
    if (search.get("status") != "SEARCHED" or search.get("errors") or
            (search.get("entity_resolution") or {}).get("status") == "AMBIGUOUS"):
        return "NOT_CHECKED", "BIR_LOOKUP_INCOMPLETE", []
    if (result.get("discovery") or {}).get("status") != "EVIDENCE_COLLECTED_NEEDS_INDEPENDENT_VERIFICATION":
        return "NOT_CHECKED", "BIR_DISCOVERY_INCOMPLETE", []
    return "NOT_FOUND", "BIR_RANK_NO_BKB_CANDIDATE" if text_rank else "BIR_UNKNOWN_NO_BKB_CANDIDATE", []


@dataclass
class LiveObservation:
    """Session-local last observation, with only re-encoded raster data exposed."""
    result: dict
    evidence: dict
    row: dict
    images: dict[str, bytes]

    @classmethod
    def from_result(cls, result: dict, evidence: dict, *, catalog: BrandCatalog) -> LiveObservation:
        url = validate_https_url(result["retrieved_url"])
        hints = result.get("site_hints") or {}
        check = result.get("precheck") or {}
        rec = result.get("recognition") or {}
        bir = next((v for v in rec.get("models", []) if v.get("role") == "BIR"), {})
        search = result.get("online_search") or {}
        status, classification_reason, candidates = classify_bir_bkb(result, catalog)
        ident = "live-" + secrets.token_hex(10)
        images = {}
        metadata = {}
        for kind in ("logo", "screenshot"):
            payload = ReviewAssetStore._raster(evidence.get(kind), kind)
            if payload:
                images[kind] = payload
                metadata[kind] = {"sha256": hashlib.sha256(payload).hexdigest()}
        raw_screenshot = evidence.get("screenshot")
        if classification_reason == RANK_LOOKUP_OUTSIDE and (
                "screenshot" not in metadata or not isinstance(raw_screenshot, bytes)
                or hashlib.sha256(raw_screenshot).hexdigest() != (rec.get("visual_capture") or {}).get("screenshot_sha256")):
            status, classification_reason = "NOT_CHECKED", "BIR_DISCOVERY_INCOMPLETE"
        lookup = (_complete_lookup_hint(result, catalog)
                  if classification_reason in {RANK_LOOKUP_EXISTING, RANK_LOOKUP_OUTSIDE} else None)
        row = {"candidate_id": ident, "_source": "live", "_review": None,
               "site_url": url, "site_host": urlsplit(url).hostname or "",
               "name_hint": (hints.get("name_hints") or [urlsplit(url).hostname])[0],
               "description_hint": hints.get("description") or "",
               "entity_role_hint": (hints.get("organization_type_hints") or [""])[0],
               "sample_status": "FETCHED", "bkb_status": status,
               "recognition_contract": BIR_BKB_CONTRACT,
               "classification_reason": classification_reason,
               "identity_verified": False, "ready_for_staging": False,
               "precheck_status": check.get("status", "NOT_CHECKED"),
               "bkb_candidates": candidates,
               "precheck_candidates": check.get("candidates", []),
               "bir": bir, "bir_status": rec.get("status", "UNKNOWN"),
               "bir_reason": rec.get("reason", ""), "search_status": search.get("status", "NOT_CONFIGURED"),
               "search_resolution": (search.get("entity_resolution") or {}).get("status"),
               "observed_at_utc": result.get("retrieved_at_utc"),
               "website_html_sha256": result.get("website_html_sha256"),
               "bkb_snapshot_sha256": (result.get("reference_bkb") or {}).get("csv_sha256"),
               "visual_assets": metadata, "website_evidence": _website_evidence(hints, rec)}
        if lookup is not None:
            row["lookup_primary"] = lookup
        return cls(result, evidence, row, images)

    def assert_eligible(self, root: Path) -> None:
        if (observed_bkb_status(self.row) != "NOT_FOUND" or
                not re.fullmatch(r"[a-f0-9]{64}", self.row.get("website_html_sha256") or "") or
                not re.fullmatch(r"[a-f0-9]{64}", self.row.get("bkb_snapshot_sha256") or "")):
            raise ValueError("LIVE_REVIEW_NOT_ELIGIBLE")
        catalog = BrandCatalog(root / "Input_BIR/BKB/brands_summary.csv")
        if catalog.snapshot_sha256 != self.row["bkb_snapshot_sha256"]:
            raise ValueError("LIVE_REVIEW_BKB_SNAPSHOT_CHANGED")
        assert_rank_lookup_review_current(self.row, catalog)
        if self.row.get("classification_reason") == RANK_LOOKUP_OUTSIDE:
            if (classify_bir_bkb(self.result, catalog)[:2] != ("NOT_FOUND", RANK_LOOKUP_OUTSIDE)
                    or _complete_lookup_hint(self.result, catalog) != self.row.get("lookup_primary")):
                raise ValueError("RANK_LOOKUP_REVIEW_EVIDENCE_CHANGED")
        hints = (self.result.get("site_hints") or {}).get("name_hints", [])
        if catalog.precheck(self.row["site_url"], hints)["status"] != "NOT_FOUND":
            raise ValueError("LIVE_REVIEW_RECOGNIZED_BKB")

    def propose(self, store: PendingBrandReviews, *, decision: tuple[str, str] | None = None) -> str:
        self.assert_eligible(store.root)
        # Match the existing sample/queue display equivalence; do not erase or
        # duplicate the previous manual decision when www differs.
        previous = next((r for r in store.load()["candidates"]
                         if host_key(r.get("site_host", "")) == host_key(self.row["site_host"])), None)
        if previous:
            if decision is not None:
                store.decide(previous["candidate_id"], *decision)
            return previous["candidate_id"]
        buffer = ReviewEvidenceBuffer()
        buffer(self.row["site_url"], logo_bytes=self.evidence.get("logo"),
               logo_source_url=self.evidence.get("logo_source_url"),
               screenshot_bytes=self.evidence.get("screenshot"))
        result = deepcopy(self.result)
        if self.row.get("classification_reason") == RANK_LOOKUP_OUTSIDE:
            result["review_rank_lookup"] = {"classification_reason": RANK_LOOKUP_OUTSIDE,
                "lookup_primary": deepcopy(self.row["lookup_primary"]),
                "website_evidence": deepcopy(self.row["website_evidence"])}
        store.collect(result, evidence_buffer=buffer, decision=decision)
        review = result.get("review_queue") or {}
        if not review.get("candidate_id"):
            raise ValueError("LIVE_REVIEW_NOT_CREATED")
        return review["candidate_id"]


class BirWebsiteRecognizer:
    """Reuse the pinned model, catalog and rate-limited search for a whole run."""

    def __init__(self, root: Path, *, allow_paid_fallback: bool = True):
        self.root = root
        self.catalog = BrandCatalog(root / "Input_BIR/BKB/brands_summary.csv")
        encoder = root / "models/dinov2-small"
        from .bir_text_model import TEXT_DIR, TextResearchModel
        if (root / TEXT_DIR).exists():
            self.model = TextResearchModel(root, self.catalog)
        else:
            self.model = BirResearchModel(root / "models/bir", catalog=self.catalog,
                                          relations_csv=root / "Input_BIR/BKB/brands.csv",
                                          dinov2_dir=encoder if (encoder / "encoder_manifest.json").is_file() else None,
                                          visual_capture=True, project_root=root)
        self.fetcher = PublicHttpsFetcher()
        self.search = configured_unknown_search(root, self.catalog, allow_paid_fallback=allow_paid_fallback)

    def verify_frozen_inputs(self) -> None:
        """Reuse loaded assets only while the pinned disk inputs are unchanged."""
        from .bir_text_model import TEXT_DIR, TextResearchModel
        if isinstance(self.model, TextResearchModel):
            self.model.verify_frozen_inputs()
            return
        if (self.root / TEXT_DIR).exists():
            raise ModelError("BIR_TEXT_SESSION_MODEL_CHANGED_RESTART_REQUIRED")
        _verify_package(self.root / "models/bir")
        components = self.model.decision_policy["bkb_snapshot"]["components"]
        relations = self.root / "Input_BIR/BKB/brands.csv"
        if (_sha256(self.catalog.csv_path) != self.catalog.snapshot_sha256 or
                relations.is_symlink() or bool(getattr(relations, "is_junction", lambda: False)()) or
                _sha256(relations) != components["relations"]["sha256"]):
            raise ModelError("BIR_BKB_SNAPSHOT_DRIFT")
        encoder = self.root / "models/dinov2-small"
        configured = (encoder / "encoder_manifest.json").is_file()
        if configured != self.model.has_dino:
            raise ModelError("BIR_SESSION_ENCODER_CHANGED_RESTART_REQUIRED")
        if configured:
            reference = self.model.bir_modules["visual_reference"]
            fingerprint = _dino_fingerprint(reference, _verified_dino_hashes(encoder, reference))
            if not self.model.embedding_cache or fingerprint != self.model.embedding_cache.encoder_fingerprint:
                raise ModelError("BIR_SESSION_ENCODER_CHANGED_RESTART_REQUIRED")

    def __call__(self, url: str, *, progress=None) -> LiveObservation:
        canonical = validate_https_url(url)
        buffer = ReviewEvidenceBuffer()
        result = inspect_website(canonical, catalog=self.catalog, fetcher=self.fetcher,
                                 models=[self.model], unknown_search=self.search,
                                 evidence_callback=buffer, **({"progress": progress} if progress else {}))
        if progress:
            progress("ASSEMBLE_RESULT")
        return LiveObservation.from_result(result, buffer.take(result["retrieved_url"]), catalog=self.catalog)


class SessionBirRecognizer:
    """Lazy, serial dashboard inference; keep the existing batch/CLI owners."""

    def __init__(self, root: Path):
        self.root = root
        self._runner = None

    def __call__(self, url: str, *, progress=None) -> LiveObservation:
        canonical = validate_https_url(url)
        reused = self._runner is not None
        started = start_ns()
        if progress:
            progress("VERIFY_MODEL_INPUTS" if reused else "LOAD_BIR_MODEL")
        if reused:
            self._runner.verify_frozen_inputs()
        else:
            self._runner = BirWebsiteRecognizer(self.root)
        setup_ms = elapsed_ms(started)
        observation = self._runner(canonical, progress=progress)
        observation.result["dashboard_runtime"] = {
            "model_reused": reused,
            "model_setup_ms": None if reused else setup_ms,
            "input_check_ms": setup_ms if reused else None,
        }
        return observation


def recognize_url(root: Path, url: str, *, progress=None) -> LiveObservation:
    """Load the deployed inference package only on an explicit URL request."""
    canonical = validate_https_url(url)
    return BirWebsiteRecognizer(root)(canonical, progress=progress)
