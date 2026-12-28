"""Eval harness tests: corpus integrity, BM25 narrowing, arms sanity.
Full loss/stress runs are eval/loss.py and eval/stress.py (minutes);
these are the fast invariants."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from corpus import CLASSES, make_instance  # noqa: E402
from arms import jev_arm, truncation_arm  # noqa: E402
from shell.bm25 import BM25, narrow, tokenize  # noqa: E402
from shell.spans import Span  # noqa: E402


class CorpusTest(unittest.TestCase):
    def test_needles_planted_and_fakes_absent(self):
        inst = make_instance(123)
        text = "\n".join(s["text"] for s in inst.spans)
        self.assertEqual(len(inst.needles), len(CLASSES) * 6)
        for nd in inst.needles:
            self.assertIn(nd.exact, text)
        for fake in inst.fake_needles:
            self.assertNotIn(fake, text)

    def test_deterministic(self):
        a, b = make_instance(7), make_instance(7)
        self.assertEqual([n.exact for n in a.needles],
                         [n.exact for n in b.needles])


class BM25Test(unittest.TestCase):
    def test_relevant_doc_scores_higher(self):
        docs = [tokenize("parser tokeniser error fix"),
                tokenize("billing webhook invoice total")]
        bm25 = BM25(docs)
        q = tokenize("parser tokeniser")
        self.assertGreater(bm25.score(q, 0), bm25.score(q, 1))

    def test_narrow_share_and_exempt(self):
        spans = [Span(id=f"s{i}", kind="tool",
                      text=f"parser tokeniser filler {i}. " * 10,
                      position=i) for i in range(100)]
        spans.append(Span(id="s100", kind="user_turn",
                          text="Constraint: never use staging.",
                          position=100))
        result = narrow(spans, "parser tokeniser error", target_share=0.15)
        self.assertLessEqual(len(result.to_scorer), 20)
        self.assertEqual(len(result.to_scorer)
                         + len(result.decided_locally), 101)
        for s in result.decided_locally:
            self.assertIsNotNone(s.relevance)
            self.assertIsNotNone(s.load_bearing)


CORE = os.environ.get("KEEP_RECEIPTS_CORE") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))), "blood", "compact-core")


class ArmsTest(unittest.TestCase):
    @unittest.skipUnless(os.path.exists(CORE),
                         "compact-core binary absent (build blood core)")
    def test_jev_beats_truncation_small(self):
        inst = make_instance(99, n_spans=200, needles_per_class=3)
        jev = jev_arm(
            inst.spans, inst.highlight, 0.25, narrow_share=0.15, require_core=True
        )
        self.assertEqual(jev["core_engine"], "blood")
        trunc = truncation_arm(inst.spans, inst.highlight, 0.25)
        jev_hits = sum(1 for n in inst.needles if n.exact in jev["text"])
        trunc_hits = sum(1 for n in inst.needles if n.exact in trunc["text"])
        self.assertGreater(jev_hits, trunc_hits)
        # Splitting giant spans adds decisions; every original span is
        # represented by >=1 sub-span.
        self.assertGreaterEqual(len(jev["decisions"]), len(inst.spans))

    def test_live_scorer_injection_and_redaction_breakdown(self):
        import tempfile
        from loss import main as loss_main, run_loss
        from scorecard import build_scorecard
        from shell.scorer import ScoreResult, Scorer

        class MockLiveScorer(Scorer):
            name = "typesafe/jev-1.16"

            def score(self, spans, highlight_text, highlight_version=""):
                return ScoreResult(
                    scores={s.id: (0.85, 0.85) for s in spans},
                    backend=self.name,
                )

        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "loss.json")
            rep = run_loss(
                scorer=MockLiveScorer(),
                scorer_mode="live",
                model_label="typesafe/jev-1.16",
                seeds=[20261226],
                budgets=[0.25],
                out_path=out_path,
            )
            self.assertEqual(rep["scorer_mode"], "live")
            self.assertIn("redaction_breakdown", rep)
            fake_stress = {
                "scale": [
                    {
                        "target_tokens": 1_000_000,
                        "tokens_before": 1_000_000,
                        "cold_sec_per_1m": 1.0,
                        "warm_sec_per_1m": 0.8,
                        "warm_p95_sec_per_1m": 0.85,
                        "warm_repeats": 5,
                        "peak_rss_mb": 75.0,
                    }
                ]
            }
            sc = build_scorecard(rep, fake_stress)
            self.assertEqual(sc["scorer_mode"], "live")
            self.assertIn("typesafe/jev-1.16", sc["gates"][0]["status"])

            # --scorer live without OPENROUTER_API_KEY fails cleanly (exit 2)
            old_key = os.environ.pop("OPENROUTER_API_KEY", None)
            old_cred = os.environ.get("KEEP_RECEIPTS_CREDENTIALS")
            os.environ["KEEP_RECEIPTS_CREDENTIALS"] = os.path.join(td, "no-cred.env")
            try:
                rc = loss_main(["--scorer", "live", "--instances", "1", "--out", out_path])
                self.assertEqual(rc, 2)
            finally:
                if old_key is not None:
                    os.environ["OPENROUTER_API_KEY"] = old_key
                if old_cred is None:
                    os.environ.pop("KEEP_RECEIPTS_CREDENTIALS", None)
                else:
                    os.environ["KEEP_RECEIPTS_CREDENTIALS"] = old_cred


if __name__ == "__main__":
    unittest.main()
