#!/usr/bin/env python3
"""Reference implementation of jev-compact retention semantics.

Written from reading src/jev_compact/compact.py + spans.py (2026-12-26).
The cloned repo failed an execution-risk check, so its code was read as
text only and never run/imported. This file re-implements the documented
semantics for fixture generation and parity comparison; it is NOT the
upstream code and parity claims must say so.

Semantics (compact.py):
  TAIL_KEEP=4, PIN_LOAD=0.8, W_REL=0.65, W_LOAD=0.35, TOMBSTONE_TOKENS=12
  tail = last tail_keep spans, always kept, never scored
  header_tokens = est_tokens(highlight_text) = max(1, len_chars//4)
  remaining = max(0, budget - (tail tokens + header_tokens))
  head sorted by composite desc, stable (original order breaks ties)
  load >= 0.8: keep, remaining -= tokens (may go negative)
  elif tokens <= remaining: keep, remaining -= tokens
  else: tombstone (dropped_ids = tombstoned span ids, in run order)
  body in original order; kept non-empty: "[id - kind]\\ntext" (middle dot)
  kept empty: emits nothing, does NOT flush a pending tombstone run,
              tokens_after excludes it
  tombstone runs: consecutive dropped spans, receipt
    [[{range} tombstoned - {n} span(s) - {kinds sorted unique csv} - begins: {preview}]]
    range = id or firstid-lastid; preview = first line of stripped text
    of first non-empty span in run, truncated to 80 chars, else "(empty)"
  tokens_after = header + kept non-empty tokens + 12 per tombstone run
  kept_ids sorted by numeric id suffix
Input schema (pre-scored spans):
  {"budget_tokens": int, "tail_keep": int=4, "highlight_text": str,
   "spans": [{"id","kind","text","token_est"?,"relevance","load_bearing"}]}
  token_est defaults to est_tokens(text). Scores clamped to [0,1].
"""
import json
import sys

TAIL_KEEP = 4
PIN_LOAD = 0.8
W_REL, W_LOAD = 0.65, 0.35
TOMBSTONE_TOKENS = 12
PREVIEW_CHARS = 80


def est_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def preview(text: str) -> str:
    stripped = text.strip()
    line = stripped.splitlines()[0] if stripped else "(empty)"
    return line[:PREVIEW_CHARS]


def compact(inp: dict) -> dict:
    spans = []
    for sp in inp["spans"]:
        text = str(sp.get("text", ""))
        spans.append({
            "id": str(sp["id"]),
            "kind": str(sp.get("kind", "other")),
            "text": text,
            "token_est": int(sp["token_est"]) if "token_est" in sp else est_tokens(text),
            "rel": min(1.0, max(0.0, float(sp["relevance"]))),
            "load": min(1.0, max(0.0, float(sp["load_bearing"]))),
        })
    budget = int(inp["budget_tokens"])
    tail_keep = int(inp.get("tail_keep", TAIL_KEEP))
    highlight = str(inp.get("highlight_text", ""))
    if tail_keep < 0:
        raise ValueError("tail_keep must be >= 0")

    tokens_before = sum(s["token_est"] for s in spans)
    tail = spans[-tail_keep:] if tail_keep else []
    tail_ids = {s["id"] for s in tail}
    head = [s for s in spans if s["id"] not in tail_ids]
    scored = [(s, W_REL * s["rel"] + W_LOAD * s["load"]) for s in head]

    header_tokens = est_tokens(highlight)
    remaining = max(0, budget - (sum(s["token_est"] for s in tail) + header_tokens))

    keep_ids = set(tail_ids)
    for sp, _composite in sorted(scored, key=lambda t: -t[1]):
        if sp["load"] >= PIN_LOAD:
            keep_ids.add(sp["id"])
            remaining -= sp["token_est"]
        elif sp["token_est"] <= remaining:
            keep_ids.add(sp["id"])
            remaining -= sp["token_est"]

    body, tombstones, dropped_ids, run = [], [], [], []
    tokens_after = header_tokens

    def flush():
        nonlocal tokens_after
        if not run:
            return
        rng = run[0]["id"] if len(run) == 1 else f"{run[0]['id']}-{run[-1]['id']}"
        kinds = ",".join(sorted({s["kind"] for s in run}))
        first = next((preview(s["text"]) for s in run if s["text"].strip()), "(empty)")
        receipt = f"[[{rng} tombstoned \u00b7 {len(run)} span(s) \u00b7 {kinds} \u00b7 begins: {first}]]"
        body.append(receipt)
        tombstones.append({"range": rng, "receipt": receipt})
        dropped_ids.extend(s["id"] for s in run)
        tokens_after += TOMBSTONE_TOKENS
        run.clear()

    for sp in spans:
        if sp["id"] in keep_ids and sp["text"].strip():
            flush()
            body.append(f"[{sp['id']} \u00b7 {sp['kind']}]\n{sp['text']}")
            tokens_after += sp["token_est"]
        elif sp["id"] in keep_ids:
            continue
        else:
            run.append(sp)
    flush()

    text = f"{highlight}\n{'=' * 40}\n" + "\n\n".join(body)
    return {
        "kept_ids": sorted(keep_ids, key=lambda i: int(i[1:])),
        "dropped_ids": dropped_ids,
        "tombstones": tombstones,
        "decisions": [
            {"id": s["id"], "decision": "keep" if s["id"] in keep_ids else "tombstone"}
            for s in spans
        ],
        "tokens_before": tokens_before,
        "tokens_after": tokens_after,
        "stats": {
            "spans": len(spans),
            "kept": len(keep_ids),
            "tombstone_runs": len(tombstones),
            "ratio": round(tokens_after / max(1, tokens_before), 3),
        },
        "text": text,
    }


def main() -> int:
    try:
        inp = json.load(open(sys.argv[1], encoding="utf-8"))
        out = compact(inp)
    except Exception as exc:  # malformed input fixture expects failure
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
