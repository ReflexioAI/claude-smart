"""Exercise legacy PID publication failure boundaries."""

import os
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
    [ "$observations" -eq 2 ] || return 0
    case "$race" in
        late-starter) return 75 ;;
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
    "scenario", ("backend-repair", "dashboard-repair", "dashboard-node")
)
def test_launcher_keeps_cold_start_available_without_python(tmp_path, scenario):
    if not (shutil.which("flock") or shutil.which("perl")):
        pytest.skip("requires a native lease utility without Python")
    role = scenario.split("-")[0]
    home = tmp_path / "home"
    home.mkdir()
    runtime = tmp_path / "runtime"
    scripts = runtime / "scripts"
    scripts.mkdir(parents=True)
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
        "ln",
        "mktemp",
    ):
        executable = shutil.which(name)
        if executable:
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
    if scenario == "dashboard-node":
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
    result = subprocess.run(
        ["/bin/bash", str(scripts / f"{role}-service.sh"), "start"],
        env={
            "PATH": str(tools),
            "HOME": str(home),
            "BACKEND_PORT": port,
            "DASHBOARD_PORT": port,
        },
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result
    deadline = time.monotonic() + 5
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.03)
    assert marker.is_file(), result
