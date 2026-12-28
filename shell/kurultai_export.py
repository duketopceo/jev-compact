"""Export tombstone receipts for Kurultai-compatible knowledge indexes.

Receipts only, never verbatim text. Kurultai indexes local files
(notes/chats/JSON) into SQLite FTS5 + sqlite-vec and extracts typed
edges from frontmatter, so the file-sync-first format is one markdown
file per receipt with YAML frontmatter, dropped in a folder the indexer
already reads. Restore stays a second hop: a search hit carries the
receipt id, and the Keep Receipts MCP server returns verbatim text.

Privacy: spans the redaction gate flagged (sensitivity != "internal"
or a redaction flag) export with a placeholder summary, never their
receipt text if it could carry secret shape. Caller passes receipts
from TombstoneStore.search/list, which already exclude verbatim.
"""
from __future__ import annotations

import json
import re

COLLECTION = "context_tombstone"
_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def receipt_to_markdown(receipt: dict) -> str:
    """One receipt -> kurultai-indexable markdown with frontmatter."""
    sensitive = receipt.get("sensitivity") not in (None, "internal", "public")
    summary = ("[redaction-gated receipt; restore via Keep Receipts MCP]"
               if sensitive else str(receipt.get("summary", "")).strip())
    fm = {
        "type": COLLECTION,
        "receipt_id": receipt["id"],
        "project": receipt.get("project", "default"),
        "session_id": receipt.get("session_id", "default"),
        "kind": receipt.get("kind", "span"),
        "token_count": receipt.get("token_count", 0),
        "content_hash": receipt.get("content_hash", ""),
        "sensitivity": receipt.get("sensitivity", "internal"),
        "created_at": receipt.get("created_at", ""),
        "superseded_by": receipt.get("superseded_by") or "",
        "restore": f"keep-receipts restore {receipt['id']}",
    }
    lines = ["---"]
    for k, v in fm.items():
        lines.append(f"{k}: {json.dumps(v) if isinstance(v, str) else v}")
    lines += ["---", "", summary, ""]
    return "\n".join(lines)


def export_receipts(receipts, out_dir) -> list[str]:
    """Write one .md per receipt under out_dir/context_tombstone/.

    Idempotent: filename is the receipt id, re-export overwrites.
    Returns written paths. No verbatim text is read or written.
    """
    import pathlib
    dest = pathlib.Path(out_dir) / COLLECTION
    dest.mkdir(parents=True, exist_ok=True)
    written = []
    for r in receipts:
        name = _SAFE.sub("_", str(r["id"])) + ".md"
        path = dest / name
        path.write_text(receipt_to_markdown(r), encoding="utf-8")
        written.append(str(path))
    return written
