"""The installer excludes new starts while switching guided runtimes."""

import os
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from queue import Empty, Queue
from threading import Thread

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALLER = """
const [modulePath, root] = process.argv.slice(1);
const cutover = require(modulePath).guidedServiceCutover();
const lines = require("node:readline").createInterface({input: process.stdin});
console.log("prepared");
lines.on("line", async (command) => {
    if (command === "release") {
        cutover.release();
        console.log("released");
    } else {
        await cutover.hold(root);
        console.log("held");
    }
});
"""
HOOK = """
. "$1/scripts/_lib.sh"
claude_smart_admit_guided_service_start "$1" || exit $?
printf 'admitted\\n'
read -r _
"""


@contextmanager
def running(command, environment):
    with subprocess.Popen(
        command,
        env=environment,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        assert process.stdout is not None
        messages = Queue()

        def read_messages():
            for line in process.stdout:
                messages.put(line.strip())
            messages.put("<eof>")

        reader = Thread(target=read_messages, daemon=True)
        reader.start()
        try:
            yield process, messages
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)
            reader.join(timeout=10)


def send(process, command):
    assert process.stdin is not None
    process.stdin.write(command + "\n")
    process.stdin.flush()


def test_installer_waits_for_both_service_starts(tmp_path: Path):
    home = tmp_path.resolve()
    node = shutil.which("node")
    if not node:
        pytest.skip("requires Node")
    bash = (
        os.environ.get("CLAUDE_SMART_TEST_GIT_BASH") if os.name == "nt" else "/bin/bash"
    )
    if not bash:
        pytest.skip("requires native Git Bash")
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "BASH": bash}
    state = home / ".claude-smart/guided-runtimes"
    root = state / "runtime-Probe1/plugin"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    for name in ("_lib.sh", "service-cutover-flock.py", "service-cutover-lock.ps1"):
        shutil.copyfile(REPO_ROOT / "plugin/scripts" / name, scripts / name)
    if os.name != "nt":
        python = root / ".venv/bin/python"
        python.parent.mkdir(parents=True)
        python.symlink_to(sys.executable)
    (root / "guide-prepared-runtime").write_text(root.parent.name)
    (state / "selected").write_text(root.parent.name)
    guide = [node, "-e", INSTALLER, str(REPO_ROOT / "bin/claude-smart.js"), str(root)]
    hook = [bash, "-c", HOOK, "hook", root.as_posix()]

    with running(guide, env) as (controller, guide_messages):
        assert guide_messages.get(timeout=20) == "prepared"
        with (
            running(hook, env) as (backend, backend_messages),
            running(hook, env) as (dashboard, dashboard_messages),
        ):
            assert (
                backend_messages.get(timeout=20)
                == dashboard_messages.get(timeout=20)
                == "admitted"
            )
            send(controller, "hold")
            with pytest.raises(Empty):
                guide_messages.get(timeout=0.25)
            send(backend, "finish")
            assert backend.wait(timeout=8) == 0
            with pytest.raises(Empty):
                guide_messages.get(timeout=0.25)
            send(dashboard, "finish")
            assert dashboard.wait(timeout=8) == 0

        assert guide_messages.get(timeout=20) == "held"
        blocked = subprocess.run(
            hook,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=20,
        )
        assert blocked.returncode == 75, (blocked.stdout, blocked.stderr)
        (state / "selected").write_text("runtime-Next01")
        send(controller, "release")
        assert guide_messages.get(timeout=20) == "released"
        stale = subprocess.run(
            hook,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=20,
        )
        assert stale.returncode == 1 and not stale.stdout
        (state / "selected").write_text(root.parent.name)
        with running(hook, env) as (successor, successor_messages):
            assert successor_messages.get(timeout=20) == "admitted"
            send(successor, "finish")
            assert successor.wait(timeout=8) == 0
