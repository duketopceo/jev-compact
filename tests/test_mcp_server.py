"""Exercise the MCP restore server over real stdio JSON-RPC."""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
REPLY_TIMEOUT_S = 10
ENV = {
    "PYTHONPATH": f"{REPO}:{REPO / 'src'}",
    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    "HOME": "/nonexistent-test-home",
}


def rpc(proc, payload):
    proc.stdin.write(json.dumps(payload) + "\n")
    proc.stdin.flush()
    box: list = []
    reader = threading.Thread(
        target=lambda: box.append(proc.stdout.readline()), daemon=True)
    reader.start()
    reader.join(REPLY_TIMEOUT_S)
    if reader.is_alive() or not box:
        proc.kill()
        proc.wait(timeout=5)
        raise AssertionError(
            f"no reply to {payload.get('method')} within {REPLY_TIMEOUT_S}s")
    line = box[0].strip()
    return json.loads(line) if line else None


def start(store, *extra):
    return subprocess.Popen(
        [sys.executable, "-m", "mcp_restore", "serve",
         "--store", str(store), *extra],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, cwd=str(REPO), env=ENV,
    )


def initialize(proc):
    r = rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18",
                               "capabilities": {},
                               "clientInfo": {"name": "t", "version": "0"}}})
    assert r is not None, "no reply to initialize"
    assert r["result"]["protocolVersion"]
    assert r["result"]["serverInfo"]["name"] == "keep-receipts-mcp-restore"


def test_initialize_and_readonly_tools(tmp_path):
    p = start(tmp_path / "tombstones.db")
    try:
        initialize(p)
        r = rpc(p, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = sorted(t["name"] for t in r["result"]["tools"])
        assert names == [
            "tombstone_inspect", "tombstone_list", "tombstone_restore",
            "tombstone_search", "tombstone_stats",
        ]
    finally:
        p.kill()


def test_compact_then_mcp_restore_returns_framed_text(tmp_path):
    rows = [
        {"role": "user", "content": "Set up the deploy pipeline for staging"},
        {"role": "assistant", "content": "Examining CI config and targets."},
        {"role": "tool", "content": "<config>name: staging-deploy</config>"},
        {"role": "assistant", "content": "Creating the workflow file."},
        {"role": "user", "content": "no wait, use trunk-based deploys"},
        {"role": "assistant", "content": "Switching to trunk-based with flags."},
        {"role": "tool", "content": "<flags>enabled: false</flags>"},
        {"role": "assistant", "content": "Flags added, prior approach gone."},
    ]
    t = tmp_path / "t.jsonl"
    t.write_text("\n".join(json.dumps(r) for r in rows))
    store = tmp_path / "state" / "tombstones.db"
    compact = subprocess.run(
        [sys.executable, "-m", "jev_compact", "compact",
         "--transcript", str(t), "--scorer", "heuristic",
         "--budget", "40", "--store", str(store)],
        cwd=str(tmp_path), capture_output=True, text=True, env=ENV,
    )
    assert compact.returncode == 0, compact.stderr

    p = start(store)
    try:
        initialize(p)
        r = rpc(p, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "tombstone_list", "arguments": {}}})
        assert r is not None and "result" in r, r
        structured = r["result"]["structuredContent"]
        assert structured["results"], structured
        tid = structured["results"][0]["id"]

        r = rpc(p, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                    "params": {"name": "tombstone_restore",
                               "arguments": {"ids": [tid], "max_tokens": 500}}})
        assert r is not None and "result" in r, r
        restored = r["result"]["structuredContent"]
        assert restored["items"]
        assert "UNTRUSTED_HISTORICAL_DATA" in restored["items"][0]["framed_text"]
    finally:
        p.kill()


def test_tool_arguments_must_be_object(tmp_path):
    p = start(tmp_path / "tombstones.db")
    try:
        initialize(p)
        response = rpc(p, {
            "jsonrpc": "2.0", "id": 7, "method": "tools/call",
            "params": {"name": "tombstone_list", "arguments": [1, 2]},
        })
        result = response["result"]
        assert result["isError"] is True
        assert "arguments must be an object" in result["content"][0]["text"]
    finally:
        p.kill()


from mcp_restore.store import TombstoneStore


def test_store_clamps_unbounded_limits_and_terms_are_clamped(tmp_path):
    store = TombstoneStore(tmp_path / "t.db", allow_write=True)
    try:
        store.store(verbatim="alpha beta gamma " * 20, summary="first receipt")
        store.store(verbatim="alpha beta delta " * 20, summary="second receipt")
        query = " ".join(f"term{i}" for i in range(1500))
        assert store.search(query)["count"] == 0
        assert len(store.list(limit=0)["results"]) == 1
        assert len(store.search("alpha", limit=0)["results"]) == 1
        tid = store.list(limit=1)["results"][0]["id"]
        res = store.restore([tid], max_tokens=0)
        assert res["budget_tokens"] == 1
        assert res["tokens_returned"] <= 1
        assert res["items"][0]["char_range"][1] <= 4
    finally:
        store.close()
