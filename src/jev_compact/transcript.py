"""Transcript loaders.

Supported inputs:
  - Claude Code session transcripts (JSONL, `type`/`message` records)
  - Codex rollout transcripts (JSONL or `.zst`-compressed JSONL,
    `type`/`payload` records)
  - Grok history JSONL (`type`/`content` records)
  - Generic NDJSON (`{"role": ..., "content"|"text": ...}` per line)
  - A JSON array of the same generic objects

All loaders normalize to events: {"kind", "text", ...meta}.
Kinds: user_turn, assistant_text, tool_call, tool_result, system, other.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Iterable

MAX_EVENT_CHARS = 200_000  # bound any single event; spans stay scorable


def _read_zstd(path: Path) -> str:
    zstd = shutil.which("zstd")
    if not zstd:
        raise ValueError(f"cannot read {path}: zstd binary not found (install zstd)")
    try:
        proc = subprocess.run(
            [zstd, "-dc", str(path)],
            capture_output=True,
            timeout=300,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"cannot decompress {path}: {exc}") from exc
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"cannot decompress {path}: {err[:200]}")
    return proc.stdout.decode("utf-8", errors="replace")


def load_with_stats(path: Path) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Load transcript events and return (events, parse_stats).

    Tolerates malformed or partially flushed trailing JSONL lines by counting
    them in `skipped_lines` instead of aborting compaction of a live session.
    """
    text = _read_zstd(path) if path.suffix == ".zst" else path.read_text(
        encoding="utf-8", errors="replace"
    )
    stripped = text.lstrip()
    if stripped.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"malformed JSON array in {path}: {exc}") from exc
        if not isinstance(parsed, list):
            raise ValueError(f"expected JSON array in {path}")
        events = [e for e in iter_generic(parsed) if e["text"].strip()]
        return events, {"total_lines": len(parsed), "skipped_lines": 0, "events": len(events)}
    events = []
    total_lines = 0
    skipped_lines = 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        total_lines += 1
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            skipped_lines += 1
            continue
        events.extend(e for e in iter_record(obj) if e["text"].strip())
    return events, {
        "total_lines": total_lines,
        "skipped_lines": skipped_lines,
        "events": len(events),
    }


def load(path: Path) -> list[dict[str, Any]]:
    events, _stats = load_with_stats(path)
    return events


def iter_record(obj: Any) -> Iterable[dict[str, Any]]:
    if not isinstance(obj, dict):
        return
    record_type = obj.get("type")
    if record_type in ("user", "assistant") and isinstance(obj.get("message"), dict):
        yield from iter_claude_code(obj)
    elif record_type == "response_item":
        yield from iter_codex(obj)
    elif record_type in _CODEX_META_TYPES:
        return  # rollout metadata — noise, not conversation content
    elif _is_grok_record(obj):
        yield from iter_grok(obj)
    elif "role" in obj or "kind" in obj or "type" not in obj:
        yield from iter_generic([obj])
    # Unknown typed records are harness metadata (Claude attachments,
    # api-request debug blobs, queue operations, lifecycle events), not chat.


_CODEX_META_TYPES = {
    "session_meta", "event_msg", "world_state", "turn_context",
    "compacted", "token_count",
}

_GROK_ROLES = {"user", "assistant", "system"}


def _is_grok_record(obj: dict[str, Any]) -> bool:
    record_type = obj.get("type")
    if "message" in obj:
        return False
    if record_type == "reasoning":
        return True
    if "content" not in obj:
        return False
    return record_type in _GROK_ROLES or record_type == "tool_result"


def _content_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                if block.get("type") == "tool_result":
                    parts.append(_content_text(block.get("content")))
                elif "text" in block:
                    parts.append(str(block.get("text") or ""))
        return "\n".join(part for part in parts if part)
    if isinstance(content, dict):
        if "text" in content:
            return str(content.get("text") or "")
        return json.dumps(content, ensure_ascii=False)
    return str(content)


def iter_grok(obj: dict[str, Any]) -> Iterable[dict[str, Any]]:
    """Grok history JSONL: {type:"user"|"assistant"|"tool_result", content}."""
    record_type = str(obj.get("type"))
    text = _content_text(obj.get("content"))
    if record_type == "tool_result":
        if text.strip():
            yield _ev("tool_result", text, obj.get("timestamp"))
        return
    if obj.get("tool_calls"):
        tool_calls = json.dumps(obj["tool_calls"], ensure_ascii=False)
        text = f"{text}\n{tool_calls}".strip()
    if text.strip():
        yield _ev(_kind(record_type), text, obj.get("timestamp"))


def iter_codex(obj: dict[str, Any]) -> Iterable[dict[str, Any]]:
    """Codex rollout JSONL: {type:"response_item", payload:{type,...}}."""
    ts = obj.get("timestamp")
    p = obj.get("payload")
    if not isinstance(p, dict):
        return
    ptype = p.get("type")
    if ptype == "message":
        role = p.get("role", "other")
        text = "\n".join(
            str(b.get("text", ""))
            for b in p.get("content") or []
            if isinstance(b, dict)
        )
        yield _ev(_kind(role), text, ts)
    elif ptype == "function_call":
        name = p.get("name", "tool")
        yield _ev("tool_call", f"{name}: {p.get('arguments', '')}"[:MAX_EVENT_CHARS], ts, tool=name)
    elif ptype == "custom_tool_call":
        name = p.get("name", "tool")
        raw_input = p.get("input", "")
        if not isinstance(raw_input, str):
            raw_input = json.dumps(raw_input, ensure_ascii=False)
        yield _ev("tool_call", f"{name}: {raw_input}"[:MAX_EVENT_CHARS], ts, tool=name)
    elif ptype in ("function_call_output", "local_shell_call_output", "custom_tool_call_output"):
        out = p.get("output", "")
        if not isinstance(out, str):
            out = json.dumps(out)
        yield _ev("tool_result", out, ts)
    elif ptype == "reasoning":
        summary = p.get("summary") or []
        text = " ".join(
            str(b.get("text", "")) for b in summary if isinstance(b, dict)
        )
        if text.strip():
            yield _ev("assistant_text", text, ts)
    elif ptype == "agent_message":
        text = "\n".join(
            str(b.get("text", "")) for b in p.get("content") or []
            if isinstance(b, dict)
        )
        if text.strip():
            yield _ev("assistant_text", text, ts, tool="agent_message")


def iter_claude_code(obj: dict[str, Any]) -> Iterable[dict[str, Any]]:
    """Claude Code JSONL: {type, message:{role, content:[blocks]}, timestamp}."""
    msg = obj.get("message") or {}
    role = msg.get("role") or obj.get("type", "other")
    content = msg.get("content")
    ts = obj.get("timestamp")
    if isinstance(content, str):
        yield _ev(_kind(role), content, ts)
        return
    for block in content or []:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            yield _ev(_kind(role), block.get("text", ""), ts)
        elif btype == "tool_use":
            name = block.get("name", "tool")
            payload = json.dumps(block.get("input", {}))[:2000]
            yield _ev("tool_call", f"{name}: {payload}", ts, tool=name)
        elif btype == "tool_result":
            yield _ev("tool_result", _result_text(block), ts)


def iter_generic(items: Iterable[Any]) -> Iterable[dict[str, Any]]:
    """Generic role/content or role/text records."""
    for obj in items:
        if not isinstance(obj, dict):
            continue
        role = str(obj.get("role", obj.get("kind", "other")))
        text = obj.get("text", obj.get("content", ""))
        if isinstance(text, list):
            text = "\n".join(
                str(b.get("text", "")) for b in text if isinstance(b, dict)
            )
        yield _ev(_kind(role), str(text), obj.get("timestamp"))


def _kind(role: str) -> str:
    return {
        "user": "user_turn",
        "assistant": "assistant_text",
        "system": "system",
        "tool": "tool_result",
    }.get(role, role if role.endswith(("_turn", "_text", "_call", "_result")) else "other")


def _result_text(block: dict[str, Any]) -> str:
    content = block.get("content", "")
    if isinstance(content, list):
        return "\n".join(
            str(b.get("text", "")) for b in content if isinstance(b, dict)
        )[:MAX_EVENT_CHARS]
    return str(content)[:MAX_EVENT_CHARS]


def _ev(kind: str, text: str, ts: Any, **meta: Any) -> dict[str, Any]:
    text = text[:MAX_EVENT_CHARS]
    ev: dict[str, Any] = {"kind": kind, "text": text}
    if ts:
        ev["ts"] = ts
    ev.update(meta)
    return ev
