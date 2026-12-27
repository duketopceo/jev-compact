"""Parallel dispatch, rubric, flags, model config tests. Offline only."""
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from shell.flags import compute_flags, format_flags_summary
from shell.pipeline import run_pipeline
from shell.scorer import (
    FallbackScorer,
    OpenRouterDecisionsScorer,
    ScorerUnavailable,
    default_scorer,
    resolve_model,
)
from shell.spans import Span

HIGHLIGHT = "CURRENT WORK:\nIntent: fix parser tokeniser in src/parse.py"
CORE = os.environ.get("KEEP_RECEIPTS_CORE") or os.path.join(
    os.path.dirname(__file__), "..", "..", "blood", "compact-core")


def span(i, kind="assistant_text", text=None):
    return Span(id=f"s{i}", kind=kind, text=text or f"span {i} parser",
                position=i)


class SlowTransport:
    """Deterministic scores, artificial latency, optional failure set."""

    def __init__(self, delay=0.05, fail_first_ids=(), fail_429_times=0):
        self.delay = delay
        self.fail_first_ids = set(fail_first_ids)
        self.fail_429_times = fail_429_times
        self.calls = 0
        self._lock = threading.Lock()

    def post_json(self, path, body, headers):
        time.sleep(self.delay)
        ids = sorted({k.split("__")[0] for k in body["questions"]},
                     key=lambda x: int(x[1:]))
        with self._lock:
            self.calls += 1
            if self.fail_429_times:
                self.fail_429_times -= 1
                raise ScorerUnavailable("decisions API HTTP 429", status=429)
        if ids and ids[0] in self.fail_first_ids:
            raise ScorerUnavailable("decisions API HTTP 500", status=500)
        answers = []
        for sid in ids:
            n = int(sid[1:])
            answers.append({"id": f"{sid}__relevance_to_current",
                            "distribution": {str(n % 10): 1.0}})
            answers.append({"id": f"{sid}__load_bearing",
                            "distribution": {str((n * 3) % 10): 1.0}})
        return {"answers": answers, "usage": {"total_tokens": 100}}


def remote(transport, concurrency):
    return OpenRouterDecisionsScorer(
        "jev", transport=transport, api_key="test", batch_size=10,
        concurrency=concurrency, sleep=lambda s: None)


class TestParallel(unittest.TestCase):
    def test_parallel_identical_to_sequential_and_faster(self):
        spans = [span(i) for i in range(80)]  # 8 batches of 10
        t0 = time.perf_counter()
        seq = remote(SlowTransport(), 1).score(spans, HIGHLIGHT)
        seq_s = time.perf_counter() - t0
        t0 = time.perf_counter()
        par = remote(SlowTransport(), 8).score(spans, HIGHLIGHT)
        par_s = time.perf_counter() - t0
        self.assertEqual(seq.scores, par.scores)
        self.assertEqual(list(par.scores), [f"s{i}" for i in range(80)])
        self.assertEqual(par.batch_stats["concurrency"], 8)
        self.assertLess(par_s, seq_s / 2)

    def test_partial_batch_failure_raises_and_retries_next_model(self):
        spans = [span(i) for i in range(30)]  # batches s0.., s10.., s20..
        failing = remote(SlowTransport(delay=0, fail_first_ids={"s10"}), 4)
        with self.assertRaises(ScorerUnavailable) as ctx:
            failing.score(spans, HIGHLIGHT)
        self.assertIn("1/3 batches", str(ctx.exception))

        healthy = remote(SlowTransport(delay=0), 4)
        result = FallbackScorer([failing, healthy]).score(spans, HIGHLIGHT)
        self.assertEqual(result.attempts,
                         [failing.name, healthy.name])
        self.assertEqual(len(result.scores), 30)
        self.assertEqual(result.flags, [])
        self.assertEqual(result.batch_stats["batch_failures"], 0)

    def test_all_batches_fail_raises_for_chain(self):
        spans = [span(i) for i in range(10)]
        with self.assertRaises(ScorerUnavailable):
            remote(SlowTransport(delay=0, fail_first_ids={"s0"}), 2
                   ).score(spans, HIGHLIGHT)

    def test_429_backoff_then_success(self):
        transport = SlowTransport(delay=0, fail_429_times=2)
        result = remote(transport, 1).score([span(0)], HIGHLIGHT)
        self.assertIn("s0", result.scores)
        self.assertEqual(transport.calls, 3)


class TestModelConfig(unittest.TestCase):
    def test_aliases(self):
        self.assertEqual(resolve_model("liquid", "x"), "liquid/d1.3")
        self.assertEqual(resolve_model("gemini", "x"),
                         "google/gemini-decision-2")
        self.assertEqual(resolve_model("perplexity", "x"),
                         "perplexity/pplx-decider-v1.3:free")
        self.assertEqual(resolve_model("custom/model-1", "x"),
                         "custom/model-1")
        self.assertEqual(resolve_model(None, "x"), "x")

    def test_env_config(self):
        old = {k: os.environ.get(k) for k in
               ("JEV_MODEL_PRIMARY", "JEV_MODEL_FALLBACK", "JEV_CONCURRENCY")}
        os.environ.update(JEV_MODEL_PRIMARY="liquid",
                          JEV_MODEL_FALLBACK="jev", JEV_CONCURRENCY="4")
        try:
            chain = default_scorer()
            self.assertEqual([b.name for b in chain.backends],
                             ["liquid/d1.3", "typesafe/jev-1.16",
                              "heuristic"])
            self.assertEqual(chain.backends[0].concurrency, 4)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


class TestFlags(unittest.TestCase):
    def test_all_flag_types(self):
        spans = [
            span(0, "user_turn", "never use staging, decided"),
            span(1, "assistant_text", "old fact"),
            span(2, "assistant_text", "new fact"),
            span(3, "tool", "secret-shaped"),
            span(4, "assistant_text", "pinned thing"),
            span(5, "assistant_text", "disagreed"),
        ]
        spans[1].superseded_by = "s2"
        decisions = [{"id": f"s{i}", "decision": d} for i, d in enumerate(
            ["tombstone", "keep", "tombstone", "tombstone", "keep", "keep"])]
        flags = compute_flags(
            spans, decisions,
            pins={"demoted_ids": ["s4"]},
            survival_by_kind={"assistant_text":
                              {"total": 100, "kept": 7, "kept_pct": 0.07}},
            local_scored_ids={"s3"},
            model_scores={"s5": (0.95, 0.9)},
            heuristic_scores={"s5": (0.1, 0.2)},
            store_map={"s0": "abc123"})
        types = {f["type"] for f in flags}
        self.assertEqual(types, {
            "user_constraint_tombstoned",
            "superseded_kept_replacement_dropped",
            "assistant_survival_low", "pin_overflow_demoted",
            "redaction_gated_local_scored",
            "model_heuristic_disagreement"})
        for f in flags:
            self.assertIn("reason", f)
            self.assertIn("restore_pointer", f)
        by_type = {f["type"]: f for f in flags}
        self.assertEqual(
            by_type["user_constraint_tombstoned"]["restore_pointer"],
            "restore:abc123")
        summary = format_flags_summary(flags)
        self.assertIn("quality flags: 6", summary)

    def test_both_kept_unmarked(self):
        spans = [span(0), span(1)]
        spans[0].superseded_by = "s1"
        flags = compute_flags(spans, [{"id": "s0", "decision": "keep"},
                                      {"id": "s1", "decision": "keep"}])
        self.assertEqual([f["type"] for f in flags],
                         ["superseded_both_kept_unmarked"])

    @unittest.skipUnless(os.path.exists(CORE),
                         "compact-core binary absent (build blood core)")
    def test_pipeline_emits_flags(self):
        from shell.pipeline import generate_synthetic
        report = run_pipeline(generate_synthetic(20_000), budget_ratio=0.1,
                              core_path=CORE)
        self.assertIn("quality_flags", report)
        self.assertIn("quality flags", report["quality_flags_summary"])


if __name__ == "__main__":
    unittest.main()
