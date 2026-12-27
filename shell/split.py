"""Split giant spans before scoring/pinning.

Real spans run to 12k tokens (injected context blocks); one keyword
pinned the whole block. Splitting at ~512 tokens caps pin blast
radius, lets dedupe catch repeated blocks inside differing parents,
and makes the 150-token scorer excerpt representative.

Sub-span text is an exact slice of the parent (no stripping, no
overlap): concatenation of parts is byte-identical to the parent.
IDs renumber sequentially s0..sN (core/reference parse numeric
suffix); parent identity lives in meta.
"""
from __future__ import annotations

import copy
import re

try:
    from .spans import Span, est_tokens
except ImportError:  # pragma: no cover
    from spans import Span, est_tokens

MAX_SUBSPAN_TOKENS = 512
_CHARS_PER_TOKEN = 4


def _pieces(text: str, max_chars: int) -> list[tuple[int, int]]:
    """(start, end) slices, each <= ~max_chars, exact cover, no overlap."""
    bounds: list[tuple[int, int]] = []

    def pack(start: int, end: int, pattern: str | None) -> None:
        if end - start <= max_chars:
            if end > start:
                bounds.append((start, end))
            return
        if pattern is None:
            pos = start
            while pos < end:
                nxt = min(end, pos + max_chars)
                bounds.append((pos, nxt))
                pos = nxt
            return
        cuts = [start + m.end()
                for m in re.finditer(pattern, text[start:end])]
        cuts = [c for c in cuts if start < c < end]
        if not cuts:
            pack(start, end, None)
            return
        pos, last = start, start
        for cut in cuts + [end]:
            if cut - pos > max_chars and last > pos:
                pack(pos, last, _next_pattern(pattern))
                pos = last
            last = cut
        if pos < end:
            pack(pos, end, _next_pattern(pattern))

    def _next_pattern(pattern: str) -> str | None:
        order = [r"\n\s*\n", r"\n", r"[.!?]\s+"]
        i = order.index(pattern)
        return order[i + 1] if i + 1 < len(order) else None

    pack(0, len(text), r"\n\s*\n")
    merged: list[tuple[int, int]] = []
    for start, end in bounds:
        if merged and end - merged[-1][0] <= max_chars:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return merged


def split_giant_spans(spans: list[Span],
                      max_subspan_tokens: int = MAX_SUBSPAN_TOKENS
                      ) -> list[Span]:
    max_chars = max_subspan_tokens * _CHARS_PER_TOKEN
    out: list[Span] = []
    for span in spans:
        if span.token_est <= max_subspan_tokens or len(span.text) <= max_chars:
            span.meta.setdefault("parent_id", span.id)
            span.meta.setdefault("parent_position", span.position)
            out.append(span)
            continue
        pieces = _pieces(span.text, max_chars)
        if len(pieces) <= 1:
            span.meta.setdefault("parent_id", span.id)
            span.meta.setdefault("parent_position", span.position)
            out.append(span)
            continue
        for idx, (start, end) in enumerate(pieces):
            sub = Span(id="s0", kind=span.kind, text=span.text[start:end],
                       position=0, meta=dict(span.meta))
            sub.meta.update({
                "parent_id": span.id,
                "parent_position": span.position,
                "part_index": idx,
                "part_count": len(pieces),
                "char_start": start,
                "char_end": end,
                "parent_hash": span.hash,
            })
            out.append(sub)
    for i, span in enumerate(out):
        span.id = f"s{i}"
        span.position = i
    return out
