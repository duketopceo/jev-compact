"""jev-compact Python security shell (slice 2, track A).

Python owns keys, network, redaction and scoring; the Blood compact-core
owns deterministic retention and never sees a key. Stdlib only.
"""
from .bm25 import BM25, narrow
from .cache import ScoreCache, highlight_version, prescore
from .prefilter import prefilter
from .redaction import gate_span, redact
from .scorer import (
    FALLBACK_MODEL,
    PRIMARY_MODEL,
    FallbackScorer,
    HeuristicScorer,
    OpenRouterDecisionsScorer,
    build_request,
    default_scorer,
    parse_response,
)
from .spans import Span, est_tokens

__all__ = [
    "PRIMARY_MODEL", "FALLBACK_MODEL", "Span", "est_tokens",
    "ScoreCache", "highlight_version", "prescore", "prefilter",
    "redact", "gate_span", "build_request", "parse_response",
    "HeuristicScorer", "OpenRouterDecisionsScorer", "FallbackScorer",
    "default_scorer", "BM25", "narrow",
]
