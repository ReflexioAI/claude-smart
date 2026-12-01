"""Prove that Node's guide can share ownership with Bash without leaking to services."""

import fcntl
import os
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path

NODE = shutil.which("node")
assert NODE is not None
# The executable is given Bash's opened file description. Node then replaces
# that same Bash process with exec so ownership does not depend on a supervisor.
WRAPPER = """
exec 8<>"$1"
if command -v flock >/dev/null 2>&1; then
    flock -n 8 || exit 75
else
    /usr/bin/perl -MFcntl=:flock -e 'open(my $lease, "<&=8") or die $!; exit(flock($lease, LOCK_EX | LOCK_NB) ? 0 : 75)' || exit 75
fi
shift
exec "$@"
"""

GUIDE = """
const child = require("node:child_process").spawn("/bin/sleep", ["30"], {
    detached: true, stdio: "ignore",
});
child.unref();
require("node:fs").writeFileSync(process.argv[1], String(child.pid));
setInterval(() => {}, 1000);
"""


def wrap(command, lease):
    return ["/bin/bash", "-c", WRAPPER, "probe", str(lease), *command]


def check_lock(lease, locked):
    with lease.open("r+") as descriptor:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            assert locked
        else:
            assert not locked
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    contention = subprocess.run(wrap(["/usr/bin/true"], lease), timeout=5, check=False)
    assert contention.returncode == (75 if locked else 0), contention


with tempfile.TemporaryDirectory(prefix="cs-native-guide-lease-") as directory:
    lease = Path(directory) / "service.lock"
    child_pid = Path(directory) / "detached.pid"
    owner = subprocess.Popen(wrap([NODE, "-e", GUIDE, str(child_pid)], lease))
    service = None
    try:
        deadline = time.monotonic() + 5
        while not (child_pid.exists() and child_pid.stat().st_size):
            assert owner.poll() is None and time.monotonic() < deadline
            time.sleep(0.02)
        service = int(child_pid.read_text())
        os.kill(service, 0)
        check_lock(lease, locked=True)
        old_inode = lease.stat().st_ino
        owner.kill()
        assert owner.wait(timeout=5) == -signal.SIGKILL
        os.kill(service, 0)
        check_lock(lease, locked=False)
        assert old_inode == lease.stat().st_ino
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=5)
        if service:
            os.kill(service, signal.SIGTERM)
print(
    "Node guide and Bash share the same native lease; a detached service does not keep it after Node is killed."
)
