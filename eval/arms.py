"""Compaction arms at matched budgets.

jev: full pipeline (prefilter -> optional BM25 narrowing -> heuristic
scorer -> Blood compact-core), tombstoned spans stored for restore.
Baselines operate on the same span set with the same budget_tokens:
  truncation     keep earliest spans until budget
  sliding_window keep latest spans until budget
  extractive     BM25-to-highlight greedy by score density, verbatim,
                 no tombstones/restore (RECOMP/CPC shape)
  oracle         needle spans first, then latest (upper bound)
Summarization arm: pending live model, not faked offline.
"""
from __future__ import annotations

import copy
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shell.bm25 import BM25, narrow, tokenize  # noqa: E402
from shell.cache import ScoreCache, prescore  # noqa: E402
from shell.pins import enforce_pin_budget  # noqa: E402
from shell.pipeline import _run_core  # noqa: E402
from shell.prefilter import prefilter  # noqa: E402
from shell.redaction import gate_span, redact  # noqa: E402
from shell.scorer import HeuristicScorer  # noqa: E402
from shell.spans import Span, est_tokens  # noqa: E402
from shell.split import split_giant_spans  # noqa: E402

CORE = (os.environ.get("KEEP_RECEIPTS_CORE") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "blood", "compact-core"))


def to_spans(raw: list[dict]) -> list[Span]:
    return [Span(id=s["id"], kind=s["kind"], text=s["text"], position=i)
            for i, s in enumerate(raw)]


def run_core(spans: list[Span], budget: int, highlight: str,
             tail_keep: int = 4, *, require_core: bool = False) -> dict:
    payload = {"budget_tokens": budget, "tail_keep": tail_keep,
               "highlight_text": highlight,
               "spans": [s.to_core_dict() for s in spans]}
    out, engine, fb = _run_core(payload, CORE, require_core=require_core)
    out = dict(out)
    out["core_engine"] = engine
    out["core_fallback_reason"] = fb
    return out


def _summarize_redaction(spans: list[Span]) -> dict[str, int]:
    counts = {
        "spans_flagged": 0,
        "known_secret": 0,
        "secret_assignment": 0,
        "high_entropy": 0,
        "other": 0,
    }
    for sp in spans:
        res = redact(sp.text)
        if res.sensitivity != "none":
            counts["spans_flagged"] += 1
        for finding in res.findings:
            kind = (
                str(finding.get("kind", "")) if isinstance(finding, dict) else str(finding)
            ).lower()
            if "entropy" in kind:
                counts["high_entropy"] += 1
            elif "assign" in kind:
                counts["secret_assignment"] += 1
            elif kind:
                counts["known_secret"] += 1
            else:
                counts["other"] += 1
    return counts


def jev_arm(raw: list[dict], highlight: str, budget_ratio: float,
            narrow_share: float | None = None,
            cache: ScoreCache | None = None,
            budget_tokens: int | None = None,
            scorer=None,
            *, require_core: bool = False) -> dict:
    active_scorer = scorer or HeuristicScorer()
    spans = split_giant_spans(to_spans(copy.deepcopy(raw)))
    tokens_before = sum(s.token_est for s in spans)
    pre = prefilter(spans)
    narrow_stats = None
    to_score = pre.borderline
    if narrow_share is not None:
        narrowed = narrow(pre.borderline, highlight, target_share=narrow_share)
        to_score = narrowed.to_scorer
        narrow_stats = narrowed.stats(len(spans))
    gated = [gate_span(s) for s in to_score]
    local_ids = {s.id for s, g in zip(to_score, gated) if g.sensitivity != "none"}
    remote_spans = [s for s in to_score if s.id not in local_ids]
    local_spans = [s for s in to_score if s.id in local_ids]
    active_cache = cache or ScoreCache()
    score_stats = prescore(remote_spans, highlight, active_scorer, active_cache)
    if local_spans:
        h_scores = HeuristicScorer().score(local_spans, highlight).scores
        for s in local_spans:
            s.relevance, s.load_bearing = h_scores[s.id]
    budget = budget_tokens or max(1, int(tokens_before * budget_ratio))
    pins = enforce_pin_budget(spans, budget)
    out = run_core(spans, budget, highlight, require_core=require_core)
    out["text"] = redact(out["text"]).text
    for t in out.get("tombstones", []):
        t["receipt"] = redact(t["receipt"]).text
    decisions = {d["id"]: d["decision"] for d in out["decisions"]}
    return {
        "arm": "jev" if narrow_share is None else "jev_narrowed",
        "backend": score_stats["backend"],
        "core_engine": out.get("core_engine"),
        "core_fallback_reason": out.get("core_fallback_reason"),
        "text": out["text"],
        "kept_ids": set(out["kept_ids"]),
        "tombstoned_ids": set(out["dropped_ids"]),
        "receipts": [t["receipt"] for t in out["tombstones"]],
        "tokens_before": out["tokens_before"],
        "tokens_after": out["tokens_after"],
        "budget_tokens": budget,
        "spans": spans,  # scored, for error separation
        "bands": pre.bands,
        "narrowing": narrow_stats,
        "prefilter": pre.stats(),
        "redaction_findings": _summarize_redaction(to_score),
        "decisions": decisions,
        "pins": pins,
        "budget_overshoot_tokens": max(0, out["tokens_after"] - budget),
    }


def _render(spans: list[Span], kept: set[str], highlight: str) -> str:
    body = [f"[{s.id} · {s.kind}]\n{s.text}" for s in spans
            if s.id in kept and s.text.strip()]
    return f"{highlight}\n{'=' * 40}\n" + "\n\n".join(body)


def _baseline(raw, highlight, budget_ratio, kept, arm):
    spans = to_spans(copy.deepcopy(raw))
    tokens_before = sum(s.token_est for s in spans)
    budget = max(1, int(tokens_before * budget_ratio))
    tokens_after = est_tokens(highlight) + sum(
        s.token_est for s in spans if s.id in kept and s.text.strip())
    return {"arm": arm, "text": _render(spans, kept, highlight),
            "kept_ids": kept, "tombstoned_ids": set(), "receipts": [],
            "tokens_before": tokens_before, "tokens_after": tokens_after,
            "budget_tokens": budget, "spans": spans, "bands": {},
            "narrowing": None, "prefilter": None,
            "decisions": {s.id: ("keep" if s.id in kept else "tombstone")
                          for s in spans}}


def truncation_arm(raw, highlight, budget_ratio):
    spans = to_spans(raw)
    budget = max(1, int(sum(s.token_est for s in spans) * budget_ratio))
    kept, used = set(), est_tokens(highlight)
    for s in spans:
        if used + s.token_est <= budget:
            kept.add(s.id)
            used += s.token_est
    return _baseline(raw, highlight, budget_ratio, kept, "truncation")


def sliding_window_arm(raw, highlight, budget_ratio):
    spans = to_spans(raw)
    budget = max(1, int(sum(s.token_est for s in spans) * budget_ratio))
    kept, used = set(), est_tokens(highlight)
    for s in reversed(spans):
        if used + s.token_est <= budget:
            kept.add(s.id)
            used += s.token_est
    return _baseline(raw, highlight, budget_ratio, kept, "sliding_window")


def extractive_arm(raw, highlight, budget_ratio):
    spans = to_spans(raw)
    budget = max(1, int(sum(s.token_est for s in spans) * budget_ratio))
    docs = [tokenize(s.text) for s in spans]
    bm25 = BM25(docs)
    query = tokenize(highlight)
    scored = [(bm25.score(query, i) / max(1, spans[i].token_est), i)
              for i in range(len(spans))]
    kept, used = set(), est_tokens(highlight)
    # Always keep tail 4, matching jev's tail-keep fairness.
    for s in spans[-4:]:
        kept.add(s.id)
        used += s.token_est
    for _density, i in sorted(scored, reverse=True):
        s = spans[i]
        if s.id in kept:
            continue
        if used + s.token_est <= budget:
            kept.add(s.id)
            used += s.token_est
    return _baseline(raw, highlight, budget_ratio, kept, "extractive")


def oracle_arm(raw, highlight, budget_ratio, needle_span_ids: set[str]):
    spans = to_spans(raw)
    budget = max(1, int(sum(s.token_est for s in spans) * budget_ratio))
    kept, used = set(), est_tokens(highlight)
    for s in spans:
        if s.id in needle_span_ids:
            kept.add(s.id)
            used += s.token_est
    for s in reversed(spans):
        if s.id not in kept and used + s.token_est <= budget:
            kept.add(s.id)
            used += s.token_est
    return _baseline(raw, highlight, budget_ratio, kept, "oracle")
