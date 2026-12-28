"""Automated hammer and chaos resilience suite.

Proves multi-terminal concurrency (20 simultaneous processes), sustained MCP
restore load, giant-transcript chunking, corrupt cache/JSONL recovery,
parallel OpenRouter API fault storms, and Blood binary crash fallback.
Deterministic and CI-safe (no network, no API keys).
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from mcp_restore.server import RestoreServer
from mcp_restore.store import TombstoneStore
from shell.cache import ScoreCache
from shell.pipeline import HIGHLIGHT, run_pipeline_spans
from shell.slot_pool import SlotPool
from shell.scorer import (
    FallbackScorer,
    HeuristicScorer,
    OpenRouterDecisionsScorer,
    ScorerUnavailable,
)
from shell.spans import Span

REPO = Path(__file__).resolve().parents[1]


def _cli_env(home: Path, state_dir: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        "PYTHONPATH": f"{REPO}:{REPO / 'src'}",
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "KEEP_RECEIPTS_STATE_DIR": str(state_dir),
        "KEEP_RECEIPTS_LIVE_SCORING": "false",
    }
    if extra:
        env.update(extra)
    return env


def _write_transcript(path: Path, tag: str, turns: int = 16, truncate_tail: bool = False) -> None:
    rows = [
        {"role": "user", "content": f"Constraint for {tag}: never drop billing migration steps."},
        {"role": "assistant", "content": f"Working on {tag} parser tokeniser refactor."},
    ]
    for i in range(turns):
        rows.append(
            {
                "role": "tool",
                "content": f"{tag} log-entry-{i} needle-{tag}-{i} " + ("verbose output " * 18),
            }
        )
    rows.append({"role": "user", "content": f"Continue fixing {tag} parser tokeniser."})
    text = "\n".join(json.dumps(r) for r in rows)
    if truncate_tail:
        text += '\n{"role": "tool", "content": "partial-unterminated-line'
    path.write_text(text, encoding="utf-8")


# ---------------------------------------------------------------------------
# HAMMER TESTS
# ---------------------------------------------------------------------------


def test_hammer_20_concurrent_processes_shared_store_and_cache(tmp_path: Path):
    """20 terminals compacting, warming, searching, and restoring simultaneously."""
    state_dir = tmp_path / "state"
    store_path = state_dir / "tombstones.db"
    cache_path = state_dir / "score-cache.json"
    env = _cli_env(tmp_path, state_dir)

    # Prepare 20 distinct session transcripts (some with shared duplicate spans)
    transcripts: list[Path] = []
    for i in range(20):
        t = tmp_path / f"term-{i}.jsonl"
        _write_transcript(t, f"term{i}", turns=14, truncate_tail=(i % 5 == 0))
        transcripts.append(t)

    # Seed one session first so concurrent search/restore workers have data immediately
    seed = subprocess.run(
        [
            sys.executable, "-m", "jev_compact", "compact",
            "--transcript", str(transcripts[0]),
            "--store", str(store_path),
            "--cache", str(cache_path),
            "--scorer", "heuristic",
            "--budget-ratio", "0.25",
            "--session", "term-0",
            "--json",
        ],
        capture_output=True, text=True, cwd=str(tmp_path), env=env, timeout=30,
    )
    assert seed.returncode == 0, seed.stderr

    def run_worker(idx: int) -> tuple[int, str, str]:
        if idx % 5 == 4:
            cmd = [
                sys.executable, "-m", "jev_compact", "warm",
                "--transcript", str(transcripts[idx]),
                "--store", str(store_path),
                "--cache", str(cache_path),
                "--scorer", "heuristic",
                "--json",
            ]
        elif idx % 5 == 3:
            cmd = [
                sys.executable, "-m", "jev_compact", "search", "verbose",
                "--store", str(store_path), "--json",
            ]
        else:
            cmd = [
                sys.executable, "-m", "jev_compact", "compact",
                "--transcript", str(transcripts[idx]),
                "--store", str(store_path),
                "--cache", str(cache_path),
                "--scorer", "heuristic",
                "--budget-ratio", "0.25",
                "--session", f"term-{idx}",
                "--json",
            ]
        proc = subprocess.run(
            cmd, capture_output=True, text=True, cwd=str(tmp_path), env=env, timeout=45
        )
        return proc.returncode, proc.stdout, proc.stderr

    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as pool:
        outcomes = list(pool.map(run_worker, range(20)))

    for idx, (rc, stdout, stderr) in enumerate(outcomes):
        assert rc == 0, f"worker {idx} failed (rc={rc}): {stderr}"
        assert json.loads(stdout), f"worker {idx} emitted invalid JSON"

    # Cache file is intact JSON with no corrupt recovery needed
    reloaded = ScoreCache(str(cache_path))
    assert not reloaded.corrupt_recovered
    assert reloaded.stats()["entries"] > 0

    # Store is in WAL mode and every sampled tombstone restores verbatim with verified hash
    store = TombstoneStore(store_path, project="default")
    try:
        jm = store.db.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(jm).lower() == "wal"
        listed = store.list(limit=30)
        assert listed["total"] >= 20
        sample_ids = [r["id"] for r in listed["results"][:10]]
        restored = store.restore(sample_ids, max_tokens=8000)
        assert not restored["not_found"]
        assert all(item["hash_verified"] for item in restored["items"])
    finally:
        store.close()


def test_hammer_mcp_sustained_500_calls_on_large_db(tmp_path: Path):
    """500 sequential MCP tool calls over a 2,500-tombstone store."""
    db_path = tmp_path / "large.db"
    store = TombstoneStore(db_path, project="hammer", allow_write=True)
    items = [
        {
            "verbatim": f"record-{i} module=billing shard={i % 17} payload={'x' * 120}",
            "summary": f"record-{i} billing shard {i % 17}",
            "kind": "tool" if i % 2 == 0 else "assistant_text",
            "session_id": f"sess-{i % 10}",
        }
        for i in range(2500)
    ]
    receipts = store.store_many(items)
    store.close()

    ro = TombstoneStore(db_path, project="hammer", allow_write=False)
    srv = RestoreServer(ro)
    try:
        for step in range(500):
            if step % 3 == 0:
                resp = srv.handle(
                    {
                        "jsonrpc": "2.0",
                        "id": step,
                        "method": "tools/call",
                        "params": {
                            "name": "tombstone_search",
                            "arguments": {"query": f"shard={step % 17}", "limit": 5},
                        },
                    }
                )
                assert not resp["result"]["isError"]
                assert resp["result"]["structuredContent"]["count"] == 5
            elif step % 3 == 1:
                tid = receipts[step % len(receipts)]["id"]
                resp = srv.handle(
                    {
                        "jsonrpc": "2.0",
                        "id": step,
                        "method": "tools/call",
                        "params": {
                            "name": "tombstone_restore",
                            "arguments": {"ids": [tid], "max_tokens": 200},
                        },
                    }
                )
                sc = resp["result"]["structuredContent"]
                assert sc["items"][0]["hash_verified"] is True
                assert sc["tokens_returned"] <= 200
            else:
                resp = srv.handle(
                    {
                        "jsonrpc": "2.0",
                        "id": step,
                        "method": "tools/call",
                        "params": {
                            "name": "tombstone_list",
                            "arguments": {"limit": 10, "offset": (step * 7) % 2400},
                        },
                    }
                )
                assert resp["result"]["structuredContent"]["total"] == 2500
    finally:
        ro.close()


def test_hammer_giant_chunked_pipeline_zero_drops_and_secret_safe(tmp_path: Path):
    secret = "sk-" + "Z" * 32
    spans = [
        Span(
            id=f"s{i}",
            kind="user_turn" if i % 10 == 0 else "tool",
            text=(
                f"config api_key={secret} secret span {i}"
                if i == 17
                else f"chunk-hammer span {i} needle-{i} " + ("detail " * 25)
            ),
            position=i,
        )
        for i in range(180)
    ]
    store = TombstoneStore(tmp_path / "chunk.db", project="default", allow_write=True)
    try:
        report = run_pipeline_spans(
            spans,
            highlight_text=HIGHLIGHT,
            budget_ratio=0.25,
            narrow_share=0.15,
            tail_keep=4,
            store=store,
            chunk_max_spans=35,
            include_text=True,
        )
        assert report["chunked"] is True
        assert report["chunk_count"] >= 5
        assert len(report["decisions"]) == report["spans"]
        assert secret not in report["text"]
        # Every stored tombstone resolves and never leaks raw secret
        for _sid, tid in (report["store_map"] or {}).items():
            rest = store.restore([tid], max_tokens=2000)
            assert rest["items"]
            assert secret not in rest["items"][0]["framed_text"]
    finally:
        store.close()


# ---------------------------------------------------------------------------
# CHAOS TESTS
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "corrupt_bytes",
    [
        b"",
        b"{truncated",
        b"[1, 2, 3]",
        b"\xff\xfe\x00\x01binary-garbage",
        b'{"entries": "not-a-dict"}',
    ],
)
def test_chaos_corrupt_score_cache_recovers_cleanly(tmp_path: Path, corrupt_bytes: bytes):
    cpath = tmp_path / "score-cache.json"
    cpath.write_bytes(corrupt_bytes)
    cache = ScoreCache(str(cpath))
    assert cache.corrupt_recovered is True

    spans = [
        Span(id=f"s{i}", kind="assistant_text", text=f"work item {i} " * 15, position=i)
        for i in range(10)
    ]
    report = run_pipeline_spans(spans, HIGHLIGHT, budget_ratio=0.4, cache=cache)
    assert len(report["decisions"]) == report["spans"]
    reloaded = ScoreCache(str(cpath))
    assert reloaded.corrupt_recovered is False


def test_chaos_api_fault_storms_all_or_nothing_fallback(tmp_path: Path):
    """Simulate 429 bursts, 502s, resets, missing span IDs, and NaN scores across 8 batches."""
    spans = [
        Span(id=f"s{i}", kind="assistant_text", text=f"parser tokeniser work {i}", position=i)
        for i in range(64)
    ]

    class ChaosTransport:
        def __init__(self, mode: str):
            self.mode = mode
            self.calls = 0
            self.lock = threading.Lock()

        def post_json(self, path, body, headers):
            with self.lock:
                self.calls += 1
                n = self.calls
            if self.mode == "429_then_ok":
                if n <= 3:
                    raise ScorerUnavailable("HTTP 429", status=429, retry_after=0.0)
                return {"answers": {k: {"score": 6} for k in body["questions"]}}
            if self.mode == "502_partial":
                if n == 2:
                    raise ScorerUnavailable("HTTP 502", status=502)
                return {"answers": {k: {"score": 6} for k in body["questions"]}}
            if self.mode == "missing_ids":
                qs = list(body["questions"].keys())
                return {"answers": {k: {"score": 5} for k in qs[:-1]}}
            if self.mode == "nan_score":
                return {"answers": {k: {"score": float("nan")} for k in body["questions"]}}
            raise ScorerUnavailable("connection reset")

    pool = SlotPool(max_slots=4, lock_dir=tmp_path / "locks")

    # 1. Transient 429 burst recovers cleanly with zero silent drops
    ok_scorer = OpenRouterDecisionsScorer(
        "typesafe/jev-1.16",
        transport=ChaosTransport("429_then_ok"),
        api_key="k",
        batch_size=8,
        concurrency=8,
        max_retries_429=3,
        sleep=lambda _s: None,
        slot_pool=pool,
    )
    res_ok = ok_scorer.score(spans, HIGHLIGHT)
    assert len(res_ok.scores) == 64
    assert res_ok.backend == "typesafe/jev-1.16"

    # 2. Partial 502, missing IDs, NaN scores never mix backends: fallback chain hands all 64 spans to heuristic
    for mode in ("502_partial", "missing_ids", "nan_score", "reset"):
        broken_primary = OpenRouterDecisionsScorer(
            "typesafe/jev-1.16",
            transport=ChaosTransport(mode),
            api_key="k",
            batch_size=8,
            concurrency=8,
            max_retries_429=1,
            sleep=lambda _s: None,
            slot_pool=pool,
        )
        broken_fallback = OpenRouterDecisionsScorer(
            "perplexity/pplx-decider-v1.3:free",
            transport=ChaosTransport("reset"),
            api_key="k",
            batch_size=8,
            concurrency=4,
            max_retries_429=0,
            sleep=lambda _s: None,
            slot_pool=pool,
        )
        chain = FallbackScorer([broken_primary, broken_fallback, HeuristicScorer()])
        res = chain.score(spans, HIGHLIGHT)
        assert res.backend == "heuristic", f"mode {mode} failed to fall back cleanly"
        assert len(res.scores) == 64
        assert res.attempts == [
            "typesafe/jev-1.16",
            "perplexity/pplx-decider-v1.3:free",
            "heuristic",
        ]


def test_chaos_blood_binary_crash_and_unwritable_store(tmp_path: Path):
    # Blood crash (exit 137 / SIGKILL simulation) falls back cleanly to Python core
    crashing = tmp_path / "crash-core"
    crashing.write_text(f"#!{sys.executable}\nimport sys; sys.exit(137)\n", encoding="utf-8")
    os.chmod(crashing, stat.S_IRWXU)

    spans = [
        Span(id=f"s{i}", kind="tool", text=f"tool output {i} " * 20, position=i)
        for i in range(12)
    ]
    report = run_pipeline_spans(spans, HIGHLIGHT, budget_ratio=0.3, core_path=str(crashing))
    assert report["core_engine"] == "python"
    assert report["core_fallback_reason"] == "nonzero_exit_137"
    assert any(f["type"] == "core_fallback_python" for f in report["quality_flags"])
    assert len(report["decisions"]) == report["spans"]

    # Unwritable store path raises cleanly on CLI compact (no silent data loss)
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("file", encoding="utf-8")
    bad_store = blocker / "tombstones.db"
    t = tmp_path / "t.jsonl"
    _write_transcript(t, "unwritable", turns=6)
    proc = subprocess.run(
        [
            sys.executable, "-m", "jev_compact", "compact",
            "--transcript", str(t),
            "--store", str(bad_store),
            "--scorer", "heuristic",
        ],
        capture_output=True, text=True, cwd=str(tmp_path),
        env=_cli_env(tmp_path, tmp_path / "state"),
        timeout=20,
    )
    assert proc.returncode == 2
    assert "keep-receipts:" in proc.stderr
