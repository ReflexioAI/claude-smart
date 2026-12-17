"""Admission and launcher binding in ``claude_smart.native_selection``.

These are the refusals that keep a backend from starting with an ambiguous,
retired or changed native learning target, and the Windows launcher rules,
checked in process with the SDK resolvers replaced where a real CLI would be
needed.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from claude_smart import native_selection
from claude_smart.env_config import NATIVE_SELECTION_CONFIRMED_COMMENT
from claude_smart.native_selection import LearningSelectionError

pytest.importorskip("reflexio.opencode_executable")

from reflexio import opencode_executable  # noqa: E402
from reflexio.server.llm import _native_model_ref  # noqa: E402
from reflexio.server.llm.providers import native_cli_provider  # noqa: E402

EXECUTABLE_ENV = _native_model_ref.PLUGIN_OPENCODE_EXECUTABLE_ENV


class _OsAs:
    """The real ``os`` module, reporting another platform name."""

    def __init__(self, name: str):
        self.name = name

    def __getattr__(self, attribute):
        return getattr(os, attribute)


@pytest.fixture(autouse=True)
def posix(monkeypatch):
    """Pin the launcher rules to POSIX unless a test asks for ``windows``.

    The SDK executable binding written by ``configure_opencode_launcher`` is
    registered so teardown removes it; the SDK fingerprints that variable.
    """
    monkeypatch.setattr(native_selection, "os", _OsAs("posix"))
    monkeypatch.setenv(EXECUTABLE_ENV, "")
    monkeypatch.delenv(EXECUTABLE_ENV)


@pytest.fixture
def windows(monkeypatch, posix):
    monkeypatch.setattr(native_selection, "os", _OsAs("nt"))


@pytest.fixture
def plugin(tmp_path, monkeypatch) -> Path:
    """A prepared runtime whose interpreter lives at ``plugin/.venv``."""
    root = tmp_path / "plugin"
    root.mkdir()
    monkeypatch.setattr(sys, "prefix", str(root / ".venv"))
    return root


def _prepare(plugin: Path, receipt: object) -> None:
    (plugin / "guide-prepared-runtime").write_text("runtime")
    (plugin / "guide-native-launcher").write_text(
        receipt if isinstance(receipt, str) else json.dumps(receipt)
    )


def _resolver(mapping: dict[str, str | None]):
    """``resolve_executable`` for named choices; unknown ones are absent."""

    def resolve(choice: str) -> Path:
        target = mapping.get(choice)
        if target is None:
            raise opencode_executable.OpenCodeCLIError("missing")
        return Path(target)

    return resolve


def test_prepared_launcher_requires_the_setup_interpreter(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "python"))
    with pytest.raises(LearningSelectionError, match="setup interpreter"):
        native_selection._write_prepared_launcher({"host": "codex"})
    assert list(tmp_path.iterdir()) == []


def test_prepared_launcher_never_replaces_an_existing_receipt(plugin):
    native_selection._write_prepared_launcher({"host": "codex", "executable": "/a"})
    with pytest.raises(FileExistsError):
        native_selection._write_prepared_launcher({"host": "codex", "executable": "/b"})
    receipt = json.loads((plugin / "guide-native-launcher").read_text())
    assert receipt == {"host": "codex", "executable": "/a"}


def test_default_launcher_rejects_unknown_hosts_and_skips_missing_clis(
    plugin, monkeypatch
):
    with pytest.raises(LearningSelectionError, match="known host"):
        native_selection.record_default_launcher("opencode")
    monkeypatch.setattr(native_cli_provider, "_resolve_cli_path", lambda _host: None)
    native_selection.record_default_launcher("codex")
    assert not (plugin / "guide-native-launcher").exists()


def test_opencode_default_selection_reports_absence(monkeypatch):
    monkeypatch.setattr(opencode_executable, "resolve_executable", _resolver({}))
    with pytest.raises(LearningSelectionError, match="could not be selected"):
        native_selection._resolve_opencode()


def test_windows_opencode_discovery_prefers_cmd_then_exe_per_path_entry(
    tmp_path, monkeypatch, windows
):
    empty, first, second = (tmp_path / name for name in ("empty", "first", "second"))
    for directory in (empty, first, second):
        directory.mkdir()
    (first / "opencode").touch()
    (first / "opencode.exe").touch()
    (first / "opencode.cmd").touch()
    (second / "opencode.cmd").touch()
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, (empty, first, second))))
    tried: list[str] = []

    def resolve(choice: str) -> Path:
        tried.append(choice)
        return Path(choice)

    monkeypatch.setattr(opencode_executable, "resolve_executable", resolve)
    assert native_selection._resolve_opencode() == str(first / "opencode.cmd")
    assert tried == [str(first / "opencode.cmd")]


def test_windows_opencode_refuses_an_extensionless_executable(monkeypatch, windows):
    monkeypatch.setattr(
        opencode_executable,
        "resolve_executable",
        _resolver({"C:/tools/opencode": "C:/tools/opencode"}),
    )
    with pytest.raises(LearningSelectionError, match="Select the OpenCode executable"):
        native_selection._resolve_opencode("C:/tools/opencode")


@pytest.mark.parametrize("character", list('%!^&|<>"'))
def test_windows_batch_launcher_paths_must_quote_safely(
    monkeypatch, windows, character
):
    selection = f"C:/tools{character}x/opencode.cmd"
    monkeypatch.setattr(
        opencode_executable, "resolve_executable", _resolver({selection: selection})
    )
    with pytest.raises(LearningSelectionError, match="quoted safely"):
        native_selection._resolve_opencode(selection)


def test_windows_plain_batch_launcher_is_accepted(monkeypatch, windows):
    selection = "C:/Program Files/opencode/opencode.cmd"
    monkeypatch.setattr(
        opencode_executable, "resolve_executable", _resolver({selection: selection})
    )
    assert native_selection._resolve_opencode(selection) == str(Path(selection))


def test_adopted_opencode_launcher_requires_an_absolute_unchanged_executable(
    plugin, tmp_path, monkeypatch
):
    selection, real, other = (
        str(tmp_path / name / "opencode") for name in ("bin", "real", "other")
    )
    with pytest.raises(LearningSelectionError, match="absolute OpenCode"):
        native_selection.record_adopted_opencode_launcher("opencode")
    monkeypatch.setattr(
        opencode_executable, "resolve_executable", _resolver({selection: real})
    )
    with pytest.raises(LearningSelectionError, match="launcher changed"):
        native_selection.record_adopted_opencode_launcher(selection, other)
    assert not (plugin / "guide-native-launcher").exists()
    native_selection.record_adopted_opencode_launcher(selection, real)
    assert json.loads((plugin / "guide-native-launcher").read_text()) == {
        "host": "opencode",
        "selection": selection,
        "executable": real,
    }


@pytest.mark.parametrize(
    ("prepared", "receipt"),
    [
        (False, None),
        (True, {"host": "codex", "selection": "/opt/opencode"}),
        (True, {"host": "opencode", "selection": 7}),
        (True, {"host": "opencode", "selection": "/opt/other"}),
    ],
    ids=["unprepared", "other-host", "non-string", "other-selection"],
)
def test_explicit_opencode_selection_without_its_binding_is_left_alone(
    plugin, monkeypatch, prepared, receipt
):
    if prepared:
        _prepare(plugin, receipt)
    monkeypatch.setenv(EXECUTABLE_ENV, "stale")
    monkeypatch.setenv("CLAUDE_SMART_CLI_PATH", "/opt/opencode")
    monkeypatch.setattr(opencode_executable, "resolve_executable", _resolver({}))
    native_selection.configure_opencode_launcher(plugin)
    # The stale SDK binding is withdrawn; the user's explicit path is kept.
    assert EXECUTABLE_ENV not in os.environ
    assert os.environ["CLAUDE_SMART_CLI_PATH"] == "/opt/opencode"


@pytest.mark.parametrize(
    "receipt", ["{not json", {"host": "opencode", "selection": "/opt/opencode"}]
)
def test_unreadable_opencode_binding_requires_setup(plugin, monkeypatch, receipt):
    _prepare(plugin, receipt)
    monkeypatch.setenv("CLAUDE_SMART_CLI_PATH", "/opt/opencode")
    monkeypatch.setattr(
        opencode_executable,
        "resolve_executable",
        _resolver({"/opt/opencode": "/opt/opencode"}),
    )
    with pytest.raises(LearningSelectionError, match="Rerun Claude Smart setup"):
        native_selection.configure_opencode_launcher(plugin)
    assert EXECUTABLE_ENV not in os.environ


def test_unselected_opencode_uses_the_default_executable(plugin, tmp_path, monkeypatch):
    executable = str(tmp_path / "bin" / "opencode")
    monkeypatch.delenv("CLAUDE_SMART_CLI_PATH", raising=False)
    monkeypatch.setattr(
        opencode_executable, "resolve_executable", _resolver({"opencode": executable})
    )
    native_selection.configure_opencode_launcher(plugin)
    assert os.environ[EXECUTABLE_ENV] == executable
    assert os.environ["CLAUDE_SMART_CLI_PATH"] == executable


def test_windows_batch_opencode_runs_through_the_bundled_adapter(
    plugin, monkeypatch, windows
):
    monkeypatch.delenv("CLAUDE_SMART_CLI_PATH", raising=False)
    batch = str(plugin / "npm" / "opencode.cmd")
    (plugin / "npm").mkdir()
    (plugin / "npm" / "opencode.cmd").touch()
    monkeypatch.setenv("PATH", str(plugin / "npm"))
    monkeypatch.setattr(
        opencode_executable, "resolve_executable", _resolver({batch: batch})
    )
    with pytest.raises(LearningSelectionError, match="bundled OpenCode launcher"):
        native_selection.configure_opencode_launcher(plugin)
    adapter = plugin / "scripts" / "opencode-claude-compat.cmd"
    adapter.parent.mkdir()
    adapter.touch()
    native_selection.configure_opencode_launcher(plugin)
    # The SDK learns the real batch file; the CLI path is the quoting adapter.
    assert os.environ[EXECUTABLE_ENV] == batch
    assert os.environ["CLAUDE_SMART_CLI_PATH"] == str(adapter)


@pytest.mark.parametrize(
    "receipt",
    [
        "{not json",
        {"executable": "/x"},
        {"host": "codex", "executable": "relative/codex"},
    ],
    ids=["corrupt", "no-host", "relative"],
)
def test_unusable_prepared_launcher_requires_setup(plugin, monkeypatch, receipt):
    _prepare(plugin, receipt)
    monkeypatch.delenv("CLAUDE_SMART_CLI_PATH", raising=False)
    with pytest.raises(LearningSelectionError, match="Rerun Claude Smart setup"):
        native_selection.use_prepared_launcher(plugin, "codex")


def test_prepared_launcher_appends_when_no_cli_competes(plugin, tmp_path, monkeypatch):
    launcher = tmp_path / "shims" / "codex"
    _prepare(plugin, {"host": "codex", "executable": str(launcher)})
    monkeypatch.delenv("CLAUDE_SMART_CLI_PATH", raising=False)
    monkeypatch.setenv("PATH", "/usr/bin")
    found = iter([None, str(launcher)])
    monkeypatch.setattr(
        native_cli_provider, "_resolve_cli_path", lambda _h: next(found)
    )
    native_selection.use_prepared_launcher(plugin, "codex")
    assert os.environ["PATH"] == os.pathsep.join(["/usr/bin", str(launcher.parent)])


def test_prepared_launcher_restores_an_absent_path_on_failure(
    plugin, tmp_path, monkeypatch
):
    _prepare(plugin, {"host": "codex", "executable": str(tmp_path / "codex")})
    monkeypatch.delenv("CLAUDE_SMART_CLI_PATH", raising=False)
    monkeypatch.delenv("PATH", raising=False)
    monkeypatch.setattr(native_cli_provider, "_resolve_cli_path", lambda _h: None)
    with pytest.raises(LearningSelectionError, match="Rerun Claude Smart setup"):
        native_selection.use_prepared_launcher(plugin, "codex")
    assert "PATH" not in os.environ


@pytest.fixture
def saved(tmp_path, monkeypatch):
    """Write the saved settings file the backend reads."""
    path = tmp_path / "reflexio-settings"
    monkeypatch.setenv("REFLEXIO_ENV_FILE", str(path))
    monkeypatch.delenv("REFLEXIO_NATIVE_CLI_MODEL", raising=False)
    monkeypatch.delenv("CLAUDE_SMART_OPENCODE_VARIANT", raising=False)
    monkeypatch.setattr(native_selection, "_has_saved_sonnet_pin", lambda: False)

    def write(*lines: str) -> None:
        path.write_text("\n".join(lines) + "\n")

    return write


def test_conflicting_saved_targets_are_refused(saved):
    saved(
        "REFLEXIO_NATIVE_CLI_MODEL=local-cli/codex",
        "REFLEXIO_NATIVE_CLI_MODEL=local-cli/claude-code",
    )
    with pytest.raises(LearningSelectionError, match="ambiguous"):
        native_selection.admit_native_learning_target()


def test_saved_target_quoting_must_agree_with_the_sdk_reader(saved):
    # The plugin reads the raw text; dotenv strips the trailing comment.
    saved("REFLEXIO_NATIVE_CLI_MODEL=local-cli/codex # pinned")
    with pytest.raises(LearningSelectionError, match="quoting is ambiguous"):
        native_selection.admit_native_learning_target()


@pytest.mark.parametrize(
    ("lines", "admitted"),
    [
        ((), False),
        (("REFLEXIO_NATIVE_CLI_MODEL=",), False),
        ((NATIVE_SELECTION_CONFIRMED_COMMENT, "REFLEXIO_NATIVE_CLI_MODEL="), True),
    ],
    ids=["nothing-saved", "unconfirmed-empty", "confirmed-cloud"],
)
def test_empty_target_needs_a_confirmed_cloud_selection(saved, lines, admitted):
    saved(*lines)
    if admitted:
        assert native_selection.admit_native_learning_target() is None
    else:
        with pytest.raises(LearningSelectionError, match="Confirm a native"):
            native_selection.admit_native_learning_target()


def test_missing_sdk_interface_is_a_repair_instruction(saved, monkeypatch):
    saved("REFLEXIO_NATIVE_CLI_MODEL=local-cli/codex")
    monkeypatch.setitem(sys.modules, "dotenv", None)
    with pytest.raises(LearningSelectionError, match="Repair or update"):
        native_selection.admit_native_learning_target()


def test_saved_sonnet_pin_requires_an_explicit_model(saved, monkeypatch):
    saved("REFLEXIO_NATIVE_CLI_MODEL=local-cli/claude-code")
    monkeypatch.setattr(native_selection, "_has_saved_sonnet_pin", lambda: True)
    with pytest.raises(LearningSelectionError, match="Sonnet model pin"):
        native_selection.admit_native_learning_target()
    saved("REFLEXIO_NATIVE_CLI_MODEL=local-cli/claude-code/sonnet")
    target = native_selection.admit_native_learning_target()
    assert (target.host, target.model) == ("claude-code", "sonnet")


@pytest.mark.parametrize(
    "name", ["CLAUDE_SMART_OPENCODE_MODEL", "CLAUDE_SMART_OPENCODE_VARIANT"]
)
@pytest.mark.parametrize("where", ["environment", "saved"])
def test_retired_opencode_model_settings_are_refused(saved, monkeypatch, name, where):
    if where == "environment":
        saved("REFLEXIO_NATIVE_CLI_MODEL=local-cli/opencode")
        monkeypatch.setenv(name, "x")
    else:
        saved("REFLEXIO_NATIVE_CLI_MODEL=local-cli/opencode", f"{name}=x")
    with pytest.raises(LearningSelectionError, match=f"{name} has been retired"):
        native_selection.admit_native_learning_target()


def test_opencode_target_is_admitted_without_retired_settings(saved):
    saved("REFLEXIO_NATIVE_CLI_MODEL=local-cli/opencode/provider/model")
    target = native_selection.admit_native_learning_target()
    assert (target.host, target.model) == ("opencode", "provider/model")


class _Config:
    """``LocalConfigFile`` stand-in returning one stored document."""

    document: object = None
    legacy: str | None = None
    evidence = True

    def __init__(self, _path):
        if self.evidence:
            self.read_conversion_document_with_eligibility_evidence = self._evidence

    def _evidence(self):
        return self._read(), self.legacy

    def read_document_for_conversion(self):
        return self._read()

    def _read(self):
        if isinstance(self.document, BaseException):
            raise self.document
        return self.document


@pytest.mark.parametrize(
    ("document", "legacy", "evidence", "pinned"),
    [
        (FileNotFoundError(), None, True, False),
        ({"llm_config": "local-cli/claude-code/sonnet"}, None, True, False),
        (
            {"llm_config": {"generation": "local-cli/claude-code/sonnet"}},
            None,
            True,
            True,
        ),
        (
            {"llm_config": {"generation": "local-cli/claude-code/sonnet"}},
            None,
            False,
            True,
        ),
        (
            {"llm_config": {"should_run_model_name": False}},
            "local-cli/claude-code/sonnet",
            True,
            True,
        ),
        (
            {"llm_config": {"should_run_model_name": True}},
            "local-cli/claude-code/sonnet",
            True,
            False,
        ),
    ],
    ids=[
        "no-config",
        "roles-not-a-mapping",
        "role-pinned",
        "older-reader-pinned",
        "legacy-model-pinned",
        "legacy-model-inactive",
    ],
)
def test_saved_sonnet_pin_detection(
    tmp_path, monkeypatch, document, legacy, evidence, pinned
):
    from reflexio import config_file
    from reflexio.cli import paths

    config = type(
        "Config",
        (_Config,),
        {"document": document, "legacy": legacy, "evidence": evidence},
    )
    monkeypatch.setattr(config_file, "LocalConfigFile", config)
    monkeypatch.setattr(paths, "reflexio_home", lambda: tmp_path)
    assert native_selection._has_saved_sonnet_pin() is pinned


@pytest.mark.parametrize(
    ("argv", "call"),
    [
        (
            ["--record-default-launcher", "codex"],
            ("record_default_launcher", ("codex",)),
        ),
        (
            ["--record-adopted-opencode-launcher", "/opt/opencode", "/opt/real"],
            ("record_adopted_opencode_launcher", ("/opt/opencode", "/opt/real")),
        ),
        ([], ("admit_native_learning_target", ())),
    ],
)
def test_main_dispatches_and_maps_refusals_to_exit_three(
    monkeypatch, capsys, argv, call
):
    calls = []
    name, args = call
    monkeypatch.setattr(sys, "argv", ["native_selection", *argv])
    monkeypatch.setattr(native_selection, name, lambda *given: calls.append(given))
    assert native_selection.main() == 0
    assert calls == [args]

    def refuse(*_given):
        raise LearningSelectionError("refused for a reason")

    monkeypatch.setattr(native_selection, name, refuse)
    assert native_selection.main() == 3
    assert capsys.readouterr().err == "refused for a reason\n"
