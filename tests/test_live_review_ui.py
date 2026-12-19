"""Dashboard live URL acceptance: existing pipeline, explicit queue and guarded media."""
from __future__ import annotations

import hashlib
import io
import json
import shutil
from contextlib import redirect_stdout
import http.cookiejar
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from brand_discovery.catalog import BrandCatalog
from brand_discovery.live_review import LiveObservation, recognize_url, BirWebsiteRecognizer
from brand_discovery.review_queue import PendingBrandReviews
from brand_discovery.ui.reviews import build_handler
from brand_discovery.web import WebResponse
from test_review_samples import raster


@contextmanager
def server(store, recognizer):
    token = 'live-test-session'
    instance = ThreadingHTTPServer(('127.0.0.1', 0), build_handler(store, token, recognizer=recognizer))
    thread = threading.Thread(target=instance.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
    thread.start()
    try:
        base = 'http://127.0.0.1:' + str(instance.server_port)
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        opener.open(base + '/?token=' + token).read()
        yield base, token, opener
    finally:
        instance.shutdown()
        instance.server_close()
        thread.join(timeout=2)


def post(opener, base, path, token, **fields):
    req = urllib.request.Request(base + path, data=urllib.parse.urlencode({'csrf': token, **fields}).encode(),
                                 method='POST', headers={'Content-Type': 'application/x-www-form-urlencoded', 'Origin': base})
    return opener.open(req)


class LiveReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bkb = self.root / 'Input_BIR/BKB/brands_summary.csv'
        self.bkb.parent.mkdir(parents=True)
        self.bkb.write_text('brand_id,name,logo_count\nlookup:Q1,Alpha,1\n', encoding='utf8')
        self.before = self.bkb.read_bytes()
        self.store = PendingBrandReviews(self.root)

    def observation(self, url='https://gamma.example/', *, bkb='NOT_FOUND', verdict='UNKNOWN', search='SEARCHED'):
        result = {'retrieved_url': url, 'retrieved_at_utc': '2026-11-24T03:00:00+00:00',
                  'website_html_sha256': 'a'*64, 'reference_bkb': {'csv_sha256': hashlib.sha256(self.before).hexdigest()},
                  'precheck': {'status': bkb, 'candidates': [{'brand_id': 'lookup:Q1', 'name': 'Alpha'}] if bkb == 'POSSIBLE_EXISTING' else []},
                  'recognition': {'status': 'UNKNOWN', 'identity_verified': False, 'models': [{'role': 'BIR', 'status': 'UNKNOWN', 'research_only': True, 'research_decision': verdict, 'brand_name_hint': 'Alpha', 'brand_id_hint': 'lookup:Q1', 'research_probability_not_validated_for_url': 0.42}]},
                  'online_search': {'status': search}, 'site_hints': {'name_hints': ['Gamma'], 'description': 'Example evidence'},
                  'discovery': {'status': 'EVIDENCE_COLLECTED_NEEDS_INDEPENDENT_VERIFICATION', 'candidate_profile': {'name_hint': 'Gamma'}},
                  'handoff': {'ready_for_staging': False}}
        return LiveObservation.from_result(result, {'logo': raster(), 'screenshot': raster('JPEG')},
                                           catalog=BrandCatalog(self.bkb))

    def test_old_sample_explicit_single_recognition_preserves_report(self):
        """TestId=TC-UC-005-S04-022: opening an old sample is offline; explicit action recognizes only its URL without changing samples."""
        from brand_discovery.review_samples import ReviewSampleStore, _trial_record
        from test_review_samples import recognition_fixture
        from brand_discovery.bir_explanation import DECISION_SHAP_METHOD
        samples = ReviewSampleStore(self.root)
        row = recognition_fixture(_trial_record('Gamma', 'https://gamma.example/'), 'UNKNOWN', 'NOT_FOUND')
        row['bir']['top_candidates'] = [{'brand':'Gamma', 'ranker_score':1.25}]
        other = _trial_record('Other', 'https://other.example/')
        document = samples.load()
        document['samples'] = [row, other]
        samples.save(document)
        saved = samples.path.read_bytes()
        observed = self.observation()
        observed.row['bir']['decision_explanation'] = {'status':'AVAILABLE','method':DECISION_SHAP_METHOD,
            'base_raw':0., 'raw_score':.5, 'unknown_below':.3, 'matched_at':.8,
            'groups':{'url':.5,'html':0.,'ocr':0.,'combined':0.}}
        recognize = Mock(return_value=observed)
        with server(self.store, recognize) as (base, token, opener):
            with opener.open(base + '/?tab=recognition&id=' + row['candidate_id']) as response:
                # Native browser form submissions retain the loopback Origin.
                # Cross-origin referrers must still be suppressed.
                self.assertEqual(response.headers['Referrer-Policy'], 'same-origin')
                page = response.read().decode()
            recognize.assert_not_called()
            self.assertIn('class="bir-signal-empty"', page)
            self.assertNotIn('class="bir-signal-bar ', page)
            self.assertIn('>Tính tín hiệu</button>', page)
            self.assertIn('class="bir-ranking"', page)
            self.assertIn('>1.2500</span>', page)
            form = urllib.parse.urlencode({'csrf': token, 'url': row['site_url'],
                                           'sample_id': row['candidate_id']}).encode()
            for foreign_origin in ('null', 'https://other.example', base + '0'):
                req = urllib.request.Request(base + '/recognize', data=form, method='POST',
                    headers={'Content-Type': 'application/x-www-form-urlencoded', 'Origin': foreign_origin})
                with self.assertRaises(urllib.error.HTTPError) as err:
                    opener.open(req)
                self.assertEqual(err.exception.code, 403)
                err.exception.close()
            recognize.assert_not_called()
            with self.assertRaises(urllib.error.HTTPError) as err:
                post(opener, base, '/recognize', 'wrong-token', url='https://gamma.example/')
            self.assertEqual(err.exception.code, 403)
            recognize.assert_not_called()
            with self.assertRaises(urllib.error.HTTPError) as err:
                post(opener, base, '/recognize', token, url='https://other.example/', sample_id=row['candidate_id'])
            self.assertEqual(err.exception.code, 409)
            recognize.assert_not_called()
            response = post(opener, base, '/recognize', token, url='https://gamma.example/', sample_id=row['candidate_id'])
            self.assertIn('tab=recognition', response.url)
            self.assertIn(row['candidate_id'], response.url)
            page = response.read().decode()
            recognize.assert_called_once_with(self.root, 'https://gamma.example/')
            self.assertIn('Lần nhận diện mới', page)
            self.assertIn('class="bir-signal-grid"', page)
            self.assertNotIn('>1.2500</span>', page)
            self.assertNotIn('class="bir-refresh"', page)
            other_page = opener.open(base + '/?tab=recognition&id=' + other['candidate_id']).read().decode()
            self.assertNotIn('>Lần nhận diện mới</span>', other_page)
            self.assertNotIn('class="bir-signal-grid"', other_page)
            page = opener.open(base + '/?tab=recognition&id=' + row['candidate_id']).read().decode()
            self.assertIn('class="bir-signal-grid"', page)
            recognize.assert_called_once_with(self.root, 'https://gamma.example/')
            self.assertIn('100.0%', page)
            self.assertEqual(samples.path.read_bytes(), saved)
            self.assertEqual(self.store.load()['candidates'], [])
            self.assertEqual(self.bkb.read_bytes(), self.before)

    def test_selected_explanation_survives_restart_without_replaying_batch(self):
        """TestId=TC-UC-005-S04-025: new observations survive restart, preserve original evidence and do not grant review authority."""
        from brand_discovery.review_samples import RefreshedSampleStore, ReviewSampleStore, _trial_record
        from test_review_samples import recognition_fixture
        from brand_discovery.bir_explanation import DECISION_SHAP_METHOD
        from brand_discovery.review_assets import ReviewAssetStore
        samples = ReviewSampleStore(self.root)
        first = recognition_fixture(_trial_record('Gamma', 'https://gamma.example/'), 'UNKNOWN', 'NOT_FOUND')
        second = recognition_fixture(_trial_record('Other', 'https://other.example/'), 'UNKNOWN', 'NOT_FOUND')
        first['bir']['top_candidates'] = [{'brand': 'Old candidate', 'ranker_score': 1.25}]
        first['visual_assets'] = ReviewAssetStore(self.root).store(first['candidate_id'], {'logo': raster()})
        original_image = ReviewAssetStore(self.root).read(first['candidate_id'], 'logo', first['visual_assets']['logo']['sha256'])
        document = samples.load()
        document['samples'] = [first, second]
        samples.save(document)
        original = samples.path.read_bytes()
        def recognize(root, url):
            result = self.observation(url)
            result.row['bir']['top_candidates'] = [{'brand': 'New candidate', 'ranker_score': 8.25}]
            result.row['bir']['decision_explanation'] = {'status':'AVAILABLE','method':DECISION_SHAP_METHOD,
                'base_raw':0., 'raw_score':.5, 'unknown_below':.3, 'matched_at':.8,
                'groups':{'url':.5,'html':0.,'ocr':0.,'combined':0.}}
            return result
        runner = Mock(side_effect=recognize)
        with server(self.store, runner) as (base, token, opener):
            opener.open(base + '/?tab=recognition').close()
            runner.assert_not_called()
            for sample in (first, second):
                page = post(opener, base, '/recognize', token, url=sample['site_url'], sample_id=sample['candidate_id']).read().decode()
                self.assertIn('class="bir-signal-grid"', page)
            self.assertEqual(runner.call_count, 2)
            page = opener.open(base + '/?tab=recognition&id=' + first['candidate_id']).read().decode()
            self.assertIn('class="bir-signal-grid"', page)
            self.assertIn('New candidate', page)
            self.assertNotIn('Old candidate', page)
        cached = RefreshedSampleStore(self.root).matching(document)
        self.assertEqual(len(cached), 2)
        saved_row = cached[first['candidate_id']]
        self.assertNotEqual(saved_row['candidate_id'], first['candidate_id'])
        with server(self.store, runner) as (base, token, opener):
            page = opener.open(base + '/?tab=recognition&id=' + first['candidate_id']).read().decode()
            self.assertIn('class="bir-signal-grid"', page)
            self.assertIn('100.0%', page)
            self.assertIn('Có tín hiệu: 2', page)
            self.assertIn('New candidate', page)
            self.assertNotIn('action="/propose"', page)
            self.assertEqual(runner.call_count, 2)
            url = base + '/asset/' + saved_row['candidate_id'] + '/logo'
            with self.assertRaises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(url)
            self.assertEqual(err.exception.code, 403)
            err.exception.close()
            self.assertTrue(opener.open(url).read().startswith(b'\x89PNG'))
            for ident in (first['candidate_id'], saved_row['candidate_id']):
                with self.assertRaises(urllib.error.HTTPError) as err:
                    post(opener, base, '/propose', token, id=ident)
                self.assertEqual(err.exception.code, 409)
                err.exception.close()
            self.assertEqual(samples.path.read_bytes(), original)
            self.assertEqual(ReviewAssetStore(self.root).read(first['candidate_id'], 'logo', first['visual_assets']['logo']['sha256']), original_image)
            first['description_hint'] = 'Changed original observation'
            samples.save(document)
            page = opener.open(base + '/?tab=recognition&id=' + first['candidate_id']).read().decode()
            self.assertNotIn('class="bir-signal-grid"', page)
            self.assertIn('Old candidate', page)
            self.assertIn('>Tính tín hiệu</button>', page)
            self.assertEqual(runner.call_count, 2)
        self.assertEqual(self.bkb.read_bytes(), self.before)
        self.assertEqual(self.store.load()['candidates'], [])

    def test_explicit_live_pipeline_uses_real_inspection_and_configured_bir(self):
        """TestId=TC-UC-005-S04-011: explicit URL calls the deployed BIR through the existing inspection pipeline."""
        class Fetcher:
            def fetch_html(self, url):
                return WebResponse(url, b'<title>Gamma</title><meta property="og:image" content="https://gamma.example/logo.png">', 'text/html', 200)
            def fetch_image(self, url):
                return WebResponse(url, raster(), 'image/png', 200)
        class Model:
            role = 'BIR'
            visual_capture = False
            def predict_page(self, data, *, url, html_bytes):
                return {'role': 'BIR', 'status': 'UNKNOWN', 'research_only': True, 'research_decision': 'UNKNOWN', 'brand_name_hint': 'Alpha'}
        model = Model()
        model.predict_page = Mock(wraps=model.predict_page)
        search = Mock()
        search.search.return_value = {'status': 'SEARCHED', 'entities': []}
        with (patch('brand_discovery.live_review.BirResearchModel', return_value=model) as load,
              patch('brand_discovery.live_review.PublicHttpsFetcher', return_value=Fetcher()),
              patch('brand_discovery.live_review.configured_unknown_search', return_value=search)):
            stages = []
            outcome = recognize_url(self.root, 'https://gamma.example/', progress=stages.append)
        self.assertEqual(stages, ['FETCH_HTML', 'HTML_BKB_PRECHECK', 'FETCH_LOGO', 'BIR_INFERENCE_SHAP',
                                  'INDEPENDENT_LOOKUP', 'BKB_CLASSIFICATION', 'ASSEMBLE_RESULT'])
        self.assertEqual(load.call_args.args[0], self.root/'models/bir')
        model.predict_page.assert_called_once()
        search.search.assert_called_once()
        self.assertEqual(outcome.row['bkb_status'], 'NOT_FOUND')
        self.assertIn('logo', outcome.images)
        self.assertEqual(self.store.load()['candidates'], [])
        self.assertEqual(self.bkb.read_bytes(), self.before)

    def test_dashboard_reuses_one_verified_model_and_emits_real_progress(self):
        """TestId=TC-UC-005-S04-023: lazy session reuse, one URL per POST, verify warm inputs, timing and failure recovery."""
        from brand_discovery.recognition import ModelError
        runner = Mock()
        runner.side_effect = lambda url, progress: self.observation(url)
        output = io.StringIO()
        with patch('brand_discovery.live_review.BirWebsiteRecognizer', return_value=runner) as load:
            with redirect_stdout(output), server(self.store, None) as (base, token, opener):
                opener.open(base + '/?tab=live').close()
                load.assert_not_called()
                post(opener, base, '/recognize', token, url='https://gamma.example/').close()
                post(opener, base, '/recognize', token, url='https://other.example/').close()
                load.assert_called_once_with(self.root)
                self.assertEqual(runner.call_count, 2)
                runner.verify_frozen_inputs.assert_called_once()
                runner.verify_frozen_inputs.side_effect = ModelError('BIR_BKB_SNAPSHOT_DRIFT')
                with self.assertRaises(urllib.error.HTTPError) as err:
                    post(opener, base, '/recognize', token, url='https://gamma.example/', progress_id='3' * 32)
                self.assertEqual(err.exception.code, 422)
                err.exception.close()
                failed = json.load(opener.open(base + '/recognition-progress?id=' + '3' * 32))
                self.assertFalse(failed['active'])
                self.assertEqual(failed['stage'], 'VERIFY_MODEL_INPUTS')
                self.assertEqual(runner.call_count, 2)
                runner.verify_frozen_inputs.side_effect = None
                post(opener, base, '/recognize', token, url='https://gamma.example/').close()
        log = output.getvalue()
        self.assertIn('[REVIEW_UI_PROGRESS] LOAD_BIR_MODEL', log)
        self.assertIn('[REVIEW_UI_PROGRESS] VERIFY_MODEL_INPUTS', log)
        self.assertIn('ModelReused=0 |', log)
        self.assertIn('ModelReused=1 |', log)
        self.assertIn('NotVerified=BIR_BKB_SNAPSHOT_DRIFT | Stage=VERIFY_MODEL_INPUTS', log)
        self.assertEqual(log.count('[REVIEW_UI_LIVE] '), 4)
        self.assertEqual(self.bkb.read_bytes(), self.before)

    def test_live_progress_reports_real_phase_during_request(self):
        """TestId=TC-UC-005-S04-028: authenticated per-request phase, no replay or stale phase."""
        observed = self.observation()
        entered = threading.Event()
        release = threading.Event()
        progress_id = '1' * 32
        result = {}

        def recognize(url, *, progress):
            progress('FETCH_HTML')
            progress('RENDER_OCR')
            entered.set()
            if not release.wait(5):
                raise RuntimeError('FIXTURE_WAIT_TIMEOUT')
            progress('BIR_INFERENCE_SHAP')
            progress('INDEPENDENT_LOOKUP')
            progress('BKB_CLASSIFICATION')
            return observed

        runner = Mock(side_effect=recognize)
        with patch('brand_discovery.live_review.BirWebsiteRecognizer', return_value=runner):
            with server(self.store, None) as (base, token, opener):
                page = opener.open(base + '/?tab=live')
                self.assertIn("connect-src 'self'", page.headers['Content-Security-Policy'])
                self.assertIn('id="recognize-progress"', page.read().decode())
                url = base + '/recognition-progress?id=' + progress_id
                with self.assertRaises(urllib.error.HTTPError) as err:
                    urllib.request.urlopen(url, timeout=2)
                self.assertEqual(err.exception.code, 403)
                err.exception.close()

                def request_recognition():
                    try:
                        result['page'] = post(opener, base, '/recognize', token,
                                              url='https://gamma.example/', progress_id=progress_id).read().decode()
                    except Exception as exc:
                        result['error'] = exc

                thread = threading.Thread(target=request_recognition, daemon=True)
                thread.start()
                try:
                    self.assertTrue(entered.wait(3))
                    request = urllib.request.Request(url, headers={'Cookie': 'brand_review_session=' + token})
                    with urllib.request.urlopen(request, timeout=2) as response:
                        state = json.load(response)
                    self.assertEqual(state['stage'], 'RENDER_OCR')
                    self.assertTrue(state['active'])
                    self.assertGreaterEqual(state['elapsed_s'], 0)
                    self.assertEqual(set(state), {'stage', 'active', 'elapsed_s'})
                    stale = urllib.request.Request(base + '/recognition-progress?id=' + '2' * 32,
                                                   headers={'Cookie': 'brand_review_session=' + token})
                    with self.assertRaises(urllib.error.HTTPError) as err:
                        urllib.request.urlopen(stale, timeout=2)
                    self.assertEqual(err.exception.code, 404)
                    err.exception.close()
                finally:
                    release.set()
                    thread.join(5)
                self.assertFalse(thread.is_alive())
                self.assertNotIn('error', result)
                self.assertIn('id="live-review-panel"', result['page'])
                state = json.load(opener.open(url, timeout=2))
                self.assertFalse(state['active'])
                self.assertEqual(state['stage'], 'BKB_CLASSIFICATION')
                runner.assert_called_once()
                # The completed timeline belongs to the same request and is retained
                # across GET/review navigation; it measures exclusive phase intervals.
                runtime = observed.result['dashboard_runtime']
                phases = runtime['phase_timings_ms']
                self.assertEqual([row['phase'] for row in phases], [
                    'VALIDATE_URL', 'LOAD_BIR_MODEL', 'FETCH_HTML', 'RENDER_OCR',
                    'BIR_INFERENCE_SHAP', 'INDEPENDENT_LOOKUP', 'BKB_CLASSIFICATION'])
                self.assertTrue(all(row['ms'] >= 0 for row in phases))
                self.assertAlmostEqual(sum(row['ms'] for row in phases), runtime['request_total_ms'])
                self.assertAlmostEqual(state['elapsed_s'] * 1000, runtime['request_total_ms'])
                self.assertIn('data-total-ms=', result['page'])
                self.assertIn('data-phase="RENDER_OCR"', result['page'])
                self.assertIn('data-phase="INDEPENDENT_LOOKUP"', result['page'])
                self.assertLess(result['page'].index('<dt>Mô tả</dt>'), result['page'].index('data-total-ms='))
                self.assertIn('data-total-ms="' + str(runtime['request_total_ms']) + '"', opener.open(base + '/?tab=live').read().decode())
                second = self.observation('https://other.example/')
                def next_recognition(url, *, progress):
                    progress('FETCH_HTML')
                    progress('BKB_CLASSIFICATION')
                    return second
                runner.side_effect = next_recognition
                page = post(opener, base, '/recognize', token, url='https://other.example/', progress_id='4' * 32).read().decode()
                self.assertIn('data-phase="VERIFY_MODEL_INPUTS"', page)
                self.assertNotIn('data-phase="INDEPENDENT_LOOKUP"', page)
                self.assertNotIn('data-phase="RENDER_OCR"', page)
                self.assertEqual(runner.call_count, 2)
                self.assertEqual(self.store.load()['candidates'], [])
                self.assertEqual(self.bkb.read_bytes(), self.before)

    def test_reused_model_checks_actual_frozen_package_and_bkb(self):
        """TestId=TC-UC-005-S04-024: reject altered cached checkpoint or BKB before inference."""
        from brand_discovery.recognition import ModelError
        root = Path(__file__).resolve().parents[1]
        shutil.copytree(root / 'models/bir', self.root / 'models/bir')
        for name in ('brands_summary.csv', 'brands.csv'):
            shutil.copyfile(root / 'Input_BIR/BKB' / name, self.bkb.parent / name)
        # Import the frozen package from the same verified source path used by
        # the rest of the suite; check its identical independent disk copy.
        # Do not change the adapter's namespace conflict guard or real assets.
        from brand_discovery.bir_research import BirResearchModel
        runtime = BirWebsiteRecognizer.__new__(BirWebsiteRecognizer)
        runtime.root = self.root
        runtime.catalog = BrandCatalog(self.bkb)
        runtime.model = BirResearchModel(root / 'models/bir', catalog=runtime.catalog,
                                         relations_csv=self.bkb.parent / 'brands.csv')
        runtime.verify_frozen_inputs()
        checkpoint = self.root / 'models/bir/results/bir_zip_open_model.cbm'
        original = checkpoint.read_bytes()
        checkpoint.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        with self.assertRaisesRegex(ModelError, 'BIR_PACKAGE_MEMBER_MISMATCH'):
            runtime.verify_frozen_inputs()
        checkpoint.write_bytes(original)
        self.bkb.write_bytes(self.bkb.read_bytes() + b'\n')
        with self.assertRaisesRegex(ModelError, 'BIR_BKB_SNAPSHOT_DRIFT'):
            runtime.verify_frozen_inputs()

    def test_live_http_post_keeps_result_and_review_side_by_side(self):
        """TestId=TC-UC-005-S04-012: live evidence and explicit review stay side by side."""
        observed = self.observation()
        recognize = Mock(return_value=observed)
        with server(self.store, recognize) as (base, token, opener):
            page = opener.open(base + '/?tab=live').read().decode()
            self.assertIn('action="/recognize"', page)
            self.assertIn('type="text" inputmode="url"', page)
            self.assertNotIn('data-search=', page)
            recognize.assert_not_called()
            page = post(opener, base, '/recognize', token, url='gamma.example').read().decode()
            recognize.assert_called_once_with(self.root, 'https://gamma.example/')
            self.assertIn('BIR (nghiên cứu)', page)
            self.assertIn('0.42', page)
            self.assertIn('Xem screenshot', page)
            self.assertIn('class="live-split"', page)
            self.assertIn('id="website-detail"', page)
            self.assertIn('id="live-review-panel"', page)
            self.assertNotIn('action="/propose"', page)
            self.assertIn('action="/decision"', page.split('id="live-review-panel"', 1)[1])
            self.assertEqual(self.store.load()['candidates'], [])
            ident = observed.row['candidate_id']
            with self.assertRaises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(base + '/asset/' + ident + '/logo')
            self.assertEqual(err.exception.code, 403)
            self.assertTrue(opener.open(base + '/asset/' + ident + '/screenshot').read().startswith(b'\xff\xd8'))
            for action, note in [('approve', '   '), ('publish', 'Invalid action')]:
                with self.assertRaises(urllib.error.HTTPError) as err:
                    post(opener, base, '/decision', token, id=ident, action=action, note=note)
                self.assertEqual(err.exception.code, 409)
                self.assertEqual(self.store.load()['candidates'], [])
            # The old pending route remains usable for stored/legacy sample clients.
            response = post(opener, base, '/decision', token, id=ident, action='approve', note='Needs independent review', return_view='live')
            page = response.read().decode()
            self.assertIn('return_view=live', response.url)
            self.assertIn('class="live-split"', page)
            self.assertIn('aria-label="Chế độ nhận diện"', page)
            self.assertIn('action="/recognize"', page)
            left, right = page.split('id="live-review-panel"', 1)
            self.assertIn('BIR (nghiên cứu)', left)
            self.assertNotIn('action="/decision"', right)
            self.assertNotIn('action="/decision"', left)
            self.assertIn('Đã duyệt', right)
            self.assertIn('class="live-dashboard live-split-view"', page)
            self.assertIn('data-review-dialog="saved-review-evidence"', right)
            self.assertIn('<dialog class="fact-viewer" id="saved-review-evidence"', right)
            self.assertNotIn('<details><summary>Bằng chứng hồ sơ đã lưu', right)
            self.assertIn('data-total-ms=', left)
            candidate = self.store.load()['candidates'][0]
            self.assertIn('logo', candidate['visual_assets'])
            self.assertIn('screenshot', candidate['visual_assets'])
            self.assertEqual(candidate['review_status'], 'APPROVED_FOR_FURTHER_VERIFICATION')
            self.assertFalse(candidate['identity_verified'])
            self.assertFalse(candidate['ready_for_staging'])
            with self.assertRaises(urllib.error.HTTPError) as err:
                post(opener, base, '/decision', token, id=ident, action='reject', note='Cannot overwrite')
            self.assertEqual(err.exception.code, 409)
            self.assertEqual(self.store.load()['candidates'][0]['review_status'], 'APPROVED_FOR_FURTHER_VERIFICATION')
            reopened = opener.open(base + '/?tab=live').read().decode()
            self.assertIn('class="live-split"', reopened)
            self.assertIn('Đã duyệt', reopened.split('id="live-review-panel"', 1)[1])
            self.assertNotIn('action="/decision"', reopened)
            post(opener, base, '/propose', token, id=ident).read()
            self.assertEqual(len(self.store.load()['candidates']), 1)
        self.assertEqual(self.bkb.read_bytes(), self.before)

    def ranked_lookup_fixture(self, *, url='https://gamma.example/', qid='Q2', name='Gamma'):
        """Synthetic rank and lookup observations, with real local raster bytes."""
        from brand_discovery.bir_text_model import RANK_NAMES
        from brand_discovery.bir_cv_explanation import _group
        from brand_discovery.entity_resolution import resolve_entities
        evidence = {'logo': raster(), 'screenshot': raster('JPEG')}
        result = self.observation(url).result
        features = dict.fromkeys(RANK_NAMES, 0.0)
        features['url_support'] = 0.2
        bir = dict(role='BIR', status='UNKNOWN', research_only=True, feature_mode='TEXT_RANKING',
                   research_decision='RANKED', brand_id_hint='lookup:Q1', brand_name_hint='Alpha',
                   candidate_count=1, top_candidates=[dict(brand_id='lookup:Q1', brand='Alpha', ranker_score=-4.0)],
                   ranking_explanation=dict(method='CATBOOST_SHAP', base_raw=-4.2, raw_score=-4.0,
                                            features=features, groups=_group(features)),
                   reference_bkb_sha256=hashlib.sha256(self.before).hexdigest())
        result['recognition']['models'] = [bir]
        result['recognition']['visual_capture'] = {'status': 'CAPTURED', 'ocr_excerpt': name + ' <OCR>',
            'screenshot_sha256': hashlib.sha256(evidence['screenshot']).hexdigest()}
        result['site_hints'].update(name_hints=[name], title=name + ' <HTML>', h1=name)
        entity = {'wikidata_id': qid, 'label': name, 'description': 'company',
                  'official_website_claims': [url], 'official_domain_matches_input': True,
                  'bkb_brand_id_candidate': 'lookup:' + qid if BrandCatalog(self.bkb).has_brand_id('lookup:' + qid) else None}
        result['online_search'] = {'status': 'SEARCHED', 'entities': [entity],
            'entity_resolution': resolve_entities(url, [name], [entity]), 'errors': []}
        return result, evidence

    def test_rank_lookup_resolves_membership_without_open_set(self):
        """TestId=TC-UC-005-S04-026: relative rank may disagree; unique lookup resolves only supported BKB labels."""
        from copy import deepcopy
        from brand_discovery.live_review import bir_verdict, observed_bkb_status, RANK_LOOKUP_OUTSIDE, RANK_LOOKUP_EXISTING
        self.bkb.write_bytes(self.before + b'lookup:Q3,Delta,1\n')
        self.before = self.bkb.read_bytes()
        catalog = BrandCatalog(self.bkb)
        result, evidence = self.ranked_lookup_fixture()
        def observe(source, media=evidence):
            return LiveObservation.from_result(source, media, catalog=catalog)
        row = observe(result).row
        self.assertEqual(bir_verdict(row), 'RANKED')
        self.assertEqual(row['classification_reason'], RANK_LOOKUP_OUTSIDE)
        self.assertEqual(observed_bkb_status(row), 'NOT_FOUND')
        self.assertEqual(row['bir']['brand_id_hint'], 'lookup:Q1')
        self.assertEqual(row['lookup_primary']['qid'], 'Q2')
        self.assertFalse(row['identity_verified'])
        self.assertFalse(row['ready_for_staging'])
        known, media = self.ranked_lookup_fixture(url='https://delta.example/', qid='Q3', name='Delta')
        known['precheck'] = {'status': 'POSSIBLE_EXISTING', 'candidates': [{'brand_id': 'lookup:Q3'}]}
        known_row = observe(known, media).row
        self.assertEqual(known_row['classification_reason'], RANK_LOOKUP_EXISTING)
        self.assertEqual(observed_bkb_status(known_row), 'POSSIBLE_EXISTING')
        self.assertEqual(known_row['bkb_candidates'][0]['brand_id'], 'lookup:Q3')
        self.assertEqual(known_row['bir']['brand_id_hint'], 'lookup:Q1')
        from brand_discovery.ui.reviews import render_dashboard
        for search_status, expected in [('SEARCHED', 'Có ·'), ('PARTIAL', 'Không rõ ·')]:
            source = deepcopy(known)
            source['online_search']['status'] = search_status
            live = observe(source, media)
            page = render_dashboard(self.store.load(), view='live', live=live)
            model = page.split('id="live-bir-result"', 1)[1].split('id="live-lookup-result"', 1)[0]
            lookup = page.split('id="live-lookup-result"', 1)[1].split('id="live-bkb-result"', 1)[0]
            conclusion = page.split('id="live-bkb-result"', 1)[1].split('id="fact-window"', 1)[0]
            self.assertIn('Top 1: Alpha', model)
            self.assertIn('Delta', lookup)
            self.assertIn('QID đã có trong BKB', lookup)
            self.assertIn(expected, conclusion)
            self.assertNotIn('id="live-review-panel"', page)
        for field, value in (('status', 'PARTIAL'), ('errors', ['provider error']),
                             ('entity_resolution', {'status': 'AMBIGUOUS'})):
            failed = deepcopy(result)
            failed['online_search'][field] = value
            self.assertEqual(observed_bkb_status(observe(failed).row), 'NOT_CHECKED')
        conflict = deepcopy(result)
        conflict['precheck'] = {'status': 'POSSIBLE_EXISTING', 'candidates': [{'brand_id': 'lookup:Q3'}]}
        self.assertEqual(observed_bkb_status(observe(conflict).row), 'NOT_CHECKED')
        incomplete = deepcopy(result)
        incomplete['recognition']['visual_capture']['ocr_error'] = 'OCR_FAILED'
        self.assertEqual(observed_bkb_status(observe(incomplete).row), 'NOT_CHECKED')
        self.assertEqual(observed_bkb_status(observe(result, {}).row), 'NOT_CHECKED')
        mismatched = deepcopy(result)
        mismatched['recognition']['visual_capture']['screenshot_sha256'] = 'a' * 64
        self.assertEqual(observed_bkb_status(observe(mismatched).row), 'NOT_CHECKED')
        # A matching hostname alone does not make another resource an eligible P856.
        bad_claim = deepcopy(result)
        bad_claim['online_search']['entities'][0]['official_website_claims'] = ['https://gamma.example/license']
        self.assertEqual(observed_bkb_status(observe(bad_claim).row), 'NOT_CHECKED')
        self.assertEqual(self.store.load()['candidates'], [])
        self.assertEqual(self.bkb.read_bytes(), self.before)

    def test_ranked_outside_lookup_opens_review_with_evidence(self):
        """TestId=TC-UC-005-S04-027: explicit ranked discovery opens a persistent review, not a BKB write."""
        from brand_discovery.live_review import observed_bkb_status
        from types import SimpleNamespace
        from brand_discovery.pipeline import inspect_website
        from brand_discovery.review_assets import ReviewEvidenceBuffer
        from brand_discovery.bkb_handoff import BkbHandoffDrafts
        fixture, evidence = self.ranked_lookup_fixture()
        url = fixture['retrieved_url']
        html_bytes = (b'<title>Gamma &lt;HTML&gt;</title><h1>Gamma</h1>'
                      b'<meta property="og:site_name" content="Gamma">'
                      b'<meta property="og:image" content="https://gamma.example/logo.png">')
        fetcher = Mock()
        fetcher.fetch_html.return_value = WebResponse(url, html_bytes, 'text/html', 200)
        fetcher.fetch_image.return_value = WebResponse(url + 'logo.png', evidence['logo'], 'image/png', 200)
        visual = SimpleNamespace(render_mode='ISOLATED_FIXTURE', screenshot_bytes=evidence['screenshot'],
                                 screenshot_sha256=hashlib.sha256(evidence['screenshot']).hexdigest(),
                                 ocr_text='Gamma <OCR>', ocr_backend='FIXTURE', render_error=None,
                                 ocr_error=None, render_ms=0., ocr_ms=0.)
        model = Mock(role='BIR', visual_capture=True)
        model.predict_page.return_value = fixture['recognition']['models'][0]
        lookup = Mock()
        lookup.search.return_value = fixture['online_search']
        catalog = BrandCatalog(self.bkb)
        buffer = ReviewEvidenceBuffer()
        with patch('brand_discovery.visual_capture.capture_visual', return_value=visual):
            result = inspect_website(url, catalog=catalog, fetcher=fetcher, models=[model],
                                     unknown_search=lookup, evidence_callback=buffer)
        model.predict_page.assert_called_once()
        lookup.search.assert_called_once()
        self.assertEqual(result['website_html_sha256'], hashlib.sha256(html_bytes).hexdigest())
        observed = LiveObservation.from_result(result, buffer.take(url), catalog=catalog)
        self.assertEqual(observed_bkb_status(observed.row), 'NOT_FOUND')
        with server(self.store, Mock(return_value=observed)) as (base, token, opener):
            page = post(opener, base, '/recognize', token, url=result['retrieved_url']).read().decode()
            self.assertIn('BIR Text-only Ranking', page)
            self.assertIn('QID chưa có trong BKB', page)
            bir_panel = page.split('id="live-bir-result"', 1)[1].split('id="live-lookup-result"', 1)[0]
            lookup_panel = page.split('id="live-lookup-result"', 1)[1].split('id="live-bkb-result"', 1)[0]
            conclusion = page.split('id="live-bkb-result"', 1)[1].split('id="fact-window"', 1)[0]
            self.assertIn('Top 1: Alpha', bir_panel)
            self.assertNotIn('QID chưa có trong BKB', bir_panel)
            self.assertIn('QID chưa có trong BKB', lookup_panel)
            self.assertIn('P856 khớp website', lookup_panel)
            self.assertNotIn('Top 5 ứng viên', lookup_panel)
            self.assertIn('Không có ·', conclusion)
            self.assertNotIn('Gamma &lt;OCR&gt;', page.split('id="fact-window"', 1)[0])
            self.assertIn('Gamma &lt;HTML&gt;', page)
            self.assertIn('Gamma &lt;OCR&gt;', page)
            self.assertIn('Xem screenshot', page)
            self.assertNotIn('action="/propose"', page)
            self.assertIn('action="/decision"', page)
            self.assertEqual(self.store.load()['candidates'], [])
            # Exercise the existing pending route as a regression for saved dossiers.
            page = post(opener, base, '/propose', token, id=observed.row['candidate_id']).read().decode()
            candidate = self.store.load()['candidates'][0]
            self.assertIn('Gamma &lt;OCR&gt;', page)
            self.assertIn('Gamma &lt;HTML&gt;', page)
            self.assertIn('Q2', page)
            self.assertEqual(candidate['wikidata_primary_qid_hint'], 'Q2')
            self.assertEqual(candidate['wikidata_p856_url_hints'], ['https://gamma.example/'])
            self.assertEqual(set(candidate['visual_assets']), {'logo', 'screenshot'})
            self.assertIn('action="/decision"', page)
        # The persisted proposal can be reviewed after restart; snapshot drift blocks approval.
        self.bkb.write_bytes(self.before + b'lookup:Q2,Gamma,1\n')
        with self.assertRaisesRegex(ValueError, 'RANK_LOOKUP_REVIEW_EVIDENCE_OR_BKB_CHANGED'):
            self.store.decide(candidate['candidate_id'], 'approve', 'review')
        self.bkb.write_bytes(self.before)
        self.store.decide(candidate['candidate_id'], 'approve', 'Needs independent verification')
        saved = self.store.load()['candidates'][0]
        self.assertEqual(saved['review_status'], 'APPROVED_FOR_FURTHER_VERIFICATION')
        self.assertFalse(saved['ready_for_staging'])
        self.assertFalse(saved['identity_verified'])
        drafts = BkbHandoffDrafts(self.store)
        fields = dict(action='CREATE_BRAND', name='Gamma', kind='BRAND', website=url,
                      qid='Q2', note='Operator proposal, not verified', ack='yes')
        preview = drafts.preview(candidate['candidate_id'], fields)
        self.assertEqual(preview['request']['source']['website_text_evidence_unverified']['ocr_excerpt'], 'Gamma <OCR>')
        self.assertFalse(preview['request']['controls']['publication_authorized'])
        drafts.export(candidate['candidate_id'], fields, preview['preview_sha256'])
        self.assertEqual(self.bkb.read_bytes(), self.before)
        # The direct ranked decision uses the same checks and durable evidence,
        # without exposing a pending queue entry or requiring a proposal POST.
        for action, status in [('approve', 'APPROVED_FOR_FURTHER_VERIFICATION'),
                               ('reject', 'REJECTED_BY_OPERATOR')]:
            with self.subTest(action=action), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                bkb = root / 'Input_BIR/BKB/brands_summary.csv'
                bkb.parent.mkdir(parents=True)
                bkb.write_bytes(self.before)
                store = PendingBrandReviews(root)
                with server(store, Mock(return_value=observed)) as (base, token, opener):
                    page = post(opener, base, '/recognize', token, url='www.gamma.example').read().decode()
                    self.assertIn('action="/decision"', page)
                    self.assertNotIn('action="/propose"', page)
                    self.assertEqual(store.load()['candidates'], [])
                    bkb.write_bytes(self.before + b'lookup:Q2,Gamma,1\n')
                    with self.assertRaises(urllib.error.HTTPError) as err:
                        post(opener, base, '/decision', token, id=observed.row['candidate_id'], action=action, note='Snapshot changed')
                    self.assertEqual(err.exception.code, 409)
                    self.assertEqual(store.load()['candidates'], [])
                    bkb.write_bytes(self.before)
                    with patch.object(store, '_write', wraps=store._write) as write:
                        page = post(opener, base, '/decision', token, id=observed.row['candidate_id'], action=action, note='Operator decision').read().decode()
                        write.assert_called_once()
                    self.assertNotIn('action="/propose"', page)
                    self.assertNotIn('action="/decision"', page)
                    saved = store.load()['candidates'][0]
                    self.assertEqual(saved['review_status'], status)
                    self.assertEqual(saved['wikidata_primary_qid_hint'], 'Q2')
                    self.assertEqual(saved['website_evidence']['ocr_excerpt'], 'Gamma <OCR>')
                    self.assertEqual(set(saved['visual_assets']), {'logo', 'screenshot'})
                    self.assertFalse(saved['identity_verified'])
                    self.assertFalse(saved['ready_for_staging'])
                    self.assertEqual(bkb.read_bytes(), self.before)

    def test_live_unknown_existing_stale_and_unauthenticated_proposals_denied(self):
        """TestId=TC-UC-005-S04-013: BIR uncertainty, existing BKB, stale ID, origin and CSRF fail closed."""
        eligible = self.observation()
        cases = [self.observation(bkb='POSSIBLE_EXISTING'), self.observation(verdict='MATCHED'), self.observation(search='PARTIAL'), self.observation(search='NOT_TRIGGERED')]
        recognize = Mock(side_effect=[eligible, *cases])
        with server(self.store, recognize) as (base, token, opener):
            with self.assertRaises(urllib.error.HTTPError) as err:
                post(opener, base, '/recognize', 'bad-csrf', url='https://gamma.example/')
            self.assertEqual(err.exception.code, 403)
            recognize.assert_not_called()
            post(opener, base, '/recognize', token, url='https://gamma.example/').read()
            for observed in cases:
                page = post(opener, base, '/recognize', token, url='https://gamma.example/').read().decode()
                self.assertNotIn('id="live-review-panel"', page)
                self.assertIn('id="live-bir-result"', page)
                self.assertIn('id="live-bkb-result"', page)
                if observed.row['search_status'] == 'NOT_TRIGGERED':
                    self.assertNotIn('id="live-lookup-result"', page)
                else:
                    self.assertIn('id="live-lookup-result"', page)
                self.assertNotIn('class="live-split"', page)
                self.assertNotIn('action="/propose"', page)
                self.assertNotIn('action="/decision"', page)
                for ident in (eligible.row['candidate_id'], observed.row['candidate_id']):
                    for route in ('/propose', '/decision'):
                        with self.assertRaises(urllib.error.HTTPError) as err:
                            post(opener, base, route, token, id=ident, action='approve', note='Invalid observation')
                        self.assertEqual(err.exception.code, 409)
            with self.assertRaises(urllib.error.HTTPError) as err:
                post(opener, base, '/recognize', token, url='http://127.0.0.1/')
            self.assertEqual(err.exception.code, 422)
            self.assertIn('Không rõ', err.exception.read().decode())
        self.assertEqual(self.store.load()['candidates'], [])
        self.assertEqual(self.bkb.read_bytes(), self.before)

    def test_live_proposal_rechecks_snapshot(self):
        """TestId=TC-UC-005-S04-014: changed BKB snapshot blocks live proposal and preserves old samples."""
        observed = self.observation()
        self.bkb.write_bytes(self.before + b'\n')
        with self.assertRaisesRegex(ValueError, 'SNAPSHOT_CHANGED'):
            observed.propose(self.store)
        with self.assertRaisesRegex(ValueError, 'SNAPSHOT_CHANGED'):
            observed.propose(self.store, decision=('approve', 'Stale snapshot'))
        self.assertEqual(self.store.load()['candidates'], [])
        self.assertEqual(self.bkb.read_bytes(), self.before + b'\n')
