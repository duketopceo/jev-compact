"""Scorer interface + three backends (slice 2, track A).

Backends, in fallback order (2026-12-26 benchmark shortlist; cost is
fractions of a cent per compaction, so choice is quality/latency):
  1. typesafe/jev-1.16             (primary default: fastest, 0.216s/batch)
  2. perplexity/pplx-decider-v1.3:free (fallback default: free, quality 0.902)
  3. heuristic                     (offline, deterministic, no network)
Also selectable: liquid/d1.3 (best quality 0.940), google/gemini-decision-2
(second quality 0.932). Configure via env KEEP_RECEIPTS_MODEL_PRIMARY /
KEEP_RECEIPTS_MODEL_FALLBACK (legacy JEV_* names still honored) (alias or full id) or default_scorer(primary=, fallback=).
Local decision models are allowed later behind the same Scorer interface.

Remote backends talk to the OpenRouter Decisions API. Wire shape was
verified live on 2026-12-26 (see docs/keep-receipts/); the parser is
also tolerant of equivalent probability and score encodings:

  POST {base_url}/decisions
  {"model": <pinned id>,
   "highlight": {"text": <once per request>, "version": <str>},
   "spans": [{"id", "kind", "excerpt", "token_est", "position",
              "sensitivity"}],
   "questions": [
     {"id": "s12:relevance_to_current", "span_id": "s12",
      "axis": "relevance_to_current", "type": "score", "scale": [0, 9],
      "prompt": "...rubric..."},
     {"id": "s12:load_bearing", ..., "type": "score", "scale": [0, 9]},
     {"id": "s12:secret_detection", ..., "type": "noul",   # optional
      "prompt": "Does this excerpt contain a secret?"}]}

  Response: {"answers": [{"id": "s12:relevance_to_current",
                          "distribution": {"7": 0.25, "8": 0.75}}, ...]}
  Also accepted: "probabilities": [p0..p9], "options":
  [{"value": 8, "probability": 0.75}], a dict-shaped "answers", a bare
  "score", and for noul questions {"yes": p, "no": q} / "probability_yes".
  Scores are probability-weighted expected values on 0..9 (10 levels;
  13 of 15 benchmarked models reject 11), normalized to 0..1.

The API key comes from env OPENROUTER_API_KEY only, is sent as a Bearer
header, and is never logged, printed, or put in the request body.
Excerpts pass the redaction gate inside the request builder.
"""
from __future__ import annotations

import http.client
import json
import math
import os
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from urllib.parse import urlsplit

try:  # package or flat-module import (tests run both ways)
    from .slot_pool import SlotPool, SlotTimeoutError
    from .redaction import gate_span, redact
    from .spans import Span
except ImportError:  # pragma: no cover
    from slot_pool import SlotPool, SlotTimeoutError  # type: ignore[no-redef]
    from redaction import gate_span, redact
    from spans import Span

MODEL_ALIASES = {
    "jev": "typesafe/jev-1.16",
    "liquid": "liquid/d1.3",
    "gemini": "google/gemini-decision-2",
    "perplexity": "perplexity/pplx-decider-v1.3:free",
    "decider": "perplexity/pplx-decider-v1.3:free",
}
PRIMARY_MODEL = MODEL_ALIASES["jev"]
FALLBACK_MODEL = MODEL_ALIASES["perplexity"]
DEFAULT_CONCURRENCY = 8
MAX_CONCURRENCY = 32


def resolve_model(name: str | None, default: str) -> str:
    """Alias or full OpenRouter id; empty/None -> default."""
    if not name:
        return default
    return MODEL_ALIASES.get(name.strip().lower(), name.strip())


def _env(name: str) -> str | None:
    """KEEP_RECEIPTS_<name> wins; legacy JEV_<name> still honored."""
    for prefix in ("KEEP_RECEIPTS_", "JEV_"):
        raw = os.environ.get(f"{prefix}{name}")
        if raw is not None and raw.strip():
            return raw.strip()
    return None


def _env_concurrency_opt() -> int | None:
    raw = _env("CONCURRENCY")
    if not raw:
        return None
    try:
        return max(1, min(MAX_CONCURRENCY, int(raw)))
    except ValueError:
        return None


def _env_concurrency() -> int:
    val = _env_concurrency_opt()
    return DEFAULT_CONCURRENCY if val is None else val
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_BATCH_SIZE = 50  # plan: parallel batches of 40-60 borderline spans
MAX_BATCH_SIZE = 60
DEFAULT_TIMEOUT_S = 10.0

AXES = ("relevance_to_current", "load_bearing")

_RUBRICS = {
    "relevance_to_current": (
        "How relevant is this span to the current work in the highlight? "
        "0 = unrelated or superseded, 9 = directly needed right now."
    ),
    "load_bearing": (
        "How load-bearing is this span for future work? 0 = disposable "
        "chatter, 9 = a constraint, decision, identifier, exact error or "
        "fact that would be costly or impossible to reconstruct."
    ),
}
_SECRET_PROMPT = "Does this excerpt contain a secret, credential or private key?"


class ScorerUnavailable(Exception):
    """Backend cannot score (no key, timeout, HTTP error, bad response).
    The fallback chain catches this and moves on. `status` carries the
    HTTP status when known so 429 backoff can tell rate limits apart."""

    def __init__(self, message: str = "", status: int | None = None,
                 retry_after: float | None = None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


@dataclass
class ScoreResult:
    # span_id -> (relevance 0..1, load_bearing 0..1)
    scores: dict[str, tuple[float, float]]
    backend: str
    # span_id -> P(secret) when the noul question was asked
    secret_probability: dict[str, float] = field(default_factory=dict)
    usage: dict = field(default_factory=dict)
    attempts: list[str] = field(default_factory=list)  # backends tried, in order
    # Quality flags (see shell/flags.py shape): batch fallbacks etc.
    flags: list[dict] = field(default_factory=list)
    batch_stats: dict = field(default_factory=dict)


class Scorer:
    """Interface: score borderline spans against a highlight."""

    name = "abstract"

    def score(
        self, spans: list[Span], highlight_text: str, highlight_version: str = ""
    ) -> ScoreResult:
        raise NotImplementedError


# --------------------------------------------------------------------------
# Request builder / response parser (pure functions, unit-tested offline)
# --------------------------------------------------------------------------

_LEVELS = {
    "relevance_to_current": [
        "0 unrelated or superseded", "1", "2", "3", "4 partly relevant",
        "5", "6", "7", "8", "9 directly needed right now"],
    "load_bearing": [
        "0 disposable chatter", "1", "2", "3", "4 useful context",
        "5", "6", "7 constraint/decision/identifier", "8",
        "9 costly or impossible to reconstruct"],
}


def build_request(
    model: str,
    spans: list[Span],
    highlight_text: str,
    highlight_version: str = "",
    include_secret_question: bool = False,
) -> dict:
    """One Decisions API request, real wire shape verified live
    2026-12-26: {model, state, questions: {key: {type, instructions,
    criteria}}}. State carries highlight once + labeled gated excerpts;
    two score questions per span (10 criteria levels = 0..9)."""
    gated_highlight = redact(highlight_text).text
    parts = [f"CURRENT WORK HIGHLIGHT:\n{gated_highlight}", "", "SPANS:"]
    questions: dict[str, dict] = {}
    for span in spans:
        gated = gate_span(span)
        parts.append(f"[{span.id} kind={span.kind} pos={span.position}]\n"
                     f"{gated.text}")
        for axis in AXES:
            questions[f"{span.id}__{axis}"] = {
                "type": "score",
                "instructions": (
                    f"For span {span.id} in the state: {_RUBRICS[axis]}"),
                "criteria": _LEVELS[axis],
            }
        if include_secret_question:
            questions[f"{span.id}__secret_detection"] = {
                "type": "noul",
                "instructions": f"For span {span.id}: {_SECRET_PROMPT}",
            }
    return {"model": model, "state": "\n\n".join(parts),
            "questions": questions}


def _as_float(value, label: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ScorerUnavailable(f"invalid {label}") from exc
    if not math.isfinite(number):
        raise ScorerUnavailable(f"non-finite {label}")
    return number


def _expected_value(answer: dict) -> float:
    """Probability-weighted expected value on the 0..9 rubric scale."""
    pairs: list[tuple[float, float]] = []
    dist = answer.get("distribution")
    if isinstance(dist, dict) and dist:
        pairs = [(_as_float(k, "distribution level"),
                  _as_float(v, "distribution probability"))
                 for k, v in dist.items()]
    elif isinstance(answer.get("probabilities"), dict) and answer["probabilities"]:
        pairs = [(_as_float(k, "probability level"),
                  _as_float(v, "probability value"))
                 for k, v in answer["probabilities"].items()]
    elif isinstance(answer.get("probabilities"), list) and answer["probabilities"]:
        pairs = [(float(i), _as_float(p, "probability value"))
                 for i, p in enumerate(answer["probabilities"])]
    elif isinstance(answer.get("options"), list) and answer["options"]:
        for option in answer["options"]:
            if not isinstance(option, dict) or "value" not in option or "probability" not in option:
                raise ScorerUnavailable("option answer is missing value/probability")
            pairs.append((_as_float(option["value"], "option value"),
                          _as_float(option["probability"], "option probability")))
    elif "score" in answer:
        return _as_float(answer["score"], "score")
    else:
        raise ScorerUnavailable(f"answer has no distribution: {sorted(answer)}")
    total = sum(p for _, p in pairs)
    if total <= 0:
        raise ScorerUnavailable("answer probabilities sum to zero")
    return sum(v * p for v, p in pairs) / total


def _noul_probability(answer: dict) -> float:
    try:
        if "noul" in answer:
            return _as_float(answer["noul"], "noul probability")
        if "probability_yes" in answer:
            return _as_float(answer["probability_yes"], "probability_yes")
        dist = answer.get("distribution")
        if isinstance(dist, dict) and dist:
            yes = sum(_as_float(v, "distribution probability")
                      for k, v in dist.items()
                      if str(k).lower() in ("yes", "true", "1"))
            total = sum(_as_float(v, "distribution probability")
                        for v in dist.values())
            if total > 0:
                return yes / total
        if "answer" in answer:
            return 1.0 if str(answer["answer"]).lower() in ("yes", "true") else 0.0
    except ScorerUnavailable:
        raise
    except (TypeError, ValueError, KeyError) as exc:
        raise ScorerUnavailable("malformed noul answer") from exc
    raise ScorerUnavailable(f"noul answer not understood: {sorted(answer)}")


def parse_response(payload: dict, span_ids: list[str]) -> ScoreResult:
    """Parse a Decisions response into normalized 0..1 scores.
    Raises ScorerUnavailable on malformed or incomplete responses, so
    the fallback chain never silently scores a span 0."""
    if not isinstance(payload, dict):
        raise ScorerUnavailable("response is not a JSON object")
    raw = payload.get("answers")
    if isinstance(raw, dict):
        answers = [{"id": k, **(v if isinstance(v, dict) else {"score": v})}
                   for k, v in raw.items()]
    elif isinstance(raw, list):
        answers = raw
    else:
        raise ScorerUnavailable("response has no answers list")
    by_id = {a.get("id"): a for a in answers if isinstance(a, dict)}

    scores: dict[str, tuple[float, float]] = {}
    secret: dict[str, float] = {}
    for span_id in span_ids:
        values = []
        for axis in AXES:
            answer = by_id.get(f"{span_id}__{axis}") or by_id.get(f"{span_id}:{axis}")
            if answer is None:
                raise ScorerUnavailable(f"missing answer for {span_id}:{axis}")
            try:
                values.append(min(1.0, max(0.0, _expected_value(answer) / 9.0)))
            except ScorerUnavailable:
                raise
            except (TypeError, ValueError, KeyError) as exc:
                raise ScorerUnavailable(
                    f"malformed answer for {span_id}:{axis}") from exc
        scores[span_id] = (values[0], values[1])
        noul = by_id.get(f"{span_id}__secret_detection") or by_id.get(f"{span_id}:secret_detection")
        if noul is not None:
            secret[span_id] = min(1.0, max(0.0, _noul_probability(noul)))
    usage = payload.get("usage")
    return ScoreResult(scores=scores, backend="", secret_probability=secret,
                       usage=usage if isinstance(usage, dict) else {})


def chunked(spans: list[Span], batch_size: int = DEFAULT_BATCH_SIZE):
    if not 1 <= batch_size <= MAX_BATCH_SIZE:
        raise ValueError(f"batch_size must be 1..{MAX_BATCH_SIZE}, got {batch_size}")
    for i in range(0, len(spans), batch_size):
        yield spans[i : i + batch_size]


# --------------------------------------------------------------------------
# Persistent HTTP transport
# --------------------------------------------------------------------------

class PersistentTransport:
    """One reused http.client connection per backend (keep-alive across
    batches). Reconnects once if the pooled connection went stale.
    `connection_factory` is injectable for tests; no network in tests."""

    def __init__(self, base_url: str = DEFAULT_BASE_URL,
                 timeout: float = DEFAULT_TIMEOUT_S,
                 connection_factory=None):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._factory = connection_factory or self._default_factory
        self._conn = None
        parts = urlsplit(self.base_url)
        self._scheme = parts.scheme or "https"
        if self._scheme != "https" and connection_factory is None:
            raise ValueError("base_url must use https")
        self._host = parts.hostname
        self._port = parts.port
        self._prefix = parts.path.rstrip("/")

    def _default_factory(self):
        return http.client.HTTPSConnection(
            self._host, self._port, timeout=self.timeout)

    def _connection(self):
        if self._conn is None:
            self._conn = self._factory()
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None

    def post_json(self, path: str, body: dict, headers: dict) -> dict:
        data = json.dumps(body).encode("utf-8")
        last_exc: Exception | None = None
        for attempt in (1, 2):  # second attempt only after a stale-conn drop
            conn = self._connection()
            try:
                conn.request("POST", self._prefix + path, body=data,
                             headers={**headers,
                                      "Content-Type": "application/json",
                                      "Content-Length": str(len(data))})
                resp = conn.getresponse()
                raw = resp.read()
            except (TimeoutError, OSError, http.client.HTTPException) as exc:
                self.close()
                last_exc = exc
                if isinstance(exc, TimeoutError) or attempt == 2:
                    break
                continue
            if resp.status >= 400:
                retry_after: float | None = None
                if resp.status == 429:
                    raw_ra = resp.getheader("Retry-After")
                    if raw_ra:
                        try:
                            val = float(raw_ra.strip())
                            if 0.0 <= val <= 30.0:
                                retry_after = val
                        except ValueError:
                            pass
                # Body may echo request data; do not include it in errors.
                raise ScorerUnavailable(f"decisions API HTTP {resp.status}",
                                        status=resp.status,
                                        retry_after=retry_after)
            try:
                return json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                raise ScorerUnavailable("decisions API returned non-JSON") from exc
        raise ScorerUnavailable(
            f"decisions API unreachable: {type(last_exc).__name__}"
        ) from last_exc


# --------------------------------------------------------------------------
# Backends
# --------------------------------------------------------------------------

class OpenRouterDecisionsScorer(Scorer):
    """Parallel batch dispatch (2026-12-26): batches of <=60 spans run
    concurrently in a bounded thread pool (default 8, env
    KEEP_RECEIPTS_CONCURRENCY, max 32). Results merge in input batch order, so
    decisions are identical to sequential on the same responses.
    Any failed batch (after 429 backoff) raises ScorerUnavailable for the
    whole call. FallbackScorer then retries the same spans on the next
    model, so one backend's failure never mixes model and heuristic
    scores under one backend name. Each worker thread gets its own
    transport connection unless a transport is injected (tests)."""

    def __init__(self, model: str, base_url: str = DEFAULT_BASE_URL,
                 timeout: float = DEFAULT_TIMEOUT_S,
                 batch_size: int = DEFAULT_BATCH_SIZE,
                 include_secret_question: bool = False,
                 transport=None, api_key: str | None = None,
                 concurrency: int | None = None,
                 max_retries_429: int = 3, sleep=time.sleep,
                 slot_pool: SlotPool | None = None,
                 slot_timeout: float = 10.0):
        self.model = resolve_model(model, model)
        self.name = self.model
        self.base_url = base_url
        self.timeout = timeout
        self.batch_size = batch_size
        self.include_secret_question = include_secret_question
        self._injected_transport = transport
        self.concurrency = max(1, min(MAX_CONCURRENCY,
                                      concurrency or _env_concurrency()))
        self.max_retries_429 = max_retries_429
        self._sleep = sleep
        self._slot_pool = slot_pool
        self._slot_timeout = max(0.05, float(slot_timeout))
        self._local = threading.local()
        # Explicit api_key is for tests only; production reads env at call
        # time so a rotated key is picked up and nothing is stored long.
        self._api_key_override = api_key

    def _key(self) -> str:
        key = self._api_key_override or os.environ.get("OPENROUTER_API_KEY", "")
        if not key:
            raise ScorerUnavailable("OPENROUTER_API_KEY not set")
        return key

    def _thread_transport(self):
        if self._injected_transport is not None:
            return self._injected_transport
        if not hasattr(self._local, "transport"):
            self._local.transport = PersistentTransport(
                self.base_url, self.timeout)
        return self._local.transport

    def _post_with_slot(self, request: dict, headers: dict) -> dict:
        if self._slot_pool is None:
            return self._thread_transport().post_json(
                "/decisions", request, headers)
        try:
            with self._slot_pool.slot(timeout=self._slot_timeout):
                return self._thread_transport().post_json(
                    "/decisions", request, headers)
        except SlotTimeoutError as exc:
            raise ScorerUnavailable(str(exc), status=429) from exc
        except OSError as exc:
            raise ScorerUnavailable(f"slot pool unavailable: {exc}") from exc

    def _score_batch(self, batch, highlight_text, highlight_version, headers):
        request = build_request(
            self.model, batch, highlight_text, highlight_version,
            include_secret_question=self.include_secret_question)
        delay = 0.5
        for attempt in range(self.max_retries_429 + 1):
            try:
                payload = self._post_with_slot(request, headers)
                return parse_response(payload, [s.id for s in batch])
            except ScorerUnavailable as exc:
                if exc.status == 429 and attempt < self.max_retries_429:
                    wait = delay
                    if exc.retry_after is not None:
                        wait = min(self.timeout, max(delay, exc.retry_after))
                    if self._sleep is time.sleep:
                        wait += random.uniform(0.0, 0.25 * wait)
                    self._sleep(wait)
                    delay *= 2
                    continue
                raise

    def score(self, spans, highlight_text, highlight_version=""):
        if not spans:
            return ScoreResult(scores={}, backend=self.name)
        headers = {"Authorization": f"Bearer {self._key()}"}
        batches = list(chunked(spans, self.batch_size))
        workers = max(1, min(self.concurrency, len(batches)))
        if workers == 1:
            outcomes = []
            for batch in batches:
                try:
                    outcomes.append(self._score_batch(
                        batch, highlight_text, highlight_version, headers))
                except ScorerUnavailable as exc:
                    outcomes.append(exc)
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(self._score_batch, batch,
                                       highlight_text, highlight_version,
                                       headers) for batch in batches]
                # Collect in batch order: deterministic merge regardless
                # of completion order.
                outcomes = []
                for fut in futures:
                    try:
                        outcomes.append(fut.result())
                    except ScorerUnavailable as exc:
                        outcomes.append(exc)
        merged: dict[str, tuple[float, float]] = {}
        secret: dict[str, float] = {}
        usage: dict[str, float] = {}
        failures = 0
        for outcome in outcomes:
            if isinstance(outcome, ScorerUnavailable):
                failures += 1
        if failures:
            first = next(o for o in outcomes if isinstance(o, ScorerUnavailable))
            raise ScorerUnavailable(
                f"{self.model} failed on {failures}/{len(batches)} batches: {first}",
                status=first.status) from first
        for outcome in outcomes:
            assert not isinstance(outcome, ScorerUnavailable)
            merged.update(outcome.scores)
            secret.update(outcome.secret_probability)
            for k, v in (outcome.usage or {}).items():
                if isinstance(v, (int, float)):
                    usage[k] = usage.get(k, 0) + v
        # Deterministic output order = input span order.
        ordered = {s.id: merged[s.id] for s in spans}
        return ScoreResult(
            scores=ordered, backend=self.name, secret_probability=secret,
            usage=usage,
            batch_stats={"batches": len(batches), "concurrency": workers,
                         "batch_failures": 0,
                         "batch_size": self.batch_size})


_WORD = re.compile(r"[a-z0-9_./-]{3,}")
_STOP = frozenset(
    "the and for with that this from are was were has have had not but "
    "you your our their its into over under then than when what which "
    "current work intent".split()
)
_CONSTRAINT = re.compile(
    r"(?i)\b(never|always|must|do not|don't|constraint|decided|require[sd]?|"
    r"only use|no longer|ruled out|pinned|exactly)\b"
)
_ERROR = re.compile(
    r"(?i)\b(error|exception|traceback|failed|failure|panic|fatal|"
    r"assert\w*|exit code [1-9])\b"
)
_IDENT = re.compile(r"\b(?:[A-Za-z_][\w]*[/.][\w./-]+|\w+-\d[\w-]*|v?\d+\.\d+\.\d+)\b")


def _terms(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.lower()) if w not in _STOP]


class HeuristicScorer(Scorer):
    """Offline deterministic scorer: highlight term overlap (saturated TF,
    BM25-flavoured) for relevance; constraint/error/identifier markers
    and kind for load-bearing. No network, no key, always available --
    the floor of the fallback chain, and the pipeline's offline mode."""

    name = "heuristic"

    def score(self, spans, highlight_text, highlight_version=""):
        highlight_terms = set(_terms(highlight_text))
        scores: dict[str, tuple[float, float]] = {}
        n = max(1, len(spans))
        for span in spans:
            terms = _terms(span.text)
            if highlight_terms and terms:
                hits = sum(1 for t in terms if t in highlight_terms)
                # Saturating: a few on-topic hits matter, keyword stuffing
                # in a huge log does not keep helping.
                overlap = hits / (hits + 6.0)
                coverage = len(highlight_terms & set(terms)) / len(highlight_terms)
                relevance = 0.65 * overlap + 0.35 * coverage
            else:
                relevance = 0.1
            # Mild recency: later spans are likelier still live.
            relevance += 0.1 * (span.position / n if span.position else 0.0)
            if span.kind == "user_turn":
                relevance += 0.15

            load = 0.1
            if _CONSTRAINT.search(span.text):
                load += 0.55
            if _ERROR.search(span.text):
                load += 0.4
            if _IDENT.search(span.text):
                load += 0.15
            if span.kind == "user_turn":
                load += 0.2
            if span.kind == "tool" and len(span.text) > 4000:
                load -= 0.05  # bulk tool output is usually re-runnable
            scores[span.id] = (
                round(min(1.0, max(0.0, relevance)), 4),
                round(min(1.0, max(0.0, load)), 4),
            )
        return ScoreResult(scores=scores, backend=self.name)


class FallbackScorer(Scorer):
    """primary -> fallback -> heuristic. A backend that raises
    ScorerUnavailable (timeout, HTTP error, no key, malformed response)
    hands the whole batch set to the next; heuristic never raises, so
    scoring always produces a result and never silently drops spans."""

    def __init__(self, backends: list[Scorer]):
        if not backends:
            raise ValueError("FallbackScorer needs at least one backend")
        self.backends = backends
        self.name = "fallback(" + "->".join(b.name for b in backends) + ")"

    def score(self, spans, highlight_text, highlight_version=""):
        attempts: list[str] = []
        last_exc: Exception | None = None
        for backend in self.backends:
            attempts.append(backend.name)
            try:
                result = backend.score(spans, highlight_text, highlight_version)
            except ScorerUnavailable as exc:
                last_exc = exc
                continue
            result.attempts = attempts
            return result
        raise ScorerUnavailable(f"all backends failed: {attempts}") from last_exc


def default_scorer(base_url: str = DEFAULT_BASE_URL,
                   timeout: float = DEFAULT_TIMEOUT_S,
                   include_secret_question: bool = False,
                   primary: str | None = None,
                   fallback: str | None = None,
                   concurrency: int | None = None,
                   api_key: str | None = None,
                   global_concurrency: int | None = None,
                   lock_dir: str | None = None) -> FallbackScorer:
    """Shortlist chain, configurable without code edits:

      KEEP_RECEIPTS_MODEL_PRIMARY / KEEP_RECEIPTS_MODEL_FALLBACK   alias (jev, liquid,
        gemini, perplexity) or full OpenRouter id
      KEEP_RECEIPTS_CONCURRENCY                          parallel batches (default 8)
      KEEP_RECEIPTS_GLOBAL_CONCURRENCY                   cross-process cap (default 8)
      OPENROUTER_API_KEY                       key; absent -> heuristic

    Precedence: KEEP_RECEIPTS_* env > JEV_* env > explicit config defaults > built-in defaults.
    Defaults: jev primary (fastest), perplexity decider free fallback.
    Quality-first users set KEEP_RECEIPTS_MODEL_PRIMARY=liquid; Gemini fans set
    gemini. Cost differences are fractions of a cent per compaction.

    Second-opinion spot-check (spec, not wired): KEEP_RECEIPTS_SECOND_OPINION=<alias>
    would re-score a deterministic 1-in-10 sample of borderline spans
    with that model and emit model_disagreement flags where axes differ
    by >=0.45. Cheap (~10% extra excerpts) but adds a second failure
    surface; enable after real-data recall ground truth exists. The
    heuristic-vs-model disagreement flag covers the same signal free.
    """
    primary_model = resolve_model(
        _env("MODEL_PRIMARY") or primary, PRIMARY_MODEL)
    fallback_model = resolve_model(
        _env("MODEL_FALLBACK") or fallback, FALLBACK_MODEL)
    eff_concurrency = _env_concurrency_opt() or concurrency
    raw_global = os.environ.get("KEEP_RECEIPTS_GLOBAL_CONCURRENCY")
    eff_global: int | None = global_concurrency
    if raw_global:
        try:
            eff_global = max(1, min(MAX_CONCURRENCY, int(raw_global)))
        except ValueError:
            pass
    pool = SlotPool(max_slots=eff_global or DEFAULT_CONCURRENCY, lock_dir=lock_dir)
    return FallbackScorer([
        OpenRouterDecisionsScorer(
            primary_model, base_url, timeout,
            include_secret_question=include_secret_question,
            api_key=api_key,
            concurrency=eff_concurrency,
            slot_pool=pool),
        OpenRouterDecisionsScorer(
            fallback_model, base_url, timeout,
            include_secret_question=include_secret_question,
            api_key=api_key,
            concurrency=eff_concurrency,
            slot_pool=pool),
        HeuristicScorer(),
    ])
