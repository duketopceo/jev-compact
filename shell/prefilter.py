"""Deterministic prefilter: decide obvious spans locally, send only the
borderline band to a scorer (plan: ~15% of spans reach the model).

Bands:
  keep       user constraints, unresolved errors, tail spans.
             Scores assigned here (load_bearing >= 0.8 pins in core).
  drop       superseded exact duplicates, empty spans. Scores 0/0.
             "Drop" means tombstone in the core, never silent deletion.
  borderline everything else -> scorer.

Also: exact-span dedupe and log collapse (repeated lines inside a span
fold to "line (xN)"; the collapsed text is what gets scored and sent to
the core, so the token saving is real, and meta records the fold and the
pre-collapse original for verbatim receipt storage).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

try:
    from .spans import Span, est_tokens
except ImportError:  # pragma: no cover
    from spans import Span, est_tokens

TAIL_KEEP = 4

_CONSTRAINT = re.compile(
    r"(?i)\b(never|always|must|do not|don't|constraint|decided|require[sd]?|"
    r"only use|no longer|ruled out|exactly|remember)\b"
)
_ERROR = re.compile(
    r"(?i)\b(error|exception|traceback|failed|failure|panic|fatal)\b"
)
_RESOLVED = re.compile(
    r"(?i)\b(fixed|resolved|all green|tests? pass|passing now|root cause)\b"
)
# Necessary substring triggers: a regex cannot match without one of these.
# Checking C-speed substring containment first avoids scanning every span's
# full text with three case-insensitive regexes.
_CONSTRAINT_TRIGGERS = (
    "never", "always", "must", "do not", "don't", "constraint", "decided",
    "require", "only use", "no longer", "ruled out", "exactly", "remember",
)
_ERROR_TRIGGERS = (
    "error", "exception", "traceback", "failed", "failure", "panic", "fatal",
)
_RESOLVED_TRIGGERS = (
    "fixed", "resolved", "all green", "pass", "root cause",
)


@dataclass
class PrefilterResult:
    spans: list[Span]  # all spans, in order, decided ones scored
    borderline: list[Span]
    bands: dict[str, str] = field(default_factory=dict)   # span_id -> band
    reasons: dict[str, str] = field(default_factory=dict)  # span_id -> why

    def stats(self) -> dict:
        counts = {"keep": 0, "drop": 0, "borderline": 0}
        for band in self.bands.values():
            counts[band] += 1
        total = max(1, len(self.spans))
        return {**counts, "total": len(self.spans),
                "borderline_share": round(counts["borderline"] / total, 4)}


def collapse_log_lines(text: str) -> tuple[str, int]:
    """Fold repeated lines (any position) into first occurrence + (xN).
    Returns (collapsed_text, lines_removed). Only folds when a line
    repeats at least 3 times, so ordinary prose is untouched."""
    lines = text.splitlines()
    if len(lines) < 4:
        return text, 0
    counts: dict[str, int] = {}
    for line in lines:
        stripped = line.strip()
        if stripped:
            counts[stripped] = counts.get(stripped, 0) + 1
    repeated = {line for line, n in counts.items() if n >= 3}
    if not repeated:
        return text, 0
    out: list[str] = []
    seen: set[str] = set()
    removed = 0
    for line in lines:
        stripped = line.strip()
        if stripped in repeated:
            if stripped in seen:
                removed += 1
                continue
            seen.add(stripped)
            out.append(f"{line} (x{counts[stripped]})")
        else:
            out.append(line)
    return "\n".join(out), removed


def prefilter(spans: list[Span], tail_keep: int = TAIL_KEEP) -> PrefilterResult:
    bands: dict[str, str] = {}
    reasons: dict[str, str] = {}
    tail_ids = {s.id for s in spans[-tail_keep:]} if tail_keep else set()

    # Log collapse first: it changes text, hash and token estimate.
    for span in spans:
        collapsed, removed = collapse_log_lines(span.text)
        if removed:
            span.meta["log_lines_collapsed"] = removed
            span.meta["original_text"] = span.text
            span.text = collapsed
            span.token_est = est_tokens(collapsed)

    # Exact dedupe: keep the latest occurrence for tool/assistant spans
    # (freshest state wins), the earliest for user turns (the original
    # instruction is the record). Others are superseded drops.
    by_hash: dict[str, list[Span]] = {}
    for span in spans:
        if span.text.strip():
            by_hash.setdefault(span.hash, []).append(span)
    for group in by_hash.values():
        if len(group) < 2:
            continue
        keeper = group[0] if group[0].kind == "user_turn" else group[-1]
        for span in group:
            if span is keeper or span.id in tail_ids:
                continue
            bands[span.id] = "drop"
            reasons[span.id] = f"exact duplicate superseded by {keeper.id}"
            span.superseded_by = keeper.id
            span.relevance, span.load_bearing = 0.0, 0.0

    # Unresolved errors: an error span with no resolution marker after it.
    last_resolved_idx = -1
    lowered: list[str] = [span.text.lower() for span in spans]
    for i, span in enumerate(spans):
        low = lowered[i]
        if (any(t in low for t in _RESOLVED_TRIGGERS)
                and _RESOLVED.search(span.text)):
            last_resolved_idx = i

    borderline: list[Span] = []
    for i, span in enumerate(spans):
        if span.id in bands:
            continue
        if not span.text.strip():
            bands[span.id] = "drop"
            reasons[span.id] = "empty span"
            span.relevance, span.load_bearing = 0.0, 0.0
        elif span.id in tail_ids:
            bands[span.id] = "keep"
            reasons[span.id] = "tail"
            span.relevance, span.load_bearing = 1.0, 0.5
        elif (span.kind == "user_turn"
              and any(t in lowered[i] for t in _CONSTRAINT_TRIGGERS)
              and _CONSTRAINT.search(span.text)):
            bands[span.id] = "keep"
            reasons[span.id] = "user constraint (pin, demotable by pin budget)"
            span.relevance, span.load_bearing = 0.9, 0.95
            span.meta["pin_source"] = "prefilter_constraint"
        elif (any(t in lowered[i] for t in _ERROR_TRIGGERS)
              and _ERROR.search(span.text) and i > last_resolved_idx):
            bands[span.id] = "keep"
            reasons[span.id] = "unresolved error"
            span.relevance, span.load_bearing = 0.9, 0.85
            span.meta["pin_source"] = "prefilter_error"
        else:
            bands[span.id] = "borderline"
            reasons[span.id] = "borderline band -> scorer"
            borderline.append(span)

    return PrefilterResult(spans=spans, borderline=borderline,
                           bands=bands, reasons=reasons)
