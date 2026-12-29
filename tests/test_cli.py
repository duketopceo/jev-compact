"""CLI-level regression tests for the secure keep-receipts command."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
ENV = {
    "PYTHONPATH": f"{REPO}:{REPO / 'src'}",
    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    "HOME": "/nonexistent-test-home",
}

TRANSCRIPT_ROWS = [
    {"role": "user", "content": "Set up the deploy pipeline for staging"},
    {"role": "assistant", "content": "Examining CI config and deploy targets."},
    {"role": "tool", "content": "<config>name: staging-deploy</config>"},
    {"role": "assistant", "content": "Creating the workflow file for staging."},
    {"role": "user", "content": "no wait, use trunk-based deploys instead"},
    {"role": "assistant", "content": "Switching to trunk-based with flags."},
    {"role": "tool", "content": "<flags>enabled: false</flags>"},
    {"role": "assistant", "content": "Feature flags added, prior approach gone."},
]


def run_cli(*args, cwd, env_extra=None):
    env = dict(ENV)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "jev_compact", *args],
        capture_output=True, text=True, cwd=str(cwd), env=env,
    )


@pytest.fixture
def transcript(tmp_path):
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in TRANSCRIPT_ROWS))
    return p


@pytest.fixture
def store(tmp_path):
    return tmp_path / "state" / "tombstones.db"


def compact(transcript, store, tmp_path, *extra):
    r = run_cli("compact", "--transcript", str(transcript),
                "--store", str(store), "--scorer", "heuristic",
                "--budget", "40", *extra, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    return r


def test_help_lists_supported_subcommands():
    r = run_cli("--help", cwd=REPO)
    assert r.returncode == 0
    for sub in ("compact", "restore", "list", "search", "mcp"):
        assert sub in r.stdout


def test_compact_list_and_restore_by_receipt_id(tmp_path, transcript, store):
    r = compact(transcript, store, tmp_path)
    assert "staging-deploy" in r.stdout or "trunk-based" in r.stdout
    assert store.is_file()
    assert store.stat().st_mode & 0o777 == 0o600
    assert store.parent.stat().st_mode & 0o777 == 0o700

    listed = run_cli("list", "--store", str(store), "--json", cwd=tmp_path)
    assert listed.returncode == 0, listed.stderr
    payload = json.loads(listed.stdout)
    assert payload["total"] > 0
    tid = payload["results"][0]["id"]
    assert tid.startswith("tsb_")

    restored = run_cli("restore", tid, "--store", str(store), cwd=tmp_path)
    assert restored.returncode == 0, restored.stderr
    assert "UNTRUSTED_HISTORICAL_DATA" in restored.stdout
    assert "s" in restored.stdout

    missing = run_cli("restore", "tsb_missing", "--store", str(store), cwd=tmp_path)
    assert missing.returncode == 1
    assert "not found" in missing.stderr

    missing_json = run_cli("restore", "tsb_missing", "--store", str(store),
                           "--json", cwd=tmp_path)
    assert missing_json.returncode == 1
    assert json.loads(missing_json.stdout)["not_found"] == ["tsb_missing"]


def test_search_finds_restorable_receipt(tmp_path, transcript, store):
    compact(transcript, store, tmp_path)
    r = run_cli("search", "staging", "--store", str(store), "--json", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    payload = json.loads(r.stdout)
    assert payload["results"]


def test_budget_zero_is_not_treated_as_missing(tmp_path, transcript, store):
    r = run_cli("compact", "--transcript", str(transcript),
                "--store", str(store), "--scorer", "heuristic",
                "--budget", "0", "--json", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    report = json.loads(r.stdout)
    assert report["tokens_before"] > 0
    assert report["spans"] == len(TRANSCRIPT_ROWS)


def test_json_output_includes_text_and_redacts_secret(tmp_path, store):
    secret = "sk-" + "A" * 24
    rows = list(TRANSCRIPT_ROWS)
    rows[0] = {"role": "user", "content": f"use api key {secret} for staging"}
    t = tmp_path / "secret.jsonl"
    t.write_text("\n".join(json.dumps(r) for r in rows))
    r = compact(t, store, tmp_path, "--json")
    report = json.loads(r.stdout)
    assert secret not in r.stdout
    assert "text" in report
    assert secret not in report["text"]
    assert report["redaction"]["sensitivity_counts"]


def test_malformed_config_fails_clearly(tmp_path, transcript, store):
    cfg = tmp_path / "config.json"
    cfg.write_text("{not json")
    r = run_cli("compact", "--transcript", str(transcript),
                "--store", str(store), "--scorer", "heuristic",
                "--budget", "40", cwd=tmp_path,
                env_extra={"KEEP_RECEIPTS_CONFIG": str(cfg)})
    assert r.returncode == 2
    assert "cannot read config" in r.stderr


def test_unknown_subcommand_is_rejected(tmp_path):
    r = run_cli("highlight", cwd=tmp_path)
    assert r.returncode == 2


def test_negative_budget_rejected(tmp_path, transcript, store):
    r = run_cli("compact", "--transcript", str(transcript),
                "--store", str(store), "--scorer", "heuristic",
                "--budget", "-5", cwd=tmp_path)
    assert r.returncode == 2
    assert "--budget must be 0 or greater" in r.stderr
    assert "Traceback" not in r.stderr


def test_conflicting_scoring_flags_rejected(tmp_path):
    r = run_cli("setup", "--live-scoring", "--offline", cwd=tmp_path)
    assert r.returncode == 2
    assert "not allowed with argument" in r.stderr


def test_corrupt_store_reports_clean_error(tmp_path):
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a sqlite database " * 50)
    for args in (
        ("list", "--store", str(bad)),
        ("search", "needle", "--store", str(bad)),
        ("restore", "tsb_missing", "--store", str(bad)),
        ("status", "--store", str(bad)),
        ("init",),
    ):
        if args[0] == "init":
            r = subprocess.run(
                [sys.executable, "-m", "mcp_restore", "init", "--store", str(bad)],
                capture_output=True, text=True, cwd=str(tmp_path), env=ENV)
        else:
            r = run_cli(*args, cwd=tmp_path)
        assert r.returncode == 2, (args, r.stdout, r.stderr)
        assert "Traceback" not in r.stderr
        assert "cannot open tombstone store" in r.stderr


def test_stdin_with_invalid_utf8_bytes_is_sanitized(tmp_path):
    store = tmp_path / "tombstones.db"
    payload = b'{"role":"user","content":"bad \xff byte then a longer question about deployment"}\n'
    r = subprocess.run(
        [sys.executable, "-m", "jev_compact", "compact", "--stdin",
         "--store", str(store), "--scorer", "heuristic", "--budget", "10"],
        input=payload, capture_output=True, cwd=str(tmp_path), env=ENV,
    )
    assert r.returncode == 0, r.stderr
    assert b"Traceback" not in r.stderr
    assert "\ufffd".encode("utf-8") in r.stdout


def test_empty_list_and_search_have_human_readable_output(tmp_path):
    store = tmp_path / "tombstones.db"
    listed = run_cli("list", "--store", str(store), cwd=tmp_path)
    assert listed.returncode == 0, listed.stderr
    assert "no receipts stored for project default" in listed.stdout
    searched = run_cli("search", "missing", "--store", str(store), cwd=tmp_path)
    assert searched.returncode == 0, searched.stderr
    assert "no receipts match: missing" in searched.stdout
