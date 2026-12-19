"""Human-review queue for provisional brands; never a BKB update or verification gate.

All candidate data is untrusted. Explicit CLI decisions change only the queue
artifact under output/; they cannot authorize staging or BKB publication.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .web import validate_https_url
from .review_assets import ReviewAssetStore

QUEUE_RELATIVE_PATH = Path("output/pending_brand_reviews.json")
SCHEMA_VERSION = "1.0"
MAX_QUEUE_BYTES = 4 * 1024 * 1024
MAX_CANDIDATES = 1000
PENDING = "PENDING_REVIEW"
APPROVED = "APPROVED_FOR_FURTHER_VERIFICATION"
REJECTED = "REJECTED_BY_OPERATOR"
_STATUSES = {PENDING, APPROVED, REJECTED}
_ID = re.compile(r"^review-[a-f0-9]{20}$")
_QID = re.compile(r"^Q[1-9][0-9]*$")


def _clean(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _candidate(result: dict) -> dict | None:
    """Only unmatched, fetched profiles enter human review. Never infer a new brand."""
    if result.get("precheck", {}).get("status") != "NOT_FOUND":
        return None
    discovery = result.get("discovery") or {}
    profile = discovery.get("candidate_profile")
    if discovery.get("status") != "EVIDENCE_COLLECTED_NEEDS_INDEPENDENT_VERIFICATION" or not isinstance(profile, dict):
        return None
    if result.get("recognition", {}).get("identity_verified") or result.get("handoff", {}).get("ready_for_staging"):
        raise ValueError("REVIEW_CANDIDATE_UNEXPECTED_VERIFIED_OR_STAGED")
    url = validate_https_url(result.get("retrieved_url") or "")
    host = urlsplit(url).hostname
    if not host:
        raise ValueError("REVIEW_CANDIDATE_INVALID_HOST")
    candidate_id = "review-" + hashlib.sha256(host.lower().encode("utf-8")).hexdigest()[:20]
    search = result.get("online_search") or {}
    resolution = search.get("entity_resolution") or {}
    qid = resolution.get("primary_entity_qid")
    if not isinstance(qid, str) or not _QID.fullmatch(qid):
        qid = None
    entities = search.get("entities") or []
    primary = next((item for item in entities if isinstance(item, dict)
                    and item.get("wikidata_id") == qid), {}) if qid else {}
    claims = primary.get("official_website_claims") or []
    if not isinstance(claims, list):
        claims = []
    names = profile.get("name_hint")
    rank_lookup = result.get("review_rank_lookup")
    if not isinstance(rank_lookup, dict) or rank_lookup.get("classification_reason") != "BIR_RANK_LOOKUP_OUTSIDE_BKB":
        rank_lookup = {}
    # Only the explicit, revalidated live proposal supplies this compact record.
    lookup_hint = rank_lookup.get("lookup_primary") or {}
    if not isinstance(lookup_hint, dict):
        raise ValueError("REVIEW_RANK_LOOKUP_INVALID")
    name_hint = _clean(lookup_hint.get("label") or names, 160) or host
    return {
        "candidate_id": candidate_id,
        "site_host": host.lower(),
        "site_url": url,
        "name_hint": name_hint,
        "description_hint": _clean(profile.get("description_hint"), 500),
        "entity_role_hint": _clean(resolution.get("primary_entity_role_hint"), 60),
        "logo_url_hints": [u[:512] for u in ((profile.get("logo_url_hints") or [])
                           if isinstance(profile.get("logo_url_hints"), list) else [])[:6]
                           if isinstance(u, str) and u.startswith("https://")],
        "website_html_sha256": _clean(result.get("website_html_sha256"), 64),
        "bkb_snapshot_sha256": _clean((result.get("reference_bkb") or {}).get("csv_sha256"), 64),
        "observed_at_utc": _clean(result.get("retrieved_at_utc"), 48),
        "wikidata_primary_qid_hint": qid,
        "wikidata_primary_label_hint": _clean(primary.get("label"), 160),
        "wikidata_p856_url_hints": [u for u in claims[:5]
                                      if isinstance(u, str) and len(u) <= 512],
        "search_status": _clean(search.get("status"), 40) or "NOT_CONFIGURED",
        "verification_state": "UNVERIFIED_NEEDS_INDEPENDENT_REVIEW",
        "identity_verified": False,
        "ready_for_staging": False,
        "risk_flags": ["BKB_NOT_FOUND_DOES_NOT_PROVE_NEW_BRAND",
                       "PAGE_AND_SEARCH_CLAIMS_DO_NOT_PROVE_OWNERSHIP"],
        **({key: rank_lookup[key] for key in ("classification_reason", "lookup_primary", "website_evidence")
            if key in rank_lookup} if rank_lookup.get("classification_reason") == "BIR_RANK_LOOKUP_OUTSIDE_BKB" else {}),
    }


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class PendingBrandReviews:
    """A project-output-only queue; no connections to staging or BKB writers."""

    def __init__(self, project_root: Path):
        self.root = project_root.resolve()
        self.directory = self.root / "output"
        self.path = self.root / QUEUE_RELATIVE_PATH

    def _guard(self) -> None:
        if self.directory.is_symlink() or self.path.is_symlink():
            raise ValueError("REVIEW_QUEUE_OUTPUT_REDIRECT_DENIED")
        if self.directory.resolve() != self.directory or self.path.resolve() != self.path:
            raise ValueError("REVIEW_QUEUE_OUTPUT_REDIRECT_DENIED")
        if self.directory.exists() and not self.directory.is_dir():
            raise ValueError("REVIEW_QUEUE_OUTPUT_NOT_DIRECTORY")

    def load(self) -> dict:
        self._guard()
        if not self.path.exists():
            return {"schema_version": SCHEMA_VERSION, "candidates": []}
        with self.path.open("rb") as stream:
            data = stream.read(MAX_QUEUE_BYTES + 1)
        if len(data) > MAX_QUEUE_BYTES:
            raise ValueError("REVIEW_QUEUE_TOO_LARGE")
        try:
            queue = json.loads(data)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError("REVIEW_QUEUE_CORRUPT") from exc
        if (not isinstance(queue, dict) or queue.get("schema_version") != SCHEMA_VERSION
                or not isinstance(queue.get("candidates"), list)
                or len(queue["candidates"]) > MAX_CANDIDATES):
            raise ValueError("REVIEW_QUEUE_SCHEMA_INVALID")
        seen = set()
        for entry in queue["candidates"]:
            if (not isinstance(entry, dict) or not isinstance(entry.get("candidate_id"), str)
                    or not _ID.fullmatch(entry["candidate_id"])
                    or entry["candidate_id"] in seen
                    or entry.get("review_status") not in _STATUSES):
                raise ValueError("REVIEW_QUEUE_ENTRY_INVALID")
            seen.add(entry["candidate_id"])
        return queue

    def _write(self, queue: dict) -> None:
        self._guard()
        self.directory.mkdir(parents=True, exist_ok=True)
        payload = (json.dumps(queue, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
        if len(payload) > MAX_QUEUE_BYTES:
            raise ValueError("REVIEW_QUEUE_TOO_LARGE")
        name = None
        try:
            fd, name = tempfile.mkstemp(prefix=".pending-reviews-", suffix=".tmp", dir=self.directory)
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            self._guard()
            os.replace(name, self.path)
        finally:
            if name and os.path.exists(name):
                os.unlink(name)

    @staticmethod
    def summary(queue: dict, *, added: int = 0, refreshed: int = 0) -> dict:
        entries = queue["candidates"]
        return {"path": str(QUEUE_RELATIVE_PATH).replace("\\", "/"),
                "total": len(entries), "pending": sum(x["review_status"] == PENDING for x in entries),
                "approved": sum(x["review_status"] == APPROVED for x in entries),
                "rejected": sum(x["review_status"] == REJECTED for x in entries),
                "added": added, "refreshed": refreshed,
                "bkb_mutated": False, "auto_publish": False}

    def collect(self, report: dict, *, evidence_buffer=None, decision: tuple[str, str] | None = None) -> dict:
        # An explicit live decision can save the new candidate and decision in
        # one queue write; ordinary collection still creates pending entries.
        if decision is not None:
            if isinstance(report.get("entries"), list):
                raise ValueError("REVIEW_DECISION_SINGLE_RESULT_REQUIRED")
            decision = (decision[0], self._decision_note(*decision))
        queue = self.load()
        assets = ReviewAssetStore(self.root) if evidence_buffer is not None else None
        items = report.get("entries") if isinstance(report.get("entries"), list) else None
        results = [item.get("result") for item in items if item.get("status") == "FETCHED"] if items is not None else [report]
        existing = {item["candidate_id"]: item for item in queue["candidates"]}
        added, refreshed = 0, 0
        for result in results:
            if not isinstance(result, dict):
                continue
            candidate = _candidate(result)
            if candidate is None:
                continue
            key = candidate["candidate_id"]
            previous = existing.get(key)
            if decision is not None and previous is not None:
                raise ValueError("REVIEW_DECISION_ALREADY_RECORDED")
            if previous is None:
                if len(queue["candidates"]) >= MAX_CANDIDATES:
                    raise ValueError("REVIEW_QUEUE_FULL")
                entry = {**candidate, "review_status": PENDING,
                         "first_seen_at_utc": candidate["observed_at_utc"],
                         "last_seen_at_utc": candidate["observed_at_utc"],
                         "observations": 1, "decision": None}
                queue["candidates"].append(entry)
                existing[key] = entry
                added += 1
            else:
                # Repeated discovery cannot overwrite any prior human decision.
                if previous["review_status"] == PENDING:
                    previous.update(candidate)
                previous["last_seen_at_utc"] = candidate["observed_at_utc"]
                previous["observations"] = min(1000000, int(previous.get("observations", 1)) + 1)
                refreshed += 1
            if assets is not None:
                captured = evidence_buffer.take(result.get("retrieved_url", ""))
                # Never replace evidence after a human decision was recorded.
                if captured and existing[key]["review_status"] == PENDING:
                    visual_assets = assets.store(key, captured)
                    if visual_assets:
                        existing[key]["visual_assets"] = {
                            **(existing[key].get("visual_assets") or {}), **visual_assets}
            if decision is not None:
                self._record_decision(existing[key], *decision)
            result["review_queue"] = {"candidate_id": key,
                                      "review_status": existing[key]["review_status"],
                                      "bkb_mutated": False}
        if decision is not None and added != 1:
            raise ValueError("LIVE_REVIEW_NOT_CREATED")
        queue["candidates"].sort(key=lambda item: item["candidate_id"])
        if added or refreshed or not self.path.exists():
            self._write(queue)
        return self.summary(queue, added=added, refreshed=refreshed)

    def propose_sample(self, sample_id: str) -> dict:
        """Opt a BIR-backed BKB-unmatched sample into human review, never into BKB.

        The server reloads the evidence and current BKB rather than trusting a
        browser-supplied status. A missing BKB match is only a proposal hint.
        """
        from .catalog import BrandCatalog
        from .review_samples import ReviewSampleStore
        from .live_review import observed_bkb_status, assert_rank_lookup_review_current, RANK_LOOKUP_OUTSIDE

        if not isinstance(sample_id, str) or not re.fullmatch(r"sample-[0-9a-f]{20}", sample_id):
            raise ValueError("REVIEW_SAMPLE_ID_INVALID")
        sample = next((item for item in ReviewSampleStore(self.root).load()["samples"]
                       if item["candidate_id"] == sample_id), None)
        if sample is None or sample.get("sample_only") is not True:
            raise ValueError("REVIEW_SAMPLE_NOT_FOUND")
        if (observed_bkb_status(sample) != "NOT_FOUND"
                or sample.get("bkb_candidates") or sample.get("identity_verified") is not False
                or sample.get("ready_for_staging") is not False):
            raise ValueError("REVIEW_SAMPLE_NOT_ELIGIBLE")
        url = validate_https_url(sample.get("site_url") or "")
        host = (urlsplit(url).hostname or "").lower()
        if not host or host != sample.get("site_host"):
            raise ValueError("REVIEW_SAMPLE_HOST_MISMATCH")
        html_sha = sample.get("website_html_sha256")
        if not isinstance(html_sha, str) or not re.fullmatch(r"[a-f0-9]{64}", html_sha):
            raise ValueError("REVIEW_SAMPLE_EVIDENCE_MISSING")
        catalog = BrandCatalog(self.root / "Input_BIR/BKB/brands_summary.csv")
        if sample.get("bkb_snapshot_sha256") != catalog.snapshot_sha256:
            raise ValueError("REVIEW_SAMPLE_BKB_SNAPSHOT_CHANGED")
        assert_rank_lookup_review_current(sample, catalog)
        lookup_hint = sample.get("lookup_primary") if sample.get("classification_reason") == RANK_LOOKUP_OUTSIDE else None
        hints = [v for v in (sample.get("name_hint"), sample.get("seed_label"))
                 if isinstance(v, str) and v.strip()]
        if catalog.precheck(url, hints)["status"] != "NOT_FOUND":
            raise ValueError("REVIEW_SAMPLE_BKB_CANDIDATE_EXISTS")
        review_id = "review-" + hashlib.sha256(host.encode("utf-8")).hexdigest()[:20]
        queue = self.load()
        def canonical_host(value: str) -> str:
            host_value = value.lower().rstrip(".")
            return host_value[4:] if host_value.startswith("www.") else host_value

        old = next((entry for entry in queue["candidates"]
                    if canonical_host(str(entry.get("site_host", ""))) == canonical_host(host)), None)
        if old is not None:
            return {"candidate_id": old["candidate_id"], "review_status": old["review_status"],
                    "already_proposed": True, "bkb_mutated": False}
        if len(queue["candidates"]) >= MAX_CANDIDATES:
            raise ValueError("REVIEW_QUEUE_FULL")

        # Read validated, immutable evidence before writing a review entry.
        assets = ReviewAssetStore(self.root)
        visual = sample.get("visual_assets")
        if not isinstance(visual, dict):
            raise ValueError("REVIEW_SAMPLE_ASSET_METADATA_INVALID")
        raw: dict = {}
        for kind in ("logo", "screenshot"):
            record = visual.get(kind)
            if isinstance(record, dict) and record.get("sha256"):
                raw[kind] = assets.read(sample_id, kind, record["sha256"])
                if kind == "logo":
                    raw["logo_source_url"] = record.get("source_url_hint")
        observed = _clean(sample.get("observed_at_utc"), 48) or _utc_now()
        entry = {
            "candidate_id": review_id, "source_sample_id": sample_id,
            "site_host": host, "site_url": url,
            "name_hint": _clean((lookup_hint or {}).get("label") or sample.get("seed_label") or sample.get("name_hint"), 160) or host,
            "description_hint": _clean(sample.get("description_hint"), 500),
            "entity_role_hint": _clean(sample.get("entity_role_hint"), 60),
            "logo_url_hints": ([raw["logo_source_url"]] if isinstance(raw.get("logo_source_url"), str)
                               and raw["logo_source_url"].startswith("https://") else []),
            "website_html_sha256": html_sha,
            "bkb_snapshot_sha256": catalog.snapshot_sha256,
            "bkb_status": "NOT_FOUND", "bkb_candidates": [],
            "observed_at_utc": observed, "first_seen_at_utc": observed,
            "last_seen_at_utc": observed, "observations": 1,
            "wikidata_primary_qid_hint": (lookup_hint or {}).get("qid"),
            "wikidata_primary_label_hint": (lookup_hint or {}).get("label", ""),
            "wikidata_p856_url_hints": [lookup_hint["p856"]] if lookup_hint else [],
            "search_status": sample["search_status"],
            **({"lookup_primary": lookup_hint, "website_evidence": sample.get("website_evidence", {})} if lookup_hint else {}),
            "bir": sample.get("bir"), "recognition_contract": sample.get("recognition_contract"),
            "classification_reason": sample.get("classification_reason"),
            "verification_state": "UNVERIFIED_NEEDS_INDEPENDENT_REVIEW",
            "identity_verified": False, "ready_for_staging": False,
            "risk_flags": ["BKB_NOT_FOUND_DOES_NOT_PROVE_NEW_BRAND",
                           "SAMPLE_WEBPAGE_CLAIMS_DO_NOT_PROVE_OWNERSHIP"],
            "review_status": PENDING, "decision": None,
        }
        if raw:
            # Sample assets remain intact; queue evidence gets its own stable copy.
            saved = assets.store(review_id, raw)
            if saved:
                entry["visual_assets"] = saved
        queue["candidates"].append(entry)
        queue["candidates"].sort(key=lambda item: item["candidate_id"])
        self._write(queue)
        return {"candidate_id": review_id, "review_status": PENDING,
                "already_proposed": False, "bkb_mutated": False}

    def pending(self) -> dict:
        queue = self.load()
        return {"summary": self.summary(queue),
                "candidates": [entry for entry in queue["candidates"]
                               if entry["review_status"] == PENDING]}

    def assert_current_rank_lookup(self, entry: dict) -> None:
        """The saved ranked discovery remains eligible after a dashboard restart."""
        if entry.get("classification_reason") != "BIR_RANK_LOOKUP_OUTSIDE_BKB":
            return
        from .live_review import assert_rank_lookup_review_current
        from .catalog import BrandCatalog
        catalog = BrandCatalog(self.root / "Input_BIR/BKB/brands_summary.csv")
        assert_rank_lookup_review_current(entry, catalog)
        assets = ReviewAssetStore(self.root)
        for kind, record in entry["visual_assets"].items():
            if kind in {"logo", "screenshot"}:
                assets.read(entry["candidate_id"], kind, record["sha256"])

    @staticmethod
    def _decision_note(action: str, note: str) -> str:
        if action not in {"approve", "reject"}:
            raise ValueError("REVIEW_DECISION_INVALID")
        note = _clean(note, 500)
        if not note:
            raise ValueError("REVIEW_DECISION_NOTE_REQUIRED")
        return note

    def _record_decision(self, entry: dict, action: str, note: str) -> str:
        note = self._decision_note(action, note)
        if entry["review_status"] != PENDING:
            raise ValueError("REVIEW_DECISION_ALREADY_RECORDED")
        if action == "approve":
            self.assert_current_rank_lookup(entry)
        status = APPROVED if action == "approve" else REJECTED
        entry["review_status"] = status
        entry["decision"] = {"action": action.upper(), "note": note,
                             "decided_at_utc": _utc_now(),
                             "reviewer_identity": "LOCAL_OPERATOR_NOT_AUTHENTICATED",
                             "grants_bkb_write_authority": False}
        entry["identity_verified"] = False
        entry["ready_for_staging"] = False
        return status

    def decide(self, candidate_id: str, action: str, note: str) -> dict:
        if not _ID.fullmatch(candidate_id or ""):
            raise ValueError("REVIEW_DECISION_INVALID")
        note = self._decision_note(action, note)
        queue = self.load()
        entry = next((x for x in queue["candidates"] if x["candidate_id"] == candidate_id), None)
        if entry is None:
            raise ValueError("REVIEW_CANDIDATE_NOT_FOUND")
        status = self._record_decision(entry, action, note)
        self._write(queue)
        return {"candidate_id": candidate_id, "review_status": status,
                "identity_verified": False, "ready_for_staging": False,
                "bkb_mutated": False, "auto_publish": False}
