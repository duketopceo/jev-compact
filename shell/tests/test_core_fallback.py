"""Tests for Blood compact-core graceful fallback and --require-core strict mode."""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from shell.pipeline import HIGHLIGHT, run_pipeline_spans
from shell.spans import Span


def _sample_spans() -> list[Span]:
    return [
        Span(id="s0", kind="user_turn", text="Constraint: never drop audit logs.", position=0),
        Span(id="s1", kind="tool", text="verbose output " * 60, position=1),
        Span(id="s2", kind="assistant_text", text="working on parser tokeniser", position=2),
        Span(id="s3", kind="user_turn", text="keep going", position=3),
    ]


def _make_script(path: Path, body: str, executable: bool = True) -> Path:
    path.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    mode = 0o755 if executable else 0o644
    os.chmod(path, mode)
    return path


def test_missing_binary_uses_python_quietly(tmp_path: Path):
    missing = str(tmp_path / "does-not-exist")
    report = run_pipeline_spans(_sample_spans(), HIGHLIGHT, budget_ratio=0.4, core_path=missing)
    assert report["core_engine"] == "python"
    assert report["core_fallback_reason"] == "binary_absent"
    assert not any(f["type"] == "core_fallback_python" for f in report["quality_flags"])


def test_missing_binary_with_require_core_raises(tmp_path: Path):
    missing = str(tmp_path / "does-not-exist")
    with pytest.raises(RuntimeError, match="not found"):
        run_pipeline_spans(
            _sample_spans(), HIGHLIGHT, budget_ratio=0.4, core_path=missing, require_core=True
        )


def test_nonzero_exit_falls_back_with_flag(tmp_path: Path):
    bad = _make_script(tmp_path / "fail_core", "import sys; sys.stderr.write('boom'); sys.exit(17)")
    report = run_pipeline_spans(_sample_spans(), HIGHLIGHT, budget_ratio=0.4, core_path=str(bad))
    assert report["core_engine"] == "python"
    assert report["core_fallback_reason"] == "nonzero_exit_17"
    assert any(f["type"] == "core_fallback_python" for f in report["quality_flags"])
    assert len(report["decisions"]) == report["spans"]

    with pytest.raises(RuntimeError, match="exited 17"):
        run_pipeline_spans(
            _sample_spans(), HIGHLIGHT, budget_ratio=0.4, core_path=str(bad), require_core=True
        )


def test_malformed_stdout_falls_back_with_flag(tmp_path: Path):
    bad = _make_script(tmp_path / "bad_json_core", "print('not json')")
    report = run_pipeline_spans(_sample_spans(), HIGHLIGHT, budget_ratio=0.4, core_path=str(bad))
    assert report["core_engine"] == "python"
    assert report["core_fallback_reason"] == "malformed_output"
    assert any(f["type"] == "core_fallback_python" for f in report["quality_flags"])


def test_timeout_falls_back_with_flag(tmp_path: Path):
    slow = _make_script(tmp_path / "slow_core", "import time; time.sleep(5)")
    report = run_pipeline_spans(
        _sample_spans(), HIGHLIGHT, budget_ratio=0.4, core_path=str(slow), core_timeout=0.1
    )
    assert report["core_engine"] == "python"
    assert report["core_fallback_reason"] == "timeout"
    assert any(f["type"] == "core_fallback_python" for f in report["quality_flags"])


def test_not_executable_and_bad_exec_format_fall_back(tmp_path: Path):
    non_exec = _make_script(tmp_path / "noexec", "print('{}')", executable=False)
    r1 = run_pipeline_spans(_sample_spans(), HIGHLIGHT, budget_ratio=0.4, core_path=str(non_exec))
    assert r1["core_engine"] == "python"
    assert r1["core_fallback_reason"] == "not_executable"
    assert any(f["type"] == "core_fallback_python" for f in r1["quality_flags"])

    # Invalid ELF/script binary triggers OSError (Exec format error)
    garbled = tmp_path / "garbled_bin"
    garbled.write_bytes(b"\x7fELF\x00\x00\x00\x00corrupt")
    os.chmod(garbled, stat.S_IRWXU)
    r2 = run_pipeline_spans(_sample_spans(), HIGHLIGHT, budget_ratio=0.4, core_path=str(garbled))
    assert r2["core_engine"] == "python"
    assert r2["core_fallback_reason"] == "exec_error"
    assert any(f["type"] == "core_fallback_python" for f in r2["quality_flags"])
