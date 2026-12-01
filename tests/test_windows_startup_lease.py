"""Qualify Windows file-sharing lease ownership and launcher handoff."""

import os
import shutil
import signal
import subprocess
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
handle="$(lease -OwnerPid "$owner")"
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


def test_windows_cached_launcher_can_be_replaced_after_in_flight_code_exits(
    tmp_path: Path, git_bash: str
) -> None:
    launcher = tmp_path / "backend-service.sh"
    launcher.write_bytes(b"printf 'old-open\n'\nread -r _\nprintf 'old-code\n'\n")
    cached = [git_bash, "--noprofile", "--norc", launcher.as_posix(), "start"]
    with subprocess.Popen(
        cached, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as in_flight:
        assert in_flight.stdin is not None
        frames = _stdout_frames(in_flight)
        try:
            assert frames.get(timeout=15) == "old-open"
            replacement = tmp_path / "candidate.sh"
            replacement.write_bytes(b"printf 'selected-code\n'\n")
            with pytest.raises(PermissionError):
                os.replace(replacement, launcher)
            assert in_flight.poll() is None
            in_flight.stdin.write("finish\n")
            in_flight.stdin.flush()
            assert frames.get(timeout=10) == "old-code"
            assert in_flight.wait(timeout=10) == 0
            os.replace(replacement, launcher)
            assert subprocess.check_output(
                cached, text=True, timeout=10
            ).splitlines() == ["selected-code"]
        finally:
            if in_flight.poll() is None:
                in_flight.kill()
                in_flight.wait(timeout=10)


def test_windows_guide_and_bash_share_a_native_lease(
    tmp_path: Path, git_bash: str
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
    const lease = spawnSync("powershell.exe", [
        "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
        "-File", process.env.CS_LEASE_TEST_SCRIPT, "-OwnerPid", String(process.pid),
    ], { encoding: "utf8" });
    if (lease.status !== 0) throw Error(lease.stderr || lease.error);
    const service = spawn(process.execPath, ["-e", "setTimeout(() => {}, 30000)"], {
        detached: true, stdio: "ignore", windowsHide: true,
    });
    service.once("spawn", () => process.stdout.write(String(service.pid) + "\n"));
    service.unref();
    setInterval(() => {}, 1000);
    """

    with subprocess.Popen(
        [node, "-e", guide], env=env, stdout=subprocess.PIPE, text=True
    ) as owner:
        frames = _stdout_frames(owner)
        child = None
        try:
            child = int(frames.get(timeout=30))
            hook = [git_bash, "--noprofile", "--norc", "-c", _OWNER, "owner", "probe"]
            blocked = subprocess.run(
                hook,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=25,
                check=False,
            )
            assert blocked.returncode == 75, blocked.stderr

            owner.kill()
            owner.wait(timeout=10)
            with subprocess.Popen(
                hook, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
            ) as next_owner:
                try:
                    assert (
                        _stdout_frames(next_owner).get(timeout=25)
                        == f"held {next_owner.pid}"
                    )
                finally:
                    if next_owner.poll() is None:
                        next_owner.kill()
                        next_owner.wait(timeout=10)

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
        finally:
            if owner.poll() is None:
                owner.kill()
                owner.wait(timeout=10)
            if child is not None:
                try:
                    os.kill(child, signal.SIGTERM)
                except ProcessLookupError:
                    pass
