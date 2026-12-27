# Keep Receipts Python shell (slice 2, track A)

Stdlib-only Python security shell around the Blood `compact-core`.
Python owns keys, network, redaction and scoring; the Blood binary
never sees a key. Live-verified 2026-12-26 (corpus + 15-model benchmark).

## Modules

- `spans.py` — `Span` (fixture-shaped), token estimator, content hash.
- `scorer.py` — scorer interface + three backends in fallback order:
  `google/gemini-decision-2` (primary, pinned),
  `perplexity/pplx-decider-v1.3` (fallback, pinned), heuristic
  (offline, deterministic). OpenRouter Decisions request builder
  (batches of 50, cap 60; highlight once per request; two 0-10 score
  questions per span — `relevance_to_current`, `load_bearing` — plus
  optional secret-detection `noul` question), probability-weighted
  response parser normalized to 0-1, persistent `http.client`
  connection with timeout, fallback chain primary -> fallback ->
  heuristic. Key from env `OPENROUTER_API_KEY` only, Bearer header,
  never logged or in the body. Base URL configurable for tests.
- `redaction.py` — local secret gate applied inside the request
  builder (defense in depth): private-key blocks exclude the whole
  excerpt; known key shapes, bearer tokens, JWTs, secret assignments
  and high-entropy values are redacted in place; span gets a
  `sensitivity` flag. Plain hex hashes/identifiers are left alone.
- `cache.py` — score cache keyed by content hash + highlight version,
  JSON file store (atomic write), hit/miss stats, and `prescore()`
  incremental pre-scoring (only misses reach the scorer).
- `prefilter.py` — deterministic bands: obvious keep (user
  constraints, unresolved errors, tail), obvious drop (superseded
  exact duplicates, empty — tombstoned by the core, never silently
  deleted), borderline to the scorer. Log collapse folds lines
  repeated 3+ times to `line (xN)` before scoring/core.
- `pipeline.py` — segment -> prefilter -> redaction gate ->
  cache/heuristic scoring -> `compact-core` subprocess (fixture input
  shape matched exactly, no adapter) -> decisions, per-stage timings,
  token receipt. Synthetic transcript generator included.

## Run

```sh
cd the repo root
python3 -m unittest discover -s shell/tests -v   # offline, mocked API
python3 -m shell.pipeline --tokens 110000        # writes results/pipeline.json
```

The pipeline runs cold (empty cache) then warm (all cache hits) with
the offline heuristic scorer and reports both.

## Assumptions and limits (honest list)

- Decisions API wire shape is assumed, not verified live: `POST
  {base}/decisions` with `model`, `highlight` once, `spans` excerpts,
  `questions`; answers as per-question probability distributions. The
  parser also accepts `probabilities` lists, `options`, dict-shaped
  answers and bare scores. Verify against the real API before first
  live use; the builder/parser are isolated for that fix.
- Borderline share on the synthetic transcript is high (~85%): this
  slice's prefilter decides only the obvious bands. The plan's local
  similarity (BM25/embedding) narrowing to a ~15% model band is not in
  this slice, so a remote scorer would currently see most spans.
  Offline heuristic scoring makes the pipeline numbers a floor for
  local cost, not a model-scored latency claim.
- Heuristic scorer is a deterministic stand-in (highlight term
  overlap + constraint/error/identifier markers), not a quality
  substitute for the decision models.
- Redaction is pattern-based; novel secret formats can slip through.
  It reduces exposure, it does not prove an excerpt is clean.
- Cache key includes highlight version for both axes, so a highlight
  change rescores load-bearing too (simpler invalidation).
