"""Offline checks for opt-in 1000-site sample review and media isolation."""

from __future__ import annotations

import http.cookiejar
import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from brand_discovery.__main__ import main
from brand_discovery.catalog import BrandCatalog
from brand_discovery.bir_explanation import (DECISION_SHAP_METHOD, GROUP_FEATURES,
                                              decision_explanation, valid_decision_explanation)
from brand_discovery.live_review import (BIR_BKB_CONTRACT, bir_verdict,
                                         observed_bkb_status, recognize_url)
from brand_discovery.visual_capture import VisualCapture
from brand_discovery.review_queue import PendingBrandReviews
from brand_discovery.review_samples import (SAMPLE_SITES, ReviewSampleStore,
                                            collect_review_samples)
from brand_discovery.ui.reviews import build_handler, render_dashboard
from brand_discovery.web import WebFetchError, WebResponse, validate_https_url
from http.server import ThreadingHTTPServer


def raster(fmt='PNG'):
    image = Image.new('RGB', (64, 48), 'blue')
    output = io.BytesIO()
    image.save(output, format=fmt)
    return output.getvalue()


class FakeFetcher:
    def fetch_html(self, url):
        if 'beta.example' in url:
            raise WebFetchError('WEB_HTTP_STATUS_429')
        html = ('<title>Alpha Brand</title><meta property="og:site_name" content="Alpha">'
                '<meta property="og:image" content="https://alpha.example/logo.png">'
                '<meta name="description" content="Unverified page description">')
        return WebResponse(url, html.encode('utf8'), 'text/html', 200)

    def fetch_image(self, url):
        return WebResponse(url, raster(), 'image/png', 200)


class FixtureBir:
    role = 'BIR'
    visual_capture = True

    def predict_page(self, data, *, url, html_bytes, visual=None):
        decision = 'MATCHED' if 'alpha.example' in url else 'UNKNOWN'
        return {'role': 'BIR', 'status': 'UNKNOWN', 'research_only': True,
                'research_decision': decision, 'brand_id_hint': 'lookup:Q1',
                'brand_name_hint': 'Alpha', 'research_probability_not_validated_for_url': .5,
                'feature_mode': 'DINOV2_AND_CLASSIC_LOGO'}


def recognition_fixture(row, verdict, status):
    row.update({'recognition_contract': BIR_BKB_CONTRACT, 'sample_status': 'FETCHED',
                'bkb_status': status, 'bir': {'role': 'BIR', 'status': 'UNKNOWN', 'research_only': True,
                    'research_decision': verdict, 'brand_id_hint': 'lookup:Q1', 'brand_name_hint': 'Alpha'},
                'classification_reason': ('BIR_MATCH_IN_BKB' if status == 'POSSIBLE_EXISTING' else
                                          'BIR_UNKNOWN_NO_BKB_CANDIDATE' if status == 'NOT_FOUND' else 'BIR_AMBIGUOUS'),
                'bkb_candidates': [{'brand_id': 'lookup:Q1', 'name': 'Alpha'}] if status == 'POSSIBLE_EXISTING' else [],
                'precheck_status': 'NOT_FOUND', 'search_status': 'SEARCHED',
                'identity_verified': False, 'ready_for_staging': False})
    return row


@contextmanager
def live_server(store, token='sample-test-secret'):
    server = ThreadingHTTPServer(('127.0.0.1', 0), build_handler(store, token))
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
    thread.start()
    try:
        yield 'http://127.0.0.1:' + str(server.server_port), token
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class ReviewSamplesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        target = self.root / 'Input_BIR/BKB/brands_summary.csv'
        target.parent.mkdir(parents=True)
        target.write_text('brand_id,name,logo_count,logo_files\nlookup:Q1,Alpha,0,[]\n', encoding='utf8')
        self.bkb = target
        self.store = PendingBrandReviews(self.root)

    def collect(self, sites=None, *, fetcher=None, model=None, search=None, on_progress=None):
        model = model or FixtureBir()
        if search is None:
            search = Mock()
            search.search.return_value = {'status': 'SEARCHED', 'entities': []}
        with (patch('brand_discovery.live_review.BirResearchModel', return_value=model) as load,
              patch('brand_discovery.live_review.PublicHttpsFetcher', return_value=fetcher or FakeFetcher()),
              patch('brand_discovery.live_review.configured_unknown_search', return_value=search) as configure,
              patch('brand_discovery.visual_capture.capture_visual', return_value=VisualCapture(raster('JPEG'), 'Fixture OCR', 'INJECTED'))):
            summary = collect_review_samples(self.root, sites=sites or self.samples(), on_progress=on_progress)
        load.assert_called_once()
        self.assertFalse(configure.call_args.kwargs['allow_paid_fallback'])
        return summary

    def samples(self):
        return (('Alpha', 'https://alpha.example/'), ('Beta', 'https://beta.example/'))

    def test_public_trial_targets_are_exactly_1000_unique_https_sites(self):
        """TestId=TC-UC-005-S04-001: 1000 distinct bounded opt-in HTTPS targets."""
        from urllib.parse import urlsplit
        self.assertEqual(len(SAMPLE_SITES), 1000)
        self.assertEqual(len({urlsplit(validate_https_url(url)).hostname.removeprefix("www.")
                              for _, url in SAMPLE_SITES}), 1000)
        for name, url in SAMPLE_SITES:
            self.assertTrue(name.strip())
            self.assertTrue(url.startswith('https://'))

    def test_trial_capture_is_real_or_failed_and_never_enters_review_queue(self):
        """TestId=TC-UC-005-S04-002: actual fetched media, BKB read-only, partial failure truthful."""
        before = self.bkb.read_bytes()
        completed = []
        def on_progress(index, total, url):
            stored = ReviewSampleStore(self.root).load()['samples']
            self.assertEqual(sum(row['sample_status'] != 'NOT_RUN' for row in stored), index)
            completed.append((index, total))
        model = FixtureBir()
        model.predict_page = Mock(wraps=model.predict_page)
        summary = self.collect(model=model, on_progress=on_progress)
        model.predict_page.assert_called_once()
        self.assertEqual(summary['bir_inferred'], 1)
        self.assertEqual(summary['bir_no_verdict'], 1)
        self.assertEqual((summary['bkb_possible_existing'], summary['bkb_not_found'], summary['bkb_unknown']), (1, 0, 1))
        self.assertEqual(completed, [(1, 2), (2, 2)])
        rows = ReviewSampleStore(self.root).load()['samples']
        self.assertEqual((summary['total'], summary['fetched'], summary['not_verified']), (2, 1, 1))
        self.assertEqual(rows[0]['sample_status'], 'FETCHED')
        self.assertEqual(observed_bkb_status(rows[0]), 'POSSIBLE_EXISTING')
        self.assertEqual(bir_verdict(rows[0]), 'MATCHED')
        self.assertIn('logo', rows[0]['visual_assets'])
        self.assertIn('screenshot', rows[0]['visual_assets'])
        self.assertEqual(rows[1]['sample_status'], 'NOT_VERIFIED')
        self.assertEqual(rows[1]['fetch_error'], 'WEB_HTTP_STATUS_429')
        self.assertEqual(summary['failure_reasons'], {'WEB_HTTP_STATUS_429': 1})
        self.assertFalse(rows[1]['visual_assets'])
        self.assertFalse(rows[0]['identity_verified'])
        self.assertEqual(self.store.load()['candidates'], [])
        self.assertEqual(self.bkb.read_bytes(), before)
        self.assertFalse(summary['bkb_mutated'])
        self.assertFalse(summary['review_queue_mutated'])

    def test_home_shows_bkb_recognition_only_and_assets_stay_authenticated(self):
        """TestId=TC-UC-005-S04-003: filtered list/detail, matched brands recognition-only, safe media."""
        class WhiteLogoFetcher(FakeFetcher):
            def fetch_image(self, url):
                image = Image.new('RGBA', (64, 48), (255, 255, 255, 0))
                image.paste((255, 255, 255, 255), (8, 16, 56, 32))
                stream = io.BytesIO()
                image.save(stream, format='PNG')
                return WebResponse(url, stream.getvalue(), 'image/png', 200)

        self.collect(fetcher=WhiteLogoFetcher())
        row = ReviewSampleStore(self.root).load()['samples'][0]
        self.assertEqual(row['bir']['feature_mode'], 'DINOV2_AND_CLASSIC_LOGO')
        ident = row['candidate_id']
        with live_server(self.store) as (base, token):
            with self.assertRaises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(base + '/review.js')
            self.assertEqual(err.exception.code, 403)
            with self.assertRaises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(base + '/asset/' + ident + '/logo')
            self.assertEqual(err.exception.code, 403)
            opener = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            opener.open(base + '/?token=' + token).read()
            page = opener.open(base + '/?id=' + ident).read().decode('utf8')
            self.assertIn('Brand Discovery | Nhận diện', page)
            self.assertIn('Alpha', page)
            self.assertNotIn('data-group="unknown"', page)
            self.assertIn('Không rõ (1)', page)
            self.assertIn('class="tag bkb-existing"', page)
            self.assertIn('>Có</span>', page)
            self.assertIn('<dt>Kết quả BKB</dt><dd>Có · Có ứng viên trong BKB, chưa xác minh danh tính</dd>', page)
            self.assertIn('<dt>Ứng viên BKB</dt><dd>Alpha</dd>', page)
            self.assertIn('<dt>BIR (nghiên cứu)</dt><dd>Khớp (MATCHED)</dd>', page)
            self.assertNotIn('Đặc trưng BIR', page)
            self.assertNotIn('DINOV2_AND_CLASSIC_LOGO', page)
            self.assertIn('--logo-backdrop:#767676', page)
            self.assertIn('class="item-logo"', page)
            self.assertIn('class="evidence-open logo-preview"', page)
            self.assertNotIn('<dt>Loại thực thể (gợi ý)</dt>', page)
            self.assertIn('width:min(220px,100%);height:156px', page)
            self.assertNotIn('Chưa phân loại', page)
            self.assertIn('data-preview=', page)
            self.assertIn('id="image-viewer"', page)
            self.assertIn('id="fact-window"', page)
            self.assertIn('aria-controls="fact-viewer"', page)
            self.assertIn('id="fact-viewer"', page)
            self.assertIn('.facts{', page)
            self.assertIn('font:20px', page)
            self.assertNotIn('>100 mẫu thử</a>', page)
            self.assertIn('href="/?tab=live">Nhận diện thực tế</a>', page)
            self.assertNotIn('href="/?tab=review">', page)
            self.assertNotIn('action="/decision"', page)
            self.assertIn('max-width:none', page)
            self.assertIn('logo-preview', page)
            self.assertIn('screenshot-open', page)
            self.assertNotIn('<img loading="lazy" alt="Ảnh HTML cô lập"', page)
            unknown_page = opener.open(base + '/?tab=recognition&group=unknown').read().decode('utf8')
            self.assertIn('Xem nguyên nhân', unknown_page)
            self.assertIn('Máy chủ giới hạn tần suất (HTTP 429)', unknown_page)
            self.assertIn('beta.example', unknown_page)
            self.assertIn('class="tag bkb-unknown"', unknown_page)
            self.assertIn('>Không rõ</span>', unknown_page)
            self.assertIn('<dt>Kết quả BKB</dt><dd>Không rõ · Chưa đủ kết quả đối chiếu</dd>', unknown_page)
            self.assertIn('<dt>Lỗi thu thập</dt>', unknown_page)
            self.assertNotIn('data-group="existing"', unknown_page)
            self.assertNotIn('name="action" value="approve"', page)
            self.assertNotIn('action="/preview"', page)
            self.assertNotIn('zoom:0.', page)
            self.assertIn("script-src 'self'", opener.open(base + '/').headers['Content-Security-Policy'])
            js = opener.open(base + '/review.js')
            self.assertEqual(js.headers['Content-Type'], 'text/javascript; charset=utf-8')
            self.assertIn(b'showModal()', js.read())
            logo_bytes = opener.open(base + '/asset/' + ident + '/logo').read()
            self.assertTrue(logo_bytes.startswith(b'\x89PNG'))
            with Image.open(io.BytesIO(logo_bytes)) as logo:
                self.assertEqual(logo.getpixel((0, 0))[3], 0)
                self.assertEqual(logo.getpixel((32, 24)), (255, 255, 255, 255))
            self.assertTrue(opener.open(base + '/asset/' + ident + '/screenshot').read().startswith(b'\xff\xd8'))
            payload = urllib.parse.urlencode({'id': ident, 'action': 'approve', 'note': 'Wrong route',
                                              'csrf': token}).encode()
            req = urllib.request.Request(base + '/decision', data=payload, method='POST',
                                         headers={'Content-Type': 'application/x-www-form-urlencoded',
                                                  'Origin': base})
            with self.assertRaises(urllib.error.HTTPError) as err:
                opener.open(req)
            self.assertEqual(err.exception.code, 409)
        self.assertEqual(self.store.load()['candidates'], [])

    def test_unknown_fetched_website_can_be_proposed_then_reviewed_in_child(self):
        """TestId=TC-UC-005-S04-006: explicit proposal creates pending queue, never BKB."""
        class UnknownFetcher(FakeFetcher):
            def fetch_html(self, url):
                html = ('<title>Gamma</title><meta property="og:image" '
                        'content="https://gamma.example/logo.png">')
                return WebResponse(url, html.encode('utf8'), 'text/html', 200)

        unchanged = self.bkb.read_bytes()
        self.collect((('Gamma', 'https://gamma.example/'),), fetcher=UnknownFetcher())
        row = ReviewSampleStore(self.root).load()['samples'][0]
        self.assertEqual(row['bkb_status'], 'NOT_FOUND')
        with live_server(self.store) as (base, token):
            opener = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            opener.open(base + '/?token=' + token)
            page = opener.open(base + '/?id=' + row['candidate_id']).read().decode('utf8')
            self.assertIn('action="/propose"', page)
            self.assertNotIn('action="/decision"', page)
            self.assertNotIn('>100 mẫu thử</a>', page)
            self.assertIn('href="/?tab=live">Nhận diện thực tế</a>', page)
            self.assertNotIn('href="/?tab=review">', page)
            self.assertNotIn('action="/decision"', page)

            def post(path, fields, csrf=token):
                req = urllib.request.Request(base + path,
                    data=urllib.parse.urlencode({'csrf': csrf, **fields}).encode('utf8'),
                    method='POST', headers={'Content-Type': 'application/x-www-form-urlencoded',
                                            'Origin': base})
                return opener.open(req)

            with self.assertRaises(urllib.error.HTTPError) as err:
                post('/propose', {'id': row['candidate_id']}, csrf='bad-csrf')
            self.assertEqual(err.exception.code, 403)
            self.assertEqual(self.store.load()['candidates'], [])
            result = post('/propose', {'id': row['candidate_id']})
            self.assertIn('tab=review', result.url)
            page = result.read().decode('utf8')
            self.assertIn('Brand Discovery | Hồ sơ duyệt', page)
            self.assertNotIn('<section class="board-column"', page)
            self.assertIn('action="/decision"', page)
            self.assertNotIn('action="/propose"', page)
            reviews = self.store.load()['candidates']
            self.assertEqual(len(reviews), 1)
            self.assertEqual(reviews[0]['source_sample_id'], row['candidate_id'])
            self.assertEqual(reviews[0]['review_status'], 'PENDING_REVIEW')
            self.assertIn('logo', reviews[0]['visual_assets'])
            self.assertIn('screenshot', reviews[0]['visual_assets'])
            self.assertEqual(page.count('data-search='), 0)
            self.assertIn('Quay lại nhận diện', page)
            self.assertIn('/asset/' + reviews[0]['candidate_id'] + '/logo', page)
            self.assertNotIn('/asset/' + row['candidate_id'] + '/logo', page)
            recognition = opener.open(base + '/?tab=recognition&id=' + row['candidate_id']).read().decode('utf8')
            self.assertNotIn('action="/decision"', recognition)
            self.assertNotIn('action="/preview"', recognition)
            self.assertIn('Mở hồ sơ duyệt', recognition)
            post('/propose', {'id': row['candidate_id']})
            self.assertEqual(len(self.store.load()['candidates']), 1)
            page = post('/decision', {'id': reviews[0]['candidate_id'],
                'action': 'approve', 'note': 'Independent verification required'}).read().decode('utf8')
            self.assertIn('Soạn yêu cầu BKB', page)
            self.assertIn('action="/preview"', page)
            self.assertNotIn('action="/propose"', page)
            self.assertEqual(self.store.load()['candidates'][0]['review_status'],
                             'APPROVED_FOR_FURTHER_VERIFICATION')
            with self.assertRaises(urllib.error.HTTPError) as err:
                post('/decision', {'id': reviews[0]['candidate_id'],
                    'action': 'reject', 'note': 'Cannot overwrite'})
            self.assertEqual(err.exception.code, 409)
        self.assertEqual(self.bkb.read_bytes(), unchanged)
        self.assertFalse(self.store.load()['candidates'][0]['identity_verified'])

    def test_recognized_unfetched_stale_and_forged_proposals_are_denied(self):
        """TestId=TC-UC-005-S04-007: server-side BKB and evidence eligibility."""
        unchanged = self.bkb.read_bytes()
        self.collect()
        rows = ReviewSampleStore(self.root).load()['samples']
        with live_server(self.store) as (base, token):
            opener = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            opener.open(base + '/?token=' + token)
            for ident in (rows[0]['candidate_id'], rows[1]['candidate_id'],
                          'sample-' + '0' * 20, 'review-' + '1' * 20):
                req = urllib.request.Request(base + '/propose',
                    data=urllib.parse.urlencode({'csrf': token, 'id': ident}).encode('utf8'),
                    method='POST', headers={'Content-Type': 'application/x-www-form-urlencoded',
                                            'Origin': base})
                with self.assertRaises(urllib.error.HTTPError) as err:
                    opener.open(req)
                self.assertEqual(err.exception.code, 409)
        self.assertEqual(self.store.load()['candidates'], [])
        self.assertEqual(self.bkb.read_bytes(), unchanged)

        class UnknownFetcher(FakeFetcher):
            def fetch_html(self, url):
                return WebResponse(url, b'<title>Gamma</title>', 'text/html', 200)
        self.collect((('Gamma', 'https://gamma.example/'),), fetcher=UnknownFetcher())
        ident = ReviewSampleStore(self.root).load()['samples'][0]['candidate_id']
        self.bkb.write_bytes(unchanged + b'\n')
        with self.assertRaisesRegex(ValueError, 'SNAPSHOT_CHANGED'):
            self.store.propose_sample(ident)
        self.assertEqual(self.store.load()['candidates'], [])

    def test_home_coalesces_www_variants_and_keeps_prior_decision(self):
        """TestId=TC-UC-005-S04-008: one recognition item and scoped review evidence; prior decisions survive."""
        from brand_discovery.review_queue import PENDING
        from brand_discovery.ui.reviews import _home_entries
        existing = {'candidate_id': 'review-' + '1' * 20, 'site_host': 'www.gamma.example',
                    'site_url': 'https://www.gamma.example/', 'review_status': PENDING}
        row = {'candidate_id': 'sample-' + '2' * 20, 'site_host': 'gamma.example',
               'site_url': 'https://gamma.example/', 'sample_only': True,
               'sample_status': 'FETCHED', 'bkb_status': 'NOT_FOUND', 'visual_assets': {}}
        recognition_fixture(row, 'UNKNOWN', 'NOT_FOUND')
        combined = _home_entries({'candidates': [existing]}, {'samples': [row]})
        self.assertEqual(len(combined), 1)
        self.assertEqual(combined[0]['_review']['candidate_id'], existing['candidate_id'])
        page = render_dashboard({'candidates': [existing]}, samples={'samples': [row]})
        self.assertNotIn('action="/propose"', page)
        self.assertNotIn('action="/decision"', page)
        self.assertIn('Mở hồ sơ duyệt', page)
        self.assertEqual(page.count('data-search='), 1)
        review_page = render_dashboard({'candidates': [existing]}, samples={'samples': [row]}, view='review')
        self.assertIn('action="/decision"', review_page)
        self.assertEqual(review_page.count('data-search='), 0)
        self.assertNotIn('<section class="board-column"', review_page)

    def test_recognized_bkb_sample_cannot_decide_even_with_legacy_queue_record(self):
        """TestId=TC-UC-005-S04-009: BKB candidate blocks forged review form server-side."""
        from brand_discovery.review_queue import PENDING
        self.collect()
        row = ReviewSampleStore(self.root).load()['samples'][0]
        old = {'candidate_id': 'review-' + '1' * 20, 'site_host': row['site_host'],
               'site_url': row['site_url'], 'review_status': PENDING,
               'name_hint': row['seed_label'], 'identity_verified': False,
               'ready_for_staging': False}
        self.store._write({'schema_version': '1.0', 'candidates': [old]})
        with live_server(self.store) as (base, token):
            opener = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            opener.open(base + '/?token=' + token)
            page = opener.open(base + '/?id=' + row['candidate_id']).read().decode('utf8')
            self.assertEqual(page.count('data-search='), 1)
            self.assertNotIn('action="/propose"', page)
            self.assertNotIn('action="/decision"', page)
            review_page = opener.open(base + '/?tab=review&id=' + old['candidate_id']).read().decode('utf8')
            self.assertEqual(review_page.count('data-search='), 0)
            self.assertNotIn('action="/decision"', review_page)
            self.assertNotIn('action="/preview"', review_page)
            self.assertIn('Không thể duyệt/xuất yêu cầu', review_page)
            request = urllib.request.Request(base + '/decision',
                data=urllib.parse.urlencode({'id': old['candidate_id'], 'action': 'approve',
                     'note': 'Forged action', 'csrf': token}).encode('utf8'),
                method='POST', headers={'Content-Type': 'application/x-www-form-urlencoded',
                                        'Origin': base})
            with self.assertRaises(urllib.error.HTTPError) as err:
                opener.open(request)
            self.assertEqual(err.exception.code, 409)
        self.assertEqual(self.store.load()['candidates'][0]['review_status'], PENDING)

    def test_failure_diagnostics_retain_safe_codes_and_original_site_labels(self):
        """TestId=TC-UC-005-S04-002: grouping uses persisted failures, not speculative site diagnoses."""
        from brand_discovery.review_samples import failure_label, sample_failure_counts, _safe_fetch_error
        from brand_discovery.web import PublicHttpsFetcher, WebSafetyError
        self.assertEqual(failure_label('WEB_HTTP_STATUS_403'), 'Máy chủ từ chối truy cập (HTTP 403)')
        self.assertEqual(failure_label('ROBOTS_HTTP_STATUS_429'), 'robots.txt trả HTTP 429')
        self.assertEqual(failure_label('WEB_REQUEST_TIMEOUT'), 'Máy chủ không phản hồi đúng hạn')
        err = WebFetchError('WEB_REQUEST_FAILED')
        err.__cause__ = TimeoutError('private network trace: x')
        self.assertEqual(_safe_fetch_error(err), 'WEB_REQUEST_TIMEOUT')
        self.assertNotIn('private network', _safe_fetch_error(err))
        fetcher = PublicHttpsFetcher(delay_seconds=0)
        with patch.object(fetcher, '_request', return_value=WebResponse(
                'https://alpha.example/robots.txt', b'', 'text/plain', 403)):
            with self.assertRaisesRegex(WebSafetyError, 'ROBOTS_HTTP_STATUS_403'):
                fetcher._allow_by_robots('https://alpha.example/')
        rows = [{'sample_status': 'NOT_VERIFIED', 'fetch_error': 'WEB_HTTP_STATUS_403'},
                {'sample_status': 'NOT_VERIFIED', 'fetch_error': 'ROBOTS_HTTP_STATUS_429'},
                {'sample_status': 'FETCHED', 'fetch_error': 'WEB_HTTP_STATUS_500'}]
        self.assertEqual(sample_failure_counts(rows), {'ROBOTS_HTTP_STATUS_429': 1,
                                                        'WEB_HTTP_STATUS_403': 1})

    def test_sample_output_symlink_or_invalid_json_fails_closed(self):
        """TestId=TC-UC-005-S04-004: only guarded output and valid sample IDs are served."""
        store = ReviewSampleStore(self.root)
        store.output.mkdir()
        store.path.write_text('{not-json', encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'CORRUPT'):
            self.collect()
        store.path.unlink()
        try:
            store.path.symlink_to(self.bkb)
        except (OSError, NotImplementedError):
            self.skipTest('Symlinks unavailable')
        with self.assertRaisesRegex(ValueError, 'REDIRECT_DENIED'):
            store.load()

    def test_thousand_sample_store_and_home_partition(self):
        """TestId=TC-UC-005-S04-010: 1000 rows retained; group counts and one selected list."""
        from brand_discovery.review_samples import _trial_record
        from brand_discovery.ui.reviews import _home_entries, _home_group
        rows = [_trial_record(label, url) for label, url in SAMPLE_SITES]
        for i, row in enumerate(rows):
            row['description_hint'] = 'Detailed unverified webpage claim. ' * 20
            if i % 4 < 2:
                recognition_fixture(row, ('MATCHED', 'UNKNOWN')[i % 4], ('POSSIBLE_EXISTING', 'NOT_FOUND')[i % 4])
            else:
                row['sample_status'] = ('NOT_RUN', 'NOT_VERIFIED')[i % 4 - 2]
        document = {'schema_version': '1.0', 'samples': rows}
        samples = ReviewSampleStore(self.root)
        samples.save(document)
        self.assertGreater(samples.path.stat().st_size, 1024 * 1024)
        self.assertEqual(samples.load(), document)
        queue = {'candidates': []}
        combined = _home_entries(queue, document)
        self.assertEqual([sum(_home_group(row) == group for row in combined)
                          for group in ('existing', 'not_found', 'unknown')], [250, 250, 500])
        for group, title, number in (('existing', 'Có', 250), ('not_found', 'Không có', 250), ('unknown', 'Không rõ', 500)):
            page = render_dashboard(queue, samples=document, group=group)
            self.assertEqual(page.count('data-search='), number)
            self.assertEqual(page.count(f'data-group="{group}"'), number)
            self.assertIn(f'value="{group}" selected>{title} ({number})', page)
            self.assertEqual(page.count(f'>{title}</span>'), number + 1)
            self.assertIn(f'<dt>Kết quả BKB</dt><dd>{title} · ', page)
            self.assertIn('id="queue-search"', page)
            self.assertIn('grid-template-columns:minmax(250px,30%) minmax(0,1fr)', page)
            self.assertNotIn('<section class="board-column"', page)
            for other in {'existing', 'not_found', 'unknown'} - {group}:
                self.assertNotIn(f'data-group="{other}"', page)
        review_page = render_dashboard(queue, samples=document, view='review')
        self.assertNotIn('data-search=', review_page)
        self.assertIn('Chưa có hồ sơ', review_page)
        self.assertNotIn('action="/propose"', render_dashboard(queue, rows[3]['candidate_id'], samples=document))
        self.assertEqual(self.store.load()['candidates'], [])
        from brand_discovery.ui.reviews import _entity_type_label
        self.assertEqual(_entity_type_label('Organization'), 'Tổ chức')
        self.assertEqual(_entity_type_label('SOFTWARE_PRODUCT'), 'Sản phẩm phần mềm')
        self.assertEqual(_entity_type_label('UNCLASSIFIED'), 'Chưa có thông tin xác định loại')

    def test_trial_cli_stays_standalone(self):
        """TestId=TC-UC-005-S04-005: standalone trial; compact terminal and private runner progress."""
        def collect_samples(root, *, on_progress):
            for index in range(1, 1001):
                on_progress(index, 1000, 'https://example.org/')
            return {'total': 1000, 'fetched': 800, 'not_verified': 200,
                    'bir_inferred': 700, 'bir_no_verdict': 300, 'bkb_mutated': False}
        with patch('brand_discovery.__main__._PROJECT_ROOT', self.root):
            with patch('brand_discovery.review_samples.collect_review_samples', side_effect=collect_samples) as collect:
                with patch('sys.stdout', new_callable=io.StringIO) as stream, patch('sys.stderr', new_callable=io.StringIO) as err:
                    self.assertEqual(main(['--review-samples']), 0)
                    self.assertEqual(len(stream.getvalue().splitlines()), 1)
                    self.assertIn('PARTIAL_NOT_VERIFIED', stream.getvalue())
                    self.assertEqual(err.getvalue(), '')
                collect.assert_called_once()
                with patch('sys.stdout', new_callable=io.StringIO) as stream, patch('sys.stderr', new_callable=io.StringIO):
                    self.assertEqual(main(['--review-samples', '--review-progress-records']), 0)
                    lines = stream.getvalue().splitlines()
                    self.assertEqual(len(lines), 1001)
                    self.assertEqual(lines[0], '[REVIEW_PROGRESS] 1/1000')
                    self.assertEqual(lines[-2], '[REVIEW_PROGRESS] 1000/1000')
                    self.assertEqual(json.loads(lines[-1])['not_verified'], 200)
                with patch('sys.stdout', new_callable=io.StringIO) as stream, patch('sys.stderr', new_callable=io.StringIO) as err:
                    err.isatty = lambda: True
                    self.assertEqual(main(['--review-samples']), 0)
                    self.assertEqual(len(stream.getvalue().splitlines()), 1)
                    self.assertNotIn('\n', err.getvalue())
                    self.assertIn('\r[STAGE] REVIEW_SAMPLES 1000/1000', err.getvalue())
            with patch('sys.stderr', new_callable=io.StringIO):
                with self.assertRaises(SystemExit):
                    main(['--review-samples', '--review-ui'])
                with self.assertRaises(SystemExit):
                    main(['--review-ui', '--review-progress-records'])


    def test_bir_first_classification_is_shared_and_never_promotes_metadata(self):
        """TestId=TC-UC-005-S04-015: shared BIR verdict + BKB conflict/unknown policy for both modes."""
        from brand_discovery.live_review import classify_bir_bkb, LiveObservation
        catalog = BrandCatalog(self.bkb)
        def result(verdict, precheck='NOT_FOUND', candidates=(), brand_id='lookup:Q1', search='SEARCHED'):
            return {'retrieved_url': 'https://gamma.example/', 'website_html_sha256': 'a' * 64,
                    'reference_bkb': {'csv_sha256': catalog.snapshot_sha256},
                    'precheck': {'status': precheck, 'candidates': list(candidates)},
                    'recognition': {'status': 'UNKNOWN', 'identity_verified': False, 'models': [
                        {'role': 'BIR', 'status': 'UNKNOWN', 'research_only': True,
                         'research_decision': verdict, 'brand_id_hint': brand_id}]},
                    'online_search': {'status': search},
                    'discovery': {'status': 'EVIDENCE_COLLECTED_NEEDS_INDEPENDENT_VERIFICATION'},
                    'handoff': {'ready_for_staging': False}}
        existing = [{'brand_id': 'lookup:Q1', 'name': 'Alpha'}]
        cases = [
            (result('MATCHED'), 'POSSIBLE_EXISTING'),
            (result('MATCHED', 'POSSIBLE_EXISTING', existing), 'POSSIBLE_EXISTING'),
            (result('MATCHED', 'POSSIBLE_EXISTING', [{'brand_id': 'lookup:Q2'}]), 'NOT_CHECKED'),
            (result('MATCHED', brand_id='lookup:Q999'), 'NOT_CHECKED'),
            (result('UNKNOWN'), 'NOT_FOUND'),
            (result('UNKNOWN', 'POSSIBLE_EXISTING', existing), 'NOT_CHECKED'),
            (result('UNKNOWN', search='PARTIAL'), 'NOT_CHECKED'),
            (result('AMBIGUOUS', 'POSSIBLE_EXISTING', existing), 'NOT_CHECKED'),
            (result(None, 'POSSIBLE_EXISTING', existing), 'NOT_CHECKED'),
        ]
        for raw, expected in cases:
            status, _, _ = classify_bir_bkb(raw, catalog)
            self.assertEqual(status, expected)
            row = LiveObservation.from_result(raw, {}, catalog=catalog).row
            self.assertEqual(observed_bkb_status(row), expected)
            self.assertFalse(row['identity_verified'])
            self.assertFalse(row['ready_for_staging'])
        # Exercise the real inspect_website route in both operator modes.
        class Model(FixtureBir):
            def predict_page(self, data, *, url, html_bytes, visual=None):
                return {'role': 'BIR', 'status': 'UNKNOWN', 'research_only': True,
                        'research_decision': 'MATCHED', 'brand_id_hint': 'lookup:Q1'}
        class GammaFetcher(FakeFetcher):
            def fetch_html(self, url):
                return WebResponse(url, b'<title>Gamma</title>', 'text/html', 200)
        model = Model()
        model.predict_page = Mock(wraps=model.predict_page)
        search = Mock()
        search.search.return_value = {'status': 'SEARCHED', 'entities': []}
        with (patch('brand_discovery.live_review.BirResearchModel', return_value=model),
              patch('brand_discovery.live_review.PublicHttpsFetcher', return_value=GammaFetcher()),
              patch('brand_discovery.live_review.configured_unknown_search', return_value=search),
              patch('brand_discovery.visual_capture.capture_visual', return_value=VisualCapture(raster('JPEG'), 'Fixture OCR', 'INJECTED'))):
            live = recognize_url(self.root, 'https://gamma.example/')
            summary = collect_review_samples(self.root, sites=(('Gamma', 'https://gamma.example/'),))
        self.assertEqual(model.predict_page.call_count, 2)
        search.search.assert_not_called()
        stored = ReviewSampleStore(self.root).load()['samples'][0]
        self.assertEqual(observed_bkb_status(live.row), 'POSSIBLE_EXISTING')
        self.assertEqual(observed_bkb_status(stored), observed_bkb_status(live.row))
        self.assertEqual(summary['bir_inferred'], 1)
        self.assertEqual(summary['bkb_possible_existing'], 1)

    def test_legacy_metadata_and_failed_inference_cannot_authorize_review(self):
        """TestId=TC-UC-005-S04-016: legacy and missing-verdict rows remain unknown, no review permission."""
        from brand_discovery.review_samples import _trial_record
        row = _trial_record('Gamma', 'https://gamma.example/')
        row.pop('recognition_contract')
        row.update({'sample_status': 'FETCHED', 'bkb_status': 'NOT_FOUND',
                    'website_html_sha256': 'a' * 64, 'bkb_snapshot_sha256': BrandCatalog(self.bkb).snapshot_sha256})
        sample_store = ReviewSampleStore(self.root)
        sample_store.save({'schema_version': '1.0', 'samples': [row]})
        page = render_dashboard(self.store.load(), samples=sample_store.load())
        self.assertIn('Không rõ (1)', page)
        self.assertIn('Dữ liệu cũ', page)
        self.assertNotIn('action="/propose"', page)
        with self.assertRaisesRegex(ValueError, 'NOT_ELIGIBLE'):
            self.store.propose_sample(row['candidate_id'])
        class FailedBir(FixtureBir):
            def predict_page(self, data, *, url, html_bytes, visual=None):
                from brand_discovery.recognition import ModelError
                raise ModelError('BIR_RESEARCH_INFERENCE_FAILED')
        summary = self.collect(model=FailedBir())
        self.assertEqual(summary['fetched'], 1)
        self.assertEqual(summary['bir_inferred'], 0)
        self.assertEqual(summary['bkb_unknown'], 2)
        self.assertEqual(summary['bkb_possible_existing'], 0)
        self.assertEqual(self.store.load()['candidates'], [])

    def test_real_pinned_catboost_in_sample_pipeline(self):
        """TestId=TC-UC-005-S04-017: actual deployed CatBoost inference via the batch owner on offline HTML/image fixtures."""
        root = Path(__file__).resolve().parents[1]
        # Reuse the exact immutable test inputs, not an invented model result.
        from brand_discovery.bir_research import BirResearchModel
        catalog = BrandCatalog(root / 'Input_BIR/BKB/brands_summary.csv')
        model = BirResearchModel(root / 'models/bir', catalog=catalog,
                                 relations_csv=root / 'Input_BIR/BKB/brands.csv', visual_capture=True)
        self.bkb.write_bytes(catalog.csv_path.read_bytes())
        before = self.bkb.read_bytes()
        search = Mock()
        search.search.return_value = {'status': 'SEARCHED', 'entities': []}
        class CventFetcher(FakeFetcher):
            def fetch_html(self, url):
                return WebResponse(url, b'<html><title>Cvent</title><h1>Cvent</h1></html>', 'text/html', 200)
        summary = self.collect((('Cvent', 'https://www.cvent.com/'),), fetcher=CventFetcher(), model=model, search=search)
        row = ReviewSampleStore(self.root).load()['samples'][0]
        self.assertEqual(summary['bir_inferred'], 1)
        self.assertIn(bir_verdict(row), {'MATCHED', 'UNKNOWN', 'AMBIGUOUS'})
        self.assertEqual(row['bir']['model_sha256'], model.hash)
        self.assertEqual(row['bir']['decision_model_sha256'], model.decision_hash)
        self.assertTrue(valid_decision_explanation(row['bir']['decision_explanation']))
        self.assertEqual(row['bir']['reference_bkb_sha256'], catalog.snapshot_sha256)
        self.assertFalse(row['identity_verified'])
        self.assertEqual(self.bkb.read_bytes(), before)
        self.assertEqual(self.store.load()['candidates'], [])



    def test_decision_shap_uses_real_checkpoint_and_reconstructs_raw_score(self):
        """TestId=TC-UC-005-S04-018: actual SHAP on the pinned decision classifier, additive and policy-preserving."""
        import math
        import numpy as np
        from catboost import CatBoostClassifier, Pool
        root = Path(__file__).resolve().parents[1]
        results = root / 'models/bir/results'
        policy = json.loads((results / 'bir_zip_open_decision_policy.json').read_text(encoding='utf8'))
        model = CatBoostClassifier().load_model(str(results / 'bir_zip_open_decision_model.cbm'))
        names = policy['meta_features']
        self.assertEqual(len(names), 23)
        self.assertEqual(set(names), {key for members in GROUP_FEATURES.values() for key in members})
        # Independent checkpoint calls on two different ordered input vectors.
        for vector in (np.zeros(len(names)), np.linspace(0, 1, len(names))):
            with self.subTest(vector=vector.tolist()):
                pool = Pool(vector.reshape(1, -1))
                raw_before = float(model.predict(pool, prediction_type='RawFormulaVal', thread_count=1)[0])
                proba_before = float(model.predict_proba(pool, thread_count=1)[0, 1])
                result = decision_explanation(model, policy, vector)
                self.assertTrue(valid_decision_explanation(result), result)
                shap = model.get_feature_importance(pool, type='ShapValues', thread_count=1)[0]
                self.assertAlmostEqual(result['base_raw'], float(shap[-1]), places=7)
                for key, features in GROUP_FEATURES.items():
                    expected = math.fsum(float(shap[names.index(name)]) for name in features)
                    self.assertAlmostEqual(result['groups'][key], expected, places=7)
                self.assertAlmostEqual(result['raw_score'], raw_before, places=7)
                self.assertAlmostEqual(result['base_raw'] + sum(result['groups'].values()), raw_before, places=7)
                self.assertEqual(float(model.predict_proba(pool, thread_count=1)[0, 1]), proba_before)
                self.assertAlmostEqual(1 / (1 + math.exp(-raw_before)), proba_before, places=7)
                self.assertEqual(result['matched_at'], policy['matched_at'])
                self.assertEqual(result['unknown_below'], policy['unknown_below'])

    def test_explanation_missing_or_invalid_never_invents_scores(self):
        """TestId=TC-UC-005-S04-019: absent, failed or malformed explanation cannot fabricate contributions or change a verdict."""
        from brand_discovery.ui.reviews import _bir_explanation_fact
        from catboost import CatBoostError
        import numpy as np
        names = [key for members in GROUP_FEATURES.values() for key in members]
        policy = {'model_family': 'catboost', 'meta_features': names, 'matched_at': .8, 'unknown_below': .3}
        model = Mock(classes_=[0, 1])
        model.get_feature_importance.side_effect = CatBoostError('fixture failure')
        failure = decision_explanation(model, policy, np.zeros(len(names)))
        self.assertEqual(failure, {'status': 'UNAVAILABLE', 'reason': 'BIR_DECISION_EXPLANATION_FAILED'})
        self.assertIn('Không tính được đóng góp', _bir_explanation_fact({'decision_explanation': failure}, 'MATCHED'))
        self.assertIn('Chưa lưu dữ liệu giải thích', _bir_explanation_fact({}, 'MATCHED'))
        self.assertIn('Chưa có dự đoán BIR', _bir_explanation_fact({}, None))
        malformed = {'status': 'AVAILABLE', 'method': DECISION_SHAP_METHOD,
                     'base_raw': 1., 'raw_score': 5., 'unknown_below': .3, 'matched_at': .8,
                     'groups': {'url': 1., 'html': 1., 'ocr': 1., 'combined': float('nan')}}
        self.assertFalse(valid_decision_explanation(malformed))
        self.assertNotIn('bir-signal-grid', _bir_explanation_fact({'decision_explanation': malformed}, 'UNKNOWN'))
        malformed['groups']['combined'] = 0.
        self.assertFalse(valid_decision_explanation(malformed))
        self.assertNotIn('bir-signal-grid', _bir_explanation_fact({'decision_explanation': malformed}, 'UNKNOWN'))
        row = recognition_fixture({'candidate_id': 'fixture'}, 'MATCHED', 'POSSIBLE_EXISTING')
        row['bir']['decision_explanation'] = failure
        self.assertEqual(bir_verdict(row), 'MATCHED')
        self.assertEqual(observed_bkb_status(row), 'POSSIBLE_EXISTING')

    def test_explanation_persists_and_is_shared_by_both_modes(self):
        """TestId=TC-UC-005-S04-020: saved and live observations show the same signed groups and keep BKB read-only."""
        explanation = {'status': 'AVAILABLE', 'method': DECISION_SHAP_METHOD,
                       'base_raw': -.5, 'raw_score': .75, 'unknown_below': .3, 'matched_at': .8,
                       'groups': {'url': 1., 'html': -.5, 'ocr': .5, 'combined': .25}}
        class ExplainedBir(FixtureBir):
            def predict_page(self, data, *, url, html_bytes, visual=None):
                return {**super().predict_page(data, url=url, html_bytes=html_bytes, visual=visual),
                        'decision_explanation': explanation}
        before = self.bkb.read_bytes()
        self.collect(model=ExplainedBir())
        samples = ReviewSampleStore(self.root).load()
        row = samples['samples'][0]
        self.assertEqual(row['bir']['decision_explanation'], explanation)
        page = render_dashboard(self.store.load(), row['candidate_id'], samples=samples, group='existing')
        with (patch('brand_discovery.live_review.BirResearchModel', return_value=ExplainedBir()),
              patch('brand_discovery.live_review.PublicHttpsFetcher', return_value=FakeFetcher()),
              patch('brand_discovery.live_review.configured_unknown_search', return_value=Mock()),
              patch('brand_discovery.visual_capture.capture_visual', return_value=VisualCapture(raster('JPEG'), 'Fixture OCR', 'INJECTED'))):
            live = recognize_url(self.root, 'https://alpha.example/')
        self.assertEqual(live.row['bir']['decision_explanation'], explanation)
        live_page = render_dashboard(self.store.load(), view='live', live=live)
        for rendered in (page, live_page):
            self.assertIn('>Tỷ trọng tín hiệu BIR (%)</dt>', rendered)
            self.assertIn('class="recognition-evidence"', rendered)
            self.assertIn('class="bir-signal-axis"', rendered)
            self.assertEqual(rendered.count('class="bir-signal-bar '), 4)
            self.assertLess(rendered.index('class="bir-chart"'), rendered.index('id="fact-window"'))
            for label, score in (('URL', '+1.000'), ('HTML', '-0.500'), ('OCR', '+0.500'), ('Truy hồi &amp; đối chiếu', '+0.250')):
                self.assertIn('<strong>' + label + '</strong>', rendered)
                self.assertIn('>' + score + '</span>', rendered)
            self.assertIn('OCR gồm cả tín hiệu ảnh', rendered)
            self.assertIn('không phải %', rendered)
            self.assertNotIn('DINOV2_AND_CLASSIC_LOGO', rendered)
        self.assertEqual(self.bkb.read_bytes(), before)
        self.assertEqual(self.store.load()['candidates'], [])

    def test_dashboard_signal_shares_and_top_five_are_separate(self):
        """TestId=TC-UC-005-S04-021: signed magnitude shares, actual top-five order and separate information panel."""
        from brand_discovery.ui.reviews import _bir_explanation_fact, _bir_ranking
        from brand_discovery.review_samples import _trial_record
        row = recognition_fixture(_trial_record('Alpha', 'https://alpha.example/'), 'MATCHED', 'POSSIBLE_EXISTING')
        bir = row['bir']
        bir['decision_explanation'] = {'status': 'AVAILABLE', 'method': DECISION_SHAP_METHOD,
            'base_raw': -.5, 'raw_score': 1.5, 'unknown_below': .3, 'matched_at': .8,
            'groups': {'url': 2., 'html': -1., 'ocr': .5, 'combined': .5}}
        bir['top_candidates'] = [{'brand': f'Candidate {i}', 'ranker_score': float(10-i)} for i in range(1,7)]
        page = render_dashboard({'candidates': []}, row['candidate_id'], samples={'samples':[row]}, group='existing')
        self.assertIn('50.0%', page)
        self.assertIn('25.0%', page)
        self.assertEqual(page.count('12.5%</span>'), 2)
        self.assertIn('>-1.000</span>', page)
        ranking = _bir_ranking(bir, 'MATCHED')
        self.assertEqual(ranking.count('class="bir-rank-number"'), 5)
        self.assertNotIn('Candidate 6', ranking)
        self.assertLess(ranking.index('Candidate 1'), ranking.index('Candidate 5'))
        self.assertIn('>9.0000</span>', ranking)
        self.assertLess(page.index('class="bir-ranking"'), page.index('id="fact-window"'))
        self.assertIn('Thông tin website', page)
        self.assertNotIn('<p class="bir-signal-note">', page)
        self.assertNotIn('<p class="bir-ranking-note">Điểm ranker', page)
        for label in ('Phương thức', 'Tên từ trang', 'Loại thực thể (gợi ý)', 'Ứng viên BIR'):
            self.assertNotIn('<dt>' + label + '</dt>', page)
        self.assertNotIn('Ứng viên BIR khác', page)
        self.assertNotIn('class="bir-refresh"', page)
        # All-zero contributions are undefined shares, not 100% or a fake split.
        explanation = dict(bir['decision_explanation'], raw_score=-.5, groups=dict.fromkeys(GROUP_FEATURES, 0.0))
        zero = _bir_explanation_fact({'decision_explanation': explanation}, 'MATCHED')
        self.assertEqual(zero.count('class="bir-signal-share">—'), 4)
        self.assertNotIn('nan', zero)
        self.assertIn('&lt;script&gt;', _bir_ranking({'top_candidates':[{'brand':'<script>', 'ranker_score':float('nan')}]}, 'MATCHED'))


if __name__ == '__main__':
    unittest.main()
