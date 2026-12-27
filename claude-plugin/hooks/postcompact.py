#!/usr/bin/env python3
"""PostCompact hook: record what the built-in summarizer produced.

Stores compact_summary verbatim (summary.md, mode 0600) plus a small
postcompact.json record, so a later restore can diff what the summary
kept against the tombstone index and so nothing depends on scraping the
transcript for the summary row. PostCompact has no decision control;
this hook only observes. Fail-open, prints nothing.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common

# Defensive cap: a summary should be far below this. Recording is local
# state, not context, so the cap only guards against a pathological input.
MAX_SUMMARY_CHARS = 2_000_000


def main():
    data = _common.read_hook_input()
    sdir = _common.ensure_private_dir(_common.session_dir(data.get("session_id")))
    summary = data.get("compact_summary")
    summary = summary if isinstance(summary, str) else ""
    truncated = len(summary) > MAX_SUMMARY_CHARS
    if truncated:
        summary = summary[:MAX_SUMMARY_CHARS]
    _common.write_private(os.path.join(sdir, "summary.md"), summary)
    _common.write_json(
        os.path.join(sdir, "postcompact.json"),
        {
            "version": 1,
            "recorded_at": _common.now_iso(),
            "session_id": data.get("session_id"),
            "transcript_path": data.get("transcript_path"),
            "cwd": data.get("cwd"),
            "trigger": data.get("trigger"),
            "summary_chars": len(summary),
            "summary_truncated": truncated,
        },
    )


if __name__ == "__main__":
    sys.exit(_common.run_fail_open(main))
