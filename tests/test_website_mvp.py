"""Offline Required tests for the approved URL -> BKB -> evidence slice.

Each test documents a stable atomic TestId in its docstring. No live network,
BIR artifact modification or edits under Input_BIR are performed.
"""

from __future__ import annotations

import csv
import io
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from brand_discovery.__main__ import safe_output_path
from brand_discovery.catalog import BrandCatalog
from brand_discovery.inspection import extract_site_hints
from brand_discovery.pipeline import inspect_website
from brand_discovery.web import PublicHttpsFetcher, WebResponse, WebSafetyError, normalize_live_url, validate_https_url


class _FakeFetcher:
    def __init__(self, body: bytes):
        self.body = body
        self.calls = 0

    def fetch_html(self, url: str) -> WebResponse:
        self.calls += 1
        return WebResponse(url, self.body, "text/html; charset=utf-8", 200)


class WebsiteMvpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.csv_path = Path(self.tmp.name) / "brands_summary.csv"
        with self.csv_path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=["brand_id", "name", "logo_count", "brand_folder", "logo_files"])
            writer.writeheader()
            writer.writerow({"brand_id": "lookup:Q1", "name": "Cvent", "logo_count": "1", "brand_folder": r"D:\old\cvent", "logo_files": json.dumps(["logos/a.svg"])})
            writer.writerow({"brand_id": "lookup:Q2", "name": "Sony Store", "logo_count": "0", "brand_folder": r"D:\old\sony-store", "logo_files": "[]"})
        self.catalog = BrandCatalog(self.csv_path)

    def test_supplied_url_without_logo(self):
        """TestId=TC-UC-001-S01-001: missing logo must not block safe inspection."""
        fetcher = _FakeFetcher(b"<html><head><title>Unknown</title></head><body></body></html>")
        result = inspect_website("https://newbrand.example/", catalog=self.catalog, fetcher=fetcher)
        self.assertEqual(result["site_hints"]["logo_url_hints"], [])
        self.assertEqual(result["handoff"]["status"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(fetcher.calls, 1)

    def test_extract_logo_hints_are_untrusted(self):
        """TestId=TC-UC-001-S02-001: metadata must not be promoted to verified logo."""
        html = b'<meta property="og:image" content="/logo.png"><img src="/brand.svg" alt="brand logo">'
        hints = extract_site_hints(html, "https://brand.example/login")
        self.assertEqual(hints["logo_url_hints"], ["https://brand.example/logo.png", "https://brand.example/brand.svg"])
        self.assertFalse(hints["logo_verified"])

    def test_reject_unsafe_input_before_fetch(self):
        """TestId=TC-UC-001-S03-001: unsafe URL rejected before any fetch."""
        fetcher = _FakeFetcher(b"")
        for url in ["http://brand.example/", "https://127.0.0.1/", "https://user:pass@brand.example/", "file:///etc/passwd", "https://brand.example:8080/"]:
            with self.subTest(url=url), self.assertRaises(WebSafetyError):
                inspect_website(url, catalog=self.catalog, fetcher=fetcher)
        self.assertEqual(fetcher.calls, 0)
        for value in ("brand.example", "www.brand.example/path?q=1", "brand.example/path?q=https://other.example/", "https://brand.example/"):
            with self.subTest(value=value):
                self.assertEqual(normalize_live_url(value), validate_https_url(value if value.startswith("https://") else "https://" + value))
        for value in ("http://brand.example/", "127.0.0.1", "file:///etc/passwd", "user:pass@brand.example", "brand.example:8080", "//brand.example", "", "not a host"):
            with self.subTest(value=value), self.assertRaises(WebSafetyError):
                normalize_live_url(value)

    def test_existing_name_is_only_candidate(self):
        """TestId=TC-UC-003-S01-001: name match yields POSSIBLE_EXISTING, never confirmed EXISTING."""
        fetcher = _FakeFetcher(b'<meta property="og:site_name" content="Cvent">')
        result = inspect_website("https://sample.example/", catalog=self.catalog, fetcher=fetcher)
        self.assertEqual(result["precheck"]["status"], "POSSIBLE_EXISTING")
        self.assertEqual(result["precheck"]["candidates"][0]["brand_id"], "lookup:Q1")
        self.assertEqual(result["discovery"]["status"], "NOT_STARTED")

    def test_unrelated_or_lookalike_not_automatically_existing(self):
        """TestId=TC-UC-003-S02-001: lookalike hostname does not prove BKB membership."""
        result = inspect_website("https://cvent-login.example/", catalog=self.catalog, fetcher=_FakeFetcher(b"<title>Another Brand</title>"))
        self.assertEqual(result["precheck"]["status"], "NOT_FOUND")
        self.assertFalse(result["handoff"]["ready_for_staging"])

    def test_related_brand_names_not_merged(self):
        """TestId=TC-UC-003-S03-001: distinct brand IDs remain distinct."""
        result = inspect_website("https://sony.example/", catalog=self.catalog, fetcher=_FakeFetcher(b'<meta property="og:site_name" content="Sony Store">'))
        self.assertEqual([c["brand_id"] for c in result["precheck"]["candidates"]], ["lookup:Q2"])

    def test_unknown_site_collects_bounded_evidence_only(self):
        """TestId=TC-UC-004-S01-001: NOT_FOUND collects hints without staging."""
        fetcher = _FakeFetcher(b'<title>NovaPay | Secure Online Payments</title><link rel="icon" href="/favicon.ico">')
        result = inspect_website("https://novapay.example/", catalog=self.catalog, fetcher=fetcher)
        self.assertEqual(result["precheck"]["status"], "NOT_FOUND")
        self.assertEqual(result["site_hints"]["name_hints"][0], "NovaPay")
        self.assertEqual(result["discovery"]["status"], "EVIDENCE_COLLECTED_NEEDS_INDEPENDENT_VERIFICATION")
        self.assertFalse(result["handoff"]["ready_for_staging"])
        self.assertEqual(len(result["website_html_sha256"]), 64)

    def test_dns_private_ip_is_denied(self):
        """TestId=TC-UC-004-S02-001: DNS destination cannot resolve to local IP."""
        fetcher = PublicHttpsFetcher(delay_seconds=0)
        fake_resolution = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
        with patch("brand_discovery.web.socket.getaddrinfo", return_value=fake_resolution):
            with self.assertRaisesRegex(WebSafetyError, "NON_PUBLIC_DESTINATION_DENIED"):
                fetcher._resolved_public_ip("fake.example")

    def test_robots_denial_blocks_page_fetch(self):
        """TestId=TC-UC-004-S03-001: disallowed robots path must never be requested."""
        fetcher = PublicHttpsFetcher(delay_seconds=0)
        called: list[str] = []
        def fake_request(url, *, max_bytes):
            called.append(url)
            return WebResponse(url, b"User-agent: *\nDisallow: /private\n", "text/plain", 200)
        with patch.object(fetcher, "_request", side_effect=fake_request):
            with self.assertRaisesRegex(WebSafetyError, "ROBOTS_DISALLOW"):
                fetcher.fetch_html("https://safe.example/private")
        self.assertEqual(called, ["https://safe.example/robots.txt"])

    def test_reports_cannot_write_into_frozen_input(self):
        """TestId=TC-UC-003-S05-001: output is restricted to project output dir."""
        root = Path(self.tmp.name)
        self.assertEqual(safe_output_path(Path("output/report.json"), root), root / "output" / "report.json")
        with self.assertRaisesRegex(ValueError, "OUTPUT_PATH_OUTSIDE_PROJECT_OUTPUT_DENIED"):
            safe_output_path(Path("Input_BIR/BKB/brands_summary.csv"), root)
        with self.assertRaisesRegex(ValueError, "OUTPUT_PATH_OUTSIDE_PROJECT_OUTPUT_DENIED"):
            safe_output_path(Path("../unsafe.json"), root)

    def test_reports_reject_redirected_output_root(self):
        """TestId=TC-UC-003-S05-002: output may not redirect into the frozen input tree."""
        root = Path(self.tmp.name)
        original_is_symlink = Path.is_symlink
        def fake_is_symlink(path):
            return path == root / "output" or original_is_symlink(path)
        with patch.object(Path, "is_symlink", autospec=True, side_effect=fake_is_symlink):
            with self.assertRaisesRegex(ValueError, "OUTPUT_PATH_OUTSIDE_PROJECT_OUTPUT_DENIED"):
                safe_output_path(Path("output/report.json"), root)

    def test_safe_www_redirect_revalidates_robots(self):
        """TestId=TC-UC-004-S04-001: validated www redirect rechecks robots."""
        for scheme in ("https", "http"):
            with self.subTest(scheme=scheme):
                fetcher = PublicHttpsFetcher(delay_seconds=0)
                robots_checked: list[str] = []
                def fake_request(url, *, max_bytes):
                    if url == "https://sample.example/":
                        return WebResponse(url, b"", "text/plain", 301, scheme + "://www.sample.example/welcome")
                    return WebResponse(url, b"<title>Welcome</title>", "text/html", 200)
                with patch.object(fetcher, "_allow_by_robots", side_effect=robots_checked.append):
                    with patch.object(fetcher, "_request", side_effect=fake_request) as request:
                        result = fetcher.fetch_html("https://sample.example/")
                self.assertEqual(result.url, "https://www.sample.example/welcome")
                self.assertEqual(robots_checked, ["https://sample.example/", "https://www.sample.example/welcome"])
                self.assertEqual([c.args[0] for c in request.call_args_list], robots_checked)

    def test_robots_redirect_retrieval_and_fail_closed(self):
        """TestId=TC-UC-004-S04-002: follow same-site robots redirects and retain denial/limits."""
        original = "https://sample.example/robots.txt"
        target = "https://www.sample.example/robots.txt"
        page = "https://sample.example/"
        www_page = "https://www.sample.example/welcome"
        replies = {
            original: WebResponse(original, b"", "text/plain", 301, target.replace("https:", "http:")),
            target: WebResponse(target, b"User-agent: *\nDisallow: /private", "text/plain", 200),
            page: WebResponse(page, b"", "text/html", 301, www_page),
            www_page: WebResponse(www_page, b"<title>Welcome</title>", "text/html", 200),
        }
        for scheme in ("https", "http"):
            with self.subTest(scheme=scheme):
                replies[original] = WebResponse(original, b"", "text/plain", 301, target.replace("https:", scheme + ":"))
                fetcher = PublicHttpsFetcher(delay_seconds=0)
                with patch.object(fetcher, "_request", side_effect=lambda url, **kw: replies[url]) as request:
                    self.assertEqual(fetcher.fetch_html(page).url, www_page)
                    self.assertEqual([call.args[0] for call in request.call_args_list],
                                     [original, target, page, target, www_page])
                    with self.assertRaisesRegex(WebSafetyError, "ROBOTS_DISALLOW"):
                        fetcher.fetch_html(page + "private")
                    self.assertEqual(request.call_count, 5)
        cases = (("https://outside.example/robots.txt", "ROBOTS_CROSS_HOST_REDIRECT_DENIED"),
                 ("http://outside.example/robots.txt", "ROBOTS_CROSS_HOST_REDIRECT_DENIED"),
                 ("http://user@sample.example/robots.txt", "URL_HTTPS_HOST_REQUIRED"),
                 ("http://sample.example:8080/robots.txt", "URL_UNSAFE_AUTHORITY"),
                 ("http://127.0.0.1/robots.txt", "URL_IP_LITERAL_DENIED"),
                 (original, "ROBOTS_REDIRECT_LOOP_DENIED"),
                 (None, "ROBOTS_REDIRECT_LOCATION_MISSING"))
        for location, error in cases:
            with self.subTest(error=error):
                fetcher = PublicHttpsFetcher(delay_seconds=0)
                with patch.object(fetcher, "_request", return_value=WebResponse(original, b"", "text/plain", 301, location)) as request:
                    with self.assertRaisesRegex(WebSafetyError, error):
                        fetcher.fetch_html(page)
                    request.assert_called_once_with(original, max_bytes=64 * 1024)
        fetcher = PublicHttpsFetcher(delay_seconds=0)
        with patch.object(fetcher, "_request", side_effect=lambda url, **kw: WebResponse(url, b"", "text/plain", 302, url + "x")) as request:
            with self.assertRaisesRegex(WebSafetyError, "ROBOTS_TOO_MANY_REDIRECTS"):
                fetcher.fetch_html(page)
            self.assertEqual(request.call_count, 6)

    def test_cross_host_redirect_denied(self):
        """TestId=TC-UC-004-S05-001: cross-host redirect is never fetched."""
        for scheme in ("https", "http"):
            with self.subTest(scheme=scheme):
                fetcher = PublicHttpsFetcher(delay_seconds=0)
                called = []
                def fake_request(url, *, max_bytes):
                    called.append(url)
                    return WebResponse(url, b"", "text/plain", 302, scheme + "://outside.example/private")
                with patch.object(fetcher, "_allow_by_robots"):
                    with patch.object(fetcher, "_request", side_effect=fake_request):
                        with self.assertRaisesRegex(WebSafetyError, "CROSS_HOST_REDIRECT_DENIED"):
                            fetcher.fetch_html("https://sample.example/")
                self.assertEqual(called, ["https://sample.example/"])

    def test_bkb_not_mutated(self):
        """TestId=TC-UC-003-S04-001: read-only matching does not modify source bytes."""
        before = self.csv_path.read_bytes()
        inspect_website("https://cvent.example/", catalog=self.catalog, fetcher=_FakeFetcher(b"<title>Cvent</title>"))
        self.assertEqual(self.csv_path.read_bytes(), before)


    def test_html_budget_accepts_larger_page_without_weakening_other_limits(self):
        """TestId=TC-UC-004-S01-005: bounded HTML accepts >512 KiB without changing robots/image budgets."""
        from unittest.mock import Mock
        fetcher = PublicHttpsFetcher(delay_seconds=0)
        self.assertEqual(fetcher.max_bytes, 2 * 1024 * 1024)
        content = b"<html><head><title>GitHub</title></head>" + b" " * (600 * 1024)
        response = Mock(status=200)
        response.getheader.side_effect = lambda header, default="": {
            "Content-Length": str(len(content)), "Content-Type": "text/html; charset=utf-8",
        }.get(header, default)
        response.read.side_effect = lambda maximum: content[:maximum]
        connection = Mock()
        connection.getresponse.return_value = response
        with patch.object(fetcher, "_resolved_public_ip", return_value="93.184.216.34"), \
             patch("brand_discovery.web.http.client.HTTPSConnection", return_value=connection), \
             patch("brand_discovery.web.socket.create_connection", return_value=Mock()):
            fetched = fetcher._request("https://github.com/", max_bytes=fetcher.max_bytes)
        self.assertEqual(fetched.body, content)
        response.read.assert_called_once_with(fetcher.max_bytes + 1)
        # The size increase applies only to the HTML budget: robots and images remain independently capped.
        calls = []
        def fake_request(url, *, max_bytes, accept="text/html,text/plain,application/json;q=0.5"):
            calls.append((url, max_bytes))
            return WebResponse(url, b"User-agent: *\nAllow: /\n", "text/plain", 200)
        with patch.object(fetcher, "_request", side_effect=fake_request):
            fetcher._allow_by_robots("https://github.com/")
        self.assertEqual(calls, [("https://github.com/robots.txt", 64 * 1024)])

    def test_oversized_html_rejected_from_header_or_stream(self):
        """TestId=TC-UC-004-S01-006: strict 2 MiB HTML cap rejects both declared and undeclared oversized responses."""
        from unittest.mock import Mock
        fetcher = PublicHttpsFetcher(delay_seconds=0)
        oversized = b"X" * (fetcher.max_bytes + 1)
        response = Mock(status=200)
        response.getheader.side_effect = lambda header, default="": {
            "Content-Length": str(len(oversized)), "Content-Type": "text/html",
        }.get(header, default)
        response.read.side_effect = lambda maximum: oversized[:maximum]
        connection = Mock()
        connection.getresponse.return_value = response
        with patch.object(fetcher, "_resolved_public_ip", return_value="93.184.216.34"), \
             patch("brand_discovery.web.http.client.HTTPSConnection", return_value=connection), \
             patch("brand_discovery.web.socket.create_connection", return_value=Mock()):
            with self.assertRaisesRegex(WebSafetyError, "WEB_RESPONSE_TOO_LARGE"):
                fetcher._request("https://github.com/", max_bytes=fetcher.max_bytes)
            response.read.assert_not_called()
            response.getheader.side_effect = lambda header, default="": {
                "Content-Type": "text/html",
            }.get(header, default)
            with self.assertRaisesRegex(WebSafetyError, "WEB_RESPONSE_TOO_LARGE"):
                fetcher._request("https://github.com/", max_bytes=fetcher.max_bytes)
        response.read.assert_called_once_with(fetcher.max_bytes + 1)

    def test_not_found_collects_structured_profile_with_field_sources(self):
        """TestId=TC-UC-004-S01-002: collect organization fields with provenance, not a verified brand."""
        html = b'''<html><head>
        <meta property="og:site_name" content="NovaPay">
        <meta name="description" content="Simple invoice payments">
        <link rel="canonical" href="https://novapay.example/about">
        <script type="application/ld+json">{"@context":"https://schema.org","@type":"Organization","name":"NovaPay Inc.","industry":"Financial technology","logo":{"url":"/assets/logo.svg"},"sameAs":["https://www.linkedin.com/company/novapay","http://insecure.example/profile"]}</script>
        </head><body><h1>Pay easily</h1></body></html>'''
        result = inspect_website("https://novapay.example/", catalog=self.catalog, fetcher=_FakeFetcher(html))
        profile = result["discovery"]["candidate_profile"]
        self.assertEqual(profile["name_hint"], "NovaPay")
        self.assertEqual(profile["description_hint"], "Simple invoice payments")
        self.assertEqual(profile["industry_hint"], "Financial technology")
        self.assertEqual(profile["canonical_url_hint"], "https://novapay.example/about")
        self.assertEqual(profile["logo_url_hints"], ["https://novapay.example/assets/logo.svg"])
        self.assertEqual(profile["social_url_hints"], ["https://www.linkedin.com/company/novapay"])
        self.assertTrue(any(x["source"] == "jsonld:organization.industry" for x in profile["field_evidence"]))
        self.assertTrue(all(x["source_url"] == result["retrieved_url"] and not x["independent"] for x in profile["field_evidence"]))
        self.assertEqual(profile["identity_verification"], "PENDING_INDEPENDENT_SOURCES")
        self.assertIsNone(profile["brand_id"])
        self.assertFalse(result["handoff"]["ready_for_staging"])

    def test_untrusted_jsonld_cannot_force_identity_or_external_fetch(self):
        """TestId=TC-UC-004-S01-003: hostile structured claims remain hints, never accepted identity."""
        html = b'''<meta property="og:site_name" content="BrandNew">
        <link rel="canonical" href="https://unrelated.example/private">
        <script type="application/ld+json">{"@type":"Organization","name":"Cvent","logo":"http://127.0.0.1/internal","sameAs":["https://127.0.0.1/private","https://www.linkedin.com/company/brandnew"]}</script>'''
        fetcher = _FakeFetcher(html)
        result = inspect_website("https://brandnew.example/", catalog=self.catalog, fetcher=fetcher)
        self.assertEqual(fetcher.calls, 1)
        self.assertEqual(result["precheck"]["status"], "POSSIBLE_EXISTING")
        self.assertIsNone(result["discovery"]["candidate_profile"])
        self.assertIsNone(result["site_hints"]["canonical_url_hint"])
        self.assertEqual(result["site_hints"]["logo_url_hints"], [])
        self.assertEqual(result["site_hints"]["social_url_hints"], ["https://www.linkedin.com/company/brandnew"])
        self.assertFalse(result["handoff"]["ready_for_staging"])

    def test_malformed_or_oversized_jsonld_does_not_abort_inspection(self):
        """TestId=TC-UC-004-S01-004: untrusted JSON-LD is parsed with bounded, fail-soft behavior."""
        giant = b"A" * (70 * 1024)
        html = b'<meta name="description" content="Readable description"><script type="application/ld+json">' + giant + b'</script>'
        hints = extract_site_hints(html, "https://newbrand.example/")
        self.assertEqual(hints["description"], "Readable description")
        self.assertEqual(hints["name_hints"], [])
        self.assertEqual(hints["social_url_hints"], [])


if __name__ == "__main__":
    unittest.main()
