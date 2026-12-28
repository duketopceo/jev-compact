"""Tests for config precedence, validation, credentials, setup, and doctor."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from jev_compact.config import (
    ConfigError,
    discover_openrouter_key,
    resolve_effective_config,
)
from shell.scorer import default_scorer

REPO = Path(__file__).resolve().parents[1]


def run_cli(*args: str, cwd: Path, env_extra: dict[str, str] | None = None):
    env = {
        "PYTHONPATH": f"{REPO}:{REPO / 'src'}",
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(cwd),
    }
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "jev_compact", *args],
        capture_output=True,
        text=True,
        cwd=str(cwd),
        env=env,
    )


def test_precedence_cli_over_keep_receipts_over_jev_over_config(tmp_path: Path):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "budget_ratio": 0.40,
                "model_primary": "jev",
                "model_fallback": "perplexity",
                "concurrency": 4,
            }
        ),
        encoding="utf-8",
    )
    env = {
        "KEEP_RECEIPTS_CONFIG": str(cfg_path),
        "JEV_MODEL_PRIMARY": "gemini",
        "KEEP_RECEIPTS_MODEL_PRIMARY": "liquid",
        "JEV_MODEL_FALLBACK": "jev",
        "KEEP_RECEIPTS_CONCURRENCY": "12",
    }
    values, sources, warnings, loaded = resolve_effective_config(
        cli_overrides={"budget_ratio": 0.15}, env=env
    )
    assert loaded == cfg_path
    assert warnings == []
    assert values["budget_ratio"] == 0.15
    assert sources["budget_ratio"] == "cli"
    assert values["model_primary"] == "liquid"
    assert sources["model_primary"] == "env:KEEP_RECEIPTS_MODEL_PRIMARY"
    assert values["model_fallback"] == "jev"
    assert sources["model_fallback"] == "env:JEV_MODEL_FALLBACK"
    assert values["concurrency"] == 12
    assert sources["concurrency"] == "env:KEEP_RECEIPTS_CONCURRENCY"


def test_default_scorer_env_overrides_config_primary(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KEEP_RECEIPTS_MODEL_PRIMARY", "liquid")
    monkeypatch.setenv("KEEP_RECEIPTS_MODEL_FALLBACK", "gemini")
    monkeypatch.setenv("KEEP_RECEIPTS_CONCURRENCY", "6")
    chain = default_scorer(primary="jev", fallback="perplexity", concurrency=2)
    assert [b.name for b in chain.backends] == [
        "liquid/d1.3",
        "google/gemini-decision-2",
        "heuristic",
    ]
    assert chain.backends[0].concurrency == 6


@pytest.mark.parametrize(
    "bad_cfg",
    [
        {"budget_ratio": 1.5},
        {"budget_ratio": 0.0},
        {"pin_share": -0.1},
        {"narrow_share": 2.0},
        {"concurrency": 999},
        {"global_concurrency": 0},
        {"live_scoring": "yes"},
        {"model_primary": ""},
    ],
)
def test_invalid_config_ranges_rejected(tmp_path: Path, bad_cfg: dict):
    cfg_path = tmp_path / "bad.json"
    cfg_path.write_text(json.dumps(bad_cfg), encoding="utf-8")
    with pytest.raises(ConfigError):
        resolve_effective_config(env={"KEEP_RECEIPTS_CONFIG": str(cfg_path)})


def test_legacy_config_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    legacy = tmp_path / ".config" / "jev-compact" / "config.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({"budget_ratio": 0.3}), encoding="utf-8")
    values, sources, _warnings, loaded = resolve_effective_config(env={})
    assert loaded == legacy
    assert values["budget_ratio"] == 0.3
    assert sources["budget_ratio"] == "config"


def test_credentials_file_discovery_and_no_secret_leak(tmp_path: Path):
    secret = "sk-or-v1-" + "testsecret" + "0" * 24
    cred = tmp_path / "credentials.env"
    cred.write_text(f"# comment\nOPENROUTER_API_KEY={secret}\n", encoding="utf-8")
    os.chmod(cred, 0o600)

    key, source = discover_openrouter_key(env={"KEEP_RECEIPTS_CREDENTIALS": str(cred)})
    assert key == secret
    assert "credentials:" in source

    res_show = run_cli(
        "config",
        "show",
        "--json",
        cwd=tmp_path,
        env_extra={"KEEP_RECEIPTS_CREDENTIALS": str(cred)},
    )
    assert res_show.returncode == 0, res_show.stderr
    assert secret not in res_show.stdout
    data = json.loads(res_show.stdout)
    assert data["openrouter_key_configured"] is True

    res_doc = run_cli(
        "doctor",
        "--json",
        cwd=tmp_path,
        env_extra={"OPENROUTER_API_KEY": secret},
    )
    assert res_doc.returncode == 0, res_doc.stderr
    assert secret not in res_doc.stdout


def test_setup_and_doctor_cli(tmp_path: Path):
    cfg_path = tmp_path / "cfg" / "config.json"
    store_path = tmp_path / "state" / "tombstones.db"
    res = run_cli(
        "setup",
        "--non-interactive",
        "--budget-ratio",
        "0.2",
        "--offline",
        "--store",
        str(store_path),
        "--json",
        cwd=tmp_path,
        env_extra={"KEEP_RECEIPTS_CONFIG": str(cfg_path)},
    )
    assert res.returncode == 0, res.stderr
    payload = json.loads(res.stdout)
    assert payload["created"] is True
    assert cfg_path.is_file()
    assert cfg_path.stat().st_mode & 0o777 == 0o600
    assert payload["values"]["budget_ratio"] == 0.2
    assert payload["values"]["live_scoring"] is False
    assert payload["doctor"]["ok"] is True

    val = run_cli(
        "config",
        "validate",
        "--json",
        cwd=tmp_path,
        env_extra={"KEEP_RECEIPTS_CONFIG": str(cfg_path)},
    )
    assert val.returncode == 0, val.stderr
    assert json.loads(val.stdout)["valid"] is True
