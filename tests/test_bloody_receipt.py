"""Tests for the Blood-themed ASCII receipt artwork and printer."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ART = REPO / "blood" / "art" / "receipts-are-bloody.txt"
PRINTER = REPO / "blood" / "tools" / "bloody_receipt.py"
ANSI_RED = "\x1b[31m"
ANSI_RESET = "\x1b[0m"


def test_receipt_art_is_plain_ascii_and_terminal_sized():
    text = ART.read_text(encoding="ascii")
    assert text.isascii()
    assert max(len(line) for line in text.splitlines()) <= 72
    for phrase in (
        "KEEP RECEIPTS",
        "BLOOD CORE",
        "SAMPLE",
        "TOMBSTONED",
        "RESTORABLE",
    ):
        assert phrase in text


def test_printer_plain_and_forced_color_output():
    art = ART.read_text(encoding="ascii")
    plain = subprocess.run(
        [sys.executable, str(PRINTER), "--color", "never"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert plain.returncode == 0
    assert plain.stdout == art

    colored = subprocess.run(
        [sys.executable, str(PRINTER), "--color", "always"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert colored.returncode == 0
    assert ANSI_RED in colored.stdout
    assert ANSI_RESET in colored.stdout
    stripped = re.sub(r"\x1b\[[0-9;]*m", "", colored.stdout)
    assert stripped == art
