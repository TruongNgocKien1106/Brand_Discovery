"""Conservative BKB identity lookup; never infer official domains from names."""

from __future__ import annotations

import csv
import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


def normalized_name(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    value = "".join(c for c in unicodedata.normalize("NFKD", value) if not unicodedata.combining(c))
    return " ".join(re.findall(r"[^\W_]+", value, flags=re.UNICODE))


@dataclass(frozen=True)
class Brand:
    brand_id: str
    name: str
    logo_count: int
    logo_files: tuple[str, ...]


class BrandCatalog:
    def __init__(self, csv_path: Path):
        self.csv_path = Path(csv_path)
        self.snapshot_sha256 = hashlib.sha256(self.csv_path.read_bytes()).hexdigest()
        by_name: dict[str, list[Brand]] = {}
        by_id: dict[str, Brand] = {}
        ids: set[str] = set()
        with self.csv_path.open("r", encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                brand_id = row["brand_id"].strip()
                name = row["name"].strip()
                if not brand_id or not name or brand_id in ids:
                    raise ValueError("BKB_INVALID_BRAND_ID_OR_NAME")
                ids.add(brand_id)
                logos = json.loads(row.get("logo_files") or "[]")
                if not isinstance(logos, list) or any(not isinstance(p, str) for p in logos):
                    raise ValueError("BKB_INVALID_LOGO_REFERENCES")
                brand = Brand(brand_id, name, int(row.get("logo_count") or 0), tuple(logos))
                by_name.setdefault(normalized_name(name), []).append(brand)
                by_id[brand_id] = brand
        self.brand_count = len(ids)
        self._brand_ids = frozenset(ids)
        self._by_name = by_name
        self._by_id = by_id

    def has_brand_id(self, brand_id: str) -> bool:
        """Validate model output against the current frozen BKB snapshot."""
        return brand_id in self._brand_ids

    def get_brand(self, brand_id: str) -> Brand | None:
        """Resolve a model-suggested ID only inside the loaded BKB snapshot."""
        return self._by_id.get(brand_id)

    def precheck(self, website_url: str, name_hints: list[str]) -> dict:
        """Return candidates, not a verified EXISTING decision.

        Both hostname and HTML are controlled by the visited site and cannot
        independently prove identity. A name match is only POSSIBLE_EXISTING.
        """
        hostname = (urlsplit(website_url).hostname or "").casefold()
        labels = [label for label in hostname.split(".") if label not in {"www", "com", "net", "org", "co", "uk", "vn", "io", "app", "dev"}]
        matched: dict[str, dict] = {}
        for value, source in [(label, "domain_label") for label in labels] + [(hint, "page_claim") for hint in name_hints]:
            key = normalized_name(value)
            if not key or len(key) < 3:
                continue
            for brand in self._by_name.get(key, ()):
                entry = matched.setdefault(brand.brand_id, {"brand_id": brand.brand_id, "name": brand.name, "logo_count": brand.logo_count, "match_sources": []})
                if source not in entry["match_sources"]:
                    entry["match_sources"].append(source)
        candidates = sorted(matched.values(), key=lambda row: row["brand_id"])
        return {
            "status": "POSSIBLE_EXISTING" if candidates else "NOT_FOUND",
            "candidates": candidates[:20],
            "candidates_truncated": len(candidates) > 20,
            "basis": "Untrusted URL and webpage name hints; no verified domain-to-brand mapping",
        }
