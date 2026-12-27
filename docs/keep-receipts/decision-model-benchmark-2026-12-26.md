# Decision-model benchmark, 2026-12-26

Synthetic payload only, no transcript content. Run from omarchy-max,
key `openrouter/jev` injected in-process via OmaSeal, never printed.
Total spend ≈ $0.03 against the $2 cap.

## Catalog

`GET /api/v1/models?output_modalities=decisions` lists **56 decision
models** (including `~latest` aliases). No chat-model filler needed;
all 15 tested are true decision models. Paid `perplexity/pplx-decider-v1.3`
is not listed, only `:free`.

## Method

20 synthetic excerpts with known expected ranking (constraint,
correction, traceback, path+version, heartbeat, npm noise, decision,
superseded pair, rental aside, config constants, etc.), production
highlight, two score questions per span (relevance_to_current,
load_bearing), one batch of 20 spans / 40 questions, 3 runs per model,
plus 1 single-excerpt run. Quality = Spearman rank correlation of
0.65·relevance+0.35·load vs expected. Projected $/1M transcript tokens
= cost/run ÷ 20 excerpts × 378 excerpts (corpus-measured borderline
count per 1M tokens at 25% budget). A secret-shaped span was gated
locally by regex and never sent.

**First-run finding:** production rubric sends 11 score levels (0–10).
Only Gemini Decision 2 and Nemotron accept that; 13 of 15 models
reject with "at most 10 levels". Benchmark rerun with 10 levels (0–9)
for all. `shell/scorer.py` must drop to 10 levels before any
non-Gemini backend can work.

## Results (10-level rubric, batch of 20)

| Model | Type | Median lat | Worst lat | Single | Billed tok | $/run | Proj $/1M | Quality |
|---|---|---|---|---|---|---|---|---|
| liquid/d1.3 | decision | 0.582s | 0.621s | 0.229s | 5,342 | 0.000107 | 0.0020 | **0.940** |
| google/gemini-decision-2 | decision | 0.485s | 0.487s | 0.513s | 8,115 | 0.000812 | 0.0153 | 0.932 |
| liquid/d1.3-ultra | decision | 0.495s | 0.529s | 0.249s | 5,342 | 0.000224 | 0.0042 | 0.923 |
| openai/gpt-6-luna-decisions | decision | 0.335s | 0.384s | 0.246s | 8,406 | 0.000841 | 0.0159 | 0.919 |
| perplexity/guardian-1-decider | decision | 0.247s | 0.490s | 0.190s | 5,311 | 0.000106 | 0.0020 | 0.910 |
| perplexity/pplx-decider-v1.3:free | decision | 0.461s | 0.478s | 0.144s | 5,311 | 0 | 0 | 0.902 |
| typesafe/jev-1.16 | decision | **0.216s** | 0.244s | 0.246s | 6,267 | 0.000132 | 0.0025 | 0.886 |
| cloudflare/clef-2 | decision | 0.551s | 0.552s | 0.249s | 10,819 | 0.002597 | 0.0491 | 0.839 |
| liquid/d1.2 | decision | 0.394s | 0.426s | 0.289s | 5,342 | 0.000107 | 0.0020 | 0.827 |
| typesafe/jev-1.14 | decision | 0.254s | 0.286s | 0.166s | 6,267 | 0.000263 | 0.0050 | 0.798 |
| perplexity/pplx-decider-flash-v1.3:free | decision | 0.261s | 0.401s | 0.198s | 5,311 | 0 | 0 | 0.777 |
| microsoft/microsoft-decision-1.1 | decision | 0.371s | 0.387s | 0.219s | 4,596 | 0.000193 | 0.0036 | 0.749 |
| nvidia/nemotron-3.5-decision-8b | decision | 0.480s | 0.503s | 0.160s | 45,780 | 0.001923 | 0.0363 | 0.690 |
| cloudflare/clef-flash | decision | 0.779s | 0.840s | 0.329s | 10,819 | 0.000411 | 0.0078 | 0.570 |
| nace-ai/drex-max-v2 | decision | — | — | 0.476s ok | — | — | — | — |

Failed/blocked (tested, replaced in slate above):
- `subquadratic/subq-snap-1.3`, `celeris/celeris-1.1-decision`,
  `antdigital/lingdt-decision-fast-1.0:free`: HTTP 404, account
  allowed-providers setting blocks their sole providers. Guardrail
  side effect, not model failure.
- `nace-ai/drex-max-v2`: max 16 questions/request (production batch
  is 100 questions). Single-excerpt call works. Unusable at batch 50
  without 7x request fan-out.

Checks, all working models, all runs: heartbeat in bottom 5 ✓,
new decision beats superseded ✓, traceback load ≥0.6 ✓ (except
clef-flash). Constraint span s01 not top-5 composite anywhere:
models correctly score its relevance low (push-to-main rule vs
budget highlight) while load stays 0.83–0.91. That is right behavior;
pin logic keys on load, not composite. Scores are near-deterministic
across 3 runs (quality identical to 3 decimals for most).

Billed-token inflation varies by vendor: Microsoft 4,596 and
Perplexity/Liquid ~5,300 per 20-span batch vs Gemini/Luna ~8,100,
Clef 10,819, Nemotron 45,780 (reads state per question, ~9x).
List price alone misranks cost; billed tokens decide.

## Routing

`provider` object (`sort: latency|price|throughput`,
`allow_fallbacks: false`) tested on Gemini, pplx-decider free,
jev-1.16, jev-1.14, liquid/d1.3, 5-span batches: **all accepted, no
errors**. Latency differences within noise at this size (e.g. jev-1.16
0.165–0.270s across variants vs 0.216s median default); no variant
consistently fastest. Most decision models are single-provider, so
routing has little to route. Verdict: params honored-or-ignored
silently, no measurable win; skip routing config for now.

## Latency vs the 1s-per-1M goal

Corpus reality: ~378 borderline excerpts per 1M transcript tokens =
8 batches of 50. Sequential batches at benchmark latencies
(20-span batch; 50-span will be somewhat slower): jev-1.16 ≈ 2–3s,
Gemini measured 6.6s on corpus. Parallel batches (8 concurrent):
≈ one batch latency, 0.25–0.6s, inside the goal even cold, if rate
limits allow. Warm/incremental (cache hits, only new spans scored)
is comfortably under 1s with any top model. Cold sequential is not.
Fix is parallel batch dispatch, not a faster model.

## Pick for Keep Receipts

**Primary: typesafe/jev-1.16.** Fastest median (0.216s), quality
0.886, projected $0.0025/1M transcript tokens (6x cheaper than
Gemini), tight worst case. **Fallback: perplexity/guardian-1-decider**
(quality 0.910, $0.0020/1M) or pplx-decider-v1.3:free ($0, quality
0.902, free-tier rate limits unverified). **Quality tier:
liquid/d1.3** (best ranking 0.940, same $0.0020/1M, 2.7x slower than
Jev) if latency budget allows parallel dispatch; Gemini Decision 2
no longer earns primary: 0.932 quality at 6x Jev's cost and 2.2x
latency. Avoid clef-flash (0.570), nemotron (billed-token blowup),
drex (16-question cap).

Caveats: 20 synthetic excerpts, one highlight; quality is ranking
sanity, not real-data recall. Free-tier limits, 50-span batch latency,
and parallel-dispatch rate limits unmeasured.
