"""End-to-end integration tests for staged Claude Code plugin hooks."""
from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
from pathlib import Path

from mcp_restore.store import TombstoneStore

REPO = Path(__file__).resolve().parents[1]
HOOKS_DIR = REPO / "claude-plugin" / "hooks"


def _run_hook(script: str, payload: str | dict, env_extra: dict[str, str], cwd: Path):
    env = {
        "PYTHONPATH": f"{REPO}:{REPO / 'src'}",
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(cwd),
    }
    env.update(env_extra)
    stdin = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(
        [sys.executable, str(HOOKS_DIR / script)],
        input=stdin,
        capture_output=True,
        text=True,
        cwd=str(cwd),
        env=env,
        timeout=25,
    )


def _sample_claude_transcript(path: Path) -> None:
    rows = [
        {"type": "user", "message": {"role": "user", "content": "Constraint: never touch prod billing tables."}},
        {"type": "assistant", "message": {"role": "assistant", "content": "Reviewing billing schema and worker code."}},
    ]
    for i in range(18):
        rows.append(
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "content": f"tool run {i}: unique-needle-{i} verbose log output " * 25,
                        }
                    ],
                },
            }
        )
    rows.extend(
        [
            {"type": "user", "message": {"role": "user", "content": "Fix parser tokeniser error in src/parse.py"}},
            {"type": "assistant", "message": {"role": "assistant", "content": "Checking src/parse.py now."}},
        ]
    )
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")


def test_claude_plugin_has_square_listing_icon():
    icon = REPO / "claude-plugin" / ".claude-plugin" / "icon.png"
    assert icon.is_file()
    data = icon.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(data) <= 2 * 1024 * 1024
    width, height = struct.unpack(">II", data[16:24])
    assert width == height
    assert 512 <= width <= 2048


def test_hooks_json_schema_and_status_messages():
    data = json.loads((HOOKS_DIR / "hooks.json").read_text(encoding="utf-8"))
    hooks = data["hooks"]
    assert "PreCompact" in hooks
    assert "PostCompact" in hooks
    assert "SessionStart" in hooks
    assert "Stop" in hooks
    assert hooks["PreCompact"][0]["hooks"][0]["statusMessage"]
    assert hooks["SessionStart"][0]["hooks"][0]["statusMessage"]
    assert hooks["Stop"][0]["hooks"][0]["async"] is True


def test_precompact_to_sessionstart_to_mcp_restore_loop(tmp_path: Path):
    transcript = tmp_path / "session.jsonl"
    _sample_claude_transcript(transcript)
    state_dir = tmp_path / "plugin-data"
    env_extra = {
        "CLAUDE_PLUGIN_DATA": str(state_dir),
        "KEEP_RECEIPTS_LIVE_SCORING": "false",
    }

    # 1. PreCompact runs compaction silently and populates DB + tombstone-index.json
    pre = _run_hook(
        "precompact.py",
        {
            "session_id": "sess-e2e-1",
            "transcript_path": str(transcript),
            "cwd": str(tmp_path),
            "trigger": "manual",
        },
        env_extra,
        tmp_path,
    )
    assert pre.returncode == 0, pre.stderr
    assert pre.stdout == ""  # PreCompact must never emit stdout

    sdir = state_dir / "sessions" / "sess-e2e-1"
    assert (sdir / "capture.json").is_file()
    idx_path = sdir / "tombstone-index.json"
    assert idx_path.is_file()
    idx = json.loads(idx_path.read_text(encoding="utf-8"))
    assert idx["tombstones"], "expected tombstones indexed from transcript"
    first_tid = idx["tombstones"][0]["id"]
    assert first_tid.startswith("tsb_")

    store = TombstoneStore(state_dir / "tombstones.db", project="default")
    try:
        listed = store.list()
        assert listed["total"] >= 1
        assert {row["harness"] for row in listed["results"]} == {"claude_code"}
    finally:
        store.close()

    # 2. SessionStart(compact) reinjects capped receipt preview referencing real receipt IDs
    ss = _run_hook(
        "sessionstart.py",
        {"session_id": "sess-e2e-1", "source": "compact"},
        env_extra,
        tmp_path,
    )
    assert ss.returncode == 0, ss.stderr
    ss_out = json.loads(ss.stdout)
    ctx = ss_out["hookSpecificOutput"]["additionalContext"]
    assert len(ctx) <= 8_000
    assert first_tid in ctx
    assert "tombstone_restore" in ctx

    # 3. SessionStart(startup) emits nothing
    ss_startup = _run_hook(
        "sessionstart.py",
        {"session_id": "sess-e2e-1", "source": "startup"},
        env_extra,
        tmp_path,
    )
    assert ss_startup.returncode == 0
    assert ss_startup.stdout == ""

    # 4. Shared tombstones.db restores verbatim span cleanly
    store = TombstoneStore(state_dir / "tombstones.db", project="default")
    try:
        restored = store.restore([first_tid], max_tokens=2000)
        assert restored["items"]
        assert restored["items"][0]["hash_verified"] is True
        assert "unique-needle-" in restored["items"][0]["framed_text"]
    finally:
        store.close()


def test_warm_hook_throttles_and_respects_kill_switch(tmp_path: Path):
    transcript = tmp_path / "session.jsonl"
    _sample_claude_transcript(transcript)
    state_dir = tmp_path / "plugin-data"
    env_extra = {
        "CLAUDE_PLUGIN_DATA": str(state_dir),
        "KEEP_RECEIPTS_LIVE_SCORING": "false",
    }

    # Kill switch prevents warming
    off = _run_hook(
        "warm.py",
        {"session_id": "sess-warm", "transcript_path": str(transcript)},
        {**env_extra, "KEEP_RECEIPTS_IDLE_WARM": "0"},
        tmp_path,
    )
    assert off.returncode == 0
    assert off.stdout == ""
    assert not (state_dir / "score-cache.json").exists()

    # Enabled warms score-cache.json and records warm-state.json
    on1 = _run_hook(
        "warm.py",
        {"session_id": "sess-warm", "transcript_path": str(transcript)},
        env_extra,
        tmp_path,
    )
    assert on1.returncode == 0
    assert on1.stdout == ""
    state_file = state_dir / "sessions" / "sess-warm" / "warm-state.json"
    assert state_file.is_file()
    first_mtime = state_file.stat().st_mtime_ns

    # Second immediate call is throttled (does not rewrite warm-state.json)
    on2 = _run_hook(
        "warm.py",
        {"session_id": "sess-warm", "transcript_path": str(transcript)},
        env_extra,
        tmp_path,
    )
    assert on2.returncode == 0
    assert state_file.stat().st_mtime_ns == first_mtime


def test_precompact_fail_open_on_chaos_inputs(tmp_path: Path):
    state_dir = tmp_path / "plugin-data"
    # Malformed stdin JSON -> exit 0, empty stdout
    r1 = _run_hook("precompact.py", "{not json", {"CLAUDE_PLUGIN_DATA": str(state_dir)}, tmp_path)
    assert r1.returncode == 0
    assert r1.stdout == ""

    # Missing CLI binary -> still writes capture.json, exit 0, empty stdout
    t = tmp_path / "t.jsonl"
    _sample_claude_transcript(t)
    r2 = _run_hook(
        "precompact.py",
        {"session_id": "sess-badbin", "transcript_path": str(t)},
        {"CLAUDE_PLUGIN_DATA": str(state_dir), "KEEP_RECEIPTS_BIN": "/nonexistent/bin"},
        tmp_path,
    )
    assert r2.returncode == 0
    assert r2.stdout == ""
    assert (state_dir / "sessions" / "sess-badbin" / "capture.json").is_file()


def test_warm_hook_recovers_from_corrupt_state_file(tmp_path: Path):
    transcript = tmp_path / "warm.jsonl"
    _sample_claude_transcript(transcript)
    state_dir = tmp_path / "plugin-data"
    sdir = state_dir / "sessions" / "sess-corrupt"
    sdir.mkdir(parents=True)
    (sdir / "warm-state.json").write_text(
        json.dumps({"warmed_at_epoch": "not-a-number",
                    "transcript_bytes": {"bad": 1}}),
        encoding="utf-8",
    )
    env_extra = {
        "CLAUDE_PLUGIN_DATA": str(state_dir),
        "KEEP_RECEIPTS_LIVE_SCORING": "false",
    }
    r = _run_hook(
        "warm.py",
        {"session_id": "sess-corrupt", "transcript_path": str(transcript)},
        env_extra,
        tmp_path,
    )
    assert r.returncode == 0
    assert r.stdout == ""
    state = json.loads((sdir / "warm-state.json").read_text(encoding="utf-8"))
    assert state["transcript_bytes"] == transcript.stat().st_size
