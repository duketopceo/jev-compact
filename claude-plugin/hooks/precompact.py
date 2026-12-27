#!/usr/bin/env python3
"""PreCompact hook: capture the transcript pointer before compaction.

Records session_id, transcript_path, cwd, trigger and custom_instructions
so the core/shell (or a later restore) can find the full pre-compaction
transcript. It does not read the transcript itself: segmentation and
scoring belong to the jev-compact core, and this hook must stay fast and
fail-open.

Prints NOTHING: Claude Code uses PreCompact stdout as instructions for
the compaction summary (capped at 10,000 chars). Staying silent leaves
the user's own /compact instructions untouched. Never exits non-zero:
exit 2 would block compaction and leave the context unshrunk.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common


def main():
    data = _common.read_hook_input()
    sdir = _common.ensure_private_dir(_common.session_dir(data.get("session_id")))
    _common.write_json(
        os.path.join(sdir, "capture.json"),
        {
            "version": 1,
            "captured_at": _common.now_iso(),
            "session_id": data.get("session_id"),
            "transcript_path": data.get("transcript_path"),
            "cwd": data.get("cwd"),
            "trigger": data.get("trigger"),
            "custom_instructions": data.get("custom_instructions"),
        },
    )
    # TODO(integration): optionally hand the transcript to the jev-compact
    # core/shell here (or from PostCompact) to produce tombstone-index.json
    # in this session dir. Not wired in this staged slice: the invocation
    # contract (binary discovery, budget, scorer keys, timeout budget
    # inside the hook) is owned by the core/shell track. Whatever lands
    # here must keep the fail-open, print-nothing contract above.


if __name__ == "__main__":
    sys.exit(_common.run_fail_open(main))
