# Keep Receipts — Readiness & Verification Status

Last updated: **2026-12-27**

This document is the honest status report for early adopters evaluating Keep Receipts. Every claim below separates **verified** behavior from **pending** external verification.

---

## Surface Readiness Matrix

| Surface / Topology | Status | Fidelity Tier | Notes |
|---|---|---|---|
| **CLI (`keep-receipts` / `jev-compact`)** | **Ready for early adopters** | Full | `compact`, `warm`, `restore`, `list`, `search`, `config`, `doctor`, `setup`, `mcp`. Stdlib-only Python 3.11+. |
| **MCP Restore Server (`keep-receipts mcp serve`)** | **Ready for early adopters** | Full | Stdio JSON-RPC, read-only by default (`--allow-write` opt-in), SQLite WAL + `busy_timeout`, untrusted-data framing, token-budgeted restore. |
| **Claude Code CLI + Desktop Code tab + VS Code** | **Ready (Augment tier)** | Augment | Shared `~/.claude` plugin/hooks/MCP. `PreCompact` runs compaction and populates `tombstone-index.json` + `tombstones.db` with `statusMessage` feedback; async `Stop` hook warms score cache between turns; `SessionStart(compact)` reinjects capped receipt pointers. Claude's built-in summarizer still runs. |
| **Claude Code Mods Replacement (`session.compact`)** | **Staged / Gated** | Replacement | Skeleton in `claude-plugin/mods/register.js` (`ENABLED = false`). Blocked on live verification of `claude-code.d.ts` `SessionMessage` shape, `precompute` caching, and upstream resume issue (`anthropics/claude-code#96485`). |
| **Blood Native Core (`blood/compact_core`)** | **Optional / Pre-alpha** | Parity-matched | Blood `0.0.23`, `12/12` golden fixture parity with Python core. Automatic fallback to `shell/core.py` on absence or runtime fault (`--require-core` for strict CI). |
| **Multi-Terminal / Multi-Subscription (19+ terminals)** | **Verified (hammer tested)** | Full | SQLite WAL + `BEGIN IMMEDIATE` retries, unique-temp model-scoped `ScoreCache`, and cross-process advisory-lock `SlotPool` (`global_concurrency`, default `8`) prevent local lock errors and cap concurrent in-flight API requests across terminals (offline hammer test runs with live scoring disabled). One `OPENROUTER_API_KEY` serves all local terminals. |
| **Personal SSH / WSL / Shared Linux Devbox** | **Ready (per-user isolation)** | Full | Owner-only state (`0700`/`0600`) per OS user (`~/.local/state/keep-receipts/`). |
| **Enterprise Managed Claude Code** | **Partial** | Augment / MCP | Classic hooks + MCP work unless enterprise sets `allowManagedHooksOnly`; `allowManagedModsOnly` blocks user mods only. |
| **Codex / OpenCode** | **Adapters staged** | Augment (V1) | Rollout/plugin adapters exist in `adapters/`. Pi and OpenCode V2 integration work is tracked separately. |
| **Anthropic Cloud (`claude.ai` web / Cowork cloud)** | **Not supported for local hooks** | N/A | Cloud sandboxes cannot run local binaries, SQLite stores, or local shell hooks. Bridging receipts to cloud sessions requires a future remote HTTPS MCP server. |
| **Antigravity / Chat-only harnesses** | **MCP restore only** | MCP/Skill | No host compaction-interception hook; receipts from CLI/Desktop sessions remain searchable and restorable via MCP. |

---

## Verification Matrix

| Suite | Scope | Status | Evidence |
|---|---|---|---|
| **Unit & Integration** | CLI, config/precedence, scorer, redaction, spans, pins, MCP restore, Claude plugin hooks | **PASS** | `pytest -q` (all suites green across Python 3.11–3.13, Linux + macOS in CI). |
| **Hammer Suite** | 20 concurrent processes (`compact` / `warm` / `search`), 500-call MCP load over 2,500 tombstones, chunked giant pipeline | **PASS** | `tests/test_hammer_chaos.py` — 0 lock errors, 0 corrupt files, 100% hash-verified verbatim restore. |
| **Chaos Suite** | Corrupt `score-cache.json` (5 forms), truncated live JSONL, parallel API 429/502/reset/missing-ID/NaN storms, Blood crash/timeout/bad-ELF fallback, unwritable store, hook chaos | **PASS** | `tests/test_hammer_chaos.py`, `shell/tests/test_core_fallback.py`, `tests/test_claude_plugin_hooks.py` — zero silent drops, fail-open hooks. |
| **Blood Parity** | Pre-scored retention core vs reference & upstream `compact()` | **PASS (12/12)** | `blood/PARITY-STATUS.md` (verified on aarch64 Blood `0.0.22` and x86_64 Blood `0.0.23`). |
| **Real 5-Harness Corpus Dry Run** | Claude Code, OpenCode, Codex, Grok Build, Hermes transcripts at 50% / 25% / 10% budgets (heuristic floor) | **PASS (budget)** | `docs/benchmarks.md` — budget overshoot `0.4–0.8%`, batched store `<370 ms`, `10/10` verbatim restore per harness. |
| **Live Decision-Model Recall Gate (`>=99%` @ 25%)** | Synthetic 648-needle loss & multi-round eval with `typesafe/jev-1.16` / `liquid/d1.3` | **PENDING key run** | Heuristic floor is `0.894` (100% recoverable via restore). Live runner wired: `python3 eval/loss.py --scorer live --model jev && python3 eval/scorecard.py`. |
| **Release Matrix (`v0.1.0` / `mise`)** | Cross-platform Blood builds & `mise use -g` install check | **PENDING dry run** | `.github/workflows/release.yml` runs five platform legs; Blood is built on Linux x86_64/arm64 and macOS arm64, with Python fallback archives on macOS x86_64 and Windows x86_64. Dry run required before tagging `v0.1.0`. |

---

## Two-Step Early-Adopter Quickstart

1. **Install & initialize:**
   ```bash
   git clone https://github.com/duketopceo/keep-receipts
   cd keep-receipts
   pip install -e .
   keep-receipts setup --non-interactive
   keep-receipts doctor
   ```
2. **Enable live decision-model scoring (optional; heuristic works offline):**
   - Set `OPENROUTER_API_KEY` in your shell (or `~/.config/keep-receipts/credentials.env` with `chmod 600`). Default primary is `typesafe/jev-1.16` (`~$0.0025` per 1M transcript tokens), fallback `perplexity/pplx-decider-v1.3:free` (`$0`).
   - Load the staged Claude Code plugin locally:
     ```bash
     claude --plugin-dir ./claude-plugin
     ```

---

## Known Caveats

- **OpenRouter required for live decision models:** Claude Max / Anthropic does not expose a calibrated decision-model endpoint (`score`/`noul`), so live scoring uses OpenRouter while offline heuristic scoring requires no key.
- **Augment-tier latency:** Under Claude Code classic hooks, Keep Receipts runs quickly (~`0.3–1s` warm) alongside Claude Code's built-in summarizer. Eliminating Claude's built-in summarizer latency awaits the verified mods replacement tier.
- **Redaction is pattern-based:** Secret-shaped spans are scored locally and redacted before storage/restore; novel formats can still slip through.
- **Blood is pre-alpha (`0.0.23`):** Python remains the security shell and automatic parity fallback; Phase 2 Blood expansion will port pure deterministic CPU stages (`split`, `prefilter`, `bm25`, `pins`) behind golden fixtures.
