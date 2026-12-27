#!/usr/bin/env python3
"""Verify Blood compact-core against the REAL upstream jev-compact Python.

Run this on a normal machine (omarchy-max) where executing upstream code
is allowed. It was written in an environment where the upstream clone
failed an execution-risk check and was read as text only, so the adapter
below is derived from reading the source, not from running it. If the
upstream API has moved, this script fails with an instructive message
instead of guessing.

One command (from the jev-compact-blood staging root, adjust --upstream):

    python3 tools/verify_upstream_parity.py --upstream ~/jev-compact --fixtures fixtures --blood ./compact-core

What it does per fixture (fixtures/*.input.json, 12 expected):
  1. Runs the fixture through upstream jev_compact.compact.compact()
     using a fixed-score scorer built from the fixture's pre-scored
     relevance/load_bearing values (same pattern as upstream
     tests/test_compact.py FixedScorer). No network, no API key:
     JevScorer/resolve are never touched.
  2. Runs the same fixture file through the Blood binary.
  3. Semantically diffs upstream vs Blood vs the fixture's
     *.expected.json, with the same comparison as tools/parity.py:
     kept_ids, dropped_ids, tombstones, decisions, tokens_before,
     tokens_after, text exact; stats spans/kept/tombstone_runs exact;
     stats.ratio within 0.001.

A fixture passes only if all three agree. Headline prints N/12 plus
upstream-vs-blood, upstream-vs-expected, and blood-vs-expected
subcounts, so a failure localizes: if blood-vs-expected is 12/12 but
upstream-vs-expected is not, the reference-from-spec misread upstream;
if upstream-vs-expected is 12/12 but blood is not, the Blood port
diverges. Exit 0 only on a full pass, 1 on any diff, 2 on setup or
adapter-shape errors.

Malformed fixture note: upstream has no JSON input layer, so there is
no upstream schema validation to test. For an expected-error fixture,
"upstream rejects" means the adapter conversion below (float() on
scores, required keys) raises before compact() is called, or compact()
itself raises; the output says which. Blood must exit nonzero with
empty stdout. So the honest claim after a green run is 11 semantic
fixtures through upstream compact() plus 1 malformed-rejection fixture
through the adapter and Blood.

--dry-run validates arguments, paths, and the fixture list and prints
the adapter mapping WITHOUT importing upstream code or running Blood.
"""

from __future__ import annotations

import argparse
import importlib
import inspect
import json
import pathlib
import subprocess
import sys

# ---------------------------------------------------------------------------
# TODO-CONFIG: upstream API shape, derived by reading the source as text
# on 2026-12-26 (clone never executed in the authoring environment).
# If upstream renames anything, fix it HERE and in the ADAPTER section.
#
# Layout (pyproject.toml: setuptools, packages under src/, Python >=3.11,
# stdlib only, name "jev-compact", version "0.1.0"):
#   <checkout>/src/jev_compact/{__init__,compact,spans,highlight,scorer}.py
#   __init__.py exports only __version__; import submodules directly,
#   as upstream tests do: `from jev_compact import compact, highlight, ...`
#
# jev_compact.compact:
#   compact(spans: list[Span], highlight: Highlight, scorer: Scorer,
#           budget_tokens: int, tail_keep: int = TAIL_KEEP) -> CompactResult
#   CompactResult dataclass fields: text, kept_ids, tombstoned
#     (list[tuple[range_str, receipt_str]]), dropped_ids, tokens_before,
#     tokens_after, stats (dict: spans, kept, tombstone_runs, ratio).
#     NOTE: no `decisions` field upstream; the adapter synthesizes it
#     from kept_ids in input order, matching tools/reference.py.
#   Constants: TAIL_KEEP=4, PIN_LOAD=0.8, W_REL=0.65, W_LOAD=0.35,
#     TOMBSTONE_TOKENS=12. compact() reads highlight.text only.
#     Scores are NOT clamped upstream (tools/reference.py clamps;
#     fixtures all sit in [0, 1], so that divergence is untested).
#
# jev_compact.spans:
#   Span(id: str, kind: str, text: str, turn_index: int,
#        token_est: int = 0, meta: dict = {})  -- preview is a property
#   est_tokens(text: str) -> int = max(1, len(text) // 4)
#     NOTE: Span default token_est is 0; segment() sets est_tokens(text).
#     Fixtures without token_est therefore get est_tokens(text) here,
#     mirroring segment(), not the dataclass default.
#
# jev_compact.highlight:
#   Highlight(text: str, keywords: frozenset[str], tail_span_ids: list[str])
#     Keywords/tail ids only matter to real scorers; the fixed scorer
#     ignores the highlight, so empty values are passed.
#
# jev_compact.scorer:
#   Scorer protocol: score(span, highlight) -> (relevance, load_bearing)
#   compact() parallelizes only if scorer.parallel_ok is truthy and the
#     head has >= 8 spans; the fixed scorer deliberately has no
#     parallel_ok attribute, keeping runs sequential and deterministic.
# ---------------------------------------------------------------------------

UPSTREAM_PACKAGE = "jev_compact"
UPSTREAM_SRC_SUBDIR = "src"  # <checkout>/src/jev_compact/...
EXPECTED_CONSTANTS = {
    "TAIL_KEEP": 4,
    "PIN_LOAD": 0.8,
    "W_REL": 0.65,
    "W_LOAD": 0.35,
    "TOMBSTONE_TOKENS": 12,
}
COMPARE_KEYS = [
    "kept_ids",
    "dropped_ids",
    "tombstones",
    "decisions",
    "tokens_before",
    "tokens_after",
    "text",
]
RATIO_TOLERANCE = 0.001
BLOOD_TIMEOUT_S = 30


class AdapterError(RuntimeError):
    """Upstream shape does not match the TODO-CONFIG above. Fix the
    adapter section; do not paper over it."""


class UpstreamSideError(RuntimeError):
    """Fixture rejected/raised on the upstream side. `phase` is
    'adapter conversion' (before compact() was called) or
    'upstream compact()' itself, so malformed-fixture results are
    never overstated as upstream schema validation."""

    def __init__(self, phase: str, original: Exception):
        super().__init__(f"{phase}: {type(original).__name__}: {original}")
        self.phase = phase
        self.original = original


# ---------------------------------------------------------------------------
# ADAPTER: fixture JSON <-> upstream objects. Everything upstream-specific
# lives in this section.
# ---------------------------------------------------------------------------


def resolve_package_parent(checkout: pathlib.Path) -> pathlib.Path:
    """Find the directory to put on sys.path so `import jev_compact`
    loads from this checkout. Checks <checkout>/src then <checkout>
    itself (in case --upstream points at src/ or an installed tree)."""
    candidates = [checkout / UPSTREAM_SRC_SUBDIR, checkout]
    for cand in candidates:
        if (cand / UPSTREAM_PACKAGE / "compact.py").is_file():
            return cand
    searched = "\n".join(f"  {c / UPSTREAM_PACKAGE / 'compact.py'}" for c in candidates)
    raise AdapterError(
        f"cannot find upstream package under {checkout}. Looked for:\n{searched}\n"
        "Expected a jev-compact checkout with src/jev_compact/compact.py "
        "(see TODO-CONFIG at the top of this script). Pass the checkout "
        "root via --upstream."
    )


def load_upstream(checkout: pathlib.Path):
    """Import upstream modules from the given checkout and verify the
    shape the adapter relies on. Returns (compact_mod, spans_mod,
    highlight_mod, package_file)."""
    parent = resolve_package_parent(checkout)
    already = sys.modules.get(UPSTREAM_PACKAGE)
    if already is not None:
        loaded_from = pathlib.Path(getattr(already, "__file__", "") or "")
        if parent.resolve() not in loaded_from.resolve().parents:
            raise AdapterError(
                f"{UPSTREAM_PACKAGE} is already imported from {loaded_from}, "
                f"not from {parent}. Refusing to verify against the wrong "
                "copy; run in a fresh interpreter without PYTHONPATH "
                "pointing at another jev-compact."
            )
    sys.path.insert(0, str(parent))
    try:
        pkg = importlib.import_module(UPSTREAM_PACKAGE)
        compact_mod = importlib.import_module(f"{UPSTREAM_PACKAGE}.compact")
        spans_mod = importlib.import_module(f"{UPSTREAM_PACKAGE}.spans")
        highlight_mod = importlib.import_module(f"{UPSTREAM_PACKAGE}.highlight")
    except Exception as exc:
        raise AdapterError(
            f"importing {UPSTREAM_PACKAGE} from {parent} failed: "
            f"{type(exc).__name__}: {exc}. Check the checkout is complete "
            "and Python is >= 3.11 (pyproject requires-python)."
        ) from exc

    pkg_file = pathlib.Path(getattr(pkg, "__file__", "") or "")
    if parent.resolve() not in pkg_file.resolve().parents:
        raise AdapterError(
            f"imported {UPSTREAM_PACKAGE} from {pkg_file}, expected it "
            f"under {parent}. Something earlier on sys.path shadowed the "
            "checkout; fix PYTHONPATH and rerun."
        )

    for mod, names in [
        (compact_mod, ["compact"]),
        (spans_mod, ["Span", "est_tokens"]),
        (highlight_mod, ["Highlight"]),
    ]:
        for name in names:
            if not callable(getattr(mod, name, None)):
                raise AdapterError(
                    f"{mod.__name__}.{name} is missing or not callable. "
                    "Upstream API has moved since the TODO-CONFIG at the "
                    "top of this script was written from source reading; "
                    "update the adapter section to the new shape."
                )

    params = list(inspect.signature(compact_mod.compact).parameters)
    expected_params = ["spans", "highlight", "scorer", "budget_tokens", "tail_keep"]
    if params[: len(expected_params)] != expected_params:
        raise AdapterError(
            f"jev_compact.compact.compact signature is ({', '.join(params)}), "
            f"adapter expects ({', '.join(expected_params)}). Update the "
            "ADAPTER section; do not guess argument order."
        )
    return compact_mod, spans_mod, highlight_mod, pkg_file


class FixedScorer:
    """Pre-scored fixture values, keyed by span id. Mirrors the
    FixedScorer test double in upstream tests/test_compact.py.
    Deliberately no parallel_ok attribute: sequential, deterministic."""

    def __init__(self, table: dict[str, tuple[float, float]]):
        self._table = table

    def score(self, span, highlight) -> tuple[float, float]:
        return self._table[span.id]


def _require_number(value, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{what} must be a number, got {value!r}")
    return float(value)


def _require_int(value, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{what} must be an int, got {value!r}")
    return value


def run_upstream(mods, fixture: dict) -> dict:
    """One fixture through upstream compact(), normalized to the same
    dict shape Blood and *.expected.json use. Raises on malformed
    fixture input (adapter conversion) or upstream errors."""
    compact_mod, spans_mod, highlight_mod, _ = mods
    try:
        return _run_upstream_inner(compact_mod, spans_mod, highlight_mod, fixture)
    except AdapterError:
        raise
    except UpstreamSideError:
        raise
    except Exception as exc:
        raise UpstreamSideError("adapter conversion", exc) from exc


def _run_upstream_inner(compact_mod, spans_mod, highlight_mod, fixture: dict) -> dict:
    budget = _require_int(fixture["budget_tokens"], "budget_tokens")
    tail_keep = _require_int(fixture.get("tail_keep", EXPECTED_CONSTANTS["TAIL_KEEP"]), "tail_keep")
    highlight_text = str(fixture.get("highlight_text", ""))

    spans = []
    table: dict[str, tuple[float, float]] = {}
    for idx, sp in enumerate(fixture["spans"]):
        span_id = str(sp["id"])
        if span_id in table:
            raise AdapterError(
                f"duplicate span id {span_id!r} in fixture; upstream "
                "keep/tail logic and the fixed scorer are id-keyed, so "
                "this fixture shape is not verifiable as-is."
            )
        text = str(sp.get("text", ""))
        token_est = (
            _require_int(sp["token_est"], f"{span_id}.token_est")
            if "token_est" in sp
            else spans_mod.est_tokens(text)
        )
        # Raw scores, no clamping: upstream compact() does not clamp.
        table[span_id] = (
            _require_number(sp["relevance"], f"{span_id}.relevance"),
            _require_number(sp["load_bearing"], f"{span_id}.load_bearing"),
        )
        spans.append(
            spans_mod.Span(
                id=span_id,
                kind=str(sp.get("kind", "other")),
                text=text,
                turn_index=idx,
                token_est=token_est,
            )
        )

    highlight = highlight_mod.Highlight(
        text=highlight_text, keywords=frozenset(), tail_span_ids=[]
    )
    try:
        result = compact_mod.compact(
            spans, highlight, FixedScorer(table),
            budget_tokens=budget, tail_keep=tail_keep,
        )
    except Exception as exc:
        raise UpstreamSideError("upstream compact()", exc) from exc

    for field in ["text", "kept_ids", "tombstoned", "dropped_ids",
                  "tokens_before", "tokens_after", "stats"]:
        if not hasattr(result, field):
            raise AdapterError(
                f"CompactResult has no {field!r} field; upstream result "
                "shape changed. Update the ADAPTER normalization."
            )
    kept_ids = list(result.kept_ids)
    kept_set = set(kept_ids)
    return {
        "kept_ids": kept_ids,
        "dropped_ids": list(result.dropped_ids),
        "tombstones": [
            {"range": rng, "receipt": receipt} for rng, receipt in result.tombstoned
        ],
        # Synthesized: upstream CompactResult has no decisions field.
        "decisions": [
            {"id": sp.id, "decision": "keep" if sp.id in kept_set else "tombstone"}
            for sp in spans
        ],
        "tokens_before": result.tokens_before,
        "tokens_after": result.tokens_after,
        "stats": dict(result.stats),
        "text": result.text,
    }


# ---------------------------------------------------------------------------
# Blood side + semantic comparison (same semantics as tools/parity.py)
# ---------------------------------------------------------------------------


def run_blood(binary: pathlib.Path, input_path: pathlib.Path):
    """Returns (returncode, stdout, stderr)."""
    proc = subprocess.run(
        [str(binary), str(input_path)],
        capture_output=True, text=True, timeout=BLOOD_TIMEOUT_S,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _short(value, limit: int = 400) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[:limit] + "...<truncated>"


def compare(a_name: str, a: dict, b_name: str, b: dict) -> list[str]:
    """Semantic diff, same fields/tolerance as tools/parity.py."""
    diffs = []
    for key in COMPARE_KEYS:
        if a.get(key) != b.get(key):
            if key == "text" and isinstance(a.get(key), str) and isinstance(b.get(key), str):
                ta, tb = a[key], b[key]
                at = next(
                    (i for i, (ca, cb) in enumerate(zip(ta, tb)) if ca != cb),
                    min(len(ta), len(tb)),
                )
                diffs.append(
                    f"text: {a_name} len={len(ta)} {b_name} len={len(tb)}, "
                    f"first diff at char {at}: "
                    f"{a_name}={ta[max(0, at - 40):at + 40]!r} "
                    f"{b_name}={tb[max(0, at - 40):at + 40]!r}"
                )
            else:
                diffs.append(f"{key}: {a_name}={_short(a.get(key))} {b_name}={_short(b.get(key))}")
    sa, sb = a.get("stats", {}), b.get("stats", {})
    for key in ["spans", "kept", "tombstone_runs"]:
        if sa.get(key) != sb.get(key):
            diffs.append(f"stats.{key}: {a_name}={sa.get(key)} {b_name}={sb.get(key)}")
    if abs(sa.get("ratio", -1) - sb.get("ratio", -2)) > RATIO_TOLERANCE:
        diffs.append(f"stats.ratio: {a_name}={sa.get('ratio')} {b_name}={sb.get('ratio')}")
    return diffs


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main(argv=None) -> int:
    here = pathlib.Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Verify Blood compact-core against upstream jev-compact "
                    "Python on the golden fixtures. See module docstring."
    )
    parser.add_argument("--upstream", required=True, type=pathlib.Path,
                        help="path to your jev-compact checkout root")
    parser.add_argument("--fixtures", type=pathlib.Path, default=here / "fixtures",
                        help="fixtures dir with *.input.json / *.expected.json "
                             f"(default: {here / 'fixtures'})")
    parser.add_argument("--blood", type=pathlib.Path, default=here / "compact-core",
                        help=f"Blood compact-core binary (default: {here / 'compact-core'})")
    parser.add_argument("--dry-run", action="store_true",
                        help="validate paths/fixtures and print the plan; "
                             "imports no upstream code, runs no binary")
    args = parser.parse_args(argv)

    # Resolve to absolute: pathlib strips a leading ./ and subprocess
    # would then search PATH for the Blood binary instead of running it.
    upstream = args.upstream.expanduser().resolve()
    fixtures_dir = args.fixtures.expanduser().resolve()
    blood = args.blood.expanduser().resolve()

    inputs = sorted(fixtures_dir.glob("*.input.json")) if fixtures_dir.is_dir() else []
    problems = []
    if not upstream.is_dir():
        problems.append(f"--upstream {upstream} is not a directory")
    if not fixtures_dir.is_dir():
        problems.append(f"--fixtures {fixtures_dir} is not a directory")
    elif not inputs:
        problems.append(f"no *.input.json fixtures in {fixtures_dir}")
    if not blood.is_file():
        problems.append(f"--blood {blood} is not a file")
    if problems:
        for problem in problems:
            print(f"error: {problem}", file=sys.stderr)
        return 2

    if args.dry_run:
        print("dry-run: no upstream code imported, Blood binary not run")
        print(f"  upstream checkout: {upstream}")
        try:
            print(f"  package parent:    {resolve_package_parent(upstream)}")
        except AdapterError as exc:
            print(f"  package parent:    UNRESOLVED\n{exc}")
        print(f"  fixtures:          {fixtures_dir} ({len(inputs)} inputs)")
        for inp in inputs:
            print(f"    {inp.name}")
        print(f"  blood binary:      {blood}")
        print("  adapter: jev_compact.compact.compact(spans, highlight, "
              "FixedScorer, budget_tokens, tail_keep) -- see TODO-CONFIG")
        return 0

    if sys.version_info < (3, 11):
        print(f"error: upstream requires Python >= 3.11, this is "
              f"{sys.version.split()[0]}", file=sys.stderr)
        return 2

    try:
        mods = load_upstream(upstream)
    except AdapterError as exc:
        print(f"adapter error: {exc}", file=sys.stderr)
        return 2
    compact_mod = mods[0]
    print(f"upstream: {mods[3]}")
    constants = {name: getattr(compact_mod, name, "<missing>") for name in EXPECTED_CONSTANTS}
    print(f"upstream constants: {constants}")
    if constants != EXPECTED_CONSTANTS:
        print("warning: upstream constants differ from the values the "
              "fixtures were generated with "
              f"({EXPECTED_CONSTANTS}); diffs below may reflect that, "
              "not a port bug.")

    passed = upstream_blood = upstream_expected = blood_expected = 0
    for inp in inputs:
        name = inp.name.replace(".input.json", "")
        expected_path = fixtures_dir / f"{name}.expected.json"
        if not expected_path.is_file():
            print(f"FAIL {name}: missing {expected_path.name}")
            continue
        expected = json.loads(expected_path.read_text(encoding="utf-8"))

        upstream_out, upstream_error = None, None
        try:
            fixture = json.loads(inp.read_text(encoding="utf-8"))
            upstream_out = run_upstream(mods, fixture)
        except AdapterError as exc:
            print(f"adapter error on {name}: {exc}", file=sys.stderr)
            return 2
        except Exception as exc:  # malformed fixture or upstream raise
            upstream_error = str(exc) if isinstance(exc, UpstreamSideError) \
                else f"{type(exc).__name__}: {exc}"

        try:
            code, stdout, stderr = run_blood(blood, inp)
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(f"FAIL {name}: Blood binary did not run: {exc}")
            if upstream_out is not None and not expected.get("error"):
                upstream_expected += not compare(
                    "upstream", upstream_out, "expected", expected)
            continue
        blood_out = None
        if code == 0:
            try:
                blood_out = json.loads(stdout)
            except json.JSONDecodeError as exc:
                print(f"FAIL {name}: Blood stdout is not JSON: {exc}")
                continue

        if expected.get("error"):
            blood_ok = code != 0 and stdout.strip() == ""
            upstream_ok = upstream_error is not None
            ok = blood_ok and upstream_ok
            print(f"{'PASS' if ok else 'FAIL'} {name} (expected error; "
                  f"blood exit={code} stdout={len(stdout)}B; "
                  f"upstream-side error: {upstream_error or 'NONE - it succeeded'})")
            passed += ok
            upstream_blood += ok
            upstream_expected += upstream_ok
            blood_expected += blood_ok
            continue

        if upstream_error is not None:
            print(f"FAIL {name}: upstream raised on a valid fixture: {upstream_error}")
            continue
        if blood_out is None:
            print(f"FAIL {name}: Blood exit={code} stderr={stderr.strip()[:400]}")
            continue

        d_ub = compare("upstream", upstream_out, "blood", blood_out)
        d_ue = compare("upstream", upstream_out, "expected", expected)
        d_be = compare("blood", blood_out, "expected", expected)
        upstream_blood += not d_ub
        upstream_expected += not d_ue
        blood_expected += not d_be
        if not d_ub and not d_ue and not d_be:
            print(f"PASS {name}")
            passed += 1
        else:
            print(f"FAIL {name}")
            for label, diffs in [("upstream vs blood", d_ub),
                                 ("upstream vs expected", d_ue),
                                 ("blood vs expected", d_be)]:
                for diff in diffs:
                    print(f"  [{label}] {diff}")

    total = len(inputs)
    print(f"parity: {passed}/{total}")
    print(f"  upstream vs blood:    {upstream_blood}/{total}")
    print(f"  upstream vs expected: {upstream_expected}/{total}")
    print(f"  blood vs expected:    {blood_expected}/{total}")
    if passed == total:
        print("Upstream parity verified on these fixtures. Record the "
              "date, upstream checkout commit, and Blood version in "
              "PARITY-STATUS.md before upgrading any public claim.")
        return 0
    print("Not verified. Subcounts localize the divergence: blood-vs-"
          "expected green but upstream-vs-expected red means the "
          "reference-from-spec misread upstream; the reverse means the "
          "Blood port diverges.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
