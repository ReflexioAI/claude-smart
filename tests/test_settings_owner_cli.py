"""The prepared-runtime settings entrypoint and its Windows embedding preflight.

The Node installer runs ``python -m claude_smart.env_config <command>`` and
branches on the exit code, so the request validation and the exit-code mapping
are a contract with ``bin/``, independent of how the edit itself is made.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from claude_smart import env_config
from claude_smart.env_config import (
    SettingsBusyError,
    SettingsConflictError,
    SettingsPreflightError,
)


@pytest.fixture
def owner(monkeypatch):
    """Record the edit the entrypoint would perform instead of performing it."""
    calls: list[tuple] = []
    monkeypatch.setattr(
        env_config,
        "update_settings",
        lambda updates, expected: calls.append(("update", updates, expected)),
    )
    monkeypatch.setattr(
        env_config,
        "publish_install",
        lambda *args, **kwargs: calls.append(("install", args, kwargs)),
    )
    return calls


def _main(monkeypatch, capsys, arguments, request=None):
    payload = b"" if request is None else json.dumps(request).encode()
    stdin = io.TextIOWrapper(io.BytesIO(payload))
    monkeypatch.setattr(sys, "stdin", stdin)
    code = env_config.main(arguments)
    out, err = capsys.readouterr()
    return code, out, err


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["unknown"],
        ["publish", "extra"],
        ["publish-install", "--check-windows-embedding"],
        ["publish-prepared-install", "--other"],
    ],
)
def test_unknown_invocations_print_usage(monkeypatch, capsys, owner, arguments):
    code, out, err = _main(monkeypatch, capsys, arguments)
    assert (code, out) == (2, "")
    assert err.startswith("Usage: python -m claude_smart.env_config")
    assert owner == []


def test_bootstrap_repair_reports_the_added_defaults(monkeypatch, capsys):
    monkeypatch.setattr(env_config, "repair_bootstrap_env", lambda: ["A", "B"])
    code, out, _ = _main(monkeypatch, capsys, ["bootstrap-repair"])
    assert code == 0
    assert json.loads(out) == {"ok": True, "added": ["A", "B"]}


def test_publish_passes_the_confirmed_edit(monkeypatch, capsys, owner):
    request = {"updates": {"K": "v"}, "expected": {"K": None}}
    code, out, _ = _main(monkeypatch, capsys, ["publish"], request)
    assert (code, json.loads(out)) == (0, {"ok": True, "added": []})
    assert owner == [("update", {"K": "v"}, {"K": None})]


@pytest.mark.parametrize(
    ("arguments", "loader", "prepared", "check"),
    [
        (["publish-install"], False, False, False),
        (["publish-prepared-install"], True, True, False),
        (["publish-prepared-install", "--check-windows-embedding"], False, True, True),
    ],
)
def test_install_publication_options(
    monkeypatch, capsys, owner, arguments, loader, prepared, check
):
    request = {"updates": {"K": "v"}, "snapshot": "s", "legacy": {}}
    if loader:
        request["opencode_loader"] = {"path": "/p"}
    code, _, _ = _main(monkeypatch, capsys, arguments, request)
    assert code == 0
    assert owner == [
        (
            "install",
            ({"K": "v"}, "s", {}),
            {
                "prepared": prepared,
                "check_windows_embedding": check,
                "opencode_loader": {"path": "/p"} if loader else None,
            },
        )
    ]


@pytest.mark.parametrize(
    ("arguments", "request_"),
    [
        (["publish"], ["not", "a", "mapping"]),
        (["publish"], {"updates": {}}),
        (["publish"], {"updates": {}, "expected": {}, "extra": 1}),
        (["publish-install"], {"updates": {}, "expected": {}}),
        # Only prepared installs may carry an OpenCode loader edit.
        (
            ["publish-install"],
            {"updates": {}, "snapshot": "", "legacy": {}, "opencode_loader": {}},
        ),
    ],
    ids=["not-a-mapping", "missing-field", "extra-field", "wrong-shape", "loader"],
)
def test_malformed_requests_are_refused_before_any_edit(
    monkeypatch, capsys, owner, arguments, request_
):
    code, out, err = _main(monkeypatch, capsys, arguments, request_)
    assert (code, out) == (1, "")
    assert "single-line UTF-8" in err
    assert owner == []


def test_invalid_json_is_refused(monkeypatch, capsys, owner):
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"{")))
    assert env_config.main(["publish"]) == 1
    assert owner == []


@pytest.mark.parametrize(
    ("error", "code", "message"),
    [
        (SettingsConflictError("changed meanwhile"), 73, "changed meanwhile"),
        (SettingsBusyError("another edit"), 75, "another edit"),
        (SettingsPreflightError(81), 81, "failed prepared SDK validation"),
        (SettingsPreflightError(77), 77, None),
        (OSError("disk"), 1, "check file access"),
        (TypeError("bad value"), 1, "check file access"),
    ],
    ids=["conflict", "busy", "native-target", "embedding", "os-error", "type-error"],
)
def test_failures_map_to_the_installer_exit_codes(
    monkeypatch, capsys, error, code, message
):
    def fail(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(env_config, "update_settings", fail)
    request = {"updates": {}, "expected": {}}
    result, out, err = _main(monkeypatch, capsys, ["publish"], request)
    assert (result, out) == (code, "")
    if message is None:
        assert err == ""
    else:
        assert message in err


@pytest.fixture
def staged(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "plugin"
    root.mkdir()
    monkeypatch.chdir(root)
    settings = tmp_path / "account" / "staged-settings"
    settings.parent.mkdir()
    settings.write_text("")
    return settings


def _fake_run(monkeypatch, outcome):
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        if isinstance(outcome, BaseException):
            raise outcome
        return subprocess.CompletedProcess(command, outcome)

    monkeypatch.setattr(env_config.subprocess, "run", run)
    return calls


def test_windows_embedding_check_runs_the_bundled_owner_on_the_staged_file(
    staged, monkeypatch
):
    calls = _fake_run(monkeypatch, 0)
    env_config._verify_staged_windows_embedding(staged)
    [(command, kwargs)] = calls
    assert command[1:] == [
        "-I",
        str(Path.cwd() / "scripts/backend-inference-owner.py"),
        "--validate-windows-embedding",
    ]
    assert kwargs["cwd"] == staged.parent
    assert kwargs["env"]["REFLEXIO_ENV_FILE"] == str(staged)
    assert kwargs["timeout"] == 15


@pytest.mark.parametrize("entry", ["file", "dangling-link"])
def test_windows_embedding_check_refuses_a_shadowing_working_directory_file(
    staged, monkeypatch, entry
):
    shadow = Path.cwd() / ".env"
    if entry == "file":
        shadow.write_text("")
    else:
        shadow.symlink_to(Path.cwd() / "missing")
    calls = _fake_run(monkeypatch, 0)
    with pytest.raises(SettingsPreflightError) as raised:
        env_config._verify_staged_windows_embedding(staged)
    assert raised.value.code == 79
    assert calls == []


@pytest.mark.parametrize(
    ("outcome", "code"),
    [
        (subprocess.TimeoutExpired("owner", 15), 78),
        (OSError("cannot start"), 76),
        (77, 77),
        (1, 76),
    ],
    ids=["timeout", "spawn-failure", "embedding-unavailable", "other-failure"],
)
def test_windows_embedding_check_failure_codes(staged, monkeypatch, outcome, code):
    _fake_run(monkeypatch, outcome)
    with pytest.raises(SettingsPreflightError) as raised:
        env_config._verify_staged_windows_embedding(staged)
    assert raised.value.code == code


@pytest.mark.parametrize("value", ["2000", "  250  "])
def test_row_limit_default_honours_an_explicit_override(monkeypatch, value):
    monkeypatch.setenv("REFLEXIO_ROW_LIMIT_INTERACTIONS", value)
    assert (
        env_config._resolve_local_env_default("REFLEXIO_ROW_LIMIT_INTERACTIONS", "500")
        == value.strip()
    )


def test_row_limit_override_must_be_a_single_line(monkeypatch):
    monkeypatch.setenv("REFLEXIO_ROW_LIMIT_INTERACTIONS", "1\n2")
    with pytest.raises(ValueError, match="Invalid local environment default"):
        env_config._resolve_local_env_default("REFLEXIO_ROW_LIMIT_INTERACTIONS", "500")


def test_other_defaults_ignore_the_environment(monkeypatch):
    monkeypatch.setenv("CLAUDE_SMART_READ_ONLY", "1")
    assert env_config._resolve_local_env_default("CLAUDE_SMART_READ_ONLY", "0") == "0"
