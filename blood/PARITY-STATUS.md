# Parity status: Keep Receipts Blood core

Last updated: 2026-12-28. This file is the claim boundary.

## Verified

- **Upstream parity (historical): 12/12**, all comparison subcounts 12/12. The
  Blood source was built on aarch64 with Blood 0.0.22 and verified
  against upstream Keep Receipts commit `08f0b1fbb4a7` on 2026-12-26.
  The run used 11 semantic fixtures and 1 malformed-input fixture.
- **Blood vs reference-from-spec: 12/12** with Blood 0.0.23 on
  x86_64, covering the pre-scored retention core.
- **Python-shell pipeline parity: 19/19** with Blood 0.0.23 on
  aarch64 (`python3 tools/parity.py` from `blood/`). That is 12 pre-scored
  fixtures plus 7 offline-mode fixtures (13-19) generated from the actual
  Python `shell` stages.
- **Offline stage coverage:** full expected JSON is compared, including
  `prefilter`, `narrowing`, `pins`, `scores`, token counts, span text, and
  rendered output. Floats compare within `1e-6`; `stats.ratio` within `0.001`.
- **Local generated-transcript probe: 4/4** (`python3 blood/tools/probe_takeover.py`
  from the repository root, aarch64). Cases cover 5k, 30k, 110k, and 110k plus
  giant unicode, collapsed logs, and secret-shaped fixtures. Decisions, tokens,
  prefilter, narrowing, pins, and redacted rendered text match the Python
  heuristic path exactly. The giant case splits 594 raw spans into 611, flags
  one secret-shaped span, and verifies redaction changes Blood's rendered text.
- Blood's own test suite passes 2 tests: the pre-scored contract and an
  offline-mode raw-span run. Release, guard, underflow guard, and ASan lanes
  pass 2/2.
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

## Boundary and not verified

- Offline Blood mode is parity-tested but is **not wired into the Python CLI
  pipeline**. The CLI still runs its deterministic stages in Python and calls
  Blood only in pre-scored mode.
- The generated-transcript probe compares Python's rendered text after
  redaction against Blood's rendered text after the same Python redaction.
  Blood's offline output is not redacted by Blood. Offline mode still receives
  raw span text and can score secret-shaped spans, so redaction must stay in
  the Python shell before display or storage.
- Store metadata for giant-span restore is still produced by Python stages.
  A full takeover would need Blood to expose split/collapse metadata or keep
  Python mapping spans for tombstone storage. That integration does not exist.
- Redaction, transcript segmentation, highlight extraction, decision-model
  scoring, API keys, network calls, SQLite, span store, MCP restore, and
  harness adapters remain Python and are outside these fixtures.
- Offline duplicate detection uses an unambiguous length-prefixed
  `kind + text` key; Python uses a SHA-256 digest of `kind + NUL + text`.
  Collision behavior is not compared.
- Score clamping: the reference clamps relevance/load-bearing to
  [0, 1]; upstream does not. Fixture scores are all inside [0, 1].
- Negative `tail_keep`.
- Duplicate span ids.
- Upstream itself has no JSON input layer, so the malformed fixture
  checks Blood's rejection behavior only.

## Re-run verification

Python 3.11+, stdlib only, no network or API key. From `blood/`:

```sh
python3 tools/parity.py   # current reference + Python-shell stages: 19/19
```

From the repository root, rebuild `blood/compact-core`, then run the
generated-transcript probe:

```sh
python3 blood/tools/probe_takeover.py   # synthetic full-path heuristic probe: 4/4
```

Historical upstream parity:

```sh
python3 tools/verify_upstream_parity.py \
  --upstream /path/to/keep-receipts-checkout \
  --fixtures fixtures \
  --blood ./compact-core
```

Regenerate the offline fixtures from the Python shell with
`python3 blood/tools/make_offline_fixtures.py` from the repository root.

Use `--dry-run` to validate paths and list fixtures without importing
upstream or running the binary. Exit 0 requires a full pass. Exit 1
means a diff; exit 2 means a setup or adapter-shape error.

The adapter assumes `jev_compact.compact.compact(spans, highlight,
scorer, budget_tokens, tail_keep=4) -> CompactResult`, plus the `Span`
and `Highlight` shapes in `src/jev_compact/`. If the API moves, the
verifier fails with an instructive message rather than guessing.
