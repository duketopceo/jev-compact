"""Kurultai receipt exporter + store upsert tests. Synthetic only."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from shell.kurultai_export import export_receipts, receipt_to_markdown
from mcp_restore.store import TombstoneStore

RECEIPT = {
    "id": "tsb_01TEST_abc123", "project": "demo", "session_id": "s1",
    "kind": "user_turn", "summary": "User set parser budget to 25 percent",
    "token_count": 42, "content_hash": "deadbeef",
    "sensitivity": "internal", "created_at": "2026-12-27T00:00:00Z",
    "superseded_by": None,
}


class KurultaiExportTest(unittest.TestCase):
    def test_frontmatter_and_no_verbatim(self):
        md = receipt_to_markdown(RECEIPT)
        self.assertIn('type: "context_tombstone"', md)
        self.assertIn('receipt_id: "tsb_01TEST_abc123"', md)
        self.assertIn("parser budget", md)
        self.assertIn("keep-receipts restore tsb_01TEST_abc123", md)

    def test_sensitive_receipt_summary_withheld(self):
        r = dict(RECEIPT, sensitivity="secret",
                 summary="key sk-synthetic-do-not-export")
        md = receipt_to_markdown(r)
        self.assertNotIn("sk-synthetic", md)
        self.assertIn("redaction-gated", md)

    def test_export_idempotent_files(self):
        with tempfile.TemporaryDirectory() as d:
            a = export_receipts([RECEIPT], d)
            b = export_receipts([RECEIPT], d)
            self.assertEqual(a, b)
            self.assertTrue(a[0].endswith("context_tombstone/tsb_01TEST_abc123.md"))


class StoreUpsertTest(unittest.TestCase):
    def test_same_content_same_id_no_duplicate(self):
        with tempfile.TemporaryDirectory() as d:
            store = TombstoneStore(os.path.join(d, "t.db"),
                                   project="demo", allow_write=True)
            item = dict(verbatim="synthetic span text", summary="receipt one")
            r1 = store.store(**item)
            r2 = store.store(**item)
            self.assertEqual(r1["id"], r2["id"])
            self.assertEqual(store.stats()["tombstones"], 1)
            batch = store.store_many([item, dict(
                verbatim="other synthetic span", summary="receipt two")])
            self.assertEqual(batch[0]["id"], r1["id"])
            self.assertEqual(store.stats()["tombstones"], 2)
            store.close()


if __name__ == "__main__":
    unittest.main()
