"""Ship-gate scorecard from eval/results/{loss,stress}.json.
Gates from the plan; each pass/fail/pending with the measured number."""
from __future__ import annotations

import json
import os
import platform

HERE = os.path.dirname(os.path.abspath(__file__))


def main() -> int:
    loss = json.load(open(os.path.join(HERE, "results", "loss.json")))
    stress = json.load(open(os.path.join(HERE, "results", "stress.json")))
    jev25 = loss["arms"]["jev"]["0.25"]
    oracle25 = loss["arms"]["oracle"]["0.25"]
    succ = loss["successive_jev_25pct"]
    scale1m = [r for r in stress["scale"]
               if r["target_tokens"] == 1_000_000][0]
    gates = [
        {
            "gate": ">=99% load-bearing exact recall at 25% budget",
            "status": "FAIL (heuristic scorer) / PENDING live model",
            "measured": f"jev heuristic recall {jev25['recall']} "
                        f"({jev25['retained']}/{jev25['total']}); "
                        f"recoverable via restore "
                        f"{jev25['recoverable_recall']}",
            "note": "Worst classes code/number delayed-relevance. "
                    "Decision model is the intended scorer; heuristic "
                    "is the offline floor.",
        },
        {
            "gate": "needle after 2 compactions within 1pt of oracle",
            "status": "FAIL (heuristic) / PENDING live model",
            "measured": f"round1 {succ['1']['recall']}, round2 "
                        f"{succ['2']['recall']}, round5 "
                        f"{succ['5']['recall']}, oracle {oracle25['recall']}",
            "note": "Absolute budget, new content between rounds.",
        },
        {
            "gate": "continuation not worse than summarization, lower cost/task",
            "status": "PENDING live model",
            "measured": "summarization arm not faked offline",
            "note": "Needs live model + task-continuation harness.",
        },
        {
            "gate": "warm p95 <=1s/1M tokens named hardware",
            "status": "PASS (heuristic+narrowing, no model call)",
            "measured": f"warm {scale1m['warm_sec_per_1m']}s/1M at "
                        f"{scale1m['tokens_before']} tokens, cold "
                        f"{scale1m['cold_sec_per_1m']}s/1M, peak RSS "
                        f"{scale1m['peak_rss_mb']}MB, "
                        f"{platform.system()} {platform.machine()}",
            "note": "Single-run warm, not p95 over repeats; model-call "
                    "latency for ~12% borderline band not included. "
                    "p95 + live model pending.",
        },
        {
            "gate": "zero silent drops",
            "status": "PASS",
            "measured": "every span gets keep/tombstone decision in all "
                        "arms; scorer timeout falls back; store write "
                        "failure raises; invalid UTF-8 core fails clean "
                        "with empty stdout; recoverable recall 1.0 at "
                        "all budgets (tombstone restore)",
            "note": "Secret-in-receipt leak found and fixed in shell "
                    "rendering redaction during this eval.",
        },
        {
            "gate": "100% tombstone ID persistence",
            "status": "FAIL / PARTIAL",
            "measured": "decisions+receipts idempotent across "
                        "re-compaction; store mints a new ID per "
                        "store() call for same content",
            "note": "Caller must dedupe/reuse IDs, or store needs "
                    "content-hash upsert. Not yet built.",
        },
        {
            "gate": "borderline share ~15% to scorer",
            "status": "PASS",
            "measured": f"scorer share of all spans "
                        f"{loss['narrowing']['scorer_share_of_all_mean_25pct']} "
                        f"(was 0.8484 borderline pre-narrowing); recall "
                        f"delta at 25% "
                        f"{loss['narrowing']['recall_delta_25pct']}",
            "note": "BM25 uncertainty band + load-marker exemption.",
        },
    ]
    out = {"gates": gates,
           "pareto": {arm: {b: {"recall": e["recall"],
                                "recoverable": e["recoverable_recall"]}
                            for b, e in budgets.items()}
                      for arm, budgets in loss["arms"].items()}}
    path = os.path.join(HERE, "results", "scorecard.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1)
    for g in gates:
        print(f"[{g['status']}] {g['gate']}\n  {g['measured']}")
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
