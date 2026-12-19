"""Extract bounded, untrusted brand evidence from one HTML document.

No links, logos or JSON-LD URLs are fetched by this parser. Website-provided
claims are not evidence that a domain belongs to a brand in the frozen BKB.
"""

from __future__ import annotations

import json
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from .web import WebSafetyError, validate_https_url

_MAX_JSONLD_SCRIPTS = 4
_MAX_JSONLD_SCRIPT_CHARS = 64 * 1024
_MAX_STRUCTURED_NODES = 64
_MAX_EVIDENCE = 48


class _MetadataParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.in_title = False
        self.h1_parts: list[str] = []
        self.in_h1 = False
        self.site_names: list[tuple[str, str]] = []
        self.descriptions: list[tuple[str, str]] = []
        self.logo_urls: list[tuple[str, str]] = []
        self.canonical_urls: list[str] = []
        self.jsonld_scripts: list[str] = []
        self.in_jsonld = False
        self._script_parts: list[str] = []
        self._script_length = 0

    def handle_starttag(self, tag: str, attrs):
        data = {key.lower(): value for key, value in attrs if key and value is not None}
        if tag == "title":
            self.in_title = True
        elif tag == "h1" and not self.h1_parts:
            self.in_h1 = True
        elif tag == "meta":
            key = (data.get("property") or data.get("name") or "").lower()
            content = (data.get("content") or "").strip()
            if content and key in {"og:site_name", "application-name", "twitter:site"}:
                self.site_names.append((content[:160], "meta:" + key))
            elif content and key in {"description", "og:description", "twitter:description"}:
                self.descriptions.append((content[:600], "meta:" + key))
            if content and key in {"og:image", "twitter:image"}:
                self.logo_urls.append((content, "meta:" + key))
        elif tag == "link":
            rel = (data.get("rel") or "").lower().split()
            if "icon" in rel and data.get("href"):
                self.logo_urls.append((data["href"], "link:icon"))
            if "canonical" in rel and data.get("href"):
                self.canonical_urls.append(data["href"])
        elif tag == "img":
            alt = (data.get("alt") or "").lower()
            if "logo" in alt and data.get("src"):
                self.logo_urls.append((data["src"], "img:logo_alt"))
        elif tag == "script" and (data.get("type") or "").lower().split(";")[0].strip() == "application/ld+json":
            self.in_jsonld = len(self.jsonld_scripts) < _MAX_JSONLD_SCRIPTS
            self._script_parts = []
            self._script_length = 0

    def handle_endtag(self, tag: str):
        if tag == "title":
            self.in_title = False
        elif tag == "h1":
            self.in_h1 = False
        elif tag == "script" and self.in_jsonld:
            if self._script_length <= _MAX_JSONLD_SCRIPT_CHARS:
                self.jsonld_scripts.append("".join(self._script_parts))
            self.in_jsonld = False
            self._script_parts = []

    def handle_data(self, value: str):
        if self.in_title and sum(map(len, self.title_parts)) < 300:
            self.title_parts.append(value[:300])
        if self.in_h1 and sum(map(len, self.h1_parts)) < 300:
            self.h1_parts.append(value[:300])
        if self.in_jsonld:
            remaining = _MAX_JSONLD_SCRIPT_CHARS + 1 - self._script_length
            if remaining > 0:
                part = value[:remaining]
                self._script_parts.append(part)
                self._script_length += len(part)


def _text(value, limit: int = 240) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _safe_url(raw: str, source_url: str) -> str | None:
    try:
        return validate_https_url(urljoin(source_url, raw))
    except (WebSafetyError, ValueError):
        return None


def _organization_nodes(scripts: list[str]):
    """Visit only bounded top-level / @graph JSON-LD nodes, never remote context."""
    visited = 0
    for script in scripts:
        try:
            document = json.loads(script)
        except (ValueError, RecursionError):
            continue
        pending = [document]
        while pending and visited < _MAX_STRUCTURED_NODES:
            item = pending.pop()
            visited += 1
            if isinstance(item, list):
                pending.extend(reversed(item[:_MAX_STRUCTURED_NODES]))
                continue
            if not isinstance(item, dict):
                continue
            graph = item.get("@graph")
            if isinstance(graph, list):
                pending.extend(reversed(graph[:_MAX_STRUCTURED_NODES]))
            kinds = item.get("@type", [])
            kinds = [kinds] if isinstance(kinds, str) else kinds
            if not isinstance(kinds, list):
                continue
            valid = [kind.split("/")[-1] for kind in kinds if isinstance(kind, str)]
            if any(kind in {"Brand", "Corporation", "LocalBusiness", "Organization", "NGO"} or kind.endswith("Organization") for kind in valid):
                yield item, valid[0] if valid else "Organization"


def extract_site_hints(html_bytes: bytes, source_url: str) -> dict:
    parser = _MetadataParser()
    parser.feed(html_bytes.decode("utf-8", "replace"))
    title = _text(" ".join(parser.title_parts), 240)
    h1 = _text(" ".join(parser.h1_parts), 160)
    names = list(parser.site_names)
    descriptions = list(parser.descriptions)
    logos = list(parser.logo_urls)
    social: list[tuple[str, str]] = []
    industries: list[tuple[str, str]] = []
    organization_types: list[str] = []

    for node, kind in _organization_nodes(parser.jsonld_scripts):
        if len(organization_types) < 4 and kind not in organization_types:
            organization_types.append(kind)
        if _text(node.get("name"), 160):
            names.append((_text(node["name"], 160), "jsonld:organization.name"))
        if _text(node.get("alternateName"), 160):
            names.append((_text(node["alternateName"], 160), "jsonld:organization.alternateName"))
        if _text(node.get("description"), 600):
            descriptions.append((_text(node["description"], 600), "jsonld:organization.description"))
        if _text(node.get("industry"), 160):
            industries.append((_text(node["industry"], 160), "jsonld:organization.industry"))
        logo = node.get("logo")
        if isinstance(logo, dict):
            logo = logo.get("contentUrl") or logo.get("url")
        if isinstance(logo, str):
            logos.append((logo, "jsonld:organization.logo"))
        same_as = node.get("sameAs", [])
        for item in ([same_as] if isinstance(same_as, str) else same_as if isinstance(same_as, list) else []):
            if isinstance(item, str):
                social.append((item, "jsonld:organization.sameAs"))

    if title:
        names.append((_text(title.split(" | ")[0].split(" - ")[0], 160), "html:title"))
    if h1:
        names.append((h1, "html:h1"))

    evidence: list[dict] = []
    seen_evidence: set[tuple[str, str]] = set()

    def add_evidence(field: str, value: str, origin: str) -> None:
        if not value or len(evidence) >= _MAX_EVIDENCE:
            return
        key = (field, value.casefold())
        if key not in seen_evidence:
            seen_evidence.add(key)
            evidence.append({"field": field, "value": value, "source": origin, "source_url": source_url, "independent": False})

    for kind in organization_types[:4]:
        add_evidence("organization_type_hint", kind, "jsonld:organization.@type")

    name_hints: list[str] = []
    for raw, origin in names:
        value = _text(raw.lstrip("@").strip(), 160)
        if value and value.casefold() not in [name.casefold() for name in name_hints] and len(name_hints) < 8:
            name_hints.append(value)
            add_evidence("name", value, origin)

    description = ""
    for raw, origin in descriptions[:4]:
        value = _text(raw, 600)
        if value:
            if not description:
                description = value
            add_evidence("description", value, origin)

    industry = ""
    for raw, origin in industries[:4]:
        value = _text(raw, 160)
        if value:
            if not industry:
                industry = value
            add_evidence("industry_hint", value, origin)

    logo_urls: list[str] = []
    for raw, origin in logos:
        address = _safe_url(raw, source_url)
        if address and address not in logo_urls and len(logo_urls) < 10:
            logo_urls.append(address)
            add_evidence("logo_url_hint", address, origin)

    canonical = None
    source_host = urlsplit(source_url).hostname or ""
    comparable_host = source_host[4:] if source_host.startswith("www.") else source_host
    for raw in parser.canonical_urls:
        address = _safe_url(raw, source_url)
        if address:
            host = urlsplit(address).hostname or ""
            if host == comparable_host or host == "www." + comparable_host:
                canonical = address
                add_evidence("canonical_url_hint", address, "link:canonical")
                break

    social_urls: list[str] = []
    for raw, origin in social:
        address = _safe_url(raw, source_url)
        if address and address not in social_urls and len(social_urls) < 8:
            social_urls.append(address)
            add_evidence("social_url_hint", address, origin)

    return {
        "title": title,
        "h1": h1,
        "name_hints": name_hints,
        "description": description,
        "industry_hint": industry,
        "organization_type_hints": organization_types[:4],
        "canonical_url_hint": canonical,
        "social_url_hints": social_urls,
        "logo_url_hints": logo_urls,
        "logo_verified": False,
        "hint_trust": "UNTRUSTED_WEBSITE_CLAIM",
        "field_evidence": evidence,
    }
