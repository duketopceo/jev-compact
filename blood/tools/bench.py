#!/usr/bin/env python3
"""One benchmark pass, external timing, median of 20 runs.
Blood compact-core vs Python reference (tools/reference.py) on same
fixtures, same machine. Python number includes interpreter startup;
that is labeled, not hidden."""
import json
import os
import pathlib
import platform
import statistics
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).parent.parent
BIN = ROOT / "compact-core"
RUNS = 20


def timed(cmd):
    times = []
    for _ in range(RUNS):
        t0 = time.perf_counter()
        subprocess.run(cmd, capture_output=True, check=True)
        times.append((time.perf_counter() - t0) * 1000)
    return {"median_ms": round(statistics.median(times), 3),
            "min_ms": round(min(times), 3),
            "max_ms": round(max(times), 3),
            "runs": RUNS, "raw_ms": [round(t, 3) for t in times]}


def main():
    empty = str(ROOT / "fixtures/01-empty.input.json")
    largest = str(ROOT / "fixtures/07-long-tool-output.input.json")
    medium = str(ROOT / "fixtures/10-medium-120.input.json")
    ref = str(ROOT / "tools/reference.py")
    py = sys.executable

    expected07 = json.loads((ROOT / "fixtures/07-long-tool-output.expected.json").read_text())
    results = {
        "machine": platform.machine(),
        "os": platform.platform(),
        "cpu_count": os.cpu_count(),
        "blood_version": "0.0.23 (#304e45c1)",
        "python_version": platform.python_version(),
        "binary_size_bytes": BIN.stat().st_size,
        "python_reference_script_bytes": (ROOT / "tools/reference.py").stat().st_size,
        "python_interpreter_bytes": pathlib.Path(py).resolve().stat().st_size,
        "largest_fixture": {
            "name": "07-long-tool-output",
            "input_bytes": pathlib.Path(largest).stat().st_size,
            "tokens_before": expected07["tokens_before"],
            "tokens_after": expected07["tokens_after"],
        },
        "cold_start_empty_fixture": {
            "blood": timed([str(BIN), empty]),
            "python_reference": timed([py, ref, empty]),
        },
        "largest_fixture_latency": {
            "blood": timed([str(BIN), largest]),
            "python_reference": timed([py, ref, largest]),
        },
        "medium_120_spans_latency": {
            "blood": timed([str(BIN), medium]),
            "python_reference": timed([py, ref, medium]),
        },
    }
    out = ROOT / "results/bench.json"
    out.write_text(json.dumps(results, indent=1))
    print(json.dumps({k: v for k, v in results.items()
                      if k not in ("cold_start_empty_fixture", "largest_fixture_latency", "medium_120_spans_latency")}, indent=1))
    for section in ["cold_start_empty_fixture", "largest_fixture_latency", "medium_120_spans_latency"]:
        for impl in ["blood", "python_reference"]:
            r = results[section][impl]
            print(f"{section} {impl}: median {r['median_ms']} ms (min {r['min_ms']}, max {r['max_ms']}, n={r['runs']})")


if __name__ == "__main__":
    main()
