#!/usr/bin/env python3
"""Probe Blood offline mode against the full Python heuristic pipeline.

Synthetic transcripts only. This proves decision parity for the deterministic
CPU path: split, prefilter, BM25 narrowing, heuristic scoring, pin budget, and
pre-scored compaction. It does not exercise live model scoring, SQLite receipt
storage, MCP restore, or store metadata for giant spans. Redaction remains in
the Python shell and is applied to Blood's rendered text before comparison.

Run from the repository root:
    python3 blood/tools/probe_takeover.py
"""
import argparse
import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).parent.parent
REPO = ROOT.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(ROOT / "tools"))

from parity import compare  # noqa: E402
from shell.cache import ScoreCache  # noqa: E402
from shell.pipeline import (  # noqa: E402
    HIGHLIGHT,
    generate_synthetic,
    run_pipeline_spans,
    segment,
)
from shell.redaction import redact  # noqa: E402
from shell.scorer import HeuristicScorer  # noqa: E402
from shell.spans import Span  # noqa: E402


def generated_spans(tokens: int) -> list[Span]:
    return segment(generate_synthetic(tokens))


def giant_spans() -> list[Span]:
    spans = segment(generate_synthetic(110000))
    spans.append(Span(
        id="giant-unicode",
        kind="tool",
        text="Zażółć gęślą jaźń 0123456789 — parser output. " * 800,
        position=len(spans),
    ))
    spans.append(Span(
        id="collapsed-log",
        kind="tool",
        text="\n".join(["worker heartbeat ok"] * 40 + ["batch finished"]),
        position=len(spans),
    ))
    spans.append(Span(
        id="secret-borderline",
        kind="tool",
        text="parser tokeniser diagnostic: "
             "api_key=sk-synthetic0000000000000000",
        position=len(spans),
    ))
    spans.append(Span(
        id="secret-tail",
        kind="tool",
        text="synthetic config: api_key=sk-synthetic0000000000000000",
        position=len(spans),
    ))
    spans.append(Span(
        id="tail-tool",
        kind="tool",
        text="running parser tests",
        position=len(spans),
    ))
    spans.append(Span(
        id="tail-assistant",
        kind="assistant_text",
        text="first results incoming",
        position=len(spans),
    ))
    spans.append(Span(
        id="tail-user",
        kind="user_turn",
        text="keep going",
        position=len(spans),
    ))
    return spans


CASES = {
    "generated-5k": lambda: (generated_spans(5000), 0.15),
    "generated-30k": lambda: (generated_spans(30000), 0.15),
    "generated-110k": lambda: (generated_spans(110000), 0.15),
    "generated-110k-giant-unicode-redaction": lambda: (giant_spans(), 1.0),
}


def raw_payload(spans: list[Span]) -> list[dict]:
    return [
        {
            "id": span.id,
            "kind": span.kind,
            "text": span.text,
            "token_est": int(span.token_est),
        }
        for span in spans
    ]


def child_env() -> dict[str, str]:
    allowed = ("PATH", "HOME", "TMPDIR", "TMP", "TEMP", "LANG", "LC_ALL")
    return {key: os.environ[key] for key in allowed if key in os.environ}


def run_blood(core: pathlib.Path, payload: dict) -> dict:
    proc = subprocess.run(
        [str(core)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=child_env(),
        timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Blood exited {proc.returncode}: {proc.stderr.strip()[:300]}"
        )
    parsed = json.loads(proc.stdout)
    if not isinstance(parsed, dict):
        raise RuntimeError("Blood output must be a JSON object")
    return parsed


def compare_case(
    name: str,
    spans: list[Span],
    core: pathlib.Path,
    narrow_share: float,
) -> dict:
    raw = raw_payload(spans)
    raw_tokens = sum(item["token_est"] for item in raw)
    budget = max(1, int(raw_tokens * 0.25))

    with tempfile.TemporaryDirectory(prefix="kr-blood-probe-") as tmp:
        cache = ScoreCache(str(pathlib.Path(tmp) / "score-cache.json"))
        report = run_pipeline_spans(
            [
                Span(
                    id=item["id"],
                    kind=item["kind"],
                    text=item["text"],
                    token_est=item["token_est"],
                    position=index,
                )
                for index, item in enumerate(raw)
            ],
            HIGHLIGHT,
            budget_tokens=budget,
            scorer=HeuristicScorer(),
            cache=cache,
            core_path=str(core),
            include_text=True,
            require_core=True,
            narrow_share=narrow_share,
            pin_share=0.60,
        )

    payload = {
        "mode": "offline",
        "budget_tokens": budget,
        "tail_keep": 4,
        "highlight_text": HIGHLIGHT,
        "narrow_share": narrow_share,
        "pin_share": 0.60,
        "spans": raw,
    }
    blood = run_blood(core, payload)

    checks = {
        "decisions": [
            (item["id"], item["decision"]) for item in report["decisions"]
        ] == [
            (item["id"], item["decision"]) for item in blood["decisions"]
        ],
        "tokens_before": report["tokens_before"] == blood["tokens_before"],
        "tokens_after": report["tokens_after"] == blood["tokens_after"],
        "kept": report["kept"] == blood["stats"]["kept"],
        "tombstone_runs": (
            report["token_receipt"]["tombstone_runs"]
            == blood["stats"]["tombstone_runs"]
        ),
        "prefilter": compare(report["prefilter"], blood.get("prefilter")) == [],
        "narrowing": compare(report["narrowing"], blood.get("narrowing")) == [],
        "pins": compare(report["pins"], blood.get("pins")) == [],
        "redacted_text": report["text"] == redact(blood["text"]).text,
    }
    return {
        "case": name,
        "raw_spans": len(raw),
        "split_spans": report["spans"],
        "budget_tokens": budget,
        "narrow_share": narrow_share,
        "redaction_flagged": report["redaction"]["flagged"],
        "checks": checks,
        "passed": all(checks.values()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--core",
        type=pathlib.Path,
        default=ROOT / "compact-core",
        help="path to the built Blood compact-core binary",
    )
    args = parser.parse_args()
    if not args.core.is_file() or not os.access(args.core, os.X_OK):
        print(f"Blood core not executable: {args.core}", file=sys.stderr)
        return 2

    results = []
    for name, build in CASES.items():
        try:
            spans, narrow_share = build()
            results.append(compare_case(name, spans, args.core, narrow_share))
        except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
            results.append({
                "case": name,
                "passed": False,
                "error": str(exc),
            })

    passed = sum(1 for result in results if result["passed"])
    print(json.dumps({
        "cases": results,
        "passed": passed,
        "failed": len(results) - passed,
    }, indent=2))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
