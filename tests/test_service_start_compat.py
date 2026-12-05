"""Exercise legacy PID publication failure boundaries."""

import os
import shlex
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "plugin"


@pytest.mark.parametrize("race", ("late-starter", "same-pid", "late-write"))
def test_publication_checks_earlier_starters_and_record_identity(tmp_path, race):
    bash = (
        os.environ.get("CLAUDE_SMART_TEST_GIT_BASH") if os.name == "nt" else "/bin/bash"
    )
    if not bash:
        pytest.skip("requires native Git Bash")
    record = tmp_path / "backend.start.lock"
    staging = tmp_path / "scratch"
    staging.mkdir()
    if race == "late-write":
        record.mkdir()
        previous_inode = record.stat().st_ino
    result = subprocess.run(
        [
            bash,
            "-c",
            r"""
. "$1/scripts/service-start-compat.sh"
root="$1"; record="$2"; staging="$3"; race="$4"; observations=0
claude_smart_start_observation_clear() {
    observations=$((observations + 1))
    if [ "$race" = late-starter ] && [ "$observations" -ge 2 ]; then return 75; fi
    [ "$observations" -eq 2 ] || return 0
    case "$race" in
        same-pid)
            command mv "$record" "$record.replaced"
            mkdir "$record"
            printf '%s\n' "$$" > "$record/pid"
            ;;
    esac
}
mv() {
    if [[ "$race" == late-write && "$1" == "$record" ]]; then
        printf '%s\n' "$$" > "$record/pid"
    fi
    command mv "$@"
}
claude_smart_publish_start_record backend "$root" "$record" "$staging"
""",
            "race",
            ROOT.as_posix(),
            tmp_path.joinpath(record.name).as_posix(),
            staging.as_posix(),
            race,
        ],
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 75, result
    assert (record / "pid").read_text().strip().isdigit()
    if race == "same-pid":
        assert (
            record.stat().st_ino != record.with_suffix(".lock.replaced").stat().st_ino
        )
    if race == "late-write":
        assert record.stat().st_ino == previous_inode


@pytest.mark.parametrize("role", ("backend", "dashboard"))
def test_live_legacy_gap_blocks_then_recovers_immediately(tmp_path, role):
    bash = (
        os.environ.get("CLAUDE_SMART_TEST_GIT_BASH") if os.name == "nt" else "/bin/bash"
    )
    if not bash:
        pytest.skip("requires the native Git Bash executable")
    root = ROOT
    state = tmp_path / ".claude-smart"
    state.mkdir()
    record = state / f"{role}.start.lock"
    marketplace = tmp_path / "custom marketplace with spaces"
    marketplace.mkdir()
    launch = marketplace / f"{role}-service.sh"
    launch.write_text(
        'mkdir "$HOME/.claude-smart/$1.start.lock" || exit\n'
        ': > "$HOME/hit-gap"\n'
        "read -r _\n"
    )
    env = {
        **os.environ,
        "HOME": str(tmp_path.resolve()),
        "USERPROFILE": str(tmp_path.resolve()),
    }
    current = [
        bash,
        "--noprofile",
        "--norc",
        "-c",
        (
            '. "$1/scripts/_lib.sh"; '
            'claude_smart_admit_service_start "$1" "$2" && '
            'claude_smart_service_lock "$2" "$1" || exit $?; '
            'printf "%s\\n" "$$"'
        ),
        "current-starter",
        root.as_posix(),
        role,
    ]
    old = subprocess.Popen(
        [bash, "--noprofile", "--norc", f"./{launch.name}", role],
        cwd=marketplace,
        env=env,
        stdin=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 10
        while not (tmp_path / "hit-gap").exists():
            assert old.poll() is None and time.monotonic() < deadline
            time.sleep(0.03)
        rejected = subprocess.run(current, env=env, capture_output=True, timeout=25)
        assert rejected.returncode == 75 and not rejected.stdout, rejected
        assert record.is_dir() and not list(record.iterdir())
    finally:
        old.kill()
        old.wait(timeout=10)
        if old.stdin:
            old.stdin.close()
    recovered = subprocess.run(current, env=env, capture_output=True, timeout=25)
    assert recovered.returncode == 0, recovered
    assert recovered.stdout.strip().isdigit()
    assert (record / "pid").read_text().strip() == recovered.stdout.decode().strip()


@pytest.mark.skipif(os.name == "nt", reason="uses a deliberately reduced POSIX PATH")
@pytest.mark.parametrize(
    ("scenario", "broken_python"),
    [
        ("backend-repair", False),
        ("backend-repair", True),
        ("dashboard-repair", False),
        ("dashboard-node", False),
        ("dashboard-parallel", False),
    ],
)
def test_launcher_keeps_cold_start_available_without_python(
    tmp_path, scenario, broken_python
):
    if not (shutil.which("flock") or shutil.which("perl")):
        pytest.skip("requires a native lease utility without Python")
    role = scenario.split("-")[0]
    home = tmp_path / "home"
    home.mkdir()
    runtime = tmp_path / "runtime"
    scripts = runtime / "scripts"
    scripts.mkdir(parents=True)
    if broken_python:
        if not shutil.which("perl"):
            pytest.skip("requires Perl for the broken-interpreter fallback")
        python = runtime / ".venv/bin/python"
        python.parent.mkdir(parents=True)
        python.write_text("#!/bin/bash\nexit 126\n")
        python.chmod(0o755)
    dashboard = runtime / "dashboard"
    dashboard.mkdir()
    for script in ("_lib.sh", "service-start-compat.sh", f"{role}-service.sh"):
        shutil.copyfile(ROOT / "scripts" / script, scripts / script)
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in (
        "bash",
        "uname",
        "perl",
        "flock",
        "dirname",
        "basename",
        "mkdir",
        "cat",
        "grep",
        "sed",
        "cksum",
        "head",
        "tail",
        "stat",
        "awk",
        "wc",
        "tr",
        "cut",
        "date",
        "ps",
        "rm",
        "mv",
        "rmdir",
        "sleep",
        "nohup",
        "env",
        "mktemp",
    ):
        executable = shutil.which(name)
        if executable and not (broken_python and name == "flock"):
            (tools / name).symlink_to(executable)
    curl = tools / "curl"
    curl.write_text(
        "#!/bin/bash\n"
        'if [[ "$1" == -sfI && -f "$HOME/next-started" ]]; then\n'
        "  printf 'X-Claude-Smart-Dashboard: 1\\n'\n"
        "else\n"
        "  exit 7\n"
        "fi\n"
    )
    curl.chmod(0o755)
    repair = scripts / "smart-install.sh"
    # End the fake installer before any asynchronous dashboard continuation.
    repair.write_text('#!/bin/bash\n: > "$HOME/repair-started"\nexit 1\n')
    repair.chmod(0o755)
    marker = home / "repair-started"
    if scenario in {"dashboard-node", "dashboard-parallel"}:
        node = shutil.which("node")
        if not node:
            pytest.skip("requires Node")
        (tools / "node").symlink_to(node)
        npm = tools / "npm"
        npm.write_text("#!/bin/bash\nexit 0\n")
        npm.chmod(0o755)
        (dashboard / ".next").mkdir()
        next_bin = dashboard / "node_modules/.bin/next"
        next_bin.parent.mkdir(parents=True)
        next_bin.write_text(
            "#!/usr/bin/env node\n"
            "require('node:fs').writeFileSync(process.env.HOME + '/next-started', '');\n"
        )
        next_bin.chmod(0o755)
        marker = home / "next-started"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = str(probe.getsockname()[1])
    command = ["/bin/bash", str(scripts / f"{role}-service.sh"), "start"]
    env = {
        "PATH": str(tools),
        "HOME": str(home),
        "BACKEND_PORT": port,
        "DASHBOARD_PORT": port,
    }
    if scenario == "dashboard-parallel":
        # Hold the losing launcher before it exits, so the lease winner's
        # first real process observation necessarily sees that duplicate.
        library = scripts / "_lib.sh"
        library.write_text(
            library.read_text()
            + r"""
if [ "\${TEST_PEER:-}" = 1 ]; then
    trap ': > "$HOME/peer-lost"; while [ ! -f "$HOME/permit-exit" ]; do sleep .03; done' EXIT
fi
""".replace(r"\$", "$")
        )
        compatibility = scripts / "service-start-compat.sh"
        body = compatibility.read_text().replace(
            "claude_smart_start_observation_clear() {", "observe_native() {", 1
        )
        compatibility.write_text(
            body
            + r"""
claude_smart_start_observation_clear() {
    if [ ! -f "$HOME/permit-exit" ]; then
        : > "$HOME/native-lease-claimed"
        while [ ! -f "$HOME/peer-lost" ]; do sleep .03; done
        local status=0
        observe_native "$@" || status=$?
        : > "$HOME/permit-exit"
        [ "$status" = 75 ] || return 1
        return 75
    fi
    observe_native "$@"
}
"""
        )
        with subprocess.Popen(command, env=env) as winner:
            try:
                end = time.monotonic() + 5
                while not (home / "native-lease-claimed").exists():
                    assert winner.poll() is None and time.monotonic() < end
                    time.sleep(0.03)
                peer = subprocess.run(
                    command, env={**env, "TEST_PEER": "1"}, timeout=10
                )
                assert peer.returncode == 0
                assert winner.wait(timeout=10) == 0
            finally:
                (home / "permit-exit").touch()
                if winner.poll() is None:
                    winner.kill()
                    winner.wait(timeout=5)
        assert marker.is_file()
        return
    result = subprocess.run(
        command,
        env=env,
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result
    deadline = time.monotonic() + 5
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.03)
    assert marker.is_file(), result


@pytest.mark.skipif(os.name != "nt", reason="requires Git for Windows forwarding Bash")
def test_windows_service_starts_through_git_forwarding_bash(tmp_path):
    workflow_bash = os.environ.get("CLAUDE_SMART_TEST_GIT_BASH")
    node = shutil.which("node")
    if not workflow_bash or not node:
        pytest.skip("requires native Node and Git Bash")
    git = next(
        (
            path
            for path in Path(workflow_bash).resolve().parents
            if (path / "bin/bash.exe").is_file()
            and (path / "usr/bin/bash.exe").is_file()
        ),
        None,
    )
    assert git is not None, workflow_bash
    root = tmp_path / "standalone plugin"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    (tmp_path / ".claude-smart").mkdir()
    for name in (
        "_lib.sh",
        "service-cutover-lock.ps1",
        "service-start-compat.sh",
        "service-start-observe.ps1",
    ):
        shutil.copyfile(ROOT / "scripts" / name, scripts / name)
    (scripts / "dashboard-service.sh").write_text(
        r"""
exec > "$HOME/forwarding-trace" 2>&1
set -x
root="$(cd "$(dirname "$0")/.." && pwd -P)"
. "$root/scripts/_lib.sh"
record_processes() {
    local owner
    owner=$(ps -p "$$" | awk 'NR==2 {print $4}')
    OWNER="$owner" powershell.exe -NoProfile -NonInteractive -Command '
$entry = Get-CimInstance Win32_Process -Filter "ProcessId = $env:OWNER";
if ($entry) {
    $parent = Get-CimInstance Win32_Process -Filter "ProcessId = $($entry.ParentProcessId)";
    $entry, $parent | Select-Object ProcessId,ParentProcessId,CreationDate,ExecutablePath,Name |
        ConvertTo-Json -Compress;
}
'
}
claude_smart_admit_service_start "$root" dashboard || {
    status=$?; record_processes; exit "$status"
}
claude_smart_service_lock dashboard "$root" || {
    status=$?; record_processes; exit "$status"
}
: > "$HOME/started"
"""
    )
    result = subprocess.run(
        [
            node,
            "-e",
            "const [bin, root] = process.argv.slice(1); "
            'if (!require(bin).runPluginService(root, "dashboard-service.sh", "start")) '
            "process.exitCode = 1;",
            str(ROOT.parent / "bin/claude-smart.js"),
            str(root),
        ],
        env={
            **os.environ,
            "HOME": str(tmp_path),
            "USERPROFILE": str(tmp_path),
            "BASH": str(git / "bin/bash.exe"),
        },
        capture_output=True,
        check=False,
        timeout=35,
    )
    trace = tmp_path / "forwarding-trace"
    if result.returncode != 0:
        print(trace.read_text()[-9000:] if trace.exists() else "No trace was created")
        pytest.fail(
            f"Node service launch exited {result.returncode}: {result.stderr!r}"
        )
    assert (tmp_path / "started").is_file()


@pytest.mark.skipif(os.name == "nt", reason="exercises the POSIX command observer")
def test_guided_start_through_cached_claude_shell_command(tmp_path):
    home = tmp_path.resolve()
    state = home / ".claude-smart/guided-runtimes"
    package = state / "runtime-AbCd12/plugin"
    scripts = package / "scripts"
    scripts.mkdir(parents=True)
    (state / "selected").write_text("runtime-AbCd12")
    for name in (
        "_lib.sh",
        "guided-command.sh",
        "guided-service-state.sh",
        "service-start-compat.sh",
        "service-cutover-flock.py",
    ):
        shutil.copyfile(ROOT / "scripts" / name, scripts / name)
    (scripts / "backend-service.sh").write_text(
        'root="$(cd "$(dirname "$0")/.." && pwd -P)"\n'
        '. "$root/scripts/_lib.sh"\n'
        'claude_smart_admit_service_start "$root" backend || exit $?\n'
        'claude_smart_service_lock backend "$root" || exit $?\n'
        ': > "$HOME/started"\n'
    )
    cached = (
        f"HOME={shlex.quote(str(home))} /bin/bash "
        f"{shlex.quote(str(scripts / 'guided-command.sh'))} backend-service.sh start"
    )
    result = subprocess.run(
        ["/bin/bash", "-c", f"{cached}; exit $?"],
        env={**os.environ, "HOME": str(home), "USERPROFILE": str(home)},
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 0, result
    assert (home / "started").is_file()
