"""Harness installation, store metadata, auth, and hook CLI tests."""
import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path


from jev_compact import auth, setup
from jev_compact import keep_cli as cli
from mcp_restore.server import RestoreServer
from mcp_restore.store import TombstoneStore, default_store_path

REPO = Path(__file__).resolve().parents[1]
PACKAGE = setup.DEFAULT_PACKAGE


def _env(home: Path, **extra: str) -> dict[str, str]:
    env = {
        "PYTHONPATH": f"{REPO}:{REPO / 'src'}",
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
    }
    env.update(extra)
    return env


def _run(*args: str, home: Path, cwd: Path | None = None,
         extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "jev_compact", *args],
        capture_output=True, text=True,
        cwd=str(cwd or (home if home.exists() else home.parent)),
        env=_env(home, **(extra or {})),
    )


def _detectable_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / ".pi" / "agent").mkdir(parents=True)
    (home / ".pi" / "agent" / "settings.json").write_text(
        json.dumps({"theme": "dark"}), encoding="utf-8")
    opencode = home / ".config" / "opencode"
    opencode.mkdir(parents=True)
    (opencode / "opencode.json").write_text(
        json.dumps({"$schema": "https://opencode.ai/config.json"}),
        encoding="utf-8")
    return home


def test_store_migrates_existing_database_with_unknown_harness(tmp_path):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE tombstones(id TEXT PRIMARY KEY, project TEXT NOT NULL, "
        "session_id TEXT NOT NULL, kind TEXT NOT NULL, summary TEXT NOT NULL, "
        "verbatim TEXT NOT NULL, token_count INTEGER NOT NULL, content_hash TEXT NOT NULL, "
        "sensitivity TEXT NOT NULL, created_at TEXT NOT NULL, superseded_by TEXT)")
    con.execute(
        "INSERT INTO tombstones VALUES('tsb_old','alpha','s','span','old receipt',"
        "'old verbatim',3,'h','internal','2026-01-01T00:00:00+00:00',NULL)")
    con.commit()
    con.close()
    store = TombstoneStore(path, project="alpha")
    try:
        assert store.stats()["by_harness"] == {"unknown": 1}
        assert store.list()["results"][0]["harness"] == "unknown"
    finally:
        store.close()


def test_store_tracks_harness_and_cross_project_opt_in(tmp_path):
    path = tmp_path / "shared.db"
    alpha = TombstoneStore(path, project="alpha", allow_write=True)
    beta = TombstoneStore(path, project="beta", allow_write=True)
    try:
        pi = alpha.store(verbatim="pi unique synthetic span", summary="pi receipt", harness="pi")
        oc = beta.store(verbatim="opencode unique synthetic span", summary="oc receipt", harness="opencode")
        assert pi["harness"] == "pi"
        assert oc["harness"] == "opencode"
        assert alpha.search("unique")["count"] == 1
        assert alpha.search("unique", all_projects=True)["count"] == 2
        assert alpha.search("unique", harness="opencode")["count"] == 0
        assert beta.list(harness="opencode")["total"] == 1
        assert alpha.restore([pi["id"]])["items"][0]["harness"] == "pi"
        assert alpha.stats()["by_harness"] == {"pi": 1}
        server = RestoreServer(beta)
        response = server.handle({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "tombstone_search", "arguments": {
                "query": "unique", "project": "alpha", "all_projects": True}}})
        payload = response["result"]["structuredContent"]
        assert payload["count"] == 0
        assert payload["results"] == []
        assert "by_harness" in beta.stats()
    finally:
        alpha.close()
        beta.close()


def test_cli_stdin_hook_records_harness_and_redacts_secret(tmp_path):
    secret = "sk-" + "Q" * 24
    rows = [
        {"role": "user", "content": f"deploy staging with key {secret}"},
        {"role": "assistant", "content": "Examining staging pipeline config."},
        {"role": "tool", "content": {"type": "text", "text": "staging-deploy target found"}},
        {"role": "assistant", "content": "Switching deploy strategy."},
        {"role": "user", "content": "use trunk based deploys now"},
        {"role": "assistant", "content": "Updated workflows and flags."},
    ]
    stdin = "\n".join(json.dumps(r) for r in rows) + "\n"
    proc = subprocess.run(
        [sys.executable, "-m", "jev_compact", "compact", "--stdin", "--hook",
         "--harness", "pi", "--project", "demo", "--scorer", "heuristic",
         "--budget", "30", "--store", str(tmp_path / "store.db")],
        input=stdin, capture_output=True, text=True, cwd=str(tmp_path),
        env=_env(tmp_path / "home", XDG_CONFIG_HOME=str(tmp_path / "xdg")),
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""
    payload = json.loads(proc.stdout)
    assert payload["summary"]
    assert payload["receipts"] >= 1
    assert secret not in proc.stdout
    store = TombstoneStore(tmp_path / "store.db", project="demo")
    try:
        listed = store.list()
        assert listed["total"] >= 1
        assert {r["harness"] for r in listed["results"]} == {"pi"}
        assert secret not in json.dumps(listed)
    finally:
        store.close()


def test_cli_stdin_rejects_malformed_json_without_traceback(tmp_path):
    proc = subprocess.run(
        [sys.executable, "-m", "jev_compact", "compact", "--stdin", "--hook",
         "--store", str(tmp_path / "store.db")],
        input="{not json\n", capture_output=True, text=True, cwd=str(tmp_path),
        env=_env(tmp_path / "home"),
    )
    assert proc.returncode == 2
    assert "invalid stdin JSON" in proc.stderr
    assert "Traceback" not in proc.stderr


def test_cli_all_projects_requires_config_opt_in(tmp_path):
    store_path = tmp_path / "acl.db"
    alpha = TombstoneStore(store_path, project="alpha", allow_write=True)
    try:
        alpha.store(verbatim="alpha needle synthetic", summary="alpha receipt")
    finally:
        alpha.close()
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"cross_project_search": False}), encoding="utf-8")
    extra = {"KEEP_RECEIPTS_CONFIG": str(config)}
    scoped = _run("search", "needle", "--store", str(store_path),
                  "--project", "beta", "--json", home=tmp_path / "home", extra=extra)
    assert scoped.returncode == 0, scoped.stderr
    assert json.loads(scoped.stdout)["count"] == 0
    denied = _run("search", "needle", "--all-projects", "--store", str(store_path),
                  "--project", "beta", "--json", home=tmp_path / "home", extra=extra)
    assert denied.returncode == 2
    assert "disabled" in denied.stderr
    config.write_text(json.dumps({"cross_project_search": True}), encoding="utf-8")
    allowed = _run("search", "needle", "--all-projects", "--store", str(store_path),
                   "--project", "beta", "--json", home=tmp_path / "home", extra=extra)
    assert allowed.returncode == 0, allowed.stderr
    assert json.loads(allowed.stdout)["count"] == 1


def test_setup_dry_run_apply_idempotent_and_preserves_entries(tmp_path):
    home = _detectable_home(tmp_path)
    pi_path = home / ".pi" / "agent" / "settings.json"
    oc_path = home / ".config" / "opencode" / "opencode.json"
    pi_before, oc_before = pi_path.read_text(), oc_path.read_text()
    planned = _run("setup", "--all", "--dry-run", home=home)
    assert planned.returncode == 0, planned.stderr
    assert "pi: add" in planned.stdout and "opencode: add" in planned.stdout
    assert pi_path.read_text() == pi_before
    assert oc_path.read_text() == oc_before
    assert not (home / ".config" / "keep-receipts" / "install.json").exists()

    applied = _run("setup", "--all", "--apply", home=home)
    assert applied.returncode == 0, applied.stderr
    pi_data = json.loads(pi_path.read_text())
    oc_data = json.loads(oc_path.read_text())
    assert pi_data["theme"] == "dark"
    assert oc_data["$schema"] == "https://opencode.ai/config.json"
    assert pi_data["packages"] == [PACKAGE]
    assert oc_data["plugins"] == ["@duketopceo/keep-receipts"]
    ledger = json.loads((home / ".config" / "keep-receipts" / "install.json").read_text())
    assert set(ledger["harnesses"]) == {"pi", "opencode"}

    snapshot = (pi_path.read_text(), oc_path.read_text(),
                (home / ".config" / "keep-receipts" / "install.json").read_text())
    second = _run("setup", "--all", "--apply", home=home)
    assert second.returncode == 0, second.stderr
    assert "pi: none" in second.stdout and "opencode: none" in second.stdout
    assert (pi_path.read_text(), oc_path.read_text(),
            (home / ".config" / "keep-receipts" / "install.json").read_text()) == snapshot


def test_status_reports_installed_harness_and_recorded_receipts(tmp_path):
    home = _detectable_home(tmp_path)
    store_path = tmp_path / "status.db"
    assert _run("setup", "--harness", "pi", "--apply", home=home).returncode == 0
    rows = [
        {"role": "user", "content": "deploy staging with key sk-" + "Q" * 24},
        {"role": "assistant", "content": "Examining staging pipeline config."},
        {"role": "tool", "content": {"type": "text", "text": "staging-deploy target found"}},
        {"role": "assistant", "content": "Switching deploy strategy."},
        {"role": "user", "content": "use trunk based deploys now"},
        {"role": "assistant", "content": "Updated workflows and flags."},
    ]
    stdin = "\n".join(json.dumps(row) for row in rows) + "\n"
    compacted = subprocess.run(
        [sys.executable, "-m", "jev_compact", "compact", "--stdin", "--hook",
         "--harness", "pi", "--project", "demo", "--scorer", "heuristic",
         "--budget", "30", "--store", str(store_path)],
        input=stdin, capture_output=True, text=True, cwd=str(tmp_path),
        env=_env(home),
    )
    assert compacted.returncode == 0, compacted.stderr
    status = _run("status", "--json", "--store", str(store_path),
                  "--project", "demo", home=home)
    assert status.returncode == 0, status.stderr
    payload = json.loads(status.stdout)
    assert "pi" in payload["harnesses"]
    assert payload["store"]["by_harness"].get("pi", 0) >= 1
    plain = _run("status", "--store", str(store_path), "--project", "demo",
                 home=home)
    assert plain.returncode == 0, plain.stderr
    assert "receipts\tpi\t" in plain.stdout
    assert "harness\tpi\tinstalled" in plain.stdout


def test_setup_unselected_harness_untouched_and_approval_required(tmp_path):
    home = _detectable_home(tmp_path)
    oc_path = home / ".config" / "opencode" / "opencode.json"
    before = oc_path.read_text()
    proc = _run("setup", "--harness", "pi", "--apply", home=home)
    assert proc.returncode == 0, proc.stderr
    assert oc_path.read_text() == before
    ledger = json.loads((home / ".config" / "keep-receipts" / "install.json").read_text())
    assert set(ledger["harnesses"]) == {"pi"}
    no_approval = _run("setup", "--all", home=home)
    assert no_approval.returncode == 0
    assert oc_path.read_text() == before
    assert "dry run" in no_approval.stdout


def test_setup_malformed_config_writes_nothing(tmp_path):
    home = _detectable_home(tmp_path)
    pi_path = home / ".pi" / "agent" / "settings.json"
    oc_path = home / ".config" / "opencode" / "opencode.json"
    oc_path.write_text("{broken", encoding="utf-8")
    pi_before = pi_path.read_text()
    proc = _run("setup", "--all", "--apply", home=home)
    assert proc.returncode == 2
    assert "cannot read config" in proc.stderr
    assert pi_path.read_text() == pi_before
    assert not (home / ".config" / "keep-receipts" / "install.json").exists()


def test_setup_reads_jsonc_with_comments_and_trailing_commas(tmp_path):
    home = tmp_path / "home"
    oc_dir = home / ".config" / "opencode"
    oc_dir.mkdir(parents=True)
    path = oc_dir / "opencode.jsonc"
    path.write_text(
        '{\n  // keep this setting\n  "$schema": "https://opencode.ai/config.json",\n'
        '  "theme": "dark",\n}\n', encoding="utf-8")
    proc = _run("setup", "--harness", "opencode", "--apply", home=home)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(path.read_text())
    assert data["$schema"] == "https://opencode.ai/config.json"
    assert data["theme"] == "dark"
    assert data["plugins"] == ["@duketopceo/keep-receipts"]


def test_uninstall_removes_only_owned_entry(tmp_path):
    home = _detectable_home(tmp_path)
    pi_path = home / ".pi" / "agent" / "settings.json"
    pi_path.write_text(json.dumps({"theme": "dark", "packages": ["user-package"]}))
    assert _run("setup", "--harness", "pi", "--apply", home=home).returncode == 0
    data = json.loads(pi_path.read_text())
    data["packages"].append("another-package")
    pi_path.write_text(json.dumps(data))
    dry = _run("uninstall", "--harness", "pi", "--dry-run", home=home)
    assert dry.returncode == 0 and "remove" in dry.stdout
    assert PACKAGE in json.loads(pi_path.read_text())["packages"]
    removed = _run("uninstall", "--harness", "pi", home=home)
    assert removed.returncode == 0 and "removed" in removed.stdout
    assert json.loads(pi_path.read_text())["packages"] == ["user-package", "another-package"]
    assert json.loads(pi_path.read_text())["theme"] == "dark"
    ledger = json.loads((home / ".config" / "keep-receipts" / "install.json").read_text())
    assert "pi" not in ledger["harnesses"]


def test_reapply_with_new_package_uninstall_removes_all_owned_entries(tmp_path):
    home = _detectable_home(tmp_path)
    pi_path = home / ".pi" / "agent" / "settings.json"
    alternate = "/local/keep-receipts"
    assert _run("setup", "--harness", "pi", "--apply", home=home).returncode == 0
    applied = _run("setup", "--harness", "pi", "--apply", "--package", alternate,
                   home=home)
    assert applied.returncode == 0, applied.stderr
    assert json.loads(pi_path.read_text())["packages"] == [PACKAGE, alternate]
    ledger_path = home / ".config" / "keep-receipts" / "install.json"
    ledger = json.loads(ledger_path.read_text())
    assert ledger["harnesses"]["pi"]["packages"] == [PACKAGE, alternate]
    removed = _run("uninstall", "--harness", "pi", home=home)
    assert removed.returncode == 0, removed.stderr
    assert "removed" in removed.stdout
    assert json.loads(pi_path.read_text())["packages"] == []
    assert "pi" not in json.loads(ledger_path.read_text())["harnesses"]


def test_setup_does_not_claim_or_remove_preexisting_package(tmp_path):
    home = _detectable_home(tmp_path)
    pi_path = home / ".pi" / "agent" / "settings.json"
    pi_path.write_text(json.dumps({"packages": [PACKAGE]}))
    proc = _run("setup", "--harness", "pi", "--apply", home=home)
    assert proc.returncode == 0, proc.stderr
    assert "pi: none" in proc.stdout
    ledger = json.loads((home / ".config" / "keep-receipts" / "install.json").read_text())
    assert ledger["harnesses"] == {}
    removed = _run("uninstall", "--harness", "pi", home=home)
    assert removed.returncode == 0
    assert json.loads(pi_path.read_text())["packages"] == [PACKAGE]


def test_doctor_reports_checks_without_printing_key(tmp_path):
    home = tmp_path / "home"
    runtime = tmp_path / "keep-receipts"
    runtime.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    runtime.chmod(runtime.stat().st_mode | stat.S_IXUSR)
    secret = "sk-" + "Z" * 24
    proc = _run("doctor", "--json", home=home, extra={
        "KEEP_RECEIPTS_BIN": str(runtime),
        "OPENROUTER_API_KEY": secret,
        "KEEP_RECEIPTS_STATE_DIR": str(tmp_path / "state"),
    })
    assert proc.returncode == 0, proc.stderr
    assert secret not in proc.stdout + proc.stderr
    checks = {c["name"]: c for c in json.loads(proc.stdout)}
    assert checks["runtime"]["ok"] is True
    assert checks["mcp"]["ok"] is True
    assert checks["store"]["ok"] is True
    assert checks["auth"]["detail"] == "environment"


def test_doctor_managed_registrations_and_runtime_discovery(tmp_path):
    home = _detectable_home(tmp_path)
    pi_path = home / ".pi" / "agent" / "settings.json"
    assert _run("setup", "--harness", "pi", "--apply", home=home).returncode == 0
    checks = {c["name"]: c for c in setup.doctor(
        home, _env(home), lambda: "none", lambda: (True, "ok"))}
    assert checks["registrations"]["ok"] is True
    assert checks["registrations"]["detail"] == "present: pi"
    assert checks["pi"]["detail"] == "detected"
    data = json.loads(pi_path.read_text())
    data["packages"] = []
    pi_path.write_text(json.dumps(data), encoding="utf-8")
    checks = {c["name"]: c for c in setup.doctor(
        home, _env(home), lambda: "none", lambda: (True, "ok"))}
    assert checks["registrations"]["ok"] is False
    assert checks["registrations"]["detail"] == "missing: pi"

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    runtime = bin_dir / "keep-receipts"
    runtime.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    runtime.chmod(runtime.stat().st_mode | stat.S_IXUSR)
    env = _env(home, PATH=str(bin_dir), KEEP_RECEIPTS_BIN=str(tmp_path / "invalid"))
    checks = {c["name"]: c for c in setup.doctor(
        home, env, lambda: "none", lambda: (True, "ok"))}
    assert checks["runtime"]["ok"] is True
    assert checks["runtime"]["detail"] == str(runtime)


def test_setup_preserves_config_symlink_and_mode(tmp_path):
    home = _detectable_home(tmp_path)
    real = tmp_path / "dotfiles" / "settings.json"
    real.parent.mkdir()
    real.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
    real.chmod(0o640)
    link = home / ".pi" / "agent" / "settings.json"
    link.unlink()
    link.symlink_to(real)
    proc = _run("setup", "--harness", "pi", "--apply", home=home)
    assert proc.returncode == 0, proc.stderr
    assert link.is_symlink()
    assert json.loads(real.read_text())["packages"] == [PACKAGE]
    assert stat.S_IMODE(real.stat().st_mode) == 0o640


def test_uninstall_removes_only_first_owned_duplicate(tmp_path):
    home = _detectable_home(tmp_path)
    pi_path = home / ".pi" / "agent" / "settings.json"
    assert _run("setup", "--harness", "pi", "--apply", home=home).returncode == 0
    data = json.loads(pi_path.read_text())
    data["packages"] = [PACKAGE, "user-package", PACKAGE]
    pi_path.write_text(json.dumps(data), encoding="utf-8")
    proc = _run("uninstall", "--harness", "pi", home=home)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(pi_path.read_text())["packages"] == ["user-package", PACKAGE]


def test_default_store_path_expands_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("KEEP_RECEIPTS_STATE_DIR", "~/custom-state")
    assert default_store_path() == tmp_path / "custom-state" / "tombstones.db"


def test_doctor_fails_on_corrupt_store(tmp_path):
    home = tmp_path / "home"
    runtime = tmp_path / "keep-receipts"
    runtime.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    runtime.chmod(runtime.stat().st_mode | stat.S_IXUSR)
    state = tmp_path / "state"
    state.mkdir()
    (state / "tombstones.db").write_text("not a sqlite database", encoding="utf-8")
    proc = _run("doctor", "--json", home=home, extra={
        "KEEP_RECEIPTS_BIN": str(runtime),
        "OPENROUTER_API_KEY": "fake-test-value",
        "KEEP_RECEIPTS_STATE_DIR": str(state),
    })
    assert proc.returncode == 1
    checks = {c["name"]: c for c in json.loads(proc.stdout)}
    assert checks["store"]["ok"] is False


def test_auth_prefers_env_then_keyring_without_argv_secret(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "env-secret-value")
    called = []
    monkeypatch.setattr(auth.subprocess, "run",
                        lambda *a, **k: called.append((a, k)))
    assert auth.openrouter_key() == "env-secret-value"
    assert called == []
    monkeypatch.delenv("OPENROUTER_API_KEY")
    monkeypatch.setattr(auth.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(auth.shutil, "which", lambda _: "/usr/bin/security")

    class Result:
        stdout = "keyring-secret-value\n"

    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return Result()

    monkeypatch.setattr(auth.subprocess, "run", fake_run)
    assert auth.openrouter_key() == "keyring-secret-value"
    assert auth.auth_source() == "os-keyring"
    assert "keyring-secret-value" not in " ".join(calls[0][0])


def test_auth_timeout_falls_back(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(auth.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(auth.shutil, "which", lambda _: "/usr/bin/security")

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("security", 2)

    monkeypatch.setattr(auth.subprocess, "run", timeout)
    assert auth.openrouter_key() is None
    assert auth.auth_source() == "none"


def test_scorer_resolves_key_into_child_env_without_output(monkeypatch, capsys):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(cli.runtime_auth, "openrouter_key", lambda: "runtime-key")
    captured = {}

    def fake_default_scorer(**kwargs):
        captured.update(kwargs)
        return "scorer"

    monkeypatch.setattr(cli, "default_scorer", fake_default_scorer)
    args = type("Args", (), {"scorer": "auto"})()
    assert cli._build_scorer(args, {}) == "scorer"
    assert os.environ["OPENROUTER_API_KEY"] == "runtime-key"
    assert captured["primary"] is None
    assert capsys.readouterr().out == ""


def test_scorer_replaces_blank_env_with_resolved_key(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    monkeypatch.setattr(cli.runtime_auth, "openrouter_key", lambda: "runtime-key")

    def fake_default_scorer(**kwargs):
        return "scorer"

    monkeypatch.setattr(cli, "default_scorer", fake_default_scorer)
    args = type("Args", (), {"scorer": "auto"})()
    assert cli._build_scorer(args, {}) == "scorer"
    assert os.environ["OPENROUTER_API_KEY"] == "runtime-key"
