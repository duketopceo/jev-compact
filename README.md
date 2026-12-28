# Keep Receipts

> Compaction that keeps the receipts.

Context compaction for agent harnesses: a decision model (or the offline
heuristic) scores transcript spans against the conversation's moving
highlight, keeps what still matters verbatim, and tombstones the rest as
one-line receipts restorable on demand. Formerly jev-compact; the Python
package (`jev_compact`) and legacy `JEV_*` env vars still work.

## Stack

- Python 3.11+ runtime, stdlib only.
- Python shell (`shell/`): segmentation, redaction gate, BM25 narrowing,
  parallel decision-model scoring, budget pins, quality flags, and a pure
  Python compact-core fallback parity-matched to Blood.
- Optional Blood native compact-core (`blood/compact_core`, Blood 0.0.23,
  pre-alpha) with 12/12 upstream parity in `blood/PARITY-STATUS.md`.
  Python owns keys, network, and redaction; Blood never sees a key.
- Decision models via OpenRouter: `typesafe/jev-1.16` primary,
  `perplexity/pplx-decider-v1.3:free` fallback; aliases include liquid and
  gemini. Heuristic scorer works offline with no key.
- Tombstone restore store + MCP server (`mcp_restore/`) and `keep-receipts`
  subcommands (`compact`, `restore`, `list`, `search`, `mcp`, `setup`,
  `doctor`, `status`, `uninstall`).
- Harness adapters (`adapters/`) and a staged Claude Code plugin draft
  (`claude-plugin/`, augment tier, requires the installed CLI).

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
git clone https://github.com/duketopceo/jev-compact
cd jev-compact
pip install -e .

keep-receipts compact --transcript session.jsonl --budget 8000
# legacy command name runs the same secure pipeline:
jev-compact compact --transcript session.jsonl --budget 8000

keep-receipts list
keep-receipts search "error text"
keep-receipts restore tsb_...        # receipt id from list/search/flags
keep-receipts mcp serve --store ~/.local/state/keep-receipts/tombstones.db

python -m pytest -q                  # all suites
```

Default store: `~/.local/state/keep-receipts/tombstones.db` (override with
`--store` or `KEEP_RECEIPTS_STATE_DIR`). MCP `serve` uses the same default. The store and its parent directory
are created with owner-only permissions. `compact` uses the heuristic when
`OPENROUTER_API_KEY` is unset or config sets `live_scoring: false`; pass
`--scorer heuristic` to force offline scoring.

Config: `~/.config/keep-receipts/config.json` (legacy
`~/.config/jev-compact/config.json` fallback; override with
`KEEP_RECEIPTS_CONFIG`). Keys: `budget_ratio`, `pin_share`, `narrow_share`,
`model_primary`, `model_fallback`, `concurrency`, `live_scoring`.
Scorer also honors `KEEP_RECEIPTS_MODEL_PRIMARY`,
`KEEP_RECEIPTS_MODEL_FALLBACK`, `KEEP_RECEIPTS_CONCURRENCY`, legacy `JEV_*`
names, and `OPENROUTER_API_KEY`.

## Harness install (Pi and OpenCode V2)

Pi is first, OpenCode V2 is second. Preview and apply global setup:

```bash
keep-receipts setup --all --dry-run
keep-receipts setup --all --apply
keep-receipts doctor
```

Setup writes only detected harnesses and only entries it owns. It is idempotent
and leaves unselected harnesses untouched. `keep-receipts uninstall --harness
pi` removes only the owned package entry. See
[`docs/keep-receipts/install.md`](docs/keep-receipts/install.md) for auth,
override, fail-open, and agent-guided setup details.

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
- `--budget` is a target, not a hard cap when tail spans or hard pins exceed
  it.
- MCP restore is read-only unless started with `--allow-write`.

## Docs

- `shell/README.md` — security shell modules and limits
- `blood/README.md` — Blood core build and parity boundary
- `mcp_restore/README.md` — restore store and MCP server
- `claude-plugin/README.md` — staged augment-tier Claude Code plugin
- `docs/keep-receipts/install.md` — Pi and OpenCode V2 setup, auth, and removal
- `docs/design.md` — current architecture notes
- `onboarding/SKILL.md` — local setup/tuning agent skill
- `packaging/README.md` — mise install contract (no release yet)
