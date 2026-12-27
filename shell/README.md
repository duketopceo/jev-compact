# Keep Receipts Python shell

Stdlib-only Python security shell around the compact core. Python owns
keys, network, redaction, and scoring; Blood never sees a key. Wire shape
live-verified 2026-12-26 (corpus + 15-model benchmark).

## Modules

- `spans.py` — `Span` (fixture-shaped), token estimator, content hash.
- `scorer.py` — scorer interface and backends: `typesafe/jev-1.16`
  primary, `perplexity/pplx-decider-v1.3:free` fallback, heuristic offline.
  OpenRouter Decisions requests batch 50 spans (cap 60), send the highlight
  once, ask two 0-9 rubric questions per span (`relevance_to_current`,
  `load_bearing`) plus optional secret `noul`, and normalize answers to
  0-1. Highlights are redacted through the same secret gate as excerpts.
  Persistent HTTPS transport, timeout, 429 backoff with retries. One model
  call is all-or-nothing: any batch failure raises `ScorerUnavailable` so
  `FallbackScorer` retries the next model on all spans rather than mixing
  heuristic decisions under a model backend. Malformed responses are
  treated as unavailability. API key comes from `OPENROUTER_API_KEY` env
  only; never logged or placed in the body.
- `redaction.py` — local secret gate: private-key blocks exclude the span;
  known key shapes, bearer tokens, JWTs, secret assignments, and
  high-entropy values are redacted in place and flagged. Plain hex hashes
  and identifiers are left alone.
- `cache.py` — score cache keyed by content hash + highlight version,
  atomic JSON writes (0600), hit/miss stats, incremental `prescore()`.
- `prefilter.py` — deterministic bands (obvious keep, superseded exact
  duplicates, empty, borderline), log collapse (stores the pre-collapse
  text in `meta["original_text"]` for verbatim tombstones), and pin-budget
  enforcement.
- `bm25.py` — local BM25 narrowing: confident extremes decided locally,
  uncertain band sent to the scorer, load-bearing markers exempted.
- `core.py` — pure-Python compact core fallback, parity-matched to Blood
  (`TAIL_KEEP=4`, `PIN_LOAD=0.8`, composite weights 0.65/0.35). Used when
  the Blood binary is absent.
- `pipeline.py` — split giant spans -> prefilter -> narrow -> redaction
  gate -> cache/heuristic/model scoring -> pin budget -> core subprocess
  (or Python core fallback) -> decisions, quality flags, timings, token
  receipt, and optional tombstone storage of original text.
- `flags.py` — structured quality flags with restore pointers.

## Run

```sh
cd the repo root
python3 -m pytest -q
python3 -m shell.pipeline --tokens 110000   # writes results/pipeline.json
```

## Limits (honest list)

- Redaction is pattern-based; novel secret formats can slip through.
  Stored secret spans are redacted on disk/restore, not recoverable raw.
- The heuristic scorer is a deterministic stand-in (highlight overlap plus
  constraint/error/identifier markers), not a quality substitute for live
  decision models.
- BM25 narrowing allocates model budget; it is not a recall guarantee.
  Marker detection scans span edges for very large spans.
- Cache key includes highlight version for both axes, so highlight changes
  rescore load-bearing too.
- Live scoring sends redaction-gated excerpts only for the narrowed band;
  secret-shaped spans are scored locally and never sent.
