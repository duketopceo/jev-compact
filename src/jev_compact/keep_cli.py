"""Keep Receipts CLI: secure shell pipeline, tombstone restore, MCP server.

`keep-receipts` and the legacy `jev-compact` entry point both use this
module. The old legacy CLI in cli.py is no longer exposed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

from . import __version__, auth as runtime_auth
from . import highlight as legacy_highlight, spans as legacy_spans
from . import setup as harness_setup
from . import store as legacy_store, transcript as legacy_transcript
from .config import (
    DEFAULTS as CONFIG_DEFAULTS,
    ConfigError,
    config_path as _config_path,
    default_store as _default_store,
    discover_openrouter_key,
    resolve_effective_config,
    run_doctor,
    write_config,
)

try:
    from shell.cache import ScoreCache
    from shell.pipeline import (
        DEFAULT_CORE,
        HIGHLIGHT,
        run_pipeline_spans,
        warm_pipeline_spans,
    )
    from shell.redaction import redact
    from shell.scorer import HeuristicScorer, default_scorer
    from shell.spans import Span as ShellSpan
except ImportError as exc:  # pragma: no cover - packaging error path
    raise SystemExit(
        "keep-receipts: shell package is not installed; reinstall the project"
    ) from exc


class CliError(Exception):
    pass


_SURROGATES = re.compile(r"[\ud800-\udfff]")


def project_id(cwd: str) -> str:
    resolved = os.path.abspath(os.path.expanduser(cwd))
    name = re.sub(r"[^a-z0-9_-]+", "-",
                  os.path.basename(resolved).lower()) or "project"
    digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:12]
    return f"{name[:32]}-{digest}"


def _project_id(args: argparse.Namespace) -> int:
    cwd = str(args.cwd) if args.cwd is not None else os.getcwd()
    print(project_id(cwd))
    return 0


def _events_to_shell_spans(events: list[dict[str, Any]]) -> tuple[list[ShellSpan], str]:
    legacy = legacy_spans.segment(events)
    highlight = legacy_highlight.extract(legacy)
    spans = [
        ShellSpan(
            id=sp.id,
            kind=sp.kind,
            text=sp.text,
            token_est=sp.token_est,
            position=sp.turn_index,
        )
        for sp in legacy
    ]
    return spans, highlight.text


def _read_stdin_events() -> tuple[list[dict[str, Any]], str]:
    text = sys.stdin.read()
    # stdin uses surrogateescape for invalid bytes; normalize before JSON and
    # hashing so malformed input cannot leak stray surrogates.
    if _SURROGATES.search(text):
        text = _SURROGATES.sub("\ufffd", text)
    stripped = text.lstrip()
    records: list[Any] = []
    try:
        if stripped.startswith("["):
            parsed = json.loads(text)
            if not isinstance(parsed, list):
                raise CliError("stdin JSON must be an array or NDJSON")
            records = parsed
        else:
            for line in text.splitlines():
                if line.strip():
                    records.append(json.loads(line))
    except json.JSONDecodeError as exc:
        raise CliError(f"invalid stdin JSON: {exc}") from exc
    events = [e for e in legacy_transcript.iter_generic(records)
              if e["text"].strip()]
    if not events:
        raise CliError("no events parsed from stdin")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    return events, f"stdin-{digest}"


def _to_shell_spans(path: Path | None,
                    use_stdin: bool = False) -> tuple[list[ShellSpan], str, str]:
    if use_stdin:
        events, session_id = _read_stdin_events()
    else:
        if path is None or not path.is_file():
            raise CliError(f"transcript not found: {path}")
        try:
            events = legacy_transcript.load(path)
        except (OSError, ValueError) as exc:
            raise CliError(f"cannot read transcript {path}: {exc}") from exc
        if not events:
            raise CliError(f"no events parsed from {path}")
        session_id = legacy_store.session_id_for(path)
    spans, highlight_text = _events_to_shell_spans(events)
    return spans, highlight_text, session_id


def _resolve_openrouter_key() -> tuple[str | None, str]:
    key, source = discover_openrouter_key()
    if key:
        return key, source
    key = runtime_auth.openrouter_key()
    if key:
        return key, runtime_auth.auth_source()
    return None, source


def _auth_detail(key: str | None, source: str) -> str:
    if not key:
        return "none; heuristic scoring available"
    if source.startswith("env:") or source == "environment":
        return "environment"
    return source


def _build_scorer(args: argparse.Namespace, cfg: dict[str, Any]):
    if getattr(args, "scorer", "auto") == "heuristic":
        return HeuristicScorer()
    live = cfg.get("live_scoring")
    if live is not None and not isinstance(live, bool):
        raise CliError("config live_scoring must be a boolean")
    if live is False:
        return HeuristicScorer()
    key, _source = _resolve_openrouter_key()
    if not key:
        return HeuristicScorer()
    os.environ["OPENROUTER_API_KEY"] = key
    return default_scorer(
        primary=cfg.get("model_primary"),
        fallback=cfg.get("model_fallback"),
        concurrency=cfg.get("concurrency"),
        api_key=key,
        global_concurrency=cfg.get("global_concurrency"),
    )


def _compact(args: argparse.Namespace) -> int:
    if args.budget is not None and args.budget < 0:
        raise CliError("--budget must be 0 or greater")
    cli_overrides: dict[str, Any] = {}
    if args.budget_ratio is not None:
        cli_overrides["budget_ratio"] = args.budget_ratio
    if args.pin_share is not None:
        cli_overrides["pin_share"] = args.pin_share
    if args.narrow_share is not None:
        cli_overrides["narrow_share"] = args.narrow_share

    cfg, _sources, _warnings, _loaded = resolve_effective_config(
        cli_overrides=cli_overrides
    )
    spans, highlight_text, session_id = _to_shell_spans(
        args.transcript, use_stdin=args.stdin)
    if args.session:
        session_id = args.session
    scorer = _build_scorer(args, cfg)
    cache_path = args.cache or (args.store.parent / "score-cache.json")

    budget_tokens = args.budget
    budget_ratio = None if budget_tokens is not None else cfg["budget_ratio"]
    pin_share = cfg["pin_share"]
    narrow_share = cfg["narrow_share"]

    from mcp_restore.store import TombstoneStore

    store = TombstoneStore(args.store, project=args.project, allow_write=True)
    try:
        report = run_pipeline_spans(
            spans,
            highlight_text=highlight_text or HIGHLIGHT,
            budget_ratio=budget_ratio,
            budget_tokens=budget_tokens,
            scorer=scorer,
            cache=ScoreCache(str(cache_path)),
            core_path=args.core or DEFAULT_CORE,
            narrow_share=narrow_share,
            store=store,
            session_id=session_id,
            pin_share=pin_share,
            include_text=True,
            harness=args.harness,
            require_core=bool(getattr(args, "require_core", False)),
        )
    finally:
        store.close()

    text = report.get("text", "")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    if args.hook:
        print(json.dumps({
            "summary": text,
            "tokens_before": report["tokens_before"],
            "tokens_after": report["tokens_after"],
            "kept": report["kept"],
            "tombstoned": report["tombstoned"],
            "backend": report["backend"],
            "receipts": len(report.get("store_map") or {}),
        }, separators=(",", ":")))
    elif args.json:
        print(json.dumps(report, indent=2))
    elif not args.out:
        print(text)

    if not args.hook:
        summary = {
            "spans": report["spans"],
            "kept": report["kept"],
            "tombstoned": report["tombstoned"],
            "tokens_before": report["tokens_before"],
            "tokens_after": report["tokens_after"],
            "ratio": report["ratio"],
            "backend": report["backend"],
            "core_engine": report.get("core_engine", "python"),
            "core_mode": report.get("core_mode"),
            "harness": args.harness,
            "store": str(args.store),
        }
        print("keep-receipts: " + json.dumps(summary), file=sys.stderr)
    return 0


def _warm(args: argparse.Namespace) -> int:
    cli_overrides: dict[str, Any] = {}
    if args.narrow_share is not None:
        cli_overrides["narrow_share"] = args.narrow_share
    cfg, _sources, _warnings, _loaded = resolve_effective_config(
        cli_overrides=cli_overrides
    )
    spans, highlight_text, _session_id = _to_shell_spans(args.transcript)
    scorer = _build_scorer(args, cfg)
    cache_path = args.cache or (args.store.parent / "score-cache.json")
    stats = warm_pipeline_spans(
        spans,
        highlight_text=highlight_text or HIGHLIGHT,
        scorer=scorer,
        cache=ScoreCache(str(cache_path)),
        narrow_share=cfg["narrow_share"],
    )
    if args.json:
        print(json.dumps(stats, indent=2))
    else:
        print(
            f"keep-receipts warm: spans={stats['spans']} "
            f"hits={stats['cache_hits']} fresh={stats['scored_fresh']} "
            f"backend={stats['backend']} ({stats['timings_ms']['total_ms']}ms)"
        )
    return 0


def _restore(args: argparse.Namespace) -> int:
    from mcp_restore.store import TombstoneStore

    store = TombstoneStore(args.store, project=args.project)
    try:
        result = store.restore(args.ids, max_tokens=args.max_tokens, offset=args.offset)
    finally:
        store.close()
    if args.json:
        print(json.dumps(result, indent=2))
        return 0 if result["items"] else 1
    for item in result["items"]:
        print(item["framed_text"])
    if result["not_found"]:
        print(
            "keep-receipts: not found: " + ", ".join(result["not_found"]),
            file=sys.stderr,
        )
    return 0 if result["items"] else 1


def _list(args: argparse.Namespace) -> int:
    from mcp_restore.store import TombstoneStore

    store = TombstoneStore(args.store, project=args.project)
    try:
        result = store.list(limit=args.limit, offset=args.offset,
                            session_id=args.session, harness=args.harness,
                            project=args.project)
    finally:
        store.close()
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    if not result["results"]:
        print(f"no receipts stored for project {args.project}")
        return 0
    for item in result["results"]:
        print(f"{item['id']}\t{item['kind']}\t{item['token_count']} tok\t{item['summary']}")
    return 0


def _search(args: argparse.Namespace) -> int:
    from mcp_restore.store import TombstoneStore

    if args.all_projects:
        cfg, _sources, _warnings, _loaded = resolve_effective_config()
        if not cfg.get("cross_project_search", False):
            raise CliError(
                "cross-project search is disabled; set "
                "cross_project_search=true in config to opt in")
    store = TombstoneStore(args.store, project=args.project)
    try:
        result = store.search(
            args.query, limit=args.limit, session_id=args.session,
            snippet_chars=args.snippet_chars, harness=args.harness,
            project=args.project, all_projects=args.all_projects)
    finally:
        store.close()
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    if not result["results"]:
        print(f"no receipts match: {args.query}")
        return 0
    for item in result["results"]:
        snippet = redact(item.get("snippet", "")).text
        print(f"{item['id']}\t{item['kind']}\t{item['summary']}")
        if snippet:
            print(f"  {snippet}")
    return 0


def _config_show(args: argparse.Namespace) -> int:
    values, sources, warnings, loaded = resolve_effective_config()
    key, key_source = _resolve_openrouter_key()
    payload = {
        "path": str(loaded or _config_path()),
        "exists": loaded is not None,
        "values": values,
        "sources": sources,
        "openrouter_key_configured": key is not None,
        "openrouter_key_source": key_source,
        "warnings": warnings,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
        return 0
    print(f"config: {payload['path']} ({'loaded' if loaded else 'defaults'})")
    for k in sorted(values):
        print(f"  {k} = {values[k]!r}  [{sources[k]}]")
    print(
        f"  openrouter_key = {'configured' if key else 'not set'}  [{key_source}]"
    )
    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)
    return 0


def _config_validate(args: argparse.Namespace) -> int:
    try:
        values, _sources, warnings, loaded = resolve_effective_config()
    except ConfigError as exc:
        if args.json:
            print(json.dumps({"valid": False, "error": str(exc)}, indent=2))
            return 2
        raise
    payload = {
        "valid": True,
        "path": str(loaded or _config_path()),
        "exists": loaded is not None,
        "warnings": warnings,
        "values": values,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        status = "valid" if not warnings else f"valid ({len(warnings)} warning(s))"
        print(f"keep-receipts config: {status} ({payload['path']})")
        for w in warnings:
            print(f"  warning: {w}", file=sys.stderr)
    return 0


def _store_health(path: Path, project: str) -> tuple[bool, str]:
    if not path.exists():
        return True, f"{path} (not created yet)"
    from mcp_restore.store import TombstoneStore

    try:
        store = TombstoneStore(path, project=project)
        try:
            count = store.stats()["tombstones"]
        finally:
            store.close()
    except (OSError, sqlite3.DatabaseError, ValueError):
        return False, f"{path} unreadable"
    return True, f"{path} ({count} receipts)"


def _doctor(args: argparse.Namespace) -> int:
    if not args.json:
        from .banner import print_banner as _print_banner

        _print_banner()
    report = run_doctor(
        store_path=args.store, core_path=args.core or DEFAULT_CORE)
    key, key_source = _resolve_openrouter_key()
    harness_checks = harness_setup.doctor(
        Path.home(), dict(os.environ), lambda: _auth_detail(key, key_source),
        lambda: _store_health(args.store, args.project))
    by_name = {c["name"]: c for c in report["checks"]}
    harness_by_name = {c["name"]: c for c in harness_checks}

    checks: list[dict[str, Any]] = []

    cfg_check = by_name.get("config", {})
    cfg_status = cfg_check.get("status", "error")
    cfg_detail = cfg_check.get("error") or (
        f"{cfg_check.get('path')} "
        f"({'loaded' if cfg_check.get('exists') else 'defaults'})"
    )
    checks.append({
        "name": "config",
        "ok": cfg_status != "error",
        "status": cfg_status,
        "detail": cfg_detail,
        "path": cfg_check.get("path"),
        "exists": cfg_check.get("exists"),
        "warnings": cfg_check.get("warnings", []),
        "effective": cfg_check.get("effective"),
        "sources": cfg_check.get("sources"),
    })

    key_check = by_name.get("openrouter_key", {})
    checks.append({
        "name": "auth",
        "ok": True,
        "status": "ok" if key else (
            "warn" if key_check.get("status") == "warn" else "ok"),
        "detail": _auth_detail(key, key_source),
        "configured": key is not None,
        "source": key_source,
        "mode": key_check.get("mode", "heuristic (offline fallback)"),
    })

    core_check = by_name.get("compact_core", {})
    core_detail = str(core_check.get("engine", "python_fallback"))
    if core_check.get("path"):
        core_detail += f" ({core_check['path']})"
    checks.append({
        "name": "compact_core",
        "ok": True,
        "status": "ok",
        "detail": core_detail,
        "engine": core_check.get("engine"),
        "path": core_check.get("path"),
        "executable": core_check.get("executable"),
    })

    reg_check = harness_by_name.get("registrations", {})
    no_managed = reg_check.get("detail") == "none"
    for name in ("runtime", "mcp", "registrations", "pi", "opencode"):
        raw = harness_by_name.get(name)
        if not raw:
            continue
        ok = bool(raw.get("ok"))
        status = "ok" if ok else "error"
        detail = raw.get("detail", "")
        advisory = False
        if name in ("runtime", "mcp") and no_managed and not ok:
            ok = True
            status = "warn"
            advisory = True
            detail = f"{detail} (no managed harness installs)"
        checks.append({
            "name": name,
            "ok": ok,
            "status": status,
            "detail": detail,
            "advisory": advisory,
        })

    raw_store = by_name.get("store", {})
    h_store = harness_by_name.get("store", {})
    store_ok = bool(h_store.get("ok", True)) and raw_store.get("status") != "error"
    store_detail = raw_store.get("error") or h_store.get("detail") or raw_store.get("path")
    checks.append({
        "name": "store",
        "ok": store_ok,
        "status": "error" if not store_ok else raw_store.get("status", "ok"),
        "detail": store_detail,
        "path": raw_store.get("path"),
        "exists": raw_store.get("exists"),
        "mode": raw_store.get("mode"),
        "journal_mode": raw_store.get("journal_mode"),
        "tombstones": raw_store.get("tombstones"),
        "warning": raw_store.get("warning"),
    })

    harness_raw = by_name.get("harnesses", {})
    detected = harness_raw.get("detected", {})
    found = [name for name, info in detected.items() if info.get("detected")]
    checks.append({
        "name": "harnesses",
        "ok": True,
        "status": "ok",
        "detail": ", ".join(found) if found else "none detected",
        "detected": detected,
    })

    ok = all(check["ok"] for check in checks)
    payload = {"ok": ok, "checks": checks}
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        for check in checks:
            mark = "ok" if check["ok"] else "fail"
            print(f"{mark}\t{check['name']}\t{check.get('detail', '')}")
    return 0 if ok else 1


def _setup_config(args: argparse.Namespace) -> int:
    target = _config_path()
    existed = target.is_file()
    cfg = dict(CONFIG_DEFAULTS)
    if existed and not args.force:
        from jev_compact.config import load_raw_config, validate_config

        raw_file, _loaded = load_raw_config(target)
        validated_file, _warnings = validate_config(raw_file, origin=str(target))
        cfg.update(validated_file)

    if args.budget_ratio is not None:
        cfg["budget_ratio"] = args.budget_ratio
    if args.pin_share is not None:
        cfg["pin_share"] = args.pin_share
    if args.narrow_share is not None:
        cfg["narrow_share"] = args.narrow_share
    if args.model_primary is not None:
        cfg["model_primary"] = args.model_primary
    if args.model_fallback is not None:
        cfg["model_fallback"] = args.model_fallback
    if args.offline:
        cfg["live_scoring"] = False
    elif args.live_scoring:
        cfg["live_scoring"] = True

    written = write_config(cfg, path=target)
    doctor = run_doctor(
        store_path=args.store, core_path=args.core or DEFAULT_CORE)
    key, _source = _resolve_openrouter_key()

    next_steps: list[str] = []
    if not key and cfg.get("live_scoring", True):
        next_steps.append(
            "Set OPENROUTER_API_KEY in your shell (or ~/.config/keep-receipts/credentials.env with chmod 600) for live decision-model scoring; offline heuristic works without a key."
        )
    harnesses = next(
        (c["detected"] for c in doctor["checks"] if c["name"] == "harnesses"), {}
    )
    if harnesses.get("claude_code", {}).get("detected"):
        next_steps.append(
            "Claude Code detected: run `keep-receipts setup --harness claude_code --apply`."
        )
    if any(
        harnesses.get(name, {}).get("detected")
        for name in harness_setup.SUPPORTED
        if name != "claude_code"
    ):
        next_steps.append(
            "Harnesses detected: run `keep-receipts setup --all --dry-run`, then `keep-receipts setup --all --apply`."
        )

    result = {
        "config_path": str(written),
        "created": not existed,
        "values": cfg,
        "doctor": doctor,
        "next_steps": next_steps,
    }
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        action = "Updated" if existed else "Created"
        print(f"{action} config at {written} (mode 0600)")
        for step in next_steps:
            print(f"  next: {step}")
    return 0 if doctor["ok"] else 1


def _hook(args: argparse.Namespace) -> int:
    try:
        from . import hooks

        hooks.run(args.event, args.harness)
    except Exception:
        # Lifecycle hooks are advisory; a broken hook must never block a harness.
        return 0
    return 0


def _setup_harnesses(args: argparse.Namespace) -> int:
    home = Path.home()
    env = dict(os.environ)
    package = args.package
    dry_run = (not args.apply) or args.dry_run
    try:
        if dry_run:
            changes = harness_setup.plan(
                home, env, all_supported=args.all,
                names=args.harness, package=package)
        else:
            changes = harness_setup.apply(
                home, env, all_supported=args.all,
                names=args.harness, package=package)
    except harness_setup.SetupError as exc:
        raise CliError(str(exc)) from exc
    if args.json:
        print(json.dumps(
            {"applied": not dry_run, "changes": changes}, indent=2))
        return 0
    for change in changes:
        line = (f"{change['harness']}: {change['action']} {change['package']} "
                f"-> {change['config']}")
        detail = change.get("detail")
        if isinstance(detail, str) and detail:
            line += f" ({detail})"
        print(line)
    if dry_run:
        print("dry run; pass --apply to make these changes")
    return 0


def _setup(args: argparse.Namespace) -> int:
    harness_mode = bool(
        args.all or args.harness or args.package is not None
        or args.apply or args.dry_run)
    if harness_mode:
        return _setup_harnesses(args)
    return _setup_config(args)


def _status(args: argparse.Namespace) -> int:
    from mcp_restore.store import TombstoneStore

    store = TombstoneStore(args.store, project=args.project)
    try:
        payload = harness_setup.status(Path.home(), store)
    finally:
        store.close()
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        stats = payload["store"]
        print(f"store\t{stats['project']}\t{stats['tombstones']} receipts")
        for name, count in sorted(stats.get("by_harness", {}).items()):
            print(f"receipts\t{name}\t{count}")
        for name in sorted(payload["harnesses"]):
            print(f"harness\t{name}\tinstalled")
        for name in sorted(payload.get("missing", [])):
            print(f"harness\t{name}\tmissing")
    return 0


def _uninstall(args: argparse.Namespace) -> int:
    names: list[str] = list(harness_setup.SUPPORTED) if args.all else []
    for name in args.harness or []:
        if name not in names:
            names.append(name)
    if not names:
        raise CliError("no harness selected; pass --harness or --all")
    results: dict[str, str] = {}
    try:
        for name in names:
            results[name] = harness_setup.uninstall(
                Path.home(), name, dry_run=args.dry_run)
    except harness_setup.SetupError as exc:
        raise CliError(str(exc)) from exc
    if args.json:
        print(json.dumps(
            {"dry_run": bool(args.dry_run), "harnesses": results}, indent=2))
        return 0
    for name in names:
        print(f"{name}: {results[name]}")
    return 0


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="keep-receipts",
        description="Context compaction that keeps receipts: secure shell pipeline and tombstone restore.",
    )
    ap.add_argument("--version", action="version", version=__version__,
                    help="show program version and exit")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("compact", help="compact a transcript into kept spans and receipts")
    source = c.add_mutually_exclusive_group(required=True)
    source.add_argument("--transcript", type=Path,
                        help="transcript file (.json, .jsonl, .zst, or harness transcript)")
    source.add_argument("--stdin", action="store_true",
                        help="read generic NDJSON messages from stdin")
    c.add_argument("--budget", type=int, default=None,
                   help="absolute output token budget")
    c.add_argument("--budget-ratio", type=float, default=None,
                   help="output budget as a share of input tokens (default 0.25)")
    c.add_argument("--pin-share", type=float, default=None,
                   help="maximum share of budget reserved for pinned spans (default 0.6)")
    c.add_argument("--narrow-share", type=float, default=None,
                   help="share of borderline spans sent to the scorer (default 0.15)")
    c.add_argument("--scorer", choices=["auto", "heuristic"], default="auto",
                   help="auto uses the configured model when a key exists; heuristic stays offline")
    c.add_argument("--store", type=Path, default=_default_store(),
                   help="tombstone SQLite store path")
    c.add_argument("--project", default="default",
                   help="project namespace for stored receipts (default: default)")
    c.add_argument("--session", default=None,
                   help="explicit session id for stored receipts")
    c.add_argument("--cache", type=Path, default=None,
                   help="score-cache JSON path")
    c.add_argument("--core", default=None,
                   help="path to Blood compact-core binary")
    c.add_argument("--require-core", action="store_true",
                   help="fail instead of falling back to Python core if Blood binary fails")
    c.add_argument("--out", type=Path, default=None,
                   help="write compacted text to this file instead of stdout")
    c.add_argument("--json", action="store_true",
                   help="print the full report as JSON")
    c.add_argument("--hook", action="store_true",
                   help="print compact JSON for harness hooks")
    c.add_argument("--harness", default="unknown",
                   help="source harness recorded with receipts")
    c.set_defaults(func=_compact)

    w = sub.add_parser("warm", help="pre-score borderline spans into score-cache without compacting")
    w.add_argument("--transcript", type=Path, required=True,
                   help="transcript file to pre-score")
    w.add_argument("--narrow-share", type=float, default=None,
                   help="share of borderline spans sent to the scorer (default 0.15)")
    w.add_argument("--scorer", choices=["auto", "heuristic"], default="auto",
                   help="auto uses the configured model when a key exists; heuristic stays offline")
    w.add_argument("--store", type=Path, default=_default_store(),
                   help="store path whose directory holds the score cache")
    w.add_argument("--cache", type=Path, default=None,
                   help="score-cache JSON path")
    w.add_argument("--json", action="store_true",
                   help="print warm statistics as JSON")
    w.set_defaults(func=_warm)

    r = sub.add_parser("restore", help="restore tombstone text by receipt id")
    r.add_argument("ids", nargs="+", help="one to ten tombstone ids")
    r.add_argument("--store", type=Path, default=_default_store(),
                   help="tombstone SQLite store path")
    r.add_argument("--project", default="default",
                   help="project namespace for receipts (default: default)")
    r.add_argument("--max-tokens", type=int, default=4000,
                   help="maximum tokens returned per receipt (default 4000)")
    r.add_argument("--offset", type=int, default=0,
                   help="character offset into restored text (default 0)")
    r.add_argument("--json", action="store_true",
                   help="print restored receipts as JSON")
    r.set_defaults(func=_restore)

    ls = sub.add_parser("list", help="list tombstone receipts")
    ls.add_argument("--store", type=Path, default=_default_store(),
                    help="tombstone SQLite store path")
    ls.add_argument("--project", default="default",
                    help="project namespace for receipts (default: default)")
    ls.add_argument("--session", default=None,
                    help="only receipts from this session id")
    ls.add_argument("--harness", default=None,
                    help="only receipts from this harness")
    ls.add_argument("--limit", type=int, default=20,
                    help="maximum receipts to show (default 20)")
    ls.add_argument("--offset", type=int, default=0,
                    help="number of receipts to skip (default 0)")
    ls.add_argument("--json", action="store_true",
                    help="print receipts as JSON")
    ls.set_defaults(func=_list)

    se = sub.add_parser("search", help="search tombstone receipts")
    se.add_argument("query", help="search terms")
    se.add_argument("--store", type=Path, default=_default_store(),
                    help="tombstone SQLite store path")
    se.add_argument("--project", default="default",
                    help="project namespace for receipts (default: default)")
    se.add_argument("--session", default=None,
                    help="only receipts from this session id")
    se.add_argument("--harness", default=None,
                    help="only receipts from this harness")
    se.add_argument("--all-projects", action="store_true",
                    help="opt-in cross-project search (requires config)")
    se.add_argument("--limit", type=int, default=10,
                    help="maximum receipts to show (default 10)")
    se.add_argument("--snippet-chars", type=int, default=200,
                    help="maximum snippet characters per result (default 200)")
    se.add_argument("--json", action="store_true",
                    help="print search results as JSON")
    se.set_defaults(func=_search)

    cfg = sub.add_parser("config", help="inspect or validate keep-receipts configuration")
    cfg_sub = cfg.add_subparsers(dest="config_cmd", required=True)
    cfg_show = cfg_sub.add_parser("show", help="show effective resolved configuration")
    cfg_show.add_argument("--json", action="store_true",
                          help="print configuration and sources as JSON")
    cfg_show.set_defaults(func=_config_show)
    cfg_val = cfg_sub.add_parser("validate", help="validate configuration file and env")
    cfg_val.add_argument("--json", action="store_true",
                         help="print validation results as JSON")
    cfg_val.set_defaults(func=_config_validate)

    st = sub.add_parser(
        "setup",
        help="initialize local config, or detect and register harnesses with --all/--harness",
    )
    st.add_argument("--non-interactive", action="store_true",
                    help="accepted for scripts; config setup never prompts")
    st.add_argument("--budget-ratio", type=float, default=None,
                    help="config budget ratio (0 to 1, default 0.25)")
    st.add_argument("--pin-share", type=float, default=None,
                    help="config maximum pinned budget share (default 0.6)")
    st.add_argument("--narrow-share", type=float, default=None,
                    help="config scorer band share (default 0.15)")
    st.add_argument("--model-primary", default=None,
                    help="primary decision model alias or OpenRouter id")
    st.add_argument("--model-fallback", default=None,
                    help="fallback decision model alias or OpenRouter id")
    scoring_mode = st.add_mutually_exclusive_group()
    scoring_mode.add_argument("--live-scoring", action="store_true",
                              help="allow the configured decision model when a key exists")
    scoring_mode.add_argument("--offline", action="store_true",
                              help="force offline heuristic scoring")
    st.add_argument("--force", action="store_true",
                    help="replace existing config with defaults before applying flags")
    st.add_argument("--all", action="store_true",
                    help="select every supported harness")
    st.add_argument("--harness", action="append", choices=harness_setup.SUPPORTED,
                    help="harness to configure (repeatable)")
    st.add_argument("--package", default=None,
                    help="package source override (local path, Git spec, or npm package)")
    st.add_argument("--dry-run", action="store_true",
                    help="preview harness changes without writing")
    st.add_argument("--apply", action="store_true",
                    help="write harness registration changes")
    st.add_argument("--store", type=Path, default=_default_store(),
                    help="store path for the config setup doctor check")
    st.add_argument("--core", default=None,
                    help="Blood compact-core path for the config setup doctor check")
    st.add_argument("--json", action="store_true",
                    help="print setup results as JSON")
    st.set_defaults(func=_setup)

    pid = sub.add_parser("project-id", help="print the project ID for a directory")
    pid.add_argument("--cwd", type=Path, default=None,
                     help="directory to identify (default: current directory)")
    pid.set_defaults(func=_project_id)

    dr = sub.add_parser("doctor", help="check config, store, core, auth, and harnesses")
    dr.add_argument("--store", type=Path, default=_default_store(),
                    help="tombstone SQLite store path")
    dr.add_argument("--project", default="default",
                    help="project namespace for store checks")
    dr.add_argument("--core", default=None,
                    help="path to Blood compact-core binary")
    dr.add_argument("--json", action="store_true",
                    help="print checks as JSON")
    dr.set_defaults(func=_doctor)

    st = sub.add_parser("status", help="show install and store status")
    st.add_argument("--store", type=Path, default=_default_store(),
                    help="tombstone SQLite store path")
    st.add_argument("--project", default="default",
                    help="project namespace for receipt counts")
    st.add_argument("--json", action="store_true",
                    help="print status as JSON")
    st.set_defaults(func=_status)

    un = sub.add_parser("uninstall", help="remove Keep Receipts from harness configs")
    un.add_argument("--harness", action="append", choices=harness_setup.SUPPORTED,
                    default=None, help="harness to uninstall (repeatable)")
    un.add_argument("--all", action="store_true", help="uninstall every supported harness")
    un.add_argument("--dry-run", action="store_true",
                    help="preview removals without writing")
    un.add_argument("--json", action="store_true",
                    help="print removal results as JSON")
    un.set_defaults(func=_uninstall)

    sub.add_parser("mcp", help="serve tombstone restore over MCP (mcp serve --store PATH)")

    hk = sub.add_parser("hook", help="run a packaged harness lifecycle hook")
    hk.add_argument("event", choices=["precompact", "sessionstart"],
                    help="lifecycle event to handle")
    hk.add_argument("--harness", default="unknown",
                    help="source harness name")
    hk.set_defaults(func=_hook)
    return ap


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == "mcp":
        from mcp_restore.__main__ import main as mcp_main
        return mcp_main(raw[1:])
    if not raw:
        from .banner import print_banner as _print_banner

        _print_banner()
        _parser().print_help()
        return 0
    args = _parser().parse_args(raw)
    try:
        return args.func(args)
    except (CliError, ConfigError, OSError, ValueError, RuntimeError,
            sqlite3.Error) as exc:
        print(f"keep-receipts: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
