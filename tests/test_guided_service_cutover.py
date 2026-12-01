"""The installer excludes new starts while switching guided runtimes."""

import json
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
        await cutover.release();
        console.log("released");
    } else {
        await cutover.hold(root);
        console.log("held");
    }
});
"""
HOOK = """
. "$1/scripts/_lib.sh"
claude_smart_admit_service_start "$1" "$2" || exit $?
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


@pytest.mark.parametrize("guided_hooks", (True, False))
def test_installer_waits_for_both_service_starts(tmp_path: Path, guided_hooks: bool):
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
    for name in (
        "_lib.sh",
        "service-cutover-flock.py",
        "service-cutover-lock.ps1",
        "guided-service-state.sh",
    ):
        shutil.copyfile(REPO_ROOT / "plugin/scripts" / name, scripts / name)
    if os.name != "nt":
        python = root / ".venv/bin/python"
        python.parent.mkdir(parents=True)
        python.symlink_to(sys.executable)
        tool_dir = home / "tool-dir"
        tool_dir.mkdir()
        flock = tool_dir / "flock"
        flock.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$*" > "$HOME/flock-args"\n'
            'printf "%s\\n" "flock: unrecognized -E" >&2\nexit 2\n'
        )
        flock.chmod(0o755)
        env["PATH"] = str(tool_dir) + os.pathsep + env["PATH"]
    (root / "guide-prepared-runtime").write_text(root.parent.name)
    if guided_hooks:
        (root / "guide-service-cutover").write_text(root.parent.name)
        (state / "selected").write_text(root.parent.name)
    guide = [
        node,
        "-e",
        INSTALLER,
        str(REPO_ROOT / "bin/claude-smart.js"),
        str(root.parent / "missing-python"),
    ]
    hook = [bash, "-c", HOOK, "hook", root.as_posix(), "backend"]
    dashboard_hook = [*hook[:-1], "dashboard"]

    with running(guide, env) as (controller, guide_messages):
        assert guide_messages.get(timeout=20) == "prepared"
        with (
            running(hook, env) as (backend, backend_messages),
            running(dashboard_hook, env) as (dashboard, dashboard_messages),
        ):
            assert (
                backend_messages.get(timeout=20)
                == dashboard_messages.get(timeout=20)
                == "admitted"
            )
            duplicate = subprocess.run(
                hook,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=False,
                timeout=20,
            )
            assert duplicate.returncode == 75 and not duplicate.stdout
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
        if os.name != "nt":
            assert "-E" in (home / "flock-args").read_text()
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
        if not guided_hooks:
            resumed = subprocess.run(
                hook,
                env=env,
                input=b"finish\n",
                capture_output=True,
                timeout=20,
            )
            assert (resumed.returncode, resumed.stdout) == (0, b"admitted\n")
            return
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
        (state / "pending-shutdown.json").write_text(
            json.dumps({"id": root.parent.name, "root": str(root.parent / "prior")})
        )
        pending = subprocess.run(
            hook,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=20,
        )
        assert pending.returncode == 1 and not pending.stdout
        (state / "pending-startup").write_text(root.parent.name)
        with running(hook, env) as (successor, successor_messages):
            assert successor_messages.get(timeout=20) == "admitted"
            send(successor, "finish")
            assert successor.wait(timeout=8) == 0


@pytest.mark.parametrize("service", ("backend", "dashboard"))
def test_cutover_drains_cached_legacy_launcher(tmp_path: Path, service: str) -> None:
    node = shutil.which("node")
    bash = (
        os.environ.get("CLAUDE_SMART_TEST_GIT_BASH") if os.name == "nt" else "/bin/bash"
    )
    if not node or not bash or (os.name != "nt" and not shutil.which("lsof")):
        pytest.skip("requires native service launch and drain tools")
    home = tmp_path.resolve()
    state = home / ".claude-smart/guided-runtimes"
    prior = state / "runtime-Old001/plugin"
    successor = state / "runtime-New001/plugin"
    name = f"{service}-service.sh"
    for root in (prior, successor):
        (root / "scripts").mkdir(parents=True)
        (root / "guide-prepared-runtime").write_text(root.parent.name)
    (successor / "guide-service-cutover").write_text(successor.parent.name)
    selection = state / "selected"
    selection.write_text(prior.parent.name)
    legacy = prior / "scripts" / name
    old_body = (
        b'if [[ "$1" == status ]]; then printf "legacy-status\\n"; exit 0; fi\n'
        b'if [[ "$1" == stop ]]; then : > "$HOME/stopped"; exit 0; fi\n'
        b'printf "legacy-open\\n"\n'
        b'while [[ ! -f "$HOME/finish-start" ]]; do sleep .05; done\n'
        b'printf "legacy-done\\n"\n'
    )
    legacy.write_bytes(old_body)
    legacy.chmod(0o755)
    (successor / "scripts" / name).write_bytes(b'printf "successor\\n"\n')
    hook = [bash, legacy.as_posix(), "start"]
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "BASH": bash}
    if os.name != "nt":
        lsof = shutil.which("lsof")
        inspect_bin = home / "inspect-bin"
        inspect_bin.mkdir()
        inspect = inspect_bin / "lsof"
        inspect.write_text(
            '#!/bin/sh\n[ ! -f "$HOME/disable-drain-tool" ] || exit 9\n'
            f'exec "{lsof}" "$@"\n'
        )
        inspect.chmod(0o755)
        env["PATH"] = str(inspect_bin) + os.pathsep + env["PATH"]
    guide = [
        node,
        "-e",
        INSTALLER,
        str(REPO_ROOT / "bin/claude-smart.js"),
        str(successor),
    ]
    with running(hook, env) as (cached, cached_messages):
        assert cached_messages.get(timeout=20) == "legacy-open"
        with running(guide, env) as (controller, guide_messages):
            assert guide_messages.get(timeout=20) == "prepared"
            send(controller, "hold")
            with pytest.raises(Empty):
                guide_messages.get(timeout=0.5)
            (home / "finish-start").touch()
            assert cached_messages.get(timeout=20) == "legacy-done"
            assert cached.wait(timeout=10) == 0
            assert guide_messages.get(timeout=20) == "held"
            archived = legacy.parent / f".{name}.pre-cutover"
            assert archived.read_bytes() == old_body
            assert os.access(legacy, os.X_OK)
            assert subprocess.check_output(hook, env=env, timeout=20).splitlines() == [
                b'{"continue":true}'
            ]
            selection.write_text(successor.parent.name)
            (state / "pending-shutdown.json").write_text(
                json.dumps({"id": successor.parent.name, "root": str(prior)})
            )
            send(controller, "release")
            assert guide_messages.get(timeout=20) == "released"
            assert subprocess.check_output(hook, env=env, timeout=20).splitlines() == [
                b'{"continue":true}'
            ]
            (state / "pending-startup").write_text(successor.parent.name)
            assert subprocess.check_output(hook, env=env, timeout=20).splitlines() == [
                b"successor"
            ]
            # A retained status command keeps its root. After rollback the
            # retained start command also routes to the frozen implementation.
            status = [bash, legacy.as_posix(), "status"]
            assert subprocess.check_output(
                status, env=env, timeout=20
            ).splitlines() == [b"legacy-status"]
            previous_home = home / "previous shell home"
            previous_home.mkdir()
            stop_env = {**env, "HOME": str(previous_home)}
            stop = [bash, legacy.as_posix(), "stop"]
            subprocess.run(
                [*stop, "--inherited-home"], env=stop_env, check=True, timeout=20
            )
            assert (previous_home / "stopped").is_file()
            assert not (home / "stopped").exists()
            subprocess.run(stop, env=stop_env, check=True, timeout=20)
            assert (home / "stopped").is_file()
            selection.write_text(prior.parent.name)
            assert subprocess.check_output(hook, env=env, timeout=20).splitlines() == [
                b"legacy-open",
                b"legacy-done",
            ]
            # The previous bridge owns only the shared account gate. The
            # new installer must keep honoring it even without a role lease.
            (home / "finish-start").unlink()
            with running(hook, env) as (previous, previous_messages):
                assert previous_messages.get(timeout=20) == "legacy-open"
                send(controller, "hold")
                with pytest.raises(Empty):
                    guide_messages.get(timeout=0.5)
                (home / "finish-start").touch()
                assert previous_messages.get(timeout=20) == "legacy-done"
                assert previous.wait(timeout=10) == 0
                assert guide_messages.get(timeout=20) == "held"
                send(controller, "release")
                assert guide_messages.get(timeout=20) == "released"
            # Updating the managed implementation leaves the cached entrypoint
            # and its original drain receipt intact.
            cached_entry = legacy.read_bytes()
            implementation = state / "legacy-bridge/launch.sh"
            implementation.write_bytes(b"# Existing lease-aware implementation\n")
            (home / "disable-drain-tool").touch()
            send(controller, "hold")
            assert guide_messages.get(timeout=20) == "held"
            assert (
                implementation.read_bytes()
                == (REPO_ROOT / "plugin/scripts/guided-legacy-service.sh").read_bytes()
            )
            assert legacy.read_bytes() == cached_entry
            send(controller, "release")
            assert guide_messages.get(timeout=20) == "released"


@pytest.mark.parametrize("service", ("backend", "dashboard"))
def test_retained_guided_service_uses_account_and_selected_runtime(
    tmp_path: Path, service: str
) -> None:
    node = shutil.which("node")
    bash = (
        os.environ.get("CLAUDE_SMART_TEST_GIT_BASH") if os.name == "nt" else "/bin/bash"
    )
    if not node or not bash:
        pytest.skip("requires Node and native Bash")
    account = tmp_path.resolve() / "account"
    caller = tmp_path.resolve() / "caller"
    caller.mkdir()
    state = account / ".claude-smart/guided-runtimes"
    old = state / "runtime-Old001/plugin"
    current = state / "runtime-New001/plugin"
    launcher = f"{service}-service.sh"
    for root in (old, current):
        scripts = root / "scripts"
        scripts.mkdir(parents=True)
        for name in (
            "_lib.sh",
            "guided-command.sh",
            "guided-service-state.sh",
            "service-cutover-flock.py",
            "service-cutover-lock.ps1",
        ):
            shutil.copyfile(REPO_ROOT / "plugin/scripts" / name, scripts / name)
        (root / "guide-prepared-runtime").write_text(root.parent.name)
        (root / "guide-service-cutover").write_text(root.parent.name)
        (root / "guide-service-account-home").write_text(str(account))
        if os.name != "nt":
            python = root / ".venv/bin/python"
            python.parent.mkdir(parents=True)
            python.symlink_to(sys.executable)
    shutil.copyfile(REPO_ROOT / "plugin/scripts" / launcher, old / "scripts" / launcher)
    (current / "scripts" / launcher).write_bytes(
        b'root="$(cd "$(dirname "$0")/.." && pwd -P)"\n'
        b'. "$root/scripts/_lib.sh"\n'
        b'service="${0##*/}"; service="${service%-service.sh}"\n'
        b'if claude_smart_admit_service_start "$root" "$service"; then\n'
        b'    basename "$(dirname "$root")" > "$HOME/service-generation"\n'
        b'    node -p \'require("node:os").homedir()\' > "$HOME/service-native-home"\n'
        b"fi\n"
        b"printf '{\"continue\":true}\\n'\n"
    )
    (state / "selected").write_text(current.parent.name)
    env = {
        **os.environ,
        "HOME": str(caller),
        "USERPROFILE": str(caller),
        "BASH": bash,
        "REFLEXIO_URL": "https://unused.invalid/",
    }
    hook = [bash, (old / "scripts" / launcher).as_posix(), "start"]
    guide = [
        node,
        "-e",
        INSTALLER,
        str(REPO_ROOT / "bin/claude-smart.js"),
        str(current),
    ]
    with running(guide, {**env, "HOME": str(account), "USERPROFILE": str(account)}) as (
        controller,
        messages,
    ):
        assert messages.get(timeout=20) == "prepared"
        send(controller, "hold")
        assert messages.get(timeout=20) == "held"
        assert subprocess.check_output(hook, env=env, timeout=20).splitlines() == [
            b'{"continue":true}'
        ]
        assert not (account / "service-generation").exists()
        send(controller, "release")
        assert messages.get(timeout=20) == "released"
        assert subprocess.check_output(hook, env=env, timeout=20).splitlines() == [
            b'{"continue":true}'
        ]
    assert (account / "service-generation").read_text().strip() == current.parent.name
    assert (
        Path((account / "service-native-home").read_text().strip()).resolve() == account
    )
    assert not (caller / "service-generation").exists()


def test_cutover_waits_for_older_standalone_and_excludes_late_starts(tmp_path: Path):
    bash = (
        os.environ.get("CLAUDE_SMART_TEST_GIT_BASH") if os.name == "nt" else "/bin/bash"
    )
    node = shutil.which("node")
    if not bash or not node:
        pytest.skip("requires native Bash and Node")
    home = tmp_path.resolve()
    state = home / ".claude-smart"
    (state / "guided-runtimes").mkdir(parents=True)
    marketplace = home / "previous standalone with spaces"
    marketplace.mkdir()
    script = marketplace / "backend-service.sh"
    script.write_text(
        r"""
set -eu
lock="$HOME/.claude-smart/backend.start.lock"
mkdir "$lock" 2>/dev/null || exit 75
trap 'rm "$lock/pid"; rmdir "$lock"' EXIT
printf '%s\n' "$$" > "$lock/pid"
printf 'legacy-held\n'
read -r _
"""
    )
    legacy_home = home
    if os.name == "nt":
        legacy_home = home / "inherited Git Bash home"
        (legacy_home / ".claude-smart").mkdir(parents=True)
    legacy_state = legacy_home / ".claude-smart"
    env = {
        **os.environ,
        "HOME": str(legacy_home),
        "USERPROFILE": str(home),
        "BASH": bash,
    }
    old = [bash, script.as_posix(), "start"]
    guide = [
        node,
        "-e",
        INSTALLER,
        str(REPO_ROOT / "bin/claude-smart.js"),
        str(marketplace),
    ]
    with running(guide, env) as (controller, guide_messages):
        assert guide_messages.get(timeout=20) == "prepared"
        with running(old, env) as (older, old_messages):
            assert old_messages.get(timeout=20) == "legacy-held"
            send(controller, "hold")
            with pytest.raises(Empty):
                guide_messages.get(timeout=0.5)
            send(older, "finish")
            assert older.wait(timeout=8) == 0
        assert guide_messages.get(timeout=30) == "held"
        for directory in {state, legacy_state}:
            assert (directory / "backend.start.lock/pid").read_text().strip().isdigit()
            assert (
                (directory / "dashboard.start.lock/pid").read_text().strip().isdigit()
            )
        current = subprocess.run(
            [
                bash,
                "-c",
                '. "$1/scripts/_lib.sh"; claude_smart_admit_service_start "$1" backend',
                "current",
                (REPO_ROOT / "plugin").as_posix(),
            ],
            env=env,
            capture_output=True,
            timeout=15,
        )
        assert current.returncode == 75, current
        late = subprocess.run(
            old, env=env, input=b"finish\n", capture_output=True, timeout=10
        )
        assert late.returncode == 75 and not late.stdout
        send(controller, "release")
        assert guide_messages.get(timeout=15) == "released"
        assert not (legacy_state / "backend.start.lock").exists()
        resumed = subprocess.run(
            old, env=env, input=b"finish\n", capture_output=True, timeout=10
        )
        assert resumed.returncode == 0 and resumed.stdout.splitlines() == [
            b"legacy-held"
        ]
