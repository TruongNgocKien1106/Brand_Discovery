"""Loopback-only operator review UI. No brand identity or BKB-write authority.

The dashboard reads stored samples and queue evidence, and explicitly invokes
the existing BIR pipeline only on a submitted URL. Local operator actions
require a loopback session token. Decisions use the same queue owner as the CLI.
"""

from __future__ import annotations

import html
import json
import math
import re
import http.cookies
import secrets
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from brand_discovery.bir_explanation import valid_decision_explanation
from brand_discovery.entity_resolution import website_path_relation
from brand_discovery.bir_evaluation import load_evaluation, sample_screenshot
from brand_discovery.ui.evaluation import render_evaluation
from brand_discovery.ui import ranking_details
from brand_discovery.ui.live_timing import PHASE_LABELS, render_live_timing
from brand_discovery.review_queue import (APPROVED, PENDING, REJECTED,
                                          PendingBrandReviews)
from brand_discovery.bkb_handoff import BkbHandoffDrafts
from brand_discovery.review_assets import ReviewAssetStore
from brand_discovery.review_samples import RefreshedSampleStore, ReviewSampleStore, failure_label, sample_failure_counts
from brand_discovery.live_review import (LiveObservation, SessionBirRecognizer, bir_verdict,
                                         observed_bkb_status, assert_rank_lookup_review_current)
from brand_discovery.metrics import start_ns, elapsed_ms
from brand_discovery.web import WebFetchError, WebSafetyError, normalize_live_url, validate_https_url

_MAX_FORM_BYTES = 8192
_MAX_URL_BYTES = 2048
_STYLE = """
:root{font:20px/1.42 system-ui,-apple-system,"Segoe UI",sans-serif;color:#1d2939;background:#f5f7fa;color-scheme:light;--logo-backdrop:#767676}
*{box-sizing:border-box}body{margin:0;min-height:100vh}a{color:#0b5798}button,input,select,textarea{font:inherit}
a:focus-visible,button:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible,summary:focus-visible{outline:3px solid #327cda;outline-offset:2px}
header{display:flex;align-items:center;justify-content:space-between;gap:12px;background:#13283d;color:#fff;padding:13px clamp(18px,1.5vw,36px)}
.tabs{display:flex;gap:6px;flex-wrap:wrap;background:#fff;border-bottom:1px solid #d6e0ea;padding:0 clamp(16px,1.5vw,36px)}.tabs a{display:block;padding:11px 18px;text-decoration:none;font-weight:650;color:#41566b;border-bottom:3px solid transparent}.tabs a[aria-current="page"]{color:#0b5798;border-bottom-color:#1663a3}
header h1{font-size:25px;margin:0;font-weight:700}header p{margin:0;font-size:14px;color:#e0e7ef}
main{width:100%;max-width:none;margin:0;padding:14px clamp(16px,1.5vw,36px) 28px}
.toolbar{display:flex;align-items:center;gap:14px;flex-wrap:wrap;margin-bottom:12px}
.stats{display:flex;gap:17px;flex-wrap:wrap;margin-left:0;color:#4b5e72;font-size:16px}.stat strong{font-size:21px;color:#172b41;margin-right:4px}
.safety{font-size:15px;color:#4c5b6d;margin:0 0 13px}.outcome{padding:10px 12px;border:1px solid #8db79b;background:#edf8f0;border-radius:8px;margin-bottom:12px}
.outcome.error{background:#fff0ef;border-color:#de8f8c}.layout{display:grid;grid-template-columns:minmax(250px,30%) minmax(0,1fr);gap:16px;align-items:start}.detail-only{max-width:1100px;margin:0 auto}
.panel{min-width:0;background:#fff;border:1px solid #d6e0ea;border-radius:12px;padding:18px}
.queue-panel{display:flex;flex-direction:column}
.queue-panel #queue-search{margin-bottom:8px}.queue-panel .items{max-height:calc(100vh - 290px);min-height:190px}.list-empty{padding:10px;color:#596c80;font-size:16px}.list-empty[hidden]{display:none}
.item-content{display:flex;align-items:center;gap:10px;min-width:0}.item-copy{min-width:0;flex:1}.item-logo{width:56px;height:56px;object-fit:contain;background:var(--logo-backdrop);border:1px solid #dce4ec;border-radius:6px;flex:none;padding:3px}
h2{font-size:25px;line-height:1.25;margin:0 0 11px}h3{font-size:21px;margin:16px 0 9px}p{line-height:1.5}small{display:block;font-size:15px;color:#56677a;margin-top:8px}
.queue-tools{display:grid;grid-template-columns:minmax(0,1fr);gap:8px;margin-bottom:12px}.queue-tools label{font-size:15px;font-weight:650}.recognize-form{display:flex;align-items:end;gap:10px;margin-bottom:14px}.recognize-form label{flex:1;min-width:0}.recognize-form button{white-space:nowrap}.recognize-form small{margin-top:0}.queue-tools input{min-width:0}.queue-tools select{width:100%;max-width:none}
input[type=text],input[type=url],input[type=search],select{background:#fff;width:100%;border:1px solid #9cacc0;border-radius:8px;padding:8px 10px;min-height:48px}
.items{overflow-y:auto;min-height:0}.item{display:block;color:inherit;text-decoration:none;padding:11px;border:1px solid #dce4ec;border-radius:9px;margin:0 0 8px}
.item[hidden]{display:none}.item[aria-current='true']{border-color:#2167a0;background:#ecf4fd;box-shadow:inset 3px 0 #2167a0}
.item strong{display:block;font-size:20px;line-height:1.3;overflow-wrap:anywhere}.item .muted{display:block;font-size:15px;color:#596c80;overflow-wrap:anywhere}
.item .tag{margin-top:4px}.tag{display:inline-block;padding:2px 7px;border-radius:6px;background:#edf1f5;font-size:14px;font-weight:700;color:#43566c}
.tag.pending{background:#fff0cc;color:#775200}.tag.approved{background:#e5f3e9;color:#20643b}.tag.rejected{background:#fbe8e6;color:#9b362e}
.tag.bkb-existing{background:#e5f3e9;color:#20643b}.tag.bkb-not-found{background:#fbe8e6;color:#9b362e}.tag.bkb-unknown{background:#fff0cc;color:#775200}
.heading-row{display:flex;gap:12px;align-items:center;justify-content:space-between;flex-wrap:wrap;margin-bottom:7px}
.heading-row h2{margin:0}.evidence-grid{display:flex;align-items:center;gap:14px;margin:12px 0 18px;flex-wrap:wrap}
.logo-preview{display:grid;grid-template:minmax(0,1fr)/minmax(0,1fr);place-items:center;border:1px solid #d5dee9;border-radius:8px;background:var(--logo-backdrop);width:min(220px,100%);height:156px;min-width:0;overflow:hidden}.logo-preview img{display:block;width:100%;height:100%;min-width:0;min-height:0;max-width:100%;max-height:100%;padding:8px;object-fit:contain}
.evidence-open{cursor:zoom-in;text-decoration:none}.screenshot-open{display:inline-flex;align-items:center;gap:8px;border:1px solid #b3c3d4;padding:8px 12px;border-radius:8px;font-size:16px;font-weight:600}.screenshot-icon{font-size:23px;line-height:1}.evidence-empty{color:#52657c;font-size:15px}.evidence-label{font-size:15px;color:#536477;margin:0}
.facts{margin:0;display:block}.fact{display:grid;grid-template-columns:minmax(120px,27%) minmax(0,1fr);gap:10px;min-width:0;border-top:1px solid #edf0f4;padding:9px 0}.fact dt{font-size:16px;color:#536477;font-weight:650}.fact dd{margin:0;overflow-wrap:anywhere;font-size:18px}.fact a{overflow-wrap:anywhere}
.details-row{margin-top:14px;border-top:1px solid #edf0f4;padding-top:10px}details{margin:5px 0}summary{font-weight:600;cursor:pointer;padding:5px 0}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:15px;background:#f5f7fa;border-radius:8px;padding:9px}
.asset-links{margin:7px 0 0;padding-left:19px}.asset-links li{overflow-wrap:anywhere}
textarea{display:block;width:100%;border:1px solid #9cacc0;border-radius:8px;padding:10px;min-height:92px;margin:7px 0 11px}
.actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap}button{border-radius:8px;border:1px solid transparent;padding:9px 13px;min-height:43px;cursor:pointer;font-weight:700}
button:disabled{cursor:not-allowed;opacity:.55}.approve{background:#1663a3;color:#fff}.reject{background:#fff;color:#ab362b;border-color:#b64e43}
.edit-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:9px 12px}.edit-grid label{display:block;font-weight:600;font-size:17px}
.edit-grid input,.edit-grid select{margin-top:4px}fieldset{border:1px solid #d9e3ee;border-radius:9px;margin:12px 0;padding:11px}
.choice{display:inline-block;margin-right:15px}.lightbox{border:0;border-radius:12px;width:min(96vw,1500px);height:min(92vh,1000px);padding:12px;background:#101923;color:#fff}
.lightbox::backdrop{background:rgba(9,17,27,.88)}.lightbox-inner{display:flex;flex-direction:column;height:100%;align-items:center;gap:8px}
.lightbox-top{width:100%;display:flex;justify-content:space-between;gap:12px;align-items:center;font-size:15px}
.lightbox button{background:#fff;color:#1d2939}.lightbox img{display:block;width:100%;height:calc(100% - 60px);object-fit:contain;min-height:0}
.failure-report{margin:0 0 14px;padding:10px 16px;border:1px solid #d8e3ef;border-radius:9px;background:#fff}
.failure-report>summary{font-size:17px;font-weight:700;color:#264d70}.failure-groups{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px;padding:12px 0 3px}
.failure-group{border:1px solid #e0e7f0;border-radius:8px;padding:12px;min-width:0}.failure-group strong{display:block;font-size:17px}.failure-code{display:block;font:14px/1.4 ui-monospace,monospace;color:#516276;margin:5px 0;overflow-wrap:anywhere}.failure-group ul{display:flex;flex-wrap:wrap;gap:6px 15px;margin:7px 0 0;padding-left:20px}.failure-group li{font-size:16px}
@media(max-width:1050px){.edit-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:760px){:root{font-size:17px}header{padding:12px 16px}main{padding:12px}.layout,.queue-tools{grid-template-columns:1fr}.queue-panel #queue-search{margin-bottom:8px}.queue-panel .items{max-height:260px}.panel{padding:14px}.recognize-form{align-items:stretch;flex-direction:column}.stats{margin-left:0}}
@media(max-width:520px){.edit-grid{grid-template-columns:1fr}.fact{grid-template-columns:1fr;gap:2px}.toolbar{gap:10px}}
/* Only the enhanced desktop recognition workspace locks the viewport.
   Review forms and narrow/short windows retain normal document flow. */
/* Three distinct recognition surfaces: evidence, SHAP share and ranker output. */
.recognition-evidence{display:grid;grid-template-columns:minmax(100px,150px) minmax(0,1fr) minmax(0,1fr);gap:12px;align-items:start;margin:6px 0 12px}
.recognition-evidence .evidence-grid{flex-direction:column;align-items:flex-start;margin:0;gap:6px;min-width:0}.recognition-evidence .logo-preview{max-width:100%;height:110px}.recognition-evidence .screenshot-open{font-size:14px;padding:5px 7px}
.bir-chart,.bir-ranking{min-width:0;padding:10px;border:1px solid #d6e0ea;border-radius:9px;background:#fafbfd}.bir-chart dl{margin:0}.bir-chart .fact{display:block;padding:0;border:0}.bir-chart dt,.bir-ranking h3,.information-title{font-size:17px;font-weight:700;line-height:1.25;margin:0 0 7px;color:#172b41}.bir-chart dd{font-size:14px}.bir-signal-grid,.bir-signal-placeholder{display:grid;gap:4px}.bir-signal{display:grid;grid-template-columns:66px minmax(0,1fr) 47px 57px;align-items:center;gap:6px;min-width:0;font-size:13px}.bir-signal-value,.bir-signal-share{font-variant-numeric:tabular-nums;font-weight:650;text-align:right}.bir-signal-value.positive{color:#166534}.bir-signal-value.negative{color:#b91c1c}.bir-signal-track{height:17px;background:#e8edf2;position:relative;border-radius:4px;overflow:hidden}.bir-signal-bar{position:absolute;left:0;height:100%;border-radius:3px}.bir-signal-bar.positive{background:#25804a}.bir-signal-bar.negative{background:#b91c1c}.bir-signal-empty{font-size:14px;color:#536477;padding:12px 0}.rank-column{float:right;font-size:12px;font-weight:500;color:#536477}.bir-refresh-status{font-size:13px;margin-left:6px}.fresh-result{font-size:13px;color:#0b5798;font-weight:650;margin-left:auto}.bir-signal-axis{display:grid;grid-template-columns:66px minmax(0,1fr) 47px 57px;gap:6px;color:#536477;font-size:11px}.bir-signal-ticks{display:flex;justify-content:space-between;font-variant-numeric:tabular-nums}.bir-signal-note,.bir-ranking-note{font-size:12px;line-height:1.3;color:#536477;margin:5px 0 0}.bir-ranking ol{list-style:none;padding:0;margin:0;display:grid;gap:3px}.bir-ranking li{display:grid;grid-template-columns:23px minmax(0,1fr) auto;align-items:center;gap:6px;font-size:14px;min-width:0;border-bottom:1px solid #e4eaf0;padding:3px 0}.bir-ranking li:last-child{border-bottom:0}.bir-ranking li:first-child{font-weight:700;color:#0b5798}.bir-rank-name{min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.bir-rank-score{font-variant-numeric:tabular-nums;text-align:right}.bir-rank-number{color:#536477;font-variant-numeric:tabular-nums}.bir-refresh{margin-top:7px}.bir-refresh button{font-size:13px;min-height:30px;padding:4px 7px;border-color:#b3c3d4;background:#fff;color:#0b5798}.bir-refresh-status:empty{display:none}.information-title{padding-top:4px}
@media(max-width:1150px){.recognition-evidence{grid-template-columns:100px minmax(0,1fr) minmax(0,1fr);gap:8px}.bir-chart,.bir-ranking{padding:7px}.bir-signal,.bir-signal-axis{grid-template-columns:52px minmax(0,1fr) 39px 50px;gap:3px}.bir-signal{font-size:12px}.bir-ranking li{font-size:12px;grid-template-columns:19px minmax(0,1fr) auto;gap:3px}.bir-chart dt,.bir-ranking h3{font-size:15px}.recognition-evidence .screenshot-open{white-space:normal;line-height:1.2}}
@media(max-width:760px){.recognition-evidence{grid-template-columns:1fr}.recognition-evidence .evidence-grid{flex-direction:row;align-items:center}.bir-signal,.bir-signal-axis{grid-template-columns:70px minmax(0,1fr) 50px 65px}.bir-ranking li{font-size:14px}}
.fact-more{display:none}.fact-viewer{width:min(94vw,1050px);max-height:88vh;border:1px solid #d6e0ea;border-radius:12px;padding:18px;overflow:auto;color:#1d2939;background:#fff}
.fact-viewer::backdrop{background:rgba(9,17,27,.72)}.fact-viewer-head{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:12px}.fact-viewer-head h2{margin:0}.fact-viewer-head button{border-color:#b3c3d4;background:#fff;color:#1d2939}
@media(min-width:761px) and (min-height:600px){
  html:has(body.fixed-dashboard),body.fixed-dashboard{height:100%;overflow:hidden}
  body.fixed-dashboard{height:100vh;height:100dvh;display:flex;flex-direction:column;min-height:0}
  .fixed-dashboard>header,.fixed-dashboard>.tabs{flex:none}
  .fixed-dashboard main{flex:1;min-height:0;display:flex;flex-direction:column;padding-bottom:14px;overflow:hidden}
  .fixed-dashboard main>.muted,.fixed-dashboard main>.safety{flex:none;margin:0 0 10px}
  .fixed-dashboard .layout{flex:1;min-height:0;align-items:stretch;grid-template-rows:minmax(0,1fr)}
  .fixed-dashboard .queue-panel{min-height:0;overflow:hidden}
  .fixed-dashboard .queue-panel>h2,.fixed-dashboard .queue-tools,.fixed-dashboard #queue-search{flex:none}
  .fixed-dashboard .queue-panel .items{flex:1;min-height:0;max-height:none;overflow-y:auto;overflow-x:hidden;overscroll-behavior:contain}
  .fixed-dashboard .detail-only{width:100%;flex:1;min-height:0;display:flex;flex-direction:column;margin:0 auto}
  .fixed-dashboard #website-detail{flex:1;min-height:0;display:flex;flex-direction:column;overflow:hidden}
  .fixed-dashboard #website-detail>*{flex:none}
  .fixed-dashboard #website-detail .heading-row h2{min-width:0;overflow-wrap:anywhere}
  .fixed-dashboard #website-detail .evidence-grid{margin:8px 0 10px}
  .fixed-dashboard #website-detail .recognition-evidence .evidence-grid{margin:0}
  .fixed-dashboard #website-detail .fact-window{flex:1;min-height:0;overflow:clip}
  .fixed-dashboard .fact-window .fact-outside{visibility:hidden}
  .fixed-dashboard .fact-window .fact dd{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden}
  .fixed-dashboard .fact-more{display:block;align-self:flex-start;margin-top:6px;min-height:34px;padding:5px 9px;border-color:#b3c3d4;background:#fff;color:#0b5798;font-size:15px}
  .fixed-dashboard .fact-more[aria-hidden="true"]{visibility:hidden}
  .fixed-dashboard #website-detail .details-row{margin-top:8px;padding-top:8px}
  .fixed-dashboard #website-detail>p{margin:8px 0 0}
  .fixed-dashboard #recognize-progress:empty{display:none}
  .fixed-dashboard #website-detail .recognition-evidence{margin:4px 0 8px;gap:10px}
  .fixed-dashboard .bir-chart,.fixed-dashboard .bir-ranking{padding:8px}
  .fixed-dashboard .bir-chart .fact{padding:0}
  .fixed-dashboard .bir-chart dt,.fixed-dashboard .bir-ranking h3{margin-bottom:5px;font-size:16px}
  .fixed-dashboard .bir-signal-grid{gap:5px}
  .fixed-dashboard .bir-signal,.fixed-dashboard .bir-ranking li{line-height:1.2}
  .fixed-dashboard .bir-ranking ol{gap:0}.fixed-dashboard .bir-ranking li{padding:3px 0}
  .fixed-dashboard .bir-signal-note,.fixed-dashboard .bir-ranking-note{font-size:11px;line-height:1.25;margin-top:4px}
  .fixed-dashboard .facts .fact{padding:4px 0;gap:8px}.fixed-dashboard .facts .fact dt,.fixed-dashboard .facts .fact dd{font-size:15px;line-height:1.3}
  .fixed-dashboard .information-title{font-size:16px;margin-bottom:4px;padding-top:0}
  .fixed-dashboard #website-detail .details-row{margin-top:5px;padding-top:5px}
  .fixed-dashboard #website-detail .details-row button{font-size:15px;min-height:34px;padding:5px 10px}
  .fixed-dashboard #website-detail .details-row small{margin-top:4px;font-size:12px;line-height:1.2}
}
@media(min-width:761px) and (min-height:600px) and (max-height:850px){
  .fixed-dashboard .evidence-grid .logo-preview{height:116px}
  .fixed-dashboard .panel{padding:14px}
  .fixed-dashboard .fact{padding:6px 0}
}
@media(min-width:761px) and (min-height:600px) and (max-height:700px){
  .fixed-dashboard>header{padding-block:8px}
  .fixed-dashboard>.tabs a{padding-block:7px}
  .fixed-dashboard main{padding-block:8px}
  .fixed-dashboard .panel{padding:10px}
  .fixed-dashboard #website-detail .evidence-grid{margin:4px 0 6px}
  .fixed-dashboard .evidence-grid .logo-preview{height:88px}
  .fixed-dashboard .recognition-evidence{gap:8px;margin:3px 0 6px}
  .fixed-dashboard .bir-signal-grid{gap:1px}.fixed-dashboard .bir-signal-note{font-size:10px}.fixed-dashboard .bir-chart .fact{padding:0}
  .fixed-dashboard #website-detail .heading-row h2{font-size:20px}
  .fixed-dashboard .bir-chart,.fixed-dashboard .bir-ranking{padding:6px}
  .fixed-dashboard .bir-chart dt,.fixed-dashboard .bir-ranking h3{font-size:14px;margin-bottom:4px}
  .fixed-dashboard .bir-ranking li{padding:2px 0;font-size:12px}
  .fixed-dashboard .facts .fact{padding:3px 0}.fixed-dashboard .facts .fact dt,.fixed-dashboard .facts .fact dd{font-size:13px}
  .fixed-dashboard .fact-more{min-height:28px;font-size:12px;margin-top:3px;padding:3px 7px}
  .fixed-dashboard #website-detail .details-row button{min-height:30px;font-size:13px}
  .fixed-dashboard #website-detail .details-row small{font-size:11px}
  .fixed-dashboard .fact{padding:4px 0}
}
@media(min-width:1151px) and (min-height:740px){
  .fixed-dashboard .recognition-evidence{grid-template-columns:minmax(124px,160px) minmax(0,1fr) minmax(0,1fr);align-items:stretch}
  .fixed-dashboard .recognition-evidence .logo-preview{height:128px}
  .fixed-dashboard .bir-chart,.fixed-dashboard .bir-ranking{padding:13px}
  .fixed-dashboard .bir-chart dt,.fixed-dashboard .bir-ranking h3,.fixed-dashboard .information-title{font-size:19px;margin-bottom:9px}
  .fixed-dashboard .bir-signal-grid{gap:8px}
  .fixed-dashboard .bir-signal,.fixed-dashboard .bir-signal-axis{grid-template-columns:77px minmax(0,1fr) 56px 66px}
  .fixed-dashboard .bir-signal,.fixed-dashboard .bir-ranking li{font-size:16px;line-height:1.35}
  .fixed-dashboard .bir-signal-track{height:22px}
  .fixed-dashboard .bir-ranking li{padding:5px 0}
  .fixed-dashboard .bir-refresh button,.fixed-dashboard .bir-signal-empty{font-size:16px}
  .fixed-dashboard .facts .fact{padding:7px 0}
  .fixed-dashboard .facts .fact dt,.fixed-dashboard .facts .fact dd{font-size:18px;line-height:1.4}
  .fixed-dashboard .bir-chart dt,.fixed-dashboard .bir-ranking h3,.fixed-dashboard .information-title{font-size:22px}
  .fixed-dashboard .bir-signal,.fixed-dashboard .bir-ranking li{font-size:18px}
  .fixed-dashboard .bir-signal,.fixed-dashboard .bir-signal-axis{grid-template-columns:90px minmax(0,1fr) 60px 72px}
  .fixed-dashboard .bir-signal-grid{gap:10px}
  .fixed-dashboard .bir-signal-track{height:26px}
  .fixed-dashboard .bir-ranking li{padding:6px 0}
  .fixed-dashboard .bir-refresh button,.fixed-dashboard .bir-signal-empty{font-size:18px}
  .fixed-dashboard .rank-column,.fixed-dashboard .bir-signal-axis{font-size:14px}
}
/* At roomier desktop sizes, use the available height for the report rather
   than leaving a large blank area below tiny recognition values. */
@media(min-width:1400px) and (min-height:900px){
  .fixed-dashboard .recognition-evidence{grid-template-columns:minmax(160px,200px) minmax(0,1fr) minmax(0,1fr);gap:14px}
  .fixed-dashboard .recognition-evidence .logo-preview{height:156px}
  .fixed-dashboard .bir-chart,.fixed-dashboard .bir-ranking{padding:16px}
  .fixed-dashboard .bir-chart dt,.fixed-dashboard .bir-ranking h3,.fixed-dashboard .information-title{font-size:25px;margin-bottom:12px}
  .fixed-dashboard .bir-signal,.fixed-dashboard .bir-ranking li{font-size:22px;line-height:1.4}
  .fixed-dashboard .bir-signal,.fixed-dashboard .bir-signal-axis{grid-template-columns:110px minmax(0,1fr) 74px 82px}
  .fixed-dashboard .bir-signal-track{height:30px}
  .fixed-dashboard .bir-ranking li{padding:7px 0}
  .fixed-dashboard .facts .fact{padding:9px 0}
  .fixed-dashboard .facts .fact dt,.fixed-dashboard .facts .fact dd{font-size:21px;line-height:1.4}
  .fixed-dashboard .bir-refresh button,.fixed-dashboard .bir-signal-empty{font-size:21px}
  .fixed-dashboard .rank-column,.fixed-dashboard .bir-signal-axis{font-size:17px}
}
.bir-refresh button{font-weight:700;background:#1663a3;color:#fff;border-color:#1663a3}.bir-refresh-status{display:block;margin:6px 0 0;line-height:1.4}

/* Live progress is independent of the fixed result-card layout. */
#recognize-progress{margin:0 0 12px;color:#41566b;font-size:16px;min-width:0}
#recognize-progress:empty{display:none}#recognize-progress.error{color:#9b362e}
.live-split{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:16px;align-items:start}
.live-split[hidden],#live-workspace[hidden]{display:none}
.live-split #website-detail{min-width:0}.live-review-panel{min-width:0;overflow-wrap:anywhere}
.live-review-panel h3{margin:12px 0 8px}.live-review-panel .details-row{margin-top:12px}
.live-review-panel .actions{align-items:flex-start}.live-review-panel .evidence-grid{margin:8px 0}
@media(max-width:1100px){.live-split{grid-template-columns:minmax(0,1fr)}}
@media(min-width:1101px){.live-split .recognition-evidence{grid-template-columns:minmax(92px,130px) minmax(0,1fr) minmax(0,1fr);gap:8px}.live-split .bir-signal,.live-split .bir-signal-axis{grid-template-columns:52px minmax(0,1fr) 41px 49px;gap:3px}.live-split .bir-signal,.live-split .bir-ranking li{font-size:13px}}
@media(min-width:1101px) and (max-width:1350px){.live-split .recognition-evidence{grid-template-columns:minmax(100px,1fr) minmax(0,1.5fr)}.live-split .bir-ranking{grid-column:1/-1}}
/* Desktop live results use a fixed page; unusually long content remains
   reachable within its own panel. Narrow/short viewports keep normal flow. */
.live-dashboard .live-info-heading{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:4px}
.live-dashboard .live-info-heading .information-title{margin:0;padding:0}
.live-dashboard #fact-more{display:inline-block;min-height:28px;padding:3px 7px;font-size:13px;border-color:#b3c3d4;background:#fff;color:#0b5798}
.live-dashboard #fact-more:disabled{display:none}
.live-dashboard #fact-window[hidden]{display:none}
.live-result-section{min-width:0;border-top:1px solid #dce4ec;padding-top:7px;margin-top:8px}
.live-result-section>h3,.live-section-heading h3{font-size:17px;line-height:1.3;margin:0 0 5px;color:#172b41}
.live-section-heading{display:flex;align-items:baseline;justify-content:space-between;flex-wrap:wrap;gap:2px 8px}
.live-section-heading h3{margin:0}
.live-result-section .live-result-note{font-size:14px;line-height:1.3;color:#536477;overflow-wrap:anywhere}
.live-site-link{font-size:14px;min-width:0;overflow-wrap:anywhere}
.live-dashboard .live-info-heading{flex-wrap:wrap}
@media(max-height:850px){.live-result-section>h3,.live-section-heading h3{font-size:15px}.live-result-section{margin-top:4px;padding-top:4px}.live-result-section .live-result-note,.live-site-link{font-size:13px}}
.live-dashboard .panel{padding:14px}
.live-dashboard .facts .fact{padding:5px 0;gap:8px;grid-template-columns:minmax(108px,27%) minmax(0,1fr)}
.live-dashboard .facts .fact dt,.live-dashboard .facts .fact dd{font-size:16px;line-height:1.3}
.live-dashboard .recognition-evidence{margin:4px 0 10px;align-items:start}
.live-dashboard .live-review-panel h3{font-size:18px;margin:12px 0 6px}.live-dashboard .live-review-panel>p{margin:7px 0}.live-dashboard .live-review-panel label{font-size:16px}
.live-dashboard .live-review-panel .facts .fact{padding:6px 0}
.live-dashboard .live-review-panel textarea{min-height:68px;resize:vertical;font-size:16px}
.live-dashboard .live-review-panel .actions button,.review-evidence-button{font-size:16px;min-height:36px;padding:6px 10px}
.review-evidence-button{background:#fff;color:#0b5798;border-color:#b3c3d4;margin-top:9px}
.live-dashboard .live-review-panel small{font-size:13px;line-height:1.3}
.live-dashboard .live-review-panel .evidence-grid{margin:8px 0}
.live-dashboard .live-review-panel .fact-viewer{max-height:85dvh}
.live-timing{border-top:1px solid #dce4ec;padding-top:7px;margin-top:8px;min-width:0}
.timing-heading{display:flex;align-items:baseline;justify-content:space-between;gap:8px;flex-wrap:wrap;margin:0 0 6px}
.timing-heading h3,.live-timing h3{font-size:17px;margin:0;color:#172b41}.timing-heading strong{font-size:18px;color:#174d81;font-variant-numeric:tabular-nums}
.timing-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:4px 12px}
.timing-row{display:grid;grid-template-columns:minmax(0,1.5fr) minmax(28px,1fr) auto;align-items:center;gap:5px;font-size:13px;line-height:1.25;min-width:0}
.timing-label{overflow-wrap:anywhere}.timing-value{font-variant-numeric:tabular-nums;text-align:right;white-space:nowrap}
.timing-track{height:10px;border-radius:3px;background:#e4eaf0;overflow:hidden}.timing-track>span{display:block;height:100%;background:#3b78a7;border-radius:3px}
.timing-longest .timing-track>span{background:#174d81}.timing-longest .timing-value{font-weight:700;color:#174d81}
.timing-sub{grid-column:1/-1;font-size:12px;line-height:1.2;margin:0;color:#536477}
.live-timing p{font-size:14px;margin:4px 0}
@media(max-width:760px){.timing-grid{grid-template-columns:1fr}.live-dashboard .facts .fact{grid-template-columns:1fr}}
@media(min-width:761px) and (min-height:600px){
  html:has(body.live-dashboard:not(.live-split-view)),body.live-dashboard:not(.live-split-view){height:100%;overflow:hidden}
  body.live-dashboard:not(.live-split-view){height:100vh;height:100dvh;display:flex;flex-direction:column;min-height:0}
  .live-dashboard:not(.live-split-view)>header,.live-dashboard:not(.live-split-view)>.tabs{flex:none}
  .live-dashboard:not(.live-split-view) main{flex:1;min-height:0;display:flex;flex-direction:column;padding-bottom:12px;overflow:hidden}
  .live-dashboard:not(.live-split-view) #live-workspace{flex:1;min-height:0;width:100%;display:flex;flex-direction:column;overflow:hidden}
  .live-dashboard:not(.live-split-view) #website-detail{min-height:0;max-height:100%;overflow:auto;overscroll-behavior:contain}
}
@media(min-width:1101px) and (min-height:600px){
  html:has(body.live-split-view),body.live-split-view{height:100%;overflow:hidden}
  body.live-split-view{height:100vh;height:100dvh;display:flex;flex-direction:column;min-height:0}
  .live-split-view>header,.live-split-view>.tabs{flex:none}
  .live-split-view main{flex:1;min-height:0;display:flex;flex-direction:column;padding-bottom:12px;overflow:hidden}
  .live-split-view #live-workspace{flex:1;min-height:0;grid-template-rows:minmax(0,1fr);align-items:start;overflow:hidden}
  .live-split-view #website-detail,.live-split-view .live-review-panel{min-height:0;max-height:100%;overflow:auto;overscroll-behavior:contain}
  .live-split-view .bir-chart,.live-split-view .bir-ranking{padding:8px}
  .live-split-view .bir-signal,.live-split-view .bir-signal-axis{grid-template-columns:66px minmax(20px,1fr) 40px 48px;gap:4px}.live-split-view .bir-signal strong{min-width:0;white-space:normal;overflow-wrap:anywhere}.live-split-view .bir-signal-share,.live-split-view .bir-signal-value{white-space:nowrap}
}
@media(min-width:761px) and (min-height:600px) and (max-height:850px){
  .live-dashboard>header{padding-block:8px}.live-dashboard>header h1{font-size:21px}
  .live-dashboard>.tabs a{font-size:16px;padding-block:7px}
  .live-dashboard main{padding-block:8px}
  .live-dashboard .recognize-form{margin-bottom:8px;font-size:15px}
  .live-dashboard .recognize-form input,.live-dashboard .recognize-form button{min-height:36px;padding-block:5px}
  .live-dashboard .panel{padding:12px}.live-dashboard .heading-row h2{font-size:21px}
  .live-dashboard .facts .fact{padding:2px 0;gap:6px}.live-dashboard .facts .fact dt,.live-dashboard .facts .fact dd{font-size:14px;line-height:1.25}
  .live-dashboard .recognition-evidence{gap:6px;margin-block:3px 6px}
  .live-dashboard .recognition-evidence .logo-preview{height:84px}.live-dashboard .recognition-evidence .screenshot-open{font-size:12px;padding:3px 5px}
  .live-dashboard .bir-chart,.live-dashboard .bir-ranking{padding:6px}
  .live-dashboard .bir-chart dt,.live-dashboard .bir-ranking h3,.live-dashboard .information-title{font-size:15px;margin-bottom:4px}
  .live-dashboard .bir-signal-grid,.live-dashboard .bir-ranking ol{gap:0}.live-dashboard .bir-ranking li{padding:2px 0;font-size:12px}
  .live-dashboard .bir-signal,.live-dashboard .bir-signal-axis{font-size:12px;line-height:1.2;grid-template-columns:60px minmax(14px,1fr) 44px 46px;gap:3px}
  .live-dashboard .bir-signal-share,.live-dashboard .bir-signal-value{white-space:nowrap}.live-dashboard .bir-signal-track{height:12px}
  .live-dashboard .timing-grid{gap:2px 8px}.live-dashboard .timing-heading h3,.live-dashboard .timing-heading strong{font-size:15px}
  .live-dashboard .timing-row{font-size:12px;gap:4px}.live-dashboard .timing-sub{font-size:11px}
  .live-dashboard .live-review-panel h3{font-size:16px;margin:9px 0 4px}.live-dashboard .live-review-panel textarea{min-height:54px;margin:4px 0 7px}
  .live-dashboard .live-review-panel .facts .fact{padding:4px 0}.live-dashboard .live-review-panel small{font-size:12px}
}
@media(min-width:1101px) and (min-height:600px) and (max-height:850px){
  .live-split-view .recognition-evidence{grid-template-columns:minmax(75px,105px) minmax(0,1fr) minmax(0,1fr)}.live-split-view .bir-ranking{grid-column:auto}
}
.live-dashboard #live-workspace[hidden]{display:none}
.live-dashboard .recognize-form,.live-dashboard #recognize-progress,.live-dashboard main>.outcome{flex:none}

""" + ranking_details.CSS

_JS = r"""
'use strict';
(() => {
  const query = document.querySelector('#queue-search');
  const filter = document.querySelector('#queue-filter');
  const items = [...document.querySelectorAll('.item[data-search]')];
  const count = document.querySelector('#filter-count');
  const empty = document.querySelector('#list-empty');
  const update = () => {
    const text = (query?.value || '').trim().toLocaleLowerCase();
    let visible = 0;
    for (const item of items) {
      item.hidden = !!text && !item.dataset.search.toLocaleLowerCase().includes(text);
      if (!item.hidden) visible++;
    }
    if (count) count.textContent = `${visible}/${items.length}`;
    if (empty) empty.hidden = visible !== 0;
  };
  query?.addEventListener('input', update);
  filter?.addEventListener('change', () => filter.form.requestSubmit());
  update();
  for (const recognize of document.querySelectorAll('.bir-refresh')) {
    recognize.addEventListener('submit', () => {
      recognize.querySelector('button[type=submit]').disabled = true;
      const progress = recognize.querySelector('.bir-refresh-status');
      if (progress) progress.textContent = 'Đang tải website và chạy BIR…';
    });
  }
  const liveForm = document.querySelector('#recognize-form');
  const liveProgress = document.querySelector('#recognize-progress');
  if (liveForm && liveProgress) {
    const phaseLabels = {
      VALIDATE_URL: 'Kiểm tra URL', LOAD_BIR_MODEL: 'Nạp model BIR',
      VERIFY_MODEL_INPUTS: 'Kiểm tra model và BKB', FETCH_HTML: 'Tải HTML và kiểm tra robots.txt',
      HTML_BKB_PRECHECK: 'Trích xuất HTML và đối chiếu BKB', FETCH_LOGO: 'Thu thập logo',
      RENDER_OCR: 'Chụp screenshot và OCR', BIR_INFERENCE_SHAP: 'Xếp hạng BIR và tính SHAP',
      INDEPENDENT_LOOKUP: 'Tra cứu thương hiệu độc lập', BKB_CLASSIFICATION: 'Phân loại kết quả BKB',
      ASSEMBLE_RESULT: 'Tổng hợp kết quả', SAVE_SAMPLE_EXPLANATION: 'Lưu giải thích mẫu'
    };
    let running = false;
    liveForm.addEventListener('submit', async event => {
      if (!window.fetch || !window.crypto?.getRandomValues) return;
      event.preventDefault();
      if (running) return;
      running = true;
      const data = new URLSearchParams(new FormData(liveForm));
      const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('');
      data.set('progress_id', id);
      const button = liveForm.querySelector('button[type=submit]');
      const input = liveForm.querySelector('[name=url]');
      button.disabled = true;
      input.readOnly = true;
      liveForm.setAttribute('aria-busy', 'true');
      liveProgress.classList.remove('error');
      liveProgress.textContent = 'Đang gửi yêu cầu nhận diện…';
      const workspace = document.querySelector('#live-workspace');
      if (workspace) workspace.hidden = true;
      let phase = '', timer, receiving = true;
      const readProgress = async () => {
        const response = await fetch('/recognition-progress?id=' + id, {cache: 'no-store'});
        return response.ok ? await response.json() : null;
      };
      const poll = async () => {
        if (!receiving) return;
        try {
          const progress = await readProgress();
          if (progress && receiving) {
            phase = phaseLabels[progress.stage] || 'Đang nhận diện';
            liveProgress.textContent = phase + ' · ' + progress.elapsed_s.toFixed(1) + ' giây';
          }
        } catch (_) { /* A missed read does not cancel or replay recognition. */ }
        if (receiving) timer = setTimeout(poll, 500);
      };
      timer = setTimeout(poll, 150);
      try {
        const response = await fetch(liveForm.action, {method: 'POST', body: data, cache: 'no-store'});
        receiving = false;
        if (response.ok && response.redirected && new URL(response.url).origin === location.origin) {
          liveProgress.textContent = 'Đã hoàn tất nhận diện';
          location.assign(response.url);
          return;
        }
        const page = new DOMParser().parseFromString(await response.text(), 'text/html');
        throw new Error(page.querySelector('.outcome.error, body > p')?.textContent || 'Không hoàn tất nhận diện');
      } catch (error) {
        receiving = false;
        try {
          const progress = await readProgress();
          if (progress) phase = phaseLabels[progress.stage] || phase;
        } catch (_) { /* Keep the last observed phase if the status read fails. */ }
        liveProgress.classList.add('error');
        liveProgress.textContent = (phase ? phase + ' · ' : '') + error.message;
      } finally {
        receiving = false;
        running = false;
        clearTimeout(timer);
        input.readOnly = false;
        button.disabled = false;
        liveForm.removeAttribute('aria-busy');
      }
    });
  }

  // Keep the selected site's actions visible; reveal any clipped facts in a
  // child dialog, moving the original nodes rather than duplicating evidence.
  const factWindow = document.querySelector('#fact-window');
  const facts = factWindow?.querySelector('.facts');
  const more = document.querySelector('#fact-more');
  const factViewer = document.querySelector('#fact-viewer');
  const factBody = document.querySelector('#fact-viewer-body');
  if (factWindow && facts && more && factViewer && factBody &&
      typeof factViewer.showModal === 'function' && typeof ResizeObserver === 'function') {
    const desktop = matchMedia('(min-width:761px) and (min-height:600px)');
    const liveView = document.body.classList.contains('live-dashboard');
    const split = !!document.querySelector('.live-split');
    const resetFacts = () => {
      for (const fact of facts.children) {
        fact.classList.remove('fact-outside');
        fact.inert = false;
      }
    };
    const fitFacts = () => {
      if (factViewer.open) return;
      if (liveView) {
        factWindow.hidden = true;
        more.setAttribute('aria-hidden', 'false');
        more.disabled = false;
        return;
      }
      document.body.classList.toggle('fixed-dashboard', desktop.matches && !split);
      resetFacts();
      const bottom = factWindow.getBoundingClientRect().bottom;
      let overflow = false;
      if (desktop.matches && !split) {
        for (const fact of facts.children) {
          const value = fact.querySelector('dd');
          if (value && value.scrollHeight > value.clientHeight + 1) overflow = true;
          if (fact.getBoundingClientRect().bottom > bottom + 0.5) {
            fact.classList.add('fact-outside');
            fact.inert = true;
            overflow = true;
          }
        }
      }
      more.setAttribute('aria-hidden', String(!overflow));
      more.disabled = !overflow;
    };
    more.addEventListener('click', () => {
      resetFacts();
      factBody.append(facts);
      factViewer.showModal();
    });
    factViewer.querySelector('[data-close-facts]').addEventListener('click', () => factViewer.close());
    factViewer.addEventListener('close', () => {
      factWindow.append(facts);
      fitFacts();
      if (!more.disabled) more.focus();
    });
    const observer = new ResizeObserver(fitFacts);
    observer.observe(factWindow);
    observer.observe(facts);
    desktop.addEventListener('change', fitFacts);
    fitFacts();
  } else if (document.querySelector('.layout') && !factWindow) {
    // An empty sample list still fills the desktop workspace.
    document.body.classList.add('fixed-dashboard');
  }

  for (const trigger of document.querySelectorAll('[data-ranking-dialog], [data-review-dialog]')) {
    const dialog = document.getElementById(trigger.dataset.rankingDialog || trigger.dataset.reviewDialog);
    if (!dialog) continue;
    trigger.addEventListener('click', () => dialog.showModal());
    dialog.querySelector('[data-close-ranking], [data-close-review]')?.addEventListener('click', () => dialog.close());
    dialog.addEventListener('close', () => trigger.focus());
  }
  const matrix = document.querySelector('#evaluation-matrix');
  document.querySelector('#show-evaluation-matrix')?.addEventListener('click', () => matrix?.showModal());
  matrix?.querySelector('[data-close-matrix]')?.addEventListener('click', () => matrix.close());
  const viewer = document.querySelector('#image-viewer');
  const full = document.querySelector('#viewer-image');
  const caption = document.querySelector('#viewer-caption');
  if (!(viewer && full && caption && typeof viewer.showModal === 'function')) return;
  let previousFocus = null;
  document.querySelectorAll('a[data-preview]').forEach(anchor => {
    anchor.addEventListener('click', event => {
      event.preventDefault();
      previousFocus = anchor;
      full.src = anchor.getAttribute('href');
      full.alt = anchor.dataset.preview;
      caption.textContent = anchor.dataset.preview;
      viewer.showModal();
    });
  });
  viewer.querySelector('[data-close-viewer]')?.addEventListener('click', () => viewer.close());
  viewer.addEventListener('click', event => {
    if (event.target === viewer) viewer.close();
  });
  viewer.addEventListener('close', () => {
    full.removeAttribute('src');
    previousFocus?.focus();
  });
})();
"""


def _esc(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _status_badge(status: str) -> str:
    if status == PENDING:
        return '<span class="tag pending">Chờ duyệt</span>'
    if status == APPROVED:
        return '<span class="tag approved">Đã duyệt</span>'
    if status == REJECTED:
        return '<span class="tag rejected">Đã từ chối</span>'
    return '<span class="tag">Không rõ</span>'


def _https_link(value: object) -> str:
    if not isinstance(value, str) or len(value) > 512:
        return _esc(value)
    try:
        parts = urllib.parse.urlsplit(value)
        if parts.scheme.lower() != "https" or not parts.hostname or parts.username or parts.password:
            return _esc(value)
    except ValueError:
        return _esc(value)
    return ('<a href="' + _esc(value) + '" rel="noopener noreferrer"'
            ' target="_blank">' + _esc(value) + '</a>')


def _visual_gallery(selected: dict) -> str:
    """Larger logo/OG preview and explicit fullscreen screenshot; local rasters only."""
    assets = selected.get("visual_assets") or {}
    parts = ['<div class="evidence-grid">']
    for kind, title in (("logo", "Logo / OG (chưa xác minh)"),
                        ("screenshot", "Ảnh HTML cô lập")):
        asset = assets.get(kind) if isinstance(assets, dict) else None
        if not isinstance(asset, dict) or not asset.get("sha256"):
            parts.append('<span class="evidence-empty">' + _esc(title) + ': Chưa có ảnh</span>')
            continue
        asset_id = (selected.get("_asset_ids") or {}).get(kind, selected["candidate_id"])
        src = '/asset/' + urllib.parse.quote(str(asset_id), safe='') + '/' + kind
        link = (' href="' + _esc(src) + '" target="_blank" rel="noopener noreferrer"'
                ' data-preview="' + _esc(title) + '" aria-label="Mở ảnh lớn: ' + _esc(title) + '"')
        if kind == 'logo':
            parts.append('<a class="evidence-open logo-preview"' + link + '><img alt="' + _esc(title) + '" src="' + _esc(src) + '"></a>')
        else:
            parts.append('<a class="evidence-open screenshot-open"' + link + '><span class="screenshot-icon" aria-hidden="true">▣</span> Xem screenshot</a>')
    parts.append('</div>')
    return ''.join(parts)


def _fact(label: str, value_html: str, *, secondary: bool = False, evidence_detail: bool = False) -> str:
    return '<div class="fact' + (' live-secondary' if secondary else '') + (' live-evidence-fact' if evidence_detail else '') + '"><dt>' + _esc(label) + '</dt><dd>' + value_html + '</dd></div>'


def _live_lookup_facts(website_url: str, search: dict) -> str:
    """Render the current live lookup, independently of the BIR verdict."""
    if search.get("status") not in {"SEARCHED", "PARTIAL", "NOT_VERIFIED"}:
        return ""
    resolution = search.get("entity_resolution") or {}
    qid = resolution.get("primary_entity_qid")
    if (resolution.get("status") == "PRIMARY_CANDIDATE_UNVERIFIED" and
            isinstance(qid, str) and re.fullmatch(r"Q[1-9][0-9]{0,11}", qid)):
        for entity in search.get("entities", [])[:6]:
            if (entity.get("wikidata_id") != qid or
                    entity.get("official_domain_matches_input") is not True or
                    entity.get("entity_role_hint") in {"LICENSE_OR_LEGAL_RESOURCE", "WEBSITE_RESOURCE"}):
                continue
            claims = [url for url in entity.get("official_website_claims", [])[:3]
                      if isinstance(url, str) and website_path_relation(website_url, [url])
                      in {"EXACT_PATH", "SITE_ROOT", "CLAIMED_SECTION"}]
            if not claims:
                continue
            membership = entity.get("bkb_brand_id_candidate", "UNAVAILABLE")
            bkb = ("QID đã có trong BKB" if membership == "lookup:" + qid else
                   "QID chưa có trong BKB" if membership is None else "Chưa xác minh QID trong BKB")
            label = "Wikidata (gợi ý" + (", chưa đầy đủ)" if search["status"] == "PARTIAL" else ")")
            qid_link = '<a href="https://www.wikidata.org/wiki/' + qid + '" target="_blank" rel="noopener noreferrer">' + qid + '</a>'
            return (_fact(label, _esc(entity.get("label") or qid) + " · " + qid_link + " · " + _esc(bkb)) +
                    _fact("P856 khớp website", _https_link(claims[0])))
    status = resolution.get("status")
    parts = [_fact("Ứng viên tra cứu", "Nhiều thực thể khớp; chưa xác định" if status == "AMBIGUOUS"
                   else "Chưa tìm được ứng viên Wikidata đủ bằng chứng")]
    if (search.get("provider_status") or {}).get("brave") == "SEARCHED":
        hits = search.get("web_results") or []
        hit = next((entry for entry in hits[:5] if entry.get("host_matches_input") is True), None)
        if hit is not None:
            parts.append(_fact("Brave (gợi ý, chưa xác minh)",
                               _esc(hit.get("title")) + " · " + _https_link(hit.get("url"))))
    return "".join(parts)


def _valid_display_explanation(bir: dict) -> bool:
    if bir.get("feature_mode") == "TEXT_RANKING":
        from brand_discovery.bir_text_model import valid_rank_observation
        return bir.get("research_decision") == "RANKED" and valid_rank_observation(bir)
    return valid_decision_explanation(bir.get("decision_explanation"))


def _bir_explanation_fact(bir: dict, verdict: str | None) -> str:
    rank_only = bir.get("feature_mode") == "TEXT_RANKING"
    value = bir.get("ranking_explanation" if rank_only else "decision_explanation")
    if not verdict or not _valid_display_explanation(bir):
        if isinstance(value, dict) and value.get("status") == "UNAVAILABLE":
            message = "Không tính được đóng góp."
        elif verdict == "NO_CANDIDATES":
            message = "Không có ứng viên để giải thích."
        elif verdict:
            message = "Chưa lưu dữ liệu giải thích."
        else:
            message = "Chưa có dự đoán BIR để giải thích."
        return _fact("Tín hiệu BIR", '<div class="bir-signal-empty" role="status">' + _esc(message) + '</div>')
    groups = value["groups"]
    # Group shares are based on net grouped contributions, not probabilities.
    shares = ranking_details.signed_shares(groups)
    help_text = ("Tỷ trọng độ lớn đóng góp ròng SHAP, không phải % xác suất. " +
                 ("Xanh: hỗ trợ; đỏ: phản đối. OCR chỉ dùng văn bản. " if bir.get("feature_mode") in ("TEXT_ONLY", "TEXT_RANKING") else
                  "Xanh: hỗ trợ; đỏ: phản đối. OCR gồm cả tín hiệu ảnh. ") +
                 f"{ranking_details.LABELS['combined']}: truy hồi, so sánh tên, đồng thuận và BKB. "
                 f'Điểm gốc {value["base_raw"]:+.3f}; điểm thô {value["raw_score"]:+.3f}. ' +
                 ("Điểm xếp hạng tương đối, không có ngưỡng Open-set." if rank_only else
                  f'Ngưỡng khớp {value["matched_at"]:.3f}; không nhận ra dưới {value["unknown_below"]:.3f}.'))
    heading = 'Đóng góp BIR (%)' if rank_only else 'Tỷ trọng tín hiệu BIR (%)'
    if rank_only:
        help_text = ranking_details.PERCENT_HELP + ' ' + help_text
    parts = ['<div class="fact bir-explanation"><dt title="' + _esc(help_text) + '">' + heading + '</dt><dd>']
    if rank_only:
        parts.append(ranking_details.candidate_caption(bir['top_candidates'][0]['brand']))
    parts.append('<div class="bir-signal-grid">')
    for key, label in ranking_details.LABELS.items():
        score = groups[key]
        direction = "positive" if score > 0 else "negative" if score < 0 else "neutral"
        share = abs(shares[key] or 0.0)
        opening = ranking_details.row_start(key, 'live-feature', 'bir-signal') if rank_only else '<div class="bir-signal">'
        parts.extend([opening, '<strong>', _esc(label), '</strong>',
                      '<span class="bir-signal-track" aria-hidden="true"><span class="bir-signal-bar ',
                      direction, '" style="width:', f'{share:.3f}',
                      '%"></span></span>'])
        if rank_only:
            parts.extend(['<span class="bir-signal-value ', direction, '">', ranking_details.share_text(shares[key]), '</span></button>'])
        else:
            parts.extend(['<span class="bir-signal-share">', f'{share:.1f}%' if shares[key] is not None else '—',
                          '</span><span class="bir-signal-value ', direction, '">', f'{score:+.3f}', '</span></div>'])
    if not rank_only:
        parts.extend(['<div class="bir-signal-axis" aria-hidden="true"><span></span><div class="bir-signal-ticks">',
                      '<span>0%</span><span>100%</span>', '</div><span></span><span></span></div>'])
    parts.append('</div></dd></div>')
    if rank_only:
        parts.append(ranking_details.dialogs(value, 'live-feature'))
    return ''.join(parts)


def _bir_ranking(bir: dict, verdict: str | None) -> str:
    """Preserve the persisted order; normalize Text-only scores for display only."""
    top = bir.get("top_candidates")
    rank_only = bir.get('feature_mode') == 'TEXT_RANKING'
    parts = ['<section class="bir-ranking" aria-label="Xếp hạng ứng viên BIR">']
    if not verdict or not isinstance(top, list) or not top:
        return ''.join(parts) + '<h3>Top 5 ứng viên</h3><div class="bir-signal-empty" role="status">Chưa có xếp hạng.</div></section>'
    top = top[:5]
    if rank_only:
        rows = [(item.get('brand') or item.get('brand_id') or '—', item.get('ranker_score'))
                if isinstance(item, dict) else ('—', None) for item in top]
        shares = ranking_details.ranking_shares(score for _, score in rows)
        parts.append(ranking_details.ranking_heading('live-rank-scores'))
    else:
        parts.append('<h3 title="Điểm ranker gốc, không phải xác suất. Hạng 1 là ứng viên được BIR đánh giá.">Top 5 ứng viên <span class="rank-column">Điểm</span></h3>')
    parts.append('<ol>')
    for rank, item in enumerate(top, 1):
        if not isinstance(item, dict):
            continue
        name = item.get("brand") or item.get("brand_id") or "—"
        score = item.get("ranker_score")
        try:
            score_text = f'{score:.4f}' if type(score) in (int, float) and math.isfinite(score) else '—'
        except (OverflowError, ValueError):
            score_text = '—'
        if rank_only:
            score_text = ranking_details.ranking_share_text(shares[rank - 1])
        parts.extend(['<li><span class="bir-rank-number">', str(rank),
                      '</span><span class="bir-rank-name" title="', _esc(name), '">', _esc(name),
                      '</span><span class="bir-rank-score">', score_text, '</span></li>'])
    parts.append('</ol>')
    if rank_only:
        parts.append(ranking_details.ranking_score_dialog(rows, shares, 'live-rank-scores'))
    parts.append('</section>')
    return ''.join(parts)


def _single_recognition_form(selected: dict, csrf: str, *, label: str = "Tính tín hiệu") -> str:
    # Bind an explicit request to the stored sample; the fresh observation is
    # displayed separately in the same workspace without rewriting history.
    if selected.get("_source") != "sample":
        return ""
    try:
        url = validate_https_url(selected.get("site_url", ""))
    except (WebSafetyError, ValueError, TypeError):
        return ""
    return ('<form method="post" action="/recognize" class="bir-refresh">'
            '<input type="hidden" name="csrf" value="' + _esc(csrf) + '">'
            '<input type="hidden" name="url" value="' + _esc(url) + '">'
            '<input type="hidden" name="sample_id" value="' + _esc(selected["candidate_id"]) + '">'
            '<button type="submit" title="Chạy BIR cho đúng URL này, không chạy lại tập mẫu.">' + _esc(label) + '</button>'
            '<span class="bir-refresh-status" role="status"></span></form>')


def _host_key(value: object) -> str:
    if not isinstance(value, str):
        return ""
    host = value.strip().lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def _home_entries(queue: dict, samples: dict | None) -> list[dict]:
    """Join matching domains for display without merging persistent data."""
    rows: list[dict] = []
    by_host: dict[str, dict] = {}
    for item in (samples or {}).get("samples", []):
        item_assets = item.get("visual_assets") if isinstance(item.get("visual_assets"), dict) else {}
        row = {**item, "_source": "sample", "_review": None,
               "_asset_ids": {kind: item["candidate_id"]
                              for kind in ("logo", "screenshot")
                              if item_assets.get(kind)}}
        rows.append(row)
        key = _host_key(item.get("site_host"))
        if key:
            by_host[key] = row
    for review in queue["candidates"]:
        row = by_host.get(_host_key(review.get("site_host")))
        if row is not None:
            row["_review"] = review
            # Only fall back to queue images when the sample lacks that kind.
            assets = dict(row.get("visual_assets") or {}) if isinstance(row.get("visual_assets"), dict) else {}
            review_assets = review.get("visual_assets") if isinstance(review.get("visual_assets"), dict) else {}
            for kind, record in review_assets.items():
                if kind in ("logo", "screenshot") and kind not in assets:
                    assets[kind] = record
                    row["_asset_ids"][kind] = review["candidate_id"]
            row["visual_assets"] = assets
        else:
            rows.append({**review, "_source": "review", "_review": review,
                         "_asset_ids": {kind: review["candidate_id"]
                                        for kind in ("logo", "screenshot")
                                        if isinstance(review.get("visual_assets"), dict)
                                        and review["visual_assets"].get(kind)}})
    return rows


def _home_selected(rows: list[dict], candidate_id: str | None) -> dict | None:
    for row in rows:
        review = row.get("_review")
        if candidate_id == row["candidate_id"] or (review and candidate_id == review["candidate_id"]):
            return row
    return rows[0] if rows else None


def _review_location(review_id: str, *, return_view: str = "recognition", return_id: str = "") -> str:
    return "/?" + urllib.parse.urlencode({"tab": "review", "id": review_id,
                                          "return_view": return_view, "return_id": return_id})


def _return_target(view: str, ident: str) -> tuple[str, str]:
    if view == "live":
        return "live", ""
    return "recognition", ident if re.fullmatch(r"(?:sample|review)-[0-9a-f]{20}", ident or "") else ""


def _return_fields(view: str, ident: str) -> str:
    return ('<input type="hidden" name="return_view" value="' + _esc(view) + '">' +
            '<input type="hidden" name="return_id" value="' + _esc(ident) + '">')


def _back_location(view: str, ident: str) -> str:
    return "/?" + urllib.parse.urlencode({"tab": view, **({"id": ident} if ident else {})})


def _sample_blocks_review(row: dict) -> bool:
    # A sample-backed proposal needs a current eligible sample. An older
    # unprocessed sample alone is not contrary evidence for a live proposal.
    return (observed_bkb_status(row) != "NOT_FOUND" and
            (bool((row.get("_review") or {}).get("source_sample_id")) or bir_verdict(row) is not None))


def _review_entries(queue: dict, recognition_rows: list[dict], live: LiveObservation | None = None,
                    saved_refreshes: dict | None = None) -> list[dict]:
    """Review uses its own saved evidence, never the merged display sample."""
    blocked = {row["_review"]["candidate_id"] for row in recognition_rows
               if row.get("_review") and row.get("_source") == "sample"
               and _sample_blocks_review(row)}
    blocked_hosts = {_host_key(row.get("site_host")) for row in (saved_refreshes or {}).values()
                     if observed_bkb_status(row) != "NOT_FOUND"}
    rows = _home_entries(queue, None)
    for row in rows:
        row["_recognition_blocked"] = (row["candidate_id"] in blocked or
            _host_key(row.get("site_host")) in blocked_hosts or
            (live is not None and _host_key(live.row.get("site_host")) == _host_key(row.get("site_host"))
             and observed_bkb_status(live.row) != "NOT_FOUND"))
    return rows


_HOME_COLUMNS = (
    ("existing", "Có", "Có ứng viên trong BKB, chưa xác minh danh tính"),
    ("not_found", "Không có", "Chưa tìm thấy ứng viên trong BKB, chưa khẳng định thương hiệu mới"),
    ("unknown", "Không rõ", "Chưa đủ kết quả đối chiếu"),
)
_HOME_LABELS = {key: (label, description) for key, label, description in _HOME_COLUMNS}
_HOME_BADGE_CLASSES = {"existing": "bkb-existing", "not_found": "bkb-not-found", "unknown": "bkb-unknown"}
_ENTITY_TYPE_LABELS = {
    "Brand": "Thương hiệu", "Corporation": "Doanh nghiệp", "Organization": "Tổ chức",
    "LocalBusiness": "Doanh nghiệp địa phương", "NGO": "Tổ chức phi chính phủ",
    "EducationalOrganization": "Tổ chức giáo dục", "MedicalOrganization": "Tổ chức y tế",
    "GovernmentOrganization": "Cơ quan nhà nước", "SportsOrganization": "Tổ chức thể thao",
    "NewsMediaOrganization": "Tổ chức truyền thông", "ResearchOrganization": "Tổ chức nghiên cứu",
    "BRAND": "Thương hiệu", "ORGANIZATION": "Tổ chức", "SOFTWARE_PRODUCT": "Sản phẩm phần mềm",
    "PROGRAMMING_LANGUAGE": "Ngôn ngữ lập trình", "WEBSITE_RESOURCE": "Tài nguyên website",
    "LICENSE_OR_LEGAL_RESOURCE": "Giấy phép hoặc tài liệu pháp lý",
}


_BIR_REASON_LABELS = {
    "BIR_NO_VERDICT": "Chưa có dự đoán BIR hợp lệ",
    "BIR_BKB_SNAPSHOT_MISMATCH": "BKB không khớp phiên bản dùng để suy luận",
    "BIR_AMBIGUOUS": "Kết quả BIR mơ hồ",
    "BIR_UNEXPECTED_AUTHORITY": "Kết quả có trạng thái xác minh không hợp lệ",
    "BIR_BRAND_ID_NOT_IN_BKB": "Brand ID dự đoán không tồn tại trong BKB",
    "BIR_BKB_CONFLICT": "BIR và bằng chứng đối chiếu BKB mâu thuẫn",
    "BIR_LOOKUP_INCOMPLETE": "Tra cứu độc lập chưa hoàn tất",
    "BIR_RANK_NOT_CORROBORATED": "Chưa có đối chiếu BKB hoặc tra cứu độc lập đủ bằng chứng",
    "BIR_DISCOVERY_INCOMPLETE": "Chưa đủ bằng chứng để đề xuất",
    "BIR_INPUT_NOT_VERIFIED": "Không thu thập được website",
}


_BIR_VERDICT_LABELS = {
    "MATCHED": "Khớp (MATCHED)", "UNKNOWN": "Không nhận ra (UNKNOWN)",
    "AMBIGUOUS": "Mơ hồ (AMBIGUOUS)", "RANKED": "Đã xếp hạng",
    "NO_CANDIDATES": "Không có ứng viên",
}
_SEARCH_STATUS_LABELS = {
    "SEARCHED": "Đã tra cứu", "PARTIAL": "Chưa đầy đủ",
    "NOT_TRIGGERED": "Không cần tra cứu", "NOT_CONFIGURED": "Chưa cấu hình",
    "NOT_VERIFIED": "Tra cứu chưa xác minh", "ERROR": "Lỗi tra cứu",
}


def _render_live_result_summaries(out: list[str], selected: dict, result: dict) -> None:
    """Separate lookup evidence from ranking and the existing BKB outcome."""
    search = result.get("online_search") or {}
    group = _home_group(selected)
    status = search.get("status") or selected.get("search_status")
    if status not in (None, "", "NOT_TRIGGERED") and not (status == "NOT_CONFIGURED" and group == "existing"):
        facts = _live_lookup_facts(selected["site_url"], search)
        out.append('<section class="live-result-section" id="live-lookup-result" aria-labelledby="live-lookup-heading">'
                   '<div class="live-section-heading"><h3 id="live-lookup-heading">Nhận diện bằng tra cứu độc lập</h3>')
        if status != "SEARCHED" or not facts:
            out.append('<span class="live-result-note">' + _esc(_SEARCH_STATUS_LABELS.get(status, "Cần kiểm tra")) + '</span>')
        out.append('</div><dl class="facts">' + facts + '</dl></section>')
    label, description = _HOME_LABELS[group]
    out.append('<section class="live-result-section" id="live-bkb-result" aria-labelledby="live-bkb-heading">'
               '<h3 id="live-bkb-heading">Kết luận BKB</h3><dl class="facts">')
    out.append(_fact("Kết quả BKB", _esc(label + " · " + description)))
    if group == "existing":
        names = [str(item["name"]) for item in selected.get("bkb_candidates", [])
                 if isinstance(item, dict) and item.get("name")]
        if names:
            out.append(_fact("Ứng viên BKB", _esc(", ".join(names[:2]))))
    elif group == "unknown":
        reason = selected.get("classification_reason")
        out.append(_fact("Lý do chưa kết luận", _esc(_BIR_REASON_LABELS.get(
            reason, "Cần chạy lại hoặc kiểm tra nhận diện BIR"))))
    out.append('</dl></section>')


def _entity_type_label(value: object) -> str:
    """Translate known source hints; never infer a type from a brand name."""
    if not isinstance(value, str) or not value.strip() or value == "UNCLASSIFIED":
        return "Chưa có thông tin xác định loại"
    return _ENTITY_TYPE_LABELS.get(value, "Chưa xác định · Nguồn: " + value)


def _bkb_group(status: object) -> str:
    if status in ("POSSIBLE_EXISTING", "EXISTING"):
        return "existing"
    return "not_found" if status == "NOT_FOUND" else "unknown"


def _home_group(row: dict) -> str:
    """Group by the post-BIR verdict, not metadata or the review decision."""
    if row.get("_source") in ("sample", "live"):
        return _bkb_group(observed_bkb_status(row))
    # The existing queue accepts only NOT_FOUND discovery profiles.
    return "not_found" if row.get("_review") else "unknown"


def _home_logo(row: dict) -> str:
    assets = row.get("visual_assets") or {}
    logo = assets.get("logo") if isinstance(assets, dict) else None
    if not isinstance(logo, dict) or not logo.get("sha256"):
        return ""
    asset_id = (row.get("_asset_ids") or {}).get("logo", row["candidate_id"])
    src = "/asset/" + urllib.parse.quote(str(asset_id), safe="") + "/logo"
    return '<img class="item-logo" width="56" height="56" loading="lazy" decoding="async" alt="" src="' + _esc(src) + '">'


def _home_state(row: dict, view: str) -> tuple[str, str]:
    if view == "review":
        state = row["_review"]["review_status"]
        name = {PENDING: "pending", APPROVED: "approved", REJECTED: "rejected"}.get(state, "other")
        return name, _status_badge(state)
    group = _home_group(row)
    label, description = _HOME_LABELS[group]
    return group, ('<span class="tag ' + _HOME_BADGE_CLASSES[group] + '" title="'
                   + _esc(description) + '">' + _esc(label) + '</span>')


def _proposal_visible(row: dict) -> bool:
    return (row.get("_source") in ("sample", "live") and not row.get("_review")
            and not row.get("_cached_only")
            and observed_bkb_status(row) == "NOT_FOUND"
            and isinstance(row.get("website_html_sha256"), str)
            and isinstance(row.get("bkb_snapshot_sha256"), str))


def _render_draft_controls(out: list[str], selected: dict, csrf: str,
                           preview: dict | None, draft: dict | None,
                           exported: dict | None, return_fields: str = "") -> None:
    """Existing manual draft-only handoff, used from the child review screen."""
    out.append('<details class="details-row"' + (' open' if preview or exported else '') + '>'
               '<summary>Soạn yêu cầu BKB (bản nháp)</summary>')
    out.extend(['<h3>Prepare a manual BKB change request</h3>',
                '<p class="muted">This produces an UNVERIFIED draft under output/. '
                'Only the separately owned updater may create, stage or activate a BKB version.</p>'])
    if exported:
        out.extend(['<div class="outcome"><strong>Draft exported (not published)</strong>',
                    '<p>Request file: ', _esc('output/bkb_change_requests/' + selected['candidate_id'] + '.json'),
                    '</p><p>Identity verified: NO &middot; BKB updated: NO</p></div>'])
    else:
        values = draft or {}
        def field(name: str, default: str = '') -> str:
            return _esc(values.get(name, default))
        out.extend(['<form method="post" action="/preview">', return_fields,
                    '<input type="hidden" name="id" value="', _esc(selected['candidate_id']), '">',
                    '<input type="hidden" name="csrf" value="', _esc(csrf), '">',
                    '<div class="edit-grid"><label for="name">Name for updater review</label>',
                    '<input type="text" id="name" name="name" maxlength="160" required value="',
                    field('name', selected.get('name_hint') or ''), '">',
                    '<label for="kind">Entity type (your classification)</label>',
                    '<select id="kind" name="kind">'])
        chosen_kind = values.get('kind', 'OTHER')
        for kind in ('BRAND', 'ORGANIZATION', 'PRODUCT', 'SERVICE', 'SOFTWARE', 'OTHER'):
            out.append('<option value="' + kind + '"' + (' selected' if kind == chosen_kind else '') + '>' + kind + '</option>')
        out.extend(['</select>',
                    '<label for="website">Claimed official website — unverified</label>',
                    '<input type="url" id="website" name="website" maxlength="512" required value="',
                    field('website', selected.get('site_url') or ''), '">',
                    '<label for="qid">Wikidata QID hint (optional)</label>',
                    '<input type="text" id="qid" name="qid" maxlength="32" value="',
                    field('qid', selected.get('wikidata_primary_qid_hint') or ''), '">',
                    '<label for="aliases">Aliases, comma-separated (optional)</label>',
                    '<input type="text" id="aliases" name="aliases" maxlength="800" value="', field('aliases'), '">',
                    '<label for="logo">Logo URL hint (HTTPS, optional)</label>',
                    '<input type="url" id="logo" name="logo" maxlength="512" value="', field('logo', ((selected.get('visual_assets') or {}).get('logo') or {}).get('source_url_hint') or ((selected.get('logo_url_hints') or [''])[0])), '">',
                    '</div><fieldset><legend>Proposed BKB operation (not executed here)</legend>'])
        selected_action = values.get('action', 'CREATE_BRAND')
        for action, label in (('CREATE_BRAND', 'Propose a new brand'),
                              ('LINK_EXISTING', 'Propose a link to an existing BKB brand')):
            out.extend(['<label class="choice"><input type="radio" name="action" value="', action, '"',
                        ' checked' if action == selected_action else '', '> ', label, '</label>'])
        out.extend(['<label for="brand_id">Existing Brand ID (required only for link)</label>',
                    '<input type="text" id="brand_id" name="brand_id" maxlength="90"',
                    ' placeholder="lookup:Q..." value="', field('brand_id'), '"></fieldset>',
                    '<label for="reason">Reason for the proposed update (required)</label>',
                    '<textarea id="reason" name="note" maxlength="500" required>',
                    field('note'), '</textarea>',
                    '<label><input type="checkbox" name="ack" value="yes"',
                    ' checked' if values.get('ack') == 'yes' else '',
                    '> I understand this is not identity verification or BKB publication.</label>',
                    '<div class="actions"><button class="approve" type="submit">Preview change</button>'
                    '<button type="button" disabled title="Auto BKB Update is not connected">Publish to BKB (not connected)</button></div></form>'])
        if preview:
            request = preview['request']
            proposal = request['proposal']
            duplicates = request['checks']['possible_duplicates']
            out.extend(['<h3>Preview — NO BKB files will be changed</h3>',
                        '<pre>Action: ', _esc(proposal['action']), '\nName: ', _esc(proposal['entity_name']),
                        '\nKind: ', _esc(proposal['entity_kind_operator_choice']),
                        '\nWebsite: ', _esc(proposal['website_url_operator_claim']),
                        '\nQID: ', _esc(proposal['wikidata_qid_operator_claim']),
                        '\nTarget Brand ID: ', _esc(proposal['existing_brand_id_for_review']),
                        '\nBKB snapshot matched: YES\nIdentity verified: NO\nUpdater connected: NO\nPotential duplicates: ',
                        _esc(', '.join(v['name'] + ' [' + v['brand_id'] + ']' for v in duplicates) or 'none'), '</pre>',
                        '<p class="muted">The preview hash protects this exact proposal. '
                        'Confirming exports an unverified JSON request; it does NOT add anything to the BKB.</p>',
                        '<form method="post" action="/export">', return_fields,
                        '<input type="hidden" name="id" value="', _esc(selected['candidate_id']), '">',
                        '<input type="hidden" name="csrf" value="', _esc(csrf), '">',
                        '<input type="hidden" name="preview_sha256" value="',
                        _esc(preview['preview_sha256']), '">'])
            for key in ('name', 'kind', 'website', 'qid', 'aliases', 'logo', 'action', 'brand_id', 'note', 'ack'):
                out.extend(['<input type="hidden" name="', key, '" value="', field(key), '">'])
            out.extend(['<button class="approve" type="submit">Confirm and export draft (no BKB update)</button></form>'])
    out.append('</details>')


def _render_review_sources(out: list[str], review: dict) -> None:
    claims = review.get("wikidata_p856_url_hints") or []
    links = review.get("logo_url_hints") or []
    flags = review.get("risk_flags") or []
    out.append('<div class="details-row"><details><summary>Nguồn và chi tiết kỹ thuật</summary>')
    if isinstance(claims, list) and claims:
        out.append('<strong>Wikidata P856</strong><ul class="asset-links">')
        for link in claims[:5]:
            out.append('<li>' + _https_link(link) + '</li>')
        out.append('</ul>')
    if isinstance(links, list) and links:
        out.append('<strong>Đường dẫn ảnh gợi ý</strong><ul class="asset-links">')
        for link in links[:6]:
            out.append('<li>' + _https_link(link) + '</li>')
        out.append('</ul>')
    out.extend(['<p class="muted">', _esc(', '.join(str(v) for v in flags[:5])), '</p>',
                '<pre>Candidate: ', _esc(review.get("candidate_id")), '\n',
                'Last seen: ', _esc(review.get("last_seen_at_utc", "")), '\n',
                'Page SHA256: ', _esc(review.get("website_html_sha256", "")), '\n',
                'BKB SHA256: ', _esc(review.get("bkb_snapshot_sha256", "")),
                '</pre></details></div>'])


def _render_review_actions(out: list[str], review: dict, csrf: str,
                           preview: dict | None, draft: dict | None, exported: dict | None,
                           return_view: str, return_id: str, *, blocked: bool) -> None:
    if blocked:
        out.append('<p class="safety">Kết quả BKB hiện có ứng viên hoặc chưa đủ kết luận. Không thể duyệt/xuất yêu cầu từ hồ sơ này.</p>')
    else:
        status = review["review_status"]
        if status == PENDING:
            out.extend(['<h3>Quyết định duyệt</h3>',
                        '<form method="post" action="/decision">', _return_fields(return_view, return_id),
                        '<input type="hidden" name="id" value="', _esc(review["candidate_id"]), '">',
                        '<input type="hidden" name="csrf" value="', _esc(csrf), '">',
                        '<label for="note">Lý do (bắt buộc)</label>',
                        '<textarea id="note" name="note" maxlength="500" required',
                        ' placeholder="Lý do duyệt tiếp hoặc từ chối"></textarea>',
                        '<div class="actions"><button class="approve" type="submit" name="action" value="approve">',
                        'Duyệt để xác minh tiếp</button>',
                        '<button class="reject" type="submit" name="action" value="reject">Từ chối</button></div>',
                        '<small>Quyết định này không xác minh danh tính hoặc ghi BKB.</small></form>'])
        else:
            decision = review.get("decision") or {}
            out.extend(['<h3>Quyết định đã lưu</h3>',
                        '<p>', _esc(decision.get("note", "")), '</p>'])
            if status == APPROVED:
                _render_draft_controls(out, review, csrf, preview, draft, exported, _return_fields(return_view, return_id))


def _render_live_review(out: list[str], selected: dict, review_row: dict | None, csrf: str,
                        preview: dict | None, draft: dict | None, exported: dict | None,
                        *, conflict: bool) -> None:
    """Keep manual review next to live results without granting queue authority."""
    out.append('<section class="panel live-review-panel" id="live-review-panel" aria-label="Duyệt thương hiệu">')
    out.append('<div class="heading-row"><h2>Duyệt thương hiệu</h2>')
    review = (review_row or {}).get("_review")
    if review:
        out.append(_status_badge(review["review_status"]))
    out.append('</div>')
    if conflict:
        out.append('<p class="safety">Kết quả nhận diện còn mâu thuẫn; chưa thể duyệt.</p>')
    elif review:
        # The left panel is the current observation. The right panel retains
        # the original persisted evidence used by the queue decision.
        out.extend(['<p><strong>', _esc(review.get("name_hint") or review.get("site_host")), '</strong></p>',
                    '<dl class="facts">', _fact('Website', _https_link(review.get("site_url"))),
                    _fact('Loại thực thể (gợi ý)', _esc(_entity_type_label(review.get("entity_role_hint")))),
                    _fact('Wikidata (gợi ý)', _esc(' · '.join(v for v in
                        (review.get("wikidata_primary_label_hint"), review.get("wikidata_primary_qid_hint")) if v) or "—")),
                    '</dl>',
                    '<button type="button" class="review-evidence-button" data-review-dialog="saved-review-evidence" aria-haspopup="dialog" aria-controls="saved-review-evidence">Xem bằng chứng đã lưu</button>',
                    '<dialog class="fact-viewer" id="saved-review-evidence" aria-labelledby="saved-review-title">',
                    '<div class="fact-viewer-head"><h2 id="saved-review-title">Bằng chứng hồ sơ đã lưu</h2>',
                    '<button type="button" data-close-review autofocus>Đóng ×</button></div>',
                    _visual_gallery(review_row), '<dl class="facts">',
                    _fact('Mô tả', _esc(review.get("description_hint") or "—")), '</dl>'])
        evidence = review.get("website_evidence") or {}
        if evidence.get("html_title") or evidence.get("html_h1") or evidence.get("ocr_excerpt"):
            out.extend(['<dl class="facts">', _fact('HTML (title / h1)', _esc(' · '.join(v for v in
                (evidence.get("html_title"), evidence.get("html_h1")) if v))),
                _fact('OCR (trích đoạn)', _esc(evidence.get("ocr_excerpt") or "—")), '</dl>'])
        _render_review_sources(out, review)
        out.append('</dialog>')
        _render_review_actions(out, review, csrf, preview, draft, exported, "live", "",
                               blocked=bool(review_row.get("_recognition_blocked")))
    elif _proposal_visible(selected):
        lookup = selected.get("lookup_primary") or {}
        out.extend(['<p><strong>', _esc(lookup.get("label") or selected.get("name_hint") or selected.get("site_host")), '</strong></p>',
                    '<dl class="facts">', _fact('Website', _https_link(selected.get("site_url"))),
                    _fact('Loại thực thể (gợi ý)', _esc(_entity_type_label(selected.get("entity_role_hint")))),
                    _fact('Wikidata (gợi ý)', _esc(lookup.get("qid") or "—")), '</dl>'])
        _render_review_actions(out, {"candidate_id": selected["candidate_id"], "review_status": PENDING},
                               csrf, None, None, None, "live", "", blocked=False)
    else:
        out.append('<p class="safety">Chưa đủ hồ sơ để duyệt.</p>')
    out.append('</section>')


def render_dashboard(queue: dict, selected_id: str | None = None,
                     *, csrf: str = "", feedback: str = "", is_error: bool = False,
                     preview: dict | None = None, draft: dict | None = None,
                     exported: dict | None = None, samples: dict | None = None,
                     view: str = "recognition", group: str | None = None,
                     live: LiveObservation | None = None, return_view: str = "recognition",
                     return_id: str = "", input_url: str = "", refreshed_sample_id: str = "",
                     saved_refreshes: dict | None = None, evaluation_home: bool = False) -> str:
    """Live review is inline for matching outside-BKB results; saved reviews retain their child screen."""
    if view not in ("recognition", "live", "review"):
        raise ValueError("REVIEW_VIEW_INVALID")
    return_view, return_id = _return_target(return_view, return_id)
    recognition_rows = _home_entries(queue, samples)
    saved_refreshes = saved_refreshes or {}
    review_view = view == "review"
    live_review_row = None
    split_live = False
    live_conflict = False
    if live is not None and (view == "live" or (review_view and return_view == "live")):
        if observed_bkb_status(live.row) == "NOT_FOUND":
            host = _host_key(live.row.get("site_host"))
            live_review_row = next((r for r in _review_entries(queue, recognition_rows, live, saved_refreshes)
                                    if _host_key(r.get("site_host")) == host), None)
            if view == "live" or (live_review_row and live_review_row["candidate_id"] == selected_id):
                view, review_view, split_live = "live", False, True
                live_conflict = any(_host_key(row.get("site_host")) == host
                                    and bir_verdict(row) is not None and observed_bkb_status(row) != "NOT_FOUND"
                                    for row in [*(samples or {}).get("samples", []), *saved_refreshes.values()])
    title = "Hồ sơ duyệt" if review_view else "Nhận diện"
    out = ["<!doctype html><html lang='vi'><head><meta charset='utf-8'>",
           '<meta name="viewport" content="width=device-width, initial-scale=1">',
           '<title>Brand Discovery | ', title, '</title><style>', _STYLE,
           '</style><script defer src="/review.js"></script></head><body',
           (' class="live-dashboard live-split-view"' if split_live else ' class="live-dashboard"') if view == 'live' else '',
           '><header><h1>Brand Discovery</h1></header>']
    if not review_view:
        out.append('<nav class="tabs" aria-label="Chế độ nhận diện">')
        second_tab = ("evaluation", "Đánh giá BIR") if evaluation_home else ("recognition", "Danh sách mẫu")
        for mode, label in (("live", "Nhận diện thực tế"), second_tab):
            out.extend(['<a href="/?tab=', mode, '"',
                        ' aria-current="page"' if mode == view else '', '>', label, '</a>'])
        out.append('</nav>')
    out.append('<main>')
    if feedback:
        out.append('<div role="status" class="outcome' + (' error' if is_error else '') + '">' + _esc(feedback) + '</div>')
    if review_view:
        rows = _review_entries(queue, recognition_rows, live, saved_refreshes)
        selected = next((row for row in rows if row["candidate_id"] == selected_id), None) if selected_id else _home_selected(rows, None)
        out.extend(['<div class="detail-only"><p><a href="', _esc(_back_location(return_view, return_id)),
                    '">← Quay lại nhận diện</a></p><section class="panel" id="website-detail" aria-label="Hồ sơ duyệt">'])
    elif view == "live":
        selected = None
        if live is not None:
            selected = dict(live.row)
            selected["_review"] = next((r for r in queue["candidates"]
                if _host_key(r.get("site_host")) == _host_key(selected.get("site_host"))), None)
        out.extend(['<form method="post" action="/recognize" id="recognize-form" class="recognize-form">',
                    '<input type="hidden" name="csrf" value="', _esc(csrf), '">',
                    '<label for="live-url">Website<input type="text" inputmode="url" autocomplete="url" spellcheck="false" id="live-url" name="url" maxlength="2048" required placeholder="example.com hoặc https://..." value="',
                    _esc(input_url or (selected or {}).get("site_url") or ""), '"></label>',
                    '<button class="approve" type="submit">Nhận diện bằng BIR</button></form>',
                    '<p id="recognize-progress" role="status" aria-live="polite"></p>',
                    '<div id="live-workspace" class="', 'live-split' if split_live else 'detail-only',
                    '"><section class="panel" id="website-detail" aria-label="Kết quả nhận diện">'])
    else:
        rows = [row for row in recognition_rows if row.get("_source") == "sample"] if (samples or {}).get("samples") else recognition_rows
        legacy = sum(row.get("_source") == "sample" and not row.get("recognition_contract") for row in rows)
        if legacy:
            out.append('<p class="safety">' + str(legacy) + ' mẫu cũ chưa chạy BIR. Chạy ReviewSamples để nhận diện lại; các mẫu này nằm ở Không rõ.</p>')
        if (samples or {}).get("samples"):
            inferred = sum(bir_verdict(row) is not None for row in rows)
            explained = sum(bir_verdict(row) is not None and _valid_display_explanation(row.get("bir") or {})
                            for row in (saved_refreshes.get(item["candidate_id"], item) for item in rows))
            out.append('<p class="muted">BIR mẫu gốc: ' + str(inferred) + '/' + str(len(rows)) +
                       ' website · Có tín hiệu: ' + str(explained) + '</p>')
        counts = {key: sum(_home_group(row) == key for row in rows) for key, _, _ in _HOME_COLUMNS}
        requested = _home_selected(rows, selected_id) if selected_id else None
        if group not in counts:
            group = _home_group(requested) if requested else next((key for key in counts if counts[key]), "existing")
        members = [row for row in rows if _home_group(row) == group]
        selected = _home_selected(members, selected_id)
        out.extend(['<div class="layout"><section class="panel queue-panel" aria-label="Danh sách website">',
                    '<h2>Website <span id="filter-count">', str(len(members)), '/', str(len(members)), '</span></h2>',
                    '<form method="get" action="/" class="queue-tools"><input type="hidden" name="tab" value="recognition">',
                    '<label for="queue-filter">Kết quả BKB</label><select id="queue-filter" name="group">'])
        for key, label, _ in _HOME_COLUMNS:
            out.extend(['<option value="', key, '"', ' selected' if key == group else '', '>', _esc(label), ' (', str(counts[key]), ')</option>'])
        out.extend(['</select><noscript><button type="submit">Lọc</button></noscript></form>',
                    '<input type="search" id="queue-search" placeholder="Tìm tên / URL" aria-label="Tìm website">',
                    '<div class="items" id="queue-items">'])
        for row in members:
            ident = row["candidate_id"]
            label = row.get("seed_label") or row.get("name_hint") or "Website"
            state, badge = _home_state(row, view)
            search = ' '.join(str(row.get(key) or '') for key in ("seed_label", "name_hint", "site_host", "fetch_error"))
            href = '/?' + urllib.parse.urlencode({"tab": "recognition", "group": group, "id": ident})
            out.extend(['<a class="item" href="', _esc(href), '" data-search="', _esc(search),
                        '" data-status="', _esc(state), '" data-group="', group, '" aria-current="',
                        'true' if selected and selected["candidate_id"] == ident else 'false',
                        '"><div class="item-content">', _home_logo(row), '<div class="item-copy"><strong>',
                        _esc(label), '</strong><span class="muted">', _esc(row.get("site_host", "")), '</span>', badge, '</div></div></a>'])
        out.extend(['<p class="list-empty" id="list-empty"', ' hidden' if members else '', '>Chưa có website phù hợp.</p>'])
        reasons = sample_failure_counts([row for row in rows if row.get("_source") == "sample"])
        if group == "unknown" and reasons:
            out.append('<details><summary>Lỗi tải · Xem nguyên nhân</summary>')
            for code, number in reasons.items():
                out.append('<p class="evidence-label">' + _esc(failure_label(code)) + ' · ' + str(number) + '</p>')
            out.append('</details>')
        if (samples or {}).get("samples"):
            other_reviews = [r for r in recognition_rows if r.get("_source") == "review"]
            if other_reviews:
                out.append('<details><summary>Hồ sơ đã lưu ngoài tập mẫu (' + str(len(other_reviews)) + ')</summary>')
                for row in other_reviews:
                    out.append('<p><a href="' + _esc(_review_location(row["candidate_id"], return_id=(selected or {}).get("candidate_id", ""))) + '">' + _esc(row.get("name_hint") or row.get("site_host") or "Hồ sơ duyệt") + '</a></p>')
                out.append('</details>')
        out.append('</div></section><section class="panel" id="website-detail" aria-label="Chi tiết">')
    # The list/filter still represents the saved sample batch. A newly
    # requested observation is a separate complete result, never a SHAP
    # overlay on an older verdict or image.
    fresh_result = False
    original_sample = selected if view == "recognition" and selected and selected.get("_source") == "sample" else None
    if (view == "recognition" and selected and live and refreshed_sample_id
            and selected["candidate_id"] == refreshed_sample_id
            and _host_key(selected.get("site_host")) == _host_key(live.row.get("site_host"))):
        selected = {**live.row, "_review": selected.get("_review")}
        fresh_result = True
    elif original_sample and original_sample["candidate_id"] in saved_refreshes:
        saved = saved_refreshes[original_sample["candidate_id"]]
        selected = {**saved, "_source": "live", "_cached_only": True, "_review": original_sample.get("_review")}
        fresh_result = True
    if selected is None:
        out.append('<h2>Chưa có hồ sơ để duyệt.</h2>' if review_view else '<h2>Nhập URL để nhận diện.</h2>' if view == 'live' else '<h2>Chưa có website để xem.</h2>')
    else:
        review = selected.get("_review")
        lookup_hint = selected.get("lookup_primary") or {}
        live_detail = view == "live" and live is not None
        # The page heading is a website hint, never a model/lookup decision.
        label = (selected.get("name_hint") or selected.get("site_host") or "Website") if live_detail else (
            lookup_hint.get("label") or selected.get("seed_label") or selected.get("name_hint") or "Website")
        state, badge = _home_state(selected, view)
        out.extend(['<div class="heading-row"><h2>', _esc(label), '</h2>',
                    ('<span class="fresh-result" title="Lần nhận diện riêng; bộ lọc vẫn theo tập mẫu gốc.">' +
                     ('Kết quả mới đã lưu' if selected.get("_cached_only") else 'Lần nhận diện mới') + '</span>') if fresh_result else '', badge, '</div>'])
        if live_detail:
            out.append('<div class="live-info-heading"><span class="live-site-link">' + _https_link(selected.get("site_url")) +
                       '</span><button type="button" id="fact-more" class="fact-more" aria-haspopup="dialog" aria-controls="fact-viewer" aria-hidden="true" disabled>Xem đầy đủ thông tin</button></div>')
            verdict = bir_verdict(selected)
            note = _BIR_VERDICT_LABELS.get(verdict, "Chưa có dự đoán BIR")
            reason = selected.get("classification_reason")
            if verdict == "RANKED" and reason == "BIR_RANK_BKB_CORROBORATED":
                note = "Hạng 1 được BKB hỗ trợ"
            elif verdict == "RANKED" and reason in {"BIR_RANK_LOOKUP_IN_BKB", "BIR_RANK_LOOKUP_OUTSIDE_BKB"}:
                note = "Kết luận BKB dựa vào tra cứu"
            elif verdict == "RANKED" and reason == "BIR_RANK_NOT_CORROBORATED":
                note = "Hạng 1 chưa được BKB xác nhận"
            out.append('<section class="live-result-section" id="live-bir-result" aria-labelledby="live-bir-heading">'
                       '<div class="live-section-heading"><h3 id="live-bir-heading">Nhận diện bằng BIR</h3>'
                       '<span class="live-result-note">' + _esc(note) + '</span></div>')
        if selected.get("_source") in ("sample", "live") and not review_view:
            bir = selected.get("bir") or {}
            verdict = bir_verdict(selected)
            out.extend(['<div class="recognition-evidence">', _visual_gallery(selected),
                        '<section class="bir-chart" aria-label="Tỷ trọng tín hiệu BIR"><dl>',
                        _bir_explanation_fact(bir, verdict), '</dl>'])
            if verdict != "NO_CANDIDATES" and (not verdict or not _valid_display_explanation(bir)):
                out.append(_single_recognition_form(original_sample or selected, csrf))
            out.extend(['</section>', _bir_ranking(bir, verdict), '</div>'])
        else:
            out.append(_visual_gallery(selected))
        if live_detail:
            out.append('</section>')
            _render_live_result_summaries(out, selected, live.result)
        if not review_view:
            if not live_detail:
                out.append('<h3 class="information-title">Thông tin website</h3>')
            out.append('<div class="fact-window" id="fact-window">')
        out.append('<dl class="facts">')
        bkb_group = _home_group(selected)
        bkb_label, bkb_description = _HOME_LABELS[bkb_group]
        possible = [str(item.get("name", "")) for item in selected.get("bkb_candidates", [])
                    if isinstance(item, dict) and item.get("name")]
        out.append(_fact('Kết quả BKB', _esc(bkb_label + ' · ' + bkb_description)))
        if possible and bkb_group == "existing":
            out.append(_fact('Ứng viên BKB', _esc(', '.join(possible[:2]))))
        if view == "live" and live is not None:
            out.append(_live_lookup_facts(selected["site_url"], live.result.get("online_search") or {}))
        elif lookup_hint and not review_view:
            out.append(_fact('Wikidata (gợi ý)', _esc(lookup_hint.get("label") or "") + ' · ' + _esc(lookup_hint.get("qid") or "")))
            out.append(_fact('P856 khớp website', _https_link(lookup_hint.get("p856"))))
        out.append(_fact('Website', _https_link(selected.get("site_url"))))
        evidence = selected.get("website_evidence") or {}
        if evidence.get("html_title") or evidence.get("html_h1"):
            out.append(_fact('HTML (title / h1)', _esc(' · '.join(v for v in
                (evidence.get("html_title"), evidence.get("html_h1")) if v)), evidence_detail=view == 'live'))
        if evidence.get("ocr_status") == "CAPTURED":
            out.append(_fact('OCR (trích đoạn)', _esc(evidence.get("ocr_excerpt") or 'Không trích được chữ'), evidence_detail=view == 'live'))
        elif evidence.get("ocr_status") == "ERROR":
            out.append(_fact('OCR', 'Lỗi trích xuất chữ'))
        source_hints = [_fact('Mô tả', _esc(selected.get("description_hint") or "—")),
                        _fact('Loại thực thể (gợi ý)', _esc(_entity_type_label(selected.get("entity_role_hint"))))]
        if review_view:
            out.extend(source_hints)
        if selected.get("_source") in ("sample", "live"):
            bir = selected.get("bir") or {}
            verdict = bir_verdict(selected)
            decision = _BIR_VERDICT_LABELS.get(verdict, "Chưa có dự đoán BIR")
            if selected.get("_source") == "sample" and not selected.get("recognition_contract"):
                decision = "Dữ liệu cũ · Chưa chạy BIR"
            out.append(_fact('BIR Text-only Ranking' if bir.get('feature_mode') == 'TEXT_RANKING' else 'BIR Text-only' if bir.get('feature_mode') == 'TEXT_ONLY' else 'BIR (nghiên cứu)', _esc(decision), secondary=view == 'live' and verdict == 'RANKED'))
            if bir.get("brand_name_hint") and (review_view or not bir.get("top_candidates")):
                out.append(_fact('Ứng viên BIR', _esc(bir["brand_name_hint"])))
            if verdict == "RANKED":
                out.append(_fact('Điểm Ranking hạng 1', _esc(f'{bir["top_candidates"][0]["ranker_score"]:.6f}'), secondary=view == 'live'))
            if bir.get("research_probability_not_validated_for_url") is not None:
                out.append(_fact('Điểm BIR (chưa hiệu chuẩn)', _esc(bir["research_probability_not_validated_for_url"])))
            # Keep feature implementation details in stored diagnostics, not the operator view.
            if not verdict and bir.get("error"):
                out.append(_fact('Lỗi BIR', _esc(bir["error"])))
            search_status = selected.get("search_status")
            if review_view or search_status not in (None, "", "NOT_TRIGGERED", "NOT_CONFIGURED"):
                search_label = _SEARCH_STATUS_LABELS.get(search_status, "Cần kiểm tra")
                out.append(_fact('Tra cứu độc lập', _esc(search_label), secondary=view == 'live' and search_status == 'SEARCHED' and bool(lookup_hint)))
            if selected.get("classification_reason") == "BIR_RANK_NOT_CORROBORATED":
                out.append(_fact('Đối chiếu BKB', 'Ứng viên hạng 1 chưa được bằng chứng BKB xác nhận.'))
            if selected.get("classification_reason") == "BIR_BKB_CONFLICT":
                out.append(_fact('Mâu thuẫn BKB', _esc(', '.join(str(v.get("name", "")) for v in selected.get("precheck_candidates", []) if isinstance(v, dict)) or "Cần kiểm tra thêm")))
            precheck_group = _bkb_group(selected.get("precheck_status"))
            if review_view and precheck_group != bkb_group:
                out.append(_fact('Đối chiếu tên/tên miền', _esc(_HOME_LABELS[precheck_group][0])))
            # Ranking is rendered independently, not clipped inside the facts table.
        if review_view and review:
            label_w = review.get("wikidata_primary_label_hint") or "—"
            qid = review.get("wikidata_primary_qid_hint") or ""
            if qid:
                out.append(_fact('Wikidata (gợi ý)', _esc(label_w + ' · ' + qid)))
        if selected.get("_source") in ("sample", "live"):
            if bkb_group == "unknown":
                reason = selected.get("classification_reason")
                out.append(_fact('Lý do chưa kết luận', _esc(_BIR_REASON_LABELS.get(reason, "Cần chạy lại hoặc kiểm tra nhận diện BIR"))))
            if review_view and bir_verdict(selected) is not None:
                out.append(_fact('Phương thức', 'BIR → đối chiếu BKB'))
        if not review_view and selected.get("description_hint"):
            out.append(source_hints[0])
        if selected.get("_source") == "sample":
            claimed = selected.get("name_hint") or ""
            if review_view and claimed and claimed != label and selected.get("sample_status") == "FETCHED":
                out.append(_fact('Tên từ trang', _esc(claimed)))
            if selected.get("fetch_error"):
                code = str(selected["fetch_error"])
                out.append(_fact('Lỗi thu thập', _esc(failure_label(code) + ' · ' + code)))
        out.append('</dl>')
        if not review_view:
            out.append('</div>')
            if view == 'live' and live is not None:
                out.append(render_live_timing(live.result))
            else:
                out.append('<button type="button" id="fact-more" class="fact-more" aria-haspopup="dialog" aria-controls="fact-viewer" aria-hidden="true" disabled>Xem đầy đủ thông tin</button>')
        if review_view and review:
            _render_review_sources(out, review)
        if not review_view and not split_live:
            conflict = False
            if live and _host_key(live.row.get("site_host")) == _host_key(selected.get("site_host")):
                if selected.get("_source") == "sample":
                    conflict = observed_bkb_status(live.row) != "NOT_FOUND"
                elif selected.get("_source") == "live":
                    conflict = any(_host_key(row.get("site_host")) == _host_key(selected.get("site_host"))
                                   and bir_verdict(row) is not None and observed_bkb_status(row) != "NOT_FOUND"
                                   for row in (samples or {}).get("samples", []))
            if conflict and _home_group(selected) == "not_found":
                out.append('<p class="safety">Kết quả nhận diện còn mâu thuẫn; chưa thể đề xuất duyệt.</p>')
            elif selected.get("_cached_only") and _home_group(selected) == "not_found" and not review:
                # A persisted display result does not acquire live review authority.
                if _valid_display_explanation(selected.get("bir") or {}):
                    out.append(_single_recognition_form(original_sample, csrf, label="Nhận diện để duyệt"))
            elif _proposal_visible(selected):
                out.extend(['<form method="post" action="/propose" class="details-row">',
                            '<input type="hidden" name="id" value="', _esc(selected["candidate_id"]), '">',
                            '<input type="hidden" name="csrf" value="', _esc(csrf), '">',
                            '<button class="approve" type="submit">Mở màn duyệt</button>',
                            '<small>Chỉ tạo hồ sơ chờ duyệt, không ghi BKB.</small></form>'])
            elif review and _home_group(selected) == "not_found":
                out.extend(['<p><a href="', _esc(_review_location(review["candidate_id"], return_view=view, return_id=selected["candidate_id"])),
                            '">Mở hồ sơ duyệt</a></p>'])
        elif review_view and review:
            _render_review_actions(out, review, csrf, preview, draft, exported, return_view, return_id,
                                   blocked=bool(selected.get("_recognition_blocked")))
    out.append('</section>')
    if split_live and selected is not None:
        _render_live_review(out, selected, live_review_row, csrf, preview, draft, exported,
                            conflict=live_conflict)
    out.append('</div></main>')
    if not review_view and selected is not None:
        out.append('<dialog class="fact-viewer" id="fact-viewer" aria-labelledby="fact-viewer-title"><div class="fact-viewer-head"><h2 id="fact-viewer-title">Thông tin website</h2><button type="button" data-close-facts autofocus>Đóng ×</button></div><div id="fact-viewer-body"></div></dialog>')
    out.append('<dialog class="lightbox" id="image-viewer" aria-label="Xem ảnh lớn"><div class="lightbox-inner"><div class="lightbox-top"><span id="viewer-caption"></span><button type="button" data-close-viewer>Đóng ×</button></div><img id="viewer-image" alt="Ảnh đối chiếu"></div></dialog></body></html>')
    return ''.join(out)



def _parse_cookie(header: str) -> str:
    try:
        jar = http.cookies.SimpleCookie()
        jar.load(header)
        return jar.get("brand_review_session").value if jar.get("brand_review_session") else ""
    except http.cookies.CookieError:
        return ""


def _live_timing_summary(observed: LiveObservation, request_ms: float) -> str:
    """One sanitized observation record; absent stage timings are not zero."""
    result = observed.result
    session = result.get("dashboard_runtime") or {}
    pipeline = result.get("timings_ms") or {}
    recognition = result.get("recognition") or {}
    visual = recognition.get("timings_ms") or {}
    model = observed.row.get("bir", {}).get("timings_ms") or {}
    search = result.get("online_search") or {}
    fields = {"RequestMs": request_ms, "SetupMs": session.get("model_setup_ms"),
              "InputCheckMs": session.get("input_check_ms"), "FetchMs": pipeline.get("fetch_html_ms"),
              "LogoMs": visual.get("logo_fetch_ms"), "RenderMs": visual.get("render_ms"),
              "OcrMs": visual.get("ocr_ms"), "FeaturesMs": model.get("feature_build_ms"),
              "RankMs": model.get("catboost_rank_ms"), "DecisionMs": model.get("catboost_decision_ms"),
              "ShapMs": model.get("decision_explanation_ms"), "SearchMs": search.get("total_ms")}
    values = [key + "=" + (f"{value:.1f}" if type(value) in (int, float) and math.isfinite(value) and value >= 0 else "NA")
              for key, value in fields.items()]
    reused = session.get("model_reused")
    phases = [f'{entry["phase"]}:{entry["ms"]:.1f}' for entry in session.get("phase_timings_ms", [])
              if entry.get("phase") in PHASE_LABELS]
    return ("ModelReused=" + (str(int(reused)) if isinstance(reused, bool) else "NA")
            + " | " + " ".join(values) + (" | PhasesMs=" + ",".join(phases) if phases else ""))


def build_handler(store: PendingBrandReviews, session_key: str, *, recognizer=None, evaluation_home: bool = False):
    """HTTP handler factory with one-use launch token and CSRF protection."""
    lock = threading.RLock()
    drafts = BkbHandoffDrafts(store)
    images = ReviewAssetStore(store.root)
    samples = ReviewSampleStore(store.root)
    refreshes = RefreshedSampleStore(store.root)
    session_recognizer = SessionBirRecognizer(store.root) if recognizer is None else None
    live_state: dict[str, LiveObservation | None] = {"last": None}
    refreshed_sample_id = {"value": ""}
    live_lock = threading.Lock()
    progress_lock = threading.Lock()
    progress_state = {"id": "", "stage": "", "started": None, "elapsed_s": 0.0, "active": False}
    # The verified archive is immutable evidence for this dashboard session.
    # Loading it does not import a training module or execute a checkpoint.
    evaluation_report = None

    def historical_report() -> dict:
        nonlocal evaluation_report
        with lock:
            if evaluation_report is None:
                evaluation_report = load_evaluation(store.root)
                metrics = evaluation_report["metrics"]
                print(f"[REVIEW_UI_EVALUATION] Protocol={evaluation_report['protocol']} | OuterTest={metrics['admitted']}/{metrics['total']} | Excluded={metrics['excluded']} | UnmappedKnown={metrics['unmapped_known']}", flush=True)
            return evaluation_report

    def ensure_recognition_only_guard(review_id: str, queue: dict, trial: dict) -> None:
        """Recheck BKB hints for a sample-backed decision or draft POST."""
        from brand_discovery.catalog import BrandCatalog
        current = live_state["last"]
        candidate = next((item for item in queue["candidates"] if item["candidate_id"] == review_id), None)
        if current and candidate and _host_key(candidate.get("site_host")) == _host_key(current.row.get("site_host")):
            current.assert_eligible(store.root)
            if candidate.get("bkb_snapshot_sha256") != current.row.get("bkb_snapshot_sha256"):
                raise ValueError("LIVE_REVIEW_QUEUE_SNAPSHOT_CHANGED")
        row = next((item for item in _home_entries(queue, trial)
                    if item.get("_review") and item["_review"]["candidate_id"] == review_id), None)
        if row is None or row.get("_source") != "sample":
            return
        saved = refreshes.matching(trial).get(row["candidate_id"])
        if saved and observed_bkb_status(saved) != "NOT_FOUND":
            raise ValueError("REVIEW_REFRESH_CONFLICT")
        if observed_bkb_status(row) != "NOT_FOUND":
            if _sample_blocks_review(row):
                raise ValueError("REVIEW_RECOGNIZED_BKB_PROPOSAL_DENIED")
            return
        catalog = BrandCatalog(store.root / "Input_BIR/BKB/brands_summary.csv")
        if catalog.snapshot_sha256 != row.get("bkb_snapshot_sha256"):
            raise ValueError("REVIEW_SAMPLE_BKB_SNAPSHOT_CHANGED")
        assert_rank_lookup_review_current(row, catalog)
        hints = [v for v in (row.get("name_hint"), row.get("seed_label")) if isinstance(v, str)]
        if catalog.precheck(row.get("site_url", ""), hints)["status"] != "NOT_FOUND":
            raise ValueError("REVIEW_RECOGNIZED_BKB_PROPOSAL_DENIED")

    def current_live_for_review(candidate_id: str, trial: dict) -> LiveObservation:
        current = live_state["last"]
        if current is None or current.row["candidate_id"] != candidate_id:
            raise ValueError("LIVE_REVIEW_OBSERVATION_STALE")
        for row in [*trial["samples"], *refreshes.matching(trial).values()]:
            if (_host_key(row.get("site_host")) == _host_key(current.row.get("site_host"))
                    and bir_verdict(row) is not None and observed_bkb_status(row) != "NOT_FOUND"):
                raise ValueError("LIVE_REVIEW_SAMPLE_CONFLICT")
        return current

    class ReviewHandler(BaseHTTPRequestHandler):
        server_version = "BrandDiscoveryReview/1.0"

        def log_message(self, format: str, *args) -> None:
            # No untrusted request URLs, session tokens, or profile content in logs.
            return

        def _host_ok(self) -> bool:
            return self.headers.get("Host") == "127.0.0.1:" + str(self.server.server_port)

        def _logged_in(self) -> bool:
            token = _parse_cookie(self.headers.get("Cookie", ""))
            return secrets.compare_digest(token, session_key)

        def _send_html(self, body: str, *, code: int = 200, cookie: str | None = None) -> None:
            payload = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            # A no-referrer HTML document makes native form POSTs use Origin:
            # null in browsers. Preserve the actual loopback Origin without
            # sending referrers off-origin; the POST origin/CSRF gates stay strict.
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("Content-Security-Policy", "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.send_header("Cache-Control", "no-store")
            if cookie is not None:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _send_progress(self, progress_id: str) -> None:
            with progress_lock:
                if not progress_id or progress_state["id"] != progress_id:
                    self.send_response(404)
                    payload = b'{}'
                else:
                    elapsed = (elapsed_ms(progress_state["started"]) / 1000.0
                               if progress_state["active"] else progress_state["elapsed_s"])
                    payload = json.dumps({"stage": progress_state["stage"], "elapsed_s": elapsed,
                                          "active": progress_state["active"]}).encode("utf-8")
                    self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _send_script(self) -> None:
            payload = _JS.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'")
            self.end_headers()
            self.wfile.write(payload)

        def _send_image(self, payload: bytes, content_type: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'")
            self.end_headers()
            self.wfile.write(payload)

        def _redirect(self, location: str, cookie: str | None = None) -> None:
            self.send_response(303)
            self.send_header("Location", location)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            if cookie is not None:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _error(self, reason: str, code: int = 400) -> None:
            self._send_html('<!doctype html><html><body><h1>Review unavailable</h1><p>' + _esc(reason)
                            + '</p><p><a href="/">Return to Home</a></p></body></html>', code=code)

        def do_GET(self) -> None:
            if not self._host_ok() or len(self.path) > _MAX_URL_BYTES:
                return self._error("Invalid local request", 400)
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path == "/recognition-progress":
                if not self._logged_in():
                    return self._error("Review session is not available", 403)
                fields = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
                if set(fields) != {"id"} or len(fields["id"]) != 1 or not re.fullmatch(r"[a-f0-9]{32}", fields["id"][0]):
                    return self._error("Invalid progress ID", 400)
                return self._send_progress(fields["id"][0])
            if parsed.path == "/review.js":
                if parsed.query or not self._logged_in():
                    return self._error("Review session is not available", 403)
                return self._send_script()
            if parsed.path == "/evaluation/screenshot":
                if not self._logged_in():
                    return self._error("Review session is not available", 403)
                fields = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
                if set(fields) != {"id"} or len(fields["id"]) != 1:
                    return self._error("Invalid evaluation sample", 400)
                try:
                    row = next((r for r in historical_report()["rows"] if r["relative_dir"] == fields["id"][0]), None)
                    content = sample_screenshot(store.root, row) if row else None
                except (OSError, ValueError):
                    content = None
                if content is None:
                    return self._error("Recorded screenshot unavailable or changed", 404)
                return self._send_image(content, "image/jpeg")
            if parsed.path.startswith("/asset/"):
                if parsed.query or not self._logged_in():
                    return self._error("Review session is not available", 403)
                pieces = parsed.path.split("/")
                if len(pieces) != 4 or pieces[3] not in {"logo", "screenshot"}:
                    return self._error("Not found", 404)
                candidate_id, kind = pieces[2], pieces[3]
                if candidate_id.startswith("live-"):
                    with lock:
                        current = live_state["last"]
                        content = current.images.get(kind) if current and current.row["candidate_id"] == candidate_id else None
                    if content is None:
                        return self._error("Image evidence not found", 404)
                    return self._send_image(content, "image/png" if kind == "logo" else "image/jpeg")
                with lock:
                    try:
                        if candidate_id.startswith("sample-"):
                            entries = samples.load()["samples"]
                        elif candidate_id.startswith("refresh-"):
                            entries = list(refreshes.matching(samples.load()).values())
                        else:
                            entries = store.load()["candidates"]
                        entry = next((row for row in entries
                                      if row["candidate_id"] == candidate_id), None)
                        asset = (entry.get("visual_assets") or {}).get(kind) if entry else None
                        if not isinstance(asset, dict):
                            return self._error("Image evidence not found", 404)
                        content_type = "image/png" if kind == "logo" else "image/jpeg"
                        if (asset.get("media_type") != content_type or
                                not isinstance(asset.get("sha256"), str)):
                            return self._error("Image metadata mismatch", 409)
                        content = images.read(candidate_id, kind, asset.get("sha256"))
                    except (OSError, ValueError):
                        return self._error("Image evidence unavailable or changed", 409)
                return self._send_image(content, content_type)
            if parsed.path != "/":
                return self._error("Not found", 404)
            query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            launch = query.get("token", [""])[0]
            if launch and secrets.compare_digest(launch, session_key):
                return self._redirect("/", "brand_review_session=" + session_key + "; HttpOnly; SameSite=Strict; Path=/")
            if not self._logged_in():
                return self._error("Open the local URL printed by --review-ui", 403)
            target_id = query.get("id", [None])[0]
            view = query.get("tab", [None])[0]
            if view is None:
                view = "review" if target_id and target_id.startswith("review-") else ("evaluation" if evaluation_home and not target_id else "recognition")
            if view == "evaluation":
                try:
                    report = historical_report()
                except (OSError, ValueError) as exc:
                    reason = str(exc)
                    if not re.fullmatch(r"BIR_EVAL_[A-Z0-9_]{1,100}", reason):
                        reason = "BIR_EVAL_DATA_UNAVAILABLE"
                    return self._send_html(render_evaluation(None, root=store.root, style=_STYLE, error=reason), code=503)
                return self._send_html(render_evaluation(report, root=store.root, style=_STYLE,
                    group=query.get("group", [None])[0], selected_id=target_id))
            with lock:
                try:
                    queue = store.load()
                    trial = samples.load()
                    saved_refreshes = refreshes.matching(trial)
                except (OSError, ValueError):
                    return self._error("Review data unavailable or changed", 503)
            if view not in ("recognition", "live", "review"):
                return self._error("Invalid dashboard tab", 400)
            with lock:
                current = live_state["last"]
                fresh_id = refreshed_sample_id["value"]
                # Do not reuse a session observation if its original batch row
                # was replaced or another process changed the saved refresh.
                saved = saved_refreshes.get(fresh_id)
                if fresh_id and (not current or not saved or saved["candidate_id"] !=
                        "refresh-" + current.row["candidate_id"].removeprefix("live-")):
                    fresh_id = ""
            review_rows = _review_entries(queue, _home_entries(queue, trial), current, saved_refreshes)
            selected = (next((row for row in review_rows if row["candidate_id"] == target_id), None)
                        if target_id else _home_selected(review_rows, None)) if view == "review" else None
            if view == "review" and target_id and selected is None:
                return self._error("Review candidate not found", 404)
            review = selected.get("_review") if selected else None
            if view == "live" and current and observed_bkb_status(current.row) == "NOT_FOUND":
                review = next((r for r in queue["candidates"]
                               if _host_key(r.get("site_host")) == _host_key(current.row.get("site_host"))), None)
            try:
                exported = drafts.existing(review["candidate_id"]) if review else None
            except (OSError, ValueError):
                return self._error("Handoff request could not be read", 503)
            page = render_dashboard(queue, target_id, csrf=session_key, exported=exported,
                                    samples=trial, view=view, group=query.get("group", [None])[0], live=current,
                                    return_view=query.get("return_view", ["recognition"])[0],
                                    return_id=query.get("return_id", [target_id or ""])[0],
                                    refreshed_sample_id=fresh_id, saved_refreshes=saved_refreshes,
                                    evaluation_home=evaluation_home)
            return self._send_html(page)

        def do_POST(self) -> None:
            if not self._host_ok() or self.path not in {"/recognize", "/propose", "/decision", "/preview", "/export"}:
                return self._error("Invalid local request", 400)
            if not self._logged_in():
                return self._error("Review session is not available", 403)
            length = self.headers.get("Content-Length", "")
            if not length.isdecimal() or int(length) > _MAX_FORM_BYTES:
                return self._error("Review form is too large", 413)
            if self.headers.get("Content-Type", "").split(";", 1)[0] != "application/x-www-form-urlencoded":
                return self._error("Invalid review form", 415)
            origin = self.headers.get("Origin")
            if origin and origin != "http://127.0.0.1:" + str(self.server.server_port):
                return self._error("Invalid review origin", 403)
            try:
                fields = urllib.parse.parse_qs(self.rfile.read(int(length)).decode("utf8"),
                                                strict_parsing=True, keep_blank_values=True)
                if any(len(values) != 1 for values in fields.values()):
                    raise ValueError("Invalid review form")
                csrf = fields.get("csrf", [""])[0]
                if not secrets.compare_digest(csrf, session_key):
                    return self._error("Review session token does not match", 403)
                candidate_id = fields.get("id", [""])[0]
                action = fields.get("action", [""])[0]
                note = fields.get("note", [""])[0]
                return_view, return_id = _return_target(fields.get("return_view", ["recognition"])[0],
                                                         fields.get("return_id", [candidate_id])[0])
                if self.path == "/recognize":
                    url = fields.get("url", [""])[0].strip()
                    sample_id = fields.get("sample_id", [""])[0]
                    progress_id = fields.get("progress_id", [""])[0]
                    if progress_id and not re.fullmatch(r"[a-f0-9]{32}", progress_id):
                        return self._error("Invalid progress ID", 400)
                    sample = None
                    if sample_id:
                        with lock:
                            sample = next((r for r in samples.load()["samples"] if r["candidate_id"] == sample_id), None)
                        if sample is None or validate_https_url(sample["site_url"]) != validate_https_url(url):
                            return self._error("Mẫu nhận diện không hợp lệ", 409)
                        url = sample["site_url"]
                    if not live_lock.acquire(blocking=False):
                        return self._error("Một lượt nhận diện đang chạy", 409)
                    request_started = start_ns()
                    progress_stop = threading.Event()
                    stage = {"value": "VALIDATE_URL", "started_ms": 0.0}
                    phase_timings = []
                    with progress_lock:
                        progress_state.update(id=progress_id, stage=stage["value"], started=request_started,
                                              elapsed_s=0.0, active=True)

                    def report_progress(value=None):
                        with progress_lock:
                            elapsed = elapsed_ms(request_started)
                            if value is not None and value != stage["value"]:
                                phase_timings.append({"phase": stage["value"], "ms": elapsed - stage["started_ms"]})
                                stage.update(value=value, started_ms=elapsed)
                                progress_state["stage"] = value
                            current_stage = stage["value"]
                        print(f"[REVIEW_UI_PROGRESS] {current_stage} | Elapsed={elapsed / 1000.0:.1f}s", flush=True)

                    def heartbeat():
                        while not progress_stop.wait(5):
                            report_progress()

                    progress_thread = threading.Thread(target=heartbeat, daemon=True)

                    def finish_progress():
                        progress_stop.set()
                        progress_thread.join()
                        with progress_lock:
                            if progress_state["active"]:
                                total = elapsed_ms(request_started)
                                phase_timings.append({"phase": stage["value"], "ms": total - stage["started_ms"]})
                                progress_state.update(active=False, elapsed_s=total / 1000.0)
                            return progress_state["elapsed_s"] * 1000.0

                    print("[REVIEW_UI_START] Recognition", flush=True)
                    report_progress()
                    progress_thread.start()
                    try:
                        with lock:
                            live_state["last"] = None
                            refreshed_sample_id["value"] = ""
                        try:
                            canonical = normalize_live_url(url) if not sample else validate_https_url(url)
                            if recognizer is not None:
                                report_progress("RECOGNITION")
                            observed = (recognizer(store.root, canonical) if recognizer is not None
                                        else session_recognizer(canonical, progress=report_progress))
                            if sample:
                                if _host_key(sample.get("site_host")) != _host_key(observed.row.get("site_host")):
                                    raise ValueError("SAMPLE_RECOGNITION_HOST_MISMATCH")
                                report_progress("SAVE_SAMPLE_EXPLANATION")
                                with lock:
                                    refreshes.retain(sample, observed)
                        except (WebSafetyError, WebFetchError, OSError, ValueError, RuntimeError, ImportError, KeyError) as exc:
                            reason = str(exc)
                            if not re.fullmatch(r"[A-Z0-9_]{1,100}", reason):
                                reason = "LIVE_RECOGNITION_NOT_VERIFIED"
                            finish_progress()
                            print(f"[REVIEW_UI_LIVE] NotVerified={reason} | Stage={stage['value']} | RequestMs={elapsed_ms(request_started):.1f}", flush=True)
                            with lock:
                                queue, trial = store.load(), samples.load()
                            return self._send_html(render_dashboard(queue, sample_id or None, csrf=session_key, samples=trial,
                                view="recognition" if sample else "live", input_url=url[:2048],
                                feedback="Không rõ · " + reason, is_error=True, evaluation_home=evaluation_home), code=422)
                        request_ms = finish_progress()
                        observed.result.setdefault("dashboard_runtime", {}).update(
                            request_total_ms=request_ms, phase_timings_ms=phase_timings)
                        with lock:
                            live_state["last"] = observed
                            refreshed_sample_id["value"] = sample_id
                        print("[REVIEW_UI_LIVE] BKB=" + observed.row["bkb_status"] + " | "
                              + _live_timing_summary(observed, request_ms), flush=True)
                        return self._redirect(_back_location("recognition", sample_id) if sample else "/?tab=live")
                    finally:
                        finish_progress()
                        live_lock.release()
                if self.path == "/propose":
                    with lock:
                        if live_lock.locked():
                            raise ValueError("LIVE_RECOGNITION_BUSY")
                        current = live_state["last"]
                        if candidate_id.startswith("live-"):
                            trial = samples.load()
                            current = current_live_for_review(candidate_id, trial)
                            review_id = current.propose(store)
                            fresh_id = refreshed_sample_id["value"]
                            location = _review_location(review_id, return_view="recognition" if fresh_id else "live", return_id=fresh_id)
                        else:
                            trial = samples.load()
                            source = next((r for r in trial["samples"] if r["candidate_id"] == candidate_id), None)
                            if source and candidate_id in refreshes.matching(trial):
                                raise ValueError("REVIEW_REFRESH_REQUIRES_LIVE_PROPOSAL")
                            if current and source and _host_key(source.get("site_host")) == _host_key(current.row.get("site_host")):
                                current.assert_eligible(store.root)
                            proposal = store.propose_sample(candidate_id)
                            location = _review_location(proposal["candidate_id"], return_id=candidate_id)
                    return self._redirect(location)
                if self.path == "/decision":
                    with lock:
                        if live_lock.locked():
                            raise ValueError("LIVE_RECOGNITION_BUSY")
                        queue = store.load()
                        trial = samples.load()
                        if candidate_id.startswith("live-"):
                            current = current_live_for_review(candidate_id, trial)
                            previous = next((r for r in queue["candidates"]
                                             if _host_key(r.get("site_host")) == _host_key(current.row.get("site_host"))), None)
                            if previous:
                                ensure_recognition_only_guard(previous["candidate_id"], queue, trial)
                            candidate_id = current.propose(store, decision=(action, note))
                            return_view, return_id = "live", ""
                        else:
                            ensure_recognition_only_guard(candidate_id, queue, trial)
                            store.decide(candidate_id, action, note)
                        location = _review_location(candidate_id, return_view=return_view, return_id=return_id)
                    return self._redirect(location)
                draft_fields = {key: fields.get(key, [""])[0]
                                for key in ("name", "kind", "website", "qid", "aliases", "logo",
                                            "action", "brand_id", "note", "ack")}
                with lock:
                    if live_lock.locked():
                        raise ValueError("LIVE_RECOGNITION_BUSY")
                    queue = store.load()
                    trial = samples.load()
                    ensure_recognition_only_guard(candidate_id, queue, trial)
                    preview = drafts.preview(candidate_id, draft_fields)
                    if self.path == "/export":
                        drafts.export(candidate_id, draft_fields, fields.get("preview_sha256", [""])[0])
                        return self._redirect(_review_location(candidate_id, return_view=return_view, return_id=return_id))
                return self._send_html(render_dashboard(queue, candidate_id, csrf=session_key,
                                                        preview=preview, draft=draft_fields, samples=trial, view="review", live=live_state["last"],
                                                        return_view=return_view, return_id=return_id,
                                                        saved_refreshes=refreshes.matching(trial)))
            except (UnicodeDecodeError, OSError, ValueError) as exc:
                return self._error("Review change was not saved: " + str(exc), 409)

    return ReviewHandler


def start_review_server(project_root: Path, *, open_browser: bool = True) -> None:
    """Serve only the local operator's machine. Ctrl+C stops the UI."""
    store = PendingBrandReviews(project_root)
    store.load()  # fail closed on corrupt, oversized or redirected queue
    ReviewSampleStore(project_root).load()
    RefreshedSampleStore(project_root).load()
    token = secrets.token_urlsafe(32)
    server = ThreadingHTTPServer(("127.0.0.1", 0), build_handler(store, token, evaluation_home=True))
    link = "http://127.0.0.1:" + str(server.server_port) + "/?token=" + token
    print("[REVIEW_UI] Local operator dashboard: " + link, flush=True)
    print("[REVIEW_UI] Press Ctrl+C to stop. Decisions never write BKB.", flush=True)
    if open_browser:
        webbrowser.open(link)
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        server.server_close()
