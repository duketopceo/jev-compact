# Real-transcript test: Keep Receipts Blood pipeline on omarchy-max

Run 2026-12-26 evening PT at Luke's request. Statistics only; no
transcript content in this file. Heuristic scorer only, no live model,
no API keys, no network. Blood core: aarch64 build from the parity run
(Blood 0.0.22), reused from `~/tmp/jev-parity-20261226`.

## Transcript chosen

- Finished Claude Code session, home-directory project
  (`~/.claude/projects/-home-lukekimball/`), file modified 2026-12-18,
  session timestamps 2026-12-17 to 2026-12-19 (resumed session).
- 28.4 MB jsonl, 7,429 lines, 0 unparseable. 576 user entries,
  1,085 assistant entries, plus attachments/snapshots/metadata the
  parser skips. 554 thinking blocks, 9 image blocks skipped.
- Extracted spans (user text, assistant text, tool calls + results):
  **1,873 spans, ~1,188,384 tokens** (chars/4 estimator).
  - user_turn: 325 spans, 420,117 tokens
  - assistant_text: 278 spans, 27,536 tokens
  - tool: 1,270 spans, 740,731 tokens
  - Span size: median 130 tokens, p95 3,092, max 12,192.
- Highlight for scoring: last 3 real user turns (stayed on machine).
- Real-world shape surprise: **551 spans (29%) are exact duplicates,
  394,923 tokens (33%)** — repeated injected context blocks, including
  user-turn blocks up to 12,192 tokens. 75 user spans over 2,000 tokens
  hold 304,132 tokens. This transcript has clearly been resumed/
  compacted repeatedly, which is exactly the input Keep Receipts will
  face in production.

## Pipeline stages (cold)

| Stage | Time |
|---|---|
| Parse jsonl | 97 ms |
| Prefilter | 123 ms |
| BM25 narrowing | 103 ms |
| Redaction gate (scorer band) | 9 ms |
| Heuristic scoring (456 spans) | 26 ms |
| Blood compact-core (per budget) | ~21 ms |
| **Total cold** | **~380 ms for 1.19M tokens** |
| Warm (score cache hits) | ~335 ms, decisions identical |

Speed is not the problem: ~0.3 s per million tokens end to end,
heuristic-only, on the M1 Max laptop. Core input payload 5.06 MB JSON.

- Prefilter: keep 113 (109 user-constraint, 4 tail, 0 unresolved-error),
  drop 551 (all exact duplicates), borderline 1,209 (64.6%).
  Log collapse folded 692 lines across 78 spans.
- BM25 narrowing missed its target badly: 960 of 1,209 borderline
  spans carry load-bearing markers and are exempt from local drop, so
  456 spans (37.7% of borderline, 24.4% of all) went to the scorer
  instead of the 15% target. With a live model that is 2.5x the
  intended model band.
- Redaction gate: scorer band 50/456 flagged. Full scan (excerpts):
  140/1,873 spans flagged, 193 high-entropy findings + 2
  secret-assignment findings, zero known key shapes (no sk-, ghp_,
  AKIA, JWT, private key). Full-text scan: 300 spans flagged, 554
  high-entropy + 25 secret-assignment findings. Mostly hashes/IDs
  (false positives), but the gate is doing real work and excerpt-only
  gating misses about half the flagged spans.

## Budgets: the headline failure

| Budget | Target | Tokens after | Ratio | Kept spans | Tombstoned | Overshoot |
|---|---|---|---|---|---|---|
| 50% | 594,192 | 639,380 | 0.540 | 418 | 1,455 | +45,188 |
| 25% | 297,096 | 637,099 | 0.538 | 406 | 1,467 | +340,003 |
| 10% | 118,838 | 633,314 | 0.534 | 391 | 1,482 | +514,476 |

**The budget is effectively ignored.** Output is stuck at ~54% of
original no matter the budget, because **387 spans are pinned
(load_bearing >= 0.8) and they alone total 628,963 tokens**. The core
never drops a pin, by design; the shell pins far too much:

- Prefilter user-constraint pin: 109 spans, 218,097 tokens. The
  constraint regex (never/always/must/remember...) matches giant
  injected context blocks in user turns, pinning whole 2k-12k token
  spans for one keyword.
- BM25 local load formula: 239 spans, 396,961 tokens. Marker
  arithmetic (0.1 + 0.55 constraint + 0.4 error + 0.15 decision +
  0.2 user) crosses 0.8 easily; 207 spans sit at load = 1.0.
- Heuristic scorer: 39 spans, 13,905 tokens (the only sane source).
- Pinned by kind: 257 tool spans (403,025 tokens), 113 user
  (218,469), 17 assistant (7,469). 96 pinned spans over 2,000 tokens
  hold 457,718 tokens. Even raising the pin bar to load >= 1.0 leaves
  98 spans / 341,912 tokens pinned.

Nothing crashed. Tombstone receipts look clean: 269-286 runs, median
135 chars, max 162. Rendered output ~4.05 chars per token_after,
consistent. Kept-span median 545-607 tokens; max kept span 12,192.

## What survived (25% budget, span counts)

| Class | Total | Kept | Kept % |
|---|---|---|---|
| Pinned load>=0.8 | 387 | 387 | 100% |
| User correction-word | 142 | 84 | 59.2% |
| User constraint-word | 195 | 109 | 55.9% |
| Error-word | 316 | 162 | 51.3% |
| User turns | 325 | 120 | 36.9% |
| Has number | 1,304 | 367 | 28.1% |
| Has file path | 1,371 | 373 | 27.2% |
| Tool spans | 1,270 | 266 | 20.9% |
| Assistant text | 278 | 20 | 7.2% |

Read honestly: survival is dominated by pinning accidents, not
judgment. Assistant prose is almost entirely tombstoned (recoverable,
but the compacted context would read as user instructions + tool
output with the reasoning stripped). The 109 constraint pins are the
only user turns guaranteed through; other user turns compete as
borderline. Because pins blow the budget, the knapsack barely
discriminates: going 50% -> 10% budget only drops 27 more spans.

## Store / restore check (25% tombstones)

- Stored 1,467 tombstones, 0 errors, DB 2.99 MB, 552,546 tokens.
- **Storing took 65.3 s** (commit per row, fsync each). Pathological;
  needs a batch transaction. This alone would make compaction feel
  broken.
- Restore sample of 10 spread across the session: 10/10 verbatim,
  hash-verified, 0.4 ms, no not-found. Restore path is solid.
- Scratch DB deleted after the test (held verbatim transcript text).

## Verdict

Mechanically ready, judgment not ready. Parsing, prefilter dedupe
(caught 395k tokens of exact duplicates), log collapse, redaction
gate, Blood core, receipts, and restore all work on a real 1.19M-token
transcript in ~0.4 s with no crashes. But as a compactor it currently
fails its one job on real data: it cannot hit a budget, because the
shell's pin rules were tuned on synthetic spans of a few hundred
tokens and real spans are 10-100x bigger and keyword-dense.

Fixes in priority order:
1. Pin budget: cap pinned tokens as a share of budget; when pins
   exceed it, demote lowest-relevance pins to borderline instead of
   blowing the budget silently. Report pin overshoot in the receipt.
2. Split giant spans before scoring (paragraph/block level), so a
   constraint keyword pins a paragraph, not a 12k-token injected
   block. Dedupe already proves these blocks repeat.
3. Recalibrate BM25 local load formula and marker exemption: 79% of
   borderline spans exempt means narrowing does not narrow. Markers
   should raise load, not exempt from local decision at this rate.
4. Batch store writes in one transaction (65 s -> sub-second).
5. Gate full span text, not 600-char excerpts, before any remote
   scoring; excerpt gating missed ~half of flagged spans.
6. Then rerun this exact transcript and check budget adherence at
   25%/10% before spending live-model credits: the heuristic floor
   must respect the budget first, or the model comparison is noise.
