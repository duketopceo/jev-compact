# mcp_restore: Keep Receipts MCP restore server (slice 2, track B)

Universal restore layer for Keep Receipts tombstones: compacted spans stay
addressable. Search returns receipts, restore returns verbatim text under a
server-enforced token budget, framed as untrusted historical data.
Python 3 stdlib only. Test/demo data is synthetic; nothing published.

## Transport note (read this first)

The official `mcp` Python SDK is **not importable in the offline build
environment** (verified 2026-12-26: `ModuleNotFoundError: No module named
'mcp'`, Python 3.12.3), and this package is stdlib-only by design. So
`server.py` implements the wire protocol directly: newline-delimited
JSON-RPC 2.0 over stdio with `initialize`, `ping`, `tools/list`,
`tools/call`, MCP-shaped tool schemas, and `structuredContent` + text
content in results. This is a deliberate, documented stand-in, not a silent
hand-roll: `store.py` is transport-independent, so swapping in the official
SDK at packaging time (PyPI/MCPB) touches only `server.py`. Protocol
conformance against real MCP clients is unverified until that swap/test.

## Run

```sh
cd the repo root
python3 -m mcp_restore init --store /tmp/tombstones.db --project myproject
python3 -m mcp_restore demo --store /tmp/tombstones.db --project myproject  # seeds 3 synthetic tombstones, prints receipts
python3 -m mcp_restore serve --store /tmp/tombstones.db --project myproject           # read-only (default)
python3 -m mcp_restore serve --store /tmp/tombstones.db --project myproject --allow-write
python3 -m unittest discover -s mcp_restore/tests -v   # 10 tests
```

Example MCP client config (stdio):

```json
{"mcpServers": {"keep-receipts-restore": {
  "command": "python3", "args": ["-m", "mcp_restore", "serve",
    "--store", "/path/to/tombstones.db", "--project", "myproject"],
  "cwd": "/path/to/keep-receipts"}}}
```

## Tools

Read (always): `tombstone_search(query, limit<=50, project, session_id,
kinds, snippet_chars<=500)` receipts + snippets, never full spans (a snippet
that would cover most of a span is cut to half, so search cannot bypass the
restore budget); `tombstone_restore(ids 1-10, max_tokens, offset)` verbatim,
budget clamped server-side to 32,000 estimated tokens, `offset`/`next_offset`
paginate in estimated tokens across the requested stream, each item carries
provenance (project/session/kind/sensitivity/created_at/superseded_by),
`content_hash`, `hash_verified`, `char_range`, `truncated`, and
`framed_text` wrapped in `<<<UNTRUSTED_HISTORICAL_DATA id=...>>>` delimiters
plus a top-level `warning`; `tombstone_inspect(id)` metadata only;
`tombstone_list(limit, offset, ...)` paged receipts; `tombstone_stats`
counts/tokens/bytes only, no content, no paths.

Write (only with `--allow-write`, absent from `tools/list` otherwise and
rejected if called): `tombstone_store(verbatim, summary, kind, session_id,
sensitivity, superseded_by)`, `tombstone_forget(id, confirm=true)`. No
forget-all exists. Forget is a hard delete: search/restore/inspect/list/
stats reflect it immediately.

## Design decisions

- **IDs**: `tsb_<ULID-like>_<hash12>`: 48-bit ms timestamp + 80 bits from
  `secrets`, Crockford base32, plus first 12 hex chars of the SHA-256
  content hash. Unguessable; the hash suffix is a fingerprint, not the
  security boundary.
- **Cross-project isolation**: one server instance = one configured project
  (`--project`, default `default`). An explicit `project` argument that
  differs returns empty/not-found, never another project's data and never an
  error that confirms existence. Restore/inspect/forget of another
  project's id is indistinguishable from a missing id. Writes may only
  target the configured project. Run one server per project to serve many.
- **Sensitivity** (`public|internal|sensitive|secret`, default `internal`)
  is stored and present on every receipt, search hit, and restored item.
  It is labeling, not access control, in this slice.
- **Token counts** are a deterministic estimate, `ceil(len(text)/4)`,
  used consistently for receipts and the restore budget. A real tokenizer
  belongs in the Blood core / scorer; the budget mechanism is what matters
  here.
- **Store**: single SQLite file; columns id, project, session_id, kind,
  summary (receipt), verbatim, token_count, content_hash, sensitivity,
  created_at, superseded_by (nullable, validated to exist in-project).
  Search is keyword AND over summary/verbatim/kind via escaped LIKE;
  FTS5/BM25 is the kurultai-side upgrade path, not needed at this scale.
  The SQLite file and its parent are created owner-only (0600/0700).
  Writes content-hash upsert: storing identical verbatim in the same
  project returns the existing receipt id instead of duplicating a row.
- **Untrusted framing**: restored text is historical data that may contain
  instructions planted in a past session. Delimiters + warning on every
  restore; clients must not execute it as instructions.

## Files

- `store.py`: SQLite store + service layer (all policy lives here).
- `server.py`: JSON-RPC 2.0 stdio transport + tool schemas.
- `__main__.py`: `serve` / `init` / `demo` CLI.
- `tests/test_mcp_restore.py`: unit and stdio subprocess tests.
