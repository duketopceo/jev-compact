#!/usr/bin/env python3
"""Generate 12 golden fixtures (synthetic only) + expected outputs
from tools/reference.py semantics."""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from reference import compact

ROOT = pathlib.Path(__file__).parent.parent
FIX = ROOT / "fixtures"
FIX.mkdir(exist_ok=True)


def span(i, kind, text, rel, load, tokens=None):
    s = {"id": f"s{i}", "kind": kind, "text": text,
         "relevance": rel, "load_bearing": load}
    if tokens is not None:
        s["token_est"] = tokens
    return s


CASES = {}

# 01 empty transcript
CASES["01-empty"] = {"budget_tokens": 100, "highlight_text": "CURRENT WORK: (start of session)", "spans": []}

# 02 small, everything fits
CASES["02-small-all-keep"] = {
    "budget_tokens": 500, "highlight_text": "CURRENT WORK:\nIntent: fix parser",
    "spans": [
        span(0, "user_turn", "Please fix the parser bug in src/parse.py", 0.9, 0.5),
        span(1, "assistant_text", "Looking at the parser now.", 0.8, 0.2),
        span(2, "tool", "pytest: 3 failed, 41 passed", 0.7, 0.6),
        span(3, "assistant_text", "Root cause found in tokeniser.", 0.85, 0.4),
        span(4, "user_turn", "Ship it when green.", 0.9, 0.3),
        span(5, "assistant_text", "Done, all green.", 0.95, 0.1),
    ],
}

# 03 tight budget: keep + tombstone runs, pin survives
spans = []
for i in range(14):
    spans.append(span(i, "tool" if i % 3 == 0 else "assistant_text",
                      f"span {i} filler text about topic {i % 4} " * 3,
                      round(0.1 + 0.05 * (i % 7), 2), 0.1, tokens=40))
spans[2] = span(2, "user_turn", "Constraint: never use the staging database, decided earlier.", 0.05, 0.95, tokens=40)
spans[9] = span(9, "assistant_text", "The fix: pin the version in config/app.toml line 12.", 0.9, 0.85, tokens=40)
CASES["03-tight-budget-pin"] = {"budget_tokens": 320, "highlight_text": "CURRENT WORK:\nIntent: ship fix", "spans": spans}

# 04 budget overshoot: tail alone exceeds budget
CASES["04-budget-overshoot-tail"] = {
    "budget_tokens": 40, "highlight_text": "CURRENT WORK:\nIntent: x",
    "spans": [span(i, "assistant_text", f"old span {i} " * 10, 0.5, 0.1, tokens=50) for i in range(6)]
             + [span(6 + i, "user_turn", f"recent {i} " * 10, 0.9, 0.1, tokens=50) for i in range(4)],
}

# 05 exact score ties: stable order decides
CASES["05-exact-ties"] = {
    "budget_tokens": 260, "highlight_text": "CURRENT WORK:\nIntent: ties",
    "spans": [span(i, "assistant_text", f"tied span {i}", 0.5, 0.5, tokens=50) for i in range(8)],
}

# 06 unicode + escaped JSON + emoji ZWJ + RTL
CASES["06-unicode"] = {
    "budget_tokens": 90, "highlight_text": "CURRENT WORK:\nIntent: caf\u00e9 \u65e5\u672c\u8a9e",
    "spans": [
        span(0, "user_turn", "caf\u00e9 \u2615 na\u00efve fa\u00e7ade \u2014 \u65e5\u672c\u8a9e\u30c6\u30b9\u30c8", 0.9, 0.2),
        span(1, "assistant_text", "emoji family \U0001F468\u200d\U0001F469\u200d\U0001F467 and flag \U0001F1FA\U0001F1F8 done", 0.2, 0.1, tokens=80),
        span(2, "tool", "quote \" backslash \\ tab\t newline-in-text", 0.3, 0.1, tokens=80),
        span(3, "assistant_text", "\u05e9\u05dc\u05d5\u05dd \u05e2\u05d5\u05dc\u05dd rtl text here", 0.85, 0.9),
        span(4, "user_turn", "keep going \u00e9\u00e9\u00e9", 0.9, 0.1),
        span(5, "assistant_text", "final \u65e5\u672c", 0.9, 0.1),
        span(6, "assistant_text", "tail span", 0.9, 0.1),
        span(7, "user_turn", "last", 0.9, 0.1),
    ],
}

# 07 long tool-output span (pathological) + duplicates
long_log = "\n".join(f"2026-12-26T00:00:{i % 60:02d} INFO worker heartbeat ok seq={i}" for i in range(2000))
CASES["07-long-tool-output"] = {
    "budget_tokens": 600, "highlight_text": "CURRENT WORK:\nIntent: find the failure",
    "spans": [
        span(0, "user_turn", "Why did the deploy fail?", 0.9, 0.4),
        span(1, "tool", long_log, 0.3, 0.1),
        span(2, "tool", long_log, 0.3, 0.1),
        span(3, "tool", "ERROR: connection refused at db.internal:5432 after 3 retries", 0.95, 0.9),
        span(4, "assistant_text", "The database was unreachable; failover triggered.", 0.9, 0.5),
        span(5, "user_turn", "Add a retry budget.", 0.9, 0.3),
        span(6, "assistant_text", "Added.", 0.9, 0.1),
        span(7, "assistant_text", "Tests pass.", 0.9, 0.1),
        span(8, "user_turn", "Ship.", 0.9, 0.1),
    ],
}

# 08 all head tombstoned (budget only covers tail+header)
CASES["08-all-tombstone-head"] = {
    "budget_tokens": 120, "highlight_text": "CURRENT WORK:\nIntent: y",
    "spans": [span(i, "tool", f"stale output {i} " * 8, 0.1, 0.05, tokens=60) for i in range(8)],
}

# 09 empty/whitespace spans interleaved (kept-empty does not flush run)
CASES["09-empty-spans"] = {
    "budget_tokens": 150, "highlight_text": "CURRENT WORK:\nIntent: z",
    "spans": [
        span(0, "assistant_text", "first dropped span with text", 0.1, 0.0, tokens=60),
        span(1, "assistant_text", "   \n  ", 0.99, 0.99, tokens=5),
        span(2, "tool", "second dropped span", 0.1, 0.0, tokens=60),
        span(3, "assistant_text", "", 0.0, 0.0, tokens=60),
        span(4, "user_turn", "recent one", 0.9, 0.1, tokens=20),
        span(5, "assistant_text", "recent two", 0.9, 0.1, tokens=20),
        span(6, "assistant_text", "recent three", 0.9, 0.1, tokens=20),
        span(7, "user_turn", "recent four", 0.9, 0.1, tokens=20),
    ],
}

# 10 medium: 120 spans, mixed kinds/scores, deterministic pattern
spans = []
kinds = ["user_turn", "assistant_text", "tool", "other"]
for i in range(120):
    rel = ((i * 37) % 100) / 100.0
    load = ((i * 53) % 100) / 100.0
    spans.append(span(i, kinds[i % 4], f"medium span {i} discussing module {i % 9} and file src/mod{i % 9}.py",
                      rel, load, tokens=25 + (i % 5) * 15))
CASES["10-medium-120"] = {"budget_tokens": 1500, "highlight_text": "CURRENT WORK:\nIntent: medium", "spans": spans}

# 11 tail_keep=0 and pin-only survival, negative remaining
CASES["11-tail-zero-pins"] = {
    "budget_tokens": 100, "tail_keep": 0, "highlight_text": "CURRENT WORK:\nIntent: pins",
    "spans": [
        span(0, "user_turn", "Pinned constraint A, load bearing.", 0.0, 0.8, tokens=90),
        span(1, "assistant_text", "Ordinary span that would fit alone.", 0.9, 0.0, tokens=50),
        span(2, "user_turn", "Pinned constraint B, also load bearing.", 0.0, 1.0, tokens=90),
        span(3, "assistant_text", "Another ordinary span.", 0.8, 0.0, tokens=50),
    ],
}

# 12 malformed input (raw file, expected error)
for name, inp in CASES.items():
    (FIX / f"{name}.input.json").write_text(json.dumps(inp, ensure_ascii=False, indent=1), encoding="utf-8")
    expected = compact(inp)
    (FIX / f"{name}.expected.json").write_text(json.dumps(expected, ensure_ascii=False, indent=1), encoding="utf-8")
    print(name, "kept", expected["stats"]["kept"], "/", expected["stats"]["spans"],
          "tokens", expected["tokens_before"], "->", expected["tokens_after"])

(FIX / "12-malformed.input.json").write_text(
    '{"budget_tokens": 100, "spans": [{"id": "s0", "kind": "tool", "text": "x", "relevance": "high"}]}',
    encoding="utf-8")
(FIX / "12-malformed.expected.json").write_text(
    json.dumps({"error": True, "note": "missing load_bearing, relevance not a number; must exit nonzero, no partial output"}, indent=1),
    encoding="utf-8")
print("12-malformed expected error")
