"""Deterministic harness setup, health checks, and owned uninstall."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import tomllib
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator

SUPPORTED = (
    "pi", "opencode", "claude_code", "codex", "cursor", "gemini",
    "hermes", "grok", "droid", "devin", "antigravity",
)
PACKAGE_HARNESSES = ("pi", "opencode")
MCP_KEY = "keep-receipts"
PLUGIN_MARKETPLACE = "keep-receipts"
PLUGIN_ID = "keep-receipts@keep-receipts"
CLAUDE_MARKETPLACE_SOURCE = "duketopceo/keep-receipts"
DEFAULT_PACKAGE_SPECS = {
    "pi": "git:github.com/duketopceo/keep-receipts",
    "opencode": "github:duketopceo/keep-receipts",
}

if TYPE_CHECKING:
    from mcp_restore.store import TombstoneStore


class SetupError(RuntimeError):
    pass


@dataclass(frozen=True)
class Harness:
    name: str
    package_key: str
    source_field: str
    settings_path: Path
    marker: Path


def _opencode_path(home: Path, env: dict[str, str] | None = None) -> Path:
    environment = os.environ if env is None else env
    xdg = environment.get("XDG_CONFIG_HOME")
    root = Path(xdg).expanduser() / "opencode" if xdg else home / ".config" / "opencode"
    for name in ("opencode.jsonc", "opencode.json"):
        candidate = root / name
        if candidate.exists():
            return candidate
    return root / "opencode.json"


def harnesses(home: Path, env: dict[str, str] | None = None) -> dict[str, Harness]:
    opencode_path = _opencode_path(home, env)
    return {
        "pi": Harness(
            "pi", "packages", "source", home / ".pi" / "agent" / "settings.json",
            home / ".pi" / "agent",
        ),
        "opencode": Harness(
            "opencode", "plugin", "package", opencode_path, opencode_path.parent,
        ),
        "claude_code": Harness(
            "claude_code", "", "", home / ".claude" / "settings.json",
            home / ".claude",
        ),
        "codex": Harness(
            "codex", "", "", home / ".codex" / "hooks.json", home / ".codex",
        ),
        "cursor": Harness(
            "cursor", "", "", home / ".cursor" / "mcp.json", home / ".cursor",
        ),
        "gemini": Harness(
            "gemini", "", "", home / ".gemini" / "settings.json", home / ".gemini",
        ),
        "hermes": Harness(
            "hermes", "", "", home / ".hermes" / "config.yaml", home / ".hermes",
        ),
        "grok": Harness(
            "grok", "", "", home / ".grok" / "hooks" / "keep-receipts.json",
            home / ".grok",
        ),
        "droid": Harness(
            "droid", "", "", home / ".factory" / "mcp.json", home / ".factory",
        ),
        "devin": Harness(
            "devin", "", "", home / ".config" / "devin" / "mcp_config.json",
            home / ".config" / "devin",
        ),
        "antigravity": Harness(
            "antigravity", "", "", home / ".gemini" / "config" / "mcp_config.json",
            home / ".gemini" / "config",
        ),
    }


def _ledger_path(home: Path) -> Path:
    return home / ".config" / "keep-receipts" / "install.json"


@contextmanager
def _ledger_lock(home: Path) -> Iterator[None]:
    lock_path = _ledger_path(home).with_name("install.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _string_end(text: str, index: int) -> int:
    index += 1
    while index < len(text):
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == '"':
            return index + 1
        index += 1
    return index


def _strip_jsonc_comments(text: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == '"':
            end = _string_end(text, i)
            out.append(text[i:end])
            i = end
            continue
        if ch == "/" and i + 1 < len(text) and text[i + 1] == "/":
            i += 2
            while i < len(text) and text[i] not in "\r\n":
                i += 1
            continue
        if ch == "/" and i + 1 < len(text) and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end < 0:
                raise ValueError("unterminated block comment")
            for comment_char in text[i + 2:end]:
                out.append(comment_char if comment_char in "\r\n" else " ")
            i = end + 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_jsonc_trailing_commas(text: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == '"':
            end = _string_end(text, i)
            out.append(text[i:end])
            i = end
            continue
        if ch == ",":
            j = i + 1
            while j < len(text) and text[j].isspace():
                j += 1
            if j < len(text) and text[j] in "}]":
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_jsonc(text: str) -> str:
    return _strip_jsonc_trailing_commas(_strip_jsonc_comments(text))


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".jsonc":
            text = _strip_jsonc(text)
        value = json.loads(text)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise SetupError(f"cannot read config {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise SetupError(f"config {path} must be a JSON object")
    return value


def _write_json(path: Path, value: dict) -> None:
    target = path.resolve(strict=False) if path.is_symlink() else path
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.keep-receipts.", suffix=".tmp", dir=target.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(value, indent=2) + "\n")
        try:
            mode = target.stat().st_mode & 0o777
        except OSError:
            mode = 0o600
        os.chmod(tmp, mode)
        tmp.replace(target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _entry_source(entry: object, field: str) -> str | None:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        source = entry.get(field)
        return source if isinstance(source, str) else None
    return None


def _record_packages(record: object) -> list[str]:
    if not isinstance(record, dict):
        return []
    packages = record.get("packages")
    if isinstance(packages, list):
        return [item for item in packages if isinstance(item, str) and item]
    package = record.get("package")
    return [package] if isinstance(package, str) and package else []


def _package_for(name: str, package: str) -> str:
    if name == "opencode" and package.startswith("npm:"):
        return package[4:]
    return package


def _package_keys(harness: Harness) -> tuple[str, ...]:
    if harness.name == "opencode":
        # OpenCode v1 uses `plugin`; v2 renamed it to `plugins` but still
        # normalizes the legacy key. Read and remove either owned shape.
        return ("plugin", "plugins")
    return (harness.package_key,)


def _package_entries(data: dict, harness: Harness) -> list:
    entries: list = []
    for key in _package_keys(harness):
        value = data.get(key, [])
        if not isinstance(value, list):
            raise SetupError(f"config {harness.settings_path} has non-list {key}")
        entries.extend(value)
    return entries


def _has_package(data: dict, harness: Harness, package: str) -> bool:
    entries = _package_entries(data, harness)
    return any(_entry_source(e, harness.source_field) == package for e in entries)


def _add_package(data: dict, harness: Harness, package: str) -> None:
    key = harness.package_key
    if harness.name == "opencode" and "plugins" in data and "plugin" not in data:
        key = "plugins"
    entries = data.setdefault(key, [])
    if not isinstance(entries, list):
        raise SetupError(f"config {harness.settings_path} has non-list {key}")
    entries.append(package)


def _remove_package(data: dict, harness: Harness, package: str) -> bool:
    for key in _package_keys(harness):
        entries = data.get(key, [])
        if not isinstance(entries, list):
            raise SetupError(f"config {harness.settings_path} has non-list {key}")
        for index, entry in enumerate(entries):
            if _entry_source(entry, harness.source_field) == package:
                entries.pop(index)
                return True
    return False


def detect(home: Path, env: dict[str, str] | None = None, name: str = "") -> bool:
    entry = harnesses(home, env)[name]
    return entry.marker.exists() or entry.settings_path.exists()


def find_runtime(home: Path, env: dict[str, str]) -> str | None:
    explicit = env.get("KEEP_RECEIPTS_BIN")
    if explicit:
        if os.sep not in explicit or (
            Path(explicit).is_file() and os.access(explicit, os.X_OK)
        ):
            return explicit
    stable = [str(home / ".local" / "bin" / "keep-receipts")]
    fallback: list[str] = []
    for directory in env.get("PATH", "").split(os.pathsep):
        if not directory:
            continue
        candidate = str(Path(directory) / "keep-receipts")
        # uv run exposes a throwaway build path that vanishes after exit;
        # never persist that path in a harness config.
        if "/.cache/uv/" in candidate:
            fallback.append(candidate)
        else:
            stable.append(candidate)
    for candidate in stable + fallback:
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def _opencode_supports_package(env: dict[str, str]) -> bool:
    binary = shutil.which("opencode", path=env.get("PATH", ""))
    if not binary:
        return True
    try:
        proc = subprocess.run(
            [binary, "--version"], env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=3, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return True
    if proc.returncode != 0:
        return True
    match = re.search(r"(\d+)\.", proc.stdout.strip())
    return not match or int(match.group(1)) >= 2


def _runtime(home: Path, env: dict[str, str]) -> str:
    return find_runtime(home, env) or "keep-receipts"


def _read_toml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        with path.open("rb") as handle:
            value = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise SetupError(f"cannot read config {path}: {exc}") from exc
    return value


def _primary_config(name: str, home: Path, env: dict[str, str]) -> Path:
    specs = harnesses(home, env)
    if name == "codex":
        return home / ".codex" / "config.toml"
    if name == "grok":
        return home / ".grok" / "config.toml"
    return specs[name].settings_path


def _json_mcp_spec(name: str, home: Path, env: dict[str, str]) -> dict[str, Any] | None:
    runtime = _runtime(home, env)
    args = ["mcp", "serve"]
    if name == "opencode":
        return {
            "config": _opencode_path(home, env),
            "container": "mcp",
            "entry": {"type": "local", "command": [runtime, *args], "enabled": True},
        }
    specs: dict[str, dict[str, Any]] = {
        "cursor": {
            "config": home / ".cursor" / "mcp.json",
            "container": "mcpServers",
            "entry": {"type": "stdio", "command": runtime, "args": args},
        },
        "gemini": {
            "config": home / ".gemini" / "settings.json",
            "container": "mcpServers",
            "entry": {"command": runtime, "args": args},
        },
        "droid": {
            "config": home / ".factory" / "mcp.json",
            "container": "mcpServers",
            "entry": {
                "type": "stdio", "command": runtime, "args": args, "disabled": False,
            },
        },
        "devin": {
            "config": home / ".config" / "devin" / "mcp_config.json",
            "container": "mcpServers",
            "entry": {"transport": "stdio", "command": runtime, "args": args},
        },
        "antigravity": {
            "config": home / ".gemini" / "config" / "mcp_config.json",
            "container": "mcpServers",
            "entry": {"command": runtime, "args": args},
        },
    }
    return specs.get(name)


def _cli_mcp_spec(name: str, home: Path, env: dict[str, str]) -> dict[str, Any] | None:
    runtime = _runtime(home, env)
    if name == "codex":
        return {
            "harness": name,
            "config": home / ".codex" / "config.toml",
            "command": runtime,
            "args": ["mcp", "serve"],
            "argv": ["mcp", "add", MCP_KEY, "--", runtime, "mcp", "serve"],
            "remove_argv": ["mcp", "remove", MCP_KEY],
        }
    if name == "grok":
        return {
            "harness": name,
            "config": home / ".grok" / "config.toml",
            "command": runtime,
            "args": ["mcp", "serve"],
            "argv": [
                "mcp", "add", "--scope", "user", MCP_KEY, "--", runtime,
                "mcp", "serve",
            ],
            "remove_argv": ["mcp", "remove", "--scope", "user", MCP_KEY],
        }
    if name == "hermes":
        return {
            "harness": name,
            "config": home / ".hermes" / "config.yaml",
            "command": runtime,
            "args": ["mcp", "serve"],
            "argv": [
                "mcp", "add", MCP_KEY, "--command", runtime,
                "--connect-timeout", "2", "--args", "mcp", "serve",
            ],
            "remove_argv": ["mcp", "remove", MCP_KEY],
        }
    return None


def _hermes_mcp_names(path: Path) -> list[str]:
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise SetupError(f"cannot read config {path}: {exc}") from exc
    names: list[str] = []
    in_section = False
    for raw in lines:
        stripped = raw.strip()
        if not in_section:
            if stripped.startswith("mcp_servers:"):
                tail = stripped[len("mcp_servers:"):].split("#", 1)[0].strip()
                if tail in ("{}", "null", "~"):
                    return []
                if tail:
                    continue
                in_section = True
            continue
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent == 0:
            break
        if indent == 2 and not stripped.startswith("-"):
            key = stripped.split(":", 1)[0].strip().strip("\"'")
            if key:
                names.append(key)
    return names


def _cli_mcp_entry(spec: dict[str, Any]) -> dict[str, Any] | None:
    path = Path(spec["config"])
    name = spec["harness"]
    if name == "hermes":
        return {} if MCP_KEY in _hermes_mcp_names(path) else None
    data = _read_toml(path)
    servers = data.get("mcp_servers")
    if servers is None:
        return None
    if not isinstance(servers, dict):
        raise SetupError(f"config {path} has non-table mcp_servers")
    entry = servers.get(MCP_KEY)
    return entry if isinstance(entry, dict) else None


def _cli_mcp_present(spec: dict[str, Any]) -> bool:
    return _cli_mcp_entry(spec) is not None


def _cli_mcp_matches(spec: dict[str, Any]) -> bool:
    entry = _cli_mcp_entry(spec)
    if entry is None:
        return False
    if spec["harness"] == "hermes":
        return True
    return entry.get("command") == spec["command"] and entry.get("args") == spec["args"]


def _hook_specs(name: str, home: Path, env: dict[str, str]) -> list[dict[str, Any]] | None:
    runtime = _runtime(home, env)
    if name == "codex":
        return [
            {
                "config": home / ".codex" / "hooks.json",
                "event": "PreCompact",
                "matcher": "manual|auto",
                "command": f"{shlex.quote(runtime)} hook precompact --harness codex",
                "timeout": 20,
            },
            {
                "config": home / ".codex" / "hooks.json",
                "event": "SessionStart",
                "matcher": "compact",
                "command": f"{shlex.quote(runtime)} hook sessionstart --harness codex",
                "timeout": 10,
            },
        ]
    if name == "gemini":
        return [
            {
                "config": home / ".gemini" / "settings.json",
                "event": "PreCompress",
                "matcher": None,
                "command": f"{shlex.quote(runtime)} hook precompact --harness gemini",
                "timeout": 15000,
                "hook_type": "command",
                "name": "keep-receipts",
            },
        ]
    return None


def _hook_file_spec(name: str, home: Path, env: dict[str, str]) -> dict[str, Any] | None:
    if name != "grok":
        return None
    runtime = _runtime(home, env)
    return {
        "config": home / ".grok" / "hooks" / "keep-receipts.json",
        "event": "PreCompact",
        "matcher": None,
        "command": f"{shlex.quote(runtime)} hook precompact --harness grok",
        "timeout": 20,
    }


def _hooks_container(data: dict, path: Path) -> dict[str, Any]:
    hooks = data.get("hooks")
    if hooks is None:
        return {}
    if not isinstance(hooks, dict):
        raise SetupError(f"config {path} has non-object hooks")
    return hooks


def _has_hook(data: dict, event: str, command: str) -> bool:
    hooks = data.get("hooks")
    if hooks is None:
        return False
    if not isinstance(hooks, dict):
        raise SetupError("config has non-object hooks")
    groups = hooks.get(event)
    if groups is None:
        return False
    if not isinstance(groups, list):
        raise SetupError(f"hook event {event} must be a list")
    for group in groups:
        if not isinstance(group, dict):
            raise SetupError(f"hook event {event} contains a non-object group")
        inner = group.get("hooks")
        if inner is None:
            continue
        if not isinstance(inner, list):
            raise SetupError(f"hook group in {event} has non-list hooks")
        for hook in inner:
            if isinstance(hook, dict) and hook.get("command") == command:
                return True
    return False


def _add_hook(data: dict, spec: dict[str, Any]) -> None:
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise SetupError("config has non-object hooks")
    event = spec["event"]
    groups = hooks.setdefault(event, [])
    if not isinstance(groups, list):
        raise SetupError(f"hook event {event} must be a list")
    hook: dict[str, Any] = {"type": spec.get("hook_type", "command")}
    if spec.get("name"):
        hook["name"] = spec["name"]
    hook["command"] = spec["command"]
    hook["timeout"] = spec["timeout"]
    group: dict[str, Any] = {}
    if spec.get("matcher") is not None:
        group["matcher"] = spec["matcher"]
    group["hooks"] = [hook]
    groups.append(group)


def _remove_hook(data: dict, event: str, command: str) -> bool:
    hooks = data.get("hooks")
    if hooks is None:
        return False
    if not isinstance(hooks, dict):
        raise SetupError("config has non-object hooks")
    groups = hooks.get(event)
    if groups is None:
        return False
    if not isinstance(groups, list):
        raise SetupError(f"hook event {event} must be a list")
    changed = False
    kept_groups: list[Any] = []
    for group in groups:
        if not isinstance(group, dict):
            kept_groups.append(group)
            continue
        inner = group.get("hooks")
        if not isinstance(inner, list):
            kept_groups.append(group)
            continue
        kept_hooks = [
            hook for hook in inner
            if not (isinstance(hook, dict) and hook.get("command") == command)
        ]
        if len(kept_hooks) != len(inner):
            changed = True
        if kept_hooks:
            updated = dict(group)
            updated["hooks"] = kept_hooks
            kept_groups.append(updated)
        elif len(inner) == 0:
            kept_groups.append(group)
    if changed:
        if kept_groups:
            hooks[event] = kept_groups
        else:
            hooks.pop(event, None)
    return changed


def _grok_hook_payload(spec: dict[str, Any]) -> dict[str, Any]:
    data: dict[str, Any] = {}
    _add_hook(data, spec)
    return data


def _run_cli(
    argv: list[str], env: dict[str, str], timeout: int = 30,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        if input_text is None:
            proc = subprocess.run(
                argv, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                text=True, timeout=timeout, check=False,
            )
        else:
            proc = subprocess.run(
                argv, env=env, input=input_text, capture_output=True,
                text=True, timeout=timeout, check=False,
            )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SetupError(f"{Path(argv[0]).name} command failed: {exc}") from exc
    if proc.returncode != 0:
        raise SetupError(
            f"{Path(argv[0]).name} command failed with exit code {proc.returncode}")
    return proc


def _run_json(argv: list[str], env: dict[str, str], timeout: int = 30) -> Any:
    proc = _run_cli(argv, env, timeout=timeout)
    text = proc.stdout.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        for line in reversed(text.splitlines()):
            candidate = line.strip()
            if not candidate.startswith(("{", "[")):
                continue
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                continue
    raise SetupError(f"{Path(argv[0]).name} returned invalid JSON")


def _claude_binary(env: dict[str, str]) -> str:
    binary = shutil.which("claude", path=env.get("PATH", ""))
    if not binary:
        raise SetupError("claude CLI not found on PATH")
    return binary


def _claude_state(env: dict[str, str]) -> dict[str, Any]:
    binary = _claude_binary(env)
    plugins = _run_json([binary, "plugin", "list", "--json"], env)
    markets = _run_json([binary, "plugin", "marketplace", "list", "--json"], env)
    installed: set[str] = set()
    if isinstance(plugins, list):
        for item in plugins:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                installed.add(item["id"])
    available: set[str] = set()
    if isinstance(markets, list):
        for item in markets:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                available.add(item["name"])
    return {
        "binary": binary,
        "installed": installed,
        "marketplaces": available,
        "plugin_installed": PLUGIN_ID in installed,
        "marketplace_installed": PLUGIN_MARKETPLACE in available,
    }


def _claude_quiet(argv: list[str], env: dict[str, str]) -> None:
    try:
        _run_cli(argv, env, timeout=30)
    except SetupError:
        return


class _Transaction:
    def __init__(self) -> None:
        self._originals: dict[Path, tuple[bytes | None, int | None]] = {}
        self._undos: list[Callable[[], None]] = []

    @staticmethod
    def _target(path: Path) -> Path:
        return path.resolve(strict=False) if path.is_symlink() else path

    def capture(self, path: Path) -> None:
        target = self._target(path)
        if target in self._originals:
            return
        try:
            stat = target.stat()
            self._originals[target] = (target.read_bytes(), stat.st_mode & 0o777)
        except FileNotFoundError:
            self._originals[target] = (None, None)
        except OSError as exc:
            raise SetupError(f"cannot snapshot {path}: {exc}") from exc

    def write_json(self, path: Path, value: dict) -> None:
        self.capture(path)
        _write_json(path, value)

    def unlink(self, path: Path) -> None:
        self.capture(path)
        self._target(path).unlink(missing_ok=True)

    def add_undo(self, callback: Callable[[], None]) -> None:
        self._undos.append(callback)

    def rollback(self) -> None:
        for callback in reversed(self._undos):
            try:
                callback()
            except Exception:
                pass
        for target, (data, mode) in reversed(list(self._originals.items())):
            try:
                if data is None:
                    target.unlink(missing_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_name = tempfile.mkstemp(
                    prefix=f".{target.name}.rollback.", suffix=".tmp",
                    dir=target.parent,
                )
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                os.chmod(tmp_name, mode if mode is not None else 0o600)
                Path(tmp_name).replace(target)
            except OSError:
                pass


def _selected_harnesses(
    home: Path, env: dict[str, str], all_supported: bool, names: list[str] | None,
) -> list[str]:
    if names:
        selected = list(dict.fromkeys(names))
        unknown = [name for name in selected if name not in SUPPORTED]
        if unknown:
            raise SetupError(f"unsupported harness: {unknown[0]}")
        return selected
    if all_supported:
        return [
            name for name in SUPPORTED
            if detect(home, env, name)
        ]
    raise SetupError("no harness selected; pass --harness or --all")


def _ledger_harnesses(ledger: dict) -> dict:
    owned = ledger.get("harnesses", {})
    if not isinstance(owned, dict):
        raise SetupError("invalid ownership ledger")
    return owned


def _component(record: dict, name: str) -> dict[str, Any] | None:
    components = record.get("components")
    if not isinstance(components, dict):
        return None
    value = components.get(name)
    return value if isinstance(value, dict) else None


def _component_matches(component: dict[str, Any] | None, name: str, path: Path) -> bool:
    if not isinstance(component, dict):
        return False
    return component.get("config") == str(path) and component.get("kind") == name


def _planned_package_removals(
    name: str, spec: Harness, record: dict, package: str,
) -> list[dict[str, Any]]:
    old_path = record.get("config")
    if not isinstance(old_path, str):
        return []
    old_path_obj = Path(old_path)
    if old_path_obj == spec.settings_path:
        return []
    old_harness = replace(spec, settings_path=old_path_obj)
    old_data = _read_json(old_path_obj)
    if not _has_package(old_data, old_harness, package):
        return []
    return [{
        "harness": name,
        "config": str(old_path_obj),
        "package": package,
        "action": "remove",
        "component": "package",
    }]


def _unsupported_package_removals(
    name: str, spec: Harness, record: dict,
) -> list[dict[str, Any]]:
    packages = _record_packages(record)
    if not packages:
        return []
    paths = [spec.settings_path]
    old_path = record.get("config")
    if isinstance(old_path, str) and Path(old_path) != spec.settings_path:
        paths.append(Path(old_path))
    changes: list[dict[str, Any]] = []
    seen: set[Path] = set()
    for path in paths:
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        data = _read_json(path)
        old_harness = replace(spec, settings_path=path)
        for package in packages:
            normalized = _package_for(name, package)
            if not _has_package(data, old_harness, normalized):
                continue
            changes.append({
                "harness": name,
                "config": str(path),
                "package": normalized,
                "action": "remove",
                "component": "package",
            })
    return changes


def _planned_mcp_removal(
    name: str, path: Path, record: dict,
) -> list[dict[str, Any]]:
    component = _component(record, "mcp")
    if not component:
        return []
    old_config = component.get("config")
    if not isinstance(old_config, str):
        return []
    if Path(old_config) == path:
        return []
    old_path = Path(old_config)
    if not old_path.is_file() or component.get("kind") != "json":
        return []
    data = _read_json(old_path)
    container = data.get(component.get("container", ""))
    if not isinstance(container, dict):
        return []
    key = component.get("key", MCP_KEY)
    if container.get(key) != component.get("entry"):
        return []
    return [{
        "harness": name,
        "config": str(old_path),
        "package": f"mcp:{key}",
        "action": "remove",
        "component": "mcp",
        "container": component.get("container"),
        "key": key,
    }]


def _planned_hook_removals(
    name: str, path: Path, record: dict,
) -> list[dict[str, Any]]:
    component = _component(record, "hooks")
    if not component:
        return []
    old_config = component.get("config")
    if not isinstance(old_config, str) or Path(old_config) == path:
        return []
    old_path = Path(old_config)
    if not old_path.is_file():
        return []
    data = _read_json(old_path)
    events = component.get("events")
    if not isinstance(events, dict):
        return []
    changes: list[dict[str, Any]] = []
    for event, commands in events.items():
        if not isinstance(commands, list):
            continue
        for command in commands:
            if not isinstance(command, str):
                continue
            if _has_hook(data, event, command):
                changes.append({
                    "harness": name,
                    "config": str(old_path),
                    "package": f"hook:{event}",
                    "action": "remove",
                    "component": "hooks",
                    "event": event,
                    "command": command,
                })
    return changes


def _planned_hooks_file_removal(
    name: str, path: Path, record: dict,
) -> list[dict[str, Any]]:
    component = _component(record, "hooks_file")
    if not component:
        return []
    old_config = component.get("config")
    if not isinstance(old_config, str) or Path(old_config) == path:
        return []
    old_path = Path(old_config)
    if not old_path.is_file():
        return []
    marker = component.get("marker", "")
    if not isinstance(marker, str):
        return []
    try:
        data = _read_json(old_path)
    except SetupError:
        return []
    if not _has_hook(data, component.get("event", "PreCompact"), marker):
        return []
    return [{
        "harness": name,
        "config": str(old_path),
        "package": "hook:PreCompact",
        "action": "remove",
        "component": "hooks_file",
        "event": component.get("event", "PreCompact"),
        "command": marker,
    }]


def _package_changes(
    name: str, home: Path, env: dict[str, str], package: str, record: dict,
) -> list[dict[str, Any]]:
    spec = harnesses(home, env)[name]
    desired_package = _package_for(name, package)
    changes = _planned_package_removals(name, spec, record, desired_package)
    data = _read_json(spec.settings_path)
    if _has_package(data, spec, desired_package):
        action = "none"
    else:
        action = "add"
    change = {
        "harness": name,
        "config": str(spec.settings_path),
        "package": package,
        "action": action,
        "component": "package",
    }
    if action == "none":
        change["detail"] = "already configured"
    changes.append(change)
    return changes


def _mcp_json_changes(
    name: str, home: Path, env: dict[str, str], record: dict,
) -> list[dict[str, Any]]:
    spec = _json_mcp_spec(name, home, env)
    if spec is None:
        return []
    path = Path(spec["config"])
    container_name = spec["container"]
    entry = spec["entry"]
    data = _read_json(path)
    container = data.get(container_name)
    if container is not None and not isinstance(container, dict):
        raise SetupError(f"config {path} has non-object {container_name}")
    current = container.get(MCP_KEY) if isinstance(container, dict) else None
    previous = _component(record, "mcp")
    owned_same = (
        isinstance(previous, dict)
        and previous.get("kind") == "json"
        and previous.get("config") == str(path)
        and previous.get("container") == container_name
    )
    if current is None:
        action = "add"
    elif current == entry:
        action = "none"
    elif owned_same:
        action = "add"
    else:
        action = "none"
    changes = _planned_mcp_removal(name, path, record)
    change: dict[str, Any] = {
        "harness": name,
        "config": str(path),
        "package": f"mcp:{MCP_KEY}",
        "action": action,
        "component": "mcp",
        "kind": "json",
        "container": container_name,
        "entry": entry,
    }
    if action == "none":
        change["detail"] = (
            "already configured" if current == entry
            else "existing entry differs; left untouched"
        )
    changes.append(change)
    return changes


def _mcp_cli_changes(
    name: str, home: Path, env: dict[str, str], record: dict,
) -> list[dict[str, Any]]:
    spec = _cli_mcp_spec(name, home, env)
    if spec is None:
        return []
    path = Path(spec["config"])
    present = _cli_mcp_present(spec)
    previous = _component(record, "mcp")
    owned_same = (
        isinstance(previous, dict)
        and previous.get("kind") == "cli"
        and previous.get("harness") == name
        and previous.get("config") == str(path)
    )
    matches = _cli_mcp_matches(spec) if present else False
    if not present:
        action = "add"
    elif owned_same and not matches:
        action = "add"
    else:
        action = "none"
    change: dict[str, Any] = {
        "harness": name,
        "config": str(path),
        "package": f"mcp:{MCP_KEY}",
        "action": action,
        "component": "mcp",
        "kind": "cli",
        "command": spec["command"],
        "args": spec["args"],
    }
    if action == "none":
        if not matches:
            change["detail"] = "existing entry differs; left untouched"
        elif owned_same:
            change["detail"] = "already configured"
        else:
            change["detail"] = "already configured (not managed)"
    return [change]


def _hook_json_changes(
    name: str, home: Path, env: dict[str, str], record: dict,
) -> list[dict[str, Any]]:
    specs = _hook_specs(name, home, env) or []
    if not specs:
        return []
    path = Path(specs[0]["config"])
    data = _read_json(path)
    _hooks_container(data, path)
    changes = _planned_hook_removals(name, path, record)
    for spec in specs:
        action = "none" if _has_hook(data, spec["event"], spec["command"]) else "add"
        changes.append({
            "harness": name,
            "config": str(path),
            "package": f"hook:{spec['event']}",
            "action": action,
            "component": "hooks",
            "event": spec["event"],
            "matcher": spec.get("matcher"),
            "command": spec["command"],
            "timeout": spec["timeout"],
            "hook_type": spec.get("hook_type", "command"),
            "name": spec.get("name"),
        })
    return changes


def _hook_file_changes(
    name: str, home: Path, env: dict[str, str], record: dict,
) -> list[dict[str, Any]]:
    spec = _hook_file_spec(name, home, env)
    if spec is None:
        return []
    path = Path(spec["config"])
    changes = _planned_hooks_file_removal(name, path, record)
    if path.exists():
        data = _read_json(path)
        if _has_hook(data, spec["event"], spec["command"]):
            action = "none"
        else:
            raise SetupError(
                f"refusing to overwrite unknown hook file {path}; "
                "remove it or inspect its existing hooks")
    else:
        action = "add"
    changes.append({
        "harness": name,
        "config": str(path),
        "package": f"hook:{spec['event']}",
        "action": action,
        "component": "hooks_file",
        "event": spec["event"],
        "matcher": spec.get("matcher"),
        "command": spec["command"],
        "timeout": spec["timeout"],
    })
    return changes


def _plugin_changes(
    name: str, home: Path, env: dict[str, str], record: dict,
) -> list[dict[str, Any]]:
    state = _claude_state(env)
    if state["plugin_installed"]:
        action = "none"
    else:
        action = "add"
    change = {
        "harness": name,
        "config": str(home / ".claude" / "settings.json"),
        "package": f"plugin:{PLUGIN_ID}",
        "action": action,
        "component": "plugin",
        "marketplace": PLUGIN_MARKETPLACE,
        "plugin": PLUGIN_ID,
        "add_marketplace": not state["marketplace_installed"],
    }
    if action == "none":
        change["detail"] = "already configured"
    return [change]


def plan(
    home: Path,
    env: dict[str, str],
    all_supported: bool,
    names: list[str] | None,
    package: str | None,
) -> list[dict[str, Any]]:
    home = home.expanduser()
    selected = _selected_harnesses(home, env, all_supported, names)
    ledger = _read_json(_ledger_path(home))
    owned = _ledger_harnesses(ledger)
    changes: list[dict[str, Any]] = []
    for name in selected:
        previous = owned.get(name)
        record = previous if isinstance(previous, dict) else {}
        if name in PACKAGE_HARNESSES:
            if name != "opencode" or _opencode_supports_package(env):
                package_spec = _package_for(
                    name, package or DEFAULT_PACKAGE_SPECS[name])
                changes.extend(
                    _package_changes(name, home, env, package_spec, record))
            else:
                spec = harnesses(home, env)[name]
                changes.extend(
                    _unsupported_package_removals(name, spec, record))
        if name in ("pi", "opencode", "cursor", "gemini", "droid", "devin", "antigravity"):
            if name in ("pi",):
                continue
            changes.extend(_mcp_json_changes(name, home, env, record))
        if name in ("codex", "grok", "hermes"):
            changes.extend(_mcp_cli_changes(name, home, env, record))
        if name in ("codex", "gemini"):
            changes.extend(_hook_json_changes(name, home, env, record))
        if name == "grok":
            changes.extend(_hook_file_changes(name, home, env, record))
        if name == "claude_code":
            changes.extend(_plugin_changes(name, home, env, record))
    return changes


def apply(
    home: Path, env: dict[str, str], *, all_supported: bool,
    names: list[str] | None, package: str | None,
) -> list[dict[str, Any]]:
    with _ledger_lock(home):
        return _apply_locked(
            home, env, all_supported=all_supported, names=names, package=package)


def _apply_locked(
    home: Path, env: dict[str, str], *, all_supported: bool,
    names: list[str] | None, package: str | None,
) -> list[dict[str, Any]]:
    changes = plan(
        home, env, all_supported=all_supported, names=names, package=package)
    specs = harnesses(home, env)
    ledger_path = _ledger_path(home)
    ledger = _read_json(ledger_path)
    owned = _ledger_harnesses(ledger)
    ledger["harnesses"] = owned
    txn = _Transaction()
    touched = False
    try:
        for name in list(dict.fromkeys(change["harness"] for change in changes)):
            name_changes = [
                change for change in changes
                if change["harness"] == name and change["action"] != "none"
            ]
            if not name_changes:
                continue
            touched = True
            previous = owned.get(name)
            record = deepcopy(previous) if isinstance(previous, dict) else {}
            packages = _record_packages(record)
            primary = str(_primary_config(name, home, env))
            if (
                name in PACKAGE_HARNESSES
                and isinstance(record.get("config"), str)
                and record.get("config") != primary
            ):
                packages = []
            raw_components = record.get("components")
            components = (
                deepcopy(raw_components) if isinstance(raw_components, dict) else {}
            )
            for change in name_changes:
                if change["action"] != "remove":
                    continue
                kind = change.get("component", "package")
                path = Path(change["config"])
                if kind == "package":
                    data = _read_json(path)
                    old_harness = replace(specs[name], settings_path=path)
                    if _remove_package(data, old_harness, change["package"]):
                        txn.write_json(path, data)
                    packages = [
                        item for item in packages if item != change["package"]
                    ]
                elif kind == "mcp":
                    data = _read_json(path)
                    container_name = change.get("container")
                    container = data.get(container_name)
                    component = components.get("mcp")
                    if (
                        isinstance(container, dict)
                        and isinstance(component, dict)
                        and container.get(change["key"]) == component.get("entry")
                    ):
                        container.pop(change["key"], None)
                        txn.write_json(path, data)
                        if (
                            component.get("config") == str(path)
                            and component.get("key") == change["key"]
                        ):
                            components.pop("mcp", None)
                elif kind == "hooks":
                    data = _read_json(path)
                    if _remove_hook(data, change["event"], change["command"]):
                        txn.write_json(path, data)
                    component = components.get("hooks")
                    if (
                        isinstance(component, dict)
                        and component.get("config") == str(path)
                    ):
                        events = component.get("events")
                        if isinstance(events, dict):
                            commands = events.get(change["event"])
                            if isinstance(commands, list):
                                events[change["event"]] = [
                                    item for item in commands
                                    if item != change["command"]
                                ]
                                if not events[change["event"]]:
                                    events.pop(change["event"], None)
                        if not events:
                            components.pop("hooks", None)
                elif kind == "hooks_file":
                    if path.is_file():
                        try:
                            data = _read_json(path)
                        except SetupError:
                            data = {}
                        if _has_hook(
                            data, change["event"], change["command"],
                        ):
                            txn.unlink(path)
                    component = components.get("hooks_file")
                    if (
                        isinstance(component, dict)
                        and component.get("config") == str(path)
                    ):
                        components.pop("hooks_file", None)

            for change in name_changes:
                if change["action"] != "add":
                    continue
                kind = change.get("component", "package")
                path = Path(change["config"])
                if kind == "package":
                    spec = specs[name]
                    desired = _package_for(name, change["package"])
                    data = _read_json(path)
                    if not _has_package(data, spec, desired):
                        _add_package(data, spec, desired)
                        txn.write_json(path, data)
                    if desired not in packages:
                        packages.append(desired)
                    record["config"] = primary
                elif kind == "mcp" and change.get("kind") == "json":
                    data = _read_json(path)
                    container_name = change["container"]
                    container = data.get(container_name)
                    if container is None:
                        container = {}
                        data[container_name] = container
                    if not isinstance(container, dict):
                        raise SetupError(
                            f"config {path} has non-object {container_name}")
                    entry = change["entry"]
                    if container.get(MCP_KEY) != entry:
                        container[MCP_KEY] = entry
                        txn.write_json(path, data)
                    components["mcp"] = {
                        "kind": "json",
                        "config": str(path),
                        "container": container_name,
                        "key": MCP_KEY,
                        "entry": entry,
                    }
                elif kind == "mcp" and change.get("kind") == "cli":
                    cli_spec = _cli_mcp_spec(name, home, env)
                    if cli_spec is None:
                        raise SetupError(f"missing MCP CLI specification for {name}")
                    txn.capture(path)
                    _run_cli(
                        [name, *cli_spec["argv"]], env,
                        input_text="\n" if name == "hermes" else None,
                    )
                    txn.add_undo(
                        lambda n=name, c=cli_spec: _claude_quiet(
                            [n, *c["remove_argv"]], env)
                    )
                    if not _cli_mcp_present(cli_spec):
                        raise SetupError(
                            f"{name} MCP registration was not written to {path}")
                    components["mcp"] = {
                        "kind": "cli",
                        "harness": name,
                        "config": str(path),
                        "key": MCP_KEY,
                        "command": cli_spec["command"],
                        "args": cli_spec["args"],
                    }
                elif kind == "hooks":
                    data = _read_json(path)
                    if not _has_hook(
                        data, change["event"], change["command"],
                    ):
                        _add_hook(data, change)
                        txn.write_json(path, data)
                    component = components.get("hooks")
                    if (
                        not isinstance(component, dict)
                        or component.get("config") != str(path)
                    ):
                        component = {"config": str(path), "events": {}}
                    events = component.setdefault("events", {})
                    if not isinstance(events, dict):
                        events = {}
                        component["events"] = events
                    commands = events.setdefault(change["event"], [])
                    if not isinstance(commands, list):
                        commands = []
                        events[change["event"]] = commands
                    if change["command"] not in commands:
                        commands.append(change["command"])
                    components["hooks"] = component
                elif kind == "hooks_file":
                    hook_spec = _hook_file_spec(name, home, env)
                    if hook_spec is None:
                        raise SetupError(f"missing hook specification for {name}")
                    txn.write_json(path, _grok_hook_payload(hook_spec))
                    components["hooks_file"] = {
                        "config": str(path),
                        "event": hook_spec["event"],
                        "marker": hook_spec["command"],
                    }
                elif kind == "plugin":
                    state = _claude_state(env)
                    added_marketplace = False
                    if not state["marketplace_installed"]:
                        binary = _claude_binary(env)
                        _run_cli(
                            [
                                binary, "plugin", "marketplace", "add",
                                CLAUDE_MARKETPLACE_SOURCE, "--json",
                            ],
                            env, timeout=60,
                        )
                        txn.add_undo(
                            lambda: _claude_quiet(
                                [
                                    binary, "plugin", "marketplace", "remove",
                                    PLUGIN_MARKETPLACE, "--json",
                                ],
                                env,
                            )
                        )
                        added_marketplace = True
                    binary = _claude_binary(env)
                    if not _claude_state(env)["plugin_installed"]:
                        _run_cli(
                            [
                                binary, "plugin", "install", PLUGIN_ID,
                                "--json", "-y",
                            ],
                            env, timeout=60,
                        )
                        txn.add_undo(
                            lambda: _claude_quiet(
                                [
                                    binary, "plugin", "uninstall", PLUGIN_ID,
                                    "--json", "-y",
                                ],
                                env,
                            )
                        )
                    if not _claude_state(env)["plugin_installed"]:
                        raise SetupError(
                            f"claude plugin {PLUGIN_ID} was not installed")
                    components["plugin"] = {
                        "kind": "plugin",
                        "marketplace": PLUGIN_MARKETPLACE,
                        "plugin": PLUGIN_ID,
                        "added_marketplace": added_marketplace,
                    }
                else:
                    raise SetupError(
                        f"cannot apply component {kind} for {name}")

            record["config"] = primary
            if name in PACKAGE_HARNESSES:
                record["packages"] = packages
            elif "packages" in record:
                if packages:
                    record["packages"] = packages
                else:
                    record.pop("packages", None)
            if components:
                record["components"] = components
            else:
                record.pop("components", None)
            has_owned = bool(packages) or bool(components)
            if name in PACKAGE_HARNESSES and packages:
                has_owned = True
            if has_owned:
                owned[name] = record
            else:
                owned.pop(name, None)
        if touched or not ledger_path.exists():
            txn.write_json(ledger_path, ledger)
    except BaseException:
        txn.rollback()
        raise
    return changes


def uninstall(home: Path, harness: str, *, dry_run: bool = False) -> str:
    if harness not in SUPPORTED:
        raise SetupError(f"unsupported harness: {harness}")
    if dry_run:
        return _uninstall_locked(home, harness, dry_run=True)
    with _ledger_lock(home):
        return _uninstall_locked(home, harness, dry_run=False)


def _component_mcp_present(component: dict[str, Any]) -> bool:
    kind = component.get("kind")
    path = Path(str(component.get("config", "")))
    try:
        if kind == "json":
            data = _read_json(path)
            container = data.get(component.get("container", ""))
            return (
                isinstance(container, dict)
                and container.get(component.get("key", MCP_KEY))
                == component.get("entry")
            )
        if kind == "cli":
            harness = component.get("harness")
            address = component.get("config")
            if not isinstance(harness, str) or not isinstance(address, str):
                return False
            spec = {
                "harness": harness,
                "config": path,
                "command": component.get("command"),
                "args": component.get("args"),
            }
            if not _cli_mcp_present(spec):
                return False
            if harness == "hermes":
                return True
            return _cli_mcp_matches(spec)
    except SetupError:
        return False
    return False


def _component_hooks_present(component: dict[str, Any]) -> bool:
    path = Path(str(component.get("config", "")))
    events = component.get("events")
    if not isinstance(events, dict):
        return False
    try:
        data = _read_json(path)
        found = False
        for event, commands in events.items():
            if not isinstance(commands, list) or not commands:
                continue
            found = True
            for command in commands:
                if not isinstance(command, str) or not _has_hook(
                    data, event, command,
                ):
                    return False
        return found
    except SetupError:
        return False


def _component_hooks_file_present(component: dict[str, Any]) -> bool:
    path = Path(str(component.get("config", "")))
    try:
        data = _read_json(path)
        marker = component.get("marker", "")
        return (
            isinstance(marker, str)
            and _has_hook(data, component.get("event", "PreCompact"), marker)
        )
    except SetupError:
        return False


def _component_plugin_present(component: dict[str, Any], env: dict[str, str]) -> bool:
    try:
        state = _claude_state(env)
    except SetupError:
        return False
    if component.get("plugin") != PLUGIN_ID:
        return False
    return PLUGIN_ID in state["installed"]


def _registration_present(
    name: str, record: dict[str, Any], home: Path, env: dict[str, str],
) -> bool:
    any_owned = False
    packages = _record_packages(record)
    if packages:
        any_owned = True
        h = harnesses(home, env).get(name)
        path = Path(str(record.get("config", "")))
        if h is None or not path.is_file():
            return False
        try:
            data = _read_json(path)
            if not all(_has_package(data, h, package) for package in packages):
                return False
        except SetupError:
            return False
    components = record.get("components")
    if isinstance(components, dict):
        for component_name, component in components.items():
            if not isinstance(component, dict):
                continue
            any_owned = True
            if component_name == "mcp":
                if not _component_mcp_present(component):
                    return False
            elif component_name == "hooks":
                if not _component_hooks_present(component):
                    return False
            elif component_name == "hooks_file":
                if not _component_hooks_file_present(component):
                    return False
            elif component_name == "plugin":
                if not _component_plugin_present(component, env):
                    return False
    return any_owned


def _uninstall_remove_mcp(
    home: Path, name: str, component: dict[str, Any], env: dict[str, str],
    txn: _Transaction,
) -> bool:
    path = Path(str(component.get("config", "")))
    if component.get("kind") == "json":
        if not path.is_file():
            return False
        data = _read_json(path)
        container_name = component.get("container")
        container = data.get(container_name)
        key = component.get("key", MCP_KEY)
        if isinstance(container, dict) and container.get(key) == component.get("entry"):
            container.pop(key, None)
            txn.write_json(path, data)
            return True
        return False
    if component.get("kind") == "cli":
        cli_spec = _cli_mcp_spec(name, home, env)
        if cli_spec is None:
            cli_spec = {
                "harness": name,
                "config": path,
                "command": component.get("command"),
                "args": component.get("args"),
                "remove_argv": (
                    ["mcp", "remove", "--scope", "user", MCP_KEY]
                    if name == "grok" else ["mcp", "remove", MCP_KEY]
                ),
            }
        if not _cli_mcp_present(cli_spec):
            return False
        if name != "hermes" and not _cli_mcp_matches(cli_spec):
            return False
        txn.capture(path)
        _run_cli([name, *cli_spec["remove_argv"]], env)
        return True
    return False


def _uninstall_locked(home: Path, harness: str, *, dry_run: bool) -> str:
    ledger_path = _ledger_path(home)
    ledger = _read_json(ledger_path)
    owned = ledger.get("harnesses", {})
    if not isinstance(owned, dict):
        raise SetupError("invalid ownership ledger")
    record = owned.get(harness)
    if not isinstance(record, dict):
        return "unchanged"
    env = dict(os.environ)
    packages = _record_packages(record)
    path = Path(str(record.get("config", "")))
    components = record.get("components")
    if not isinstance(components, dict):
        components = {}
    if dry_run:
        changed = False
        if packages and path.is_file():
            try:
                data = _read_json(path)
                h = harnesses(home, env)[harness]
                changed = any(_has_package(data, h, item) for item in packages)
            except SetupError:
                changed = False
        for component_name, component in components.items():
            if not isinstance(component, dict):
                continue
            if component_name == "mcp":
                if _component_mcp_present(component):
                    changed = True
            elif component_name == "hooks":
                if _component_hooks_present(component):
                    changed = True
            elif component_name == "hooks_file":
                if _component_hooks_file_present(component):
                    changed = True
            elif component_name == "plugin":
                if _component_plugin_present(component, env):
                    changed = True
        return "remove" if changed else "unchanged"

    txn = _Transaction()
    try:
        changed = False
        if packages and path.is_file():
            data = _read_json(path)
            h = harnesses(home, env)[harness]
            for package in packages:
                if _remove_package(data, h, package):
                    changed = True
            if changed:
                txn.write_json(path, data)
        mcp = components.get("mcp")
        if isinstance(mcp, dict):
            if _uninstall_remove_mcp(home, harness, mcp, env, txn):
                changed = True
        hooks = components.get("hooks")
        if isinstance(hooks, dict):
            hook_path = Path(str(hooks.get("config", "")))
            if hook_path.is_file():
                data = _read_json(hook_path)
                events = hooks.get("events")
                hook_changed = False
                if isinstance(events, dict):
                    for event, commands in events.items():
                        if not isinstance(commands, list):
                            continue
                        for command in commands:
                            if isinstance(command, str) and _remove_hook(
                                data, event, command,
                            ):
                                hook_changed = True
                if hook_changed:
                    txn.write_json(hook_path, data)
                    changed = True
        hooks_file = components.get("hooks_file")
        if isinstance(hooks_file, dict):
            hook_path = Path(str(hooks_file.get("config", "")))
            marker = hooks_file.get("marker", "")
            if hook_path.is_file() and isinstance(marker, str):
                try:
                    data = _read_json(hook_path)
                    owns_file = _has_hook(
                        data, hooks_file.get("event", "PreCompact"), marker,
                    )
                except SetupError:
                    owns_file = False
                if owns_file:
                    txn.unlink(hook_path)
                    changed = True
        plugin = components.get("plugin")
        if isinstance(plugin, dict) and plugin.get("plugin") == PLUGIN_ID:
            state = _claude_state(env)
            binary = state["binary"]
            if state["plugin_installed"]:
                _run_cli(
                    [binary, "plugin", "uninstall", PLUGIN_ID, "--json", "-y"],
                    env, timeout=60,
                )
                changed = True
            if (
                plugin.get("added_marketplace")
                and state["marketplace_installed"]
                and PLUGIN_MARKETPLACE in state["marketplaces"]
            ):
                _run_cli(
                    [
                        binary, "plugin", "marketplace", "remove",
                        PLUGIN_MARKETPLACE, "--json",
                    ],
                    env, timeout=60,
                )
                changed = True
        owned.pop(harness, None)
        txn.write_json(ledger_path, ledger)
        return "removed" if changed else "cleaned"
    except BaseException:
        txn.rollback()
        raise


def _registration_state(home: Path, env: dict[str, str]) -> dict[str, Any]:
    try:
        ledger = _read_json(_ledger_path(home))
    except SetupError as exc:
        return {
            "owned": {}, "present": [], "missing": [], "error": str(exc),
        }
    owned = ledger.get("harnesses", {})
    if not isinstance(owned, dict):
        return {
            "owned": {},
            "present": [],
            "missing": [],
            "error": "invalid ownership ledger",
        }
    if not owned:
        return {"owned": {}, "present": [], "missing": [], "error": None}
    present: list[str] = []
    missing: list[str] = []
    for name, record in owned.items():
        if not isinstance(record, dict) or name not in SUPPORTED:
            missing.append(str(name))
            continue
        if _registration_present(str(name), record, home, env):
            present.append(str(name))
        else:
            missing.append(str(name))
    return {
        "owned": owned,
        "present": present,
        "missing": missing,
        "error": None,
    }


def status(
    home: Path, store: TombstoneStore, env: dict[str, str] | None = None,
) -> dict[str, Any]:
    state = _registration_state(
        home, dict(os.environ) if env is None else env)
    stats = store.stats()
    present = set(state["present"])
    payload: dict[str, Any] = {
        "harnesses": {
            name: record for name, record in state["owned"].items()
            if name in present
        },
        "missing": sorted(state["missing"]),
        "store": stats,
    }
    if state["error"]:
        payload["error"] = state["error"]
    return payload


def _mcp_health(runtime: str | None) -> tuple[bool, str]:
    if not runtime:
        return False, "missing runtime"
    try:
        proc = subprocess.run(
            [runtime, "mcp", "--help"], capture_output=True, text=True,
            timeout=5, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False, "cannot execute mcp command"
    if proc.returncode == 0:
        return True, "keep-receipts mcp serve"
    return False, f"mcp command exited {proc.returncode}"


def _managed_registrations(
    home: Path, env: dict[str, str],
) -> tuple[bool, str]:
    state = _registration_state(home, env)
    if state["error"]:
        return False, state["error"]
    if not state["owned"]:
        return True, "none"
    if state["missing"]:
        return False, "missing: " + ", ".join(sorted(state["missing"]))
    return True, "present: " + ", ".join(sorted(state["present"]))


def doctor(
    home: Path, env: dict[str, str],
    auth_source: Callable[[], str],
    store_check: Callable[[], tuple[bool, str]] | None = None,
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    runtime = find_runtime(home, env)
    checks.append({
        "name": "runtime", "ok": bool(runtime),
        "detail": runtime or "not on PATH",
    })
    mcp_ok, mcp_detail = _mcp_health(runtime)
    checks.append({"name": "mcp", "ok": mcp_ok, "detail": mcp_detail})
    store_ok, store_detail = (
        store_check() if store_check else (True, "not checked")
    )
    checks.append({"name": "store", "ok": store_ok, "detail": store_detail})
    source = auth_source()
    checks.append({
        "name": "auth", "ok": True,
        "detail": source if source != "none" else "none; heuristic scoring available",
    })
    managed_ok, managed_detail = _managed_registrations(home, env)
    checks.append({
        "name": "registrations", "ok": managed_ok, "detail": managed_detail,
    })
    for name in SUPPORTED:
        installed = detect(home, env, name)
        checks.append({
            "name": name, "ok": True,
            "detail": "detected" if installed else "not detected",
        })
    return checks
