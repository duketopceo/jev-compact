"""Keep Receipts CLI: secure shell pipeline, tombstone restore, MCP server.

`keep-receipts` and the legacy `jev-compact` entry point both use this
module. The old legacy CLI in cli.py is no longer exposed.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__, highlight as legacy_highlight, spans as legacy_spans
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


def _to_shell_spans(path: Path) -> tuple[list[ShellSpan], str]:
    if not path.is_file():
        raise CliError(f"transcript not found: {path}")
    try:
        events = legacy_transcript.load(path)
    except (OSError, ValueError) as exc:
        raise CliError(f"cannot read transcript {path}: {exc}") from exc
    if not events:
        raise CliError(f"no events parsed from {path}")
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


def _build_scorer(args: argparse.Namespace, cfg: dict[str, Any]):
    if getattr(args, "scorer", "auto") == "heuristic":
        return HeuristicScorer()
    if cfg.get("live_scoring") is False:
        return HeuristicScorer()
    key, _source = discover_openrouter_key()
    if not key:
        return HeuristicScorer()
    return default_scorer(
        primary=cfg.get("model_primary"),
        fallback=cfg.get("model_fallback"),
        concurrency=cfg.get("concurrency"),
        api_key=key,
        global_concurrency=cfg.get("global_concurrency"),
    )


def _compact(args: argparse.Namespace) -> int:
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
    spans, highlight_text = _to_shell_spans(args.transcript)
    scorer = _build_scorer(args, cfg)
    cache_path = args.cache or (args.store.parent / "score-cache.json")

    budget_tokens = args.budget
    budget_ratio = None if budget_tokens is not None else cfg["budget_ratio"]
    pin_share = cfg["pin_share"]
    narrow_share = cfg["narrow_share"]

    from mcp_restore.store import TombstoneStore

    store = TombstoneStore(args.store, project=args.project, allow_write=True)
    try:
        session_id = args.session or legacy_store.session_id_for(args.transcript)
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
            require_core=bool(getattr(args, "require_core", False)),
        )
    finally:
        store.close()

    text = report.get("text", "")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2))
    elif not args.out:
        print(text)

    summary = {
        "spans": report["spans"],
        "kept": report["kept"],
        "tombstoned": report["tombstoned"],
        "tokens_before": report["tokens_before"],
        "tokens_after": report["tokens_after"],
        "ratio": report["ratio"],
        "backend": report["backend"],
        "core_engine": report.get("core_engine", "python"),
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
    spans, highlight_text = _to_shell_spans(args.transcript)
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
                            session_id=args.session)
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
        result = store.search(args.query, limit=args.limit,
                              session_id=args.session, snippet_chars=args.snippet_chars)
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


def _config_show(args: argparse.Namespace) -> int:
    values, sources, warnings, loaded = resolve_effective_config()
    _key, key_source = discover_openrouter_key()
    payload = {
        "path": str(loaded or _config_path()),
        "exists": loaded is not None,
        "values": values,
        "sources": sources,
        "openrouter_key_configured": _key is not None,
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
        f"  openrouter_key = {'configured' if _key else 'not set'}  [{key_source}]"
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


def _doctor(args: argparse.Namespace) -> int:
    report = run_doctor(store_path=args.store, core_path=args.core or DEFAULT_CORE)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for check in report["checks"]:
            status = check["status"].upper()
            name = check["name"]
            detail = ""
            if name == "config":
                detail = check.get("error") or (
                    f"{check['path']} ({'loaded' if check.get('exists') else 'defaults'})"
                )
            elif name == "openrouter_key":
                detail = f"{check['mode']} ({check['source']})"
            elif name == "compact_core":
                detail = f"{check['engine']}" + (
                    f" ({check['path']})" if check.get("path") else ""
                )
            elif name == "store":
                detail = check.get("error") or (
                    f"{check['path']}"
                    + (
                        f" (journal={check.get('journal_mode')}, tombstones={check.get('tombstones')})"
                        if check.get("exists")
                        else " (not created yet)"
                    )
                )
            elif name == "harnesses":
                found = [
                    h for h, info in check["detected"].items() if info.get("detected")
                ]
                detail = ", ".join(found) if found else "none detected"
            print(f"[{status}] {name}: {detail}")
    return 0 if report["ok"] else 1


def _setup(args: argparse.Namespace) -> int:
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
    doctor = run_doctor(store_path=args.store, core_path=args.core or DEFAULT_CORE)
    key, _source = discover_openrouter_key()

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
            "Claude Code detected: install plugin with `claude --plugin-dir claude-plugin` or `/plugin marketplace add duketopceo/keep-receipts && /plugin install keep-receipts@keep-receipts`."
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


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="keep-receipts",
        description="Context compaction that keeps receipts: secure shell pipeline and tombstone restore.",
    )
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("compact", help="compact a transcript into kept spans and receipts")
    c.add_argument("--transcript", type=Path, required=True)
    c.add_argument("--budget", type=int, default=None, help="absolute output token budget")
    c.add_argument("--budget-ratio", type=float, default=None,
                   help="output budget as a share of input tokens (default 0.25)")
    c.add_argument("--pin-share", type=float, default=None)
    c.add_argument("--narrow-share", type=float, default=None)
    c.add_argument("--scorer", choices=["auto", "heuristic"], default="auto")
    c.add_argument("--store", type=Path, default=_default_store())
    c.add_argument("--project", default="default")
    c.add_argument("--session", default=None, help="explicit session id for stored receipts")
    c.add_argument("--cache", type=Path, default=None)
    c.add_argument("--core", default=None, help="path to Blood compact-core binary")
    c.add_argument("--require-core", action="store_true",
                   help="fail instead of falling back to Python core if Blood binary fails")
    c.add_argument("--out", type=Path, default=None)
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=_compact)

    w = sub.add_parser("warm", help="pre-score borderline spans into score-cache without compacting")
    w.add_argument("--transcript", type=Path, required=True)
    w.add_argument("--narrow-share", type=float, default=None)
    w.add_argument("--scorer", choices=["auto", "heuristic"], default="auto")
    w.add_argument("--store", type=Path, default=_default_store())
    w.add_argument("--cache", type=Path, default=None)
    w.add_argument("--json", action="store_true")
    w.set_defaults(func=_warm)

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
    ls.add_argument("--limit", type=int, default=20)
    ls.add_argument("--offset", type=int, default=0)
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(func=_list)

    se = sub.add_parser("search", help="search tombstone receipts")
    se.add_argument("query")
    se.add_argument("--store", type=Path, default=_default_store())
    se.add_argument("--project", default="default")
    se.add_argument("--session", default=None)
    se.add_argument("--limit", type=int, default=10)
    se.add_argument("--snippet-chars", type=int, default=200)
    se.add_argument("--json", action="store_true")
    se.set_defaults(func=_search)

    cfg = sub.add_parser("config", help="inspect or validate keep-receipts configuration")
    cfg_sub = cfg.add_subparsers(dest="config_cmd", required=True)
    cfg_show = cfg_sub.add_parser("show", help="show effective resolved configuration")
    cfg_show.add_argument("--json", action="store_true")
    cfg_show.set_defaults(func=_config_show)
    cfg_val = cfg_sub.add_parser("validate", help="validate configuration file and env")
    cfg_val.add_argument("--json", action="store_true")
    cfg_val.set_defaults(func=_config_validate)

    doc = sub.add_parser("doctor", help="check local config, store, core, keys, and harnesses")
    doc.add_argument("--store", type=Path, default=_default_store())
    doc.add_argument("--core", default=None)
    doc.add_argument("--json", action="store_true")
    doc.set_defaults(func=_doctor)

    st = sub.add_parser("setup", help="initialize local config and verify environment")
    st.add_argument("--non-interactive", action="store_true")
    st.add_argument("--budget-ratio", type=float, default=None)
    st.add_argument("--pin-share", type=float, default=None)
    st.add_argument("--narrow-share", type=float, default=None)
    st.add_argument("--model-primary", default=None)
    st.add_argument("--model-fallback", default=None)
    st.add_argument("--live-scoring", action="store_true")
    st.add_argument("--offline", action="store_true")
    st.add_argument("--force", action="store_true")
    st.add_argument("--store", type=Path, default=_default_store())
    st.add_argument("--core", default=None)
    st.add_argument("--json", action="store_true")
    st.set_defaults(func=_setup)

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
    except (CliError, ConfigError, OSError, ValueError, RuntimeError) as exc:
        print(f"keep-receipts: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
