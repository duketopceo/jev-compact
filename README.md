# Keep Receipts

> Compaction that keeps the receipts.

Context compaction for agent harnesses: a decision model (or the offline
heuristic) scores transcript spans against the conversation's moving
highlight, keeps what still matters verbatim, and tombstones the rest as
one-line receipts restorable on demand. Formerly jev-compact; the Python
package (`jev_compact`) and legacy `JEV_*` env vars still work.

## Install

```sh
mise use -g github:duketopceo/keep-receipts@0.1.0
keep-receipts --version
```

Pin the release version explicitly. Mise's default 24-hour minimum release age
can hide a freshly published release from `@latest`.

## Stack

- Python 3.11+ runtime, stdlib only.
- Python shell (`shell/`): segmentation, redaction gate, BM25 narrowing,
  parallel decision-model scoring, budget pins, quality flags, and a pure
  Python compact-core fallback parity-matched to Blood.
- Optional Blood native compact-core (`blood/compact_core`, Blood 0.0.23,
  pre-alpha). It has historical 12/12 upstream parity and 19/19 parity
  against the Python shell stages, including offline prefilter, BM25
  narrowing, heuristic scoring, and pin enforcement. See
  `blood/PARITY-STATUS.md`. Eligible offline runs use the native pipeline;
  otherwise Python owns those stages plus keys, network, redaction, SQLite,
  and MCP, and Blood never sees a key.
- Decision models via OpenRouter: `typesafe/jev-1.16` primary,
  `perplexity/pplx-decider-v1.3:free` fallback; aliases include liquid and
  gemini. Heuristic scorer works offline with no key.
- Tombstone restore store + MCP server (`mcp_restore/`) and `keep-receipts`
  subcommands (`compact`, `restore`, `list`, `search`, `mcp`, `setup`,
  `doctor`, `status`, `uninstall`).
- Harness setup for 11 local agent harnesses: Pi, OpenCode, Claude Code,
  Codex, Cursor, Gemini CLI, Hermes, Grok, Factory Droid, Devin, and
  Antigravity. Capability depends on each harness's public extension surface;
  see the matrix below.

## How it works

1. Segment the transcript into spans (user turn, assistant block, tool
   call+result). Giant spans split before scoring.
2. Extract the moving highlight: last user intent, last assistant action,
   active files.
3. Prefilter local keeps/drops, BM25-narrow the borderline band (default
   0.15 of spans targeted), gate the scorer band through redaction, then
   score the rest with the decision model or deterministic heuristic.
   Secret-shaped spans are scored locally and never sent to a model.
4. Compact under a token budget: tail spans and load-bearing pins stay
   verbatim; the remaining spans become tombstone receipts in contiguous
   runs. The full original text is stored locally so every tombstoned span
   is restorable. Budget is a target: hard pins and the tail can exceed it,
   and strict `load_bearing >= 0.8` pins are not dropped by the core.
5. Restore receipts through the CLI or MCP server. Quality flags surface
   judgment calls (demoted pins, tombstoned user constraints, model/heuristic
   disagreement) with a restore pointer.

## Local setup

```bash
git clone https://github.com/duketopceo/keep-receipts
cd keep-receipts
pip install -e .

keep-receipts setup --non-interactive      # initialize config
keep-receipts setup --all --dry-run        # preview detected harness registrations
keep-receipts setup --all --apply          # register detected harnesses
keep-receipts doctor

keep-receipts compact --transcript session.jsonl --budget 8000
keep-receipts warm --transcript session.jsonl      # pre-score cache between turns
# legacy command name runs the same secure pipeline:
jev-compact compact --transcript session.jsonl --budget 8000

keep-receipts list
keep-receipts search "error text"
keep-receipts restore tsb_...        # receipt id from list/search/flags
keep-receipts config show
keep-receipts mcp serve --store ~/.local/state/keep-receipts/tombstones.db

python -m pytest -q                  # Python suites (including hammer & chaos)
npm ci                               # install Node test dependencies once
node --test harness/tests/*.test.mjs # harness package tests
```

In an interactive terminal, bare `keep-receipts` and `keep-receipts doctor` print
a short animated receipt banner. Redirected output, `--json`, hooks, and MCP
stay plain. Set `KEEP_RECEIPTS_NO_BANNER=1` to hide it or
`KEEP_RECEIPTS_NO_ANIMATION=1` to print it once without the reveal.

Default store: `~/.local/state/keep-receipts/tombstones.db` (override with
`--store` or `KEEP_RECEIPTS_STATE_DIR`). MCP `serve` uses the same default. The store uses SQLite WAL mode with
owner-only permissions (`0700` dir / `0600` file) for safe multi-terminal
concurrency. `compact` uses the heuristic when `OPENROUTER_API_KEY` is unset
(env or owner-only `~/.config/keep-receipts/credentials.env`) or config sets
`live_scoring: false`; pass `--scorer heuristic` to force offline scoring.

Config: `~/.config/keep-receipts/config.json` (legacy
`~/.config/jev-compact/config.json` fallback; override with
`KEEP_RECEIPTS_CONFIG`). Keys: `budget_ratio`, `pin_share`, `narrow_share`,
`model_primary`, `model_fallback`, `concurrency`, `global_concurrency`,
`live_scoring`. Precedence: CLI flags > `KEEP_RECEIPTS_*` env > legacy
`JEV_*` env > `config.json` > defaults.

## Harness install (11 local harnesses)

Preview and apply global setup for every harness detected on the machine:

```bash
keep-receipts setup --all --dry-run
keep-receipts setup --all --apply
keep-receipts doctor
keep-receipts status --project "$(keep-receipts project-id)"
```

Select one harness with `--harness <name>`. Setup writes only detected
harnesses and only components recorded in the ownership ledger. It is
idempotent, repairs owned drift, preserves user entries, and refuses malformed
configs before writing. `keep-receipts uninstall --harness <name>` removes only
owned components.

| Harness | Installed components | Capture | Pointer or summary inject | Restore |
|---|---|---|---|---|
| Claude Code | Plugin (`duketopceo/keep-receipts` marketplace) | PreCompact hook | SessionStart(compact) pointer | MCP |
| Codex | MCP via `codex mcp add`, hooks in `~/.codex/hooks.json` | PreCompact hook | SessionStart(compact) pointer | MCP |
| Gemini CLI | MCP and `PreCompress` hook in `~/.gemini/settings.json` | PreCompress hook | None | MCP |
| Grok | MCP CLI and `~/.grok/hooks/keep-receipts.json` | PreCompact hook | None | MCP |
| Pi | Package in `~/.pi/agent/settings.json` | `session_before_compact` | Summary replacement when host API allows | Package-registered MCP |
| OpenCode V2 | Package and static MCP | `compaction` hook | Summary replacement when hook fires | MCP |
| OpenCode V1 | Static MCP only | None | None | MCP |
| Cursor | Static MCP | None | None | MCP |
| Hermes | MCP via `hermes mcp add` | None | None | MCP |
| Factory Droid | Static MCP | None | None | MCP |
| Devin | Static MCP | None | None | MCP |
| Antigravity | Static MCP | None | None | MCP |

Package setup defaults to public GitHub sources. The harness package is also
published on npm as `@duketopceo/keep-receipts@0.1.0`; it contains the Pi and
OpenCode adapters, not the CLI. Override the Pi or OpenCode source with
`--package`. OpenCode V1 is detected
from `opencode --version` and is not given the V2-only package. All harness
hooks are fail-open. See
[`docs/keep-receipts/install.md`](docs/keep-receipts/install.md) for paths,
auth, ownership, and removal details.

## Security and known behaviors

- Secret-shaped spans are redacted before model requests and before text is
  written to the tombstone store. Redaction is pattern-based; novel formats
  can slip through. Stored secret-shaped spans are marked `secret` or `sensitive` and redacted,
  so restore returns the redacted form, not the original secret.
- Legacy transcripts with collapsed log runs store the pre-collapse span
  text as the tombstone verbatim, so restore stays verbatim.
- Scorer calls are all-or-nothing per model: if any batch fails, the model
  backend raises and the fallback chain retries the remaining spans; it does
  not mix heuristic decisions into a model-backed run. A malformed response
  is treated as scorer unavailability.
- Cross-process advisory locks (`global_concurrency`, default `8`) bound
  concurrent live OpenRouter requests across terminals on the same machine.
- Blood binary failures fall back automatically to `shell/core.py` (with a
  `core_fallback_python` quality flag) unless `--require-core` is set.
- `--budget` is a target, not a hard cap when tail spans or hard pins exceed
  it.
- MCP restore is read-only unless started with `--allow-write`.

## Docs

- `STATUS.md` — readiness matrix, hammer/chaos verification, and caveats
- `docs/benchmarks.md` — corpus shape, budget adherence, and restore timings
- `shell/README.md` — security shell modules and limits
- `blood/README.md` — Blood core build, fallback contract, and parity boundary
- `mcp_restore/README.md` — restore store and MCP server
- `claude-plugin/README.md` — staged augment-tier Claude Code plugin
- `docs/keep-receipts/install.md` — all-harness setup, capability matrix, auth, and removal
- `docs/design.md` — current architecture notes
- `onboarding/SKILL.md` — local setup/tuning agent skill
- `packaging/README.md` — mise install and release assets
