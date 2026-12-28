#!/usr/bin/env python3
"""Print the Blood-themed Keep Receipts ASCII artwork.

Uses red terminal accents for borders, spatter, and drips when attached to a
TTY. Use --color never for plain ASCII output.
"""
import argparse
import os
import pathlib
import sys

ART = pathlib.Path(__file__).parent.parent / "art" / "receipts-are-bloody.txt"
RED = "\x1b[31m"
RESET = "\x1b[0m"
FRAME = set("+-|_'\\/=.~*()")


def colorize(text: str) -> str:
    return "".join(
        f"{RED}{char}{RESET}" if char in FRAME else char
        for char in text
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--color",
        choices=["auto", "always", "never"],
        default="auto",
        help="ANSI color mode (default: auto)",
    )
    args = parser.parse_args()
    text = ART.read_text(encoding="ascii")
    use_color = args.color == "always" or (
        args.color == "auto"
        and sys.stdout.isatty()
        and "NO_COLOR" not in os.environ
        and os.environ.get("TERM") != "dumb"
    )
    sys.stdout.write(colorize(text) if use_color else text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
