"""Deterministic entity disambiguation; no network, identity signoff, or BKB writes."""

from __future__ import annotations

import csv
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from brand_discovery.catalog import BrandCatalog
from brand_discovery.entity_resolution import (BkbRelationIndex, resolve_entities,
                                                website_path_relation)
from brand_discovery.online_search import UnknownBrandSearch
from brand_discovery.pipeline import inspect_website
from brand_discovery.web import WebResponse
from brand_discovery.__main__ import format_live_case


class _Api:
    def __init__(self, hits, claims):
        self.hits = hits
        self.claims = claims
        self.calls = []

    def fetch_search_api(self, url, *, token=None):
        self.calls.append((url, token))
        params = parse_qs(urlsplit(url).query)
        if params.get("action") == ["wbsearchentities"]:
            return json.dumps({"search": self.hits}).encode()
        if params.get("action") == ["wbgetclaims"] and params.get("property") == ["P856"]:
            qid = params["entity"][0]
            return json.dumps({"claims": {"P856": [
                {"mainsnak": {"datavalue": {"value": item}}} for item in self.claims.get(qid, [])
            ]}}).encode()
        raise AssertionError("Unexpected API call: " + url)


class _Website:
    def fetch_html(self, url):
        return WebResponse(url, b'<html><meta property="og:site_name" content="Mozilla">'
                            b'<meta property="og:image" content="/logo.png"></html>',
                            "text/html", 200)

    def fetch_image(self, url):
        return WebResponse(url, b"image-fixture", "image/png", 200)


class _BIR:
    role = "BIR"
    visual_capture = False

    def predict_page(self, image_bytes, *, url, html_bytes):
        return {"role": "BIR", "status": "UNKNOWN", "research_only": True,
                "research_decision": "UNKNOWN", "brand_id_hint": "lookup:Q888"}


class EntityResolutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.brand_csv = root / "brands_summary.csv"
        with self.brand_csv.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=["brand_id", "name", "logo_count", "logo_files"])
            writer.writeheader()
            writer.writerow({"brand_id": "lookup:Q169925", "name": "Mozilla Corporation",
                             "logo_count": 5, "logo_files": "[]"})
            writer.writerow({"brand_id": "lookup:Q308915", "name": "Mozilla Public License",
                             "logo_count": 0, "logo_files": "[]"})
        self.catalog = BrandCatalog(self.brand_csv)
        self.relation_csv = root / "brands.csv"
        self.relation_csv.write_text("from_id;from_name;to_id;to_name;relation_type;relation_scope;status\n"
                                     '"Q169925";"Mozilla Corporation";"Q138241";"Mozilla Foundation";"CORPORATE_LINK";"";"DONE"\n'
                                     '"Q169925";"Mozilla Corporation";"Q1";"Unknown";"UNVERIFIED";"";"DONE"\n',
                                     encoding="utf-8")
        self.index = BkbRelationIndex(self.relation_csv)

    def test_mozilla_corporation_and_license_do_not_collapse(self):
        """TestId=TC-UC-004-S07-001: root vs /MPL/ and separate BKB QIDs."""
        hits = [
            {"id": "Q698", "label": "Mozilla Firefox", "description": "free web browser"},
            {"id": "Q169925", "label": "Mozilla Corporation", "description": "American software company"},
            {"id": "Q308915", "label": "Mozilla Public License", "description": "software license"},
            {"id": "Q9661", "label": "Mozilla", "description": "open source software developer"},
        ]
        claims = {"Q698": [], "Q169925": ["https://www.mozilla.org"],
                  "Q308915": ["https://www.mozilla.org/MPL/"],
                  "Q9661": ["https://www.mozilla.org/en-US/"]}
        api = _Api(hits, claims)
        snapshot = hashlib.sha256(self.brand_csv.read_bytes()).hexdigest()
        report = inspect_website(
            "https://www.mozilla.org/en-US/", catalog=self.catalog, fetcher=_Website(),
            models=[_BIR()], unknown_search=UnknownBrandSearch(
                catalog=self.catalog, api_fetcher=api, relation_index=self.index))
        evidence = report["online_search"]
        self.assertEqual(evidence["status"], "SEARCHED")
        self.assertEqual(evidence["entity_resolution"]["primary_entity_qid"], "Q9661")
        self.assertFalse(evidence["entity_resolution"]["entity_equivalence_inferred"])
        by_id = {e["wikidata_id"]: e for e in evidence["entities"]}
        self.assertEqual(by_id["Q9661"]["website_path_relation"], "EXACT_PATH")
        self.assertEqual(by_id["Q169925"]["website_path_relation"], "SITE_ROOT")
        self.assertEqual(by_id["Q308915"]["website_path_relation"], "HOST_ONLY_OTHER_PATH")
        self.assertEqual(by_id["Q308915"]["entity_role_hint"], "LICENSE_OR_LEGAL_RESOURCE")
        self.assertTrue(by_id["Q308915"]["official_domain_matches_input"])
        self.assertEqual(by_id["Q169925"]["bkb_relation_hints"][0]["related_qid"], "Q138241")
        self.assertEqual(report["precheck"]["status"], "POSSIBLE_EXISTING")
        self.assertEqual([c["brand_id"] for c in report["precheck"]["candidates"]], ["lookup:Q169925"])
        self.assertEqual(hashlib.sha256(self.brand_csv.read_bytes()).hexdigest(), snapshot)
        self.assertFalse(report["recognition"]["identity_verified"])
        self.assertFalse(report["handoff"]["ready_for_staging"])
        self.assertEqual(len(api.calls), 5)  # One search + four P856, no extra Wikidata calls.

    def test_python_language_beats_website_item_without_fake_bkb(self):
        """TestId=TC-UC-004-S07-002: language/website QIDs remain distinct."""
        hits = [
            {"id": "Q114737009", "label": "www.python.org", "description": "official website of the Python programming language"},
            {"id": "Q28865", "label": "Python", "description": "general-purpose programming language"},
        ]
        api = _Api(hits, {"Q114737009": ["https://www.python.org/"],
                          "Q28865": ["https://www.python.org/"]})
        result = UnknownBrandSearch(catalog=self.catalog, api_fetcher=api).search(
            website_url="https://www.python.org/", name_hints=["Python.org"])
        self.assertEqual(result["entity_resolution"]["primary_entity_qid"], "Q28865")
        self.assertEqual(result["entity_resolution"]["primary_entity_role_hint"], "PROGRAMMING_LANGUAGE")
        self.assertEqual(result["entity_resolution"]["candidate_count"], 1)
        self.assertEqual([e["bkb_brand_id_candidate"] for e in result["entities"]], [None, None])
        self.assertFalse(result["identity_verified"])

    def test_malicious_lookalike_and_same_host_other_path(self):
        """TestId=TC-UC-004-S07-003: exact hostname boundaries and URL sections."""
        self.assertEqual(website_path_relation("https://www.mozilla.org/en-US/",
                           ["https://www.mozilla.org/MPL/"]), "HOST_ONLY_OTHER_PATH")
        self.assertEqual(website_path_relation("https://www.mozilla.org/MPL/terms",
                           ["https://www.mozilla.org/MPL/"]), "CLAIMED_SECTION")
        self.assertEqual(website_path_relation("https://www.mozilla.org/",
                           ["https://www.mozilla.org.attacker.example/"]), "NO_HOST_MATCH")
        self.assertEqual(website_path_relation("https://www.mozilla.org/",
                           ["https://mozilla.org@attacker.example/"]), "NO_HOST_MATCH")
        payload = [{"wikidata_id": "Q169925", "label": "Mozilla Corporation",
                    "description": "American software company",
                    "official_website_claims": ["https://www.mozilla.org/"]}]
        resolution = resolve_entities("https://www.mozilla.org.attacker.example/",
                                     ["Mozilla"], payload)
        self.assertEqual(resolution["status"], "NO_PRIMARY_CANDIDATE")
        self.assertIsNone(resolution["primary_entity_qid"])

    def test_same_name_domain_does_not_infer_entity_equivalence(self):
        """TestId=TC-UC-004-S07-004: tied QIDs remain ambiguous."""
        payload = [{"wikidata_id": qid, "label": "Sample", "description": "software company",
                    "official_website_claims": ["https://sample.example/"]}
                   for qid in ("Q7", "Q8")]
        result = resolve_entities("https://sample.example/", ["Sample"], payload)
        self.assertEqual(result["status"], "AMBIGUOUS")
        self.assertIsNone(result["primary_entity_qid"])
        self.assertFalse(result["entity_equivalence_inferred"])

    def test_relation_index_only_provides_read_only_hints(self):
        """TestId=TC-UC-004-S07-005: BKB relation is neither merge nor domain proof."""
        before = self.relation_csv.read_bytes()
        edges = self.index.for_qid("Q169925")
        self.assertEqual(len(edges), 1)
        self.assertEqual(edges[0]["relation_type"], "CORPORATE_LINK")
        self.assertFalse(edges[0]["identity_verified"])
        self.assertEqual(self.index.for_qid("Q9661"), [])
        self.assertEqual(self.relation_csv.read_bytes(), before)

    def test_brave_fallback_not_suppressed_by_unrelated_document_path(self):
        """TestId=TC-UC-004-S07-007: same-host document does not suppress fallback."""
        class _BraveApi(_Api):
            def fetch_search_api(self, url, *, token=None):
                if urlsplit(url).hostname == "api.search.brave.com":
                    self.calls.append((url, token))
                    return b'{"web":{"results":[]}}'
                return super().fetch_search_api(url, token=token)
        api = _BraveApi([
            {"id": "Q308915", "label": "Mozilla Public License",
             "description": "permissive free software license scheme"},
        ], {"Q308915": ["https://www.mozilla.org/MPL/"]})
        result = UnknownBrandSearch(catalog=self.catalog, api_fetcher=api,
                                    brave_api_key="fake-test-only-key").search(
            website_url="https://www.mozilla.org/en-US/", name_hints=["Mozilla"])
        self.assertEqual(result["domain_evidence"]["status"], "SAME_HOST_OTHER_PATH_ONLY")
        self.assertEqual(result["provider_status"]["brave"], "SEARCHED")
        self.assertEqual(result["entity_resolution"]["status"], "NO_PRIMARY_CANDIDATE")
        self.assertFalse(result["identity_verified"])

    def test_terminal_emits_primary_separately_from_p856_first_match(self):
        """TestId=TC-UC-004-S07-006: logs distinguish primary from first P856 hit."""
        details = {"status": "SEARCHED", "entities": [{"wikidata_id": "Q169925",
                   "official_domain_matches_input": True}],
                   "entity_resolution": {"status": "PRIMARY_CANDIDATE_UNVERIFIED",
                       "primary_entity_qid": "Q9661", "primary_entity_role_hint": "ORGANIZATION",
                       "primary_website_path_relation": "EXACT_PATH"}}
        entry = {"url": "https://www.mozilla.org/en-US/", "status": "FETCHED",
                 "result": {"precheck": {"status": "POSSIBLE_EXISTING", "candidates": []},
                            "recognition": {"models": [], "identity_verified": False,
                                            "status": "UNKNOWN"},
                            "online_search": details,
                            "discovery": {"status": "NOT_STARTED"},
                            "handoff": {"ready_for_staging": False}}}
        line = format_live_case(1, 1, entry)
        self.assertIn("SearchPrimaryQid=Q9661", line)
        self.assertIn("SearchDomainQid=Q169925", line)
        self.assertIn("SearchResolution=PRIMARY_CANDIDATE_UNVERIFIED", line)
        self.assertIn("Staging=false", line)


if __name__ == "__main__":
    unittest.main()
