"""Shared fixtures for claude-smart tests."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# npm installs the pinned vendor after the PyPI baseline with --no-deps.
# CI materializes that same bundle: test it consistently in this process too,
# rather than mixing old PyPI imports with strict-vendor subprocesses.
_vendor = Path(__file__).resolve().parents[1] / "plugin/vendor/reflexio"
if (_vendor / "reflexio").is_dir():
    sys.path.insert(0, str(_vendor))


@pytest.fixture
def session_dir(tmp_path, monkeypatch):
    """Redirect the state dir to a per-test tmp path."""
    monkeypatch.setenv("CLAUDE_SMART_STATE_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def clear_install_environment(monkeypatch, tmp_path):
    """Keep live account paths out of isolated installs."""
    # Isolated HOME subprocesses must never inherit a live Orca/Codex account.
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("CLAUDE_SMART_STATE_DIR", raising=False)
    # Existing per-agent install tests exercise worker diagnostics and rollback.
    # Guided end-to-end tests remove this internal coordinator setting explicitly.
    monkeypatch.setenv("CLAUDE_SMART_INSTALL_CHILD", "1")
    monkeypatch.delenv("CLAUDE_SMART_DEFER_SHARED_SERVICES", raising=False)
    from claude_smart import hook_log

    monkeypatch.setattr(hook_log, "_LOG_PATH", tmp_path / "hook.log")


@pytest.fixture(autouse=True)
def clear_reflexio_connection_env(monkeypatch, tmp_path):
    """Keep managed-service connection settings from leaking between tests."""
    from claude_smart import env_config

    monkeypatch.setattr(
        env_config, "CLAUDE_SMART_ENV_PATH", tmp_path / ".claude-smart" / ".env"
    )
    monkeypatch.delenv("REFLEXIO_URL", raising=False)
    monkeypatch.delenv("DASHBOARD_PORT", raising=False)
    monkeypatch.delenv("CLAUDE_SMART_DASHBOARD_URL", raising=False)
    monkeypatch.delenv("REFLEXIO_API_KEY", raising=False)
    monkeypatch.delenv("REFLEXIO_USER_ID", raising=False)
    monkeypatch.delenv("CLAUDE_SMART_READ_ONLY", raising=False)
    # Admission publishes these process-owned fields in real startup tests.
    # Record even an initially absent key so teardown also removes new writes.
    for name in (
        "REFLEXIO_NATIVE_CLI_MODEL",
        "CLAUDE_SMART_USE_LOCAL_CLI",
        "CLAUDE_SMART_CLI_MODEL",
        "CLAUDE_SMART_CLI_PATH",
    ):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.delenv("CLAUDE_SMART_USE_LOCAL_EMBEDDING", raising=False)
    monkeypatch.delenv("CLAUDE_SMART_OPENCODE_PATH", raising=False)
    monkeypatch.delenv("CLAUDE_SMART_OPENCODE_MODEL", raising=False)
    monkeypatch.delenv("CLAUDE_SMART_LEARNING_PROVIDER", raising=False)
    monkeypatch.delenv("CLAUDE_SMART_LEARNING_MODEL", raising=False)


@pytest.fixture(autouse=True)
def reset_runtime_host(monkeypatch):
    """Keep host-specific tests from leaking runtime state."""
    from claude_smart import runtime

    monkeypatch.delenv("CLAUDE_SMART_HOST", raising=False)
    runtime.set_host(runtime.HOST_CLAUDE_CODE)
    yield
    runtime.set_host(runtime.HOST_CLAUDE_CODE)


@pytest.fixture(autouse=True)
def no_background_publish_process(monkeypatch):
    """Unit tests must not start a real worker against inherited account routing."""
    from claude_smart import publish_outbox

    monkeypatch.setattr(publish_outbox, "_spawn_worker", lambda _token: None)


@pytest.fixture(autouse=True)
def no_live_tuner_requests(monkeypatch):
    """Tuner requests must not reach a backend left running on this machine."""
    from claude_smart import tuner

    def unreachable(method, path, body=None, **_kwargs):
        raise tuner._Unreachable("tests do not reach a live backend")

    monkeypatch.setattr(tuner, "_request", unreachable)
