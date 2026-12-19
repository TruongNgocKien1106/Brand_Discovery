"""Explicit review-to-updater draft requests; this module NEVER writes BKB.

Reviewing, preparing or exporting a draft does not establish website ownership,
brand identity or activation authority. The separately owned updater is absent;
this bounded JSON handoff is deliberately *not* a receiver-specific command.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from .catalog import BrandCatalog
from .review_queue import APPROVED, PendingBrandReviews
from .web import validate_https_url

HANDOFF_RELATIVE_DIR = Path("output/bkb_change_requests")
_SCHEMA = "1.0"
_MAX_REQUEST_BYTES = 16 * 1024
_NAME_LIMIT = 160
_ID_PATTERN = re.compile(r"^review-[a-f0-9]{20}$")
_QID_PATTERN = re.compile(r"^Q[1-9][0-9]*$")
_SHA = re.compile(r"^[a-f0-9]{64}$")
_ALLOWED_KINDS = frozenset({"BRAND", "ORGANIZATION", "PRODUCT", "SERVICE", "SOFTWARE", "OTHER"})
_ALLOWED_ACTIONS = frozenset({"CREATE_BRAND", "LINK_EXISTING"})


def _text(value: object, limit: int, label: str, *, required: bool = False) -> str:
    if not isinstance(value, str) or len(value) > limit * 4 or any(ord(c) < 32 for c in value):
        raise ValueError("HANDOFF_INVALID_" + label)
    clean = " ".join(value.split())
    if len(clean) > limit or (required and not clean):
        raise ValueError("HANDOFF_INVALID_" + label)
    return clean


def _digest(obj: dict) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False,
                                      separators=(",", ":")).encode("utf-8")).hexdigest()


class BkbHandoffDrafts:
    """Bounded, output-only draft export. Never imports updater or changes BKB."""

    def __init__(self, queue: PendingBrandReviews):
        self.queue = queue
        self.root = queue.root
        self.output = self.root / "output"
        self.directory = self.root / HANDOFF_RELATIVE_DIR
        self.bkb_csv = self.root / "Input_BIR/BKB/brands_summary.csv"

    def _guard(self) -> None:
        if not self.output.exists() or not self.output.is_dir() or self.output.is_symlink():
            raise ValueError("HANDOFF_OUTPUT_NOT_TRUSTED")
        if self.output.resolve() != self.output or self.directory.is_symlink():
            raise ValueError("HANDOFF_OUTPUT_REDIRECT_DENIED")
        if self.directory.exists() and (not self.directory.is_dir()
                                        or self.directory.resolve() != self.directory):
            raise ValueError("HANDOFF_OUTPUT_REDIRECT_DENIED")

    def _path(self, candidate_id: str) -> Path:
        if not _ID_PATTERN.fullmatch(candidate_id or ""):
            raise ValueError("HANDOFF_INVALID_CANDIDATE_ID")
        self._guard()
        target = self.directory / (candidate_id + ".json")
        if target.is_symlink():
            raise ValueError("HANDOFF_OUTPUT_REDIRECT_DENIED")
        return target

    def existing(self, candidate_id: str) -> dict | None:
        path = self._path(candidate_id)
        if not path.exists():
            return None
        with path.open("rb") as stream:
            raw = stream.read(_MAX_REQUEST_BYTES + 1)
        if len(raw) > _MAX_REQUEST_BYTES:
            raise ValueError("HANDOFF_REQUEST_TOO_LARGE")
        try:
            result = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError("HANDOFF_REQUEST_CORRUPT") from exc
        if not isinstance(result, dict) or result.get("candidate_id") != candidate_id or result.get("schema_version") != _SCHEMA:
            raise ValueError("HANDOFF_REQUEST_CORRUPT")
        return result

    def preview(self, candidate_id: str, fields: dict[str, str]) -> dict:
        """Recompute a preview from verified local inputs and a frozen BKB snapshot."""
        self._path(candidate_id)
        queue = self.queue.load()
        entry = next((item for item in queue["candidates"]
                      if item["candidate_id"] == candidate_id), None)
        if entry is None:
            raise ValueError("HANDOFF_CANDIDATE_NOT_FOUND")
        if entry["review_status"] != APPROVED or entry.get("identity_verified") or entry.get("ready_for_staging"):
            raise ValueError("HANDOFF_REQUIRES_APPROVED_UNVERIFIED_REVIEW")
        decision = entry.get("decision") or {}
        if decision.get("action") != "APPROVE" or not decision.get("note"):
            raise ValueError("HANDOFF_REVIEW_DECISION_MISSING")
        if fields.get("ack") != "yes":
            raise ValueError("HANDOFF_UNVERIFIED_ACK_REQUIRED")
        if fields.get("action") not in _ALLOWED_ACTIONS:
            raise ValueError("HANDOFF_INVALID_ACTION")
        action = fields["action"]
        name = _text(fields.get("name", ""), _NAME_LIMIT, "NAME", required=True)
        kind = fields.get("kind", "")
        if kind not in _ALLOWED_KINDS:
            raise ValueError("HANDOFF_INVALID_ENTITY_KIND")
        url = validate_https_url(_text(fields.get("website", ""), 512, "WEBSITE", required=True))
        qid = _text(fields.get("qid", ""), 32, "QID") or None
        if qid is not None and not _QID_PATTERN.fullmatch(qid):
            raise ValueError("HANDOFF_INVALID_QID")
        logo = _text(fields.get("logo", ""), 512, "LOGO")
        if logo:
            logo = validate_https_url(logo)
        note = _text(fields.get("note", ""), 500, "REASON", required=True)
        aliases_raw = fields.get("aliases", "")
        if not isinstance(aliases_raw, str) or len(aliases_raw) > 800:
            raise ValueError("HANDOFF_INVALID_ALIASES")
        aliases = []
        for raw in aliases_raw.split(","):
            if raw.strip():
                alias = _text(raw, 80, "ALIAS", required=True)
                if alias.casefold() not in {s.casefold() for s in aliases}:
                    aliases.append(alias)
        if len(aliases) > 8:
            raise ValueError("HANDOFF_TOO_MANY_ALIASES")
        target_id = _text(fields.get("brand_id", ""), 90, "BRAND_ID")
        if action == "CREATE_BRAND" and target_id:
            raise ValueError("HANDOFF_NEW_BRAND_MUST_NOT_CLAIM_ID")
        if action == "LINK_EXISTING" and not target_id:
            raise ValueError("HANDOFF_LINK_REQUIRES_BRAND_ID")
        if not self.bkb_csv.is_file() or self.bkb_csv.is_symlink():
            raise ValueError("HANDOFF_BKB_SNAPSHOT_MISSING")
        catalog = BrandCatalog(self.bkb_csv)
        if catalog.snapshot_sha256 != entry.get("bkb_snapshot_sha256"):
            raise ValueError("HANDOFF_STALE_BKB_SNAPSHOT")
        self.queue.assert_current_rank_lookup(entry)
        linked_brand = catalog.get_brand(target_id) if target_id else None
        if target_id and linked_brand is None:
            raise ValueError("HANDOFF_TARGET_BRAND_NOT_IN_BKB")
        if action == "CREATE_BRAND" and qid and catalog.has_brand_id("lookup:" + qid):
            raise ValueError("HANDOFF_QID_ALREADY_IN_BKB_USE_LINK")
        duplicate_candidates = catalog.precheck(url, [name, *aliases])["candidates"]
        # A proposed link is not equivalent to verified brand identity.
        proposal = {
            "action": action,
            "entity_name": name,
            "entity_kind_operator_choice": kind,
            "website_url_operator_claim": url,
            "wikidata_qid_operator_claim": qid,
            "aliases_operator_claim": aliases,
            "logo_url_operator_claim": logo or None,
            "existing_brand_id_for_review": target_id or None,
            "existing_brand_name": linked_brand.name if linked_brand else None,
            "operator_reason": note,
        }
        request = {
            "schema_version": _SCHEMA,
            "candidate_id": candidate_id,
            "state": "DRAFT_PENDING_INDEPENDENT_VERIFICATION",
            "source": {"site_url": entry.get("site_url"), "site_host": entry.get("site_host"),
                       "website_html_sha256": entry.get("website_html_sha256"),
                       "bkb_snapshot_sha256": catalog.snapshot_sha256,
                       "first_seen_at_utc": entry.get("first_seen_at_utc"),
                       "wikidata_primary_qid_hint": entry.get("wikidata_primary_qid_hint"),
                       "wikidata_p856_url_hints": entry.get("wikidata_p856_url_hints", [])[:5],
                       "description_from_page_untrusted": entry.get("description_hint"),
                       "search_status": entry.get("search_status"),
                       "review_visual_assets_unverified": entry.get("visual_assets", {}),
                       **({"website_text_evidence_unverified": entry["website_evidence"]}
                          if entry.get("website_evidence") else {}),
                       "risk_flags": entry.get("risk_flags", [])[:8],
                       "last_seen_at_utc": entry.get("last_seen_at_utc"),
                       "review_status": entry.get("review_status"),
                       "review_note": decision.get("note"),
                       "reviewed_at_utc": decision.get("decided_at_utc"),
                       "reviewer_identity": "LOCAL_OPERATOR_NOT_AUTHENTICATED"},
            "proposal": proposal,
            "checks": {"bkb_snapshot_matched": True,
                       "referenced_existing_brand_found": linked_brand is not None,
                       "possible_duplicates": duplicate_candidates,
                       "q_id_is_not_identity_verification": True},
            "controls": {"identity_verified": False, "ready_for_staging": False,
                         "bkb_mutated": False, "publication_authorized": False,
                         "requires_external_verification": True,
                         "receiver_integrated": False,
                         "operator_acknowledged_unverified_data": True},
        }
        preview_hash = _digest(request)
        return {"preview_sha256": preview_hash, "request": request,
                "file": str(HANDOFF_RELATIVE_DIR / (candidate_id + ".json")).replace("\\", "/")}

    def export(self, candidate_id: str, fields: dict[str, str], expected_sha256: str) -> dict:
        if not _SHA.fullmatch(expected_sha256 or ""):
            raise ValueError("HANDOFF_INVALID_PREVIEW_HASH")
        preview = self.preview(candidate_id, fields)
        if preview["preview_sha256"] != expected_sha256:
            raise ValueError("HANDOFF_PREVIEW_STALE")
        path = self._path(candidate_id)
        old = self.existing(candidate_id)
        if old is not None:
            if _digest(old) != expected_sha256:
                raise ValueError("HANDOFF_ALREADY_EXPORTED_DIFFERENT_PROPOSAL")
            return {"status": "ALREADY_EXPORTED", "path": preview["file"],
                    "preview_sha256": expected_sha256, "bkb_mutated": False}
        body = (json.dumps(preview["request"], ensure_ascii=False,
                           sort_keys=True, indent=2) + "\n").encode("utf-8")
        if len(body) > _MAX_REQUEST_BYTES:
            raise ValueError("HANDOFF_REQUEST_TOO_LARGE")
        self.directory.mkdir(parents=True, exist_ok=True)
        self._guard()
        # Exclusive creation prevents overwriting an earlier operator request.
        # A partial write is removed, but no BKB file is ever opened for writing.
        created = False
        try:
            with open(path, "xb") as stream:
                created = True
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
        except Exception:
            if created:
                path.unlink(missing_ok=True)
            raise
        return {"status": "EXPORTED_UNVERIFIED_DRAFT", "path": preview["file"],
                "preview_sha256": expected_sha256, "bkb_mutated": False}
