import json
import shutil
import subprocess
from pathlib import Path

import pytest

from jev_compact import transcript


def _write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "t.jsonl"
    p.write_text(text)
    return p


def test_generic_ndjson(tmp_path):
    p = _write(
        tmp_path,
        '{"role": "user", "content": "hello"}\n'
        '{"role": "assistant", "content": "hi back"}\n',
    )
    ev = transcript.load(p)
    assert [e["kind"] for e in ev] == ["user_turn", "assistant_text"]
    assert ev[0]["text"] == "hello"


def test_claude_code_jsonl(tmp_path):
    lines = [
        {
            "type": "user",
            "message": {"role": "user", "content": [{"type": "text", "text": "fix the lidar parser"}]},
            "timestamp": "2026-09-18T00:00:00Z",
        },
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "looking at the parser"},
                    {"type": "tool_use", "name": "Read", "input": {"file_path": "/src/lidar.py"}},
                ],
            },
            "timestamp": "2026-09-18T00:00:01Z",
        },
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "content": "def scan(): ..."}],
            },
            "timestamp": "2026-09-18T00:00:02Z",
        },
    ]
    p = _write(tmp_path, "\n".join(json.dumps(x) for x in lines))
    ev = transcript.load(p)
    kinds = [e["kind"] for e in ev]
    assert kinds == ["user_turn", "assistant_text", "tool_call", "tool_result"]
    assert "Read" in ev[2]["text"]
    assert "scan" in ev[3]["text"]


def test_json_array_input(tmp_path):
    p = _write(tmp_path, json.dumps([{"role": "user", "text": "array input"}]))
    ev = transcript.load(p)
    assert ev[0]["kind"] == "user_turn"
    assert ev[0]["text"] == "array input"


def test_bad_lines_skipped(tmp_path):
    p = _write(tmp_path, 'not json\n{"role": "user", "content": "ok"}\n')
    ev = transcript.load(p)
    assert len(ev) == 1
    assert ev[0]["text"] == "ok"


def test_content_list_joined(tmp_path):
    p = _write(
        tmp_path,
        json.dumps([{"role": "assistant", "content": [{"text": "a"}, {"text": "b"}]}]),
    )
    ev = transcript.load(p)
    assert ev[0]["text"] == "a\nb"


def test_codex_rollout_parsed(tmp_path):
    lines = [
        {"type": "session_meta", "payload": {"session_id": "x"}},
        {"type": "response_item", "timestamp": "1",
         "payload": {"type": "message", "role": "user",
                     "content": [{"type": "input_text", "text": "fix the lidar"}]}},
        {"type": "response_item", "timestamp": "2",
         "payload": {"type": "message", "role": "assistant",
                     "content": [{"type": "output_text", "text": "looking"}]}},
        {"type": "response_item", "timestamp": "3",
         "payload": {"type": "function_call", "name": "exec_command",
                     "arguments": "{\"cmd\": \"ls\"}"}},
        {"type": "response_item", "timestamp": "4",
         "payload": {"type": "function_call_output", "call_id": "c1",
                     "output": "parser.py\nlidar.py"}},
        {"type": "event_msg", "payload": {"type": "item_completed"}},
        {"type": "world_state", "payload": {"full": True}},
    ]
    p = _write(tmp_path, "\n".join(json.dumps(l) for l in lines))
    ev = transcript.load(p)
    kinds = [e["kind"] for e in ev]
    assert kinds == ["user_turn", "assistant_text", "tool_call", "tool_result"]
    assert ev[0]["text"] == "fix the lidar"
    assert "parser.py" in ev[3]["text"]


def test_codex_custom_tools_and_agent_messages_parsed(tmp_path):
    lines = [
        {"type": "response_item", "payload": {
            "type": "custom_tool_call", "name": "apply_patch",
            "input": "*** Begin Patch"}},
        {"type": "response_item", "payload": {
            "type": "custom_tool_call_output", "output": "patched"}},
        {"type": "response_item", "payload": {
            "type": "agent_message", "author": "/root/helper",
            "recipient": "/root", "content": [
                {"type": "input_text", "text": "review complete"}]}},
    ]
    p = _write(tmp_path, "\n".join(json.dumps(line) for line in lines))
    ev = transcript.load(p)
    assert [e["kind"] for e in ev] == [
        "tool_call", "tool_result", "assistant_text",
    ]
    assert "apply_patch" in ev[0]["text"]
    assert ev[1]["text"] == "patched"
    assert ev[2]["text"] == "review complete"
    assert ev[2]["tool"] == "agent_message"


def test_non_dict_lines_are_skipped(tmp_path):
    p = _write(tmp_path, '5\n[\n{"role": "user", "content": "ok"}\n')
    ev = transcript.load(p)
    assert [(e["kind"], e["text"]) for e in ev] == [("user_turn", "ok")]


def test_grok_history_parsed(tmp_path):
    lines = [
        {"type": "system", "content": "session rules"},
        {"type": "user", "content": [{"type": "text", "text": "fix the lidar"}]},
        {"type": "assistant", "content": "checking the parser",
         "tool_calls": [{"id": "c1", "function": {"name": "read_file"}}]},
        {"type": "tool_result", "content": "parser.py\nlidar.py"},
        {"type": "reasoning", "summary": []},
    ]
    p = _write(tmp_path, "\n".join(json.dumps(line) for line in lines))
    ev = transcript.load(p)
    assert [e["kind"] for e in ev] == [
        "system", "user_turn", "assistant_text", "tool_result",
    ]
    assert ev[1]["text"] == "fix the lidar"
    assert "read_file" in ev[2]["text"]


def test_claude_metadata_and_request_blobs_skipped(tmp_path):
    message = {"role": "user", "content": [{"type": "text", "text": "fix the lidar"}]}
    lines = [
        {"type": "user", "message": message},
        {"type": "api-request-blob", "hash": "abc", "message": message},
        {"type": "attachment", "attachment": {"type": "file"}},
        {"type": "queue-operation", "operation": "enqueue", "content": "queued duplicate"},
        {"type": "system", "subtype": "turn_duration"},
        {"type": "started", "session_id": "s1"},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": ""}, {"type": "text", "text": "looking"}]}},
        {"role": "user", "content": ""},
    ]
    p = _write(tmp_path, "\n".join(json.dumps(line) for line in lines))
    ev = transcript.load(p)
    assert [(e["kind"], e["text"]) for e in ev] == [
        ("user_turn", "fix the lidar"),
        ("assistant_text", "looking"),
    ]


def test_zstd_codex_rollout_parsed(tmp_path):
    zstd = shutil.which("zstd")
    if not zstd:
        pytest.skip("zstd binary not installed")
    lines = [
        {"type": "session_meta", "payload": {"session_id": "x"}},
        {"type": "response_item", "timestamp": "1",
         "payload": {"type": "message", "role": "user",
                     "content": [{"type": "input_text", "text": "fix the lidar"}]}},
        {"type": "response_item", "timestamp": "2",
         "payload": {"type": "message", "role": "assistant",
                     "content": [{"type": "output_text", "text": "looking"}]}},
    ]
    raw = tmp_path / "rollout.jsonl"
    raw.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    compressed = tmp_path / "rollout.jsonl.zst"
    subprocess.run([zstd, "-q", "-f", str(raw), "-o", str(compressed)],
                   check=True)
    ev = transcript.load(compressed)
    assert [e["kind"] for e in ev] == ["user_turn", "assistant_text"]
    assert ev[0]["text"] == "fix the lidar"
