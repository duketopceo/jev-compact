"""Interactive receipt banner for the Keep Receipts CLI.

The banner is intentionally limited to interactive TTY output. Hooks, JSON
commands, and redirected output never receive it. Set KEEP_RECEIPTS_NO_BANNER=1
to disable it, or KEEP_RECEIPTS_NO_ANIMATION=1 to skip the print animation.
"""
from __future__ import annotations

import os
import sys
import time
from typing import TextIO

from . import __version__

_INNER_WIDTH = 48
_FRAME_DELAY_SECONDS = 0.016
_NO_ANIMATION_ENV = "KEEP_RECEIPTS_NO_ANIMATION"


def _receipt_row(text: str = "", align: str = "center") -> str:
    if align == "left":
        inner = ("  " + text).ljust(_INNER_WIDTH)
    else:
        inner = text.center(_INNER_WIDTH)
    return f"    |{inner}|"


def banner_lines(version: str = __version__) -> list[str]:
    """Return the plain ASCII receipt banner, one terminal line per item."""
    border = "    +" + "-" * _INNER_WIDTH + "+"
    return [
        border,
        _receipt_row("o" + " " * (_INNER_WIDTH - 2) + "o"),
        _receipt_row(),
        _receipt_row("K E E P   R E C E I P T S"),
        _receipt_row("compaction that keeps the receipts"),
        _receipt_row(),
        _receipt_row("KEPT ........ what still matters", "left"),
        _receipt_row("TOMBSTONED .. the rest, restorable", "left"),
        _receipt_row("RESTORE ..... verbatim, on demand", "left"),
        _receipt_row(),
        _receipt_row(f"* * *   receipt {version}   * * *"),
        border,
        "    \\/    \\/    \\/    \\/    \\/    \\/    \\/    \\/",
    ]


def _is_interactive(stream: TextIO) -> bool:
    if os.environ.get("KEEP_RECEIPTS_NO_BANNER", "").strip():
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    try:
        return bool(stream.isatty())
    except (AttributeError, OSError, ValueError):
        return False


def _use_color(stream: TextIO) -> bool:
    if os.environ.get("NO_COLOR") is not None:
        return False
    return _is_interactive(stream)


def _animate(stream: TextIO) -> bool:
    if os.environ.get("CI", "").strip():
        return False
    if os.environ.get(_NO_ANIMATION_ENV, "").strip():
        return False
    return _is_interactive(stream)


def _paint(line: str, color: bool) -> str:
    if not color:
        return line
    stripped = line.lstrip()
    if stripped.startswith("+"):
        return f"\x1b[36m{line}\x1b[0m"
    if "K E E P   R E C E I P T S" in line:
        return f"\x1b[1;36m{line}\x1b[0m"
    if "compaction that keeps the receipts" in line:
        return f"\x1b[2m{line}\x1b[0m"
    if "\\/" in line:
        return f"\x1b[2m{line}\x1b[0m"
    if "* * *" in line:
        return f"\x1b[36m{line}\x1b[0m"
    return line


def print_banner(stream: TextIO | None = None, *, version: str = __version__) -> bool:
    """Print the receipt banner to an interactive TTY and return True."""
    target = sys.stdout if stream is None else stream
    if not _is_interactive(target):
        return False

    lines = [_paint(line, _use_color(target)) for line in banner_lines(version)]
    if _animate(target):
        for line in lines:
            print(line, file=target, flush=True)
            time.sleep(_FRAME_DELAY_SECONDS)
        print(file=target, flush=True)
    else:
        print("\n".join(lines), file=target)
        print(file=target)
    return True
