"""Tests for SlotPool concurrency limiting, tolerant JSONL, chunking, and warm."""
from __future__ import annotations

import concurrent.futures
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from jev_compact.transcript import load_with_stats
from shell.pipeline import HIGHLIGHT, run_pipeline_spans
from shell.slot_pool import SlotPool
from shell.scorer import (
    FallbackScorer,
    HeuristicScorer,
    OpenRouterDecisionsScorer,
    ScorerUnavailable,
)
from shell.spans import Span

REPO = Path(__file__).resolve().parents[1].parent


def test_slot_pool_bounds_parallel_holders_and_releases_on_error(tmp_path: Path):
    pool = SlotPool(max_slots=2, lock_dir=tmp_path / "locks")
    active = 0
    peak = 0
    guard = threading.Lock()

    def worker(i: int) -> int:
        nonlocal active, peak
        with pool.slot(timeout=5.0):
            with guard:
                active += 1
                peak = max(peak, active)
            time.sleep(0.03)
            with guard:
                active -= 1
            if i == 2:
                raise RuntimeError("boom")
        return i

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(worker, i) for i in range(6)]
        ok = 0
        errs = 0
        for f in futs:
            try:
                f.result()
                ok += 1
            except RuntimeError:
                errs += 1
    assert ok == 5
    assert errs == 1
    assert peak <= 2
    # All slots released after errors
    with pool.slot(timeout=0.5):
        pass


def test_slot_pool_timeout_falls_back_to_heuristic(tmp_path: Path):
    pool = SlotPool(max_slots=1, lock_dir=tmp_path / "locks")

    class DummyTransport:
        def post_json(self, path, body, headers):
            raise AssertionError("should not reach transport when slot is held")

    remote = OpenRouterDecisionsScorer(
        "typesafe/jev-1.16",
        transport=DummyTransport(),
        api_key="test-key",
        concurrency=1,
        max_retries_429=0,
        slot_pool=pool,
        slot_timeout=0.08,
    )
    chain = FallbackScorer([remote, HeuristicScorer()])
    spans = [Span(id="s0", kind="assistant_text", text="parser tokeniser work")]
    with pool.slot(timeout=1.0):
        res = chain.score(spans, HIGHLIGHT)
    assert res.backend == "heuristic"
    assert "s0" in res.scores


def test_retry_after_honored_on_429():
    sleeps: list[float] = []

    class Flaky429:
        def __init__(self):
            self.calls = 0

        def post_json(self, path, body, headers):
            self.calls += 1
            if self.calls == 1:
                raise ScorerUnavailable("rate limited", status=429, retry_after=1.5)
            return {
                "answers": {
                    q: {"score": 7}
                    for q in body["questions"]
                }
            }

    tr = Flaky429()
    scorer = OpenRouterDecisionsScorer(
        "typesafe/jev-1.16",
        transport=tr,
        api_key="test-key",
        concurrency=1,
        max_retries_429=2,
        sleep=sleeps.append,
    )
    res = scorer.score([Span(id="s0", kind="assistant_text", text="hello")], HIGHLIGHT)
    assert tr.calls == 2
    assert sleeps == [1.5]
    assert "s0" in res.scores


def test_tolerant_jsonl_loader_counts_truncated_trailing_line(tmp_path: Path):
    p = tmp_path / "live.jsonl"
    p.write_text(
        json.dumps({"role": "user", "content": "first turn"}) + "\n"
        + json.dumps({"role": "assistant", "content": "second turn"}) + "\n"
        + '{"role": "tool", "content": "half written',
        encoding="utf-8",
    )
    events, stats = load_with_stats(p)
    assert len(events) == 2
    assert stats["total_lines"] == 3
    assert stats["skipped_lines"] == 1


def test_chunk_guard_preserves_all_spans_and_tail(tmp_path: Path):
    spans = [
        Span(
            id=f"s{i}",
            kind="user_turn" if i % 5 == 0 else "tool",
            text=f"span {i} parser tokeniser payload " * 12,
            position=i,
        )
        for i in range(40)
    ]
    report = run_pipeline_spans(
        spans,
        highlight_text=HIGHLIGHT,
        budget_ratio=0.30,
        narrow_share=0.15,
        tail_keep=4,
        chunk_max_spans=12,
        include_text=True,
    )
    assert report["chunked"] is True
    assert report["chunk_count"] >= 3
    assert len(report["decisions"]) == report["spans"]
    kept = {d["id"] for d in report["decisions"] if d["decision"] == "keep"}
    # Global tail spans survive
    for tail_sp in spans[-4:]:
        assert tail_sp.id in kept


def test_warm_populates_cache_for_subsequent_compact(tmp_path: Path):
    t = tmp_path / "sess.jsonl"
    rows = [
        {"role": "user", "content": f"task step {i} on parser tokeniser"}
        if i % 2 == 0
        else {"role": "tool", "content": f"tool output {i} " * 20}
        for i in range(20)
    ]
    t.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    store = tmp_path / "state" / "tombstones.db"
    env = {
        "PYTHONPATH": f"{REPO}:{REPO / 'src'}",
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
    }
    w = subprocess.run(
        [
            sys.executable, "-m", "jev_compact", "warm",
            "--transcript", str(t), "--store", str(store),
            "--scorer", "heuristic", "--json",
        ],
        capture_output=True, text=True, cwd=str(tmp_path), env=env,
    )
    assert w.returncode == 0, w.stderr
    w_stats = json.loads(w.stdout)
    assert not store.exists()  # warm never writes tombstones

    c = subprocess.run(
        [
            sys.executable, "-m", "jev_compact", "compact",
            "--transcript", str(t), "--store", str(store),
            "--scorer", "heuristic", "--budget-ratio", "0.25", "--json",
        ],
        capture_output=True, text=True, cwd=str(tmp_path), env=env,
    )
    assert c.returncode == 0, c.stderr
    c_report = json.loads(c.stdout)
    assert c_report["scoring"]["scored_fresh"] == 0
    assert c_report["scoring"]["cache_hits"] == w_stats["scored_fresh"] + w_stats["cache_hits"]
