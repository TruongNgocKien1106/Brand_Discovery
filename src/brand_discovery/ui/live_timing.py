"""Render the measured live request timeline; no estimates or model decisions."""
from __future__ import annotations

import html
import math

PHASE_LABELS = {
    "VALIDATE_URL": "Kiểm tra URL",
    "LOAD_BIR_MODEL": "Nạp model BIR",
    "VERIFY_MODEL_INPUTS": "Kiểm tra model/BKB",
    "FETCH_HTML": "Tải HTML / robots.txt",
    "HTML_BKB_PRECHECK": "HTML và đối chiếu BKB",
    "FETCH_LOGO": "Tải logo",
    "RENDER_OCR": "Screenshot + OCR",
    "BIR_INFERENCE_SHAP": "BIR Ranking + SHAP",
    "INDEPENDENT_LOOKUP": "Tra cứu độc lập",
    "BKB_CLASSIFICATION": "Đối chiếu kết quả BKB",
    "ASSEMBLE_RESULT": "Tổng hợp kết quả",
    "SAVE_SAMPLE_EXPLANATION": "Lưu giải thích mẫu",
    "RECOGNITION": "Nhận diện",
}


def _duration(value):
    return (float(value) if type(value) in (int, float) and math.isfinite(value)
            and value >= 0 else None)


def _seconds(ms):
    return '<0.01 s' if 0 < ms < 10 else f'{ms / 1000:.2f} s'


def render_live_timing(result: dict) -> str:
    """Exclusive callback intervals sum to backend request time; omitted phases are absent."""
    runtime = result.get('dashboard_runtime') or {}
    total = _duration(runtime.get('request_total_ms'))
    phases = runtime.get('phase_timings_ms')
    if total is None or not isinstance(phases, list) or not phases:
        return '<section class="live-timing"><h3>Thời gian xử lý</h3><p>Chưa có số đo.</p></section>'
    rows = []
    for entry in phases:
        if not isinstance(entry, dict) or entry.get('phase') not in PHASE_LABELS:
            return '<section class="live-timing"><h3>Thời gian xử lý</h3><p>Chưa có số đo hợp lệ.</p></section>'
        duration = _duration(entry.get('ms'))
        if duration is None:
            return '<section class="live-timing"><h3>Thời gian xử lý</h3><p>Chưa có số đo hợp lệ.</p></section>'
        rows.append((entry['phase'], duration))
    if abs(sum(ms for _, ms in rows) - total) > max(0.1, total * 1e-8):
        return '<section class="live-timing"><h3>Thời gian xử lý</h3><p>Chưa có số đo hợp lệ.</p></section>'
    # All bars use the same total-request scale, not overlapping nested timers.
    # The render/OCR measurements are additional details of their parent phase.
    visual = (result.get('recognition') or {}).get('timings_ms') or {}
    model = next((item for item in (result.get('recognition') or {}).get('models', [])
                  if item.get('role') == 'BIR'), {})
    model_timing = model.get('timings_ms') or {}
    details = {
        'RENDER_OCR': [('Screenshot', visual.get('render_ms')), ('OCR', visual.get('ocr_ms'))],
        'BIR_INFERENCE_SHAP': [('Đặc trưng', model_timing.get('feature_build_ms')),
                               ('Ranking', model_timing.get('catboost_rank_ms')),
                               ('SHAP', model_timing.get('decision_explanation_ms'))],
    }
    esc = html.escape
    out = ['<section class="live-timing" aria-label="Thời gian xử lý nhận diện">',
           '<div class="timing-heading"><h3 title="Các thanh dùng chung thang tổng thời gian xử lý backend; thời gian con nằm trong phase tương ứng.">Thời gian xử lý</h3><strong data-total-ms="',
           str(total), '">Tổng ', esc(_seconds(total)), '</strong></div>',
           '<div class="timing-grid">']
    longest = max(ms for _, ms in rows)
    for phase, ms in rows:
        label = PHASE_LABELS[phase]
        sub = [(name, _duration(value)) for name, value in details.get(phase, [])]
        sub = [(name, value) for name, value in sub if value is not None]
        title = label + ': ' + _seconds(ms)
        if sub:
            title += ' · ' + ' · '.join(name + ': ' + _seconds(value) for name, value in sub)
        share = 100 * ms / total if total else 0
        out.extend(['<div class="timing-row', ' timing-longest' if ms == longest and ms > 0 else '',
                    '" data-phase="', phase, '" data-ms="', str(ms), '" title="', esc(title, quote=True),
                    '"><span class="timing-label">', esc(label), '</span>',
                    '<span class="timing-track" aria-hidden="true"><span style="width:',
                    f'{min(100, share):.4f}', '%"></span></span><span class="timing-value">',
                    esc(_seconds(ms)), '</span>'])
        if sub:
            out.extend(['<small class="timing-sub">', esc(' · '.join(name + ': ' + _seconds(value) for name, value in sub)), '</small>'])
        out.append('</div>')
    out.append('</div></section>')
    return ''.join(out)
