# Blood compact-core

Optional native retention core for Keep Receipts, written in
[Blood](https://github.com/anomalyco/blood) 0.0.23. Blood is pre-alpha with
no backward compatibility before 1.0. The Python shell remains the
reference implementation and owns scoring, network, keys, redaction,
SQLite, and MCP. This binary never sees an API key.

Prebuilt Blood toolchains exist for Linux x86_64, Linux arm64, and macOS
arm64. Other platforms use the Python fallback shell.

## What it does

`compact-core` accepts pre-scored spans as JSON (file argument or stdin)
and returns keep/tombstone decisions as JSON. Tail-keep (last 4 spans
never scored out), load-bearing pin at 0.8, composite ranking
0.65 relevance + 0.35 load-bearing with stable tie-breaking, budget
knapsack, tombstone run receipts, token accounting, and rendered text.

Input shape:

```json
{
  "budget_tokens": 8000,
  "tail_keep": 4,
  "highlight_text": "...",
  "spans": [
    {"id": "s0", "kind": "user_turn", "text": "...", "token_est": 42,
     "relevance": 0.8, "load_bearing": 0.9}
  ]
}
```

Output: `kept_ids`, `dropped_ids`, `tombstones` (range and receipt), per-span
`decisions`, `tokens_before`/`tokens_after`, `stats`, and rendered `text`.
Malformed input exits 1 with an error object on stderr and nothing on stdout.

## Boundary

Segmentation, highlight extraction, heuristic and decision-model scoring,
span store, MCP restore, and harness adapters stay in Python. Python owns
API keys, TLS/HTTPS, redaction, and SQLite.

Fallback contract: any Blood problem (absent, non-executable, wrong
architecture, crash, timeout, or malformed JSON) falls back automatically
to `shell/core.py`. Pass `--require-core` to fail instead.

## Parity

Verified: Blood `compact-core` matches upstream `compact()` on 12 golden
fixtures (11 semantic, 1 malformed). See [PARITY-STATUS.md](PARITY-STATUS.md)
for the exact claim boundary, known untested cases, and verification
command. The CI and release workflows also run `tools/parity.py` against
`tools/reference.py`.

## Build and verify

```sh
# Blood 0.0.23 via the pinned installer commit
curl -fsSLO https://github.com/anomalyco/blood/raw/f3fc22cb0beab5bef698feaf274a7d472deb61af/tools/install/install.sh
sh install.sh --version 0.0.23
export PATH="$HOME/.blood/bin:$PATH"

cd blood/compact_core
blood test
blood build --release -o ../compact-core
cd ..
python3 tools/parity.py   # expect parity: 12/12
./compact-core fixtures/02-small-all-keep.input.json
```
