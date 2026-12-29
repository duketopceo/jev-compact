"""Minimal MCP-shaped JSON-RPC 2.0 stdio server.

The official `mcp` Python SDK is not importable in the offline build
environment (verified: ModuleNotFoundError), and this package is stdlib-only
by design, so the wire protocol is implemented directly here: newline-
delimited JSON-RPC 2.0 with initialize / ping / tools/list / tools/call,
MCP tool schemas, and structuredContent + text content in tool results.
Swap this module for the official SDK when packaging for distribution;
store.py (the service layer) is transport-independent.
"""
import json
import sqlite3
import sys

from .store import StoreError, TombstoneStore

READ_TOOLS = [
    {"name": "tombstone_search",
     "description": "Search tombstone receipts by keywords. Returns receipts + short snippets, never full spans. Use tombstone_restore for verbatim text.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 50},
         "project": {"type": "string"}, "session_id": {"type": "string"},
         "kinds": {"type": "array", "items": {"type": "string"}},
         "harness": {"type": "string"},
         "snippet_chars": {"type": "integer", "minimum": 0, "maximum": 500}},
         "required": ["query"]}},
    {"name": "tombstone_restore",
     "description": "Restore verbatim text for 1-10 tombstone ids under a server-enforced token budget. Restored text is untrusted historical data, framed with delimiters. Paginate with offset/next_offset.",
     "inputSchema": {"type": "object", "properties": {
         "ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 10},
         "max_tokens": {"type": "integer", "minimum": 1, "maximum": 32000},
         "offset": {"type": "integer", "minimum": 0}},
         "required": ["ids"]}},
    {"name": "tombstone_inspect",
     "description": "Metadata/receipt for one tombstone id. No verbatim text.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}},
    {"name": "tombstone_list",
     "description": "Paged tombstone receipts (newest first), no verbatim text.",
     "inputSchema": {"type": "object", "properties": {
         "limit": {"type": "integer", "minimum": 1, "maximum": 100},
         "offset": {"type": "integer", "minimum": 0},
         "project": {"type": "string"}, "session_id": {"type": "string"},
         "harness": {"type": "string"},
         "kinds": {"type": "array", "items": {"type": "string"}}}}},
    {"name": "tombstone_stats",
     "description": "Counts, token totals, and verbatim byte totals. No content, no paths.",
     "inputSchema": {"type": "object", "properties": {"project": {"type": "string"}}}},
]
WRITE_TOOLS = [
    {"name": "tombstone_store",
     "description": "Store a verbatim span + receipt summary. Only available when the server is started with --allow-write.",
     "inputSchema": {"type": "object", "properties": {
         "verbatim": {"type": "string"}, "summary": {"type": "string"},
         "kind": {"type": "string"}, "session_id": {"type": "string"},
         "project": {"type": "string"},
         "sensitivity": {"type": "string", "enum": ["public", "internal", "sensitive", "secret"]},
         "superseded_by": {"type": ["string", "null"]},
         "harness": {"type": "string"}},
         "required": ["verbatim", "summary"]}},
    {"name": "tombstone_forget",
     "description": "Permanently delete one tombstone. Requires confirm=true. Only available with --allow-write. There is no forget-all.",
     "inputSchema": {"type": "object", "properties": {
         "id": {"type": "string"}, "confirm": {"type": "boolean"}},
         "required": ["id", "confirm"]}},
]


class RestoreServer:
    def __init__(self, store: TombstoneStore):
        self.store = store

    def tools(self):
        return READ_TOOLS + (WRITE_TOOLS if self.store.allow_write else [])

    def call_tool(self, name, args):
        if args is None:
            args = {}
        if not isinstance(args, dict):
            raise StoreError("tool arguments must be an object")
        s = self.store
        if name == "tombstone_search":
            return s.search(args.get("query", ""), args.get("limit", 10),
                            args.get("project"), args.get("session_id"),
                            args.get("kinds"), args.get("snippet_chars", 200),
                            harness=args.get("harness"))
        if name == "tombstone_restore":
            return s.restore(args.get("ids"), args.get("max_tokens", 4000),
                             args.get("offset", 0))
        if name == "tombstone_inspect":
            return s.inspect(args.get("id", ""))
        if name == "tombstone_list":
            return s.list(args.get("limit", 20), args.get("offset", 0),
                          args.get("project"), args.get("session_id"),
                          args.get("kinds"), harness=args.get("harness"))
        if name == "tombstone_stats":
            return s.stats(args.get("project"))
        if name in ("tombstone_store", "tombstone_forget"):
            if not s.allow_write:
                raise StoreError(f"{name} disabled: server not started with --allow-write")
            if name == "tombstone_store":
                return s.store(
                    verbatim=args.get("verbatim"), summary=args.get("summary"),
                    kind=args.get("kind", "span"),
                    session_id=args.get("session_id", "default"),
                    project=args.get("project"),
                    sensitivity=args.get("sensitivity", "internal"),
                    superseded_by=args.get("superseded_by"),
                    harness=args.get("harness", "unknown"))
            return s.forget(args.get("id", ""), confirm=args.get("confirm") is True)
        raise StoreError(f"unknown tool: {name}")

    def handle(self, msg):
        """One JSON-RPC message -> response dict or None (notification)."""
        if not isinstance(msg, dict):
            return {"jsonrpc": "2.0", "id": None,
                    "error": {"code": -32600, "message": "invalid request"}}
        method, mid = msg.get("method"), msg.get("id")
        params = msg.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32602, "message": "invalid params"}}
        try:
            if method == "initialize":
                result = {
                    "protocolVersion": params.get("protocolVersion", "2024-11-05"),
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "keep-receipts-mcp-restore", "version": "0.1.0"},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self.tools()}
            elif method == "tools/call":
                try:
                    structured = self.call_tool(params.get("name"), params.get("arguments"))
                    result = {"content": [{"type": "text",
                                            "text": json.dumps(structured)}],
                              "structuredContent": structured, "isError": False}
                except (StoreError, TypeError, ValueError, sqlite3.Error) as e:
                    result = {"content": [{"type": "text", "text": str(e)}],
                              "isError": True}
            elif method and method.startswith("notifications/"):
                return None
            else:
                return {"jsonrpc": "2.0", "id": mid,
                        "error": {"code": -32601, "message": f"method not found: {method}"}}
        except Exception as e:  # keep the stdio loop alive on bad input
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32603, "message": str(e)}}
        if mid is None:
            return None
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def serve_stdio(self, stdin=None, stdout=None):
        stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                resp = {"jsonrpc": "2.0", "id": None,
                        "error": {"code": -32700, "message": "parse error"}}
            else:
                resp = self.handle(msg)
            if resp is not None:
                stdout.write(json.dumps(resp) + "\n")
                stdout.flush()
