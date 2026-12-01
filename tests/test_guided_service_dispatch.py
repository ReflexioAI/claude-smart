"""Guided service hooks use the account's selected runtime."""

import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("service", ["backend", "dashboard"])
@pytest.mark.parametrize("host", ["claude", "codex"])
def test_cached_guided_service_hook_dispatches_to_selected_runtime(
    tmp_path: Path, host: str, service: str
) -> None:
    script = f"{service}-service.sh"
    state = tmp_path / ".claude-smart" / "guided-runtimes"
    roots = [state / f"runtime-{label}001" / "plugin" for label in ("old", "new")]
    for root in roots:
        scripts = root / "scripts"
        scripts.mkdir(parents=True)
        (root / "pyproject.toml").touch()
        for name in ("codex-hook.js", "guided-command.sh"):
            shutil.copy2(REPO_ROOT / "plugin/scripts" / name, scripts / name)
        (scripts / script).write_bytes(
            b'printf "%s\\n" "$(basename "$(dirname "$CLAUDE_PLUGIN_ROOT")")" >> "$HOME/calls"\n'
            b"printf '{\"continue\":true}\\n'\n"
        )
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "CODEX_HOME": str(tmp_path / ".codex"),
    }
    old, new = roots
    if host == "claude":
        bash = os.environ.get("CLAUDE_SMART_TEST_GIT_BASH") or "bash"
        command = [
            bash,
            (old / "scripts/guided-command.sh").as_posix(),
            script,
            "start",
        ]
    else:
        node = shutil.which("node")
        if not node:
            pytest.skip("node is required for the Codex hook")
        command = [
            node,
            str(old / "scripts/codex-hook.js"),
            service,
            "--guided-service",
            "--runtime-root",
            str(old),
        ]

    def run() -> None:
        result = subprocess.run(
            command,
            cwd=tmp_path,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["continue"] is True

    selection = state / "selected"
    shutdown = state / "pending-shutdown.json"
    startup = state / "pending-startup"
    selection.write_text(new.parent.name)
    shutdown.write_text(json.dumps({"id": new.parent.name}))
    run()
    assert not (tmp_path / "calls").exists()

    # A selected runtime may retry startup after the predecessor was stopped.
    startup.write_text(new.parent.name)
    run()
    shutdown.unlink()
    run()
    startup.unlink()

    # A failed registration for an unselected candidate does not hold the predecessor.
    selection.write_text(old.parent.name)
    shutdown.write_text(json.dumps({"id": new.parent.name}))
    run()
    shutdown.unlink()
    selection.write_text("invalid")
    run()
    selection.unlink()
    run()
    assert (tmp_path / "calls").read_text().splitlines() == [
        new.parent.name,
        new.parent.name,
        old.parent.name,
    ]
