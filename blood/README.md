# Keep Receipts Blood core (slice 1, staged locally, not published)

Deterministic retention core of [Keep Receipts](https://github.com/duketopceo/jev-compact)
ported to [Blood](https://github.com/anomalyco/blood) 0.0.23 (pinned, #304e45c1).
Blood is pre-alpha with no backward compatibility before 1.0; expect this code
to need updates as the language moves. Not dogfooded yet; Python remains the
reference implementation and owns scoring, network, keys, redaction, and the
MCP restore server. This binary never sees an API key.

## What was ported

`compact-core`: pre-scored spans JSON in (file argument or stdin),
keep/tombstone decisions JSON out. Tail-keep (last 4 spans never scored out),
load-bearing pin at 0.8, composite ranking 0.65 relevance + 0.35 load-bearing
with stable tie-breaking, budget knapsack, tombstone run receipts, token
accounting. JSON via `std.json.Value` end to end (member order and duplicate
keys preserved, numbers keep exact text); no typed derive, which would drop
unknown keys.

Input: `{"budget_tokens": int, "tail_keep": int = 4, "highlight_text": str,
"spans": [{"id", "kind", "text", "token_est"?, "relevance", "load_bearing"}]}`
Output: `kept_ids`, `dropped_ids`, `tombstones` (range + receipt), per-span
`decisions`, `tokens_before/after`, `stats`, rendered `text`.
Malformed input exits 1 with an error object on stderr and nothing on stdout.

## What was not ported (and Phase 2 boundary)

Segmentation, highlight extraction, heuristic and decision-model scoring,
span store, MCP restore, and harness adapters stay in the Python security
shell. **Security boundary:** Python owns API keys, TLS/HTTPS, redaction,
SQLite, and MCP; the Blood binary never sees a key or touches the network.

**Runtime fallback contract:** By default, any Blood binary problem (absent,
non-executable, wrong architecture, crash, timeout, or malformed JSON output)
falls back automatically to the parity-matched Python core (`shell/core.py`)
and emits a `core_fallback_python` quality flag when an existing binary failed.
Pass `--require-core` in CI/parity verification to fail loudly instead.

**Phase 2 Blood expansion (next deterministic CPU targets):** Benchmarks on
1M-token transcripts show the current Blood core takes ~21–85 ms while the
Python shell's pure-CPU stages take ~740 ms (`prefilter` ~330 ms, `bm25` ~320 ms,
redaction gate ~90 ms). Porting `split`, `prefilter`, `bm25`, and `pins` into
Blood behind golden parity fixtures—while keeping Python as the automatic
fallback and security shell—is the highest-leverage, lowest-risk way to expand
Blood coverage without exposing pre-alpha Blood `0.0.x` to TLS, keys, or SQLite.

## Parity

Verified so far, and only this: Blood vs reference-from-spec, 12/12
(2026-12-26, `python3 tools/parity.py`). 11 semantic golden fixtures
(empty, all-keep, tight budget with pin, budget overshoot, exact score
ties, unicode/escaped JSON, long tool output at 53,485 tokens,
all-tombstone head, empty spans, 120-span medium, tail-keep zero with
pins) plus 1 malformed-input fixture. Semantic comparison of decisions,
receipts, token counts, and rendered text.

Not yet verified: parity against the upstream Python package itself.
Fixtures were generated from a reference implementation written by
reading `compact.py` and `spans.py`, because the cloned repo failed an
execution-risk check in the build environment and its code was read as
text only, never run or imported. No public claim beyond the line
above until the upstream check runs green in a normal environment:

```sh
python3 tools/verify_upstream_parity.py --upstream ~/Keep Receipts --fixtures fixtures --blood ./compact-core
```

That runs all 12 fixtures through real upstream `compact()` (fixed
scorer from the fixture scores, no network or API key) and the Blood
binary, diffs upstream vs Blood vs expected, and exits nonzero on any
diff. Full claim boundary, known untested divergences (score
clamping, negative `tail_keep`, duplicate span ids), and what a green
run would let us say: `PARITY-STATUS.md`.

## Benchmarks (one pass, median of 20, external timing)

Linux x86_64, 4 CPUs, Blood 0.0.23, Python 3.12.3. Python numbers include
interpreter startup, labeled as such. Raw runs in `results/bench.json`.

| Measure | Blood compact-core | Python reference |
|---|---|---|
| Size | 351,008 B binary | 5,660 B script + 8,020,928 B interpreter |
| Cold start (empty fixture) | 2.2 ms | 52.8 ms |
| Largest fixture (219 KB in, 53,485 -> 62 tokens) | 5.6 ms | 51.6 ms |
| Medium fixture (120 spans) | 3.2 ms | 52.8 ms |

Honest read: most of the gap is Python interpreter startup, not compaction
logic. The Blood binary is a single 343 KiB file with ~2 ms startup; the
Python side is a 5.7 KB script that needs an 8 MB interpreter already
installed. Token receipt on the largest fixture: 53,485 -> 62 tokens.

## Build and verify

```sh
# Blood 0.0.23 via official installer (SHA-256 verified by installer)
curl -fsSLO https://github.com/anomalyco/blood/raw/HEAD/tools/install/install.sh
sh install.sh --version 0.0.23
cd compact_core && blood test && blood build --release -o ../compact-core
cd .. && python3 tools/parity.py   # expect parity: 12/12
python3 tools/bench.py             # writes results/bench.json
./compact-core fixtures/07-long-tool-output.input.json
```

## Slice 2 status (Dec 26, 2026, staged locally, nothing published)

- **Python security shell** (`shell/`, 29/29 tests): scorer interface with
  pinned `google/gemini-decision-2` primary, `perplexity/pplx-decider-v1.3`
  fallback, heuristic offline. Decisions request builder (batches of 50,
  highlight once, two 0-10 score questions per span), probability-weighted
  parser, persistent connection, fallback chain, key from env only.
  Redaction gate inside the builder: secret-shaped excerpts redacted or
  excluded before any payload exists, test-proven absent from serialized
  requests. Span-hash + highlight-version score cache, deterministic
  prefilter. Wire shape assumed, not verified live; no live calls made.
  Pipeline on synthetic 110,527-token transcript, heuristic only:
  110,527 -> 29,556 tokens, cold 212 ms, warm 114 ms (498/498 cache
  hits). Local-cost floor, not a 1s/1M claim. Borderline share was 85%,
  not the plan's ~15%; BM25/embedding narrowing is slice 3.
- **MCP restore server** (`mcp_restore/`, 10/10 tests): SQLite tombstone
  store, search/restore/inspect/list/stats, store/forget gated behind
  `--allow-write`, server-enforced restore budget, cross-project
  isolation, untrusted-historical framing. Official MCP SDK not
  importable offline, so minimal JSON-RPC stdio transport, called out in
  its README; store is transport-independent for the SDK swap.
- **Claude Code plugin** (`claude-plugin/`, staged): manifest, fail-open
  PreCompact/PostCompact/SessionStart hooks, skill, marketplace file.
  Fidelity tier: augment, built-in summarizer still runs. Mod skeleton
  for `session.compact` replacement staged inert (`ENABLED=false`);
  unknowns in `claude-plugin/MOD-NOTES.md`. `.mcp.json` still points at
  a placeholder path and must be repointed at `mcp_restore` before any
  public install; nothing produces `tombstone-index.json` yet.
- **mise packaging** (`packaging/`, staged): release workflow draft,
  per-platform archive naming, SHA256SUMS, aqua entry draft. Blood CI
  install step fails loudly as a TODO until pinned/checksum-verified
  per platform. No release made.
- **Parity**: unchanged claim. Blood vs reference-from-spec 12/12.
  Upstream executing remains unverified here (execution-risk check);
  one-command verifier for a normal machine in `PARITY-STATUS.md`.

## Slice 3 status (Dec 26, 2026, staged locally, nothing published)

Loss/stress eval built (`eval/`, 5 fast tests, raw per-instance losses
in `eval/results/`). Synthetic only, heuristic scorer, no live model:
numbers are a floor. 648 planted needles, 12 instances.

- Pareto exact recall at 50/25/10/5% budgets: jev heuristic
  0.954/0.894/0.542/0.465, recoverable via tombstone restore 1.0 at
  every budget. Extractive BM25 baseline beats jev-heuristic at
  10%/5% (0.688/0.528); pins + tail + header eat small budgets and
  the heuristic cannot see delayed-relevance code (3/35) or number
  (8/33) spans. Decision model pending live verification.
- BM25 narrowing (`shell/bm25.py`): scorer share 85% borderline ->
  12.2% of all spans, recall delta 0.0 at 25%, +0.079 at 10%.
  Narrow-before-gate reorder: warm 1M-token pipeline 0.92s/1M,
  cold 1.07s/1M, peak RSS 79MB (heuristic, no model call).
- Successive compactions (absolute 25% budget, new content between
  rounds): round 1 0.894, round 2 0.812, round 5 0.428.
- Stress: pathological outputs, unicode, invalid UTF-8 clean
  failure, duplicates, adversarial self-pin (heuristic gameable,
  disclosed), scorer-timeout fallback, zero silent drops. Secret
  leaking via tombstone receipt preview found and fixed (shell
  redacts rendered text/receipts); redaction path false-positive
  found and fixed. Store mints new tombstone ID per store() call:
  ID-persistence gate fails until content-hash upsert.
- Ship gates (`eval/results/scorecard.json`): pass warm latency
  (single-run, no model), zero silent drops, borderline share.
  Fail/pending live model: 99% recall at 25%, needle-after-2,
  continuation vs summarization (arm not faked offline).
