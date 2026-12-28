from __future__ import annotations

import re
from pathlib import Path

RETIRED_RUNNER_LABELS = ("macos-13", "macos-14", "ubuntu-20.04", "windows-2019")
WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def _retired_labels_in(text: str) -> list[str]:
    found: list[str] = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0]
        for label in RETIRED_RUNNER_LABELS:
            pattern = rf"(?<![A-Za-z0-9_.-]){re.escape(label)}(?![A-Za-z0-9_.-])"
            if re.search(pattern, line):
                found.append(f"{lineno}: {label}")
    return found


def test_workflows_do_not_use_retired_runner_labels() -> None:
    findings: list[str] = []
    workflows = sorted(WORKFLOWS.glob("*.yml"))
    assert workflows, "expected GitHub workflow files"
    for path in workflows:
        for finding in _retired_labels_in(path.read_text()):
            findings.append(f"{path.name}:{finding}")
    assert not findings, "retired GitHub runner labels found:\n" + "\n".join(findings)


def test_release_builds_macos_arm64_on_supported_runner() -> None:
    release = (WORKFLOWS / "release.yml").read_text()
    assert re.search(r"arch:\s*arm64,\s*runner:\s*macos-15\b", release)
