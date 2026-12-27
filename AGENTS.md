# AGENTS.md — jev-compact

> This file is the agent entry point for this repo.
> Full agent context lives at: https://github.com/duketopceo/luke-agents

Inherits from [luke-agents/AGENTS.md](https://github.com/duketopceo/luke-agents/blob/main/AGENTS.md). This file specializes; it does not replace.

## What This Repo Does

Context compaction engine for agent harnesses. Scores transcript spans against the conversation's moving highlight using TypeSafe's Jev System One decision model (calibrated `score`/`noul` primitives, free output tokens), retains high-value spans verbatim, tombstones the rest with restorable receipts. Ships a stdio MCP restore server and per-harness adapters (Claude Code first).

## Key Files

- `src/jev_compact/keep_cli.py` — `keep-receipts` / legacy `jev-compact` entry: `compact`, `restore`, `list`, `search`, `mcp`
- `shell/pipeline.py` — segment → prefilter → redaction gate → scoring → pin budget → Blood core (or `shell/core.py` Python fallback)
- `shell/redaction.py` — local redaction gate; secrets stay out of requests, highlights, and stored tombstones
- `shell/scorer.py` — TypeSafe Decisions (`typesafe/jev-1.16`) + fallback (`perplexity/pplx-decider-v1.3:free`), heuristic offline scorer
- `shell/core.py` — pure-Python parity fallback when the Blood binary is absent
- `mcp_restore/` — stdio JSON-RPC MCP server (`keep-receipts mcp serve --store PATH`) + SQLite tombstone store
- `adapters/` — Claude Code, Codex, and OpenCode augment-style adapters
- `claude-plugin/` — staged keep-receipts hooks plugin
- `docs/design.md` — pipeline, store, flags, and security spec
- `packaging/` — cross-platform release workflow and draft installer metadata

## Current Status

- [x] In development
- [ ] Deployed
- [ ] Production traffic

## Active Issues / Known State

- Live Decisions scoring uses OpenRouter `POST /api/alpha/decisions` with `state` + `questions` (`score`/`noul`/`choice`) primitives, verified 2026-12-26; primary and fallback models are pinned in `shell/scorer.py`.
- `typesafe/jev-1.16` live wire shape is documented in `shell/README.md`; re-verify on model changes.
- Codex and OpenCode adapters are augment-style; only Claude Code hooks have automated tests.
- Legacy `src/jev_compact/cli.py`, `compact.py`, and `store.py` remain for transcript loading and compatibility tests; the public CLI routes exclusively through `keep_cli.py`.

## Agent Instructions (repo-specific)

- Python 3.11+, **stdlib only** for the core package — no runtime deps without discussion.
- Type hints on every signature; `pathlib` over `os.path`; `logging` over `print` (CLI output excepted).
- Compaction is non-destructive by design: never delete source transcripts; tombstones must resolve back to verbatim spans via the store.
- Tests run with full `pytest` from the repo root (or `uvx --with pytest pytest`); CI runs ruff `E9,F` and gitleaks.
- Default: follow duketopceo/luke-agents for all standards.


## Code graph index (optional accelerator)

This repo may be indexed by `codebase-memory-mcp` (CBM) on an agent's local
machine — `.codebase-memory/` is gitignored. If your harness exposes CBM
tools (`search_graph`, `trace_path`, `get_architecture`, `detect_changes`),
prefer them for structural questions — symbol lookup, caller/callee traces,
impact analysis — instead of grep/read loops. Reindex after large refactors
(`index_repository`); treat `.codebase-memory/graph.db.zst` as a local cache
artifact, never commit it.
