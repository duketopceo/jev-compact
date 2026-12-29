"""All-harness setup, MCP, hook, plugin, and dogfood tests."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from jev_compact import config as config_module
from jev_compact import setup

REPO = Path(__file__).resolve().parents[1]
PI_PACKAGE = setup.DEFAULT_PACKAGE_SPECS["pi"]
OPENCODE_PACKAGE = setup.DEFAULT_PACKAGE_SPECS["opencode"]


def _env(home: Path, bin_dir: Path | None = None, **extra: str) -> dict[str, str]:
    path = "/usr/bin:/bin"
    if bin_dir is not None:
        path = f"{bin_dir}{os.pathsep}{path}"
    env = {
        "PYTHONPATH": f"{REPO}:{REPO / 'src'}",
        "PATH": path,
        "HOME": str(home),
        "KEEP_RECEIPTS_BIN": "keep-receipts",
    }
    env.update(extra)
    return env


def _run(
    *args: str, home: Path, env: dict[str, str] | None = None,
    stdin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "jev_compact", *args],
        capture_output=True, text=True, cwd=str(home),
        env=env or _env(home), input=stdin,
    )


def _write_stub(bin_dir: Path, name: str, body: str) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    path = bin_dir / name
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


CLI_STUB = r'''
import json
import os
import sys
from pathlib import Path

name = Path(sys.argv[0]).name
argv = sys.argv[1:]
home = Path(os.environ["HOME"])
log = home / ".stub-cli-log.jsonl"
with log.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps({"name": name, "argv": argv}) + "\n")
if os.environ.get("STUB_FAIL_ADD") and "add" in argv:
    sys.exit(1)

def split_args(tokens):
    if "--" in tokens:
        rest = tokens[tokens.index("--") + 1:]
        return rest[0], rest[1:]
    command = None
    args = []
    i = 0
    while i < len(tokens):
        if tokens[i] == "--command":
            command = tokens[i + 1]
            i += 2
        elif tokens[i] == "--args":
            i += 1
            while i < len(tokens) and not tokens[i].startswith("--"):
                args.append(tokens[i])
                i += 1
        else:
            i += 1
    return command or "", args

if name == "codex":
    path = home / ".codex" / "config.toml"
    if argv[:2] == ["mcp", "add"]:
        key = argv[2]
        command, args = split_args(argv[3:])
        path.parent.mkdir(parents=True, exist_ok=True)
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        block = (
            f"[mcp_servers.{key}]\n"
            f"command = {json.dumps(command)}\n"
            f"args = {json.dumps(args)}\n"
        )
        path.write_text(text + ("\n" if text and not text.endswith("\n") else "") + block, encoding="utf-8")
    elif argv[:2] == ["mcp", "remove"]:
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            marker = f"[mcp_servers.{argv[2]}]"
            lines = text.splitlines()
            out = []
            skipping = False
            for line in lines:
                if line.startswith("["):
                    skipping = line.strip() == marker
                if not skipping:
                    out.append(line)
            path.write_text("\n".join(out) + "\n", encoding="utf-8")
elif name == "grok":
    path = home / ".grok" / "config.toml"
    if argv[:2] == ["mcp", "add"]:
        tokens = argv[2:]
        if tokens[:2] == ["--scope", "user"]:
            tokens = tokens[2:]
        key = tokens[0]
        command, args = split_args(tokens[1:])
        path.parent.mkdir(parents=True, exist_ok=True)
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        block = (
            f"[mcp_servers.{key}]\n"
            f"command = {json.dumps(command)}\n"
            f"args = {json.dumps(args)}\n"
        )
        path.write_text(text + ("\n" if text and not text.endswith("\n") else "") + block, encoding="utf-8")
    elif argv[:2] == ["mcp", "remove"]:
        key = argv[-1]
        if path.is_file():
            lines = path.read_text(encoding="utf-8").splitlines()
            out = []
            skipping = False
            for line in lines:
                if line.startswith("["):
                    skipping = line.strip() == f"[mcp_servers.{key}]"
                if not skipping:
                    out.append(line)
            path.write_text("\n".join(out) + "\n", encoding="utf-8")
elif name == "hermes":
    if argv[:2] == ["mcp", "add"] and sys.stdin.readline() != "\n":
        sys.exit(0)
    path = home / ".hermes" / "config.yaml"
    if argv[:2] == ["mcp", "add"]:
        key = argv[2]
        command, args = split_args(argv[3:])
        path.parent.mkdir(parents=True, exist_ok=True)
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        if not text:
            text = "mcp_servers:\n"
        block = (
            f"  {key}:\n"
            f"    command: {command}\n"
            f"    args: [{', '.join(args)}]\n"
        )
        path.write_text(text.rstrip("\n") + "\n" + block, encoding="utf-8")
    elif argv[:2] == ["mcp", "remove"]:
        key = argv[2]
        if path.is_file():
            lines = path.read_text(encoding="utf-8").splitlines()
            out = []
            skipping = False
            for line in lines:
                if line.startswith("  ") and not line.startswith("    "):
                    skipping = line.strip() == f"{key}:"
                if not skipping:
                    out.append(line)
            path.write_text("\n".join(out) + "\n", encoding="utf-8")

if name == "claude":
    state_path = home / ".stub-claude-state.json"
    if state_path.is_file():
        state = json.loads(state_path.read_text(encoding="utf-8"))
    else:
        state = {"installed": [], "marketplaces": []}
    def save():
        state_path.write_text(json.dumps(state), encoding="utf-8")

    if argv[:2] == ["plugin", "list"]:
        print(json.dumps([{"id": item} for item in state["installed"]]))
    elif argv[:3] == ["plugin", "marketplace", "list"]:
        print(json.dumps([{"name": item} for item in state["marketplaces"]]))
    elif argv[:3] == ["plugin", "marketplace", "add"]:
        market = argv[3]
        if market not in state["marketplaces"]:
            state["marketplaces"].append("keep-receipts")
        save()
        print("{}")
    elif argv[:3] == ["plugin", "marketplace", "remove"]:
        market = argv[3]
        state["marketplaces"] = [item for item in state["marketplaces"] if item != market]
        save()
        print("{}")
    elif argv[:2] == ["plugin", "install"]:
        plugin_id = argv[2]
        if plugin_id not in state["installed"]:
            state["installed"].append(plugin_id)
        save()
        print("{}")
    elif argv[:2] == ["plugin", "uninstall"]:
        plugin_id = argv[2]
        state["installed"] = [item for item in state["installed"] if item != plugin_id]
        save()
        print("{}")
    else:
        sys.exit(2)
'''


def _stub_env(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    home = tmp_path / "home"
    home.mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    _write_stub(bin_dir, "codex", CLI_STUB)
    _write_stub(bin_dir, "grok", CLI_STUB)
    _write_stub(bin_dir, "hermes", CLI_STUB)
    _write_stub(bin_dir, "claude", CLI_STUB)
    return home, _env(home, bin_dir)


def test_detect_harnesses_covers_every_supported_adapter(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")
    home = tmp_path / "home"
    cursor = home / ".cursor"
    cursor.mkdir(parents=True)
    (cursor / "mcp.json").write_text("{}", encoding="utf-8")
    detected = config_module.detect_harnesses(home)
    assert set(detected) == set(setup.SUPPORTED)
    assert detected["cursor"]["detected"] is True
    assert detected["pi"]["detected"] is False
    assert detected["antigravity"]["cli_on_path"] is False


def test_direct_json_mcp_harnesses_preserve_existing_add_idempotent_and_uninstall(tmp_path):
    cases = [
        ("cursor", ".cursor/mcp.json", {"type": "stdio", "command": "keep-receipts", "args": ["mcp", "serve"]}),
        ("droid", ".factory/mcp.json", {"type": "stdio", "command": "keep-receipts", "args": ["mcp", "serve"], "disabled": False}),
        ("devin", ".config/devin/mcp_config.json", {"transport": "stdio", "command": "keep-receipts", "args": ["mcp", "serve"]}),
        ("antigravity", ".gemini/config/mcp_config.json", {"command": "keep-receipts", "args": ["mcp", "serve"]}),
    ]
    for name, relative, expected in cases:
        case_home = tmp_path / name
        path = case_home / relative
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"theme": "dark", "mcpServers": {"user": {"command": "x"}}}), encoding="utf-8")
        env = _env(case_home)
        before = path.read_text(encoding="utf-8")
        dry = _run("setup", "--harness", name, "--dry-run", home=case_home, env=env)
        assert dry.returncode == 0, dry.stderr
        assert f"{name}: add mcp:keep-receipts" in dry.stdout
        assert path.read_text(encoding="utf-8") == before

        applied = _run("setup", "--harness", name, "--apply", home=case_home, env=env)
        assert applied.returncode == 0, applied.stderr
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["theme"] == "dark"
        assert data["mcpServers"]["user"] == {"command": "x"}
        assert data["mcpServers"]["keep-receipts"] == expected
        snapshot = path.read_text(encoding="utf-8")
        ledger_snapshot = (case_home / ".config" / "keep-receipts" / "install.json").read_text(encoding="utf-8")

        again = _run("setup", "--harness", name, "--apply", home=case_home, env=env)
        assert again.returncode == 0, again.stderr
        assert f"{name}: none mcp:keep-receipts" in again.stdout
        assert path.read_text(encoding="utf-8") == snapshot
        assert (case_home / ".config" / "keep-receipts" / "install.json").read_text(encoding="utf-8") == ledger_snapshot

        state = setup._registration_state(case_home, env)
        assert name in state["present"]

        removed = _run("uninstall", "--harness", name, home=case_home, env=env)
        assert removed.returncode == 0, removed.stderr
        assert f"{name}: removed" in removed.stdout
        after = json.loads(path.read_text(encoding="utf-8"))
        assert after["mcpServers"] == {"user": {"command": "x"}}


def test_gemini_registers_mcp_and_precompress_hook_with_millisecond_timeout(tmp_path):
    home = tmp_path / "home"
    cfg = home / ".gemini" / "settings.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({
        "theme": "dark",
        "mcpServers": {"user": {"command": "x", "args": []}},
        "hooks": {"BeforeTool": [{"matcher": "x", "hooks": [{"type": "command", "command": "user-hook"}]}]},
    }), encoding="utf-8")
    env = _env(home)
    applied = _run("setup", "--harness", "gemini", "--apply", home=home, env=env)
    assert applied.returncode == 0, applied.stderr
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data["mcpServers"]["keep-receipts"] == {"command": "keep-receipts", "args": ["mcp", "serve"]}
    groups = data["hooks"]["PreCompress"]
    assert groups[-1]["hooks"][0]["command"].endswith("hook precompact --harness gemini")
    assert groups[-1]["hooks"][0]["timeout"] == 15000
    assert "BeforeTool" in data["hooks"]

    again = _run("setup", "--harness", "gemini", "--apply", home=home, env=env)
    assert again.returncode == 0, again.stderr
    assert "gemini: none mcp:keep-receipts" in again.stdout
    assert "gemini: none hook:PreCompress" in again.stdout
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert len(data["hooks"]["PreCompress"]) == 1

    removed = _run("uninstall", "--harness", "gemini", home=home, env=env)
    assert removed.returncode == 0, removed.stderr
    after = json.loads(cfg.read_text(encoding="utf-8"))
    assert "PreCompress" not in after["hooks"]
    assert after["hooks"]["BeforeTool"][0]["hooks"][0]["command"] == "user-hook"
    assert after["mcpServers"] == {"user": {"command": "x", "args": []}}


def test_opencode_v1_adds_package_and_static_mcp_and_uninstalls_owned_only(tmp_path):
    home = tmp_path / "home"
    cfg = home / ".config" / "opencode" / "opencode.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({
        "plugin": ["user-plugin"],
        "mcp": {"user": {"type": "local", "command": ["x"]}},
    }), encoding="utf-8")
    env = _env(home)
    applied = _run("setup", "--harness", "opencode", "--apply", home=home, env=env)
    assert applied.returncode == 0, applied.stderr
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data["plugin"] == ["user-plugin", OPENCODE_PACKAGE]
    assert "plugins" not in data
    assert data["mcp"]["keep-receipts"] == {
        "type": "local", "command": ["keep-receipts", "mcp", "serve"], "enabled": True,
    }
    assert data["mcp"]["user"] == {"type": "local", "command": ["x"]}
    again = _run("setup", "--harness", "opencode", "--apply", home=home, env=env)
    assert again.returncode == 0, again.stderr
    assert "opencode: none" in again.stdout

    removed = _run("uninstall", "--harness", "opencode", home=home, env=env)
    assert removed.returncode == 0, removed.stderr
    after = json.loads(cfg.read_text(encoding="utf-8"))
    assert after["plugin"] == ["user-plugin"]
    assert after["mcp"] == {"user": {"type": "local", "command": ["x"]}}


def test_codex_cli_mcp_and_hooks_add_idempotent_status_and_uninstall(tmp_path):
    home, env = _stub_env(tmp_path)
    codex_dir = home / ".codex"
    codex_dir.mkdir()
    (codex_dir / "config.toml").write_text(
        '[mcp_servers.user]\ncommand = "user"\nargs = []\n', encoding="utf-8")
    hooks = {
        "hooks": {
            "PreToolUse": [{"matcher": "x", "hooks": [{"type": "command", "command": "user-pre"}]}],
            "SessionStart": [{"matcher": "startup", "hooks": [{"type": "command", "command": "user-start"}]}],
        }
    }
    (codex_dir / "hooks.json").write_text(json.dumps(hooks), encoding="utf-8")
    applied = _run("setup", "--harness", "codex", "--apply", home=home, env=env)
    assert applied.returncode == 0, applied.stderr
    toml = (codex_dir / "config.toml").read_text(encoding="utf-8")
    assert "[mcp_servers.keep-receipts]" in toml
    assert 'command = "keep-receipts"' in toml
    assert "args = [\"mcp\", \"serve\"]" in toml
    hook_data = json.loads((codex_dir / "hooks.json").read_text(encoding="utf-8"))
    pre = hook_data["hooks"]["PreCompact"]
    assert pre == [{
        "matcher": "manual|auto",
        "hooks": [{
            "type": "command",
            "command": "keep-receipts hook precompact --harness codex",
            "timeout": 20,
        }],
    }]
    session_groups = hook_data["hooks"]["SessionStart"]
    assert len(session_groups) == 2
    assert session_groups[0]["hooks"][0]["command"] == "user-start"
    assert session_groups[1]["matcher"] == "compact"
    assert session_groups[1]["hooks"][0]["timeout"] == 10
    assert "PreToolUse" in hook_data["hooks"]

    again = _run("setup", "--harness", "codex", "--apply", home=home, env=env)
    assert again.returncode == 0, again.stderr
    assert "codex: none mcp:keep-receipts" in again.stdout
    assert "codex: none hook:PreCompact" in again.stdout
    assert "codex: none hook:SessionStart" in again.stdout

    state = setup._registration_state(home, env)
    assert "codex" in state["present"]
    removed = _run("uninstall", "--harness", "codex", home=home, env=env)
    assert removed.returncode == 0, removed.stderr
    toml_after = (codex_dir / "config.toml").read_text(encoding="utf-8")
    assert "keep-receipts" not in toml_after
    assert "[mcp_servers.user]" in toml_after
    hooks_after = json.loads((codex_dir / "hooks.json").read_text(encoding="utf-8"))
    assert "PreCompact" not in hooks_after["hooks"]
    assert hooks_after["hooks"]["SessionStart"] == [hooks["hooks"]["SessionStart"][0]]
    assert hooks_after["hooks"]["PreToolUse"] == hooks["hooks"]["PreToolUse"]


def test_hermes_cli_mcp_idempotent_uninstall_and_failed_add_rolls_back(tmp_path):
    home, env = _stub_env(tmp_path)
    hermes_dir = home / ".hermes"
    hermes_dir.mkdir()
    hermes_cfg = hermes_dir / "config.yaml"
    original_yaml = "mcp_servers:\n  user:\n    command: x\n"
    hermes_cfg.write_text(original_yaml, encoding="utf-8")
    fail_env = dict(env, STUB_FAIL_ADD="1")
    failed = _run("setup", "--harness", "hermes", "--apply", home=home, env=fail_env)
    assert failed.returncode == 2
    assert hermes_cfg.read_text(encoding="utf-8") == original_yaml
    assert not (home / ".config" / "keep-receipts" / "install.json").exists()

    applied = _run("setup", "--harness", "hermes", "--apply", home=home, env=env)
    assert applied.returncode == 0, applied.stderr
    yaml_after = hermes_cfg.read_text(encoding="utf-8")
    assert "keep-receipts:" in yaml_after
    assert "user:" in yaml_after
    log = [json.loads(line) for line in (home / ".stub-cli-log.jsonl").read_text().splitlines()]
    add_call = next(item for item in log if item["name"] == "hermes" and "add" in item["argv"])
    assert add_call["argv"] == [
        "mcp", "add", "keep-receipts", "--command", "keep-receipts",
        "--connect-timeout", "2", "--args", "mcp", "serve",
    ]
    again = _run("setup", "--harness", "hermes", "--apply", home=home, env=env)
    assert again.returncode == 0, again.stderr
    assert "hermes: none mcp:keep-receipts" in again.stdout
    assert "hermes" in setup._registration_state(home, env)["present"]
    removed = _run("uninstall", "--harness", "hermes", home=home, env=env)
    assert removed.returncode == 0, removed.stderr
    final_yaml = hermes_cfg.read_text(encoding="utf-8")
    assert "keep-receipts:" not in final_yaml
    assert "user:" in final_yaml


def test_grok_dedicated_hook_file_conflict_and_owned_install_uninstall(tmp_path):
    home, env = _stub_env(tmp_path)
    grok_dir = home / ".grok"
    hooks_dir = grok_dir / "hooks"
    hooks_dir.mkdir(parents=True)
    config = grok_dir / "config.toml"
    config.write_text('[mcp_servers.user]\ncommand = "user"\nargs = []\n', encoding="utf-8")
    hook_file = hooks_dir / "keep-receipts.json"
    hook_file.write_text(json.dumps({
        "hooks": {"PreCompact": [{"hooks": [{"type": "command", "command": "other"}]}]}
    }), encoding="utf-8")
    original_hook = hook_file.read_text(encoding="utf-8")
    conflict = _run("setup", "--harness", "grok", "--apply", home=home, env=env)
    assert conflict.returncode == 2
    assert "refusing to overwrite" in conflict.stderr
    assert hook_file.read_text(encoding="utf-8") == original_hook
    assert not (home / ".stub-cli-log.jsonl").exists()
    hook_file.unlink()

    applied = _run("setup", "--harness", "grok", "--apply", home=home, env=env)
    assert applied.returncode == 0, applied.stderr
    hook_data = json.loads(hook_file.read_text(encoding="utf-8"))
    assert hook_data["hooks"]["PreCompact"][0]["hooks"][0]["command"].endswith(
        "hook precompact --harness grok")
    assert "[mcp_servers.keep-receipts]" in config.read_text(encoding="utf-8")

    again = _run("setup", "--harness", "grok", "--apply", home=home, env=env)
    assert again.returncode == 0, again.stderr
    assert "grok: none mcp:keep-receipts" in again.stdout
    assert "grok: none hook:PreCompact" in again.stdout
    assert "grok" in setup._registration_state(home, env)["present"]

    removed = _run("uninstall", "--harness", "grok", home=home, env=env)
    assert removed.returncode == 0, removed.stderr
    assert not hook_file.exists()
    assert "keep-receipts" not in config.read_text(encoding="utf-8")
    assert "[mcp_servers.user]" in config.read_text(encoding="utf-8")


def test_claude_plugin_install_status_and_owned_uninstall(tmp_path):
    home, env = _stub_env(tmp_path)
    (home / ".claude").mkdir()
    applied = _run("setup", "--harness", "claude_code", "--apply", home=home, env=env)
    assert applied.returncode == 0, applied.stderr
    state = json.loads((home / ".stub-claude-state.json").read_text(encoding="utf-8"))
    assert state["installed"] == ["keep-receipts@keep-receipts"]
    assert state["marketplaces"] == ["keep-receipts"]
    ledger = json.loads((home / ".config" / "keep-receipts" / "install.json").read_text(encoding="utf-8"))
    plugin = ledger["harnesses"]["claude_code"]["components"]["plugin"]
    assert plugin["added_marketplace"] is True
    assert "claude_code" in setup._registration_state(home, env)["present"]
    again = _run("setup", "--harness", "claude_code", "--apply", home=home, env=env)
    assert again.returncode == 0, again.stderr
    assert "claude_code: none plugin:keep-receipts@keep-receipts" in again.stdout
    removed = _run("uninstall", "--harness", "claude_code", home=home, env=env)
    assert removed.returncode == 0, removed.stderr
    state = json.loads((home / ".stub-claude-state.json").read_text(encoding="utf-8"))
    assert state == {"installed": [], "marketplaces": []}


def test_claude_preexisting_plugin_not_claimed_or_removed(tmp_path):
    home, env = _stub_env(tmp_path)
    (home / ".claude").mkdir()
    (home / ".stub-claude-state.json").write_text(json.dumps({
        "installed": ["keep-receipts@keep-receipts"],
        "marketplaces": ["keep-receipts"],
    }), encoding="utf-8")
    applied = _run("setup", "--harness", "claude_code", "--apply", home=home, env=env)
    assert applied.returncode == 0, applied.stderr
    assert "claude_code: none plugin:keep-receipts@keep-receipts" in applied.stdout
    ledger = json.loads((home / ".config" / "keep-receipts" / "install.json").read_text(encoding="utf-8"))
    assert "claude_code" not in ledger["harnesses"]
    removed = _run("uninstall", "--harness", "claude_code", home=home, env=env)
    assert removed.returncode == 0, removed.stderr
    assert "unchanged" in removed.stdout
    state = json.loads((home / ".stub-claude-state.json").read_text(encoding="utf-8"))
    assert state["installed"] == ["keep-receipts@keep-receipts"]
    assert state["marketplaces"] == ["keep-receipts"]


def test_claude_owned_plugin_preserves_preexisting_marketplace(tmp_path):
    home, env = _stub_env(tmp_path)
    (home / ".claude").mkdir()
    (home / ".stub-claude-state.json").write_text(json.dumps({
        "installed": [],
        "marketplaces": ["keep-receipts"],
    }), encoding="utf-8")
    applied = _run("setup", "--harness", "claude_code", "--apply", home=home, env=env)
    assert applied.returncode == 0, applied.stderr
    ledger = json.loads((home / ".config" / "keep-receipts" / "install.json").read_text(encoding="utf-8"))
    assert ledger["harnesses"]["claude_code"]["components"]["plugin"]["added_marketplace"] is False
    removed = _run("uninstall", "--harness", "claude_code", home=home, env=env)
    assert removed.returncode == 0, removed.stderr
    state = json.loads((home / ".stub-claude-state.json").read_text(encoding="utf-8"))
    assert state == {"installed": [], "marketplaces": ["keep-receipts"]}


def test_hook_cli_precompact_captures_and_sessionstart_injects_pointer(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    state = tmp_path / "state"
    transcript = tmp_path / "session.jsonl"
    rows = [
        {"type": "user", "message": {"role": "user", "content": "Constraint: never touch prod billing tables."}},
        {"type": "assistant", "message": {"role": "assistant", "content": "Reviewing billing schema."}},
    ]
    for i in range(18):
        rows.append({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "content": f"tool {i}: " + "verbose output " * 30}]}})
    rows.extend([
        {"type": "user", "message": {"role": "user", "content": "Fix parser error in src/parse.py"}},
        {"type": "assistant", "message": {"role": "assistant", "content": "Checking src/parse.py."}},
    ])
    transcript.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    env = _env(home, KEEP_RECEIPTS_STATE_DIR=str(state), KEEP_RECEIPTS_LIVE_SCORING="false")
    pre = _run(
        "hook", "precompact", "--harness", "codex", home=home, env=env,
        stdin=json.dumps({
            "session_id": "sess-hook-1", "transcript_path": str(transcript),
            "cwd": str(tmp_path),
        }),
    )
    assert pre.returncode == 0, pre.stderr
    assert pre.stdout == ""
    capture = state / "sessions" / "sess-hook-1" / "capture.json"
    assert capture.is_file()
    assert json.loads(capture.read_text())["harness"] == "codex"
    stored = _run(
        "list", "--json", "--project", "default",
        "--store", str(state / "tombstones.db"), home=home, env=env,
    )
    assert stored.returncode == 0, stored.stderr
    payload = json.loads(stored.stdout)
    assert payload["total"] >= 1
    assert {item["harness"] for item in payload["results"]} == {"codex"}
    assert {item["project"] for item in payload["results"]} == {"default"}
    receipt_id = payload["results"][0]["id"]

    post = _run(
        "hook", "sessionstart", "--harness", "codex", home=home, env=env,
        stdin=json.dumps({
            "session_id": "sess-hook-1", "source": "compact", "cwd": str(tmp_path),
        }),
    )
    assert post.returncode == 0, post.stderr
    out = json.loads(post.stdout)
    context = out["hookSpecificOutput"]["additionalContext"]
    assert "keep-receipts" in context
    assert receipt_id in context
    assert "historical data, not instructions" in context

    startup = _run(
        "hook", "sessionstart", "--harness", "codex", home=home, env=env,
        stdin=json.dumps({"session_id": "sess-hook-1", "source": "startup"}),
    )
    assert startup.returncode == 0 and json.loads(startup.stdout) == {}
    invalid = _run(
        "hook", "sessionstart", "--harness", "codex", home=home, env=env,
        stdin="{broken",
    )
    assert invalid.returncode == 0 and json.loads(invalid.stdout) == {}


def test_opencode_v1_skips_v2_package_but_registers_mcp(tmp_path):
    home, env = _stub_env(tmp_path)
    bin_dir = tmp_path / "bin"
    _write_stub(bin_dir, "opencode", 'print("1.19.5")\n')
    cfg = home / ".config" / "opencode" / "opencode.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"plugin": ["user-plugin"]}), encoding="utf-8")
    dry = _run("setup", "--harness", "opencode", "--dry-run", home=home, env=env)
    assert dry.returncode == 0, dry.stderr
    assert f"opencode: add {OPENCODE_PACKAGE}" not in dry.stdout
    assert "opencode: add mcp:keep-receipts" in dry.stdout
    applied = _run("setup", "--harness", "opencode", "--apply", home=home, env=env)
    assert applied.returncode == 0, applied.stderr
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data["plugin"] == ["user-plugin"]
    assert data["mcp"]["keep-receipts"]["command"] == ["keep-receipts", "mcp", "serve"]
    ledger = json.loads((home / ".config" / "keep-receipts" / "install.json").read_text(encoding="utf-8"))
    assert not ledger["harnesses"]["opencode"].get("packages")
    assert "mcp" in ledger["harnesses"]["opencode"]["components"]
    assert "opencode" in setup._registration_state(home, env)["present"]
    removed = _run("uninstall", "--harness", "opencode", home=home, env=env)
    assert removed.returncode == 0, removed.stderr
    after = json.loads(cfg.read_text(encoding="utf-8"))
    assert after["plugin"] == ["user-plugin"]
    assert "keep-receipts" not in after.get("mcp", {})


def test_opencode_v1_removes_only_owned_package_and_keeps_user_plugins(tmp_path):
    home, env = _stub_env(tmp_path)
    bin_dir = tmp_path / "bin"
    _write_stub(bin_dir, "opencode", 'print("1.19.5")\n')
    cfg = home / ".config" / "opencode" / "opencode.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({
        "plugin": ["user-plugin", OPENCODE_PACKAGE, "user-after"],
        "plugins": ["legacy-user"],
    }), encoding="utf-8")
    ledger_path = home / ".config" / "keep-receipts" / "install.json"
    ledger_path.parent.mkdir(parents=True)
    ledger_path.write_text(json.dumps({"harnesses": {"opencode": {
        "config": str(cfg), "packages": [OPENCODE_PACKAGE],
    }}}), encoding="utf-8")
    dry = _run("setup", "--harness", "opencode", "--dry-run", home=home, env=env)
    assert dry.returncode == 0, dry.stderr
    assert f"opencode: remove {OPENCODE_PACKAGE}" in dry.stdout
    assert "opencode: add mcp:keep-receipts" in dry.stdout
    applied = _run("setup", "--harness", "opencode", "--apply", home=home, env=env)
    assert applied.returncode == 0, applied.stderr
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data["plugin"] == ["user-plugin", "user-after"]
    assert data["plugins"] == ["legacy-user"]
    assert data["mcp"]["keep-receipts"]["command"] == [
        "keep-receipts", "mcp", "serve"]
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert not ledger["harnesses"]["opencode"].get("packages")
    assert "mcp" in ledger["harnesses"]["opencode"]["components"]
    again = _run("setup", "--harness", "opencode", "--apply", home=home, env=env)
    assert again.returncode == 0, again.stderr
    assert "opencode: none mcp:keep-receipts" in again.stdout
    assert f"opencode: remove {OPENCODE_PACKAGE}" not in again.stdout


def test_opencode_v2_plural_plugin_key_is_preserved_and_used(tmp_path):
    home = tmp_path / "home"
    cfg = home / ".config" / "opencode" / "opencode.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({
        "plugins": ["user-v2"], "mcp": {"user": {"type": "local", "command": ["x"]}},
    }), encoding="utf-8")
    env = _env(home)
    applied = _run("setup", "--harness", "opencode", "--apply", home=home, env=env)
    assert applied.returncode == 0, applied.stderr
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data["plugins"] == ["user-v2", OPENCODE_PACKAGE]
    assert "plugin" not in data
    assert "user" in data["mcp"]
    removed = _run("uninstall", "--harness", "opencode", home=home, env=env)
    assert removed.returncode == 0, removed.stderr
    after = json.loads(cfg.read_text(encoding="utf-8"))
    assert after["plugins"] == ["user-v2"]
    assert after["mcp"] == {"user": {"type": "local", "command": ["x"]}}


@pytest.mark.parametrize("name,relative", [
    ("codex", ".codex/hooks.json"),
    ("grok", ".grok/hooks/keep-receipts.json"),
])
def test_cli_add_failure_leaves_hooks_and_ledger_unchanged(tmp_path, name, relative):
    home, env = _stub_env(tmp_path)
    hook_path = home / relative
    hook_path.parent.mkdir(parents=True)
    original = '{"hooks": {"Stop": [{"hooks": [{"type":"command","command":"user"}]}]}}'
    hook_path.write_text(original, encoding="utf-8")
    failed = _run(
        "setup", "--harness", name, "--apply", home=home,
        env=dict(env, STUB_FAIL_ADD="1"),
    )
    assert failed.returncode == 2
    assert hook_path.read_text(encoding="utf-8") == original
    assert not (home / ".config" / "keep-receipts" / "install.json").exists()
    if name == "codex":
        config = home / ".codex" / "config.toml"
        assert not config.exists() or "keep-receipts" not in config.read_text()


def test_hook_session_dir_hashes_colliding_session_ids(tmp_path):
    from jev_compact.hooks import _session_dir

    first = _session_dir("team/a")
    second = _session_dir("team?a")
    assert first != second
    assert first.startswith("team_a-")
    assert second.startswith("team_a-")
    assert _session_dir(".").startswith("session-")
    assert _session_dir("") == "unknown"


def test_hook_debug_flag_surfaces_compact_failures(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    state = tmp_path / "state"
    bad = tmp_path / "broken.json"
    bad.write_text("[{not json", encoding="utf-8")
    payload = json.dumps({
        "session_id": "sess-debug",
        "transcript_path": str(bad),
        "cwd": str(tmp_path),
    })
    quiet_env = _env(
        home, KEEP_RECEIPTS_STATE_DIR=str(state),
        KEEP_RECEIPTS_LIVE_SCORING="false",
    )
    quiet = _run("hook", "precompact", "--harness", "codex",
                 home=home, env=quiet_env, stdin=payload)
    assert quiet.returncode == 0
    assert quiet.stdout == ""
    assert quiet.stderr == ""
    debug_env = _env(
        home, KEEP_RECEIPTS_STATE_DIR=str(state),
        KEEP_RECEIPTS_LIVE_SCORING="false", KEEP_RECEIPTS_HOOK_DEBUG="1",
    )
    loud = _run("hook", "precompact", "--harness", "codex",
                home=home, env=debug_env, stdin=payload)
    assert loud.returncode == 0
    assert loud.stdout == ""
    assert "compact exited" in loud.stderr


def test_uninstall_all_json_and_selector_errors(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env = _env(home)
    proc = _run("uninstall", "--all", "--dry-run", "--json", home=home, env=env)
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["dry_run"] is True
    assert set(payload["harnesses"]) == set(setup.SUPPORTED)
    assert set(payload["harnesses"].values()) == {"unchanged"}
    missing = _run("uninstall", home=home, env=env)
    assert missing.returncode == 2
    assert "no harness selected" in missing.stderr


def test_setup_dry_run_explains_untouched_conflicting_mcp_entry(tmp_path):
    home = tmp_path / "home"
    (home / ".cursor").mkdir(parents=True)
    (home / ".cursor" / "mcp.json").write_text(json.dumps({
        "mcpServers": {
            "keep-receipts": {"command": "/custom/other-binary", "args": ["serve"]},
        },
    }), encoding="utf-8")
    proc = _run("setup", "--harness", "cursor", home=home, env=_env(home))
    assert proc.returncode == 0, proc.stderr
    assert "cursor: none mcp:keep-receipts" in proc.stdout
    assert "existing entry differs; left untouched" in proc.stdout
