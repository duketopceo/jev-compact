"""Pin budget: cap never-drop tokens as a share of budget.

Real-transcript finding 2026-12-26: 387 pinned spans held 629k of
1.19M tokens, so output stuck at ~54% at any budget. Pins are now
demotable: when pinned tokens exceed pin_share of budget (minus tail,
which the core keeps unconditionally), lowest-relevance pins demote
to load 0.79 and compete in the knapsack. Demoted spans are still
tombstoned-with-restore, never silently dropped.
"""
from __future__ import annotations

try:
    from .spans import Span
except ImportError:  # pragma: no cover
    from spans import Span

PIN_LOAD = 0.8
DEMOTED_LOAD = 0.79
DEFAULT_PIN_SHARE = 0.60


def enforce_pin_budget(spans: list[Span], budget_tokens: int,
                       tail_keep: int = 4,
                       pin_share: float = DEFAULT_PIN_SHARE) -> dict:
    head = spans[:-tail_keep] if tail_keep else list(spans)
    tail_tokens = sum(s.token_est for s in spans[len(head):])
    cap = max(0, int(pin_share * budget_tokens) - tail_tokens)
    pins = [s for s in head
            if (s.load_bearing or 0) >= PIN_LOAD and s.text.strip()]
    pin_tokens_before = sum(s.token_est for s in pins)
    pin_tokens = pin_tokens_before
    demoted: list[Span] = []
    if pin_tokens > cap:
        for s in sorted(pins, key=lambda s: (s.relevance or 0,
                                             -s.token_est, s.position)):
            if pin_tokens <= cap:
                break
            s.meta["pin_demoted_from"] = s.load_bearing
            s.load_bearing = DEMOTED_LOAD
            pin_tokens -= s.token_est
            demoted.append(s)
    by_source: dict[str, dict] = {}
    for s in pins:
        src = s.meta.get("pin_source", "unknown")
        entry = by_source.setdefault(
            src, {"pins": 0, "pin_tokens": 0, "demoted": 0,
                  "demoted_tokens": 0})
        entry["pins"] += 1
        entry["pin_tokens"] += s.token_est
    for s in demoted:
        src = s.meta.get("pin_source", "unknown")
        by_source[src]["demoted"] += 1
        by_source[src]["demoted_tokens"] += s.token_est
    return {
        "pin_share": pin_share,
        "pin_cap_tokens": cap,
        "tail_tokens": tail_tokens,
        "pin_tokens_before": pin_tokens_before,
        "pin_tokens_after": pin_tokens,
        "pin_count": len(pins),
        "demoted_count": len(demoted),
        "demoted_tokens": sum(s.token_est for s in demoted),
        "demoted_ids": [s.id for s in demoted],
        "by_source": by_source,
    }
