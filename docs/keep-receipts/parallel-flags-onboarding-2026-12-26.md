# Parallel dispatch, quality flags, onboarding (2026-12-26)

Staging only, nothing pushed. Rename untouched (Luke's call).

## Parallel batch dispatch

`shell/scorer.py`: batches of 50 spans run in a bounded thread pool,
default concurrency 8 (`JEV_CONCURRENCY`, max 32), one transport
connection per worker thread. Results merge in input batch order;
output score dict is in input span order. Decisions identical to
sequential on same responses (unit test: 80 spans, 8 batches, fake
transport with latency, parallel >2x faster and score-identical).

Failure handling: 429 (rate limit) retries with exponential backoff
0.5s/1s/2s. If any batch still fails, the model backend raises
`ScorerUnavailable`; the fallback chain then retries the next model on
all spans. A model-backed run never mixes in per-batch heuristic
decisions. Malformed responses are treated the same way.

Live latency before/after: NOT re-measured tonight. The OmaSeal agent
session on omarchy-max had expired (store locked, presence gate
none, unlock fails closed), so no key was available in-process.
Projection from tonight's measured numbers: corpus live run was ~6s
sequential for 378 excerpts (1M-token transcript band); 8-way parallel
at benchmark batch latencies (Jev 0.216s per 20-excerpt batch) puts
the same work at roughly one batch latency, ~0.5-1s. That is a
projection, labeled as such. Rerun `parbench.py` shape (400 synthetic
excerpts, sequential vs parallel8) once Luke unlocks OmaSeal.
Spend tonight: $0.

Synthetic 1M-token pipeline (heuristic, local): 1,014,061 -> 267,973
tokens (ratio 0.264 at 25% budget), 5,274 spans, 3.24s wall.

## Rubric fix

10 levels (0-9) everywhere: criteria lists, rubric text, parser
normalization (/9), bare-score handling, docs, tests. 13 of 15
benchmarked models reject 11 levels; Jev/Perplexity/Liquid now
reachable.

## Quality flags (`shell/flags.py`)

Emitted in pipeline output as `quality_flags` (structured) plus
`quality_flags_summary` (human lines with per-type counts). Each
flag: type, span_id, one-line plain reason, restore_pointer
(`restore:<store id>` or `tombstone:<span_id>`).

Types: user_constraint_tombstoned, superseded_kept_replacement_dropped,
superseded_both_kept_unmarked, assistant_survival_low (floor 15%),
pin_overflow_demoted, redaction_gated_local_scored,
model_heuristic_disagreement (axis diff >= 0.45),
batch_fallback_heuristic.

Behavior change: redaction-flagged spans are now scored locally by
the heuristic and never sent to a model (previously sent as redacted
excerpts). Flagged in output when a remote model scored the rest.

Example summary shape:

```
quality flags: 3 (pin_overflow_demoted x1, user_constraint_tombstoned x2)
  ! pin_overflow_demoted (s412): Pin budget overflowed, so this never-drop span was demoted and had to compete for space. [tombstone:s412]
  ! user_constraint_tombstoned (s68): A user instruction or correction was not kept word-for-word; it survives only as a receipt. [restore:abc123]
```

Note: synthetic 1M run produced 311 user_constraint flags because the
generator repeats constraint turns; summary caps at 20 lines with
counts. Real-data flag volume unmeasured.

## Model config

Aliases: jev (typesafe/jev-1.16, default primary, fastest),
perplexity (perplexity/pplx-decider-v1.3:free, default fallback,
free), liquid (liquid/d1.3, best quality), gemini
(google/gemini-decision-2, second quality). Env:
JEV_MODEL_PRIMARY, JEV_MODEL_FALLBACK, JEV_CONCURRENCY,
OPENROUTER_API_KEY. Full ids also accepted. Documented in
shell/README.md and default_scorer docstring.

Second-opinion spot-check: spec'd in default_scorer docstring
(JEV_SECOND_OPINION, deterministic 1-in-10 sample, disagreement
flags), not wired. Heuristic-vs-model disagreement flag covers the
signal free until real-data recall ground truth exists.

## Onboarding fine-tune

Staged: `onboarding/SKILL.md` (agent-runnable setup skill: inventory
chat stores, copy, run locally heuristic-only, stats only, recommend
budget/pin/model/concurrency, opt-in live scoring, write
~/.config/keep-receipts/config.json (fallback: ~/.config/jev-compact/config.json), delete copies) and
`onboarding/DESIGN.md` (tradeoffs).

Recommendation: paste-a-prompt/skill as front door, deterministic
corpus runner underneath for numbers. Built-in auto-tune command
later for agentless users, reusing the runner. Remaining build:
pipeline reading the config file (env config works today).

## Tests

shell 48 (39 existing + 9 new parallel/flags/config), MCP restore
10, eval 5, parity 12/12. All green.
