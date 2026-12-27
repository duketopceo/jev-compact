"""Span type shared by the Python security shell.

Shape mirrors the Blood compact-core fixture input:
{"id", "kind", "text", "token_est"?, "relevance", "load_bearing"}.
Scores here are 0..1; the decision model is asked on a 0..10 rubric and
normalized by the parser in scorer.py.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field


def est_tokens(text: str) -> int:
    """Same estimator as tools/reference.py: max(1, len_chars // 4)."""
    return max(1, len(text) // 4)


def content_hash(text: str, kind: str = "") -> str:
    """Stable hash of span content (kind included so identical text in
    different roles does not share a cached score)."""
    h = hashlib.sha256()
    h.update(kind.encode("utf-8"))
    h.update(b"\x00")
    h.update(text.encode("utf-8"))
    return h.hexdigest()


@dataclass
class Span:
    id: str
    kind: str  # user_turn | assistant_text | tool | system | other
    text: str
    token_est: int | None = None
    relevance: float | None = None
    load_bearing: float | None = None
    # "none" | "redacted" | "secret" -- set by the redaction gate.
    sensitivity: str = "none"
    position: int = 0  # index in the transcript, for recency/metadata
    superseded_by: str | None = None
    meta: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.token_est is None:
            self.token_est = est_tokens(self.text)

    @property
    def hash(self) -> str:
        return content_hash(self.text, self.kind)

    def excerpt(self, max_chars: int = 600) -> str:
        """~150-token excerpt for the decision model (head + tail if long)."""
        text = self.text.strip()
        if len(text) <= max_chars:
            return text
        head = max_chars * 2 // 3
        tail = max_chars - head
        return text[:head] + "\n[...]\n" + text[-tail:]

    def to_core_dict(self) -> dict:
        """Dict in compact-core input shape. Scores must be set."""
        if self.relevance is None or self.load_bearing is None:
            raise ValueError(f"span {self.id} has no scores")
        return {
            "id": self.id,
            "kind": self.kind,
            "text": self.text,
            "token_est": int(self.token_est),
            "relevance": min(1.0, max(0.0, float(self.relevance))),
            "load_bearing": min(1.0, max(0.0, float(self.load_bearing))),
        }
