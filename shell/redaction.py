"""Local redaction / secret gate.

Runs before any excerpt leaves the machine. The request builder in
scorer.py applies this gate itself (defense in depth), so a caller that
forgets cannot leak a secret-shaped string into a request payload.

Policy:
  - private-key blocks: whole excerpt excluded, replaced by a marker.
  - known key/token shapes, bearer tokens, JWTs, secret assignments and
    high-entropy assignment values: substring redacted in place.
Findings record only the *type* of match, never the matched value.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

REDACTED = "[REDACTED:{kind}]"

_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    re.DOTALL,
)
_PRIVATE_KEY_HEADER = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")

# (kind, pattern) -- pattern must match exactly the secret substring.
_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]{8,}")),
    ("openrouter_key", re.compile(r"\bsk-or-[A-Za-z0-9\-_]{16,}")),
    ("api_key", re.compile(r"\bsk-[A-Za-z0-9\-_]{16,}")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}")),
    ("github_token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}")),
    ("google_api_key", re.compile(r"\bAIza[A-Za-z0-9\-_]{20,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+")),
]

# name = value / name: value where name looks secret-bearing. Only the
# value group is redacted; the name stays so the excerpt keeps meaning.
_ASSIGNMENT = re.compile(
    r"(?i)\b(api[_-]?key|secret|password|passwd|access[_-]?token|auth[_-]?token"
    r"|private[_-]?key|credential|token)\b(\s*[:=]\s*)"
    r"([\"']?)([^\s\"',;]{6,})(\3)"
)

# Standalone high-entropy token (checked with entropy + class mix below).
_CANDIDATE = re.compile(r"\b[A-Za-z0-9+/_\-]{24,}={0,2}\b")


def _entropy(s: str) -> float:
    if not s:
        return 0.0
    counts: dict[str, int] = {}
    for ch in s:
        counts[ch] = counts.get(ch, 0) + 1
    n = len(s)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


def _looks_high_entropy(token: str) -> bool:
    """Conservative: long, high entropy, mixed classes. Plain hex digests
    (git SHAs, content hashes) and long lowercase words are left alone --
    they are identifiers, not credentials, and redacting them would
    destroy exactly the load-bearing detail compaction must keep."""
    if len(token) < 24:
        return False
    if re.fullmatch(r"[0-9a-fA-F]+", token):
        return False  # hex digest / hash
    if "/" in token and re.fullmatch(r"[a-z0-9_./-]+", token):
        return False  # path-like identifier, e.g. src/deploy/handlre_x
                      # (candidate regex stops before the .py)
                      # (eval found this false positive destroying a
                      # load-bearing path needle)
    classes = sum(
        bool(re.search(p, token)) for p in (r"[a-z]", r"[A-Z]", r"[0-9]", r"[^A-Za-z0-9]")
    )
    return classes >= 3 and _entropy(token) >= 4.2


@dataclass
class RedactionResult:
    text: str
    sensitivity: str  # "none" | "redacted" | "secret"
    findings: list[str] = field(default_factory=list)  # kinds only
    excluded: bool = False  # whole excerpt withheld


# Cheap substring triggers per pattern: full regex suite over rendered
# output measured ~180ms/1M tokens; trigger checks skip patterns that
# cannot match. Triggers are necessary conditions, never sufficient.
_TRIGGERS = {
    "bearer_token": ("bearer",),
    "openrouter_key": ("sk-or-",),
    "api_key": ("sk-",),
    "github_token": ("ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_"),
    "aws_access_key": ("AKIA", "ASIA"),
    "slack_token": ("xox",),
    "google_api_key": ("AIza",),
    "jwt": ("eyJ",),
}
# Lowercase forms matched against the already-lowercased text; the
# patterns themselves stay case-sensitive where required.
_TRIGGERS_LOWER = {
    kind: tuple(t.lower() for t in triggers)
    for kind, triggers in _TRIGGERS.items()
}
_ASSIGN_TRIGGERS = ("key", "secret", "password", "passwd", "token",
                    "credential")


def redact(text: str) -> RedactionResult:
    findings: list[str] = []
    low = text.lower()

    if "private key" in low and (
            _PRIVATE_KEY.search(text) or _PRIVATE_KEY_HEADER.search(text)):
        # A private key anywhere poisons the excerpt: withhold it whole
        # rather than risk a partial-block leak.
        return RedactionResult(
            text=REDACTED.format(kind="private_key"),
            sensitivity="secret",
            findings=["private_key"],
            excluded=True,
        )

    out = text
    for kind, pat in _PATTERNS:
        triggers = _TRIGGERS_LOWER.get(kind, ())
        if triggers and not any(t in low for t in triggers):
            continue
        def _sub(m: re.Match, kind: str = kind) -> str:
            findings.append(kind)
            return REDACTED.format(kind=kind)

        out = pat.sub(_sub, out)

    def _assign_sub(m: re.Match) -> str:
        findings.append("secret_assignment")
        return f"{m.group(1)}{m.group(2)}{REDACTED.format(kind='secret_assignment')}"

    if any(t in low for t in _ASSIGN_TRIGGERS):
        out = _ASSIGNMENT.sub(_assign_sub, out)

    def _entropy_sub(m: re.Match) -> str:
        if _looks_high_entropy(m.group(0)):
            findings.append("high_entropy")
            return REDACTED.format(kind="high_entropy")
        return m.group(0)

    out = _CANDIDATE.sub(_entropy_sub, out)

    if not findings:
        return RedactionResult(text=out, sensitivity="none")
    return RedactionResult(text=out, sensitivity="redacted", findings=findings)


_RANK = {"none": 0, "redacted": 1, "secret": 2}


def gate_span(span) -> RedactionResult:
    """Classify on FULL text; payload excerpt redacted as before.

    Excerpt-only gating missed ~half of flagged spans on real data
    (140 vs 300 of 1,873): a secret mid-span left sensitivity="none"
    and the span was stored as internal. Sensitivity is now a
    full-span property, monotonic (never downgraded). A private key
    anywhere withholds the excerpt whole.
    """
    full = redact(span.text)
    if full.excluded:
        result = full
    elif len(span.text) <= 600 and span.text == span.text.strip():
        # excerpt() returns the text unchanged here; reusing the result
        # avoids running the full redaction regex suite twice.
        result = RedactionResult(text=full.text,
                                 sensitivity=full.sensitivity,
                                 findings=full.findings,
                                 excluded=False)
    else:
        excerpt = redact(span.excerpt())
        result = RedactionResult(text=excerpt.text,
                                 sensitivity=full.sensitivity,
                                 findings=full.findings,
                                 excluded=False)
    if _RANK[result.sensitivity] > _RANK.get(span.sensitivity, 0):
        span.sensitivity = result.sensitivity
    return result
