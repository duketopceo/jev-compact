# Restore MCP server: placeholder, not included

`.mcp.json` in the plugin root wires a server named `keep-receipts-restore`:

```json
{
  "command": "python3",
  "args": ["${CLAUDE_PLUGIN_ROOT}/mcp/restore_server.py",
           "--state-dir", "${CLAUDE_PLUGIN_DATA}"],
  "env": {"KEEP_RECEIPTS_STATE_DIR (fallback JEV_COMPACT_STATE_DIR)": "${CLAUDE_PLUGIN_DATA}"}
}
```

`restore_server.py` is deliberately NOT in this staged slice. The MCP
restore server is the universal layer owned by the core/shell track
(read tools `tombstone_search` / `tombstone_restore` / `tombstone_inspect`
/ `tombstone_list` / `tombstone_stats`, gated writes off by default,
server-side token budget on restore, unguessable ids, sensitivity on
every receipt, restored content framed as untrusted historical data).

Until that server lands here, installing this plugin will start hooks and
the skill, and Claude Code will report the bundled MCP server as failed
to start. Do not ship the plugin publicly in that state. Two ways to
close the gap when the server exists:

1. Vendor it at `mcp/restore_server.py` (stdlib-only or with its deps
   declared), keeping the `--state-dir` argument and the
   `KEEP_RECEIPTS_STATE_DIR (fallback JEV_COMPACT_STATE_DIR)` env contract the hooks use.
2. Or point `.mcp.json` at an installed Keep Receipts executable instead,
   e.g. `"command": "Keep Receipts", "args": ["mcp", "restore", ...]`,
   if the Python shell ships that subcommand. The exact subcommand name
   is the shell track's call; it is not assumed here.

State contract shared with the hooks: per-session directories under
`<state>/sessions/<session-id>/` holding `capture.json`,
`postcompact.json`, `summary.md`, and `tombstone-index.json`
(format documented in `hooks/_common.py`).
