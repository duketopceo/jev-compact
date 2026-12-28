# Keep Receipts eval (slice 3, Dec 26 2026, staged locally)

Synthetic only, no live model, no keys. Heuristic scorer is the offline
floor; the decision model wire shape was live-verified later, but these eval
numbers use the offline heuristic floor, not the product claim. Summarization arm pending live model, not faked offline.

Run offline floor: `python3 eval/loss.py && python3 eval/stress.py && python3 eval/scorecard.py`
Run live decision model (requires `OPENROUTER_API_KEY`):
`python3 eval/loss.py --scorer live --model jev && python3 eval/stress.py && python3 eval/scorecard.py`
(swap `--model liquid` for `liquid/d1.3`; add `--instances 3` for a quick probe; `eval/stress.py` refreshes the local latency measurement rather than reusing checked-in `stress.json`).
Fast invariants (requires `pip install -e ".[dev]"`): `python3 -m pytest -q eval/tests` (6 tests).
Raw results with per-instance losses: `eval/results/{loss,stress,scorecard}.json`.

## Loss test

12 instances x 364 spans, 54 planted unforgeable needles each (648
total): identifier UUIDs, typo'd paths, exact errors, code, version
pins, numbers, negation constraints, ruled-out approaches, superseded
values (old value in its own earlier span). Half highlight-relevant,
half delayed-relevance. Exact-match scoring, classes separate, QA
split preview-answerable / restore-only / lost, fake needles checked
absent (0 present in all arms).

Pareto, exact recall (recoverable via tombstone restore in parens):

| Arm | 50% | 25% | 10% | 5% |
|---|---|---|---|---|
| jev heuristic | 0.954 (1.0) | 0.894 (1.0) | 0.542 (1.0) | 0.465 (1.0) |
| jev + BM25 narrowing | 0.940 (1.0) | 0.894 (1.0) | 0.620 (1.0) | 0.478 (1.0) |
| extractive BM25 | 0.832 | 0.725 | 0.688 | 0.528 |
| truncation | 0.483 | 0.253 | 0.108 | 0.066 |
| sliding window | 0.525 | 0.259 | 0.091 | 0.046 |
| oracle | 1.0 | 1.0 | 1.0 | 1.0 |

Honest losses: extractive beats jev-heuristic at 10%/5% budgets.
Pins (errors/constraints/version) + tail + header eat small budgets,
and the heuristic scorer cannot see delayed-relevance code/number
spans. That is the decision model's job; until it is live, small-
budget recall is not competitive. Recoverable recall is 1.0 at every
budget because tombstones restore verbatim; no baseline has that.

Per class at 25% (jev): error/negation/ruled-out/version/superseded
1.0, path 0.93, identifier 0.90, number 0.65, code 0.56. Delayed-
relevance code 3/35, number 8/33: the worst losses, named per
instance in results. Superseded newest present 72/72 but old value
also present 49/72: no superseded marking in the pipeline yet.
Error separation at 25%: 29 scorer, 48 knapsack, 0 restore.
QA at 25%: 579 preview-answerable, 69 restore-only, 0 lost.

Successive compactions, absolute 25% budget, new content between
rounds: round 1 0.894, round 2 0.812, round 5 0.428. Decay is real
under the heuristic scorer.

## BM25 narrowing

Local BM25 vs highlight, uncertainty band to scorer, load-marker
exemption. Scorer share 85% borderline -> 12.2% of all spans.
Recall delta at 25%: 0.0. At 10%: +0.079, at 5%: +0.014, at 50%:
-0.014. Narrowing does not hurt at the operating budget and helps
at small budgets. Pipeline reordered to narrow before redaction
gate (gate only scorer band): warm 1M-token run 1.39s -> 0.92s/1M.

## Stress

Scale (synthetic, narrowing on, heuristic): 10K/100K/500K/1M tokens,
warm 1.37/0.99/0.95/0.92 s per 1M, cold 1M 1.07s/1M, peak RSS
79MB at 1M, decisions cold=warm. Stage split at 1M warm: prefilter
~330ms, narrowing ~320ms, core ~85ms, gate ~90ms. Python shell is
the bottleneck, Blood core is not.

Pathological: minified JSON, base64, ANSI flood, 100K identical log
lines with needle, 600 stack frames with needle: all pass, needles
recoverable, log collapse folds identical lines. Unicode ZWJ/RTL/CJK/
combining round-trip verbatim. Invalid UTF-8: core exits 1, empty
stdout, `{"error":"malformed utf8"}`. Exact duplicates superseded
with links. Adversarial self-pin span: heuristic relevance gamed to
0.95 by constraint keywords, load 0.65, tombstoned at 10% budget;
kind-trust weighting + decision model pending. Secret in tombstone
receipt preview: found leaking, fixed by shell redaction of rendered
text/receipts; redaction false positive on path-like identifiers
found and fixed. Scorer timeout falls back, zero silent drops.
Store write gated, restore intact. Re-compaction decisions/receipts
idempotent; store mints new ID per store() call (ID persistence
gate fails until content-hash upsert or caller dedupe).

## Ship gates

See `results/scorecard.json`. Pass: warm latency (heuristic, no
model call, single-run not p95), zero silent drops, borderline
share. Fail/pending live model: 99% recall, needle-after-2,
continuation vs summarization. Pass: tombstone ID persistence
(content-hash upsert).
