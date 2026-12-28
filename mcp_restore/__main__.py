"""CLI: python -m mcp_restore {serve|init|demo} --store PATH [--project NAME] [--allow-write]"""
import argparse
import json
import os
import sys
from pathlib import Path

from .server import RestoreServer
from .store import TombstoneStore

DEMO = [
    dict(kind="tool_output", session_id="demo-session", sensitivity="internal",
         summary="Synthetic test run: 42 passed, 1 flaky retry in module alpha.",
         verbatim="SYNTHETIC: pytest run 42 passed, 1 flaky retry in module alpha. "
                  "Flaky test test_alpha_retry passed on second attempt; no code change made."),
    dict(kind="decision", session_id="demo-session", sensitivity="sensitive",
         summary="Synthetic decision: pin widget library to 2.4.1, ruled out 3.0 (breaking API).",
         verbatim="SYNTHETIC DECISION: pin widgetlib==2.4.1. Ruled out 3.0 because its "
                  "streaming API breaks our adapter; revisit after upstream migration guide."),
    dict(kind="user_constraint", session_id="demo-session", sensitivity="internal",
         summary="Synthetic constraint: never deploy on Fridays.",
         verbatim="SYNTHETIC CONSTRAINT: never deploy on Fridays; the on-call rotation "
                  "has no weekend coverage for the synthetic service."),
]


def _default_store():
    root = Path(os.environ.get("KEEP_RECEIPTS_STATE_DIR") or
                Path.home() / ".local" / "state" / "keep-receipts")
    return root / "tombstones.db"


def main(argv=None):
    p = argparse.ArgumentParser(prog="mcp_restore")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("serve", "init", "demo"):
        sp = sub.add_parser(name)
        sp.add_argument("--store", type=Path, default=_default_store(),
                        help="path to SQLite store file")
        sp.add_argument("--project", default="default")
        if name == "serve":
            sp.add_argument("--allow-write", action="store_true",
                            help="expose tombstone_store/tombstone_forget (off by default)")
    args = p.parse_args(argv)
    store = TombstoneStore(args.store, project=args.project,
                           allow_write=getattr(args, "allow_write", False) or args.cmd == "demo")
    try:
        if args.cmd == "init":
            print(json.dumps({"initialized": True, "project": args.project}))
        elif args.cmd == "demo":
            receipts = [store.store(**d) for d in DEMO]
            print(json.dumps({"seeded": receipts, "stats": store.stats()}, indent=2))
        else:
            RestoreServer(store).serve_stdio()
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
