"""CLI: inspect one HTTPS URL or a bounded link.txt smoke-test list."""

from __future__ import annotations

import argparse
import json
import unicodedata
import sys
from pathlib import Path

from .catalog import BrandCatalog
from .pipeline import inspect_website
from .recognition import ModelError, OnnxBrandModel
from .bir_research import BirResearchModel
from .model_setup import prepare_local_encoder
from .web import PublicHttpsFetcher, WebFetchError, WebSafetyError, validate_https_url
from .metrics import start_ns, elapsed_ms
from .review_queue import PendingBrandReviews, _candidate
from .review_assets import ReviewEvidenceBuffer

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_MAX_LINKS = 10
_MAX_LINK_FILE_BYTES = 8192


def safe_output_path(candidate: Path, project_root: Path) -> Path:
    """Keep generated reports inside project/output, never in frozen Input_BIR."""
    project_root = project_root.resolve()
    expected_root = project_root / "output"
    allowed_root = expected_root.resolve()
    if expected_root.is_symlink() or allowed_root != expected_root:
        raise ValueError("OUTPUT_PATH_OUTSIDE_PROJECT_OUTPUT_DENIED")
    path = (candidate if candidate.is_absolute() else project_root / candidate).resolve()
    if path == allowed_root or not path.is_relative_to(allowed_root):
        raise ValueError("OUTPUT_PATH_OUTSIDE_PROJECT_OUTPUT_DENIED")
    return path


def read_link_file(candidate: Path, project_root: Path) -> list[str]:
    """Validate the entire bounded batch before making any network request."""
    path = (candidate if candidate.is_absolute() else project_root / candidate).resolve()
    if not path.is_relative_to(project_root.resolve()):
        raise ValueError("LINKS_PATH_OUTSIDE_PROJECT_DENIED")
    with path.open("rb") as stream:
        payload = stream.read(_MAX_LINK_FILE_BYTES + 1)
    if len(payload) > _MAX_LINK_FILE_BYTES:
        raise ValueError("LINKS_FILE_TOO_LARGE")
    try:
        lines = payload.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError as exc:
        raise ValueError("LINKS_FILE_NOT_UTF8") from exc
    urls: list[str] = []
    for number, raw in enumerate(lines, start=1):
        value = raw.strip()
        if not value or value.startswith("#"):
            continue
        try:
            url = validate_https_url(value)
        except WebSafetyError as exc:
            raise ValueError(f"LINKS_INVALID_URL_LINE_{number}: {exc}") from exc
        if url in urls:
            continue
        urls.append(url)
        if len(urls) > _MAX_LINKS:
            raise ValueError("LINKS_TOO_MANY_URLS")
    if not urls:
        raise ValueError("LINKS_EMPTY")
    return urls


def _log_value(value: object, maximum: int = 160) -> str:
    """Keep untrusted page claims from forging new lines in the canonical log."""
    string = str(value) if value is not None else "-"
    clean = "".join(" " if c == "|" or unicodedata.category(c)[0] == "C"
                    or unicodedata.category(c) in {"Zl", "Zp"} else c for c in string)
    return clean.strip()[:maximum] or "-"


def format_live_case(index: int, total: int, entry: dict) -> str:
    """One auditable outcome per URL, with BKB and model evidence kept separate."""
    base = f"[LIVE_CASE] Case={index}/{total} | URL={_log_value(entry.get('url'))}"
    if entry.get("status") != "FETCHED":
        # Safe BKB hostname precheck is still available after an HTML fetch error.
        precheck = entry.get("precheck_before_fetch", {})
        candidates = precheck.get("candidates", [])
        candidate = candidates[0] if candidates else {}
        return (f"{base} | Fetch=NOT_VERIFIED"
                f" | BKB={_log_value(precheck.get('status'))}"
                f" | BKBBrand={_log_value(candidate.get('name'))}"
                f" | BKBBrandId={_log_value(candidate.get('brand_id'))}"
                f" | Recognition=NOT_RUN | Search=NOT_RUN_FETCH_FAILED"
                f" | Error={_log_value(entry.get('error'))}"
                f" | CaseMs={_log_value(entry.get('case_elapsed_ms'))}")
    result = entry["result"]
    precheck = result["precheck"]
    candidates = precheck.get("candidates", [])
    candidate = candidates[0] if candidates else {}
    recognition = result["recognition"]
    research = next((r for r in recognition.get("models", [])
                     if r.get("role") == "BIR" and r.get("research_only")), None)
    fields = [
        f"Fetch=FETCHED",
        f"BKB={_log_value(precheck.get('status'))}",
        f"BKBBrand={_log_value(candidate.get('name'))}",
        f"BKBBrandId={_log_value(candidate.get('brand_id'))}",
        f"Recognition={_log_value(recognition.get('status'))}",
        f"IdentityVerified={str(bool(recognition.get('identity_verified', False))).lower()}",
    ]
    case_ms = entry.get("case_elapsed_ms", result.get("timings_ms", {}).get("total_case_ms"))
    if case_ms is not None:
        fields.append(f"CaseMs={_log_value(case_ms)}")
    if research:
        fields.extend([
            f"BIRResearch={_log_value(research.get('research_decision'))}",
            f"BIRBrand={_log_value(research.get('brand_name_hint'))}",
            f"BIRBrandId={_log_value(research.get('brand_id_hint'))}",
            f"BIRInput={_log_value(research.get('feature_mode'))}",
            f"BIRScreenshot={str(bool(research.get('screenshot_used'))).lower()}",
            f"BIROCR={str(bool(research.get('ocr_used'))).lower()}",
            f"BIRDino={_log_value(research.get('dinov2_status', 'NOT_CONFIGURED'))}",
        ])
        times = research.get("timings_ms") or {}
        if times:
            fields.append(f"BIRModelMs={_log_value(times.get('total_model_ms'))}")
        retrieval = research.get("embedding_retrieval")
        if retrieval and retrieval.get("status") == "ACTIVE_LOCAL_REFERENCE":
            top = (retrieval.get("top_candidates") or [{}])[0]
            fields.extend([
                f"BIRVectorTop1={_log_value(top.get('brand_id'))}",
                f"BIRVectorCosine={_log_value(top.get('cosine_similarity'))}",
                f"BIRCacheHits={_log_value(retrieval.get('cache_hits'))}",
                f"BIRCacheMisses={_log_value(retrieval.get('cache_misses'))}",
                f"BIRVectorQuality={_log_value(retrieval.get('quality_status'))}",
                f"BIRFeatureMs={_log_value(retrieval.get('feature_build_ms'))}",
                f"BIREncoderMs={_log_value(retrieval.get('encoder_ms'))}",
            ])
    else:
        models = recognition.get("models", [])
        fields.append(f"Model={_log_value(models[0].get('status') if models else 'UNAVAILABLE')}")
    if not research and recognition.get("visual_error"):
        fields.append(f"BIRVisualError={_log_value(recognition['visual_error'])}")
    if research and research.get("screenshot_error"):
        fields.append(f"BIRVisualError={_log_value(research['screenshot_error'])}")
    if research and research.get("ocr_error"):
        fields.append(f"BIROCRError={_log_value(research['ocr_error'])}")
    visual = recognition.get("visual_capture") or {}
    if visual.get("render_ms") is not None:
        fields.append(f"BIRRenderMs={_log_value(visual['render_ms'])}")
    if visual.get("ocr_ms") is not None:
        fields.append(f"BIROcrMs={_log_value(visual['ocr_ms'])}")
    search = result.get("online_search") or {}
    if search:
        fields.extend([
            f"Search={_log_value(search.get('status'))}",
            f"SearchEntities={len(search.get('entities', []))}",
            f"SearchWeb={len(search.get('web_results', []))}",
            f"SearchDetails={_log_value((search.get('provider_status') or {}).get('wikidata_details'))}",
            f"SearchP856CacheHits={_log_value(search.get('p856_cache_hits'))}",
            f"SearchFallback={_log_value((search.get('provider_status') or {}).get('brave'))}",
            f"SearchMs={_log_value(search.get('total_ms'))}",
        ])
        if search.get("errors"):
            fields.append(f"SearchError={_log_value(search['errors'][0].get('error'))}")
            retry_after = search["errors"][0].get("retry_after_seconds")
            if retry_after is not None:
                fields.append(f"SearchRetryAfterSec={_log_value(retry_after)}")
        resolution = search.get("entity_resolution") or {}
        if resolution:
            fields.append(f"SearchResolution={_log_value(resolution.get('status'))}")
            if resolution.get("primary_entity_qid"):
                fields.extend([
                    f"SearchPrimaryQid={_log_value(resolution.get('primary_entity_qid'))}",
                    f"SearchPrimaryRole={_log_value(resolution.get('primary_entity_role_hint'))}",
                    f"SearchPrimaryPath={_log_value(resolution.get('primary_website_path_relation'))}",
                ])
        matching = next((entity for entity in search.get("entities", [])
                         if entity.get("official_domain_matches_input")), None)
        if matching:
            fields.append(f"SearchDomainQid={_log_value(matching.get('wikidata_id'))}")
    review_candidate = _candidate(result)
    if review_candidate:
        fields.append(f"ReviewCandidateId={_log_value(review_candidate['candidate_id'])}")
    fields.extend([
        f"Discovery={_log_value(result['discovery'].get('status'))}",
        f"Staging={str(bool(result['handoff'].get('ready_for_staging'))).lower()}",
    ])
    return base + " | " + " | ".join(fields)


def embedding_batch_counts(report: dict) -> tuple[int, int, int, int]:
    """Report actual local DINO work, never just presence of a manifest."""
    fetched, active, cache_hits, cache_misses = 0, 0, 0, 0
    for entry in report.get("entries", []):
        if entry.get("status") != "FETCHED":
            continue
        fetched += 1
        recognition = entry.get("result", {}).get("recognition", {})
        bir = next((m for m in recognition.get("models", [])
                    if m.get("role") == "BIR" and m.get("research_only")), {})
        retrieval = bir.get("embedding_retrieval") or {}
        if (bir.get("dinov2_status") == "ACTIVE_LOCAL_WEIGHTS" and
                retrieval.get("status") == "ACTIVE_LOCAL_REFERENCE"):
            active += 1
            cache_hits += int(retrieval.get("cache_hits", 0))
            cache_misses += int(retrieval.get("cache_misses", 0))
    return fetched, active, cache_hits, cache_misses


def inspect_link_batch(urls: list[str], *, catalog: BrandCatalog, fetcher, models=None,
                       unknown_search=None, on_case=None,
                       evidence_callback=None) -> tuple[dict, int]:
    """Isolate each public URL failure and report partial results truthfully."""
    entries: list[dict] = []
    success = 0
    for url in urls:
        case_start = start_ns()
        try:
            result = inspect_website(url, catalog=catalog, fetcher=fetcher, models=models,
                                     unknown_search=unknown_search,
                                     evidence_callback=evidence_callback)
        except (WebSafetyError, WebFetchError, ValueError, OSError) as exc:
            entries.append({"url": url, "status": "NOT_VERIFIED", "error": str(exc),
                            "precheck_before_fetch": catalog.precheck(url, [])})
        else:
            entries.append({"url": url, "status": "FETCHED", "result": result})
            success += 1
        entries[-1]["case_elapsed_ms"] = elapsed_ms(case_start)
        if on_case is not None:
            on_case(len(entries), len(urls), entries[-1])
    return ({
        "schema_version": "0.2.0",
        "batch_status": "FETCH_COMPLETE" if success == len(urls) else "PARTIAL_FETCH_NOT_VERIFIED",
        "summary": {"total": len(urls), "fetched": success, "not_verified": len(urls) - success},
        "entries": entries,
    }, 0 if success == len(urls) else 2)


def main(argv: list[str] | None = None) -> int:
    cli_start = start_ns()
    parser = argparse.ArgumentParser(description="Inspect public HTTPS websites against a read-only BKB snapshot")
    parser.add_argument("url", nargs="?", help="Single public HTTPS webpage URL")
    parser.add_argument("--links", type=Path, help="Optional link.txt for bounded sequential smoke test (max 10 URLs)")
    parser.add_argument("--case-log", action="store_true", help="With --links and --output, emit one safe live audit line per URL")
    parser.add_argument("--bkb", type=Path, default=Path("Input_BIR/BKB/brands_summary.csv"), help="Read-only BKB CSV")
    parser.add_argument("--output", type=Path, help="Optional JSON report under project/output")
    parser.add_argument("--bir-model-dir", type=Path, help="Local trusted BIR ONNX export (manifest.json and model.onnx)")
    parser.add_argument("--logo-model-dir", type=Path, help="Local trusted Logo Model ONNX export (manifest.json and model.onnx)")
    parser.add_argument("--bir-review-dir", type=Path, help="Pinned BIR CatBoost inference package (models/bir); not an ONNX model")
    parser.add_argument("--bir-dinov2-dir", type=Path, help="Optional local, checksum-manifested DINOv2-small safetensors; never auto-download")
    parser.add_argument("--prepare-bir-dinov2", action="store_true",
                        help="Explicitly download the pinned public DINOv2 weights to models/dinov2-small")
    parser.add_argument("--bir-visual", action="store_true",
                        help="Render verified HTML in an offline browser; attempt OCR, no remote browser requests")
    parser.add_argument("--no-unknown-search", action="store_true",
                        help="Disable automatic Wikidata lookup after BIR UNKNOWN (default: enabled with BIR)")
    parser.add_argument("--review-ui", action="store_true",
                        help="Open a loopback-only browser interface to review candidate brands")
    parser.add_argument("--review-samples", action="store_true",
                        help="Run BIR/BKB on 1000 public HTTPS samples and persist read-only evidence")
    parser.add_argument("--review-progress-records", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--list-reviews", action="store_true",
                        help="List pending brand candidates without network or BKB writes")
    parser.add_argument("--review-id", help="ID from pending_brand_reviews.json for explicit manual decision")
    parser.add_argument("--review-decision", choices=("approve", "reject"),
                        help="Record an operator decision in the queue only; never publish to BKB")
    parser.add_argument("--review-note", help="Required reason for manual review decision")
    args = parser.parse_args(argv)
    if args.review_progress_records and not args.review_samples:
        parser.error("--review-progress-records requires --review-samples")
    if args.review_samples:
        if (args.url is not None or args.links is not None or args.bir_model_dir or
                args.logo_model_dir or args.bir_review_dir or args.bir_dinov2_dir or
                args.bir_visual or args.prepare_bir_dinov2 or args.case_log or
                args.output or args.no_unknown_search or args.bkb != Path("Input_BIR/BKB/brands_summary.csv") or
                args.review_ui or args.list_reviews or args.review_id or
                args.review_decision or args.review_note):
            parser.error("--review-samples uses the configured local BIR pipeline; standalone operation")
        try:
            from .review_samples import collect_review_samples
            interactive = not args.review_progress_records and sys.stderr.isatty()
            def progress(index: int, total: int, url: str) -> None:
                if args.review_progress_records:
                    print(f"[REVIEW_PROGRESS] {index}/{total}", flush=True)
                elif interactive:
                    sys.stderr.write(f"\r[STAGE] REVIEW_SAMPLES {index}/{total}")
                    sys.stderr.flush()
            try:
                summary = collect_review_samples(_PROJECT_ROOT, on_progress=progress)
            finally:
                if interactive:
                    sys.stderr.write("\r" + " " * 60 + "\r")
                    sys.stderr.flush()
        except (OSError, ValueError) as exc:
            print(json.dumps({"status": "REVIEW_SAMPLES_NOT_VERIFIED", "error": str(exc)}), file=sys.stderr)
            return 2
        print(json.dumps({"status": ("COMPLETE" if summary["bir_no_verdict"] == 0
                                     else "PARTIAL_NOT_VERIFIED"), **summary}, ensure_ascii=False))
        return 0 if summary["bir_inferred"] else 2
    review_requested = (args.review_ui or args.list_reviews or args.review_id is not None
                        or args.review_decision is not None or args.review_note is not None)
    if review_requested:
        if (args.url is not None or args.links is not None or args.bir_model_dir or
                args.logo_model_dir or args.bir_review_dir or args.bir_dinov2_dir or
                args.bir_visual or args.prepare_bir_dinov2 or args.case_log or
                args.output or args.no_unknown_search or args.bkb != Path("Input_BIR/BKB/brands_summary.csv")):
            parser.error("Manual review is standalone; cannot combine with URL/model operations")
        if args.review_ui:
            if args.list_reviews or args.review_id or args.review_decision or args.review_note:
                parser.error("--review-ui cannot be combined with other review actions")
            from .ui.reviews import start_review_server
            try:
                start_review_server(_PROJECT_ROOT)
            except KeyboardInterrupt:
                return 0
            except (ValueError, OSError) as exc:
                print(json.dumps({"status": "REVIEW_UI_NOT_VERIFIED", "error": str(exc)}), file=sys.stderr)
                return 2
            return 0
        if args.list_reviews and (args.review_id or args.review_decision or args.review_note):
            parser.error("--list-reviews must be standalone")
        if not args.list_reviews and (not args.review_id or not args.review_decision or not args.review_note):
            parser.error("Manual decisions require --review-id, --review-decision and --review-note")
        try:
            queue = PendingBrandReviews(_PROJECT_ROOT)
            result = queue.pending() if args.list_reviews else queue.decide(
                args.review_id, args.review_decision, args.review_note)
        except (ValueError, OSError) as exc:
            print(json.dumps({"status": "REVIEW_NOT_VERIFIED", "error": str(exc)}), file=sys.stderr)
            return 2
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.prepare_bir_dinov2:
        if (args.url is not None or args.links is not None or args.bir_review_dir or
                args.bir_dinov2_dir or args.bir_model_dir or args.logo_model_dir or
                args.output or args.case_log or args.bir_visual or args.no_unknown_search):
            parser.error("--prepare-bir-dinov2 is a standalone operation")
        try:
            result = prepare_local_encoder(_PROJECT_ROOT)
        except (ModelError, OSError, ValueError) as exc:
            print(json.dumps({"status": "NOT_PREPARED", "error": str(exc)}), file=sys.stderr)
            return 2
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if (args.url is None) == (args.links is None):
        parser.error("Specify exactly one URL or --links, not both")
    if args.case_log and (args.links is None or args.output is None):
        parser.error("--case-log requires --links and --output")
    if args.bir_review_dir and args.bir_model_dir:
        parser.error("Specify either --bir-review-dir or --bir-model-dir, not both")
    if args.bir_dinov2_dir and not args.bir_review_dir:
        parser.error("--bir-dinov2-dir requires --bir-review-dir")
    if args.bir_visual and not args.bir_review_dir:
        parser.error("--bir-visual requires --bir-review-dir")
    try:
        setup_start = start_ns()
        urls = read_link_file(args.links, _PROJECT_ROOT) if args.links else None
        bkb_path = args.bkb if args.bkb.is_absolute() else _PROJECT_ROOT / args.bkb
        catalog = BrandCatalog(bkb_path)
        fetcher = PublicHttpsFetcher()
        models = []
        for role, directory in (("BIR", args.bir_model_dir), ("LOGO", args.logo_model_dir)):
            if directory is not None:
                models.append(OnnxBrandModel(directory, role=role, catalog=catalog))
        if args.bir_review_dir is not None:
            review_root = (args.bir_review_dir if args.bir_review_dir.is_absolute()
                           else _PROJECT_ROOT / args.bir_review_dir)
            encoder_root = (args.bir_dinov2_dir if args.bir_dinov2_dir is None
                            or args.bir_dinov2_dir.is_absolute()
                            else _PROJECT_ROOT / args.bir_dinov2_dir)
            models.append(BirResearchModel(review_root, catalog=catalog,
                                           relations_csv=_PROJECT_ROOT / "Input_BIR/BKB/brands.csv",
                                           dinov2_dir=encoder_root,
                                           visual_capture=args.bir_visual,
                                           project_root=_PROJECT_ROOT))
        # Automatic evidence-only lookup for an explicitly configured BIR.
        # Brave is opt-in via an operator-provided environment secret.
        unknown_search = None
        if (args.bir_review_dir or args.bir_model_dir) and not args.no_unknown_search:
            from .live_review import configured_unknown_search
            unknown_search = configured_unknown_search(_PROJECT_ROOT, catalog,
                                                       fetcher_factory=PublicHttpsFetcher)
        model_setup_ms = elapsed_ms(setup_start)
        evidence_buffer = ReviewEvidenceBuffer()
        if urls is not None:
            batch_start = start_ns()
            callback = (lambda index, total, entry: print(
                format_live_case(index, total, entry), flush=True)) if args.case_log else None
            result, exit_code = inspect_link_batch(urls, catalog=catalog, fetcher=fetcher,
                                                   models=models, unknown_search=unknown_search,
                                                   on_case=callback,
                                                   evidence_callback=evidence_buffer)
            batch_cases_ms = elapsed_ms(batch_start)
            result["timings_ms"] = {"model_setup_ms": model_setup_ms,
                                    "batch_cases_ms": batch_cases_ms,
                                    "total_cli_until_report_ms": elapsed_ms(cli_start)}
            if unknown_search is not None:
                searches = [entry.get("result", {}).get("online_search") or {}
                            for entry in result["entries"] if entry.get("status") == "FETCHED"]
                attempted = [item for item in searches if item.get("status") != "NOT_TRIGGERED"]
                partial_searches = sum(item.get("status") == "PARTIAL" for item in attempted)
                failed_searches = sum(item.get("status") == "NOT_VERIFIED" for item in attempted)
                successful_searches = sum(item.get("status") == "SEARCHED" for item in attempted)
                result["online_search_summary"] = {
                    "triggered": len(attempted),
                    "searched": successful_searches,
                    "partial": partial_searches,
                    "not_verified": failed_searches,
                    "status": ("COMPLETE" if not partial_searches and not failed_searches
                               else "PARTIAL_NOT_VERIFIED"),
                }
                if args.case_log:
                    stats = result["online_search_summary"]
                    print(f"[LIVE_SEARCH_SUMMARY] Triggered={stats['triggered']} "
                          f"| Searched={successful_searches} | Partial={partial_searches} "
                          f"| NotVerified={failed_searches} "
                          f"| Status={stats['status']}", flush=True)
                if failed_searches or partial_searches:
                    exit_code = 1
            if args.bir_dinov2_dir is not None:
                fetched, active, hits, misses = embedding_batch_counts(result)
                result["embedding_batch_status"] = ("COMPLETE" if fetched == active
                                                    else "INCOMPLETE")
                if args.case_log:
                    print(f"[LIVE_DINO_GATE] Active={active}/{fetched} "
                          f"| CacheHits={hits} | CacheMisses={misses} "
                          f"| Status={result['embedding_batch_status']}", flush=True)
                if fetched != active:
                    exit_code = 1
            if args.case_log:
                summary = result["summary"]
                research_models = [next((model for model in entry["result"]["recognition"].get("models", [])
                                         if model.get("role") == "BIR" and model.get("research_only")), {})
                                   for entry in result["entries"] if entry.get("status") == "FETCHED"]
                visual_count = sum(bool(model.get("screenshot_used")) for model in research_models)
                ocr_count = sum(bool(model.get("ocr_used")) for model in research_models)
                dino_count = sum(model.get("dinov2_status") == "ACTIVE_LOCAL_WEIGHTS"
                                 for model in research_models)
                print(f"[LIVE_SUMMARY] Total={summary['total']} | Fetched={summary['fetched']} "
                      f"| NotVerified={summary['not_verified']} | Status={result['batch_status']}"
                      f" | BIRScreenshots={visual_count} | BIROCR={ocr_count} | BIRDino={dino_count}",
                      flush=True)
                print(f"[LIVE_TIMING] ModelSetupMs={model_setup_ms} "
                      f"| BatchCasesMs={batch_cases_ms} "
                      f"| TotalCliBeforeWriteMs={result['timings_ms']['total_cli_until_report_ms']}",
                      flush=True)
        else:
            result = inspect_website(args.url, catalog=catalog, fetcher=fetcher, models=models,
                                     unknown_search=unknown_search,
                                     evidence_callback=evidence_buffer)
            result["timings_ms"]["model_setup_ms"] = model_setup_ms
            exit_code = 0
    except (WebSafetyError, WebFetchError, ValueError, KeyError, OSError, ModelError) as exc:
        print(json.dumps({"status": "NOT_VERIFIED", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    try:
        review_summary = PendingBrandReviews(_PROJECT_ROOT).collect(
            result, evidence_buffer=evidence_buffer)
        result["review_queue_summary"] = review_summary
        if args.case_log:
            print(f"[REVIEW_QUEUE] Pending={review_summary['pending']} "
                  f"| Added={review_summary['added']} "
                  f"| Approved={review_summary['approved']} "
                  f"| Rejected={review_summary['rejected']} "
                  f"| BKBUpdated=false", flush=True)
    except (ValueError, OSError) as exc:
        print(json.dumps({"status": "REVIEW_QUEUE_NOT_VERIFIED", "error": str(exc)}), file=sys.stderr)
        return 2
    rendered = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        try:
            output_path = safe_output_path(args.output, _PROJECT_ROOT)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(rendered, encoding="utf-8")
        except (ValueError, OSError) as exc:
            print(json.dumps({"status": "NOT_VERIFIED", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 2
    else:
        print(rendered, end="")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
