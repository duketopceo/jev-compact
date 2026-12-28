# Blood compact-core

Optional native retention core for Keep Receipts, written in
[Blood](https://github.com/anomalyco/blood) 0.0.23. Blood is pre-alpha with
no backward compatibility before 1.0. The Python shell remains the
reference implementation and owns the CLI pipeline, decision-model scoring,
network, keys, redaction, SQLite, and MCP. This binary never sees an API key.

Prebuilt Blood toolchains exist for Linux x86_64, Linux arm64, and macOS
arm64. Other platforms use the Python fallback shell.

## What it does

`compact-core` accepts JSON on stdin or as a file argument. Two modes are
implemented:

- **Default pre-scored mode** consumes scored spans and returns keep/tombstone
  decisions. It applies tail-keep (default 4), load-bearing pins at 0.8,
  composite ranking (0.65 relevance + 0.35 load-bearing, stable ties), budget
  selection, tombstone receipts, token accounting, and rendered text.
- **`mode: "offline"` raw-span mode** accepts unscored spans plus
  `highlight_text`. It applies giant-span splitting, local prefiltering, BM25
  narrowing with marker exemption, deterministic heuristic scoring, pin-budget
  demotion, and compaction. The output adds `prefilter`, `narrowing`, `pins`,
  and `scores` stage objects.

The Python CLI still runs these deterministic stages in Python and calls only
the pre-scored Blood mode. Offline mode is parity-tested against the Python
shell but is not yet wired into the CLI pipeline.

Pre-scored input shape:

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

Pre-scored output: `kept_ids`, `dropped_ids`, `tombstones` (range and receipt),
per-span `decisions`, `tokens_before`/`tokens_after`, `stats`, and rendered
`text`. Offline mode also returns the four stage objects above. Malformed input
exits 1 with an error object on stderr and nothing on stdout.

## Boundary

Offline mode ports the pure deterministic CPU stages from Python: giant-span
splitting for supplied raw spans, prefilter, BM25 narrowing, heuristic scoring,
and pin-budget enforcement. Transcript segmentation, highlight extraction,
decision-model scoring, redaction, API keys, TLS/HTTPS, SQLite, span store, MCP
restore, and harness adapters stay in Python. The binary never sees an API key.

Fallback contract: any Blood problem (absent, non-executable, wrong
architecture, crash, timeout, or malformed JSON) falls back automatically
to `shell/core.py`. Pass `--require-core` to fail instead.

## Parity

Verified:

- Historical upstream parity: Blood matches upstream `compact()` on 12 golden
  fixtures (11 semantic, 1 malformed), all pre-scored.
- Current Python-shell parity: `python3 tools/parity.py` passes `19/19`.
  This covers the 12 pre-scored fixtures against `tools/reference.py` and 7
  new offline fixtures (13-19) against the Python shell stages. The offline
  comparison checks the full expected JSON, including stage stats, scores,
  pin sources, and rendered text.
- Local generated-transcript probe: `python3 blood/tools/probe_takeover.py`
  passes 4/4 cases (5k, 30k, 110k, and 110k plus giant unicode, collapsed
  logs, and secret-shaped fixtures). It compares decisions, tokens, stage
  stats, pins, and redacted rendered text against the Python heuristic path.
  It does not exercise live model scoring or receipt-store metadata.

See [PARITY-STATUS.md](PARITY-STATUS.md) for the exact claim boundary, known
untested cases, and verification commands. CI and release run `blood test`,
the release build, and fixture smoke checks.

## Bloody receipt

Animated terminal artwork is rendered by
[blood/tools/bloody_receipt.py](tools/bloody_receipt.py), with a plain snapshot
in [art/receipts-are-bloody.txt](art/receipts-are-bloody.txt). The animation
prints the receipt, counts up to the giant-probe totals, and drips blood down
the frame into a growing pool. It runs locally and makes no network calls.

```sh
python3 blood/tools/bloody_receipt.py             # looping animation, Ctrl-C to exit
python3 blood/tools/bloody_receipt.py --once      # final-frame snapshot
python3 blood/tools/bloody_receipt.py --once --color never  # plain snapshot
python3 blood/tools/bloody_receipt.py --frames 3 --fps 20   # finite animation test
```

## Build and verify

```sh
# Blood 0.0.23 via the pinned installer commit
curl -fsSLO https://github.com/anomalyco/blood/raw/f3fc22cb0beab5bef698feaf274a7d472deb61af/tools/install/install.sh
sh install.sh --version 0.0.23
export PATH="$HOME/.blood/bin:$PATH"

cd blood/compact_core
blood pkg fetch
blood test
blood build --release -o ../compact-core
cd ..
python3 tools/parity.py   # expect parity: 19/19
./compact-core fixtures/02-small-all-keep.input.json
```
