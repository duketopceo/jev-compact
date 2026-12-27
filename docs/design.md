# Keep Receipts — current design

Retention-filter compaction for agent transcripts. Instead of summarizing
everything into a lossy blob, Keep Receipts selects what stays verbatim and
stores every tombstoned span behind a one-line receipt.

## Pipeline

```
transcript -> segment -> highlight -> prefilter -> BM25 narrow
  -> redaction gate -> score -> pin budget -> compact core
  -> output + receipts (SQLite store) + quality flags
```

1. **Segment** (`src/jev_compact/spans.py`): events group into spans — user
   turns, assistant text, tool call+result. Giant spans split before
   scoring.
2. **Highlight** (`src/jev_compact/highlight.py`): last user intent, last
   assistant action, active file paths. Relevance is scored against the
   current highlight, not a session average.
3. **Prefilter** (`shell/prefilter.py`): obvious keeps (user constraints,
   unresolved errors, tail), superseded exact duplicates, empty spans,
   borderline to narrowing/scoring. Log collapse preserves original text
   for tombstone storage.
4. **Narrow** (`shell/bm25.py`): rank borderline spans by BM25 similarity
   to the highlight; decide confident extremes locally and send the
   uncertain band to the scorer (default target 15% of spans). Spans with
   load-bearing markers are exempt from local drop.
5. **Redaction gate** (`shell/redaction.py`): spans carrying secret shapes
   are scored locally and never sent to a model. Highlights are redacted
   before model requests. Rendered receipts and output text are redacted.
6. **Score** (`shell/scorer.py`): two axes per span, each 0-1 normalized
   from a 0-9 rubric — `relevance_to_current` and `load_bearing` — plus an
   optional `noul` secret question. Backends: OpenRouter decisions models
   (`typesafe/jev-1.16` primary, `perplexity/pplx-decider-v1.3:free`
   fallback) with parallel batches, or deterministic `HeuristicScorer`.
   Batch failure is all-or-nothing per model, so fallback chain handling
   cannot mix heuristic decisions into a model run.
7. **Pin budget** (`shell/pins.py`): user constraints and other pinned
   spans are capped at `pin_share` (default 60%) of budget; overflow is
   demoted and flagged.
8. **Compact core** (`blood/compact_core` or `shell/core.py`): weighted
   score `0.65 * relevance + 0.35 * load_bearing`; last 4 spans always
   kept; load >= 0.8 pins kept; remaining spans filled greedily under the
   budget and the rest become contiguous tombstone receipts. Budget is a
   target: tail and hard pins can exceed it.
9. **Store + restore** (`src/jev_compact/keep_cli.py`, `mcp_restore/`):
   tombstone spans are stored verbatim (except secret-shaped spans, which
   are redacted) in SQLite keyed by project + content hash. Duplicate
   content returns the existing receipt id. Restore by receipt id via CLI
   or MCP, with token budgets and untrusted-data framing.
10. **Quality flags** (`shell/flags.py`): demoted pins, tombstoned user
    constraints, superseded conflicts, redaction-gated spans, and
    model/heuristic disagreement, each with a restore pointer.

## Security boundary

- Python owns API keys, network calls, and redaction; the Blood core
  receives only score/span data and no key.
- Model transport requires HTTPS; tests may inject a local connection.
- Tombstone SQLite files are created 0600 inside a 0700 parent directory.
- Redaction is pattern-based and not proof that an excerpt is clean.

## Known open questions

- Recall at small budgets under the heuristic scorer is below the 99%
  target; live decision-model evaluation and summarization baseline remain
  pending. See `eval/README.md`.
- True Claude Code compaction replacement requires the mods surface; the
  plugin currently augments built-in compaction.
