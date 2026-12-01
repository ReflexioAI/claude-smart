"""Prove concurrent Bash starts and exclusive Node handoff share one POSIX lease."""

import os
import shutil
import signal
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from select import select

NODE = shutil.which("node")
assert NODE is not None

ACQUIRE = """
mode="$1"
fd="$2"
if command -v flock >/dev/null 2>&1; then
    flock -n -E 75 "--$mode" "$fd"
else
    /usr/bin/perl -MFcntl=:flock -e '
        open(my $lease, "<&=" . $ARGV[1]) or die $!;
        my $mode = $ARGV[0] eq "shared" ? LOCK_SH : LOCK_EX;
        exit(flock($lease, $mode | LOCK_NB) ? 0 : 75);
    ' "$mode" "$fd"
fi
"""

HOOK = """
set -eu
exec 9<>"$1"
/bin/bash -c "$2" helper shared 9
printf 'started\\n'
read -r _
"""

GUIDE = """
const { openSync, closeSync } = require("node:fs");
const { spawn, spawnSync } = require("node:child_process");
const { createInterface } = require("node:readline");
const [path, helper] = process.argv.slice(1);
const lock = openSync(path, "a+", 0o600);
const lines = createInterface({input: process.stdin});
console.log("prepared");
lines.on("line", (command) => {
    if (command === "release") {
        closeSync(lock);
        console.log("released");
        return;
    }
    const result = spawnSync("/bin/bash", ["-c", helper, "helper", "exclusive", "3"], {
        stdio: ["ignore", "ignore", "inherit", lock],
    });
    if (result.status === 75) {
        console.log("busy");
        return;
    }
    if (result.status !== 0) throw Error("lease acquisition failed");
    const child = spawn("/bin/sleep", ["60"], {detached: true, stdio: "ignore"});
    child.unref();
    child.once("spawn", () => console.log("acquired " + child.pid));
});
"""


@contextmanager
def running(command):
    child = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    try:
        yield child
    finally:
        if child.poll() is None:
            child.kill()
        child.communicate(timeout=8)


def frame(process):
    assert process.stdout is not None
    assert select([process.stdout], [], [], 10)[0], "Timed out reading lease state"
    return process.stdout.readline().strip()


def send(process, command):
    assert process.stdin is not None
    process.stdin.write(command + "\n")
    process.stdin.flush()


def verify(final):
    with tempfile.TemporaryDirectory(prefix="cs-guide-cutover-lease-") as directory:
        lease = Path(directory) / "service.lock"
        hook = ["/bin/bash", "-c", HOOK, "hook", str(lease), ACQUIRE]
        with running([NODE, "-e", GUIDE, str(lease), ACQUIRE]) as owner:
            assert frame(owner) == "prepared"
            with running(hook) as backend, running(hook) as dashboard:
                assert frame(backend) == frame(dashboard) == "started"
                send(owner, "acquire")
                assert frame(owner) == "busy"
                send(backend, "finish")
                assert backend.wait(timeout=8) == 0
                send(owner, "acquire")
                assert frame(owner) == "busy"
                send(dashboard, "finish")
                assert dashboard.wait(timeout=8) == 0

            send(owner, "acquire")
            status, pid = frame(owner).split()
            assert status == "acquired"
            service = int(pid)
            try:
                blocked = subprocess.run(
                    hook,
                    stdin=subprocess.DEVNULL,
                    check=False,
                    timeout=8,
                    capture_output=True,
                )
                assert blocked.returncode == 75 and not blocked.stdout
                if final == "crash":
                    owner.kill()
                    assert owner.wait(timeout=8) == -signal.SIGKILL
                else:
                    send(owner, "release")
                    assert frame(owner) == "released" and owner.poll() is None
                os.kill(service, 0)
                with running(hook) as successor:
                    assert frame(successor) == "started"
            finally:
                os.kill(service, signal.SIGTERM)
    print(f"Parallel hooks and exclusive Node cutover verified with installer {final}.")


if __name__ == "__main__":
    for action in ("release", "crash"):
        verify(action)
