"""Explicit offline grouped-CV replay; never refits or replaces deployed weights.

Only this operator command imports the verified training-only code. The UI
consumes a complete, separately stored evaluation report; no fitting on GET.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path, PurePosixPath

from .bir_cv_explanation import explain_outer
from .bir_evaluation import (ARCHIVE, LABEL_INDEX, REPLAY_REPORT, _artifact, _guard,
                             _digest, load_historical_evaluation, validate_replay)
from .bir_research import _PINNED_BIR_MANIFEST, _LocalDinoEncoder, _verify_package

ITERATIONS = 450  # The pinned grouped trainer's default upper bound, not a tuned test parameter.


def _progress(message):
    print("[PROGRESS] BIR_CV " + message, flush=True)


class Progress:
    def __enter__(self):
        self.started = time.monotonic()
        self.message = "preflight"
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._heartbeat, daemon=True)
        self.thread.start()
        return self

    def _heartbeat(self):
        while not self.stop.wait(10):
            _progress(f"{self.message} | elapsed={int(time.monotonic()-self.started)}s")

    def phase(self, message):
        self.message = message
        _progress(f"{message} | elapsed={int(time.monotonic()-self.started)}s")

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join(timeout=2)


def _unpack_training(root, work):
    """Extract only the pinned manifest inventory into a new private directory."""
    with zipfile.ZipFile(_guard(root, Path(ARCHIVE))) as archive:
        manifest_info = archive.getinfo("MANIFEST.json")
        if manifest_info.file_size > 128 * 1024:
            raise ValueError("BIR_EVAL_TRAINING_MANIFEST_INVALID")
        manifest = archive.read(manifest_info)
        if _digest(manifest) != _PINNED_BIR_MANIFEST:
            raise ValueError("BIR_EVAL_TRAINING_MANIFEST_INVALID")
        records = json.loads(manifest)["files"]
        if len(records) != 34 or len({r["path"] for r in records}) != 34:
            raise ValueError("BIR_EVAL_TRAINING_MANIFEST_INVALID")
        if len({i.filename for i in archive.infolist()}) != len(archive.infolist()):
            raise ValueError("BIR_EVAL_TRAINING_ARCHIVE_DUPLICATE")
        for record in records:
            relative = PurePosixPath(record["path"])
            if relative.is_absolute() or ".." in relative.parts or "\\" in record["path"]:
                raise ValueError("BIR_EVAL_TRAINING_PATH_INVALID")
            info = archive.getinfo(record["path"])
            if info.file_size != record["size"] or not 0 < info.file_size < 30 * 1024 * 1024:
                raise ValueError("BIR_EVAL_TRAINING_MEMBER_INVALID")
            data = archive.read(info)
            if _digest(data) != record["sha256"]:
                raise ValueError("BIR_EVAL_TRAINING_MEMBER_INVALID")
            destination = work.joinpath(*relative.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
        (work / "MANIFEST.json").write_bytes(manifest)
        return json.loads(_artifact(archive, "summary")), json.loads(_artifact(archive, "split_manifest"))


def _import_training(work, *, ranking_only=False):
    # Dedicated CLI process, never executed in the live model/UI namespace.
    path = work / "code/src/bir"
    names = {p.stem for p in path.glob("*.py")}
    if names & set(sys.modules) or "bir" in sys.modules:
        raise RuntimeError("BIR_EVAL_TRAINING_NAMESPACE_CONFLICT")
    sys.path.insert(0, str(path))
    # Further lazy absolute imports must resolve from this pinned path.
    cv = importlib.import_module("cv_training")
    grouped = importlib.import_module("grouped_cv")
    decision = None if ranking_only else importlib.import_module("open_set_decision")
    visual = None if ranking_only else importlib.import_module("visual_verifier")
    for name in names & set(sys.modules):
        if Path(sys.modules[name].__file__).resolve() != path / (name + ".py"):
            raise RuntimeError("BIR_EVAL_TRAINING_MODULE_ORIGIN")
    return cv, grouped, decision, visual


def _attach_corpus(root, cv, historical):
    labeled = _guard(root, LABEL_INDEX.parent)
    corpus = cv.benign_field_audit.Corpus(labeled)
    for row in historical["rows"]:
        relative = row["relative_dir"]
        group = "benign" if row["label"] == "bkb_found" else "bkb_not_found"
        for filename in cv.benign_field_audit.FILES:
            _guard(root, LABEL_INDEX.parent / relative / filename)
        cv.benign_field_audit._attach_local_sample(corpus, labeled, group, relative, "BIR_EVAL_REPLAY")
    return corpus


def _assert_split(plans, split, expected, rows):
    # Outer identity, inner seeds and balance audit must reproduce the pinned plan.
    if split != expected:
        raise ValueError("BIR_EVAL_REPLAY_SPLIT_MISMATCH")
    ids = {sample["sample_id"]: sample["group_id"] for sample in split["samples"]}
    group_ids = [ids["/".join(row["key"])] for row in rows]
    all_indices = set(range(len(rows)))
    seen = set()
    for step in plans:
        train, held = set(step["train"]), set(step["evaluation"])
        if train & held or train | held != all_indices or seen & held or len(step["inner"]) != 3:
            raise ValueError("BIR_EVAL_REPLAY_OUTER_LEAKAGE")
        if {group_ids[i] for i in train} & {group_ids[i] for i in held}:
            raise ValueError("BIR_EVAL_REPLAY_GROUP_LEAKAGE")
        inner_seen = set()
        for fit, val in step["inner"]:
            fit, val = set(fit), set(val)
            if (fit & val or fit | val != train or inner_seen & val or
                    {group_ids[i] for i in fit} & {group_ids[i] for i in val}):
                raise ValueError("BIR_EVAL_REPLAY_INNER_LEAKAGE")
            inner_seen |= val
        if inner_seen != train:
            raise ValueError("BIR_EVAL_REPLAY_INNER_COVERAGE")
        seen |= held
    if seen != all_indices or len(plans) != 5:
        raise ValueError("BIR_EVAL_REPLAY_OUTER_COVERAGE")
    return group_ids


def _legacy_shuffle_folds(indices, labels, groups, folds, seed):
    """Replay the pre-fix StratifiedGroupKFold shuffle mapping (sklearn 1.6.1).

    Newer sklearn releases consistently permute both class counts and group
    indices; 1.6.1 permuted only the counts. Remap the corrected partition back
    to the old group-index convention. This is for historical replay only,
    never for choosing a new test set. The full pinned manifest is still checked.
    """
    import numpy as np
    from sklearn.model_selection import StratifiedGroupKFold

    indices = np.asarray(indices, dtype=int)
    y = np.asarray([labels[i] for i in indices], dtype=int)
    g = np.asarray([groups[i] for i in indices], dtype=str)
    group_names, inverse = np.unique(g, return_inverse=True)
    for offset in range(20):
        effective_seed = seed + offset
        permutation = np.random.RandomState(effective_seed).permutation(len(group_names))
        assigned = np.full(len(group_names), -1, dtype=int)
        splitter = StratifiedGroupKFold(n_splits=folds, shuffle=True, random_state=effective_seed)
        for number, (_, held) in enumerate(splitter.split(indices, y, g)):
            assigned[np.unique(inverse[held])] = number
        if np.any(assigned < 0):
            raise ValueError("BIR_EVAL_REPLAY_COMPAT_GROUP_COVERAGE")
        historical = assigned[permutation][inverse]
        if all(set(y[historical == number]) == {0, 1} and
               set(y[historical != number]) == {0, 1} for number in range(folds)):
            return [(indices[historical != number].tolist(), indices[historical == number].tolist())
                    for number in range(folds)], effective_seed
    raise ValueError("BIR_EVAL_REPLAY_COMPAT_COHORT_BALANCE")


def _replay_plan(grouped, rows, expected, seed, original_version):
    """Require the original corpus and complete split; accommodate shuffle-version drift."""
    import sklearn

    plans, split = grouped.plan(rows, 5, 3, seed)
    mode = "native"
    versions = f"OriginalSklearn={original_version} RuntimeSklearn={sklearn.__version__}"
    if split != expected:
        def identities(value):
            return {s["sample_id"]: (s["source_group"], s["group_id"]) for s in value["samples"]}

        actual_ids, expected_ids = identities(split), identities(expected)
        if (actual_ids != expected_ids or
                split["corpus_identity_sha256"] != expected["corpus_identity_sha256"] or
                split["cohort_counts"] != expected["cohort_counts"] or
                split["unique_groups"] != expected["unique_groups"]):
            changed = sum(actual_ids[k] != expected_ids[k] for k in actual_ids.keys() & expected_ids.keys())
            raise ValueError("BIR_EVAL_REPLAY_SPLIT_MISMATCH CORPUS_DRIFT " + versions +
                             f" Missing={len(expected_ids.keys() - actual_ids.keys())}"
                             f" Extra={len(actual_ids.keys() - expected_ids.keys())} ChangedGroups={changed}"
                             f" CorpusHashMatch={split['corpus_identity_sha256'] == expected['corpus_identity_sha256']}")
        # Only the exact, verified 1.6.1 training protocol is eligible for this
        # compatibility path. Do not override any data identity or leakage gate.
        if original_version != "1.6.1" or sklearn.__version__ == original_version:
            raise ValueError("BIR_EVAL_REPLAY_SPLIT_MISMATCH PLANNER_DRIFT " + versions)
        native_folds = grouped._folds
        try:
            # The pinned module is imported into the dedicated replay process.
            # Reuse its plan/audit logic, and restore its private splitter even
            # on failure. Never modify the archive, sklearn or live recognizer.
            grouped._folds = _legacy_shuffle_folds
            plans, split = grouped.plan(rows, 5, 3, seed)
        finally:
            grouped._folds = native_folds
        mode = "sklearn_1_6_1_shuffle_compat"
        if split != expected:
            expected_folds = {s["sample_id"]: s["outer_fold"] for s in expected["samples"]}
            different = sum(s["outer_fold"] != expected_folds.get(s["sample_id"]) for s in split["samples"])
            raise ValueError("BIR_EVAL_REPLAY_SPLIT_MISMATCH COMPAT_NOT_EXACT " + versions +
                             f" OuterDifferent={different}"
                             f" InnerAuditMatch={split['group_balance_audit'] == expected['group_balance_audit']}")
    group_ids = _assert_split(plans, split, expected, rows)
    print(f"[INFO] BIR_EVAL_SPLIT | Mode={mode} {versions} Samples={len(rows)} ManifestMatch=True", flush=True)
    return plans, group_ids, mode


def _prepare_corpus(root, work, cv, grouped, historical, original_summary, original_split, progress):
    corpus = _attach_corpus(root, cv, historical)
    progress.phase("catalog and split")
    rows, admission = cv.core.catalog(corpus)
    if any(admission[k] != original_summary["admission"][k]
           for k in ("total", "admitted", "admitted_groups", "benign_excluded", "not_found_input_errors")):
        raise ValueError("BIR_EVAL_REPLAY_ADMISSION_MISMATCH")
    original_version = original_summary["runtime_reproducibility"]["libraries"]["scikit-learn"]
    plans, group_ids, split_mode = _replay_plan(grouped, rows, original_split, cv.ranker.RANDOM_SEED,
                                                original_version)
    # The reference files are external BKB-only artifacts, not trained fold weights.
    result = work / "results"
    library = result / (cv.PREFIX + "_brand_library.csv")
    identity = _guard(root, Path("Input_BIR/BKB/brands_summary.csv"))
    relations_csv = _guard(root, Path("Input_BIR/BKB/brands.csv"))
    bkb = original_summary["bkb_snapshot"]
    for key, path in (("identity", identity), ("relations", relations_csv)):
        if _digest(path.read_bytes()) != bkb["components"][key]["sha256"]:
            raise ValueError("BIR_EVAL_REPLAY_BKB_DRIFT")
    from bkb_relations import RelationIndex
    relations = RelationIndex(relations_csv, library_csv=library)
    if relations.sha256 != original_summary["final_decision_policy"]["reference_relation_sha256"]:
        raise ValueError("BIR_EVAL_REPLAY_RELATIONS_DRIFT")
    mapping = cv.core.resolve_labels(rows, library)
    if mapping != original_summary["brand_mapping"]:
        raise ValueError("BIR_EVAL_REPLAY_LABEL_MAPPING_DRIFT")
    for row in rows:
        if row["group"] == "benign":
            row["truth_direct_ids"] = set(row["truth_ids"])
            row["truth_groups"] = relations.truth_groups(row["truth_direct_ids"])
            row["truth_ids"] = relations.expand_truth(row["truth_direct_ids"])
    return corpus, rows, plans, group_ids, split_mode, original_version, library, relations


def _build_features(root, work, cv, grouped, visual, historical, original_summary, original_split, progress):
    import numpy as np
    corpus, rows, plans, group_ids, split_mode, original_version, library, relations = _prepare_corpus(
        root, work, cv, grouped, historical, original_summary, original_split, progress)
    result = work / "results"
    bkb = original_summary["bkb_snapshot"]
    progress.phase("load local DINO and fixed BKB references")
    ref = visual.visual_reference
    class ReplayEncoder(_LocalDinoEncoder):
        def __init__(self, path):
            super().__init__(path, ref)
            self.device = "cuda" if self.torch.cuda.is_available() else "cpu"
            self.model.to(self.device).eval()

        def embed(self, images, batch_size=12):
            return ref.DinoEncoder.embed(self, images, batch_size)

    encoder_path = _guard(root, Path("models/dinov2-small"))
    for filename in ("encoder_manifest.json", "config.json", "preprocessor_config.json", "model.safetensors"):
        _guard(root, Path("models/dinov2-small") / filename)
    encoder = ReplayEncoder(encoder_path)
    allowed = {b[0] for b in cv.baseline.retrieval.B(library)}
    classic = cv.baseline.logo.LogoIndex.from_cache(result / (cv.PREFIX + "_logo_index.npz"), allowed)
    if classic.source_hash != bkb["logo_reference_sha256"]:
        raise ValueError("BIR_EVAL_REPLAY_REFERENCE_DRIFT")
    with np.load(result / (cv.PREFIX + "_dinov2_reference.npz"), allow_pickle=False) as data:
        identifiers = tuple(str(x) for x in data["brand_ids"])
        if not set(identifiers) <= allowed or str(data["model_id"].item()) != ref.MODEL_ID or str(data["model_revision"].item()) != ref.MODEL_REVISION:
            raise ValueError("BIR_EVAL_REPLAY_REFERENCE_DRIFT")
        neural = visual.DinoReference(encoder, data["vectors"], identifiers, str(data["checksum"].item()))
    builder = visual.FeatureBuilder(library, visual.CombinedIndex(classic, neural), relations=relations,
                                    retrieval_mode=original_summary["retrieval_mode"])
    domains = {}
    for brand in builder.brands:
        for domain in brand[4]:
            domains.setdefault(domain.casefold().strip("."), set()).add(brand[0])
    progress.phase(f"extract features | device={encoder.device} | samples={len(rows)}")
    # Bind each scored screenshot to the exact image used in the split plan.
    read = corpus.read
    screenshots = {row["key"]: row["screenshot_sha256"] for row in rows}
    def read_checked(key, name):
        payload = read(key, name)
        if name == "screenshot.png" and (not payload or _digest(payload) != screenshots[key]):
            raise RuntimeError("BIR_EVAL_REPLAY_SCREENSHOT_DRIFT")
        return payload
    corpus.read = read_checked
    features, errors = cv.core.extract_features(corpus, builder, {"all": rows})
    entries = features["all"]
    if len(entries) != len(rows) or errors or any(e["error"] for e in entries):
        raise RuntimeError("BIR_EVAL_REPLAY_FEATURE_ERRORS " + str(errors)[:250])
    for row, entry in zip(rows, entries):
        if entry["sample_id"] != row["screenshot_sha256"][:20]:
            raise ValueError("BIR_EVAL_REPLAY_FEATURE_IDENTITY_DRIFT")
        entry["page_host"] = row["host"]
        entry["source_sample_id"] = "/".join(row["key"])
        if row["group"] == "benign":
            entry["truth_direct_ids"] = row["truth_direct_ids"]
            entry["truth_groups"] = row["truth_groups"]
    fingerprint = cv._training_input_fingerprint(entries, group_ids)
    runtime = cv._runtime_dependency_versions()
    runtime["encoder_device"] = encoder.device
    runtime["split_planner"] = split_mode
    runtime["original_split_sklearn"] = original_version
    return entries, group_ids, plans, domains, fingerprint, runtime


def _fit_outer(cv, decision, entries, group_ids, step, domains, progress):
    """Replay original inner OOF selection; held-out rows are scored only after fit."""
    fold = step["outer_fold"]
    inner_models, held_rows = [], []
    for number, (train, val) in enumerate(step["inner"]):
        progress.phase(f"fold {fold+1}/5 | inner {number+1}/3 | fit ranker")
        model, _, _, _ = cv._ranker_for_cv([entries[i] for i in train], ITERATIONS,
            cv.ranker.RANDOM_SEED + number, validation=[entries[i] for i in val],
            selection_groups=[group_ids[i] for i in train])
        held_rows.extend(cv._limit_candidates(entries[i], 50) for i in val)
        inner_models.append((model, val))
    budget, _ = cv._candidate_budget(held_rows)
    x, y, kinds, groups = [], [], [], []
    for model, val in inner_models:
        a, b, c, d = decision.meta_examples(model, [cv._limit_candidates(entries[i], budget) for i in val],
            [group_ids[i] for i in val], cv._ranking, include_relative=True)
        x.extend(a); y.extend(b); kinds.extend(c); groups.extend(d)
    progress.phase(f"fold {fold+1}/5 | fit decision from inner OOF")
    classifier, policy = decision.fit_decision(x, y, kinds, groups, cv.ranker.RANDOM_SEED + fold)
    progress.phase(f"fold {fold+1}/5 | refit outer-train ranker")
    ranker, _, _, _ = cv._ranker_for_cv([entries[i] for i in step["train"]], ITERATIONS,
        cv.ranker.RANDOM_SEED + 500 + fold, selection_groups=[group_ids[i] for i in step["train"]])
    outcomes = []
    for n, i in enumerate(step["evaluation"], 1):
        if n == 1 or n % 20 == 0:
            progress.phase(f"fold {fold+1}/5 | predict + explain {n}/{len(step['evaluation'])}")
        row = cv._limit_candidates(entries[i], budget)
        pred = cv._grouped_prediction(ranker, classifier, policy, row, group_ids[i], fold,
                                      bkb_domains=domains, all_candidate_ids=entries[i]["candidate_ids"])
        pred["expected_brand_ids"] = sorted(row["truth_ids"])
        pred["explanation"] = explain_outer(cv, decision, ranker, classifier, policy, row, pred)
        outcomes.append(pred)
    return outcomes


def replay(root: Path):
    root = root.resolve()
    historical = load_historical_evaluation(root)
    # Run preflight against exact paths before allocating any encoder or fitting.
    for row in historical["rows"]:
        if not _guard(root, LABEL_INDEX.parent / row["relative_dir"]).is_dir():
            raise ValueError("BIR_EVAL_REPLAY_LOCAL_SAMPLE_MISSING " + row["relative_dir"])
    output = _guard(root, REPLAY_REPORT.parent)
    output.mkdir(exist_ok=True)
    target = _guard(root, REPLAY_REPORT)
    # No downloads, no new final model, no change to the training ZIP or BKB.
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    with Progress() as progress, tempfile.TemporaryDirectory(prefix="bir-cv-replay-") as folder:
        work = Path(folder).resolve()
        summary, split = _unpack_training(root, work)
        _verify_package(work)
        cv, grouped, decision, visual = _import_training(work)
        entries, groups, plans, domains, fingerprint, runtime = _build_features(
            root, work, cv, grouped, visual, historical, summary, split, progress)
        predictions = []
        for step in plans:
            predictions.extend(_fit_outer(cv, decision, entries, groups, step, domains, progress))
        report = dict(version=1, protocol="REPLAYED_GROUPED_OUTER_TEST", label_sha256=_digest((root / LABEL_INDEX).read_bytes()),
                      training_manifest_sha256=_PINNED_BIR_MANIFEST, corpus_fingerprint=split["corpus_identity_sha256"],
                      numeric_input=fingerprint, runtime=runtime, iteration_cap=ITERATIONS,
                      numeric_input_matches=fingerprint["sha256"] == summary["input_reproducibility"]["sha256"],
                      predictions=predictions)
        progress.phase("validate full coverage and additive explanations")
        checked = validate_replay(load_historical_evaluation(root), report)
        # Check frozen inputs again, then publish only a complete report atomically.
        if _digest((root / LABEL_INDEX).read_bytes()) != report["label_sha256"]:
            raise ValueError("BIR_EVAL_REPLAY_LABEL_DRIFT")
        for component in summary["bkb_snapshot"]["components"].values():
            if _digest(_guard(root, Path("Input_BIR/BKB") / component["relative_path"]).read_bytes()) != component["sha256"]:
                raise ValueError("BIR_EVAL_REPLAY_BKB_DRIFT")
        _guard(root, REPLAY_REPORT)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output, prefix=".bir-evaluation-", suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(report, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            if temporary.stat().st_size > 32 * 1024 * 1024:
                raise ValueError("BIR_EVAL_REPLAY_REPORT_OVERSIZED")
            os.replace(temporary, target)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()
    return checked


def main():
    try:
        report = replay(Path(__file__).resolve().parents[2])
    except Exception as exc:
        import traceback
        traceback.print_exc()
        print("[FAIL] BIR_EVAL_REPLAY | " + type(exc).__name__, flush=True)
        return 1
    metrics = report["metrics"]
    print(f"[PASS] BIR_EVAL_REPLAY | OuterTest={metrics['admitted']}/{metrics['admitted']} "
          f"| Explained={report['explained']} | Excluded={metrics['excluded']} "
          f"| Accuracy={metrics['identity_accuracy']['value']:.6f}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
