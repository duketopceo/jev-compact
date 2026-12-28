# AGENTS.md — Keep Receipts

This file is the agent entry point for this repository. Keep it accurate and
standalone; do not depend on personal external manuals.

## What this repo does

Keep Receipts compacts agent-harness transcripts without losing information.
It scores spans against the conversation highlight, keeps high-value spans
verbatim, and tombstones the rest with receipt IDs restorable from a local
SQLite store. The Python package is `jev_compact`; `keep-receipts` is the
canonical CLI and legacy `jev-compact` aliases still work.

## Architecture

- `src/jev_compact/keep_cli.py` — public CLI: `compact`, `warm`, `restore`,
  `list`, `search`, `config`, `doctor`, `setup`, `mcp`.
- `src/jev_compact/config.py` — effective config resolution and doctor checks.
- `src/jev_compact/transcript.py`, `spans.py`, `highlight.py`, `store.py` —
  legacy transcript loading and compatibility modules.
- `shell/` — secure pipeline: segmentation, prefilter, redaction gate, BM25
  narrowing, decision-model scoring, budget pins, quality flags, and the
  pure-Python core fallback.
- `blood/` — optional pre-alpha native `compact-core` and parity fixtures.
- `mcp_restore/` — stdio JSON-RPC restore server and SQLite tombstone store.
- `claude-plugin/` — Claude Code augment-tier plugin and hooks.
- `adapters/` — Claude Code, Codex, and OpenCode augment adapters.
- `eval/` — synthetic loss, stress, and scorecard evaluation runners.
- `packaging/` and `docs/keep-receipts/releasing.md` — release contract.

## Invariants

- Python 3.11+; runtime stdlib only.
- Compaction is non-destructive: never delete source transcripts, and every
  tombstone must resolve to verbatim text through the store or fallback
  mechanism.
- Keys, network calls, TLS, redaction, SQLite, and MCP stay in Python. The
  Blood process never receives an API key.
- Redact secrets before model calls and before persistence. Never log,
  commit, or echo API keys or transcript contents in tests or docs.
- Hooks are fail-open: a Keep Receipts failure must never block the host
  harness.
- Missing Blood binary falls back to Python unless `--require-core` is set.
- No commented-out code. Use git history instead.
- Add or update tests with every behavior change.
- Conventional commits. Agent-authored commits end with
  `Co-authored-by: Perplexity <noreply@perplexity.ai>` once.

## Validation

```bash
python -m pytest -q
ruff check --select E9,F src shell mcp_restore eval tests blood/tools
```

Use the installed local virtualenv when available. Do not run live scoring
without a key supplied through the environment and never print it.
