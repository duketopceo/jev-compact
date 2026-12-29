"""Tests for the interactive Keep Receipts receipt banner."""
from __future__ import annotations

import io
import json
import re
import sys
from pathlib import Path

from jev_compact import __version__
from jev_compact.banner import banner_lines, print_banner
from jev_compact.keep_cli import main

ANSI_TOKEN = re.compile(r"\x1b\[[0-9;]*m")
TITLE = "K E E P   R E C E I P T S"


class FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def _isolate_doctor(monkeypatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("KEEP_RECEIPTS_NO_ANIMATION", "1")
    monkeypatch.delenv("KEEP_RECEIPTS_NO_BANNER", raising=False)
    monkeypatch.delenv("KEEP_RECEIPTS_CONFIG", raising=False)
    monkeypatch.delenv("KEEP_RECEIPTS_STATE_DIR", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    return home


def test_banner_is_plain_ascii_receipt() -> None:
    lines = banner_lines()
    text = "\n".join(lines)
    assert text.isascii()
    assert max(len(line) for line in lines) <= 72
    assert TITLE in text
    assert "compaction that keeps the receipts" in text
    assert f"receipt {__version__}" in text


def test_banner_requires_tty_and_can_be_disabled(monkeypatch) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("KEEP_RECEIPTS_NO_ANIMATION", "1")
    monkeypatch.delenv("KEEP_RECEIPTS_NO_BANNER", raising=False)
    tty = FakeTTY()
    assert print_banner(tty) is True
    assert TITLE in tty.getvalue()

    plain = io.StringIO()
    assert print_banner(plain) is False
    assert plain.getvalue() == ""

    monkeypatch.setenv("KEEP_RECEIPTS_NO_BANNER", "1")
    suppressed = FakeTTY()
    assert print_banner(suppressed) is False
    assert suppressed.getvalue() == ""


def test_banner_animates_only_when_enabled(monkeypatch) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.delenv("KEEP_RECEIPTS_NO_ANIMATION", raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("KEEP_RECEIPTS_NO_BANNER", raising=False)
    calls: list[float] = []
    monkeypatch.setattr("jev_compact.banner.time.sleep", calls.append)
    tty = FakeTTY()
    assert print_banner(tty) is True
    assert len(calls) == len(banner_lines())


def test_banner_color_is_reset_per_line(monkeypatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("KEEP_RECEIPTS_NO_ANIMATION", "1")
    monkeypatch.delenv("KEEP_RECEIPTS_NO_BANNER", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    tty = FakeTTY()
    assert print_banner(tty) is True
    colored = tty.getvalue()
    assert "\x1b[1;36m" in colored
    assert "\x1b[0m" in colored
    assert ANSI_TOKEN.sub("", colored) == "\n".join(banner_lines()) + "\n\n"


def test_bare_cli_prints_banner_then_help_on_tty(monkeypatch) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("KEEP_RECEIPTS_NO_ANIMATION", "1")
    monkeypatch.delenv("KEEP_RECEIPTS_NO_BANNER", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    tty = FakeTTY()
    monkeypatch.setattr(sys, "stdout", tty)
    assert main([]) == 0
    out = tty.getvalue()
    assert out.index(TITLE) < out.index("usage: keep-receipts")
    assert "compact" in out


def test_bare_cli_omits_banner_when_redirected(monkeypatch) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("KEEP_RECEIPTS_NO_ANIMATION", "1")
    monkeypatch.delenv("KEEP_RECEIPTS_NO_BANNER", raising=False)
    plain = io.StringIO()
    monkeypatch.setattr(sys, "stdout", plain)
    assert main([]) == 0
    out = plain.getvalue()
    assert TITLE not in out
    assert "usage: keep-receipts" in out


def test_doctor_prints_banner_on_tty(monkeypatch, tmp_path) -> None:
    _isolate_doctor(monkeypatch, tmp_path)
    tty = FakeTTY()
    monkeypatch.setattr(sys, "stdout", tty)
    store = tmp_path / "state" / "tombstones.db"
    rc = main(["doctor", "--store", str(store)])
    out = tty.getvalue()
    assert TITLE in out
    assert out.index(TITLE) < out.index("\tconfig\t")
    assert rc in (0, 1)


def test_doctor_omits_banner_when_redirected(monkeypatch, tmp_path) -> None:
    _isolate_doctor(monkeypatch, tmp_path)
    plain = io.StringIO()
    monkeypatch.setattr(sys, "stdout", plain)
    store = tmp_path / "state" / "tombstones.db"
    rc = main(["doctor", "--store", str(store)])
    out = plain.getvalue()
    assert TITLE not in out
    assert "\tconfig\t" in out
    assert rc in (0, 1)


def test_doctor_json_suppresses_banner_on_tty(monkeypatch, tmp_path) -> None:
    _isolate_doctor(monkeypatch, tmp_path)
    tty = FakeTTY()
    monkeypatch.setattr(sys, "stdout", tty)
    store = tmp_path / "state" / "tombstones.db"
    rc = main(["doctor", "--json", "--store", str(store)])
    out = tty.getvalue()
    assert TITLE not in out
    payload = json.loads(out)
    assert payload["ok"] == (rc == 0)
    assert isinstance(payload["checks"], list)
