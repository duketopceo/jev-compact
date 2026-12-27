# Restore MCP server configuration

The plugin root `.mcp.json` starts the installed CLI:

```json
{
  "command": "keep-receipts",
  "args": ["mcp", "serve", "--store", "${CLAUDE_PLUGIN_DATA}/tombstones.db"]
}
```

Install the CLI first (`pip install .` or a release archive). The server
is read-only by default; write tools stay off unless the command is
started with `--allow-write`. It exposes search, restore, inspect, list,
and stats tools with server-side token budgets and framed restore output.

The hooks keep per-session records under `<state>/sessions/<session-id>/`:
`capture.json`, `postcompact.json`, and `summary.md`. Tombstone receipts
created by `keep-receipts compact` live in the SQLite store passed to the
server above. The hooks do not generate a tombstone index.
