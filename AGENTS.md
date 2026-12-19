# Brand_Discovery - Project Entry Point

The verified `Coding_Rule.zip` root `MASTER_WORKFLOW.md` and same-pack task
contracts govern this project. Do not treat either Coding_Rule or the older BIR
repository as the target. The active project is
`D:\Code\Semeter_7\PBL6\Brand_Discovery`.

## Ownership and source order

1. `docs/CURRENT_STATE.md` - current verified progress and next step.
2. `docs/PROJECT_OVERVIEW.md` - user-approved intent (Vietnamese).
3. `docs/ARCHITECTURE.md` - design and owner boundaries (Vietnamese).
4. `tests/USE_CASES.md` - approved MVP direction and atomic scenarios (Vietnamese).
5. `docs/VERIFICATION.md` - actual Required gates and limits.
6. `docs/PROJECT_DISCOVERY.md` - decisions and deferred integrations.

## Active scope

The first approved implementation slice accepts a public HTTPS website URL,
reads `Input_BIR/BKB/brands_summary.csv` without modification, fetches at most
one webpage plus robots.txt, extracts bounded *untrusted* metadata/logo URL
hints and reports conservative BKB candidates. It does NOT perform a verified
brand merge, infer official domains from names, refit deployed BIR, or stage a candidate.
The approved ReviewEvaluation profile trains a separate text-only BIR using
five held-out outer group folds with a fixed ranking-only recipe and publishes
a new immutable research bundle in models/bir_text_ranker only after complete
validation. No inner fit, decision classifier or open-set thresholds. Preserve
models/bir, any earlier models/bir_text bundle, the archive and BKB. No DINO,
visual embeddings or logo similarity enter the new model; OCR text is allowed.
Until the new bundle exists, live recognition uses the original pinned BIR.
Ranking evidence is not a membership classifier or verified identity.
For a valid text rank without unique precheck corroboration, a complete,
unambiguous, name-supported Wikidata P856/QID lookup can establish a provisional
BKB label using the actual frozen catalog. Outside-BKB ranked observations need
complete discovery, HTML hash and captured screenshot/OCR without errors before
explicit manual review. Never infer membership from rank scores or write BKB.
The pinned local BIR inference package is integrated for live URL and batch
review. Both use the same post-BIR BKB classification; metadata-only samples
are not inference evidence. The separate logo-model integration remains deferred.

`Input_BIR/` and the original `BIR_Training_Review (3).zip` remain strictly
read-only. The runner provisions the verified inference subset in `models/bir/`
from the local ZIP only when absent; subsequent runs use that directory alone.
The installed model and original manifest remain read-only inference inputs.
Do not infer valid image bytes from CSV file references. The separately owned
Auto BKB Update controls staging, activation, versioning and rollback.

## Workflow

Three canonical PowerShell entrypoints only: `scripts/apply_fix.ps1`,
`scripts/run.ps1`, `scripts/collect_context.ps1`. The runner executes genuine
offline Required tests and fails closed on missing Python or failures; this
is NOT evidence of live network, Windows or integrated model readiness.
The local collector defaults to Focused and permanently prunes bulky image,
per-brand JSON and historical labeled-sample branches. Only the global
collector engine packages context; do not introduce another collector.

No automatic commit, tag, GitHub mutation, destructive rewrite or BKB publish.
