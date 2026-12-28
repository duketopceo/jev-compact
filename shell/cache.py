"""Span-hash score cache + incremental pre-scoring.

Cache key = content hash + highlight version + backend identity. A span
scored under one highlight or backend is not reused under another
(relevance decays as work moves, and heuristic scores never poison live
decision-model runs).

Store is a single JSON file, written atomically (unique tmp + os.replace)
with owner-only permissions (0600), automatic recovery from corrupted
files, and a bounded max-entry cap.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile

try:
    from .spans import Span
except ImportError:  # pragma: no cover
    from spans import Span

DEFAULT_MAX_ENTRIES = 50_000


def highlight_version(highlight_text: str) -> str:
    """Version stamp for a highlight: short hash of its exact text."""
    return hashlib.sha256(highlight_text.encode("utf-8")).hexdigest()[:16]


def _desired_backend(scorer) -> str:
    """Identify the primary backend a scorer intends to use for cache scoping."""
    explicit = getattr(scorer, "cache_key", None)
    if isinstance(explicit, str) and explicit:
        return explicit
    backends = getattr(scorer, "backends", None)
    if isinstance(backends, list) and backends:
        first_name = getattr(backends[0], "name", "")
        if isinstance(first_name, str) and first_name:
            return first_name
    name = getattr(scorer, "name", "")
    return name if isinstance(name, str) else ""


class ScoreCache:
    def __init__(self, path: str | None = None,
                 max_entries: int = DEFAULT_MAX_ENTRIES):
        self.path = path
        self.max_entries = max(1, int(max_entries))
        self._store: dict[str, dict] = {}
        self.hits = 0
        self.misses = 0
        self.corrupt_recovered = False
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    data = json.load(fh)
                if not isinstance(data, dict):
                    raise ValueError("cache root must be a JSON object")
                entries = data.get("entries", {})
                if not isinstance(entries, dict):
                    raise ValueError("cache entries must be a JSON object")
                cleaned: dict[str, dict] = {}
                for k, v in entries.items():
                    if (isinstance(k, str) and isinstance(v, dict)
                            and "relevance" in v and "load_bearing" in v):
                        cleaned[k] = v
                self._store = cleaned
            except (OSError, json.JSONDecodeError, ValueError, TypeError):
                self._store = {}
                self.corrupt_recovered = True

    @staticmethod
    def key(span: Span, hl_version: str, backend: str = "") -> str:
        if backend:
            return f"{span.hash}:{hl_version}:{backend}"
        return f"{span.hash}:{hl_version}"

    def get(self, span: Span, hl_version: str,
            backend: str = "") -> tuple[float, float] | None:
        entry = self._store.get(self.key(span, hl_version, backend))
        if entry is None:
            self.misses += 1
            return None
        try:
            rel = float(entry["relevance"])
            load = float(entry["load_bearing"])
        except (KeyError, TypeError, ValueError):
            self.misses += 1
            return None
        self.hits += 1
        return (rel, load)

    def put(self, span: Span, hl_version: str,
            relevance: float, load_bearing: float, backend: str = "") -> None:
        k = self.key(span, hl_version, backend)
        # Refresh insertion order on update so pruning evicts oldest entries.
        self._store.pop(k, None)
        self._store[k] = {
            "relevance": relevance,
            "load_bearing": load_bearing,
            "backend": backend,
            "span_id": span.id,
        }
        self._prune()

    def _prune(self) -> None:
        excess = len(self._store) - self.max_entries
        if excess <= 0:
            return
        for old_key in list(self._store.keys())[:excess]:
            self._store.pop(old_key, None)

    def stats(self) -> dict:
        total = self.hits + self.misses
        return {
            "hits": self.hits,
            "misses": self.misses,
            "hit_rate": round(self.hits / total, 4) if total else 0.0,
            "entries": len(self._store),
            "corrupt_recovered": self.corrupt_recovered,
        }

    def save(self) -> None:
        if not self.path:
            return
        self._prune()
        parent = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(parent, mode=0o700, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            dir=parent, prefix=".score-cache.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"entries": self._store}, fh, sort_keys=True)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def prescore(spans: list[Span], highlight_text: str, scorer,
             cache: ScoreCache, hl_version: str | None = None) -> dict:
    """Incremental pre-scoring: serve cached scores, send only misses to
    the scorer (which batches them), store fresh scores. Mutates spans
    to carry relevance/load_bearing. Returns run stats."""
    hl_version = hl_version or highlight_version(highlight_text)
    lookup_backend = _desired_backend(scorer)
    misses: list[Span] = []
    for span in spans:
        cached = cache.get(span, hl_version, backend=lookup_backend)
        if cached is None:
            misses.append(span)
        else:
            span.relevance, span.load_bearing = cached
    backend = "cache"
    result = None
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
        "flags": result.flags if result is not None else [],
        "batch_stats": result.batch_stats if result is not None else {},
        "usage": result.usage if result is not None else {},
        "attempts": result.attempts if result is not None else [],
        "model_scores": ({sid: result.scores[sid] for sid in
                          (s.id for s in misses)} if result is not None else {}),
    }
