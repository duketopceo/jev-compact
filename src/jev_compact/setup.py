"""Deterministic harness setup, health checks, and owned uninstall."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

SUPPORTED = ("pi", "opencode")
DEFAULT_PACKAGE = "npm:@duketopceo/keep-receipts"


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
            "opencode", "plugins", "package", opencode_path, opencode_path.parent,
        ),
    }


def _ledger_path(home: Path) -> Path:
    return home / ".config" / "keep-receipts" / "install.json"


def _strip_jsonc(text: str) -> str:
    out: list[str] = []
    i = 0
    in_string = False
    while i < len(text):
        ch = text[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < len(text):
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < len(text) and text[i + 1] == "/":
            i += 2
            while i < len(text) and text[i] not in "\r\n":
                i += 1
            continue
        if ch == "/" and i + 1 < len(text) and text[i + 1] == "*":
            i += 2
            while i + 1 < len(text) and text[i:i + 2] != "*/":
                if text[i] in "\r\n":
                    out.append(text[i])
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    cleaned = "".join(out)
    out = []
    in_string = False
    i = 0
    while i < len(cleaned):
        ch = cleaned[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < len(cleaned):
                out.append(cleaned[i + 1])
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if ch == ",":
            j = i + 1
            while j < len(cleaned) and cleaned[j].isspace():
                j += 1
            if j < len(cleaned) and cleaned[j] in "}]":
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".jsonc":
            text = _strip_jsonc(text)
        value = json.loads(text)
    except (OSError, json.JSONDecodeError) as exc:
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


def _package_for(name: str, package: str) -> str:
    if name == "opencode" and package.startswith("npm:"):
        return package[4:]
    return package


def _has_package(data: dict, harness: Harness, package: str) -> bool:
    entries = data.get(harness.package_key, [])
    if not isinstance(entries, list):
        raise SetupError(
            f"config {harness.settings_path} has non-list {harness.package_key}")
    return any(_entry_source(e, harness.source_field) == package for e in entries)


def _add_package(data: dict, harness: Harness, package: str) -> None:
    entries = data.setdefault(harness.package_key, [])
    if not isinstance(entries, list):
        raise SetupError(
            f"config {harness.settings_path} has non-list {harness.package_key}")
    entries.append(package)


def _remove_package(data: dict, harness: Harness, package: str) -> bool:
    entries = data.get(harness.package_key, [])
    if not isinstance(entries, list):
        raise SetupError(
            f"config {harness.settings_path} has non-list {harness.package_key}")
    for index, entry in enumerate(entries):
        if _entry_source(entry, harness.source_field) == package:
            entries.pop(index)
            return True
    return False


def detect(home: Path, env: dict[str, str], name: str) -> bool:
    h = harnesses(home, env)[name]
    if h.marker.exists():
        return True
    return shutil.which(name, path=env.get("PATH", "")) is not None


def _selected(home: Path, env: dict[str, str], all_supported: bool,
              names: list[str] | None) -> list[str]:
    if all_supported:
        return [n for n in SUPPORTED if detect(home, env, n)]
    if not names:
        raise SetupError("select --all or at least one --harness")
    selected = list(dict.fromkeys(names))
    for name in selected:
        if name not in SUPPORTED:
            raise SetupError(f"unsupported harness: {name}")
    return selected


def plan(home: Path, env: dict[str, str], *, all_supported: bool,
         names: list[str] | None, package: str) -> list[dict]:
    changes = []
    specs = harnesses(home, env)
    for name in _selected(home, env, all_supported, names):
        h = specs[name]
        data = _read_json(h.settings_path)
        spec = _package_for(name, package)
        exists = _has_package(data, h, spec)
        changes.append({
            "harness": name,
            "config": str(h.settings_path),
            "package": spec,
            "action": "none" if exists else "add",
        })
    return changes


def apply(home: Path, env: dict[str, str], *, all_supported: bool,
          names: list[str] | None, package: str) -> list[dict]:
    changes = plan(home, env, all_supported=all_supported, names=names,
                   package=package)
    specs = harnesses(home, env)
    ledger = _read_json(_ledger_path(home))
    owned = ledger.setdefault("harnesses", {})
    wrote = False
    for change in changes:
        if change["action"] == "none":
            continue
        h = specs[change["harness"]]
        spec = change["package"]
        data = _read_json(h.settings_path)
        if not _has_package(data, h, spec):
            _add_package(data, h, spec)
            _write_json(h.settings_path, data)
            owned[h.name] = {"config": str(h.settings_path),
                             "package": spec}
            _write_json(_ledger_path(home), ledger)
            wrote = True
    if not wrote and not _ledger_path(home).exists():
        _write_json(_ledger_path(home), ledger)
    return changes


def uninstall(home: Path, harness: str, *, dry_run: bool = False) -> str:
    if harness not in SUPPORTED:
        raise SetupError(f"unsupported harness: {harness}")
    ledger_path = _ledger_path(home)
    ledger = _read_json(ledger_path)
    owned = ledger.get("harnesses", {})
    record = owned.get(harness)
    if not isinstance(record, dict):
        return "unchanged"
    path = Path(record.get("config", ""))
    package = record.get("package", "")
    h = harnesses(home)[harness]
    if not path.is_file() or not package:
        owned.pop(harness, None)
        if not dry_run:
            _write_json(ledger_path, ledger)
        return "cleaned"
    data = _read_json(path)
    changed = _remove_package(data, h, package)
    if dry_run:
        return "remove" if changed else "unchanged"
    if changed:
        _write_json(path, data)
    owned.pop(harness, None)
    _write_json(ledger_path, ledger)
    return "removed" if changed else "unchanged"


def status(home: Path, store) -> dict:
    ledger = _read_json(_ledger_path(home))
    stats = store.stats()
    return {
        "harnesses": ledger.get("harnesses", {}),
        "store": stats,
    }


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


def find_runtime(home: Path, env: dict[str, str]) -> str | None:
    candidates = []
    explicit = env.get("KEEP_RECEIPTS_BIN")
    if explicit:
        candidates.append(explicit)
    for directory in env.get("PATH", "").split(os.pathsep):
        if directory:
            candidates.append(str(Path(directory) / "keep-receipts"))
    candidates.append(str(home / ".local" / "bin" / "keep-receipts"))
    for candidate in candidates:
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def _managed_registrations(home: Path, env: dict[str, str]) -> tuple[bool, str]:
    ledger = _read_json(_ledger_path(home))
    owned = ledger.get("harnesses", {})
    if not owned:
        return True, "none"
    if not isinstance(owned, dict):
        return False, "invalid ownership ledger"
    specs = harnesses(home, env)
    missing = []
    for name, record in owned.items():
        h = specs.get(name)
        if not isinstance(record, dict) or h is None:
            missing.append(str(name))
            continue
        path = Path(str(record.get("config", "")))
        package = record.get("package", "")
        present = False
        if path.is_file() and isinstance(package, str) and package:
            try:
                present = _has_package(_read_json(path), h, package)
            except SetupError:
                present = False
        if not present:
            missing.append(str(name))
    if missing:
        return False, "missing: " + ", ".join(sorted(missing))
    return True, "present: " + ", ".join(sorted(str(name) for name in owned))


def doctor(home: Path, env: dict[str, str],
           auth_source: Callable[[], str],
           store_check: Callable[[], tuple[bool, str]] | None = None) -> list[dict]:
    checks = []
    runtime = find_runtime(home, env)
    checks.append({"name": "runtime", "ok": bool(runtime),
                   "detail": runtime or "not on PATH"})
    mcp_ok, mcp_detail = _mcp_health(runtime)
    checks.append({"name": "mcp", "ok": mcp_ok, "detail": mcp_detail})
    store_ok, store_detail = (store_check() if store_check
                              else (True, "not checked"))
    checks.append({"name": "store", "ok": store_ok, "detail": store_detail})
    source = auth_source()
    checks.append({"name": "auth", "ok": True,
                   "detail": source if source != "none" else
                   "none; heuristic scoring available"})
    managed_ok, managed_detail = _managed_registrations(home, env)
    checks.append({"name": "registrations", "ok": managed_ok,
                   "detail": managed_detail})
    for name in SUPPORTED:
        installed = detect(home, env, name)
        checks.append({"name": name, "ok": True,
                       "detail": "detected" if installed else "not detected"})
    return checks
