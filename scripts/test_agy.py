"""Offline regression tests. No external AGY calls."""
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

import pytest

from scripts import agy


def test_rollback(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    a, b = Path("a"), Path("b")
    a.write_bytes(b"old")
    replace = os.replace

    def fail_second(src, dst):
        if dst == b:
            raise OSError("simulated write failure")
        replace(src, dst)

    with patch.object(os, "replace", fail_second), pytest.raises(OSError):
        agy.import_changes({a: b"old", b: None}, {a: b"new", b: b"second"})
    assert a.read_bytes() == b"old" and not b.exists()


@pytest.mark.parametrize("path", [".ENV", "Secrets/test", ".gemini/rules", ".env", "../outside", "backups/dump", "sentinel.db"])
def test_refuse_path(path):
    with pytest.raises(ValueError, match="Refusing"):
        agy.run(agy.argparse.Namespace(files=[path], role="dev"))


def test_reviewer_cannot_import_edits(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@localhost",
                    "commit", "-qm", "fixture", "--allow-empty"], check=True)
    source = Path("sample.txt")
    source.write_text("original")
    real_run = subprocess.run

    def fake(command, **kwargs):
        if command[0] != "agy":
            return real_run(command, **kwargs)
        (kwargs["cwd"] / source).write_text("edited")
        return subprocess.CompletedProcess(command, 0, stdout="PASS")

    monkeypatch.setattr(subprocess, "run", fake)
    with pytest.raises(ValueError, match="Unexpected edit"):
        agy.run(agy.argparse.Namespace(files=[str(source)], role="review", task="check", model=None))
    assert source.read_text() == "original"
