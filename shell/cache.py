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

import contextlib
import hashlib
import json
import os
import tempfile
import time

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX fallback
    msvcrt = None  # type: ignore[assignment]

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
        self._dirty: dict[str, dict] = {}
        self.hits = 0
        self.misses = 0
        self.corrupt_recovered = False
        if path and os.path.exists(path):
            loaded, corrupt = self._read_entries(path)
            self._store = loaded
            self.corrupt_recovered = corrupt

    @staticmethod
    def _read_entries(path: str) -> tuple[dict[str, dict], bool]:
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
            return cleaned, False
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            return {}, True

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
        entry = {
            "relevance": relevance,
            "load_bearing": load_bearing,
            "backend": backend,
            "span_id": span.id,
        }
        self._store[k] = entry
        self._dirty.pop(k, None)
        self._dirty[k] = entry
        self._prune()

    def _prune(self) -> None:
        excess = len(self._store) - self.max_entries
        if excess <= 0:
            return
        for old_key in list(self._store.keys())[:excess]:
            self._store.pop(old_key, None)

    def has_backend_entries(self, hl_version: str,
                            backends: tuple[str, ...] | list[str]) -> bool:
        """Return True when any stored entry matches this highlight and backend."""
        wanted = set(backends)
        for key in self._store:
            parts = key.rsplit(":", 2)
            if (len(parts) == 3 and parts[1] == hl_version
                    and parts[2] in wanted):
                return True
        return False

    def stats(self) -> dict:
        total = self.hits + self.misses
        return {
            "hits": self.hits,
            "misses": self.misses,
            "hit_rate": round(self.hits / total, 4) if total else 0.0,
            "entries": len(self._store),
            "corrupt_recovered": self.corrupt_recovered,
        }

    @staticmethod
    def _lock_fd(fd: int) -> None:
        if fcntl is not None:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                    return
                except InterruptedError:
                    continue
        if msvcrt is not None:  # pragma: no cover - exercised on Windows
            # msvcrt locks a byte range anchored at the current file offset.
            # Ensure a byte exists so the lock is visible to other processes.
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            deadline = time.monotonic() + 60.0
            while True:
                os.lseek(fd, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    return
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)

    @staticmethod
    def _unlock_fd(fd: int) -> None:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_UN)
        elif msvcrt is not None:  # pragma: no cover - exercised on Windows
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

    @contextlib.contextmanager
    def _save_lock(self, parent: str):
        if not self.path or (fcntl is None and msvcrt is None):
            yield
            return
        lock_path = os.path.join(parent, f".{os.path.basename(self.path)}.lock")
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            self._lock_fd(fd)
            yield
        finally:
            try:
                self._unlock_fd(fd)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass

    def save(self) -> None:
        if not self.path:
            return
        parent = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(parent, mode=0o700, exist_ok=True)
        with self._save_lock(parent):
            if os.path.exists(self.path):
                disk_entries, _corrupt = self._read_entries(self.path)
                merged = dict(disk_entries)
                for k, v in self._dirty.items():
                    merged.pop(k, None)
                    merged[k] = v
                self._store = merged
            self._prune()
            fd, tmp = tempfile.mkstemp(
                dir=parent, prefix=".score-cache.", suffix=".tmp"
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    # Preserve dict insertion order so age-based pruning stays accurate across reloads.
                    json.dump({"entries": self._store}, fh)
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
                os.replace(tmp, self.path)
                self._dirty.clear()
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
