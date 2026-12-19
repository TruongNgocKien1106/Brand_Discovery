"""Safe screenshot/logo evidence must reach operator review without BKB writes."""

from __future__ import annotations

import hashlib
import http.cookiejar
import io
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from brand_discovery.catalog import BrandCatalog
from brand_discovery.pipeline import inspect_website
from brand_discovery.visual_capture import VisualCapture
from brand_discovery.web import WebResponse

from brand_discovery.review_assets import ReviewAssetStore, ReviewEvidenceBuffer
from brand_discovery.review_queue import PendingBrandReviews
from brand_discovery.ui.reviews import build_handler, render_dashboard


def raster(format='PNG', color='blue'):
    buffer = io.BytesIO()
    Image.new('RGB', (160, 90), color).save(buffer, format=format)
    return buffer.getvalue()


def item(host='python.org', status='NOT_FOUND'):
    return {
        'retrieved_url': 'https://' + host + '/',
        'retrieved_at_utc': '2026-11-20T03:00:00+00:00',
        'website_html_sha256': 'a' * 64,
        'reference_bkb': {'csv_sha256': 'b' * 64},
        'precheck': {'status': status},
        'recognition': {'identity_verified': False},
        'handoff': {'ready_for_staging': False},
        'discovery': {'status': 'EVIDENCE_COLLECTED_NEEDS_INDEPENDENT_VERIFICATION',
                      'candidate_profile': {'name_hint': 'Python.org',
                                            'description_hint': '<script>alert(1)</script>',
                                            'logo_url_hints': [
                                                'https://www.python.org/static/logo.png'] }},
        'online_search': {'status': 'SEARCHED',
                          'entity_resolution': {'primary_entity_qid': 'Q28865',
                                                'primary_entity_role_hint': 'PROGRAMMING_LANGUAGE'},
                          'entities': [{'wikidata_id': 'Q28865', 'label': 'Python',
                                        'official_website_claims': ['https://www.python.org/']}]},
    }


@contextmanager
def live_server(store, token='test-review-image-session'):
    server = ThreadingHTTPServer(('127.0.0.1', 0), build_handler(store, token))
    thread = threading.Thread(target=server.serve_forever,
                              kwargs={'poll_interval': 0.05}, daemon=True)
    thread.start()
    try:
        yield 'http://127.0.0.1:' + str(server.server_port), token
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class ReviewVisualEvidenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = PendingBrandReviews(self.root)
        self.bkb = self.root / 'Input_BIR' / 'BKB' / 'brands_summary.csv'
        self.bkb.parent.mkdir(parents=True)
        self.bkb.write_bytes(b'frozen-bkb-bytes')

    def buffer(self, host='python.org'):
        buf = ReviewEvidenceBuffer()
        buf('https://' + host + '/', logo_bytes=raster(color='red'),
            logo_source_url='https://' + host + '/logo.png',
            screenshot_bytes=raster('JPEG'))
        return buf

    def test_collected_review_has_sanitized_images_not_raw_bytes(self):
        """TC-UC-005-S03-001: pending review owns local, checked images."""
        report = item()
        result = self.store.collect(report, evidence_buffer=self.buffer())
        self.assertEqual(result['added'], 1)
        row = self.store.load()['candidates'][0]
        self.assertEqual(row['entity_role_hint'], 'PROGRAMMING_LANGUAGE')
        self.assertEqual(row['visual_assets']['logo']['capture_mode'], 'FETCHED_PAGE_IMAGE_UNVERIFIED_LOGO')
        self.assertEqual(row['visual_assets']['screenshot']['capture_mode'], 'ISOLATED_HTML_NO_EXTERNAL_RESOURCES')
        files = ReviewAssetStore(self.root)
        for kind, magic in (('logo', b'\x89PNG\r\n\x1a\n'), ('screenshot', b'\xff\xd8')):
            data = files.read(row['candidate_id'], kind, row['visual_assets'][kind]['sha256'])
            self.assertTrue(data.startswith(magic))
            self.assertNotIn('script', data.decode('latin-1', 'ignore'))
        self.assertNotIn('visual_assets', report)
        self.assertEqual(self.bkb.read_bytes(), b'frozen-bkb-bytes')

    def test_existing_bkb_candidate_does_not_create_asset_files(self):
        """TC-UC-005-S03-002: persist only truly pending NOT_FOUND."""
        b = self.buffer('mozilla.org')
        report = item('mozilla.org', status='POSSIBLE_EXISTING')
        self.assertEqual(self.store.collect(report, evidence_buffer=b)['added'], 0)
        self.assertFalse((self.root/'output'/'review_assets').exists())
        self.assertTrue((self.root/'output'/'pending_brand_reviews.json').exists())
        self.assertEqual(self.bkb.read_bytes(), b'frozen-bkb-bytes')

    def test_refresh_preserves_decisions_and_does_not_replace_original_images(self):
        """TC-UC-005-S03-003: no overwriting approved evidence on repeat scan."""
        self.store.collect(item(), evidence_buffer=self.buffer())
        row = self.store.load()['candidates'][0]
        original_sha = row['visual_assets']['screenshot']['sha256']
        self.store.decide(row['candidate_id'], 'approve', 'Source needs review')
        updated = self.buffer()
        updated('https://python.org/', logo_bytes=raster(color='green'),
                logo_source_url='https://python.org/other.png',
                screenshot_bytes=raster('JPEG', color='green'))
        self.store.collect(item(), evidence_buffer=updated)
        latest = self.store.load()['candidates'][0]
        self.assertEqual(latest['visual_assets']['screenshot']['sha256'], original_sha)
        self.assertEqual(latest['review_status'], 'APPROVED_FOR_FURTHER_VERIFICATION')

    def test_ui_serves_media_to_authenticated_session_only(self):
        """TC-UC-005-S03-004: no image leak from unauthenticated URL requests."""
        self.store.collect(item(), evidence_buffer=self.buffer())
        row = self.store.load()['candidates'][0]
        path = '/asset/' + row['candidate_id'] + '/logo'
        with live_server(self.store) as (base, token):
            with self.assertRaises(urllib.error.HTTPError) as ex:
                urllib.request.urlopen(base + path)
            self.assertEqual(ex.exception.code, 403)
            opener = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            page = opener.open(base + '/?token=' + token).read().decode('utf8')
            self.assertIn(path, page)
            self.assertIn("img-src 'self'", opener.open(base + '/').headers.get('Content-Security-Policy'))
            response = opener.open(base + path)
            self.assertEqual(response.headers['Content-Type'], 'image/png')
            self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
            self.assertTrue(response.read().startswith(b'\x89PNG'))
            screenshot = opener.open(base + '/asset/' + row['candidate_id'] + '/screenshot')
            self.assertEqual(screenshot.headers['Content-Type'], 'image/jpeg')
            self.assertTrue(screenshot.read().startswith(b'\xff\xd8'))
            with self.assertRaises(urllib.error.HTTPError) as ex:
                opener.open(base + '/asset/' + row['candidate_id'] + '/../../Input_BIR')
            self.assertNotEqual(ex.exception.code, 200)
        self.assertEqual(self.bkb.read_bytes(), b'frozen-bkb-bytes')

    def test_tampering_image_bytes_or_digest_denies_serving(self):
        """TC-UC-005-S03-005: raw file corruption cannot be viewed as verified evidence."""
        self.store.collect(item(), evidence_buffer=self.buffer())
        row = self.store.load()['candidates'][0]
        target = self.root / row['visual_assets']['logo']['path']
        target.write_bytes(b'bad-file')
        with live_server(self.store) as (base, token):
            opener = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            opener.open(base + '/?token=' + token).read()
            with self.assertRaises(urllib.error.HTTPError) as ex:
                opener.open(base + '/asset/' + row['candidate_id'] + '/logo')
            self.assertEqual(ex.exception.code, 409)
        self.assertEqual(self.bkb.read_bytes(), b'frozen-bkb-bytes')

    def test_invalid_svg_html_images_are_rejected_and_ui_has_placeholder(self):
        """TC-UC-005-S03-006: do not serve attacker-controlled SVG/HTML."""
        buffer = ReviewEvidenceBuffer()
        buffer('https://python.org/', logo_bytes=b'<svg onload="alert(1)"/>',
               logo_source_url='https://python.org/logo.svg',
               screenshot_bytes=b'<html>x</html>')
        self.store.collect(item(), evidence_buffer=buffer)
        row = self.store.load()['candidates'][0]
        self.assertFalse(row.get('visual_assets'))
        page = render_dashboard(self.store.load())
        self.assertIn('Chưa có ảnh', page)
        self.assertNotIn('<svg', page)

    def test_real_inspection_passes_logo_and_screenshot_to_queue(self):
        """TC-UC-005-S03-008: pipeline -> recognition -> review asset store."""
        catalog_csv = self.root / 'Input_BIR/BKB/brands_summary.csv'
        catalog_csv.write_text('brand_id,name,logo_count,logo_files\nlookup:Q364,GitHub,0,[]\n', encoding='utf8')
        before = catalog_csv.read_bytes()
        class Fetcher:
            def fetch_html(self, url):
                markup = (b'<title>Python.org</title><meta property="og:image" '
                          b'content="https://www.python.org/static/logo.png">')
                return WebResponse(url, markup, 'text/html', 200)
            def fetch_image(self, url):
                return WebResponse(url, raster('PNG', 'green'), 'image/png', 200)
        class Model:
            role = 'BIR'
            visual_capture = True
            def predict_page(self, image_bytes, *, url, html_bytes, visual):
                return {'role': 'BIR', 'status': 'UNKNOWN', 'research_only': True,
                        'research_decision': 'UNKNOWN'}
        screenshot = raster('JPEG')
        captured = ReviewEvidenceBuffer()
        with patch('brand_discovery.visual_capture.capture_visual', return_value=VisualCapture(screenshot, 'Python', 'INJECTED')):
            inspection = inspect_website('https://www.python.org/', catalog=BrandCatalog(catalog_csv),
                                         fetcher=Fetcher(), models=[Model()],
                                         evidence_callback=captured)
        self.assertEqual(inspection['precheck']['status'], 'NOT_FOUND')
        self.assertNotIn('visual_assets', inspection)
        self.store.collect(inspection, evidence_buffer=captured)
        row = self.store.load()['candidates'][0]
        self.assertIn('logo', row['visual_assets'])
        self.assertIn('screenshot', row['visual_assets'])
        self.assertEqual(row['visual_assets']['logo']['source_url_hint'],
                         'https://www.python.org/static/logo.png')
        self.assertEqual(catalog_csv.read_bytes(), before)

    def test_symlink_asset_directory_is_rejected(self):
        """TC-UC-005-S03-007: outputs cannot redirect through symlink to BKB."""
        output = self.root / 'output'
        output.mkdir()
        assets_dir = output / 'review_assets'
        try:
            assets_dir.symlink_to(self.bkb.parent, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlink privilege unavailable')
        with self.assertRaisesRegex(ValueError, 'REDIRECT_DENIED'):
            self.store.collect(item(), evidence_buffer=self.buffer())
        self.assertEqual(self.bkb.read_bytes(), b'frozen-bkb-bytes')


if __name__ == '__main__':
    unittest.main()
