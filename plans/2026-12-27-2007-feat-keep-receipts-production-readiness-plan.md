---
title: "feat: Make Keep Receipts frictionless, multi-terminal resilient, and ready for real-world adoption"
type: feat
status: active
date: 2026-12-27
---

# feat: Make Keep Receipts frictionless, multi-terminal resilient, and ready for real-world adoption

## Summary & Goal Capsule

Make Keep Receipts safe, fast, and effortless enough that a heavy user running 19+ concurrent agent terminals across multiple subscriptions (or a casual user with 2 terminals) can set it up once, forget about it, see subtle feedback when it compacts, and never lose context—while publishing an honest, evidence-backed readiness report in the repository so early adopters know exactly what works today and what does not.

**Delivery shape:** **One PR** for all locally buildable and verifiable units (`U1`–`U8`). Each unit lands as an atomic commit in dependency order, keeping `main` green and shippable after every unit. Work gated on external vendor behavior, missing credentials, or unverified third-party APIs (Claude Code `session.compact` mod replacement verification, live-key eval execution, hosted remote MCP for Anthropic Cloud, and Blood stdlib-dependent ports beyond the deterministic core) is recorded in **Deferred to Follow-Up Work** rather than split into speculative PRs.

---

## Problem Frame & Feasibility Analysis

Keep Receipts already works mechanically on single-session dry runs (`132` passing tests, `12/12` Blood parity, budget tiers fixed to `<1%` overshoot on 5 real harness corpora). However, four gaps block real-world adoption:

1. **Multi-terminal durability gaps:** SQLite opens without WAL mode or `busy_timeout`, `ScoreCache` writes to a colliding `.tmp` filename without corrupt-JSON recovery or model-scoped keys, and 19 simultaneous compactions can fan out `19 × 8 = 152` parallel OpenRouter calls and trigger rate-limit storms.
2. **Broken "out-of-the-box" Claude Code loop:** `claude-plugin/hooks/precompact.py` records `capture.json` only and never runs compaction or writes `tombstone-index.json`, so `SessionStart` always reports that no tombstone index exists.
3. **Config & setup friction:** No `setup` or `doctor` command, an inverted env-vs-config precedence bug (`config.json` currently overrides `KEEP_RECEIPTS_*` env vars), unvalidated config ranges, and stale `duketopceo/jev-compact` repo URLs across docs.
4. **Unproven resilience & live quality:** No automated hammer/chaos test suite (concurrency, corrupt files, truncated JSONL, API/Blood faults) and no live decision-model scorecard run yet.

### Feasibility Matrix: What Is Feasible vs. Not Feasible

| Capability / Target | Verdict | Evidence & Constraint |
|---|---|---|
| **Claude Code CLI + Claude Desktop (Code tab) + VS Code extension** | **Feasible now** | All three share `~/.claude` config, plugins, hooks, MCP servers, and mods. One setup covers all three local surfaces. |
| **19+ terminals / 3 Claude Max plans sharing one OpenRouter key** | **Feasible now** | One `OPENROUTER_API_KEY` serves all local terminals (projected `~$0.0025` / 1M transcript tokens on `typesafe/jev-1.16`, `$0` on `perplexity/pplx-decider-v1.3:free`). Needs local cross-process queueing + SQLite WAL + atomic cache so terminals queue cleanly instead of colliding or tripping 429 storms. |
| **Zero-OpenRouter decision scoring using Claude Max alone** | **Not feasible** | Anthropic/Claude Max does not expose a calibrated decision-model endpoint (`score`/`noul` free-output-token primitives). OpenRouter (or another decision-model provider) is required for live scoring; offline heuristic mode remains the zero-key fallback. |
| **Subtle CLI/UI progress indicator ("spinning bubble" + attribution)** | **Feasible now** | Claude Code hook handlers support `statusMessage` (displays a live status line while a hook runs) and `SessionStart` `additionalContext` carries a concise receipt summary. Keep it non-intrusive and fail-open. |
| **Sub-second compaction & idle pre-scoring** | **Feasible (with tier caveat)** | Local warm compaction is already `0.3–0.9s` per 1M tokens. Adding an async idle/turn-end pre-scorer (`Stop` / `Notification(idle_prompt)` with `"async": true`) warms the score cache between turns so compaction hits `>90%` cache hits (`<300ms` local). **Caveat:** Under the **augment** tier (classic hooks), Claude's built-in summarizer still runs afterward, so total wall time is `Keep Receipts + Claude summarizer`. Eliminating Claude's summarizer latency requires the **mods replacement tier** (deferred until upstream resume bug `#96485` is verified fixed) or OpenCode V2 / Pi / Hermes. |
| **Local device & personal SSH / WSL devbox** | **Feasible now** | Claude Desktop SSH and WSL sessions run Claude Code on the remote host using that host's `keep-receipts`, hooks, MCP server, and `~/.local/state/keep-receipts/`. |
| **Shared team / enterprise Linux server** | **Feasible (per-user isolation)** | Works out of the box when each OS user keeps isolated `$HOME/.local/state/keep-receipts/` (`0700`/`0600`) and `$HOME/.config/keep-receipts/`. Enterprise `allowManagedHooksOnly` / `allowManagedModsOnly` policies can block user-installed hooks or mods; classic hooks survive `allowManagedModsOnly`. |
| **Anthropic Cloud (`claude.ai` web / Claude Code on the web / Cowork cloud)** | **Not feasible for local compaction** | Cloud sandboxes do not run the user's local Blood binary, local SQLite store, or arbitrary local shell hooks, and Claude mods do not run on `claude.ai` web. Only an optional future remote HTTPS MCP server could expose receipts to cloud sessions; intercepting cloud-side compaction is not possible. |
| **Antigravity & chat-only harnesses** | **MCP restore + skill only** | No public host compaction-interception hook exists to replace compaction inside Antigravity or `claude.ai` Chat. Receipts produced by CLI/Desktop sessions are still searchable/restorable via the standard stdio MCP server. |
| **Expanding Blood core ("more in Blood")** | **Selectively feasible (phased)** | Blood `0.0.23` is pre-alpha with no pre-1.0 stability guarantee. Today, Blood `compact-core` (`~21–85ms`) is *not* the bottleneck—the Python shell (`~740ms` for prefilter + BM25 + gate) is. Porting pure deterministic CPU stages (`split`, `prefilter`, `bm25`, `pins`) into Blood behind strict golden parity fixtures with automatic Python fallback is safe and cuts local latency ~3–5×; moving TLS/OpenRouter/keys/SQLite into Blood is **not** recommended until Blood stabilizes. |

---

## Requirements & Success Criteria

### Functional Requirements

- **R1 (Frictionless setup & diagnostics):** Provide `keep-receipts setup` (auto-detect installed harnesses, Blood binary, and key status; write validated config; optionally wire Claude plugin/MCP) and `keep-receipts doctor` (non-destructive health check covering config, permissions, SQLite WAL, Blood binary/fallback, OpenRouter key presence without printing secrets, and plugin wiring).
- **R2 (Correct config contract):** Enforce strict precedence `CLI flags > KEEP_RECEIPTS_* env > legacy JEV_* env > config.json > defaults`, validate all numeric/string/boolean ranges with actionable error messages, and expose `keep-receipts config show|validate`.
- **R3 (Multi-terminal concurrency & durability):** Guarantee safe concurrent access across 20+ simultaneous `compact`, `search`, `restore`, and `mcp serve` processes against a shared `tombstones.db` and `score-cache.json` with zero `database is locked` failures, zero torn writes, automatic recovery from corrupt cache files, model-scoped cache keys, and bounded cache size.
- **R4 (Cross-process API queueing & chunking):** Coordinate concurrent live OpenRouter scoring across terminals on the same machine via a local concurrency gate so N simultaneous terminals share a bounded in-flight request budget (preventing 429 storms), and guard giant transcripts (`>100 MB` / high span counts) with bounded chunked core execution or explicit streaming limits so compaction never OOMs or exceeds subprocess pipe caps.
- **R5 (Working Claude Code plugin loop with unobtrusive UX):** Wire `PreCompact` to actually run `keep-receipts compact` (under a strict deadline, fail-open) and emit `tombstone-index.json` + SQLite tombstones so `SessionStart(compact)` injects real receipt previews; add a concise `statusMessage` spinner to hook definitions; add an opt-in async idle pre-scoring hook (`Stop` / `Notification`) that warms `score-cache.json` without blocking the user.
- **R6 (Blood binary resilience):** Treat any Blood binary failure (missing binary, `OSError` / wrong arch, timeout, non-zero exit, malformed stdout) cleanly: fall back automatically to pure-Python `shell/core.py` (with an explicit warning/quality flag in report metadata) unless `--require-core` is set, and document the deterministic Blood expansion boundary.
- **R7 (Automated hammer & chaos test suite):** Ship a repeatable, CI-runnable `tests/test_hammer_chaos.py` covering multi-process contention, giant payloads, corrupt cache/DB/truncated JSONL, simulated API 429/502/timeout/partial-response storms, Blood binary faults, and hook failure modes.
- **R8 (Live eval harness & public readiness report):** Make `eval/loss.py` and `eval/scorecard.py` cleanly runnable against live decision models (`typesafe/jev-1.16`, `liquid/d1.3`) when `OPENROUTER_API_KEY` is supplied, and publish a clear, honest `STATUS.md` + updated README/packaging links (`duketopceo/keep-receipts`) documenting verified capabilities, tested matrices, and known limitations.

### Success Criteria

- 20 concurrent processes running `compact` + `restore` + `search` against one SQLite DB and one cache file complete with `0` lock errors, `0` corrupt files, and `100%` verbatim restore accuracy.
- Switching scorer backend (`heuristic` → `jev-1.16` → `liquid/d1.3`) never serves stale scores from a different backend.
- Corrupting `score-cache.json`, truncating the final line of a JSONL transcript, or pointing `--core` at a crashing/non-executable binary never crashes compaction or drops spans silently.
- In a Claude Code session with `claude-plugin` enabled, triggering compaction produces a populated `tombstone-index.json`, displays a brief `statusMessage` during hook execution, injects receipt pointers on `SessionStart(compact)`, and restores verbatim spans via MCP `tombstone_restore`.
- All existing 132 tests plus the new hammer/chaos/config/plugin tests pass in CI (`pytest`, `ruff`, `gitleaks`).

---

## Scope Boundaries

### In Scope
- Core durability, config precedence/validation, CLI setup/doctor/config ergonomics, local cross-process API concurrency gating, giant-transcript chunk guard, Blood graceful fallback, Claude Code augment-tier plugin completion + async cache warming, automated hammer/chaos tests, live-eval CLI flag support, and public readiness documentation (`STATUS.md`, README link updates).

### Non-Goals (Considered and Intentionally Not Built per 3.8)
- **Hosted multi-tenant cloud proxy or managed OpenRouter key brokering:** Adds auth, billing, and secret-custody liability far beyond a local-first tool. *Evidence that would change this:* Demand from enterprise/cloud-only users who cannot supply their own OpenRouter key.
- **Porting OpenRouter HTTPS/TLS, API keys, or SQLite/MCP into Blood:** Violates the repo's core security boundary ("Python owns keys/network/redaction; Blood never sees a key") and exposes users to pre-alpha Blood `0.0.x` breaking changes on security-critical paths. *Evidence that would change this:* Blood reaching 1.0 with an audited TLS/SQLite stdlib.
- **Background persistent OS daemon (`systemd` / `launchd` service) required for basic operation:** Adds install/upgrade/permission failure modes across macOS/Linux/WSL/SSH. File-based advisory locks (`fcntl`/`msvcrt`) + SQLite WAL achieve cross-process coordination with zero daemon lifecycle overhead. *Evidence that would change this:* Measured lock contention or connection-reuse latency exceeding 200ms at 20+ terminals.
- **Bypassing Claude Code's `allowManagedModsOnly` or `allowManagedHooksOnly` enterprise controls:** Never bypass admin guardrails; gracefully degrade to MCP/CLI restore when hooks are restricted.

### Deferred to Follow-Up Work (Blocked on External Verification / Credentials)
- **Claude Code Mods Replacement Tier (`claude-plugin/mods/register.js`):** Blocked on verifying `claude-code.d.ts` `SessionMessage` schema, `precompute` caching semantics, and upstream resume bug `anthropics/claude-code#96485` against a pinned Claude Code build on a real device.
- **Live OpenRouter Scorecard Run & Summarization Baseline:** Requires an active `OPENROUTER_API_KEY` (e.g., via OmaSeal on Luke's machine) to execute `U7`'s live eval runner and update `eval/results/scorecard.json` for the 99% recall and multi-round gates.
- **Blood Core Phase 2 (porting `split` + `prefilter` + `bm25` + `pins` to Blood):** Separate follow-up once `U4`'s fallback contract and `U6`'s parity/hammer tests are green and Blood `0.0.23` cross-platform release builds are proven on GitHub Actions.
- **OpenCode V2 (`ctx.session.hook("compaction")`), Pi, and Hermes replacement plugins** (tracked in `docs/keep-receipts/plugin-plan.md`).
- **Remote HTTPS MCP Server for Anthropic Cloud (`claude.ai` web / Cowork):** Requires OAuth/TLS deployment architecture separate from the stdlib local package.
- **First tagged `v0.1.0` GitHub Release & `mise use -g` matrix verification** (dry-run `.github/workflows/release.yml` across all 5 OS/arch legs after this PR merges).

---

## Key Technical Decisions

- **KTD1 — File-lock + SQLite WAL coordination instead of a mandatory background daemon:**
  - *Decision:* Use SQLite `PRAGMA journal_mode=WAL` + `busy_timeout=10000` for `tombstones.db`, unique temp files (`<name>.<pid>.<rand>.tmp` + `os.replace`) for `score-cache.json`, and a lightweight cross-process semaphore (fixed-slot advisory lockfiles under `~/.local/state/keep-receipts/locks/` limiting total concurrent remote batches across all terminals to `global_concurrency`, default `8`).
  - *Rationale:* Works identically on macOS, Linux, WSL, SSH devboxes, and shared servers with zero daemon installation, zero zombie processes, and zero socket-permission headaches—while still preventing 19 terminals from launching 152 concurrent OpenRouter requests.
- **KTD2 — Augment tier ships working end-to-end first; Replacement tier stays gated behind upstream verification:**
  - *Challenge to assumption:* A "sub-second compaction users immediately feel" is fully achievable locally, *except* in Claude Code classic hooks where Anthropic's built-in summarizer still runs. Rather than shipping an unverified `mods/register.js` that risks silently reverting history on `--resume` (`#96485`), we make the classic-hooks augment tier 100% functional now (producing real receipts + MCP restore + `statusMessage` feedback + async idle cache warming) and keep `mods/register.js` behind explicit verification criteria.
- **KTD3 — Strict precedence & model-scoped cache keys:**
  - *Decision:* Fix `default_scorer` and `keep_cli.py` so explicit CLI flags override `KEEP_RECEIPTS_*` env vars, which override `JEV_*` env vars, which override `config.json`, which override defaults. Change `ScoreCache.key` to `<span.hash>:<hl_version>:<backend_id>` (with a safe max-entry eviction cap, default `50_000` entries) so offline heuristic runs can never poison live decision-model runs.
- **KTD4 — Graceful Blood fallback with loud observability:**
  - *Decision:* Keep the Blood binary optional and fast. If Blood is present and healthy, use it; if it is missing, non-executable, wrong architecture, crashes, times out, or returns invalid JSON, automatically fall back to `shell/core.py` (unless `--require-core` is passed) and record `core_fallback_reason` in the report/quality flags so failures are never silent.
- **KTD5 — Deadlined, fail-open `PreCompact` + async idle pre-scoring:**
  - *Decision:* `PreCompact` invokes `keep-receipts compact` with a configurable tight wall-clock budget (default `8s`, well inside the `30s` hook timeout), writing `tombstone-index.json` atomically into the session state dir and appending tombstones to `${CLAUDE_PLUGIN_DATA}/tombstones.db`. On any timeout or error, `PreCompact` still records `capture.json` and exits `0` silently. An opt-in `Stop` hook (`"async": true`) runs incremental `keep-receipts warm --transcript <path>` when the transcript has grown past a span delta threshold so the score cache is already hot before compaction triggers.
- **KTD6 — Giant-transcript streaming/chunk guard:**
  - *Decision:* In `shell/pipeline.py`, when total serialized span count or byte payload exceeds safe single-shot core limits (e.g., `>16 MB` JSON or `>20,000` spans), compact in deterministic window chunks (preserving the global tail and cross-chunk dedupe) instead of piping a 100+ MB JSON blob into a single subprocess stdin.
- **KTD7 — Secure key discovery without secret sprawl:**
  - *Decision:* `keep-receipts setup` never writes API keys into `config.json` (which might be backed up or synced). It reads `OPENROUTER_API_KEY` from the environment (supporting OmaSeal/direnv/shell profiles) or an optional owner-only `0600` credentials file (`~/.config/keep-receipts/credentials.env`) loaded only by the Python shell, never passed to Blood or hooks stdout.
- **KTD8 — Tolerant JSONL transcript parsing for live sessions:**
  - *Decision:* During `PreCompact` or async `warm`, a live session JSONL file may have a partially flushed trailing line. `src/jev_compact/transcript.py` must tolerate and count a malformed trailing line (emitting a warning counter) instead of aborting compaction of the entire session.

---

## High-Level Technical Design

```mermaid
flowchart TB
    subgraph Terminals["N Concurrent Agent Sessions (CLI / Desktop Code / SSH / WSL)"]
        T1["Terminal 1\nPreCompact / Stop(async)"]
        T2["Terminal 2..19\nPreCompact / Stop(async)"]
        MCP["MCP Restore Servers\n(read-only default)"]
    end

    subgraph CLI["keep-receipts CLI & Python Security Shell"]
        CFG["Config Resolver\nCLI > KEEP_RECEIPTS_* > JEV_* > config.json"]
        PARSE["Tolerant JSONL Loader\n+ Giant-Span Split + Dedupe"]
        NARROW["Prefilter + BM25 Narrow\n+ Full-Text Redaction Gate"]
        CACHE["Model-Scoped ScoreCache\n(unique tmp + atomic replace + cap)"]
        QUEUE["Cross-Process Slot Lock\n(~/.local/state/keep-receipts/locks/)"]
        SCORER["Parallel OpenRouter Scorer\n(jev-1.16 -> pplx:free -> heuristic)"]
        CORE{"Blood compact-core\n(fallback: shell/core.py)"}
    end

    subgraph State["Owner-Only Local State (0700 / 0600)"]
        DB[("SQLite tombstones.db\nWAL + busy_timeout")]
        IDX["Per-Session\ntombstone-index.json"]
        CFILE["score-cache.json"]
    end

    T1 & T2 --> CFG --> PARSE --> NARROW --> CACHE
    CACHE -- "miss (non-secret)" --> QUEUE --> SCORER --> CACHE
    CACHE -- "hit / scored" --> CORE
    CORE --> DB
    CORE --> IDX
    CACHE --> CFILE
    MCP -- "concurrent reads" --> DB
```

### Multi-Terminal Compaction & Idle-Warm Lifecycle

```mermaid
sequenceDiagram
    participant CC as Claude Code (CLI / Desktop)
    participant Stop as Stop Hook (async: true)
    participant Pre as PreCompact Hook (statusMessage)
    participant KR as keep-receipts CLI
    participant Lock as Cross-Process Slot Lock
    participant OR as OpenRouter (jev-1.16)
    participant DB as tombstones.db (WAL)

    Note over CC,Stop: Between turns (idle/post-turn)
    CC->>Stop: Turn ends (non-blocking)
    Stop->>KR: keep-receipts warm --transcript ...
    KR->>Lock: Acquire shared slot (bounded across 19 terminals)
    Lock->>OR: Score only new delta spans
    OR-->>KR: Calibrated scores
    KR-->>KR: Atomic update score-cache.json

    Note over CC,Pre: Compaction fires (/compact or auto)
    CC->>Pre: PreCompact (shows statusMessage spinner)
    Pre->>KR: keep-receipts compact (deadline 8s)
    KR-->>KR: >90% ScoreCache hits -> Blood core (~25ms)
    KR->>DB: Batch upsert tombstones (1 WAL tx)
    KR-->>Pre: Atomic write tombstone-index.json
    Pre-->>CC: Exit 0 (silent stdout, fail-open)
    CC->>CC: SessionStart(compact) injects receipt preview
```

---

## Implementation Units

### U1. Config Contract, Precedence Fix, Validation, and `setup` / `config` / `doctor` CLI

**Goal:** Fix the env-over-config precedence bug, validate all config keys/ranges, support optional owner-only credentials loading without storing secrets in `config.json`, and add frictionless `setup`, `config`, and `doctor` subcommands.

**Requirements:** R1, R2, KTD3, KTD7

**Dependencies:** None

**Files:**
- Modify: `src/jev_compact/keep_cli.py`
- Modify: `shell/scorer.py`
- Create: `src/jev_compact/config.py`
- Create: `tests/test_config_doctor.py` (catches precedence inversions, invalid config ranges, secret-leak prevention, and doctor exit codes; misses interactive terminal TTY formatting nuances)

**Approach:**
1. Extract config loading, defaults, schema validation, and credential-file resolution into `src/jev_compact/config.py`.
2. Validate bounded ranges: `budget_ratio` in `(0.0, 1.0]`, `pin_share` in `[0.0, 1.0]`, `narrow_share` in `[0.0, 1.0]`, `concurrency` integer in `[1, 32]`, `global_concurrency` integer in `[1, 32]`, `live_scoring` boolean, `model_primary`/`model_fallback` non-empty strings. Reject unknown keys with a warning (not silent ignore) or clear error in `config validate`.
3. Fix `shell/scorer.py` `default_scorer` and `keep_cli.py` `_build_scorer` so resolution order is strictly `CLI flag > KEEP_RECEIPTS_* env > JEV_* env > config.json > built-in default`.
4. Add `keep-receipts config show` (prints effective resolved config with source per key, never printing API keys) and `keep-receipts config validate`.
5. Add `keep-receipts doctor` checking: config validity, state dir/DB permissions (`0700`/`0600`) and SQLite WAL status, Blood binary availability vs Python fallback, `OPENROUTER_API_KEY` presence (env or `0600` credentials file, masked), and detected harness locations (`~/.claude`, `~/.codex`, `~/.local/share/opencode`). Support `--json`.
6. Add `keep-receipts setup` (supports `--non-interactive` and defaults) that auto-detects harnesses, initializes `~/.config/keep-receipts/config.json` with `0600` permissions if absent, prints exact next command for Claude plugin install if not yet wired, and runs `doctor` to confirm green status.

**Patterns to follow:** Stdlib-only (`pathlib`, `argparse`, `json`, `os`), `CliError` error handling in `src/jev_compact/keep_cli.py`, owner-only permissions (`0700`/`0600`).

**Test scenarios:**
- Happy path: `KEEP_RECEIPTS_MODEL_PRIMARY=liquid` overrides `model_primary: "jev"` in `config.json`; `JEV_MODEL_PRIMARY` works when `KEEP_RECEIPTS_*` is unset; CLI `--budget-ratio` overrides `config.json`.
- Happy path: `keep-receipts setup --non-interactive` writes a valid `0600` `config.json` in a temp XDG/home dir and `keep-receipts doctor --json` returns exit `0` with structured checks.
- Edge cases: Legacy `~/.config/jev-compact/config.json` fallback still loads when new path is absent; `budget_ratio=1.0` and `narrow_share=0.0` succeed.
- Error paths: `budget_ratio: 1.5`, `pin_share: -0.1`, `concurrency: 999`, `live_scoring: "yes"`, or malformed JSON in `config.json` exit non-zero with an actionable field-level message.
- Security path: `config show --json` and `doctor --json` never contain the raw value of `OPENROUTER_API_KEY` even when set in env or `credentials.env`.

**Verification:** Effective precedence matches KTD3 across all keys; invalid configs fail fast with field names; `setup` and `doctor` work cleanly in offline and keyed environments without leaking secrets.

---

### U2. Concurrent Storage & Cache Hardening (SQLite WAL + Model-Scoped Atomic `ScoreCache`)

**Goal:** Eliminate cross-process lock errors, temp-file races, stale cross-model cache hits, corrupt-cache crashes, and unbounded cache growth.

**Requirements:** R3, KTD1, KTD3

**Dependencies:** None

**Files:**
- Modify: `mcp_restore/store.py`
- Modify: `shell/cache.py`
- Modify: `shell/pipeline.py`
- Modify: `shell/tests/test_shell.py` (catches cache key scoping, corrupt-JSON recovery, and eviction; misses multi-process OS scheduling contention, which `U6` covers)
- Modify: `mcp_restore/tests/test_mcp_restore.py` (catches WAL mode and concurrent read/write invariants on `TombstoneStore`)

**Approach:**
1. In `mcp_restore/store.py` `TombstoneStore.__init__`, configure SQLite connections with `timeout=15.0`, execute `PRAGMA busy_timeout = 15000`, and for non-`:memory:` paths enable `PRAGMA journal_mode = WAL` and `PRAGMA synchronous = NORMAL`. Ensure WAL/SHM sibling files remain inside the `0700` parent directory.
2. Wrap `store_many` and `store` write transactions in explicit `BEGIN IMMEDIATE` with bounded retry on transient `sqlite3.OperationalError` (`locked`/`busy`) so concurrent writers serialize cleanly instead of aborting mid-transaction.
3. In `shell/cache.py` `ScoreCache`:
   - Scope cache keys with a backend fingerprint (`<span.hash>:<hl_version>:<backend_key>`) derived from the active scorer identity (e.g., `heuristic`, `typesafe/jev-1.16`, `liquid/d1.3`) so switching backends never reuses stale scores.
   - Catch `(OSError, json.JSONDecodeError, ValueError, TypeError)` on load, reset to an empty store, and record a `corrupt_recovered` counter/flag instead of crashing.
   - Write to a unique same-directory temp file (`tempfile.NamedTemporaryFile(dir=..., prefix=".score-cache.", suffix=".tmp", delete=False)`) with `0600` permissions before `os.replace`, cleaning up on error.
   - Add an entry cap (default `50_000` entries) with deterministic pruning of oldest-inserted entries on `save()` so long-lived machines never accumulate multi-hundred-MB JSON caches.
4. Thread `scorer.cache_key` (or `scorer.name` / resolved primary model) through `prescore()` in `shell/cache.py` and `shell/pipeline.py`.

**Patterns to follow:** Existing `ScoreCache` atomic replace design and `TombstoneStore` `0700`/`0600` directory creation.

**Test scenarios:**
- Happy path: Newly opened file-backed `TombstoneStore` reports `journal_mode == "wal"` and preserves idempotent content-hash upserts under `store_many`.
- Happy path: Scoring identical spans with `HeuristicScorer` then a mocked remote scorer misses cache on the second run and stores both under distinct keys.
- Edge cases: Cache with entries exceeding `max_entries` trims to cap on `save()` while keeping most recent entries; empty/zero-byte `score-cache.json` loads cleanly.
- Error paths: Truncated/garbage JSON in `score-cache.json` triggers clean recovery (`corrupt_recovered=True`) and successful subsequent save; two writers invoking `ScoreCache.save()` concurrently never fail with `FileNotFoundError` on `.tmp`.

**Verification:** `TombstoneStore` runs in WAL mode with `busy_timeout`; `ScoreCache` recovers cleanly from corruption, isolates scores per backend, caps growth, and survives concurrent saves.

---

### U3. Cross-Process API Queue Coordinator, `warm` Subcommand, and Giant-Transcript Chunk Guard

**Goal:** Ensure 19+ concurrent terminals share a bounded OpenRouter concurrency budget without 429 storms, add incremental cache warming (`keep-receipts warm`), and prevent giant transcripts from exhausting memory or subprocess pipe limits.

**Requirements:** R4, KTD1, KTD5, KTD6, KTD8

**Dependencies:** U1, U2

**Files:**
- Create: `shell/queue.py`
- Modify: `shell/scorer.py`
- Modify: `shell/pipeline.py`
- Modify: `src/jev_compact/transcript.py`
- Modify: `src/jev_compact/keep_cli.py`
- Create: `shell/tests/test_queue_and_chunking.py` (catches slot acquisition/release, stale-lock cleanup, tolerant trailing JSONL parsing, chunk boundary preservation, and `warm` idempotence; misses live OpenRouter server-side rate-limit headers)

**Approach:**
1. Create `shell/queue.py`: a stdlib cross-process slot semaphore backed by `global_concurrency` advisory lockfiles (`fcntl.flock` on POSIX, non-blocking poll with jittered backoff and deadline fallback on timeout; clean no-op/threading semaphore fallback on platforms without `fcntl`). Each live HTTP batch request in `OpenRouterDecisionsScorer` acquires one slot before sending and releases it in `finally`, bounding total machine-wide in-flight OpenRouter requests across all terminals.
2. Add jittered exponential backoff on HTTP `429` (honoring `Retry-After` when numeric and within deadline) and bounded total scoring deadline so a rate-limited terminal falls back cleanly rather than hanging a hook.
3. Harden `src/jev_compact/transcript.py` so a malformed/truncated final line in a live JSONL file increments a skipped-line counter and continues instead of failing the whole load (while still failing if zero valid events exist).
4. Add a chunk guard in `shell/pipeline.py`: when serialized core payload exceeds a safe threshold (configurable, default `12 MB` or `15,000` spans), partition non-tail spans into contiguous chunks, run the core per chunk with proportional budgets, merge kept spans + tombstone runs in original order, and report `chunked: true` and `chunk_count` in the pipeline report.
5. Add `keep-receipts warm --transcript <path>` in `src/jev_compact/keep_cli.py`: parses transcript, runs split/prefilter/narrow/redaction, and calls `prescore()` to populate `score-cache.json` without modifying tombstones or printing compacted transcript text. Exits quickly if cache hit rate is already high or transcript mtime/size is unchanged.

**Patterns to follow:** `shell/scorer.py` all-or-nothing fallback contract (`ScorerUnavailable`), `shell/pipeline.py` pure-function stage structure.

**Test scenarios:**
- Happy path: `SlotPool(max_slots=2)` limits 6 concurrent threads/processes to at most 2 simultaneous holders and releases slots even when a worker raises.
- Happy path: `keep-receipts warm` populates `score-cache.json`, and a subsequent `keep-receipts compact` hits `100%` of the pre-scored band from cache.
- Edge cases: JSONL file with a half-written final line parses all preceding valid turns cleanly; transcript slightly above chunk threshold compacts within budget with preserved tail spans and zero lost span IDs.
- Error paths: Slot acquisition exceeding a tight deadline raises `ScorerUnavailable` so `FallbackScorer` degrades cleanly to `HeuristicScorer` with zero silent drops; HTTP 429 with `Retry-After` backs off and retries cleanly.

**Verification:** Machine-wide concurrent remote batches stay capped at `global_concurrency`; live truncated JSONL lines do not break compaction; giant transcripts compact without exceeding subprocess stdin limits; `warm` reliably pre-populates cache for sub-second compaction.

---

### U4. Blood Core Graceful Fallback & Deterministic Expansion Boundary

**Goal:** Guarantee that Blood binary problems never break a user's compaction workflow, surface clear fallback diagnostics, and document the deterministic Blood expansion contract.

**Requirements:** R6, KTD4

**Dependencies:** U1

**Files:**
- Modify: `shell/pipeline.py`
- Modify: `src/jev_compact/keep_cli.py`
- Modify: `shell/flags.py`
- Modify: `blood/README.md`
- Create: `shell/tests/test_core_fallback.py` (catches all Blood subprocess failure modes and `--require-core` strictness; misses real Blood compiler regressions across OS/arch, which CI `blood` job and release matrix cover)

**Approach:**
1. Refactor `_run_core` in `shell/pipeline.py` to return `(result_dict, core_engine, fallback_reason)` where `core_engine` is `"blood"` or `"python"`.
2. Catch `(OSError, subprocess.TimeoutExpired, json.JSONDecodeError, ValueError, RuntimeError)` and non-zero return codes when invoking `core_path`:
   - If `require_core=False` (default), fall back automatically to `shell.core.compact(core_input)` and record a concise `core_fallback_reason` (e.g., `"binary_absent"`, `"exec_error"`, `"timeout"`, `"nonzero_exit"`, `"malformed_output"`).
   - If `require_core=True` (`--require-core` CLI flag, used in parity/CI verification), raise loudly without falling back.
3. Add a `core_fallback_python` quality flag when a configured/existing Blood binary failed at runtime (not when the binary is simply absent on a Python-only install), and include `core_engine` in the CLI stderr summary JSON.
4. Update `blood/README.md` to clearly document the security boundary and the Phase 2 Blood roadmap (porting deterministic CPU stages `split` / `prefilter` / `bm25` / `pins` behind golden fixtures while keeping network/keys/SQLite in Python).

**Patterns to follow:** `shell/core.py` parity contract and `shell/flags.py` structured flag format.

**Test scenarios:**
- Happy path: Missing binary uses `"python"` quietly with `fallback_reason="binary_absent"` and no error flag.
- Error paths: Executable script returning exit code `1`, printing invalid JSON, sleeping past timeout, or unreadable/corrupt binary (`Exec format error`) all fall back to `shell/core.py`, preserve 100% span decisions, and emit `core_fallback_python` flag.
- Error paths: Same broken binary with `--require-core` fails fast with non-zero exit code.

**Verification:** No Blood binary failure can break user compaction in default mode, while CI/parity runs can strictly require Blood via `--require-core`.

---

### U5. Claude Code Plugin End-to-End Wiring, `statusMessage` UX, and Async Idle Pre-Scoring

**Goal:** Close the missing link in `claude-plugin/` so installing the plugin actually produces tombstones on compaction, shows a subtle native status indicator, reinjects real receipt previews on `SessionStart`, and optionally warms the cache asynchronously between turns.

**Requirements:** R5, KTD2, KTD5

**Dependencies:** U1, U2, U3, U4

**Files:**
- Modify: `claude-plugin/hooks/hooks.json`
- Modify: `claude-plugin/hooks/_common.py`
- Modify: `claude-plugin/hooks/precompact.py`
- Modify: `claude-plugin/hooks/sessionstart.py`
- Create: `claude-plugin/hooks/warm.py`
- Modify: `claude-plugin/README.md`
- Create: `tests/test_claude_plugin_hooks.py` (catches end-to-end hook JSON I/O, atomic `tombstone-index.json` creation, MCP store consistency, deadline fail-open behavior, and 10k `additionalContext` cap; misses real Claude Code TUI rendering of `statusMessage` until live-tested)

**Approach:**
1. Update `claude-plugin/hooks/hooks.json`:
   - Add concise `statusMessage` fields (`"Keep Receipts: indexing receipts…"` on `PreCompact`, `"Keep Receipts: loading receipt index…"` on `SessionStart`) so users get subtle visual attribution while hooks run.
   - Add an async `Stop` hook entry (`"async": true`, `"timeout": 15`) pointing to `hooks/warm.py` that warms `score-cache.json` between turns without blocking Claude Code.
2. Upgrade `claude-plugin/hooks/precompact.py`:
   - Always write `capture.json` first (preserving fail-open capture even if compaction times out).
   - Locate `keep-receipts` (checking `KEEP_RECEIPTS_BIN`, `shutil.which("keep-receipts")`, or `python3 -m jev_compact`), and invoke `compact` against `transcript_path` storing receipts into `${CLAUDE_PLUGIN_DATA}/tombstones.db` (matching `.mcp.json`!) with a bounded subprocess timeout (default `12s`, configurable via `KEEP_RECEIPTS_HOOK_TIMEOUT`).
   - Write `tombstone-index.json` atomically (`tmp + os.replace`, mode `0600`) with the session's newly stored receipt IDs, summaries, kinds, token counts, and any high-priority quality flags.
   - Remain 100% silent on stdout and exit `0` on every error/timeout (fail-open).
3. Create `claude-plugin/hooks/warm.py`:
   - Fail-open, silent, throttled (skip if warmed within the last `60s` or if transcript size grew by `<4 KB`), invokes `keep-receipts warm --transcript <path>` using the same state dir/cache path.
4. Update `claude-plugin/hooks/sessionstart.py` to surface concise stats (kept/tombstoned counts, latency, and any critical quality flags) alongside the capped receipt preview, staying strictly under `MAX_CONTEXT_CHARS = 8_000`.
5. Update `claude-plugin/README.md` to reflect that `PreCompact` now produces receipts automatically and document how to disable async warming (`KEEP_RECEIPTS_IDLE_WARM=0`) if desired.

**Patterns to follow:** Stdlib-only hooks in `claude-plugin/hooks/_common.py`, fail-open wrapper `run_fail_open`, `0600` file modes, zero PreCompact stdout.

**Test scenarios:**
- Happy path (integration): Pipe realistic `PreCompact` JSON (pointing at a real Claude JSONL fixture) into `precompact.py` → verify stdout is empty, exit code is `0`, `tombstones.db` contains receipts, and `tombstone-index.json` exists with valid receipt IDs → pipe `SessionStart` (`source: "compact"`) JSON into `sessionstart.py` → verify `additionalContext` lists those exact receipt IDs and stays `<8,000` chars → query `TombstoneStore` with those IDs and restore verbatim text.
- Happy path: `warm.py` warms the cache once and skips a second immediate invocation within the throttle window.
- Edge cases: `SessionStart` with `source: "startup"` prints nothing; `PreCompact` with 500+ tombstones caps preview lines cleanly under `8,000` chars.
- Error/failure paths: Missing `keep-receipts` binary, corrupt stdin JSON, unreadable transcript path, or simulated timeout all exit `0` with empty stdout and still record `capture.json` when input JSON was valid.

**Verification:** Running `precompact.py` → `sessionstart.py` → `keep-receipts restore` works end-to-end with zero manual CLI steps between hooks, and every failure mode stays fail-open.

---

### U6. Automated Hammer & Chaos Test Suite

**Goal:** Build a comprehensive, deterministic, CI-safe hammer and chaos test suite proving resilience under 20-process contention, pathological payloads, corrupt state, API faults, and Blood/hook failures.

**Requirements:** R3, R4, R6, R7

**Dependencies:** U1, U2, U3, U4, U5

**Files:**
- Create: `tests/test_hammer_chaos.py` (catches multi-process SQLite/cache/slot contention, giant chunking, corrupt files, HTTP 429/502/timeout/malformed-body storms, Blood crashes, and MCP load; misses real OpenRouter network jitter and real OS out-of-disk-space kernel errors)
- Modify: `eval/stress.py` (add multi-run p95 timing calculation so the latency gate reports real p95 instead of a single run)

**Approach:**
1. **Hammer tests (multi-process & scale):**
   - Spawn `20` concurrent worker processes mixing `keep-receipts compact`, `keep-receipts search`, `keep-receipts restore`, and `keep-receipts warm` against one shared `tombstones.db`, one `score-cache.json`, and one lock directory. Assert zero exceptions, zero lock errors, valid JSON cache at end, and 100% verbatim restore of sampled receipts.
   - Run a sustained MCP stdio session test (`500` sequential `tombstone_search` / `tombstone_restore` / `tombstone_list` JSON-RPC calls against a `5,000`-tombstone DB) verifying latency bounds and token-budget enforcement.
   - Run a giant-transcript test crossing the chunk guard threshold, verifying bounded memory, budget adherence, and complete span accounting (zero silent drops).
2. **Chaos tests (fault injection):**
   - Corrupt `score-cache.json` (truncated JSON, random binary bytes, wrong top-level JSON type) → compaction succeeds and rewrites valid cache.
   - Truncated trailing line + blank lines + unknown event types in JSONL transcript → compaction succeeds on valid turns.
   - Fake HTTP transport injecting mixed chaos across 8 parallel batches: HTTP `429` burst recovering on retry, persistent HTTP `502`/`503`, mid-response connection reset, truncated JSON, missing span IDs, NaN/null scores → verify all-or-nothing model fallback to fallback model and then `HeuristicScorer` with zero mixed scores and zero silent drops.
   - Blood binary chaos: missing path, non-executable file, crash (`exit 137`), garbage stdout, hung process exceeding timeout → verify graceful Python fallback and `core_fallback_python` flag.
   - Read-only / unwritable store path → verify explicit clean error on `compact` (never silent data loss) and fail-open exit `0` inside `PreCompact` hook.
3. Update `eval/stress.py` to run repeated warm trials (e.g., 5 runs) and record `warm_p95_sec_per_1m` alongside cold/warm numbers.

**Execution note:** Keep CI runtime fast (`<15s` for the hammer/chaos suite) by sizing synthetic fixtures to trigger real concurrency/chunking/fault paths without wasting minutes on CPU-bound filler; mark any extended soak variant with a clear opt-in env flag (`KEEP_RECEIPTS_SOAK=1`).

**Patterns to follow:** Existing `tests/` pytest style, `tests/test_mcp_server.py` stdio JSON-RPC helpers, `shell/tests/test_parallel_flags.py` fake transport pattern.

**Test scenarios:**
- Every hammer and chaos scenario listed in Approach 1–2 above is an explicit pytest case asserting both invariants (zero silent drops, exact restore, valid on-disk state) and absence of leaked secrets in stderr/stdout/store.

**Verification:** `tests/test_hammer_chaos.py` passes deterministically on repeated runs (`3x` back-to-back) in CI with zero flakes.

---

### U7. Live Decision-Model Eval Runner & Redaction False-Positive Audit

**Goal:** Enable one-command real-world / live-model evaluation against `typesafe/jev-1.16` and `liquid/d1.3` (plus p95 latency and redaction false-positive reporting) so Luke can run it from any device with an OpenRouter key and publish real live numbers into `eval/results/scorecard.json`.

**Requirements:** R8

**Dependencies:** U1, U2, U3, U6

**Files:**
- Modify: `eval/arms.py`
- Modify: `eval/loss.py`
- Modify: `eval/scorecard.py`
- Modify: `eval/README.md`
- Modify: `eval/tests/test_eval.py` (catches `--scorer` / `--model` wiring and scorecard schema generation using mocked scorer; misses live OpenRouter accuracy until run with a real key)

**Approach:**
1. Add `--scorer heuristic|live` and `--model <alias-or-id>` flags to `eval/loss.py` and `eval/scorecard.py` (defaulting to `heuristic` so CI stays offline and zero-cost).
2. In `eval/arms.py`, route `live` mode through `shell.scorer.default_scorer` with redaction gating and cost/latency/attempt telemetry recorded per arm.
3. Add a redaction false-positive breakdown metric to `eval/scorecard.py` (separating known key shapes vs high-entropy heuristics) so future tuning can shrink false-positive gating without weakening secret protection.
4. Keep `eval/README.md` updated with the exact single command to run the live scorecard when `OPENROUTER_API_KEY` is set.

**Patterns to follow:** Existing `eval/loss.py` and `eval/scorecard.py` JSON output schema.

**Test scenarios:**
- Happy path: `eval/loss.py` with an injected fake live scorer produces valid per-class recall, multi-round decay, and latency/telemetry fields in scorecard JSON.
- Edge cases: Running `--scorer live` without `OPENROUTER_API_KEY` exits cleanly with a clear message instead of silently pretending heuristic numbers are live-model results.

**Verification:** Offline eval tests remain green and fast; live-eval path is fully wired and verified with a mocked live scorer, ready for one-command execution on a keyed device.

---

### U8. Public Readiness Report (`STATUS.md`) & Repository Documentation Cleanup

**Goal:** Give prospective users and contributors a single honest, scannable picture of what works today, what is tested (unit, parity, hammer, chaos, corpus, live), how to set up in two steps, and what is still pending.

**Requirements:** R8

**Dependencies:** U1, U4, U5, U6, U7

**Files:**
- Create: `STATUS.md`
- Modify: `README.md`
- Modify: `packaging/README.md`
- Modify: `docs/keep-receipts/releasing.md`
- Modify: `claude-plugin/.claude-plugin/marketplace.json` (if pointing at stale repo URL)

**Approach:**
1. Create `STATUS.md` at repo root containing:
   - **Readiness badge table by surface:** CLI, Python Shell, Blood Core (`0.0.23`), MCP Restore Server, Claude Code Plugin (Augment vs Mods Replacement), OpenCode, Codex, Shared/SSH Server, Anthropic Cloud, Antigravity.
   - **Verification matrix:** Unit/integration tests, Blood `12/12` parity, hammer/chaos suite results, 5-harness corpus budget adherence, and honest status of live decision-model recall & `v0.1.0` release dry-run.
   - **Quickstart (2 steps):** `pip install -e .` (or `mise` once released) + `keep-receipts setup` + Claude plugin install.
   - **Known caveats:** OpenRouter key requirement for live decision models, augment-tier built-in summarizer latency vs future mods replacement, pattern-based redaction limits.
2. Fix stale `duketopceo/jev-compact` clone/marketplace/mise URLs to `duketopceo/keep-receipts` across `README.md`, `claude-plugin/README.md`, `packaging/README.md`, and `docs/keep-receipts/releasing.md` (while keeping notes that legacy `jev-compact` CLI alias and `JEV_*` env vars continue to work).
3. Link `STATUS.md` prominently from `README.md` and document `keep-receipts setup`, `keep-receipts doctor`, `keep-receipts config`, and `keep-receipts warm`.

**Test expectation:** `none` — documentation and metadata updates verified via link/grep consistency check and `claude-plugin` JSON schema validity in `U5` tests.

**Verification:** Zero stale `duketopceo/jev-compact` install commands remain in user-facing quickstarts; `STATUS.md` accurately reflects verified test/eval results without overclaiming unverified items.

---

## System-Wide Impact, Risks & Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| **Hook timeout slows or annoys Claude Code users** | If `PreCompact` hangs on a slow network or 500 MB session, users feel lag during `/compact`. | Strict `12s` hook deadline + `statusMessage` feedback + async `Stop` cache warming so compaction is mostly local cache hits (`<300ms`); fail-open exit `0` always. |
| **Cross-process lock starvation or orphaned lockfiles** | A crashed terminal could stall 18 other terminals if lockfiles weren't OS-kernel-managed. | Use OS advisory locks (`fcntl.flock`), which the kernel automatically releases immediately on process crash/SIGKILL, plus a bounded acquisition timeout falling back to `HeuristicScorer`. |
| **SQLite WAL growth under heavy MCP read load** | Long-lived read-only MCP servers can prevent WAL checkpointing if they hold open read transactions. | `TombstoneStore` methods keep read queries short-lived with no lingering open transactions; periodic passive checkpointing happens automatically on commit. |
| **High-entropy redaction false positives push too many spans off the decision model** | On real corpora, ~10–13% of spans were gated due to hashes/IDs, forcing heuristic scoring on those spans. | Measure false-positive breakdown explicitly in `U7` before loosening any redaction regex; never weaken secret detection without redaction regression tests. |
| **Claude Code `PreCompact` stdout contract** | Any stray `print()` in `PreCompact` becomes Claude's compaction summary instructions. | Enforce zero-stdout invariant in `tests/test_claude_plugin_hooks.py` across happy paths, timeouts, and error paths. |

---

## Open Questions & Deferred Implementation Notes

1. **Async idle warming default (`on` vs `opt-in`):** Plan defaults `Stop` async warming to **enabled with conservative throttling** (`60s` cooldown + `>=4 KB` transcript growth, heuristic-only unless `live_scoring` + key are active) so users automatically get sub-second compaction without extra config, with `KEEP_RECEIPTS_IDLE_WARM=0` as an instant kill switch. Confirm if you prefer opt-in instead.
2. **Exact chunk-guard threshold (`12 MB` / `15,000` spans):** Final tuning can be confirmed against synthetic benchmarks during `U3`/`U6` implementation.
3. **Claude Code `mods/register.js` resume bug (`#96485`) & live OpenRouter scorecard:** Deferred until verified on a real device with Claude Code and an unlocked OpenRouter key (OmaSeal).
4. **Release matrix dry-run (`v0.1.0`):** Run `workflow_dispatch` on `.github/workflows/release.yml` right after this PR lands to validate Blood `0.0.23` builds across all 5 OS/arch targets before tagging.
