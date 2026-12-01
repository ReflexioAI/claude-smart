"""Exercise legacy PID publication failure boundaries."""

import os
import subprocess
import time
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

spec = spec_from_file_location(
    "service_start_compat",
    Path(__file__).resolve().parents[1] / "plugin/scripts/service-start-compat.py",
)
assert spec is not None and spec.loader is not None
compat = module_from_spec(spec)
spec.loader.exec_module(compat)


def test_late_starter_prevents_admission(tmp_path, monkeypatch):
    observations = iter((False, True))
    monkeypatch.setattr(compat, "other_starter", lambda *_: next(observations))
    path = tmp_path / "backend.start.lock"

    assert not compat.publish(path, "backend", os.getpid())
    assert path.joinpath("pid").read_text() == f"{os.getpid()}\n"


def test_same_pid_in_another_directory_loses_admission(tmp_path, monkeypatch):
    path = tmp_path / "backend.start.lock"

    def observe(*_):
        if path.exists():
            path.rename(tmp_path / "old-owner")
            path.mkdir()
            path.joinpath("pid").write_text(f"{os.getpid()}\n")
        return False

    monkeypatch.setattr(compat, "other_starter", observe)
    assert not compat.publish(path, "backend", os.getpid())
    assert (tmp_path / "old-owner").stat().st_ino != path.stat().st_ino


def test_pid_written_while_displacing_previous_directory_is_preserved(
    tmp_path, monkeypatch
):
    path = tmp_path / "backend.start.lock"
    path.mkdir()
    original = path.stat().st_ino
    rename = Path.rename

    def publication_between_check_and_move(source, target):
        if source == path:
            source.joinpath("pid").write_text(f"{os.getpid()}\n")
        return rename(source, target)

    monkeypatch.setattr(compat, "other_starter", lambda *_: False)
    monkeypatch.setattr(Path, "rename", publication_between_check_and_move)

    assert not compat.publish(path, "backend", os.getpid())
    assert path.stat().st_ino == original
    assert path.joinpath("pid").read_text() == f"{os.getpid()}\n"


@pytest.mark.parametrize("role", ("backend", "dashboard"))
def test_live_legacy_gap_blocks_then_recovers_immediately(tmp_path, role):
    bash = (
        os.environ.get("CLAUDE_SMART_TEST_GIT_BASH") if os.name == "nt" else "/bin/bash"
    )
    if not bash:
        pytest.skip("requires the native Git Bash executable")
    root = Path(__file__).resolve().parents[1] / "plugin"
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
