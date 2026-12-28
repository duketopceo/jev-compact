"""Deterministic harness setup, health checks, and owned uninstall."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable

SUPPORTED = ("pi", "opencode")
DEFAULT_PACKAGE = "npm:@duketopceo/keep-receipts"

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
            "opencode", "plugins", "package", opencode_path, opencode_path.parent,
        ),
    }


def _ledger_path(home: Path) -> Path:
    return home / ".config" / "keep-receipts" / "install.json"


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
            i += 2
            while i + 1 < len(text) and text[i:i + 2] != "*/":
                if text[i] in "\r\n":
                    out.append(text[i])
                i += 1
            i += 2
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
            previous = owned.get(h.name)
            packages = _record_packages(previous)
            previous_config = previous.get("config") if isinstance(previous, dict) else None
            if previous_config and previous_config != str(h.settings_path):
                old_path = Path(previous_config)
                if old_path.is_file():
                    old_data = _read_json(old_path)
                    old_changed = False
                    for item in packages:
                        if _remove_package(old_data, h, item):
                            old_changed = True
                    if old_changed:
                        _write_json(old_path, old_data)
                packages = []
            _add_package(data, h, spec)
            _write_json(h.settings_path, data)
            if spec not in packages:
                packages.append(spec)
            owned[h.name] = {"config": str(h.settings_path),
                             "packages": packages}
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
    packages = _record_packages(record)
    h = harnesses(home)[harness]
    if not path.is_file() or not packages:
        owned.pop(harness, None)
        if not dry_run:
            _write_json(ledger_path, ledger)
        return "cleaned"
    data = _read_json(path)
    changed = False
    for package in packages:
        if _remove_package(data, h, package):
            changed = True
    if dry_run:
        return "remove" if changed else "unchanged"
    if changed:
        _write_json(path, data)
    owned.pop(harness, None)
    _write_json(ledger_path, ledger)
    return "removed" if changed else "unchanged"


def status(home: Path, store: TombstoneStore) -> dict:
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
        packages = _record_packages(record)
        present = False
        if path.is_file() and packages:
            try:
                data = _read_json(path)
                present = all(_has_package(data, h, package) for package in packages)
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
