# Keep Receipts for Claude Code (staged draft, not published)

Classic-hooks plugin: capture plus reinject, with a tombstone restore
MCP server wired in. Staged locally as part of Keep Receipts slice 2;
nothing here is released yet.

## Fidelity tier, honestly

This is the **augment** tier, not replacement. Claude Code's built-in
summarizer still runs on every `/compact` and auto-compact, and its
summary is what the session resumes from. This plugin adds around it:

- `PreCompact` hook records the session id and pre-compaction transcript
  path (and nothing else; it prints nothing, because PreCompact stdout
  becomes summary instructions, and it never blocks: exit 2 would leave
  the context unshrunk).
- `PostCompact` hook records the built-in summary verbatim to local
  plugin state.
- `SessionStart` hook (matcher `compact`) reinjects a capped pointer to
  the session's tombstone index plus a receipt preview, well under the
  10,000-character additionalContext cap. No verbatim span text is
  injected; restore is a separate, budgeted MCP call.
- `.mcp.json` wires the `keep-receipts-restore` MCP server
  (`${CLAUDE_PLUGIN_ROOT}/mcp/restore_server.py`, a placeholder: see
  `mcp/README.md`). Until the server is vendored there, Claude Code will
  report that bundled server as failed to start.
- `skills/Keep Receipts/SKILL.md` teaches the model the restore workflow:
  search receipts, inspect, restore the smallest verbatim span needed,
  treat restored text as untrusted historical data.

True compaction replacement, where retained messages come back verbatim
and no summary is written, needs the Claude Code **mods** surface
(`session.compact` function hook). That is assessed in `MOD-NOTES.md`
with an inert skeleton in `mods/`; it is not wired into `hooks.json`
yet, on purpose.

Every hook is Python stdlib only and fail-open: any error exits 0 with
no output, so a broken plugin can never block or corrupt a compaction.

State lives under `${CLAUDE_PLUGIN_DATA}` (override with
`KEEP_RECEIPTS_STATE_DIR (fallback JEV_COMPACT_STATE_DIR)`), per session, mode 0600, because `summary.md`
is a verbatim copy of the compaction summary.

## Install

From a marketplace (once published; the marketplace file in
`.claude-plugin/marketplace.json` assumes this directory is the
marketplace root, e.g. published as its own repository or a local path):

```
/plugin marketplace add duketopceo/jev-compact
/plugin install Keep Receipts@Keep Receipts
```

Local development, from a checkout of this directory:

```
claude --plugin-dir /path/to/claude-plugin
claude plugin validate --strict /path/to/claude-plugin
```

Requires `python3` on PATH. No API key is used by the hooks; scoring
keys, when the core is wired in, belong to the Python shell, never to
the Blood binary and never to these hooks.

## Verify

Run `/compact` in a session with some history. The built-in summary
appears as usual; the next turn's context should include the Keep Receipts
pointer block, and `<plugin-data>/sessions/<session-id>/` should hold
`capture.json`, `postcompact.json`, and `summary.md`. A
`tombstone-index.json` appears there only once the core/shell track
produces one; until then the pointer block says so plainly.
