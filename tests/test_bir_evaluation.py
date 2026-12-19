"""Pinned grouped outer-test evidence: no retraining or live recognition on GET."""
from __future__ import annotations

import hashlib
import http.cookiejar
import io
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock

from PIL import Image

from brand_discovery.bir_evaluation import ARCHIVE, LABEL_INDEX, load_historical_evaluation, sample_screenshot
from brand_discovery.review_queue import PendingBrandReviews
from brand_discovery.ui.reviews import build_handler

ROOT = Path(__file__).resolve().parents[1]


class BirEvaluationTests(unittest.TestCase):
    def copy_inputs(self, root: Path) -> None:
        (root / LABEL_INDEX).parent.mkdir(parents=True)
        shutil.copyfile(ROOT / LABEL_INDEX, root / LABEL_INDEX)
        shutil.copyfile(ROOT / ARCHIVE, root / ARCHIVE)

    def test_all_historical_outer_test_rows_and_metrics(self):
        """TestId=TC-UC-002-S09-001: real pinned outer-fold coverage and metric denominators."""
        report = load_historical_evaluation(ROOT)
        metrics = report['metrics']
        self.assertEqual((metrics['total'], metrics['admitted'], metrics['excluded'], metrics['unmapped_known']),
                         (1964, 1613, 351, 25))
        self.assertEqual(metrics['counts'], {'correct': 1004, 'wrong': 322, 'uncertain': 638})
        self.assertEqual(len({r['relative_dir'] for r in report['rows']}), 1964)
        self.assertEqual(metrics['matrix']['known'], {'MATCHED': 566, 'UNKNOWN': 259, 'AMBIGUOUS': 200, 'EVALUATION_ERROR': 0})
        self.assertEqual(metrics['matrix']['absent'], {'MATCHED': 57, 'UNKNOWN': 458, 'AMBIGUOUS': 73, 'EVALUATION_ERROR': 0})
        for name, numerator, denominator in [('top1', 834, 1000), ('top5', 918, 1000),
                                                ('identity_accuracy', 1004, 1588), ('binary_accuracy', 1024, 1613),
                                                ('precision', 566, 623), ('recall', 566, 1025), ('coverage', 1340, 1613)]:
            self.assertEqual(metrics[name], {'numerator': numerator, 'denominator': denominator,
                                             'value': numerator / denominator})
        folds = {}
        for row in report['rows']:
            pred = row['prediction']
            if pred:
                self.assertEqual(folds.setdefault(pred['group_id'], pred['outer_fold']), pred['outer_fold'])
                self.assertNotIn('decision_explanation', pred)
            else:
                self.assertEqual(row['outcome'], 'uncertain')
        self.assertEqual(set(folds.values()), set(range(5)))

    def test_mismatched_or_corrupt_inputs_fail_closed(self):
        """TestId=TC-UC-002-S09-002: changed label index or archive cannot be scored."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.copy_inputs(root)
            with (root / LABEL_INDEX).open('ab') as stream:
                stream.write(b'\n')
            with self.assertRaisesRegex(ValueError, 'BIR_EVAL_LABEL_INDEX_HASH_MISMATCH'):
                load_historical_evaluation(root)
            shutil.copyfile(ROOT / LABEL_INDEX, root / LABEL_INDEX)
            (root / ARCHIVE).write_bytes(b'not a zip')
            with self.assertRaisesRegex(ValueError, 'BIR_EVAL_ARCHIVE_INVALID'):
                load_historical_evaluation(root)

    def test_evaluation_ui_read_only_without_live_inference(self):
        """TestId=TC-UC-002-S09-003: authenticated default evaluation, all three filters, no model run or proposal."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.copy_inputs(root)
            before = hashlib.sha256((root / LABEL_INDEX).read_bytes()).digest()
            archive_before = hashlib.sha256((root / ARCHIVE).read_bytes()).digest()
            report = load_historical_evaluation(root)
            recognizer = Mock(side_effect=AssertionError('evaluation must not invoke the checkpoint'))
            store = PendingBrandReviews(root)
            token = 'outer-test-secret'
            server = ThreadingHTTPServer(('127.0.0.1', 0), build_handler(store, token, recognizer=recognizer, evaluation_home=True))
            thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
            thread.start()
            base = 'http://127.0.0.1:' + str(server.server_port)
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            try:
                for path in ('/?tab=evaluation', '/evaluation/screenshot?id=bkb_found/0123456789ab'):
                    with self.assertRaises(urllib.error.HTTPError) as denied:
                        opener.open(base + path)
                    self.assertEqual(denied.exception.code, 403)
                    denied.exception.close()
                page = opener.open(base + '/?token=' + token).read().decode()
                for text in ('Đánh giá BIR', '1,613/1,964', '83.4%', '91.8%', '63.2%', 'Top 5 ứng viên', 'Outer-test không lưu SHAP'):
                    self.assertIn(text, page)
                self.assertNotIn('Tính tín hiệu', page)
                self.assertNotIn('action="/propose"', page)
                for outcome, count in report['metrics']['counts'].items():
                    page = opener.open(base + '/?tab=evaluation&group=' + outcome).read().decode()
                    self.assertIn(f'id="filter-count">{count}/{count}', page)
                    self.assertEqual(page.count('class="item" data-search='), count)
                excluded = next(r for r in report['rows'] if not r['prediction'])
                path = '/?' + urllib.parse.urlencode({'tab': 'evaluation', 'group': 'uncertain', 'id': excluded['relative_dir']})
                page = opener.open(base + path).read().decode()
                self.assertIn('Bị loại trước cross-validation', page)
                self.assertNotIn('class="eval-rank"', page)
                live = opener.open(base + '/?tab=live').read().decode()
                self.assertIn('href="/?tab=evaluation"', live)
                self.assertIn('action="/recognize"', live)
                self.assertNotIn('Danh sách mẫu</a>', live)
                recognizer.assert_not_called()
                self.assertEqual(store.load()['candidates'], [])
                self.assertEqual(hashlib.sha256((root / LABEL_INDEX).read_bytes()).digest(), before)
                self.assertEqual(hashlib.sha256((root / ARCHIVE).read_bytes()).digest(), archive_before)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)

    def test_screenshot_must_match_recorded_digest(self):
        """TestId=TC-UC-002-S09-004: original screenshot is bounded and checked before display."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            relative = 'bkb_found/0123456789ab'
            path = root / LABEL_INDEX.parent / relative / 'screenshot.png'
            path.parent.mkdir(parents=True)
            stream = io.BytesIO()
            Image.new('RGB', (64, 48), 'green').save(stream, format='PNG')
            payload = stream.getvalue()
            row = {'relative_dir': relative, 'prediction': {'sample_id': hashlib.sha256(payload).hexdigest()[:20]}}
            path.write_bytes(payload)
            self.assertTrue(sample_screenshot(root, row).startswith(b'\xff\xd8'))
            path.write_bytes(payload + b'changed')
            self.assertIsNone(sample_screenshot(root, row))
            self.assertIsNone(sample_screenshot(root, {**row, 'prediction': None}))
            self.assertIsNone(sample_screenshot(root, {**row, 'relative_dir': '../../outside'}))


if __name__ == '__main__':
    unittest.main()
