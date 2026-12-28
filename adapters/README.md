# Harness adapters

The compaction engine is harness-agnostic (`src/jev_compact`). An adapter
is the thin per-harness wiring that (a) runs compaction against the raw
transcript at compaction time and (b) gets the output into the resumed
context.

## Adapter contract

Every adapter must do three things:

1. **Intercept compaction** — run `python3 -m jev_compact compact
   --transcript <raw> --store <dir> --out <file>` before/at the harness's
   compaction event. Never block the harness's own context reduction.
2. **Inject output** — place the emitted retention block (highlight +
   kept spans + tombstones) into the post-compaction context via whatever
   surface the harness offers.
3. **Expose restore** — register `mcp_restore (serve via keep-receipts mcp serve --store PATH)` as an MCP server
   so tombstoned spans stay rehydratable.

## Harness matrix

`keep-receipts setup` now owns registration for 11 harnesses. Capability tiers
follow what each public harness surface exposes:

| Harness | Intercept | Inject | Restore | Tier |
|---------|-----------|--------|---------|------|
| Claude Code | `PreCompact` hook | `SessionStart(compact)` pointer | MCP | Augment |
| Codex | `PreCompact` hook | `SessionStart(compact)` pointer | MCP | Augment |
| Gemini CLI | `PreCompress` hook | none | MCP | Capture + restore |
| Grok | `PreCompact` hook | none | MCP | Capture + restore |
| Pi | package `session_before_compact` | summary replacement when host allows | package MCP | Replace when supported |
| OpenCode V2 | package `compaction` hook | summary replacement when hook fires | MCP | Replace when supported |
| Cursor | none | none | MCP | Restore only |
| Hermes | none | none | MCP | Restore only |
| Factory Droid | none | none | MCP | Restore only |
| Devin | none | none | MCP | Restore only |
| Antigravity | none | none | MCP | Restore only |

OpenCode V1 is detected and receives MCP restore only. See
`docs/keep-receipts/install.md` for exact paths, ownership, and limits.

## Format note

Proxy adapters must normalize provider message shapes (Anthropic vs
OpenAI) — that path is intentionally deferred until the hook path proves
the algorithm.
