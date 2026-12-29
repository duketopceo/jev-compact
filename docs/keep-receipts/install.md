# Install Keep Receipts across agent harnesses

Keep Receipts wires itself into detected local harnesses with one ownership
ledger. Each harness gets only the components its public extension surface can
support. A missing hook or injection surface is reported as an MCP-only
integration, never simulated.

## Prerequisites

- Python 3.11+ with the `keep-receipts` command installed and on `PATH`.
- Node 22.19+ for the Pi and OpenCode V2 package entry points.
- At least one supported harness installed: Pi, OpenCode, Claude Code, Codex,
  Cursor, Gemini CLI, Hermes, Grok, Factory Droid, Devin, or Antigravity.

Setup resolves the CLI runtime from `KEEP_RECEIPTS_BIN`, then
`~/.local/bin/keep-receipts`, then stable `PATH` entries. `uv run` cache paths
are never persisted.

## Setup

Install the released CLI on PATH, pinning the release version explicitly:

```bash
mise use -g github:duketopceo/keep-receipts@0.1.0
keep-receipts --version
```

Mise's default 24-hour minimum release age can hide a freshly published release
from `@latest`; pin the version or wait for eligibility.

Preview every change without writing:

```bash
keep-receipts setup --all --dry-run
```

Apply the listed changes:

```bash
keep-receipts setup --all --apply
```

`--all` selects detected harnesses only. Select one with `--harness pi`, for
example. Applying is the approval step: without `--apply`, setup is a dry run.
A second apply reports `none` and writes nothing. Unselected harness files are
untouched.

Pi and OpenCode default to public GitHub package sources. The harness package
is also published on npm as
[`@duketopceo/keep-receipts@0.1.0`](https://www.npmjs.com/package/@duketopceo/keep-receipts).
The npm package contains the Pi and OpenCode adapters, not the `keep-receipts`
CLI. The same tarball is attached to the GitHub release:

```bash
curl -fsSLO https://github.com/duketopceo/keep-receipts/releases/download/v0.1.0/duketopceo-keep-receipts-0.1.0.tgz
printf '%s  %s\n' \
  8924c892d830af041dedca4be199c0d66820cb64889224e26b571d37bd038b61 \
  duketopceo-keep-receipts-0.1.0.tgz | shasum -a 256 -c -
```

Override the source with `--package`:

```bash
keep-receipts setup --harness pi --apply \
  --package 'npm:@duketopceo/keep-receipts@0.1.0'
keep-receipts setup --harness opencode --apply \
  --package 'npm:@duketopceo/keep-receipts@0.1.0'
keep-receipts setup --harness pi --apply --package /path/to/keep-receipts
```

OpenCode V1 is detected from `opencode --version`. It receives the static MCP
server entry only; the V2 package is skipped. OpenCode V2 receives both the
package and static MCP entry. An existing OpenCode `plugin` or `plugins` array
is preserved and the owned package is added to the active shape.

## Harness capabilities

| Harness | Owned locations | Capture | Reinject or replace | Restore |
|---|---|---|---|---|
| Claude Code | Marketplace plugin `keep-receipts@keep-receipts` | PreCompact, PostCompact, Stop hooks | SessionStart(compact) pointer | Plugin MCP |
| Codex | `~/.codex/config.toml` via CLI; `~/.codex/hooks.json` | PreCompact | SessionStart(compact) pointer | MCP |
| Gemini CLI | `~/.gemini/settings.json` | PreCompress | None | MCP |
| Grok | `~/.grok/config.toml` via CLI; `~/.grok/hooks/keep-receipts.json` | PreCompact | None | MCP |
| Pi | `~/.pi/agent/settings.json` | Package `session_before_compact` | Summary replacement when host API allows | Package MCP |
| OpenCode V2 | Active `opencode.json(c)` | Package `compaction` hook | Summary replacement when hook fires | MCP |
| OpenCode V1 | Active `opencode.json(c)` | None | None | MCP |
| Cursor | `~/.cursor/mcp.json` | None | None | MCP |
| Hermes | `~/.hermes/config.yaml` via CLI | None | None | MCP |
| Factory Droid | `~/.factory/mcp.json` | None | None | MCP |
| Devin | `~/.config/devin/mcp_config.json` | None | None | MCP |
| Antigravity | `~/.gemini/config/mcp_config.json` | None | None | MCP |

Claude Code is augment tier: its built-in summarizer still runs. Codex hooks
capture receipts and inject a bounded pointer after compaction. Gemini and Grok
capture receipts and expose them through MCP, without automatic pointer
injection. Cursor, Hermes, Droid, Devin, and Antigravity are MCP restore only.

Codex, Grok, and Hermes MCP entries are managed through their own CLIs. Setup
uses `codex mcp add`, `grok mcp add --scope user`, and `hermes mcp add` with a
2-second Hermes connect timeout. If the CLI fails, setup rolls back config
changes.

Direct JSON harnesses preserve unrelated keys and MCP entries. Gemini and
Codex hook setup preserves existing hook groups. Grok owns one dedicated hook
file and refuses to overwrite an unknown file already present at that path.
Package harnesses preserve unrelated config and user packages.

Setup writes ownership metadata to `~/.config/keep-receipts/install.json`.
Existing user registrations are never claimed. Uninstall removes only owned
components.

## Check and remove

```bash
keep-receipts doctor
keep-receipts status
keep-receipts list
keep-receipts search "needle"
keep-receipts restore "$RECEIPT_ID"
keep-receipts uninstall --harness pi --dry-run
keep-receipts uninstall --harness pi
```

Packaged hooks from the CLI store receipts under `project=default`, which is
the default for the static MCP server and the commands above. Direct CLI calls
can use another project: run `keep-receipts project-id --cwd DIR`, then pass
`--project ID` to `compact`, `status`, `list`, `search`, `restore`, or
`mcp serve`. The MCP server is project-scoped, so its configured `--project`
must match the stored receipts.

`doctor` checks the runtime, MCP command, store readability, auth source,
harness detection, and managed registrations. It prints the auth source, never
a key value. `status` lists harnesses whose owned package or components are
still present, plus missing harnesses.

## Auth and failure behavior

Auth order for the CLI is `OPENROUTER_API_KEY`, then the OS keyring entry with
service `keep-receipts-openrouter` and account `keep-receipts`. Without auth,
Keep Receipts uses heuristic scoring. Keys are never written to harness
settings, receipts, logs, or command arguments.

Every hook is fail-open. Missing runtime, timeout, malformed input, or any hook
error returns no replacement result, so native compaction continues. Hook
timeouts are bounded by `KEEP_RECEIPTS_HOOK_TIMEOUT` (default 12 seconds,
clamped to 25).

## Agent-guided setup

An agent should run the deterministic commands above and show the dry-run
output before asking for approval. It must not hand-edit harness config files.
Inspect registrations with `status` and `doctor`; never print credential values.
