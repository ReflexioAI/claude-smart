"""Acquire a POSIX lease on a descriptor still open in the parent."""

import fcntl
import sys


def main() -> int:
    mode, descriptor = sys.argv[1:]
    mode_flag = fcntl.LOCK_SH if mode == "shared" else fcntl.LOCK_EX
    try:
        fcntl.flock(int(descriptor), mode_flag | fcntl.LOCK_NB)
    except BlockingIOError:
        return 75
    return 0


if __name__ == "__main__":
    sys.exit(main())
