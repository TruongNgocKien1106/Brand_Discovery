"""Read-only display of persisted ranking scores and attributions, never inference."""
from __future__ import annotations

import html
import math
from brand_discovery.bir_cv_explanation import _BY_FEATURE

LABELS = {'url': 'URL', 'html': 'HTML', 'ocr': 'OCR', 'combined': 'Truy hồi & đối chiếu'}
NAMES = {
    'candidate_rank': 'Hạng truy xuất ban đầu', 'retrieval_score': 'Điểm truy xuất hợp nhất',
    'legacy_retrieval_score': 'Điểm truy xuất cơ sở', 'legacy_score_missing': 'Thiếu điểm truy xuất cơ sở',
    'extended_retrieval_score': 'Điểm truy xuất mở rộng', 'extended_score_missing': 'Thiếu điểm truy xuất mở rộng',
    'token_overlap': 'Độ trùng từ trong HTML', 'structured_token_overlap': 'Độ trùng từ có cấu trúc',
    'html_phrase': 'Cụm tên trong HTML', 'structured_phrase': 'Cụm tên có cấu trúc',
    'url_phrase': 'Cụm tên trong URL', 'char_similarity': 'Tương đồng ký tự',
    'url_domain_exact': 'Tên miền khớp BKB', 'linked_domain_matches': 'Liên kết tới tên miền BKB',
    'is_legacy_anchor': 'Ứng viên từ truy xuất cơ sở', 'matched_variant_is_alias': 'Khớp tên thay thế',
    'ocr_support': 'OCR hỗ trợ ứng viên', 'ocr_coverage': 'Độ bao phủ từ OCR',
    'html_support': 'HTML hỗ trợ ứng viên', 'url_support': 'URL hỗ trợ ứng viên',
    'source_agreement': 'Đồng thuận giữa nguồn', 'bkb_corporate_link_text': 'Quan hệ doanh nghiệp',
    'bkb_history_link_text': 'Quan hệ lịch sử', 'bkb_brand_link_text': 'Quan hệ thương hiệu',
    'bkb_operated_by_text': 'Quan hệ đơn vị vận hành', 'bkb_context_link_text': 'Quan hệ ngữ cảnh',
    'bkb_unverified_text': 'Quan hệ chưa xác minh', 'bkb_same_entity_claim_text': 'Tuyên bố cùng thực thể',
}
CSS = """
.ranking-drill-row{border:0;background:none;color:inherit;padding:0;min-height:0;font-weight:inherit;text-align:left;cursor:pointer;width:100%;border-radius:4px}.ranking-drill-row strong{text-decoration:underline;text-underline-offset:3px;white-space:nowrap}.ranking-drill-row:hover{background:#eaf2fa}.ranking-detail{width:min(94vw,900px)}.ranking-detail table,.ranking-scope table{width:100%;border-collapse:collapse;font-size:16px;line-height:1.4}
.ranking-detail th,.ranking-detail td,.ranking-scope th,.ranking-scope td{padding:8px 10px;text-align:left;border-bottom:1px solid #dce4ec;vertical-align:top}
.ranking-detail th:not(:first-child),.ranking-detail td:not(:first-child),.ranking-scope th:not(:first-child),.ranking-scope td:not(:first-child){text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.ranking-detail td:first-child{overflow-wrap:anywhere}.ranking-detail .positive{color:#166534}.ranking-detail .negative{color:#b91c1c}.ranking-detail p,.ranking-scope p{font-size:15px;line-height:1.45;margin:8px 0}.ranking-detail .source-excerpt{white-space:pre-wrap;overflow-wrap:anywhere;background:#f1f5f9;border-radius:6px;padding:9px}.ranking-detail .detail-total{font-weight:700;color:#174d81;font-size:18px}.ranking-detail .input-missing{color:#596c80;font-size:13px;margin:8px 0 0}.ranking-detail .source-excerpt{font-size:15px}
/* Signed ranker percentages use one numeric column in both dashboards. */
.ranking-drill-row.bir-signal,.ranking-drill-row.eval-contrib{grid-template-columns:minmax(0,min(36%,8em)) minmax(0,1fr) 4.8em}
.bir-signal strong,.eval-contrib strong,.ranking-drill-row strong{min-width:0;white-space:normal;overflow-wrap:anywhere}
.ranking-drill-row .bir-signal-value,.ranking-drill-row output{white-space:nowrap}
.ranking-subject{display:block;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:.78em;line-height:1.2;color:#536477;margin:0 0 4px;font-weight:600}
.rank-share-heading{display:flex;justify-content:space-between;align-items:baseline;gap:6px;flex-wrap:wrap}
.rank-share-detail{border:0;background:none;padding:0;min-height:0;color:#174d81;text-decoration:underline;text-underline-offset:2px;font-size:.78em;line-height:1.2;font-weight:600;white-space:nowrap;cursor:pointer}
.rank-share-detail:hover{background:#eaf2fa;color:#174d81}.rank-share-detail:focus-visible{outline:2px solid #0b5798;outline-offset:2px}
.rank-share-value{white-space:nowrap;font-variant-numeric:tabular-nums}
"""


def _e(value):
    return html.escape(str(value), quote=True)


PERCENT_HELP = "Tỷ trọng SHAP có dấu; + tăng điểm, − giảm điểm. Tổng độ lớn trước làm tròn bằng 100% nếu có đóng góp; không phải xác suất."


RANK_SHARE_HELP = ("Tỷ trọng Softmax của các điểm trong danh sách Top 5 đang hiển thị (tổng trước làm tròn bằng 100% khi đủ điểm). "
                   "Không phải xác suất nhận diện đúng hoặc kết luận BKB. Bấm để xem điểm Ranking gốc.")


def _finite_score(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except (OverflowError, ValueError):
        return False


def ranking_shares(scores):
    """Display-only, stable Softmax over the displayed candidates, in original order.

    Do not invent shares from incomplete/invalid evidence or silently omit a score.
    No model, classification or evaluation data are changed.
    """
    scores = list(scores)
    if not scores or not all(_finite_score(score) for score in scores):
        return [None] * len(scores)
    scores = [float(score) for score in scores]
    peak = max(scores)
    weights = [math.exp(score - peak) for score in scores]
    total = math.fsum(weights)
    return [100.0 * (weight / total) for weight in weights]


def ranking_share_text(share):
    return '—' if share is None else f'{share:.2f}%'


def ranking_heading(target):
    return (f'<h3 class="rank-share-heading" title="{_e(RANK_SHARE_HELP)}">Top 5 ứng viên '
            f'<button type="button" class="rank-share-detail" data-ranking-dialog="{_e(target)}" '
            f'aria-haspopup="dialog" aria-controls="{_e(target)}" '
            'aria-label="Tỷ trọng (%), xem điểm Ranking gốc" title="Xem điểm Ranking gốc">Tỷ trọng (%)</button></h3>')


def ranking_score_dialog(rows, shares, target):
    """Raw scores from the exact same displayed rows, including missing scores."""
    out = [f'<dialog class="fact-viewer ranking-detail" id="{_e(target)}" aria-labelledby="{_e(target)}-title">',
           f'<div class="fact-viewer-head"><h2 id="{_e(target)}-title">Điểm Ranking gốc</h2>'
           '<button type="button" data-close-ranking>Đóng ×</button></div>',
           f'<p>{_e(RANK_SHARE_HELP)}</p>',
           '<table><thead><tr><th>Ứng viên</th><th>Tỷ trọng (%)</th><th>Điểm Ranking gốc</th></tr></thead><tbody>']
    for rank, ((name, score), share) in enumerate(zip(rows, shares), 1):
        raw = repr(score) if _finite_score(score) else '—'
        out.append(f'<tr><td>{rank}. {_e(name)}</td><td>{ranking_share_text(share)}</td><td>{_e(raw)}</td></tr>')
    out.append('</tbody></table></dialog>')
    return ''.join(out)


def signed_shares(values):
    """Normalize signed contributions by their total absolute magnitude.

    Values come from validated persisted explanations. Scaling avoids overflow;
    an all-zero set has no meaningful percentage denominator.
    """
    scale = max((abs(value) for value in values.values()), default=0.0)
    if not scale:
        return dict.fromkeys(values)
    scaled = {key: value / scale for key, value in values.items()}
    total = math.fsum(abs(value) for value in scaled.values())
    return {key: 100 * (value / total) for key, value in scaled.items()}


def share_text(share):
    if share is None:
        return '—'
    return f'{share:+.1f}%' if share else '0.0%'


def candidate_caption(name):
    return f'<span class="ranking-subject" title="{_e(name)}">Top 1: {_e(name)}</span>'


def row_start(group, prefix, css_class):
    target = prefix + '-' + group
    return (f'<button type="button" class="{css_class} ranking-drill-row" data-ranking-dialog="{target}" '
            f'aria-haspopup="dialog" aria-controls="{target}" title="Xem từng đặc trưng: {_e(LABELS[group])}">')


def dialogs(record, prefix, *, url=''):
    """Old reports expose actual feature SHAP; only new records carry raw inputs."""
    inputs = record.get('input_values') or {}
    excerpts = record.get('source_excerpts') or {}
    group_shares = signed_shares(record['groups'])
    out = []
    for group, label in LABELS.items():
        target = prefix + '-' + group
        out.append(f'<dialog class="fact-viewer ranking-detail" id="{target}" aria-labelledby="{target}-title"><div class="fact-viewer-head"><h2 id="{target}-title">{_e(label)} — Đóng góp</h2><button type="button" data-close-ranking>Đóng ×</button></div>')
        out.append(f'<p class="detail-total">Đóng góp nhóm: {share_text(group_shares[group])} · Tổng SHAP: {record["groups"][group]:+.6f}</p>')
        out.append('<table><thead><tr><th>Đặc trưng</th>')
        if inputs:
            out.append('<th>Đầu vào</th>')
        out.append('<th title="SHAP từng đặc trưng chia tổng độ lớn SHAP của các đặc trưng trong nhóm; không phải xác suất">Trong nhóm (%)</th><th title="Đóng góp có dấu vào điểm xếp hạng, không phải xác suất">SHAP gốc</th></tr></thead><tbody>')
        features = [(k, v) for k, v in record['features'].items() if _BY_FEATURE[k] == group]
        feature_shares = signed_shares(dict(features))
        for name, value in sorted(features, key=lambda item: (-abs(item[1]), item[0])):
            direction = 'positive' if value > 0 else 'negative' if value < 0 else ''
            out.append(f'<tr><td title="{_e(name)}">{_e(NAMES.get(name, name))}</td>')
            if inputs:
                out.append(f'<td>{inputs[name]:.6g}</td>')
            out.append(f'<td class="{direction}">{share_text(feature_shares[name])}</td><td class="{direction}">{value:+.6f}</td></tr>')
        out.append('</tbody></table>')
        if group == 'url' and url:
            out.append('<p class="source-excerpt">URL: ' + _e(url) + '</p>')
        if group in excerpts:
            out.append('<p class="source-excerpt"><strong>Bằng chứng:</strong> ' + _e(excerpts[group]) + '</p>')
        if not inputs:
            out.append('<p class="input-missing">Đầu vào chưa lưu</p>')
        out.append('</dialog>')
    return ''.join(out)
