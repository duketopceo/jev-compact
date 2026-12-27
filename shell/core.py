"""Pure-Python compact core, parity-matched to blood/compact-core.

Used when the Blood binary is not present (source checkout, tests) and by
the packaged CLI as a deterministic fallback. The Blood binary remains the
preferred core when it is built and executable.
"""
from __future__ import annotations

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

    body: list[str] = []
    tombstones: list[dict] = []
    dropped_ids: list[str] = []
    run: list[dict] = []
    tokens_after = header_tokens

    def flush() -> None:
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
