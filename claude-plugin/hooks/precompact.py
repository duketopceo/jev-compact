#!/usr/bin/env python3
"""PreCompact hook: capture transcript pointer, compact, and index receipts.

Records capture.json first so a timeout or missing binary never loses the
pre-compaction transcript pointer. Then invokes `keep-receipts compact`
under a tight wall-clock deadline (default 12s, override
KEEP_RECEIPTS_HOOK_TIMEOUT) to store tombstones in the shared SQLite DB
and writes tombstone-index.json atomically for SessionStart(compact).

Prints NOTHING: Claude Code uses PreCompact stdout as instructions for
the compaction summary (capped at 10,000 chars). Staying silent leaves
the user's own /compact instructions untouched. Never exits non-zero:
exit 2 would block compaction and leave the context unshrunk.
"""

import json
import os
import signal
import sqlite3
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common


def _hook_timeout():
    try:
        val = float(os.environ.get("KEEP_RECEIPTS_HOOK_TIMEOUT", "12"))
        return max(1.0, min(25.0, val))
    except ValueError:
        return 12.0


def _load_session_tombstones(
    db_path, session_id, *, project="default", receipt_ids=None, limit=200
):
    if not os.path.isfile(db_path):
        return []
    ids = [str(rid) for rid in (receipt_ids or []) if rid][: int(limit)]
    conn = sqlite3.connect(db_path, timeout=2.0)
    try:
        conn.row_factory = sqlite3.Row
        if ids:
            placeholders = ",".join("?" for _ in ids)
            rows = conn.execute(
                "SELECT id, summary, kind, token_count, sensitivity "
                f"FROM tombstones WHERE project=? AND (session_id=? OR id IN ({placeholders})) "
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                (str(project), str(session_id), *ids, int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, summary, kind, token_count, sensitivity "
                "FROM tombstones WHERE project=? AND session_id=? "
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                (str(project), str(session_id), int(limit)),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "summary": r["summary"],
                "kind": r["kind"],
                "token_count": int(r["token_count"]),
                "sensitivity": r["sensitivity"],
            }
            for r in rows
        ]
    finally:
        conn.close()


def _run_cli_with_pg_cleanup(cmd, timeout):
    """Run CLI in its own process group and terminate descendants on timeout."""
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        return proc.returncode, stdout, stderr
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            proc.terminate()
        try:
            proc.communicate(timeout=0.5)
        except subprocess.TimeoutExpired:
            pass
        # The direct child may exit on SIGTERM while a descendant ignores it.
        # Always sweep the process group after the grace period.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.communicate(timeout=1.0)
        except subprocess.TimeoutExpired:
            # Pipes inherited by an unkillable descendant must not hang the hook.
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            proc.wait()
        raise


def main():
    data = _common.read_hook_input()
    session_id = str(data.get("session_id") or "unknown")
    transcript_path = data.get("transcript_path")
    sdir = _common.ensure_private_dir(_common.session_dir(session_id))
    _common.write_json(
        os.path.join(sdir, "capture.json"),
        {
            "version": 1,
            "captured_at": _common.now_iso(),
            "session_id": session_id,
            "transcript_path": transcript_path,
            "cwd": data.get("cwd"),
            "trigger": data.get("trigger"),
            "custom_instructions": data.get("custom_instructions"),
        },
    )

    if not transcript_path or not os.path.isfile(str(transcript_path)):
        return

    db_path = _common.store_path()
    cmd = [
        *_common.cli_command(),
        "compact",
        "--transcript",
        str(transcript_path),
        "--store",
        db_path,
        "--session",
        session_id,
        "--harness",
        "claude_code",
        "--json",
    ]
    rc, stdout, _stderr = _run_cli_with_pg_cleanup(cmd, _hook_timeout())
    if rc != 0:
        return
    report = json.loads(stdout)
    if not isinstance(report, dict):
        return

    store_map = report.get("store_map")
    receipt_ids = list(store_map.values()) if isinstance(store_map, dict) else []
    tombstones = _load_session_tombstones(
        db_path, session_id, project="default", receipt_ids=receipt_ids
    )
    _common.write_json(
        os.path.join(sdir, "tombstone-index.json"),
        {
            "version": 1,
            "session_id": session_id,
            "compacted_at": _common.now_iso(),
            "spans": report.get("spans"),
            "kept": report.get("kept"),
            "tombstoned": report.get("tombstoned"),
            "tokens_before": report.get("tokens_before"),
            "tokens_after": report.get("tokens_after"),
            "ratio": report.get("ratio"),
            "backend": report.get("backend"),
            "core_engine": report.get("core_engine"),
            "total_ms": (report.get("timings_ms") or {}).get("total_ms"),
            "quality_flags_count": len(report.get("quality_flags") or []),
            "tombstones": tombstones,
        },
    )


if __name__ == "__main__":
    sys.exit(_common.run_fail_open(main))
