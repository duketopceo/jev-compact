# Parity status: Keep Receipts Blood core

Last updated 2026-12-26. This file is the claim boundary. If a statement
is not in "Verified" below, do not make it publicly.

## Verified

- **Upstream parity: 12/12, all three subcounts 12/12**, run
  2026-12-26 evening PT on omarchy-max (aarch64, Python 3.14.10),
  exit 0. Upstream checkout
  `~/Documents/github/personal/Keep Receipts` at commit
  `08f0b1fbb4a7a94e6870262eaa75c25ced58fc8f` (2026-10-04), reached
  via the `~/Projects/duketopceo/repos/Keep Receipts` symlink; checkout
  not modified. Route: the staging `compact-core` binary is x86-64,
  so `compact_core/` source was copied to a scratch dir on
  omarchy-max (`~/tmp/jev-parity-20261226`) with `fixtures/` and the
  verifier, built natively aarch64 (`blood test` passed,
  `blood build --release`), and the verifier ran there against the
  real checkout. Caveat: omarchy-max has **Blood 0.0.22**
  (#8172ba85) installed, so this run verifies the Blood source built
  with 0.0.22; the staging tree pins 0.0.23 for the local x86-64
  binary. Raw output: `results/upstream-parity-2026-12-26.txt`.
  Subcounts: upstream vs blood 12/12, upstream vs expected 12/12,
  blood vs expected 12/12. Malformed fixture: Blood exit 1, 0 bytes
  stdout; upstream side rejected in adapter conversion, as expected.
  Claim now verified: Blood `compact-core` matches upstream
  Keep Receipts `compact()` on 12 golden fixtures (11 semantic,
  1 malformed-rejection through the adapter and Blood), verified
  2026-12-26 against upstream commit `08f0b1f`, Blood source built
  with Blood 0.0.22 on aarch64.
- **Blood vs reference-from-spec: 12/12**, re-run 2026-12-26
  (`python3 tools/parity.py`, exit 0). Blood 0.0.23 (pinned, #304e45c1),
  binary `compact-core` in this staging tree.
- The reference is `tools/reference.py`, written by reading upstream
  `src/jev_compact/compact.py` and `src/jev_compact/spans.py` as text.
  It is not the upstream code.
- Comparison is semantic, same fields in `tools/parity.py` and
  `tools/verify_upstream_parity.py`: `kept_ids`, `dropped_ids`,
  tombstone ranges and receipts, per-span `decisions`,
  `tokens_before`/`tokens_after`, rendered `text` exact; `stats`
  spans/kept/tombstone_runs exact, `stats.ratio` within 0.001.
- Fixture set: 11 semantic fixtures (empty, all-keep, tight budget
  with pin, budget overshoot, exact score ties, unicode/escaped JSON,
  long tool output at 53,485 tokens, all-tombstone head, empty spans,
  120-span medium, tail-keep zero with pins) plus 1 malformed-input
  fixture (Blood exits nonzero, nothing on stdout).

That, plus the upstream run above, is the whole verified claim:
the Blood core matches both the from-spec reimplementation and the
real upstream `compact()` on these 12 fixtures.

## Not verified

- Anything not ported: segmentation, highlight extraction, heuristic
  and decision-model scoring, span store, MCP restore, harness
  adapters. Parity here covers only the pre-scored retention core.
- Score clamping: `tools/reference.py` clamps relevance/load_bearing
  to [0, 1]; upstream `compact()` does not clamp (read as text). All
  fixture scores sit inside [0, 1], so this divergence is untested.
  The verifier passes raw scores, so an out-of-range fixture would
  surface it as a diff.
- Negative `tail_keep`: the reference raises; upstream slicing
  behavior differs on paper. No fixture covers it.
- Duplicate span ids: upstream keep/tail logic is id-keyed and the
  fixtures use unique sequential ids (`s0`, `s1`, ...). Untested.
- Malformed-input rejection by upstream itself: upstream has no JSON
  input layer, so there is no upstream schema validation. In the
  verifier, the malformed fixture is rejected by the adapter's
  conversion (required keys, numeric scores) before `compact()` is
  called, and the output labels that phase. Only Blood's rejection
  is a product behavior.
- Two adapter normalizations to keep in mind when reading a green
  run: upstream `CompactResult` has no `decisions` field (the
  verifier synthesizes it from `kept_ids`, matching the reference),
  and spans without `token_est` get upstream `est_tokens(text)`
  (mirroring upstream `segment()`; the `Span` dataclass default is 0).

## How the upstream run was unblocked (2026-12-26)

The upstream clone in this staging tree failed an execution-risk
check in the environment where slices 1 and 2 were built, so its
code was read as plain text only there. That was an environment
restriction, not a finding about the upstream code. The fix was
running the verifier where executing Luke's own checkout is normal:
omarchy-max, done 2026-12-26 (see Verified above).

## The one command (re-run, on omarchy-max)

From the keep-receipts staging root, with `--upstream` pointing
at a real Keep Receipts checkout (adjust the path):

```sh
python3 tools/verify_upstream_parity.py --upstream ~/Keep Receipts --fixtures fixtures --blood ./compact-core
```

Python 3.11+ (upstream `pyproject.toml`), stdlib only, no network, no
API key: the verifier injects fixture scores through a fixed scorer
(the pattern from upstream `tests/test_compact.py`) and never touches
`JevScorer`. `--dry-run` validates paths and lists fixtures without
importing upstream or running the binary. Exit 0 only on a full pass,
1 on any diff, 2 on setup or adapter-shape errors. If the upstream
API has moved since it was read as text on 2026-12-26, the script
fails instructively and names the TODO-CONFIG block at its top as
the place to fix; it does not guess.

Upstream API shape the adapter assumes, from text reading:
`jev_compact.compact.compact(spans, highlight, scorer, budget_tokens,
tail_keep=4) -> CompactResult(text, kept_ids, tombstoned, dropped_ids,
tokens_before, tokens_after, stats)`; `jev_compact.spans.Span(id,
kind, text, turn_index, token_est)` and `est_tokens(text)`;
`jev_compact.highlight.Highlight(text, keywords, tail_span_ids)`;
scorer protocol `score(span, highlight) -> (relevance, load_bearing)`,
sequential unless the scorer sets `parallel_ok`. Package layout
`src/jev_compact/`, `__init__.py` exporting only `__version__`.

## What upgraded the claim

The 2026-12-26 run printed `parity: 12/12` with all three subcounts
at 12/12 and exit 0, so the claim in Verified above is earned, with
one wording adjustment from the original template: the Blood source
was built with Blood 0.0.22 (what omarchy-max has installed), not
0.0.23. Re-running with 0.0.23 on aarch64 would remove that caveat.

If the run is below 12/12, the subcounts localize it: blood-vs-expected
green but upstream-vs-expected red means the reference-from-spec
misread upstream (fix the reference, regenerate fixtures, recheck
Blood); upstream-vs-expected green but blood red means the Blood
port diverges. Either way the public claim stays at the verified
line above until a green run exists.
