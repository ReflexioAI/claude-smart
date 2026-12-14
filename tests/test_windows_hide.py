"""Runs the Node source scan that keeps Windows console windows hidden (#348)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from tests.test_install_scripts import node_bin

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_child_process_launches_hide_windows_consoles() -> None:
    result = subprocess.run(
        [node_bin(), "--test", "tests/windows-hide.test.js"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
