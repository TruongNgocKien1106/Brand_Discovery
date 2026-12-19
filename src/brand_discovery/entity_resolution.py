"""Advisory entity resolution from already fetched Wikidata and frozen BKB data.

No new network calls are made here. Matching a P856 hostname does not prove
ownership, and a relation in the BKB does not merge two Wikidata QIDs.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from pathlib import Path
from urllib.parse import urlsplit

from .catalog import normalized_name

_QID = re.compile(r"Q[1-9][0-9]{0,11}\Z")
_ALLOWED_RELATIONS = frozenset({"CORPORATE_LINK", "BRAND_LINK", "HISTORY_LINK",
                                "OPERATED_BY", "SAME_ENTITY", "CONTEXT_LINK"})
_DIRECT_PATH_RELATIONS = frozenset({"EXACT_PATH", "SITE_ROOT", "CLAIMED_SECTION"})
_PATH_PRIORITY = {"EXACT_PATH": 3, "SITE_ROOT": 2, "CLAIMED_SECTION": 1,
                  "HOST_ONLY_OTHER_PATH": 0, "NO_HOST_MATCH": -1}


def _host(url: str) -> str:
    """Check identity of URL hosts, not string suffixes or displayed names."""
    if not isinstance(url, str) or len(url) > 512:
        return ""
    try:
        parsed = urlsplit(url)
        if (parsed.scheme.lower() not in {"https", "http"} or not parsed.hostname or
                parsed.username or parsed.password or parsed.port not in (None, 80, 443)):
            return ""
        host = parsed.hostname.encode("idna").decode("ascii").lower()
        if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host):
            return ""
        return host.removeprefix("www.")
    except (UnicodeError, ValueError):
        return ""


def _path(url: str) -> str:
    """Conservative path comparison: never percent-decode or fetch a claim."""
    value = urlsplit(url).path or "/"
    return value.rstrip("/") or "/"


def website_path_relation(website_url: str, claimed_urls: list[str]) -> str:
    """Separate a home-page P856 from a different resource on the same host."""
    target = _host(website_url)
    if not target:
        return "NO_HOST_MATCH"
    target_path = _path(website_url)
    relations = []
    for url in claimed_urls[:3]:
        if _host(url) != target:
            continue
        claim_path = _path(url)
        if claim_path == target_path:
            relations.append("EXACT_PATH")
        elif claim_path == "/":
            relations.append("SITE_ROOT")
        elif target_path.startswith(claim_path + "/"):
            relations.append("CLAIMED_SECTION")
        else:
            relations.append("HOST_ONLY_OTHER_PATH")
    return max(relations, key=_PATH_PRIORITY.__getitem__) if relations else "NO_HOST_MATCH"


def entity_role_hint(label: str, description: str) -> str:
    """Weak, explicit text heuristic, never an authoritative P31 type claim."""
    text = (label + " " + description).casefold()
    detail = description.casefold()
    if re.search(r"\blicen[sc]e\b", text):
        return "LICENSE_OR_LEGAL_RESOURCE"
    if re.search(r"\b(?:official )?(?:website|web site|webpage)\b", detail):
        return "WEBSITE_RESOURCE"
    if "programming language" in detail:
        return "PROGRAMMING_LANGUAGE"
    if re.search(r"\b(?:web browser|mobile browser|software application)\b", detail):
        return "SOFTWARE_PRODUCT"
    if re.search(r"\b(?:company|corporation|organisation|organization|foundation|business|"
                 r"nonprofit|non-profit|software developer)\b", detail):
        return "ORGANIZATION"
    if re.search(r"\bbrand\b", detail):
        return "BRAND"
    return "UNCLASSIFIED"


class BkbRelationIndex:
    """Read a bounded local BKB relation snapshot; do not infer ownership."""

    def __init__(self, csv_path: Path):
        path = Path(csv_path)
        if path.is_symlink() or bool(getattr(path, "is_junction", lambda: False)()):
            raise ValueError("BKB_RELATIONS_SYMLINK_DENIED")
        if path.stat().st_size > 2 * 1024 * 1024:
            raise ValueError("BKB_RELATIONS_TOO_LARGE")
        raw = path.read_bytes()
        self.snapshot_sha256 = hashlib.sha256(raw).hexdigest()
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), delimiter=";")
        if not {"from_id", "to_id", "to_name", "relation_type", "status"}.issubset(reader.fieldnames or []):
            raise ValueError("BKB_RELATIONS_SCHEMA_INVALID")
        relations: dict[str, list[dict]] = {}
        for number, entry in enumerate(reader):
            if number >= 20000:
                raise ValueError("BKB_RELATIONS_TOO_MANY_ROWS")
            source, target = entry.get("from_id") or "", entry.get("to_id") or ""
            relation = entry.get("relation_type") or ""
            if (not _QID.fullmatch(source) or not _QID.fullmatch(target) or
                    relation not in _ALLOWED_RELATIONS or entry.get("status") != "DONE"):
                continue
            edges = relations.setdefault(source, [])
            if len(edges) < 5:
                edges.append({"related_qid": target,
                              "related_name_hint": " ".join((entry.get("to_name") or "").split())[:100],
                              "relation_type": relation,
                              "source": "FROZEN_BKB_RELATION_HINT",
                              "identity_verified": False})
        self._by_qid = relations

    def for_qid(self, qid: str) -> list[dict]:
        return [dict(item) for item in self._by_qid.get(qid, [])[:3]]


def resolve_entities(website_url: str, name_hints: list[str], entities: list[dict],
                     relation_index: BkbRelationIndex | None = None) -> dict:
    """Rank item identity separately from the possible existing BKB organization.

    Rank from P856 path evidence, a site's name and Wikidata search text.
    Text-based roles and local BKB relations are *hints*, not P31/ownership.
    An exact same-host path is not a verified official-domain binding.
    """
    host = _host(website_url)
    name = normalized_name(name_hints[0]) if name_hints else ""
    host_label = normalized_name(host.split(".")[0]) if host else ""
    ranked = []
    for entity in entities[:6]:
        qid = entity.get("wikidata_id") or ""
        label = entity.get("label") or ""
        description = entity.get("description") or ""
        role = entity_role_hint(label, description)
        relation = website_path_relation(website_url, entity.get("official_website_claims") or [])
        label_key = normalized_name(label)
        matched_name = bool(label_key and (label_key == name or label_key == host_label))
        if not matched_name and host_label and label_key:
            matched_name = label_key.startswith(host_label + " ")
        is_resource = role in {"LICENSE_OR_LEGAL_RESOURCE", "WEBSITE_RESOURCE"}
        direct = relation in _DIRECT_PATH_RELATIONS
        # Do not make a site section, license or search-rank into an owner.
        score = (int(matched_name), _PATH_PRIORITY[relation],
                 int(role in {"ORGANIZATION", "BRAND", "PROGRAMMING_LANGUAGE"}))
        candidate = {
            "wikidata_id": qid,
            "label": label,
            "role_hint": role,
            "role_source": "WIKIDATA_SEARCH_DESCRIPTION_HEURISTIC",
            "website_path_relation": relation,
            "name_matches_site_hint": matched_name,
            "bkb_brand_id_candidate": entity.get("bkb_brand_id_candidate"),
            "bkb_relation_hints": (relation_index.for_qid(qid) if relation_index else []),
            "eligible_primary": direct and not is_resource,
            "identity_verified": False,
        }
        entity["entity_role_hint"] = role
        entity["entity_role_source"] = candidate["role_source"]
        entity["website_path_relation"] = relation
        entity["bkb_relation_hints"] = candidate["bkb_relation_hints"]
        ranked.append((candidate, score))

    ranked.sort(key=lambda item: (item[0]["eligible_primary"], item[1]), reverse=True)
    eligible = [(c, score) for c, score in ranked if c["eligible_primary"]]
    if not eligible:
        status = "NO_PRIMARY_CANDIDATE"
        primary = None
    elif len(eligible) > 1 and eligible[0][1] == eligible[1][1]:
        status = "AMBIGUOUS"
        primary = None
    else:
        status = "PRIMARY_CANDIDATE_UNVERIFIED"
        primary = eligible[0][0]

    # Never assert entity equivalence when two QIDs share a hostname.
    return {
        "status": status,
        "primary_entity_qid": primary["wikidata_id"] if primary else None,
        "primary_entity_label": primary["label"] if primary else None,
        "primary_entity_role_hint": primary["role_hint"] if primary else None,
        "primary_website_path_relation": primary["website_path_relation"] if primary else None,
        "candidate_count": len(eligible),
        "candidates": [c for c, _ in ranked],
        "relation_source_sha256": relation_index.snapshot_sha256 if relation_index else None,
        "entity_equivalence_inferred": False,
        "identity_verified": False,
    }
