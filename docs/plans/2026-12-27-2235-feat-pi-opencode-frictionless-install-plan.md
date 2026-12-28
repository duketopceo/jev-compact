---
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Pi and OpenCode V2 frictionless install

## Goal Capsule

**Objective:** A user can install Keep Receipts from Pi or OpenCode V2, compact safely with receipts, restore them through MCP, and manage one shared local store across supported harnesses.

**Means:** Thin harness packages call one global Python runtime and SQLite store; harness hooks replace compaction and fail open (KTD1, KTD2).

**Authority:** The Product Contract governs behavior. The Planning Contract governs implementation choices.

**Stop conditions:** Stop if secret material could be written into harness config, logs, or the store; if a hook can block native compaction; or if unsupported harness files would be mutated.

## Product Contract

### Summary

Support Pi first and OpenCode V2 second. One global runtime, SQLite receipt store, and MCP restore server serve both. Each harness package is thin and installable without hand-editing a config file.

### Problem Frame

Keep Receipts already has a CLI, store, and MCP server, but no supported way to install it into a daily harness. Pi has the cleanest replacement hook and should lead. OpenCode V2 is the next target.

### Requirements

- R1 — Pi package install works through `pi install` and auto-registers the compaction hook and MCP server.
- R2 — OpenCode V2 package install works through its plugin package mechanism and replaces compaction when the hook succeeds.
- R3 — Both harnesses use one shared runtime, one local SQLite store, and one MCP restore command. Receipts record their source harness. Verbatim transcripts remain local.
- R4 — Cross-project receipt search stays disabled unless the user opts in through config.
- R5 — `keep-receipts setup --all` detects supported harnesses, lists every planned change, requires approval before touching another harness, supports `--dry-run`, and is idempotent.
- R6 — `keep-receipts doctor`, `keep-receipts status`, and `keep-receipts uninstall --harness <name>` report or change only managed state.
- R7 — Auth uses host auth where exposed (Pi model registry), then `OPENROUTER_API_KEY`, then the OS keyring. Missing auth falls back to heuristic scoring. Keys never enter repo files, harness settings, logs, receipts, or command arguments.
- R8 — Every harness hook fails open. Missing runtime, timeout, malformed input, or hook error leaves native compaction untouched.
- R9 — Agent-guided setup calls deterministic CLI commands only. It never asks a model to hand-edit harness configuration.

### Acceptance Examples

- With Pi installed and no prior setup, `keep-receipts setup --all --dry-run` shows only planned Pi and OpenCode changes and writes nothing.
- With approval, setup registers each selected harness once; a second run reports no changes.
- During Pi compaction, a successful hook returns a summary and kept-entry boundary. With the runtime missing, the hook returns no compaction result.
- A receipt written by Pi and one written by OpenCode appear in the same store with distinct harness values and project-scoped MCP access.
- `uninstall --harness pi` removes only Keep Receipts entries owned by the installer.

### Scope Boundaries

**Out of scope:** OpenCode V1, Claude Code changes, hosted sync, UI, automatic publication to npm or PyPI, and cross-machine store sync.

**Deferred to Follow-Up Work:** Marketplace publication credentials and release automation, additional harnesses, and remote telemetry.

## Planning Contract

### Key Technical Decisions

- **KTD1 — Shared runtime, thin packages.** Python remains the source of compaction, storage, and MCP behavior. JavaScript packages only detect, serialize harness events, call the CLI, and register MCP.
- **KTD2 — Fail-open replacement hooks.** Hooks return replacement output only after a successful bounded CLI call. All errors and timeouts produce no result.
- **KTD3 — Managed setup ledger.** Setup records only entries it owns in `~/.config/keep-receipts/install.json`. Uninstall and idempotency use that ledger, never fuzzy matching.
- **KTD4 — Store schema migration in place.** Add nullable-or-default `harness` metadata through an idempotent SQLite migration; existing rows become `unknown`.
- **KTD5 — Capability-based auth bridge.** Pi passes provider auth from its model registry to the child environment. Other harnesses use env or OS keyring through the CLI.
- **KTD6 — Compact stdin protocol.** Add a stdin path and a hook JSON mode to the existing CLI so hooks do not create transcript files.

### High-Level Technical Design

```
Pi hook ─┐                         ┌─ setup / doctor / status / uninstall
         ├─ generic NDJSON ─ CLI ──┼─ pipeline + redaction ─ SQLite store
OpenCode ┘     stdin          JSON └─ MCP restore server (project-bound)
                                  ▲
                 runtime discovery + optional provider auth
```

```text
hook event -> serialize -> bounded CLI call -> valid JSON?
                                           yes -> return summary/boundary
                                           no  -> return nothing (native path)
```

### Assumptions

- Harness packages are not published in this change; local paths and git installs are supported and publish-ready metadata is included.
- Runtime discovery checks `KEEP_RECEIPTS_BIN`, `PATH`, then `~/.local/bin/keep-receipts`.
- Invalid or absent credentials are treated as unavailable, never as an error that blocks compaction.

## Implementation Units

### U1. Store harness metadata and opt-in project scope

**Goal:** Persist source harness and enforce cross-project search opt-in.

**Requirements:** R3, R4.

**Files:** `mcp_restore/store.py`, `src/jev_compact/keep_cli.py`, `.cursor/rules` if present, `tests/test_store.py`, `mcp_restore/tests/test_store.py`.

**Approach:** Migrate the tombstones table with a `harness` column defaulting to `unknown`. Thread optional harness metadata through write APIs and receipt payloads. Add explicit all-project search only when config enables `cross_project_search`. Keep MCP project-bound.

**Test Scenarios:** Existing database opens and migrates; duplicate content is idempotent; Pi/OpenCode harness values round-trip; default search cannot cross projects; opt-in search returns scoped results; MCP ignores cross-project requests.

**Verification:** Store and CLI tests pass against real SQLite files.

### U2. Add stdin compaction and hook-safe CLI output

**Goal:** Let packages invoke compaction without temporary transcripts and parse a stable result.

**Requirements:** R7, R8.

**Files:** `src/jev_compact/keep_cli.py`, `src/jev_compact/transcript.py`, `shell/redaction.py` only if needed, `tests/test_cli.py`.

**Approach:** Accept `--stdin` generic NDJSON, add `--harness`, and add an explicit hook result mode returning summary, stats, receipt count, and kept text. Resolve OpenRouter auth from environment or OS keyring without printing it. Heuristic mode remains the no-auth path.

**Test Scenarios:** Stdin NDJSON compacts; malformed input exits non-zero without traceback; emitted JSON contains no key; environment key reaches scorer selection; keyring absence falls back; hook output never includes secret spans.

**Verification:** CLI tests pass with a real temporary store and fake keyring command boundary only.

### U3. Implement setup, doctor, status, and uninstall

**Goal:** Provide deterministic shared installation management.

**Requirements:** R5, R6, R9.

**Files:** `src/jev_compact/setup.py`, `src/jev_compact/keep_cli.py`, `tests/test_setup.py`.

**Approach:** Detect harnesses from executable and config paths. Build a change plan first. Require an explicit approval flag or interactive confirmation before writes. Maintain an ownership ledger. Edit Pi settings and OpenCode config only through parsed structured writes; preserve unrelated entries and report unsupported formats. Doctor checks runtime, store, MCP command, auth availability, and managed registrations without printing secrets.

**Test Scenarios:** Dry run writes nothing; approval applies both harnesses; second apply is a no-op; unselected harness is untouched; malformed config fails safely; uninstall removes only owned entries; doctor never prints key values; unsupported harness is left untouched.

**Verification:** Setup tests pass with isolated home directories and real JSON files.

### U4. Package shared JavaScript and Pi extension

**Goal:** Deliver the Pi package and reusable runtime/serialization helpers.

**Requirements:** R1, R3, R7, R8.

**Files:** `package.json`, `harness/shared/runtime.mjs`, `harness/shared/serialize.mjs`, `harness/pi/index.mjs`, `harness/tests/runtime.test.mjs`, `harness/tests/pi.test.mjs`.

**Approach:** Add root package metadata with a `pi-package` manifest and Pi extension export. The extension registers MCP and subscribes to `session_before_compact`. It separates a recent kept tail, serializes the prefix, calls the CLI with stdin and timeout, and maps the result to Pi's compaction object. It reads Pi provider auth when exposed and passes it only through the child environment.

**Test Scenarios:** Runtime discovery order works; missing runtime is fail-open; timeout is fail-open; malformed CLI output is fail-open; valid result maps summary, kept boundary, and token count; auth is resolved without logging; tool-call blocks serialize as data; MCP registration uses the project-scoped store.

**Verification:** Node tests exercise helper modules and extension behavior with a fake executable boundary.

### U5. Package OpenCode V2 plugin

**Goal:** Deliver the OpenCode V2 replacement plugin.

**Requirements:** R2, R3, R8.

**Files:** `harness/opencode/index.mjs`, `harness/tests/opencode.test.mjs`, `package.json`.

**Approach:** Export an OpenCode plugin definition whose setup registers the V2 compaction hook and an MCP server definition when supported. Serialize event messages, call the same bounded CLI, and set the hook result only on success. Use env or keyring auth through the CLI.

**Test Scenarios:** Hook sets result on success; hook leaves result untouched on missing runtime, timeout, or parse error; project ID comes from plugin location; package metadata exposes the plugin entry.

**Verification:** Node tests pass against a fake OpenCode context and real subprocess boundary.

### U6. Update docs, CI, and roadmap

**Goal:** Make the install path discoverable and continuously tested.

**Requirements:** R1, R2, R5, R9.

**Files:** `README.md`, `docs/keep-receipts/plugin-plan.md`, `docs/keep-receipts/install.md`, `.github/workflows/ci.yml`, `harness/tests/fixtures/**`.

**Approach:** Document Pi first and OpenCode V2 second, setup/doctor/uninstall commands, auth behavior, fail-open behavior, and agent-guided setup. Add a Node test job alongside Python CI. Update the roadmap to reflect the narrowed order.

**Test Scenarios:** CI runs Python and Node suites; docs contain no secrets; documented commands match CLI help.

**Verification:** Full CI matrix and local test commands pass.

## Verification Contract

- Python: `python -m pytest -q`
- Python lint: `ruff check --select E9,F src shell mcp_restore eval tests blood/tools`
- Node: `node --test harness/tests/*.test.mjs`
- Package metadata: `npm pack --dry-run`
- Security: `gitleaks detect --no-git` when available; verify generated configs and test fixtures contain no real credentials.
- Manual smoke: isolated temporary HOME, dry-run setup, apply setup, rerun setup, doctor, status, uninstall, and parse hook output with fake runtime.

## Definition of Done

- All requirements have tests and pass both local suites.
- No secret value appears in config, logs, argv, test fixtures, or receipts.
- Setup, uninstall, schema migration, and package metadata are idempotent.
- Fail-open behavior is proven for missing runtime, timeout, malformed output, and valid output.
- Docs and roadmap state Pi first and OpenCode V2 second.
- No abandoned experiments, temporary files, or commented-out code remain.
