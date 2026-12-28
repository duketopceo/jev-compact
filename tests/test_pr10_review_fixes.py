"""Regression tests for PR #10 review hardening fixes."""
from __future__ import annotations

import importlib.util
import json
import os
import shlex
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from eval.arms import _summarize_redaction
from eval.scorecard import build_scorecard
from jev_compact.config import write_config
from jev_compact.keep_cli import main as keep_main
from mcp_restore.store import TombstoneStore
from shell.cache import ScoreCache
from shell.pipeline import (
    _partition_spans_for_chunks,
    _run_core,
    _run_core_with_chunk_guard,
)
from shell.scorer import (
    OpenRouterDecisionsScorer,
    ScorerUnavailable,
    default_scorer,
)
from shell.slot_pool import SlotPool
from shell.spans import Span

REPO = Path(__file__).resolve().parents[1]
HOOKS_DIR = REPO / "claude-plugin" / "hooks"


def _run_hook(script: str, payload: dict, env_extra: dict[str, str], cwd: Path):
    env = {
        "PYTHONPATH": f"{REPO}:{REPO / 'src'}",
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(cwd),
    }
    env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(HOOKS_DIR / script)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        cwd=str(cwd),
        env=env,
        timeout=25,
    )


def test_hook_store_path_uses_claude_plugin_data_over_state_dir(tmp_path: Path):
    sys.path.insert(0, str(HOOKS_DIR))
    import _common

    old_plugin = os.environ.get("CLAUDE_PLUGIN_DATA")
    old_state = os.environ.get("KEEP_RECEIPTS_STATE_DIR")
    try:
        plugin_dir = tmp_path / "plugin"
        state_override = tmp_path / "override"
        os.environ["CLAUDE_PLUGIN_DATA"] = str(plugin_dir)
        os.environ["KEEP_RECEIPTS_STATE_DIR"] = str(state_override)
        assert _common.store_path() == str(plugin_dir / "tombstones.db")
        assert _common.state_dir() == str(state_override)
    finally:
        if old_plugin is None:
            os.environ.pop("CLAUDE_PLUGIN_DATA", None)
        else:
            os.environ["CLAUDE_PLUGIN_DATA"] = old_plugin
        if old_state is None:
            os.environ.pop("KEEP_RECEIPTS_STATE_DIR", None)
        else:
            os.environ["KEEP_RECEIPTS_STATE_DIR"] = old_state


def test_precompact_includes_deduped_receipts_and_filters_project(tmp_path: Path):
    transcript = tmp_path / "session.jsonl"
    rows = [
        {"type": "user", "message": {"role": "user", "content": "Constraint: keep prod safe."}},
    ] + [
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "content": f"step {i} payload " * 30}],
            },
        }
        for i in range(18)
    ]
    transcript.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    plugin_dir = tmp_path / "plugin-data"
    env_extra = {
        "CLAUDE_PLUGIN_DATA": str(plugin_dir),
        "KEEP_RECEIPTS_LIVE_SCORING": "false",
    }

    # First session stores tombstones
    r1 = _run_hook(
        "precompact.py",
        {"session_id": "sess-1", "transcript_path": str(transcript)},
        env_extra,
        tmp_path,
    )
    assert r1.returncode == 0
    idx1 = json.loads(
        (plugin_dir / "sessions" / "sess-1" / "tombstone-index.json").read_text(encoding="utf-8")
    )
    assert idx1["tombstones"]

    # Insert another project's receipt with sess-2 ID — must not leak into default index
    other = TombstoneStore(plugin_dir / "tombstones.db", project="other-proj", allow_write=True)
    try:
        other_id = other.store(
            verbatim="secret other project payload",
            summary="other project",
            session_id="sess-2",
        )["id"]
    finally:
        other.close()

    # Second session with identical transcript deduplicates receipts — index must still list them
    r2 = _run_hook(
        "precompact.py",
        {"session_id": "sess-2", "transcript_path": str(transcript)},
        env_extra,
        tmp_path,
    )
    assert r2.returncode == 0
    idx2 = json.loads(
        (plugin_dir / "sessions" / "sess-2" / "tombstone-index.json").read_text(encoding="utf-8")
    )
    ids2 = {t["id"] for t in idx2["tombstones"]}
    assert ids2, "expected deduplicated receipts to be indexed for sess-2"
    assert other_id not in ids2


def test_warm_hook_skips_when_either_throttle_condition_fails(tmp_path: Path):
    transcript = tmp_path / "session.jsonl"
    rows = [
        json.dumps({
            "type": "user",
            "message": {"role": "user", "content": f"valid event {i} " + "x" * 80},
        })
        for i in range(80)
    ]
    transcript.write_text("\n".join(rows) + "\n", encoding="utf-8")
    assert transcript.stat().st_size >= 6000
    plugin_dir = tmp_path / "plugin-data"
    sdir = plugin_dir / "sessions" / "sess-throttle"
    sdir.mkdir(parents=True)
    state_file = sdir / "warm-state.json"

    invocation_log = tmp_path / "warm-invocations.log"
    stub_cli = tmp_path / "stub-cli"
    stub_cli.write_text(
        '#!/bin/sh\nprintf "called\\n" >> "$WARM_STUB_LOG"\n',
        encoding="utf-8",
    )
    stub_cli.chmod(0o755)
    env_extra = {
        "CLAUDE_PLUGIN_DATA": str(plugin_dir),
        "KEEP_RECEIPTS_LIVE_SCORING": "false",
        "KEEP_RECEIPTS_WARM_COOLDOWN": "60",
        "KEEP_RECEIPTS_WARM_MIN_DELTA": "4096",
        "KEEP_RECEIPTS_BIN": str(stub_cli),
        "WARM_STUB_LOG": str(invocation_log),
    }

    # Case 1: cooldown NOT elapsed (10s ago), even though growth >= 4KB -> must skip
    state_file.write_text(
        json.dumps({"warmed_at_epoch": time.time() - 10, "transcript_bytes": 0}),
        encoding="utf-8",
    )
    mtime1 = state_file.stat().st_mtime_ns
    r1 = _run_hook(
        "warm.py",
        {"session_id": "sess-throttle", "transcript_path": str(transcript)},
        env_extra,
        tmp_path,
    )
    assert r1.returncode == 0
    assert state_file.stat().st_mtime_ns == mtime1
    assert not invocation_log.exists()

    # Case 2: cooldown elapsed (120s ago), but growth == 0 (< 4KB) -> must skip
    state_file.write_text(
        json.dumps({"warmed_at_epoch": time.time() - 120, "transcript_bytes": transcript.stat().st_size}),
        encoding="utf-8",
    )
    mtime2 = state_file.stat().st_mtime_ns
    r2 = _run_hook(
        "warm.py",
        {"session_id": "sess-throttle", "transcript_path": str(transcript)},
        env_extra,
        tmp_path,
    )
    assert r2.returncode == 0
    assert state_file.stat().st_mtime_ns == mtime2
    assert not invocation_log.exists()


def test_precompact_kills_sigterm_ignoring_descendant_after_grace(tmp_path: Path):
    spec = importlib.util.spec_from_file_location(
        "precompact_hook_under_test", HOOKS_DIR / "precompact.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    pid_file = tmp_path / "child.pid"
    child_code = (
        "import signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "time.sleep(30)"
    )
    parent_code = (
        "import subprocess, sys, time; "
        "from pathlib import Path; "
        f"child = subprocess.Popen([sys.executable, '-c', {child_code!r}]); "
        f"Path({str(pid_file)!r}).write_text(str(child.pid)); "
        "time.sleep(30)"
    )
    with pytest.raises(subprocess.TimeoutExpired):
        module._run_cli_with_pg_cleanup([sys.executable, "-c", parent_code], 0.8)

    child_pid = int(pid_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 5.0
    gone = False
    while time.monotonic() < deadline:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            gone = True
            break
        except PermissionError:
            pass
        status = subprocess.run(
            ["ps", "-p", str(child_pid), "-o", "stat="],
            capture_output=True,
            text=True,
        )
        if not status.stdout.strip() or status.stdout.strip().startswith("Z"):
            gone = True
            break
        time.sleep(0.05)
    assert gone, f"descendant {child_pid} survived process-group cleanup"


def test_summarize_redaction_handles_string_findings():
    # Contains a known AWS key pattern so redact() returns non-empty list[str] findings
    sp = Span(
        id="s0",
        kind="tool",
        text="AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE secret token",
        position=0,
    )
    counts = _summarize_redaction([sp])
    assert counts["spans_flagged"] == 1
    assert (
        counts["known_secret"]
        + counts["secret_assignment"]
        + counts["high_entropy"]
        + counts["other"]
    ) >= 1


def test_scorecard_qualifies_fallback_backends_honestly():
    loss = {
        "scorer_mode": "live",
        "scorer_model": "typesafe/jev-1.16",
        "arms": {
            "jev": {
                "0.25": {
                    "recall": 0.89,
                    "recoverable_recall": 1.0,
                    "retained": 89,
                    "total": 100,
                    "backends": {"heuristic": 1},
                }
            },
            "oracle": {"0.25": {"recall": 1.0, "recoverable_recall": 1.0}},
        },
        "successive_jev_25pct": {
            "1": {"recall": 0.89, "backends": {"heuristic": 1}},
            "2": {"recall": 0.80, "backends": {"heuristic": 1}},
            "5": {"recall": 0.50, "backends": {"heuristic": 1}},
        },
        "narrowing": {"scorer_share_of_all_mean_25pct": 0.12, "recall_delta_25pct": 0.0},
    }
    stress = {
        "scale": [
            {
                "target_tokens": 1_000_000,
                "tokens_before": 1_000_000,
                "cold_sec_per_1m": 1.0,
                "warm_sec_per_1m": 0.8,
                "warm_p95_sec_per_1m": 0.85,
                "warm_repeats": 5,
                "peak_rss_mb": 70.0,
            }
        ]
    }
    sc = build_scorecard(loss, stress)
    assert "fallback heuristic" in sc["gates"][0]["status"]
    assert "fallback heuristic" in sc["gates"][1]["status"]


def test_store_reader_does_not_block_on_active_writer(tmp_path: Path):
    db_path = tmp_path / "tombstones.db"
    init = TombstoneStore(db_path, allow_write=True)
    init.store(verbatim="hello world", summary="hello")
    init.close()

    writer = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")
    try:
        t0 = time.monotonic()
        reader = TombstoneStore(db_path, allow_write=False)
        elapsed = time.monotonic() - t0
        rows = reader.list()
        reader.close()
        assert len(rows["results"]) == 1
        assert elapsed < 0.25
    finally:
        writer.execute("ROLLBACK")
        writer.close()


def test_score_cache_preserves_insertion_order_and_merges_concurrent_writers(tmp_path: Path):
    cache_path = str(tmp_path / "score-cache.json")
    s_a = Span(id="s0", kind="tool", text="alpha-content-zzz", position=0)
    s_b = Span(id="s1", kind="tool", text="beta-content-aaa", position=1)
    s_c = Span(id="s2", kind="tool", text="gamma-content-mmm", position=2)

    # Order preservation across reload
    c1 = ScoreCache(cache_path, max_entries=2)
    c1.put(s_a, "hl1", 0.5, 0.5, "heuristic")
    c1.put(s_b, "hl1", 0.6, 0.6, "heuristic")
    c1.save()

    c2 = ScoreCache(cache_path, max_entries=2)
    c2.put(s_c, "hl1", 0.7, 0.7, "heuristic")
    c2.save()

    c3 = ScoreCache(cache_path, max_entries=2)
    assert c3.get(s_a, "hl1", "heuristic") is None  # oldest evicted
    assert c3.get(s_b, "hl1", "heuristic") == (0.6, 0.6)
    assert c3.get(s_c, "hl1", "heuristic") == (0.7, 0.7)

    # Concurrent two-writer merge
    merge_path = str(tmp_path / "merge-cache.json")
    w1 = ScoreCache(merge_path, max_entries=10)
    w2 = ScoreCache(merge_path, max_entries=10)
    w1.put(s_a, "hl1", 0.2, 0.3, "heuristic")
    w2.put(s_b, "hl1", 0.8, 0.9, "heuristic")
    w1.save()
    w2.save()

    merged = ScoreCache(merge_path, max_entries=10)
    assert merged.get(s_a, "hl1", "heuristic") == (0.2, 0.3)
    assert merged.get(s_b, "hl1", "heuristic") == (0.8, 0.9)

    # Multiple processes writing overlapping files must not lose entries.
    process_path = tmp_path / "process-cache.json"
    worker_script = r"""
import sys, time
from shell.cache import ScoreCache
from shell.spans import Span

path, worker, count, start = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), float(sys.argv[4])
while time.time() < start:
    time.sleep(0.001)
for i in range(count):
    cache = ScoreCache(path, max_entries=1000)
    span = Span(
        id="s%d" % (worker * 1000 + i),
        kind="tool",
        text="worker %d entry %d payload-xxxxxxxx" % (worker, i),
        position=i,
    )
    cache.put(span, "hl1", 0.1 * (worker + 1), 0.2, "heuristic")
    cache.save()
"""
    workers, per_worker = 6, 16
    start_at = time.time() + 0.4
    env = dict(os.environ)
    env["PYTHONPATH"] = f"{REPO}{os.pathsep}{REPO / 'src'}"
    procs = [
        subprocess.Popen(
            [
                sys.executable,
                "-c",
                worker_script,
                str(process_path),
                str(worker),
                str(per_worker),
                str(start_at),
            ],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for worker in range(workers)
    ]
    for proc in procs:
        stdout, stderr = proc.communicate(timeout=30)
        assert proc.returncode == 0, f"worker failed: {stdout}\n{stderr}"
    persisted = json.loads(process_path.read_text(encoding="utf-8"))["entries"]
    assert len(persisted) == workers * per_worker


def test_score_cache_uses_msvcrt_when_posix_fcntl_is_unavailable(tmp_path, monkeypatch):
    import shell.cache as cache_module

    calls = []

    class FakeMsvcrt:
        LK_NBLCK = 1
        LK_UNLCK = 2

        @staticmethod
        def locking(fd, mode, count):
            calls.append((mode, count))

    monkeypatch.setattr(cache_module, "fcntl", None)
    monkeypatch.setattr(cache_module, "msvcrt", FakeMsvcrt)
    cache = ScoreCache(str(tmp_path / "win-cache.json"))
    cache.put(Span(id="s0", kind="tool", text="windows lock path", position=0), "hl1", 0.4, 0.5)
    cache.save()
    assert calls == [(FakeMsvcrt.LK_NBLCK, 1), (FakeMsvcrt.LK_UNLCK, 1)]


def test_chunk_budget_keeps_lower_scored_pins_within_budget():
    spans = []
    pin_ids = []
    for idx in range(2):
        pin = Span(
            id=f"p{idx}",
            kind="user_turn",
            text=f"pinned constraint {idx}",
            token_est=100,
            relevance=0.0,
            load_bearing=0.8,
            position=len(spans),
        )
        pin_ids.append(pin.id)
        spans.append(pin)
        for j in range(3):
            spans.append(
                Span(
                    id=f"d{idx}{j}",
                    kind="tool",
                    text=f"discretionary {idx}-{j}",
                    token_est=100,
                    relevance=1.0,
                    load_bearing=0.6,
                    position=len(spans),
                )
            )
    out, _eng, _fb, chunks = _run_core_with_chunk_guard(
        spans,
        budget=402,
        tail_keep=0,
        highlight_text="h",
        core_path=None,
        chunk_max_spans=4,
    )
    assert chunks == 2
    assert set(pin_ids).issubset(set(out["kept_ids"]))
    assert out["tokens_after"] <= 402


def test_chunk_budget_reserves_mandatory_tokens_and_tail_byte_limit():
    # 100 spans, 20 pinned (load_bearing=0.9), budget=3000 -> chunked must not overshoot dramatically
    spans = []
    for i in range(100):
        sp = Span(
            id=f"s{i}",
            kind="user_turn" if i < 20 else "tool",
            text=f"span-{i} " + ("word " * 80),
            position=i,
        )
        sp.relevance = 0.7
        sp.load_bearing = 0.9 if i < 20 else 0.2
        spans.append(sp)
    out, _eng, _fb, chunks = _run_core_with_chunk_guard(
        spans,
        budget=3000,
        tail_keep=4,
        highlight_text="fix parser",
        core_path=None,
        chunk_max_spans=20,
    )
    assert chunks > 1
    assert out["tokens_after"] <= 3100

    # Tail byte limit forces separate tail chunk
    six = [
        Span(id=f"s{i}", kind="tool", text="a" * 100, position=i, relevance=0.5, load_bearing=0.2)
        for i in range(6)
    ]
    parts = _partition_spans_for_chunks(six, tail_keep=4, max_spans=100, max_bytes=1000)
    assert len(parts) == 2
    assert len(parts[-1]) == 4


def test_malformed_core_output_falls_back_to_python(tmp_path: Path):
    fake_core = tmp_path / "fake-core"
    fake_core.write_text("#!/bin/sh\necho '{\"text\":\"\",\"decisions\":[]}'\n", encoding="utf-8")
    fake_core.chmod(0o755)
    core_input = {
        "budget_tokens": 500,
        "tail_keep": 1,
        "highlight_text": "test",
        "spans": [
            Span(
                id="s0",
                kind="user_turn",
                text="hello world",
                position=0,
                relevance=0.5,
                load_bearing=0.5,
            ).to_core_dict()
        ],
    }
    out, engine, fb = _run_core(core_input, str(fake_core))
    assert engine == "python"
    assert fb == "malformed_output"
    assert len(out["decisions"]) == 1


def _write_fake_core(tmp_path: Path, payload: dict) -> Path:
    fake_core = tmp_path / "fake-core"
    fake_core.write_text(
        "#!/bin/sh\ncat >/dev/null\n"
        f"printf '%s\\n' {shlex.quote(json.dumps(payload))}\n",
        encoding="utf-8",
    )
    fake_core.chmod(0o755)
    return fake_core


def _single_span_core_input() -> dict:
    return {
        "budget_tokens": 500,
        "tail_keep": 1,
        "highlight_text": "test",
        "spans": [
            Span(
                id="s0",
                kind="user_turn",
                text="hello world",
                position=0,
                relevance=0.5,
                load_bearing=0.5,
            ).to_core_dict()
        ],
    }


def _valid_core_payload() -> dict:
    return {
        "decisions": [{"id": "s0", "decision": "keep"}],
        "kept_ids": ["s0"],
        "dropped_ids": [],
        "tombstones": [],
        "tokens_before": 3,
        "tokens_after": 3,
        "stats": {"spans": 1, "kept": 1, "tombstone_runs": 0, "ratio": 1.0},
        "text": "ok",
    }


def test_null_decision_entry_falls_back_and_require_core_fails(tmp_path: Path):
    payload = _valid_core_payload()
    payload["decisions"].append(None)
    fake_core = _write_fake_core(tmp_path, payload)
    core_input = _single_span_core_input()

    out, engine, fb = _run_core(core_input, str(fake_core))
    assert engine == "python"
    assert fb == "malformed_output"
    assert len(out["decisions"]) == 1
    with pytest.raises(RuntimeError, match="malformed output"):
        _run_core(core_input, str(fake_core), require_core=True)


def test_missing_stats_falls_back_and_require_core_fails(tmp_path: Path):
    payload = _valid_core_payload()
    payload.pop("stats")
    fake_core = _write_fake_core(tmp_path, payload)
    core_input = _single_span_core_input()

    out, engine, fb = _run_core(core_input, str(fake_core))
    assert engine == "python"
    assert fb == "malformed_output"
    assert len(out["decisions"]) == 1
    with pytest.raises(RuntimeError, match="malformed output"):
        _run_core(core_input, str(fake_core), require_core=True)


def test_slot_pool_storage_error_maps_to_scorer_unavailable(tmp_path: Path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("file", encoding="utf-8")
    pool = SlotPool(max_slots=2, lock_dir=blocker)
    scorer = OpenRouterDecisionsScorer("typesafe/jev-1.16", api_key="sk-test", slot_pool=pool)
    sp = Span(id="s0", kind="tool", text="hello", position=0, relevance=0.5, load_bearing=0.5)
    with pytest.raises(ScorerUnavailable):
        scorer._post_with_slot({"spans": [sp.to_core_dict()]}, {"Authorization": "Bearer sk-test"})


def test_whitespace_env_does_not_override_fallback_model(monkeypatch):
    monkeypatch.setenv("KEEP_RECEIPTS_MODEL_PRIMARY", "   ")
    monkeypatch.setenv("JEV_MODEL_PRIMARY", "liquid")
    sc = default_scorer()
    assert sc.backends[0].model == "liquid/d1.3"


def test_write_config_does_not_chmod_existing_custom_parent_dir(tmp_path: Path):
    shared = tmp_path / "shared-project"
    shared.mkdir(mode=0o755)
    os.chmod(shared, 0o755)
    cfg_path = shared / "config.json"
    write_config({"budget_ratio": 0.25}, path=cfg_path)
    assert stat.S_IMODE(shared.stat().st_mode) == 0o755
    assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600


def test_setup_preserves_saved_offline_setting_despite_temp_env(tmp_path: Path, monkeypatch):
    cfg_path = tmp_path / "cfg" / "config.json"
    monkeypatch.setenv("KEEP_RECEIPTS_CONFIG", str(cfg_path))
    monkeypatch.setenv("KEEP_RECEIPTS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("KEEP_RECEIPTS_LIVE_SCORING", raising=False)

    rc1 = keep_main(["setup", "--non-interactive", "--offline", "--json"])
    assert rc1 == 0
    assert json.loads(cfg_path.read_text(encoding="utf-8"))["live_scoring"] is False

    # Temporary env override must NOT overwrite saved live_scoring: false when updating budget_ratio
    monkeypatch.setenv("KEEP_RECEIPTS_LIVE_SCORING", "true")
    rc2 = keep_main(["setup", "--non-interactive", "--budget-ratio", "0.3", "--json"])
    assert rc2 == 0
    saved = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert saved["budget_ratio"] == 0.3
    assert saved["live_scoring"] is False
