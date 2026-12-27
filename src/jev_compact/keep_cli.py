"""Keep Receipts CLI: secure shell pipeline, tombstone restore, MCP server.

`keep-receipts` and the legacy `jev-compact` entry point both use this
module. The old legacy CLI in cli.py is no longer exposed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from . import __version__, highlight as legacy_highlight, spans as legacy_spans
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


def _state_dir() -> Path:
    override = os.environ.get("KEEP_RECEIPTS_STATE_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".local" / "state" / "keep-receipts"


def _default_store() -> Path:
    return _state_dir() / "tombstones.db"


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


def _config_str(cfg: dict[str, Any], key: str) -> str | None:
    if key not in cfg or cfg[key] is None:
        return None
    value = cfg[key]
    if not isinstance(value, str):
        raise CliError(f"config {key} must be a string")
    return value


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
    if args.scorer == "heuristic":
        return HeuristicScorer()
    live = cfg.get("live_scoring", True)
    if live is False:
        return HeuristicScorer()
    if live is not True and live is not None:
        raise CliError("config live_scoring must be a boolean")
    if not os.environ.get("OPENROUTER_API_KEY"):
        return HeuristicScorer()
    return default_scorer(
        primary=_config_str(cfg, "model_primary"),
        fallback=_config_str(cfg, "model_fallback"),
        concurrency=_config_int(cfg, "concurrency"),
    )


def _compact(args: argparse.Namespace) -> int:
    cfg = _load_config()
    spans, highlight_text = _to_shell_spans(args.transcript)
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
        session_id = legacy_store.session_id_for(args.transcript)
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
        "store": str(args.store),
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
    c.add_argument("--cache", type=Path, default=None)
    c.add_argument("--core", default=None, help="path to Blood compact-core binary")
    c.add_argument("--out", type=Path, default=None)
    c.add_argument("--json", action="store_true")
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
