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

try:
    from shell.cache import ScoreCache
    from shell.pipeline import DEFAULT_CORE, HIGHLIGHT, run_pipeline_spans
    from shell.redaction import redact
    from shell.scorer import HeuristicScorer, default_scorer
    from shell.spans import Span as ShellSpan
except ImportError as exc:  # pragma: no cover - packaging error path
    raise SystemExit(
        "keep-receipts: shell package is not installed; reinstall the project"
    ) from exc


class CliError(Exception):
    pass


def _default_store() -> Path:
    from mcp_restore.store import default_store_path
    return default_store_path()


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


def _config_path() -> Path:
    override = os.environ.get("KEEP_RECEIPTS_CONFIG")
    if override:
        return Path(override).expanduser()
    new = Path.home() / ".config" / "keep-receipts" / "config.json"
    legacy = Path.home() / ".config" / "jev-compact" / "config.json"
    if new.is_file() or not legacy.is_file():
        return new
    return legacy


def _load_config() -> dict[str, Any]:
    path = _config_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CliError(f"cannot read config {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise CliError(f"config {path} must be a JSON object")
    return data


def _config_float(cfg: dict[str, Any], key: str) -> float | None:
    if key not in cfg or cfg[key] is None:
        return None
    value = cfg[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CliError(f"config {key} must be a number")
    return float(value)


def _config_int(cfg: dict[str, Any], key: str) -> int | None:
    if key not in cfg or cfg[key] is None:
        return None
    value = cfg[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise CliError(f"config {key} must be an integer")
    return value


def _config_bool(cfg: dict[str, Any], key: str, default: bool) -> bool:
    value = cfg.get(key)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise CliError(f"config {key} must be a boolean")
    return value


def _config_str(cfg: dict[str, Any], key: str) -> str | None:
    if key not in cfg or cfg[key] is None:
        return None
    value = cfg[key]
    if not isinstance(value, str):
        raise CliError(f"config {key} must be a string")
    return value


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


def _build_scorer(args: argparse.Namespace, cfg: dict[str, Any]):
    if args.scorer == "heuristic":
        return HeuristicScorer()
    live = cfg.get("live_scoring", True)
    if live is False:
        return HeuristicScorer()
    if live is not True and live is not None:
        raise CliError("config live_scoring must be a boolean")
    key = runtime_auth.openrouter_key()
    if not key:
        return HeuristicScorer()
    os.environ["OPENROUTER_API_KEY"] = key
    return default_scorer(
        primary=_config_str(cfg, "model_primary"),
        fallback=_config_str(cfg, "model_fallback"),
        concurrency=_config_int(cfg, "concurrency"),
    )


def _compact(args: argparse.Namespace) -> int:
    cfg = _load_config()
    spans, highlight_text, session_id = _to_shell_spans(
        args.transcript, use_stdin=args.stdin)
    scorer = _build_scorer(args, cfg)
    cache_path = args.cache or (args.store.parent / "score-cache.json")

    budget_tokens = args.budget
    budget_ratio = args.budget_ratio
    if budget_tokens is None and budget_ratio is None:
        budget_ratio = _config_float(cfg, "budget_ratio")
        if budget_ratio is None:
            budget_ratio = 0.25
    pin_share = args.pin_share
    if pin_share is None:
        pin_share = _config_float(cfg, "pin_share")
        if pin_share is None:
            pin_share = 0.60
    narrow_share = args.narrow_share
    if narrow_share is None:
        configured = _config_float(cfg, "narrow_share")
        narrow_share = 0.15 if configured is None else configured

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
            "store": str(args.store),
            "harness": args.harness,
        }
        print("keep-receipts: " + json.dumps(summary), file=sys.stderr)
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
    for item in result["results"]:
        print(f"{item['id']}\t{item['kind']}\t{item['token_count']} tok\t{item['summary']}")
    return 0


def _search(args: argparse.Namespace) -> int:
    from mcp_restore.store import TombstoneStore

    store = TombstoneStore(args.store, project=args.project)
    try:
        if args.all_projects and not _config_bool(
                _load_config(), "cross_project_search", False):
            raise CliError(
                "cross-project search is disabled; set "
                "cross_project_search=true in config to opt in")
        result = store.search(
            args.query, limit=args.limit, session_id=args.session,
            snippet_chars=args.snippet_chars, harness=args.harness,
            project=args.project, all_projects=args.all_projects)
    finally:
        store.close()
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    for item in result["results"]:
        snippet = redact(item.get("snippet", "")).text
        print(f"{item['id']}\t{item['kind']}\t{item['summary']}")
        if snippet:
            print(f"  {snippet}")
    return 0


def _setup(args: argparse.Namespace) -> int:
    home = Path.home()
    env = dict(os.environ)
    try:
        if args.apply and not args.dry_run:
            changes = harness_setup.apply(
                home, env, all_supported=args.all,
                names=args.harness, package=args.package)
        else:
            changes = harness_setup.plan(
                home, env, all_supported=args.all,
                names=args.harness, package=args.package)
    except harness_setup.SetupError as exc:
        raise CliError(str(exc)) from exc
    for change in changes:
        print(f"{change['harness']}: {change['action']} {change['package']} "
              f"-> {change['config']}")
    if not args.apply or args.dry_run:
        print("dry run; pass --apply to make these changes")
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
    checks = harness_setup.doctor(
        Path.home(), dict(os.environ), runtime_auth.auth_source,
        lambda: _store_health(args.store, args.project))
    if args.json:
        print(json.dumps(checks, indent=2))
    else:
        for check in checks:
            mark = "ok" if check["ok"] else "fail"
            print(f"{mark}\t{check['name']}\t{check['detail']}")
    return 0 if all(check["ok"] for check in checks) else 1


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
    try:
        result = harness_setup.uninstall(
            Path.home(), args.harness, dry_run=args.dry_run)
    except harness_setup.SetupError as exc:
        raise CliError(str(exc)) from exc
    print(f"{args.harness}: {result}")
    return 0


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="keep-receipts",
        description="Context compaction that keeps receipts: secure shell pipeline and tombstone restore.",
    )
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("compact", help="compact a transcript into kept spans and receipts")
    source = c.add_mutually_exclusive_group(required=True)
    source.add_argument("--transcript", type=Path)
    source.add_argument("--stdin", action="store_true",
                        help="read generic NDJSON messages from stdin")
    c.add_argument("--budget", type=int, default=None, help="absolute output token budget")
    c.add_argument("--budget-ratio", type=float, default=None,
                   help="output budget as a share of input tokens (default 0.25)")
    c.add_argument("--pin-share", type=float, default=None)
    c.add_argument("--narrow-share", type=float, default=None)
    c.add_argument("--scorer", choices=["auto", "heuristic"], default="auto")
    c.add_argument("--store", type=Path, default=_default_store())
    c.add_argument("--project", default="default")
    c.add_argument("--cache", type=Path, default=None)
    c.add_argument("--core", default=None, help="path to Blood compact-core binary")
    c.add_argument("--out", type=Path, default=None)
    c.add_argument("--json", action="store_true")
    c.add_argument("--hook", action="store_true",
                   help="print compact JSON for harness hooks")
    c.add_argument("--harness", default="unknown",
                   help="source harness recorded with receipts")
    c.set_defaults(func=_compact)

    r = sub.add_parser("restore", help="restore tombstone text by receipt id")
    r.add_argument("ids", nargs="+", help="one to ten tombstone ids")
    r.add_argument("--store", type=Path, default=_default_store())
    r.add_argument("--project", default="default")
    r.add_argument("--max-tokens", type=int, default=4000)
    r.add_argument("--offset", type=int, default=0)
    r.add_argument("--json", action="store_true")
    r.set_defaults(func=_restore)

    ls = sub.add_parser("list", help="list tombstone receipts")
    ls.add_argument("--store", type=Path, default=_default_store())
    ls.add_argument("--project", default="default")
    ls.add_argument("--session", default=None)
    ls.add_argument("--harness", default=None)
    ls.add_argument("--limit", type=int, default=20)
    ls.add_argument("--offset", type=int, default=0)
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(func=_list)

    se = sub.add_parser("search", help="search tombstone receipts")
    se.add_argument("query")
    se.add_argument("--store", type=Path, default=_default_store())
    se.add_argument("--project", default="default")
    se.add_argument("--session", default=None)
    se.add_argument("--harness", default=None)
    se.add_argument("--all-projects", action="store_true",
                    help="opt-in cross-project search (requires config)")
    se.add_argument("--limit", type=int, default=10)
    se.add_argument("--snippet-chars", type=int, default=200)
    se.add_argument("--json", action="store_true")
    se.set_defaults(func=_search)

    su = sub.add_parser("setup", help="detect and register supported harnesses")
    su.add_argument("--all", action="store_true")
    su.add_argument("--harness", action="append", choices=harness_setup.SUPPORTED)
    su.add_argument("--package", default=harness_setup.DEFAULT_PACKAGE)
    su.add_argument("--dry-run", action="store_true")
    su.add_argument("--apply", action="store_true",
                    help="write the displayed changes")
    su.set_defaults(func=_setup)

    pid = sub.add_parser("project-id", help="print the project ID for a directory")
    pid.add_argument("--cwd", type=Path, default=None)
    pid.set_defaults(func=_project_id)

    dr = sub.add_parser("doctor", help="check runtime, store, auth, and harnesses")
    dr.add_argument("--store", type=Path, default=_default_store())
    dr.add_argument("--project", default="default")
    dr.add_argument("--json", action="store_true")
    dr.set_defaults(func=_doctor)

    st = sub.add_parser("status", help="show install and store status")
    st.add_argument("--store", type=Path, default=_default_store())
    st.add_argument("--project", default="default")
    st.add_argument("--json", action="store_true")
    st.set_defaults(func=_status)

    un = sub.add_parser("uninstall", help="remove Keep Receipts from one harness")
    un.add_argument("--harness", required=True, choices=harness_setup.SUPPORTED)
    un.add_argument("--dry-run", action="store_true")
    un.set_defaults(func=_uninstall)

    sub.add_parser("mcp", help="serve tombstone restore over MCP (mcp serve --store PATH)")
    return ap


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == "mcp":
        from mcp_restore.__main__ import main as mcp_main
        return mcp_main(raw[1:])
    args = _parser().parse_args(raw)
    try:
        return args.func(args)
    except (CliError, OSError, ValueError, RuntimeError) as exc:
        print(f"keep-receipts: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
