# Benchmarks and verification notes

The measurements below summarize local runs on 2026-12-26. The source
transcripts were private and are not shipped. The raw transcript counts
are intentionally omitted; the tables report shape and behavior, not
content. Re-run the public evaluation suite for reproducible synthetic
numbers (`eval/`).

## Budget adherence across harnesses

Heuristic floor, no live model calls. Each cell is the actual output ratio
at 50% / 25% / 10% requested budgets.

| Transcript shape | Spans / tokens | Legacy pipeline | Current pipeline |
|---|---|---|---|
| Claude Code, large | 2,374 / 1.00M | .759 / .752 / .752 | .508 / .256 / .102 |
| Claude Code, median | 517 / 132k | .753 / .736 / .736 | .511 / .257 / .103 |
| Claude Code, subagent median | 138 / 49k | .774 / .571 / .571 | .509 / .257 / .103 |
| OpenCode, largest | 962 / 1.06M | .746 / .738 / .732 | .507 / .255 / .104 |
| Codex, largest | 3,239 / 1.06M | .509 / .392 / .391 | .509 / .258 / .105 |
| Codex, median | 19 / 37k | 1.001 x3 | .505 / .254 / .103 |
| Grok Build, largest | 970 / 204k | .514 / .350 / .331 | .515 / .260 / .102 |
| Grok Build, median | 3 / 26k | 1.039 x3 | .500 / .248 / .104 |
| Hermes, largest | 75 / 23k | .509 / .256 / .176 | .509 / .260 / .106 |

At a 25% budget the current pipeline overshoots by 0.4–0.8% of tokens due
to the header and tombstone receipts. The receipt reports the overshoot
instead of hiding it. The scorer band stayed at 15.0% of borderline spans
(legacy run: 23–49%). Heuristic wall time was 0.7–0.75 s per ~1M-token
transcript.

## Batched store and restore at 25%

| Harness | Tombstones | Store time | Restore sample |
|---|---:|---:|---|
| Claude Code | 3,460 | 250 ms | 10/10, ~0.2 ms each |
| Codex | 3,945 | 365 ms | 10/10, ~0.2 ms each |
| OpenCode | 2,439 | 248 ms | 10/10, ~0.2 ms each |
| Grok Build | 927 | 69 ms | 10/10, ~0.2 ms each |
| Hermes | 68 | 6 ms | 10/10, ~0.2 ms each |

The batched store replaced per-span commits; the earlier Claude run took
65 s for 1,467 tombstones.

## Decision-model benchmark

See [decision-model-benchmark-2026-12-26.md](keep-receipts/decision-model-benchmark-2026-12-26.md)
for the synthetic 15-model benchmark, pricing projection, and latency
results.

## Limits

- Corpus shape measurements are not a public reproduction set.
- There is no ground-truth recall measure on real transcripts.
- Live model recall is verified separately by the synthetic `eval/`
  gate; see `STATUS.md`.
