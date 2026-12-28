"""Shared helpers for Keep Receipts classic hooks. Python stdlib only.

Fail-open contract: every hook exits 0 on any error and never blocks
compaction. PreCompact in particular must never exit 2 or print a
{"decision": "block"} object, and must print nothing on stdout, because
Claude Code treats PreCompact stdout as instructions for the summary.

State layout (written under the state dir, mode 0700/0600 because it can
hold a verbatim compaction summary):

    <state>/sessions/<session-id>/capture.json        PreCompact record
    <state>/sessions/<session-id>/postcompact.json    PostCompact record
    <state>/sessions/<session-id>/summary.md          built-in summary, verbatim
    <state>/sessions/<session-id>/tombstone-index.json
        Written by the keep-receipts CLI, NOT by these hooks.
        Convention: {"version": 1, "session_id": str,
                     "tombstones": [{"id", "summary", "keywords",
                                     "kind", "token_count", "sensitivity"}]}
        SessionStart only reads it and injects a capped pointer.

State dir resolution: $KEEP_RECEIPTS_STATE_DIR (fallback JEV_COMPACT_STATE_DIR), else $CLAUDE_PLUGIN_DATA,
else ~/.local/state/keep-receipts (legacy ~/.local/state/jev-compact still read if present).
"""

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time

_SAFE_ID = re.compile(r"[^A-Za-z0-9._-]")


def read_hook_input():
    """Parse hook JSON from stdin. Returns {} on anything unexpected."""
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def state_dir():
    for var in ("KEEP_RECEIPTS_STATE_DIR", "JEV_COMPACT_STATE_DIR", "CLAUDE_PLUGIN_DATA"):
        value = os.environ.get(var)
        if value:
            return value
    legacy = os.path.join(os.path.expanduser("~"), ".local", "state", "jev-compact")
    new = os.path.join(os.path.expanduser("~"), ".local", "state", "keep-receipts")
    return legacy if os.path.isdir(legacy) and not os.path.isdir(new) else new


def store_path():
    # Match claude-plugin/.mcp.json (${CLAUDE_PLUGIN_DATA}/tombstones.db) so hooks
    # and the MCP restore server always share one SQLite database even when
    # KEEP_RECEIPTS_STATE_DIR overrides session metadata storage.
    plugin_data = os.environ.get("CLAUDE_PLUGIN_DATA")
    if plugin_data:
        return os.path.join(plugin_data, "tombstones.db")
    return os.path.join(state_dir(), "tombstones.db")


def cli_command():
    override = os.environ.get("KEEP_RECEIPTS_BIN")
    if override:
        return [override]
    found = shutil.which("keep-receipts")
    if found:
        return [found]
    return [sys.executable, "-m", "jev_compact"]


def session_dir(session_id):
    sid = str(session_id or "unknown")
    safe = _SAFE_ID.sub("_", sid)[:128]
    if safe in ("", ".", "..") or safe != sid:
        digest = hashlib.sha256(sid.encode("utf-8", "replace")).hexdigest()[:16]
        safe = (safe.strip(".") or "session") + "-" + digest
    return os.path.join(state_dir(), "sessions", safe)


def ensure_private_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def write_private(path, text):
    """Atomic write with 0600 permissions."""
    ensure_private_dir(os.path.dirname(path))
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_json(path, obj):
    write_private(path, json.dumps(obj, indent=2, sort_keys=True) + "\n")


def read_json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def run_fail_open(main):
    """Run main(); swallow every error; always exit 0.

    Set KEEP_RECEIPTS_HOOK_DEBUG=1 (or legacy JEV_COMPACT_HOOK_DEBUG=1)
    to see the traceback on stderr locally.
    Never print to stdout from an error path: for PreCompact, stdout is
    summary instructions; for SessionStart it would corrupt the JSON.
    """
    try:
        main()
    except BaseException:
        if os.environ.get("KEEP_RECEIPTS_HOOK_DEBUG") or os.environ.get("JEV_COMPACT_HOOK_DEBUG"):
            import traceback

            traceback.print_exc(file=sys.stderr)
    return 0
