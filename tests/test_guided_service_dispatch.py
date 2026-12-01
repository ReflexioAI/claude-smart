"""Guided service hooks use the account's selected runtime."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PRIVATE_PROBE = (
    b'. "$(dirname "$0")/_lib.sh"\n'
    b"claude_smart_prepend_node_bins\n"
    b"command -v claude-smart-private-node-probe >/dev/null || exit 42\n"
)


def seed_private_bin(home: Path) -> None:
    """Provide a command that only the installer-owned Node path can expose."""
    private_bin = home / ".claude-smart/node/current"
    private_bin.mkdir(parents=True, exist_ok=True)
    probe = private_bin / "claude-smart-private-node-probe"
    probe.touch()
    probe.chmod(0o755)


@pytest.mark.parametrize("service", ["backend", "dashboard"])
@pytest.mark.parametrize("host", ["claude", "codex"])
def test_cached_guided_service_hook_dispatches_to_selected_runtime(
    tmp_path: Path, host: str, service: str
) -> None:
    script = f"{service}-service.sh"
    state = tmp_path / ".claude-smart" / "guided-runtimes"
    roots = [state / f"runtime-{label}001" / "plugin" for label in ("old", "new")]
    seed_private_bin(tmp_path)
    for root in roots:
        scripts = root / "scripts"
        scripts.mkdir(parents=True)
        (root / "pyproject.toml").touch()
        for name in (
            "codex-hook.js",
            "guided-command.sh",
            "_lib.sh",
            "guided-service-state.sh",
        ):
            shutil.copy2(REPO_ROOT / "plugin/scripts" / name, scripts / name)
        (scripts / script).write_bytes(
            PRIVATE_PROBE
            + b'printf "%s\\n" "$(basename "$(dirname "$CLAUDE_PLUGIN_ROOT")")" >> "$HOME/calls"\n'
            b'node -p \'require("node:os").homedir()\' >> "$HOME/native-home"\n'
            b"printf '{\"continue\":true}\\n'\n"
        )
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "CODEX_HOME": str(tmp_path / ".codex"),
    }
    old, new = roots
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for the guided registration and Codex hook")
    caller_home = tmp_path / "unrelated home"
    caller_home.mkdir()
    if host == "claude":
        rendered = subprocess.check_output(
            [
                node,
                "-e",
                (
                    "const [bin, hooks, root] = process.argv.slice(1); "
                    "process.stdout.write(require(bin).renderSharedClaudeHooks(hooks, root, false));"
                ),
                str(REPO_ROOT / "bin/claude-smart.js"),
                str(REPO_ROOT / "plugin/hooks/hooks.json"),
                str(old),
            ],
            env=env,
            timeout=15,
        )
        manifest = json.loads(rendered)
        (hook,) = (
            hook["command"]
            for group in manifest["hooks"]["SessionStart"]
            for hook in group["hooks"]
            if hook["command"].endswith(f"{script} start")
        )
        env["HOME"] = str(caller_home)
        env["USERPROFILE"] = str(caller_home)
        bash = os.environ.get("CLAUDE_SMART_TEST_GIT_BASH") or "bash"
        command = [bash, "-c", hook]
    else:
        if os.name == "nt":
            env["HOME"] = str(caller_home)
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

    # An interrupted first setup has no predecessor to drain.
    shutdown.write_text(json.dumps({"id": new.parent.name, "root": None}))
    run()
    shutdown.write_text(json.dumps({"id": new.parent.name, "root": str(old)}))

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
    assert not (caller_home / "calls").exists()
    assert [
        Path(home).resolve()
        for home in (tmp_path / "native-home").read_text().splitlines()
    ] == [tmp_path.resolve()] * 4
    assert (tmp_path / "calls").read_text().splitlines() == [
        new.parent.name,
        new.parent.name,
        new.parent.name,
        old.parent.name,
    ]


@pytest.mark.skipif(
    os.name != "nt", reason="Windows distinguishes HOME and USERPROFILE"
)
@pytest.mark.parametrize(
    ("guided", "action", "legacy_home_available"),
    [
        (True, "start", True),
        (False, "start", True),
        (True, "stop", True),
        (True, "stop", False),
        (False, "stop", True),
    ],
)
def test_installer_service_home_matches_its_runtime(
    tmp_path: Path, guided: bool, action: str, legacy_home_available: bool
) -> None:
    node = shutil.which("node")
    git_bash = os.environ.get("CLAUDE_SMART_TEST_GIT_BASH")
    if not node or not git_bash:
        pytest.skip("requires native Node and Git Bash paths")
    account = tmp_path.resolve() / "account"
    caller = tmp_path.resolve() / "caller"
    if legacy_home_available:
        caller.mkdir()
    else:
        caller.touch()
    if guided:
        root = account / ".claude-smart/guided-runtimes/runtime-Old001/plugin"
        python = root / ".venv/Scripts/python.exe"
        python.parent.mkdir(parents=True)
        python.touch()
    else:
        root = account / "standalone/plugin"
    launcher = root / "scripts/backend-service.sh"
    launcher.parent.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "plugin/scripts/_lib.sh", launcher.parent / "_lib.sh")
    actual, other = (account, caller) if guided else (caller, account)
    seed_private_bin(actual)
    if guided and action == "stop" and legacy_home_available:
        seed_private_bin(caller)
        (caller / ".claude-smart/backend.previous.pid").write_text("12345\n")
    launcher.write_bytes(
        PRIVATE_PROBE + b'printf "%s\\n" "$1" > "$HOME/service-called"\n'
    )
    result = subprocess.run(
        [
            node,
            "-e",
            (
                "const [bin, root, action] = process.argv.slice(1); "
                'if (!require(bin).runPluginService(root, "backend-service.sh", action)) '
                "process.exitCode = 1;"
            ),
            str(REPO_ROOT / "bin/claude-smart.js"),
            str(root),
            action,
        ],
        env={
            **os.environ,
            "HOME": str(caller),
            "USERPROFILE": str(account),
            "BASH": git_bash,
        },
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert (actual / "service-called").read_text().strip() == action
    if guided and action == "stop" and legacy_home_available:
        assert (other / "service-called").read_text().strip() == action
    else:
        assert not (other / "service-called").exists()
