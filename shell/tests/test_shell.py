"""Offline tests for the shell. Mocked/recorded Decisions responses only;
no network, no keys (a fake key string is used to prove it never lands
in a request body). Run from ~/workspace/jev-compact-blood:
    python3 -m unittest discover -s shell/tests -v
"""
import json
import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from shell.cache import ScoreCache, highlight_version, prescore
from shell.pipeline import generate_synthetic, run_pipeline, run_pipeline_spans, segment
from shell.prefilter import collapse_log_lines, prefilter
from shell.redaction import redact
from shell.scorer import (
    FALLBACK_MODEL,
    PRIMARY_MODEL,
    FallbackScorer,
    HeuristicScorer,
    OpenRouterDecisionsScorer,
    PersistentTransport,
    ScorerUnavailable,
    build_request,
    parse_response,
)
from shell.spans import Span

HIGHLIGHT = "CURRENT WORK:\nIntent: fix parser tokeniser in src/parse.py"
FAKE_KEY = "sk-or-fakefakefakefakefake"
CORE = os.path.join(os.path.dirname(__file__), "..", "..", "blood", "compact-core")


def span(i, kind="assistant_text", text=None):
    return Span(id=f"s{i}", kind=kind, text=text or f"span {i} about parser",
                position=i)


def recorded_response(span_ids, rel_dist=None, load_dist=None, secret_p=None):
    """A recorded-shape Decisions response."""
    answers = []
    for sid in span_ids:
        answers.append({"id": f"{sid}:relevance_to_current",
                        "distribution": rel_dist or {"8": 0.75, "4": 0.25}})
        answers.append({"id": f"{sid}:load_bearing",
                        "distribution": load_dist or {"2": 0.5, "6": 0.5}})
        if secret_p is not None:
            answers.append({"id": f"{sid}:secret_detection",
                            "distribution": {"yes": secret_p,
                                             "no": 1 - secret_p}})
    return {"answers": answers}


class FakeTransport:
    """Records requests; returns a recorded response or raises."""

    def __init__(self, exc=None, secret_p=None):
        self.requests = []
        self._lock = threading.Lock()
        self.exc = exc
        self.secret_p = secret_p

    def post_json(self, path, body, headers):
        with self._lock:
            self.requests.append((path, body, headers))
        if self.exc:
            raise self.exc
        ids = sorted({k.split("__")[0] for k in body["questions"]})
        return recorded_response(ids, secret_p=self.secret_p)


class TestRequestShape(unittest.TestCase):
    def test_pinned_models(self):
        self.assertEqual(PRIMARY_MODEL, "typesafe/jev-1.16")
        self.assertEqual(FALLBACK_MODEL, "perplexity/pplx-decider-v1.3:free")

    def test_highlight_once_two_questions_per_span(self):
        spans = [span(i) for i in range(3)]
        req = build_request(PRIMARY_MODEL, spans, HIGHLIGHT, "v1")
        self.assertEqual(req["model"], PRIMARY_MODEL)
        self.assertEqual(json.dumps(req).count("fix parser tokeniser"), 1)
        self.assertIn("state", req)
        self.assertEqual(len(req["questions"]), 6)
        for q in req["questions"].values():
            self.assertEqual(q["type"], "score")
            self.assertEqual(len(q["criteria"]), 10)  # 0..9; 11 rejected by 13/15 models
        axes = {k.rsplit("__", 1)[1] for k in req["questions"]}
        self.assertEqual(axes, {"relevance_to_current", "load_bearing"})

    def test_optional_secret_noul_question(self):
        req = build_request(PRIMARY_MODEL, [span(0)], HIGHLIGHT,
                            include_secret_question=True)
        noul = [k for k, q in req["questions"].items()
                if q["type"] == "noul"]
        self.assertEqual(noul, ["s0__secret_detection"])

    def test_batches_capped_at_60(self):
        transport = FakeTransport()
        scorer = OpenRouterDecisionsScorer(
            PRIMARY_MODEL, transport=transport, api_key=FAKE_KEY)
        scorer.score([span(i) for i in range(130)], HIGHLIGHT)
        sizes = [len({k.split("__")[0] for k in r[1]["questions"]}) for r in transport.requests]
        self.assertEqual(sorted(sizes), [30, 50, 50])  # parallel: order varies
        self.assertTrue(all(s <= 60 for s in sizes))

    def test_key_in_header_never_in_body(self):
        transport = FakeTransport()
        scorer = OpenRouterDecisionsScorer(
            PRIMARY_MODEL, transport=transport, api_key=FAKE_KEY)
        scorer.score([span(0)], HIGHLIGHT)
        _path, body, headers = transport.requests[0]
        self.assertNotIn(FAKE_KEY, json.dumps(body))
        self.assertEqual(headers["Authorization"], f"Bearer {FAKE_KEY}")

    def test_no_key_no_call(self):
        transport = FakeTransport()
        scorer = OpenRouterDecisionsScorer(PRIMARY_MODEL, transport=transport)
        old = os.environ.pop("OPENROUTER_API_KEY", None)
        try:
            with self.assertRaises(ScorerUnavailable):
                scorer.score([span(0)], HIGHLIGHT)
        finally:
            if old is not None:
                os.environ["OPENROUTER_API_KEY"] = old
        self.assertEqual(transport.requests, [])


class TestParser(unittest.TestCase):
    def test_probability_weighted_expected_scores(self):
        # rel: 8*.75+4*.25 = 7 -> 7/9 ; load: 2*.5+6*.5 = 4 -> 4/9
        result = parse_response(recorded_response(["s0"]), ["s0"])
        self.assertAlmostEqual(result.scores["s0"][0], 7 / 9)
        self.assertAlmostEqual(result.scores["s0"][1], 4 / 9)

    def test_unnormalized_probabilities_and_options_shape(self):
        payload = {"answers": [
            {"id": "s0:relevance_to_current",
             "options": [{"value": 9, "probability": 3},
                         {"value": 0, "probability": 1}]},
            {"id": "s0:load_bearing", "probabilities": [0] * 5 + [1] + [0] * 4},
        ]}
        result = parse_response(payload, ["s0"])
        self.assertAlmostEqual(result.scores["s0"][0], 0.75)
        self.assertAlmostEqual(result.scores["s0"][1], 5 / 9)

    def test_noul_probability(self):
        result = parse_response(
            recorded_response(["s0"], secret_p=0.9), ["s0"])
        self.assertAlmostEqual(result.secret_probability["s0"], 0.9)

    def test_missing_answer_raises_not_zero(self):
        with self.assertRaises(ScorerUnavailable):
            parse_response({"answers": []}, ["s0"])

    def test_bare_score_one_is_one_ninth(self):
        payload = {"answers": [
            {"id": "s0:relevance_to_current", "score": 1},
            {"id": "s0:load_bearing", "score": 1},
        ]}
        result = parse_response(payload, ["s0"])
        self.assertAlmostEqual(result.scores["s0"][0], 1 / 9)
        self.assertAlmostEqual(result.scores["s0"][1], 1 / 9)

    def test_malformed_responses_raise_scorer_unavailable(self):
        bad_payloads = [
            [],
            {"answers": "nope"},
            {"answers": [{"id": "s0:relevance_to_current",
                          "distribution": {"x": 1.0}},
                         {"id": "s0:load_bearing", "distribution": {"5": 1.0}}]},
            {"answers": [{"id": "s0:relevance_to_current",
                          "distribution": {"inf": 1.0}},
                         {"id": "s0:load_bearing", "distribution": {"5": 1.0}}]},
            {"answers": [{"id": "s0:relevance_to_current",
                          "options": [{"value": 9}]},
                         {"id": "s0:load_bearing", "distribution": {"5": 1.0}}]},
            {"answers": [{"id": "s0:relevance_to_current", "score": "nan"},
                         {"id": "s0:load_bearing", "score": 3}]},
            {"answers": [{"id": "s0:relevance_to_current", "score": 3},
                         {"id": "s0:load_bearing", "score": 3},
                         {"id": "s0:secret_detection", "noul": "not-a-number"}]},
        ]
        for payload in bad_payloads:
            with self.assertRaises(ScorerUnavailable, msg=repr(payload)):
                parse_response(payload, ["s0"])


class TestFallbackChain(unittest.TestCase):
    def _remote(self, model, transport):
        return OpenRouterDecisionsScorer(model, transport=transport,
                                         api_key=FAKE_KEY)

    def test_primary_timeout_falls_to_fallback_model(self):
        primary = self._remote(PRIMARY_MODEL, FakeTransport(
            exc=ScorerUnavailable("decisions API unreachable: TimeoutError")))
        fallback = self._remote(FALLBACK_MODEL, FakeTransport())
        chain = FallbackScorer([primary, fallback, HeuristicScorer()])
        result = chain.score([span(0)], HIGHLIGHT)
        self.assertEqual(result.backend, FALLBACK_MODEL)
        self.assertEqual(result.attempts, [PRIMARY_MODEL, FALLBACK_MODEL])

    def test_both_remote_fail_falls_to_heuristic(self):
        boom = ScorerUnavailable("decisions API HTTP 500")
        chain = FallbackScorer([
            self._remote(PRIMARY_MODEL, FakeTransport(exc=boom)),
            self._remote(FALLBACK_MODEL, FakeTransport(exc=boom)),
            HeuristicScorer(),
        ])
        result = chain.score([span(0)], HIGHLIGHT)
        self.assertEqual(result.backend, "heuristic")
        self.assertIn("s0", result.scores)


class FakeConnection:
    def __init__(self):
        self.requests = []
        self.closed = False

    def request(self, method, path, body=None, headers=None):
        self.requests.append((method, path))

    def getresponse(self):

        class Resp:
            status = 200

            def read(self):
                return json.dumps({"answers": []}).encode()

        return Resp()

    def close(self):
        self.closed = True


class TestPersistentTransport(unittest.TestCase):
    def test_connection_reused_across_requests(self):
        made = []

        def factory():
            conn = FakeConnection()
            made.append(conn)
            return conn

        transport = PersistentTransport("https://example.invalid/api/v1",
                                        timeout=1.0, connection_factory=factory)
        transport.post_json("/decisions", {"a": 1}, {})
        transport.post_json("/decisions", {"a": 2}, {})
        self.assertEqual(len(made), 1)  # one pooled connection
        self.assertEqual(len(made[0].requests), 2)
        self.assertEqual(made[0].requests[0][1], "/api/v1/decisions")

    def test_timeout_becomes_scorer_unavailable(self):
        class SlowConnection(FakeConnection):
            def request(self, *a, **k):
                raise TimeoutError("timed out")

        transport = PersistentTransport(
            "https://example.invalid", timeout=0.01,
            connection_factory=SlowConnection)
        with self.assertRaises(ScorerUnavailable):
            transport.post_json("/decisions", {}, {})


SECRETS = [
    "sk-or-abcdefghijklmnopqrstuvwxyz012345",
    "sk-abcdefghijklmnopqrstuvwxyz012345",
    "ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789",
    "AKIAIOSFODNN7EXAMPLE",
    "xoxb-1234567890-abcdefghij",
    "AIzaSyA1234567890abcdefghijklmnopqrstu",
    "eyJ" + "hbGciOiJIUzI1NiJ9" + "." + "eyJzdWIiOiIxIn0" + "." + "signaturepart",  # synthetic JWT, split so secret scanners do not flag the fixture
]


class TestRedactionGate(unittest.TestCase):
    def test_secret_shapes_never_in_payload(self):
        for secret in SECRETS:
            s = span(0, "tool", f"config dump token {secret} end")
            req = build_request(PRIMARY_MODEL, [s], HIGHLIGHT,
                                include_secret_question=True)
            self.assertNotIn(secret, json.dumps(req), secret[:12])
            self.assertEqual(s.sensitivity, "redacted")

    def test_bearer_and_assignment(self):
        for text, secret in [
            ("Authorization: Bearer abcdefgh12345678", "abcdefgh12345678"),
            ("api_key = hunter2hunter2", "hunter2hunter2"),
            ('password: "correcthorsebatterystaple"',
             "correcthorsebatterystaple"),
        ]:
            s = span(0, "tool", text)
            req = build_request(PRIMARY_MODEL, [s], HIGHLIGHT)
            self.assertNotIn(secret, json.dumps(req))

    def test_highlight_is_redacted_before_request(self):
        secret = "sk-" + "B" * 24
        req = build_request(PRIMARY_MODEL, [span(0)],
                            f"CURRENT WORK: fix parser with {secret}")
        self.assertNotIn(secret, json.dumps(req))

    def test_http_base_url_requires_explicit_test_factory(self):
        with self.assertRaises(ValueError):
            PersistentTransport("http://example.invalid")

    def test_private_key_excludes_whole_excerpt(self):
        text = ("key follows\n-----BEGIN PRIVATE KEY-----\n"
                "MIIBsecretmaterial\n-----END PRIVATE KEY-----\nafter")
        s = span(0, "tool", text)
        req = build_request(PRIMARY_MODEL, [s], HIGHLIGHT)
        payload = json.dumps(req)
        self.assertNotIn("MIIBsecretmaterial", payload)
        self.assertNotIn("key follows", payload)
        self.assertEqual(s.sensitivity, "secret")

    def test_high_entropy_assignment_value(self):
        result = redact("session = aB3xY9kQ2mZ8pL5wR7tN4vC6")
        self.assertNotIn("aB3xY9kQ2mZ8pL5wR7tN4vC6", result.text)

    def test_plain_text_and_hashes_untouched(self):
        text = ("commit 5ddc653abcdef0123456789abcdef0123456789ab fixed "
                "src/parse.py, see version 1.2.3")
        result = redact(text)
        self.assertEqual(result.sensitivity, "none")
        self.assertEqual(result.text, text)


class TestCache(unittest.TestCase):
    def test_hit_miss_and_highlight_version_invalidation(self):
        cache = ScoreCache()
        spans = [span(i) for i in range(4)]
        first = prescore(spans, HIGHLIGHT, HeuristicScorer(), cache)
        self.assertEqual(first["scored_fresh"], 4)
        again = [span(i) for i in range(4)]  # same content, new objects
        second = prescore(again, HIGHLIGHT, HeuristicScorer(), cache)
        self.assertEqual(second["cache_hits"], 4)
        self.assertEqual(second["scored_fresh"], 0)
        changed = prescore([span(0)], "different highlight",
                           HeuristicScorer(), cache)
        self.assertEqual(changed["scored_fresh"], 1)
        stats = cache.stats()
        self.assertEqual(stats["hits"], 4)
        self.assertGreater(stats["misses"], 0)

    def test_json_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cache.json")
            cache = ScoreCache(path)
            prescore([span(0)], HIGHLIGHT, HeuristicScorer(), cache)
            reloaded = ScoreCache(path)
            result = prescore([span(0)], HIGHLIGHT, HeuristicScorer(),
                              reloaded)
            self.assertEqual(result["cache_hits"], 1)

    def test_highlight_version_stable(self):
        self.assertEqual(highlight_version(HIGHLIGHT),
                         highlight_version(HIGHLIGHT))
        self.assertNotEqual(highlight_version(HIGHLIGHT),
                            highlight_version(HIGHLIGHT + "!"))


class TestPrefilter(unittest.TestCase):
    def test_bands(self):
        spans = [
            span(0, "user_turn", "Constraint: never use staging, decided."),
            span(1, "tool", "config dump: flags={beta: true}"),
            span(2, "tool", "config dump: flags={beta: true}"),
            span(3, "assistant_text", "thinking about the parser layout"),
            span(4, "tool", "ERROR traceback in parser, failed"),
            span(5, "assistant_text", "tail one"),
            span(6, "assistant_text", "tail two"),
            span(7, "user_turn", "tail three"),
            span(8, "assistant_text", "tail four"),
        ]
        result = prefilter(spans, tail_keep=4)
        self.assertEqual(result.bands["s0"], "keep")       # user constraint
        self.assertGreaterEqual(spans[0].load_bearing, 0.8)
        self.assertEqual(result.bands["s1"], "drop")       # superseded dup
        self.assertEqual(spans[1].superseded_by, "s2")
        self.assertEqual(result.bands["s4"], "keep")       # unresolved error
        for tail in ("s5", "s6", "s7", "s8"):
            self.assertEqual(result.bands[tail], "keep")
        self.assertEqual([s.id for s in result.borderline], ["s2", "s3"])

    def test_resolved_error_is_borderline(self):
        spans = [
            span(0, "tool", "ERROR failed in parser"),
            span(1, "assistant_text", "fixed it, all green, root cause found"),
            span(2, "assistant_text", "next topic"),
            span(3, "assistant_text", "more"),
            span(4, "assistant_text", "more"),
            span(5, "assistant_text", "more"),
            span(6, "assistant_text", "more"),
        ]
        result = prefilter(spans, tail_keep=4)
        self.assertEqual(result.bands["s0"], "borderline")

    def test_log_collapse(self):
        text = "\n".join(["heartbeat ok"] * 10 + ["batch done"])
        collapsed, removed = collapse_log_lines(text)
        self.assertEqual(removed, 9)
        self.assertIn("heartbeat ok (x10)", collapsed)
        prose, removed = collapse_log_lines("a\nb\nc\nd")
        self.assertEqual((prose, removed), ("a\nb\nc\nd", 0))


class TestHeuristic(unittest.TestCase):
    def test_relevant_beats_irrelevant_and_deterministic(self):
        on = span(0, "assistant_text",
                  "parser tokeniser fix for src/parse.py error")
        off = span(1, "assistant_text", "lunch menu and weather chat")
        scorer = HeuristicScorer()
        first = scorer.score([on, off], HIGHLIGHT).scores
        second = scorer.score([on, off], HIGHLIGHT).scores
        self.assertEqual(first, second)
        self.assertGreater(first["s0"][0], first["s1"][0])


class TestPipelineStore(unittest.TestCase):
    def test_tombstone_stores_precollapse_original_and_redacts_secret(self):
        from mcp_restore.store import TombstoneStore
        secret = "sk-" + "C" * 24
        raw = ("heartbeat ok\nheartbeat ok\nheartbeat ok\n"
               f"Authorization: Bearer {secret}\nlast line")
        spans = [
            Span(id="s0", kind="tool", text=raw, position=0),
            Span(id="s1", kind="assistant_text", text="filler one", position=1),
            Span(id="s2", kind="assistant_text", text="filler two", position=2),
            Span(id="s3", kind="assistant_text", text="filler three", position=3),
            Span(id="s4", kind="assistant_text", text="tail one", position=4),
            Span(id="s5", kind="assistant_text", text="tail two", position=5),
            Span(id="s6", kind="assistant_text", text="tail three", position=6),
            Span(id="s7", kind="assistant_text", text="tail four", position=7),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            store = TombstoneStore(os.path.join(tmp, "tombstones.db"),
                                   project="test", allow_write=True)
            try:
                report = run_pipeline_spans(
                    spans, highlight_text=HIGHLIGHT, budget_tokens=1,
                    scorer=HeuristicScorer(), narrow_share=None,
                    store=store, session_id="s1")
                self.assertIn("s0", {d["id"] for d in report["decisions"]
                                     if d["decision"] == "tombstone"})
                listed = store.list(limit=100)
                self.assertGreater(listed["total"], 0)
                row = store.db.execute(
                    "SELECT verbatim, sensitivity, summary FROM tombstones "
                    "WHERE kind='tool'").fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(row["verbatim"].count("heartbeat ok"), 3)
                self.assertNotIn("(x3)", row["verbatim"])
                self.assertNotIn(secret, row["verbatim"])
                self.assertNotIn(secret, row["summary"])
                self.assertEqual(row["sensitivity"], "sensitive")
            finally:
                store.close()

    def test_total_timing_includes_segment_stage(self):
        transcript = "\n".join([
            "USER: Constraint: never use staging.",
            "ASSISTANT: parser tokeniser work on src/parse.py " * 5,
            "TOOL: output " * 20,
            "ASSISTANT: on it",
            "USER: continue",
            "ASSISTANT: done",
            "TOOL: ok",
            "ASSISTANT: tail",
        ])
        report = run_pipeline(transcript, budget_ratio=0.3)
        timings = report["timings_ms"]
        self.assertIn("segment_ms", timings)
        self.assertGreaterEqual(
            timings["total_ms"] + 0.001,
            timings["segment_ms"] + timings["prefilter_ms"] + timings["scoring_ms"],
        )


class TestEndToEnd(unittest.TestCase):
    def test_segment(self):
        spans = segment("USER: hi there\nASSISTANT: hello\ncontinued\n"
                        "TOOL: output")
        self.assertEqual([s.kind for s in spans],
                         ["user_turn", "assistant_text", "tool"])
        self.assertIn("continued", spans[1].text)

    @unittest.skipUnless(os.path.exists(CORE), "compact-core binary absent")
    def test_small_pipeline_through_blood_core(self):
        transcript = "\n".join([
            "USER: Constraint: never use the staging database.",
            "ASSISTANT: " + "filler about unrelated topics " * 40,
            "TOOL: " + "log output about billing " * 40,
            "ASSISTANT: parser tokeniser analysis for src/parse.py " * 5,
            "USER: fix the parser tokeniser now",
            "ASSISTANT: on it",
            "TOOL: running tests",
            "ASSISTANT: done soon",
        ])
        report = run_pipeline(transcript, budget_ratio=0.4)
        self.assertEqual(report["spans"], 8)
        self.assertEqual(len(report["decisions"]), 8)
        kept = {d["id"] for d in report["decisions"]
                if d["decision"] == "keep"}
        self.assertIn("s0", kept)  # pinned constraint survives
        self.assertLess(report["token_receipt"]["tokens_after"],
                        report["token_receipt"]["tokens_before"] + 50)
        for stage in ("segment_ms", "prefilter_ms", "scoring_ms",
                      "compact_core_ms", "total_ms"):
            self.assertIn(stage, report["timings_ms"])

    def test_synthetic_generator_reaches_target(self):
        transcript = generate_synthetic(20_000)
        spans = segment(transcript)
        self.assertGreaterEqual(sum(s.token_est for s in spans), 20_000)

    def test_score_cache_backend_scoping_corrupt_recovery_and_cap(self):
        import concurrent.futures
        from shell.cache import ScoreCache, prescore
        from shell.scorer import HeuristicScorer, ScoreResult, Scorer

        class FixedScorer(Scorer):
            name = "typesafe/jev-1.16"
            def score(self, spans, highlight_text, highlight_version=""):
                return ScoreResult(
                    scores={s.id: (0.91, 0.88) for s in spans},
                    backend=self.name,
                )

        with tempfile.TemporaryDirectory() as td:
            cpath = os.path.join(td, "score-cache.json")
            # 1. Corrupt file recovers cleanly without crashing
            with open(cpath, "w", encoding="utf-8") as fh:
                fh.write("{corrupt json")
            cache = ScoreCache(cpath, max_entries=3)
            self.assertTrue(cache.corrupt_recovered)

            # 2. Heuristic cache entry does not poison live scorer
            s0 = Span(id="s0", kind="assistant_text", text="important detail")
            st1 = prescore([s0], HIGHLIGHT, HeuristicScorer(), cache)
            self.assertEqual(st1["scored_fresh"], 1)
            st2 = prescore([s0], HIGHLIGHT, FixedScorer(), cache)
            self.assertEqual(st2["scored_fresh"], 1)
            self.assertAlmostEqual(s0.relevance, 0.91)
            # Re-running live scorer hits cache
            st3 = prescore([s0], HIGHLIGHT, FixedScorer(), cache)
            self.assertEqual(st3["cache_hits"], 1)
            self.assertEqual(st3["scored_fresh"], 0)

            # 3. Max entries cap trims oldest on put/save
            for i in range(1, 6):
                cache.put(Span(id=f"s{i}", kind="tool", text=f"item {i}"),
                          "hl", 0.5, 0.5, "heuristic")
            cache.save()
            reloaded = ScoreCache(cpath, max_entries=3)
            self.assertLessEqual(reloaded.stats()["entries"], 3)

            # 4. Concurrent saves never collide on shared .tmp filename
            def save_worker(i):
                wc = ScoreCache(cpath)
                wc.put(Span(id=f"w{i}", kind="tool", text=f"worker {i}"),
                       "hl", 0.4, 0.4, "heuristic")
                wc.save()

            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(save_worker, range(16)))
            final = ScoreCache(cpath)
            self.assertFalse(final.corrupt_recovered)


if __name__ == "__main__":
    unittest.main()
