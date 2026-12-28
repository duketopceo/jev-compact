# Install Keep Receipts in Pi and OpenCode V2

Pi is the first-class install target. OpenCode V2 is second. Claude Code and
OpenCode V1 are not changed by this installer.

## Prerequisites

- Python 3.11+ with the `keep-receipts` command installed and on `PATH`.
- Node 22.19+ for the Pi and OpenCode package entry points.
- At least one of Pi or OpenCode V2 installed.

The harness package finds the runtime in this order: `KEEP_RECEIPTS_BIN`,
`PATH`, then `~/.local/bin/keep-receipts`. Missing runtimes never block the
harness; hooks leave native compaction untouched.

## Setup

Preview every change without writing:

```bash
keep-receipts setup --all --dry-run
```

Apply the listed changes:

```bash
keep-receipts setup --all --apply
```

`--all` selects detected harnesses only. To select one, use
`--harness pi` or `--harness opencode`. Applying is the approval step: without
`--apply`, setup is always a dry run. A second apply reports `none` and writes
nothing. Unselected harness files are never touched.

The default package source is the public GitHub repository:
`git:github.com/duketopceo/keep-receipts` for Pi and
`github:duketopceo/keep-receipts` for OpenCode. No npm publication is
required. Override the source for a local checkout or a pinned Git ref:

```bash
keep-receipts setup --harness pi --apply --package /path/to/keep-receipts
keep-receipts setup --harness opencode --apply \
  --package github:duketopceo/keep-receipts#v0.1.0
```

Passing an explicit `npm:` spec for OpenCode strips that prefix. The npm
package `@duketopceo/keep-receipts` is not published yet.

Setup writes only these owned locations:

- Pi: `packages` in `~/.pi/agent/settings.json`.
- OpenCode V2: `plugins` in `~/.config/opencode/opencode.json(c)`.
- Ownership ledger: `~/.config/keep-receipts/install.json`.

Existing JSONC comments and trailing commas are accepted. The file is rewritten
as valid JSON with unrelated entries preserved. Malformed configs fail before
any harness is changed.

## Check and remove

```bash
keep-receipts doctor
PROJECT_ID=$(keep-receipts project-id)
keep-receipts status --project "$PROJECT_ID"
keep-receipts list --project "$PROJECT_ID"
keep-receipts search "needle" --project "$PROJECT_ID"
keep-receipts restore "$RECEIPT_ID" --project "$PROJECT_ID"
keep-receipts uninstall --harness pi --dry-run
keep-receipts uninstall --harness pi
```

Harness hooks derive the project ID from the session working directory:
lowercased directory basename, up to 32 characters, plus a 12-character SHA-256
suffix. Run `keep-receipts project-id` in that directory to get the exact ID.
Use `--cwd PATH` for another directory. Pass the same `--project "$PROJECT_ID"`
to `status`, `list`, `search`, and `restore`; a hand-written name such as
`my-project` will not match.

`doctor` checks the runtime, MCP command, store readability, auth source,
harness detection, and managed registrations. It prints the auth source, never
a key value. `status` lists only harnesses whose owned package is still present
in its config, plus any missing harnesses. `uninstall` removes only package
entries recorded in the ownership ledger. A package added
by hand is left alone.

## What each harness registers

- **Pi**: the extension registers the project-bound `keep-receipts` MCP server
  and replaces compaction through `session_before_compact`. A successful call
  returns the Keep Receipts summary, the original kept-entry boundary, and token
  count. It reads OpenRouter auth from Pi's model registry when exposed and
  passes it only through the child process environment.
- **OpenCode V2**: the plugin registers a project-bound MCP server with the V2
  MCP transform and hooks `compaction`. It sets `event.result.summary` only
  after a successful CLI call.

Both share one local SQLite store and record `harness` on each receipt. Search
is project-scoped by default. Cross-project search requires both the CLI flag
and explicit config opt-in:

```json
{
  "cross_project_search": true
}
```

Then run `keep-receipts search "needle" --all-projects`. MCP search stays
project-bound.

## Auth and failure behavior

Auth order for the CLI is `OPENROUTER_API_KEY`, then the OS keyring entry with
service `keep-receipts-openrouter` and account `keep-receipts`. Without auth,
Keep Receipts uses heuristic scoring. Keys are never written to harness
settings, receipts, logs, or command arguments.

Every hook is fail-open. Missing runtime, timeout, malformed input, or any hook
error returns no replacement result, so native compaction continues.

## Agent-guided setup

An agent should run the deterministic commands above and show the dry-run
output before asking for approval. It must not hand-edit Pi or OpenCode config
files.
