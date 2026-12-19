"""Tests for manual browser review; no network or publication side effects."""

from __future__ import annotations

import http.cookiejar
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from contextlib import redirect_stdout

from brand_discovery.__main__ import main
from brand_discovery.review_queue import (APPROVED, PENDING, REJECTED,
                                          PendingBrandReviews)
from brand_discovery.ui.reviews import build_handler, render_dashboard


def sample(host='python.org', name='Python.org'):
    return {
        'retrieved_url': 'https://' + host + '/',
        'retrieved_at_utc': '2026-11-20T02:00:00+00:00',
        'website_html_sha256': 'a' * 64,
        'reference_bkb': {'csv_sha256': 'b' * 64},
        'precheck': {'status': 'NOT_FOUND'},
        'recognition': {'identity_verified': False},
        'handoff': {'ready_for_staging': False},
        'discovery': {'status': 'EVIDENCE_COLLECTED_NEEDS_INDEPENDENT_VERIFICATION',
                      'candidate_profile': {'name_hint': name,
                                            'description_hint': 'Local operator evidence only'}},
        'online_search': {'status': 'SEARCHED',
                          'entity_resolution': {'primary_entity_qid': 'Q28865'},
                          'entities': [{'wikidata_id': 'Q28865', 'label': 'Python',
                                        'official_website_claims': ['https://www.python.org/']}]},
    }


@contextmanager
def live_server(store, token='random-secret-for-test'):
    server = ThreadingHTTPServer(('127.0.0.1', 0), build_handler(store, token))
    worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
    worker.start()
    try:
        yield 'http://127.0.0.1:' + str(server.server_port), token
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


class ReviewUiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = PendingBrandReviews(self.root)
        bkb = self.root / 'Input_BIR' / 'BKB' / 'brands.csv'
        bkb.parent.mkdir(parents=True)
        bkb.write_bytes(b'immutable-bkb')
        self.bkb = bkb
        self.store.collect(sample())
        self.row_id = self.store.load()['candidates'][0]['candidate_id']

    @staticmethod
    def open_session(base, token):
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        content = opener.open(base + '/?token=' + token).read().decode('utf8')
        return opener, content

    def post(self, opener, base, token, action='approve', note='Needs independent verification', ident=None):
        body = urllib.parse.urlencode({'id': ident or self.row_id, 'action': action,
                                       'note': note, 'csrf': token}).encode('utf8')
        request = urllib.request.Request(base + '/decision', data=body, method='POST',
                                         headers={'Content-Type': 'application/x-www-form-urlencoded',
                                                  'Origin': base})
        return opener.open(request)

    def test_browser_renders_pending_evidence_and_does_not_modify_bkb(self):
        """TestId=TC-UC-005-S01-007: list + evidence in local dashboard."""
        with live_server(self.store) as (base, token):
            opener, page = self.open_session(base, token)
            self.assertIn('Python.org', page)
            self.assertNotIn('action="/decision"', page)
            page = opener.open(base + '/?tab=review').read().decode('utf8')
            self.assertIn('Python.org', page)
            self.assertIn('Q28865', page)
            self.assertIn('Chờ duyệt', page)
            self.assertIn('Duyệt để xác minh tiếp', page)
            self.assertIn('https://www.python.org/', page)
            self.assertIn('Quyết định này không xác minh danh tính', page)
        self.assertEqual(self.bkb.read_bytes(), b'immutable-bkb')
        self.assertEqual(self.store.pending()['summary']['pending'], 1)

    def test_empty_queue_has_clear_next_step(self):
        """TestId=TC-UC-005-S01-007: zero candidates is not a broken screen."""
        page = render_dashboard({'schema_version': '1.0', 'candidates': []})
        self.assertIn('Chưa có website', page)
        self.assertNotIn('name="action" value="approve"', page)

    def test_explicit_approval_changes_queue_only_and_cannot_be_overwritten(self):
        """TestId=TC-UC-005-S01-008: explicit operator decision has no BKB effect."""
        with live_server(self.store) as (base, token):
            opener, _ = self.open_session(base, token)
            page = self.post(opener, base, token).read().decode('utf8')
            self.assertIn('Đã duyệt', page)
            self.assertNotIn('name="action" value="approve"', page)
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self.post(opener, base, token)
            self.assertEqual(ctx.exception.code, 409)
        row = self.store.load()['candidates'][0]
        self.assertEqual(row['review_status'], APPROVED)
        self.assertEqual(row['decision']['note'], 'Needs independent verification')
        self.assertFalse(row['identity_verified'])
        self.assertFalse(row['ready_for_staging'])
        self.assertEqual(self.bkb.read_bytes(), b'immutable-bkb')

    def test_rejection_is_not_brand_update(self):
        """TestId=TC-UC-005-S01-008: rejection remains queue-local."""
        with live_server(self.store) as (base, token):
            opener, _ = self.open_session(base, token)
            page = self.post(opener, base, token, action='reject', note='Incorrect entity').read().decode('utf8')
            self.assertIn('Đã từ chối', page)
        self.assertEqual(self.store.load()['candidates'][0]['review_status'], REJECTED)
        self.assertEqual(self.bkb.read_bytes(), b'immutable-bkb')

    def test_unauthorized_post_origin_and_wrong_csrf_are_blocked(self):
        """TestId=TC-UC-005-S01-009: denial is server-side, not hidden control."""
        with live_server(self.store) as (base, token):
            no_cookie = urllib.request.build_opener()
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self.post(no_cookie, base, token)
            self.assertEqual(ctx.exception.code, 403)
            opener, _ = self.open_session(base, token)
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self.post(opener, base, 'wrong-csrf')
            self.assertEqual(ctx.exception.code, 403)
            data = urllib.parse.urlencode({'id': self.row_id, 'action': 'reject',
                                           'note': 'CSRF attempt', 'csrf': token}).encode()
            req = urllib.request.Request(base + '/decision', data=data, method='POST',
                                         headers={'Content-Type': 'application/x-www-form-urlencoded',
                                                  'Origin': 'https://evil.example'})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(req)
            self.assertEqual(ctx.exception.code, 403)
        self.assertEqual(self.store.load()['candidates'][0]['review_status'], PENDING)

    def test_missing_review_note_fails_closed(self):
        with live_server(self.store) as (base, token):
            opener, _ = self.open_session(base, token)
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self.post(opener, base, token, note='  ')
            self.assertEqual(ctx.exception.code, 409)
        self.assertEqual(self.store.load()['candidates'][0]['review_status'], PENDING)

    def test_untrusted_candidate_text_is_escaped(self):
        """TestId=TC-UC-005-S01-009: HTML and QID never become executable code."""
        self.store.collect(sample(name='<img src=x onerror=alert(1)>'))
        page = render_dashboard(self.store.load(), csrf='safe-csrf', view='review')
        self.assertIn('&lt;img src=x onerror=alert(1)&gt;', page)
        row = self.store.load()['candidates'][0]
        row['name_hint'] = '<img src=x onerror=alert(1)>'
        row['wikidata_p856_url_hints'] = ['javascript:alert(1)', 'https://good.example/?q=<x>']
        row['risk_flags'] = ['<script>alert(1)</script>']
        html = render_dashboard({'schema_version': '1.0', 'candidates': [row]}, csrf='{{CSRF}}', view='review')
        self.assertNotIn('<img src=x', html)
        self.assertNotIn('<script>alert', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertNotIn('href="javascript:', html)
        self.assertIn('&lt;img', html)
        self.assertEqual(self.bkb.read_bytes(), b'immutable-bkb')

    def test_corrupt_queue_is_not_served_or_overwritten(self):
        """TestId=TC-UC-005-S01-009: invalid queue yields safe error."""
        self.store.path.write_text('{not-json', encoding='utf8')
        with live_server(self.store) as (base, token):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self.open_session(base, token)
            self.assertEqual(ctx.exception.code, 503)
        self.assertEqual(self.store.path.read_text('utf8'), '{not-json')
        self.assertEqual(self.bkb.read_bytes(), b'immutable-bkb')

    def test_cli_review_ui_is_standalone_and_no_crawl(self):
        """TestId=TC-UC-005-S01-007: UI can be opened without models or network."""
        with patch('brand_discovery.__main__._PROJECT_ROOT', self.root):
            with patch('brand_discovery.ui.reviews.start_review_server') as start:
                with redirect_stdout(StringIO()):
                    self.assertEqual(main(['--review-ui']), 0)
                start.assert_called_once_with(self.root)


if __name__ == '__main__':
    unittest.main()
