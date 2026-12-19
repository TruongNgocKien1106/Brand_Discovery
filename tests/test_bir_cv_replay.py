"""Offline checks of replay mechanics, not a claim of full labeled-data accuracy."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from brand_discovery.bir_cv_explanation import (RANK_SCHEMA, META_SCHEMAS, _group,
    validate_prediction_explanation)
from brand_discovery.bir_cv_replay import _assert_split, replay
from brand_discovery.bir_evaluation import (ARCHIVE, LABEL_INDEX, REPLAY_REPORT, _LABEL_SHA,
    load_historical_evaluation, load_evaluation, summarize, validate_replay)
from brand_discovery.bir_research import _PINNED_BIR_MANIFEST
from brand_discovery.ui.evaluation import render_evaluation
from brand_discovery.ui.reviews import _STYLE

ROOT = Path(__file__).resolve().parents[1]


def _additive(names, raw, method):
    # A synthetic serialization fixture for the loader, not benchmark results.
    values = dict.fromkeys(names, 0.0)
    values["url_support"] = .2
    values["ocr_support"] = -.1
    values["html_support"] = .05
    return dict(method=method, base_raw=raw - .15, raw_score=raw,
                features=values, groups=_group(values))


def fixture():
    historical = load_historical_evaluation(ROOT)
    row = copy.deepcopy(next(r for r in historical["rows"] if r["outcome"] == "correct" and r["label"] == "bkb_found"))
    historical = {**historical, "rows": [row], "metrics": summarize([row])}
    pred = copy.deepcopy(row["prediction"])
    pred["status"] = "MATCHED"
    pred["decision_signal"] = .9
    pred["expected_brand_ids"] = [pred["predicted_brand_id"]]
    pred["top1_correct"] = pred["top5_correct"] = True
    rank = _additive(RANK_SCHEMA, pred["top5_candidates"][0]["score"], "CATBOOST_SHAP")
    decision = _additive(META_SCHEMAS[0], math.log(9), "LINEAR_CENTERED_LOGIT")
    decision.update(score=.9, calibration={"method": "identity"})
    pred["explanation"] = dict(status="AVAILABLE", ranking=rank, decision_parts={"decision": decision},
                               unknown_below=.4, matched_at=.8)
    report = dict(version=1, protocol="REPLAYED_GROUPED_OUTER_TEST", label_sha256=_LABEL_SHA,
                  training_manifest_sha256=_PINNED_BIR_MANIFEST, corpus_fingerprint=historical["corpus_fingerprint"],
                  numeric_input=dict(schema="BIR-CV-NUMERIC-INPUT-V1", sha256="f"*64, input_rows=1),
                  iteration_cap=450, runtime={}, numeric_input_matches=False, predictions=[pred])
    return historical, report


class BirCvReplayTests(unittest.TestCase):
    def test_real_fold_model_additivity_and_calibration(self):
        """TestId=TC-UC-002-S09-005: real CatBoost and logistic outputs, projected features and gate scores."""
        # A subprocess keeps the training namespace separate from frozen runtime tests.
        code = r'''
from pathlib import Path
from tempfile import TemporaryDirectory
import math
import numpy as np
from catboost import CatBoostRanker, Pool
from brand_discovery.bir_cv_replay import _unpack_training, _import_training
from brand_discovery.bir_cv_explanation import explain_outer, RANK_SCHEMA, META_SCHEMAS
from brand_discovery.bir_research import _verify_package
with TemporaryDirectory() as folder:
    work = Path(folder).resolve()
    _unpack_training(Path.cwd(), work)
    _verify_package(work)
    cv, grouped, decision, visual = _import_training(work)
    assert RANK_SCHEMA == set(cv.multimodal.FEATURE_NAMES)
    assert set(META_SCHEMAS) == {frozenset(v) for v in decision.FEATURE_SETS.values()}
    rng = np.random.default_rng(42)
    data = rng.normal(size=(36, len(RANK_SCHEMA)))
    ranker = CatBoostRanker(iterations=8, depth=3, loss_function='YetiRank', thread_count=1, verbose=False, allow_writing_files=False)
    ranker.fit(Pool(data, label=[1,0,0]*12, group_id=np.repeat(np.arange(12),3), feature_names=cv.multimodal.FEATURE_NAMES))
    ids = ['a','b','c']
    row = dict(error='', candidate_ids=ids, features=data[:3].tolist(), candidates=[dict(candidate_rank=i+1, evidence=dict(url=i==0, html=i!=1, ocr=i==2, logo=i==2, logo_similarity=.5, support_count=2, support_sources=['url','html'])) for i in range(3)])
    features, scores, order = decision.observation(ranker, row, cv._ranking)
    for family, schema in [('catboost','baseline'), ('logistic','rank_scale_v1'), ('two_gate_logistic','rank_scale_v1')]:
        names = list(decision.FEATURE_SETS[schema])
        x = rng.normal(size=(40,len(names)))
        y = [0,1]*20
        policy = dict(model_family=family, meta_feature_set=schema, meta_features=names, unknown_below=.2, matched_at=.7,
                      probability_calibration=dict(method='sigmoid', slope=.8, intercept=-.1))
        if family == 'two_gate_logistic':
            classifier = decision.TwoGateLogistic(decision._fit('logistic',x,y,42),decision._fit('logistic',x,y,43))
            policy.update(gate_a_known_below=.4, gate_calibrations={k:dict(method='identity') for k in ('known','correct_given_known')})
        else:
            classifier = decision._fit(family,x,y,42)
        status, score = decision.decide(classifier,policy,features,rank_scores=scores,rank_order=order)
        prediction = dict(status=status, decision_signal=score, predicted_brand_id=ids[order[0]],
                          top5_candidates=[dict(brand_id=ids[i],score=round(scores[i],6)) for i in order])
        result = explain_outer(cv,decision,ranker,classifier,policy,row,prediction)
        assert result['status'] == 'AVAILABLE'
        assert abs(result['ranking']['raw_score']-scores[order[0]])<1e-6
        assert all(set(p['groups']) == {'url','html','ocr','combined'} for p in result['decision_parts'].values())
        assert ('known' in result['decision_parts']) == (family=='two_gate_logistic')
'''
        proc = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
                              capture_output=True, text=True, timeout=90)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_split_leakage_and_coverage_denied(self):
        """TestId=TC-UC-002-S09-006: complete disjoint outer and inner partitions required before fitting."""
        rows = [{"key": ("benign", str(i))} for i in range(15)]
        split = {"samples": [{"sample_id": "/".join(r["key"]), "group_id": str(i)} for i, r in enumerate(rows)]}
        plans = []
        for fold in range(5):
            held = list(range(fold*3, fold*3+3))
            train = [i for i in range(15) if i not in held]
            inner = [(list(set(train)-set(train[n:n+4])), train[n:n+4]) for n in range(0,12,4)]
            plans.append(dict(train=train, evaluation=held, inner=inner))
        self.assertEqual(len(_assert_split(plans,split,split,rows)),15)
        changed = copy.deepcopy(plans)
        changed[0]['inner'][0][0].append(0)
        with self.assertRaisesRegex(ValueError,'INNER_LEAKAGE'):
            _assert_split(changed,split,split,rows)
        changed = copy.deepcopy(plans)
        changed[0]['train'].append(0)
        with self.assertRaisesRegex(ValueError,'OUTER_LEAKAGE'):
            _assert_split(changed,split,split,rows)
        with self.assertRaisesRegex(ValueError,'SPLIT_MISMATCH'):
            _assert_split(plans,split,{},rows)

    def test_pinned_split_replays_across_shuffle_mapping_versions(self):
        """TestId=TC-UC-002-S09-009: archived group/fold membership survives splitter drift, not corpus drift."""
        # Run the authentic pinned planner in its isolated module namespace. The
        # archive carries all historical sample and group IDs; synthetic URL and
        # screenshot keys reconstruct those groups without pretending to have
        # the original capture bytes or original numeric training features.
        code = r'''
from pathlib import Path
from tempfile import TemporaryDirectory
import copy
import hashlib
from brand_discovery.bir_cv_replay import _unpack_training, _import_training, _replay_plan
with TemporaryDirectory() as folder:
    work = Path(folder).resolve()
    summary, expected = _unpack_training(Path.cwd(), work)
    cv, grouped, decision, visual = _import_training(work)
    rows = []
    for sample in expected['samples']:
        ident = sample['sample_id']
        rows.append(dict(key=tuple(ident.split('/',1)), group=sample['source_group'],
                         host=sample['group_id'] + '.invalid',
                         url_key=hashlib.sha256(('url:'+ident).encode()).hexdigest(),
                         screenshot_sha256=hashlib.sha256(('image:'+ident).encode()).hexdigest()))
    _, native = grouped.plan(rows, 5, 3, cv.ranker.RANDOM_SEED)
    # The synthetic media keys deliberately have their own corpus digest. All
    # 1613 real archived identities, outer memberships, and inner audit counts
    # remain untouched. No result/accuracy is computed from this fixture.
    fixture = dict(expected, corpus_identity_sha256=native['corpus_identity_sha256'])
    old_version = summary['runtime_reproducibility']['libraries']['scikit-learn']
    native_splitter = grouped._folds
    plans, groups, mode = _replay_plan(grouped, rows, fixture, cv.ranker.RANDOM_SEED, old_version)
    assert grouped._folds is native_splitter
    assert len(rows) == len(groups) == 1613
    assert mode in ('native', 'sklearn_1_6_1_shuffle_compat')
    assert mode == ('native' if native == fixture else 'sklearn_1_6_1_shuffle_compat')
    actual = {rows[i]['key']: plan['outer_fold'] for plan in plans for i in plan['evaluation']}
    assert actual == {tuple(s['sample_id'].split('/',1)):s['outer_fold'] for s in expected['samples']}
    # The historical group audit and inner seeds were compared in _replay_plan.
    # An unchanged count is not enough: changed capture identity must stop.
    changed = copy.deepcopy(rows)
    changed[0]['screenshot_sha256'] = 'a'*64
    try:
        _replay_plan(grouped, changed, fixture, cv.ranker.RANDOM_SEED, old_version)
    except ValueError as exc:
        assert 'CORPUS_DRIFT' in str(exc)
    else:
        raise AssertionError('changed screenshot accepted')
    assert grouped._folds is native_splitter
    wrong = copy.deepcopy(fixture)
    wrong['group_balance_audit'][0]['inner'][0]['train_groups'] += 1
    try:
        _replay_plan(grouped, rows, wrong, cv.ranker.RANDOM_SEED, old_version)
    except ValueError as exc:
        assert 'SPLIT_MISMATCH' in str(exc)
    else:
        raise AssertionError('changed inner audit accepted')
    assert grouped._folds is native_splitter
'''
        proc = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                              env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_report_validation_and_chart_use_same_new_predictions(self):
        """TestId=TC-UC-002-S09-007: saved attribution and verdict bound together; missing or corrupt evidence fails."""
        historical, report = fixture()
        result = validate_replay(historical, report)
        self.assertEqual(result['explained'],1)
        self.assertEqual(result['metrics']['identity_accuracy']['value'],1)
        html = render_evaluation(result, root=ROOT, style=_STYLE)
        for expected in ('Outer-test tái chạy', 'Có giải thích: 1/1', 'Tỷ trọng tín hiệu BIR (%)', 'id="ev-view-decision"',
                         'id="ev-view-ranking"', 'OCR', 'Truy hồi &amp; đối chiếu', 'Top 5 ứng viên', 'Ngưỡng BIR', '0.900000'):
            self.assertIn(expected,html)
        self.assertNotIn('>Ảnh</span>',html)
        self.assertNotIn('Tính tín hiệu',html)
        self.assertNotIn('Outer-test không lưu SHAP',html)
        for field in ('raw_score','groups','features'):
            broken = copy.deepcopy(report)
            explanation = broken['predictions'][0]['explanation']['ranking']
            if field == 'raw_score': explanation[field] += 1
            else: explanation[field].pop(next(iter(explanation[field])))
            with self.assertRaises(ValueError): validate_replay(historical,broken)
        broken = copy.deepcopy(report)
        broken['predictions'][0]['decision_signal'] = .1
        with self.assertRaisesRegex(ValueError,'VERDICT'):
            validate_replay(historical,broken)
        broken = copy.deepcopy(report)
        broken['predictions'] = []
        with self.assertRaisesRegex(ValueError,'COVERAGE'):
            validate_replay(historical,broken)
        broken = copy.deepcopy(report)
        broken['predictions'][0]['outer_fold'] = (broken['predictions'][0]['outer_fold']+1)%5
        with self.assertRaisesRegex(ValueError,'ALIGNMENT'):
            validate_replay(historical,broken)

    def test_missing_media_and_partial_report_fail_before_training(self):
        """TestId=TC-UC-002-S09-008: no local captures, no replay; invalid saved report cannot masquerade as fresh."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root/LABEL_INDEX).parent.mkdir(parents=True)
            shutil.copyfile(ROOT/LABEL_INDEX,root/LABEL_INDEX)
            shutil.copyfile(ROOT/ARCHIVE,root/ARCHIVE)
            before = hashlib.sha256((root/ARCHIVE).read_bytes()).hexdigest()
            with patch('brand_discovery.bir_cv_replay._unpack_training') as unpack:
                with self.assertRaisesRegex(ValueError,'LOCAL_SAMPLE_MISSING'):
                    replay(root)
                unpack.assert_not_called()
            self.assertFalse((root/REPLAY_REPORT).exists())
            self.assertEqual(load_evaluation(root)['protocol'],'HISTORICAL_GROUPED_OUTER_TEST')
            (root/REPLAY_REPORT).parent.mkdir()
            (root/REPLAY_REPORT).write_text('{}')
            with self.assertRaisesRegex(ValueError,'REPLAY_REPORT_INVALID'):
                load_evaluation(root)
            self.assertEqual(hashlib.sha256((root/ARCHIVE).read_bytes()).hexdigest(),before)


if __name__ == '__main__':
    unittest.main()
