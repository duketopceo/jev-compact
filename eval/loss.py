"""Loss test: exact needle recall per arm/budget/class, successive
compactions, QA split, error separation. Writes eval/results/loss.json
with per-instance losses (every lost needle named)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from arms import (extractive_arm, jev_arm, oracle_arm, sliding_window_arm,  # noqa: E402
                  truncation_arm)
from corpus import make_instance  # noqa: E402
from mcp_restore.store import TombstoneStore  # noqa: E402

BUDGETS = [0.50, 0.25, 0.10, 0.05]
SEEDS = list(range(20261226, 20261226 + 12))


def score_instance(inst, result: dict, store: TombstoneStore | None,
                   span_to_tombstone: dict[str, str]) -> dict:
    """Exact-match scoring. A needle counts retained iff its exact
    string is in the rendered text. Restore-only: absent from text but
    restorable verbatim from the store. Preview-answerable: exact in
    text or in a tombstone receipt preview."""
    text = result["text"]
    receipts = "\n".join(result["receipts"])
    per_class: dict[str, Counter] = defaultdict(Counter)
    losses = []
    qa = Counter()
    for nd in inst.needles:
        in_text = nd.exact in text
        in_preview = nd.exact in receipts
        restored = False
        if not in_text and store is not None:
            tids = span_to_tombstone.get(nd.span_id + "#parts") or (
                [span_to_tombstone[nd.span_id]]
                if nd.span_id in span_to_tombstone else [])
            if tids:
                out = store.restore(tids, max_tokens=100000)
                restored = nd.exact in json.dumps(out)
        retained = in_text
        recoverable = in_text or restored
        c = per_class[nd.cls]
        c["total"] += 1
        c["retained"] += int(retained)
        c["recoverable"] += int(recoverable)
        if nd.relevant:
            c["relevant_total"] += 1
            c["relevant_retained"] += int(retained)
        else:
            c["delayed_total"] += 1
            c["delayed_retained"] += int(retained)
            c["delayed_recoverable"] += int(recoverable)
        if nd.cls == "superseded":
            old_present = bool(nd.superseded_exact
                               and nd.superseded_exact in text)
            c["newest_wins"] += int(in_text and not old_present)
            c["old_also_present"] += int(old_present)
        if in_text or in_preview:
            qa["preview_answerable"] += 1
        elif restored:
            qa["restore_only"] += 1
        else:
            qa["lost"] += 1
        if not recoverable:
            losses.append({"needle": nd.needle_id, "class": nd.cls,
                           "span": nd.span_id, "depth": round(nd.depth, 3),
                           "relevant": nd.relevant, "exact": nd.exact})
    fake_present = sum(1 for f in inst.fake_needles if f in text)
    total = len(inst.needles)
    retained = sum(c["retained"] for c in per_class.values())
    recoverable = sum(c["recoverable"] for c in per_class.values())
    return {
        "total": total, "retained": retained, "recoverable": recoverable,
        "recall": round(retained / total, 4),
        "recoverable_recall": round(recoverable / total, 4),
        "per_class": {k: dict(v) for k, v in sorted(per_class.items())},
        "qa": dict(qa), "fake_present": fake_present,
        "losses": losses,
        "tokens_before": result["tokens_before"],
        "tokens_after": result["tokens_after"],
        "ratio": round(result["tokens_after"]
                       / max(1, result["tokens_before"]), 4),
    }


def store_tombstoned(result: dict, tmpdir: str) -> tuple[TombstoneStore, dict]:
    store = TombstoneStore(os.path.join(tmpdir, "store.db"),
                           project="eval", allow_write=True)
    by_id = {s.id: s for s in result["spans"]}
    sids = [sid for sid in result["tombstoned_ids"] if by_id[sid].text.strip()]
    sens = {"none": "internal", "redacted": "sensitive", "secret": "secret"}
    # Map pre-split parent ids too: needle span_ids predate splitting.
    parent_of = {s.id: s.meta.get("parent_id") for s in result["spans"]}
    receipts = store.store_many([
        dict(verbatim=by_id[sid].text, summary=by_id[sid].text[:120],
             kind=by_id[sid].kind, session_id="eval",
             sensitivity=sens.get(by_id[sid].sensitivity, "internal"))
        for sid in sids])
    mapping = {sid: r["id"] for sid, r in zip(sids, receipts)}
    for sid, tid in list(mapping.items()):
        parent = parent_of.get(sid)
        if parent:
            mapping.setdefault(parent, tid)
            mapping.setdefault(parent + "#parts", []).append(tid)
    return store, mapping


def error_separation(inst, result: dict) -> dict:
    """For jev arms: classify each non-retained needle span.
    scorer: composite below the minimum kept head composite, or load
    never pinned. knapsack: composite at/above kept minimum but budget
    excluded it. restore: tombstoned but not restorable (checked in
    score_instance recoverable; here counted via tombstone presence)."""
    spans = {s.id: s for s in result["spans"]}
    for s in result["spans"]:
        if s.meta.get("parent_id"):
            spans.setdefault(s.meta["parent_id"], s)
    kept = result["kept_ids"]
    head_kept = [s for s in result["spans"]
                 if s.id in kept and s.relevance is not None]
    composites = sorted(0.65 * s.relevance + 0.35 * s.load_bearing
                        for s in head_kept if s.load_bearing < 0.8)
    min_kept = composites[0] if composites else 1.0
    counts = Counter()
    detail = []
    for nd in inst.needles:
        if nd.span_id in kept:
            counts["retained"] += 1
            continue
        s = spans[nd.span_id]
        comp = 0.65 * (s.relevance or 0) + 0.35 * (s.load_bearing or 0)
        band = result["bands"].get(nd.span_id, "?")
        if comp >= min_kept:
            cause = "knapsack"
        else:
            cause = "scorer"
        counts[cause] += 1
        detail.append({"needle": nd.needle_id, "class": nd.cls,
                       "cause": cause, "band": band,
                       "relevance": s.relevance,
                       "load_bearing": s.load_bearing,
                       "composite": round(comp, 4),
                       "min_kept_composite": round(min_kept, 4),
                       "narrowed_local": bool(s.meta.get("narrowed_local")),
                       "bm25_norm": s.meta.get("bm25_norm")})
    return {"counts": dict(counts), "min_kept_composite": round(min_kept, 4),
            "detail": detail}


def successive(inst, budget_ratio: float, rounds_list=(1, 2, 5),
               narrow_share=None, scorer=None) -> dict:
    """Successive compactions the way harnesses actually hit them:
    absolute budget fixed (25% of original), new filler content arrives
    between rounds, compacted output (kept verbatim + receipt spans) is
    re-compacted against the new content. Recall after 1/2/5 rounds.
    Restore store is round-1 only; later rounds recoverable = retained
    + receipt-preview, the honest decay measure."""
    import random as _random
    from corpus import TOPICS, _FILLER
    rng = _random.Random(inst.seed + 999)
    raw = [dict(s) for s in inst.spans]
    tokens0 = sum(max(1, len(s["text"]) // 4) for s in raw)
    budget = max(1, int(tokens0 * budget_ratio))
    out = {}
    for rnd in range(1, max(rounds_list) + 1):
        result = jev_arm(raw, inst.highlight, budget_ratio,
                         narrow_share=narrow_share, budget_tokens=budget,
                         scorer=scorer)
        if rnd in rounds_list:
            if rnd == 1:
                with tempfile.TemporaryDirectory() as td:
                    store, mapping = store_tombstoned(result, td)
                    scored = score_instance(inst, result, store, mapping)
                    store.close()
            else:
                scored = score_instance(inst, result, None, {})
            if result.get("backend"):
                scored["backend"] = result["backend"]
            out[str(rnd)] = scored
        # Next round raw: kept verbatim + receipt spans + new filler
        # (~50% of original tokens) appended before tail.
        next_raw = []
        receipt_iter = iter(result["receipts"])
        prev_tomb = False
        for s in result["spans"]:
            if s.id in result["kept_ids"]:
                if s.text.strip():
                    next_raw.append({"id": s.id, "kind": s.kind,
                                     "text": s.text})
                prev_tomb = False
            else:
                if not prev_tomb:
                    try:
                        receipt = next(receipt_iter)
                    except StopIteration:
                        receipt = "[[tombstoned]]"
                    next_raw.append({"id": s.id, "kind": "other",
                                     "text": receipt})
                prev_tomb = True
        new_tokens = 0
        i = 0
        while new_tokens < tokens0 // 2:
            i += 1
            topic = rng.choice(TOPICS)
            text = (f"Working on {topic}, later step {rnd}-{i}. "
                    + _FILLER.format(topic=topic) * rng.randint(3, 8))
            next_raw.append({"id": f"x{rnd}_{i}", "kind": "assistant_text",
                             "text": text})
            new_tokens += max(1, len(text) // 4)
        next_raw.append({"id": "tail1", "kind": "user_turn",
                         "text": "Focus now on fixing the parser tokeniser "
                                 "error in src/parse.py."})
        next_raw.append({"id": "tail2", "kind": "assistant_text",
                         "text": "Continuing the parser tokeniser fix."})
        next_raw.append({"id": "tail3", "kind": "tool",
                         "text": "running parser tests"})
        next_raw.append({"id": "tail4", "kind": "user_turn",
                         "text": "keep going"})
        for i, s in enumerate(next_raw):
            s["id"] = f"s{i}"
        raw = next_raw
    return out


def run_loss(*, scorer=None, scorer_mode: str = "heuristic",
             model_label: str = "heuristic",
             seeds: list[int] | None = None,
             budgets: list[float] | None = None,
             out_path: str | None = None) -> dict:
    active_seeds = list(SEEDS if seeds is None else seeds)
    active_budgets = list(BUDGETS if budgets is None else budgets)
    instances = [make_instance(seed) for seed in active_seeds]
    report: dict = {
        "synthetic": True,
        "scorer_mode": scorer_mode,
        "scorer_model": model_label,
        "seeds": active_seeds,
        "budgets": active_budgets,
        "needles_per_instance": len(instances[0].needles),
        "spans_per_instance": len(instances[0].spans),
        "summarization_arm": "pending live model, not faked offline",
        "arms": {},
        "successive_jev_25pct": {},
        "narrowing": {},
        "redaction_breakdown": {},
    }
    arm_fns = {
        "jev": lambda inst, b: jev_arm(inst.spans, inst.highlight, b, scorer=scorer),
        "jev_narrowed": lambda inst, b: jev_arm(
            inst.spans, inst.highlight, b, narrow_share=0.15, scorer=scorer),
        "truncation": lambda inst, b: truncation_arm(
            inst.spans, inst.highlight, b),
        "sliding_window": lambda inst, b: sliding_window_arm(
            inst.spans, inst.highlight, b),
        "extractive": lambda inst, b: extractive_arm(
            inst.spans, inst.highlight, b),
        "oracle": lambda inst, b: oracle_arm(
            inst.spans, inst.highlight, b,
            {n.span_id for n in inst.needles}),
    }
    redaction_agg: Counter = Counter()
    for arm_name, fn in arm_fns.items():
        report["arms"][arm_name] = {}
        for budget in active_budgets:
            agg_class: dict[str, Counter] = defaultdict(Counter)
            agg = Counter()
            per_instance = []
            err_counts = Counter()
            narrow_shares = []
            backends: Counter = Counter()
            for inst in instances:
                result = fn(inst, budget)
                if result.get("backend"):
                    backends[result["backend"]] += 1
                if arm_name == "jev_narrowed" and str(budget) == "0.25":
                    redaction_agg.update(result.get("redaction_findings") or {})
                if result.get("narrowing"):
                    narrow_shares.append(
                        result["narrowing"]["scorer_share_of_all"])
                if arm_name.startswith("jev"):
                    with tempfile.TemporaryDirectory() as td:
                        store, mapping = store_tombstoned(result, td)
                        scored = score_instance(inst, result, store, mapping)
                        store.close()
                    err = error_separation(inst, result)
                    err_counts.update(err["counts"])
                else:
                    scored = score_instance(inst, result, None, {})
                    err = None
                agg["total"] += scored["total"]
                agg["retained"] += scored["retained"]
                agg["recoverable"] += scored["recoverable"]
                agg["fake_present"] += scored["fake_present"]
                for cls, c in scored["per_class"].items():
                    agg_class[cls].update(c)
                per_instance.append({
                    "seed": inst.seed, "recall": scored["recall"],
                    "recoverable_recall": scored["recoverable_recall"],
                    "ratio": scored["ratio"], "qa": scored["qa"],
                    "losses": scored["losses"],
                    **({"error_detail": err["detail"]} if err else {}),
                })
            total = agg["total"]
            entry = {
                "recall": round(agg["retained"] / total, 4),
                "recoverable_recall": round(agg["recoverable"] / total, 4),
                "retained": agg["retained"], "total": total,
                "fake_present": agg["fake_present"],
                "per_class": {
                    cls: {**dict(c),
                          "recall": round(c["retained"] / c["total"], 4),
                          "recoverable_recall": round(
                              c["recoverable"] / c["total"], 4)}
                    for cls, c in sorted(agg_class.items())},
                "per_instance": per_instance,
            }
            if backends:
                entry["backends"] = dict(backends)
            if err_counts:
                entry["error_separation"] = dict(err_counts)
            if narrow_shares:
                entry["scorer_share_of_all_mean"] = round(
                    sum(narrow_shares) / len(narrow_shares), 4)
            report["arms"][arm_name][str(budget)] = entry
            print(f"{arm_name} @{budget}: recall {entry['recall']} "
                  f"recoverable {entry['recoverable_recall']} "
                  f"({agg['retained']}/{total})")

    for inst in instances:
        succ = successive(inst, 0.25, scorer=scorer)
        for rnd, scored in succ.items():
            slot = report["successive_jev_25pct"].setdefault(
                rnd, {"retained": 0, "total": 0, "per_instance": [], "backends": Counter()})
            slot["retained"] += scored["retained"]
            slot["total"] += scored["total"]
            if scored.get("backend"):
                slot["backends"][scored["backend"]] += 1
            slot["per_instance"].append(
                {"seed": inst.seed, "recall": scored["recall"],
                 "losses": scored["losses"]})
    for rnd, slot in report["successive_jev_25pct"].items():
        slot["recall"] = round(slot["retained"] / slot["total"], 4)
        if isinstance(slot.get("backends"), Counter):
            slot["backends"] = dict(slot["backends"])
        print(f"successive jev 25% round {rnd}: recall {slot['recall']}")

    if "0.25" in report["arms"]["jev"] and "0.25" in report["arms"]["jev_narrowed"]:
        base = report["arms"]["jev"]["0.25"]
        narr = report["arms"]["jev_narrowed"]["0.25"]
        report["narrowing"] = {
            "scorer_share_of_all_mean_25pct":
                narr.get("scorer_share_of_all_mean"),
            "recall_delta_25pct": round(narr["recall"] - base["recall"], 4),
            "recoverable_delta_25pct": round(
                narr["recoverable_recall"] - base["recoverable_recall"], 4),
        }
    report["redaction_breakdown"] = dict(redaction_agg)

    target = out_path or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "results", "loss.json"
    )
    parent = os.path.dirname(os.path.abspath(target))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(target, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=1)
    print(f"wrote {target}")
    return report


def main(argv: list[str] | None = None) -> int:
    import argparse
    from jev_compact.config import discover_openrouter_key
    from shell.scorer import HeuristicScorer, default_scorer, resolve_model, PRIMARY_MODEL

    ap = argparse.ArgumentParser(description="Run Keep Receipts loss evaluation.")
    ap.add_argument("--scorer", choices=["heuristic", "live"], default="heuristic")
    ap.add_argument("--model", default=None, help="model alias or OpenRouter id (with --scorer live)")
    ap.add_argument("--instances", type=int, default=len(SEEDS))
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    if args.scorer == "live":
        key, _source = discover_openrouter_key()
        if not key:
            print(
                "eval/loss.py: --scorer live requires OPENROUTER_API_KEY "
                "(env or ~/.config/keep-receipts/credentials.env)",
                file=sys.stderr,
            )
            return 2
        scorer = default_scorer(primary=args.model, api_key=key)
        model_label = resolve_model(args.model, PRIMARY_MODEL)
    else:
        scorer = HeuristicScorer()
        model_label = "heuristic"

    n = max(1, min(len(SEEDS), int(args.instances)))
    run_loss(
        scorer=scorer,
        scorer_mode=args.scorer,
        model_label=model_label,
        seeds=SEEDS[:n],
        out_path=args.out,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
