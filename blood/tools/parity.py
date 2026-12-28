#!/usr/bin/env python3
"""Parity: Blood compact-core vs Python shell reference outputs.

Covers both the pre-scored retention core fixtures and the offline-pipeline
fixtures (split, prefilter, BM25 narrowing, heuristic scoring, pin budget,
core). Semantic comparison uses recursive JSON equality with numeric
tolerance; exact text, ids, decisions, receipts, and stage stats are checked.
"""
import json
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).parent.parent
FIX = ROOT / "fixtures"
BIN = ROOT / "compact-core"


def compare_value(expected, got, path, diffs):
    if isinstance(expected, dict):
        if not isinstance(got, dict):
            diffs.append(f"{path}: expected object, got {type(got).__name__}")
            return
        for key, value in expected.items():
            child = f"{path}.{key}" if path else key
            if key not in got:
                diffs.append(f"{child}: missing")
                continue
            compare_value(value, got[key], child, diffs)
        for key in got:
            if key not in expected:
                child = f"{path}.{key}" if path else key
                diffs.append(f"{child}: unexpected key")
        return
    if isinstance(expected, list):
        if not isinstance(got, list):
            diffs.append(f"{path}: expected list, got {type(got).__name__}")
            return
        if len(expected) != len(got):
            diffs.append(f"{path}: expected len {len(expected)}, got {len(got)}")
        for idx, (left, right) in enumerate(zip(expected, got)):
            compare_value(left, right, f"{path}[{idx}]", diffs)
        return
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        if not isinstance(got, (int, float)) or isinstance(got, bool):
            diffs.append(f"{path}: expected number {expected!r}, got {got!r}")
            return
        tolerance = 0.001 if path.endswith("stats.ratio") else 1e-6
        if abs(float(expected) - float(got)) > tolerance:
            diffs.append(f"{path}: expected {expected!r}, got {got!r}")
        return
    if expected != got:
        diffs.append(f"{path}: expected {expected!r}, got {got!r}")


def compare(expected, got):
    diffs = []
    compare_value(expected, got, "", diffs)
    return diffs


def main():
    inputs = sorted(FIX.glob("*.input.json"))
    passed = 0
    for inp in inputs:
        name = inp.name.replace(".input.json", "")
        expected = json.loads((FIX / f"{name}.expected.json").read_text(encoding="utf-8"))
        proc = subprocess.run([str(BIN), str(inp)], capture_output=True, text=True)
        if expected.get("error"):
            ok = proc.returncode != 0 and proc.stdout.strip() == ""
            print(f"{'PASS' if ok else 'FAIL'} {name} (expected error, exit={proc.returncode}, stdout={len(proc.stdout)}B)")
            passed += ok
            continue
        if proc.returncode != 0:
            print(f"FAIL {name} exit={proc.returncode} stderr={proc.stderr.strip()}")
            continue
        try:
            got = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            print(f"FAIL {name} invalid JSON: {exc}")
            continue
        diffs = compare(expected, got)
        if diffs:
            print(f"FAIL {name}")
            for diff in diffs[:20]:
                print(f"  {diff[:400]}")
            if len(diffs) > 20:
                print(f"  ... {len(diffs) - 20} more")
        else:
            print(f"PASS {name}")
            passed += 1
    print(f"parity: {passed}/{len(inputs)}")
    return 0 if passed == len(inputs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
