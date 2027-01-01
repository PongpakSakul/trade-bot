import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import phase1_audit as audit
from scripts.phase1_audit import Evidence, evaluate

ROOT = Path(__file__).resolve().parents[2]


def collect(tmp_path, source):
    path = tmp_path / ("test_" + tmp_path.name + ".py")
    path.write_text(source)
    evidence = Evidence()
    code = pytest.main(["-q", "-o", "addopts=", str(path)], plugins=[evidence])
    return evaluate("sample", evidence, int(code))


def test_lifecycle_success(tmp_path):
    result = collect(tmp_path, "def test_ok():\n    assert True\n")
    assert result["ready"]
    assert result["counts"]["passed"] == 1


@pytest.mark.parametrize("source, reason", [
    ("import pytest\n@pytest.mark.skip(reason='x')\ndef test_a(): pass\n", "skipped"),
    ("import pytest\n@pytest.mark.xfail(reason='x')\ndef test_a(): assert False\n", "xfail"),
    ("def test_a(): assert False\n", "failed"),
    ("import pytest\n@pytest.fixture(autouse=True)\ndef bad(): raise ValueError()\ndef test_a(): pass\n", "incomplete"),
    ("import pytest\n@pytest.fixture(autouse=True)\ndef bad():\n    yield\n    raise ValueError()\ndef test_a(): pass\n", "failed"),
    ("import pytest\n@pytest.mark.xfail(reason='x')\ndef test_a(): pass\n", "xfail"),
    ("def test_a(:\n", "collection_error_or_skip"),
    ("x = 1\n", "no_tests_collected"),
])
def test_nonpassing_evidence(tmp_path, source, reason):
    result = collect(tmp_path, source)
    assert not result["ready"]
    assert reason in result["reasons"]


def test_critical_and_nonzero_fail_closed():
    evidence = Evidence()
    evidence.collected = ["test_e2e.py::test_other"]
    evidence.phases[evidence.collected[0]] = {phase: {"outcome": "passed", "xfail": False} for phase in ("setup", "call", "teardown")}
    result = evaluate("e2e", evidence, 1)
    assert not result["ready"]
    assert "pytest_exit_nonzero" in result["reasons"]
    assert "missing_critical:test_synthetic_end_to_end_restart_and_reconciliation" in result["reasons"]


def test_actual_cli_success():
    env = os.environ.copy()
    env.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTEST_ADDOPTS="")
    run = subprocess.run([sys.executable, "scripts/phase1_audit.py"], cwd=ROOT, env=env, text=True, capture_output=True, timeout=300)
    assert run.returncode == 0, run.stderr + run.stdout
    result = json.loads(run.stdout)
    assert result["offline_ready"]
    assert len(result["scopes"]) == 12
    assert not result["trading_authorized"] and not result["forward_test_authorized"]
    assert all(s["counts"]["passed"] > 0 and not s["reasons"] for s in result["scopes"].values())


def test_invalid_reports_and_deselection():
    from types import SimpleNamespace
    evidence = Evidence()
    evidence.collected = ["test_a"]
    evidence.pytest_deselected([SimpleNamespace(nodeid="test_b")])
    for phase in ("setup", "call", "teardown"):
        report = SimpleNamespace(nodeid="test_a", when=phase, outcome="passed")
        evidence.pytest_runtest_logreport(report)
    evidence.pytest_runtest_logreport(report)
    evidence.pytest_runtest_logreport(SimpleNamespace(nodeid="test_a", when="call", outcome="unknown"))
    result = evaluate("sample", evidence, 0)
    assert {"deselected", "invalid_reports"} <= set(result["reasons"])
    assert not result["ready"]


@pytest.mark.parametrize("output,code", [
    ('{}', 0), ('{"scope":"api","ready":true}', 0),
    ('{"scope":"api","ready":true,"reasons":[],"counts":{"collected":1,"passed":0,"failed":0,"skipped":0,"xfail":0,"incomplete":0}}', 0),
    ('not json', 0), ('{}', 1),
])
def test_worker_invalid(monkeypatch, output, code):
    from types import SimpleNamespace
    monkeypatch.setattr(audit.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=output, returncode=code))
    result = audit.audit()
    assert not result["offline_ready"]
    assert all("worker_error" in s["reasons"] for s in result["scopes"].values())


def test_timeout_and_main_failure(monkeypatch, capsys):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 1)
    monkeypatch.setattr(audit.subprocess, "run", timeout)
    monkeypatch.setattr(sys, "argv", ["phase1_audit.py"])
    assert audit.main() == 1
    assert not json.loads(capsys.readouterr().out)["offline_ready"]


def test_worker_environment_sanitized(monkeypatch):
    monkeypatch.setenv("PYTEST_PLUGINS", "danger")
    monkeypatch.setenv("PYTHONOPTIMIZE", "1")
    def check(*args, **kwargs):
        assert "PYTEST_PLUGINS" not in kwargs["env"]
        assert "PYTHONOPTIMIZE" not in kwargs["env"]
        raise subprocess.TimeoutExpired(args[0], 1)
    monkeypatch.setattr(audit.subprocess, "run", check)
    assert not audit.audit()["offline_ready"]


def test_worker_cannot_claim_ready_with_too_few_critical_tests(monkeypatch):
    from types import SimpleNamespace
    def run(args, **kwargs):
        scope = args[-1]
        data = {"scope": scope, "ready": True, "reasons": [], "counts": {"collected": 1, "passed": 1, "failed": 0, "skipped": 0, "xfail": 0, "incomplete": 0}}
        return SimpleNamespace(stdout=json.dumps(data), returncode=0)
    monkeypatch.setattr(audit.subprocess, "run", run)
    result = audit.audit()
    assert not result["offline_ready"]
    assert result["scopes"]["risk"]["reasons"] == ["worker_error"]
    assert not audit.valid_result("unknown", {"scope": "unknown", "ready": True})
