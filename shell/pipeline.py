"""End-to-end pipeline: synthetic transcript -> segment -> prefilter ->
redaction gate -> cache/heuristic scoring (offline) -> Blood compact-core
-> decisions, with a per-stage timing breakdown and token receipt.

The compact-core input shape matches the fixtures exactly
({"budget_tokens", "tail_keep", "highlight_text", "spans": [pre-scored]}),
so no adaptation layer is needed; scored spans are serialized as-is and
piped to the binary on stdin.

Run from the repository root:
      python3 -m shell.pipeline [--tokens 110000] [--budget-ratio 0.25]
writes results/pipeline.json.
Synthetic data only. No network, no keys: the offline heuristic scorer
is used unless a caller injects another scorer.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import subprocess
import time

try:
    from .bm25 import narrow
    from .cache import ScoreCache, highlight_version, prescore
    from .flags import compute_flags, format_flags_summary
    from .pins import enforce_pin_budget
    from .prefilter import prefilter
    from .redaction import gate_span, redact
    from .scorer import HeuristicScorer
    from .spans import Span, est_tokens
    from .split import split_giant_spans
except ImportError:  # pragma: no cover
    from bm25 import narrow
    from cache import ScoreCache, highlight_version, prescore
    from flags import compute_flags, format_flags_summary
    from pins import enforce_pin_budget
    from prefilter import prefilter
    from redaction import gate_span, redact
    from scorer import HeuristicScorer
    from spans import Span, est_tokens
    from split import split_giant_spans

_HERE = os.path.dirname(os.path.abspath(__file__))
_STAGING = os.path.dirname(_HERE)
DEFAULT_CORE = (os.environ.get("KEEP_RECEIPTS_CORE")
                or os.path.join(_STAGING, "blood", "compact-core"))
DEFAULT_RESULTS = os.path.join(_STAGING, "results", "pipeline.json")

_ROLE = re.compile(r"^(USER|ASSISTANT|TOOL|SYSTEM):\s?(.*)$")
_KIND = {"USER": "user_turn", "ASSISTANT": "assistant_text",
         "TOOL": "tool", "SYSTEM": "system"}


def segment(transcript: str) -> list[Span]:
    """Split a transcript into spans. Lines starting USER:/ASSISTANT:/
    TOOL:/SYSTEM: open a new span; other lines continue it. Text before
    the first marker (or with no markers) splits on blank lines."""
    spans: list[Span] = []
    kind, buf = None, []

    def flush():
        if buf and (kind is not None or "".join(buf).strip()):
            text = "\n".join(buf).strip("\n")
            spans.append(Span(id=f"s{len(spans)}", kind=kind or "other",
                              text=text, position=len(spans)))

    for line in transcript.splitlines():
        m = _ROLE.match(line)
        if m:
            flush()
            kind, buf = _KIND[m.group(1)], [m.group(2)]
        else:
            buf.append(line)
    flush()
    if spans and all(s.kind == "other" for s in spans) and len(spans) == 1:
        paras = [p for p in re.split(r"\n\s*\n", transcript) if p.strip()]
        if len(paras) > 1:
            spans = [Span(id=f"s{i}", kind="other", text=p.strip(), position=i)
                     for i, p in enumerate(paras)]
    for i, span in enumerate(spans):
        span.position = i
    return spans


# --------------------------------------------------------------------------
# Synthetic transcript (deterministic, seeded; no real data, one fake
# secret-shaped span to prove the gate flags it -- value is synthetic)
# --------------------------------------------------------------------------

_TOPICS = ["parser tokeniser", "cache invalidation", "retry backoff",
           "schema migration", "queue worker", "auth session",
           "billing webhook", "search indexer", "deploy pipeline",
           "metrics exporter"]
_FILLER = ("the {topic} path reads config, walks the input, records "
           "timings, and writes a summary row for later inspection. ")


def generate_synthetic(target_tokens: int = 110_000, seed: int = 20261226) -> str:
    rng = random.Random(seed)
    parts: list[str] = [
        "USER: Constraint: never use the staging database for parser tests, "
        "and always pin dependency versions exactly.",
        "SYSTEM: session start, workspace synthetic, no real data.",
    ]
    tokens = sum(est_tokens(p) for p in parts)
    i = 0
    # 5% headroom: segmentation strips the ROLE: prefixes counted here.
    while tokens < target_tokens * 1.05:
        i += 1
        topic = rng.choice(_TOPICS)
        roll = rng.random()
        if roll < 0.06:
            part = (f"USER: Remember the {topic} decision: keep the old "
                    f"interface until v2 ships, do not rename fields.")
        elif roll < 0.12:
            # Repeated log lines in one tool span: exercises log collapse.
            lines = [f"TOOL: {topic} batch {i} log:"]
            lines += [f"worker heartbeat ok shard {i % 7}"] * 14
            lines.append(f"batch {i} finished in {rng.randint(3, 900)}ms")
            part = "\n".join(lines)
        elif roll < 0.18:
            part = (f"TOOL: pytest run {i}: {rng.randint(0, 3)} failed, "
                    f"{rng.randint(40, 400)} passed in {topic} suite")
        elif roll < 0.22:
            # Exact duplicate of a fixed tool span: exercises dedupe.
            part = "TOOL: config dump: feature_flags={beta: true, legacy: false}"
        elif roll < 0.55:
            body = _FILLER.format(topic=topic) * rng.randint(4, 9)
            part = (f"ASSISTANT: Working on {topic}, step {i}, "
                    f"checkpoint {rng.randint(1000, 9999)}. {body}")
        else:
            body = _FILLER.format(topic=topic) * rng.randint(5, 12)
            part = (f"TOOL: {topic} output {i} "
                    f"({rng.randint(10, 9999)} rows): {body}")
        parts.append(part)
        tokens += est_tokens(part)
    parts.append("TOOL: ERROR traceback in parser tokeniser: "
                 "ValueError at src/parse.py line 412, exit code 1")
    parts.append("USER: Focus now on fixing the parser tokeniser error "
                 "in src/parse.py and keep the staging constraint.")
    # Fake secret-shaped span, deliberately outside the tail so it goes
    # through the redaction gate as borderline.
    parts.append("TOOL: synthetic config: api_key=sk-synthetic0000000000000000")
    parts.append("ASSISTANT: Investigating the parser tokeniser error now.")
    parts.append("TOOL: running parser tests")
    parts.append("ASSISTANT: first results incoming")
    parts.append("USER: keep going")
    return "\n".join(parts)


HIGHLIGHT = ("CURRENT WORK:\nIntent: fix the parser tokeniser error in "
             "src/parse.py; never use the staging database.")


def store_tombstones(spans, decisions, store, session_id="default",
                     harness="unknown"):
    """Store tombstoned spans in one batch transaction.

    Uses the pre-collapse original text so verbatim restore is exact.
    Secret-shaped content is redacted before it reaches disk; secret spans
    are therefore intentionally not byte-identical on restore.
    """
    by_id = {s.id: s for s in spans}
    sens_map = {"none": "internal", "redacted": "sensitive",
                "secret": "secret"}
    items, ids = [], []
    for d in decisions:
        if d["decision"] == "keep":
            continue
        s = by_id[d["id"]]
        if not s.text.strip():
            continue
        gate_span(s)
        original = s.meta.get("original_text", s.text)
        full = redact(original)
        sensitivity = s.sensitivity
        if full.sensitivity == "secret":
            sensitivity = "secret"
        elif full.sensitivity == "redacted" and sensitivity == "none":
            sensitivity = "redacted"
        s.sensitivity = sensitivity
        verbatim = full.text if sensitivity != "none" else original
        prefix = ""
        if "part_index" in s.meta:
            prefix = (f"[parent {s.meta['parent_id']} part "
                      f"{s.meta['part_index'] + 1}/{s.meta['part_count']} "
                      f"chars {s.meta['char_start']}-{s.meta['char_end']}] ")
        summary = prefix + (redact(verbatim).text.strip().splitlines() or [""])[0][:160]
        items.append(dict(verbatim=verbatim, summary=summary or "span",
                          kind=s.kind, session_id=session_id,
                          sensitivity=sens_map.get(s.sensitivity,
                                                   "internal"),
                          harness=harness))
        ids.append(s.id)
    receipts = store.store_many(items) if items else []
    return {sid: r["id"] for sid, r in zip(ids, receipts)}


DEFAULT_CHUNK_MAX_SPANS = 15_000
DEFAULT_CHUNK_MAX_BYTES = 12 * 1024 * 1024


def _py_compact(core_input: dict) -> dict:
    try:
        from .core import compact as py_compact
    except ImportError:  # pragma: no cover
        from core import compact as py_compact
    return py_compact(core_input)


def _invoke_core(payload_text: str, core_path: str | None, *,
                 require_core: bool = False,
                 core_timeout: float = 300.0) -> tuple[object | None, str | None]:
    """Run compact-core once. Return (parsed_json_or_None, failure_reason_or_None)."""
    if not core_path or not os.path.isfile(core_path):
        if require_core:
            raise RuntimeError(f"compact-core binary not found: {core_path}")
        return None, "binary_absent"

    if not os.access(core_path, os.X_OK):
        if require_core:
            raise RuntimeError(f"compact-core binary is not executable: {core_path}")
        return None, "not_executable"

    child_env = {
        k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"
    }
    try:
        proc = subprocess.run(
            [core_path],
            input=payload_text,
            capture_output=True,
            text=True,
            timeout=core_timeout,
            env=child_env,
        )
    except subprocess.TimeoutExpired as exc:
        if require_core:
            raise RuntimeError(f"compact-core timed out after {core_timeout}s") from exc
        return None, "timeout"
    except OSError as exc:
        if require_core:
            raise RuntimeError(f"compact-core exec error: {exc}") from exc
        return None, "exec_error"

    if proc.returncode != 0:
        if require_core:
            raise RuntimeError(
                f"compact-core exited {proc.returncode}: {proc.stderr[:300]}")
        return None, f"nonzero_exit_{proc.returncode}"

    try:
        return json.loads(proc.stdout), None
    except json.JSONDecodeError as exc:
        if require_core:
            raise RuntimeError(f"compact-core malformed output: {exc}") from exc
        return None, "malformed_output"


def _run_core(core_input: dict, core_path: str | None, *,
              require_core: bool = False,
              core_timeout: float = 300.0) -> tuple[dict, str, str | None]:
    """Run Blood when healthy; otherwise fall back to the parity Python core.

    Returns (result_dict, core_engine, fallback_reason). When require_core=True,
    any Blood binary absence or failure raises RuntimeError instead of falling back.
    """
    parsed, reason = _invoke_core(
        json.dumps(core_input), core_path,
        require_core=require_core, core_timeout=core_timeout)
    if parsed is None:
        return _py_compact(core_input), "python", reason

    try:
        _validate_core_output(parsed, core_input.get("spans", []))
        return parsed, "blood", None
    except (json.JSONDecodeError, ValueError) as exc:
        if require_core:
            raise RuntimeError(f"compact-core malformed output: {exc}") from exc
        return _py_compact(core_input), "python", "malformed_output"


def _run_core_offline(core_input: dict, core_path: str | None, *,
                      require_core: bool = False,
                      core_timeout: float = 300.0,
                      serialized: str | None = None,
                      pre_stats: dict | None = None
                      ) -> tuple[dict | None, str | None, str | None]:
    """Run Blood's native offline path. Returns (output, engine, failure_reason)."""
    parsed, reason = _invoke_core(
        serialized if serialized is not None else json.dumps(core_input),
        core_path, require_core=require_core, core_timeout=core_timeout)
    if parsed is None:
        return None, None, reason
    try:
        _validate_offline_output(parsed, core_input.get("spans", []), pre_stats)
        return parsed, "blood", None
    except (json.JSONDecodeError, ValueError) as exc:
        if require_core:
            raise RuntimeError(f"compact-core malformed output: {exc}") from exc
        return None, None, "malformed_output"


def _validate_offline_output(parsed: object, input_spans: list[dict],
                             pre_stats: dict | None) -> None:
    _validate_core_output(parsed, input_spans)
    assert isinstance(parsed, dict)
    for key in ("prefilter", "narrowing", "pins"):
        if not isinstance(parsed.get(key), dict):
            raise ValueError(f"missing or invalid compact-core offline key: {key}")
    if pre_stats is not None and parsed["prefilter"] != pre_stats:
        raise ValueError("compact-core prefilter stats do not match Python prefilter")

    narrowing = parsed["narrowing"]
    for key in ("borderline_in", "to_scorer", "decided_locally",
                "exempt_load_markers", "scorer_share_of_all",
                "scorer_share_of_borderline"):
        if key not in narrowing:
            raise ValueError(f"missing compact-core narrowing key: {key}")
    pins = parsed["pins"]
    for key in ("pin_share", "pin_cap_tokens", "tail_tokens",
                "pin_tokens_before", "pin_tokens_after", "pin_count",
                "demoted_count", "demoted_tokens", "demoted_ids", "by_source"):
        if key not in pins:
            raise ValueError(f"missing compact-core pins key: {key}")
    if (not isinstance(pins["demoted_ids"], list)
            or not isinstance(pins["by_source"], dict)):
        raise ValueError("invalid compact-core pins lists")

    expected_ids = [str(sp["id"]) for sp in input_spans]
    expected_set = set(expected_ids)
    to_scorer_ids = parsed.get("to_scorer_ids")
    if (not isinstance(to_scorer_ids, list)
            or not all(isinstance(sid, str) for sid in to_scorer_ids)
            or len(set(to_scorer_ids)) != len(to_scorer_ids)
            or not set(to_scorer_ids).issubset(expected_set)):
        raise ValueError("missing or invalid compact-core offline key: to_scorer_ids")

    scores = parsed.get("scores")
    if not isinstance(scores, dict) or set(scores) != expected_set:
        raise ValueError("missing or invalid compact-core offline key: scores")
    for span_id, pair in scores.items():
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError(f"invalid compact-core score pair for {span_id}")
        for value in pair:
            if (isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                    or value < 0 or value > 1):
                raise ValueError(f"invalid compact-core score for {span_id}")


def _validate_core_output(parsed: object, input_spans: list[dict]) -> None:
    if not isinstance(parsed, dict):
        raise ValueError("compact-core output must be a JSON object")
    required_lists = ("decisions", "kept_ids", "dropped_ids", "tombstones")
    for key in required_lists:
        if key not in parsed or not isinstance(parsed[key], list):
            raise ValueError(f"missing or invalid compact-core key: {key}")
    if "text" not in parsed or not isinstance(parsed["text"], str):
        raise ValueError("missing or invalid compact-core key: text")
    for key in ("tokens_before", "tokens_after"):
        val = parsed.get(key)
        if not isinstance(val, int) or isinstance(val, bool):
            raise ValueError(f"missing or invalid compact-core key: {key}")
    stats = parsed.get("stats")
    if not isinstance(stats, dict):
        raise ValueError("missing or invalid compact-core key: stats")
    for key in ("spans", "kept", "tombstone_runs"):
        val = stats.get(key)
        if not isinstance(val, int) or isinstance(val, bool):
            raise ValueError(f"missing or invalid compact-core stats key: {key}")
    ratio = stats.get("ratio")
    if not isinstance(ratio, (int, float)) or isinstance(ratio, bool):
        raise ValueError("missing or invalid compact-core stats key: ratio")

    expected_ids = [str(sp["id"]) for sp in input_spans]
    decision_ids: list[str] = []
    for index, decision in enumerate(parsed["decisions"]):
        if not isinstance(decision, dict):
            raise ValueError(f"compact-core decision {index} must be an object")
        span_id = decision.get("id")
        choice = decision.get("decision")
        if not isinstance(span_id, str) or choice not in ("keep", "tombstone"):
            raise ValueError(f"compact-core decision {index} is invalid")
        decision_ids.append(span_id)
    if len(decision_ids) != len(expected_ids) or len(set(decision_ids)) != len(decision_ids):
        raise ValueError("compact-core decisions must cover each input span exactly once")
    if set(decision_ids) != set(expected_ids):
        raise ValueError("compact-core decisions do not match input span IDs")


def _serialized_span_bytes(sp: Span) -> int:
    return len(json.dumps(sp.to_core_dict()).encode("utf-8")) + 2


def _partition_spans_for_chunks(
    spans: list[Span],
    tail_keep: int,
    max_spans: int,
    max_bytes: int,
) -> list[list[Span]]:
    """Split oversized span lists into bounded contiguous chunks keeping global tail intact."""
    if not spans:
        return []
    keep_n = max(0, min(int(tail_keep), len(spans)))
    head = spans[:-keep_n] if keep_n else list(spans)
    tail = spans[-keep_n:] if keep_n else []

    chunks: list[list[Span]] = []
    chunk_bytes: list[int] = []
    cur: list[Span] = []
    cur_bytes = 0
    for sp in head:
        sp_bytes = _serialized_span_bytes(sp)
        if cur and (len(cur) >= max_spans or cur_bytes + sp_bytes > max_bytes):
            chunks.append(cur)
            chunk_bytes.append(cur_bytes)
            cur = []
            cur_bytes = 0
        cur.append(sp)
        cur_bytes += sp_bytes
    if cur:
        chunks.append(cur)
        chunk_bytes.append(cur_bytes)
    if tail:
        tail_bytes = sum(_serialized_span_bytes(sp) for sp in tail)
        if (
            chunks
            and (len(chunks[-1]) + len(tail) <= max_spans)
            and (chunk_bytes[-1] + tail_bytes <= max_bytes)
        ):
            chunks[-1].extend(tail)
        else:
            chunks.append(tail)
    return chunks


def _run_core_with_chunk_guard(
    spans: list[Span],
    budget: int,
    tail_keep: int,
    highlight_text: str,
    core_path: str | None,
    *,
    require_core: bool = False,
    core_timeout: float = 300.0,
    chunk_max_spans: int = DEFAULT_CHUNK_MAX_SPANS,
    chunk_max_bytes: int = DEFAULT_CHUNK_MAX_BYTES,
) -> tuple[dict, str, str | None, int]:
    """Run core once for normal transcripts, or chunk deterministically for giant ones."""
    est_bytes = (
        len(json.dumps(highlight_text).encode("utf-8"))
        + 64
        + sum(_serialized_span_bytes(s) for s in spans)
    )
    if len(spans) <= chunk_max_spans and est_bytes <= chunk_max_bytes:
        core_input = {
            "budget_tokens": budget,
            "tail_keep": tail_keep,
            "highlight_text": highlight_text,
            "spans": [s.to_core_dict() for s in spans],
        }
        out, engine, fb_reason = _run_core(
            core_input, core_path, require_core=require_core, core_timeout=core_timeout
        )
        return out, engine, fb_reason, 1

    chunks = _partition_spans_for_chunks(spans, tail_keep, chunk_max_spans, chunk_max_bytes)
    keep_n = max(0, min(int(tail_keep), len(spans)))
    tail_ids = {s.id for s in spans[-keep_n:]} if keep_n else set()
    pin_load = 0.8
    header_tokens = max(1, len(highlight_text) // 4)
    # Separate tail/header overhead, head pins, and discretionary tokens per chunk.
    base_by_chunk: list[int] = []
    pins_by_chunk: list[int] = []
    disc_by_chunk: list[int] = []
    for ch in chunks:
        ch_base = header_tokens
        ch_pins = 0
        ch_disc = 0
        for sp in ch:
            if sp.id in tail_ids:
                ch_base += sp.token_est
            elif float(sp.load_bearing or 0.0) >= pin_load:
                ch_pins += sp.token_est
            else:
                ch_disc += sp.token_est
        base_by_chunk.append(ch_base)
        pins_by_chunk.append(ch_pins)
        disc_by_chunk.append(ch_disc)

    total_mandatory = sum(base_by_chunk) + sum(pins_by_chunk)
    max_discretionary = max(0, int(budget) - total_mandatory)
    total_disc_tokens = max(1, sum(disc_by_chunk))

    def run_chunks(discretionary_budget: int):
        kept_ids: list[str] = []
        dropped_ids: list[str] = []
        tombstones: list[dict] = []
        decisions: list[dict] = []
        text_parts: list[str] = []
        tokens_before = 0
        tokens_after = 0
        tombstone_runs = 0
        engine = "blood"
        fb_reason: str | None = None

        for idx, ch in enumerate(chunks):
            is_last = idx == len(chunks) - 1
            ch_extra = int(discretionary_budget * (disc_by_chunk[idx] / total_disc_tokens))
            # Head pins are always retained by the core, which may add them after
            # discretionary spans. Funding only base+extra keeps pins reserved and
            # bounds the chunk's pre-receipt output to base+extra+pins.
            ch_budget = max(1, base_by_chunk[idx] + ch_extra)
            ch_input = {
                "budget_tokens": ch_budget,
                "tail_keep": tail_keep if is_last else 0,
                "highlight_text": highlight_text,
                "spans": [s.to_core_dict() for s in ch],
            }
            ch_out, ch_engine, ch_fb = _run_core(
                ch_input, core_path, require_core=require_core, core_timeout=core_timeout
            )
            if ch_engine != "blood":
                engine = ch_engine
            if ch_fb and (fb_reason is None or fb_reason == "binary_absent"):
                fb_reason = ch_fb
            kept_ids.extend(ch_out.get("kept_ids", []))
            dropped_ids.extend(ch_out.get("dropped_ids", []))
            tombstones.extend(ch_out.get("tombstones", []))
            decisions.extend(ch_out.get("decisions", []))
            tokens_before += int(ch_out.get("tokens_before", 0))
            tokens_after += int(ch_out.get("tokens_after", 0))
            tombstone_runs += int(ch_out.get("stats", {}).get("tombstone_runs", 0))
            part_text = ch_out.get("text", "")
            if part_text:
                text_parts.append(part_text)

        merged = {
            "kept_ids": kept_ids,
            "dropped_ids": dropped_ids,
            "tombstones": tombstones,
            "decisions": decisions,
            "tokens_before": tokens_before,
            "tokens_after": tokens_after,
            "text": "\n\n".join(text_parts),
            "stats": {
                "spans": len(spans),
                "kept": len(kept_ids),
                "tombstone_runs": tombstone_runs,
                "ratio": round(tokens_after / max(1, tokens_before), 4),
            },
        }
        return merged, engine, fb_reason, tokens_after

    merged, engine, fb_reason, tokens_after = run_chunks(max_discretionary)
    if tokens_after > budget and max_discretionary > 0:
        # Receipt runs are only known after selection. Find the largest
        # discretionary budget whose complete output (receipts included) fits.
        zero = run_chunks(0)
        if zero[3] > budget:
            merged, engine, fb_reason, tokens_after = zero
        else:
            best = zero
            lo, hi = 0, max_discretionary
            while lo + 1 < hi:
                mid = (lo + hi) // 2
                candidate = run_chunks(mid)
                if candidate[3] <= budget:
                    lo = mid
                    best = candidate
                else:
                    hi = mid
            merged, engine, fb_reason, tokens_after = best
    return merged, engine, fb_reason, len(chunks)


def warm_pipeline_spans(
    spans: list[Span],
    highlight_text: str = HIGHLIGHT,
    *,
    scorer=None,
    cache: ScoreCache | None = None,
    tail_keep: int = 4,
    narrow_share: float | None = 0.15,
) -> dict:
    """Pre-score borderline spans into ScoreCache without running core or writing tombstones."""
    scorer = scorer or HeuristicScorer()
    cache = cache if cache is not None else ScoreCache()
    timings: dict[str, float] = {}

    t0 = time.perf_counter()
    split_spans = split_giant_spans(spans)
    timings["split_ms"] = (time.perf_counter() - t0) * 1000

    t0 = time.perf_counter()
    pre = prefilter(split_spans, tail_keep=tail_keep)
    timings["prefilter_ms"] = (time.perf_counter() - t0) * 1000

    to_score = pre.borderline
    if narrow_share is not None:
        t0 = time.perf_counter()
        narrowed = narrow(pre.borderline, highlight_text, target_share=narrow_share)
        timings["narrow_ms"] = (time.perf_counter() - t0) * 1000
        to_score = narrowed.to_scorer

    t0 = time.perf_counter()
    gated = [gate_span(s) for s in to_score]
    timings["redaction_gate_ms"] = (time.perf_counter() - t0) * 1000

    t0 = time.perf_counter()
    local_ids = {s.id for s, g in zip(to_score, gated) if g.sensitivity != "none"}
    remote_spans = [s for s in to_score if s.id not in local_ids]
    local_spans = [s for s in to_score if s.id in local_ids]
    score_stats = prescore(remote_spans, highlight_text, scorer, cache)
    if local_spans:
        h_scores = HeuristicScorer().score(local_spans, highlight_text).scores
        for s in local_spans:
            rel, load = h_scores[s.id]
            cache.put(s, score_stats["highlight_version"], rel, load, "heuristic-local")
        cache.save()
    timings["scoring_ms"] = (time.perf_counter() - t0) * 1000
    timings["total_ms"] = sum(timings.values())

    return {
        "spans_in": len(spans),
        "spans": len(split_spans),
        "to_scorer": len(to_score),
        "local_scored": len(local_spans),
        "cache_hits": score_stats["cache_hits"],
        "scored_fresh": score_stats["scored_fresh"],
        "backend": score_stats["backend"],
        "highlight_version": score_stats["highlight_version"],
        "cache": cache.stats(),
        "timings_ms": {k: round(v, 3) for k, v in timings.items()},
    }


def run_pipeline_spans(spans, highlight_text=HIGHLIGHT,
                       budget_ratio=None, budget_tokens=None, scorer=None,
                       cache=None, core_path=DEFAULT_CORE, tail_keep=4,
                       narrow_share=0.15, legacy=False, store=None,
                       session_id="default", pin_share=0.60,
                       include_text=False, harness="unknown",
                       require_core=False, core_timeout=300.0,
                       chunk_max_spans=DEFAULT_CHUNK_MAX_SPANS,
                       chunk_max_bytes=DEFAULT_CHUNK_MAX_BYTES):
    """Adapter entry point: list[Span] in transcript order -> report.

    Fixed path (2026-12-26 corpus): split giant spans -> prefilter ->
    native Blood offline fast path when eligible -> otherwise narrow
    (hard band cap, local load capped below pin) -> full-text gate on
    scorer band -> prescore -> pin budget cap -> Blood core (with chunk
    guard and graceful Python fallback). legacy=True reproduces pre-fix
    behavior for before/after measure.
    Report is JSON-safe except decisions; no span text unless include_text=True.
    """
    scorer = scorer or HeuristicScorer()
    cache = cache if cache is not None else ScoreCache()
    timings = {}
    tokens_before_raw = sum(s.token_est for s in spans)
    spans_in = len(spans)

    if not legacy:
        t0 = time.perf_counter()
        spans = split_giant_spans(spans)
        timings["split_ms"] = (time.perf_counter() - t0) * 1000

    t0 = time.perf_counter()
    pre = prefilter(spans, tail_keep=tail_keep)
    timings["prefilter_ms"] = (time.perf_counter() - t0) * 1000
    pre_stats = pre.stats()

    if budget_tokens is not None:
        budget = max(1, int(budget_tokens))
    else:
        ratio = 0.25 if budget_ratio is None else float(budget_ratio)
        budget = max(1, int(tokens_before_raw * ratio))

    hl_version = highlight_version(highlight_text)
    offline_fallback_reason = None
    native_out = None
    core_mode = None
    can_native = (
        not legacy
        and isinstance(scorer, HeuristicScorer)
        and narrow_share is not None
        and not cache.corrupt_recovered
        and not cache.has_backend_entries(
            hl_version, ("heuristic", "heuristic-local"))
    )
    if can_native:
        offline_payload = {
            "mode": "offline",
            "budget_tokens": budget,
            "tail_keep": tail_keep,
            "highlight_text": highlight_text,
            "narrow_share": narrow_share,
            "pin_share": pin_share,
            "spans": [
                {"id": sp.id, "kind": sp.kind, "text": sp.text,
                 "token_est": int(sp.token_est)}
                for sp in spans
            ],
        }
        serialized = json.dumps(offline_payload)
        if (len(spans) <= chunk_max_spans
                and len(serialized.encode("utf-8")) <= chunk_max_bytes):
            t0 = time.perf_counter()
            native_out, native_engine, native_reason = _run_core_offline(
                offline_payload, core_path,
                require_core=require_core, core_timeout=core_timeout,
                serialized=serialized, pre_stats=pre_stats)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            if native_out is not None:
                timings["compact_core_ms"] = elapsed_ms
            else:
                timings["offline_attempt_ms"] = elapsed_ms
                offline_fallback_reason = native_reason

    if native_out is not None:
        core_out = native_out
        core_engine = native_engine or "blood"
        core_fallback_reason = None
        core_mode = "offline"
        chunk_count = 1

        by_id = {sp.id: sp for sp in spans}
        to_score = [by_id[sid] for sid in native_out["to_scorer_ids"]]
        t0 = time.perf_counter()
        gated = [gate_span(sp) for sp in to_score]
        timings["redaction_gate_ms"] = (time.perf_counter() - t0) * 1000
        flagged = sum(1 for g in gated if g.sensitivity != "none")
        local_ids = {sp.id for sp, g in zip(to_score, gated)
                     if g.sensitivity != "none"}
        remote_spans = [sp for sp in to_score if sp.id not in local_ids]
        local_spans = [sp for sp in to_score if sp.id in local_ids]

        for sp in spans:
            rel, load = native_out["scores"][sp.id]
            sp.relevance, sp.load_bearing = float(rel), float(load)
        heuristic_scores = {
            sid: (native_out["scores"][sid][0],
                  native_out["scores"][sid][1])
            for sid in local_ids
        }
        score_stats = {
            "spans": len(to_score),
            "cache_hits": 0,
            "scored_fresh": len(remote_spans),
            "backend": "heuristic" if remote_spans else "cache",
            "highlight_version": hl_version,
            "flags": [],
            "batch_stats": {},
            "usage": {},
            "attempts": [],
            "model_scores": {},
            "local_scored": len(local_spans),
        }
        for sp in to_score:
            if (sp.load_bearing or 0) >= 0.8 and "pin_source" not in sp.meta:
                sp.meta["pin_source"] = score_stats["backend"]

        narrow_stats = native_out["narrowing"]
        pins = native_out["pins"]
        if (score_stats["backend"] == "cache"
                and "heuristic" in pins.get("by_source", {})):
            remapped = dict(pins["by_source"])
            remapped["cache"] = remapped.pop("heuristic")
            pins = {**pins, "by_source": remapped}
        to_score_for_report = to_score
    else:
        narrow_stats = None
        to_score = pre.borderline
        if narrow_share is not None:
            t0 = time.perf_counter()
            narrowed = narrow(pre.borderline, highlight_text,
                              target_share=narrow_share, legacy=legacy)
            timings["narrow_ms"] = (time.perf_counter() - t0) * 1000
            to_score = narrowed.to_scorer
            narrow_stats = narrowed.stats(len(spans))

        t0 = time.perf_counter()
        gated = [gate_span(sp) for sp in to_score]
        timings["redaction_gate_ms"] = (time.perf_counter() - t0) * 1000
        flagged = sum(1 for g in gated if g.sensitivity != "none")

        t0 = time.perf_counter()
        # Redaction-flagged spans are scored locally, never sent to a model.
        local_ids = {sp.id for sp, g in zip(to_score, gated)
                     if g.sensitivity != "none"}
        remote_spans = [sp for sp in to_score if sp.id not in local_ids]
        local_spans = [sp for sp in to_score if sp.id in local_ids]
        # Only score redacted spans here; remote_spans make the same heuristic
        # pass inside prescore, so scoring all of to_score duplicated the work.
        heuristic_scores = (HeuristicScorer().score(
            local_spans, highlight_text).scores if local_spans else {})
        score_stats = prescore(remote_spans, highlight_text, scorer, cache)
        for sp in local_spans:
            sp.relevance, sp.load_bearing = heuristic_scores[sp.id]
            cache.put(sp, score_stats["highlight_version"], sp.relevance,
                      sp.load_bearing, "heuristic-local")
        if local_spans:
            cache.save()
        score_stats["local_scored"] = len(local_spans)
        score_stats["spans"] = len(to_score)
        timings["scoring_ms"] = (time.perf_counter() - t0) * 1000
        for sp in to_score:
            if (sp.load_bearing or 0) >= 0.8 and "pin_source" not in sp.meta:
                sp.meta["pin_source"] = score_stats["backend"]

        pins = None
        if not legacy:
            t0 = time.perf_counter()
            pins = enforce_pin_budget(spans, budget, tail_keep=tail_keep,
                                      pin_share=pin_share)
            timings["pin_budget_ms"] = (time.perf_counter() - t0) * 1000

        t0 = time.perf_counter()
        core_out, core_engine, core_fallback_reason, chunk_count = _run_core_with_chunk_guard(
            spans,
            budget,
            tail_keep,
            highlight_text,
            core_path,
            require_core=require_core,
            core_timeout=core_timeout,
            chunk_max_spans=chunk_max_spans,
            chunk_max_bytes=chunk_max_bytes,
        )
        timings["compact_core_ms"] = (time.perf_counter() - t0) * 1000
        core_mode = "prescore" if core_engine == "blood" else "python"
        to_score_for_report = to_score

    core_out["text"] = redact(core_out["text"]).text
    for tb in core_out.get("tombstones", []):
        tb["receipt"] = redact(tb["receipt"]).text

    decisions = core_out["decisions"]
    kept_ids = {d["id"] for d in decisions if d["decision"] == "keep"}
    survival = {}
    for kind in sorted({sp.kind for sp in spans}):
        ks = [sp for sp in spans if sp.kind == kind]
        kept_k = sum(1 for sp in ks if sp.id in kept_ids)
        survival[kind] = {"total": len(ks), "kept": kept_k,
                          "kept_pct": round(kept_k / max(1, len(ks)), 4),
                          "tokens": sum(sp.token_est for sp in ks),
                          "kept_tokens": sum(sp.token_est for sp in ks
                                             if sp.id in kept_ids)}
    store_map = None
    if store is not None:
        t0 = time.perf_counter()
        store_map = store_tombstones(spans, decisions, store, session_id,
                                     harness=harness)
        timings["store_ms"] = (time.perf_counter() - t0) * 1000

    model_scores = score_stats.pop("model_scores", {})
    is_remote = score_stats["backend"] not in ("heuristic", "cache")
    quality_flags = compute_flags(
        spans, decisions, pins=pins, survival_by_kind=survival,
        local_scored_ids=local_ids if is_remote else set(),
        model_scores=model_scores if is_remote else None,
        heuristic_scores=heuristic_scores if is_remote else None,
        store_map=store_map,
        scorer_flags=score_stats.get("flags") or [],
        core_fallback_reason=core_fallback_reason)
    timings["total_ms"] = sum(timings.values())
    overshoot = max(0, core_out["tokens_after"] - budget)
    report = {
        "spans": len(spans), "spans_in": spans_in, "legacy": legacy,
        "core_engine": core_engine,
        "core_mode": core_mode,
        "core_fallback_reason": core_fallback_reason,
        "offline_fallback_reason": offline_fallback_reason,
        "chunked": chunk_count > 1,
        "chunk_count": chunk_count,
        "prefilter": pre_stats,
        "redaction": {"borderline_gated": len(gated), "flagged": flagged,
                      "sensitivity_counts": _count_sensitivity(spans)},
        "scoring": score_stats, "backend": score_stats["backend"],
        "narrowing": narrow_stats,
        "scorer_band": {
            "borderline": len(pre.borderline),
            "to_scorer": len(to_score_for_report),
            "share": round(len(to_score_for_report) / max(1, len(pre.borderline)), 4)},
        "cache": cache.stats(),
        "budget_tokens": budget, "budget_ratio": budget_ratio,
        "budget_overshoot_tokens": overshoot,
        "tokens_before": core_out["tokens_before"],
        "tokens_after": core_out["tokens_after"],
        "ratio": core_out["stats"]["ratio"],
        "kept": core_out["stats"]["kept"],
        "tombstoned": len(decisions) - core_out["stats"]["kept"],
        "pins": pins, "survival_by_kind": survival,
        "token_receipt": {
            "tokens_before": core_out["tokens_before"],
            "tokens_after": core_out["tokens_after"],
            "ratio": core_out["stats"]["ratio"],
            "kept": core_out["stats"]["kept"],
            "tombstone_runs": core_out["stats"]["tombstone_runs"],
            "budget_overshoot_tokens": overshoot},
        "decisions": decisions,
        "quality_flags": quality_flags,
        "quality_flags_summary": format_flags_summary(quality_flags),
        "store_map": store_map,
        "timings": {k: round(v, 3) for k, v in timings.items()},
        "timings_ms": {k: round(v, 3) for k, v in timings.items()},
        "highlight_version": hl_version,
    }
    if include_text:
        report["text"] = core_out["text"]
    return report


def run_pipeline(transcript: str, highlight_text: str = HIGHLIGHT,
                 budget_ratio: float = 0.25, scorer=None,
                 cache: ScoreCache | None = None,
                 core_path: str = DEFAULT_CORE, tail_keep: int = 4,
                 narrow_share: float | None = None) -> dict:
    """Toy-format transcript entry; delegates to run_pipeline_spans.
    narrow_share=None preserves the old no-narrowing default here."""
    t0 = time.perf_counter()
    spans = segment(transcript)
    seg_ms = (time.perf_counter() - t0) * 1000
    report = run_pipeline_spans(
        spans, highlight_text, budget_ratio=budget_ratio, scorer=scorer,
        cache=cache, core_path=core_path, tail_keep=tail_keep,
        narrow_share=narrow_share)
    report["timings_ms"]["segment_ms"] = round(seg_ms, 3)
    report["timings_ms"]["total_ms"] = round(sum(
        v for k, v in report["timings_ms"].items() if k != "total_ms"), 3)
    report["timings"] = report["timings_ms"]
    return report


def _count_sensitivity(spans: list[Span]) -> dict:
    counts: dict[str, int] = {}
    for s in spans:
        counts[s.sensitivity] = counts.get(s.sensitivity, 0) + 1
    return counts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tokens", type=int, default=110_000)
    ap.add_argument("--budget-ratio", type=float, default=0.25)
    ap.add_argument("--core", default=DEFAULT_CORE)
    ap.add_argument("--out", default=DEFAULT_RESULTS)
    ap.add_argument("--cache", default=os.path.join(
        _STAGING, "results", "score-cache.json"))
    args = ap.parse_args(argv)

    transcript = generate_synthetic(args.tokens)
    # Cold run: empty cache file. Warm run: same cache, all hits --
    # the incremental pre-scoring story, measured not asserted.
    if os.path.exists(args.cache):
        os.remove(args.cache)
    cold = run_pipeline(transcript, budget_ratio=args.budget_ratio,
                        cache=ScoreCache(args.cache), core_path=args.core)
    warm = run_pipeline(transcript, budget_ratio=args.budget_ratio,
                        cache=ScoreCache(args.cache), core_path=args.core)

    report = {
        "synthetic": True,
        "target_tokens": args.tokens,
        "transcript_chars": len(transcript),
        "cold": cold,
        "warm": warm,
        "decisions_match_cold_warm": cold["decisions"] == warm["decisions"],
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=1)
    for label, run in (("cold", cold), ("warm", warm)):
        r = run["token_receipt"]
        print(f"{label}: spans={run['spans']} prefilter={run['prefilter']} "
              f"scoring={run['scoring']['backend']} "
              f"fresh={run['scoring']['scored_fresh']} "
              f"hits={run['scoring']['cache_hits']}")
        print(f"{label}: tokens {r['tokens_before']} -> {r['tokens_after']} "
              f"(ratio {r['ratio']}, kept {r['kept']}, "
              f"tombstone runs {r['tombstone_runs']})")
        print(f"{label}: timings_ms={run['timings_ms']}")
    print(f"decisions match cold/warm: {report['decisions_match_cold_warm']}")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
