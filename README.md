# Brand_Discovery

Brand_Discovery accepts **one public HTTPS website URL** and checks brand-name
hints against a **read-only** BKB CSV. A matching name/hostname produces
`POSSIBLE_EXISTING` with candidate Brand IDs, **not** verified ownership.
When the BKB lookup is `NOT_FOUND`, the CLI collects a provisional candidate
profile from the site: names, description, organization type, industry,
canonical/logo/social URL hints, and field-level source evidence. All values
originating from the website are **untrusted** and require independent
verification; `NOT_FOUND` is not proof of a new brand.

## Usage (Python 3.10+)

Run with `PYTHONPATH` set to the project's `src` directory. BKB and `link.txt`
paths default to this project, so invoking the module does not require changing
the working directory.

Single website:

```powershell
$env:PYTHONPATH='D:\Code\Semeter_7\PBL6\Brand_Discovery\src'; python -m brand_discovery 'https://www.cvent.com/' --output output/inspection.json
```

Sequential live smoke of the four public URLs in root `link.txt`:

```powershell
$env:PYTHONPATH='D:\Code\Semeter_7\PBL6\Brand_Discovery\src'; python -m brand_discovery --links link.txt --output output/link_results.json
```

`--links` is **test input**, not a change to the product's one-URL interface.
It validates the whole file before any request, skips blank/comment lines and
duplicates, allows at most ten HTTPS URLs, then checks them sequentially. Each
URL gets an isolated result. A failed DNS/robots/TLS/HTTP check appears as
`NOT_VERIFIED`; successful retrieval appears as `FETCHED` and still does not
prove brand ownership. A partial batch writes its JSON report and returns a
nonzero exit code. Output is restricted to the project's `output/` directory.

Network access is intentionally constrained: only public HTTPS destinations,
certificate validation, DNS-pinned connections, robots.txt, bounded reads and
same-host/www redirects. Some public sites may reject a research crawler; those
failures must be reported, not bypassed. When an explicit model is configured, only one bounded raster logo is fetched
for local inference; without model configuration, no logo is downloaded.
Wikidata/Search API, independent verification and BKB updates are not available.

Use the canonical `scripts/run.ps1 -Profile Default` for offline Required tests;
see `docs/VERIFICATION.md`. A passing offline suite does **not** prove the live
URLs work in the Windows environment.

## Canonical live acceptance: one apply, Required tests, then real BIR URLs

`run.ps1` now has two current profiles:

- `Default` (the reserved default) executes **all** Required offline unittest
  cases without network access or model downloads.
- `LiveURLs` first executes those same Required tests, **then** starts the real
  CLI against every URL in the root `link.txt` with the original CatBoost BIR
  package (`--bir-review-dir`). `apply_fix.ps1 -RunProfile LiveURLs` applies a
  new patch and delegates both verification stages in one transaction; for a
  previously applied patch use the project-owned `run.ps1 -Profile LiveURLs`.

`LiveURLs` requires Python 3.10+, `catboost`, `numpy`, `Pillow`, the extracted
`BIR_Training_Review (3)/` folder, and live HTTPS access. Neither profile
installs dependencies, downloads encoder weights, bypasses robots.txt, edits
`Input_BIR`, or calls the downstream updater.

Each URL produces one readable `[LIVE_CASE]` line in the **terminal**, showing
fetch status, BKB candidate name and ID, BIR research candidate name and ID
(if available), effective recognition, discovery and staging. A single
`[LIVE_SUMMARY]` follows. These same case lines and the separate `[LIVE_GATE]`
are kept in the canonical `D:\AI_Logs\Brand_Discovery.log`; full field-level
evidence remains at `output/link_results.json`. After a successful live gate,
`[REPORT]` prints its verified JSON path **after** the STAGES result. No source
ZIP is generated. On a partial fetch, case lines remain visible, but the live
stage **FAILS** and only the error `[LOG]` path is printed; a
`PATCH_DELIVERY_PASS` must not be interpreted as `FIX_PASS`.
A previous GitHub homepage attempt exceeded the old 512 KiB HTML cap.
The current HTML response budget is 2 MiB (checked against both Content-Length
and actual bytes read); robots remain at 64 KiB and raster images at 2 MiB.
An HTML response exceeding 2 MiB still fails safely with
`WEB_RESPONSE_TOO_LARGE`, retaining other case results. The exact live GitHub
response size on Windows remains to be rechecked.

The model is still **research-only**. `BIRResearch=MATCHED` in a case log is a
raw CatBoost research decision, never verified website identity or calibrated
accuracy. `LiveURLs` now opts into `--bir-visual`: a Playwright Chromium browser
renders **only the previously verified HTML** at 1280x720, with JavaScript and
all external browser requests disabled. This is an *isolated HTML rendering*,
NOT an exact screenshot of the live website (external CSS, images, fonts and
script-generated content are absent). The code tries Tesseract OCR on that
screenshot; if Chromium/Tesseract is missing it reports `BIRVisualError` or
`BIROCRError` and may use the original logo-only research fallback. A fetch
PASS is NOT a visual/model-parity PASS. The CLI logs `BIRScreenshot`, `BIROCR`,
`BIRDino` for every case and the aggregate counts in `[LIVE_SUMMARY]`.

On Windows, for visual capture install the Python `playwright` and
`pytesseract` packages in the same environment used by `run.ps1`, and install
the Playwright-managed Chromium with `python -m playwright install chromium`.
Install the Tesseract OCR engine separately and make `tesseract.exe` available
on PATH. No installation occurs as part of the project runner. The one-URL CLI
can opt into this capture with `--bir-review-dir <frozen-package> --bir-visual`.

DINOv2 is optional because **its encoder weights are not in the training ZIP**.
If the user places a trusted local `facebook/dinov2-small` snapshot in
`models/dinov2-small/` with `encoder_manifest.json` (ID, exact pinned revision,
and three real SHA-256 hashes as described below), `LiveURLs` passes
`--bir-dinov2-dir` automatically. The existing loader checks all bytes and
uses `local_files_only=True`; otherwise case logs show
`BIRDino=NOT_CONFIGURED`. The original BIR feature preprocessing is reused,
but its research-only policy remains in force. View real runtime results, not
merely a test count.

## Optional ONNX classifier recognition (requires an actual ONNX export)

The original BIR Review (3) uses **CatBoost**, not ONNX; the frozen
CatBoost files are now present in the extracted training folder. An ONNX BIR
export and collaborator Logo Model weights are **not** included. No weights are automatically downloaded. By default
`recognition.status` stays `UNAVAILABLE`. Inference is available only after a
trusted trained model is exported to ONNX with the *actual* preprocessing and
BKB label ordering verified by the model owner. If you have the exported ONNX
model, install `onnxruntime`, `numpy` and `Pillow` into the Python environment
before enabling inference (not necessary to run offline `Default` tests).

Each model directory contains `model.onnx` and a UTF-8 `manifest.json`:

```json
{
  "format": "BRAND_ONNX_CLASSIFIER_V1",
  "model_sha256": "<actual 64-character lowercase SHA-256 of model.onnx>",
  "brand_ids": ["lookup:Q5197142", "<another actual BKB brand ID>"],
  "image_size": [224, 224],
  "mean": [0.485, 0.456, 0.406],
  "std": [0.229, 0.224, 0.225]
}
```

The values are examples, **not** BIR settings. The required ONNX interface is
one float32 NCHW `[1,3,height,width]` RGB tensor and one float32 logits
`[1,num_brands]` tensor; `brand_ids` must correspond exactly to output class
indices and the BKB. Without a separately evaluated calibration, the model
reports `UNKNOWN` plus a candidate hint rather than a model-level match.
Optional calibration from a real test report is:
`"calibration": {"reference": "<evaluation ID>", "min_probability": 0.95, "min_margin": 0.25}`.
These threshold values are **illustrative only** and must not be assumed valid.
`recognition.MATCHED` is a model claim, not website ownership or permission to
update the BKB; all output retains `handoff.ready_for_staging=false`.

After installing a trusted local export, the following optional CLI flags opt
into real inference:

```powershell
$env:PYTHONPATH='D:\Code\Semeter_7\PBL6\Brand_Discovery\src'; python -m brand_discovery 'https://www.cvent.com/' --bir-model-dir 'D:\Code\Semeter_7\PBL6\Brand_Discovery\models\BIR' --logo-model-dir 'D:\Code\Semeter_7\PBL6\Brand_Discovery\models\LOGO' --output 'output/model_result.json'
```

Both model flags are optional and individually selectable. The remote logo URL
is always untrusted and restricted to a public HTTPS destination, robots.txt,
a same-host/www redirect chain and a 2 MiB raster PNG/JPEG/WebP response. Only
one image is passed to the optional local CPU models and it is never saved.
Neither a correct test double nor a reported model score proves actual BIR
checkpoint parity, brand ownership or calibrated recognition quality.

## BIR Review (3): original frozen CatBoost models (research diagnostics)

The extracted `BIR_Training_Review (3)/` folder contains the **original**
ranker (`results/bir_zip_open_model.cbm`), open-set decision classifier
(`results/bir_zip_open_decision_model.cbm`), BKB brand library, classic logo
index, DINOv2 reference index, policy, feature schema and corresponding Python
feature builders. This is a different format and algorithm from the optional
ONNX classifier. Install `catboost`, `numpy` and `Pillow` in your Python
environment before enabling it. None are needed for the ordinary URL-only
CLI or offline safety tests; the adapter does not install packages itself.

Opt in with `--bir-review-dir 'D:\Code\Semeter_7\PBL6\Brand_Discovery\BIR_Training_Review (3)'`.
The existing `--bir-model-dir` option is **only** for a separately exported
ONNX BIR classifier; do not use both options at once. You may independently
configure `--logo-model-dir` for the collaborator's ONNX model.

Example single-URL research run (set `PYTHONPATH` as shown above):

```powershell
python -m brand_discovery 'https://www.cvent.com/' --bir-review-dir 'D:\Code\Semeter_7\PBL6\Brand_Discovery\BIR_Training_Review (3)' --output output/bir_research.json
```

The adapter first verifies the **pinned package manifest and all its member
hashes**, checks that the BKB identity and relations CSV bytes match the
training snapshot, loads the original training feature-builder modules, then
runs **both** frozen CatBoost models. The BIR feature-builder's brand library
is a training feature reference; `Input_BIR/BKB/brands_summary.csv` remains the
actual application's independent BKB lookup. The website-advertised raster
logo is used only as a bounded research proxy for the *full-page screenshot*
that the BIR training pipeline originally saw. OCR and page-layout pixels
are not present in this URL-only slice. Without additional setup, DINOv2
scores also remain absent; the supplied reference NPZ is **not** the DINOv2
encoder weights.

Therefore `models[].research_decision`,
`models[].research_probability_not_validated_for_url`, `brand_id_hint` and
`top_candidates` are **diagnostics only**. Even if a CatBoost decision is
`MATCHED`, the effective `models[].status` and `recognition.status` remain
`UNKNOWN` and `handoff.ready_for_staging` stays false. They do not override
BKB lookup or establish website ownership. The frozen policy explicitly says
`RESEARCH_ONLY_FIXED_DATASET` / `release_ready=false`.

Optional full DINOv2 encoder loading can be enabled by `--bir-dinov2-dir`
pointing at a local, trusted `facebook/dinov2-small` snapshot at the **exact**
revision `ed25f3a31f01632728cabb09d1542f84ab7b0056` required by the
original BIR code. This snapshot is NOT in the training ZIP. The folder must
contain `config.json`, `preprocessor_config.json`, `model.safetensors`, plus
`encoder_manifest.json` declaring that ID/revision and the three actual
lowercase SHA-256 values. Example manifest shape (placeholders are not
working checksums):

```json
{
  "model_id": "facebook/dinov2-small",
  "revision": "ed25f3a31f01632728cabb09d1542f84ab7b0056",
  "sha256": {
    "config.json": "<actual SHA-256>",
    "preprocessor_config.json": "<actual SHA-256>",
    "model.safetensors": "<actual SHA-256>"
  }
}
```

The optional encoder requires `torch`, `transformers` and `safetensors`. The
loader is explicitly `local_files_only=True`, CPU-only and
`trust_remote_code=False`; it does not silently access the Hugging Face Hub.
Even with DINOv2 present, a website logo is **not** a screenshot, so the result
remains non-production. Independent brand identity verification, realistic
screenshot/OCR input parity, calibration transfer and a blind evaluation are
still needed before enabling model-level `MATCHED` in this application.

### Explicit DINOv2 embedding preparation, retrieval and repeat-cache

The existing BIR research package already supplies a **read-only** DINOv2
reference index: 14,708 reference vectors cover 7,186 of the 9,533 BKB IDs.
No new vector database and no BKB writes are introduced. The other brands
remain eligible through the existing textual/classic-logo candidate path.
The reference index uses cosine similarity on normalized 384-component
vectors, with at most 50 neural candidates fused into BIR's original Top-50
feature builder. CatBoost's frozen 31/23-feature interfaces are unchanged.

An operator must **explicitly** prepare the public pretrained encoder once.
The operation downloads exactly `config.json`, `preprocessor_config.json` and
`model.safetensors` from Hugging Face at the frozen BIR revision above, checks
the configuration, and writes the local SHA-256 manifest to
`models/dinov2-small/`. It never uploads website data or BKB data. The normal
URL CLI, `run.ps1` and Required tests **never** download model weights.
Install the optional packages in the Python environment used by `run.ps1`:

```powershell
python -m pip install huggingface_hub transformers torch safetensors
$env:PYTHONPATH='D:\Code\Semeter_7\PBL6\Brand_Discovery\src'; python -m brand_discovery --prepare-bir-dinov2
```

If the folder already has a valid manifest and unchanged files, preparation
prints `ALREADY_PREPARED` without redownloading. If a directory exists but
is invalid, preparation fails; it never overwrites user-managed weights.
The installer needs Internet once; inference uses `local_files_only=True`.
The model files are intentionally excluded from the source patch and Git.

Now run the canonical project runner (it automatically opts into local DINOv2
only when `encoder_manifest.json` is present):

```powershell
& 'D:\Code\Semeter_7\PBL6\Brand_Discovery\scripts\run.ps1' -Profile 'LiveURLs'
```

For every fetched website, JSON `recognition.models[].embedding_retrieval`
records the exact reference coverage, Top-5 neural cosine candidates, and
per-URL `cache_hits`, `cache_misses` and `feature_build_ms`. The console prints
`BIRVectorTop1`, `BIRVectorCosine`, `BIRCacheHits` and `BIRCacheMisses` alongside
BKB/model results when DINOv2 is active. A configured DINOv2 batch also emits
`[LIVE_DINO_GATE]` and exits nonzero if a fetched URL has no real neural
retrieval evidence; HTML fetch PASS cannot mask failed embedding inference. Normalized vectors, but **not** raw
screenshots or logos, are cached only under `output/embedding_cache/` with a
key derived from image pixels, model/processor hashes, frozen BIR package and
preprocessing version. Invalid or redirected cache entries fail closed. A
repeat run can reuse embeddings for identical image regions; new images must
still run the encoder. Cache entries are **research artifacts only**, never
new BKB identities, verified brand evidence or staged records.

Actual embedding accuracy and speedup on Windows are **NOT_VERIFIED** until a
trusted local encoder is prepared and repeated live cases are compared. The
existing screenshot remains an offline, external-assets-blocked HTML render,
not a pixel-equivalent live screenshot, and `research_only` remains mandatory.

### Runtime profiling and DINOv2 reference collision diagnostics

`LiveURLs` prints `[LIVE_CASE]` including `CaseMs`, `BIRRenderMs`,
`BIROcrMs`, `BIRModelMs`, `BIRFeatureMs` and `BIREncoderMs` when available.
It prints one `[LIVE_TIMING]` containing Python-side `ModelSetupMs` (catalog
and local checkpoint loading), `BatchCasesMs` (all URL cases) and
`TotalCliBeforeWriteMs`. The canonical runner also logs
`[LIVE_PROCESS_TIMING] PythonWallMs` for its child process. The outer
PowerShell stopwatch includes **offline Required tests**, PowerShell startup,
model setup, network and processing: it is not a single-URL latency metric.

Each successful website JSON result has `timings_ms` for HTML fetch, extraction,
BKB lookup, recognition and total case. `recognition.timings_ms` divides logo
fetch, offline render, OCR and model execution. BIR model results have their own
feature build / CatBoost rank / decision timings. DINO diagnostics include
`encoder_ms` (actual local neural inference), `cache_io_ms` and
`dino_query_ms_including_encoder` (region proposal, encoding, cosine Top-K);
`dino_query_overhead_ms` excludes measured encode/cache I/O, but is **not**
a pure matrix-multiplication benchmark. All measurements use a monotonic
nanosecond counter and report observed wall time, not CPU time. Compare several
cold/warm runs under the same conditions before claiming a speedup.

`embedding_retrieval.reference_collisions` reports exact byte-identical BIR
reference vectors assigned to **different** Brand IDs. The frozen source has
such collisions; `quality_status=SUSPECT_NEAR_UNIT_MULTIBRAND_PLATEAU` warns
when at least three distinct Top-K brand results have near-unit cosine. No
vectors are deleted, no scores are reweighted, and no model decision is
accepted or rejected based on that warning. Cosine 1.0 is **not** a calibrated
probability of brand ownership.

On a browser failure, `visual_capture.render_error` is a bounded diagnostic
such as `BIR_RENDER_BROWSER_LAUNCH_FAILED`, `BIR_RENDER_HTML_SET_CONTENT_TIMEOUT`
or `BIR_RENDER_SCREENSHOT_FAILED` instead of the earlier generic error. A
transient Chromium startup timeout/early close is retried at most once; page
rendering failures are not retried. Error details, remote page text and raw
images are not saved to the canonical log. Screenshot output still comes from
isolated offline HTML and may differ from the live website. Without a complete
live Windows run, improved reliability and latency are **NOT_VERIFIED**.

BKB data, CatBoost/DINOv2 weights and reference index remain frozen read-only;
research predictions never establish website ownership or permit staging.

### Automatic online search after a real BIR UNKNOWN (2026-11-19)

With a configured BIR (`--bir-review-dir` or `--bir-model-dir`), the CLI now
performs **evidence-only Internet lookup automatically** when BIR returns
`UNKNOWN`. It does **not** trigger merely because the effective product
`recognition.status` is `UNKNOWN`: CatBoost research `MATCHED` is always
unverified at the product layer and must **not** cause repeated search.
If BIR cannot run for lack of a usable image, it also uses this bounded lookup
fallback. `--no-unknown-search` explicitly disables it when network access is
not desired. An ordinary URL run without BIR remains unchanged.

The default provider is the official **Wikidata Action API**: at most two
name/hostname queries (five hits each), then at most six **property-scoped**
`wbgetclaims(entity=QID, property=P856)` requests. It no longer downloads all
claims using `wbgetentities`, which caused `WEB_RESPONSE_TOO_LARGE` on real
Mozilla/Python results. Optional **Brave Search API** is called only when no
Wikidata P856 hostname claim matches the submitted URL and the operator has
explicitly supplied `BRAVE_SEARCH_API_KEY`. The Brave query uses the brand
name without the submitted hostname to avoid bias towards an impersonator. No Google-results
scraping, secret in command arguments, arbitrary result URL fetching,
automated model download or BKB writes occur. The HTTP client is fixed to
two HTTPS API endpoints, validates public DNS and TLS, rejects redirects,
limits requests and JSON bytes, and reports API/rate-limit failures as
`PARTIAL` (some evidence retrieved) or `NOT_VERIFIED` (no provider success),
never as an unqualified complete lookup.

Wikimedia expects a descriptive user agent with real operator contact
information. Set `BRAND_DISCOVERY_CONTACT` in the environment to an operator-
controlled email or public project URL **before the live run**. If omitted,
the Wikidata client conservatively spaces requests by at least 6.2 seconds
(about 10/minute); a configured contact uses 0.75 seconds between requests.
On HTTP 429/503 the HTTPS fetcher honors `Retry-After` (or waits at least
5 seconds without the header), retries at most once when the wait is <=12s,
and stops further Wikidata requests within a longer cooldown. An exhausted
cooldown remains `PARTIAL`/`NOT_VERIFIED` and blocks LiveURLs PASS.
The P856-only response cache is stored under `output/wikidata_p856_cache/`
with 24-hour expiry and QID-only filenames; it never writes frozen BKB or
proves ownership. The cache reduces repeated detail requests, not entity
searches, and stale/corrupt entries are re-fetched.
The optional Brave key is an account secret and must not be committed or
included in logs or shared in chat. Neither environment variable is stored
in generated output.

Every fetched case has an `online_search` record with `status`, queried terms,
provider statuses/errors (including per-QID P856 failures), Wikidata QIDs,
source URLs, claimed official websites, exact hostname comparison, and
optional Brave hits. `domain_evidence.status=WIKIDATA_P856_CLAIM_ONLY` is
NOT ownership verification. `SEARCH_LISTING_ONLY_UNVERIFIED` marks Brave
results even when a top result has the same hostname as the inspected URL. A domain match
in a third-party Wikidata claim is **not** verified ownership or permission to
change BKB. For BKB `NOT_FOUND`, the same evidence is attached to the
provisional discovery profile, while `brand_id` remains null and
`ready_for_staging` remains false. Search results do not create BKB entries.

`LiveURLs` emits `Search`, `SearchEntities`, `SearchWeb`, `SearchDetails`,
`SearchP856CacheHits`, `SearchFallback`, `SearchMs`, bounded `SearchError`,
and `SearchRetryAfterSec` when an API returns a rate-limit wait. These fields
are shown in each `[LIVE_CASE]`,
plus a `[LIVE_SEARCH_SUMMARY]` with `Searched`, `Partial` and `NotVerified`.
The JSON contains `online_search_summary`. The live stage fails for both
`PARTIAL` and `NOT_VERIFIED` lookup, even if HTML fetch succeeded; previously
a Wikidata search could have hidden a failed all-claims details request. The offline `Default` suite uses only
mocked provider responses, never network or paid API calls. Real API success
and result quality on Windows are **NOT_VERIFIED** until the operator runs the
existing canonical `scripts/run.ps1 -Profile LiveURLs` or the single apply
command with `-RunProfile LiveURLs`.

### Advisory entity resolution for Wikidata search

When BIR research returns `UNKNOWN`, the `online_search.entity_resolution`
report now distinguishes an exact site path from a different resource under
the same hostname. `primary_entity_qid` is an **unverified candidate**, not a
verified brand or a substitute for the BKB ID. The console reports
`SearchResolution`, `SearchPrimaryQid`, `SearchPrimaryRole`, and
`SearchPrimaryPath`; JSON includes the full ranking and local, read-only BKB
relation hints. No extra Wikidata requests are made for this resolver.
`BRAVE_SEARCH_API_KEY` remains optional. BKB/model weights and staging rules
remain unchanged.

### Operator review queue: no automatic BKB update

Every successful URL inspection with a final BKB `NOT_FOUND` and a provisional
`candidate_profile` records an **unverified candidate** in
`output/pending_brand_reviews.json`. The file is cumulative, deduplicated by
website hostname, and has stable `review-...` IDs. The search QID, official-URL
claims, page checksum, BKB snapshot checksum and warnings are evidence **hints**
only. `POSSIBLE_EXISTING` candidates such as Mozilla Corporation are **not**
automatically added to the new-brand queue. Fetch failures do not create rows.

The live terminal includes `ReviewCandidateId` for an unmatched case and a
`[REVIEW_QUEUE] Pending=... | Added=... | Approved=... | Rejected=... |
BKBUpdated=false` summary. Inspect or decide on entries **without fetching URLs
or loading a model**:

```powershell
$env:PYTHONPATH='D:\Code\Semeter_7\PBL6\Brand_Discovery\src'; python -m brand_discovery --list-reviews
$env:PYTHONPATH='D:\Code\Semeter_7\PBL6\Brand_Discovery\src'; python -m brand_discovery --review-id review-REPLACE_WITH_ID --review-decision approve --review-note 'Reviewed; independent verification required'
$env:PYTHONPATH='D:\Code\Semeter_7\PBL6\Brand_Discovery\src'; python -m brand_discovery --review-id review-REPLACE_WITH_ID --review-decision reject --review-note 'Wrong or duplicate entity'
```

Replace the example ID with the exact ID in `--list-reviews`. Approval records
`APPROVED_FOR_FURTHER_VERIFICATION` only; rejection records
`REJECTED_BY_OPERATOR`. **Neither action is proof of official domain ownership,
sets `ready_for_staging`, calls the separately owned Auto BKB Update component,
or changes any BKB CSV, model, or activation snapshot.** Repeated crawls do not
undo a human decision. A local CLI decision is an unauthenticated operator
assertion; a future authenticated reviewer/receiver is required before it can
be treated as authorization to publish. A corrupt, oversized or redirected
queue fails closed. The queue is derived data under `output/`, not a new brand
knowledge base and not an automatically approved list.

### Local review dashboard (manual decisions only)

`LiveURLs` never opens a browser automatically. When `[REVIEW_QUEUE]` shows
pending candidates, the operator can open a **local-only** review screen:

```powershell
$env:PYTHONPATH='D:\Code\Semeter_7\PBL6\Brand_Discovery\src'; python -m brand_discovery --review-ui
```

The CLI prints a loopback URL and attempts to open the default browser. Open
the printed URL yourself if the browser does not open. Keep PowerShell running
while using the dashboard; press `Ctrl+C` to stop it. There are no extra Python
dependencies, no internet requests, and no inbound network listener outside
`127.0.0.1`. The screen lists all pending/decided candidates and exposes name,
website, description, Wikidata QID/P856 claims, warnings and provenance. A
required note accompanies each explicit **Approve for further verification**
or **Reject candidate** action. Decisions use exactly the existing
`PendingBrandReviews.decide()` operation, are saved in
`output/pending_brand_reviews.json`, and cannot be overwritten by re-crawling.

The dashboard is a **single-user local tool**, not an authenticated approval
service. It uses an ephemeral browser-session token, CSRF checks and no
external web assets; only the operator with local access and the printed URL
should use it. Approval is not identity verification, staging, an activated
Brand ID, or publication. The frozen BKB and checkpoints are never written.
For shared/multi-user operation, implement separate authenticated review and
audit before enabling any publication workflow.

### Manual BKB change request: preview and export, never automatic publication

The Review UI is still launched with `python -m brand_discovery --review-ui`.
After a candidate has been explicitly **approved for further verification**,
the selected card displays an optional **Prepare a manual BKB change request**
form. This is an offline, localhost-only operator action:

1. Edit proposed name, entity kind, claimed HTTPS website, Wikidata QID, aliases,
   optional HTTPS logo URL and justification. These are *operator claims*, not
   independently verified facts. A programming language is not automatically
   eligible for a brand entry.
2. Choose **Propose a new brand** or **Propose a link to an existing BKB brand**.
   A link must reference a Brand ID present in `Input_BIR/BKB/brands_summary.csv`;
   a new-brand request is rejected if its QID already identifies an existing
   BKB entry. Name/hostname collisions are shown as possible duplicates only.
3. Select the explicit unverified-data acknowledgment, then **Preview change**.
   The server rechecks the original review decision, current BKB checksum,
   selected Brand ID, content bounds and URL shape; preview does not write a file.
4. **Confirm and export draft (no BKB update)** produces exactly one
   `output/bkb_change_requests/review-<id>.json` per candidate. It includes
   source evidence, operator proposal, duplicate hints and a stable SHA-256
   preview fingerprint. A repeated identical export is idempotent; changed
   proposals cannot silently overwrite an existing export. An outdated preview
   or changed BKB snapshot is rejected.

**Important:** The export is explicitly `DRAFT_PENDING_INDEPENDENT_VERIFICATION`:
`identity_verified=false`, `ready_for_staging=false`,
`publication_authorized=false`, `receiver_integrated=false`, and
`bkb_mutated=false`. The separately owned Auto BKB Update code and its
authenticated receiver contract are not provided here. Therefore **no Publish
button is enabled**, no brand ID is allocated, no logo is copied to BKB, and
no CSV/manifest/model/snapshot is changed. The operator must separately verify
identity, review duplicates, and connect the real updater to validate, stage,
version and activate a BKB snapshot. Do not send these draft files directly to
an unreviewed importer or treat them as approval authority.

The local browser session is not an authenticated reviewer identity. Use the
screen only on the operator's own machine. Normal `LiveURLs` runs continue to
collect candidates, preserve previous decisions and never create BKB handoff
requests implicitly.

### Visual evidence in the local Review UI (candidate-only)

The existing `LiveURLs` run now retains the **already fetched** image used by
BIR (which can be an Open Graph image or favicon, not necessarily a brand logo)
and its **isolated HTML screenshot**, but **only** for candidates whose final
BKB postcheck remains `NOT_FOUND` and whose discovery profile enters the
human-review queue. Files are stored beneath
`output/review_assets/<review-id>/` as inspected/re-encoded PNG and JPEG
raster evidence. Each queue entry references the assets by SHA-256 and
provenance; the original website HTML, image URLs and screenshots are **not**
considered official brand data. The queue's status and operator decisions are
unchanged, and existing BKB brand candidates generate no review images.

Launch the UI as before:

```powershell
$env:PYTHONPATH='D:\Code\Semeter_7\PBL6\Brand_Discovery\src'; python -m brand_discovery --review-ui
```

The selected candidate now shows a brand-name hint, entity type hint, logo/OG
image, HTML-only screenshot, sources and extra image URL hints. All visible
images are re-encoded to allowed raster formats and fetched **only from the
local authenticated loopback UI**; the browser never pulls an image URL from
an untrusted target website. Images are checked by SHA-256 when served. A
missing image displays an explicit placeholder rather than an invented logo.
Existing queue entries cannot recover discarded image bytes from old JSON
reports; run `LiveURLs` once again to populate visual evidence for still-pending
candidates. An offline HTML render can differ considerably from the live site.

The manual request preview/export may include local review-asset references as
**unverified provenance**. It does not package them for an updater, create a
new BKB logo, verify ownership, allocate a Brand ID or publish to BKB. No
network-accessible UI, external image fetch, or BKB mutation was added.
