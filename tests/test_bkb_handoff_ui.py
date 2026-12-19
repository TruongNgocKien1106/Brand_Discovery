"""HTTP review -> preview -> export acceptance; localhost-only and BKB immutable."""

from __future__ import annotations

import hashlib
import http.cookiejar
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from http.server import ThreadingHTTPServer
from contextlib import contextmanager

from brand_discovery.bkb_handoff import BkbHandoffDrafts
from brand_discovery.review_queue import PendingBrandReviews
from brand_discovery.ui.reviews import build_handler
from test_bkb_handoff import CSV, observed, proposed


@contextmanager
def local_server(store):
    token = 'test-token-private-123'
    server = ThreadingHTTPServer(('127.0.0.1', 0), build_handler(store, token))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', token
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def post(opener, base, endpoint, form, origin=None):
    payload = urllib.parse.urlencode(form).encode('utf-8')
    req = urllib.request.Request(base + endpoint, data=payload, method='POST',
                                 headers={'Content-Type': 'application/x-www-form-urlencoded',
                                          'Origin': origin if origin is not None else base})
    return opener.open(req)


class HandoffUiTests(unittest.TestCase):
    def setUp(self):
        context = tempfile.TemporaryDirectory()
        self.addCleanup(context.cleanup)
        self.root = Path(context.name)
        self.bkb = self.root/'Input_BIR'/'BKB'/'brands_summary.csv'
        self.bkb.parent.mkdir(parents=True)
        self.bkb.write_bytes(CSV)
        self.queue = PendingBrandReviews(self.root)
        self.queue.collect(observed(hashlib.sha256(CSV).hexdigest()))
        self.ident = self.queue.pending()['candidates'][0]['candidate_id']

    def test_manual_preview_export_and_bkb_not_changed(self):
        """TestId=TC-UC-005-S02-008: local UI shows proposal, preview and confirmation."""
        with local_server(self.queue) as (base, token):
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            page = opener.open(base + '/?token=' + token).read().decode('utf8')
            self.assertNotIn('Prepare a manual BKB change request', page)
            post(opener, base, '/decision', {'id': self.ident, 'action': 'approve',
                                              'note': 'Reviewed, verification still needed', 'csrf': token})
            page = opener.open(base + '/?id=' + self.ident).read().decode('utf8')
            self.assertIn('Prepare a manual BKB change request', page)
            self.assertIn('Propose a new brand', page)
            self.assertIn('Propose a link to an existing BKB brand', page)
            fields = proposed()
            form = {'id': self.ident, 'csrf': token, **fields}
            html = post(opener, base, '/preview', form).read().decode('utf8')
            self.assertIn('Preview — NO BKB files will be changed', html)
            self.assertIn('Confirm and export draft', html)
            self.assertFalse((self.root/'output'/'bkb_change_requests').exists())
            preview_hash = re.search(r'name="preview_sha256" value="([0-9a-f]{64})"', html).group(1)
            form['preview_sha256'] = preview_hash
            final = post(opener, base, '/export', form).read().decode('utf8')
            self.assertIn('Draft exported (not published)', final)
            self.assertIn('BKB updated: NO', final)
            self.assertEqual(BkbHandoffDrafts(self.queue).existing(self.ident)['proposal']['entity_name'], 'Python.org')
        self.assertEqual(self.bkb.read_bytes(), CSV)
        self.assertFalse(self.queue.load()['candidates'][0]['identity_verified'])

    def test_export_rejects_unreviewed_or_stale_preview_and_csrf(self):
        """TestId=TC-UC-005-S02-009: no blind export, CSRF bypass or stale preview."""
        with local_server(self.queue) as (base, token):
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            opener.open(base + '/?token=' + token).read()
            fields = {'id': self.ident, 'csrf': token, **proposed(), 'preview_sha256': 'b' * 64}
            with self.assertRaises(urllib.error.HTTPError) as denied:
                post(opener, base, '/export', fields)
            self.assertEqual(denied.exception.code, 409)
            post(opener, base, '/decision', {'id': self.ident, 'action': 'approve',
                                             'note': 'Reviewed', 'csrf': token})
            with self.assertRaises(urllib.error.HTTPError) as denied:
                post(opener, base, '/export', fields)
            self.assertEqual(denied.exception.code, 409)
            with self.assertRaises(urllib.error.HTTPError) as denied:
                post(opener, base, '/preview', {'id': self.ident, 'csrf': 'bad', **proposed()})
            self.assertEqual(denied.exception.code, 403)
            with self.assertRaises(urllib.error.HTTPError) as denied:
                post(opener, base, '/preview', {'id': self.ident, 'csrf': token, **proposed()},
                     origin='http://attacker.test')
            self.assertEqual(denied.exception.code, 403)
        self.assertFalse((self.root/'output'/'bkb_change_requests').exists())
        self.assertEqual(self.bkb.read_bytes(), CSV)


if __name__ == '__main__':
    unittest.main()
