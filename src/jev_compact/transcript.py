"""Transcript loaders.

Supported inputs:
  - Claude Code session transcripts (JSONL, `type`/`message` records)
  - Codex rollout transcripts (JSONL or `.zst`-compressed JSONL,
    `type`/`payload` records)
  - Gemini CLI chat recordings (JSONL with `$rewindTo`/`$patch` append-log
    replay, and legacy single-object `.json` files with `messages`)
  - Grok history JSONL (`type`/`content` records) and Grok update streams
    (`updates.jsonl`, `session/update` records)
  - Generic NDJSON (`{"role": ..., "content"|"text": ...}` per line)
  - A JSON array of the same generic objects

All loaders normalize to events: {"kind", "text", ...meta}.
Kinds: user_turn, assistant_text, tool_call, tool_result, system, other.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Iterable

MAX_EVENT_CHARS = 200_000  # bound any single event; spans stay scorable
_SURROGATES = re.compile(r"[\ud800-\udfff]")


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
    if stripped.startswith("{"):
        try:
            whole = json.loads(text)
        except json.JSONDecodeError:
            whole = None
        if isinstance(whole, dict):
            # Legacy Gemini sessions are one pretty-printed JSON object with a
            # `messages` array; a single-line JSONL record also lands here.
            items = whole.get("messages") if isinstance(whole.get("messages"), list) else [whole]
            events = []
            for item in items:
                events.extend(e for e in iter_record(item) if e["text"].strip())
            return events, {
                "total_lines": len(items),
                "skipped_lines": 0,
                "events": len(events),
            }
    events = []
    total_lines = 0
    skipped_lines = 0
    gemini_log: list[dict[str, Any]] = []
    grok_updates: list[dict[str, Any]] = []
    gemini_mode = False
    grok_mode = False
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
        if isinstance(obj, dict) and _is_gemini_log_record(obj):
            gemini_mode = True
            gemini_log.append(obj)
            continue
        if isinstance(obj, dict) and _is_grok_update_record(obj):
            grok_mode = True
            grok_updates.append(obj)
            continue
        if gemini_mode or grok_mode:
            skipped_lines += 1
            continue
        events.extend(e for e in iter_record(obj) if e["text"].strip())
    if gemini_mode:
        for message in _replay_gemini_log(gemini_log):
            events.extend(e for e in iter_record(message) if e["text"].strip())
    if grok_mode:
        events.extend(e for e in _grok_update_events(grok_updates) if e["text"].strip())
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
    elif record_type == "gemini":
        yield from iter_gemini(obj)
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


def _is_gemini_log_record(obj: dict[str, Any]) -> bool:
    if "$rewindTo" in obj or isinstance(obj.get("$patch"), dict) or isinstance(obj.get("$set"), dict):
        return True
    record_type = obj.get("type")
    if record_type in ("info", "warning", "error") and "message" not in obj:
        return True
    if record_type in ("user", "gemini") and isinstance(obj.get("id"), str) and "message" not in obj:
        return True
    return "sessionId" in obj and "projectHash" in obj


def _replay_gemini_log(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replay Gemini's append-only chat recording into the live message list.

    Rewinds drop the target message and everything after it. Patches update,
    remove, or reorder messages by id. Later appends stay in order.
    """
    messages: list[dict[str, Any]] = []
    for obj in records:
        rewind_id = obj.get("$rewindTo")
        if isinstance(rewind_id, str):
            for index, message in enumerate(messages):
                if message.get("id") == rewind_id:
                    messages = messages[:index]
                    break
            else:
                messages = []
            continue
        patch = obj.get("$patch")
        if isinstance(patch, dict):
            updates: list[dict[str, Any]] = []
            if isinstance(patch.get("id"), str):
                updates.append(patch)
            raw_updates = patch.get("updates")
            if isinstance(raw_updates, list):
                updates.extend(
                    entry for entry in raw_updates
                    if isinstance(entry, dict) and isinstance(entry.get("id"), str)
                )
            for update in updates:
                for message in messages:
                    if message.get("id") == update["id"]:
                        for key, value in update.items():
                            if key != "id":
                                message[key] = value
                        break
            remove_ids = patch.get("removeIds")
            if isinstance(remove_ids, list):
                dropped = {item for item in remove_ids if isinstance(item, str)}
                messages = [m for m in messages if m.get("id") not in dropped]
            order_ids = patch.get("orderIds")
            if isinstance(order_ids, list):
                position = {item: idx for idx, item in enumerate(order_ids) if isinstance(item, str)}
                messages.sort(key=lambda m: position.get(str(m.get("id")), len(position)))
            continue
        if "$set" in obj:
            continue
        message_id = obj.get("id")
        if isinstance(message_id, str) and "type" in obj:
            for existing in messages:
                if existing.get("id") == message_id:
                    existing.update(obj)
                    break
            else:
                messages.append(dict(obj))
    return messages


def iter_gemini(obj: dict[str, Any]) -> Iterable[dict[str, Any]]:
    """Gemini CLI assistant record: {type:"gemini", content, toolCalls?}."""
    ts = obj.get("timestamp")
    text = _content_text(obj.get("content"))
    if text.strip():
        yield _ev("assistant_text", text, ts)
    tool_calls = obj.get("toolCalls")
    if not isinstance(tool_calls, list):
        return
    for call in tool_calls:
        if not isinstance(call, dict):
            continue
        name = str(call.get("name") or "tool")[:120]
        args = call.get("args", {})
        if not isinstance(args, str):
            args = json.dumps(args, ensure_ascii=False)
        yield _ev("tool_call", f"{name}: {args}"[:MAX_EVENT_CHARS], ts, tool=name)
        result = _gemini_tool_result(call)
        if result.strip():
            yield _ev("tool_result", result, ts)


def _gemini_tool_result(call: dict[str, Any]) -> str:
    display = call.get("resultDisplay")
    if isinstance(display, str) and display.strip():
        return display
    if isinstance(display, dict):
        display_text = _content_text(display)
        if display_text.strip():
            return display_text
    parts: list[str] = []
    result = call.get("result")
    if isinstance(result, list):
        for item in result:
            if not isinstance(item, dict):
                continue
            payload = item.get("functionResponse") if isinstance(item.get("functionResponse"), dict) else item
            response = payload.get("response")
            if isinstance(response, dict):
                if response.get("output") is not None:
                    parts.append(_content_text(response["output"]))
                elif response.get("error") is not None:
                    parts.append(_content_text(response["error"]))
                else:
                    parts.append(json.dumps(response, ensure_ascii=False))
            elif response is not None:
                parts.append(_content_text(response))
    elif result is not None:
        parts.append(_content_text(result))
    return "\n".join(part for part in parts if part)


def _is_grok_update_record(obj: dict[str, Any]) -> bool:
    method = obj.get("method")
    params = obj.get("params")
    return (
        isinstance(method, str)
        and method.endswith("session/update")
        and isinstance(params, dict)
        and isinstance(params.get("update"), dict)
    )


def _grok_tool_output(update: dict[str, Any]) -> str:
    content = update.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            inner = block.get("content")
            if isinstance(inner, dict):
                if inner.get("type") == "text":
                    parts.append(str(inner.get("text") or ""))
                else:
                    parts.append(_content_text(inner))
            elif isinstance(inner, str):
                parts.append(inner)
            elif "text" in block:
                parts.append(str(block.get("text") or ""))
        joined = "\n".join(part for part in parts if part)
        if joined.strip():
            return joined
    elif content is not None:
        text = _content_text(content)
        if text.strip():
            return text
    raw = update.get("rawOutput")
    if raw is not None:
        if isinstance(raw, str):
            return raw
        return json.dumps(raw, ensure_ascii=False)
    return ""


def _grok_update_events(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Turn Grok's `updates.jsonl` stream into conversation events."""
    events: list[dict[str, Any]] = []
    buffer_kind: str | None = None
    buffer: list[str] = []
    buffer_ts: Any = None

    def flush() -> None:
        nonlocal buffer_kind, buffer, buffer_ts
        joined = "".join(buffer)
        if buffer_kind and joined.strip():
            events.append(_ev(buffer_kind, joined, buffer_ts))
        buffer_kind = None
        buffer = []
        buffer_ts = None

    emitted_results: set[str] = set()
    for obj in records:
        params = obj.get("params") or {}
        update = params.get("update") or {}
        kind = update.get("sessionUpdate")
        ts = obj.get("timestamp")
        if kind in ("user_message_chunk", "agent_message_chunk"):
            event_kind = "user_turn" if kind == "user_message_chunk" else "assistant_text"
            text = _content_text(update.get("content"))
            if not text:
                continue
            if buffer_kind != event_kind:
                flush()
                buffer_kind = event_kind
                buffer_ts = ts
            buffer.append(text)
            continue
        if kind == "tool_call":
            flush()
            call_id = str(update.get("toolCallId") or "")
            title = str(update.get("title") or update.get("kind") or "tool").strip().rstrip(":") or "tool"
            raw_input = update.get("rawInput")
            if isinstance(raw_input, str):
                raw_text = raw_input
            elif raw_input is None:
                raw_text = ""
            else:
                raw_text = json.dumps(raw_input, ensure_ascii=False)
            text = f"{title}: {raw_text}" if raw_text else title
            events.append(_ev("tool_call", text[:MAX_EVENT_CHARS], ts, tool=title[:120]))
            continue
        if kind == "tool_call_update":
            flush()
            call_id = str(update.get("toolCallId") or "")
            if update.get("status") not in ("completed", "failed"):
                continue
            if call_id and call_id in emitted_results:
                continue
            output = _grok_tool_output(update)
            if output.strip():
                events.append(_ev("tool_result", output, ts))
                emitted_results.add(call_id)
            continue
        if kind == "session_recap":
            flush()
            summary = update.get("summary")
            if isinstance(summary, str) and summary.strip():
                events.append(_ev("system", f"session recap: {summary}", ts))
    flush()
    return events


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
    if _SURROGATES.search(text):
        # JSON can carry lone surrogate escapes; SQLite and UTF-8 output cannot.
        text = _SURROGATES.sub("\ufffd", text)
    text = text[:MAX_EVENT_CHARS]
    ev: dict[str, Any] = {"kind": kind, "text": text}
    if ts:
        ev["ts"] = ts
    ev.update(meta)
    return ev
