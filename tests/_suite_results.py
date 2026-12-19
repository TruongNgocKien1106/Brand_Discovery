"""Private native unittest result adapter for scripts/run.ps1 (no new public runner)."""
from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import unittest
from pathlib import Path

_TEST_ID = re.compile(r"TC-(?:UC-\d{3}-S\d{2}|INV-\d{3})-\d{3}")


def _cases(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from _cases(test)
        else:
            yield test


def _id(test):
    return getattr(test, "test_case", test).id()


def advisory_ids(tests_dir: Path) -> set[str]:
    """Only the documented gate, never a skip message, can mark Advisory."""
    result = set()
    for path in (tests_dir / "USE_CASES.md", tests_dir / "_system/INVARIANTS.md"):
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if re.search(r"\u2014\s*Advisory\b", line):
                result.update(_TEST_ID.findall(line))
    return result


class _NativeResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.succeeded = set()

    def addSuccess(self, test):
        super().addSuccess(test)
        self.succeeded.add(test.id())


def summarize(suite: unittest.TestSuite, advisory: set[str]) -> dict:
    """Run the complete discovered suite once and retain native failure evidence."""
    planned = {}
    for test in _cases(suite):
        name = test.id()
        if name in planned:
            raise ValueError("DUPLICATE_NATIVE_TEST_ID: " + name)
        match = _TEST_ID.search(test.shortDescription() or "")
        test_id = match.group(0) if match else None
        planned[name] = {"name": name, "test_id": test_id,
                         "gate": "Advisory" if test_id in advisory else "Required"}
    if not planned:
        raise ValueError("NO_TESTS_DISCOVERED")
    output = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
        result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0,
                                         buffer=True, resultclass=_NativeResult).run(suite)
    failures = {}
    for test, detail in result.failures + result.errors:
        failures.setdefault(_id(test), []).append(detail)
    for test in result.unexpectedSuccesses:
        failures.setdefault(_id(test), []).append("UNEXPECTED_SUCCESS")
    skips = {_id(test): reason for test, reason in result.skipped}
    skips.update({_id(test): "EXPECTED_FAILURE_NOT_VERIFIED" for test, _ in result.expectedFailures})
    totals = dict(total=len(planned), passed=0, failed=0, skipped=0, blocked=0,
                  required_failed=0, advisory_failed=0, required_blocked=0)
    diagnostics = []
    for name, identity in planned.items():
        required = identity["gate"] == "Required"
        if name in failures:
            totals["failed"] += 1
            totals["required_failed" if required else "advisory_failed"] += 1
            diagnostics.append({**identity, "status": "FAIL", "detail": "\n".join(failures[name])})
        elif name in skips or name not in result.succeeded:
            reason = skips.get(name, "NOT_EXECUTED_OR_NOT_VERIFIED")
            if required:
                totals["blocked"] += 1
                totals["required_blocked"] += 1
                status = "BLOCKED"
            else:
                totals["skipped"] += 1
                status = "SKIP"
            diagnostics.append({**identity, "status": status, "detail": reason})
        else:
            totals["passed"] += 1
    # Class/module setup errors are not additional atomic test cases. Preserve
    # the native diagnostic and fail the gate instead of inventing test counts.
    suite_errors = [{"name": name, "detail": "\n".join(details)}
                    for name, details in failures.items() if name not in planned]
    gate_passed = not (totals["required_failed"] or totals["required_blocked"] or suite_errors)
    return {**totals, "gate_passed": gate_passed, "selected": list(planned.values()),
            "diagnostics": diagnostics, "suite_errors": suite_errors}


def main(tests_dir: Path) -> int:
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            suite = unittest.defaultTestLoader.discover(str(tests_dir), pattern="test_*.py")
        report = summarize(suite, advisory_ids(tests_dir))
    except (ValueError, OSError, ImportError) as exc:
        print(json.dumps({"harness_error": str(exc)}, ensure_ascii=True), flush=True)
        return 2
    print(json.dumps(report, ensure_ascii=True), flush=True)
    return 0 if report["gate_passed"] else 1


if __name__ == "__main__":
    sys.exit(main(Path(__file__).resolve().parent))
