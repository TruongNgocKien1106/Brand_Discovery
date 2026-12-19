"""Verify the new isolated text recipe, not a fabricated full-corpus result."""
import copy
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from brand_discovery.bir_cv_explanation import validate_prediction_explanation
from brand_discovery.bir_evaluation import validate_replay
from brand_discovery.bir_text_model import RANK_NAMES, RECIPE, TEXT_PROTOCOL, fit_ranker, predict, valid_rank_observation
from brand_discovery.bir_text_training import OcrCache, _score_fold
from brand_discovery.ui.evaluation import render_evaluation
from brand_discovery.ui.reviews import _STYLE
from test_bir_cv_replay import ROOT, fixture, _additive


class TextOnlyTests(unittest.TestCase):
    def test_pinned_text_retrieval_without_visual_features(self):
        """TestId=TC-UC-002-S10-001: real frozen text BKB, no visual model or ground truth in retrieval."""
        code = r'''
from pathlib import Path
import sys
from brand_discovery.bir_text_model import TextBuilder, RANK_NAMES
from brand_discovery.bir_research import _load_original_modules, _verify_package
root = Path.cwd()
original = root/'models/bir'
_verify_package(original)
m = _load_original_modules(original, names=('retrieval','ranker','runtime','bkb_relations'))
library = original/'results/bir_zip_open_brand_library.csv'
builder = TextBuilder(library, m['bkb_relations'].RelationIndex(root/'Input_BIR/BKB/brands.csv', library_csv=library), m['retrieval'], m['runtime'], m['ranker'])
rows = builder.build('https://google.com/', '<title>Google</title><p>Google Search</p>', 'Google Search')
assert rows and any('google' in row['brand'].lower() for row in rows)
assert all(len(row['features']) == len(RANK_NAMES) for row in rows)
assert all(set(row['evidence']['support_sources']) <= {'url','html','ocr'} for row in rows)
assert not any(any(w in n for w in ('logo','dino','image')) for n in RANK_NAMES)
assert 'torch' not in sys.modules and 'bir.visual_reference' not in sys.modules
'''
        proc = subprocess.run([sys.executable, '-c', code], cwd=ROOT, env={**os.environ, 'PYTHONPATH': str(ROOT/'src')}, capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout+proc.stderr)

    def test_actual_outer_models_and_shap(self):
        """TestId=TC-UC-002-S10-002: real CatBoost rank-only fit, held-out groups, exact additive ranking, no inner or decision fit."""
        class Progress:
            def phase(self, _): pass
        entries = []
        for i in range(30):
            known = i%2 == 0
            candidates = []
            for j in range(3):
                good = known and j == 0
                vector = [float((i+k+j)%5)/10 for k in range(len(RANK_NAMES))]
                vector[RANK_NAMES.index('url_support')] = float(good)
                vector[RANK_NAMES.index('html_support')] = float(good)
                ev = dict(official_host_match=good,url=good,html=good,ocr=good,support_count=3 if good else 0,
                          ocr_match={'coverage':float(good)},bkb_relation_features=[0.]*7,support_sources=['url','html','ocr'] if good else [])
                candidates.append(dict(brand_id=str(j),brand='Brand '+str(j),features=vector,evidence=ev,candidate_rank=j+1))
            entries.append(dict(source_sample_id=str(i),sample_id=str(i),source_group='benign' if known else 'bkb_not_found',
                                truth_ids={'0'} if known else set(),candidates=candidates,expected_brands=['Brand 0'] if known else [],
                                unmapped_names=[],ocr_backend='tesseract'))
        group_ids = list(map(str,range(30)))
        held, train = list(range(6)), list(range(6,30))
        parts = [train[k:k+8] for k in range(0,24,8)]
        step = dict(outer_fold=0,train=train,evaluation=held,inner=[([i for i in train if i not in p],p) for p in parts])
        seen, fitted = [], []
        def rank(rows, seed):
            seen.extend(int(r['source_sample_id']) for r in rows)
            model = fit_ranker(rows, seed, iterations=8)
            fitted.append(model)
            return model
        with patch('brand_discovery.bir_text_training.fit_ranker', side_effect=rank) as fit, patch('catboost.CatBoostClassifier.fit', side_effect=AssertionError('No decision fit')):
            predictions = _score_fold(entries, group_ids, step, Progress())
        self.assertEqual(fit.call_count,1)
        self.assertEqual(set(seen),{i for i in train if i%2==0})
        self.assertEqual({int(p['source_sample_id']) for p in predictions},set(held))
        for prediction in predictions:
            validate_prediction_explanation(prediction,prediction['explanation'],text_only=True)
            self.assertEqual(prediction['explanation']['status'],'AVAILABLE')
            self.assertEqual(prediction['status'],'RANKED')
            self.assertEqual(set(prediction['explanation']['ranking']['input_values']), set(RANK_NAMES))
            winner = next(c for c in entries[int(prediction['source_sample_id'])]['candidates'] if c['brand_id'] == prediction['predicted_brand_id'])
            self.assertEqual(prediction['explanation']['ranking']['input_values'], dict(zip(RANK_NAMES,winner['features'])))
            self.assertNotIn('decision_signal',prediction)
            self.assertNotIn('decision_parts',prediction['explanation'])
        # Instrumentation is diagnostic only: exact same ranking and SHAP.
        from types import SimpleNamespace
        from brand_discovery.bir_text_model import TextResearchModel
        candidates = entries[held[0]]['candidates']
        expected = predict(fitted[0], candidates)
        runtime = TextResearchModel.__new__(TextResearchModel)
        runtime.builder = SimpleNamespace(build=lambda *_: candidates)
        runtime.ranker = fitted[0]
        runtime.manifest = {'files': {'ranker.cbm': 'fixture'}, 'bkb': {'brands_summary.csv': 'fixture'}}
        visual = SimpleNamespace(screenshot_bytes=b'fixture', ocr_error=None, ocr_text='Fixture', ocr_backend='FIXTURE')
        actual = runtime.predict_page(b'', url='https://fixture.example/', html_bytes=b'<title>Fixture</title>', visual=visual)
        self.assertEqual(actual['brand_id_hint'], expected['predicted_brand_id'])
        self.assertEqual(actual['ranking_explanation'], expected['explanation']['ranking'])
        self.assertEqual([row['ranker_score'] for row in actual['top_candidates']], [row['score'] for row in expected['top5_candidates']])
        times = actual['timings_ms']
        for key in ('feature_build_ms', 'catboost_rank_ms', 'decision_explanation_ms', 'total_model_ms'):
            self.assertGreaterEqual(times[key], 0)
        self.assertLessEqual(sum(times[key] for key in ('feature_build_ms', 'catboost_rank_ms', 'decision_explanation_ms')), times['total_model_ms'] + .1)
        group_ids[0]=group_ids[6]
        with self.assertRaisesRegex(ValueError,'OUTER_LEAKAGE'):
            _score_fold(entries,group_ids,step,Progress())

    def test_baseline_and_new_report_separate(self):
        """TestId=TC-UC-002-S10-003: text-only SHAP and baseline metrics display, corrupt schemas rejected."""
        historical, report = fixture()
        pred = report['predictions'][0]
        for candidate in pred['top5_candidates']:
            candidate['sources'] = [s for s in candidate.get('sources',[]) if s in ('url','html','ocr')]
        ranking = _additive(RANK_NAMES,pred['top5_candidates'][0]['score'],'CATBOOST_SHAP')
        pred.pop('decision_signal')
        pred.pop('decision_status_source')
        pred.update(status='RANKED', ranking_status_source='GROUPED_OUTER_RANKER', candidate_count=len(pred['top5_candidates']),
                    explanation=dict(status='AVAILABLE',ranking=ranking))
        report.update(protocol=TEXT_PROTOCOL,recipe=RECIPE,runtime={'image_features':False,'decision_model':False,'inner_fits':0},numeric_input={'schema':'BIR-TEXT-NUMERIC-INPUT-V1','sha256':'e'*64,'input_rows':1})
        result = validate_replay(historical,report,text_only=True)
        self.assertEqual(result['baseline_metrics']['top1'],historical['metrics']['top1'])
        self.assertEqual(result['metrics']['mrr5']['value'],1.)
        self.assertNotIn('binary_accuracy',result['metrics'])
        self.assertEqual(result['inner_folds'],0)
        self.assertEqual(result['rows'][0]['baseline_prediction'],historical['rows'][0]['prediction'])
        before = copy.deepcopy(result)
        html = render_evaluation(result,root=ROOT,style=_STYLE)
        from brand_discovery.ui.ranking_details import ranking_shares, ranking_share_text
        shown = html.split('<ol class="eval-rank">', 1)[1].split('</ol>', 1)[0]
        detail = html.split('id="eval-rank-scores"', 1)[1].split('</dialog>', 1)[0]
        scores = [c['score'] for c in pred['top5_candidates']]
        for score, share in zip(scores, ranking_shares(scores)):
            self.assertIn(f'>{ranking_share_text(share)}</span>', shown)
            self.assertIn(f'<td>{score!r}</td>', detail)
        self.assertIn('data-ranking-dialog="eval-rank-scores"', html)
        self.assertEqual(result, before)
        for text in ('BIR Text-only Ranking','Gốc:','Top 5 ứng viên','OCR','BIR gốc','MRR@5'):
            self.assertIn(text,html)
        self.assertNotIn('Accuracy Có/Không',html)
        self.assertNotIn('id="ev-decision"',html)
        self.assertNotIn('Ngưỡng BIR',html)
        bad=copy.deepcopy(report)
        bad['predictions'][0]['decision_signal']=.9
        with self.assertRaisesRegex(ValueError,'RANK_ONLY_REQUIRED'):
            validate_replay(historical,bad,text_only=True)
        broken = copy.deepcopy(report)
        broken['predictions'][0]['top5_candidates'][0]['sources'].append('logo')
        with self.assertRaisesRegex(ValueError,'VISUAL_EVIDENCE'):
            validate_replay(historical,broken,text_only=True)

    def test_compact_report_and_saved_feature_drilldown(self):
        """TestId=TC-UC-002-S10-006: three KPI cards, read-only feature SHAP details and optional exact inputs."""
        from brand_discovery.bir_cv_explanation import validate_additive
        from brand_discovery.ui.ranking_details import dialogs
        from brand_discovery.bir_text_model import _matched_excerpt
        historical, report = fixture()
        pred = report['predictions'][0]
        pred.pop('decision_signal')
        pred.pop('decision_status_source')
        for candidate in pred['top5_candidates']:
            candidate['sources'] = ['url', 'html']
        ranking = _additive(RANK_NAMES, pred['top5_candidates'][0]['score'], 'CATBOOST_SHAP')
        pred.update(status='RANKED', ranking_status_source='GROUPED_OUTER_RANKER', candidate_count=len(pred['top5_candidates']),
                    explanation=dict(status='AVAILABLE', ranking=ranking))
        report.update(protocol=TEXT_PROTOCOL, recipe=RECIPE, runtime={'image_features':False,'decision_model':False,'inner_fits':0},
                      numeric_input={'schema':'BIR-TEXT-NUMERIC-INPUT-V1','sha256':'e'*64,'input_rows':1})
        result = validate_replay(historical, report, text_only=True)
        with patch('brand_discovery.bir_text_model.predict', side_effect=AssertionError('No inference on dashboard')):
            page = render_evaluation(result, root=ROOT, style=_STYLE)
        self.assertEqual(page.count('<div class="eval-metric">'),3)
        self.assertIn('class="fixed-dashboard eval-clean"',page)
        self.assertIn('So sánh &amp; phạm vi',page)
        self.assertIn('data-ranking-dialog="eval-feature-html"',page)
        self.assertIn('html_support',page)
        self.assertIn('+0.050000',page)
        self.assertIn('Đầu vào chưa lưu',page)
        self.assertNotIn('<th>Đầu vào</th>',page)
        self.assertNotIn('<code>html_support</code>',page)
        self.assertNotIn('Hỗ trợ ứng viên hạng 1:',page)
        self.assertNotIn('Điểm gốc ',page)
        self.assertNotIn('Không có đoạn văn bản khớp tên',page)
        self.assertNotIn('Điểm Ranking hạng 1</dt>',page)
        ranking['input_values'] = dict.fromkeys(RANK_NAMES,.75)
        ranking['source_excerpts'] = {'html':'<script>alert(1)</script> Brand'}
        validate_additive(ranking)
        detail = dialogs(ranking,'test-feature',url='https://example.com/')
        self.assertIn('<td>0.75</td>',detail)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt; Brand',detail)
        self.assertNotIn('<script>alert(1)</script>',detail)
        self.assertNotIn('Đầu vào chưa lưu',detail)
        self.assertIn('<th>Đầu vào</th>',detail)
        self.assertIn('Bằng chứng:',detail)
        self.assertIn('URL: https://example.com/',detail)
        self.assertIn('Brand',_matched_excerpt('A Brand page',['Brand']))
        self.assertEqual(_matched_excerpt('Other page',['Brand']),'')
        bad = copy.deepcopy(ranking)
        bad['input_values'].pop('url_support')
        with self.assertRaisesRegex(ValueError,'INPUT_VALUES'):
            validate_additive(bad)
        bad = copy.deepcopy(ranking)
        bad['source_excerpts']['html']='x'*241
        with self.assertRaisesRegex(ValueError,'SOURCE_EXCERPTS'):
            validate_additive(bad)

    def test_rank_only_business_boundary_and_live_chart(self):
        """TestId=TC-UC-002-S10-005: rank1 cannot assert membership or absence; live SHAP, no second calculation."""
        from brand_discovery.catalog import BrandCatalog
        from brand_discovery.live_review import LiveObservation, bir_verdict, observed_bkb_status
        from brand_discovery.ui.reviews import _bir_explanation_fact, _bir_ranking, render_dashboard
        from brand_discovery.ui.evaluation import _explanation_panel
        from brand_discovery.ui.ranking_details import signed_shares, share_text
        from brand_discovery.entity_resolution import resolve_entities
        from brand_discovery.bir_evaluation import _rank_metrics, _ranking_outcome
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            csv=root/'brands.csv'
            csv.write_text('brand_id,name,logo_count\nlookup:Q1,Alpha,1\n')
            catalog=BrandCatalog(csv)
            bir=dict(role='BIR',status='UNKNOWN',research_only=True,feature_mode='TEXT_RANKING',research_decision='RANKED',
                     brand_id_hint='lookup:Q1',brand_name_hint='Alpha',candidate_count=1,
                     top_candidates=[dict(brand_id='lookup:Q1',brand='Alpha',ranker_score=-4.)],
                     ranking_explanation=_additive(RANK_NAMES,-4.,'CATBOOST_SHAP'),reference_bkb_sha256=catalog.snapshot_sha256)
            result=dict(retrieved_url='https://alpha.example/',reference_bkb={'csv_sha256':catalog.snapshot_sha256},
                        recognition={'status':'UNKNOWN','identity_verified':False,'models':[bir]},
                        precheck={'status':'NOT_FOUND','candidates':[]},online_search={'status':'SEARCHED'},
                        discovery={'status':'EVIDENCE_COLLECTED_NEEDS_INDEPENDENT_VERIFICATION'},handoff={'ready_for_staging':False})
            self.assertTrue(valid_rank_observation(bir))
            observed=LiveObservation.from_result(result,{},catalog=catalog).row
            self.assertEqual(bir_verdict(observed),'RANKED')
            self.assertEqual(observed_bkb_status(observed),'NOT_CHECKED')
            # Same persisted ranker explanation, same signed percentages on both screens.
            before = copy.deepcopy(bir)
            ranking = bir['ranking_explanation']
            prediction = {'top5_candidates': [{'brand': 'Alpha', 'brand_id': 'lookup:Q1', 'score': -4.}],
                          'explanation': {'status': 'AVAILABLE', 'ranking': ranking}}
            live_chart = _bir_explanation_fact(bir, 'RANKED')
            eval_chart = _explanation_panel(prediction, replayed=True, text_only=True)
            for chart in (live_chart, eval_chart):
                visible, details = chart.split('<dialog', 1)
                self.assertIn('Top 1: Alpha', visible)
                self.assertIn('<strong>Truy hồi &amp; đối chiếu</strong>', visible)
                self.assertIn('Truy hồi &amp; đối chiếu — Đóng góp', details)
                for value in ('+57.1%', '+14.3%', '-28.6%', '0.0%'):
                    self.assertIn(value, visible)
                for raw in ('+0.200', '+0.050', '-0.100'):
                    self.assertNotIn(raw, visible)
                self.assertIn('Trong nhóm (%)', details)
                self.assertIn('SHAP gốc', details)
                self.assertIn('+100.0%', details)
                self.assertIn('-100.0%', details)
                self.assertIn('+0.200000', details)
                self.assertIn('-0.100000', details)
            self.assertEqual(bir, before)
            self.assertIn('bir-signal-bar', live_chart)
            example = signed_shares(dict(url=-.055, html=1.886, ocr=-.366, combined=2.043))
            self.assertEqual([share_text(v) for v in example.values()], ['-1.3%', '+43.4%', '-8.4%', '+47.0%'])
            self.assertAlmostEqual(sum(abs(v) for v in example.values()), 100.)
            self.assertEqual(signed_shares({'a': 0., 'b': 0.}), {'a': None, 'b': None})
            self.assertEqual(share_text(None), '—')
            zero_ranking = copy.deepcopy(ranking)
            zero_ranking['features'] = dict.fromkeys(RANK_NAMES, 0.)
            zero_ranking['groups'] = dict.fromkeys(ranking['groups'], 0.)
            zero_ranking['base_raw'] = zero_ranking['raw_score']
            zero_bir = dict(bir, ranking_explanation=zero_ranking)
            zero_chart = _bir_explanation_fact(zero_bir, 'RANKED').split('<dialog', 1)[0]
            self.assertEqual(zero_chart.count('bir-signal-value neutral">—'), 4)
            self.assertNotIn('100.0%', zero_chart)
            self.assertEqual(signed_shares({'a': 1e308, 'b': -1e308}), {'a': 50., 'b': -50.})
            # Cancelling features can yield zero net group SHAP but remain visible in drill-down.
            from brand_discovery.bir_cv_explanation import _group
            cancelled = copy.deepcopy(ranking)
            cancelled['features']['url_phrase'] = -.2
            cancelled['groups'] = _group(cancelled['features'])
            cancelled['base_raw'] = cancelled['raw_score'] - sum(cancelled['groups'].values())
            cancel_bir = dict(bir, ranking_explanation=cancelled)
            self.assertTrue(valid_rank_observation(cancel_bir))
            cancelled_chart = _bir_explanation_fact(cancel_bir, 'RANKED')
            self.assertIn('Đóng góp nhóm: 0.0% · Tổng SHAP: +0.000000', cancelled_chart)
            self.assertIn('-50.0%', cancelled_chart.split('<dialog', 1)[1])
            self.assertIn('+50.0%', cancelled_chart.split('<dialog', 1)[1])
            rendered = _bir_ranking(bir, 'RANKED')
            main, detail = rendered.split('<dialog', 1)
            self.assertIn('100.00%', main)
            self.assertNotIn('-4.0000', main)
            self.assertIn('<td>-4.0</td>', detail)
            self.assertIn('Không phải xác suất', detail)
            from brand_discovery.ui.ranking_details import ranking_shares, ranking_share_text
            from math import fsum, isclose
            scores = [9.9311, 1.8411, 1.3919, 1.3452, 1.0633]
            percentages = ranking_shares(scores)
            self.assertAlmostEqual(fsum(percentages), 100.)
            self.assertEqual(ranking_share_text(percentages[0]), '99.92%')
            self.assertEqual(sorted(percentages, reverse=True), percentages)
            self.assertTrue(all(isclose(a, b) for a, b in zip(percentages, ranking_shares([v + 1000. for v in scores]))))
            self.assertEqual(ranking_shares([0., 0.]), [50., 50.])
            self.assertEqual(ranking_shares([-1e308, 1e308]), [0., 100.])
            self.assertEqual(ranking_shares([]), [])
            for invalid in (float('nan'), float('inf'), None, True, '2.0'):
                self.assertEqual(ranking_shares([1., invalid]), [None, None])
            ranked = dict(bir, top_candidates=[dict(brand=f'Candidate <{i}>', ranker_score=v)
                          for i, v in enumerate(scores + [0.])])
            original = copy.deepcopy(ranked)
            shown, raw = _bir_ranking(ranked, 'RANKED').split('<dialog', 1)
            self.assertEqual(shown.count('class="bir-rank-number"'), 5)
            self.assertIn('Candidate &lt;0&gt;', shown)
            self.assertNotIn('Candidate &lt;5&gt;', raw)
            self.assertIn('99.92%', shown)
            self.assertNotIn('9.9311', shown)
            self.assertIn('<td>9.9311</td>', raw)
            self.assertEqual(ranked, original)
            # An independent match can be shown even when BIR ranks a different
            # known brand. Without the required capture/profile, this remains NOT_CHECKED.
            result['retrieved_url'] = 'https://gamma.example/'
            entity = {'wikidata_id':'Q2', 'label':'Gamma <brand>', 'description':'company',
                      'official_website_claims':['https://other.example/', 'https://gamma.example/'],
                      'official_domain_matches_input':True, 'bkb_brand_id_candidate':None}
            result['online_search'] = {'status':'SEARCHED', 'entities':[entity],
                'entity_resolution':resolve_entities(result['retrieved_url'], ['Gamma'], [entity])}
            live = LiveObservation.from_result(result,{},catalog=catalog)
            page = render_dashboard({'candidates':[]}, view='live', live=live)
            self.assertIn('Gamma &lt;brand&gt;', page)
            self.assertIn('https://www.wikidata.org/wiki/Q2', page)
            self.assertIn('QID chưa có trong BKB', page)
            self.assertIn('P856 khớp website', page)
            self.assertNotIn('https://other.example/', page)
            self.assertEqual(observed_bkb_status(live.row),'NOT_CHECKED')
            self.assertNotIn('action="/propose"', page)
            # Ambiguity and a failed lookup cannot masquerade as an outside-BKB match.
            for status in ('AMBIGUOUS', 'NO_PRIMARY_CANDIDATE'):
                result['online_search']['entity_resolution']['status'] = status
                page = render_dashboard({'candidates':[]}, view='live',
                                        live=LiveObservation.from_result(result,{},catalog=catalog))
                self.assertNotIn('QID chưa có trong BKB', page)
            result['retrieved_url'] = 'https://alpha.example/'
            result['online_search'] = {'status':'SEARCHED'}
            result['precheck']={'status':'POSSIBLE_EXISTING','candidates':[{'brand_id':'lookup:Q1','name':'Alpha'}]}
            observed=LiveObservation.from_result(result,{},catalog=catalog).row
            self.assertEqual(observed_bkb_status(observed),'POSSIBLE_EXISTING')
            # Negative rank score is still not an open-set decision; corroboration is the business rule.
            self.assertFalse(observed['identity_verified'])
            no_rank=dict(bir,research_decision='NO_CANDIDATES',candidate_count=0,top_candidates=[],brand_id_hint='',brand_name_hint='',ranking_explanation=None)
            result['recognition']['models']=[no_rank]
            result['precheck']={'status':'NOT_FOUND','candidates':[]}
            result['online_search']={'status':'PARTIAL'}
            self.assertEqual(observed_bkb_status(LiveObservation.from_result(result,{},catalog=catalog).row),'NOT_CHECKED')
            result['online_search']={'status':'SEARCHED'}
            self.assertEqual(observed_bkb_status(LiveObservation.from_result(result,{},catalog=catalog).row),'NOT_FOUND')
            no_rank['decision_explanation']={}
            self.assertFalse(valid_rank_observation(no_rank))
        outside={'label':'bkb_not_found','prediction':{'top1_correct':None,'top5_correct':None,'top5_candidates':[{}]}}
        outside['outcome']=_ranking_outcome(outside,outside['prediction'])
        self.assertEqual(outside['outcome'],'uncertain')
        stats=_rank_metrics([outside])
        self.assertEqual(stats['outside_bkb'],1)
        self.assertIsNone(stats['top1']['value'])

    def test_ocr_cache_reuses_only_matching_inputs(self):
        """TestId=TC-UC-002-S10-004: OCR cache reuse across runs, changed input/version and failures not cached."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            with patch('brand_discovery.bir_text_training._ocr',return_value='Text') as ocr:
                with OcrCache(root,'5.1') as c:
                    self.assertEqual(c.read(b'first'),'Text')
                with OcrCache(root,'5.1') as c:
                    self.assertEqual(c.read(b'first'),'Text')
                    self.assertEqual(c.hits,1)
                    c.read(b'second')
                with OcrCache(root,'5.2') as c:
                    c.read(b'first')
                self.assertEqual(ocr.call_count,3)
                ocr.side_effect=RuntimeError('OCR unavailable')
                with OcrCache(root,'5.2') as c:
                    with self.assertRaises(RuntimeError): c.read(b'third')
                    with self.assertRaises(RuntimeError): c.read(b'third')
                self.assertEqual(ocr.call_count,5)


if __name__=='__main__':
    unittest.main()
