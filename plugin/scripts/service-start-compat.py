"""Publish a legacy-visible PID while the caller owns the native start lease."""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

CONTENDED = 75


def other_starter(role: str, owner: int) -> bool:
    """Observe older launcher processes with no dependency on cache paths."""
    result = subprocess.run(
        [
            "/bin/ps",
            "-ww",
            "-U",
            str(os.getuid()),
            "-o",
            "pid=",
            "-o",
            "stat=",
            "-o",
            "args=",
        ],
        capture_output=True,
        check=True,
        timeout=5,
    )
    if result.stderr:
        raise ValueError("could not verify the launcher process snapshot")
    launcher = re.compile(rb"(?:^|[/\\\s])" + role.encode() + rb"-service\.sh(?:\s|$)")
    owner_seen = False
    for line in result.stdout.splitlines():
        pid, state, *args = line.split(maxsplit=2)
        if int(pid) == owner:
            owner_seen = True
        elif not state.startswith(b"Z") and (not args or launcher.search(args[0])):
            return True
    return not owner_seen


def record(path: Path) -> tuple[int, int, int | None] | None:
    """Identify the directory and its legacy PID without following symlinks."""
    try:
        directory = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(directory.st_mode):
        raise ValueError("service PID record is not a real directory")
    entries = os.listdir(path)
    if not entries:
        return directory.st_dev, directory.st_ino, None
    if entries != ["pid"]:
        raise ValueError("unrecognized service PID record")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path / "pid", flags), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("service PID record is not a regular file")
        raw = stream.read(40).strip()
    if not re.fullmatch(rb"[1-9][0-9]{0,9}", raw) or int(raw) > 2**31 - 1:
        raise ValueError("unrecognized service PID")
    return directory.st_dev, directory.st_ino, int(raw)


def process_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def publish(path: Path, role: str, owner: int) -> bool:
    """Return success after the prepared PID survives concurrent admission."""
    if other_starter(role, owner):
        return False
    previous = record(path)
    if previous and previous[2] is not None and process_exists(previous[2]):
        return False
    with TemporaryDirectory(prefix=f".{role}-start-", dir=path.parent) as temporary:
        staging = Path(temporary) / "owner"
        staging.mkdir(mode=0o700)
        (staging / "pid").write_text(f"{owner}\n")
        published = record(staging)
        if record(path) != previous:
            return False
        if previous:
            displaced = path.rename(Path(temporary) / "previous")
            if record(displaced) != previous:
                # A launcher published a PID during the move. Preserve that
                # older decision if no other launcher has claimed the path.
                if record(path) is None:
                    displaced.rename(path)
                return False
        staging.rename(path)
        # A Bash that read the former directory could still overwrite its
        # PID or move it. Verify process and file identity before starting.
        return not other_starter(role, owner) and record(path) == published


def main() -> int:
    state, role, pid = sys.argv[1:]
    if role not in {"backend", "dashboard"}:
        return 1
    try:
        path = Path(state) / f"{role}.start.lock"
        return 0 if publish(path, role, int(pid)) else CONTENDED
    except (OSError, ValueError, subprocess.SubprocessError):
        return CONTENDED


if __name__ == "__main__":
    sys.exit(main())
