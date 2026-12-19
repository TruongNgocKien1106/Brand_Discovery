"""Fit a separate text-only research model and score the original held-out folds.

The historical model and report remain immutable. Fixed hyperparameters and
ranking parameters are declared before scoring; no outer outcome selects the recipe.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

from .bir_cv_replay import Progress, _unpack_training, _import_training, _prepare_corpus
from .bir_evaluation import LABEL_INDEX, _guard, _digest, _read, load_historical_evaluation, validate_replay
from .bir_research import _PINNED_BIR_MANIFEST, _verify_package
from .bir_text_model import (TEXT_DIR, TEXT_PROTOCOL, RANK_NAMES, RECIPE,
                             TextBuilder, fit_ranker, predict, read_manifest)
from .visual_capture import _ocr


class OcrCache:
    """Reuse only OCR text for identical raster bytes and local OCR configuration."""
    def __init__(self, root, ocr_version):
        path = _guard(root, Path('output/bir_text_ocr.sqlite3'))
        path.parent.mkdir(exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.execute('CREATE TABLE IF NOT EXISTS ocr (key TEXT PRIMARY KEY, text TEXT NOT NULL)')
        self.version = str(ocr_version)
        self.hits = 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.connection.close()

    def read(self, image):
        key = _digest(('psm11/v1/' + self.version + '/' + _digest(image)).encode())
        cached = self.connection.execute('SELECT text FROM ocr WHERE key=?', (key,)).fetchone()
        if cached is not None and isinstance(cached[0], str) and len(cached[0]) <= 12000:
            self.hits += 1
            return cached[0]
        text = _ocr(image)
        self.connection.execute('INSERT OR REPLACE INTO ocr VALUES (?,?)', (key, text))
        self.connection.commit()
        return text


def _ocr_preflight(root, historical, cv):
    """Fail on a missing local engine or invalid real sample before full extraction."""
    import pytesseract
    try:
        version = str(pytesseract.get_tesseract_version())
        if 'eng' not in pytesseract.get_languages(config=''):
            raise RuntimeError('BIR_TEXT_OCR_ENG_MISSING')
    except Exception as exc:
        raise RuntimeError('BIR_TEXT_OCR_PREFLIGHT_FAILED: ' + str(exc)[:350]) from exc
    first = next(r for r in historical['rows'] if r['prediction'] is not None)
    image = _read(_guard(root, LABEL_INDEX.parent / first['relative_dir'] / 'screenshot.png'), 48_000_000)
    if not _digest(image).startswith(first['prediction']['sample_id']):
        raise ValueError('BIR_TEXT_PREFLIGHT_SCREENSHOT_DRIFT')
    try:
        _ocr(cv.core._viewport(image))
    except Exception as exc:
        raise RuntimeError('BIR_TEXT_OCR_SAMPLE_FAILED Sample=' + first['relative_dir']) from exc
    return version


def _extract(root, corpus, rows, builder, cv, ocr_version, progress):
    entries = []
    with OcrCache(root, ocr_version) as cache:
        for i, row in enumerate(rows, 1):
            if i == 1 or i % 10 == 0:
                progress.phase(f'text features {i}/{len(rows)} | OCR cache={cache.hits}')
            sample = '/'.join(row['key'])
            try:
                screenshot = corpus.read(row['key'], 'screenshot.png')
                if not screenshot or _digest(screenshot) != row['screenshot_sha256']:
                    raise ValueError('BIR_TEXT_SCREENSHOT_DRIFT')
                html = corpus.read(row['key'], 'page.html')
                if html is None:
                    raise ValueError('BIR_TEXT_HTML_MISSING')
                ocr = cache.read(cv.core._viewport(screenshot))
                candidates = builder.build(row['url'], cv.benign_field_audit._text(html), ocr)
                entries.append(dict(source_sample_id=sample, source_group=row['group'],
                                    truth_ids=row['truth_ids'], candidates=candidates, ocr_backend='tesseract',
                                    sample_id=row['screenshot_sha256'][:20], expected_brands=[n['brand'] for n in row['names']] if row['group'] == 'benign' else [],
                                    unmapped_names=row['unmapped_names'] if row['group'] == 'benign' else []))
            except Exception as exc:
                raise RuntimeError(f'BIR_TEXT_FEATURE_FAILED Sample={sample} | {type(exc).__name__}: {str(exc)[:300]}') from exc
        progress.phase(f'text features {len(entries)}/{len(rows)} | OCR cache={cache.hits}')
    return entries


def _score_fold(entries, group_ids, step, progress):
    fold = step['outer_fold']
    train, held = step['train'], step['evaluation']
    if set(train) & set(held) or {group_ids[i] for i in train} & {group_ids[i] for i in held}:
        raise ValueError('BIR_TEXT_OUTER_LEAKAGE')
    progress.phase(f'outer {fold+1}/5 | fit ranker on outer-train only')
    ranker = fit_ranker([entries[i] for i in train if entries[i]['source_group'] == 'benign' and entries[i]['truth_ids']], RECIPE['seed']+500+fold)
    predictions = []
    for n, i in enumerate(held, 1):
        if n == 1 or n % 20 == 0:
            progress.phase(f'outer {fold+1}/5 | predict and explain {n}/{len(held)}')
        row = entries[i]
        p = predict(ranker, row['candidates'])
        truth = row['truth_ids']
        p.update({k:row[k] for k in ('source_sample_id', 'sample_id', 'source_group', 'expected_brands', 'unmapped_names', 'ocr_backend')},
                 expected_brand_ids=sorted(truth), group_id=group_ids[i], outer_fold=fold,
                 ranking_status_source='GROUPED_OUTER_RANKER', error='',
                 top1_correct=p['predicted_brand_id'] in truth if truth else None,
                 top5_correct=any(c['brand_id'] in truth for c in p['top5_candidates']) if truth else None)
        predictions.append(p)
    return predictions


def _input_fingerprint(entries, groups):
    digest = hashlib.sha256()
    for row, group in zip(entries, groups):
        # Bind the actual numeric input without writing page content or OCR text.
        numeric_candidates = [{k: v for k, v in c.items() if k != 'source_excerpts'} for c in row['candidates']]
        data = [row['source_sample_id'], group, sorted(row['truth_ids']), numeric_candidates]
        digest.update(json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':')).encode())
        digest.update(b'\n')
    return {'schema':'BIR-TEXT-NUMERIC-INPUT-V1', 'sha256':digest.hexdigest(), 'input_rows':len(entries)}


def train(root: Path):
    root = root.resolve()
    historical = load_historical_evaluation(root)
    destination = _guard(root, TEXT_DIR)
    # Existing generated package is immutable for this ranking-only recipe. A dashboard open
    # or a repeated successful run must not retrain or overwrite either model.
    if destination.exists():
        read_manifest(root)
        return validate_replay(historical, json.loads(_read(destination / 'evaluation.json', 32*1024*1024)), text_only=True)
    _verify_package(_guard(root, Path('models/bir')))
    for row in historical['rows']:
        if not _guard(root, LABEL_INDEX.parent / row['relative_dir']).is_dir():
            raise ValueError('BIR_TEXT_LOCAL_SAMPLE_MISSING ' + row['relative_dir'])
    os.environ['HF_HUB_OFFLINE'] = '1'
    os.environ['TRANSFORMERS_OFFLINE'] = '1'
    with Progress() as progress, tempfile.TemporaryDirectory(prefix='bir-text-training-') as folder:
        work = Path(folder).resolve()
        summary, split = _unpack_training(root, work)
        _verify_package(work)
        cv, grouped, _, _ = _import_training(work, ranking_only=True)  # Only shared corpus/split helpers; no decision or visual fitting.
        progress.phase('OCR engine and real-sample preflight')
        ocr_version = _ocr_preflight(root, historical, cv)
        corpus, rows, plans, groups, split_mode, original_version, library, relations = _prepare_corpus(
            root, work, cv, grouped, historical, summary, split, progress)
        builder = TextBuilder(library, relations, cv.baseline.retrieval, cv.core.runtime, cv.ranker)
        entries = _extract(root, corpus, rows, builder, cv, ocr_version, progress)
        fingerprint = _input_fingerprint(entries, groups)
        predictions = []
        for step in plans:
            predictions.extend(_score_fold(entries, groups, step, progress))
        runtime = cv._runtime_dependency_versions()
        runtime.pop("ranker_trials", None)  # Historical trials are not used by the fixed ranking recipe.
        runtime["libraries"].pop("torch", None)
        report = dict(version=1, protocol=TEXT_PROTOCOL, label_sha256=_digest((root / LABEL_INDEX).read_bytes()),
                      training_manifest_sha256=_PINNED_BIR_MANIFEST, corpus_fingerprint=split['corpus_identity_sha256'],
                      numeric_input=fingerprint, recipe=RECIPE, numeric_input_matches=False,
                      runtime={**runtime, 'ocr':ocr_version, 'split_planner':split_mode,
                               'original_split_sklearn':original_version, 'image_features':False, 'decision_model':False, 'inner_fits':0}, predictions=predictions)
        checked = validate_replay(historical, report, text_only=True)
        progress.phase('fit final text-only ranker from full development data')
        final_ranker = fit_ranker([r for r in entries if r['source_group'] == 'benign' and r['truth_ids']], RECIPE['seed']+901)
        bkb = {c['relative_path']:c['sha256'] for c in summary['bkb_snapshot']['components'].values()}
        if any(_digest(_guard(root, Path('Input_BIR/BKB') / name).read_bytes()) != digest for name, digest in bkb.items()):
            raise ValueError('BIR_TEXT_BKB_DRIFT')
        if _digest((root / LABEL_INDEX).read_bytes()) != report['label_sha256']:
            raise ValueError('BIR_TEXT_LABEL_DRIFT')
        _verify_package(_guard(root, Path('models/bir')))
        # Publish models + complete evaluation together, never over the baseline.
        destination.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.bir-text-', dir=destination.parent) as staged:
            package = Path(staged) / 'package'
            package.mkdir()
            final_ranker.save_model(str(package / 'ranker.cbm'))
            (package / 'evaluation.json').write_text(json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(',', ':')), encoding='utf-8')
            files = {name:_digest(_read(package/name, 32*1024*1024)) for name in ('ranker.cbm', 'evaluation.json')}
            manifest = dict(version=1, protocol=TEXT_PROTOCOL, original_manifest=_PINNED_BIR_MANIFEST,
                            research_only=True, recipe=RECIPE, rank_features=list(RANK_NAMES),
                            bkb=bkb, files=files)
            (package / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
            if _guard(root, TEXT_DIR).exists():
                raise ValueError('BIR_TEXT_DESTINATION_EXISTS')
            os.rename(package, destination)
        return checked


def main():
    try:
        result = train(Path(__file__).resolve().parents[2])
    except Exception as exc:
        import traceback
        traceback.print_exc()
        print('[FAIL] BIR_TEXT_TRAIN | ' + type(exc).__name__, flush=True)
        return 1
    m = result['metrics']
    print(f'[PASS] BIR_TEXT_TRAIN | OuterTest={m["admitted"]}/{m["admitted"]} | Explained={result["explained"]} | Excluded={m["excluded"]} | Top1={m["top1"]["value"]:.6f} | Top5={m["top5"]["value"]:.6f}', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
