"""Deterministic harness setup, health checks, and owned uninstall."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator

SUPPORTED = ("pi", "opencode")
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
            "opencode", "plugins", "package", opencode_path, opencode_path.parent,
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


def _package_entries(data: dict, harness: Harness) -> list:
    entries = data.get(harness.package_key, [])
    if not isinstance(entries, list):
        raise SetupError(
            f"config {harness.settings_path} has non-list {harness.package_key}")
    return entries


def _has_package(data: dict, harness: Harness, package: str) -> bool:
    entries = _package_entries(data, harness)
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


def _planned_removals(name: str, h: Harness, record: object) -> list[dict]:
    if not isinstance(record, dict):
        return []
    previous_config = record.get("config")
    if not isinstance(previous_config, str) or not previous_config:
        return []
    if previous_config == str(h.settings_path):
        return []
    old_path = Path(previous_config)
    if not old_path.is_file():
        return []
    old_data = _read_json(old_path)
    old_h = replace(h, settings_path=old_path)
    _package_entries(old_data, old_h)
    changes = []
    seen = set()
    for package in _record_packages(record):
        if package in seen:
            continue
        seen.add(package)
        if _has_package(old_data, old_h, package):
            changes.append({
                "harness": name,
                "config": str(old_path),
                "package": package,
                "action": "remove",
            })
    return changes


def _ledger_harnesses(ledger: dict) -> dict:
    owned = ledger.get("harnesses", {})
    if not isinstance(owned, dict):
        raise SetupError("invalid ownership ledger")
    return owned


def plan(home: Path, env: dict[str, str], *, all_supported: bool,
         names: list[str] | None, package: str | None) -> list[dict]:
    changes = []
    specs = harnesses(home, env)
    ledger = _read_json(_ledger_path(home))
    owned = _ledger_harnesses(ledger)
    for name in _selected(home, env, all_supported, names):
        h = specs[name]
        data = _read_json(h.settings_path)
        spec = (_package_for(name, package) if package is not None
                else DEFAULT_PACKAGE_SPECS[name])
        exists = _has_package(data, h, spec)
        changes.extend(_planned_removals(name, h, owned.get(name)))
        changes.append({
            "harness": name,
            "config": str(h.settings_path),
            "package": spec,
            "action": "none" if exists else "add",
        })
    return changes


def apply(home: Path, env: dict[str, str], *, all_supported: bool,
          names: list[str] | None, package: str | None) -> list[dict]:
    with _ledger_lock(home):
        return _apply_locked(
            home, env, all_supported=all_supported, names=names, package=package)


def _apply_locked(home: Path, env: dict[str, str], *, all_supported: bool,
                  names: list[str] | None, package: str | None) -> list[dict]:
    changes = plan(home, env, all_supported=all_supported, names=names,
                   package=package)
    specs = harnesses(home, env)
    ledger_path = _ledger_path(home)
    ledger = _read_json(ledger_path)
    owned = ledger.setdefault("harnesses", {})
    if not isinstance(owned, dict):
        raise SetupError("invalid ownership ledger")
    removals: dict[str, list[dict]] = {}
    for change in changes:
        if change["action"] == "remove":
            removals.setdefault(change["harness"], []).append(change)
    wrote = False
    for change in changes:
        if change["action"] == "remove":
            continue
        name = change["harness"]
        h = specs[name]
        spec = change["package"]
        planned_removals = removals.get(name, [])
        if change["action"] == "none" and not planned_removals:
            continue
        previous = owned.get(name)
        previous_config = (previous.get("config")
                           if isinstance(previous, dict) else None)
        if not isinstance(previous_config, str):
            previous_config = None
        path_changed = bool(
            previous_config and previous_config != str(h.settings_path))
        old_path: Path | None = None
        old_original: dict | None = None
        old_changed = False
        target_original: dict | None = None
        target_changed = False
        try:
            if planned_removals:
                old_path = Path(planned_removals[0]["config"])
                old_original = _read_json(old_path)
                old_data = deepcopy(old_original)
                old_h = replace(h, settings_path=old_path)
                for removal in planned_removals:
                    _remove_package(old_data, old_h, removal["package"])
                _write_json(old_path, old_data)
                old_changed = True
            if change["action"] == "add":
                target_original = _read_json(h.settings_path)
                target_data = deepcopy(target_original)
                _add_package(target_data, h, spec)
                _write_json(h.settings_path, target_data)
                target_changed = True
                packages = [] if path_changed else _record_packages(previous)
                if spec not in packages:
                    packages.append(spec)
                owned[name] = {
                    "config": str(h.settings_path),
                    "packages": packages,
                }
            else:
                owned.pop(name, None)
            _write_json(ledger_path, ledger)
            wrote = True
        except BaseException:
            if old_changed and old_path is not None and old_original is not None:
                try:
                    _write_json(old_path, old_original)
                except OSError:
                    pass
            if target_changed and target_original is not None:
                try:
                    _write_json(h.settings_path, target_original)
                except OSError:
                    pass
            raise
    if not wrote and not ledger_path.exists():
        _write_json(ledger_path, ledger)
    return changes


def uninstall(home: Path, harness: str, *, dry_run: bool = False) -> str:
    if harness not in SUPPORTED:
        raise SetupError(f"unsupported harness: {harness}")
    if dry_run:
        return _uninstall_locked(home, harness, dry_run=True)
    with _ledger_lock(home):
        return _uninstall_locked(home, harness, dry_run=False)


def _uninstall_locked(home: Path, harness: str, *, dry_run: bool) -> str:
    ledger_path = _ledger_path(home)
    ledger = _read_json(ledger_path)
    owned = ledger.get("harnesses", {})
    if not isinstance(owned, dict):
        raise SetupError("invalid ownership ledger")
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


def _registration_state(home: Path, env: dict[str, str]) -> dict:
    ledger = _read_json(_ledger_path(home))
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
    specs = harnesses(home, env)
    present = []
    missing = []
    for name, record in owned.items():
        h = specs.get(name)
        if not isinstance(record, dict) or h is None:
            missing.append(str(name))
            continue
        path = Path(str(record.get("config", "")))
        packages = _record_packages(record)
        installed = False
        if path.is_file() and packages:
            try:
                data = _read_json(path)
                installed = all(
                    _has_package(data, h, package) for package in packages)
            except SetupError:
                installed = False
        if installed:
            present.append(str(name))
        else:
            missing.append(str(name))
    return {
        "owned": owned,
        "present": present,
        "missing": missing,
        "error": None,
    }


def status(home: Path, store: TombstoneStore,
           env: dict[str, str] | None = None) -> dict:
    state = _registration_state(
        home, dict(os.environ) if env is None else env)
    stats = store.stats()
    present = set(state["present"])
    payload = {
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


def _managed_registrations(
        home: Path, env: dict[str, str]) -> tuple[bool, str]:
    state = _registration_state(home, env)
    if state["error"]:
        return False, state["error"]
    if not state["owned"]:
        return True, "none"
    if state["missing"]:
        return False, "missing: " + ", ".join(sorted(state["missing"]))
    return True, "present: " + ", ".join(sorted(state["present"]))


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
