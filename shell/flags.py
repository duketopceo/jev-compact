"""Quality flags: the failures metrics don't catch (Luke, 2026-12-26).

After each compaction, emit structured flags a human can eyeball and
undo, not just ratios. Each flag: {type, span_id, reason (one plain
line), restore_pointer}. Restore pointer is the store receipt id when
the span was stored, else "tombstone:<span_id>".

Flag types:
  user_constraint_tombstoned   user correction/constraint not kept verbatim
  superseded_kept_replacement_dropped
  superseded_both_kept_unmarked
  assistant_survival_low       reasoning kept share below floor
  pin_overflow_demoted         pin budget cap demoted a never-drop span
  redaction_gated_local_scored secret-shaped span scored locally, not sent
  model_heuristic_disagreement model and heuristic axes differ >= 0.45
"""
from __future__ import annotations

import re

try:
    from .spans import Span
except ImportError:  # pragma: no cover
    from spans import Span

_CONSTRAINT = re.compile(
    r"(?i)\b(never|always|must|do not|don't|constraint|decided|require[sd]?|"
    r"only use|no longer|ruled out|exactly|remember|correction|actually,|"
    r"instead of|stop using)\b"
)

ASSISTANT_SURVIVAL_FLOOR = 0.15
DISAGREEMENT_THRESHOLD = 0.45


def _pointer(span_id, store_map):
    if store_map and span_id in store_map:
        return f"restore:{store_map[span_id]}"
    return f"tombstone:{span_id}"


def compute_flags(spans: list[Span], decisions: list[dict], *,
                  pins: dict | None = None,
                  survival_by_kind: dict | None = None,
                  local_scored_ids: set | None = None,
                  model_scores: dict | None = None,
                  heuristic_scores: dict | None = None,
                  store_map: dict | None = None,
                  scorer_flags: list[dict] | None = None,
                  core_fallback_reason: str | None = None) -> list[dict]:
    decision = {d["id"]: d["decision"] for d in decisions}
    flags: list[dict] = list(scorer_flags or [])

    if core_fallback_reason and core_fallback_reason != "binary_absent":
        flags.append({
            "type": "core_fallback_python",
            "span_id": None,
            "reason": (f"Blood compact-core failed ({core_fallback_reason}); "
                       "fell back to pure-Python parity core with no lost spans."),
            "restore_pointer": None,
        })

    for span in spans:
        dec = decision.get(span.id)
        if (span.kind == "user_turn" and dec != "keep"
                and _CONSTRAINT.search(span.text)):
            flags.append({
                "type": "user_constraint_tombstoned",
                "span_id": span.id,
                "reason": ("A user instruction or correction was not kept "
                           "word-for-word; it survives only as a receipt."),
                "restore_pointer": _pointer(span.id, store_map),
            })
        if span.superseded_by:
            replacement_dec = decision.get(span.superseded_by)
            if dec == "keep" and replacement_dec != "keep":
                flags.append({
                    "type": "superseded_kept_replacement_dropped",
                    "span_id": span.id,
                    "reason": (f"An outdated fact was kept while its "
                               f"replacement ({span.superseded_by}) was not."),
                    "restore_pointer": _pointer(span.superseded_by, store_map),
                })
            elif dec == "keep" and replacement_dec == "keep":
                flags.append({
                    "type": "superseded_both_kept_unmarked",
                    "span_id": span.id,
                    "reason": (f"Both an outdated fact and its replacement "
                               f"({span.superseded_by}) were kept with no "
                               "marking; the model may read the old one."),
                    "restore_pointer": _pointer(span.id, store_map),
                })
        if local_scored_ids and span.id in local_scored_ids:
            flags.append({
                "type": "redaction_gated_local_scored",
                "span_id": span.id,
                "reason": ("Secret-shaped span was scored by the local "
                           "heuristic and never sent to the model."),
                "restore_pointer": _pointer(span.id, store_map),
            })

    if pins:
        for span_id in pins.get("demoted_ids", []):
            flags.append({
                "type": "pin_overflow_demoted",
                "span_id": span_id,
                "reason": ("Pin budget overflowed, so this never-drop span "
                           "was demoted and had to compete for space."),
                "restore_pointer": _pointer(span_id, store_map),
            })

    if survival_by_kind:
        a = survival_by_kind.get("assistant_text")
        if a and a["total"] >= 20 and a["kept_pct"] < ASSISTANT_SURVIVAL_FLOOR:
            flags.append({
                "type": "assistant_survival_low",
                "span_id": None,
                "reason": (f"Only {a['kept_pct']:.0%} of assistant reasoning "
                           "survived; the kept set may read as instructions "
                           "plus tool output with the thinking stripped."),
                "restore_pointer": None,
            })

    if model_scores and heuristic_scores:
        for span_id, (m_rel, m_load) in model_scores.items():
            h = heuristic_scores.get(span_id)
            if not h:
                continue
            if (abs(m_rel - h[0]) >= DISAGREEMENT_THRESHOLD
                    or abs(m_load - h[1]) >= DISAGREEMENT_THRESHOLD):
                flags.append({
                    "type": "model_heuristic_disagreement",
                    "span_id": span_id,
                    "reason": (f"Model and heuristic disagree hard "
                               f"(model {m_rel:.2f}/{m_load:.2f} vs local "
                               f"{h[0]:.2f}/{h[1]:.2f}); judgment here is "
                               "shaky either way."),
                    "restore_pointer": _pointer(span_id, store_map),
                })

    # Deterministic order: by type, then span position.
    pos = {s.id: s.position for s in spans}
    flags.sort(key=lambda f: (f["type"], pos.get(f.get("span_id"), -1)))
    return flags


def format_flags_summary(flags: list[dict], max_lines: int = 20) -> str:
    """Human-readable one-line-per-flag summary for CLI/session output."""
    if not flags:
        return "quality flags: none"
    counts: dict[str, int] = {}
    for f in flags:
        counts[f["type"]] = counts.get(f["type"], 0) + 1
    breakdown = ", ".join(f"{t} x{n}" for t, n in sorted(counts.items()))
    lines = [f"quality flags: {len(flags)} ({breakdown})"]
    for f in flags[:max_lines]:
        where = f.get("span_id") or "-"
        pointer = f" [{f['restore_pointer']}]" if f.get("restore_pointer") else ""
        lines.append(f"  ! {f['type']} ({where}): {f['reason']}{pointer}")
    if len(flags) > max_lines:
        lines.append(f"  ... and {len(flags) - max_lines} more")
    return "\n".join(lines)
