"""Verify inode drain at the lock decision in both unchanged legacy launchers."""

import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "plugin" / "scripts"
LSOF = shutil.which("lsof")


def owners(path):
    assert LSOF is not None
    result = subprocess.run(
        [LSOF, "-nP", "-t", str(path)],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert not result.stderr, result.stderr
    if result.returncode == 1:
        assert not result.stdout
        return set()
    assert result.returncode == 0 and result.stdout
    return set(map(int, result.stdout.split()))


def check_launcher(service):
    with tempfile.TemporaryDirectory(prefix="cs-frozen-launcher-drain-") as directory:
        root = Path(directory).resolve()
        home = root / "home"
        state = home / ".claude-smart"
        lock = state / f"{service}.start.lock"
        lock.mkdir(parents=True)
        (lock / "pid").write_text(f"{os.getpid()}\n")
        plugin = state / "guided-runtimes" / "runtime-Probe1" / "plugin"
        scripts = plugin / "scripts"
        scripts.mkdir(parents=True)
        (plugin / "dashboard").mkdir()
        launcher = scripts / f"{service}-service.sh"
        for name in ("_lib.sh", launcher.name):
            shutil.copyfile(SCRIPTS / name, scripts / name)
        bindir = root / "bin"
        bindir.mkdir()
        cat = bindir / "cat"
        cat.write_text(
            "#!/bin/bash\n"
            'if [[ "${1:-}" = "$PROBE_PID_FILE" ]]; then\n'
            '  touch "$PROBE_ENTERED"\n'
            '  while [[ ! -f "$PROBE_RELEASE" ]]; do sleep 0.04; done\n'
            "fi\n"
            'exec /bin/cat "$@"\n'
        )
        cat.chmod(0o755)
        curl = bindir / "curl"
        curl.write_text("#!/bin/bash\nexit 7\n")
        curl.chmod(0o755)
        entered = root / "entered"
        release = root / "release"
        env = {
            "HOME": str(home),
            "PATH": f"{bindir}:/usr/bin:/bin:/usr/sbin:/sbin",
            "BACKEND_PORT": "63051",
            "DASHBOARD_PORT": "63052",
            "PROBE_PID_FILE": str(lock / "pid"),
            "PROBE_ENTERED": str(entered),
            "PROBE_RELEASE": str(release),
        }
        command = ["/bin/bash", str(launcher), "start"]
        with subprocess.Popen(
            command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as child:
            try:
                deadline = time.monotonic() + 10
                while (
                    not entered.exists()
                    and time.monotonic() < deadline
                    and child.poll() is None
                ):
                    time.sleep(0.05)
                assert entered.exists(), (
                    "Launcher did not reach the original PID decision"
                )
                previous = scripts / "old-launcher.sh"
                os.link(launcher, previous)
                replacement = scripts / "forwarder.sh"
                replacement.write_text("printf 'forwarded\\n'\n")
                os.replace(replacement, launcher)
                assert previous.stat().st_ino != launcher.stat().st_ino
                assert child.pid in owners(previous)
                assert (
                    subprocess.check_output(command, env=env, timeout=5)
                    == b"forwarded\n"
                )
                release.touch()
                stdout, stderr = child.communicate(timeout=12)
                assert child.returncode == 0, (stdout, stderr)
                assert not owners(previous)
                assert (lock / "pid").read_text() == f"{os.getpid()}\n"
                print(
                    f"{service}: frozen launcher was found by original inode during lock decision and disappeared after it completed"
                )
            finally:
                release.touch()
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)


if __name__ == "__main__":
    assert LSOF is not None, "The launcher drain probe requires lsof"
    for service in ("backend", "dashboard"):
        check_launcher(service)
