"""Qualify Windows file-sharing lease ownership and launcher handoff."""

import json
import os
import shutil
import signal
import subprocess
from contextlib import contextmanager, suppress
from pathlib import Path
from queue import Queue
from threading import Thread

import pytest

pytestmark = pytest.mark.skipif(
    os.name != "nt", reason="Windows file-sharing semantics require a native host"
)

_PROBE = Path(__file__).resolve().parent / "fixtures" / "windows-startup-lease.ps1"
_OWNER = r"""
set -eu
export MSYS2_ARG_CONV_EXCL='*'
lease() {
    powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass         -File "$CS_LEASE_TEST_SCRIPT" "$@"
}
windows_pid() {
    ps -p "$1" | awk 'NR==2 {print $4}'
}
owner="$(windows_pid "$$")"
handle="$(lease -OwnerPid "$owner" -Mode "${2:-Exclusive}")"
printf 'held %s\n' "$owner"
if [ "$1" = crash ]; then
    sleep 60 < /dev/null > /dev/null 2>&1 &
    printf 'child %s\n' "$(windows_pid "$!")"
fi
read -r _
if [ "$1" = release ]; then
    lease -OwnerPid "$owner" -ReleaseHandle "$handle"
    printf 'released\n'
    read -r _
fi
"""


@pytest.fixture
def git_bash() -> str:
    bash = os.environ.get("CS_LEASE_TEST_BASH")
    if not bash:
        pytest.skip("requires the native Git Bash path used by integration CI")
    return bash


def _stdout_frames(process: subprocess.Popen[str]) -> Queue[str]:
    stdout = process.stdout
    assert stdout is not None
    output: Queue[str] = Queue()

    def read_frames() -> None:
        for line in stdout:
            output.put(line.strip())
        output.put("<eof>")

    Thread(target=read_frames, daemon=True).start()
    return output


@pytest.mark.parametrize("action", ("release", "crash"))
def test_windows_shell_owns_lease_after_acquisition_helper_exits(
    tmp_path: Path, git_bash: str, action: str
) -> None:
    lock_path = tmp_path / "startup lease"
    env = {
        **os.environ,
        "CS_LEASE_TEST_FILE": str(lock_path),
        "CS_LEASE_TEST_SCRIPT": str(_PROBE),
    }

    def try_open() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                (
                    "try { [IO.File]::Open($env:CS_LEASE_TEST_FILE, 'Open', "
                    "'ReadWrite', 'None').Dispose() } catch [IO.IOException] { exit 75 }"
                ),
            ],
            env=env,
            check=False,
            timeout=15,
            capture_output=True,
            text=True,
        )

    with subprocess.Popen(
        [git_bash, "--noprofile", "--norc", "-c", _OWNER, "owner", action],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as owner:
        assert owner.stdin is not None
        output = _stdout_frames(owner)
        child = None
        try:
            assert output.get(timeout=25) == f"held {owner.pid}"
            if action == "crash":
                marker, raw_child = output.get(timeout=10).split()
                assert marker == "child"
                child = int(raw_child)
            contention = try_open()
            assert contention.returncode == 75, contention.stderr
            if action == "release":
                owner.stdin.write("release\n")
                owner.stdin.flush()
                assert output.get(timeout=20) == "released"
                assert owner.poll() is None
            else:
                owner.kill()
                owner.wait(timeout=10)
                assert child is not None
                # A detached descendant must still be alive when the lease is free.
                alive = subprocess.run(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-NonInteractive",
                        "-Command",
                        f"Get-Process -Id {child} -ErrorAction Stop | Out-Null",
                    ],
                    check=False,
                    timeout=15,
                )
                assert alive.returncode == 0
            reacquired = try_open()
            assert reacquired.returncode == 0, reacquired.stderr
        finally:
            if owner.poll() is None:
                owner.kill()
                owner.wait(timeout=10)
            if child is not None:
                try:
                    os.kill(child, signal.SIGTERM)
                except ProcessLookupError:
                    pass


def test_windows_legacy_launcher_recognizes_the_git_bash_owner(
    tmp_path: Path, git_bash: str
) -> None:
    record = tmp_path / ".claude-smart" / "backend.start.lock"
    record.mkdir(parents=True)
    home = {**os.environ, "HOME": str(tmp_path)}
    producer = r"""
printf '%s\n' "$$" > "$HOME/.claude-smart/backend.start.lock/pid"
printf 'recorded\n'
read -r _
"""
    legacy_library = Path(__file__).resolve().parents[1] / "plugin/scripts/_lib.sh"
    try_start = r"""
. "$1"
if ! claude_smart_service_lock backend; then exit 75; fi
claude_smart_service_unlock backend
"""
    old = [
        git_bash,
        "--noprofile",
        "--norc",
        "-c",
        try_start,
        "legacy",
        legacy_library.as_posix(),
    ]
    with _running([git_bash, "--noprofile", "--norc", "-c", producer], home) as (
        owner,
        frames,
    ):
        assert frames.get(timeout=15) == "recorded"
        marker = (record / "pid").read_text().strip()
        assert marker.isdecimal()
        contention = subprocess.run(
            old, env=home, capture_output=True, check=False, timeout=15
        )
        assert contention.returncode == 75, contention.stderr
        assert (record / "pid").read_text().strip() == marker
        owner.kill()
        owner.wait(timeout=10)
        recovered = subprocess.run(
            old, env=home, capture_output=True, check=False, timeout=15
        )
        assert recovered.returncode == 0, recovered.stderr
        assert not record.exists()


def _windows_launcher_record(pid: int) -> dict[str, str] | None:
    """Read ownership evidence for the isolated launcher from the native inventory."""
    process = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            (
                "$ErrorActionPreference = 'Stop'; "
                "$entry = Get-CimInstance Win32_Process -Filter "
                "\"Name = 'bash.exe' AND ProcessId = $env:PROBE_PID\"; "
                "if ($null -eq $entry) { Write-Output 'null'; exit }; "
                "$owner = Invoke-CimMethod -InputObject $entry -MethodName GetOwnerSid; "
                "if ($owner.ReturnValue -ne 0 -or !$entry.CommandLine "
                "-or !$entry.CreationDate) { throw 'Could not verify process identity' }; "
                "@{command_line = $entry.CommandLine; "
                "created = $entry.CreationDate.ToUniversalTime().ToString('o'); "
                "owner = $owner.Sid; "
                "self = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value} "
                "| ConvertTo-Json -Compress"
            ),
        ],
        env={**os.environ, "PROBE_PID": str(pid)},
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    return json.loads(process.stdout)


@pytest.mark.parametrize(
    ("role", "relative"), (("backend", False), ("backend", True), ("dashboard", True))
)
def test_windows_cached_launcher_can_be_replaced_after_in_flight_code_exits(
    tmp_path: Path, git_bash: str, role: str, relative: bool
) -> None:
    runtime = tmp_path / "custom marketplace with spaces"
    scripts = runtime / "scripts"
    scripts.mkdir(parents=True)
    launcher = scripts / f"{role}-service.sh"
    original = b"printf 'old-open\n'\nread -r _\nprintf 'old-code\n'\n"
    launcher.write_bytes(original)
    script = f"./scripts/{launcher.name}" if relative else launcher.as_posix()
    cached = [git_bash, "--noprofile", "--norc", script, "start"]
    with subprocess.Popen(
        cached, cwd=runtime, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as in_flight:
        assert in_flight.stdin is not None
        frames = _stdout_frames(in_flight)
        try:
            assert frames.get(timeout=15) == "old-open"
            record = _windows_launcher_record(in_flight.pid)
            assert record is not None
            assert record["owner"] == record["self"]
            assert record["created"]
            command_line = record["command_line"].replace("\\", "/")
            assert script in command_line and command_line.endswith(" start")
            if relative:
                assert runtime.as_posix() not in command_line
            assert launcher.read_bytes() == original
            replacement = tmp_path / "candidate.sh"
            replacement.write_bytes(b"printf 'selected-code\n'\n")
            with pytest.raises(PermissionError):
                os.replace(replacement, launcher)
            assert in_flight.poll() is None
            assert _windows_launcher_record(in_flight.pid) == record
            in_flight.stdin.write("finish\n")
            in_flight.stdin.flush()
            assert frames.get(timeout=10) == "old-code"
            assert in_flight.wait(timeout=10) == 0
            assert _windows_launcher_record(in_flight.pid) is None
            assert launcher.read_bytes() == original
            os.replace(replacement, launcher)
            assert subprocess.check_output(
                cached, cwd=runtime, text=True, timeout=10
            ).splitlines() == ["selected-code"]
        finally:
            if in_flight.poll() is None:
                in_flight.kill()
                in_flight.wait(timeout=10)


@contextmanager
def _running(command, env):
    with subprocess.Popen(
        command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as process:
        try:
            yield process, _stdout_frames(process)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)


def _send(process: subprocess.Popen[str], command: str) -> None:
    assert process.stdin is not None
    process.stdin.write(command + "\n")
    process.stdin.flush()


@pytest.mark.parametrize("action", ("release", "crash"))
def test_windows_guide_excludes_parallel_bash_hooks(
    tmp_path: Path, git_bash: str, action: str
) -> None:
    node = shutil.which("node")
    assert node is not None
    env = {
        **os.environ,
        "CS_LEASE_TEST_FILE": str(tmp_path / "startup lease"),
        "CS_LEASE_TEST_SCRIPT": str(_PROBE),
    }
    guide = r"""
    const { spawn, spawnSync } = require("node:child_process");
    const lines = require("node:readline").createInterface({input: process.stdin});
    function lease(args = []) {
        return spawnSync("powershell.exe", [
            "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", process.env.CS_LEASE_TEST_SCRIPT, "-OwnerPid", String(process.pid),
            ...args,
        ], { encoding: "utf8" });
    }
    let handle;
    console.log("prepared");
    lines.on("line", (command) => {
        if (command === "release") {
            const result = lease(["-ReleaseHandle", handle]);
            if (result.status !== 0) throw Error(result.stderr || result.error);
            console.log("released");
            return;
        }
        const result = lease();
        if (result.status === 75) {
            console.log("busy");
            return;
        }
        if (result.status !== 0) throw Error(result.stderr || result.error);
        handle = result.stdout.trim();
        const service = spawn(process.execPath, ["-e", "setTimeout(() => {}, 60000)"], {
            detached: true, stdio: "ignore", windowsHide: true,
        });
        service.once("spawn", () => console.log("acquired " + service.pid));
        service.unref();
    });
    """

    hook = [git_bash, "--noprofile", "--norc", "-c", _OWNER, "hook", "probe", "Shared"]
    with _running([node, "-e", guide], env) as (owner, frames):
        assert frames.get(timeout=25) == "prepared"
        with (
            _running(hook, env) as (backend, backend_frames),
            _running(hook, env) as (dashboard, dashboard_frames),
        ):
            assert backend_frames.get(timeout=25) == f"held {backend.pid}"
            assert dashboard_frames.get(timeout=25) == f"held {dashboard.pid}"
            _send(owner, "acquire")
            assert frames.get(timeout=25) == "busy"
            _send(backend, "finish")
            assert backend.wait(timeout=15) == 0
            _send(owner, "acquire")
            assert frames.get(timeout=25) == "busy"
            _send(dashboard, "finish")
            assert dashboard.wait(timeout=15) == 0

        _send(owner, "acquire")
        status, raw_pid = frames.get(timeout=25).split()
        assert status == "acquired"
        child = int(raw_pid)
        try:
            blocked = subprocess.run(
                hook,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=25,
                check=False,
            )
            assert blocked.returncode == 75 and not blocked.stdout, blocked.stderr
            if action == "crash":
                owner.kill()
                owner.wait(timeout=10)
            else:
                _send(owner, "release")
                assert frames.get(timeout=25) == "released" and owner.poll() is None

            alive = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    f"Get-Process -Id {child} -ErrorAction Stop | Out-Null",
                ],
                check=False,
                timeout=15,
            )
            assert alive.returncode == 0
            with _running(hook, env) as (successor, successor_frames):
                assert successor_frames.get(timeout=25) == f"held {successor.pid}"
        finally:
            with suppress(ProcessLookupError):
                os.kill(child, signal.SIGTERM)
