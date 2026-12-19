"""Text-only BIR: URL, HTML, OCR text and frozen BKB relations, no image scores."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

from .bir_cv_explanation import additive
from .bir_evaluation import _guard, _digest, _read
from .bir_research import _PINNED_BIR_MANIFEST, _load_original_modules, _verify_package
from .recognition import ModelError
from .metrics import start_ns, elapsed_ms

TEXT_DIR = Path('models/bir_text_ranker')
TEXT_PROTOCOL = 'TEXT_RANKING_GROUPED_OUTER_TEST'
RANK_NAMES = ('candidate_rank', 'retrieval_score', 'legacy_retrieval_score', 'legacy_score_missing',
              'extended_retrieval_score', 'extended_score_missing', 'token_overlap',
              'structured_token_overlap', 'html_phrase', 'structured_phrase', 'url_phrase',
              'char_similarity', 'url_domain_exact', 'linked_domain_matches', 'is_legacy_anchor',
              'matched_variant_is_alias', 'ocr_support', 'ocr_coverage', 'html_support',
              'url_support', 'source_agreement', 'bkb_corporate_link_text', 'bkb_history_link_text',
              'bkb_brand_link_text', 'bkb_operated_by_text', 'bkb_context_link_text',
              'bkb_unverified_text', 'bkb_same_entity_claim_text')
# Fixed before outer-test; no decision model or open-set rejection threshold.
RECIPE = {'rank_iterations': 200, 'rank_loss': 'PairLogit', 'rank_depth': 5,
          'retrieval': 'bm25_rrf', 'ocr': 'tesseract_psm11', 'seed': 42}


def _matched_excerpt(text, variants):
    """Bounded literal evidence, not a substitute for the feature vector."""
    for variant in variants:
        if not isinstance(variant, str) or not variant.strip() or len(variant) > 180:
            continue
        match = re.search(re.escape(variant), text, flags=re.IGNORECASE)
        if match:
            start = max(0, match.start() - 28)
            end = min(len(text), match.end() + 28, start + 240)
            return text[start:end]
    return ""


class TextBuilder:
    def __init__(self, library, relations, retrieval, runtime, ranker):
        self.retrieval, self.runtime, self.ranker = retrieval, runtime, ranker
        self.brands = retrieval.B(library)
        if not self.brands or len({b[0] for b in self.brands}) != len(self.brands):
            raise ValueError('BIR_TEXT_LIBRARY_INVALID')
        self.index = retrieval.I(self.brands)
        self.lexical = retrieval.BKBTextBM25(self.brands)
        self.relations = relations

    def build(self, url: str, html: str, ocr_text: str) -> list[dict]:
        """No screenshot, crop, label, or visual index enters candidate construction."""
        if tuple(self.ranker.FEATURE_NAMES) != RANK_NAMES[:16]:
            raise ValueError('BIR_TEXT_RANK_SCHEMA_DRIFT')
        if not isinstance(ocr_text, str):
            raise ValueError('BIR_TEXT_OCR_REQUIRED')
        rt, ret = self.runtime, self.retrieval
        text = rt.parse_html_text(html)
        ocr = rt._clean_text(ocr_text, rt.MAX_OCR_CHARS)
        host = ret.D(url)
        candidates, _ = ret.R7({'url': url, 'url_host': host}, text, self.index, ocr, self.lexical)
        rows = []
        for i, candidate in enumerate(candidates, 1):
            row = dict(candidate, candidate_rank=i)
            ident = row['lookup_brand_id']
            brand = self.index[0][ident]
            support = rt._candidate_support(row, brand, ocr)
            relation = self.relations.features(ident, ' '.join((url, text['visible_text'], text['structured_text'], ocr)))
            support['official_host_match'] = host in brand[4]
            support['bkb_relation_features'] = relation
            vector = self.ranker.vectorize(row) + [float(support['ocr']), float(support['ocr_match']['coverage']),
                float(support['html']), float(support['url']), float(max(0, support['support_count'] - 1))] + list(relation)
            if len(vector) != len(RANK_NAMES) or not all(math.isfinite(v) for v in vector):
                raise ValueError('BIR_TEXT_FEATURE_INVALID')
            # Capture only short literal snippets from the actual parsed text.
            # Retrieval and ranker inputs are unchanged; snippets are evidence, not features.
            variants = (row.get('matched_variant'), brand[1])
            sources = {'url': url, 'html': ' '.join((text['visible_text'], text['structured_text'])), 'ocr': ocr}
            excerpts = {k: _matched_excerpt(v, ((support['ocr_match'].get('matched_variant'), *variants)
                                                if k == 'ocr' else variants))
                        for k, v in sources.items()}
            rows.append(dict(brand_id=ident, brand=brand[1], features=vector, evidence=support,
                             candidate_rank=i, source_excerpts={k: v for k, v in excerpts.items() if v}))
        return rows


def fit_ranker(entries, seed, *, iterations=RECIPE['rank_iterations']):
    from catboost import CatBoostRanker, Pool
    features, labels, groups = [], [], []
    for i, row in enumerate(entries):
        candidates = row['candidates']
        truth = row['truth_ids']
        relevance = [int(c['brand_id'] in truth) for c in candidates]
        if row['source_group'] != 'benign' or not relevance or min(relevance) == max(relevance):
            continue
        features.extend(c['features'] for c in candidates)
        labels.extend(relevance)
        groups.extend([i] * len(candidates))
    if len(set(groups)) < 2:
        raise ValueError('BIR_TEXT_RANK_TRAIN_TOO_SMALL')
    model = CatBoostRanker(loss_function=RECIPE['rank_loss'], iterations=iterations,
                            depth=RECIPE['rank_depth'], learning_rate=.05, l2_leaf_reg=7,
                            random_seed=seed, thread_count=4, allow_writing_files=False, verbose=False)
    model.fit(Pool(features, label=labels, group_id=groups, feature_names=list(RANK_NAMES)))
    return model


def predict(ranker, candidates, *, timings=None):
    """Return a relative ranking, never an open-set membership decision."""
    import numpy as np
    if not candidates:
        return dict(status='NO_CANDIDATES', predicted_brand='', predicted_brand_id='',
                    top5_candidates=[], candidate_count=0, explanation={'status': 'NO_CANDIDATES'})
    rank_started = start_ns() if timings is not None else None
    scores = np.asarray(ranker.predict([c['features'] for c in candidates], thread_count=1), dtype=float)
    if scores.shape != (len(candidates),) or not np.isfinite(scores).all():
        raise ValueError('BIR_TEXT_RANK_SCORES_INVALID')
    order = sorted(range(len(scores)), key=lambda i: (-scores[i], i))
    top = [dict(brand=candidates[i]['brand'], brand_id=candidates[i]['brand_id'], score=float(scores[i]),
                sources=candidates[i]['evidence']['support_sources']) for i in order[:5]]
    winner = candidates[order[0]]
    if timings is not None:
        timings['catboost_rank_ms'] = elapsed_ms(rank_started)
    shap_started = start_ns() if timings is not None else None
    ranking = additive(ranker, RANK_NAMES, winner['features'])
    if timings is not None:
        timings['decision_explanation_ms'] = elapsed_ms(shap_started)
    ranking['input_values'] = dict(zip(RANK_NAMES, map(float, winner['features'])))
    ranking['source_excerpts'] = dict(winner.get('source_excerpts', {}))
    return dict(status='RANKED', predicted_brand=top[0]['brand'], predicted_brand_id=top[0]['brand_id'],
                top5_candidates=top, candidate_count=len(candidates),
                explanation=dict(status='AVAILABLE', ranking=ranking))


def valid_rank_observation(bir: dict) -> bool:
    """A stored/live ranking is valid only with the actual winner's explanation."""
    from .bir_cv_explanation import validate_prediction_explanation
    try:
        if (bir.get('feature_mode') != 'TEXT_RANKING' or
                'research_probability_not_validated_for_url' in bir or 'decision_explanation' in bir or
                not isinstance(bir.get('top_candidates'), list)):
            return False
        top = [dict(brand_id=c['brand_id'], brand=c['brand'], score=c['ranker_score']) for c in bir['top_candidates']]
        count = bir.get('candidate_count')
        if (type(count) is not int or count < 0 or len(top) != min(5, count) or
                any(not isinstance(c['brand_id'], str) or not c['brand_id'] or not isinstance(c['brand'], str) or
                    type(c['score']) not in (int, float) or not math.isfinite(c['score']) for c in top) or
                len({c['brand_id'] for c in top}) != len(top) or
                any(a['score'] < b['score'] for a, b in zip(top, top[1:])) or
                bir.get('brand_id_hint') != (top[0]['brand_id'] if top else '') or
                bir.get('brand_name_hint') != (top[0]['brand'] if top else '')):
            return False
        prediction = dict(status=bir.get('research_decision'), top5_candidates=top,
                          predicted_brand_id=bir.get('brand_id_hint'))
        explanation = (dict(status='AVAILABLE', ranking=bir['ranking_explanation']) if top
                       else {'status': 'NO_CANDIDATES'})
        validate_prediction_explanation(prediction, explanation, text_only=True)
        return True
    except (KeyError, ValueError, TypeError, OverflowError, AttributeError):
        return False


def read_manifest(root: Path) -> dict:
    """Only a complete, locally generated text-only package is selectable."""
    root = root.resolve()
    manifest = json.loads(_read(_guard(root, TEXT_DIR / 'manifest.json'), 64 * 1024))
    if (not isinstance(manifest, dict) or manifest.get('protocol') != TEXT_PROTOCOL or manifest.get('version') != 1 or
            manifest.get('original_manifest') != _PINNED_BIR_MANIFEST or manifest.get('recipe') != RECIPE or
            manifest.get('rank_features') != list(RANK_NAMES) or 'decision_features' in manifest or
            manifest.get('research_only') is not True or not isinstance(manifest.get('files'), dict) or set(manifest['files']) != {'ranker.cbm', 'evaluation.json'}):
        raise ValueError('BIR_TEXT_MANIFEST_INVALID')
    for name, digest in manifest['files'].items():
        if _digest(_read(_guard(root, TEXT_DIR / name), 32 * 1024 * 1024)) != digest:
            raise ValueError('BIR_TEXT_PACKAGE_HASH_MISMATCH')
    original = _guard(root, Path('models/bir'))
    _verify_package(original)
    policy = json.loads(_read(original / 'results/bir_zip_open_decision_policy.json', 256 * 1024))
    expected_bkb = {c['relative_path']: c['sha256'] for c in policy['bkb_snapshot']['components'].values()}
    if manifest.get('bkb') != expected_bkb:
        raise ValueError('BIR_TEXT_BKB_PROVENANCE_INVALID')
    for name in ('brands_summary.csv', 'brands.csv'):
        if _digest(_read(_guard(root, Path('Input_BIR/BKB') / name), 32 * 1024 * 1024)) != manifest['bkb'][name]:
            raise ValueError('BIR_TEXT_BKB_DRIFT')
    return manifest


class TextResearchModel:
    role = 'BIR'
    text_only = True
    visual_capture = True  # Rendering is solely to supply OCR and UI evidence.
    has_dino = False

    def __init__(self, root: Path, catalog):
        from catboost import CatBoostRanker, CatBoostError
        self.root = root.resolve()
        self.manifest = read_manifest(self.root)
        original = _guard(self.root, Path('models/bir'))
        modules = _load_original_modules(original, names=('retrieval', 'ranker', 'runtime', 'bkb_relations'))
        library = original / 'results/bir_zip_open_brand_library.csv'
        relations = modules['bkb_relations'].RelationIndex(self.root / 'Input_BIR/BKB/brands.csv', library_csv=library)
        self.builder = TextBuilder(library, relations, modules['retrieval'], modules['runtime'], modules['ranker'])
        if len(self.builder.brands) != catalog.brand_count or any(not catalog.has_brand_id(b[0]) for b in self.builder.brands):
            raise ModelError('BIR_TEXT_LIBRARY_NOT_BKB')
        self.ranker = CatBoostRanker()
        try:
            self.ranker.load_model(str(self.root / TEXT_DIR / 'ranker.cbm'))
        except CatBoostError as exc:
            raise ModelError('BIR_TEXT_CHECKPOINT_INVALID') from exc
        if self.ranker.feature_names_ != list(RANK_NAMES):
            raise ModelError('BIR_TEXT_MODEL_SCHEMA_INVALID')

    def verify_frozen_inputs(self):
        if read_manifest(self.root) != self.manifest:
            raise ModelError('BIR_TEXT_SESSION_MODEL_CHANGED_RESTART_REQUIRED')

    def predict_page(self, image_bytes, *, url, html_bytes, visual=None):
        # A missing OCR engine is not evidence that a brand is unknown.
        if not visual or not visual.screenshot_bytes or visual.ocr_error:
            raise ModelError('BIR_TEXT_OCR_UNAVAILABLE')
        total_started = start_ns()
        try:
            feature_started = start_ns()
            candidates = self.builder.build(url, html_bytes[:800_000].decode('utf-8-sig', 'replace'), visual.ocr_text)
            timings = {'feature_build_ms': elapsed_ms(feature_started)}
            pred = predict(self.ranker, candidates, timings=timings)
            timings['total_model_ms'] = elapsed_ms(total_started)
        except Exception as exc:
            raise ModelError('BIR_TEXT_INFERENCE_FAILED') from exc
        explanation = pred['explanation']
        return dict(role='BIR', status='UNKNOWN', reason='BIR_TEXT_RESEARCH_ONLY', research_only=True,
                    feature_mode='TEXT_RANKING', research_decision=pred['status'], brand_id_hint=pred['predicted_brand_id'],
                    brand_name_hint=pred['predicted_brand'],
                    top_candidates=[dict(brand=c['brand'], brand_id=c['brand_id'], ranker_score=c['score']) for c in pred['top5_candidates']],
                    candidate_count=len(candidates), ranking_explanation=explanation.get('ranking'),
                    model_sha256=self.manifest['files']['ranker.cbm'],
                    reference_bkb_sha256=self.manifest['bkb']['brands_summary.csv'], ocr_used=bool(visual.ocr_text),
                    ocr_backend=visual.ocr_backend, screenshot_used=True, timings_ms=timings)
