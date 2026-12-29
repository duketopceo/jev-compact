#!/usr/bin/env python3
"""Async Stop hook: incrementally warm score-cache.json between turns.

Runs asynchronously ("async": true in hooks.json) so it never blocks the
user or Claude Code. Throttled by cooldown (default 60s) and transcript
growth (default 4 KB) so idle turns stay free. Set KEEP_RECEIPTS_IDLE_WARM=0
to disable completely. Fail-open: prints nothing, always exits 0.
"""

import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common


def _enabled():
    raw = os.environ.get("KEEP_RECEIPTS_IDLE_WARM", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _cooldown_seconds():
    try:
        return max(0.0, float(os.environ.get("KEEP_RECEIPTS_WARM_COOLDOWN", "60")))
    except ValueError:
        return 60.0


def _min_delta_bytes():
    try:
        return max(0, int(os.environ.get("KEEP_RECEIPTS_WARM_MIN_DELTA", "4096")))
    except ValueError:
        return 4096


def _hook_timeout():
    try:
        val = float(os.environ.get("KEEP_RECEIPTS_HOOK_TIMEOUT", "12"))
        return max(1.0, min(25.0, val))
    except ValueError:
        return 12.0


def _state_number(value, cast):
    try:
        return cast(value or 0)
    except (TypeError, ValueError):
        return cast(0)


def main():
    if not _enabled():
        return
    data = _common.read_hook_input()
    transcript_path = data.get("transcript_path")
    if not transcript_path or not os.path.isfile(str(transcript_path)):
        return
    session_id = str(data.get("session_id") or "unknown")
    sdir = _common.ensure_private_dir(_common.session_dir(session_id))
    state_file = os.path.join(sdir, "warm-state.json")
    prev = _common.read_json(state_file) or {}

    now = time.time()
    size = os.path.getsize(str(transcript_path))
    last_ts = _state_number(prev.get("warmed_at_epoch"), float)
    last_size = _state_number(prev.get("transcript_bytes"), int)
    if (now - last_ts) < _cooldown_seconds() or (size - last_size) < _min_delta_bytes():
        return

    cmd = [
        *_common.cli_command(),
        "warm",
        "--transcript",
        str(transcript_path),
        "--store",
        _common.store_path(),
        "--json",
    ]
    proc = subprocess.run(
        cmd, capture_output=True, text=True, timeout=_hook_timeout())
    if proc.returncode == 0:
        _common.write_json(
            state_file,
            {
                "version": 1,
                "warmed_at": _common.now_iso(),
                "warmed_at_epoch": now,
                "transcript_bytes": size,
            },
        )


if __name__ == "__main__":
    sys.exit(_common.run_fail_open(main))
