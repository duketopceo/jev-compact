# Parity status: Keep Receipts Blood core

Last updated: 2026-12-28. This file is the claim boundary.

## Verified

- **Upstream parity: 12/12**, all comparison subcounts 12/12. The
  Blood source was built on aarch64 with Blood 0.0.22 and verified
  against upstream Keep Receipts commit `08f0b1fbb4a7` on 2026-12-26.
  The run used 11 semantic fixtures and 1 malformed-input fixture.
- **Blood vs reference-from-spec: 12/12** with Blood 0.0.23 on
  x86_64 (`python3 blood/tools/parity.py` from the `blood/` directory).
- The reference (`tools/reference.py`) was written from the upstream
  `compact.py` and `spans.py` source, not copied from upstream.
- Comparison is semantic: `kept_ids`, `dropped_ids`, tombstone ranges
  and receipts, per-span `decisions`, `tokens_before`/`tokens_after`,
  rendered `text`, and stats counts are exact; `stats.ratio` is within
  0.001.

Fixture set: 11 semantic fixtures (empty, all-keep, tight budget with
pin, budget overshoot, exact score ties, unicode/escaped JSON, long tool
output at 53,485 tokens, all-tombstone head, empty spans, 120-span
medium, tail-keep zero with pins) plus 1 malformed-input fixture.

## Not verified

- Anything outside the pre-scored retention core: segmentation,
  highlight extraction, scoring, span store, MCP restore, and harness
  adapters.
- Score clamping: the reference clamps relevance/load-bearing to
  [0, 1]; upstream does not. Fixture scores are all inside [0, 1].
- Negative `tail_keep`.
- Duplicate span ids.
- Upstream itself has no JSON input layer, so the malformed fixture
  checks Blood's rejection behavior only.

## Re-run verification

Python 3.11+, stdlib only, no network or API key. From `blood/`:

```sh
python3 tools/verify_upstream_parity.py \
  --upstream /path/to/keep-receipts-checkout \
  --fixtures fixtures \
  --blood ./compact-core
```

Use `--dry-run` to validate paths and list fixtures without importing
upstream or running the binary. Exit 0 requires a full pass. Exit 1
means a diff; exit 2 means a setup or adapter-shape error.

The adapter assumes `jev_compact.compact.compact(spans, highlight,
scorer, budget_tokens, tail_keep=4) -> CompactResult`, plus the `Span`
and `Highlight` shapes in `src/jev_compact/`. If the API moves, the
verifier fails with an instructive message rather than guessing.
