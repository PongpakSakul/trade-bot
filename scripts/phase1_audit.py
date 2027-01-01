#!/usr/bin/env python3
"""Offline evidence from the explicitly selected Phase 1 test suite."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SCOPES = {
    "api": "test_api.py", "dashboard": "test_dashboard.py", "e2e": "test_e2e.py",
    "equities": "test_equities.py", "exit_replay": "test_exit_replay.py",
    "failure_recovery": "test_failure_recovery.py", "ledger": "test_ledger.py",
    "lookahead": "test_lookahead.py", "replay": "test_replay.py",
    "research": "test_research.py", "risk": "test_risk.py", "scanner": "test_scanner.py",
}
CRITICAL = {
    "api": ["test_api_contract"], "dashboard": ["test_dashboard"],
    "equities": ["test_sessions"], "ledger": ["test_four_independent_accounts"],
    "research": ["test_restart_integrity_and_asof"], "scanner": ["test_selection"],
    "e2e": ["test_synthetic_end_to_end_restart_and_reconciliation", "test_prefix_resume_history_and_divergence"],
    "failure_recovery": ["test_restart_pending_stop_gap_and_delayed_exit", "test_portfolio_outage_corruption_and_recovery", "test_public_sources_outage_cache_and_recovery", "test_process_crash_before_update_or_after_commit"],
    "risk": ["test_sizing", "test_limits", "test_unavailable_marks_block_entries", "test_sell_during_unknown_valuation_and_pause"],
    "lookahead": ["test_real_replays_and_no_mutation", "test_future_reading_detected_even_if_last_equity_same"],
    "replay": ["test_sqlite_insert_failure_rolls_back"],
    "exit_replay": ["test_delayed_halt_stale_depth_blocks_amd_and_recovers_next_day"],
}

class Evidence:
    def __init__(self):
        self.collected = []
        self.phases = {}
        self.collection_errors = []
        self.deselected = []
        self.invalid_reports = []

    def pytest_collection_finish(self, session):
        self.collected = [item.nodeid for item in session.items]

    def pytest_collectreport(self, report):
        if report.failed or report.skipped:
            self.collection_errors.append(report.nodeid)

    def pytest_deselected(self, items):
        self.deselected.extend(item.nodeid for item in items)

    def pytest_runtest_logreport(self, report):
        phases = self.phases.setdefault(report.nodeid, {})
        if report.when in phases or report.when not in {"setup", "call", "teardown"} or report.outcome not in {"passed", "failed", "skipped"}:
            self.invalid_reports.append(report.nodeid)
        phases[report.when] = {
            "outcome": report.outcome, "xfail": hasattr(report, "wasxfail")}


def evaluate(scope, evidence, exit_code):
    reasons = []
    collected = evidence.collected
    if not collected:
        reasons.append("no_tests_collected")
    if evidence.collection_errors:
        reasons.append("collection_error_or_skip")
    if evidence.deselected:
        reasons.append("deselected")
    if evidence.invalid_reports or set(evidence.phases) - set(collected):
        reasons.append("invalid_reports")
    if exit_code != 0:
        reasons.append("pytest_exit_nonzero")
    if len(set(collected)) != len(collected):
        reasons.append("duplicate_nodeid")
    for name in CRITICAL.get(scope, []):
        if not any(node.split("::")[-1].split("[")[0] == name for node in collected):
            reasons.append("missing_critical:" + name)
    counts = {"collected": len(collected), "passed": 0, "failed": 0, "skipped": 0, "xfail": 0, "incomplete": 0}
    for node in collected:
        phases = evidence.phases.get(node, {})
        values = list(phases.values())
        if any(v["xfail"] for v in values):
            counts["xfail"] += 1
        if any(v["outcome"] == "skipped" for v in values):
            counts["skipped"] += 1
        if any(v["outcome"] == "failed" for v in values):
            counts["failed"] += 1
        if set(phases) != {"setup", "call", "teardown"}:
            counts["incomplete"] += 1
        if set(phases) == {"setup", "call", "teardown"} and all(v["outcome"] == "passed" and not v["xfail"] for v in values):
            counts["passed"] += 1
    for key in ("failed", "skipped", "xfail", "incomplete"):
        if counts[key]:
            reasons.append(key)
    return {"scope": scope, "counts": counts, "reasons": sorted(reasons), "ready": not reasons}


def worker(scope):
    import pytest
    evidence = Evidence()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        code = pytest.main(["-q", "-o", "addopts=", str(ROOT / "backend/tests" / SCOPES[scope])], plugins=[evidence])
    return evaluate(scope, evidence, int(code))


def valid_result(scope, data):
    if scope not in SCOPES or not isinstance(data, dict) or data.get("scope") != scope or not isinstance(data.get("ready"), bool):
        return False
    counts, reasons = data.get("counts"), data.get("reasons")
    keys = {"collected", "passed", "failed", "skipped", "xfail", "incomplete"}
    if not isinstance(counts, dict) or set(counts) != keys or any(type(v) is not int or v < 0 for v in counts.values()):
        return False
    if not isinstance(reasons, list) or any(not isinstance(r, str) or not r for r in reasons):
        return False
    if any(counts[k] > counts["collected"] for k in keys - {"collected"}):
        return False
    if data["ready"]:
        return counts["collected"] >= max(1, len(CRITICAL.get(scope, []))) and counts["passed"] == counts["collected"] and not reasons and all(counts[k] == 0 for k in ("failed", "skipped", "xfail", "incomplete"))
    return bool(reasons)


def audit():
    results = {}
    env = os.environ.copy()
    env.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTEST_ADDOPTS="")
    for key in ("PYTEST_PLUGINS", "PYTHONOPTIMIZE"):
        env.pop(key, None)
    for scope in sorted(SCOPES):
        try:
            result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--worker", scope], cwd=ROOT, env=env, text=True, capture_output=True, timeout=300)
            data = json.loads(result.stdout)
            if result.returncode != 0 or not valid_result(scope, data):
                raise ValueError("invalid worker result")
            results[scope] = data
        except (OSError, subprocess.TimeoutExpired, ValueError, json.JSONDecodeError):
            results[scope] = {"scope": scope, "counts": {}, "reasons": ["worker_error"], "ready": False}
    ready = all(item["ready"] for item in results.values())
    return {"offline_ready": ready, "scopes": results, "trading_authorized": False,
            "forward_test_authorized": False, "limitations": ["insufficient_research_evidence", "postgresql_unverified", "live_feed_unverified"]}


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--worker" and sys.argv[2] in SCOPES:
        print(json.dumps(worker(sys.argv[2]), sort_keys=True))
        return 0
    if len(sys.argv) != 1:
        print("Usage: python scripts/phase1_audit.py", file=sys.stderr)
        return 2
    result = audit()
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0 if result["offline_ready"] else 1

if __name__ == "__main__":
    sys.exit(main())
