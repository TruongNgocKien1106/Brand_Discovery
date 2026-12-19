"""Evidence-only online lookup when an actual BIR decision is UNKNOWN.

Fixed official APIs are queried with strict budgets. Search results and
Wikidata statements are independent of the inspected page, but are NOT
proof of domain ownership or permission to update the read-only BKB.
"""

from __future__ import annotations

import json
import math
import re
from urllib.parse import urlencode, urlsplit

from .metrics import elapsed_ms, start_ns
from .entity_resolution import BkbRelationIndex, resolve_entities
from .web import WebFetchError, WebSafetyError, validate_https_url

_WIKIDATA = "https://www.wikidata.org/w/api.php"
_BRAVE = "https://api.search.brave.com/res/v1/web/search"
_QID = re.compile(r"Q[1-9][0-9]{0,11}\Z")


def _clean_text(value: object, maximum: int = 200) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:maximum]


def _official_host(url: object) -> str:
    """Normalize only domain claims; never make a request to a claimed URL."""
    if not isinstance(url, str) or len(url) > 512:
        return ""
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return ""
        if parsed.username or parsed.password or parsed.port not in (None, 80, 443):
            return ""
        host = parsed.hostname.encode("idna").decode("ascii").lower()
        if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host):
            return ""
        return host.removeprefix("www.")
    except (UnicodeError, ValueError):
        return ""


def _wikidata_official_websites(entity: dict) -> list[str]:
    claims = entity.get("claims", {})
    statements = claims.get("P856", []) if isinstance(claims, dict) else []
    result = []
    for item in statements[:8] if isinstance(statements, list) else []:
        if not isinstance(item, dict) or item.get("rank") == "deprecated":
            continue
        snak = item.get("mainsnak", {})
        if not isinstance(snak, dict) or snak.get("snaktype", "value") != "value":
            continue
        datavalue = snak.get("datavalue")
        value = datavalue.get("value") if isinstance(datavalue, dict) else None
        if _official_host(value) and value not in result:
            result.append(value)
    return result[:3]


def _safe_error(exc: Exception) -> str:
    code = str(exc)
    if re.fullmatch(r"[A-Z][A-Z0-9_]{2,79}", code):
        return code
    return "SEARCH_API_ERROR"


def _provider_error(provider: str, exc: Exception, *, entity_id: str | None = None) -> dict:
    entry = {"provider": provider, "error": _safe_error(exc)}
    if entity_id is not None:
        entry["entity_id"] = entity_id
    wait = getattr(exc, "retry_after_seconds", None)
    if isinstance(wait, (int, float)) and math.isfinite(wait) and 0 <= wait <= 3600:
        entry["retry_after_seconds"] = round(float(wait), 3)
    return entry


class UnknownBrandSearch:
    """Small, on-demand search adapter. The network transport is injectable."""

    def __init__(self, *, catalog, api_fetcher, brave_api_key: str | None = None,
                 p856_cache=None, relation_index: BkbRelationIndex | None = None):
        self.catalog = catalog
        self.api_fetcher = api_fetcher
        self.brave_api_key = brave_api_key or None
        self.p856_cache = p856_cache
        self.relation_index = relation_index

    def _get_json(self, url: str, *, token: str | None = None) -> dict:
        payload = self.api_fetcher.fetch_search_api(url, token=token)
        try:
            data = json.loads(payload)
        except (UnicodeError, ValueError, TypeError) as exc:
            raise WebFetchError("SEARCH_API_INVALID_JSON") from exc
        if not isinstance(data, dict) or "error" in data:
            raise WebFetchError("SEARCH_API_INVALID_RESPONSE")
        return data

    def search(self, *, website_url: str, name_hints: list[str]) -> dict:
        """Resolve Wikidata QIDs first, then use Brave for missing domain evidence.

        The two providers only yield provisional evidence. No web result is
        fetched, no untrusted URL is used as an API endpoint, and no BKB writes
        or verified-identity decisions occur here.
        """
        start = start_ns()
        target_host = urlsplit(validate_https_url(website_url)).hostname or ""
        input_host = target_host.removeprefix("www.")
        domain_name = input_host.split(".")[0]
        queries: list[str] = []
        for hint in [*name_hints[:1], domain_name]:
            name = _clean_text(hint, 80)
            if len(name) >= 2 and name.casefold() not in {q.casefold() for q in queries}:
                queries.append(name)
        queries = queries[:2]
        if not queries:
            return {"status": "NOT_VERIFIED", "reason": "SEARCH_NAME_NOT_AVAILABLE",
                    "identity_verified": False, "total_ms": elapsed_ms(start)}

        qids: list[str] = []
        labels: dict[str, dict] = {}
        errors: list[dict] = []
        provider_status = {"wikidata": "NOT_RUN", "wikidata_details": "NOT_RUN",
                           "brave": "NOT_CONFIGURED"}
        wikidata_succeeded = False
        search_errors = 0
        for name in queries:
            params = {"action": "wbsearchentities", "search": name, "language": "en",
                      "type": "item", "limit": "5", "format": "json"}
            try:
                data = self._get_json(_WIKIDATA + "?" + urlencode(params))
                found = data.get("search")
                if not isinstance(found, list):
                    raise WebFetchError("SEARCH_API_INVALID_RESPONSE")
                wikidata_succeeded = True
                for hit in found[:5]:
                    if not isinstance(hit, dict):
                        continue
                    entity_id = hit.get("id")
                    if not isinstance(entity_id, str) or not _QID.fullmatch(entity_id):
                        continue
                    if entity_id not in labels and len(qids) < 6:
                        qids.append(entity_id)
                        labels[entity_id] = {"label": _clean_text(hit.get("label")),
                                             "description": _clean_text(hit.get("description"), 300)}
            except (WebFetchError, WebSafetyError, ValueError, OSError) as exc:
                errors.append(_provider_error("wikidata", exc))
                search_errors += 1
                if str(exc) in {"SEARCH_API_HTTP_429", "SEARCH_API_HTTP_503",
                                "SEARCH_API_RATE_LIMIT_COOLDOWN"}:
                    break  # Transport handles at most one retry and the cooldown.
        provider_status["wikidata"] = ("PARTIAL" if search_errors and wikidata_succeeded else
                                        "SEARCHED" if wikidata_succeeded else "ERROR")

        # wbgetentities(props=claims) downloads all claims and exceeded the
        # 512-KiB JSON safety cap on real Mozilla/Python entities. Fetch ONLY
        # property P856 through wbgetclaims for at most six QIDs, one at a time.
        # Keep the 512-KiB cap and independent errors for each entity.
        details: dict[str, list[str]] = {}
        detail_sources: dict[str, str] = {}
        cache_hits = 0
        details_errors = 0
        wikidata_throttled = False
        if qids:
            for entity_id in qids:
                cached = self.p856_cache.read(entity_id) if self.p856_cache else None
                if cached is not None:
                    details[entity_id] = cached
                    detail_sources[entity_id] = "CACHE_HIT"
                    cache_hits += 1
                    continue
                if wikidata_throttled:
                    continue  # Cached QIDs remain usable; never issue another request.
                params = {"action": "wbgetclaims", "entity": entity_id,
                          "property": "P856", "format": "json"}
                try:
                    value = self._get_json(_WIKIDATA + "?" + urlencode(params)).get("claims")
                    if not isinstance(value, dict) or not isinstance(value.get("P856", []), list):
                        raise WebFetchError("SEARCH_API_INVALID_RESPONSE")
                    urls = _wikidata_official_websites({"claims": value})
                    details[entity_id] = urls
                    detail_sources[entity_id] = "FETCHED"
                    if self.p856_cache:
                        self.p856_cache.write(entity_id, urls)
                except (WebFetchError, WebSafetyError, ValueError, OSError) as exc:
                    details_errors += 1
                    errors.append(_provider_error("wikidata_details", exc, entity_id=entity_id))
                    if str(exc) in {"SEARCH_API_HTTP_429", "SEARCH_API_HTTP_503",
                                    "SEARCH_API_RATE_LIMIT_COOLDOWN"}:
                        wikidata_throttled = True
            provider_status["wikidata_details"] = ("PARTIAL" if details_errors or
                                                   len(details) != len(qids) else "COMPLETE")

        entities: list[dict] = []
        for entity_id in qids:
            official_urls = details.get(entity_id, [])
            match = any(_official_host(url) == input_host for url in official_urls)
            brand_id = "lookup:" + entity_id
            entities.append({
                "wikidata_id": entity_id,
                "label": labels[entity_id]["label"],
                "description": labels[entity_id]["description"],
                "entity_url": "https://www.wikidata.org/wiki/" + entity_id,
                "official_website_claims": official_urls,
                "official_domain_matches_input": match,
                "domain_evidence_type": ("WIKIDATA_P856_CLAIM_UNVERIFIED" if match
                                         else "NO_MATCHING_P856_CLAIM"),
                "details_status": detail_sources.get(entity_id, "NOT_VERIFIED"),
                "bkb_brand_id_candidate": brand_id if self.catalog.has_brand_id(brand_id) else None,
                "source_independent_of_input_page": True,
                "identity_verified": False,
            })
        # Distinguish a homepage P856 from a license/document on the same
        # hostname. No extra Wikidata calls are needed for entity resolution.
        resolution = resolve_entities(website_url, name_hints, entities,
                                      self.relation_index)
        matching_qids = [entry["wikidata_id"] for entry in entities
                         if entry["official_domain_matches_input"]]
        direct_qids = [entry["wikidata_id"] for entry in entities
                       if entry.get("website_path_relation") in
                       {"EXACT_PATH", "SITE_ROOT", "CLAIMED_SECTION"} and
                       entry.get("entity_role_hint") not in
                       {"LICENSE_OR_LEGAL_RESOURCE", "WEBSITE_RESOURCE"}]

        web_results: list[dict] = []
        fallback_reason = "NOT_CONFIGURED"
        if self.brave_api_key:
            if direct_qids:
                provider_status["brave"] = "SKIPPED_P856_MATCH"
                fallback_reason = "WIKIDATA_P856_MATCH"
            else:
                fallback_reason = ("WIKIDATA_INCOMPLETE" if errors else
                                   "NO_MATCHING_WIKIDATA_P856")
                # Never append the untrusted input hostname. Searching for the
                # submitted hostname would bias results towards a lookalike site.
                search_name = queries[0].replace('"', "").strip()
                params = {"q": '"' + search_name + '" official website',
                          "count": "5", "safesearch": "strict"}
                try:
                    response = self._get_json(_BRAVE + "?" + urlencode(params),
                                              token=self.brave_api_key)
                    web = response.get("web", {})
                    hits = web.get("results", []) if isinstance(web, dict) else []
                    if not isinstance(hits, list):
                        raise WebFetchError("SEARCH_API_INVALID_RESPONSE")
                    for hit in hits[:5]:
                        if not isinstance(hit, dict):
                            continue
                        uri = hit.get("url")
                        if not isinstance(uri, str) or len(uri) > 512:
                            continue
                        try:
                            safe_uri = validate_https_url(uri)
                        except WebSafetyError:
                            continue
                        host = (urlsplit(safe_uri).hostname or "").removeprefix("www.")
                        web_results.append({
                            "title": _clean_text(hit.get("title")),
                            "url": safe_uri,
                            "description": _clean_text(hit.get("description"), 350),
                            "host_matches_input": host == input_host,
                            "source": "brave_search_index",
                            "evidence_type": "SEARCH_LISTING_ONLY_UNVERIFIED",
                            "identity_verified": False,
                        })
                    provider_status["brave"] = "SEARCHED"
                except (WebFetchError, WebSafetyError, ValueError, OSError) as exc:
                    provider_status["brave"] = "ERROR"
                    errors.append(_provider_error("brave", exc))
        worked = wikidata_succeeded or provider_status["brave"] == "SEARCHED"
        # PARTIAL must be visible and fail the current LiveURLs search gate.
        # Empty successful search is not an error and never means new brand.
        status = ("NOT_VERIFIED" if not worked else
                  "PARTIAL" if errors else "SEARCHED")
        return {
            "status": status,
            "trigger": "BIR_UNKNOWN", "queries": queries,
            "provider_status": provider_status,
            "entities": entities, "entity_resolution": resolution,
            "web_results": web_results,
            "web_fallback_reason": fallback_reason,
            "domain_evidence": {
                "status": ("WIKIDATA_P856_CLAIM_ONLY" if direct_qids
                           else "SAME_HOST_OTHER_PATH_ONLY" if matching_qids
                           else "NO_INDEPENDENT_DOMAIN_MATCH"),
                "matching_wikidata_qids": matching_qids,
                "direct_site_candidate_qids": direct_qids,
                "input_host": input_host,
                "brave_results_are_official_proof": False,
                "identity_verified": False,
            },
            "errors": errors[:6], "error_count": len(errors),
            "p856_cache_hits": cache_hits,
            "identity_verified": False, "total_ms": elapsed_ms(start),
        }
