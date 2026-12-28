"""unittest suite. Run from the repository root:
python3 -m unittest discover -s mcp_restore/tests -v
Synthetic data only."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from mcp_restore import RestoreServer, StoreError, TombstoneStore  # noqa: E402

STAGING = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "store.db")

    def tearDown(self):
        self.tmp.cleanup()

    def writable(self, project="alpha"):
        return TombstoneStore(self.path, project=project, allow_write=True)


class TestDirectAPI(Base):
    def test_round_trip_and_receipt_fields(self):
        s = self.writable()
        r = s.store(verbatim="needle-xyz exact error E42 in synthetic module",
                    summary="synthetic error E42", kind="error",
                    session_id="s1", sensitivity="sensitive")
        self.assertTrue(r["id"].startswith("tsb_"))
        self.assertEqual(r["sensitivity"], "sensitive")
        self.assertNotIn("verbatim", r)
        found = s.search("needle-xyz")
        self.assertEqual(found["count"], 1)
        self.assertEqual(found["results"][0]["sensitivity"], "sensitive")
        self.assertNotIn("verbatim", found["results"][0])
        out = s.restore([r["id"]], max_tokens=1000)
        item = out["items"][0]
        self.assertIn("needle-xyz exact error E42", item["framed_text"])
        self.assertTrue(item["hash_verified"])
        self.assertIn("UNTRUSTED", out["warning"])
        self.assertIn("<<<UNTRUSTED_HISTORICAL_DATA", item["framed_text"])
        self.assertIn("<<<END_UNTRUSTED_HISTORICAL_DATA", item["framed_text"])
        insp = s.inspect(r["id"])
        self.assertTrue(insp["found"] and insp["hash_verified"])
        self.assertNotIn("verbatim", insp)
        s.close()

    def test_search_never_returns_full_span(self):
        s = self.writable()
        text = "synthetic " + "x" * 300 + " tail-marker"
        s.store(verbatim=text, summary="long synthetic span")
        hit = s.search("tail-marker", snippet_chars=500)["results"][0]
        self.assertNotIn(text, json.dumps(hit))
        self.assertLess(len(hit["snippet"]), len(text))
        s.close()

    def test_budget_truncates_and_paginates(self):
        s = self.writable()
        text = "abcdefghij" * 400  # 4000 chars = 1000 est. tokens
        r = s.store(verbatim=text, summary="big synthetic span")
        page1 = s.restore([r["id"]], max_tokens=100)
        self.assertLessEqual(page1["tokens_returned"], 100)
        self.assertTrue(page1["items"][0]["truncated"])
        self.assertIsNotNone(page1["next_offset"])
        page2 = s.restore([r["id"]], max_tokens=100, offset=page1["next_offset"])
        self.assertEqual(page2["items"][0]["char_range"][0], 400)
        # Walk to the end; reassembled chunks equal the original.
        chunks, offset = [], 0
        while offset is not None:
            page = s.restore([r["id"]], max_tokens=250, offset=offset)
            framed = page["items"][0]["framed_text"]
            chunks.append(framed.split("\n", 1)[1].rsplit("\n<<<", 1)[0])
            offset = page["next_offset"]
        self.assertEqual("".join(chunks), text)
        # Server cap: asking for more than the cap is clamped.
        capped = s.restore([r["id"]], max_tokens=10**9)
        self.assertEqual(capped["budget_tokens"], 32000)
        with self.assertRaises(StoreError):
            s.restore([], max_tokens=10)
        with self.assertRaises(StoreError):
            s.restore([r["id"]] * 11, max_tokens=10)
        s.close()

    def test_cross_project_isolation(self):
        a = self.writable("alpha")
        r = a.store(verbatim="alpha-only synthetic secret span",
                    summary="alpha receipt", sensitivity="secret")
        a.close()
        b = TombstoneStore(self.path, project="beta", allow_write=True)
        self.assertEqual(b.search("alpha-only")["count"], 0)
        self.assertEqual(b.search("alpha-only", project="alpha")["count"], 0)
        self.assertEqual(b.restore([r["id"]])["not_found"], [r["id"]])
        self.assertEqual(b.restore([r["id"]])["items"], [])
        self.assertFalse(b.inspect(r["id"])["found"])
        self.assertEqual(b.list()["total"], 0)
        self.assertEqual(b.stats()["tombstones"], 0)
        self.assertFalse(b.forget(r["id"], confirm=True)["forgotten"])
        with self.assertRaises(StoreError):
            b.store(verbatim="x", summary="y", project="alpha")
        b.close()
        a2 = TombstoneStore(self.path, project="alpha")
        self.assertEqual(a2.search("alpha-only")["count"], 1)  # untouched
        a2.close()

    def test_forget_propagation_and_confirm(self):
        s = self.writable()
        r = s.store(verbatim="forget-me synthetic span", summary="to forget")
        with self.assertRaises(StoreError):
            s.forget(r["id"])  # confirm required
        with self.assertRaises(StoreError):
            s.forget(r["id"], confirm="yes")  # must be exactly true
        self.assertTrue(s.forget(r["id"], confirm=True)["forgotten"])
        self.assertEqual(s.search("forget-me")["count"], 0)
        self.assertEqual(s.restore([r["id"]])["items"], [])
        self.assertFalse(s.inspect(r["id"])["found"])
        self.assertEqual(s.stats()["tombstones"], 0)
        self.assertEqual(s.list()["total"], 0)
        s.close()

    def test_write_gating_direct(self):
        s = TombstoneStore(self.path, project="alpha", allow_write=False)
        with self.assertRaises(StoreError):
            s.store(verbatim="x", summary="y")
        with self.assertRaises(StoreError):
            s.forget("tsb_whatever", confirm=True)
        s.close()

    def test_list_paging_and_stats_no_content(self):
        s = self.writable()
        for i in range(5):
            s.store(verbatim=f"synthetic span body {i} unique-{i}",
                    summary=f"receipt {i}", kind="note" if i % 2 else "error")
        page = s.list(limit=2, offset=0)
        self.assertEqual((page["count"], page["total"]), (2, 5))
        self.assertEqual(page["next_offset"], 2)
        self.assertEqual(s.list(limit=2, offset=4)["count"], 1)
        self.assertEqual(s.list(kinds=["error"])["total"], 3)
        stats = s.stats()
        self.assertEqual(stats["tombstones"], 5)
        self.assertGreater(stats["verbatim_bytes"], 0)
        blob = json.dumps(stats)
        self.assertNotIn("unique-", blob)
        self.assertNotIn(self.path, blob)
        s.close()

    def test_store_permissions_and_content_hash_upsert(self):
        nested = os.path.join(self.tmp.name, "private", "state")
        os.makedirs(nested, mode=0o755)
        path = os.path.join(nested, "tombstones.db")
        s = TombstoneStore(path, project="alpha", allow_write=True)
        first = s.store(verbatim="identical synthetic span", summary="r1")
        second = s.store(verbatim="identical synthetic span", summary="r2")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(s.stats()["tombstones"], 1)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(nested).st_mode & 0o777, 0o700)
        s.close()

    def test_superseded_by_and_validation(self):
        s = self.writable()
        old = s.store(verbatim="old synthetic value 1.0", summary="v1")
        new = s.store(verbatim="new synthetic value 2.0", summary="v2",
                      superseded_by=old["id"])
        self.assertEqual(s.inspect(new["id"])["superseded_by"], old["id"])
        with self.assertRaises(StoreError):
            s.store(verbatim="x", summary="y", sensitivity="bogus")
        with self.assertRaises(StoreError):
            s.store(verbatim="x", summary="y", superseded_by="tsb_missing")
        s.close()


class TestJsonRpc(Base):
    def rpc(self, store, msgs):
        srv = RestoreServer(store)
        return [srv.handle(m) for m in msgs]

    def test_tools_list_and_write_tools_absent_without_flag(self):
        s = TombstoneStore(self.path, project="alpha", allow_write=False)
        names = [t["name"] for t in RestoreServer(s).tools()]
        self.assertEqual(len(names), 5)
        self.assertNotIn("tombstone_store", names)
        self.assertNotIn("tombstone_forget", names)
        self.assertNotIn("tombstone_forget_all", names)
        resp = self.rpc(s, [{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": "tombstone_store",
                                        "arguments": {"verbatim": "x", "summary": "y"}}}])[0]
        self.assertTrue(resp["result"]["isError"])
        s.close()
        s = self.writable()
        names = [t["name"] for t in RestoreServer(s).tools()]
        self.assertIn("tombstone_store", names)
        self.assertIn("tombstone_forget", names)
        s.close()

    def test_malformed_messages_return_errors_and_loop_continues(self):
        import io
        s = TombstoneStore(self.path, project="alpha")
        srv = RestoreServer(s)
        for msg in ([], "bad", 7, None):
            resp = srv.handle(msg)
            self.assertEqual(resp["error"]["code"], -32600)
        resp = srv.handle({"jsonrpc": "2.0", "id": 7,
                           "method": "tools/list", "params": []})
        self.assertEqual(resp["error"]["code"], -32602)
        self.assertIsNone(srv.handle(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}))
        inp = io.StringIO(
            "not json\n[]\n"
            + json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"})
            + "\n"
        )
        out = io.StringIO()
        srv.serve_stdio(inp, out)
        resps = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([r.get("error", {}).get("code") for r in resps[:2]],
                         [-32700, -32600])
        self.assertEqual(resps[2]["id"], 9)
        self.assertEqual(resps[2]["result"], {})
        s.close()

    def test_stdio_subprocess_round_trip(self):
        # Seed via CLI demo, then speak JSON-RPC to `serve` (read-only).
        demo = subprocess.run(
            [sys.executable, "-m", "mcp_restore", "demo", "--store", self.path,
             "--project", "alpha"], cwd=STAGING, capture_output=True, text=True,
            timeout=30)
        self.assertEqual(demo.returncode, 0, demo.stderr)
        seeded = json.loads(demo.stdout)["seeded"]
        self.assertEqual(len(seeded), 3)
        tid = seeded[0]["id"]
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                        "clientInfo": {"name": "test", "version": "0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "tombstone_search",
                        "arguments": {"query": "flaky"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "tombstone_restore",
                        "arguments": {"ids": [tid], "max_tokens": 500}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
             "params": {"name": "tombstone_forget",
                        "arguments": {"id": tid, "confirm": True}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
             "params": {"name": "tombstone_stats", "arguments": {}}},
        ]
        proc = subprocess.run(
            [sys.executable, "-m", "mcp_restore", "serve", "--store", self.path,
             "--project", "alpha"], cwd=STAGING,
            input="\n".join(json.dumps(r) for r in requests) + "\n",
            capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        resps = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        by_id = {r["id"]: r for r in resps}
        self.assertEqual(by_id[1]["result"]["serverInfo"]["name"],
                         "keep-receipts-mcp-restore")
        tool_names = [t["name"] for t in by_id[2]["result"]["tools"]]
        self.assertNotIn("tombstone_forget", tool_names)  # read-only serve
        search = by_id[3]["result"]["structuredContent"]
        self.assertEqual(search["count"], 1)
        self.assertIn("sensitivity", search["results"][0])
        restore = by_id[4]["result"]["structuredContent"]
        self.assertIn("UNTRUSTED_HISTORICAL_DATA",
                      restore["items"][0]["framed_text"])
        self.assertTrue(restore["items"][0]["hash_verified"])
        self.assertTrue(by_id[5]["result"]["isError"])  # forget rejected
        self.assertEqual(by_id[6]["result"]["structuredContent"]["tombstones"], 3)

    def test_wal_mode_and_concurrent_store_many(self):
        import concurrent.futures
        s = TombstoneStore(self.path, project="alpha", allow_write=True)
        jm = s.db.execute("PRAGMA journal_mode").fetchone()[0]
        self.assertEqual(str(jm).lower(), "wal")
        s.close()

        def worker(idx):
            ws = TombstoneStore(self.path, project="alpha", allow_write=True)
            try:
                items = [
                    {"verbatim": f"shared-content-{i % 4}", "summary": f"s{i}",
                     "session_id": f"sess-{idx}"}
                    for i in range(6)
                ]
                return [r["id"] for r in ws.store_many(items)]
            finally:
                ws.close()

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(worker, range(8)))
        # Shared content across all 8 concurrent writers yields identical IDs.
        first = results[0][:4]
        for ids in results[1:]:
            self.assertEqual(ids[:4], first)


if __name__ == "__main__":
    unittest.main()
