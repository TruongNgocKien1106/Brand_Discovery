"""Deterministic offline verification for BIR UNKNOWN -> online evidence search."""

from __future__ import annotations

import csv
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock, patch
from contextlib import redirect_stdout

from brand_discovery.__main__ import format_live_case, inspect_link_batch
from brand_discovery.catalog import BrandCatalog
from brand_discovery.online_search import UnknownBrandSearch
from brand_discovery.search_cache import WikidataP856Cache
from brand_discovery.pipeline import inspect_website
from brand_discovery.web import (PublicHttpsFetcher, WebFetchError, WebResponse,
                                 WebSafetyError, _retry_after_seconds)


class _Website:
    def __init__(self, name="Mozilla", with_logo=True):
        logo = '<meta property="og:image" content="/logo.png">' if with_logo else ""
        self.page = ('<html><head><meta property="og:site_name" content="' + name + '">' +
                     logo + '</head><body></body></html>').encode()

    def fetch_html(self, url):
        return WebResponse(url, self.page, "text/html", 200)

    def fetch_image(self, url):
        return WebResponse(url, b"test-image-bytes", "image/png", 200)


class _BIR:
    role = "BIR"
    visual_capture = False

    def __init__(self, decision="UNKNOWN"):
        self.decision = decision

    def predict_page(self, image_bytes, *, url, html_bytes):
        return {"role": "BIR", "status": "UNKNOWN", "research_only": True,
                "research_decision": self.decision, "brand_id_hint": "lookup:Q1"}


class _Api:
    def __init__(self, *, fail=False):
        self.calls = []
        self.fail = fail

    def fetch_search_api(self, url, *, token=None):
        self.calls.append((url, token))
        if self.fail:
            raise WebFetchError("SEARCH_API_HTTP_503")
        parsed = urlsplit(url)
        if parsed.hostname == "api.search.brave.com":
            return json.dumps({"web": {"results": [
                {"title": "Mozilla official website", "url": "https://www.mozilla.org/",
                 "description": "Research snippet"},
                {"title": "unsafe private", "url": "http://localhost/", "description": "ignore"},
            ]}}).encode()
        query = parse_qs(parsed.query)
        if query.get("action") == ["wbsearchentities"]:
            return json.dumps({"search": [
                {"id": "Q1", "label": "Mozilla", "description": "Nonprofit software project"},
                {"id": "not-a-qid", "label": "Injection", "description": ""},
            ]}).encode()
        if query.get("action") == ["wbgetclaims"]:
            assert query.get("entity") == ["Q1"]
            assert query.get("property") == ["P856"]
            return json.dumps({"claims": {"P856": [{
                "mainsnak": {"datavalue": {"value": "https://www.mozilla.org/"}}
            }]}}).encode()
        raise AssertionError("Unexpected API action")


class OnlineSearchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        csv_path = Path(self.temp.name) / "brands.csv"
        with csv_path.open("w", encoding="utf8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=["brand_id", "name", "logo_count", "logo_files"])
            writer.writeheader()
            writer.writerow({"brand_id": "lookup:Q1", "name": "Cvent", "logo_count": 1,
                             "logo_files": "[]"})
        self.catalog = BrandCatalog(csv_path)


    def test_retry_after_date_or_seconds_and_single_bounded_retry(self):
        """TestId=TC-UC-004-S06-017: Wikidata 429 honors a bounded Retry-After before retrying."""
        self.assertEqual(_retry_after_seconds("6"), 6.0)
        self.assertIsNone(_retry_after_seconds("not a date"))
        self.assertEqual(_retry_after_seconds("99999999"), 3600.0)
        self.assertIsNotNone(_retry_after_seconds("Wed, 21 Oct 2037 07:28:00 GMT"))
        fetcher = PublicHttpsFetcher(delay_seconds=0)
        url = "https://www.wikidata.org/w/api.php?action=wbgetclaims&entity=Q1&property=P856"
        responses = [WebResponse(url, b"", "application/json", 429, retry_after_seconds=2.0),
                     WebResponse(url, b"{}", "application/json", 200)]
        clock = [100.0]
        delays = []
        def sleep(seconds):
            delays.append(seconds)
            clock[0] += seconds
        with (patch.object(fetcher, "_request", side_effect=responses) as request,
              patch("brand_discovery.web.time.monotonic", side_effect=lambda: clock[0]),
              patch("brand_discovery.web.time.sleep", side_effect=sleep)):
            payload = fetcher.fetch_search_api(url)
        self.assertEqual(payload, b"{}")
        self.assertEqual(request.call_count, 2)
        self.assertEqual(delays, [2.0])

    def test_long_retry_after_blocks_further_wikidata_requests(self):
        """TestId=TC-UC-004-S06-018: long 429 window is not ignored or retried in a tight loop."""
        fetcher = PublicHttpsFetcher(delay_seconds=0)
        url = "https://www.wikidata.org/w/api.php?action=wbgetclaims&entity=Q1&property=P856"
        response = WebResponse(url, b"", "application/json", 429, retry_after_seconds=90.0)
        with (patch.object(fetcher, "_request", return_value=response) as request,
              patch("brand_discovery.web.time.monotonic", return_value=100.0),
              patch("brand_discovery.web.time.sleep") as sleep):
            with self.assertRaisesRegex(WebFetchError, "SEARCH_API_HTTP_429") as first:
                fetcher.fetch_search_api(url)
            self.assertEqual(first.exception.retry_after_seconds, 90.0)
            with self.assertRaisesRegex(WebFetchError, "SEARCH_API_RATE_LIMIT_COOLDOWN"):
                fetcher.fetch_search_api(url)
        self.assertEqual(request.call_count, 1)
        sleep.assert_not_called()

    def test_p856_cache_reuses_response_with_explicit_cache_evidence(self):
        """TestId=TC-UC-004-S06-019: repeat QID uses output cache without revisiting P856."""
        root = Path(self.temp.name)
        cache = WikidataP856Cache(root)
        before = self.catalog.snapshot_sha256
        first_api = _Api()
        first = UnknownBrandSearch(catalog=self.catalog, api_fetcher=first_api,
                                   p856_cache=cache).search(
                                       website_url="https://www.mozilla.org/", name_hints=["Mozilla"])
        self.assertEqual(first["status"], "SEARCHED")
        self.assertEqual(len(first_api.calls), 2)
        second_api = _Api()
        second = UnknownBrandSearch(catalog=self.catalog, api_fetcher=second_api,
                                    p856_cache=cache).search(
                                        website_url="https://www.mozilla.org/", name_hints=["Mozilla"])
        self.assertEqual(second["status"], "SEARCHED")
        self.assertEqual(len(second_api.calls), 1)  # entity search still refreshes
        self.assertEqual(second["p856_cache_hits"], 1)
        self.assertEqual(second["entities"][0]["details_status"], "CACHE_HIT")
        self.assertTrue(second["entities"][0]["official_domain_matches_input"])
        self.assertFalse(second["identity_verified"])
        self.assertEqual(self.catalog.snapshot_sha256, before)

    def test_expired_or_invalid_p856_cache_is_refetched(self):
        """TestId=TC-UC-004-S06-020: stale/corrupt cache is never promoted to domain evidence."""
        cache = WikidataP856Cache(Path(self.temp.name))
        self.assertIsNone(cache.read("Q1"))
        cache.write("Q1", ["https://www.mozilla.org/"])
        path = cache.root / "Q1.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["stored_at"] -= 86401
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertIsNone(cache.read("Q1"))
        path.write_text('not json', encoding="utf-8")
        self.assertIsNone(cache.read("Q1"))
        api = _Api()
        result = UnknownBrandSearch(catalog=self.catalog, api_fetcher=api,
                                    p856_cache=cache).search(
                                        website_url="https://www.mozilla.org/", name_hints=["Mozilla"])
        self.assertEqual(result["p856_cache_hits"], 0)
        self.assertEqual(result["entities"][0]["details_status"], "FETCHED")
        self.assertEqual(len(api.calls), 2)
        with self.assertRaisesRegex(WebSafetyError, "SEARCH_P856_CACHE_QID_INVALID"):
            cache.read("../fake")

    def test_report_includes_sanitized_retry_after_but_remains_partial(self):
        """TestId=TC-UC-004-S06-021: exhausted 429 shows bounded retry timing and FAIL status."""
        class ThrottledApi(_Api):
            def fetch_search_api(self, url, *, token=None):
                if parse_qs(urlsplit(url).query).get("action") == ["wbgetclaims"]:
                    self.calls.append((url, token))
                    raise WebFetchError("SEARCH_API_HTTP_429", retry_after_seconds=90.0)
                return super().fetch_search_api(url, token=token)
        api = ThrottledApi()
        report, _ = inspect_link_batch(["https://www.mozilla.org/"], catalog=self.catalog,
                                       fetcher=_Website(), models=[_BIR()],
                                       unknown_search=UnknownBrandSearch(
                                           catalog=self.catalog, api_fetcher=api))
        case = report["entries"][0]
        search = case["result"]["online_search"]
        self.assertEqual(search["status"], "PARTIAL")
        self.assertEqual(search["errors"][0]["retry_after_seconds"], 90.0)
        self.assertIn("SearchRetryAfterSec=90.0", format_live_case(1, 1, case))
        self.assertFalse(case["result"]["handoff"]["ready_for_staging"])

    def test_rate_limited_qid_retains_later_cached_evidence(self):
        """TestId=TC-UC-004-S06-022: 429 blocks requests but does not discard cached QIDs."""
        cache = WikidataP856Cache(Path(self.temp.name))
        cache.write("Q2", ["https://www.mozilla.org/"])
        class TwoIdsApi(_Api):
            def fetch_search_api(self, url, *, token=None):
                action = parse_qs(urlsplit(url).query).get("action")
                if action == ["wbsearchentities"]:
                    self.calls.append((url, token))
                    return json.dumps({"search": [
                        {"id": "Q1", "label": "Mozilla", "description": ""},
                        {"id": "Q2", "label": "Mozilla", "description": ""}]}).encode()
                if action == ["wbgetclaims"]:
                    self.calls.append((url, token))
                    raise WebFetchError("SEARCH_API_HTTP_429", retry_after_seconds=90.0)
                return super().fetch_search_api(url, token=token)
        api = TwoIdsApi()
        found = UnknownBrandSearch(catalog=self.catalog, api_fetcher=api,
                                   p856_cache=cache).search(
                                       website_url="https://www.mozilla.org/", name_hints=["Mozilla"])
        self.assertEqual(found["status"], "PARTIAL")
        self.assertEqual(found["p856_cache_hits"], 1)
        self.assertEqual(found["entities"][0]["details_status"], "NOT_VERIFIED")
        self.assertEqual(found["entities"][1]["details_status"], "CACHE_HIT")
        self.assertTrue(found["entities"][1]["official_domain_matches_input"])
        self.assertEqual(sum("wbgetclaims" in url for url, _ in api.calls), 1)
        self.assertFalse(found["identity_verified"])

    def test_unknown_calls_wikidata_and_preserves_bkb_and_staging(self):
        """TestId=TC-UC-004-S06-001: UNKNOWN performs bounded independent lookup, not BKB update."""
        digest = self.catalog.snapshot_sha256
        api = _Api()
        model = _BIR("UNKNOWN")
        result = inspect_website("https://www.mozilla.org/", catalog=self.catalog,
                                 fetcher=_Website(), models=[model],
                                 unknown_search=UnknownBrandSearch(catalog=self.catalog,
                                                                   api_fetcher=api))
        evidence = result["online_search"]
        self.assertEqual(evidence["status"], "SEARCHED")
        self.assertEqual(evidence["trigger"], "BIR_UNKNOWN")
        self.assertEqual(evidence["entities"][0]["wikidata_id"], "Q1")
        self.assertTrue(evidence["entities"][0]["official_domain_matches_input"])
        self.assertFalse(evidence["identity_verified"])
        self.assertEqual(result["precheck"]["status"], "NOT_FOUND")
        self.assertEqual(result["discovery"]["candidate_profile"]["brand_id"], None)
        self.assertIn("online_search_evidence", result["discovery"]["candidate_profile"])
        self.assertFalse(result["handoff"]["ready_for_staging"])
        self.assertEqual(digest, self.catalog.snapshot_sha256)
        self.assertEqual(len(api.calls), 2)  # bounded search + one batch entity lookup

    def test_research_matched_does_not_trigger_despite_effective_unknown(self):
        """TestId=TC-UC-004-S06-002: research MATCHED is NOT search-triggering UNKNOWN."""
        api = _Api()
        result = inspect_website("https://www.cvent.com/", catalog=self.catalog,
                                 fetcher=_Website("Cvent"), models=[_BIR("MATCHED")],
                                 unknown_search=UnknownBrandSearch(catalog=self.catalog,
                                                                   api_fetcher=api))
        self.assertEqual(result["recognition"]["status"], "UNKNOWN")
        self.assertEqual(result["online_search"]["status"], "NOT_TRIGGERED")
        self.assertEqual(api.calls, [])

    def test_missing_image_triggers_bounded_search_without_fake_model_result(self):
        """TestId=TC-UC-004-S06-003: BIR with no image falls back to search, not a fake MATCHED."""
        api = _Api()
        result = inspect_website("https://www.mozilla.org/", catalog=self.catalog,
                                 fetcher=_Website(with_logo=False), models=[_BIR()],
                                 unknown_search=UnknownBrandSearch(catalog=self.catalog,
                                                                   api_fetcher=api))
        self.assertEqual(result["recognition"]["reason"], "NO_USABLE_IMAGE_FOR_MODEL")
        self.assertEqual(result["online_search"]["status"], "SEARCHED")
        self.assertFalse(result["handoff"]["ready_for_staging"])

    def test_brave_opt_in_and_unsafe_search_urls_are_not_collected(self):
        """TestId=TC-UC-004-S06-004: optional key is not logged, web hints do not become requests."""
        class _NeedsFallback(_Api):
            def fetch_search_api(self, url, *, token=None):
                payload = json.loads(super().fetch_search_api(url, token=token))
                if "claims" in payload:
                    payload["claims"]["P856"][0]["mainsnak"]["datavalue"]["value"] = "https://unrelated.example/"
                return json.dumps(payload).encode()
        api = _NeedsFallback()
        key = "test-only-not-real-secret-value"
        result = UnknownBrandSearch(catalog=self.catalog, api_fetcher=api,
                                    brave_api_key=key).search(
                                        website_url="https://www.mozilla.org/",
                                        name_hints=['Mozilla | [LOG] forged\\nline'])
        self.assertEqual(result["provider_status"]["brave"], "SEARCHED")
        self.assertEqual(len(result["web_results"]), 1)
        self.assertTrue(result["web_results"][0]["host_matches_input"])
        self.assertNotIn(key, json.dumps(result))
        self.assertEqual(len(api.calls), 4)
        self.assertTrue(all(urlsplit(item[0]).hostname in {
            "www.wikidata.org", "api.search.brave.com"} for item in api.calls))
        self.assertTrue(all(item[1] is None for item in api.calls[:-1]))
        self.assertEqual(api.calls[-1][1], key)

    def test_error_is_separate_and_live_batch_does_not_pass_false_search(self):
        """TestId=TC-UC-004-S06-005: failed API lookup remains NOT_VERIFIED in case evidence."""
        api = _Api(fail=True)
        report, code = inspect_link_batch(["https://www.mozilla.org/"], catalog=self.catalog,
                                          fetcher=_Website(), models=[_BIR()],
                                          unknown_search=UnknownBrandSearch(catalog=self.catalog,
                                                                            api_fetcher=api))
        self.assertEqual(code, 0)  # existing batch API code covers fetch only
        search = report["entries"][0]["result"]["online_search"]
        self.assertEqual(search["status"], "NOT_VERIFIED")
        self.assertEqual(search["errors"][0]["error"], "SEARCH_API_HTTP_503")
        line = format_live_case(1, 1, report["entries"][0])
        self.assertIn("Search=NOT_VERIFIED", line)
        self.assertIn("SearchError=SEARCH_API_HTTP_503", line)
        self.assertFalse(report["entries"][0]["result"]["handoff"]["ready_for_staging"])

    def test_fixed_search_api_guards_and_json_content_type(self):
        """TestId=TC-UC-004-S06-006: fixed API host/path, no redirect or HTML as evidence."""
        fetcher = PublicHttpsFetcher()
        with self.assertRaisesRegex(WebSafetyError, "SEARCH_API_ENDPOINT_DENIED"):
            fetcher.fetch_search_api("https://www.mozilla.org/api.php?search=foo")
        with self.assertRaisesRegex(WebSafetyError, "SEARCH_API_TOKEN_REQUIRED"):
            fetcher.fetch_search_api("https://api.search.brave.com/res/v1/web/search?q=foo")
        fetcher._request = Mock(return_value=WebResponse("https://www.wikidata.org/w/api.php",
                                                        b"{}", "text/html", 200))
        with self.assertRaisesRegex(WebFetchError, "SEARCH_API_NOT_JSON"):
            fetcher.fetch_search_api("https://www.wikidata.org/w/api.php?action=wbsearchentities")
        fetcher._request.return_value = WebResponse("https://www.wikidata.org/w/api.php",
                                                    b"", "application/json", 301, "/redirect")
        with self.assertRaisesRegex(WebFetchError, "SEARCH_API_HTTP_301"):
            fetcher.fetch_search_api("https://www.wikidata.org/w/api.php?action=wbsearchentities")

    def test_empty_result_is_search_not_found_not_a_new_brand(self):
        """TestId=TC-UC-004-S06-007: an empty provider result is not proof a brand is new."""
        api = _Api()
        def empty(url, *, token=None):
            return json.dumps({"search": []}).encode()
        api.fetch_search_api = empty
        result = UnknownBrandSearch(catalog=self.catalog, api_fetcher=api).search(
            website_url="https://unlisted.example/", name_hints=["Unlisted"])
        self.assertEqual(result["status"], "SEARCHED")
        self.assertEqual(result["entities"], [])
        self.assertFalse(result["identity_verified"])


    def test_cli_automatically_searches_and_fails_live_gate_when_api_fails(self):
        """TestId=TC-UC-004-S06-008: CLI live search is automatic and API failure changes exit code."""
        from brand_discovery import __main__ as cli

        root = Path(self.temp.name) / "root"
        root.mkdir()
        (root / "link.txt").write_text("https://www.mozilla.org/\n", encoding="utf8")
        (root / "output").mkdir()
        for failed, expected_code in [(True, 1), (False, 0)]:
            with self.subTest(failed=failed):
                api = _Api(fail=failed)
                site = _Website()
                site.fetch_search_api = api.fetch_search_api
                buffer = io.StringIO()
                with (patch.object(cli, "_PROJECT_ROOT", root),
                      patch.object(cli, "BrandCatalog", return_value=self.catalog),
                      patch.object(cli, "PublicHttpsFetcher", return_value=site),
                      patch.object(cli, "BirResearchModel", return_value=_BIR()),
                      patch.dict(os.environ, {"BRAVE_SEARCH_API_KEY": ""}),
                      redirect_stdout(buffer)):
                    code = cli.main(["--links", "link.txt", "--bir-review-dir", "fake-bir",
                                     "--case-log", "--output", "output/live.json"])
                self.assertEqual(code, expected_code)
                report = json.loads((root / "output" / "live.json").read_text(encoding="utf8"))
                stats = report["online_search_summary"]
                self.assertEqual(stats["triggered"], 1)
                self.assertEqual(stats["not_verified"], int(failed))
                self.assertIn("[LIVE_SEARCH_SUMMARY] Triggered=1", buffer.getvalue())
                self.assertIn("Search=NOT_VERIFIED" if failed else "Search=SEARCHED", buffer.getvalue())

    def test_onnx_bir_unknown_triggers_but_logo_unknown_does_not(self):
        """TestId=TC-UC-004-S06-009: only BIR's actual UNKNOWN can trigger search."""
        class _SimpleModel:
            visual_capture = False
            def __init__(self, role):
                self.role = role
            def predict(self, image_bytes):
                return {"role": self.role, "status": "UNKNOWN"}

        api = _Api()
        search = UnknownBrandSearch(catalog=self.catalog, api_fetcher=api)
        onnx = inspect_website("https://www.mozilla.org/", catalog=self.catalog,
                               fetcher=_Website(), models=[_SimpleModel("BIR")],
                               unknown_search=search)
        self.assertEqual(onnx["online_search"]["status"], "SEARCHED")
        before = len(api.calls)
        logo = inspect_website("https://www.mozilla.org/", catalog=self.catalog,
                               fetcher=_Website(), models=[_SimpleModel("LOGO")],
                               unknown_search=search)
        self.assertEqual(logo["online_search"]["status"], "NOT_TRIGGERED")
        self.assertEqual(len(api.calls), before)


    def test_verified_identity_is_never_inferred_from_strong_external_candidate(self):
        """TestId=TC-UC-004-S06-010: exact QID/name/P856 can only yield POSSIBLE_EXISTING."""
        class _MatchingApi(_Api):
            def fetch_search_api(self, url, *, token=None):
                payload = json.loads(super().fetch_search_api(url, token=token))
                if "search" in payload:
                    payload["search"][0]["label"] = "Cvent"
                if "claims" in payload:
                    payload["claims"]["P856"][0]["mainsnak"]["datavalue"]["value"] = "https://sample.example/"
                return json.dumps(payload).encode()

        result = inspect_website("https://sample.example/", catalog=self.catalog,
                                 fetcher=_Website("Nondescript"), models=[_BIR()],
                                 unknown_search=UnknownBrandSearch(
                                     catalog=self.catalog, api_fetcher=_MatchingApi()))
        self.assertEqual(result["precheck"]["status"], "POSSIBLE_EXISTING")
        self.assertEqual(result["precheck"]["candidates"][0]["brand_id"], "lookup:Q1")
        self.assertEqual(result["precheck"]["candidates"][0]["match_sources"],
                         ["wikidata_p856_domain_hint"])
        self.assertFalse(result["recognition"]["identity_verified"])
        self.assertFalse(result["handoff"]["ready_for_staging"])
        self.assertEqual(result["discovery"]["status"], "NOT_STARTED")


    def test_p856_is_fetched_by_property_scoped_action(self):
        """TestId=TC-UC-004-S06-011: avoid oversize wbgetentities(all claims)."""
        api = _Api()
        result = UnknownBrandSearch(catalog=self.catalog, api_fetcher=api).search(
            website_url="https://www.mozilla.org/", name_hints=["Mozilla"])
        self.assertEqual(result["status"], "SEARCHED")
        self.assertEqual(result["provider_status"]["wikidata_details"], "COMPLETE")
        self.assertTrue(result["entities"][0]["official_domain_matches_input"])
        actions = [parse_qs(urlsplit(url).query) for url, _ in api.calls]
        self.assertTrue(all(params.get("action") != ["wbgetentities"] for params in actions))
        details = [params for params in actions if params.get("action") == ["wbgetclaims"]]
        self.assertEqual(len(details), 1)
        self.assertEqual(details[0]["entity"], ["Q1"])
        self.assertEqual(details[0]["property"], ["P856"])
        self.assertFalse(result["identity_verified"])

    def test_web_search_is_fallback_only_and_never_proves_ownership(self):
        """TestId=TC-UC-004-S06-012: even ranked malicious search hits remain hints."""
        class _ImpersonatorApi(_Api):
            def fetch_search_api(self, url, *, token=None):
                params = parse_qs(urlsplit(url).query)
                if urlsplit(url).hostname == "api.search.brave.com":
                    self.calls.append((url, token))
                    return json.dumps({"web": {"results": [
                        {"title": "Mozilla official", "url": "https://mozilla-login.example/",
                         "description": "Rank 1"}]}}).encode()
                return super().fetch_search_api(url, token=token)
        api = _ImpersonatorApi()
        key = "test-only-not-real-secret-value"
        result = UnknownBrandSearch(catalog=self.catalog, api_fetcher=api,
                                    brave_api_key=key).search(
                                        website_url="https://mozilla-login.example/",
                                        name_hints=["Mozilla"])
        self.assertEqual(result["status"], "SEARCHED")
        self.assertEqual(result["provider_status"]["brave"], "SEARCHED")
        self.assertFalse(result["entities"][0]["official_domain_matches_input"])
        self.assertTrue(result["web_results"][0]["host_matches_input"])
        self.assertEqual(result["web_results"][0]["evidence_type"],
                         "SEARCH_LISTING_ONLY_UNVERIFIED")
        self.assertEqual(result["domain_evidence"]["status"], "NO_INDEPENDENT_DOMAIN_MATCH")
        self.assertFalse(result["identity_verified"])
        brave_url = next(url for url, token in api.calls if token)
        query = parse_qs(urlsplit(brave_url).query)["q"][0]
        self.assertNotIn("mozilla-login.example", query)  # No bias to the suspicious input.
        self.assertNotIn(key, json.dumps(result))

    def test_brave_not_called_when_wikidata_claim_matches(self):
        """TestId=TC-UC-004-S06-013: avoid a paid request when P856 already matches."""
        api = _Api()
        result = UnknownBrandSearch(catalog=self.catalog, api_fetcher=api,
                                    brave_api_key="test-only-not-real-secret-value").search(
                                        website_url="https://www.mozilla.org/", name_hints=["Mozilla"])
        self.assertEqual(result["provider_status"]["brave"], "SKIPPED_P856_MATCH")
        self.assertEqual(result["domain_evidence"]["matching_wikidata_qids"], ["Q1"])
        self.assertEqual(len(api.calls), 2)
        self.assertFalse(result["identity_verified"])

    def test_partial_details_are_not_reported_complete_or_passed_by_live_gate(self):
        """TestId=TC-UC-004-S06-014: P856 provider errors do not become search PASS."""
        from brand_discovery import __main__ as cli
        class _OversizeDetailsApi(_Api):
            def fetch_search_api(self, url, *, token=None):
                if parse_qs(urlsplit(url).query).get("action") == ["wbgetclaims"]:
                    self.calls.append((url, token))
                    raise WebFetchError("WEB_RESPONSE_TOO_LARGE")
                return super().fetch_search_api(url, token=token)
        api = _OversizeDetailsApi()
        evidence = UnknownBrandSearch(catalog=self.catalog, api_fetcher=api).search(
            website_url="https://www.mozilla.org/", name_hints=["Mozilla"])
        self.assertEqual(evidence["status"], "PARTIAL")
        self.assertEqual(evidence["provider_status"]["wikidata_details"], "PARTIAL")
        self.assertEqual(evidence["errors"][0]["error"], "WEB_RESPONSE_TOO_LARGE")
        self.assertEqual(evidence["entities"][0]["details_status"], "NOT_VERIFIED")
        root = Path(self.temp.name) / "partial"
        root.mkdir()
        (root / "output").mkdir()
        (root / "link.txt").write_text("https://www.mozilla.org/\n", encoding="utf8")
        site = _Website()
        site.fetch_search_api = api.fetch_search_api
        stdout = io.StringIO()
        with (patch.object(cli, "_PROJECT_ROOT", root),
              patch.object(cli, "BrandCatalog", return_value=self.catalog),
              patch.object(cli, "PublicHttpsFetcher", return_value=site),
              patch.object(cli, "BirResearchModel", return_value=_BIR()),
              patch.dict(os.environ, {"BRAVE_SEARCH_API_KEY": ""}),
              redirect_stdout(stdout)):
            code = cli.main(["--links", "link.txt", "--bir-review-dir", "fixture",
                             "--case-log", "--output", "output/report.json"])
        self.assertEqual(code, 1)
        report = json.loads((root / "output" / "report.json").read_text(encoding="utf8"))
        self.assertEqual(report["online_search_summary"]["partial"], 1)
        self.assertEqual(report["online_search_summary"]["searched"], 0)
        self.assertEqual(report["online_search_summary"]["status"], "PARTIAL_NOT_VERIFIED")
        self.assertIn("Search=PARTIAL", stdout.getvalue())
        self.assertIn("Partial=1", stdout.getvalue())

    def test_multiple_wikidata_entities_have_bounded_property_calls(self):
        """TestId=TC-UC-004-S06-015: at most six QIDs have a P856 lookup."""
        class _ManyApi(_Api):
            def fetch_search_api(self, url, *, token=None):
                params = parse_qs(urlsplit(url).query)
                if params.get("action") == ["wbsearchentities"]:
                    self.calls.append((url, token))
                    first_id = 1 if params.get("search") == ["unknownbrand"] else 6
                    return json.dumps({"search": [
                        {"id": "Q" + str(i), "label": "X" + str(i)}
                        for i in range(first_id, first_id + 5)]}).encode()
                if params.get("action") == ["wbgetclaims"]:
                    self.calls.append((url, token))
                    return json.dumps({"claims": {"P856": []}}).encode()
                raise AssertionError("unexpected endpoint")
        api = _ManyApi()
        result = UnknownBrandSearch(catalog=self.catalog, api_fetcher=api).search(
            website_url="https://unknown.example/", name_hints=["unknownbrand"])
        self.assertEqual(result["status"], "SEARCHED")
        self.assertEqual(len(result["entities"]), 6)
        claims = [url for url, _ in api.calls if "action=wbgetclaims" in url]
        self.assertEqual(len(claims), 6)
        self.assertLessEqual(len(api.calls), 8)
        self.assertFalse(result["identity_verified"])

    def test_no_wikidata_entity_and_spoofed_subdomain_are_not_verified(self):
        """TestId=TC-UC-004-S06-016: no hits, deprecation and domain lookalikes are safe."""
        class _EmptyApi(_Api):
            def fetch_search_api(self, url, *, token=None):
                if parse_qs(urlsplit(url).query).get("action") == ["wbsearchentities"]:
                    self.calls.append((url, token))
                    return b'{"search": []}'
                return super().fetch_search_api(url, token=token)
        no_result = UnknownBrandSearch(catalog=self.catalog, api_fetcher=_EmptyApi(),
                                       brave_api_key="test-only-not-real-secret-value").search(
                                           website_url="https://unlisted.example/",
                                           name_hints=["Unlisted"])
        self.assertEqual(no_result["status"], "SEARCHED")
        self.assertEqual(no_result["provider_status"]["wikidata_details"], "NOT_RUN")
        self.assertEqual(no_result["provider_status"]["brave"], "SEARCHED")
        self.assertEqual(no_result["entities"], [])
        self.assertFalse(no_result["identity_verified"])
        lookalike = UnknownBrandSearch(catalog=self.catalog, api_fetcher=_Api()).search(
            website_url="https://www.mozilla.org.attacker.example/", name_hints=["Mozilla"])
        self.assertFalse(lookalike["entities"][0]["official_domain_matches_input"])
        self.assertFalse(lookalike["identity_verified"])


if __name__ == "__main__":
    unittest.main()

# Additional provider-hardening cases are included in the same Required suite.
