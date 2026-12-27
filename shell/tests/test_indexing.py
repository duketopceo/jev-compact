"""Indexing-rule fixes 2026-12-26: pin cap, split, bm25 band,
full-text gate, batched store."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

from mcp_restore.store import StoreError, TombstoneStore
from shell.bm25 import marker_load, narrow
from shell.pins import enforce_pin_budget
from shell.redaction import gate_span
from shell.spans import Span
from shell.split import split_giant_spans


def span(i, kind, text, rel=None, load=None):
    s = Span(id=f"s{i}", kind=kind, text=text, position=i)
    s.relevance, s.load_bearing = rel, load
    return s


class TestPinBudget(unittest.TestCase):
    def test_cap_demotes_lowest_relevance_first(self):
        spans = [span(i, "tool", "x" * 400, rel=i / 10, load=0.95)
                 for i in range(10)]
        spans += [span(10 + i, "tool", "tail", rel=1.0, load=0.5)
                  for i in range(4)]
        rep = enforce_pin_budget(spans, budget_tokens=1000, tail_keep=4)
        self.assertLessEqual(rep["pin_tokens_after"], rep["pin_cap_tokens"])
        self.assertGreater(rep["demoted_count"], 0)
        # highest relevance pin survives
        self.assertEqual(spans[9].load_bearing, 0.95)
        self.assertEqual(spans[0].load_bearing, 0.79)

    def test_under_cap_untouched(self):
        spans = [span(0, "user_turn", "never x", rel=0.9, load=0.95)]
        rep = enforce_pin_budget(spans, budget_tokens=100000, tail_keep=0)
        self.assertEqual(rep["demoted_count"], 0)


class TestSplit(unittest.TestCase):
    def test_reassembly_byte_identical_and_ids(self):
        big = ("para never do this. " * 200 + "\n\n" + "line\n" * 2000
               + "x" * 9000)
        out = split_giant_spans([span(0, "user_turn", big),
                                 span(1, "tool", "small")])
        self.assertEqual("".join(s.text for s in out[:-1]), big)
        self.assertEqual([s.id for s in out],
                         [f"s{i}" for i in range(len(out))])
        self.assertLessEqual(max(s.token_est for s in out), 512)
        self.assertEqual(out[0].meta["parent_id"], "s0")

    def test_small_spans_untouched(self):
        out = split_giant_spans([span(0, "tool", "hello world")])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].meta["parent_id"], "s0")


class TestBm25(unittest.TestCase):
    def test_local_load_never_pins(self):
        s = span(0, "user_turn",
                 "never constraint error failed src/parse.py v1.2.3")
        self.assertLessEqual(marker_load(s), 0.79)
        self.assertGreaterEqual(marker_load(s, legacy=True), 0.8)

    def test_band_hard_capped(self):
        spans = [span(i, "tool", f"error failed never item {i} src/a.py")
                 for i in range(200)]
        res = narrow(spans, "unrelated highlight terms", target_share=0.15)
        self.assertLessEqual(len(res.to_scorer), 30)
        # Legacy forced override: marker spans with low BM25 all go.
        mixed = [span(i, "tool", "error failed never src/a.py")
                 for i in range(100)]
        mixed += [span(100 + i, "tool",
                       "unrelated highlight terms " * 5)
                  for i in range(100)]
        legacy = narrow(mixed, "unrelated highlight terms",
                        target_share=0.15, legacy=True)
        self.assertGreater(len(legacy.to_scorer), 30)


class TestGateFullText(unittest.TestCase):
    def test_secret_beyond_excerpt_flagged(self):
        secret = "sk-" + "1234567890abcdefghij"
        text = "filler " * 400 + f"api_key={secret}" + " tail" * 50
        s = span(0, "tool", text)
        gate_span(s)
        self.assertNotEqual(s.sensitivity, "none")

    def test_mid_span_private_key_withheld(self):
        text = ("filler " * 400
                + "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----")
        s = span(0, "tool", text)
        result = gate_span(s)
        self.assertTrue(result.excluded)
        self.assertEqual(s.sensitivity, "secret")


class TestStoreMany(unittest.TestCase):
    def test_atomic_rollback_and_order(self):
        with tempfile.TemporaryDirectory() as d:
            store = TombstoneStore(os.path.join(d, "s.db"),
                                   project="p", allow_write=True)
            items = [dict(verbatim=f"text {i}", summary=f"s{i}")
                     for i in range(50)]
            receipts = store.store_many(items)
            self.assertEqual(len(receipts), 50)
            bad = [dict(verbatim="ok", summary="ok"),
                   dict(verbatim="", summary="bad")]
            with self.assertRaises(StoreError):
                store.store_many(bad)
            self.assertEqual(store.search("", limit=50)["count"], 50)

    def test_write_gating(self):
        with tempfile.TemporaryDirectory() as d:
            store = TombstoneStore(os.path.join(d, "s.db"), project="p")
            with self.assertRaises(StoreError):
                store.store_many([dict(verbatim="x", summary="y")])


if __name__ == "__main__":
    unittest.main()
