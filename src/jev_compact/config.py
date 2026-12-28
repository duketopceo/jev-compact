"""Configuration, validation, credential discovery, and environment checks.

Precedence (highest to lowest):
  1. Explicit CLI flags
  2. KEEP_RECEIPTS_* environment variables
  3. Legacy JEV_* environment variables
  4. Config file (~/.config/keep-receipts/config.json, legacy fallback
     ~/.config/jev-compact/config.json, override KEEP_RECEIPTS_CONFIG)
  5. Built-in defaults

API keys are never written to or read from config.json. They are read from
OPENROUTER_API_KEY in the environment or from an optional owner-only (0600)
credentials file (~/.config/keep-receipts/credentials.env).
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "budget_ratio": 0.25,
    "pin_share": 0.60,
    "narrow_share": 0.15,
    "model_primary": "jev",
    "model_fallback": "perplexity",
    "concurrency": 8,
    "global_concurrency": 8,
    "live_scoring": True,
    "cross_project_search": False,
}

KNOWN_KEYS: frozenset[str] = frozenset(DEFAULTS.keys())

_ENV_MAP: dict[str, tuple[str, ...]] = {
    "budget_ratio": ("KEEP_RECEIPTS_BUDGET_RATIO", "JEV_BUDGET_RATIO"),
    "pin_share": ("KEEP_RECEIPTS_PIN_SHARE", "JEV_PIN_SHARE"),
    "narrow_share": ("KEEP_RECEIPTS_NARROW_SHARE", "JEV_NARROW_SHARE"),
    "model_primary": ("KEEP_RECEIPTS_MODEL_PRIMARY", "JEV_MODEL_PRIMARY"),
    "model_fallback": ("KEEP_RECEIPTS_MODEL_FALLBACK", "JEV_MODEL_FALLBACK"),
    "concurrency": ("KEEP_RECEIPTS_CONCURRENCY", "JEV_CONCURRENCY"),
    "global_concurrency": ("KEEP_RECEIPTS_GLOBAL_CONCURRENCY",),
    "live_scoring": ("KEEP_RECEIPTS_LIVE_SCORING",),
    "cross_project_search": ("KEEP_RECEIPTS_CROSS_PROJECT_SEARCH",),
}


class ConfigError(ValueError):
    """Raised when configuration cannot be read or fails schema validation."""


def state_dir(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    override = source.get("KEEP_RECEIPTS_STATE_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".local" / "state" / "keep-receipts"


def default_store(env: Mapping[str, str] | None = None) -> Path:
    return state_dir(env) / "tombstones.db"


def config_path(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    override = source.get("KEEP_RECEIPTS_CONFIG")
    if override:
        return Path(override).expanduser()
    new = Path.home() / ".config" / "keep-receipts" / "config.json"
    legacy = Path.home() / ".config" / "jev-compact" / "config.json"
    if new.is_file() or not legacy.is_file():
        return new
    return legacy


def credentials_path(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    override = source.get("KEEP_RECEIPTS_CREDENTIALS")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "keep-receipts" / "credentials.env"


def _parse_bool_env(raw: str, env_name: str) -> bool:
    norm = raw.strip().lower()
    if norm in ("1", "true", "yes", "on"):
        return True
    if norm in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{env_name} must be a boolean (true/false/1/0), got {raw!r}")


def _validate_value(key: str, value: Any, origin: str) -> Any:
    if key == "budget_ratio":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"{origin} {key} must be a number")
        fval = float(value)
        if not (0.0 < fval <= 1.0):
            raise ConfigError(f"{origin} {key} must be in (0.0, 1.0], got {fval}")
        return fval
    if key in ("pin_share", "narrow_share"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"{origin} {key} must be a number")
        fval = float(value)
        if not (0.0 <= fval <= 1.0):
            raise ConfigError(f"{origin} {key} must be in [0.0, 1.0], got {fval}")
        return fval
    if key in ("concurrency", "global_concurrency"):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"{origin} {key} must be an integer")
        if not (1 <= value <= 32):
            raise ConfigError(f"{origin} {key} must be between 1 and 32, got {value}")
        return value
    if key in ("model_primary", "model_fallback"):
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"{origin} {key} must be a non-empty string")
        return value.strip()
    if key in ("live_scoring", "cross_project_search"):
        if not isinstance(value, bool):
            raise ConfigError(f"{origin} {key} must be a boolean")
        return value
    return value


def load_raw_config(
    path: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any], Path | None]:
    target = config_path(env) if path is None else path
    if not target.is_file():
        return {}, None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"cannot read config {target}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"config {target} must be a JSON object")
    return data, target


def validate_config(
    cfg: Mapping[str, Any],
    origin: str = "config",
) -> tuple[dict[str, Any], list[str]]:
    validated: dict[str, Any] = {}
    warnings: list[str] = []
    for key, value in cfg.items():
        if key not in KNOWN_KEYS:
            warnings.append(f"unknown config key ignored: {key}")
            continue
        if value is None:
            continue
        validated[key] = _validate_value(key, value, origin)
    return validated, warnings


def _parse_env_value(key: str, raw: str, env_name: str) -> Any:
    if key in ("budget_ratio", "pin_share", "narrow_share"):
        try:
            parsed: Any = float(raw)
        except ValueError as exc:
            raise ConfigError(f"{env_name} must be a number, got {raw!r}") from exc
        return _validate_value(key, parsed, env_name)
    if key in ("concurrency", "global_concurrency"):
        try:
            parsed = int(raw)
        except ValueError as exc:
            raise ConfigError(f"{env_name} must be an integer, got {raw!r}") from exc
        return _validate_value(key, parsed, env_name)
    if key in ("live_scoring", "cross_project_search"):
        return _parse_bool_env(raw, env_name)
    return _validate_value(key, raw, env_name)


def resolve_effective_config(
    cli_overrides: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
    path: Path | None = None,
) -> tuple[dict[str, Any], dict[str, str], list[str], Path | None]:
    """Resolve effective config with CLI > KEEP_RECEIPTS_* > JEV_* > config > default."""
    source_env = os.environ if env is None else env
    raw_cfg, loaded_path = load_raw_config(path=path, env=source_env)
    file_cfg, warnings = validate_config(raw_cfg, origin="config")

    values: dict[str, Any] = dict(DEFAULTS)
    sources: dict[str, str] = {k: "default" for k in DEFAULTS}

    for key, val in file_cfg.items():
        values[key] = val
        sources[key] = "config"

    for key, env_names in _ENV_MAP.items():
        for env_name in env_names:
            raw = source_env.get(env_name)
            if raw is not None and raw.strip() != "":
                values[key] = _parse_env_value(key, raw, env_name)
                sources[key] = f"env:{env_name}"
                break

    if cli_overrides:
        for key, val in cli_overrides.items():
            if key not in KNOWN_KEYS or val is None:
                continue
            values[key] = _validate_value(key, val, "cli")
            sources[key] = "cli"

    return values, sources, warnings, loaded_path


def discover_openrouter_key(
    env: Mapping[str, str] | None = None,
) -> tuple[str | None, str]:
    """Locate OPENROUTER_API_KEY from env or owner-only credentials file."""
    source_env = os.environ if env is None else env
    env_key = source_env.get("OPENROUTER_API_KEY", "").strip()
    if env_key:
        return env_key, "env:OPENROUTER_API_KEY"
    cred = credentials_path(source_env)
    if cred.is_file():
        try:
            for line in cred.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or "=" not in stripped:
                    continue
                k, v = stripped.split("=", 1)
                if k.strip() == "OPENROUTER_API_KEY":
                    val = v.strip().strip('"').strip("'")
                    if val:
                        return val, f"credentials:{cred}"
        except OSError:
            return None, "credentials_unreadable"
    return None, "missing"


def write_config(
    cfg: Mapping[str, Any],
    path: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Validate and atomically write config.json with 0600 file perms.

    Only tightens parent directory permissions to 0700 when this call creates
    the directory or when targeting the app-owned config directory.
    """
    validated, _ = validate_config(cfg, origin="config")
    target = config_path(env) if path is None else path
    parent_existed = target.parent.exists()
    target.parent.mkdir(parents=True, exist_ok=True)
    app_dirs = {
        (Path.home() / ".config" / "keep-receipts").resolve(),
        (Path.home() / ".config" / "jev-compact").resolve(),
    }
    if not parent_existed or target.parent.resolve() in app_dirs:
        try:
            os.chmod(target.parent, 0o700)
        except OSError:
            pass
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent), prefix=".config.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(validated, fh, indent=2, sort_keys=True)
            fh.write("\n")
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def detect_harnesses(home: Path | None = None) -> dict[str, dict[str, Any]]:
    base = Path.home() if home is None else home
    from . import setup

    binaries = {
        "pi": "pi",
        "opencode": "opencode",
        "claude_code": "claude",
        "codex": "codex",
        "cursor": "cursor-agent",
        "gemini": "gemini",
        "hermes": "hermes",
        "grok": "grok",
        "droid": "droid",
        "devin": "devin",
        "antigravity": "antigravity",
    }
    opencode_db = base / ".local" / "share" / "opencode" / "opencode.db"
    result: dict[str, dict[str, Any]] = {}
    for name, spec in setup.harnesses(base).items():
        cli = shutil.which(binaries.get(name, name))
        detected = spec.marker.exists() or spec.settings_path.exists()
        if name == "opencode":
            detected = detected or opencode_db.is_file() or cli is not None
        else:
            detected = detected or cli is not None
        item: dict[str, Any] = {
            "detected": detected,
            "config_dir": str(
                spec.settings_path.parent if name == "opencode"
                else spec.marker),
            "cli_on_path": cli is not None,
        }
        if name == "opencode":
            item["db_path"] = str(opencode_db)
        result[name] = item
    return result

def run_doctor(
    *,
    store_path: Path | None = None,
    core_path: str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Non-destructive diagnostic check for local setup and security invariants."""
    source_env = os.environ if env is None else env
    checks: list[dict[str, Any]] = []
    ok = True

    # 1. Config check
    cfg_file = config_path(source_env)
    try:
        values, sources, warnings, loaded = resolve_effective_config(env=source_env)
        checks.append({
            "name": "config",
            "status": "warn" if warnings else "ok",
            "path": str(loaded or cfg_file),
            "exists": loaded is not None,
            "warnings": warnings,
            "effective": values,
            "sources": sources,
        })
    except ConfigError as exc:
        ok = False
        checks.append({
            "name": "config",
            "status": "error",
            "path": str(cfg_file),
            "error": str(exc),
        })
        values = dict(DEFAULTS)

    # 2. OpenRouter key check (never exposes key value)
    key, key_source = discover_openrouter_key(source_env)
    live_enabled = bool(values.get("live_scoring", True))
    if key:
        checks.append({
            "name": "openrouter_key",
            "status": "ok",
            "configured": True,
            "source": key_source,
            "mode": "live" if live_enabled else "heuristic (live_scoring=false)",
        })
    else:
        checks.append({
            "name": "openrouter_key",
            "status": "warn" if live_enabled else "ok",
            "configured": False,
            "source": key_source,
            "mode": "heuristic (offline fallback)",
        })

    # 3. Blood core vs Python fallback
    core_candidate = core_path or source_env.get("KEEP_RECEIPTS_CORE")
    core_exec = bool(
        core_candidate
        and Path(core_candidate).is_file()
        and os.access(core_candidate, os.X_OK)
    )
    checks.append({
        "name": "compact_core",
        "status": "ok",
        "engine": "blood" if core_exec else "python_fallback",
        "path": str(core_candidate) if core_candidate else None,
        "executable": core_exec,
    })

    # 4. Store & permissions check
    target_store = default_store(source_env) if store_path is None else store_path
    store_info: dict[str, Any] = {
        "name": "store",
        "path": str(target_store),
        "exists": target_store.is_file(),
        "status": "ok",
    }
    if target_store.is_file():
        mode = target_store.stat().st_mode & 0o777
        store_info["mode"] = oct(mode)
        if mode & 0o077:
            store_info["status"] = "warn"
            store_info["warning"] = "store file permissions are broader than 0600"
        try:
            conn = sqlite3.connect(str(target_store), timeout=2.0)
            try:
                jm = conn.execute("PRAGMA journal_mode").fetchone()
                cnt = conn.execute("SELECT COUNT(*) FROM tombstones").fetchone()
                store_info["journal_mode"] = jm[0] if jm else None
                store_info["tombstones"] = int(cnt[0]) if cnt else 0
            finally:
                conn.close()
        except sqlite3.Error as exc:
            ok = False
            store_info["status"] = "error"
            store_info["error"] = str(exc)
    checks.append(store_info)

    # 5. Harnesses
    checks.append({
        "name": "harnesses",
        "status": "ok",
        "detected": detect_harnesses(),
    })

    return {"ok": ok, "checks": checks}
