"""Read-only presentation of historical and replayed outer-fold evidence."""
from __future__ import annotations

import html
import urllib.parse
from pathlib import Path

from brand_discovery.bir_evaluation import local_sample_url
from brand_discovery.bir_cv_explanation import GROUPS
from brand_discovery.ui import ranking_details

_OUTCOMES = {"correct": "Đúng", "wrong": "Sai", "uncertain": "Không rõ"}
_STATES = {"MATCHED": "Khớp", "UNKNOWN": "Không nhận ra", "AMBIGUOUS": "Mơ hồ",
           "EVALUATION_ERROR": "Lỗi", "RANKED": "Đã xếp hạng", "NO_CANDIDATES": "Không có ứng viên"}
_CSS = """
.eval-intro{font-size:.78rem;margin:0 0 8px;color:#46596c;line-height:1.3}
.eval-metrics{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:8px;margin-bottom:10px;flex:none}
.eval-metric{background:#fff;border:1px solid #d6e0ea;border-radius:9px;padding:9px 12px;min-width:0}
.eval-metric strong{display:block;font-size:1.45rem;line-height:1.1;color:#174d81}.eval-metric span{font-size:.75rem;display:block}.eval-metric small{margin:4px 0 0;font-size:.62rem;line-height:1.2}
.eval-panel{font-size:.8rem}.eval-panel h2{font-size:1.12rem}.eval-panel h3{font-size:.86rem;margin:10px 0 5px}
.eval-panel .fact{padding:5px 0}.eval-panel .fact dt,.eval-panel .fact dd{font-size:.8rem;line-height:1.25;overflow-wrap:anywhere}
.eval-matrix{width:100%;border-collapse:collapse;text-align:right;font-size:.72rem;table-layout:fixed}.eval-matrix td,.eval-matrix th{border-bottom:1px solid #e1e7ed;padding:4px}.eval-matrix th:first-child{text-align:left;width:26%}.eval-matrix .good{color:#166534;font-weight:700;background:#ecf6ee}.eval-matrix .bad{color:#9b362e;background:#fbe8e6}
.eval-grid{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:12px;margin:8px 0}
.eval-box{border:1px solid #d6e0ea;background:#f7f9fc;padding:8px 12px;border-radius:8px;min-width:0}.eval-box h3{margin:0 0 6px}
.eval-rank{list-style:none;padding:0;margin:0}.eval-rank li{display:grid;grid-template-columns:20px minmax(0,1fr) auto;align-items:center;gap:7px;border-top:1px solid #dce4ec;padding:5px 0;font-size:.76rem}.eval-rank li:first-child{font-weight:700;color:#0b5798}.eval-rank li span:nth-child(2){overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.eval-sources{display:flex;gap:5px;flex-wrap:wrap;margin:6px 0}.eval-source{padding:3px 9px;border-radius:5px;border:1px solid #ccd6df;color:#657487}.eval-source.on{background:#e5f3e9;color:#20643b;border-color:#a9cbb3;font-weight:700}
.eval-panel .muted{font-size:.72rem}.eval-panel .heading-row{display:flex;align-items:center;justify-content:space-between;gap:8px}.eval-panel .heading-row h2{margin:0;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.eval-overview{margin:0 0 9px;flex:none}.eval-overview{display:flex;align-items:center;justify-content:space-between;gap:10px}.eval-overview button{font-size:.72rem;padding:5px 10px;min-height:30px}.eval-overview summary{font-weight:650;cursor:pointer;font-size:.8rem}.eval-overview dialog{width:min(94vw,980px);max-height:85vh;overflow:auto}.eval-overview dialog::backdrop{background:#0008}
.eval-detail-facts{margin-top:6px}.eval-note{font-size:.68rem;color:#596c80;line-height:1.25;margin:4px 0}
@media(min-width:761px) and (min-height:600px){body.fixed-dashboard .eval-panel{overflow:hidden}.fixed-dashboard .eval-panel .fact{padding:5px 0}.fixed-dashboard .eval-panel .fact dt,.fixed-dashboard .eval-panel .fact dd{font-size:.8rem}}
@media(max-width:1100px){.eval-metrics{grid-template-columns:repeat(3,minmax(0,1fr))}.eval-grid{gap:6px}.eval-box{padding:6px}.eval-metric{padding:6px}.eval-panel{font-size:.72rem}}
@media(min-width:761px) and (max-height:740px){.eval-intro{font-size:12px}.eval-metric strong{font-size:22px}.eval-metric{padding:5px 8px}.eval-metric span,.eval-metric small{font-size:12px}.eval-panel .fact dt,.eval-panel .fact dd,.fixed-dashboard .eval-panel .fact dt,.fixed-dashboard .eval-panel .fact dd{font-size:13px}.eval-panel .fact{padding:3px 0}.eval-grid{margin:4px 0}.eval-rank li{padding:2px 0;font-size:13px}.eval-box{padding:6px 8px}.eval-panel h2{font-size:20px}.eval-box h3{font-size:15px}.eval-note{font-size:11px}.eval-sources{margin:3px 0}.eval-source{padding:2px 6px}.eval-overview{margin-bottom:5px}}
@media(max-width:760px){.eval-metrics{grid-template-columns:repeat(2,minmax(0,1fr))}.eval-grid{grid-template-columns:1fr}}

.eval-choices{display:flex;gap:4px;flex-wrap:wrap;align-items:center;margin:0 0 7px}.eval-choices label{font-size:12px;display:inline-flex;align-items:center;gap:3px;padding:3px 5px;border-radius:5px;background:#fff;border:1px solid #c8d5e3;cursor:pointer}.eval-choices label:has(input:checked){font-weight:700;color:#0b5798;border-color:#0b5798}.eval-choices input{accent-color:#0b5798;margin:0}.eval-chart-switch .eval-chart-view{display:none}.eval-chart-switch:has(#ev-decision:checked) #ev-view-decision,.eval-chart-switch:has(#ev-ranking:checked) #ev-view-ranking,.eval-chart-switch:has(#ev-known:checked) #ev-view-known,.eval-chart-switch:has(#ev-correct:checked) #ev-view-correct{display:block}.eval-contrib{display:grid;grid-template-columns:minmax(62px,auto) minmax(40px,1fr) 48px 55px;gap:6px;align-items:center;font-size:15px;line-height:1.25;margin:4px 0}.eval-contrib strong,.eval-contrib output{font-variant-numeric:tabular-nums}.eval-contrib output{text-align:right;font-size:14px}.eval-track{background:#e4eaf0;height:17px;border-radius:4px;overflow:hidden}.eval-fill{display:block;height:100%;border-radius:3px}.eval-fill.positive{background:#25804a}.eval-fill.negative{background:#b91c1c}.eval-contrib output.positive{color:#166534}.eval-contrib output.negative{color:#b91c1c}.eval-score{margin:0 0 5px;display:flex;justify-content:space-between;gap:7px;align-items:baseline;font-size:13px}.eval-score strong{font-size:18px;color:#174d81}.eval-explain-meta{font-size:12px;color:#46596c;margin:5px 0 0}.eval-panel .eval-box h3{font-size:17px}.eval-rank li{font-size:15px}.eval-panel .fact dt,.eval-panel .fact dd{font-size:15px}.eval-box .eval-screenshot{font-size:13px;display:inline-block;margin-top:3px}.eval-decision-facts{font-variant-numeric:tabular-nums}
@media(min-width:761px) and (min-height:741px){.fixed-dashboard .eval-panel .fact dt,.fixed-dashboard .eval-panel .fact dd{font-size:16px}.eval-metric strong{font-size:24px}.eval-metric span{font-size:13px}.eval-metric small{font-size:11px}.eval-intro{font-size:13px}.eval-contrib{font-size:16px}.eval-rank li{font-size:16px;padding:6px 0}}
@media(min-width:761px) and (max-height:740px){.eval-contrib{font-size:12px;margin:2px 0;gap:4px;grid-template-columns:60px minmax(26px,1fr) 40px 47px}.eval-contrib output{font-size:12px}.eval-track{height:12px}.eval-choices{margin-bottom:3px}.eval-choices label{font-size:11px;padding:2px 3px}.eval-score{font-size:11px;margin-bottom:2px}.eval-score strong{font-size:15px}.eval-explain-meta{font-size:11px;margin-top:3px}.eval-panel .eval-box h3{font-size:14px}.eval-rank li{font-size:13px}.eval-box .eval-screenshot{font-size:12px}}
.eval-clean .eval-kpi-row{display:flex;gap:10px;align-items:stretch;flex:none;margin-bottom:12px}
.eval-clean .eval-metrics{flex:1;grid-template-columns:repeat(3,minmax(0,1fr));margin:0}
.eval-clean .eval-metric{padding:9px 13px}.eval-clean .eval-metric span{font-size:15px}.eval-clean .eval-metric strong{font-size:30px;margin-top:3px}
.eval-clean #show-evaluation-matrix{align-self:center;background:#fff;color:#174d81;border:1px solid #b3c3d4;font-size:14px;padding:8px 10px;white-space:nowrap}
.eval-clean .eval-panel h2{font-size:23px}.eval-clean .eval-panel>h3{margin:3px 0 5px;font-size:18px}.eval-clean .eval-box h3{font-size:18px;margin:0 0 5px}.eval-clean .eval-grid{margin:6px 0 8px}
.eval-clean .eval-contrib{grid-template-columns:76px minmax(32px,1fr) 57px 65px;font-size:16px;margin:5px 0}.eval-clean .eval-contrib output{font-size:15px}.eval-clean .eval-track{height:22px}.eval-clean .eval-rank li{font-size:16px;padding:4px 0;line-height:1.25}
.eval-clean .eval-panel .fact dt,.eval-clean .eval-panel .fact dd{font-size:16px;line-height:1.4}.eval-clean .eval-panel .fact{padding:5px 0}
.eval-heading-actions{display:flex;align-items:center;gap:12px}.eval-clean .eval-screenshot{font-size:15px;font-weight:600;display:inline-block;margin:4px 0 0}
@media(min-width:1400px) and (min-height:780px){.eval-clean .eval-metric strong{font-size:34px}.eval-clean .eval-metric span{font-size:16px}.eval-clean .eval-panel h2{font-size:26px}.eval-clean .eval-box h3{font-size:21px}.eval-clean .eval-contrib{grid-template-columns:88px minmax(30px,1fr) 60px 75px;font-size:18px;margin:5px 0}.eval-clean .eval-contrib output{font-size:17px}.eval-clean .eval-track{height:25px}.eval-clean .eval-rank li{font-size:18px;padding:4px 0}.eval-clean .eval-panel .fact dt,.eval-clean .eval-panel .fact dd{font-size:18px}}
@media(max-height:740px){.eval-clean .eval-kpi-row{margin-bottom:6px}.eval-clean .eval-metric{padding:6px 10px}.eval-clean .eval-metric span{font-size:13px}.eval-clean .eval-metric strong{font-size:24px}.eval-clean .eval-box h3{font-size:16px}.eval-clean .eval-contrib{grid-template-columns:69px minmax(22px,1fr) 47px 55px;font-size:14px;margin:3px 0}.eval-clean .eval-contrib output{font-size:13px}.eval-clean .eval-track{height:16px}.eval-clean .eval-rank li{font-size:14px;padding:4px 0}.eval-clean .eval-panel .fact dt,.eval-clean .eval-panel .fact dd{font-size:14px}.eval-clean .eval-panel .fact{padding:3px 0}.eval-clean .eval-grid{margin:5px 0}.eval-clean .eval-screenshot{font-size:13px}}
@media(max-width:760px){.eval-clean .eval-kpi-row{flex-wrap:wrap}.eval-clean #show-evaluation-matrix{margin-left:auto}.eval-clean .eval-contrib{grid-template-columns:70px minmax(20px,1fr) 48px 60px}}
""" + ranking_details.CSS


def _e(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _percent(metric: dict) -> str:
    return "—" if metric["value"] is None else f'{100 * metric["value"]:.1f}%'


def _label(row: dict) -> str:
    return row.get("brand") or row["sample_id"]


def _badge(outcome: str, *, ranking=False) -> str:
    cls = {"correct": "approved", "wrong": "rejected", "uncertain": "pending"}[outcome]
    label = {"correct": "Top 1 đúng", "wrong": "Top 1 sai", "uncertain": "Không chấm"}[outcome] if ranking else _OUTCOMES[outcome]
    return f'<span class="tag {cls}">{label}</span>'


def _fact(label: str, value: object) -> str:
    return '<div class="fact"><dt>' + _e(label) + '</dt><dd>' + _e(value) + '</dd></div>'


def _matrix(metrics: dict) -> str:
    out = ['<table class="eval-matrix"><thead><tr><th>Nhãn thật</th><th>Khớp</th><th>Không nhận ra</th><th>Mơ hồ</th><th>Lỗi</th></tr></thead><tbody>']
    for key, label in (("known", "Có BKB"), ("absent", "Không BKB")):
        out.append('<tr><th>' + label + '</th>')
        for status in ("MATCHED", "UNKNOWN", "AMBIGUOUS", "EVALUATION_ERROR"):
            cls = ('good' if (key, status) in {('known', 'MATCHED'), ('absent', 'UNKNOWN')}
                   else 'bad' if (key, status) in {('known', 'UNKNOWN'), ('absent', 'MATCHED')} else '')
            out.append(f'<td class="{cls}">{metrics["matrix"][key][status]}</td>')
        out.append('</tr>')
    out.append('</tbody></table>')
    return ''.join(out)


def _contribution_chart(record: dict, *, view: str, drilldown: bool = False, url: str = "") -> str:
    groups = record["groups"]
    shares = ranking_details.signed_shares(groups)
    method = "SHAP" if record["method"] == "CATBOOST_SHAP" else "Logistic · logit"
    out = ['<section class="eval-chart-view" id="ev-view-', view, '">']
    if not drilldown:
        out.extend(['<div class="eval-score"><span>', method, '</span><strong>', f'{record.get("score", record["raw_score"]):.6f}', '</strong></div>'])
    for key in GROUPS:
        label = ranking_details.LABELS[key]
        score = groups[key]
        direction = "positive" if score >= 0 else "negative"
        share = abs(shares[key] or 0.0)
        opening = ranking_details.row_start(key, 'eval-feature', 'eval-contrib') if drilldown else '<div class="eval-contrib">'
        out.extend([opening, '<strong>', _e(label), '</strong><span class="eval-track" aria-hidden="true"><span class="eval-fill ', direction,
                    '" style="width:', f'{share:.3f}', '%"></span></span>'])
        if drilldown:
            out.extend(['<output class="', direction, '">', ranking_details.share_text(shares[key]), '</output></button>'])
        else:
            out.extend(['<output>', f'{share:.1f}%' if shares[key] is not None else '—',
                        '</output><output class="', direction, '">', f'{score:+.3f}', '</output></div>'])
    if not drilldown:
        out.extend(['<div class="eval-explain-meta">Điểm gốc ', f'{record["base_raw"]:+.3f}', ' → Điểm thô ', f'{record["raw_score"]:+.3f}', '</div>'])
    out.append('</section>')
    if drilldown:
        out.append(ranking_details.dialogs(record, 'eval-feature', url=url))
    return ''.join(out)


def _explanation_panel(prediction: dict, *, replayed: bool, text_only: bool = False, url: str = "") -> str:
    explanation = prediction.get("explanation")
    if text_only and explanation and explanation["status"] == "AVAILABLE":
        return ('<h3 title="' + _e(ranking_details.PERCENT_HELP) + '">Đóng góp Ranking (%)</h3>' +
                ranking_details.candidate_caption(prediction['top5_candidates'][0]['brand']) +
                _contribution_chart(explanation["ranking"], view="ranking", drilldown=True, url=url))
    if replayed and explanation and explanation["status"] == "AVAILABLE":
        parts = explanation["decision_parts"]
        # Different classifier families have different additive spaces. Never
        # present the two-gate product as one additive SHAP decomposition.
        if "decision" in parts:
            choices = [("decision", "Decision", parts["decision"])]
        else:
            choices = [("known", "Decision A", parts["known"]),
                       ("correct", "Decision B", parts["correct_given_known"])]
        choices.append(("ranking", "Ranking", explanation["ranking"]))
        out = ['<h3 title="Tỷ trọng độ lớn đóng góp ròng; xanh tăng điểm, đỏ giảm điểm. OCR gồm cả đặc trưng hình ảnh. Truy hồi &amp; đối chiếu gồm tín hiệu hỗn hợp, không phải xác suất.">Tỷ trọng tín hiệu BIR (%)</h3><div class="eval-chart-switch"><div class="eval-choices">']
        if text_only:
            out[0] = out[0].replace('OCR gồm cả đặc trưng hình ảnh.', 'OCR chỉ dùng văn bản.')
        for i, (key, label, _) in enumerate(choices):
            out.extend(['<label><input type="radio" name="eval-explanation" id="ev-', key, '"', ' checked' if i == 0 else '', '>', label, '</label>'])
        out.append('</div>')
        for key, _, record in choices:
            out.append(_contribution_chart(record, view=key))
        out.append('</div>')
        return ''.join(out)
    if replayed:
        return '<h3>Tín hiệu BIR</h3><p class="eval-note">Không có ứng viên để tính đóng góp.</p>'
    top = prediction['top5_candidates']
    support = set(top[0]['sources']) if top else set()
    if 'logo' in support:
        support.add('ocr')
    out = ['<h3>Tín hiệu ứng viên hạng 1</h3><div class="eval-sources">']
    for key, label in (("url", "URL"), ("html", "HTML"), ("ocr", "OCR")):
        out.extend(['<span class="eval-source', ' on' if key in support else '', '">', label, '</span>'])
    out.append('</div><p class="eval-note">Outer-test không lưu SHAP. ReviewEvaluation tạo báo cáo Ranking Text-only riêng.</p>')
    return ''.join(out)


def render_evaluation(report: dict | None, *, root: Path, style: str, group: str | None = None,
                      selected_id: str | None = None, error: str = "") -> str:
    body_class = 'fixed-dashboard eval-clean' if report and report['protocol'] == 'TEXT_RANKING_GROUPED_OUTER_TEST' else 'fixed-dashboard'
    out = ['<!doctype html><html lang="vi"><head><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width,initial-scale=1">',
           '<title>Brand Discovery | Đánh giá BIR</title><style>', style, _CSS,
           f'</style><script defer src="/review.js"></script></head><body class="{body_class}">',
           '<header><h1>Brand Discovery</h1></header><nav class="tabs">',
           '<a href="/?tab=live">Nhận diện thực tế</a><a href="/?tab=evaluation" aria-current="page">Đánh giá BIR</a></nav><main>']
    if report is None:
        out.extend(['<section class="panel"><h2>Chưa có dữ liệu outer-test</h2><p>', _e(error),
                    '</p><p>Cần ZIP BIR Training Review gốc và labels.csv đúng phiên bản. Không chạy lại checkpoint cuối để giả lập tập test.</p></section></main></body></html>'])
        return ''.join(out)
    metrics, rows = report["metrics"], report["rows"]
    text_only = report["protocol"] == "TEXT_RANKING_GROUPED_OUTER_TEST"
    replayed = text_only or report["protocol"] == "REPLAYED_GROUPED_OUTER_TEST"
    provenance = (f' · Có giải thích: {report["explained"]}/{metrics["admitted"]} · ' +
                  ('Đặc trưng trùng gốc' if report['numeric_input_matches'] else 'Đặc trưng khác lần train gốc')) if replayed else ''
    title = ('BIR Text-only Ranking · 5 outer folds' if text_only else
             'BIR gốc · Outer-test tái chạy · 5 folds' if replayed else 'BIR gốc · Outer-test lịch sử · 5 folds')
    if text_only:
        out.extend(['<div class="eval-kpi-row"><div class="eval-metrics">'])
        for key, label in (("top1", "Top 1 Accuracy"), ("top5", "Top 5 Accuracy"), ("mrr5", "MRR@5")):
            metric = metrics[key]
            value = f'{metric["value"]:.4f}' if key == 'mrr5' and metric['value'] is not None else _percent(metric)
            out.extend(['<div class="eval-metric"><span>', label, '</span><strong>', value, '</strong></div>'])
        out.extend(['</div><button type="button" id="show-evaluation-matrix" aria-haspopup="dialog">So sánh &amp; phạm vi</button></div>',
                    '<dialog id="evaluation-matrix" class="fact-viewer ranking-scope"><div class="fact-viewer-head"><h2>So sánh &amp; phạm vi đánh giá</h2><button type="button" data-close-matrix>Đóng ×</button></div>',
                    '<p><strong>', title, '</strong></p><table><thead><tr><th>Chỉ số</th><th>Gốc</th><th>Text-only</th><th>Số mẫu</th></tr></thead><tbody>'])
        for key, label in (("top1", "Top 1 Accuracy"), ("top5", "Top 5 Accuracy"), ("mrr5", "MRR@5"), ("candidate_coverage", "Có ứng viên")):
            metric, old = metrics[key], report['baseline_metrics'].get(key)
            def fmt(item):
                if not item or item['value'] is None:
                    return '—'
                return f'{item["value"]:.4f}' if key == 'mrr5' else _percent(item)
            out.extend(['<tr><th>', label, '</th><td title="Gốc: ', fmt(old), '">', fmt(old), '</td><td>', fmt(metric), '</td><td>', str(metric['denominator']), '</td></tr>'])
        out.extend(['</tbody></table><p>', f'{metrics["admitted"]:,}/{metrics["total"]:,} mẫu · {metrics["excluded"]} loại · {metrics["outside_bkb"]} ngoài BKB · {metrics["unmapped_known"]} chưa ánh xạ ID · {report["explained"]}/{metrics["admitted"]} có SHAP.',
                    '</p><p>Top 1/5 và MRR@5 chỉ chấm mẫu có ID. Chỉ URL, HTML, OCR; không Open-set. So với gốc lịch sử, không phải blind test, ablation kiểm soát một biến hoặc điểm của checkpoint cuối.</p></dialog>'])
    else:
        out.extend(['<p class="eval-intro"><strong>', title, '</strong> | ',
                    f'{metrics["admitted"]:,}/{metrics["total"]:,} mẫu · {metrics["excluded"]} loại · {metrics["unmapped_known"]} chưa ánh xạ ID', provenance, '. Không phải blind test hoặc kết quả checkpoint hiện tại.</p>', '<div class="eval-metrics">'])
        for key, label, denominator in (("identity_accuracy", "Accuracy nhận diện", "Đúng ID hoặc từ chối đúng"),
                ("binary_accuracy", "Accuracy Có/Không", "Mơ hồ tính không đúng"),
                ("top1", "Top 1", "Có nhãn ID"), ("top5", "Top 5", "Có nhãn ID"),
                ("precision", "Precision Có", "Dự đoán Khớp"), ("recall", "Recall Có", "Nhãn Có BKB")):
            metric = metrics[key]
            baseline = report.get('baseline_metrics', {}).get(key)
            out.extend(['<div class="eval-metric"><span>', label, '</span><strong>', _percent(metric),
                        '</strong><small>', f'{metric["numerator"]}/{metric["denominator"]}',
                        (' · Gốc: ' + _percent(baseline)) if baseline else ' · ' + denominator, '</small></div>'])
        out.extend(['</div><div class="eval-overview"><span class="eval-intro">F1 Có: ', _percent(metrics['f1']),
                    ' · Coverage: ', _percent(metrics['coverage']), ' · Nhầm mẫu ngoài BKB: ', _percent(metrics['unknown_false_match']),
                    '</span><button type="button" id="show-evaluation-matrix">Ma trận nhầm lẫn</button><dialog id="evaluation-matrix" class="fact-viewer"><div class="fact-viewer-head"><h2>Ma trận nhầm lẫn và phạm vi đánh giá</h2><button type="button" data-close-matrix>Đóng ×</button></div><div class="eval-box">', _matrix(metrics),
                    '<p class="eval-note">', _e('Loại trước CV: 322 trùng lặp, 24 thiếu nhãn hợp lệ, 5 chồng lấn nhóm. Accuracy nhận diện dùng 1.588 mẫu có thể đối chiếu ID hoặc nhãn ngoài BKB; mơ hồ không được tính đúng. Accuracy Có/Không chỉ đánh giá sự tồn tại, không khẳng định đúng Brand ID.'),
                    '</p></div></dialog></div>'])
    selected = next((row for row in rows if row["relative_dir"] == selected_id), None)
    if group not in _OUTCOMES:
        group = selected["outcome"] if selected else "correct"
    members = [row for row in rows if row["outcome"] == group]
    if selected not in members:
        selected = members[0] if members else None
    out.extend(['<div class="layout"><section class="panel queue-panel"><h2>Mẫu <span id="filter-count">', f'{len(members)}/{len(members)}', '</span></h2>',
                '<form class="queue-tools" method="get" action="/"><input type="hidden" name="tab" value="evaluation"><label for="queue-filter">Kết quả đánh giá</label><select name="group" id="queue-filter">'])
    for key, label in _OUTCOMES.items():
        if text_only:
            label = {'correct':'Top 1 đúng', 'wrong':'Top 1 sai', 'uncertain':'Không chấm ranking'}[key]
        out.extend(['<option value="', key, '"', ' selected' if key == group else '', '>', label, f' ({metrics["counts"][key]})</option>'])
    out.extend(['</select><noscript><button type="submit">Lọc</button></noscript></form>',
                '<input type="search" id="queue-search" placeholder="Tìm thương hiệu / ID"><div class="items" id="queue-items">'])
    for row in members:
        prediction = row["prediction"] or {}
        href = '/?' + urllib.parse.urlencode({'tab': 'evaluation', 'group': group, 'id': row['relative_dir']})
        search = ' '.join((_label(row), row['sample_id'], prediction.get('predicted_brand', '')))
        out.extend(['<a class="item" data-search="', _e(search), '" href="', _e(href), '" aria-current="', 'true' if row is selected else 'false', '"><strong>', _e(_label(row)), '</strong><span class="muted">', _e(row['sample_id']), '</span>', _badge(row['outcome'], ranking=text_only), '</a>'])
    out.extend(['<p id="list-empty" class="list-empty"', ' hidden' if members else '', '>Không có mẫu.</p></div></section>',
                '<section class="panel eval-panel" id="website-detail">'])
    if selected:
        p = selected['prediction']
        url = local_sample_url(root, selected)
        screenshot_link = ('<a class="eval-screenshot" data-preview="Screenshot gốc" href="/evaluation/screenshot?' + _e(urllib.parse.urlencode({'id': selected['relative_dir']})) + '">Xem screenshot</a>') if p else ''
        out.extend(['<div class="heading-row"><h2>', _e(_label(selected)), '</h2><div class="eval-heading-actions">', screenshot_link if text_only else '', _badge(selected['outcome'], ranking=text_only), '</div></div>'])
        if p:
            top = p['top5_candidates'][:5]
            rank_rows = [(candidate['brand'], candidate['score']) for candidate in top]
            shares = ranking_details.ranking_shares(score for _, score in rank_rows) if text_only else []
            out.extend(['<div class="eval-grid"><div class="eval-box">', _explanation_panel(p, replayed=replayed, text_only=text_only, url=url),
                        '' if text_only else screenshot_link, '</div><div class="eval-box">',
                        ranking_details.ranking_heading('eval-rank-scores') if text_only and top else '<h3>Top 5 ứng viên</h3>',
                        '<ol class="eval-rank">'])
            for i, candidate in enumerate(top, 1):
                score_text = ranking_details.ranking_share_text(shares[i - 1]) if text_only else f'{candidate["score"]:.4f}'
                out.extend(['<li><span>', str(i), '</span><span title="', _e(candidate['brand']), '">', _e(candidate['brand']), '</span><span class="rank-share-value">', score_text, '</span></li>'])
            out.append('</ol>')
            if text_only and top:
                out.append(ranking_details.ranking_score_dialog(rank_rows, shares, 'eval-rank-scores'))
            out.append('</div></div>')
        else:
            out.append('<p class="muted">Không có dự đoán outer-test cho mẫu bị loại. Không gán điểm giả.</p>')
        out.append('<h3>Thông tin đánh giá</h3><div id="fact-window" class="eval-detail-facts fact-window"><dl class="facts">')
        if text_only and p:
            truth = ', '.join(p['expected_brands'])
            membership = 'Có BKB' if selected['label'] == 'bkb_found' else 'Ngoài BKB'
            out.append(_fact('Nhãn thật', truth + ' · ' + membership if truth else membership))
        else:
            out.append(_fact('Nhãn thật BKB', 'Có' if selected['label'] == 'bkb_found' else 'Không có'))
        if url:
            out.append(_fact('URL lưu cục bộ', url))
        if p:
            if not text_only:
                out.append(_fact('Nhãn thương hiệu', ', '.join(p['expected_brands']) or 'Ngoài BKB'))
                out.append(_fact('Dự đoán BIR', _STATES[p['status']]))
            out.append(_fact('Ứng viên BIR', p['predicted_brand'] + ' · ' + p['predicted_brand_id']))
            if not text_only:
                out.append(_fact('Điểm BIR', f'{p["decision_signal"]:.6f}'))
            if text_only and selected.get('baseline_prediction'):
                old = selected['baseline_prediction']
                out.append(_fact('BIR gốc (Top 1 lịch sử)', old['predicted_brand'] or 'Không có ứng viên'))
            explanation = p.get('explanation') or {}
            if replayed and not text_only and explanation.get('status') == 'AVAILABLE':
                low, high = explanation['unknown_below'], explanation['matched_at']
                if 'decision' in explanation['decision_parts']:
                    out.append(_fact('Ngưỡng BIR', f'Không nhận ra < {low:.4f} · Khớp ≥ {high:.4f}'))
                else:
                    known = explanation['decision_parts']['known']['score']
                    correct = explanation['decision_parts']['correct_given_known']['score']
                    out.append(_fact('Decision A / B', f'{known:.4f} × {correct:.4f}'))
                    out.append(_fact('Ngưỡng BIR', f'A < {low:.4f}: Không nhận ra · A × B ≥ {high:.4f}: Khớp nếu A đạt'))
            out.append(_fact('Outer fold', f'{p["outer_fold"] + 1}/5'))
            if p['top1_correct'] is None and selected['label'] == 'bkb_found':
                out.append(_fact('Đối chiếu ID', 'Thiếu ánh xạ nhãn'))
        else:
            out.append(_fact('Trạng thái', 'Bị loại trước cross-validation'))
        out.append('</dl></div><button type="button" id="fact-more" class="fact-more" aria-haspopup="dialog" aria-controls="fact-viewer" aria-hidden="true" disabled>Xem đầy đủ thông tin</button>')
    else:
        out.append('<h2>Không có mẫu phù hợp.</h2>')
    out.append('</section></div></main><dialog id="fact-viewer" class="fact-viewer"><div class="fact-viewer-head"><h2>Thông tin đánh giá</h2><button type="button" data-close-facts>Đóng ×</button></div><div id="fact-viewer-body"></div></dialog><dialog id="image-viewer" class="lightbox"><div class="lightbox-inner"><div class="lightbox-top"><span id="viewer-caption">Screenshot</span><button type="button" data-close-viewer>Đóng ×</button></div><img id="viewer-image" alt="Screenshot gốc"></div></dialog></body></html>')
    return ''.join(out)
