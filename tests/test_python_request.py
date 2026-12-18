"""The installers' uv interpreter request must honor the plugin's requires-python.

A bare ``--python 3.12`` lets uv choose an older system 3.12 (Ubuntu 24.04
ships 3.12.3) and then fail ``requires-python``, instead of downloading a
compatible interpreter. Both installers therefore request a range whose floor
is the project's floor.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _requires_python() -> str:
    with (ROOT / "plugin" / "pyproject.toml").open("rb") as handle:
        return tomllib.load(handle)["project"]["requires-python"]


def _expected_request() -> str:
    floor = re.fullmatch(r">=(3\.12\.\d+)", _requires_python())
    assert floor, f"unexpected requires-python: {_requires_python()!r}"
    return f">={floor.group(1)},<3.13"


def test_node_installer_requests_the_project_python_range() -> None:
    source = (ROOT / "bin" / "claude-smart.js").read_text()
    match = re.search(r'^const PLUGIN_PYTHON_REQUEST = "([^"]+)";$', source, re.M)
    assert match and match.group(1) == _expected_request()
    assert '"--python", "3.12"' not in source


def test_shell_installer_requests_the_project_python_range() -> None:
    lib = (ROOT / "plugin" / "scripts" / "_lib.sh").read_text()
    match = re.search(r"^CLAUDE_SMART_PYTHON_REQUEST='([^']+)'$", lib, re.M)
    assert match and match.group(1) == _expected_request()
    for script in ("_lib.sh", "smart-install.sh"):
        text = (ROOT / "plugin" / "scripts" / script).read_text()
        assert not re.search(r"--python 3\.12\b|python find 3\.12\b", text), script
