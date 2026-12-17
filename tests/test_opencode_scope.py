"""POSIX behaviour of the OpenCode scoped-file owner.

``opencode_scope`` edits OpenCode loader and config files inside a project the
user does not fully control, so every edit is planned against a snapshot and
must refuse, or undo, rather than touch bytes it did not plan for. These tests
pin those refusals and the compensation paths directly, in process.
"""

from __future__ import annotations

import io
import json
import os
import stat
import sys
from contextlib import ExitStack
from pathlib import Path

import pytest

from claude_smart import opencode_scope

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX descriptor walk")


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """Keep the quarantine under the test's own account directory."""
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path.resolve()


def _plan(path: Path, replacement: str | None) -> opencode_scope._Edit:
    snapshot = opencode_scope._snapshot(path)
    return {
        "path": str(path),
        "contents": snapshot["contents"],
        "identity": snapshot["identity"],
        "replacement": replacement,
    }


def _quarantine_leftovers(root: Path) -> list[Path]:
    return list(root.rglob(".scope-removal-*"))


@pytest.mark.parametrize(
    "path",
    [Path("relative/loader.js"), Path("/"), Path("/project/../loader.js")],
    ids=["relative", "root", "parent-segment"],
)
def test_open_rejects_non_canonical_paths(path):
    with ExitStack() as lifetime, pytest.raises(ValueError, match="canonical"):
        opencode_scope.open_scoped_file(path, lifetime)


def test_read_does_not_create_missing_ancestors(home):
    missing = home / "project" / ".opencode" / "plugins" / "loader.js"
    with ExitStack() as lifetime, pytest.raises(FileNotFoundError):
        opencode_scope.open_scoped_file(missing, lifetime)
    assert not (home / "project").exists()


def test_creation_tolerates_an_ancestor_created_concurrently(home, monkeypatch):
    target = home / "project" / "plugins" / "loader.js"
    real_mkdir = os.mkdir

    def racing_mkdir(name, mode=0o777, *, dir_fd=None):
        # Another process wins the race between the failed open and mkdir.
        real_mkdir(name, mode, dir_fd=dir_fd)
        raise FileExistsError(name)

    monkeypatch.setattr(os, "mkdir", racing_mkdir)
    with ExitStack() as lifetime:
        created: list = []
        source, _ = opencode_scope.open_scoped_file(
            target, lifetime, writable=True, rollback_creation=created
        )
        source.write(b"loader")
    assert target.read_bytes() == b"loader"


def test_symlinked_ancestor_is_refused_without_writing_through_it(home):
    real = home / "elsewhere"
    real.mkdir()
    (home / "project").symlink_to(real, target_is_directory=True)
    with ExitStack() as lifetime, pytest.raises(OSError):
        opencode_scope.open_scoped_file(
            home / "project" / "loader.js",
            lifetime,
            writable=True,
            rollback_creation=[],
        )
    assert list(real.iterdir()) == []


@pytest.mark.parametrize("shape", ["hard-link", "directory", "symlink"])
def test_leaf_must_be_a_regular_unlinked_file(home, shape):
    leaf = home / "loader.js"
    original = home / "original.js"
    original.write_bytes(b"generated")
    if shape == "hard-link":
        os.link(original, leaf)
    elif shape == "directory":
        leaf.mkdir()
    else:
        leaf.symlink_to(original)
    with ExitStack() as lifetime, pytest.raises((ValueError, OSError)):
        opencode_scope.open_scoped_file(leaf, lifetime, writable=True)
    assert original.read_bytes() == b"generated"


def test_snapshot_reports_absent_files_and_identity_of_present_ones(home):
    leaf = home / "loader.js"
    assert opencode_scope._snapshot(leaf) == {"contents": None, "identity": None}
    leaf.write_text("generated")
    info = leaf.stat()
    assert opencode_scope._snapshot(leaf) == {
        "contents": "generated",
        "identity": f"{info.st_dev}:{info.st_ino}",
    }


def test_snapshot_refuses_files_over_the_installer_limit(home):
    leaf = home / "opencode.json"
    leaf.write_bytes(b"x" * (opencode_scope._MAX_CONFIG_BYTES + 1))
    with pytest.raises(ValueError, match="exceeds the installer limit"):
        opencode_scope._snapshot(leaf)


def test_publish_rewrites_an_existing_file_in_place(home):
    config = home / "opencode.json"
    config.write_text('{"plugin": []}')
    identity = opencode_scope._snapshot(config)["identity"]
    opencode_scope._publish([_plan(config, '{"plugin": ["x"]}')], check=False)
    assert config.read_text() == '{"plugin": ["x"]}'
    # In place: the user's file keeps its inode rather than being replaced.
    assert opencode_scope._snapshot(config)["identity"] == identity


def test_check_validates_without_writing(home):
    config = home / "opencode.json"
    config.write_text("before")
    created = home / "plugins" / "loader.js"
    opencode_scope._publish(
        [_plan(config, "after"), _plan(created, "loader")], check=True
    )
    assert config.read_text() == "before"
    assert not created.exists()
    # The writability probe leaves no temporary file behind.
    assert list((home / "plugins").iterdir()) == []


def test_publish_skips_an_absent_file_planned_absent(home):
    leaf = home / "loader.js"
    opencode_scope._publish([_plan(leaf, None)], check=False)
    assert not leaf.exists()


def test_publish_refuses_a_replacement_over_the_limit(home):
    leaf = home / "loader.js"
    big = "x" * (opencode_scope._MAX_CONFIG_BYTES + 1)
    with pytest.raises(ValueError, match="edit exceeds the installer limit"):
        opencode_scope._publish([_plan(leaf, big)], check=False)
    assert not leaf.exists()


@pytest.mark.parametrize("stale", ["file-appeared", "planned-identity"])
def test_publish_refuses_a_file_that_appeared_after_planning(home, stale):
    leaf = home / "loader.js"
    plan = _plan(leaf, "loader")
    if stale == "file-appeared":
        leaf.write_text("user file")
    else:
        plan["identity"] = "1:2"
    with pytest.raises(ValueError, match="appeared before publication"):
        opencode_scope._publish([plan], check=False)
    if stale == "file-appeared":
        assert leaf.read_text() == "user file"
    else:
        assert not leaf.exists()


@pytest.mark.parametrize("stale", ["contents", "identity"])
def test_publish_refuses_an_existing_file_that_changed(home, stale):
    config = home / "opencode.json"
    config.write_text("planned")
    plan = _plan(config, "replacement")
    if stale == "contents":
        config.write_text("edited by user")
    else:
        plan["identity"] = "0:0"
    with pytest.raises(ValueError, match="changed before publication"):
        opencode_scope._publish([plan], check=False)
    assert config.read_text() == (
        "edited by user" if stale == "contents" else "planned"
    )


def test_publish_removes_at_most_one_file(home):
    first = home / "a.js"
    second = home / "b.js"
    first.write_text("a")
    second.write_text("b")
    with pytest.raises(ValueError, match="only its loader"):
        opencode_scope._publish([_plan(first, None), _plan(second, None)], check=False)
    assert first.read_text() == "a"
    assert second.read_text() == "b"


def test_failed_write_rolls_back_earlier_edits_and_creations(home, monkeypatch):
    config = home / "opencode.json"
    config.write_text("original config")
    created = home / "plugins" / "loader.js"
    created.parent.mkdir()
    edits = [_plan(config, "new config"), _plan(created, "new loader")]
    real_write = opencode_scope._write_bytes

    def fail_loader(file, data):
        if data == b"new loader":
            raise OSError("disk full")
        real_write(file, data)

    monkeypatch.setattr(opencode_scope, "_write_bytes", fail_loader)
    with pytest.raises(OSError, match="disk full"):
        opencode_scope._publish(edits, check=False)
    assert config.read_text() == "original config"
    assert not created.exists()
    assert _quarantine_leftovers(home) == []


def test_concurrent_in_place_edit_between_planning_and_write_is_kept(home, monkeypatch):
    config = home / "opencode.json"
    config.write_text("planned")
    other = home / "tui.json"
    other.write_text("other")
    edits = [_plan(config, "replacement"), _plan(other, "other replacement")]
    real_open = opencode_scope.open_scoped_file

    def edit_config_meanwhile(path, lifetime, **kwargs):
        opened = real_open(path, lifetime, **kwargs)
        if path == other:
            # Same inode and length, so only the re-read before writing sees it.
            with open(config, "r+b") as handle:
                handle.write(b"PLANNED")
        return opened

    monkeypatch.setattr(opencode_scope, "open_scoped_file", edit_config_meanwhile)
    with pytest.raises(ValueError, match="changed before publication"):
        opencode_scope._publish(edits, check=False)
    assert config.read_text() == "PLANNED"
    assert other.read_text() == "other"


def test_removing_an_existing_file_that_vanished_fails_and_cleans_up(home):
    leaf = home / "loader.js"
    leaf.write_text("generated")
    removals: list = []
    with ExitStack() as lifetime:
        opencode_scope.open_scoped_file(leaf, lifetime, remove_existing=removals)
        leaf.unlink()
        with pytest.raises(FileNotFoundError):
            removals[0]()
    assert _quarantine_leftovers(home) == []


def test_rolling_back_a_creation_that_vanished_is_a_no_op(home):
    leaf = home / "loader.js"
    created: list = []
    with ExitStack() as lifetime:
        opencode_scope.open_scoped_file(
            leaf, lifetime, writable=True, rollback_creation=created
        )
        leaf.unlink()
        created[0]()
    assert not leaf.exists()
    assert _quarantine_leftovers(home) == []


def _swap_at_removal(monkeypatch, leaf: Path, after_move=None):
    """Replace ``leaf`` with a foreign file just before it moves to quarantine."""
    rename = os.rename

    def swap(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
        if src == leaf.name and dst == "entry":
            leaf.unlink()
            leaf.write_bytes(b"foreign")
            rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
            if after_move is not None:
                after_move()
            return None
        return rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    monkeypatch.setattr(os, "rename", swap)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="renameat2")
def test_unrestorable_substitute_is_preserved_in_quarantine(home, monkeypatch):
    leaf = home / "loader.js"
    leaf.write_text("generated")
    # A third file takes the name after the swap, so the no-clobber restore
    # must fail rather than overwrite it.
    _swap_at_removal(monkeypatch, leaf, after_move=lambda: leaf.write_bytes(b"new"))
    with pytest.raises(ValueError, match="preserved at") as raised:
        opencode_scope._publish([_plan(leaf, None)], check=False)
    preserved = Path(str(raised.value).rsplit(" at ", 1)[1])
    assert preserved.read_bytes() == b"foreign"
    assert preserved.parent.parent.resolve() == home / ".claude-smart"
    assert leaf.read_bytes() == b"new"


class _FakeRename:
    """A foreign function stand-in: callable, and accepts ``argtypes``."""

    def __init__(self, result: int = 0):
        self.result = result
        self.calls: list[tuple] = []

    def __call__(self, *args):
        self.calls.append(args)
        return self.result


class _FakeLibrary:
    def __init__(self, name: str | None, result: int = 0):
        self.rename = _FakeRename(result)
        if name is not None:
            setattr(self, name, self.rename)


def test_restore_without_renameat2_is_preserved_not_clobbered(home, monkeypatch):
    leaf = home / "loader.js"
    leaf.write_text("generated")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(
        opencode_scope.ctypes, "CDLL", lambda *_a, **_k: _FakeLibrary(None)
    )
    _swap_at_removal(monkeypatch, leaf)
    with pytest.raises(ValueError, match="preserved at") as raised:
        opencode_scope._publish([_plan(leaf, None)], check=False)
    assert "without clobbering" in str(raised.value.__cause__)
    preserved = Path(str(raised.value).rsplit(" at ", 1)[1])
    assert preserved.read_bytes() == b"foreign"
    assert not leaf.exists()


@pytest.mark.parametrize(
    ("platform", "symbol", "flag"),
    [("darwin", "renameatx_np", 0x4), ("linux", "renameat2", 1)],
)
def test_restore_uses_the_platform_no_replace_rename(
    monkeypatch, platform, symbol, flag
):
    library = _FakeLibrary(symbol)
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(opencode_scope.ctypes, "CDLL", lambda *_a, **_k: library)
    opencode_scope._restore_posix_entry(7, 9, "loader.js")
    assert library.rename.calls == [(7, b"entry", 9, b"loader.js", flag)]


def test_restore_reports_the_rename_errno(monkeypatch):
    library = _FakeLibrary("renameat2", result=-1)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(opencode_scope.ctypes, "CDLL", lambda *_a, **_k: library)
    monkeypatch.setattr(opencode_scope.ctypes, "get_errno", lambda: 17)
    with pytest.raises(OSError) as raised:
        opencode_scope._restore_posix_entry(7, 9, "loader.js")
    assert raised.value.errno == 17


def _open_dir(path: Path, lifetime: ExitStack) -> int:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    lifetime.callback(os.close, fd)
    return fd


def test_quarantine_falls_back_to_a_protected_ancestor(tmp_path, monkeypatch):
    account = tmp_path / "account"
    (account / ".claude-smart").mkdir(parents=True)
    # A writable-by-others account directory cannot hold quarantined files.
    (account / ".claude-smart").chmod(0o777)
    monkeypatch.setenv("HOME", str(account))
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o1777)
    project = shared / "project"
    project.mkdir(mode=0o700)
    with ExitStack() as lifetime:
        ancestors = [
            (shared, _open_dir(shared, lifetime)),
            (project, _open_dir(project, lifetime)),
        ]
        base, _ = opencode_scope._posix_quarantine_base(ancestors, lifetime)
    # Sticky shared parent and an owned child: the child is safe to use.
    assert base == project


def test_quarantine_refuses_a_chain_under_a_writable_parent(tmp_path, monkeypatch):
    account = tmp_path / "account"
    (account / ".claude-smart").mkdir(parents=True)
    (account / ".claude-smart").chmod(0o777)
    monkeypatch.setenv("HOME", str(account))
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    project = shared / "project"
    project.mkdir(mode=0o700)
    try:
        with ExitStack() as lifetime, pytest.raises(ValueError, match="same volume"):
            ancestors = [
                (shared, _open_dir(shared, lifetime)),
                (project, _open_dir(project, lifetime)),
            ]
            opencode_scope._posix_quarantine_base(ancestors, lifetime)
    finally:
        shared.chmod(stat.S_IRWXU)


def _run_main(monkeypatch, capsys, argv, request):
    monkeypatch.setattr(sys, "argv", ["opencode_scope.py", *argv])
    stdin = io.TextIOWrapper(io.BytesIO(json.dumps(request).encode()))
    monkeypatch.setattr(sys, "stdin", stdin)
    code = opencode_scope.main()
    out, err = capsys.readouterr()
    return code, out, err


def test_main_snapshot_check_and_publish_round_trip(home, monkeypatch, capsys):
    leaf = home / "loader.js"
    code, out, _ = _run_main(monkeypatch, capsys, ["snapshot"], [str(leaf)])
    assert code == 0
    assert json.loads(out) == [{"contents": None, "identity": None}]
    edit = {"path": str(leaf), "contents": None, "identity": None, "replacement": "x"}
    for command in ("check", "publish"):
        code, out, _ = _run_main(monkeypatch, capsys, [command], [edit])
        assert (code, json.loads(out)) == (0, {"ok": True})
    assert leaf.read_text() == "x"


def test_main_reports_refusals_and_unknown_commands(home, monkeypatch, capsys):
    leaf = home / "loader.js"
    leaf.write_text("user")
    edit = {"path": str(leaf), "contents": None, "identity": None, "replacement": "x"}
    code, out, err = _run_main(monkeypatch, capsys, ["publish"], [edit])
    assert (code, out) == (1, "")
    assert "appeared before publication" in err
    assert leaf.read_text() == "user"
    assert _run_main(monkeypatch, capsys, ["rewrite"], [])[0] == 2
