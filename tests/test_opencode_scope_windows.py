"""Windows handle walk of the OpenCode scoped-file owner, against a fake kernel32.

``_open_windows_file`` only runs on Windows, where CI checks installation but
not this module. These tests replace kernel32 and msvcrt with a small
in-memory volume so the decisions the function makes -- which access, sharing
and disposition it requests, which handles it refuses and closes, and how it
removes a file it created -- are checked on every platform.
"""

from __future__ import annotations

import ctypes
import itertools
import os
import sys
import types
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

import pytest

from claude_smart import opencode_scope

INVALID_HANDLE = ctypes.c_void_p(-1).value
DIRECTORY = 0x10
REPARSE_POINT = 0x400
READ = 0x80000000
READ_WRITE = 0xC0000000
DELETE = 0x10000
DIRECTORY_ACCESS = 0x81
OPEN_REPARSE_POINT = 0x00200000
BACKUP_SEMANTICS = 0x02000000
CREATE_NEW = 1
OPEN_EXISTING = 3

ROOT = PureWindowsPath("C:/Users/dev/project")
LOADER = ROOT / ".opencode" / "plugins" / "claude-smart.js"


@dataclass
class Entry:
    directory: bool
    attributes: int = 0
    links: int = 1
    index: int = 0
    error: int = 0


class _Fn:
    """A foreign-function stand-in that accepts ``argtypes``/``restype``."""

    def __init__(self, impl):
        self.impl = impl

    def __call__(self, *args):
        return self.impl(*args)


class FakeVolume:
    """Just enough of kernel32 and msvcrt for the scoped-file walk."""

    def __init__(self, backing: Path, drive_type: int = 3):
        self.backing = backing
        self.drive_type = drive_type
        self.entries: dict[str, Entry] = {}
        self.calls: list[tuple] = []
        self.handles: dict[int, str] = {}
        self.closed: list[int] = []
        self.deleted: list[str] = []
        self.last_error = 0
        self.fail: set[str] = set()
        self.racing: set[str] = set()
        self._ids = itertools.count(100)
        self.GetDriveTypeW = _Fn(lambda _root: self.drive_type)
        self.CreateFileW = _Fn(self._create_file)
        self.GetFileInformationByHandleEx = _Fn(self._attribute_tag)
        self.GetFileInformationByHandle = _Fn(self._handle_info)
        self.SetFileInformationByHandle = _Fn(self._set_info)
        self.CloseHandle = _Fn(self._close)

    def add(self, path: PureWindowsPath, *, directory: bool = False, **fields):
        contents = fields.pop("contents", b"loader")
        self.entries[str(path)] = Entry(directory, index=next(self._ids), **fields)
        if not directory:
            self.real(str(path)).write_bytes(contents)

    def tree(self, leaf: PureWindowsPath | None = LOADER, **leaf_fields):
        for parent in reversed(LOADER.parents[:-1]):
            self.add(parent, directory=True)
        if leaf is not None:
            self.add(leaf, **leaf_fields)

    def real(self, name: str) -> Path:
        return self.backing / str(abs(hash(name)))

    def _create_file(self, name, access, share, _sa, disposition, flags, _tmpl):
        self.calls.append((name, access, share, disposition, flags))
        entry = self.entries.get(name)
        if entry is not None and entry.error:
            self.last_error = entry.error
            return INVALID_HANDLE
        if entry is None:
            if disposition != CREATE_NEW:
                self.last_error = 3
                return INVALID_HANDLE
            entry = self.entries[name] = Entry(False, index=next(self._ids))
            self.real(name).write_bytes(b"")
        elif disposition == CREATE_NEW:
            self.last_error = 80
            return INVALID_HANDLE
        handle = next(self._ids)
        self.handles[handle] = name
        return handle

    def _attribute_tag(self, handle, kind, info, _size):
        assert kind == 9  # FileAttributeTagInfo
        if "attribute_tag" in self.fail:
            self.last_error = 6
            return 0
        entry = self.entries[self.handles[handle]]
        info._obj.attributes = (DIRECTORY if entry.directory else 0) | entry.attributes
        return 1

    def _handle_info(self, handle, info):
        if "handle_info" in self.fail:
            self.last_error = 6
            return 0
        entry = self.entries[self.handles[handle]]
        info._obj.volume = 0xABCD
        info._obj.links = entry.links
        info._obj.index_hi = 1
        info._obj.index_low = entry.index
        return 1

    def _set_info(self, handle, kind, value, _size):
        assert kind == 4  # FileDispositionInfo
        if "set_info" in self.fail:
            self.last_error = 5
            return 0
        assert value._obj.value
        name = self.handles[handle]
        del self.entries[name]
        self.deleted.append(name)
        return 1

    def _close(self, handle):
        self.closed.append(handle)
        return 1

    def open_osfhandle(self, handle, flags):
        if "osfhandle" in self.fail:
            raise OSError("no descriptor")
        mode = os.O_RDWR if flags & os.O_RDWR else os.O_RDONLY
        return os.open(self.real(self.handles[handle]), mode)

    def handle_of(self, path: PureWindowsPath) -> list[int]:
        return [h for h, name in self.handles.items() if name == str(path)]


@pytest.fixture
def volume(tmp_path, monkeypatch) -> FakeVolume:
    fake = FakeVolume(tmp_path)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: fake, raising=False)
    monkeypatch.setattr(
        ctypes, "get_last_error", lambda: fake.last_error, raising=False
    )
    monkeypatch.setattr(
        ctypes,
        "WinError",
        lambda code=None: OSError(code, f"winerror {code}"),
        raising=False,
    )
    monkeypatch.setattr(os, "O_BINARY", 0, raising=False)
    monkeypatch.setitem(
        sys.modules, "msvcrt", types.SimpleNamespace(open_osfhandle=fake.open_osfhandle)
    )

    def fake_mkdir(path, *_args, **_kwargs):
        if str(path) in fake.entries:
            raise FileExistsError(str(path))
        fake.add(PureWindowsPath(path), directory=True)
        if str(path) in fake.racing:
            # Another process created it first; ours reports the collision.
            raise FileExistsError(str(path))

    monkeypatch.setattr(os, "mkdir", fake_mkdir)
    return fake


def _open(path=LOADER, *, lifetime, **kwargs):
    kwargs.setdefault("writable", False)
    kwargs.setdefault("rollback_creation", None)
    kwargs.setdefault("remove_existing", None)
    return opencode_scope._open_windows_file(path, lifetime, **kwargs)


@pytest.mark.parametrize(
    ("path", "drive_type"),
    [(LOADER, 4), (PureWindowsPath("//server/share/claude-smart.js"), 3)],
    ids=["network-drive", "unc-path"],
)
def test_refuses_paths_off_a_local_fixed_drive(volume, path, drive_type):
    volume.drive_type = drive_type
    volume.tree()
    with ExitStack() as lifetime, pytest.raises(ValueError, match="local fixed drive"):
        _open(path, lifetime=lifetime)
    assert volume.calls == []


def test_read_walks_every_ancestor_without_following_redirects(volume):
    volume.tree(contents=b"generated loader")
    with ExitStack() as lifetime:
        source, identity = _open(lifetime=lifetime)
        assert source.read() == b"generated loader"
        directories = volume.calls[:-1]
    entry = volume.entries[str(LOADER)]
    assert identity == f"{0xABCD}:{(1 << 32) | entry.index}"
    assert [call[0] for call in directories] == [
        str(parent) for parent in reversed(LOADER.parents[:-1])
    ]
    for _name, access, share, disposition, flags in directories:
        # Directory data access makes Windows enforce the no-rename sharing.
        assert (access, share, disposition) == (DIRECTORY_ACCESS, 0x1, OPEN_EXISTING)
        assert flags == OPEN_REPARSE_POINT | BACKUP_SEMANTICS
    # A read may share with the installer's writer, but never with deletion.
    assert volume.calls[-1][1:] == (READ, 0x3, OPEN_EXISTING, OPEN_REPARSE_POINT)
    directory_handles = [h for h, n in volume.handles.items() if n != str(LOADER)]
    assert sorted(volume.closed) == sorted(directory_handles)


@pytest.mark.parametrize("where", ["ancestor", "leaf"])
def test_reparse_points_are_refused_and_their_handle_closed(volume, where):
    volume.tree()
    redirected = LOADER.parent if where == "ancestor" else LOADER
    volume.entries[str(redirected)].attributes = REPARSE_POINT
    with ExitStack() as lifetime, pytest.raises(ValueError, match="redirects"):
        _open(lifetime=lifetime, writable=True)
    assert set(volume.handle_of(redirected)) <= set(volume.closed)
    if where == "ancestor":
        assert str(LOADER) not in [call[0] for call in volume.calls]


def test_a_directory_at_the_leaf_is_refused(volume):
    volume.tree(leaf=None)
    volume.add(LOADER, directory=True)
    with ExitStack() as lifetime, pytest.raises(ValueError, match="redirects"):
        _open(lifetime=lifetime)


def test_a_hard_linked_leaf_is_refused_and_closed(volume):
    volume.tree(links=2)
    with ExitStack() as lifetime, pytest.raises(ValueError, match="unlinked"):
        _open(lifetime=lifetime, writable=True)
    assert volume.handle_of(LOADER)[0] in volume.closed


def test_read_of_a_missing_ancestor_creates_nothing(volume):
    volume.add(PureWindowsPath("C:/Users"), directory=True)
    with ExitStack() as lifetime, pytest.raises(FileNotFoundError):
        _open(lifetime=lifetime)
    assert list(volume.entries) == ["C:\\Users"]


def test_creation_builds_the_chain_and_rollback_deletes_by_handle(volume):
    volume.add(PureWindowsPath("C:/Users"), directory=True)
    # One ancestor appears concurrently: creation tolerates losing that race.
    volume.racing.add(str(ROOT))
    created: list = []
    with ExitStack() as lifetime:
        source, _ = _open(lifetime=lifetime, writable=True, rollback_creation=created)
        source.write(b"new loader")
        source.flush()
        assert volume.real(str(LOADER)).read_bytes() == b"new loader"
        leaf_call = volume.calls[-1]
        assert leaf_call[1:4] == (READ_WRITE | DELETE, 0x1, CREATE_NEW)
        created[0]()
    assert volume.deleted == [str(LOADER)]
    assert str(LOADER.parent) in volume.entries


def test_creation_over_an_existing_leaf_raises_file_exists(volume):
    volume.tree()
    with ExitStack() as lifetime, pytest.raises(FileExistsError):
        _open(lifetime=lifetime, writable=True, rollback_creation=[])


def test_removal_requests_delete_access_and_reports_failure(volume):
    volume.tree()
    removals: list = []
    with ExitStack() as lifetime:
        _open(lifetime=lifetime, writable=True, remove_existing=removals)
        assert volume.calls[-1][1:4] == (READ_WRITE | DELETE, 0x1, OPEN_EXISTING)
        volume.fail.add("set_info")
        with pytest.raises(OSError, match="winerror 5"):
            removals[0]()
    assert str(LOADER) in volume.entries


def test_unexpected_open_errors_surface_as_windows_errors(volume):
    volume.tree()
    volume.entries[str(LOADER)].error = 32  # sharing violation
    with ExitStack() as lifetime, pytest.raises(OSError, match="winerror 32"):
        _open(lifetime=lifetime)


@pytest.mark.parametrize("failure", ["attribute_tag", "handle_info", "osfhandle"])
def test_a_failed_inspection_closes_the_handle_it_opened(volume, failure):
    volume.tree()
    volume.fail.add(failure)
    with ExitStack() as lifetime, pytest.raises(OSError):
        _open(lifetime=lifetime)
    opened = volume.handle_of(LOADER) or list(volume.handles)
    assert opened[-1] in volume.closed
