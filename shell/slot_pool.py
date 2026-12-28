"""Cross-process advisory-lock slot pool for bounding concurrent API calls.

When 19+ agent terminals run compaction or idle warming simultaneously on one
machine, each terminal's thread pool would otherwise fan out independently and
trigger OpenRouter 429 storms. SlotPool caps machine-wide in-flight batches
using OS advisory file locks (fcntl.flock on POSIX), which the kernel releases
automatically if a process crashes or is SIGKILLed.
"""
from __future__ import annotations

import contextlib
import os
import random
import threading
import time
from collections.abc import Iterator
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]


class SlotTimeoutError(TimeoutError):
    """Raised when no global concurrency slot becomes free before deadline."""


class SlotPool:
    """Bounded cross-process semaphore backed by advisory lock files."""

    def __init__(self, max_slots: int = 8, lock_dir: str | Path | None = None):
        self.max_slots = max(1, min(32, int(max_slots)))
        if lock_dir is None:
            state = os.environ.get("KEEP_RECEIPTS_STATE_DIR")
            base = (
                Path(state).expanduser()
                if state
                else Path.home() / ".local" / "state" / "keep-receipts"
            )
            self.lock_dir = base / "locks"
        else:
            self.lock_dir = Path(lock_dir).expanduser()
        self._fallback_sem = threading.Semaphore(self.max_slots)

    def _try_acquire_fd(self) -> int | None:
        assert fcntl is not None
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.lock_dir, 0o700)
        except OSError:
            pass
        indices = list(range(self.max_slots))
        random.shuffle(indices)
        for idx in indices:
            slot_path = self.lock_dir / f"slot-{idx}.lock"
            fd = os.open(str(slot_path), os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except BlockingIOError:
                os.close(fd)
            except OSError:
                os.close(fd)
        return None

    @contextlib.contextmanager
    def slot(self, timeout: float = 10.0) -> Iterator[None]:
        """Acquire one machine-wide slot, raising SlotTimeoutError on deadline."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        if fcntl is None:
            acquired = self._fallback_sem.acquire(timeout=max(0.0, float(timeout)))
            if not acquired:
                raise SlotTimeoutError(
                    f"timed out waiting for concurrency slot ({self.max_slots})"
                )
            try:
                yield
            finally:
                self._fallback_sem.release()
            return

        fd: int | None = None
        while True:
            fd = self._try_acquire_fd()
            if fd is not None:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SlotTimeoutError(
                    f"timed out waiting for global concurrency slot ({self.max_slots})"
                )
            time.sleep(min(remaining, random.uniform(0.01, 0.04)))
        try:
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass
