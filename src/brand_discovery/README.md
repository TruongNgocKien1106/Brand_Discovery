# Website inspection module

`__main__.py` supports one HTTPS URL, or `--links link.txt` for an explicit
bounded multi-URL smoke run. Neither mode updates BKB. Use Python 3.10+ with
`PYTHONPATH` pointing to project `src`.

- `catalog.py` loads a read-only BKB snapshot and returns candidate IDs only.
- `web.py` owns network safety, TLS, robots and bounded page fetching.
- `inspection.py` parses one page's metadata and bounded Organization/Brand
  JSON-LD without fetching linked resources. Claims remain untrusted.
- `recognition.py` validates opt-in local ONNX model manifests and compares
  BIR/Logo predictions without mixing scores or claiming website ownership.
- `pipeline.py` applies model hints conservatively and builds a provisional
  source-attributed candidate profile only when the BKB lookup is `NOT_FOUND`.

`POSSIBLE_EXISTING` is not verified ownership. `NOT_FOUND` is not a verified new
brand. Every report has `handoff.ready_for_staging=false` until independent
verification and authorized staging exist. Optional ONNX adapters still need
actual BIR/Logo checkpoint validation. Read root `README.md`
for the current commands, smoke links and error semantics.

`__main__.py --case-log` is restricted to `--links` together with `--output`.
It emits a sanitized `[LIVE_CASE]` line as each URL completes and one
`[LIVE_SUMMARY]`; the full report is still JSON. The canonical
`run.ps1 -Profile LiveURLs` consumes these records after all Required offline
tests pass and stores them in the single `D:\AI_Logs\Brand_Discovery.log`.
Failures remain `NOT_VERIFIED` without deleting successful case evidence or
promoting research predictions to identity verification.

`online_search.py` is the bounded fixed-endpoint search adapter. When an actual
BIR decision is `UNKNOWN`, it queries Wikidata and optionally the Brave Search
API (only with `BRAVE_SEARCH_API_KEY` set). It never follows search results,
updates BKB, trusts page claims as official ownership or marks staging ready.
The CLI enables this fallback automatically when BIR is configured; use
`--no-unknown-search` to opt out. Failed API requests have their own
`online_search.status=NOT_VERIFIED`, with provider errors recorded separately.
