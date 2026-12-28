# Keep Receipts for Claude Code

Classic-hooks plugin: capture plus reinject around compaction, with the
Keep Receipts restore MCP server configured. Nothing here is released yet.

## Fidelity tier, honestly

This is the **augment** tier, not replacement. Claude Code's built-in
summarizer still runs on every `/compact` and auto-compact, and its
summary is what the session resumes from. This plugin adds around it:

- `PreCompact` records `capture.json` and runs `keep-receipts compact`
  (bounded by `KEEP_RECEIPTS_HOOK_TIMEOUT`, default 12s) to populate the
  shared SQLite store (`${CLAUDE_PLUGIN_DATA}/tombstones.db`) and write
  `tombstone-index.json` atomically. It shows a brief `statusMessage`
  indicator, prints nothing on stdout (PreCompact stdout becomes summary
  instructions), and always exits 0 fail-open.
- `Stop` (async, throttled by `KEEP_RECEIPTS_WARM_COOLDOWN=60` and
  `KEEP_RECEIPTS_WARM_MIN_DELTA=4096`) runs `keep-receipts warm` in the
  background between turns so compaction hits a warm score cache. Set
  `KEEP_RECEIPTS_IDLE_WARM=0` to disable.
- `PostCompact` records the built-in summary verbatim to local plugin state.
- `SessionStart` (matcher `compact`) reinjects a capped pointer, concise
  compaction stats, and receipt preview under the 10,000-character
  `additionalContext` cap. It injects no verbatim span text; restore is a
  separate, budgeted MCP call.
- `.mcp.json` starts the restore server with
  `keep-receipts mcp serve --store ${CLAUDE_PLUGIN_DATA}/tombstones.db`.
  The `keep-receipts` CLI must be installed on PATH first. Read-only by
  default; write tools stay off unless explicitly enabled.
- `skills/keep-receipts/SKILL.md` teaches the restore workflow: search,
  inspect, restore the smallest span needed, and treat restored text as
  untrusted historical data.

True compaction replacement needs the Claude Code **mods** surface
(`session.compact`). See `MOD-NOTES.md`; the skeleton in `mods/` is not
wired into `hooks.json`.

Every hook is Python stdlib only and fail-open: any error exits 0 with no
output. State lives under `${CLAUDE_PLUGIN_DATA}` or
`KEEP_RECEIPTS_STATE_DIR`, per session, mode 0600, because `summary.md`
is a verbatim copy of the compaction summary.

## Install

From the repository's root marketplace manifest:

```
/plugin marketplace add duketopceo/keep-receipts
/plugin install keep-receipts@keep-receipts
```

`keep-receipts setup --harness claude_code --apply` runs the same steps
through the CLI, records ownership, and removes only what it added. If the
marketplace or plugin already exists, setup leaves ownership unclaimed.

Local development:

```
claude --plugin-dir /path/to/claude-plugin
claude plugin validate --strict /path/to/claude-plugin
```

Requires `python3` for hooks and an installed `keep-receipts` CLI for the
restore server. Scoring keys belong to the CLI, never to the hooks or the
Blood core binary.
