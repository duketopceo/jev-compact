#!/usr/bin/env python3
"""Corpus runner: parse real harness transcripts (copies) into spans and
run jev-compact pipeline legacy vs fixed, heuristic and optionally live.

Statistics only on stdout (JSON). Transcript content never printed.
Runs on the machine holding the copies; highlight text stays local
except gated borderline excerpts in live mode.

Usage:
  python3 tools/corpus_run.py --copies ~/tmp/jev-corpus-20261226/copies \
      --core ~/tmp/jev-parity-20261226/compact-core [--live] [--only claude,codex]
"""
from __future__ import annotations

import argparse
import collections
import copy
import glob
import json
import os
import sqlite3
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shell.pipeline import run_pipeline_spans  # noqa: E402
from shell.redaction import gate_span  # noqa: E402
from shell.spans import Span, est_tokens  # noqa: E402

BUDGETS = (0.50, 0.25, 0.10)


def mk(spans, kind, text, meta=None):
    if text is None:
        return
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False, default=str)
    if not text.strip():
        return
    spans.append(Span(id=f"s{len(spans)}", kind=kind, text=text,
                      position=len(spans), meta=meta or {}))


def _deep_text(value, depth=0):
    if isinstance(value, str):
        return value
    if depth > 4:
        return ""
    if isinstance(value, list):
        return "\n".join(_deep_text(v, depth + 1) for v in value)
    if isinstance(value, dict):
        parts = []
        for k in ("text", "content", "prompt", "stdout", "snapshot",
                  "instructions", "name", "description"):
            if k in value:
                parts.append(_deep_text(value[k], depth + 1))
        return "\n".join(p for p in parts if p)
    return ""


def text_of_content(content):
    """Flatten message content (str or block list) to (text, block_types)."""
    if isinstance(content, str):
        return content, ["text"]
    parts, types = [], []
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict):
                t = b.get("type", "?")
                types.append(t)
                if t == "text":
                    parts.append(b.get("text", ""))
                elif t == "tool_result":
                    inner, _ = text_of_content(b.get("content"))
                    parts.append(inner)
                elif t == "tool_use":
                    parts.append(f"[tool_use {b.get('name','')}] " +
                                 json.dumps(b.get("input", {}), default=str))
                elif t in ("input_text", "output_text"):
                    parts.append(b.get("text", ""))
                # thinking/image/encrypted: counted, not extracted
            elif isinstance(b, str):
                parts.append(b)
                types.append("text")
    return "\n".join(p for p in parts if p), types


# ---------------------------------------------------------------- adapters

def parse_claude(path):
    spans, counts = [], collections.Counter()
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                counts["unparseable"] += 1
                continue
            t = obj.get("type", "?")
            counts[f"line:{t}"] += 1
            msg = obj.get("message") or {}
            role = msg.get("role")
            if t in ("user", "assistant") and isinstance(msg, dict):
                content = msg.get("content")
                if isinstance(content, list):
                    for b in content:
                        if not isinstance(b, dict):
                            continue
                        bt = b.get("type", "?")
                        counts[f"block:{bt}"] += 1
                        if bt == "text":
                            kind = "user_turn" if role == "user" else "assistant_text"
                            mk(spans, kind, b.get("text", ""))
                        elif bt in ("tool_use", "tool_result"):
                            txt, _ = text_of_content([b])
                            mk(spans, "tool", txt, {"block": bt})
                        # thinking/image skipped, counted
                elif isinstance(content, str):
                    kind = "user_turn" if role == "user" else "assistant_text"
                    mk(spans, kind, content)
            elif t == "attachment":
                att = obj.get("attachment") or {}
                atype = att.get("type", "?")
                counts[f"attachment:{atype}"] += 1
                txt = _deep_text(att.get("content") or att.get("prompt")
                                 or att.get("stdout") or att.get("snapshot")
                                 or att.get("text") or "")
                if txt.strip():
                    counts["attachment_with_text"] += 1
                    kind = ("user_turn" if atype == "queued_command"
                            else "tool" if atype == "hook_success"
                            else "system")
                    mk(spans, kind, txt, {"attachment_type": atype})
                else:
                    counts["attachment_no_text"] += 1
            elif t == "system":
                txt, _ = text_of_content(msg.get("content") if isinstance(msg, dict) else None)
                mk(spans, "system", txt or obj.get("content", ""))
    return spans, counts


def parse_codex(path):
    spans, counts = [], collections.Counter()
    if path.endswith(".zst"):
        proc = subprocess.Popen(["zstd", "-dc", path], stdout=subprocess.PIPE,
                                text=True, errors="replace")
        lines = proc.stdout
    else:
        lines = open(path, encoding="utf-8", errors="replace")
    for line in lines:
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            counts["unparseable"] += 1
            continue
        counts[f"line:{obj.get('type','?')}"] += 1
        p = obj.get("payload") or {}
        if not isinstance(p, dict):
            continue
        pt = p.get("type", "?")
        counts[f"payload:{pt}"] += 1
        if pt == "message":
            role = p.get("role")
            txt, types = text_of_content(p.get("content"))
            for bt in types:
                counts[f"block:{bt}"] += 1
            kind = {"user": "user_turn", "assistant": "assistant_text"}.get(role, "system")
            mk(spans, kind, txt)
        elif pt in ("function_call", "custom_tool_call"):
            mk(spans, "tool",
               f"[{pt} {p.get('name','')}] {p.get('arguments') or p.get('input') or ''}")
        elif pt in ("function_call_output", "custom_tool_call_output"):
            txt, _ = text_of_content(p.get("output"))
            mk(spans, "tool", txt or p.get("output", ""))
        elif pt == "agent_message":
            txt, _ = text_of_content(p.get("content"))
            mk(spans, "assistant_text", txt)
        # reasoning (encrypted), token_count, etc.: counted only
    return spans, counts


def parse_grok(path):
    spans, counts = [], collections.Counter()
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                counts["unparseable"] += 1
                continue
            t = obj.get("type", "?")
            counts[f"line:{t}"] += 1
            txt, types = text_of_content(obj.get("content"))
            for bt in types:
                counts[f"block:{bt}"] += 1
            kind = {"user": "user_turn", "assistant": "assistant_text",
                    "tool_result": "tool", "system": "system"}.get(t, "other")
            if obj.get("tool_calls"):
                txt = (txt + "\n" + json.dumps(obj["tool_calls"], default=str)).strip()
                if kind == "assistant_text" and not txt:
                    kind = "tool"
            mk(spans, kind, txt)
    return spans, counts


def _db(path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def parse_hermes(path):
    spans, counts = [], collections.Counter()
    db = _db(path)
    # largest session by message count
    row = db.execute(
        "SELECT session_id, COUNT(*) c FROM messages GROUP BY session_id "
        "ORDER BY c DESC LIMIT 1").fetchone()
    if not row:
        return spans, counts
    sid = row[0]
    counts["session_messages"] = row[1]
    cols = [r[1] for r in db.execute("PRAGMA table_info(messages)")]
    counts["message_columns"] = len(cols)
    for role, content, tool_calls in db.execute(
            "SELECT role, content, tool_calls FROM messages "
            "WHERE session_id=? ORDER BY rowid", (sid,)):
        counts[f"role:{role}"] += 1
        kind = {"user": "user_turn", "assistant": "assistant_text",
                "tool": "tool"}.get(role, "system")
        txt = content or ""
        if tool_calls and tool_calls not in ("null", "[]"):
            txt = (txt + "\n" + tool_calls).strip()
            if kind == "assistant_text":
                kind = "tool"
        mk(spans, kind, txt)
    return spans, counts


def parse_opencode(path):
    """Largest session, v2 tables. Message type/seq are columns;
    content items (text/tool/reasoning) are the spans. session_part
    duplicates tool/text parts for other sessions; not double-counted.
    """
    spans, counts = [], collections.Counter()
    db = _db(path)
    tables = {r[0] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    counts["tables"] = len(tables)
    if "session_message" not in tables:
        return spans, counts
    row = db.execute(
        "SELECT session_id, SUM(LENGTH(data)) s FROM session_message "
        "GROUP BY session_id ORDER BY s DESC LIMIT 1").fetchone()
    if not row:
        return spans, counts
    sid = row[0]
    counts["largest_session_payload_bytes"] = row[1]
    for mtype, data in db.execute(
            "SELECT type, data FROM session_message WHERE session_id=? "
            "ORDER BY seq", (sid,)):
        counts[f"message:{mtype}"] += 1
        try:
            m = json.loads(data)
        except (json.JSONDecodeError, TypeError):
            counts["unparseable_message"] += 1
            continue
        content = m.get("content")
        if isinstance(content, list) and content:
            for item in content:
                if not isinstance(item, dict):
                    continue
                it = item.get("type", "?")
                counts[f"content:{it}"] += 1
                if it == "reasoning":
                    continue
                if it == "tool":
                    state = item.get("state") or {}
                    # state.content is the rendered tool output;
                    # state.structured duplicates it in typed form.
                    txt = _deep_text(state.get("content")
                                     or state.get("output")
                                     or state.get("input") or "")
                    mk(spans, "tool",
                       f"[tool {item.get('name','')}] {txt}".strip())
                else:
                    kind = {"user": "user_turn",
                            "assistant": "assistant_text",
                            "system": "system",
                            "synthetic": "system"}.get(mtype, "other")
                    mk(spans, kind, item.get("text") or _deep_text(item))
        else:
            txt = m.get("text") or _deep_text(content or "")
            kind = {"user": "user_turn", "assistant": "assistant_text",
                    "system": "system", "synthetic": "system",
                    "compaction": "system"}.get(mtype, "other")
            mk(spans, kind, txt)
    return spans, counts


# ------------------------------------------------------------------ stats

def shape_stats(spans):
    toks = sorted(s.token_est for s in spans)
    total = sum(toks)
    hashes = collections.Counter(s.hash for s in spans)
    dup_spans = sum(c - 1 for c in hashes.values() if c > 1)
    dup_tokens = 0
    seen = set()
    for s in spans:
        if s.hash in seen:
            dup_tokens += s.token_est
        seen.add(s.hash)
    by_kind = {}
    for kind in sorted({s.kind for s in spans}):
        ks = [s for s in spans if s.kind == kind]
        by_kind[kind] = {"spans": len(ks), "tokens": sum(s.token_est for s in ks)}
    def pct(p):
        return toks[min(len(toks) - 1, int(p * len(toks)))] if toks else 0
    return {
        "spans": len(spans), "tokens": total,
        "span_tokens_median": pct(0.5), "span_tokens_p95": pct(0.95),
        "span_tokens_max": toks[-1] if toks else 0,
        "spans_over_512tok": sum(1 for t in toks if t > 512),
        "tokens_in_spans_over_512": sum(t for t in toks if t > 512),
        "duplicate_spans": dup_spans, "duplicate_tokens": dup_tokens,
        "duplicate_token_share": round(dup_tokens / total, 4) if total else 0,
        "by_kind": by_kind,
    }


def run_one(name, spans, counts, core, live_scorer=None):
    highlight = "\n".join(s.text for s in spans if s.kind == "user_turn")[-4000:]
    result = {"harness": name, "counts": dict(counts), "shape": shape_stats(spans),
              "runs": {}}
    # full-text redaction gate counts (classification only)
    flagged = collections.Counter()
    for s in spans:
        probe = copy.copy(s)
        probe.sensitivity = "none"
        gate_span(probe)
        if probe.sensitivity != "none":
            flagged[probe.sensitivity] += 1
    result["redaction_full_text_flagged"] = dict(flagged)

    modes = [("legacy", True, None), ("fixed", False, None)]
    if live_scorer is not None:
        modes.append(("fixed_live", False, live_scorer))
    for mode, legacy, scorer in modes:
        result["runs"][mode] = {}
        for ratio in ((0.25,) if mode == "fixed_live" else BUDGETS):
            fresh = [copy.deepcopy(s) for s in spans]
            for s in fresh:
                s.relevance = s.load_bearing = None
                s.sensitivity = "none"
            t0 = time.time()
            try:
                rep = run_pipeline_spans(
                    fresh, highlight, budget_ratio=ratio, core_path=core,
                    scorer=scorer, legacy=legacy)
                err = None
            except Exception as e:  # noqa: BLE001 - report, don't crash corpus
                rep, err = {}, f"{type(e).__name__}: {e}"
            wall = round(time.time() - t0, 3)
            entry = {"wall_s": wall, "error": err}
            if rep:
                entry.update({
                    "tokens_before": rep.get("tokens_before"),
                    "tokens_after": rep.get("tokens_after"),
                    "ratio": rep.get("ratio"),
                    "budget_tokens": rep.get("budget_tokens"),
                    "overshoot": rep.get("budget_overshoot_tokens"),
                    "kept": rep.get("kept"), "tombstoned": rep.get("tombstoned"),
                    "dropped": rep.get("dropped"),
                    "pins": rep.get("pins"),
                    "scorer_band": rep.get("scorer_band"),
                    "timings": rep.get("timings"),
                    "survival_by_kind": rep.get("survival_by_kind"),
                    "backend": rep.get("backend"),
                    "live": rep.get("live"),
                })
            result["runs"][mode][str(ratio)] = entry
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--copies", required=True)
    ap.add_argument("--core", required=True)
    ap.add_argument("--only", default="")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    only = {x.strip() for x in args.only.split(",") if x.strip()}

    live_scorer = None
    if args.live:
        from shell.scorer import FallbackScorer, HeuristicScorer, OpenRouterDecisionsScorer, PRIMARY_MODEL

        class TrackingScorer:
            """Records excerpt count + usage; full-text gate runs in
            build_request, flagged spans still gated there."""
            name = "tracking"
            def __init__(self, inner):
                self.inner = inner
                self.excerpts = 0
                self.excerpt_tokens = 0
                self.usage = {}
                self.calls = 0
            def score(self, spans, highlight_text, highlight_version=""):
                self.excerpts += len(spans)
                self.excerpt_tokens += sum(
                    max(1, len(s.excerpt()) // 4) for s in spans)
                self.calls += 1
                res = self.inner.score(spans, highlight_text,
                                       highlight_version)
                for k, v in (res.usage or {}).items():
                    if isinstance(v, (int, float)):
                        self.usage[k] = self.usage.get(k, 0) + v
                print(f"LIVE excerpts={self.excerpts} "
                      f"excerpt_tokens={self.excerpt_tokens} "
                      f"usage={self.usage}", file=sys.stderr)
                return res

        live_scorer = TrackingScorer(FallbackScorer(
            [OpenRouterDecisionsScorer(PRIMARY_MODEL), HeuristicScorer()]))

    jobs = []
    def add(name, pattern, parser):
        hits = sorted(glob.glob(os.path.join(args.copies, pattern)))
        if hits:
            jobs.append((name, hits[0], parser))
    add("claude_dec17_19", "claude/home-dec17-19*.jsonl", parse_claude)
    add("claude_median", "claude/median-main*.jsonl", parse_claude)
    add("claude_subagent_median", "claude/median-subagent*.jsonl", parse_claude)
    add("codex_largest", "codex/largest__*.jsonl.zst", parse_codex)
    add("codex_median", "codex/median-combined*.jsonl.zst", parse_codex)
    add("grok_largest", "grok/largest-by-chat-history__*/chat_history.jsonl", parse_grok)
    add("grok_median", "grok/median-by-chat-history__*/chat_history.jsonl", parse_grok)
    add("opencode_largest", "opencode/opencode.db", parse_opencode)
    add("hermes_largest", "hermes/state.db", parse_hermes)

    results = []
    for name, path, parser in jobs:
        if only and name.split("_")[0] not in only and name not in only:
            continue
        t0 = time.time()
        spans, counts = parser(path)
        parse_s = round(time.time() - t0, 3)
        res = run_one(name, spans, counts, args.core, live_scorer)
        res["source_file"] = os.path.basename(path)
        res["source_bytes"] = os.path.getsize(path)
        res["parse_s"] = parse_s
        results.append(res)
        print(f"done {name}: {res['shape']['spans']} spans "
              f"{res['shape']['tokens']} tok", file=sys.stderr)
    out = json.dumps(results, indent=1, default=str)
    if args.out:
        with open(args.out, "w") as f:
            f.write(out)
    print(out)


if __name__ == "__main__":
    main()
