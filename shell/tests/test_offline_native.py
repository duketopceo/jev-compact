"""Tests for the native Blood offline fast path and its Python fallback."""
from __future__ import annotations

import copy
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from mcp_restore.store import TombstoneStore
from shell.cache import ScoreCache, highlight_version
from shell.pipeline import (
    HIGHLIGHT,
    _validate_offline_output,
    run_pipeline_spans,
)
from shell.scorer import HeuristicScorer
from shell.spans import Span

REPO = Path(__file__).resolve().parents[2]
CORE = REPO / "blood" / "compact-core"
requires_core = pytest.mark.skipif(
    not CORE.exists(), reason="compact-core binary absent")

SEMANTIC_KEYS = (
    "spans",
    "spans_in",
    "legacy",
    "prefilter",
    "redaction",
    "scoring",
    "backend",
    "narrowing",
    "scorer_band",
    "budget_tokens",
    "budget_ratio",
    "budget_overshoot_tokens",
    "tokens_before",
    "tokens_after",
    "ratio",
    "kept",
    "tombstoned",
    "pins",
    "survival_by_kind",
    "token_receipt",
    "decisions",
    "quality_flags",
    "quality_flags_summary",
    "store_map",
    "highlight_version",
    "text",
)


def _rich_spans() -> list[Span]:
    secret = "sk-" + "C" * 24
    spans = [
        Span(id="s0", kind="user_turn",
             text="Constraint: never drop audit logs or billing migrations.",
             position=0),
        Span(id="s1", kind="tool",
             text="heartbeat ok\n" * 4 + "verbose output " * 20,
             position=1),
        Span(id="s2", kind="tool",
             text="heartbeat ok\n" * 4 + "verbose output " * 20,
             position=2),
        Span(id="s3", kind="assistant_text",
             text="parser tokeniser analysis for src/parse.py " + "noise " * 10,
             position=3),
        Span(id="s4", kind="tool",
             text="ERROR parser failed: Authorization: Bearer " + secret,
             position=4),
        Span(id="s5", kind="assistant_text",
             text="fixed parser tokeniser, all tests pass, root cause found",
             position=5),
        Span(id="s6", kind="assistant_text",
             text="lunch menu notes and weather chat Authorization: Bearer " + secret,
             position=6),
        Span(id="s7", kind="user_turn",
             text="Constraint: never use the staging database for parser tests.",
             position=7),
        Span(id="s8", kind="user_turn",
             text="Constraint: always pin dependency versions exactly.",
             position=8),
        Span(id="s9", kind="user_turn",
             text="Constraint: must keep billing migration receipts.",
             position=9),
    ]
    for i in range(18):
        if i % 3 == 0:
            kind = "assistant_text"
            text = (f"note {i}: parser tokeniser must use src/parse.py "
                    f"exactly for staging")
        elif i % 3 == 1:
            kind = "tool"
            text = (f"tool batch {i}: parser tokeniser output for src/parse.py "
                    + "verbose " * (6 + (i % 4)))
        else:
            kind = "assistant_text"
            text = (f"note {i}: unrelated lunch weather chatter "
                    + "words " * (8 + (i % 5)))
        spans.append(Span(id=f"s{len(spans)}", kind=kind, text=text,
                          position=len(spans)))
    tail_kinds = ("user_turn", "assistant_text", "tool", "assistant_text")
    for i, kind in enumerate(tail_kinds):
        spans.append(Span(
            id=f"s{len(spans)}", kind=kind,
            text=f"tail {i}: continue parser tokeniser work on src/parse.py",
            position=len(spans)))
    return spans


def _make_script(path: Path, body: str) -> Path:
    path.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    os.chmod(path, stat.S_IRWXU)
    return path


def _offline_valid_output() -> dict:
    return {
        "decisions": [{"id": "s0", "decision": "keep"}],
        "kept_ids": ["s0"],
        "dropped_ids": [],
        "tombstones": [],
        "tokens_before": 1,
        "tokens_after": 1,
        "stats": {
            "spans": 1,
            "kept": 1,
            "tombstone_runs": 0,
            "ratio": 1.0,
        },
        "text": "x",
        "prefilter": {"kept": 1},
        "narrowing": {
            "borderline_in": 0,
            "to_scorer": 1,
            "decided_locally": 0,
            "exempt_load_markers": 0,
            "scorer_share_of_all": 1.0,
            "scorer_share_of_borderline": 1.0,
        },
        "pins": {
            "pin_share": 0.6,
            "pin_cap_tokens": 0,
            "tail_tokens": 0,
            "pin_tokens_before": 0,
            "pin_tokens_after": 0,
            "pin_count": 0,
            "demoted_count": 0,
            "demoted_tokens": 0,
            "demoted_ids": [],
            "by_source": {},
        },
        "to_scorer_ids": ["s0"],
        "scores": {"s0": [0.5, 0.2]},
    }


@requires_core
def test_native_offline_matches_python_path_semantics():
    kwargs = {
        "highlight_text": HIGHLIGHT,
        "budget_tokens": 400,
        "scorer": HeuristicScorer(),
        "narrow_share": 0.15,
        "pin_share": 0.2,
        "include_text": True,
    }
    native = run_pipeline_spans(
        _rich_spans(), cache=ScoreCache(), core_path=str(CORE), **kwargs)
    python = run_pipeline_spans(
        _rich_spans(), cache=ScoreCache(),
        core_path="/nonexistent/compact-core", **kwargs)

    assert native["core_engine"] == "blood"
    assert native["core_mode"] == "offline"
    assert native["core_fallback_reason"] is None
    assert native["offline_fallback_reason"] is None
    assert python["core_engine"] == "python"
    assert python["core_mode"] == "python"
    assert python["core_fallback_reason"] == "binary_absent"
    assert python["offline_fallback_reason"] == "binary_absent"

    for key in SEMANTIC_KEYS:
        assert native[key] == python[key], f"semantic mismatch in {key}"

    assert native["pins"]["demoted_count"] > 0
    assert native["pins"]["pin_tokens_after"] > 0
    assert native["prefilter"]["drop"] > 0

    timings = native["timings"]
    for stage in ("split_ms", "prefilter_ms", "compact_core_ms",
                  "redaction_gate_ms", "total_ms"):
        assert stage in timings
    for absent in ("narrow_ms", "scoring_ms", "pin_budget_ms",
                   "offline_attempt_ms"):
        assert absent not in timings
    expected_total = sum(v for k, v in timings.items() if k != "total_ms")
    assert timings["total_ms"] == pytest.approx(expected_total, abs=0.01)

    py_timings = python["timings"]
    for stage in ("split_ms", "prefilter_ms", "offline_attempt_ms",
                  "narrow_ms", "redaction_gate_ms", "scoring_ms",
                  "pin_budget_ms", "compact_core_ms", "total_ms"):
        assert stage in py_timings


@requires_core
def test_native_path_redacts_secret_and_stores_safe_tombstone(tmp_path: Path):
    secret = "sk-" + "C" * 24
    store = TombstoneStore(str(tmp_path / "tombstones.db"),
                           project="test", allow_write=True)
    try:
        report = run_pipeline_spans(
            _rich_spans(), HIGHLIGHT, budget_tokens=400,
            scorer=HeuristicScorer(), cache=ScoreCache(),
            core_path=str(CORE), narrow_share=1.0, pin_share=0.2,
            include_text=True, store=store, session_id="s1")
        assert report["core_mode"] == "offline"
        assert report["redaction"]["flagged"] >= 1
        assert secret not in report["text"]
        assert secret not in json.dumps(report)
        rows = store.db.execute(
            "SELECT verbatim, summary FROM tombstones").fetchall()
        assert rows
        for row in rows:
            assert secret not in row["verbatim"]
            assert secret not in row["summary"]
    finally:
        store.close()


def test_offline_malformed_output_falls_back_to_prescore(tmp_path: Path):
    fake = _make_script(
        tmp_path / "fake-core",
        """
import json, sys
data = json.load(sys.stdin)
if data.get("mode") == "offline":
    print("{}")
    sys.exit(0)
spans = data.get("spans", [])
tokens = sum(int(s.get("token_est") or 0) for s in spans)
ids = [s["id"] for s in spans]
print(json.dumps({
    "decisions": [{"id": sid, "decision": "keep"} for sid in ids],
    "kept_ids": ids,
    "dropped_ids": [],
    "tombstones": [],
    "tokens_before": tokens,
    "tokens_after": tokens,
    "stats": {"spans": len(spans), "kept": len(spans),
              "tombstone_runs": 0,
              "ratio": round(tokens / max(1, tokens), 4)},
    "text": "fake core output",
}))
""",
    )
    report = run_pipeline_spans(
        _rich_spans(), HIGHLIGHT, budget_tokens=400,
        scorer=HeuristicScorer(), cache=ScoreCache(), core_path=str(fake),
        narrow_share=0.15, include_text=True)
    assert report["core_mode"] == "prescore"
    assert report["core_engine"] == "blood"
    assert report["core_fallback_reason"] is None
    assert report["offline_fallback_reason"] == "malformed_output"
    assert "offline_attempt_ms" in report["timings"]
    assert "narrow_ms" in report["timings"]
    assert "scoring_ms" in report["timings"]
    assert "pin_budget_ms" in report["timings"]
    assert report["text"] == "fake core output"

    with pytest.raises(RuntimeError, match="malformed output"):
        run_pipeline_spans(
            _rich_spans(), HIGHLIGHT, budget_tokens=400,
            scorer=HeuristicScorer(), cache=ScoreCache(), core_path=str(fake),
            narrow_share=0.15, require_core=True)


def test_nonzero_binary_reports_offline_and_core_fallback(tmp_path: Path):
    bad = _make_script(
        tmp_path / "fail-core",
        "import sys; sys.stderr.write('boom'); sys.exit(17)")
    report = run_pipeline_spans(
        _rich_spans(), HIGHLIGHT, budget_tokens=400,
        scorer=HeuristicScorer(), cache=ScoreCache(), core_path=str(bad),
        narrow_share=0.15)
    assert report["core_mode"] == "python"
    assert report["core_engine"] == "python"
    assert report["core_fallback_reason"] == "nonzero_exit_17"
    assert report["offline_fallback_reason"] == "nonzero_exit_17"
    assert "offline_attempt_ms" in report["timings"]
    assert any(f["type"] == "core_fallback_python"
               for f in report["quality_flags"])


def test_subprocess_environment_strips_openrouter_key(tmp_path: Path):
    marker = tmp_path / "env-check.json"
    fake = _make_script(
        tmp_path / "env-core",
        f"""
import json, os, pathlib, sys
json.load(sys.stdin)
pathlib.Path({str(marker)!r}).write_text(
    json.dumps({{"has_key": "OPENROUTER_API_KEY" in os.environ}}),
    encoding="utf-8")
sys.exit(17)
""",
    )
    old = os.environ.get("OPENROUTER_API_KEY")
    os.environ["OPENROUTER_API_KEY"] = "test-sentinel-not-a-real-key"
    try:
        report = run_pipeline_spans(
            _rich_spans(), HIGHLIGHT, budget_tokens=400,
            scorer=HeuristicScorer(), cache=ScoreCache(),
            core_path=str(fake), narrow_share=0.15)
    finally:
        if old is None:
            os.environ.pop("OPENROUTER_API_KEY", None)
        else:
            os.environ["OPENROUTER_API_KEY"] = old
    assert report["core_mode"] == "python"
    assert json.loads(marker.read_text(encoding="utf-8")) == {"has_key": False}
    assert "test-sentinel-not-a-real-key" not in json.dumps(report)


def test_chunk_guard_skips_native_attempt():
    report = run_pipeline_spans(
        _rich_spans(), HIGHLIGHT, budget_tokens=400,
        scorer=HeuristicScorer(), cache=ScoreCache(),
        core_path=str(CORE), narrow_share=0.15, chunk_max_spans=8)
    assert report["chunked"] is True
    assert report["chunk_count"] > 1
    assert report["core_mode"] != "offline"
    assert report["offline_fallback_reason"] is None
    assert "offline_attempt_ms" not in report["timings"]
    if CORE.exists():
        assert report["core_engine"] == "blood"
        assert report["core_mode"] == "prescore"


@requires_core
@pytest.mark.parametrize("backend", ["heuristic", "heuristic-local"])
def test_cached_heuristic_entries_disable_native(backend: str):
    cache = ScoreCache()
    spans = _rich_spans()
    cache.put(spans[0], highlight_version(HIGHLIGHT), 0.9, 0.95,
              backend=backend)
    report = run_pipeline_spans(
        _rich_spans(), HIGHLIGHT, budget_tokens=400,
        scorer=HeuristicScorer(), cache=cache, core_path=str(CORE),
        narrow_share=0.15)
    assert report["core_mode"] == "prescore"
    assert report["core_engine"] == "blood"
    assert report["offline_fallback_reason"] is None
    assert "offline_attempt_ms" not in report["timings"]


@requires_core
def test_corrupt_cache_disables_native_and_repairs(tmp_path: Path):
    path = tmp_path / "score-cache.json"
    path.write_text("{not json", encoding="utf-8")
    cache = ScoreCache(str(path))
    assert cache.corrupt_recovered is True
    report = run_pipeline_spans(
        _rich_spans(), HIGHLIGHT, budget_tokens=400,
        scorer=HeuristicScorer(), cache=cache, core_path=str(CORE),
        narrow_share=0.15)
    assert report["core_mode"] == "prescore"
    assert report["core_engine"] == "blood"
    assert report["offline_fallback_reason"] is None
    assert "offline_attempt_ms" not in report["timings"]
    reloaded = ScoreCache(str(path))
    assert reloaded.corrupt_recovered is False


def test_cache_has_backend_entries_scopes_highlight_and_backend():
    cache = ScoreCache()
    span = Span(id="s0", kind="tool", text="parser tool output", position=0)
    hl = highlight_version(HIGHLIGHT)
    other_hl = highlight_version(HIGHLIGHT + " other")
    assert cache.has_backend_entries(hl, ["heuristic", "heuristic-local"]) is False
    cache.put(span, hl, 0.5, 0.2, backend="heuristic")
    assert cache.has_backend_entries(hl, ["heuristic", "heuristic-local"]) is True
    assert cache.has_backend_entries(hl, ["heuristic-local"]) is False
    assert cache.has_backend_entries(other_hl, ["heuristic"]) is False
    cache.put(span, other_hl, 0.5, 0.2, backend="heuristic-local")
    assert cache.has_backend_entries(other_hl, ["heuristic-local"]) is True
    assert cache.has_backend_entries(hl, ["typesafe/jev"]) is False


def test_validator_rejects_malformed_offline_output():
    spans = [{"id": "s0"}]
    pre_stats = {"kept": 1}
    valid = _offline_valid_output()
    _validate_offline_output(valid, spans, pre_stats)

    cases = []

    def add(mutate, match: str) -> None:
        data = copy.deepcopy(valid)
        mutate(data)
        cases.append((data, match))

    add(lambda d: d.pop("to_scorer_ids"), "to_scorer_ids")
    add(lambda d: d.__setitem__("to_scorer_ids", ["s0", "s0"]),
        "to_scorer_ids")
    add(lambda d: d.__setitem__("to_scorer_ids", ["s9"]),
        "to_scorer_ids")
    add(lambda d: d.__setitem__("scores", {}), "scores")
    add(lambda d: d.__setitem__("scores", {"s0": [0.5]}),
        "score pair")
    add(lambda d: d.__setitem__("scores", {"s0": [float("nan"), 0.2]}),
        "invalid compact-core score")
    add(lambda d: d.__setitem__("scores", {"s0": [1.2, 0.2]}),
        "invalid compact-core score")
    add(lambda d: d.__setitem__("scores", {"s0": [True, 0.2]}),
        "invalid compact-core score")
    add(lambda d: d.__setitem__("prefilter", {"kept": 2}),
        "prefilter stats")
    add(lambda d: d["narrowing"].pop("to_scorer"),
        "narrowing key")
    add(lambda d: d["pins"].pop("by_source"),
        "pins key")

    for data, match in cases:
        with pytest.raises(ValueError, match=match):
            _validate_offline_output(data, spans, pre_stats)


@requires_core
def test_cli_json_reports_offline_native_mode(tmp_path: Path):
    rows = [
        {"role": "user",
         "content": "Constraint: never drop billing migration receipts."},
        {"role": "assistant", "content": "Working on parser tokeniser refactor."},
        {"role": "tool", "content": "ERROR parser failed in src/parse.py"},
        {"role": "assistant",
         "content": "fixed parser root cause, all tests pass"},
        {"role": "tool", "content": "lunch menu weather chatter " * 10},
    ]
    for i in range(12):
        rows.append({
            "role": "tool" if i % 2 else "assistant",
            "content": f"parser tokeniser step {i} src/parse.py " + "noise " * 8,
        })
    rows.append({"role": "tool",
                 "content": "Authorization: Bearer sk-" + "C" * 24})
    rows.append({"role": "assistant", "content": "tail continue parser work"})
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(
        "\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    store = tmp_path / "state" / "tombstones.db"
    cache = tmp_path / "state" / "score-cache.json"
    env = {
        "PYTHONPATH": f"{REPO}:{REPO / 'src'}",
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path / "home"),
        "KEEP_RECEIPTS_LIVE_SCORING": "false",
    }
    proc = subprocess.run(
        [
            sys.executable, "-m", "jev_compact", "compact",
            "--transcript", str(transcript),
            "--store", str(store),
            "--cache", str(cache),
            "--core", str(CORE),
            "--scorer", "heuristic",
            "--budget", "120",
            "--narrow-share", "0.15",
            "--json",
        ],
        capture_output=True, text=True, cwd=str(tmp_path), env=env,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["core_engine"] == "blood"
    assert report["core_mode"] == "offline"
    assert report["offline_fallback_reason"] is None
    summary_line = next(
        line for line in proc.stderr.splitlines()
        if line.startswith("keep-receipts: "))
    summary = json.loads(summary_line.split("keep-receipts: ", 1)[1])
    assert summary["core_engine"] == "blood"
    assert summary["core_mode"] == "offline"
    assert "sk-" + "C" * 24 not in proc.stdout
    assert "sk-" + "C" * 24 not in proc.stderr
