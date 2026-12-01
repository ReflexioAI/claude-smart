"""Exercise legacy PID publication failure boundaries."""

import os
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

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="the prototype uses POSIX process observation"
)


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
