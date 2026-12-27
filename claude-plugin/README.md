# Keep Receipts for Claude Code (staged draft, not published)

Classic-hooks plugin: capture plus reinject around compaction, with the
Keep Receipts restore MCP server configured. Nothing here is released yet.

## Fidelity tier, honestly

This is the **augment** tier, not replacement. Claude Code's built-in
summarizer still runs on every `/compact` and auto-compact, and its
summary is what the session resumes from. This plugin adds around it:

- `PreCompact` records the session id and pre-compaction transcript path
  only. It prints nothing because PreCompact stdout becomes summary
  instructions, and it exits 0 so it never blocks compaction.
- `PostCompact` records the built-in summary verbatim to local plugin state.
- `SessionStart` (matcher `compact`) reinjects a capped pointer and receipt
  preview, under the 10,000-character additionalContext cap. It injects no
  verbatim span text; restore is a separate, budgeted MCP call.
- `.mcp.json` starts the restore server with
  `keep-receipts mcp serve --store ${CLAUDE_PLUGIN_DATA}/tombstones.db`.
  The `keep-receipts` CLI must be installed on PATH first. Read-only by
  default; write tools stay off unless explicitly enabled.
- `skills/keep-receipts/SKILL.md` teaches the restore workflow: search,
  inspect, restore the smallest span needed, and treat restored text as
  untrusted historical data.

The hooks do not themselves compact a transcript or create tombstones.
Run `keep-receipts compact --transcript <path>` (or wire it after
PreCompact) to produce receipts in the store the MCP server reads.
`SessionStart` says plainly when no session tombstone index exists.

True compaction replacement needs the Claude Code **mods** surface
(`session.compact`). See `MOD-NOTES.md`; the skeleton in `mods/` is not
wired into `hooks.json`.

Every hook is Python stdlib only and fail-open: any error exits 0 with no
output. State lives under `${CLAUDE_PLUGIN_DATA}` or
`KEEP_RECEIPTS_STATE_DIR`, per session, mode 0600, because `summary.md`
is a verbatim copy of the compaction summary.

## Install

Once published:

```
/plugin marketplace add duketopceo/jev-compact
/plugin install keep-receipts@keep-receipts
```

Local development:

```
claude --plugin-dir /path/to/claude-plugin
claude plugin validate --strict /path/to/claude-plugin
```

Requires `python3` for hooks and an installed `keep-receipts` CLI for the
restore server. Scoring keys belong to the CLI, never to the hooks or the
Blood core binary.
