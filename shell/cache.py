"""Span-hash score cache + incremental pre-scoring.

Cache key = content hash + highlight version. A span scored under one
highlight is not reused under another (relevance decays as work moves);
load-bearing would survive, but splitting the axes complicates
invalidation for little gain at this slice.

Store is a single JSON file, written atomically (tmp + rename). This is
what makes warm compaction cheap: as spans arrive they are pre-scored
once, and compaction itself is mostly cache hits.
"""
from __future__ import annotations

import hashlib
import json
import os

try:
    from .spans import Span
except ImportError:  # pragma: no cover
    from spans import Span


def highlight_version(highlight_text: str) -> str:
    """Version stamp for a highlight: short hash of its exact text."""
    return hashlib.sha256(highlight_text.encode("utf-8")).hexdigest()[:16]


class ScoreCache:
    def __init__(self, path: str | None = None):
        self.path = path
        self._store: dict[str, dict] = {}
        self.hits = 0
        self.misses = 0
        if path and os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                self._store = data.get("entries", {})

    @staticmethod
    def key(span: Span, hl_version: str) -> str:
        return f"{span.hash}:{hl_version}"

    def get(self, span: Span, hl_version: str) -> tuple[float, float] | None:
        entry = self._store.get(self.key(span, hl_version))
        if entry is None:
            self.misses += 1
            return None
        self.hits += 1
        return (float(entry["relevance"]), float(entry["load_bearing"]))

    def put(self, span: Span, hl_version: str,
            relevance: float, load_bearing: float, backend: str = "") -> None:
        self._store[self.key(span, hl_version)] = {
            "relevance": relevance,
            "load_bearing": load_bearing,
            "backend": backend,
            "span_id": span.id,
        }

    def stats(self) -> dict:
        total = self.hits + self.misses
        return {
            "hits": self.hits,
            "misses": self.misses,
            "hit_rate": round(self.hits / total, 4) if total else 0.0,
            "entries": len(self._store),
        }

    def save(self) -> None:
        if not self.path:
            return
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"entries": self._store}, fh, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)


def prescore(spans: list[Span], highlight_text: str, scorer,
             cache: ScoreCache, hl_version: str | None = None) -> dict:
    """Incremental pre-scoring: serve cached scores, send only misses to
    the scorer (which batches them), store fresh scores. Mutates spans
    to carry relevance/load_bearing. Returns run stats."""
    hl_version = hl_version or highlight_version(highlight_text)
    misses: list[Span] = []
    for span in spans:
        cached = cache.get(span, hl_version)
        if cached is None:
            misses.append(span)
        else:
            span.relevance, span.load_bearing = cached
    backend = "cache"
    if misses:
        result = scorer.score(misses, highlight_text, hl_version)
        backend = result.backend
        for span in misses:
            rel, load = result.scores[span.id]
            span.relevance, span.load_bearing = rel, load
            cache.put(span, hl_version, rel, load, backend)
        cache.save()
    return {
        "spans": len(spans),
        "cache_hits": len(spans) - len(misses),
        "scored_fresh": len(misses),
        "backend": backend,
        "highlight_version": hl_version,
        "flags": result.flags if misses else [],
        "batch_stats": result.batch_stats if misses else {},
        "usage": result.usage if misses else {},
        "attempts": result.attempts if misses else [],
        "model_scores": ({sid: result.scores[sid] for sid in
                          (s.id for s in misses)} if misses else {}),
    }
