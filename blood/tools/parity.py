#!/usr/bin/env python3
"""Parity: Blood compact-core vs reference semantics (tools/reference.py,
written from reading compact.py; upstream repo code was not executed
due to an execution-risk check on the clone). Semantic comparison:
kept/dropped ids, decisions, tombstone ranges+receipts, token counts,
stats (ratio tolerance 0.001), full text."""
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).parent.parent
FIX = ROOT / "fixtures"
BIN = ROOT / "compact-core"


def compare(name, expected, got):
    diffs = []
    for key in ["kept_ids", "dropped_ids", "tombstones", "decisions",
                "tokens_before", "tokens_after", "text"]:
        if expected[key] != got.get(key):
            diffs.append(f"{key}: expected {expected[key]!r} got {got.get(key)!r}")
    es, gs = expected["stats"], got.get("stats", {})
    for key in ["spans", "kept", "tombstone_runs"]:
        if es[key] != gs.get(key):
            diffs.append(f"stats.{key}: expected {es[key]} got {gs.get(key)}")
    if abs(es["ratio"] - gs.get("ratio", -1)) > 0.001:
        diffs.append(f"stats.ratio: expected {es['ratio']} got {gs.get('ratio')}")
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
        got = json.loads(proc.stdout)
        diffs = compare(name, expected, got)
        if diffs:
            print(f"FAIL {name}")
            for d in diffs:
                print(f"  {d[:400]}")
        else:
            print(f"PASS {name}")
            passed += 1
    print(f"parity: {passed}/{len(inputs)}")
    return 0 if passed == len(inputs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
