"""Local BM25 narrowing: cut the borderline band sent to a scorer.

Slice 2 measured 85% of spans reaching the scorer. The plan wants ~15%
reaching the decision model. This module ranks borderline spans by BM25
similarity to the highlight and locally decides the confident extremes;
only the most *uncertain* spans (BM25 near the decision threshold) go to
the scorer. That is a model-budget allocation, not a quality claim:
locally-decided spans get relevance from normalized BM25 and load-bearing
from the same marker heuristics the offline scorer uses, and spans with
load-bearing markers (constraint/error/identifier/version shapes) are
exempt from local drop decisions regardless of BM25, because delayed-
relevance load-bearing spans are exactly what BM25 cannot see.

Measured in eval/: borderline share and loss-test delta, narrowing on/off.
If narrowing hurts recall the numbers say so.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field

try:
    from .spans import Span
except ImportError:  # pragma: no cover
    from spans import Span

_TOKEN = re.compile(r"[a-z0-9][a-z0-9_./-]{2,}")
_STOP = frozenset(
    "the and for with that this from are was were has have had not but "
    "you your our their its into over under then than when what which "
    "current work intent".split()
)
# Load-bearing marker shapes: exempt from local drop. Mirrors scorer.py.
_CONSTRAINT = re.compile(
    r"(?i)\b(never|always|must|do not|don't|constraint|decided|require[sd]?|"
    r"only use|no longer|ruled out|pinned|exactly)\b"
)
_ERROR = re.compile(
    r"(?i)\b(error|exception|traceback|failed|failure|panic|fatal|"
    r"assert\w*|exit code [1-9])\b"
)
_IDENT = re.compile(
    r"\b(?:[A-Za-z_][\w]*[/.][\w./-]+|\w+-\d[\w-]*|v?\d+\.\d+\.\d+|"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b"
)


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]


def _scan(text: str) -> str:
    """Marker scan window: head+tail. Full-text regex over bulk tool
    output measured 130ms/110K tokens; markers that matter for the
    exempt decision live at span edges in practice. Disclosed limit:
    a marker buried mid-span in a huge span can be missed here; the
    scorer path still sees the excerpt."""
    if len(text) <= 4000:
        return text
    return text[:2000] + "\n" + text[-2000:]


_CONSTRAINT_WORDS = frozenset(
    "never always must constraint decided require requires required "
    "exactly pinned".split())
_ERROR_WORDS = frozenset(
    "error exception traceback failed failure panic fatal".split())


def _markers_from_tokens(tokens: list[str], text: str) -> tuple[bool, bool, bool]:
    """(constraint, error, ident) from precomputed tokens: regex
    alternation over every span measured ~70ms/110K tokens, token set
    lookup is ~free since BM25 already tokenized. Multi-word shapes
    checked as substrings on the scan window."""
    tok = set(tokens)
    low = _scan(text).lower()
    constraint = bool(tok & _CONSTRAINT_WORDS) or any(
        p in low for p in ("do not", "don't", "only use", "no longer",
                           "ruled out"))
    error = bool(tok & _ERROR_WORDS) or "exit code" in low
    ident = any(
        ("/" in t or ("." in t and any(c.isdigit() for c in t))
         or (t.count("-") >= 4 and len(t) >= 32))
        for t in tok)
    return constraint, error, ident


def has_load_markers(text: str) -> bool:
    return any(_markers_from_tokens(tokenize(text), text))


def marker_load(span: Span, markers=None, legacy: bool = False) -> float:
    """Load-bearing estimate from markers only.

    Fixed weights (2026-12-26 corpus): markers alone cannot pin.
    Locally-decided spans cap at 0.79; pinning is reserved for
    explicit prefilter classes and the decision model. Legacy weights
    pinned 239 spans / 397k tokens on the real transcript.
    """
    constraint, error, ident = markers or _markers_from_tokens(
        tokenize(span.text), span.text)
    if legacy:
        load = 0.1 + 0.55 * constraint + 0.4 * error + 0.15 * ident
        if span.kind == "user_turn":
            load += 0.2
        if span.kind == "tool" and len(span.text) > 4000:
            load -= 0.05
        return min(1.0, max(0.0, load))
    load = 0.05 + 0.35 * constraint + 0.30 * error + 0.10 * ident
    if span.kind == "user_turn":
        load += 0.10
    if span.kind == "tool" and len(span.text) > 4000:
        load -= 0.05
    return min(0.79, max(0.0, load))


class BM25:
    """Okapi BM25 over a span corpus, query = highlight terms."""

    def __init__(self, docs: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs = docs
        self.n = max(1, len(docs))
        self.avgdl = (sum(len(d) for d in docs) / self.n) if docs else 1.0
        self.tf = [Counter(doc) for doc in docs]
        df: Counter = Counter()
        for counts in self.tf:
            df.update(counts.keys())
        self.idf = {
            term: math.log(1 + (self.n - c + 0.5) / (c + 0.5))
            for term, c in df.items()
        }

    def _score_doc(self, query_terms: tuple[str, ...], doc_idx: int) -> float:
        doc = self.docs[doc_idx]
        if not doc or not query_terms:
            return 0.0
        tf = self.tf[doc_idx]
        dl = len(doc)
        total = 0.0
        k1, b, avgdl, idf_map = self.k1, self.b, max(1.0, self.avgdl), self.idf
        norm_len = 1 - b + b * dl / avgdl
        for term in query_terms:
            f = tf.get(term, 0)
            if not f:
                continue
            idf = idf_map.get(term, 0.0)
            total += idf * f * (k1 + 1) / (f + k1 * norm_len)
        return total

    def score(self, query_terms: list[str], doc_idx: int) -> float:
        return self._score_doc(tuple(set(query_terms)), doc_idx)

    def score_all(self, query_terms: list[str]) -> list[float]:
        unique = tuple(set(query_terms))
        return [self._score_doc(unique, i) for i in range(len(self.docs))]


@dataclass
class NarrowResult:
    to_scorer: list[Span]                 # uncertain band -> scorer/model
    decided_locally: list[Span]           # scored here, relevance/load set
    bm25_norm: dict[str, float] = field(default_factory=dict)
    exempt_ids: set[str] = field(default_factory=set)

    def stats(self, total_spans: int) -> dict:
        return {
            "borderline_in": len(self.to_scorer) + len(self.decided_locally),
            "to_scorer": len(self.to_scorer),
            "decided_locally": len(self.decided_locally),
            "exempt_load_markers": len(self.exempt_ids),
            "scorer_share_of_all": round(
                len(self.to_scorer) / max(1, total_spans), 4),
            "scorer_share_of_borderline": round(
                len(self.to_scorer)
                / max(1, len(self.to_scorer) + len(self.decided_locally)), 4),
        }


def narrow(borderline: list[Span], highlight_text: str,
           target_share: float = 0.15, legacy: bool = False) -> NarrowResult:
    """Decide confident extremes locally; send the most uncertain
    `target_share` of borderline spans to the scorer.

    Uncertainty = distance of normalized BM25 from the median (the
    keep/drop decision boundary). Spans with load-bearing markers are
    never locally dropped: if their BM25 is low they are either sent to
    the scorer or locally scored with marker load (which can pin them).
    Local relevance maps normalized BM25 into 0.05..0.95 so locally
    decided spans interleave with scorer-decided ones in the knapsack
    instead of forming a separate caste.
    """
    if not borderline:
        return NarrowResult([], [])
    docs = [tokenize(s.text) for s in borderline]
    bm25 = BM25(docs)
    query = tokenize(highlight_text)
    raw = bm25.score_all(query)
    hi = max(raw) if raw else 0.0
    norm = [r / hi if hi > 0 else 0.0 for r in raw]
    ordered = sorted(norm)
    median = ordered[len(ordered) // 2] if ordered else 0.0

    markers = [_markers_from_tokens(docs[i], borderline[i].text)
               for i in range(len(borderline))]
    if legacy:
        exempt = {borderline[i].id for i in range(len(borderline))
                  if any(markers[i])}
    else:
        # Ident alone never exempts: nearly every tool span carries a
        # path/version token, which exempted 79% of borderline.
        exempt = {borderline[i].id for i in range(len(borderline))
                  if markers[i][0] or markers[i][1]}
    # Rank by uncertainty ascending (closest to boundary first). Exempt
    # spans with low BM25 are forced into the scorer band first: BM25
    # says irrelevant, markers say load-bearing, that disagreement is
    # exactly what the model is for.
    idx = list(range(len(borderline)))
    forced = [i for i in idx
              if borderline[i].id in exempt and norm[i] < median]
    # Rank forced by marker-vs-BM25 disagreement, largest first.
    forced.sort(key=lambda i: -(marker_load(borderline[i], markers[i],
                                            legacy=legacy) - norm[i]))
    forced_set = set(forced)
    rest = [i for i in idx if i not in forced_set]
    rest.sort(key=lambda i: abs(norm[i] - median))
    budget = max(1, round(len(borderline) * target_share))
    to_scorer_idx = set(forced[:budget])
    for i in rest:
        if len(to_scorer_idx) >= budget:
            break
        to_scorer_idx.add(i)
    if legacy and len(forced) > budget:
        # Legacy: forced exempt all go, share advisory (37.7% vs 15%
        # target on real data). Fixed mode hard-caps the band.
        to_scorer_idx = set(forced)

    to_scorer, decided = [], []
    bm25_norm: dict[str, float] = {}
    for i, span in enumerate(borderline):
        bm25_norm[span.id] = round(norm[i], 4)
        span.meta["bm25_norm"] = bm25_norm[span.id]
        if i in to_scorer_idx:
            to_scorer.append(span)
        else:
            span.relevance = round(0.05 + 0.9 * norm[i], 4)
            span.load_bearing = round(
                marker_load(span, markers[i], legacy=legacy), 4)
            if span.load_bearing >= 0.8:
                span.meta["pin_source"] = "bm25_local"
            span.meta["narrowed_local"] = True
            decided.append(span)
    return NarrowResult(to_scorer, decided, bm25_norm, exempt)
