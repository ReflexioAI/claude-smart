"""Regressions from the 0.3.0 Reflexio vendor jump (0.2.28 -> 0.2.30).

The bundled backend must keep opening ``reflexio.db``, probes must ignore cwd,
and the local embedding daemon must actually start.

claude-smart 0.3.0 bundled a Reflexio that resolves a null
``storage_config.db_path`` per org. When the shared ``reflexio.db`` held any
row another org had labelled, it refused to adopt the file and opened an
empty ``reflexio_claude-smart.db``, so existing installs looked wiped.
``backend-python-runner.py`` pins the path before the backend starts.

These tests run the real runner against the vendored Reflexio, because only
the vendored copy has the resolver that caused the regression. CI vendors it
before running pytest (``.github/workflows/integration.yml``).
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import runpy
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNNER = REPO_ROOT / "plugin" / "scripts" / "backend-python-runner.py"
BACKEND_SERVICE = REPO_ROOT / "plugin" / "scripts" / "backend-service.sh"
VENDOR = REPO_ROOT / "plugin" / "vendor" / "reflexio"
ORG = "claude-smart"


requires_vendor = pytest.mark.skipif(
    not (VENDOR / "reflexio" / "server").is_dir(),
    reason="plugin/vendor/reflexio is a pack-time artifact; vendor it to run",
)


def _supports_binding(vendor: Path) -> bool:
    source = vendor / "reflexio" / "local_instance.py"
    return (
        source.is_file() and "def prepare_local_sqlite_instance(" in source.read_text()
    )


BINDING_VENDOR = _supports_binding(VENDOR)
requires_binding_vendor = pytest.mark.skipif(
    not BINDING_VENDOR, reason="requires the saved-instance SDK bundle"
)


@pytest.fixture
def predecessor_sdk(monkeypatch):
    """Exercise historical permissive behavior on the actual predecessor."""
    source = os.environ.get("CLAUDE_SMART_TEST_PREDECESSOR_SDK")
    if source is None:
        if BINDING_VENDOR:
            pytest.fail(
                "The predecessor SDK source is required for legacy launcher scenarios"
            )
        return
    path = Path(source)
    assert (path / "reflexio" / "server").is_dir() and not _supports_binding(path)
    monkeypatch.setattr(sys.modules[__name__], "VENDOR", path)


@requires_vendor
@pytest.mark.parametrize("both_files", [True, False])
def test_undrained_selected_database_refuses_before_incompatible_config_publication(
    tmp_path, both_files, predecessor_sdk
):
    reader = subprocess.run(
        [
            sys.executable,
            "-P",
            "-c",
            "from reflexio.config_file import FILE_FORMAT_VERSION;print(FILE_FORMAT_VERSION)",
        ],
        env=_env(tmp_path),
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert reader.returncode == 0, reader.stderr
    current_generation = int(reader.stdout.strip().splitlines()[-1])
    if current_generation < 11:
        pytest.skip("Release bundle predates generation-11 storage admission")
    legacy = tmp_path / "data" / "reflexio.db"
    legacy.parent.mkdir()
    with sqlite3.connect(legacy) as conn:
        conn.execute(
            "CREATE TABLE _agent_runs(id TEXT PRIMARY KEY,org_id TEXT,status TEXT,committed_output TEXT)"
        )
        conn.execute(
            "CREATE TABLE _agent_run_finalization_receipts(run_id TEXT PRIMARY KEY)"
        )
        conn.execute(
            "INSERT INTO _agent_runs VALUES('old-run',?,'failed','{}')",
            (ORG if both_files else "foreign-org",),
        )
    if both_files:
        with sqlite3.connect(legacy.with_name(f"reflexio_{ORG}.db")):
            pass
    path = _config_file(tmp_path)
    path.parent.mkdir(parents=True)
    original = json.dumps(
        {
            "_reflexio_config_file": {"version": 10},
            "storage_config": {"type": "sqlite", "db_path": None},
            "pending_tool_call_config": {
                "enabled": False,
                "resume_claim_ttl_seconds": 1800,
            },
        }
    ).encode()
    path.write_bytes(original)
    result = _run_runner(tmp_path, "--claude-smart-backend=1")
    assert result.returncode != 0
    assert "startup stopped to preserve database identity" in result.stderr
    assert path.read_bytes() == original
    assert not (path.parent / ".config-migrations").exists()
    with sqlite3.connect(legacy) as conn:
        assert conn.execute(
            "SELECT status,committed_output FROM _agent_runs WHERE id='old-run'"
        ).fetchone() == ("failed", "{}")
        assert (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name='_agent_output_receipts'"
            ).fetchone()
            is None
        )
        # A real old writer's completed state, never repaired by admission.
        conn.execute("UPDATE _agent_runs SET status='finalized' WHERE id='old-run'")
    result = _run_runner(tmp_path, "--claude-smart-backend=1")
    assert result.returncode == 0, result.stderr
    document = json.loads(path.read_bytes())
    assert document["_reflexio_config_file"]["version"] == current_generation
    assert document["storage_config"]["db_path"] == str(legacy)


def _env(home: Path) -> dict[str, str]:
    env = os.environ.copy()
    for key in (
        "REFLEXIO_URL",
        "REFLEXIO_ENV_FILE",
        "REFLEXIO_LOG_DIR",
        "REFLEXIO_DEFAULT_ORG_ID",
    ):
        env.pop(key, None)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env.update(
        {
            "HOME": str(home),
            "BACKEND_PORT": str(port),
            "LITELLM_LOCAL_MODEL_COST_MAP": "true",
            "LOCAL_STORAGE_PATH": str(home / "data"),
            "OPENAI_API_KEY": "sk-placeholder-test",
            "PYTHONPATH": str(VENDOR),
        }
    )
    if not _supports_binding(VENDOR):
        env["REFLEXIO_DEFAULT_ORG_ID"] = ORG
    return env


def _config_file(home: Path) -> Path:
    return home / ".reflexio" / "configs" / f"config_{ORG}.json"


def _run_runner(home: Path, *metadata: str) -> subprocess.CompletedProcess[str]:
    # Exercise the actual backend-start preparation. Intercept only the final
    # CLI delegation, so no daemon is launched by this identity regression.
    return _run_selected_command(
        home, ["services", "start", "--only", "backend"], metadata, native_target=""
    )


def _run_selected_command(
    home: Path,
    args: list[str],
    metadata: tuple[str, ...],
    *,
    native_target: str | None = None,
):
    script = (
        "import runpy,sys\n"
        "runner = runpy.run_path(sys.argv[1])\n"
        "runner['main'].__globals__['runpy'].run_module = lambda *a, **k: None\n"
        "sys.argv = ['runner', *sys.argv[2:]]\n"
        "raise SystemExit(runner['main']())\n"
    )
    env = _env(home)
    if native_target is not None:
        # Database-identity scenarios explicitly use cloud learning. Docs/help
        # scenarios leave the choice absent and must never enter admission.
        env["REFLEXIO_NATIVE_CLI_MODEL"] = native_target
    env.pop("REFLEXIO_DEFAULT_ORG_ID", None)
    return subprocess.run(
        [sys.executable, "-P", "-c", script, str(RUNNER), *metadata, "--", *args],
        env=env,
        cwd=home,
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
    )


@pytest.mark.parametrize(
    ("exported", "saved", "exit_code"),
    [
        ("2", "", 78),
        (None, 'export CLAUDE_SMART_BACKEND_WORKERS="2" # workers\n', 78),
        (None, "CLAUDE_SMART_BACKEND_WORKERS=1 # default\n", 0),
        (None, "CLAUDE_SMART_BACKEND_WORKERS=2\nCLAUDE_SMART_BACKEND_WORKERS=1\n", 78),
        (None, "CLAUDE_SMART_BACKEND_WORKERS\nCLAUDE_SMART_BACKEND_WORKERS=2\n", 78),
        (None, "CLAUDE_SMART_BACKEND_WORKERS=\nCLAUDE_SMART_BACKEND_WORKERS=2\n", 0),
        ("1", "CLAUDE_SMART_BACKEND_WORKERS=2\n", 0),
        ("", "CLAUDE_SMART_BACKEND_WORKERS=2\n", 0),
    ],
)
@pytest.mark.parametrize("override_env_file", [False, True])
def test_worker_preflight_reads_dotenv_with_old_assignment_precedence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    override_env_file: bool,
    exported: str | None,
    saved: str,
    exit_code: int,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setting = "CLAUDE_SMART_BACKEND_WORKERS"
    if exported is None:
        monkeypatch.delenv(setting, raising=False)
    else:
        monkeypatch.setenv(setting, exported)
    dotenv = tmp_path / ".env"
    dotenv.write_text(saved)
    main = runpy.run_path(str(RUNNER))["main"]
    if override_env_file:
        default = tmp_path / "unrelated.env"
        default.write_text(
            "CLAUDE_SMART_BACKEND_WORKERS=invalid\n" if exit_code == 0 else ""
        )
        monkeypatch.setitem(main.__globals__, "CLAUDE_SMART_ENV_PATH", default)
        monkeypatch.setenv("REFLEXIO_ENV_FILE", str(dotenv))
    else:
        monkeypatch.setitem(main.__globals__, "CLAUDE_SMART_ENV_PATH", dotenv)
        monkeypatch.delenv("REFLEXIO_ENV_FILE", raising=False)
    for check in (
        "prepare_native_sdk_environment",
        "check_openclaw_configuration",
        "prepare_embedded_backend",
    ):
        monkeypatch.setitem(main.__globals__, check, lambda: None)
    monkeypatch.setattr(
        sys, "argv", ["runner", "--check-learning-model", "--embedded-backend"]
    )

    assert main() == exit_code
    assert (setting in capsys.readouterr().out) is bool(exit_code)
    assert dotenv.read_text() == saved


@requires_vendor
@pytest.mark.parametrize(
    ("mode", "exit_code", "message"),
    [
        ("launch", 1, "No generation provider available"),
        ("preflight", 3, "No generation provider available"),
        ("missing_sdk", 3, "The bundled Reflexio SDK lacks the embedded backend."),
    ],
)
def test_embedded_launcher_checks_readiness_before_starting_services(
    tmp_path: Path, mode: str, exit_code: int, message: str
):
    env = _env(tmp_path)
    env["REFLEXIO_NATIVE_CLI_MODEL"] = ""
    env["REFLEXIO_DEFAULT_ORG_ID"] = "obsolete-inherited-org"
    result = subprocess.run(
        [
            sys.executable,
            "-P",
            "-c",
            """import os
import runpy
import sys
from reflexio.cli import run_services
from reflexio.server.llm import model_defaults

mode = sys.argv[2]
if mode == "missing_sdk":
    del run_services.start_embedded_backend

def reject():
    assert "REFLEXIO_DEFAULT_ORG_ID" not in os.environ
    raise RuntimeError("No generation provider available")

model_defaults.validate_llm_availability = reject
main = runpy.run_path(sys.argv[1])["main"]
if mode == "launch":
    sys.argv = ["runner", "--claude-smart-backend=1", "--embedded-backend",
                "--", "services", "start", "--only", "backend"]
else:
    sys.argv = ["runner", "--check-learning-model", "--embedded-backend"]
raise SystemExit(main())
""",
            str(RUNNER),
            mode,
        ],
        env=env,
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == exit_code, result.stderr
    assert message in (result.stderr if mode == "launch" else result.stdout)
    assert not _config_file(tmp_path).exists()


@pytest.mark.parametrize("source", ["process", "file"])
def test_backend_refuses_retired_model_before_sdk_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    dotenv = tmp_path / ".env"
    dotenv.touch()
    monkeypatch.setenv("REFLEXIO_ENV_FILE", str(dotenv))
    monkeypatch.delenv("CLAUDE_SMART_LEARNING_MODEL", raising=False)
    monkeypatch.delenv("CLAUDE_SMART_CLI_MODEL", raising=False)
    if source == "process":
        monkeypatch.setenv("CLAUDE_SMART_CLI_MODEL", "private-retired-model")
    else:
        dotenv.write_text("CLAUDE_SMART_CLI_MODEL=private-retired-model\n")
    original = dotenv.read_bytes()

    prepare = runpy.run_path(str(RUNNER))["prepare_native_sdk_environment"]
    with pytest.raises(ValueError, match="CLAUDE_SMART_CLI_MODEL") as exc_info:
        prepare()

    assert "private-retired-model" not in str(exc_info.value)
    assert dotenv.read_bytes() == original


@pytest.mark.parametrize("source", ["process", "dotenv"])
@pytest.mark.parametrize(
    "old_name", ["CLAUDE_SMART_OPENCODE_VARIANT", "CLAUDE_SMART_OPENCODE_MODEL"]
)
def test_preflight_refuses_retired_opencode_selector_without_rewriting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str, old_name: str
) -> None:
    path = tmp_path / ".env"
    original = f"{old_name}=private-variant\n" if source == "dotenv" else ""
    path.write_text(original)
    monkeypatch.setenv("REFLEXIO_ENV_FILE", str(path))
    monkeypatch.setenv("CLAUDE_SMART_HOST", "opencode")
    monkeypatch.setenv("REFLEXIO_NATIVE_CLI_MODEL", "local-cli/opencode/#high")
    monkeypatch.delenv("CLAUDE_SMART_CLI_MODEL", raising=False)
    monkeypatch.delenv(old_name, raising=False)
    if source == "process":
        monkeypatch.setenv(old_name, "private-variant")
    prepare = runpy.run_path(str(RUNNER))["prepare_native_sdk_environment"]

    with pytest.raises(ValueError, match=f"{old_name} has been retired") as failure:
        prepare()

    assert "REFLEXIO_NATIVE_CLI_MODEL" in str(failure.value)
    assert "private-variant" not in str(failure.value)
    assert path.read_text() == original

    monkeypatch.setenv("REFLEXIO_NATIVE_CLI_MODEL", "")
    prepare()
    assert path.read_text() == original


def test_preflight_refuses_saved_opencode_path_followed_by_blank(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / ".env"
    original = (
        "CLAUDE_SMART_OPENCODE_PATH=/private/provider\nCLAUDE_SMART_OPENCODE_PATH=\n"
    )
    path.write_text(original)
    monkeypatch.setenv("REFLEXIO_ENV_FILE", str(path))
    monkeypatch.setenv("REFLEXIO_NATIVE_CLI_MODEL", "local-cli/opencode")
    monkeypatch.delenv("CLAUDE_SMART_CLI_MODEL", raising=False)
    monkeypatch.delenv("CLAUDE_SMART_OPENCODE_PATH", raising=False)
    prepare = runpy.run_path(str(RUNNER))["prepare_native_sdk_environment"]

    with pytest.raises(
        ValueError, match="CLAUDE_SMART_OPENCODE_PATH has been retired"
    ) as failure:
        prepare()

    assert "/private/provider" not in str(failure.value)
    assert path.read_text() == original


@requires_vendor
@requires_binding_vendor
@pytest.mark.parametrize(
    "pin_source",
    [
        "environment",
        "stored-role",
        "prepared-eligibility",
        "reenabled-eligibility",
        "reenabled-with-sonnet-role",
    ],
)
def test_learning_preflight_preserves_explicit_sonnet_pin(
    tmp_path: Path, pin_source: str
) -> None:
    env = _env(tmp_path)
    env.pop("CLAUDE_SMART_CLI_MODEL", None)
    env.pop("REFLEXIO_NATIVE_CLI_MODEL", None)
    env.update(
        REFLEXIO_ENV_FILE=str(tmp_path / ".env"),
        CLAUDE_SMART_HOST="claude-code",
        REFLEXIO_NATIVE_CLI_MODEL="local-cli/claude-code",
    )
    pin = "local-cli/claude-code/sonnet"
    config = _config_file(tmp_path)
    original = json.dumps({"llm_config": {"generation_model_name": pin}})
    if pin_source == "environment":
        env["REFLEXIO_NATIVE_CLI_MODEL"] = pin
    elif pin_source in {
        "prepared-eligibility",
        "reenabled-eligibility",
        "reenabled-with-sonnet-role",
    }:
        if (
            "read_conversion_document_with_eligibility_evidence"
            not in (VENDOR / "reflexio/config_file.py").read_text()
        ):
            pytest.skip("requires the eligibility-aware SDK bundle")
        roles = {
            "should_run_model_name": False
            if pin_source == "prepared-eligibility"
            else None
        }
        if pin_source == "reenabled-with-sonnet-role":
            roles["generation_model_name"] = pin
        original = json.dumps(
            {
                "_reflexio_config_file": {
                    "version": 18,
                    "legacy_eligibility_model": pin,
                },
                "storage_config": None,
                "llm_config": roles,
            }
        )
        config.parent.mkdir(parents=True)
        config.write_text(original)
    else:
        config.parent.mkdir(parents=True)
        config.write_text(original)

    def preflight() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-P", str(RUNNER), "--check-learning-model"],
            env=env,
            cwd=tmp_path,
            text=True,
            capture_output=True,
            check=False,
            timeout=30,
        )

    initial = preflight()
    if pin_source in {"environment", "reenabled-eligibility"}:
        assert initial.returncode == 0, initial.stdout + initial.stderr
    else:
        assert initial.returncode == 3, initial.stderr
        assert "local-cli/claude-code/sonnet" in initial.stdout
        assert config.read_text() == original
    env["REFLEXIO_NATIVE_CLI_MODEL"] = pin
    repaired = preflight()
    assert repaired.returncode == 0, repaired.stderr
    if pin_source != "environment":
        assert config.read_text() == original
    else:
        assert not config.exists()


@requires_vendor
@requires_binding_vendor
@pytest.mark.parametrize(
    "reference",
    [
        "local-cli/claude-code/sonnet",
        "local-cli/claude-code",
        "local-cli/codex",
        "local-cli/opencode/provider/model",
        "",
    ],
)
def test_backend_preserves_native_selection_through_worker_reload(
    tmp_path: Path, reference: str
) -> None:
    dotenv = tmp_path / ".env"
    original = (
        "# claude-smart: native learning confirmed v1\n" if not reference else ""
    ) + f"REFLEXIO_NATIVE_CLI_MODEL={reference}\n"
    dotenv.write_text(original)
    env = _env(tmp_path)
    for name in (
        "REFLEXIO_NATIVE_CLI_MODEL",
        "CLAUDE_SMART_CLI_MODEL",
        "CLAUDE_SMART_CLI_PATH",
        "CLAUDE_SMART_OPENCODE_PATH",
        "CLAUDE_SMART_USE_LOCAL_CLI",
        "CLAUDE_SMART_LEARNING_MODEL",
    ):
        env.pop(name, None)
    env.update(
        REFLEXIO_ENV_FILE=str(dotenv),
        CLAUDE_SMART_HOST="unrelated-coding-integration",
    )
    if reference.startswith("local-cli/opencode/"):
        executable = tmp_path / ("opencode.cmd" if os.name == "nt" else "opencode")
        executable.write_text(
            "@exit /b 0\n" if os.name == "nt" else "#!/bin/sh\nexit 0\n"
        )
        executable.chmod(0o755)
        env["PATH"] = os.pathsep.join((str(tmp_path), env.get("PATH", "")))
    result = subprocess.run(
        [
            sys.executable,
            "-P",
            "-c",
            """import runpy
import subprocess
import sys

runner = runpy.run_path(sys.argv[1])
runner["prepare_native_sdk_environment"]()
worker = '''
from reflexio.server.llm._native_model_ref import configured_native_model
target = configured_native_model()
print(target.reference if target else "disabled")
'''
subprocess.run([sys.executable, "-P", "-c", worker], check=True)
""",
            str(RUNNER),
        ],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=45,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == (reference or "disabled")
    assert dotenv.read_text() == original


def _opened_db_path(home: Path) -> str:
    """Open storage the way Reflexio's configurator does and report the file."""
    script = (
        "from reflexio.server.services.configurator.local_file_config_storage "
        "import LocalFileConfigStorage\n"
        "from reflexio.server.services.storage.sqlite_storage import SQLiteStorage\n"
        f"config = LocalFileConfigStorage(org_id={ORG!r}).load_config()\n"
        f"storage = SQLiteStorage(org_id={ORG!r}, "
        "db_path=config.storage_config.db_path)\n"
        "print(storage.db_path)\n"
    )
    result = subprocess.run(
        [sys.executable, "-P", "-c", script],
        env=_env(home),
        cwd=home,
        text=True,
        capture_output=True,
        check=True,
        timeout=120,
    )
    return result.stdout.strip().splitlines()[-1]


def _write_legacy_db_with_foreign_label(home: Path) -> Path:
    """A 0.2.x-era shared file: claude-smart history plus another org's row."""
    legacy = home / "data" / "reflexio.db"
    legacy.parent.mkdir(parents=True)
    script = (
        "from reflexio.server.services.storage.sqlite_storage import SQLiteStorage\n"
        f"SQLiteStorage(org_id={ORG!r}, db_path={str(legacy)!r}).conn.close()\n"
    )
    subprocess.run(
        [sys.executable, "-P", "-c", script],
        env=_env(home),
        cwd=home,
        check=True,
        capture_output=True,
        timeout=120,
    )
    conn = sqlite3.connect(legacy)
    conn.execute("CREATE TABLE claude_smart_history (note TEXT)")
    conn.execute("INSERT INTO claude_smart_history VALUES ('remembered')")
    # A 0.2.x file carries the retired learning_jobs queue; newer reflexio
    # no longer creates it, so model the legacy table explicitly.
    conn.execute(
        "CREATE TABLE IF NOT EXISTS learning_jobs "
        "(org_id TEXT NOT NULL, user_id TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT INTO learning_jobs (org_id, user_id) VALUES ('e2e-other-org', 'u')"
    )
    conn.commit()
    conn.close()
    return legacy


def _write_config_with_null_db_path(home: Path) -> None:
    script = (
        "from reflexio.server.services.configurator.local_file_config_storage "
        "import LocalFileConfigStorage\n"
        f"LocalFileConfigStorage(org_id={ORG!r}).load_config()\n"
    )
    subprocess.run(
        [sys.executable, "-P", "-c", script],
        env=_env(home),
        cwd=home,
        check=True,
        capture_output=True,
        timeout=120,
    )
    assert json.loads(_config_file(home).read_text())["storage_config"] == {
        "db_path": None,
        "type": "sqlite",
    }


@requires_vendor
def test_unpinned_config_opens_an_empty_file_beside_a_foreign_labelled_db(
    tmp_path: Path,
    predecessor_sdk,
) -> None:
    """The 0.3.0 regression, reproduced: without the pin, history is skipped."""
    legacy = _write_legacy_db_with_foreign_label(tmp_path)
    _write_config_with_null_db_path(tmp_path)

    assert _opened_db_path(tmp_path) != str(legacy)


@requires_vendor
def test_backend_runner_pins_reflexio_db_so_history_is_opened(
    tmp_path: Path, predecessor_sdk
) -> None:
    legacy = _write_legacy_db_with_foreign_label(tmp_path)
    _write_config_with_null_db_path(tmp_path)

    result = _run_runner(tmp_path, "--claude-smart-backend=1")

    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(_config_file(tmp_path).read_text())["storage_config"] == {
        "db_path": str(legacy),
        "type": "sqlite",
    }
    assert _opened_db_path(tmp_path) == str(legacy)
    conn = sqlite3.connect(legacy)
    assert conn.execute("SELECT note FROM claude_smart_history").fetchall() == [
        ("remembered",)
    ]
    conn.close()
    assert not (tmp_path / "data" / f"reflexio_{ORG}.db").exists()


@requires_vendor
def test_backend_runner_pins_a_fresh_install(tmp_path: Path) -> None:
    result = _run_runner(tmp_path, "--claude-smart-backend=1")

    assert result.returncode == 0, result.stdout + result.stderr
    config = json.loads(_config_file(tmp_path).read_text())
    basename = f"reflexio_{ORG}.db" if BINDING_VENDOR else "reflexio.db"
    db = tmp_path / "data" / basename
    assert config["storage_config"] == {
        "db_path": str(db),
        "type": "sqlite",
    }
    if BINDING_VENDOR:
        with sqlite3.connect(db) as connection:
            assert connection.execute(
                "SELECT org_id FROM _dataset_identity"
            ).fetchone() == (ORG,)


@pytest.mark.parametrize("retired", [False, True])
def test_bundled_launcher_disables_reranking_in_the_selected_sdk_format(
    monkeypatch, retired
):
    configure = runpy.run_path(str(RUNNER))["configure_bundled_reranking"]
    registry = ModuleType("reflexio.removed_env")
    registry.REMOVED_ENV_ALIASES = (
        {"REFLEXIO_RERANK_ENABLED": "REFLEXIO_RERANK_DEVICE"} if retired else {}
    )
    monkeypatch.setitem(sys.modules, registry.__name__, registry)
    monkeypatch.setitem(configure.__globals__, "find_spec", lambda _: object())
    monkeypatch.setenv("REFLEXIO_RERANK_ENABLED", "true")
    monkeypatch.setenv("REFLEXIO_RERANK_DEVICE", "cuda")

    configure()

    if retired:
        assert "REFLEXIO_RERANK_ENABLED" not in os.environ
        assert os.environ["REFLEXIO_RERANK_DEVICE"] == "off"
    else:
        assert os.environ["REFLEXIO_RERANK_ENABLED"] == "false"
        assert "REFLEXIO_RERANK_DEVICE" not in os.environ


@requires_binding_vendor
@pytest.mark.parametrize("source", ["inherited", "saved"])
@pytest.mark.parametrize(
    ("selector", "retired"),
    [("REFLEXIO_DEFAULT_ORG_ID", "foreign-org"), ("REFLEXIO_RERANK_ENABLED", "false")],
)
def test_inference_owner_uses_same_retired_policy_as_backend(
    tmp_path, source, selector, retired
):
    registry = VENDOR / "reflexio" / "removed_env.py"
    if selector == "REFLEXIO_RERANK_ENABLED" and (
        not registry.is_file() or f'"{selector}":' not in registry.read_text()
    ):
        pytest.skip("selected SDK accepts the predecessor reranker setting")
    dotenv = tmp_path / ".env"
    value = "REFLEXIO_EMBEDDING_PROVIDER=local_service\n"
    if source == "saved":
        value += f"{selector}={retired}\n"
    dotenv.write_text(value)
    env = _env(tmp_path)
    env[selector] = retired
    env["REFLEXIO_ENV_FILE"] = str(dotenv)
    env.pop("PYTHON_DOTENV_DISABLED", None)
    result = subprocess.run(
        [sys.executable, "-P", str(RUNNER.with_name("backend-inference-owner.py"))],
        env=env,
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    if source == "saved":
        assert result.returncode != 0
        assert selector in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "colocated"
    assert dotenv.read_text() == value


@requires_vendor
@pytest.mark.parametrize("stale", [False, True])
@pytest.mark.parametrize("storage", ["fresh", "custom", "non_sqlite"])
def test_backend_runner_uses_sdk_binding_capability_without_exporting_selector(
    tmp_path: Path,
    stale: bool,
    storage: str,
) -> None:
    env = _env(tmp_path)
    env["REFLEXIO_NATIVE_CLI_MODEL"] = ""
    env.pop("REFLEXIO_DEFAULT_ORG_ID", None)
    env["PYTHON_DOTENV_DISABLED"] = "1"
    if stale:
        env["REFLEXIO_DEFAULT_ORG_ID"] = "self-host-org"
    script = """
import importlib.util
import os
import runpy
import sys
import types
from pathlib import Path

import reflexio
from reflexio.config_file import encode_local_config_document

kind = sys.argv[2]
root = Path(os.environ["LOCAL_STORAGE_PATH"])
expected = root / "reflexio_claude-smart.db"
if kind != "fresh":
    if kind == "custom":
        expected = root / "custom.db"
        storage = {"type": "sqlite", "db_path": str(expected)}
    else:
        expected = None
        storage = {"type": "postgres", "db_url": "postgresql://local:fixture@localhost/db"}
    config = Path.home() / ".reflexio" / "configs" / "config_claude-smart.json"
    config.parent.mkdir(parents=True)
    config.write_text(encode_local_config_document({"storage_config": storage}))

runner = runpy.run_path(sys.argv[1])
if importlib.util.find_spec("reflexio.local_instance") is None:
    local_instance = types.ModuleType("reflexio.local_instance")
    local_instance.__spec__ = importlib.util.spec_from_loader(local_instance.__name__, loader=None)
    sys.modules[local_instance.__name__] = local_instance
    reflexio.local_instance = local_instance
else:
    from reflexio import local_instance
calls = []
retired_selector = False
if importlib.util.find_spec("reflexio.removed_env") is not None:
    from reflexio.removed_env import REMOVED_ENV_ALIASES
    retired_selector = "REFLEXIO_DEFAULT_ORG_ID" in REMOVED_ENV_ALIASES
selector = (
    "claude-smart"
    if not retired_selector and "REFLEXIO_DEFAULT_ORG_ID" in os.environ
    else None
)

def prepare(org, path):
    assert os.environ.get("REFLEXIO_DEFAULT_ORG_ID") == selector
    calls.append((org, path))

def delegate(*args, **kwargs):
    assert calls == [("claude-smart", expected)]
    assert os.environ.get("REFLEXIO_DEFAULT_ORG_ID") == selector

local_instance.prepare_local_sqlite_instance = prepare
runner["main"].__globals__["runpy"].run_module = delegate
sys.argv = ["runner", "--claude-smart-backend=1", "--", "services", "start", "--only", "backend"]
raise SystemExit(runner["main"]())
"""
    result = subprocess.run(
        [sys.executable, "-P", "-c", script, str(RUNNER), storage],
        env=env,
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert _config_file(tmp_path).exists() == (storage != "fresh")


@requires_vendor
def test_backend_runner_keeps_a_custom_db_path(tmp_path: Path, predecessor_sdk) -> None:
    _write_config_with_null_db_path(tmp_path)
    config_file = _config_file(tmp_path)
    config = json.loads(config_file.read_text())
    config["storage_config"] = {
        "type": "sqlite",
        "db_path": str(tmp_path / "elsewhere.db"),
    }
    config_file.write_text(json.dumps(config))
    before = config_file.read_bytes()

    result = _run_runner(tmp_path, "--claude-smart-backend=1")

    assert result.returncode == 0, result.stdout + result.stderr
    assert config_file.read_bytes() == before


@requires_vendor
def test_backend_runner_leaves_a_corrupt_config_untouched(tmp_path: Path) -> None:
    config_file = _config_file(tmp_path)
    config_file.parent.mkdir(parents=True)
    config_file.write_text("{not json")

    result = _run_runner(tmp_path, "--claude-smart-backend=1")

    assert result.returncode != 0
    assert config_file.read_text() == "{not json"
    assert "Could not prepare the local configuration" in result.stderr


@requires_vendor
def test_runner_does_not_pin_outside_the_claude_smart_backend(tmp_path: Path) -> None:
    result = _run_runner(tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert not _config_file(tmp_path).exists()


def test_vendor_import_preflight_ignores_a_reflexio_package_in_cwd(
    tmp_path: Path,
) -> None:
    """Launching Claude Code inside a reflexio checkout must not fail the preflight.

    ``python -`` puts the cwd first on ``sys.path``, so a ``reflexio/`` package
    there shadowed the bundled one and the backend never started.
    """
    vendor = tmp_path / "vendor"
    (vendor / "reflexio").mkdir(parents=True)
    (vendor / "reflexio" / "__init__.py").write_text("")
    checkout = tmp_path / "checkout"
    (checkout / "reflexio").mkdir(parents=True)
    (checkout / "reflexio" / "__init__.py").write_text("")

    service = BACKEND_SERVICE.read_text()
    start = service.index("verify_bundled_reflexio_import() {")
    end = service.index("\n}\n", start) + 3
    script = (
        f'VENDORED_REFLEXIO="{vendor}"\n'
        + service[start:end]
        + f'verify_bundled_reflexio_import "{sys.executable}" "{vendor}" "{vendor}"\n'
    )

    result = subprocess.run(
        ["bash", "-c", script],
        cwd=checkout,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )

    assert result.returncode == 0, result.stdout + result.stderr


def _write_derived_db(home: Path) -> Path:
    """What 0.3.0 created when it declined, or had no, ``reflexio.db``."""
    derived = home / "data" / f"reflexio_{ORG}.db"
    derived.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(derived)
    conn.execute("CREATE TABLE written_by_030 (note TEXT)")
    conn.commit()
    conn.close()
    return derived


@requires_vendor
def test_install_that_began_on_030_keeps_its_per_org_file(
    tmp_path: Path, predecessor_sdk
) -> None:
    derived = _write_derived_db(tmp_path)
    _write_config_with_null_db_path(tmp_path)

    result = _run_runner(tmp_path, "--claude-smart-backend=1")

    assert result.returncode == 0, result.stdout + result.stderr
    assert _opened_db_path(tmp_path) == str(derived)
    assert not (tmp_path / "data" / "reflexio.db").exists()


@requires_vendor
def test_history_wins_over_030_file_and_the_other_file_is_named(
    tmp_path: Path,
    predecessor_sdk,
) -> None:
    legacy = _write_legacy_db_with_foreign_label(tmp_path)
    derived = _write_derived_db(tmp_path)
    _write_config_with_null_db_path(tmp_path)

    result = _run_runner(tmp_path, "--claude-smart-backend=1")

    assert result.returncode == 0, result.stdout + result.stderr
    assert _opened_db_path(tmp_path) == str(legacy)
    assert str(derived) in result.stderr


@requires_vendor
def test_backend_runner_leaves_a_schema_invalid_config_untouched(
    tmp_path: Path,
) -> None:
    _write_config_with_null_db_path(tmp_path)
    config_file = _config_file(tmp_path)
    config = json.loads(config_file.read_text())
    config["storage_config"] = {"db_path": None, "not_a_field": True}
    config_file.write_text(json.dumps(config))
    before = config_file.read_bytes()

    result = _run_runner(tmp_path, "--claude-smart-backend=1")

    assert result.returncode != 0
    assert config_file.read_bytes() == before
    assert "Could not prepare the local configuration" in result.stderr


@requires_vendor
def test_pin_does_not_let_litellm_load_a_parent_dotenv(tmp_path: Path) -> None:
    """The pin imports LiteLLM before reflexio.cli installs its dotenv guard.

    LiteLLM's import-time ``load_dotenv()`` walks up to the first ``.env`` it
    finds, so the pin installs the guard itself. A ``-c`` main has no
    ``__file__``, so python-dotenv starts that walk at cwd -- one level below
    the planted file here.
    """
    (tmp_path / ".env").write_text("CS_LEAK_PROBE=leaked\n")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    script = (
        "import importlib.util, os\n"
        f"spec = importlib.util.spec_from_file_location('runner', {str(RUNNER)!r})\n"
        "runner = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(runner)\n"
        "os.environ['CLAUDE_SMART_BACKEND'] = '1'\n"
        "runner.pin_legacy_sqlite_db_path()\n"
        "print('probe=' + str(os.environ.get('CS_LEAK_PROBE')))\n"
    )

    result = subprocess.run(
        [sys.executable, "-P", "-c", script],
        env=_env(tmp_path / "home"),
        cwd=cwd,
        text=True,
        capture_output=True,
        check=True,
        timeout=120,
    )

    assert "probe=None" in result.stdout, result.stdout + result.stderr


@requires_vendor
def test_backend_env_makes_the_launcher_start_the_local_embedding_daemon(
    tmp_path: Path,
) -> None:
    """The plugin leaves default endpoint selection to the selected SDK."""
    service = BACKEND_SERVICE.read_text()
    assert "export REFLEXIO_EMBEDDING_SERVICE_URL=" not in service
    assert "export REFLEXIO_EMBEDDING_PROVIDER=" not in service
    assert "export CLAUDE_SMART_USE_LOCAL_EMBEDDING=" not in service
    probe = (
        "from reflexio.cli.run_services import should_start_local_embedding_service\n"
        "from reflexio.server.llm.providers.embedding_service_provider import (\n"
        "    inference_service_url,\n"
        ")\n"
        "print(should_start_local_embedding_service(), inference_service_url())\n"
    )
    script = "export EMBEDDING_PORT=18999\n" + f'"{sys.executable}" -P -c "$PROBE"\n'
    env = _env(tmp_path)
    for key in (
        "REFLEXIO_EMBEDDING_SERVICE_URL",
        "REFLEXIO_EMBEDDING_PROVIDER",
        "CLAUDE_SMART_USE_LOCAL_EMBEDDING",
    ):
        env.pop(key, None)
    env["PROBE"] = probe

    result = subprocess.run(
        ["bash", "-c", script],
        env=env,
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=True,
        timeout=120,
    )

    assert result.stdout.strip().splitlines()[-1] == ("True http://127.0.0.1:18999"), (
        result.stdout + result.stderr
    )


@requires_vendor
@pytest.mark.parametrize("derived", [False, True])
@pytest.mark.parametrize("historical_alias", [False, True])
def test_explicit_saved_config_upgrade_preserves_original_and_database(
    tmp_path, derived, historical_alias, predecessor_sdk
):
    """Explicit conversion preserves old SQLite identity and original policy."""
    legacy = _write_legacy_db_with_foreign_label(tmp_path)
    if derived:
        target = legacy.with_name(f"reflexio_{ORG}.db")
        legacy.rename(target)
    else:
        target = legacy
    _write_config_with_null_db_path(tmp_path)
    original = _config_file(tmp_path)
    config = json.loads(original.read_text())
    config["storage_config"].pop("type")
    if historical_alias:
        config["storage_config"]["storage_type"] = "sqlite"
    original.write_text(json.dumps(config))
    before = original.read_bytes()
    # Plain untagged SQLite still loads; a retired field requires conversion.
    # Neither read path may quietly rewrite the saved document.
    rejected = subprocess.run(
        [
            sys.executable,
            "-P",
            "-c",
            f"from reflexio.server.services.configurator.local_file_config_storage import LocalFileConfigStorage; LocalFileConfigStorage(org_id={ORG!r}).load_config()",
        ],
        env=_env(tmp_path),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert (rejected.returncode != 0) == historical_alias, rejected.stderr
    assert original.read_bytes() == before
    converted = original.with_suffix(".canonical.json")
    result = subprocess.run(
        [
            sys.executable,
            "-P",
            "-m",
            "reflexio.cli",
            "config",
            "upgrade-file",
            str(original),
            "--output",
            str(converted),
        ],
        env=_env(tmp_path),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert original.read_bytes() == before
    canonical = json.loads(converted.read_text())
    current_format = subprocess.run(
        [
            sys.executable,
            "-P",
            "-c",
            "from reflexio.config_file import FILE_FORMAT_VERSION; print(FILE_FORMAT_VERSION)",
        ],
        env=_env(tmp_path),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout.strip()
    # The upgrade writes Reflexio's current file format, which Reflexio bumps
    # when a saved field changes, so compare against the bundled version.
    assert canonical.pop("_reflexio_config_file")["version"] == int(current_format)
    assert canonical["storage_config"] == {"type": "sqlite", "db_path": None}
    assert {
        key: value for key, value in canonical.items() if key != "storage_config"
    } == {
        key: value
        for key, value in config.items()
        if key not in {"storage_config", "_reflexio_config_file"}
    }
    backup = original.with_suffix(".pre-upgrade.json")
    original.rename(backup)
    converted.rename(original)
    result = _run_runner(tmp_path, "--claude-smart-backend=1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert backup.read_bytes() == before
    assert _opened_db_path(tmp_path) == str(target)
    with sqlite3.connect(target) as db:
        assert db.execute("SELECT note FROM claude_smart_history").fetchall() == [
            ("remembered",)
        ]


@requires_vendor
@pytest.mark.parametrize("dataset", ["legacy", "derived", "custom"])
@pytest.mark.parametrize("adopt", [False, True])
def test_normal_runner_upgrades_agent_policy_before_pinning_owned_database(
    tmp_path, dataset, adopt, predecessor_sdk
):
    """Normal launch preparation, not an offline conversion prerequisite."""
    target = _write_legacy_db_with_foreign_label(tmp_path)
    if dataset != "legacy":
        destination = target.with_name(
            f"reflexio_{ORG}.db" if dataset == "derived" else "operator-owned.db"
        )
        target.rename(destination)
        target = destination
    path = _config_file(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    original = json.dumps(
        {
            # Untagged SQLite remains a supported current storage shape.
            "storage_config": {"db_path": str(target) if dataset == "custom" else None},
            "playbook_optimizer_config": {
                "enabled": True,
                "optimize_agent_playbooks": True,
                "auto_update_pending_agent_playbooks": adopt,
                "user_playbooks_enabled": True,
                "max_metric_calls": 7,
            },
            "opaque": {"preserve": "extension"},
        }
    ).encode()
    path.write_bytes(original)
    result = _run_runner(tmp_path, "--claude-smart-backend=1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "could not pin SQLite" not in result.stderr
    current = json.loads(path.read_text())
    assert current["storage_config"]["db_path"] == str(target)
    optimizer = current["playbook_optimizer_config"]
    assert optimizer["agent_playbooks_enabled"] is adopt
    assert optimizer["user_playbooks_enabled"] is True
    # reflexio-ai 0.2.34 converts the old enable flag and limit into one budget.
    assert optimizer["metric_call_budget"] == 7
    assert "max_metric_calls" not in optimizer
    assert "enabled" not in optimizer
    assert "optimize_agent_playbooks" not in optimizer
    assert "auto_update_pending_agent_playbooks" not in optimizer
    assert current["opaque"] == {"preserve": "extension"}
    backups = list((path.parent / ".config-migrations" / path.name).glob("*.json"))
    assert len(backups) == 1 and backups[0].read_bytes() == original
    assert _opened_db_path(tmp_path) == str(target)
    with sqlite3.connect(target) as connection:
        assert connection.execute(
            "SELECT note FROM claude_smart_history"
        ).fetchone() == ("remembered",)
    before = path.read_bytes()
    repeated = _run_runner(tmp_path, "--claude-smart-backend=1")
    assert repeated.returncode == 0, repeated.stderr
    assert path.read_bytes() == before


@requires_vendor
@pytest.mark.parametrize("manual_only", [False, True])
def test_desktop_profile_upgrade_preserves_cadence_and_existing_data(
    tmp_path: Path, manual_only: bool
) -> None:
    first = _run_runner(tmp_path, "--claude-smart-backend=1")
    assert first.returncode == 0, first.stderr
    path = _config_file(tmp_path)
    document = json.loads(path.read_text())
    current_version = document["_reflexio_config_file"]["version"]
    assert current_version >= 17
    target = Path(document["storage_config"]["db_path"])
    # Complete the normal first storage open before simulating saved settings.
    assert _opened_db_path(tmp_path) == str(target)
    with sqlite3.connect(target) as connection:
        connection.execute("CREATE TABLE upgrade_history(note TEXT)")
        connection.execute("INSERT INTO upgrade_history VALUES('remembered')")

    document["_reflexio_config_file"]["version"] = 16
    document["profile_stride_size"] = 13
    document["profile_extractor_config"] = {
        "extraction_definition_prompt": "Extract durable user preferences.",
        "context_prompt": "Keep the operator's custom context.",
        "manual_trigger": manual_only,
        "opaque_profile_option": {"preserve": True},
    }
    document["opaque"] = {"preserve": "operator extension"}
    original = json.dumps(document, indent=2).encode()
    path.write_bytes(original)
    before_backups = set(
        (path.parent / ".config-migrations" / path.name).glob("*.json")
    )

    result = _run_runner(tmp_path, "--claude-smart-backend=1")
    assert result.returncode == 0, result.stdout + result.stderr
    current = json.loads(path.read_bytes())
    assert current["_reflexio_config_file"]["version"] == current_version
    assert current["profile_stride_size"] == (0 if manual_only else 13)
    profile = current["profile_extractor_config"]
    assert "manual_trigger" not in profile
    assert profile["context_prompt"] == "Keep the operator's custom context."
    assert profile["opaque_profile_option"] == {"preserve": True}
    assert current["opaque"] == document["opaque"]
    assert current["storage_config"]["db_path"] == str(target)
    assert _opened_db_path(tmp_path) == str(target)
    with sqlite3.connect(target) as connection:
        assert connection.execute("SELECT note FROM upgrade_history").fetchall() == [
            ("remembered",)
        ]
    backups = set((path.parent / ".config-migrations" / path.name).glob("*.json"))
    added = backups - before_backups
    assert len(added) == 1 and next(iter(added)).read_bytes() == original
    before = path.read_bytes()
    repeated = _run_runner(tmp_path, "--claude-smart-backend=1")
    assert repeated.returncode == 0, repeated.stderr
    assert path.read_bytes() == before
    assert (
        set((path.parent / ".config-migrations" / path.name).glob("*.json")) == backups
    )


@requires_vendor
def test_desktop_current_profile_input_refuses_the_retired_manual_switch(
    tmp_path: Path,
) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-P",
            "-c",
            (
                "from reflexio.models.config_schema import ProfileExtractorConfig\n"
                "try:\n"
                " ProfileExtractorConfig(extraction_definition_prompt='Extract preferences.',manual_trigger=True)\n"
                "except ValueError:\n"
                " print('retired input refused')\n"
                "else:\n"
                " raise AssertionError('The desktop SDK still accepts manual_trigger')\n"
            ),
        ],
        env=_env(tmp_path),
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "retired input refused"


@requires_vendor
def test_forwarded_occupied_port_refuses_preparation_and_pin(tmp_path):
    path = _config_file(tmp_path)
    path.parent.mkdir(parents=True)
    original = b'{"storage_config":{"type":"sqlite","db_path":null},"playbook_optimizer_config":{"optimize_agent_playbooks":true,"auto_update_pending_agent_playbooks":false}}'
    path.write_bytes(original)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        result = subprocess.run(
            [
                sys.executable,
                "-P",
                str(RUNNER),
                "--claude-smart-backend=1",
                "--",
                "services",
                "start",
                "--only",
                "backend",
                "--backend-port",
                str(listener.getsockname()[1]),
            ],
            env={**_env(tmp_path), "REFLEXIO_NATIVE_CLI_MODEL": ""},
            cwd=tmp_path,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
    assert result.returncode != 0
    assert "ports conflict" in result.stdout
    assert path.read_bytes() == original
    assert not (path.parent / ".config-migrations").exists()


@requires_vendor
def test_failed_identity_pin_never_delegates_to_cli_or_selects_another_database(
    tmp_path,
):
    legacy = _write_legacy_db_with_foreign_label(tmp_path)
    _write_config_with_null_db_path(tmp_path)
    original = _config_file(tmp_path).read_bytes()
    script = (
        "import importlib.util, sys\n"
        "from unittest.mock import patch\n"
        f"spec = importlib.util.spec_from_file_location('runner', {str(RUNNER)!r})\n"
        "runner = importlib.util.module_from_spec(spec); spec.loader.exec_module(runner)\n"
        "sys.argv = ['runner', '--claude-smart-backend=1', '--', 'services', 'start', '--only', 'backend']\n"
        "with patch('reflexio.config_file.LocalConfigFile.prepare', side_effect=OSError('private-marker')), patch.object(runner.runpy, 'run_module', side_effect=AssertionError('CLI must not run')):\n"
        "    runner.main()\n"
    )
    result = subprocess.run(
        [sys.executable, "-P", "-c", script],
        env={**_env(tmp_path), "REFLEXIO_NATIVE_CLI_MODEL": ""},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode != 0
    assert "startup stopped to preserve database identity" in result.stderr
    assert "private-marker" not in result.stderr
    assert "CLI must not run" not in result.stderr
    assert _config_file(tmp_path).read_bytes() == original
    assert not legacy.with_name(f"reflexio_{ORG}.db").exists()
    with sqlite3.connect(legacy) as connection:
        assert connection.execute(
            "SELECT note FROM claude_smart_history"
        ).fetchone() == ("remembered",)


@requires_vendor
@pytest.mark.parametrize(
    "args",
    [
        ["--help"],
        ["services", "stop"],
        ["services", "start", "--only", "docs"],
        ["services", "start", "--help"],
    ],
)
@pytest.mark.parametrize("saved", ["absent", "legacy", "corrupt"])
def test_non_backend_commands_never_prepare_or_pin_selected_configuration(
    tmp_path, args, saved
):
    path = _config_file(tmp_path)
    before = None
    if saved != "absent":
        path.parent.mkdir(parents=True)
        before = (
            b"{invalid-json"
            if saved == "corrupt"
            else (
                b'{"storage_config":{"type":"sqlite","db_path":null},'
                b'"playbook_optimizer_config":{"optimize_agent_playbooks":true}}'
            )
        )
        path.write_bytes(before)
    result = _run_selected_command(tmp_path, args, ("--claude-smart-backend=1",))
    assert result.returncode == 0, result.stdout + result.stderr
    assert path.exists() == (before is not None)
    if before is not None:
        assert path.read_bytes() == before
    assert not (path.parent / ".config-migrations").exists()
    assert not (tmp_path / "data").exists()


@requires_vendor
@pytest.mark.parametrize("only", [None, "backend,docs", "docs,backend"])
def test_default_and_combined_service_selection_still_pin_backend(tmp_path, only):
    if not BINDING_VENDOR:
        _write_config_with_null_db_path(tmp_path)
    args = ["services", "start"]
    if only is not None:
        args.extend(["--only", only])
    result = _run_selected_command(
        tmp_path, args, ("--claude-smart-backend=1",), native_target=""
    )
    assert result.returncode == 0, result.stdout + result.stderr
    basename = f"reflexio_{ORG}.db" if BINDING_VENDOR else "reflexio.db"
    assert json.loads(_config_file(tmp_path).read_text())["storage_config"] == {
        "type": "sqlite",
        "db_path": str(tmp_path / "data" / basename),
    }


@requires_binding_vendor
def test_modern_launcher_holds_and_reopens_the_qualified_historical_dataset(
    tmp_path: Path,
) -> None:
    source = Path(os.environ["CLAUDE_SMART_TEST_CURRENT_SDK"])
    fixture = source / "tests/test_data/sqlite_70daf32c/plugin_explicit_path"
    archive = (fixture / "completed.sqlite.gz").read_bytes()
    receipt = json.loads((fixture / "provenance.json").read_text())["cohorts"][
        "completed"
    ]
    assert hashlib.sha256(archive).hexdigest() == receipt["gzip_sha256"]
    original_db = gzip.decompress(archive)
    assert hashlib.sha256(original_db).hexdigest() == receipt["raw_sha256"]

    db = tmp_path / "data" / "operator-owned.db"
    db.parent.mkdir()
    db.write_bytes(original_db)
    config = _config_file(tmp_path)
    config.parent.mkdir(parents=True)
    config.write_text(
        json.dumps(
            {
                "_reflexio_config_file": {"version": 14},
                "storage_config": {"type": "sqlite", "db_path": str(db)},
            }
        )
    )
    original_config = config.read_bytes()
    inode = db.stat().st_ino

    rejected = _run_runner(tmp_path, "--claude-smart-backend=1")
    assert rejected.returncode != 0
    assert "startup stopped to preserve database identity" in rejected.stderr
    assert config.read_bytes() == original_config and db.read_bytes() == original_db

    upgraded = subprocess.run(
        [
            sys.executable,
            "-P",
            "-m",
            "reflexio.cli",
            "--json",
            "data",
            "upgrade-local",
            str(db),
            "--org-id",
            ORG,
        ],
        env=_env(tmp_path),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert json.loads(upgraded.stdout)["data"]["established"]
    result = _run_runner(tmp_path, "--claude-smart-backend=1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _opened_db_path(tmp_path) == str(db)
    assert db.stat().st_ino == inode
    assert not (db.parent / f"reflexio_{ORG}.db").exists()
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT count(*) FROM profiles").fetchone() == (1,)
        assert connection.execute("SELECT count(*) FROM requests").fetchone() == (1,)
        assert connection.execute("SELECT count(*) FROM interactions").fetchone() == (
            10,
        )


@pytest.mark.parametrize(
    ("setting", "name"),
    [
        ("OPENCLAW_BIN=private-executable-path", "OPENCLAW_BIN"),
        ("OPENCLAW_SMART_USE_LOCAL_CLI=", "OPENCLAW_SMART_USE_LOCAL_CLI"),
        (
            "REFLEXIO_OPENCLAW_EXECUTABLE=private-executable-path",
            "REFLEXIO_OPENCLAW_EXECUTABLE",
        ),
    ],
)
@requires_vendor
def test_backend_preflight_checks_the_selected_openclaw_config_before_replacing_service(
    tmp_path: Path, setting: str, name: str
):
    if not (VENDOR / "reflexio/server/llm/_openclaw_config.py").is_file():
        pytest.skip("The historical SDK lacks executable binding admission")
    dotenv = tmp_path / "selected.env"
    original = (setting + "\n").encode()
    dotenv.write_bytes(original)
    env = _env(tmp_path)
    env["REFLEXIO_ENV_FILE"] = str(dotenv)
    env["REFLEXIO_NATIVE_CLI_MODEL"] = ""
    result = subprocess.run(
        [sys.executable, "-P", str(RUNNER), "--check-learning-model"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 3, result.stderr
    assert name in result.stdout
    assert "private-executable-path" not in result.stdout
    assert dotenv.read_bytes() == original


@requires_vendor
def test_openclaw_preflight_uses_saved_instance_and_expanded_path(tmp_path: Path):
    if not (VENDOR / "reflexio/server/llm/_openclaw_config.py").is_file():
        pytest.skip("The historical SDK lacks executable binding admission")
    executable = tmp_path / "openclaw"
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o700)
    dotenv = tmp_path / "selected.env"
    dotenv.write_text("REFLEXIO_OPENCLAW_EXECUTABLE=${REFLEXIO_LOG_DIR}/openclaw\n")
    env = _env(tmp_path)
    env.update(
        REFLEXIO_ENV_FILE=str(dotenv),
        REFLEXIO_NATIVE_CLI_MODEL="",
        REFLEXIO_DEFAULT_ORG_ID="pre-migration-org",
        REFLEXIO_LOG_DIR=str(tmp_path),
    )
    result = subprocess.run(
        [sys.executable, "-P", str(RUNNER), "--check-learning-model"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@requires_vendor
@pytest.mark.parametrize(
    ("setting", "exit_code", "diagnostic"),
    [
        ("REFLEXIO_LLM_PROVIDER_CAPACITY=16,zai=2", 0, ""),
        (
            "REFLEXIO_LLM_PROVIDER_CAPACITY=16,zai=0",
            3,
            "REFLEXIO_LLM_PROVIDER_CAPACITY",
        ),
        (
            "REFLEXIO_LLM_PROVIDER_MAX_CONCURRENCY_OVERRIDES=zai=2",
            3,
            "REFLEXIO_LLM_PROVIDER_MAX_CONCURRENCY_OVERRIDES",
        ),
    ],
)
def test_embedded_preflight_validates_the_saved_provider_capacity(
    tmp_path: Path, setting: str, exit_code: int, diagnostic: str
) -> None:
    if not (VENDOR / "reflexio/server/_provider_capacity.py").is_file():
        pytest.skip("The historical SDK lacks combined capacity validation")
    dotenv = tmp_path / "selected.env"
    saved = setting + "\n"
    dotenv.write_text(saved)
    env = _env(tmp_path)
    env.update(
        PYTHONPATH=os.pathsep.join((str(REPO_ROOT / "plugin" / "src"), str(VENDOR))),
        REFLEXIO_ENV_FILE=str(dotenv),
        REFLEXIO_LOG_DIR=str(tmp_path),
        REFLEXIO_NATIVE_CLI_MODEL="",
        REFLEXIO_STORAGE="sqlite",
        CLAUDE_SMART_BACKEND="1",
    )
    for key in (
        "REFLEXIO_LLM_PROVIDER_CAPACITY",
        "REFLEXIO_LLM_PROVIDER_MAX_CONCURRENCY",
        "REFLEXIO_LLM_PROVIDER_MAX_CONCURRENCY_OVERRIDES",
    ):
        env.pop(key, None)
    result = subprocess.run(
        [
            sys.executable,
            "-P",
            str(RUNNER),
            "--check-learning-model",
            "--embedded-backend",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == exit_code, result.stdout + result.stderr
    if diagnostic:
        assert diagnostic in result.stdout
        assert setting not in result.stdout
    assert dotenv.read_text() == saved
    assert not (tmp_path / "data").exists()
