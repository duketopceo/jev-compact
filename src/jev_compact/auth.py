"""OpenRouter credential discovery without logging or argv exposure."""
from __future__ import annotations

import os
import platform
import shutil
import subprocess

SERVICE = "keep-receipts-openrouter"
ACCOUNT = "keep-receipts"


def _keyring_lookup() -> str | None:
    system = platform.system()
    try:
        if system == "Darwin" and shutil.which("security"):
            proc = subprocess.run(
                ["security", "find-generic-password", "-a", ACCOUNT,
                 "-s", SERVICE, "-w"],
                capture_output=True, text=True, timeout=2,
                stdin=subprocess.DEVNULL,
            )
            return proc.stdout.strip() or None
        if system == "Linux" and shutil.which("secret-tool"):
            proc = subprocess.run(
                ["secret-tool", "lookup", "service", SERVICE,
                 "account", ACCOUNT],
                capture_output=True, text=True, timeout=2,
                stdin=subprocess.DEVNULL,
            )
            return proc.stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        return None
    return None


def openrouter_key() -> str | None:
    """Return an OpenRouter key from env first, then the OS keyring."""
    value = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if value:
        return value
    return _keyring_lookup()


def auth_source() -> str:
    if os.environ.get("OPENROUTER_API_KEY", "").strip():
        return "environment"
    if _keyring_lookup():
        return "os-keyring"
    return "none"
