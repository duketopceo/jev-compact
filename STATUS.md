# Keep Receipts — Readiness & Verification Status

Last updated: **2026-12-28**

This document is the honest status report for early adopters evaluating Keep Receipts. Every claim below separates **verified** behavior from **pending** external verification.

---

## Surface Readiness Matrix

| Surface / Topology | Status | Fidelity Tier | Notes |
|---|---|---|---|
| **CLI (`keep-receipts` / `jev-compact`)** | **Ready for early adopters** | Full | `compact`, `warm`, `restore`, `list`, `search`, `config`, `doctor`, `setup`, `mcp`. Stdlib-only Python 3.11+. `setup` defaults to public GitHub package sources for harnesses; explicit `--package` overrides remain available. |
| **MCP Restore Server (`keep-receipts mcp serve`)** | **Ready for early adopters** | Full | Stdio JSON-RPC, read-only by default (`--allow-write` opt-in), SQLite WAL + `busy_timeout`, untrusted-data framing, token-budgeted restore. |
| **Claude Code CLI + Desktop Code tab + VS Code** | **Ready (Augment tier)** | Augment | Shared `~/.claude` plugin/hooks/MCP. `PreCompact` runs compaction and populates `tombstone-index.json` + `tombstones.db` with `statusMessage` feedback; async `Stop` hook warms score cache between turns; `SessionStart(compact)` reinjects capped receipt pointers. Claude's built-in summarizer still runs. |
| **Claude Code Mods Replacement (`session.compact`)** | **Staged / Gated** | Replacement | Skeleton in `claude-plugin/mods/register.js` (`ENABLED = false`). Blocked on live verification of `claude-code.d.ts` `SessionMessage` shape, `precompute` caching, and upstream resume issue (`anthropics/claude-code#96485`). |
| **Pi / OpenCode V2 package adapters** | **Implemented; mock-tested** | Replacement where host API allows | `setup` adds the package only for Pi and detected OpenCode V2. OpenCode V1 is detected and gets MCP restore only. Pi registers the project-bound MCP server and replaces compaction through `session_before_compact`. OpenCode V2 hooks `compaction` and sets `event.result.summary` after a successful CLI call. Setup and uninstall are ownership-scoped and idempotent. Node fake-runtime tests pass 15/15; live Pi and OpenCode V2 compaction sessions are not verified. |
| **Codex, Cursor, Gemini CLI, Hermes, Grok, Droid, Devin, Antigravity** | **Implemented; mock-tested** | Augment or MCP-only | `setup` writes only detected harnesses and preserves user entries. Claude Code plugin is augment tier. Codex and Gemini capture through hooks; Codex reinjects a pointer, while Gemini and Grok capture plus MCP restore without pointer injection. Cursor, Hermes, Droid, Devin, and Antigravity are MCP restore only. CLI-managed MCP entries use each vendor CLI with rollback on failure. Local dogfood receipts are recorded separately from mock tests. |
| **Blood Native Core (`blood/compact_core`)** | **Optional / Pre-alpha** | Parity-matched | Blood `0.0.23`. Historical `12/12` upstream pre-scored parity; current `19/19` parity against the Python shell, adding 7 offline fixtures for giant-span splitting, prefilter, BM25 narrowing, heuristic scoring, and pin budget. The Python CLI still runs those stages in Python and calls Blood in pre-scored mode only. Automatic fallback to `shell/core.py` on absence or runtime fault (`--require-core` for strict CI). |
| **Multi-Terminal / Multi-Subscription (19+ terminals)** | **Verified (hammer tested)** | Full | SQLite WAL + `BEGIN IMMEDIATE` retries, unique-temp model-scoped `ScoreCache`, and cross-process advisory-lock `SlotPool` (`global_concurrency`, default `8`) prevent local lock errors and cap concurrent in-flight API requests across terminals (offline hammer test runs with live scoring disabled). One `OPENROUTER_API_KEY` serves all local terminals. |
| **Personal SSH / WSL / Shared Linux Devbox** | **Ready (per-user isolation)** | Full | Owner-only state (`0700`/`0600`) per OS user (`~/.local/state/keep-receipts/`). |
| **Enterprise Managed Claude Code** | **Partial** | Augment / MCP | Classic hooks + MCP work unless enterprise sets `allowManagedHooksOnly`; `allowManagedModsOnly` blocks user mods only. |
| **Anthropic Cloud (`claude.ai` web / Cowork cloud)** | **Not supported for local hooks** | N/A | Cloud sandboxes cannot run local binaries, SQLite stores, or local shell hooks. Bridging receipts to cloud sessions requires a future remote HTTPS MCP server. |

---

## Verification Matrix

| Suite | Scope | Status | Evidence |
|---|---|---|---|
| **Unit & Integration** | CLI, config/precedence, scorer, redaction, spans, pins, MCP restore, Claude plugin hooks, all-harness setup and hooks | **PASS** | 2026-12-28 local matrix with Blood `0.0.23` core built: Python 3.11–3.14 each `pytest -q` -> `246 passed`; without native core `243 passed, 3 skipped`. `node --test harness/tests/*.test.mjs` -> `15 passed, 0 failed`; `ruff check --select E9,F src shell mcp_restore eval tests blood/tools` clean. CI covers Python 3.11–3.13 on Linux and macOS. |
| **Hammer Suite** | 20 concurrent processes (`compact` / `warm` / `search`), 500-call MCP load over 2,500 tombstones, chunked giant pipeline | **PASS** | `tests/test_hammer_chaos.py` — 0 lock errors, 0 corrupt files, 100% hash-verified verbatim restore. |
| **Chaos Suite** | Corrupt `score-cache.json` (5 forms), truncated live JSONL, parallel API 429/502/reset/missing-ID/NaN storms, Blood crash/timeout/bad-ELF fallback, unwritable store, hook chaos | **PASS** | `tests/test_hammer_chaos.py`, `shell/tests/test_core_fallback.py`, `tests/test_claude_plugin_hooks.py` — zero silent drops, fail-open hooks. |
| **Blood Parity** | Pre-scored retention core vs reference/upstream; offline pipeline stages vs Python shell | **PASS (19/19)** | `blood/PARITY-STATUS.md`: historical upstream `12/12` plus 7 offline fixtures for full-JSON stage parity. Blood tests pass 2/2; `python3 tools/parity.py` -> `parity: 19/19`. |
| **Stress & Scale** | 10K–1M token scale, pathological inputs, Unicode, invalid UTF-8, duplicates, contradictions, self-pinning, secret preview, timeout, store failure, idempotence | **PASS** | `KEEP_RECEIPTS_LIVE_SCORING=false python3 eval/stress.py` -> rc 0, every case PASS. At 1,014,061 tokens: cold `0.732s/1M`, warm p95 `0.662s/1M` (5 runs), peak RSS `128.2 MB`, decisions match. See `eval/results/stress.json`. |
| **Offline Heuristic Eval** | 12-seed synthetic 648-needle loss suite and multi-round compaction at 50% / 25% / 10% / 5% budgets, no model calls | **PASS (heuristic floor)** | `KEEP_RECEIPTS_LIVE_SCORING=false PYTHONPATH=.:src python3 eval/loss.py` -> recall @50% `0.9537`, @25% `0.8935` (`579/648`), @10% `0.5432`, @5% `0.4614`; recoverable via restore `1.0` at every budget. Successive 25% rounds: r1 `0.8935`, r2 `0.8102`, r5 `0.4259`. Narrowing scorer share `0.1189`. Live-model gates remain separate below. |
| **Real 5-Harness Corpus Dry Run** | Claude Code, OpenCode, Codex, Grok Build, Hermes transcripts at 50% / 25% / 10% budgets (heuristic floor) | **PASS (budget)** | `docs/benchmarks.md` — budget overshoot `0.4–0.8%`, batched store `<370 ms`, `10/10` verbatim restore per harness. |
| **Live Decision-Model Recall Gate (`>=99%` @ 25%)** | Synthetic 648-needle loss & multi-round eval with `typesafe/jev-1.16` | **FAIL (round 2)** | All 12 loss instances used `typesafe/jev-1.16` with no fallback: recall @50% `1.0`, @25% `1.0` (648/648), @10% `0.7176`, @5% `0.4769`. Successive 25% rounds: round 1 `1.0`, round 2 `0.9877` (640/648), round 5 `0.6636`. The `>=0.99` after-two-compactions gate fails at round 2 by `0.0023`; 8 delayed-relevance losses span seeds 20261229/20261230/20261232. Scorecard: recall @25% PASS, warm p95 `<=1s` PASS (0.663s/1M, 130.9 MB RSS), zero silent drops PASS, tombstone ID persistence PASS, borderline share `0.1189` PASS, continuation vs summarization PENDING. `eval/scorecard.py` exits 0 even when a gate reports FAIL. |
| **Release Matrix (`v0.1.0` / `mise`)** | Cross-platform Blood builds & archive contents | **PASS (5/5)** | Release run `52395613260` built all five legs; tag `v0.1.0` is published at https://github.com/duketopceo/keep-receipts/releases/tag/v0.1.0 for Linux x86_64/arm64, macOS arm64/x86_64, and Windows x86_64. Public macOS arm64 download checksum matched `SHA256SUMS`; archive binary returned `keep-receipts 0.1.0`, `doctor --json` returned `ok: true`, and archives contain zero `__pycache__`/`.pyc` entries. |

---

## Two-Step Early-Adopter Quickstart

1. **Install & initialize:**
   ```bash
   git clone https://github.com/duketopceo/keep-receipts
   cd keep-receipts
   pip install -e .
   keep-receipts setup --non-interactive
   keep-receipts setup --all --dry-run
   keep-receipts setup --all --apply
   keep-receipts doctor
   ```
   `setup --all` registers detected harnesses only. Override the package source with `--package` for a local checkout or pinned Git ref.
2. **Enable live decision-model scoring (optional; heuristic works offline):**
   - Set `OPENROUTER_API_KEY` in your shell (or `~/.config/keep-receipts/credentials.env` with `chmod 600`). Default primary is `typesafe/jev-1.16` (`~$0.0025` per 1M transcript tokens), fallback `perplexity/pplx-decider-v1.3:free` (`$0`).
   - Load the staged Claude Code plugin locally:
     ```bash
     claude --plugin-dir ./claude-plugin
     ```

---

## Known Caveats

- **Live recall gate is not green:** the live decision model passes recall @25% and the latency/drop/persistence gates, but fails the successive-compaction `>=0.99` gate at round 2 (`0.9877`). Round 5 degrades to `0.6636`. This is an unresolved live-model quality gap, not an untested path; the runs are recorded in the verification matrix.
- **Npm package is published:** `@duketopceo/keep-receipts@0.1.0` is live on the npm registry at https://www.npmjs.com/package/@duketopceo/keep-receipts. It ships the Pi and OpenCode harness adapters, not the Python or mise CLI. Registry metadata matched the expected shasum and repository, and a clean registry install verified the six packaged files and exports. Harness setup still defaults to public GitHub specs; `--package npm:@duketopceo/keep-receipts@0.1.0` selects the npm source. The matching npm-compatible tarball remains attached to the `v0.1.0` GitHub release (`SHA256 8924c892d830af041dedca4be199c0d66820cb64889224e26b571d37bd038b61`).
- **Harness live-session coverage:** All-harness setup and hook paths pass tests with fake harness CLIs and temporary homes. Pi local package install/load was smoke-tested. Live compaction sessions have not been verified for every harness. Hooks fail open to native compaction on missing runtime or error. OpenCode V1 gets MCP restore only. Runtime CLI MCP additions depend on each vendor CLI accepting the documented arguments.
- **OpenRouter required for live decision models:** Claude Max / Anthropic does not expose a calibrated decision-model endpoint (`score`/`noul`), so live scoring uses OpenRouter while offline heuristic scoring requires no key.
- **Augment-tier latency:** Under Claude Code classic hooks, Keep Receipts runs quickly (~`0.3–1s` warm) alongside Claude Code's built-in summarizer. Eliminating Claude's built-in summarizer latency awaits the verified mods replacement tier.
- **Redaction is pattern-based:** Secret-shaped spans are scored locally and redacted before storage/restore; novel formats can still slip through.
- **Blood is pre-alpha (`0.0.23`):** Python remains the security shell and automatic parity fallback. Blood offline mode now ports the deterministic CPU stages (`split`, `prefilter`, `bm25`, heuristic scoring, `pins`) and has 19/19 parity. It is not yet wired into the CLI pipeline, which still calls Blood in pre-scored mode. Redaction, keys, network, SQLite, and MCP remain Python-only.
