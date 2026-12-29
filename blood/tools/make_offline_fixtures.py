#!/usr/bin/env python3
"""Generate offline-pipeline fixtures from the Python shell stages.

Each expected file is the full deterministic offline path: split -> prefilter
-> BM25 narrow -> heuristic score -> pin budget -> core. Redaction stays in the
Python security shell and is not part of this fixture set.
"""
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).parent.parent
REPO = ROOT.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(ROOT))
from shell import core as pycore  # noqa: E402
from shell.bm25 import narrow  # noqa: E402
from shell.pins import enforce_pin_budget  # noqa: E402
from shell.prefilter import prefilter  # noqa: E402
from shell.scorer import HeuristicScorer  # noqa: E402
from shell.spans import Span  # noqa: E402
from shell.split import split_giant_spans  # noqa: E402

FIX = ROOT / "fixtures"
FIX.mkdir(exist_ok=True)


def raw(i, kind, text, tokens=None):
    s = {"id": f"raw{i}", "kind": kind, "text": text}
    if tokens is not None:
        s["token_est"] = tokens
    return s


def expected_for(inp):
    spans = []
    for i, item in enumerate(inp["spans"]):
        spans.append(Span(id=item["id"], kind=item.get("kind", "other"),
                          text=item.get("text", ""),
                          token_est=item.get("token_est"), position=i))
    tail_keep = int(inp.get("tail_keep", 4))
    highlight = inp.get("highlight_text", "")
    narrow_share = float(inp.get("narrow_share", 0.15))
    pin_share = float(inp.get("pin_share", 0.60))
    budget = int(inp["budget_tokens"])
    spans = split_giant_spans(spans)
    pre = prefilter(spans, tail_keep=tail_keep)
    nar = narrow(pre.borderline, highlight, target_share=narrow_share,
                 legacy=False)
    heur = HeuristicScorer().score(nar.to_scorer, highlight)
    for span in nar.to_scorer:
        span.relevance, span.load_bearing = heur.scores[span.id]
        if (span.load_bearing or 0) >= 0.8 and "pin_source" not in span.meta:
            span.meta["pin_source"] = "heuristic"
    pins = enforce_pin_budget(spans, budget, tail_keep=tail_keep,
                              pin_share=pin_share)
    core_in = {"budget_tokens": budget, "tail_keep": tail_keep,
               "highlight_text": highlight,
               "spans": [s.to_core_dict() for s in spans]}
    out = pycore.compact(core_in)
    out["prefilter"] = pre.stats()
    out["narrowing"] = nar.stats(len(spans))
    out["pins"] = pins
    out["scores"] = {
        s.id: [float(s.relevance), float(s.load_bearing)] for s in spans
    }
    out["to_scorer_ids"] = [s.id for s in nar.to_scorer]
    return out


CASES = {}

# Repeated log line, exact duplicates, unresolved error, constraints, tail.
log = "\n".join([
    "boot ok",
    "heartbeat ok",
    "heartbeat ok",
    "heartbeat ok",
    "heartbeat ok",
    "loaded module auth",
    "ready",
])
CASES["13-offline-prefilter"] = {
    "mode": "offline", "budget_tokens": 260, "tail_keep": 4,
    "highlight_text": "CURRENT WORK: fix parser error in src/parse.py",
    "spans": [
        raw(0, "tool", log),
        raw(1, "assistant_text", "I will inspect the parser in src/parse.py now."),
        raw(2, "assistant_text", "I will inspect the parser in src/parse.py now."),
        raw(3, "user_turn", "Never use the staging database for tests; remember that constraint."),
        raw(4, "tool", "ERROR: parser crashed while reading input"),
        raw(5, "assistant_text", "That error was resolved after a clean retry."),
        raw(6, "tool", "ERROR: old issue in legacy input"),
        raw(7, "other", "   \n  "),
        raw(8, "assistant_text", "Continuing with parser cleanup and validation."),
        raw(9, "user_turn", "Please keep going and report the result."),
        raw(10, "assistant_text", "Final parser check passed."),
    ],
}

# Giant spans exercising blank-line, newline, sentence, and fixed-chunk splits.
para = ("Parser paragraph alpha. Keep this sentence about source paths. " * 38)
line_block = "\n".join(f"line {i}: parser detail src/mod{i}.py" for i in range(90))
sentence_block = ". ".join(
    f"Sentence {i} talks about parser fix number {i}" for i in range(120)) + "."
solid = ("abcdefghijklmnopqrstuvwxyz0123456789" * 80)
CASES["14-offline-split-unicode"] = {
    "mode": "offline", "budget_tokens": 900, "tail_keep": 4,
    "highlight_text": "CURRENT WORK: parser fix in src/mod7.py café",
    "spans": [
        raw(0, "user_turn", "Please review the parser output carefully. Café 日本語"),
        raw(1, "tool", para + "Café 日本語 parser detail. " * 5),
        raw(2, "tool", line_block),
        raw(3, "assistant_text", sentence_block),
        raw(4, "other", solid),
        raw(5, "assistant_text", "Recent tail one café parser"),
        raw(6, "tool", "Recent tail two parser"),
        raw(7, "assistant_text", "Recent tail three"),
        raw(8, "user_turn", "Recent tail four"),
    ],
}

# Marker exemption in BM25 narrowing, heuristic pins, and pin-budget demotion.
CASES["15-offline-pins-narrow"] = {
    "mode": "offline", "budget_tokens": 120, "tail_keep": 2,
    "pin_share": 0.20, "narrow_share": 0.15,
    "highlight_text": "CURRENT WORK: deployment config parser repair",
    "spans": [
        raw(0, "user_turn", "Always pin config/app.toml version v1.2.3 before deploy."),
        raw(1, "assistant_text", "Deployment note discusses parser repair in config/app.toml."),
        raw(2, "tool", "assert_equal failed in parser config test"),
        raw(3, "assistant_text", "Pinned config parser decision recorded here."),
        raw(4, "tool", "ordinary deployment log output without markers"),
        raw(5, "assistant_text", "Parser repair notes for deployment configuration."),
        raw(6, "tool", "ERROR: deployment exited with exit code 2"),
        raw(7, "user_turn", "Never drop the deployment constraint for parser config."),
        raw(8, "assistant_text", "Old resolved note."),
        raw(9, "assistant_text", "Recent tail deployment note."),
        raw(10, "user_turn", "Recent tail request."),
    ],
}

# Recursive splitting across blank-line, newline, sentence, and fixed chunks.
half_a = ("Sentence about parser deep detail and café 日本語. " * 58)
half_b = ("Another parser sentence with source path src/deep.py. " * 58)
section_a = half_a + "\n" + half_b
section_lines = "\n".join(
    f"deep line {i}: parser config check src/deep{i}.py" for i in range(110))
section_solid = ("0123456789abcdefghijklmnopqrstuvwxyz" * 95)
deep_text = section_a + "\n\n" + section_lines + "\n\n" + section_solid
CASES["16-offline-split-deep"] = {
    "mode": "offline", "budget_tokens": 1500, "tail_keep": 3,
    "highlight_text": "CURRENT WORK: parser deep detail src/deep.py",
    "spans": [
        raw(0, "tool", deep_text),
        raw(1, "assistant_text", "Deep parser summary."),
        raw(2, "assistant_text", "Deep tail one."),
        raw(3, "user_turn", "Deep tail two."),
    ],
}

# Empty transcript with defaults and zero-span stage stats.
CASES["17-offline-empty"] = {
    "mode": "offline", "budget_tokens": 10,
    "highlight_text": "h", "spans": [],
}

# Mixed pin sources: prefilter constraint, prefilter error, heuristic, demotion.
CASES["18-offline-pin-sources"] = {
    "mode": "offline", "budget_tokens": 100, "tail_keep": 2,
    "pin_share": 0.20, "narrow_share": 1.0,
    "highlight_text": "CURRENT WORK: parser config repair",
    "spans": [
        raw(0, "user_turn", "Never use staging for parser config."),
        raw(1, "tool", "ERROR: parser config failed"),
        raw(2, "assistant_text", "pinned path config/parser.toml parser repair"),
        raw(3, "assistant_text", "pinned path src/other.toml parser notes"),
        raw(4, "assistant_text", "ordinary parser note about deployment config"),
        raw(5, "tool", "assert_equal failure in parser config test"),
        raw(6, "assistant_text", "Parser test result summary."),
        raw(7, "assistant_text", "Tail parser one."),
        raw(8, "user_turn", "Tail parser two."),
    ],
}

# tail_keep=0, exact dedupe, empty span, and constraint keep.
CASES["19-offline-tail-zero"] = {
    "mode": "offline", "budget_tokens": 40, "tail_keep": 0,
    "pin_share": 0.50,
    "highlight_text": "CURRENT WORK: parser duplicate cleanup",
    "spans": [
        raw(0, "tool", "duplicate parser tool output"),
        raw(1, "tool", "duplicate parser tool output"),
        raw(2, "other", "   "),
        raw(3, "user_turn", "Must keep parser constraint pinned here."),
        raw(4, "assistant_text", "normal parser cleanup note for budget check"),
    ],
}

for name, inp in CASES.items():
    (FIX / f"{name}.input.json").write_text(
        json.dumps(inp, ensure_ascii=False, indent=1), encoding="utf-8")
    out = expected_for(inp)
    (FIX / f"{name}.expected.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(name, "spans", out["stats"]["spans"], "kept", out["stats"]["kept"],
          "to_scorer", out["narrowing"]["to_scorer"],
          "demoted", out["pins"]["demoted_count"], "tokens", out["tokens_after"])
