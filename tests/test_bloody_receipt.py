"""Tests for the animated Blood-themed ASCII receipt artwork and printer."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ART = REPO / "blood" / "art" / "receipts-are-bloody.txt"
PRINTER = REPO / "blood" / "tools" / "bloody_receipt.py"
ANSI_TOKEN = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def test_receipt_art_is_plain_ascii_and_terminal_sized() -> None:
    text = ART.read_text(encoding="ascii")
    assert text.isascii()
    assert max(len(line) for line in text.splitlines()) <= 72
    for phrase in (
        "KEEP RECEIPTS",
        "BLOOD CORE",
        "OFFLINE",
        "SPANS IN",
        "611",
        "TOMBSTONED",
        "RESTORABLE",
    ):
        assert phrase in text


def test_printer_plain_and_forced_color_output() -> None:
    art = ART.read_text(encoding="ascii")
    plain = subprocess.run(
        [sys.executable, str(PRINTER), "--once", "--color", "never"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert plain.returncode == 0
    assert plain.stdout == art

    colored = subprocess.run(
        [sys.executable, str(PRINTER), "--once", "--color", "always"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert colored.returncode == 0
    assert "\x1b[38;" in colored.stdout
    assert "\x1b[0m" in colored.stdout
    assert ANSI_TOKEN.sub("", colored.stdout) == art


def test_printer_animation_emits_multiple_frames() -> None:
    animated = subprocess.run(
        [
            sys.executable,
            str(PRINTER),
            "--frames",
            "3",
            "--fps",
            "20",
            "--color",
            "never",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert animated.returncode == 0
    assert animated.stdout.count("\x1b[H") == 3
    stripped = ANSI_TOKEN.sub("", animated.stdout)
    assert "+" in stripped
