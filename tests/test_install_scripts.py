"""Focused checks for shell install helpers used by claude-smart setup."""

# Contract subprocesses run repository scripts or fixture executables in owned homes.
# This is the same trusted-argv policy as the enterprise deploy-script tests.

from __future__ import annotations

import hashlib
import http.server
import json
import os
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import threading
import time
from contextlib import suppress
from io import StringIO
from pathlib import Path

import pytest
from dotenv import dotenv_values

REPO_ROOT = Path(__file__).resolve().parents[1]
LIB = REPO_ROOT / "plugin" / "scripts" / "_lib.sh"
SMART_INSTALL = REPO_ROOT / "plugin" / "scripts" / "smart-install.sh"
SYNC_REFLEXIO_DEP = REPO_ROOT / "scripts" / "sync-reflexio-dep.py"
CLAUDE_SMART_BIN = REPO_ROOT / "bin" / "claude-smart.js"
CHECK_REFLEXIO_LOCK = REPO_ROOT / "scripts" / "check-reflexio-lock.py"
VENDOR_REFLEXIO = REPO_ROOT / "scripts" / "vendor-reflexio.py"
RELEASE_WITH_REFLEXIO = REPO_ROOT / "scripts" / "release-with-reflexio.sh"
HOOK_ENTRY = REPO_ROOT / "plugin" / "scripts" / "hook_entry.sh"
CLI_SH = REPO_ROOT / "plugin" / "scripts" / "cli.sh"
CODEX_HOOK = REPO_ROOT / "plugin" / "scripts" / "codex-hook.js"
BACKEND_LOG_RUNNER = REPO_ROOT / "plugin" / "scripts" / "backend-log-runner.sh"
BACKEND_PYTHON_RUNNER = REPO_ROOT / "plugin" / "scripts" / "backend-python-runner.py"
NODE_INSTALLER = REPO_ROOT / "bin" / "claude-smart.js"
HEALTH_ROUTE = (
    REPO_ROOT / "plugin" / "dashboard" / "app" / "api" / "health" / "route.ts"
)


def _minimal_path(tmp_path: Path, *names: str) -> str:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in names:
        target = shutil.which(name)
        if target:
            (bin_dir / name).symlink_to(target)
    return str(bin_dir)


def _isolated_env(tmp_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["HOME"] = str(tmp_path)
    env["USERPROFILE"] = str(tmp_path)
    # Host metadata discovery must use this fixture's HOME, never an inherited
    # account/config override belonging to the developer running the suite.
    for key in (
        "CLAUDE_CONFIG_DIR",
        "CODEX_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "XDG_CACHE_HOME",
    ):
        env.pop(key, None)
    env["SHELL"] = "/bin/sh"
    env.pop("BASH_ENV", None)
    env.pop("ENV", None)
    # Retention matrix cases supply their own policy, independent of the shell.
    env.pop("REFLEXIO_ROW_LIMIT_INTERACTIONS", None)
    # These fixtures exercise the native per-agent workers and their rollback
    # contracts. The guided coordinator is covered separately in test_install_guide.
    env["CLAUDE_SMART_INSTALL_CHILD"] = "1"
    env.pop("CLAUDE_SMART_DEFER_SHARED_SERVICES", None)
    return env


def _write_executable(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _write_bootstrap_uv(path: Path, *, mode: str) -> None:
    """Fake uv for bootstrap matrix tests.

    Modes:
    - fresh: locked sync succeeds and no lock refresh is expected.
    - stale: locked sync fails, lock check fails, lock refresh + unlocked sync succeeds.
    - non_lock_failure: locked sync fails, lock check passes, full locked retry fails.
    """
    assert mode in {"fresh", "stale", "non_lock_failure"}
    import filelock

    # Reproduce the editable source/dependency import layout for the real
    # publisher in the packaged fixture. Never substitute an always-successful
    # fake for the settings operation itself.
    lock_root = Path(filelock.__file__).parent.parent
    owner_program = (
        "import os,sys,runpy;from pathlib import Path;"
        "source,deps,sdk,prefix,module,*arguments=sys.argv[1:];"
        "sys.path[:0]=[source,sdk,deps];sys.prefix=prefix;"
        "sys.executable=str(Path(prefix)/('Scripts/python.exe' if os.name=='nt' else 'bin/python'));"
        "sys.argv=[module,*arguments];"
        "runpy.run_module(module,run_name='__main__',alter_sys=True)"
    )
    direct_owner_program = (
        "import os,sys,runpy;from pathlib import Path;"
        "deps,prefix,*arguments=sys.argv[1:];"
        "plugin=Path(prefix).parent;"
        "sys.path[:0]=[str(plugin/'src'),str(Path(prefix)/'fixture-site-packages'),deps];"
        "sys.prefix=prefix;"
        "sys.executable=str(Path(prefix)/('Scripts/python.exe' if os.name=='nt' else 'bin/python'));"
        "sys.argv=arguments;runpy.run_path(sys.argv[0],run_name='__main__')"
    )
    # The installer controls the interpreter. Model the fake uv install by
    # exposing the copied fixture wheel source under the candidate's prefix.
    source_check_program = (
        "import sys; root, program, *argv = sys.argv[1:];"
        "sys.prefix = root; sys.path.insert(0, root + '/fixture-site-packages');"
        "sys.argv = ['-c', *argv]; exec(program)"
    )
    private_venv_program = (
        "import os,sys,venv,shutil,subprocess;from pathlib import Path;"
        "root=Path(sys.argv[1]);"
        "venv.EnvBuilder(with_pip=False,symlinks=os.name!='nt').create(root);"
        "python=root/('Scripts/python.exe' if os.name=='nt' else 'bin/python');"
        "site=Path(subprocess.check_output([str(python),'-I','-c',"
        "'import sysconfig;print(sysconfig.get_path(\"purelib\"))'],text=True).strip());"
        "shutil.copytree(Path(sys.argv[2])/'filelock',site/'filelock')"
    )
    _write_executable(
        path,
        "#!/bin/sh\n"
        f"mode={mode!r}\n"
        'printf "uv %s\\n" "$*" >> "$HOME/uv.log"\n'
        "create_python() {\n"
        '  python_root="$PWD/.venv"\n'
        '  if [ "$#" -gt 0 ]; then python_root="$1"; fi\n'
        '  mkdir -p "$python_root/bin"\n'
        '  mkdir -p "$python_root/Scripts"\n'
        f"  cat > \"$python_root/bin/python\" <<'PYSH'\n"
        "#!/bin/sh\n"
        'if [ "$1" = "-P" ]; then shift; fi\n'
        'fixture_prefix="$(cd "${0%/*}/.." && pwd)"\n'
        'fixture_plugin="$(cd "$fixture_prefix/.." && pwd)"\n'
        'if [ "$1" = "-I" ] && [ "${2:-}" = "-" ]; then\n'
        f'exec {shlex.quote(sys.executable)} "$@"\n'
        "fi\n"
        'if [ "$1" = "-I" ] && [ "${2:-}" = "-m" ] && { [ "${3:-}" = "claude_smart.env_config" ] || [ "${3:-}" = "claude_smart.native_selection" ]; }; then\n'
        '  fixture_module="$3"; shift 3\n'
        '  fixture_sdk="$fixture_prefix/fixture-site-packages"\n'
        '  if [ ! -d "$fixture_sdk/reflexio" ]; then\n'
        '    fixture_sdk="$fixture_plugin/vendor/reflexio"\n'
        f'    [ -d "$fixture_sdk" ] || fixture_sdk={shlex.quote(str(REPO_ROOT / "plugin/vendor/reflexio"))}\n'
        "  fi\n"
        f'  exec {shlex.quote(sys.executable)} -I -c {shlex.quote(owner_program)} "$fixture_plugin/src" {shlex.quote(str(lock_root))} "$fixture_sdk" "$fixture_prefix" "$fixture_module" "$@"\n'
        "fi\n"
        'if [ "$1" = "-I" ] && [ "$2" = "-X" ] && [ "$3" = "utf8" ] && [ "$4" = "-c" ]; then\n'
        "  shift 4\n"
        f'  exec {shlex.quote(sys.executable)} -I -c {shlex.quote(source_check_program)} "$PWD/.venv" "$@"\n'
        "fi\n"
        'if [ "$1" = "-I" ] && [ "$2" != "-m" ]; then\n'
        "  shift\n"
        f'  exec {shlex.quote(sys.executable)} -I -c {shlex.quote(direct_owner_program)} {shlex.quote(str(lock_root))} "$fixture_prefix" "$@"\n'
        "fi\n"
        'case "$1" in */backend-inference-owner.py) [ "${CLAUDE_SMART_TEST_INFERENCE_OWNER:-}" != "exit" ] || exit 1; printf "%s\\n" "${CLAUDE_SMART_TEST_INFERENCE_OWNER:-colocated}"; exit 0 ;; esac\n'
        'if [ "$1" = "-" ] && [ "$2" = "onnxruntime" ] && [ -n "${CLAUDE_SMART_TEST_ONNXRUNTIME_IMPORT_STATUS:-}" ]; then\n'
        '  exit "$CLAUDE_SMART_TEST_ONNXRUNTIME_IMPORT_STATUS"\n'
        "fi\n"
        f'exec {shlex.quote(sys.executable)} "$@"\n'
        "PYSH\n"
        '  cp "$python_root/bin/python" "$python_root/Scripts/python.exe"\n'
        '  chmod +x "$python_root/bin/python"\n'
        '  chmod +x "$python_root/Scripts/python.exe"\n'
        "}\n"
        'if [ "$1" = "venv" ]; then\n'
        '  for python_root in "$@"; do :; done\n'
        f'  exec {shlex.quote(sys.executable)} -I -c {shlex.quote(private_venv_program)} "$python_root" {shlex.quote(str(lock_root))}\n'
        "fi\n"
        'case "$*" in\n'
        '  "sync --locked --python 3.12 --quiet")\n'
        '    if [ "$mode" = "fresh" ]; then create_python; exit 0; fi\n'
        "    exit 1\n"
        "    ;;\n"
        '  "lock --check --python 3.12")\n'
        '    if [ "$mode" = "stale" ]; then exit 1; fi\n'
        "    exit 0\n"
        "    ;;\n"
        '  "lock --python 3.12")\n'
        '    if [ "$mode" = "stale" ]; then printf "fresh\\n" > "$PWD/uv.lock"; exit 0; fi\n'
        '    printf "unexpected lock refresh\\n" >&2\n'
        "    exit 22\n"
        "    ;;\n"
        '  "sync --python 3.12 --quiet")\n'
        '    if [ "$mode" = "stale" ]; then create_python; exit 0; fi\n'
        '    printf "unexpected unlocked sync\\n" >&2\n'
        "    exit 23\n"
        "    ;;\n"
        '  "sync --locked --python 3.12")\n'
        '    if [ "$mode" = "non_lock_failure" ]; then exit 1; fi\n'
        "    create_python\n"
        "    exit 0\n"
        "    ;;\n"
        "esac\n"
        'if [ "$1" = "pip" ] && [ "$2" = "install" ] && [ -d "$PWD/vendor/reflexio/reflexio" ]; then\n'
        '  mkdir -p "$PWD/.venv/fixture-site-packages"\n'
        '  cp -R "$PWD/vendor/reflexio/reflexio" "$PWD/.venv/fixture-site-packages/"\n'
        "fi\n"
        'if [ "$1" = "pip" ]; then exit 0; fi\n'
        "exit 0\n",
    )


def _claude_plugin_cache_version_dir(tmp_path: Path) -> Path:
    """Return a versioned plugin dir shaped like Claude Code's plugin cache.

    Only a convenient isolated location for a copied plugin tree (the
    backend-service tests run scripts from it). The Node installer does not
    read the cache: Claude Code runs the plugin in place from the stable copy
    under ~/.claude-smart/claude-code.
    """
    pyproject = (REPO_ROOT / "plugin" / "pyproject.toml").read_text()
    version_line = next(
        (
            line
            for line in pyproject.splitlines()
            if line.strip().startswith("version =")
        ),
        "",
    )
    version = version_line.split("=", 1)[1].strip().strip('"') or "0.0.0"
    return (
        tmp_path
        / ".claude"
        / "plugins"
        / "cache"
        / "reflexioai"
        / "claude-smart"
        / version
    )


def _seed_fake_claude_cache(tmp_path: Path) -> Path:
    """Copy the real plugin tree (sans node_modules / .venv / caches) into an
    isolated dir so scripts can run against it. Returns the seeded path.
    """
    cache_dir = _claude_plugin_cache_version_dir(tmp_path)
    cache_dir.parent.mkdir(parents=True, exist_ok=True)
    src = REPO_ROOT / "plugin"

    def ignore(_: str, names: list[str]) -> set[str]:
        return {
            name
            for name in names
            if name
            in {
                "__pycache__",
                ".venv",
                ".pytest_cache",
                ".ruff_cache",
                "node_modules",
                ".next",
            }
        }

    shutil.copytree(src, cache_dir, ignore=ignore, dirs_exist_ok=False)
    return cache_dir


def _seed_backend_service_test_plugin(tmp_path: Path, *, port: int) -> Path:
    plugin_root = _seed_fake_claude_cache(tmp_path)
    vendor_package = plugin_root / "vendor" / "reflexio" / "reflexio"
    vendor_package.mkdir(parents=True, exist_ok=True)
    (vendor_package / "__init__.py").write_text('__version__ = "0.0.0-test"\n')
    backend_service = plugin_root / "scripts" / "backend-service.sh"
    backend_text = backend_service.read_text()
    backend_text = backend_text.replace("\nPORT=8071\n", f"\nPORT={port}\n")
    backend_text = backend_text.replace(
        '\nPORT="${BACKEND_PORT:-8071}"\n',
        f'\nPORT="${{BACKEND_PORT:-{port}}}"\n',
    )
    backend_service.write_text(backend_text)
    return plugin_root


def _write_fake_plugin_python(plugin_root: Path, body: str) -> Path:
    fake_python = (
        plugin_root
        / ".venv"
        / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )
    fake_python.parent.mkdir(parents=True)
    _write_executable(fake_python, body)
    return fake_python


def _backend_pid_key(plugin_root: Path) -> str:
    result = subprocess.run(
        [
            "bash",
            "--noprofile",
            "--norc",
            "-c",
            'root="$(cd "$1" && pwd -P)"; printf "%s" "$root" | cksum',
            "bash",
            str(plugin_root),
        ],
        text=True,
        capture_output=True,
        check=True,
    )
    return result.stdout.split()[0]


def _backend_service_env(
    tmp_path: Path,
    bin_dir: Path,
    port: int,
    **extra: str,
) -> dict[str, str]:
    env = _isolated_env(tmp_path)
    env.update(
        {
            "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
            "BACKEND_TEST_PORT": str(port),
            "CLAUDE_SMART_HOST": "codex",
            "CLAUDE_SMART_USE_LOCAL_EMBEDDING": "0",
            "REFLEXIO_URL": "",
        }
    )
    env.update(extra)
    return env


def _fake_claude_install_script() -> str:
    """Default fake `claude` body that logs every call and exits 0.

    Used by tests that don't care about install-retry semantics. The cache is
    seeded separately via _seed_fake_claude_cache, so this script just needs
    to not error. ``FAKE_CLAUDE_UPDATE_EXIT`` makes ``plugin update`` fail.
    """
    return (
        "#!/bin/sh\n"
        'printf \'claude %s\\n\' "$*" >> "$HOME/claude.log"\n'
        'if [ "$*" = "plugin list --json" ]; then printf "%s\\n" "[]"; exit 0; fi\n'
        'if [ "$1 $2" = "plugin update" ] && [ -n "${FAKE_CLAUDE_UPDATE_EXIT:-}" ]; then\n'
        '  exit "$FAKE_CLAUDE_UPDATE_EXIT"\n'
        "fi\n"
        "exit 0\n"
    )


def _node_platform() -> str:
    uname_s = subprocess.check_output(["uname", "-s"], text=True).strip()
    uname_m = subprocess.check_output(["uname", "-m"], text=True).strip()
    if uname_s.startswith("Darwin"):
        node_os = "darwin"
    elif uname_s.startswith("Linux"):
        node_os = "linux"
    else:
        pytest.skip(f"unsupported private Node test OS: {uname_s}")
    if uname_m in {"x86_64", "amd64"}:
        node_arch = "x64"
    elif uname_m in {"arm64", "aarch64"}:
        node_arch = "arm64"
    else:
        pytest.skip(f"unsupported private Node test arch: {uname_m}")
    return f"{node_os}-{node_arch}"


def _fake_node_dist(tmp_path: Path, *, bad_checksum: bool = False) -> Path:
    platform = _node_platform()
    dist = tmp_path / "nodejs-dist"
    source_root = tmp_path / f"node-v22.99.0-{platform}"
    bin_dir = source_root / "bin"
    bin_dir.mkdir(parents=True)
    for name, output in {"node": "v22.99.0", "npm": "10.9.0"}.items():
        executable = bin_dir / name
        executable.write_text(f"#!/bin/sh\nprintf '%s\\n' '{output}'\n")
        executable.chmod(executable.stat().st_mode | stat.S_IXUSR)

    dist.mkdir()
    archive_name = f"{source_root.name}.tar.gz"
    archive_path = dist / archive_name
    with tarfile.open(archive_path, "w:gz") as archive:
        archive.add(source_root, arcname=source_root.name)

    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    if bad_checksum:
        digest = "0" * 64
    (dist / "SHASUMS256.txt").write_text(f"{digest}  {archive_name}\n")
    return dist


def _run_private_node_install(
    tmp_path: Path, base_url: str
) -> subprocess.CompletedProcess[str]:
    env = _isolated_env(tmp_path)
    env["CLAUDE_SMART_INSTALL_PRIVATE_NODE_ONLY"] = "1"
    env["CLAUDE_SMART_NODE_BASE_URL"] = base_url
    env["PATH"] = _minimal_path(
        tmp_path,
        "dirname",
        "mkdir",
        "rm",
        "uname",
        "mktemp",
        "awk",
        "sed",
        "tar",
        "gzip",
        "ln",
        "mv",
        "cp",
        "sleep",
        "sha256sum",
        "shasum",
        "openssl",
    )
    bin_dir = tmp_path / "bin"
    _write_executable(bin_dir / "node", "#!/bin/sh\nprintf '%s\\n' 'v0.0.0'\n")
    _write_executable(bin_dir / "npm", "#!/bin/sh\nexit 1\n")
    return subprocess.run(
        ["/bin/bash", str(SMART_INSTALL)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_dashboard_unavailable_marker_contains_recovery(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)
    script = (
        f'. "{LIB}"; '
        'claude_smart_write_dashboard_unavailable "simulated download failure"; '
        'cat "$HOME/.claude-smart/dashboard-unavailable"'
    )
    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", script],
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert "simulated download failure" in result.stdout
    assert "The learning backend and hooks can still work" in result.stdout
    assert "/claude-smart:restart" in result.stdout
    assert str(tmp_path / ".claude-smart" / "node" / "current") in result.stdout


def test_trim_log_file_preserves_newest_bytes(tmp_path: Path) -> None:
    log = tmp_path / ".claude-smart" / "backend.log"
    log.parent.mkdir()
    log.write_text("0123456789abcde")
    env = _isolated_env(tmp_path)

    result = subprocess.run(
        [
            "/bin/bash",
            "--noprofile",
            "--norc",
            "-c",
            f'. "{LIB}"; claude_smart_trim_log_file "{log}" 10',
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert log.read_text() == "56789abcde"
    assert log.stat().st_size == 10


def test_append_capped_log_keeps_file_under_limit(tmp_path: Path) -> None:
    log = tmp_path / ".claude-smart" / "backend.log"
    log.parent.mkdir()
    log.write_text("0123456789")
    env = _isolated_env(tmp_path)

    result = subprocess.run(
        [
            "/bin/bash",
            "--noprofile",
            "--norc",
            "-c",
            f'. "{LIB}"; claude_smart_append_capped_log "{log}" 12 "abcdef"',
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert log.read_text() == "56789abcdef\n"
    assert log.stat().st_size == 12


def test_backend_log_runner_caps_streamed_output(tmp_path: Path) -> None:
    log = tmp_path / ".claude-smart" / "backend.log"
    env = _isolated_env(tmp_path)

    result = subprocess.run(
        [
            "/bin/bash",
            "--noprofile",
            "--norc",
            str(BACKEND_LOG_RUNNER),
            str(log),
            "120",
            "--",
            "/bin/bash",
            "-c",
            (
                "for i in 1 2 3 4 5 6 7 8 9 10; do "
                "printf 'stdout-%02d-xxxxxxxxxx\\n' \"$i\"; "
                "printf 'stderr-%02d-yyyyyyyyyy\\n' \"$i\" >&2; "
                "done"
            ),
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    content = log.read_text()
    assert log.stat().st_size <= 120
    assert "stderr-10-yyyyyyyyyy" in content
    assert "stdout-01-xxxxxxxxxx" not in content


def test_backend_service_uses_capped_logging() -> None:
    service = (REPO_ROOT / "plugin" / "scripts" / "backend-service.sh").read_text()

    assert "backend-log-runner.sh" in service
    assert "claude_smart_append_capped_log" in service
    assert '>>"$LOG_FILE" 2>&1' not in service
    assert '>>"$LOG_FILE"' not in service


def test_backend_service_forces_utf8_stdio_for_managed_backend() -> None:
    service = (REPO_ROOT / "plugin" / "scripts" / "backend-service.sh").read_text()

    assert 'env PYTHONIOENCODING="${PYTHONIOENCODING:-utf-8}"' in service


def test_backend_service_uses_prepared_venv_reflexio_cli() -> None:
    service = (REPO_ROOT / "plugin" / "scripts" / "backend-service.sh").read_text()

    assert 'claude_smart_prepare_backend_import_context "$PLUGIN_ROOT"' in service
    assert (
        'backend_python="$(claude_smart_plugin_python "$plugin_root")"'
        in LIB.read_text()
    )
    assert '"$backend_python" "$HERE/backend-python-runner.py"' in service
    assert "-- services start" in service
    assert 'uv run --project "$PLUGIN_ROOT" --no-sync --quiet' not in service
    assert "ensure_vendored_reflexio_active" in service
    assert 'plugin_python="$(claude_smart_plugin_python "$PLUGIN_ROOT")"' in service
    assert (
        'uv pip install --project "$PLUGIN_ROOT" --python "$plugin_python" '
        '--quiet --reinstall --no-deps "$vendor"'
    ) in service
    assert 'uv pip check --python "$plugin_python"' in service
    assert 'vendor_pythonpath="$plugin_root/vendor/reflexio"' in LIB.read_text()
    assert 'verify_bundled_reflexio_import "$backend_python"' in service
    assert 'PYTHONPATH="$backend_pythonpath"' in service


def test_backend_service_pins_reflexio_home_to_user_home() -> None:
    service = (REPO_ROOT / "plugin" / "scripts" / "backend-service.sh").read_text()

    assert 'export REFLEXIO_LOG_DIR="${REFLEXIO_LOG_DIR:-$HOME}"' in service


def test_windows_detached_spawn_closes_hook_output_pipes() -> None:
    lib = LIB.read_text()

    assert 'nohup "$@" < /dev/null > /dev/null 2>&1 &' in lib
    assert '[ "${CLAUDE_SMART_SPAWN_KEEP_OUTPUT:-}" = "1" ]' in lib
    assert 'nohup "$@" < /dev/null &' in lib


def test_detached_spawns_with_log_redirection_preserve_output_on_windows() -> None:
    hook_entry = HOOK_ENTRY.read_text()
    backend = (REPO_ROOT / "plugin" / "scripts" / "backend-service.sh").read_text()
    dashboard = (REPO_ROOT / "plugin" / "scripts" / "dashboard-service.sh").read_text()

    assert (
        "CLAUDE_SMART_SPAWN_KEEP_OUTPUT=1 claude_smart_spawn_detached env "
        "CLAUDE_SMART_BOOTSTRAPPING=1"
    ) in hook_entry
    assert (
        "CLAUDE_SMART_SPAWN_KEEP_OUTPUT=1 claude_smart_spawn_detached env "
        "CLAUDE_SMART_BOOTSTRAPPING=1"
    ) in backend
    assert (
        "CLAUDE_SMART_SPAWN_KEEP_OUTPUT=1 claude_smart_spawn_detached env "
        "CLAUDE_SMART_BOOTSTRAPPING=1"
    ) in dashboard
    assert (
        "CLAUDE_SMART_SPAWN_KEEP_OUTPUT=1 claude_smart_spawn_detached "
        '"$NEXT_BIN" start -p "$dashboard_port" -H 127.0.0.1 >>"$LOG_FILE" 2>&1'
        in dashboard
    )
    # The backend runner is a long-lived daemon and is squeezed from both
    # sides: it must NOT opt out of the default close, because opting out
    # without a redirect hands the hook's stdout to the daemon, and a raw
    # redirect here would bypass the capped
    # appender (see test_backend_service_uses_capped_logging).
    assert (
        "CLAUDE_SMART_SPAWN_KEEP_OUTPUT=1 claude_smart_spawn_detached bash "
        '"$HERE/backend-log-runner.sh"'
    ) not in backend


@pytest.mark.skipif(os.name == "nt", reason="exercises the POSIX spawn branch")
def test_detached_spawn_does_not_hold_caller_stdio(tmp_path: Path) -> None:
    """A detached child must not keep the caller's stdout/stderr open.

    Claude Code gives a hook a socketpair for stdout/stderr and waits for EOF
    on it. `backend-service.sh start` spawns a long-lived
    daemon, so if that daemon inherits those fds EOF never arrives and the
    SessionStart hook hangs forever -- the hook's own timeout does not help,
    because its bash has already exited while the daemon holds the fds.

    A pipe has the same EOF semantics as the socketpair, so reading to EOF after
    the spawning script exits is a faithful stand-in: it completes only if no
    surviving child still holds the write end.
    """
    marker = tmp_path / "child.pid"
    script = tmp_path / "spawn.sh"
    script.write_text(
        "#!/usr/bin/env bash\n"
        "set -eu\n"
        f". {shlex.quote(str(LIB))}\n"
        "claude_smart_spawn_detached sleep 30\n"
        f"printf '%s\\n' \"$!\" > {shlex.quote(str(marker))}\n"
    )

    proc = subprocess.Popen(
        ["bash", str(script)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    timed_out = False
    try:
        try:
            proc.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            timed_out = True
    finally:
        # Kill the detached child BEFORE any further read. Killing `proc` does
        # not close a pipe its detached child still holds, so draining first
        # would block until that child exits by itself -- which a real daemon
        # never does. This test only survived that with `sleep 30`; leaving it
        # would make the failure path hang instead of report.
        if marker.exists():
            raw = marker.read_text().strip()
            if raw.isdigit():
                with suppress(ProcessLookupError, PermissionError):
                    os.kill(int(raw), signal.SIGKILL)
        if timed_out:
            proc.kill()
            with suppress(subprocess.TimeoutExpired):  # Cleanup only.
                proc.communicate(timeout=10)

    assert not timed_out, (
        "detached child kept the caller's stdout open: the spawning script "
        "exited but its stdout never reached EOF (claude-smart#163)"
    )

    # The refactor that applies the redirect must not break `$!` for callers --
    # backend-service.sh writes it to the pid file immediately after spawning.
    assert marker.exists(), "spawn script never recorded $!"
    recorded = marker.read_text().strip()
    assert recorded.isdigit() and int(recorded) > 0, (
        f"$! did not survive the spawn helper; got {recorded!r}"
    )


@pytest.mark.skipif(os.name == "nt", reason="exercises POSIX file descriptors")
@pytest.mark.parametrize("keep_output", [False, True])
def test_detached_spawn_does_not_inherit_install_lock(
    tmp_path: Path, keep_output: bool
) -> None:
    """A live detached child must not keep any copy of the install lock."""
    import fcntl

    lock = tmp_path / "install.lock"
    role = tmp_path / "backend.lock"
    launcher_pid = tmp_path / "launcher.pid"
    ready = tmp_path / "service.ready"
    log = tmp_path / "service.log"
    acquire = (
        "import fcntl; "
        "fcntl.flock(8, fcntl.LOCK_EX | fcntl.LOCK_NB); "
        "fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)"
    )
    worker = (
        "import os, sys, time; from pathlib import Path; "
        "print('service output', flush=True); "
        "Path(sys.argv[1]).write_text(f'ready {os.getpid()}'); time.sleep(30)"
    )
    script = tmp_path / "spawn.sh"
    script.write_text(
        "set -eu\n"
        f". {shlex.quote(str(LIB))}\n"
        'exec 8<>"$6" 9<>"$1"\n'
        f'"$2" -c {shlex.quote(acquire)}\n'
        f"CLAUDE_SMART_SPAWN_KEEP_OUTPUT={int(keep_output)} "
        f'claude_smart_spawn_detached "$2" -c {shlex.quote(worker)} "$3" >"$4" 2>&1\n'
        'printf "%s\\n" "$!" > "$5"\n'
    )

    try:
        subprocess.run(
            [
                "/bin/bash",
                str(script),
                str(lock),
                sys.executable,
                str(ready),
                str(log),
                str(launcher_pid),
                str(role),
            ],
            check=True,
            timeout=15,
        )
        pid = int(launcher_pid.read_text())
        assert _wait_for_file_text(ready, f"ready {pid}") == f"ready {pid}"
        os.kill(pid, 0)
        assert log.read_text() == ("service output\n" if keep_output else "")
        for path in (lock, role):
            with path.open("r+") as contender:
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        if launcher_pid.exists():
            with suppress(ProcessLookupError):
                os.kill(int(launcher_pid.read_text()), signal.SIGKILL)


def test_service_start_scripts_recover_missing_dependencies_without_cli_command() -> (
    None
):
    backend = (REPO_ROOT / "plugin" / "scripts" / "backend-service.sh").read_text()
    dashboard = (REPO_ROOT / "plugin" / "scripts" / "dashboard-service.sh").read_text()

    assert (
        "[claude-smart] backend: uv not on PATH; starting installer in background"
        in backend
    )
    assert "claude_smart_spawn_detached env CLAUDE_SMART_BOOTSTRAPPING=1" in backend
    assert (
        "[claude-smart] backend: uv not on PATH; installer recovery scheduled; skipping"
        in backend
    )
    assert (
        "[claude-smart] dashboard: npm is not on PATH; starting installer in background"
        in dashboard
    )
    assert "claude_smart_spawn_detached env CLAUDE_SMART_BOOTSTRAPPING=1" in dashboard
    assert "CLAUDE_SMART_INSTALL_PRIVATE_NODE_ONLY=1" in dashboard
    assert (
        "npm is not on PATH; installer recovery scheduled; dashboard cannot start yet"
        in dashboard
    )


def test_backend_service_skips_local_start_for_remote_reflexio_url() -> None:
    backend = (REPO_ROOT / "plugin" / "scripts" / "backend-service.sh").read_text()
    lib = (REPO_ROOT / "plugin" / "scripts" / "_lib.sh").read_text()

    assert "claude_smart_source_reflexio_env" in backend
    assert "claude_smart_reflexio_url_is_remote()" in lib
    assert "remote REFLEXIO_URL configured; skipping local backend start" in backend
    assert "remote configured at $REFLEXIO_URL" in backend


@pytest.mark.parametrize(
    ("url", "custom"),
    [
        ("http://localhost:9000/", True),
        ("http://localhost:9000/prefix/", True),
        ("http://[::1]:8071/", True),
        # The client urljoins /api/... onto the URL, so a path prefix on the
        # bundled origin still reaches the bundled backend.
        ("http://localhost:8071/prefix/", False),
        ("http://localhost:8071/", False),
        ("http://127.0.0.1:8071", False),
    ],
)
def test_backend_service_never_starts_the_bundled_backend_for_a_custom_local_server(
    tmp_path: Path, url: str, custom: bool
) -> None:
    # SessionStart runs `backend-service.sh start` directly. For the user's
    # own loopback server the hooks call that server, so the bundled backend
    # must not be started there either (the installer already starts nothing).
    runtime_env = tmp_path / ".claude-smart" / ".env"
    runtime_env.parent.mkdir()
    runtime_env.write_text(f'REFLEXIO_URL="{url}"\nREFLEXIO_API_KEY="k"\n')
    env = {
        "HOME": str(tmp_path),
        "PATH": "/usr/bin:/bin",
        "SHELL": "/bin/sh",
        # Never start a real backend from the bundled-endpoint rows.
        "CLAUDE_SMART_BACKEND_AUTOSTART": "0",
    }
    script = str(REPO_ROOT / "plugin" / "scripts" / "backend-service.sh")
    start = subprocess.run(
        ["/bin/bash", script, "start"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    status = subprocess.run(
        ["/bin/bash", script, "status"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert start.returncode == 0, start.stderr
    log = tmp_path / ".claude-smart" / "backend.log"
    skipped = log.exists() and "is your own local Reflexio server" in log.read_text()
    assert skipped is custom
    assert ("custom local server configured" in status.stdout) is custom


def test_smart_install_repairs_local_env_defaults(tmp_path: Path) -> None:
    _root, script, env = _prepare_smart_install_sync_fixture(tmp_path, mode="fresh")
    env.update(
        CLAUDE_SMART_DEFER_SERVICES="1",
        CLAUDE_SMART_NODE_BASE_URL=(tmp_path / "offline-only").as_uri(),
    )
    result = subprocess.run(
        ["/bin/bash", str(script)],
        check=False,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / ".claude-smart/install-failed").exists()
    text = (tmp_path / ".claude-smart/.env").read_text()
    assert "CLAUDE_SMART_USE_LOCAL_CLI=" not in text
    assert "REFLEXIO_NATIVE_CLI_MODEL=" not in text
    assert 'CLAUDE_SMART_READ_ONLY="0"\n' in text
    assert "CLAUDE_SMART_HOST=" not in text
    assert "REFLEXIO_ROW_LIMIT_INTERACTIONS=500\n" in text
    assert result.stdout == ""


def _smart_install_functions(*names: str) -> str:
    lines = SMART_INSTALL.read_text().splitlines()
    out: list[str] = []
    for name in names:
        start = lines.index(f"{name}() {{")
        end = lines.index("}", start)
        out.extend(lines[start : end + 1])
    return "\n".join(out)


@pytest.mark.parametrize(
    ("file_text", "local"),
    [
        ('REFLEXIO_URL="https://www.reflexio.ai/"\nREFLEXIO_API_KEY="k"\n', False),
        ('REFLEXIO_URL="http://localhost:9000/"\nREFLEXIO_API_KEY="k"\n', True),
        ('REFLEXIO_URL="https://www.reflexio.ai/"\n', False),
    ],
)
def test_smart_install_seeds_local_defaults_whenever_runtime_is_local(
    tmp_path: Path, file_text: str, local: bool
) -> None:
    env_file = tmp_path / ".claude-smart" / ".env"
    env_file.parent.mkdir()
    env_file.write_text(file_text)
    _root, script, env = _prepare_smart_install_sync_fixture(tmp_path, mode="fresh")
    env.update(
        CLAUDE_SMART_DEFER_SERVICES="1",
        CLAUDE_SMART_NODE_BASE_URL=(tmp_path / "offline-only").as_uri(),
    )
    for key in ("REFLEXIO_URL", "REFLEXIO_API_KEY", "CLAUDE_SMART_USE_LOCAL_CLI"):
        env.pop(key, None)
    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", str(script)],
        check=False,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / ".claude-smart/install-failed").exists()
    assert result.stdout == ""
    text = env_file.read_text()
    assert "CLAUDE_SMART_USE_LOCAL_CLI=" not in text
    assert "REFLEXIO_NATIVE_CLI_MODEL=" not in text
    assert ("REFLEXIO_ROW_LIMIT_INTERACTIONS=" in text) is local
    assert text.startswith(file_text)
    if not local:
        assert text == file_text


def test_shell_bootstrap_leaves_pointer_publication_to_the_npx_installer(
    tmp_path: Path,
) -> None:
    _root, script, env = _prepare_smart_install_sync_fixture(tmp_path, mode="fresh")
    env["CLAUDE_SMART_DEFER_SERVICES"] = "1"
    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", str(script)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / ".claude-smart" / "install-complete").exists()
    selected = tmp_path / ".reflexio" / "plugin-root"
    assert not os.path.lexists(selected)
    assert not selected.with_suffix(".txt").exists()


@pytest.mark.parametrize("defer", ["1", ""])
def test_smart_install_defers_the_backend_start_for_the_npx_installer(
    tmp_path: Path, defer: str
) -> None:
    here = tmp_path / "scripts"
    here.mkdir()
    _write_executable(
        here / "backend-service.sh", '#!/bin/sh\necho "$1" >> "$HOME/backend.log"\n'
    )
    script = (
        f'HERE="{here}"\n'
        + _smart_install_functions("start_backend_service")
        + "\nstart_backend_service\n"
    )
    env = _isolated_env(tmp_path)
    env["CLAUDE_SMART_DEFER_SERVICES"] = defer
    result = subprocess.run(
        ["/bin/bash", "-c", script],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "backend.log").exists() is (defer != "1")
    # The dashboard build spawn is gated on the same variable.
    text = SMART_INSTALL.read_text()
    gate = text.index('if [ "${CLAUDE_SMART_DEFER_SERVICES:-}" = "1" ]; then')
    assert gate < text.index(
        'claude_smart_spawn_detached bash "$HERE/dashboard-build.sh"'
    )


def test_python_import_probe_uses_plugin_python(tmp_path: Path) -> None:
    python_path = tmp_path / ".venv" / "Scripts" / "python.exe"
    python_path.parent.mkdir(parents=True)
    python_path.write_text("#!/usr/bin/env bash\ncat >/dev/null\nexit 0\n")
    python_path.chmod(0o755)
    script = (
        f'. "{LIB}"; '
        "claude_smart_is_windows() { return 0; }; "
        f'claude_smart_python_imports "{tmp_path}" onnxruntime'
    )

    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", script],
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def test_python_import_probe_fails_when_module_import_fails(
    tmp_path: Path,
) -> None:
    python_path = tmp_path / ".venv" / "Scripts" / "python.exe"
    python_path.parent.mkdir(parents=True)
    python_path.write_text("#!/usr/bin/env bash\ncat >/dev/null\nexit 1\n")
    python_path.chmod(0o755)
    script = (
        f'. "{LIB}"; '
        "claude_smart_is_windows() { return 0; }; "
        f'claude_smart_python_imports "{tmp_path}" onnxruntime'
    )

    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", script],
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 1


def test_reflexio_env_file_overrides_stale_managed_process_env(
    tmp_path: Path,
) -> None:
    env_path = tmp_path / ".claude-smart" / ".env"
    env_path.parent.mkdir()
    env_path.write_text(
        'REFLEXIO_URL="https://www.reflexio.ai/"\nREFLEXIO_API_KEY="rflx-file-secret"\n'
    )

    script = (
        f'. "{LIB}"; '
        "claude_smart_source_reflexio_env; "
        'printf "%s\\n%s\\n" "$REFLEXIO_URL" "$REFLEXIO_API_KEY"'
    )
    env = _isolated_env(tmp_path)
    env["REFLEXIO_URL"] = "https://stale.example/"
    env["REFLEXIO_API_KEY"] = "rflx-stale-secret"

    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", script],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "https://www.reflexio.ai/",
        "rflx-file-secret",
    ]


def test_reflexio_env_loader_exports_read_only_flag(tmp_path: Path) -> None:
    env_path = tmp_path / ".claude-smart" / ".env"
    env_path.parent.mkdir()
    env_path.write_text('CLAUDE_SMART_READ_ONLY="1"\n')

    script = (
        f'. "{LIB}"; '
        "claude_smart_source_reflexio_env; "
        'printf "%s\\n" "${CLAUDE_SMART_READ_ONLY:-}"'
    )
    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", script],
        env=_isolated_env(tmp_path),
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "1"


def test_reflexio_env_loader_keeps_retired_host_opaque(tmp_path: Path) -> None:
    env_path = tmp_path / ".claude-smart" / ".env"
    env_path.parent.mkdir()
    env_path.write_text('CLAUDE_SMART_HOST="opencode"\n')

    script = (
        f'. "{LIB}"; '
        "claude_smart_source_reflexio_env; "
        'printf "%s\\n" "${CLAUDE_SMART_HOST:-}"'
    )
    env = _isolated_env(tmp_path)
    env.pop("CLAUDE_SMART_HOST", None)

    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", script],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "\n"
    assert env_path.read_text() == 'CLAUDE_SMART_HOST="opencode"\n'


_MODE_SCENARIOS = {
    "file managed": (
        'REFLEXIO_URL="https://www.reflexio.ai/"\nREFLEXIO_API_KEY="rflx-a"\n',
        {},
    ),
    "file key, no url": ('REFLEXIO_API_KEY="rflx-a"\n', {}),
    # The runtime ignores the exported URL once that shell is gone, so install
    # must persist it next to the file key.
    "file key, shell remote url": (
        'REFLEXIO_API_KEY="rflx-a"\n',
        {"REFLEXIO_URL": "https://managed.example/"},
    ),
    "shell key only": ("", {"REFLEXIO_API_KEY": "rflx-shell"}),
    # Policy: a key only exported in the install shell never makes install
    # managed; the keyless file URL is pruned and no secret is written.
    "file remote url + shell-only key": (
        'REFLEXIO_URL="https://www.reflexio.ai/"\n',
        {"REFLEXIO_API_KEY": "rflx-shell"},
    ),
    "empty file key beats shell key": (
        'REFLEXIO_URL="https://www.reflexio.ai/"\nREFLEXIO_API_KEY=\n',
        {"REFLEXIO_API_KEY": "rflx-shell"},
    ),
    "shell local url + key": (
        "",
        {"REFLEXIO_URL": "http://localhost:9000/", "REFLEXIO_API_KEY": "rflx-shell"},
    ),
    "quoted whitespace url": (
        'REFLEXIO_URL=" http://localhost:8071/"\nREFLEXIO_API_KEY="k"\n',
        {},
    ),
    "https loopback": (
        'REFLEXIO_URL="https://localhost:8081"\nREFLEXIO_API_KEY="k"\n',
        {},
    ),
    # A keyed plain-http loopback URL is local mode; it keeps its URL.
    "file local url + key": (
        'REFLEXIO_URL="http://localhost:9000/"\nREFLEXIO_API_KEY="k"\n',
        {},
    ),
    "nothing": ("", {}),
}


@pytest.mark.parametrize("scenario", sorted(_MODE_SCENARIOS))
def test_installer_mode_matches_runtime_resolution(
    tmp_path: Path, scenario: str
) -> None:

    from dotenv import dotenv_values

    file_text, exported = _MODE_SCENARIOS[scenario]
    path = tmp_path / ".claude-smart/.env"
    path.parent.mkdir()
    path.write_text(file_text)
    saved = dotenv_values(stream=StringIO(file_text))
    args = () if saved.get("REFLEXIO_API_KEY") else ("--backend", "local")
    local_scenarios = {
        "empty file key beats shell key",
        "file local url + key",
        "file remote url + shell-only key",
        "nothing",
        "shell key only",
        "shell local url + key",
    }
    provider_args = ("--provider", "claude-code") if scenario in local_scenarios else ()
    result = _run_public_setup(tmp_path, *args, *provider_args, env_extra=exported)
    if scenario == "quoted whitespace url":
        # Confirmation refuses an invalid managed HTTP endpoint rather than
        # silently reclassifying/rewriting an old selection.
        assert result.returncode != 0
        assert "HTTPS" in result.stderr
        assert path.read_text() == file_text
        return
    assert result.returncode == 0, result.stdout + result.stderr
    managed = "Backend: Managed Reflexio" in result.stdout
    assert managed or "Backend: Local Reflexio" in result.stdout
    for inherited in ({}, exported):
        env = _isolated_env(tmp_path)
        env.update(inherited)
        loaded = subprocess.run(
            [
                "/bin/bash",
                "--noprofile",
                "--norc",
                "-c",
                f'. "{LIB}"; claude_smart_source_reflexio_env; if claude_smart_reflexio_url_is_remote; then echo remote; else echo local; fi; echo "key=${{REFLEXIO_API_KEY:+set}}"',
            ],
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        mode, key = loaded.stdout.split()
        assert (mode == "remote") == managed, (result.stdout, path.read_text())
        if managed:
            assert key == "key=set"
    assert "rflx-shell" not in path.read_text()
    if not managed:
        assert (
            "REFLEXIO_NATIVE_CLI_MODEL=local-cli/claude-code/sonnet" in path.read_text()
        )
        assert "CLAUDE_SMART_USE_LOCAL_CLI=" not in path.read_text()


def test_no_code_path_uses_the_shared_reflexio_env_file() -> None:
    """Class guard: the runtime reads ~/.claude-smart/.env, so a code path
    that uses ~/.reflexio/.env reports and edits config the runtime never
    reads. Only the named legacy-migration constants may reference it."""
    literal = re.compile(
        r"""\.reflexio/\.env|["']\.reflexio["']\s*(,|/)\s*["']\.env["']"""
    )
    # A directory constant holding ~/.reflexio (REFLEXIO_DIR, _REFLEXIO_DIR, ...)
    # joined with ".env" is the same path spelled indirectly — the form the
    # Codex hook used, which a literal-only scan missed.
    dir_const = re.compile(
        r"""\b([A-Za-z_]\w*)\s*=\s*[^\n]*["']\.reflexio["']\s*\)?\s*;?\s*$"""
    )
    comment = re.compile(r"^\s*(#|//|\*|/\*)")
    roots = [
        REPO_ROOT / "bin",
        REPO_ROOT / "scripts",
        REPO_ROOT / "plugin" / "scripts",
        REPO_ROOT / "plugin" / "src",
        REPO_ROOT / "plugin" / "dashboard" / "app",
        REPO_ROOT / "plugin" / "dashboard" / "lib",
    ]
    offenders = []
    for root in roots:
        for path in root.rglob("*"):
            if path.suffix not in {".js", ".mjs", ".ts", ".tsx", ".sh", ".py"}:
                continue
            if "node_modules" in path.parts:
                continue
            text = path.read_text(errors="ignore")
            names = {
                m.group(1)
                for line in text.splitlines()
                if (m := dir_const.search(line)) and not comment.match(line)
            }
            joined = [
                re.compile(rf"""\b{re.escape(name)}\b\s*(,|/)\s*["']\.env["']""")
                for name in names
            ]
            for n, line in enumerate(text.splitlines(), 1):
                hit = literal.search(line) or any(j.search(line) for j in joined)
                if not hit or comment.match(line):
                    continue
                if "LEGACY_REFLEXIO_ENV" in line:
                    continue
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{n}: {line.strip()}")
    assert offenders == []


def _run_public_setup(
    tmp_path: Path, *arguments: str, env_extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    from tests.test_install_guide import fake_guide, guide_env

    installer = tmp_path / "package/bin/claude-smart.js"
    if installer.exists():
        env = guide_env(tmp_path)
        env["PATH"] = str(tmp_path / "fake-bin") + os.pathsep + env["PATH"]
        env["NODE_OPTIONS"] = f'--require "{tmp_path / "managed-fetch-stub.cjs"}"'
    else:
        installer, env = fake_guide(tmp_path)
    # Configuration tests defer startup; service behavior has owned-listener tests.
    env["CLAUDE_SMART_DEFER_SHARED_SERVICES"] = "1"
    env.update(env_extra or {})
    return subprocess.run(
        [
            node_bin(),
            str(installer),
            "setup",
            "--host",
            "claude-code",
            "--yes",
            *arguments,
        ],
        check=False,
        env=env,
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=30,
    )


def test_public_local_choice_preserves_other_tools_and_does_not_copy_shell_secrets(
    tmp_path: Path,
) -> None:
    legacy = tmp_path / ".reflexio/.env"
    legacy.parent.mkdir()
    original = 'REFLEXIO_URL="https://managed.example/"\n'
    legacy.write_text(original)
    result = _run_public_setup(
        tmp_path,
        "--backend",
        "local",
        "--provider",
        "claude-code",
        env_extra={
            "REFLEXIO_URL": "https://stale.example/",
            "REFLEXIO_API_KEY": "shell-secret",
        },
    )
    assert result.returncode == 0, result.stderr
    assert legacy.read_text() == original
    text = (tmp_path / ".claude-smart/.env").read_text()
    assert (
        dotenv_values(stream=StringIO(text), interpolate=False)["REFLEXIO_URL"]
        == "http://localhost:8071/"
    )
    assert (
        dotenv_values(stream=StringIO(text), interpolate=False).get("REFLEXIO_API_KEY")
        == ""
    )
    assert "shell-secret" not in text
    assert "CLAUDE_SMART_HOST=" not in text


def test_public_install_preserves_legacy_learning_host_across_integrations(
    tmp_path: Path,
) -> None:
    legacy = tmp_path / ".reflexio/.env"
    selected = tmp_path / ".claude-smart/.env"
    for path in (legacy, selected):
        path.parent.mkdir()
        path.write_text('# keep\nCLAUDE_SMART_HOST=codex\nCLAUDE_SMART_READ_ONLY="1"\n')
    original = legacy.read_bytes()
    result = _run_public_setup(tmp_path, "--backend", "local")
    # A coding-host fallback did not establish an independent learning host.
    # Require confirmation rather than silently switching Codex to Claude.
    assert result.returncode != 0
    assert "explicit --provider" in result.stderr
    assert selected.read_bytes() == original
    assert legacy.read_bytes() == original
    result = _run_public_setup(tmp_path, "--backend", "local", "--provider", "codex")
    assert result.returncode == 0, result.stderr
    assert legacy.read_bytes() == original
    text = selected.read_text()
    assert "CLAUDE_SMART_HOST=codex" in text
    assert (
        dotenv_values(stream=StringIO(text), interpolate=False).get(
            "REFLEXIO_NATIVE_CLI_MODEL"
        )
        == "local-cli/codex"
    )
    assert (
        dotenv_values(stream=StringIO(text), interpolate=False).get(
            "CLAUDE_SMART_READ_ONLY"
        )
        == "1"
    )
    assert "REFLEXIO_ROW_LIMIT_INTERACTIONS=500" in text


def test_node_installer_supports_managed_reflexio_setup() -> None:
    installer = NODE_INSTALLER.read_text()

    assert 'const MANAGED_REFLEXIO_URL = "https://www.reflexio.ai/";' in installer
    assert 'cmd === "setup"' in installer
    assert 'parseOptionalArg(args, "--api-key")' not in installer
    assert '"--read-only"' not in installer
    assert "REFLEXIO_API_KEY" in installer
    script = SMART_INSTALL.read_text()
    assert "configured managed Reflexio" not in script


def test_node_installer_restores_publish_hooks_from_source(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for Node installer test")

    plugin_root = tmp_path / "plugin"
    hooks = plugin_root / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "hooks.json").write_text('{"hooks":{"SessionStart":[]}}\n')

    script = (
        f"const installer = require({json.dumps(str(NODE_INSTALLER))});"
        f"installer.restorePublishHooksFromSource({json.dumps(str(plugin_root))});"
    )
    result = subprocess.run(
        [node, "-e", script],
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    restored = json.loads((hooks / "hooks.json").read_text())["hooks"]
    assert "Stop" in restored
    assert "SessionEnd" in restored


def _copy_prepared_policy_owner(plugin_root: Path) -> None:
    owner = plugin_root / "src/claude_smart"
    owner.mkdir(parents=True, exist_ok=True)
    for name in (
        "__init__.py",
        "env_config.py",
        "native_selection.py",
        "opencode_scope.py",
    ):
        shutil.copy2(REPO_ROOT / "plugin/src/claude_smart" / name, owner / name)


def _seed_prepared_policy(home: Path, provider: str) -> None:
    """Explicit operational fixture policy; public-guide tests own collection."""
    path = home / ".claude-smart/.env"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        'REFLEXIO_URL="http://localhost:8071/"\nREFLEXIO_API_KEY=""\n'
        'CLAUDE_SMART_READ_ONLY="0"\n'
        f'REFLEXIO_NATIVE_CLI_MODEL="local-cli/{provider}"\n'
    )


def _fake_claude_code_package(tmp_path: Path, smart_install: str) -> Path:
    """A minimal npm package for the Claude Code install path: the real
    installer plus a fake smart-install.sh and a backend-service.sh that only
    logs, so no test bootstraps a real runtime or starts a real backend."""
    package_root = tmp_path / "package"
    scripts = package_root / "plugin" / "scripts"
    (package_root / "bin").mkdir(parents=True)
    scripts.mkdir(parents=True)
    shutil.copy2(NODE_INSTALLER, package_root / "bin" / "claude-smart.js")
    shutil.copy2(REPO_ROOT / "plugin/scripts/connection-settings.js", scripts)
    shutil.copy2(
        REPO_ROOT / "bin" / "install-guide.js",
        package_root / "bin" / "install-guide.js",
    )
    (package_root / "package.json").write_text('{"name": "claude-smart"}\n')
    for name in ("pyproject.toml", "uv.lock", "settings-owner.requirements.txt"):
        shutil.copy2(REPO_ROOT / "plugin" / name, package_root / "plugin" / name)
    # Shared Node preparation invokes the real import-light repair owner.
    _copy_prepared_policy_owner(package_root / "plugin")
    for name in (
        "guided-command.sh",
        "guided-legacy-service-entry.sh",
        "guided-legacy-service.sh",
        "guided-service-state.sh",
        "service-cutover-flock.py",
        "service-cutover-lock.ps1",
    ):
        shutil.copy2(REPO_ROOT / "plugin/scripts" / name, scripts)
    # Local guided setup prepares the same complete runtime for every host.
    # Exercise real hook rendering and native admission, rather than stubbing
    # their validation as a successful settings publication.
    shutil.copytree(REPO_ROOT / "plugin/hooks", package_root / "plugin/hooks")
    shutil.copy2(REPO_ROOT / "plugin/scripts/backend-python-runner.py", scripts)
    for name in ("opencode-claude-compat", "opencode-claude-compat.js"):
        shutil.copy2(REPO_ROOT / "plugin/scripts" / name, scripts)
    _write_executable(scripts / "smart-install.sh", smart_install)
    _write_executable(
        scripts / "backend-service.sh",
        "#!/bin/sh\n"
        'if [ "$1" = status ]; then\n'
        '  if [ -f "$HOME/backend-status" ]; then cat "$HOME/backend-status"; else echo "not running"; fi\n'
        "  exit 0\n"
        "fi\n"
        'printf \'%s\\n\' "$*" >> "$HOME/backend-service.log"\nexit 0\n',
    )
    return package_root


def _run_fake_claude_code_install(
    tmp_path: Path, package_root: Path, extra_env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for Node installer test")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    _write_executable(fake_bin / "claude", _fake_claude_install_script())
    if not (tmp_path / ".claude-smart/.env").exists():
        _seed_prepared_policy(tmp_path, "claude-code")
    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    env["CLAUDE_SMART_DASHBOARD_AUTOSTART"] = "0"
    # The pytest runtime fixture exports Claude as its own host. This child
    # exercises saved settings unless the test deliberately supplies a caller.
    env.pop("CLAUDE_SMART_HOST", None)
    for key in ("REFLEXIO_URL", "REFLEXIO_API_KEY", "CLAUDE_SMART_BACKEND_AUTOSTART"):
        env.pop(key, None)
    env.update(extra_env)
    return subprocess.run(
        [node, str(package_root / "bin" / "claude-smart.js"), "install"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        # An orphaned child holding stdout would otherwise hang the suite.
        timeout=120,
    )


def node_bin() -> str:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for Node installer test")
    return node


def _wait_for_file_text(path: Path, expected: str, timeout: float = 5) -> str:
    """Await observable output from detached service workers, with a bounded failure."""
    deadline = time.monotonic() + timeout
    text = ""
    while time.monotonic() < deadline:
        text = path.read_text() if path.exists() else ""
        if expected in text:
            return text
        time.sleep(0.05)
    pytest.fail(f"Detached worker did not emit {expected!r} to {path}: {text}")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_in_place_claude_install_refreshes_dashboard_tools(tmp_path: Path) -> None:
    package = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 0\n")
    stable_package = tmp_path / ".claude-smart/claude-code/claude-smart"
    stable_package.parent.mkdir(parents=True)
    package.rename(stable_package)
    plugin = stable_package / "plugin"
    receipt = plugin / "guide-service-paths"
    receipt.write_bytes(os.fsencode(tmp_path / "stale") + b"\0")
    node_tools = tmp_path / "node-tools"
    npm_tools = tmp_path / "npm-tools"
    uv_tools = tmp_path / "uv-tools"
    native_tools = tmp_path / "native-tools"
    for directory in (node_tools, npm_tools, uv_tools, native_tools):
        directory.mkdir()
    _write_executable(node_tools / "node", "#!/bin/sh\nprintf 'setup-node\\n'\n")
    _write_executable(npm_tools / "node", "#!/bin/sh\nexit 127\n")
    _write_executable(npm_tools / "npm", "#!/bin/sh\nnode --version\n")
    _write_executable(uv_tools / "uv", "#!/bin/sh\nexit 0\n")
    _write_executable(native_tools / "codex", "#!/bin/sh\nexit 0\n")
    setup_path = (
        tmp_path / "fake-bin",
        node_tools,
        npm_tools,
        uv_tools,
        native_tools,
    )
    result = _run_fake_claude_code_install(
        tmp_path,
        stable_package,
        {"PATH": os.pathsep.join([*map(str, setup_path), os.environ["PATH"]])},
    )
    assert result.returncode == 0, result.stderr
    fallback_paths = receipt.read_bytes().split(b"\0")
    assert fallback_paths[: len(setup_path)] == [
        os.fsencode(directory) for directory in setup_path
    ]
    assert os.fsencode(tmp_path / "stale") not in fallback_paths

    scripts = plugin / "scripts"
    for name in ("_lib.sh", "dashboard-build.sh"):
        shutil.copy2(LIB.parent / name, scripts)
    (plugin / "dashboard").mkdir()
    env = _isolated_env(tmp_path)
    env["PATH"] = _minimal_path(
        tmp_path,
        "dirname",
        "mkdir",
        "rmdir",
        "rm",
        "awk",
        "uname",
        "bash",
    )
    result = subprocess.run(
        ["/bin/bash", str(scripts / "dashboard-build.sh")],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    log = (tmp_path / ".claude-smart/dashboard.log").read_text()
    assert "setup-node" in log
    assert "dashboard build: complete" in log


@pytest.mark.parametrize("managed", [True, False])
def test_node_install_summary_claims_a_backend_only_when_one_runs(
    tmp_path: Path, managed: bool
) -> None:
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 0\n")
    if managed:
        runtime_env = tmp_path / ".claude-smart" / ".env"
        runtime_env.parent.mkdir()
        runtime_env.write_text(
            'REFLEXIO_URL="https://www.reflexio.ai/"\nREFLEXIO_API_KEY="k"\n'
        )
    result = _run_fake_claude_code_install(
        tmp_path, package_root, {"BACKEND_PORT": str(_free_port())}
    )
    assert result.returncode == 0, result.stderr
    claims = (
        "The reflexio backend and dashboard auto-start on session start."
        in result.stdout
    )
    assert claims is not managed
    # Managed mode stops the old backend; local reinstall restarts it so a
    # healthy listener still using an old bind address cannot survive upgrade.
    log = (tmp_path / "backend-service.log").read_text().splitlines()
    assert log == (["stop"] if managed else ["preflight", "stop", "start"])


def test_node_install_survives_a_failed_version_record(tmp_path: Path) -> None:
    """`plugin update` only refreshes the version Claude Code lists.

    The runtime is already installed and correct when it runs, so a failure
    there must warn with the manual command rather than fail the install.
    """
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\n")

    result = _run_fake_claude_code_install(
        tmp_path, package_root, {"FAKE_CLAUDE_UPDATE_EXIT": "3"}
    )

    assert result.returncode == 0, result.stderr
    assert "`claude plugin update claude-smart@reflexioai` failed (exit 3)" in (
        result.stderr
    )
    assert "claude-smart installed and dependencies are prepared" in result.stdout


def test_node_install_bootstraps_stable_copy_in_managed_mode(tmp_path: Path) -> None:
    # Claude Code runs a local-directory marketplace plugin in place, so the
    # marketplace must be the stable copy (never the prunable npx dir) and that
    # copy's plugin dir is the one root bootstrapped, linked, and reported.
    package_root = _fake_claude_code_package(
        tmp_path,
        "#!/bin/sh\n"
        '[ "$REFLEXIO_URL" = "https://www.reflexio.ai/" ] || exit 41\n'
        '[ "$REFLEXIO_API_KEY" = "rflx-test-secret" ] || exit 42\n'
        'printf \'%s\\n\' "$PWD" > "$HOME/bootstrap-ran"\n',
    )
    runtime_env = tmp_path / ".claude-smart" / ".env"
    runtime_env.parent.mkdir()
    runtime_env.write_text(
        'REFLEXIO_URL="https://www.reflexio.ai/"\nREFLEXIO_API_KEY="rflx-test-secret"\n'
    )

    result = _run_fake_claude_code_install(tmp_path, package_root, {})

    assert result.returncode == 0, result.stderr
    stable_plugin = (
        tmp_path / ".claude-smart" / "claude-code" / "claude-smart" / "plugin"
    )
    assert (tmp_path / "claude.log").read_text().splitlines() == [
        f"claude plugin marketplace add {stable_plugin.parent}",
        "claude plugin install claude-smart@reflexioai",
        "claude plugin update claude-smart@reflexioai",
    ]
    assert (tmp_path / "bootstrap-ran").read_text().strip() == str(stable_plugin)
    assert (tmp_path / ".reflexio" / "plugin-root").resolve() == stable_plugin
    assert f"Prepared claude-smart runtime at {stable_plugin}." in result.stdout
    assert (
        "Memory storage and background learning run on Reflexio cloud" in result.stdout
    )
    # Managed mode only stops a leftover bundled backend; it never starts one.
    assert (tmp_path / "backend-service.log").read_text().splitlines() == ["stop"]
    assert "CLAUDE_SMART_HOST=" not in runtime_env.read_text()


@pytest.mark.parametrize("backend_state", ["down", "up", "foreign"])
def test_node_install_ignores_foreign_reflexio_env_and_probes_backend(
    tmp_path: Path, backend_state: str
) -> None:
    # The incident: ~/.reflexio/.env held an enterprise dev server's URL and
    # key, the installer announced "managed Reflexio at https://localhost:8081"
    # while the hooks (which read ~/.claude-smart/.env) ran locally, and it
    # printed "Started" for a backend it never checked.
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 0\n")
    legacy_env = tmp_path / ".reflexio" / ".env"
    legacy_env.parent.mkdir()
    legacy_text = (
        'REFLEXIO_URL="https://localhost:8081"\nREFLEXIO_API_KEY="rflx-dev-key"\n'
    )
    legacy_env.write_text(legacy_text)
    port = _free_port()
    server = None
    backend_up = backend_state != "down"
    # "foreign": something else answers /health on the port, and
    # backend-service.sh's identity check says it is not claude-smart's.
    (tmp_path / "backend-status").write_text(
        f"running on http://localhost:{port} (bundled Reflexio at /x)\n"
        if backend_state == "up"
        else f"foreign or ambiguous backend on http://localhost:{port} (not managed by claude-smart)\n"
    )
    if backend_up:

        class Health(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(200 if self.path == "/health" else 404)
                self.end_headers()

            def log_message(self, format: str, *_args: object) -> None:
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Health)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        result = _run_fake_claude_code_install(
            tmp_path, package_root, {"BACKEND_PORT": str(port)}
        )
    finally:
        if server:
            server.shutdown()

    assert result.returncode == 0, result.stderr
    assert "Using managed Reflexio" not in result.stdout
    assert "Migrated" not in result.stdout
    assert legacy_env.read_text() == legacy_text
    runtime_text = (tmp_path / ".claude-smart" / ".env").read_text()
    assert 'REFLEXIO_URL="http://localhost:8071/"' in runtime_text
    assert (
        dotenv_values(stream=StringIO(runtime_text), interpolate=False).get(
            "REFLEXIO_API_KEY"
        )
        == ""
    )
    assert "CLAUDE_SMART_HOST=" not in runtime_text
    assert (tmp_path / "backend-service.log").read_text().splitlines() == [
        "preflight",
        "stop",
        "start",
    ]
    healthy = f"Backend healthy at http://localhost:{port}/." in result.stdout
    assert healthy is (backend_state == "up")
    assert ("Backend is still starting" in result.stdout) is not backend_up
    assert ("is not a claude-smart backend" in result.stdout) is (
        backend_state == "foreign"
    )
    assert "Started claude-smart backend service" not in result.stdout


@pytest.mark.parametrize("marker", [False, True])
def test_node_install_reports_dashboard_only_when_marker_answers(
    tmp_path: Path, marker: bool
) -> None:
    # dashboard-service.sh never replaces a foreign app on the dashboard port,
    # so install must not report that app as the dashboard.
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 0\n")
    port = _free_port()

    class App(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            if marker and self.path == "/api/health":
                self.send_header("x-claude-smart-dashboard", "1")
            self.end_headers()

        def log_message(self, format: str, *_args: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), App)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        result = _run_fake_claude_code_install(
            tmp_path,
            package_root,
            {
                "DASHBOARD_PORT": str(port),
                "CLAUDE_SMART_DASHBOARD_AUTOSTART": "1",
                "CLAUDE_SMART_BACKEND_AUTOSTART": "0",
            },
        )
    finally:
        server.shutdown()

    assert result.returncode == 0, result.stderr
    running = (
        f"Local dashboard: http://localhost:{port}/ · default data source: Local Reflexio."
        in result.stdout
    )
    assert running is marker
    assert ("without the claude-smart dashboard marker" in result.stdout) is not marker


@pytest.mark.parametrize("bootstrap_ok", [False, True])
def test_node_install_keeps_previous_stable_copy_until_install_succeeds(
    tmp_path: Path, bootstrap_ok: bool
) -> None:
    # An update replaces the stable copy before the Claude CLI steps and the
    # dependency bootstrap run; the copy filter skips .venv. A failure after
    # that must put the prepared previous copy back, not leave Claude Code
    # pointed at an unprepared directory.
    package_root = _fake_claude_code_package(
        tmp_path, "#!/bin/sh\nexit 0\n" if bootstrap_ok else "#!/bin/sh\nexit 7\n"
    )
    stable = tmp_path / ".claude-smart" / "claude-code" / "claude-smart"
    (stable / "plugin" / ".venv").mkdir(parents=True)
    (stable / "plugin" / ".venv" / "prepared").write_text("old runtime\n")

    result = _run_fake_claude_code_install(tmp_path, package_root, {})

    assert (result.returncode == 0) is bootstrap_ok, result.stderr
    prepared = stable / "plugin" / ".venv" / "prepared"
    if bootstrap_ok:
        assert not prepared.exists()
        assert (stable / "plugin" / "scripts" / "smart-install.sh").exists()
    else:
        assert prepared.read_text() == "old runtime\n"
        assert "restored the previous claude-smart package" in result.stderr
    assert sorted(p.name for p in stable.parent.iterdir()) == ["claude-smart"]


def test_node_first_migration_keeps_old_registration_when_bootstrap_fails(
    tmp_path: Path,
) -> None:
    # Upgrading from a release that registered the npx dir: there is no
    # stable copy to roll back to, so Claude Code must not be repointed at
    # the new copy until its runtime is prepared.
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 7\n")
    old_root = tmp_path / "npx-old" / "plugin"
    (old_root / "scripts").mkdir(parents=True)
    _write_executable(
        old_root / "scripts" / "backend-service.sh",
        '#!/bin/sh\n[ "$1" != status ] || echo "not running"\nexit 0\n',
    )
    link = tmp_path / ".reflexio" / "plugin-root"
    link.parent.mkdir()
    link.symlink_to(old_root, target_is_directory=True)

    result = _run_fake_claude_code_install(tmp_path, package_root, {})

    assert result.returncode != 0
    claude_log = tmp_path / "claude.log"
    calls = claude_log.read_text() if claude_log.exists() else ""
    assert "marketplace add" not in calls
    assert "plugin install" not in calls
    assert link.resolve() == old_root.resolve()
    assert "previous claude-smart registration" in result.stderr


def test_node_claude_uninstall_repairs_a_legacy_plugin_root(tmp_path: Path) -> None:
    # A pre-stable-copy install points plugin-root into the old Claude
    # marketplace, which `claude plugin uninstall` removes. The link must be
    # repointed at a remaining install instead of left dangling.
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for Node installer test")
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 0\n")
    legacy_root = (
        tmp_path / ".claude" / "plugins" / "marketplaces" / "reflexioai" / "plugin"
    )
    opencode_root = tmp_path / ".claude-smart" / "opencode" / "claude-smart" / "plugin"
    for root in (legacy_root, opencode_root):
        (root / "scripts").mkdir(parents=True)
        _write_executable(
            root / "scripts" / "backend-service.sh", "#!/bin/sh\nexit 0\n"
        )
    link = tmp_path / ".reflexio" / "plugin-root"
    link.parent.mkdir()
    link.symlink_to(legacy_root, target_is_directory=True)
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    # Fake `claude`: uninstalling removes the legacy marketplace dir.
    _write_executable(
        fake_bin / "claude",
        '#!/bin/sh\ncase "$*" in *"plugin uninstall"*) rm -rf "$HOME/.claude/plugins/marketplaces/reflexioai";; esac\nexit 0\n',
    )
    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"

    result = subprocess.run(
        [node, str(package_root / "bin" / "claude-smart.js"), "uninstall"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert not legacy_root.exists()
    assert link.resolve() == opencode_root.resolve()


@pytest.mark.parametrize("dashboard_autostart", ["1", "0"])
def test_node_install_starts_services_only_after_commit(
    tmp_path: Path, dashboard_autostart: str
) -> None:
    # smart-install.sh must not start the backend or the dashboard build
    # while the copy may still be rolled back; install starts them after
    # the Claude CLI steps commit.
    smart_install = (
        "#!/bin/sh\n"
        'echo "defer=${CLAUDE_SMART_DEFER_SERVICES:-}" > "$HOME/smart-install.env"\n'
        "exit 0\n"
    )
    package_root = _fake_claude_code_package(tmp_path, smart_install)
    project = tmp_path / "project"
    project.mkdir()
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    _write_executable(fake_bin / "claude", _fake_claude_install_script())
    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    env["CLAUDE_SMART_DASHBOARD_AUTOSTART"] = dashboard_autostart
    env["CLAUDE_SMART_BACKEND_AUTOSTART"] = "0"
    env["DASHBOARD_PORT"] = str(_free_port())
    for key in ("REFLEXIO_URL", "REFLEXIO_API_KEY"):
        env.pop(key, None)
    scripts = package_root / "plugin" / "scripts"
    _write_executable(
        scripts / "dashboard-service.sh",
        '#!/bin/sh\nprintf \'%s\\n\' "$1" >> "$HOME/dashboard-service.log"\n',
    )
    _write_executable(
        scripts / "dashboard-build.sh",
        '#!/bin/sh\necho build >> "$HOME/dashboard-build.log"\n',
    )
    (package_root / "plugin" / "dashboard").mkdir()

    _seed_prepared_policy(tmp_path, "claude-code")
    result = subprocess.run(
        [node_bin(), str(package_root / "bin" / "claude-smart.js"), "install"],
        cwd=project,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "smart-install.env").read_text() == "defer=1\n"
    for _ in range(50):
        if (tmp_path / "dashboard-build.log").exists():
            break
        time.sleep(0.1)
    assert (tmp_path / "dashboard-build.log").read_text() == "build\n"
    if dashboard_autostart == "1":
        log = (tmp_path / "dashboard-service.log").read_text().splitlines()
        assert log[-1] == "start"


@pytest.mark.parametrize("bootstrap_ok", [True, False])
def test_node_install_holds_the_package_lock_until_commit_or_rollback(
    tmp_path: Path, bootstrap_ok: bool
) -> None:
    # The lock must cover the bootstrap too, so a concurrent install of the
    # same host waits instead of stacking its backup on an uncommitted copy.
    lock = tmp_path / ".claude-smart" / "claude-code" / ".install.lock"
    smart_install = (
        "#!/bin/sh\n"
        f'[ -d "{lock}" ] && echo held > "$HOME/lock-during-bootstrap"\n'
        + ("exit 0\n" if bootstrap_ok else "exit 7\n")
    )
    package_root = _fake_claude_code_package(tmp_path, smart_install)
    stable = tmp_path / ".claude-smart" / "claude-code" / "claude-smart"
    (stable / "plugin").mkdir(parents=True)
    (stable / "plugin" / "owner").write_text("older\n")

    result = _run_fake_claude_code_install(tmp_path, package_root, {})

    assert (result.returncode == 0) is bootstrap_ok, result.stderr
    assert (tmp_path / "lock-during-bootstrap").read_text() == "held\n"
    assert not lock.exists()
    assert sorted(p.name for p in stable.parent.iterdir()) == ["claude-smart"]


def test_node_first_install_removes_an_unprepared_copy_on_failure(
    tmp_path: Path,
) -> None:
    # With no previous stable copy, a failed bootstrap must not leave an
    # unprepared copy (or a plugin-root pointing at it) for the next attempt
    # to treat as the previous working package.
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 7\n")
    stable = tmp_path / ".claude-smart" / "claude-code" / "claude-smart"

    result = _run_fake_claude_code_install(tmp_path, package_root, {})

    assert result.returncode != 0
    assert not stable.exists()
    link = tmp_path / ".reflexio" / "plugin-root"
    assert not link.is_symlink() and not link.exists()
    assert "removed the unprepared claude-smart package" in result.stderr


@pytest.mark.parametrize(
    ("backend_port", "url", "bundled"),
    [
        ("80", "http://localhost:80", True),
        ("80", "http://localhost/", True),
        ("8071", "http://localhost/", False),
        ("9000", "http://127.0.0.1:9000/x/", True),
        ("08073", "http://localhost:08073/", True),
        ("08073", "http://127.0.0.1:08073/x/?q=1", True),
        ("08073", "http://localhost:8073/", False),
        ("8073", "http://localhost:08073/", False),
        ("9000", "http://localhost:8071", True),
        ("9000", "http://localhost:8071/x/", False),
        ("8071", "http://localhost:8071#dev", True),
        ("8071", "http://localhost:8071/?q=1#dev", True),
    ],
)
def test_bundled_endpoint_rule_agrees_across_node_and_shell(
    tmp_path: Path, backend_port: str, url: str, bundled: bool
) -> None:
    # Installation and SessionStart must agree on the bundled endpoint.
    env = _isolated_env(tmp_path)
    env["BACKEND_PORT"] = backend_port
    env["REFLEXIO_URL"] = url
    node = subprocess.run(
        [
            node_bin(),
            "-e",
            f"process.stdout.write(String(require({json.dumps(str(NODE_INSTALLER))}).isBundledBackendUrl(process.env.REFLEXIO_URL)))",
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    shell = subprocess.run(
        [
            "/bin/bash",
            "--noprofile",
            "--norc",
            "-c",
            f'. "{LIB}"; if claude_smart_reflexio_url_is_custom_local; then echo false; else echo true; fi',
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert node.returncode == 0, node.stderr
    assert shell.returncode == 0, shell.stderr
    assert node.stdout == str(bundled).lower()
    assert shell.stdout.strip() == str(bundled).lower()


def test_interrupt_waits_for_killed_children_before_returning(tmp_path: Path) -> None:
    # A child that ignores SIGTERM is SIGKILLed; the rollback must not start
    # until that child has actually exited.
    script = (
        f"const i = require({json.dumps(str(NODE_INSTALLER))});"
        "const { spawn } = require('child_process');"
        "const child = spawn('/bin/sh', ['-c', 'trap \"\" TERM; while :; do sleep 0.1; done']);"
        "i.trackChild(child, false);"
        "setTimeout(() => i.terminateActiveChildren(300).then(() => {"
        "  process.stdout.write(String(child.exitCode !== null || child.signalCode !== null));"
        "}), 200);"
    )
    result = subprocess.run(
        [node_bin(), "-e", script],
        env=_isolated_env(tmp_path),
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "true"


def test_failed_install_preserves_duplicate_host_and_restarts_effective_runtime(
    tmp_path: Path,
) -> None:
    marker = tmp_path / ".claude-smart/install-failed"
    package_root = _fake_claude_code_package(
        tmp_path, f'#!/bin/sh\necho "bootstrap broke" > "{marker}"\nexit 7\n'
    )
    stable = tmp_path / ".claude-smart/claude-code/claude-smart"
    scripts = stable / "plugin/scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(
        REPO_ROOT / "tests/fixtures/host_env_predecessor_104bc462.sh",
        scripts / "legacy-env.sh",
    )
    _write_executable(
        scripts / "backend-service.sh",
        '#!/bin/bash\n. "$(dirname "$0")/legacy-env.sh"\n'
        "claude_smart_source_reflexio_env\n"
        'if [ "$1" = status ]; then\n'
        f'    [ -f "$HOME/backend-stopped" ] && echo "not running" || echo "running on http://localhost:{_free_port()}"\n'
        "    exit 0\n"
        "fi\n"
        '[ "$1" = stop ] && touch "$HOME/backend-stopped"\n'
        'echo "$1 $CLAUDE_SMART_HOST" >> "$HOME/old-backend.log"\n',
    )
    link = tmp_path / ".reflexio/plugin-root"
    link.parent.mkdir()
    link.symlink_to(stable / "plugin", target_is_directory=True)
    selected = tmp_path / ".claude-smart/.env"
    original = 'REFLEXIO_URL="http://localhost:8071/"\nREFLEXIO_API_KEY=""\nCLAUDE_SMART_HOST=codex\nCLAUDE_SMART_HOST=claude-code\n'
    selected.write_text(original)
    result = _run_fake_claude_code_install(tmp_path, package_root, {})
    assert result.returncode != 0
    assert not marker.exists()
    assert selected.read_text() == original
    assert (tmp_path / "old-backend.log").read_text().splitlines()[-1] == "start codex"


def test_failed_install_removes_a_host_it_added(tmp_path: Path) -> None:
    # A failed install must preserve absence of retired host metadata.
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 7\n")
    runtime_env = tmp_path / ".claude-smart" / ".env"
    runtime_env.parent.mkdir()
    runtime_env.write_text(
        '# mine\nREFLEXIO_URL="https://www.reflexio.ai/"\nREFLEXIO_API_KEY="k"\n'
    )

    result = _run_fake_claude_code_install(tmp_path, package_root, {})

    assert result.returncode != 0
    text = runtime_env.read_text()
    assert "CLAUDE_SMART_HOST" not in text
    assert "# mine" in text and 'REFLEXIO_API_KEY="k"' in text


def test_failed_codex_install_restores_the_previous_host(tmp_path: Path) -> None:
    # A failed Codex install preserves the active runtime's original metadata;
    # the recovered runtime owns its historical interpretation.
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for Node installer test")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    # Install captures service status as update does. Intercept service
    # scripts so this real CLI/interrupt contract never probes a live listener.
    _write_executable(
        fake_bin / "bash",
        '#!/bin/sh\ncase "$1" in *-service.sh) echo "not running"; exit 0;; esac\nexec /bin/bash "$@"\n',
    )
    _write_executable(fake_bin / "codex", "#!/bin/sh\nexit 3\n")
    runtime_env = tmp_path / ".claude-smart" / ".env"
    runtime_env.parent.mkdir()
    runtime_env.write_text(
        'REFLEXIO_URL="http://localhost:8071/"\nREFLEXIO_API_KEY=""\nCLAUDE_SMART_HOST=opencode\n'
    )
    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    for key in ("REFLEXIO_URL", "REFLEXIO_API_KEY"):
        env.pop(key, None)

    result = subprocess.run(
        [node, str(NODE_INSTALLER), "install", "--host", "codex"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode != 0
    assert "codex" not in runtime_env.read_text()
    assert "opencode" in runtime_env.read_text()


def test_interrupt_waits_for_the_whole_process_group(tmp_path: Path) -> None:
    # The bootstrap leader dies on SIGTERM, but a descendant ignores it; the
    # rollback must wait until the group is empty (SIGKILL after the grace).
    smart_install = (
        "#!/bin/sh\n"
        'sh -c \'trap "" TERM; echo $$ > "$HOME/descendant.pid"; while :; do sleep 0.1; done\' &\n'
        # Signal only once the descendant is ignoring SIGTERM.
        'while [ ! -s "$HOME/descendant.pid" ]; do sleep 0.05; done\n'
        "kill -TERM $PPID\n"
        "wait\n"
    )
    package_root = _fake_claude_code_package(tmp_path, smart_install)
    stable = tmp_path / ".claude-smart" / "claude-code" / "claude-smart"
    (stable / "plugin").mkdir(parents=True)
    (stable / "plugin" / "owner").write_text("older\n")

    result = _run_fake_claude_code_install(tmp_path, package_root, {})

    assert result.returncode == 143, (result.returncode, result.stderr)
    pid = int((tmp_path / "descendant.pid").read_text())
    try:
        os.kill(pid, 0)
        alive = True
    except ProcessLookupError:
        alive = False
    if alive:
        os.kill(pid, 9)
    assert not alive
    assert (stable / "plugin" / "owner").read_text() == "older\n"


def test_interrupt_during_a_claude_cli_step_stops_its_descendants(
    tmp_path: Path,
) -> None:
    # `claude plugin marketplace add` may spawn descendants; an interrupt must
    # stop the whole group before the rollback, not only the direct process.
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 0\n")
    stable = tmp_path / ".claude-smart" / "claude-code" / "claude-smart"
    (stable / "plugin").mkdir(parents=True)
    (stable / "plugin" / "owner").write_text("older\n")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    _write_executable(
        fake_bin / "claude",
        "#!/bin/sh\n"
        'case "$*" in *"marketplace add"*) ;; *) exit 0 ;; esac\n'
        'sh -c \'trap "" TERM; echo $$ > "$HOME/claude-descendant.pid"; while :; do sleep 0.1; done\' &\n'
        'while [ ! -s "$HOME/claude-descendant.pid" ]; do sleep 0.05; done\n'
        "kill -TERM $PPID\n"
        "wait\n",
    )
    _seed_prepared_policy(tmp_path, "claude-code")
    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    env["CLAUDE_SMART_DASHBOARD_AUTOSTART"] = "0"
    for key in ("REFLEXIO_URL", "REFLEXIO_API_KEY"):
        env.pop(key, None)

    try:
        result = subprocess.run(
            [node_bin(), str(package_root / "bin" / "claude-smart.js"), "install"],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=120,
        )
    finally:
        pid_file = tmp_path / "claude-descendant.pid"
        pid = int(pid_file.read_text()) if pid_file.exists() else None
        alive = False
        if pid:
            try:
                os.kill(pid, 0)
                alive = True
                os.kill(pid, 9)
            except ProcessLookupError:
                pass
    assert result.returncode == 143, (result.returncode, result.stderr)
    assert pid and not alive
    assert (stable / "plugin" / "owner").read_text() == "older\n"


def test_codex_hook_rewrites_default_url_spellings_to_the_backend_port() -> None:
    # Same rewrite as _lib.sh's derive: the saved 8071 default means the
    # bundled backend, which runs on BACKEND_PORT.
    source = CODEX_HOOK.read_text()
    start = source.index("const DEFAULT_URL_SPELLINGS")
    end = source.index("\n}\n", source.index("function readBackendUrl()")) + 3
    script = (
        "const DEFAULT_BACKEND_PORT = 9123;\n" + source[start:end] + "\nconst out = [];"
        "for (const url of ['http://localhost:8071', 'http://127.0.0.1:8071/', 'http://localhost:7000/', '']) {"
        "  process.env.REFLEXIO_URL = url; out.push(readBackendUrl()); }"
        "process.stdout.write(JSON.stringify(out));"
    )
    result = subprocess.run(
        [node_bin(), "-e", script], text=True, capture_output=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [
        "http://localhost:9123/",
        "http://localhost:9123/",
        "http://localhost:7000/",
        "http://localhost:9123/",
    ]


def test_failed_install_restarts_only_services_that_were_running(
    tmp_path: Path,
) -> None:
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 7\n")
    stable = tmp_path / ".claude-smart" / "claude-code" / "claude-smart"
    old_scripts = stable / "plugin" / "scripts"
    old_scripts.mkdir(parents=True)
    # The backend was stopped by the user; the dashboard was running.
    _write_executable(
        old_scripts / "backend-service.sh",
        '#!/bin/sh\n[ "$1" = status ] && { echo "not running"; exit 0; }\n'
        'echo "backend $1" >> "$HOME/old-services.log"\n',
    )
    _write_executable(
        old_scripts / "dashboard-service.sh",
        "#!/bin/sh\n"
        'if [ "$1" = status ]; then\n'
        f'    [ -f "$HOME/dashboard-stopped" ] && echo "not running" || echo "running on http://localhost:{_free_port()}"\n'
        "    exit 0\n"
        "fi\n"
        '[ "$1" = stop ] && touch "$HOME/dashboard-stopped"\n'
        'echo "dashboard $1" >> "$HOME/old-services.log"\n',
    )
    link = tmp_path / ".reflexio" / "plugin-root"
    link.parent.mkdir()
    link.symlink_to(stable / "plugin", target_is_directory=True)

    result = _run_fake_claude_code_install(tmp_path, package_root, {})

    assert result.returncode != 0
    log = (tmp_path / "old-services.log").read_text().splitlines()
    assert "dashboard start" in log
    assert "backend start" not in log


@pytest.mark.parametrize("previous_host", ["codex", "claude-code"])
def test_install_refreshes_owned_backend_without_rewriting_learning_host(
    tmp_path: Path, previous_host: str
) -> None:
    # backend-service.sh start keeps any compatible running backend, which
    # would keep the previous host's extraction bridge.
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 0\n")
    runtime_env = tmp_path / ".claude-smart" / ".env"
    runtime_env.parent.mkdir()
    runtime_env.write_text(
        f'REFLEXIO_URL="http://localhost:8071/"\nREFLEXIO_API_KEY=""\nCLAUDE_SMART_HOST={previous_host}\n'
    )

    result = _run_fake_claude_code_install(
        tmp_path, package_root, {"BACKEND_PORT": str(_free_port())}
    )

    assert result.returncode == 0, result.stderr
    log = (tmp_path / "backend-service.log").read_text().splitlines()
    assert log == ["preflight", "stop", "start"]


def _copy_codex_install_sources(package: Path) -> None:
    # The production copier and hook patcher consume genuine package manifests.
    for name in (
        ".agents/plugins/marketplace.json",
        "plugin/.codex-plugin/plugin.json",
        "plugin/hooks/codex-hooks.json",
        "plugin/scripts/opencode-claude-compat",
        "plugin/scripts/opencode-claude-compat.cmd",
        "plugin/scripts/opencode-claude-compat.js",
        "plugin/scripts/codex-hook.js",
        "plugin/scripts/_codex_env.sh",
    ):
        target = package / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / name, target)


def _prepare_codex_process_test(home: Path, node: str, fake_bin: Path) -> Path:
    # Keep the real process-tree path independent of runtime downloads.
    private = home / ".claude-smart/node/current/bin"
    private.mkdir(parents=True)
    _write_executable(private / "node", f'#!/bin/sh\nexec {shlex.quote(node)} "$@"\n')
    _write_executable(private / "npm", "#!/bin/sh\nexit 0\n")
    _write_bootstrap_uv(fake_bin / "uv", mode="fresh")
    package = _fake_claude_code_package(home, "#!/bin/sh\nexit 0\n")
    _copy_codex_install_sources(package)
    return package / "bin" / "claude-smart.js"


def test_interrupt_during_a_codex_cli_step_stops_its_descendants(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for Node installer test")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    # Install captures service status as update does. Intercept service
    # scripts so this real CLI/interrupt contract never probes a live listener.
    _write_executable(
        fake_bin / "bash",
        '#!/bin/sh\ncase "$1" in *-service.sh) echo "not running"; exit 0;; esac\nexec /bin/bash "$@"\n',
    )
    _write_executable(
        fake_bin / "codex",
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "codex-cli 0.148.0"; exit 0; fi\n'
        'case "$*" in *"marketplace add"*) ;; *) exit 0 ;; esac\n'
        'sh -c \'trap "" TERM; echo $$ > "$HOME/codex-descendant.pid"; while :; do sleep 0.1; done\' &\n'
        'while [ ! -s "$HOME/codex-descendant.pid" ]; do sleep 0.05; done\n'
        "kill -TERM $PPID\n"
        "wait\n",
    )
    runtime_env = tmp_path / ".claude-smart" / ".env"
    runtime_env.parent.mkdir()
    installer = _prepare_codex_process_test(tmp_path, node, fake_bin)
    runtime_env.write_text(
        'REFLEXIO_URL="http://localhost:8071/"\nREFLEXIO_API_KEY=""\nCLAUDE_SMART_HOST=opencode\n'
    )
    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    for key in ("REFLEXIO_URL", "REFLEXIO_API_KEY"):
        env.pop(key, None)
    pid = None
    alive = False
    try:
        result = subprocess.run(
            [node, str(installer), "install", "--host", "codex"],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=120,
        )
    finally:
        pid_file = tmp_path / "codex-descendant.pid"
        if pid_file.exists():
            pid = int(pid_file.read_text())
            try:
                os.kill(pid, 0)
                alive = True
                os.kill(pid, 9)
            except ProcessLookupError:
                pass
    assert result.returncode == 143, (result.returncode, result.stderr)
    assert pid and not alive
    assert "opencode" in runtime_env.read_text()


def test_codex_cli_timeout_stops_the_whole_process_group(tmp_path: Path) -> None:
    # A timed-out Codex step must not leave descendants mutating Codex state
    # while the installer retries or rolls back. (Uses the real 30s timeout.)
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for Node installer test")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    installer = _prepare_codex_process_test(tmp_path, node, fake_bin)
    _write_executable(
        fake_bin / "codex",
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "codex-cli 0.148.0"; exit 0; fi\n'
        'case "$*" in *"marketplace add"*) ;; *) exit 0 ;; esac\n'
        '[ ! -e "$HOME/codex-descendant.pid" ] || exit 19\n'
        'sh -c \'trap "" TERM; echo $$ > "$HOME/codex-descendant.pid"; while :; do sleep 0.1; done\' &\n'
        "wait\n",
    )
    _seed_prepared_policy(tmp_path, "claude-code")
    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    for key in ("REFLEXIO_URL", "REFLEXIO_API_KEY"):
        env.pop(key, None)
    pid = None
    alive = False
    try:
        result = subprocess.run(
            [node, str(installer), "install", "--host", "codex"],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=120,
        )
    finally:
        pid_file = tmp_path / "codex-descendant.pid"
        if pid_file.exists():
            pid = int(pid_file.read_text())
            try:
                os.kill(pid, 0)
                alive = True
                os.kill(pid, 9)
            except ProcessLookupError:
                pass
    assert "timed out after 30s" in result.stderr
    assert pid and not alive


def test_commit_survives_an_undeletable_previous_package(tmp_path: Path) -> None:
    # The install succeeded; failing to delete the replaced copy must not turn
    # it into a failure that skips starting services.
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 0\n")
    stable = tmp_path / ".claude-smart" / "claude-code" / "claude-smart"
    locked = stable / "plugin" / "locked"
    locked.mkdir(parents=True)
    (locked / "file").write_text("x\n")
    locked.chmod(0o500)
    try:
        result = _run_fake_claude_code_install(tmp_path, package_root, {})
    finally:
        for path in stable.parent.rglob("locked"):
            path.chmod(0o700)
    assert result.returncode == 0, result.stderr
    assert "could not remove the previous package" in result.stderr
    assert "claude-smart installed and dependencies are prepared" in result.stdout


def _seed_opencode_v2_loader(target: Path) -> Path:
    """Write the generated V2 loader the installer would produce."""
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "// claude-smart OpenCode V2 loader\n"
        "// OpenCode V2 auto-loads this directory. Reinstall claude-smart to refresh.\n"
        'export { default } from "file:///tmp/claude-smart/plugin/opencode/dist/server.mjs";\n'
    )
    return target


@pytest.mark.parametrize(
    "remaining_layout", ["stable", "registered-cache", "registered-folder"]
)
def test_node_opencode_uninstall_preserves_learning_host_and_repairs_root(
    tmp_path: Path,
    remaining_layout: str,
) -> None:
    # The shared helper root follows the remaining runtime. Removing an adapter
    # must preserve the independent, explicitly selected learning host.
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for Node installer test")
    package = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 0\n")
    cache = tmp_path / ".claude/plugins/cache/reflexioai/claude-smart/0.3.14"
    claude_root = (
        tmp_path / ".claude-smart/claude-code/claude-smart/plugin"
        if remaining_layout == "stable"
        else cache
    )
    if remaining_layout == "registered-folder":
        claude_root = tmp_path / "source checkout/plugin"
    rows = (
        []
        if remaining_layout == "stable"
        else [
            {
                "id": "claude-smart@reflexioai",
                "scope": "user",
                "installPath": str(cache),
                **(
                    {"readFromFolder": str(claude_root)}
                    if remaining_layout == "registered-folder"
                    else {}
                ),
            }
        ]
    )
    (tmp_path / "claude-inventory.json").write_text(json.dumps(rows))
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    _write_executable(
        fake_bin / "claude",
        '#!/bin/sh\n[ "$*" = "plugin list --json" ] || exit 91\ncat "$HOME/claude-inventory.json"\n',
    )
    opencode_root = tmp_path / ".claude-smart" / "opencode" / "claude-smart" / "plugin"
    for root in (claude_root, opencode_root):
        (root / "scripts").mkdir(parents=True)
        _write_executable(
            root / "scripts" / "backend-service.sh", "#!/bin/sh\nexit 0\n"
        )
    if remaining_layout == "registered-folder":
        (cache / "scripts").mkdir(parents=True)
        (cache / "scripts/backend-service.sh").write_text(
            "# stale source must not win\n"
        )
    source_before = (claude_root / "scripts/backend-service.sh").read_bytes()
    link = tmp_path / ".reflexio" / "plugin-root"
    link.parent.mkdir()
    link.symlink_to(opencode_root, target_is_directory=True)
    runtime_env = tmp_path / ".claude-smart" / ".env"
    runtime_env.write_text("CLAUDE_SMART_HOST=opencode\n")
    # OpenCode uninstall edits the project's config in cwd: keep it in tmp.
    project = tmp_path / "project"
    project.mkdir()
    (project / "opencode.json").write_text('{"plugin": []}\n')
    env = _isolated_env(tmp_path)
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg")
    env["CODEX_HOME"] = str(tmp_path / ".codex")
    env["CLAUDE_CONFIG_DIR"] = str(tmp_path / ".claude")
    env["PATH"] = str(fake_bin) + os.pathsep + env["PATH"]
    project_loader = _seed_opencode_v2_loader(
        project / ".opencode" / "plugins" / "claude-smart.js"
    )

    result = subprocess.run(
        [node, str(package / "bin/claude-smart.js"), "uninstall", "--host", "opencode"],
        cwd=project,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert link.resolve() == claude_root.resolve()
    assert (claude_root / "scripts/backend-service.sh").read_bytes() == source_before
    assert runtime_env.read_text() == "CLAUDE_SMART_HOST=opencode\n"
    # Nothing else references the shared package, so uninstall removes it.
    assert not project_loader.exists()
    assert not opencode_root.exists()


@pytest.mark.parametrize("unreadable_sibling", [False, True])
def test_node_opencode_project_uninstall_keeps_the_shared_package(
    tmp_path: Path,
    unreadable_sibling: bool,
) -> None:
    # Both scopes share one package copy and every loader re-exports its
    # server.mjs, so a project-scoped uninstall must not delete the package a
    # surviving --global loader still imports.
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for Node installer test")
    package_root = tmp_path / ".claude-smart" / "opencode" / "claude-smart" / "plugin"
    (package_root / "scripts").mkdir(parents=True)
    _write_executable(
        package_root / "scripts" / "backend-service.sh", "#!/bin/sh\nexit 0\n"
    )
    project = tmp_path / "project"
    project.mkdir()
    (project / "opencode.json").write_text('{"plugin": []}\n')
    project_loader = _seed_opencode_v2_loader(
        project / ".opencode" / "plugins" / "claude-smart.js"
    )
    env = _isolated_env(tmp_path)
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg")
    global_loader = _seed_opencode_v2_loader(
        tmp_path / "xdg" / "opencode" / "plugins" / "claude-smart.js"
    )

    if unreadable_sibling:
        foreign = tmp_path / "foreign.json"
        foreign.write_text('{"plugin":[]}')
        try:
            (global_loader.parent.parent / "opencode.json").symlink_to(foreign)
        except OSError:
            pytest.skip("filesystem does not support this test's symlink")

    result = subprocess.run(
        [node, str(NODE_INSTALLER), "uninstall", "--host", "opencode"],
        cwd=project,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert not project_loader.exists()
    assert global_loader.exists()
    assert (package_root / "scripts" / "backend-service.sh").exists()


@pytest.mark.parametrize("unreadable_sibling", [False, True])
def test_node_opencode_global_uninstall_keeps_the_shared_package(
    tmp_path: Path,
    unreadable_sibling: bool,
) -> None:
    # The mirror case: a --global uninstall must not delete the package that a
    # project loader in the same tree still imports.
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for Node installer test")
    package_root = tmp_path / ".claude-smart" / "opencode" / "claude-smart" / "plugin"
    (package_root / "scripts").mkdir(parents=True)
    _write_executable(
        package_root / "scripts" / "backend-service.sh", "#!/bin/sh\nexit 0\n"
    )
    project = tmp_path / "project"
    project.mkdir()
    project_loader = _seed_opencode_v2_loader(
        project / ".opencode" / "plugins" / "claude-smart.js"
    )
    env = _isolated_env(tmp_path)
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg")
    global_loader = _seed_opencode_v2_loader(
        tmp_path / "xdg" / "opencode" / "plugins" / "claude-smart.js"
    )

    if unreadable_sibling:
        foreign = tmp_path / "foreign.json"
        foreign.write_text('{"plugin":[]}')
        try:
            (project / "opencode.json").symlink_to(foreign)
        except OSError:
            pytest.skip("filesystem does not support this test's symlink")

    result = subprocess.run(
        [node, str(NODE_INSTALLER), "uninstall", "--host", "opencode", "--global"],
        cwd=project,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert not global_loader.exists()
    assert project_loader.exists()
    assert (package_root / "scripts" / "backend-service.sh").exists()


def test_node_opencode_global_uninstall_reads_every_project_config_form(
    tmp_path: Path,
) -> None:
    # A project can reference the shared package from a second config form that
    # `opencodeConfigPath` does not pick: the object form, in .opencode, and in
    # .jsonc. A --global uninstall must still see it and keep the package.
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for Node installer test")
    package_root = tmp_path / ".claude-smart" / "opencode" / "claude-smart" / "plugin"
    (package_root / "scripts").mkdir(parents=True)
    _write_executable(
        package_root / "scripts" / "backend-service.sh", "#!/bin/sh\nexit 0\n"
    )
    (package_root / "opencode.json").write_text("{}\n")
    project = tmp_path / "project"
    (project / ".opencode").mkdir(parents=True)
    # An unrelated root config takes precedence in opencodeConfigPath and hides it.
    (project / "opencode.json").write_text('{"plugin": []}\n')
    package_url = f"file://{package_root.parent}"
    (project / ".opencode" / "opencode.jsonc").write_text(
        f'{{\n  // object-form entry\n  "plugins": [{{ "package": "{package_url}" }}]\n}}\n'
    )
    env = _isolated_env(tmp_path)
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg")
    global_loader = _seed_opencode_v2_loader(
        tmp_path / "xdg" / "opencode" / "plugins" / "claude-smart.js"
    )

    result = subprocess.run(
        [node, str(NODE_INSTALLER), "uninstall", "--host", "opencode", "--global"],
        cwd=project,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert not global_loader.exists()
    assert (package_root / "scripts" / "backend-service.sh").exists()


def test_windows_interrupt_ends_the_whole_child_tree(tmp_path: Path) -> None:
    # Windows has no process groups; stopping only the direct child would
    # orphan uv/npm grandchildren that keep writing after the rollback.
    script = (
        "const cp = require('child_process');"
        "const calls = [];"
        "cp.spawnSync = (cmd, args) => { calls.push([cmd, ...args]); child.exitCode = 1; child.emit('exit', 1); return { status: 0 }; };"
        "Object.defineProperty(process, 'platform', { value: 'win32' });"
        "const { EventEmitter } = require('events');"
        "const child = new EventEmitter(); child.pid = 4242; child.exitCode = null; child.signalCode = null;"
        "child.kill = () => calls.push(['kill']);"
        f"const i = require({json.dumps(str(NODE_INSTALLER))});"
        "i.trackChild(child, false);"
        "i.terminateActiveChildren(1000).then(() => process.stdout.write(JSON.stringify(calls)));"
    )
    result = subprocess.run(
        [node_bin(), "-e", script],
        env=_isolated_env(tmp_path),
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)[0] == ["taskkill", "/pid", "4242", "/T", "/F"]


def test_node_install_rolls_back_when_terminated_during_bootstrap(
    tmp_path: Path,
) -> None:
    # Node emits no "exit" on a default SIGTERM/SIGINT; an interrupted update
    # must still restore the previous package and release the lock.
    smart_install = (
        "#!/bin/sh\n"
        'echo $$ > "$HOME/smart-install.pid"\n'
        "sleep 30 &\n"
        'echo $! > "$HOME/sleep.pid"\n'
        "kill -TERM $PPID\n"
        "wait\n"
        'touch "$HOME/orphan-finished"\n'
    )
    package_root = _fake_claude_code_package(tmp_path, smart_install)
    stable = tmp_path / ".claude-smart" / "claude-code" / "claude-smart"
    (stable / "plugin").mkdir(parents=True)
    (stable / "plugin" / "owner").write_text("older\n")

    result = _run_fake_claude_code_install(tmp_path, package_root, {})

    assert result.returncode == 143, (result.returncode, result.stderr)
    # The bootstrap tree was stopped before the rollback, not orphaned.
    for pid_file in ("smart-install.pid", "sleep.pid"):
        pid = int((tmp_path / pid_file).read_text())
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    assert not (tmp_path / "orphan-finished").exists()
    assert (stable / "plugin" / "owner").read_text() == "older\n"
    assert sorted(p.name for p in stable.parent.iterdir()) == ["claude-smart"]
    assert "restored the previous claude-smart package" in result.stderr


def test_node_failed_install_discards_its_env_and_keeps_the_restored_one(
    tmp_path: Path,
) -> None:
    venvs = tmp_path / ".claude-smart" / "venvs"
    (venvs / "claude-code-old").mkdir(parents=True)
    (venvs / "claude-code-older").mkdir()
    stable = tmp_path / ".claude-smart" / "claude-code" / "claude-smart"
    (stable / "plugin").mkdir(parents=True)
    (stable / "plugin" / ".venv").symlink_to(venvs / "claude-code-old")
    package_root = _fake_claude_code_package(
        tmp_path,
        "#!/bin/sh\n"
        'mkdir -p "$HOME/.claude-smart/venvs/claude-code-new"\n'
        'ln -s "$HOME/.claude-smart/venvs/claude-code-new" "$PWD/.venv"\n'
        "exit 7\n",
    )

    result = _run_fake_claude_code_install(tmp_path, package_root, {})

    assert result.returncode != 0
    assert "restored the previous claude-smart package" in result.stderr
    assert sorted(p.name for p in venvs.iterdir()) == [
        "claude-code-old",
        "claude-code-older",
    ]
    assert (stable / "plugin" / ".venv").resolve() == (
        venvs / "claude-code-old"
    ).resolve()


def test_node_claude_uninstall_removes_external_envs(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for Node installer test")
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 0\n")
    venvs = tmp_path / ".claude-smart" / "venvs"
    (venvs / "claude-code-active").mkdir(parents=True)
    (venvs / "unrelated").mkdir()
    claude_root = tmp_path / ".claude-smart" / "claude-code" / "claude-smart" / "plugin"
    (claude_root / "scripts").mkdir(parents=True)
    _write_executable(
        claude_root / "scripts" / "backend-service.sh", "#!/bin/sh\nexit 0\n"
    )
    (claude_root / ".venv").symlink_to(venvs / "claude-code-active")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    _write_executable(fake_bin / "claude", _fake_claude_install_script())
    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"

    result = subprocess.run(
        [node, str(package_root / "bin" / "claude-smart.js"), "uninstall"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert sorted(p.name for p in venvs.iterdir()) == ["unrelated"]


def test_node_failed_install_restarts_the_services_it_stopped(tmp_path: Path) -> None:
    # Install stops the previous root's services before replacing it; when
    # the install does not commit they must come back from the restored root.
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 7\n")
    stable = tmp_path / ".claude-smart" / "claude-code" / "claude-smart"
    old_scripts = stable / "plugin" / "scripts"
    old_scripts.mkdir(parents=True)
    for name in ("backend-service.sh", "dashboard-service.sh"):
        _write_executable(
            old_scripts / name,
            f'#!/bin/sh\nstate="$HOME/{name}.stopped"\n'
            'if [ "$1" = status ]; then\n'
            f'    [ -f "$state" ] && echo "not running" || echo "running on http://localhost:{_free_port()}"\n'
            "    exit 0\n"
            "fi\n"
            '[ "$1" = stop ] && touch "$state"\n'
            f'echo "{name} $1" >> "$HOME/old-services.log"\n',
        )
    link = tmp_path / ".reflexio" / "plugin-root"
    link.parent.mkdir()
    link.symlink_to(stable / "plugin", target_is_directory=True)

    result = _run_fake_claude_code_install(tmp_path, package_root, {})

    assert result.returncode != 0
    log = (tmp_path / "old-services.log").read_text().splitlines()
    assert log[:2] == ["dashboard-service.sh stop", "backend-service.sh stop"]
    assert log[-2:] == ["backend-service.sh start", "dashboard-service.sh start"]
    assert "Restarted claude-smart services" in result.stderr


def test_node_install_rollback_never_deletes_the_only_working_backup(
    tmp_path: Path,
) -> None:
    # If the package is replaced despite the lock, this install's rollback
    # must neither delete the newer package nor its own backup, which may be
    # the only copy of a working runtime.
    smart_install = (
        "#!/bin/sh\n"
        'stable="$HOME/.claude-smart/claude-code/claude-smart"\n'
        'mv "$stable" "$stable.mine"\n'
        'mkdir -p "$stable/plugin" && echo newer > "$stable/plugin/owner"\n'
        'rm -rf "$stable.mine"\n'
        "exit 7\n"
    )
    package_root = _fake_claude_code_package(tmp_path, smart_install)
    stable = tmp_path / ".claude-smart" / "claude-code" / "claude-smart"
    (stable / "plugin").mkdir(parents=True)
    (stable / "plugin" / "owner").write_text("older\n")

    result = _run_fake_claude_code_install(tmp_path, package_root, {})

    assert result.returncode != 0
    assert (stable / "plugin" / "owner").read_text() == "newer\n"
    backups = [
        p
        for p in stable.parent.iterdir()
        if p.name.startswith(".claude-smart-previous")
    ]
    assert len(backups) == 1
    assert (backups[0] / "plugin" / "owner").read_text() == "older\n"
    assert "was kept at" in result.stderr


@pytest.mark.parametrize("path", ["/", "/prefix/"])
def test_node_install_reports_the_custom_local_server_hooks_use(
    tmp_path: Path, path: str
) -> None:
    # A kept loopback URL on another port is what the hooks call, so install
    # must report on that server, not on the bundled one. The client
    # urljoins /api/... onto it, so the probe targets the origin.
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 0\n")
    port = _free_port()
    hooks_url = f"http://localhost:{port}{path}"
    extra_env: dict[str, str] = {}
    runtime_env = tmp_path / ".claude-smart" / ".env"
    runtime_env.parent.mkdir()
    runtime_env.write_text(f'REFLEXIO_URL="{hooks_url}"\nREFLEXIO_API_KEY="k"\n')
    (tmp_path / "backend-status").write_text("running on http://localhost:8071 (x)\n")

    class Health(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200 if self.path == "/health" else 404)
            self.end_headers()

        def log_message(self, format: str, *_args: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        result = _run_fake_claude_code_install(tmp_path, package_root, extra_env)
    finally:
        server.shutdown()

    assert result.returncode == 0, result.stderr
    assert f"Hooks use the Reflexio server at {hooks_url}" in result.stdout
    assert "it is answering" in result.stdout
    assert "Backend healthy" not in result.stdout
    # The bundled backend would sit unused on BACKEND_PORT: it is stopped,
    # never started.
    assert (tmp_path / "backend-service.log").read_text().splitlines() == ["stop"]


def test_public_env_writes_are_private_before_content_lands(tmp_path: Path) -> None:
    legacy = tmp_path / ".reflexio/.env"
    legacy.parent.mkdir()
    legacy.write_text(
        'REFLEXIO_URL="https://www.reflexio.ai/"\nREFLEXIO_API_KEY="rflx-legacy"\n'
    )
    from tests.test_install_guide import fake_guide

    installer, _ = fake_guide(tmp_path)
    owner = installer.parent.parent / "plugin/src/claude_smart/env_config.py"
    # Observe the real writer's descriptor before its first content write, plus
    # the same-volume replacement boundary. The old Node fs hook observed no
    # Python writes and could not establish this invariant.
    observer = """
_real_open = os.open
_real_replace = Path.replace
_log = Path.home() / "modes.jsonl"
def _observe_open(path, flags, mode=0o777, **kwargs):
    fd = _real_open(path, flags, mode, **kwargs)
    if Path(path).name == "settings":
        record = ["before-content", os.fstat(fd).st_mode & 0o777,
                  Path(path).parent.stat().st_mode & 0o777]
        with _log.open("a") as output:
            output.write(json.dumps(record) + "\\n")
    return fd
def _observe_replace(source, target):
    if Path(target) == CLAUDE_SMART_ENV_PATH:
        with _log.open("a") as output:
            output.write(json.dumps(["replace", source.stat().st_mode & 0o777]) + "\\n")
    return _real_replace(source, target)
os.open = _observe_open
Path.replace = _observe_replace
"""
    content = owner.read_text()
    assert content.count('if __name__ == "__main__":') == 1
    owner.write_text(
        content.replace(
            'if __name__ == "__main__":', observer + '\nif __name__ == "__main__":'
        )
    )
    result = _run_public_setup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "rflx-legacy" not in result.stdout + result.stderr
    modes = [json.loads(x) for x in (tmp_path / "modes.jsonl").read_text().splitlines()]
    assert ["before-content", 0o600, 0o700] in modes
    assert ["replace", 0o600] in modes
    assert all(record[1] == 0o600 for record in modes)


@pytest.mark.parametrize("other_host_installed", [True, False])
def test_node_claude_uninstall_never_leaves_plugin_root_dangling(
    tmp_path: Path, other_host_installed: bool
) -> None:
    # ~/.reflexio/plugin-root is shared by every host's commands. Removing
    # the Claude Code copy it points at must repoint it at a remaining
    # install (OpenCode here), or remove it when nothing is left.
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for Node installer test")
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 0\n")
    claude_root = tmp_path / ".claude-smart" / "claude-code" / "claude-smart" / "plugin"
    opencode_root = tmp_path / ".claude-smart" / "opencode" / "claude-smart" / "plugin"
    roots = [claude_root, opencode_root] if other_host_installed else [claude_root]
    for root in roots:
        (root / "scripts").mkdir(parents=True)
        _write_executable(
            root / "scripts" / "backend-service.sh", "#!/bin/sh\nexit 0\n"
        )
    link = tmp_path / ".reflexio" / "plugin-root"
    link.parent.mkdir()
    link.symlink_to(claude_root, target_is_directory=True)
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    _write_executable(fake_bin / "claude", _fake_claude_install_script())
    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"

    result = subprocess.run(
        [node, str(package_root / "bin" / "claude-smart.js"), "uninstall"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert not claude_root.exists()
    if other_host_installed:
        assert link.resolve() == opencode_root.resolve()
    else:
        assert not link.is_symlink() and not link.exists()


@pytest.mark.parametrize("external_runtime", [False, True])
def test_node_claude_uninstall_repoints_plugin_root_at_newest_codex(
    tmp_path: Path,
    external_runtime: bool,
) -> None:
    # 0.2.10 is newer than 0.2.9; a lexical sort would pick 0.2.9.
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for Node installer test")
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 0\n")
    claude_root = tmp_path / ".claude-smart" / "claude-code" / "claude-smart" / "plugin"
    codex_cache = (
        tmp_path / ".codex" / "plugins" / "cache" / "reflexioai" / "claude-smart"
    )
    for root in (claude_root, codex_cache / "0.2.9", codex_cache / "0.2.10"):
        (root / "scripts").mkdir(parents=True)
        _write_executable(
            root / "scripts" / "backend-service.sh", "#!/bin/sh\nexit 0\n"
        )
    runtime = tmp_path / ".codex" / "claude-smart" / "runtime" / "plugin"
    if external_runtime:
        (runtime / "scripts").mkdir(parents=True)
        _write_executable(runtime / "scripts/backend-service.sh", "#!/bin/sh\nexit 0\n")
    config = tmp_path / ".claude-smart" / ".env"
    config.write_text("CLAUDE_SMART_HOST=claude-code\n")
    link = tmp_path / ".reflexio" / "plugin-root"
    link.parent.mkdir()
    link.symlink_to(claude_root, target_is_directory=True)
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    _write_executable(fake_bin / "claude", _fake_claude_install_script())
    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"

    result = subprocess.run(
        [node, str(package_root / "bin" / "claude-smart.js"), "uninstall"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    expected = runtime if external_runtime else codex_cache / "0.2.10"
    assert link.resolve() == expected.resolve()
    assert config.read_text() == "CLAUDE_SMART_HOST=claude-code\n"


def test_codex_uninstall_stops_external_runtime_before_removing_it(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for Node installer test")
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 0\n")
    runtime = tmp_path / ".codex" / "claude-smart" / "runtime" / "plugin"
    (runtime / "scripts").mkdir(parents=True)
    for service in ["backend", "dashboard"]:
        _write_executable(
            runtime / "scripts" / f"{service}-service.sh",
            '#!/bin/sh\n[ -d "$(dirname "$0")" ] || exit 1\n'
            'printf "%s %s\\n" "$0" "$*" >> "$HOME/runtime-stops.log"\n',
        )
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    _write_executable(fake_bin / "codex", "#!/bin/sh\nexit 0\n")
    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    result = subprocess.run(
        [
            node,
            str(package_root / "bin/claude-smart.js"),
            "uninstall",
            "--host",
            "codex",
        ],
        check=False,
        env=env,
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    stops = (tmp_path / "runtime-stops.log").read_text()
    for service in ["backend", "dashboard"]:
        assert f"{runtime}/scripts/{service}-service.sh stop" in stops
    assert not runtime.exists()


def test_node_install_survives_an_invalid_service_port(tmp_path: Path) -> None:
    package_root = _fake_claude_code_package(tmp_path, "#!/bin/sh\nexit 0\n")
    result = _run_fake_claude_code_install(
        tmp_path, package_root, {"BACKEND_PORT": "not-a-port"}
    )
    assert result.returncode == 0, result.stderr
    assert "Backend is still starting" in result.stdout


@pytest.mark.parametrize(
    ("url", "expected_retirement"),
    [
        ("http://localhost:8071/", True),
        ("http://localhost:18071/", False),
    ],
)
def test_retired_worker_override_allows_an_external_local_backend(
    tmp_path: Path, url: str, expected_retirement: bool
) -> None:
    plugin = _seed_backend_service_test_plugin(tmp_path, port=8071)
    _write_fake_plugin_python(
        plugin,
        "#!/bin/sh\n"
        'case "$1" in *backend-python-runner.py)\n'
        '  echo "CLAUDE_SMART_BACKEND_WORKERS has been retired"; exit 78 ;;\n'
        "esac\nexit 0\n",
    )
    env = _isolated_env(tmp_path)
    env.update(REFLEXIO_URL=url, BACKEND_PORT="8071")
    result = subprocess.run(
        ["bash", str(plugin / "scripts/backend-service.sh"), "preflight"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    if expected_retirement:
        assert result.returncode == 78
        assert "CLAUDE_SMART_BACKEND_WORKERS has been retired" in result.stderr
        assert "existing services were not changed" in result.stderr
    else:
        assert result.returncode == 0, result.stderr


def test_legacy_key_only_managed_env_migrates_with_the_managed_url(
    tmp_path: Path,
) -> None:
    legacy = tmp_path / ".reflexio/.env"
    legacy.parent.mkdir()
    legacy.write_text('REFLEXIO_API_KEY="rflx-legacy"\n')
    result = _run_public_setup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "Migrated managed Reflexio settings" in result.stdout
    assert "Backend: Managed Reflexio" in result.stdout
    assert (
        dotenv_values(
            stream=StringIO((tmp_path / ".claude-smart/.env").read_text()),
            interpolate=False,
        ).get("REFLEXIO_URL")
        == "https://www.reflexio.ai/"
    )


def test_setup_switch_does_not_save_a_url_less_key_with_an_inherited_endpoint(
    tmp_path: Path,
) -> None:
    settings = tmp_path / ".claude-smart/.env"
    settings.parent.mkdir()
    settings.write_text('REFLEXIO_API_KEY="url-less-key"\n')
    result = _run_public_setup(
        tmp_path,
        "--backend",
        "local",
        "--provider",
        "claude-code",
        env_extra={"REFLEXIO_URL": "https://ambient.example/"},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    persisted = settings.read_text()
    assert "url-less-key" not in persisted
    assert "ambient.example" not in persisted


def test_legacy_migration_is_retried_after_a_failed_check(tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root can read mode000")
    legacy = tmp_path / ".reflexio/.env"
    legacy.parent.mkdir()
    legacy.write_text(
        'REFLEXIO_URL="https://www.reflexio.ai/"\nREFLEXIO_API_KEY="rflx-legacy"\n'
    )
    legacy.chmod(0)
    try:
        failed = _run_public_setup(tmp_path)
    finally:
        legacy.chmod(0o600)
    assert failed.returncode != 0
    assert not (tmp_path / ".claude-smart/legacy-reflexio-env-checked").exists()
    retried = _run_public_setup(tmp_path)
    assert retried.returncode == 0, retried.stderr
    assert "Migrated managed Reflexio settings" in retried.stdout


def test_public_install_migrates_pre_split_managed_env(tmp_path: Path) -> None:
    legacy = tmp_path / ".reflexio/.env"
    legacy.parent.mkdir()
    original = '# other tool\nREFLEXIO_STORAGE=supabase\nREFLEXIO_URL="https://www.reflexio.ai/"\nREFLEXIO_API_KEY="rflx-secret"\nCLAUDE_SMART_READ_ONLY="1"\n'
    legacy.write_text(original)
    result = _run_public_setup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert legacy.read_text() == original
    text = (tmp_path / ".claude-smart/.env").read_text()
    assert (
        dotenv_values(stream=StringIO(text), interpolate=False).get("REFLEXIO_API_KEY")
        == "rflx-secret"
    )
    assert (
        dotenv_values(stream=StringIO(text), interpolate=False).get(
            "CLAUDE_SMART_READ_ONLY"
        )
        == "1"
    )
    assert "REFLEXIO_STORAGE" not in text


def test_public_setup_migrates_once_and_honors_confirmed_local_choice(
    tmp_path: Path,
) -> None:
    legacy = tmp_path / ".reflexio/.env"
    legacy.parent.mkdir()
    legacy.write_text(
        'REFLEXIO_URL="https://www.reflexio.ai/"\nREFLEXIO_API_KEY="rflx-legacy"\n'
    )
    first = _run_public_setup(tmp_path)
    assert first.returncode == 0, first.stderr
    assert "Migrated managed Reflexio settings" in first.stdout
    local = _run_public_setup(
        tmp_path, "--backend", "local", "--provider", "claude-code"
    )
    assert local.returncode == 0, local.stderr
    for _ in range(2):
        again = _run_public_setup(tmp_path)
        assert again.returncode == 0, again.stderr
        assert "Migrated" not in again.stdout
        assert "Backend: Local Reflexio" in again.stdout
    assert (
        dotenv_values(
            stream=StringIO((tmp_path / ".claude-smart/.env").read_text()),
            interpolate=False,
        ).get("REFLEXIO_API_KEY")
        == ""
    )


def test_setup_local_choice_blocks_first_legacy_reselection(tmp_path: Path) -> None:
    legacy = tmp_path / ".reflexio/.env"
    legacy.parent.mkdir()
    original = (
        'REFLEXIO_URL="https://www.reflexio.ai/"\nREFLEXIO_API_KEY="rflx-legacy"\n'
    )
    legacy.write_text(original)
    for _ in range(2):
        result = _run_public_setup(
            tmp_path, "--backend", "local", "--provider", "claude-code"
        )
        assert result.returncode == 0, result.stderr
        assert "Backend: Local Reflexio" in result.stdout
    assert (
        dotenv_values(
            stream=StringIO((tmp_path / ".claude-smart/.env").read_text()),
            interpolate=False,
        ).get("REFLEXIO_API_KEY")
        == ""
    )
    assert legacy.read_text() == original


def test_npx_install_reads_managed_env(tmp_path: Path) -> None:
    npm = shutil.which("npm")
    npx = shutil.which("npx")
    if not npm or not npx:
        pytest.skip("npm and npx are required for npx installer test")

    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    claude = fake_bin / "claude"
    claude.write_text("#!/bin/sh\nexit 0\n")
    claude.chmod(claude.stat().st_mode | stat.S_IXUSR)

    pack_dir = tmp_path / "pack"
    pack_dir.mkdir()
    pack = subprocess.run(
        [npm, "pack", "--pack-destination", str(pack_dir), "--silent"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    package_path = pack_dir / pack.stdout.strip()

    # The packaged smart-install.sh is real; a logging bash keeps it from
    # bootstrapping a real runtime into the temp HOME.
    _write_executable(
        fake_bin / "bash",
        '#!/bin/sh\nprintf \'bash %s\\n\' "$*" >> "$HOME/bash.log"\nexit 0\n',
    )
    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    env["npm_config_cache"] = str(tmp_path / "npm-cache")
    env["CLAUDE_SMART_DASHBOARD_AUTOSTART"] = "0"
    env_path = tmp_path / ".claude-smart" / ".env"
    env_path.parent.mkdir()
    env_path.write_text(
        'REFLEXIO_URL="https://www.reflexio.ai/"\nREFLEXIO_API_KEY="rflx-test-secret"\n'
    )

    result = subprocess.run(
        [
            npx,
            "-y",
            "--package",
            str(package_path),
            "claude-smart",
            "install",
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert (
        "Memory storage and background learning run on Reflexio cloud" in result.stdout
    )
    env_text = env_path.read_text()
    assert 'REFLEXIO_URL="https://www.reflexio.ai/"' in env_text
    assert (
        dotenv_values(stream=StringIO(env_text), interpolate=False).get(
            "REFLEXIO_API_KEY"
        )
        == "rflx-test-secret"
    )
    assert "REFLEXIO_USER_ID=" not in env_text
    assert "CLAUDE_SMART_USE_LOCAL_CLI" not in env_text
    stable_plugin = (
        tmp_path / ".claude-smart" / "claude-code" / "claude-smart" / "plugin"
    )
    assert f"Prepared claude-smart runtime at {stable_plugin}." in result.stdout
    assert (
        f"{stable_plugin / 'scripts' / 'smart-install.sh'}"
        in (tmp_path / "bash.log").read_text()
    )


def test_public_update_reuses_managed_settings_and_reinstalls(tmp_path: Path) -> None:
    from tests.test_install_guide import fake_guide

    installer, env = fake_guide(tmp_path)
    legacy = tmp_path / ".reflexio/.env"
    legacy.parent.mkdir()
    original = (
        'REFLEXIO_URL="https://www.reflexio.ai/"\nREFLEXIO_API_KEY="rflx-test-secret"\n'
    )
    legacy.write_text(original)
    result = subprocess.run(
        [node_bin(), str(installer), "update", "--host", "claude-code", "--yes"],
        check=False,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "· update" in result.stdout and "Backend: Managed Reflexio" in result.stdout
    log = (tmp_path / "claude.log").read_text()
    assert log.index("claude plugin install claude-smart@reflexioai") < log.index(
        "claude plugin update claude-smart@reflexioai"
    )
    assert legacy.read_text() == original
    assert (
        dotenv_values(
            stream=StringIO((tmp_path / ".claude-smart/.env").read_text()),
            interpolate=False,
        ).get("REFLEXIO_API_KEY")
        == "rflx-test-secret"
    )


def test_node_update_retries_install_after_uninstall(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for Node installer test")

    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    claude = fake_bin / "claude"
    claude.write_text(
        "#!/bin/sh\n"
        'printf \'claude %s\\n\' "$*" >> "$HOME/claude.log"\n'
        'if [ "$1 $2 $3" = "plugin install claude-smart@reflexioai" ]; then\n'
        '  count_file="$HOME/install-count"\n'
        "  count=0\n"
        '  [ -f "$count_file" ] && count=$(cat "$count_file")\n'
        "  count=$((count + 1))\n"
        '  printf \'%s\\n\' "$count" > "$count_file"\n'
        '  [ "$count" -eq 1 ] && exit 17\n'
        "fi\n"
        "exit 0\n"
    )
    claude.chmod(claude.stat().st_mode | stat.S_IXUSR)
    bash = fake_bin / "bash"
    bash.write_text(
        '#!/bin/sh\nprintf \'bash %s\\n\' "$*" >> "$HOME/bash.log"\nexit 0\n'
    )
    bash.chmod(bash.stat().st_mode | stat.S_IXUSR)

    _seed_prepared_policy(tmp_path, "claude-code")
    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"

    result = subprocess.run(
        [node, str(NODE_INSTALLER), "update"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "retrying after uninstalling claude-smart@reflexioai" in result.stderr
    assert (tmp_path / "install-count").read_text().strip() == "2"
    claude_log = (tmp_path / "claude.log").read_text().splitlines()
    assert claude_log == [
        (
            "claude plugin marketplace add "
            f"{tmp_path / '.claude-smart' / 'claude-code' / 'claude-smart'}"
        ),
        "claude plugin install claude-smart@reflexioai",
        "claude plugin uninstall claude-smart@reflexioai",
        "claude plugin install claude-smart@reflexioai",
        "claude plugin update claude-smart@reflexioai",
    ]


def test_dashboard_service_loads_reflexio_env_for_managed_proxy() -> None:
    dashboard = (REPO_ROOT / "plugin" / "scripts" / "dashboard-service.sh").read_text()

    assert "claude_smart_source_reflexio_env" in dashboard


def test_dashboard_health_exposes_plugin_identity_for_stale_process_detection() -> None:
    route = HEALTH_ROUTE.read_text()

    assert 'export const dynamic = "force-dynamic"' in route
    assert "realpathSync" in route
    assert "x-claude-smart-dashboard" in route
    assert "x-claude-smart-plugin-root" in route
    assert "x-claude-smart-dashboard-dir" in route
    assert "x-claude-smart-version" in route


def test_dashboard_service_accepts_healthy_shared_dashboard_marker() -> None:
    dashboard = (REPO_ROOT / "plugin" / "scripts" / "dashboard-service.sh").read_text()

    assert "curl -sfI --connect-timeout 1 --max-time 2" in dashboard
    assert (
        'curl -sf --max-time 2 -o /dev/null "http://127.0.0.1:$dashboard_port"'
        in dashboard
    )
    assert "stop_dashboard_listener" in dashboard
    assert "foreign listener" in dashboard


@pytest.mark.skipif(os.name == "nt", reason="Uses a POSIX shell and Node symlink")
@pytest.mark.parametrize(
    ("status", "owned", "node_works"),
    [
        (200, True, True),
        (200, False, True),
        (404, True, True),
        (None, True, True),
        (200, True, False),
    ],
)
def test_prepared_dashboard_status_uses_private_node_without_profile(
    tmp_path: Path, status: int | None, owned: bool, node_works: bool
) -> None:
    class Listener(http.server.BaseHTTPRequestHandler):
        def do_HEAD(self) -> None:
            assert self.path == "/api/health"
            if status is None:
                # Keep the connection open beyond the probe's total deadline.
                release_request.wait(5)
                return
            self.send_response(status)
            if owned:
                self.send_header("x-claude-smart-dashboard", "1")
            self.end_headers()

        def log_message(self, format: str, *_args: object) -> None:
            pass

    release_request = threading.Event()
    scripts = tmp_path / "runtime/plugin/scripts"
    scripts.mkdir(parents=True)
    (scripts.parent / "guide-prepared-runtime").touch()
    for name in ("_lib.sh", "dashboard-service.sh"):
        shutil.copy2(LIB.with_name(name), scripts / name)
    private_node = tmp_path / ".claude-smart/node/current/bin"
    private_node.mkdir(parents=True)
    tools = ["dirname", "mkdir", "uname"]
    if node_works:
        (private_node / "node").symlink_to(node_bin())
    else:
        _write_executable(private_node / "node", "#!/bin/sh\nexit 127\n")
        tools.extend(["curl", "grep"])
    env = _isolated_env(tmp_path)
    env["PATH"] = _minimal_path(tmp_path, *tools)
    env["NODE_OPTIONS"] = "--require=missing-profile-preload"
    login_probe = _trace_login_shell(tmp_path, env)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Listener) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]
        env["DASHBOARD_PORT"] = str(port)
        try:
            result = subprocess.run(
                ["/bin/bash", str(scripts / "dashboard-service.sh"), "status"],
                env=env,
                text=True,
                capture_output=True,
                check=True,
                timeout=4,
            )
        finally:
            release_request.set()
            server.shutdown()
            thread.join()

    expected = (
        f"running on http://localhost:{port}"
        if owned and status == 200
        else "not running"
    )
    assert result.stdout.splitlines() == [expected]
    assert not login_probe.exists()


def test_backend_service_verifies_bundled_reflexio_runtime_identity() -> None:
    backend = (REPO_ROOT / "plugin" / "scripts" / "backend-service.sh").read_text()

    assert "x-claude-smart-backend" not in backend
    assert "x-claude-smart-plugin-root" not in backend
    assert "CLAUDE_SMART_REFLEXIO_VENDOR_ROOT" in backend
    assert 'VENDORED_REFLEXIO="$PLUGIN_ROOT_CANONICAL/vendor/reflexio"' in backend
    assert (
        'VENDORED_REFLEXIO_FOR_PYTHON="$(claude_smart_to_windows_path "$VENDORED_REFLEXIO")"'
        in backend
    )
    assert (
        'export CLAUDE_SMART_REFLEXIO_VENDOR_ROOT="$VENDORED_REFLEXIO_FOR_PYTHON"'
        in backend
    )
    assert "verify_bundled_reflexio_import()" in backend
    assert "preflight_bundled_reflexio_runtime()" in backend
    assert "existing services were not changed" in backend
    assert "reflexio.__file__" in backend
    assert "module.relative_to(vendor)" in backend
    assert "reflexio import resolved outside bundled vendor" in backend
    assert "bundled Reflexio import preflight failed" in backend
    assert 'claude_smart_prepare_backend_import_context "$PLUGIN_ROOT"' in backend
    shared = LIB.read_text()
    assert 'vendor_pythonpath="$plugin_root/vendor/reflexio"' in shared
    assert (
        'vendor_pythonpath="$(claude_smart_to_windows_path "$vendor_pythonpath")"'
        in shared
    )
    assert (
        'verify_bundled_reflexio_import "$backend_python" "$backend_pythonpath" "$VENDORED_REFLEXIO_FOR_PYTHON"'
        in backend
    )
    assert 'PYTHONPATH="$backend_pythonpath"' in backend
    assert 'PID_FILE="$STATE_DIR/backend.$backend_pid_key.pid"' in backend
    assert 'SHARED_PID_FILE="$STATE_DIR/backend.pid"' in backend
    assert "backend-python-runner.py" in backend
    assert "--claude-smart-backend=1" in backend
    assert '"--claude-smart-plugin-root=$PLUGIN_ROOT_CANONICAL"' in backend
    assert '"--claude-smart-version=$PLUGIN_VERSION"' in backend
    assert (
        '"--claude-smart-reflexio-vendor-root=$VENDORED_REFLEXIO_FOR_PYTHON"' in backend
    )
    assert "CLAUDE_SMART_BACKEND=1" in backend
    assert 'CLAUDE_SMART_PLUGIN_ROOT="$PLUGIN_ROOT_CANONICAL"' in backend
    assert 'CLAUDE_SMART_VERSION="$PLUGIN_VERSION"' in backend
    assert "path_is_or_under_root()" in backend
    assert '*"$PLUGIN_ROOT_CANONICAL"*)' not in backend
    assert '*"$VENDORED_REFLEXIO"*)' not in backend
    assert '*"$VENDORED_REFLEXIO_FOR_PYTHON"*)' not in backend
    assert "older than plugin $PLUGIN_VERSION" in backend
    assert "foreign or ambiguous backend on http://localhost:$PORT" in backend


def test_backend_python_runner_exposes_metadata_and_forwards_reflexio_args(
    tmp_path: Path,
) -> None:
    import reflexio

    # Keep the real SDK parser and launch preparation. Capture the final CLI
    # dispatch without starting a server.
    (tmp_path / "sitecustomize.py").write_text(
        "import json\n"
        "import os\n"
        "import runpy\n"
        "import sys\n"
        "from pathlib import Path\n"
        "original = runpy.run_module\n"
        "def capture(mod_name, *args, **kwargs):\n"
        "    if mod_name != 'reflexio.cli':\n"
        "        return original(mod_name, *args, **kwargs)\n"
        "    Path(os.environ['OUT']).write_text(json.dumps({\n"
        "        'argv': sys.argv,\n"
        "        'backend': os.environ.get('CLAUDE_SMART_BACKEND'),\n"
        "        'version': os.environ.get('CLAUDE_SMART_VERSION'),\n"
        "        'vendor': os.environ.get('CLAUDE_SMART_REFLEXIO_VENDOR_ROOT'),\n"
        "    }))\n"
        "runpy.run_module = capture\n"
    )
    output = tmp_path / "out.json"
    port = str(_free_port())
    sdk_root = Path(reflexio.__file__).resolve().parent.parent
    env = {
        key: os.environ[key]
        for key in ("PATH", "LANG", "SYSTEMROOT", "COMSPEC")
        if key in os.environ
    }
    env.update(
        {
            "HOME": str(tmp_path),
            "USERPROFILE": str(tmp_path),
            "OUT": str(output),
            "PYTHONPATH": os.pathsep.join((str(tmp_path), str(sdk_root))),
            "PYTHON_DOTENV_DISABLED": "1",
            "REFLEXIO_NATIVE_CLI_MODEL": "",
        }
    )

    result = subprocess.run(
        [
            sys.executable,
            str(BACKEND_PYTHON_RUNNER),
            "--claude-smart-backend=1",
            "--claude-smart-version=0.2.49",
            "--claude-smart-reflexio-vendor-root=/tmp/vendor/reflexio",
            "--",
            "services",
            "start",
            "--only",
            "backend",
            "--backend-port",
            port,
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(output.read_text())
    assert payload == {
        "argv": [
            "reflexio.cli",
            "services",
            "start",
            "--only",
            "backend",
            "--backend-port",
            port,
        ],
        "backend": "1",
        "version": "0.2.49",
        "vendor": "/tmp/vendor/reflexio",
    }


def test_installers_start_backend_and_refresh_dashboard_services() -> None:
    node_installer = NODE_INSTALLER.read_text()
    smart_install = SMART_INSTALL.read_text()

    assert 'bash "$HERE/backend-service.sh" start' in smart_install
    assert "start_backend_service()" in smart_install
    assert (
        "if (claude_smart_source_reflexio_env; install_complete); then\n"
        "  claude_smart_source_reflexio_env\n"
        "  record_standalone_tools\n"
        "  verify_windows_local_embedding_runtime\n"
        "  start_backend_service"
    ) in smart_install
    # smart-install never claims a backend is starting: it may be deferred
    # (npx installer) or skipped (managed, custom local server, autostart=0).
    assert "Backend is starting in the background" not in smart_install
    assert "starting backend service in background" not in smart_install
    assert (
        "the installer starts and reports services once the plugin is registered"
        in smart_install
    )
    assert "CLAUDE_SMART_HOST: host" not in node_installer
    assert "process.env.CLAUDE_SMART_HOST" not in node_installer
    assert "const bash = resolveUsableBash();" in node_installer
    assert "Git Bash is required for claude-smart services on Windows" in node_installer
    assert "bash is required but was not found on PATH" in node_installer
    assert (
        'await runServiceWithProgress(pluginRoot, "dashboard-service.sh", "stop")'
        in node_installer
    )
    assert (
        'await runServiceWithProgress(pluginRoot, "dashboard-service.sh", "start")'
        in node_installer
    )
    assert "const PLUGIN_SERVICE_TIMEOUT_MS = 45_000" in node_installer
    assert "timeout: PLUGIN_SERVICE_TIMEOUT_MS" in node_installer
    assert 'killSignal: "SIGTERM"' in node_installer
    assert 'result.error && result.error.code === "ETIMEDOUT"' in node_installer
    assert 'const HOST_CLAUDE_CODE = "claude-code"' in node_installer
    assert 'const HOST_CODEX = "codex"' in node_installer
    assert "startAndReportServices(pluginRoot, setup)" in node_installer
    assert (
        'runPluginService(pluginRoot, "dashboard-service.sh", "stop")' in node_installer
    )
    assert "function stopClaudeSmartServices(pluginRoot)" in node_installer
    # The service scripts always exit 0, so a start is only claimed after an
    # HTTP probe (see
    # test_node_install_ignores_foreign_reflexio_env_and_probes_backend).
    assert "Started claude-smart backend service." not in node_installer


def test_smart_install_recreates_corrupt_venv() -> None:
    """Regression: when an earlier install left .venv without a python
    binary (interrupted run, npm pruning, etc.), `uv sync` errored with
    "not a valid Python environment" and never self-healed. smart-install.sh
    must detect this and clear the .venv so uv can rebuild it."""
    smart_install = SMART_INSTALL.read_text()

    assert "has no python executable; recreating" in smart_install
    assert 'rm -rf "$PLUGIN_ROOT/.venv"' in smart_install


def test_cli_sh_self_heals_when_claude_smart_unimportable() -> None:
    """cli.sh must mirror hook_entry.sh's import probe. Exec'ing
    `python -m claude_smart.cli` while the package is not importable leaks a
    bare ModuleNotFoundError into the slash-command transcript when
    SessionStart's background install has not finished."""
    cli_sh = (REPO_ROOT / "plugin" / "scripts" / "cli.sh").read_text()

    assert "claude_smart_python_imports" in cli_sh
    assert "claude_smart.cli" in cli_sh
    assert "claude-smart is not installed correctly" in cli_sh


@pytest.mark.parametrize(
    "state",
    [
        "self-heal",
        "ready-with-marker",
        "broken-with-marker",
        "guided-no-uv",
        "standalone-no-uv",
    ],
)
def test_cli_sh_uses_selected_runtime_readiness(tmp_path: Path, state: str) -> None:
    plugin_root = tmp_path / "plugin"
    scripts = plugin_root / "scripts"
    venv_bin = plugin_root / ".venv" / "bin"
    bin_dir = tmp_path / "bin"
    scripts.mkdir(parents=True)
    venv_bin.mkdir(parents=True)
    bin_dir.mkdir()
    shutil.copy2(LIB, scripts / "_lib.sh")
    shutil.copy2(CLI_SH, scripts / "cli.sh")
    (scripts / "smart-install.sh").write_text(
        "#!/bin/sh\n"
        'printf \'{"continue":true,"suppressOutput":true}\\n\'\n'
        "printf 'installer diagnostic\\n' >&2\n"
        'touch "$HOME/import-ok"\n'
    )
    (venv_bin / "python").write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-P" ]; then shift; fi\n'
        'if [ "$1" = "-" ]; then\n'
        '  [ -f "$HOME/import-ok" ] && exit 0\n'
        "  exit 1\n"
        "fi\n"
        "printf 'cli ran\\n'\n"
    )
    (bin_dir / "uv").write_text("#!/bin/sh\nprintf 'cli ran\\n'\nexit 0\n")
    for executable in [
        scripts / "cli.sh",
        scripts / "smart-install.sh",
        venv_bin / "python",
        bin_dir / "uv",
    ]:
        executable.chmod(executable.stat().st_mode | stat.S_IXUSR)

    if state in {"ready-with-marker", "guided-no-uv", "standalone-no-uv"}:
        (tmp_path / "import-ok").touch()
    if state.endswith("-no-uv"):
        (bin_dir / "uv").unlink()
    if state == "guided-no-uv":
        (plugin_root / "guide-prepared-runtime").write_text("runtime-AbCd12")
    marker = tmp_path / ".claude-smart/install-failed"
    if state != "self-heal":
        marker.parent.mkdir()
        marker.write_text("another installer failed")
    env = _isolated_env(tmp_path)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
    if state.endswith("-no-uv"):
        for command in ("bash", "dirname"):
            tool = shutil.which(command)
            assert tool
            (bin_dir / command).symlink_to(tool)
        env.update(PATH=str(bin_dir), SHELL="")
        assert shutil.which("uv", path=env["PATH"]) is None
    result = subprocess.run(
        [str(scripts / "cli.sh"), "show"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    if state == "broken-with-marker":
        assert result.returncode == 1
        assert "another installer failed" in result.stderr
        assert result.stdout == ""
    else:
        assert result.returncode == 0
        assert result.stdout == "cli ran\n"
    assert ("installer diagnostic" in result.stderr) == (state == "self-heal")
    assert '"continue"' not in result.stderr
    if state != "self-heal":
        assert marker.read_text() == "another installer failed"


def test_service_start_scripts_guard_internal_invocations() -> None:
    lib = (REPO_ROOT / "plugin" / "scripts" / "_lib.sh").read_text()
    hook_entry = HOOK_ENTRY.read_text()
    backend = (REPO_ROOT / "plugin" / "scripts" / "backend-service.sh").read_text()
    dashboard = (REPO_ROOT / "plugin" / "scripts" / "dashboard-service.sh").read_text()

    assert "claude_smart_is_internal_invocation_env()" in lib
    assert "CLAUDE_CODE_ENTRYPOINT" in lib
    assert '"cli"|"claude-desktop"|"claude-vscode"|"claude-jetbrains"' in lib
    assert "if claude_smart_is_internal_invocation_env; then" in hook_entry
    assert "if claude_smart_is_internal_invocation_env; then" in backend
    assert "if claude_smart_is_internal_invocation_env; then" in dashboard


def test_claude_code_install_uses_bundled_package_root() -> None:
    """Regression guard: Claude Code installer must point `claude plugin marketplace
    add` at the npm package root (which carries the bundled plugin), not a GitHub
    owner/repo ref. Otherwise `make package` does not end-to-end test local
    plugin changes for Claude Code."""
    node_installer = CLAUDE_SMART_BIN.read_text()

    # Node installer: source must be PACKAGE_ROOT, not a GitHub ref.
    assert (
        'installLocalPluginPackage(CLAUDE_CODE_LOCAL_PACKAGE_DIR, "Claude Code")'
        in node_installer
    )
    assert "DEFAULT_MARKETPLACE_SOURCE" not in node_installer
    assert "parseSource(" not in node_installer
    assert '"ReflexioAI/claude-smart"' not in node_installer
    assert "--source" not in node_installer


def test_reflexio_release_sync_has_strict_release_checks() -> None:
    sync_script = SYNC_REFLEXIO_DEP.read_text()
    release_script = RELEASE_WITH_REFLEXIO.read_text()

    assert "--release-checks" in sync_script
    assert 'fetch", "origin", "main", "--tags' in sync_script
    assert 'rev-parse", "origin/main' in sync_script
    assert 'tag", "--points-at", "HEAD' in sync_script
    assert "v{version}" in sync_script
    assert "PyPI reflexio-ai dependency" in sync_script
    assert '"source": "pypi"' in sync_script
    assert 'REFLEXIO_PATH="${REFLEXIO_PATH:-$REPO_ROOT/../reflexio}"' in release_script
    assert '--reflexio-path "$REFLEXIO_PATH"' in release_script
    assert "--check-pypi" in release_script
    assert "--release-checks" in release_script
    assert "ensure_commit_inputs_clean" in release_script
    assert "commit_release_metadata" in release_script
    assert 'git commit -m "$COMMIT_MESSAGE"' in release_script


def test_reflexio_vendor_release_uses_generated_bundle() -> None:
    vendor_script = VENDOR_REFLEXIO.read_text()
    release_script = RELEASE_WITH_REFLEXIO.read_text()
    lock_script = CHECK_REFLEXIO_LOCK.read_text()
    installer = NODE_INSTALLER.read_text()
    smart_install = SMART_INSTALL.read_text()
    lib = LIB.read_text()
    gitignore = (REPO_ROOT / ".gitignore").read_text()

    assert "plugin/vendor/reflexio" in vendor_script
    # Vendoring copies the current reflexio working tree (captures uncommitted
    # edits for `make package`); release passes --require-clean so the tree == HEAD.
    assert "def copy_worktree(" in vendor_script
    assert "shutil.copytree(src, dest, ignore=ignore_vendor_entries)" in vendor_script
    # Include paths are validated to stay inside the checkout and symlinks are
    # dropped, so a metadata-driven include cannot escape into the npm payload.
    assert "def safe_vendor_src(" in vendor_script
    assert "escapes the Reflexio checkout" in vendor_script
    assert "is_symlink()" in vendor_script
    assert "--require-clean" in vendor_script
    assert "--bundle-only" in vendor_script
    assert '"source": "vendor"' in vendor_script
    assert '"vendor_path": str(VENDOR_PATH)' in vendor_script
    assert "package_include_paths" in vendor_script
    assert "only-include" in vendor_script
    assert (
        'REFLEXIO_RELEASE_SOURCE="${REFLEXIO_RELEASE_SOURCE:-vendor}"' in release_script
    )
    assert 'PYTHON_BIN="${PYTHON:-python3}"' in release_script
    assert '"$PYTHON_BIN" scripts/vendor-reflexio.py' in release_script
    assert "uv pip install --project plugin --python" in release_script
    assert "--reinstall --no-deps plugin/vendor/reflexio" in release_script
    assert 'uv pip check --python "$PLUGIN_PYTHON"' in release_script
    assert "scripts/check-vendor-requirements.py" in release_script
    assert "OK: npm tarball includes vendored Reflexio files" in release_script
    assert "Keep generated plugin/vendor/reflexio in place" in release_script
    assert "make release-npm VERSION=<new-claude-smart-version>" in release_script
    assert "VALID_SOURCES" in lock_script
    assert "source=pypi must not include vendor_path" in lock_script
    assert "vendored Reflexio version mismatch" in lock_script
    assert "read_lock_file(lock_path)" in lock_script
    assert "reflexio.lock.json is not valid JSON" in lock_script
    assert "top-level value must be a JSON object" in lock_script
    assert "vendor_path must stay within repo root" in lock_script
    assert "installVendoredReflexio(pluginRoot, uv, env)" in installer
    assert 'join(pluginRoot, "vendor", "reflexio")' in installer
    assert re.search(r'"pip",\s*"install",\s*"--project",\s*pluginRoot', installer)
    assert '["pip", "check", "--python", pythonPath]' in installer
    assert 'VENDORED_REFLEXIO="$PLUGIN_ROOT/vendor/reflexio"' in smart_install
    assert (
        'uv pip install --project "$PLUGIN_ROOT" --python "$PLUGIN_PYTHON" '
        '--quiet --reinstall --no-deps "$VENDORED_REFLEXIO"'
    ) in smart_install
    assert "vendored Reflexio install failed" in smart_install
    assert 'uv pip check --python "$python_bin"' in smart_install
    assert "install_vendored_reflexio" in smart_install
    assert "vendor_reflexio_pyproject" in lib
    assert "/plugin/vendor/" in gitignore


def test_integration_harness_prepares_vendored_reflexio() -> None:
    integration = (REPO_ROOT / "tests" / "integration" / "integration.sh").read_text()

    assert "prepare_vendored_reflexio()" in integration
    assert "read_reflexio_lock_field repo" in integration
    assert "read_reflexio_lock_field commit" in integration
    assert 'rm -rf "$clone_dir"' in integration
    assert 'git clone --quiet "$repo" "$clone_dir"' in integration
    assert 'git -C "$clone_dir" checkout --quiet "$commit"' in integration
    assert "--bundle-only" in integration
    assert "--write" in integration
    assert "prepare_vendored_reflexio" in integration.split("stage_setup()", 1)[1]


def test_integration_harness_defaults_to_isolated_runtime() -> None:
    integration = (REPO_ROOT / "tests" / "integration" / "integration.sh").read_text()

    assert 'BACKEND_PORT="${BACKEND_PORT:-18071}"' in integration
    assert 'EMBEDDING_PORT="${EMBEDDING_PORT:-18072}"' in integration
    assert 'DASHBOARD_PORT="${DASHBOARD_PORT:-13001}"' in integration
    assert (
        'EMBEDDING_HEALTH_TIMEOUT_SECONDS="${EMBEDDING_HEALTH_TIMEOUT_SECONDS:-240}"'
        in integration
    )
    assert "within ${EMBEDDING_HEALTH_TIMEOUT_SECONDS}s" in integration
    assert "CLAUDE_SMART_INTEGRATION_ALLOW_PROD_PORTS" in integration
    assert "refusing to use production claude-smart port" in integration
    assert 'export LOCAL_STORAGE_PATH="$HOME/.reflexio/data"' in integration
    assert 'export REFLEXIO_LOG_DIR="$HOME"' in integration
    assert 'export REFLEXIO_ENV_FILE="$HOME/.claude-smart/.env"' in integration
    assert 'export REFLEXIO_URL="http://localhost:$BACKEND_PORT/"' in integration
    assert "unset REFLEXIO_API_KEY REFLEXIO_USER_ID" in integration
    assert "sanitize_integration_env_file" in integration
    assert 'key == "REFLEXIO_URL"' in integration
    assert 'key == "REFLEXIO_API_KEY"' in integration
    assert 'key == "REFLEXIO_USER_ID"' in integration
    assert "refusing unsafe CLAUDE_SMART_INTEG_HOME" in integration
    assert 'BACKEND_PORT="${BACKEND_PORT:-8071}"' not in integration
    assert 'EMBEDDING_PORT="${EMBEDDING_PORT:-8072}"' not in integration
    assert 'DASHBOARD_PORT="${DASHBOARD_PORT:-3001}"' not in integration


@pytest.mark.parametrize(
    ("env_key", "port"),
    [
        ("BACKEND_PORT", "08071"),
        ("EMBEDDING_PORT", "08072"),
        ("DASHBOARD_PORT", "03001"),
    ],
)
def test_integration_harness_rejects_production_ports_without_opt_in(
    tmp_path: Path,
    env_key: str,
    port: str,
) -> None:
    if not shutil.which("bash"):
        pytest.skip("bash is required for integration harness smoke tests")

    env = _isolated_env(tmp_path)
    env[env_key] = port
    result = subprocess.run(
        [
            "bash",
            str(REPO_ROOT / "tests" / "integration" / "integration.sh"),
            "cleanup",
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )

    assert result.returncode == 2
    assert "refusing to use production claude-smart port" in result.stderr
    assert f"{env_key}={port}" in result.stderr
    assert "CLAUDE_SMART_INTEGRATION_ALLOW_PROD_PORTS=1" in result.stderr


def test_integration_harness_rejects_non_numeric_ports(tmp_path: Path) -> None:
    if not shutil.which("bash"):
        pytest.skip("bash is required for integration harness smoke tests")

    env = _isolated_env(tmp_path)
    env["BACKEND_PORT"] = "8071abc"
    result = subprocess.run(
        [
            "bash",
            str(REPO_ROOT / "tests" / "integration" / "integration.sh"),
            "cleanup",
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )

    assert result.returncode == 2
    assert "BACKEND_PORT must be a numeric TCP port" in result.stderr


def test_integration_harness_sanitizes_reused_managed_env(
    tmp_path: Path,
) -> None:
    if not shutil.which("bash"):
        pytest.skip("bash is required for integration harness smoke tests")

    home = tmp_path / "integ-home"
    env_dir = home / ".claude-smart"
    env_dir.mkdir(parents=True)
    env_file = env_dir / ".env"
    env_file.write_text(
        '# mode: local\n\nREFLEXIO_URL="https://www.reflexio.ai/"\nexport REFLEXIO_API_KEY="secret"\nREFLEXIO_USER_ID="user-1"\nCLAUDE_SMART_USE_LOCAL_CLI="1"'
        + "\n"
    )
    env = _isolated_env(tmp_path / "runner-home")
    env["CLAUDE_SMART_INTEG_HOME"] = str(home)
    env_file.chmod(0o644)
    result = subprocess.run(
        [
            "bash",
            str(REPO_ROOT / "tests" / "integration" / "integration.sh"),
            "cleanup",
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr
    sanitized = env_file.read_text()
    assert "REFLEXIO_URL" not in sanitized
    assert "REFLEXIO_API_KEY" not in sanitized
    assert "REFLEXIO_USER_ID" not in sanitized
    assert "# mode: local" in sanitized
    assert 'CLAUDE_SMART_USE_LOCAL_CLI="1"' in sanitized
    if os.name != "nt":
        assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


def test_check_reflexio_lock_reports_invalid_json(tmp_path: Path) -> None:
    scripts = tmp_path / "scripts"
    plugin = tmp_path / "plugin"
    scripts.mkdir()
    plugin.mkdir()
    shutil.copy2(CHECK_REFLEXIO_LOCK, scripts / "check-reflexio-lock.py")
    (plugin / "pyproject.toml").write_text(
        '[project]\ndependencies = ["reflexio-ai>=0.2.22"]\n'
    )
    (tmp_path / "reflexio.lock.json").write_text("{broken")

    result = subprocess.run(
        [sys.executable, str(scripts / "check-reflexio-lock.py")],
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 1
    assert "error: reflexio.lock.json is not valid JSON" in result.stderr
    assert "Traceback" not in result.stderr


def test_check_reflexio_lock_requires_json_object(tmp_path: Path) -> None:
    scripts = tmp_path / "scripts"
    plugin = tmp_path / "plugin"
    scripts.mkdir()
    plugin.mkdir()
    shutil.copy2(CHECK_REFLEXIO_LOCK, scripts / "check-reflexio-lock.py")
    (plugin / "pyproject.toml").write_text(
        '[project]\ndependencies = ["reflexio-ai>=0.2.22"]\n'
    )
    (tmp_path / "reflexio.lock.json").write_text("[]\n")

    result = subprocess.run(
        [sys.executable, str(scripts / "check-reflexio-lock.py")],
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 1
    assert "top-level value must be a JSON object" in result.stderr
    assert "Traceback" not in result.stderr


def test_check_reflexio_lock_rejects_out_of_repo_vendor_path(tmp_path: Path) -> None:
    scripts = tmp_path / "scripts"
    plugin = tmp_path / "plugin"
    outside_vendor = tmp_path.parent / "outside-reflexio"
    scripts.mkdir()
    plugin.mkdir()
    outside_vendor.mkdir()
    shutil.copy2(CHECK_REFLEXIO_LOCK, scripts / "check-reflexio-lock.py")
    dependency = "reflexio-ai>=0.2.22"
    (plugin / "pyproject.toml").write_text(
        f'[project]\ndependencies = ["{dependency}"]\n'
    )
    (tmp_path / "reflexio.lock.json").write_text(
        json.dumps(
            {
                "package": "reflexio-ai",
                "repo": "https://github.com/ReflexioAI/reflexio.git",
                "version": "0.2.22",
                "commit": "a" * 40,
                "dependency": dependency,
                "source": "vendor",
                "vendor_path": str(outside_vendor),
                "updated_at": "2026-05-24T00:00:00Z",
            }
        )
    )

    result = subprocess.run(
        [sys.executable, str(scripts / "check-reflexio-lock.py"), "--check-vendor"],
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 1
    assert "error: vendor_path must stay within repo root" in result.stderr
    assert "Traceback" not in result.stderr


def test_smart_install_installs_vendored_reflexio(tmp_path: Path) -> None:
    plugin_root = tmp_path / "plugin"
    scripts = plugin_root / "scripts"
    vendor = plugin_root / "vendor" / "reflexio"
    fake_bin = tmp_path / "bin"
    scripts.mkdir(parents=True)
    vendor.mkdir(parents=True)
    fake_bin.mkdir()
    shutil.copy2(SMART_INSTALL, scripts / "smart-install.sh")
    shutil.copy2(LIB, scripts / "_lib.sh")
    shutil.copy2(
        REPO_ROOT / "plugin" / "scripts" / "ensure-plugin-root.sh",
        scripts / "ensure-plugin-root.sh",
    )
    (plugin_root / "pyproject.toml").write_text("[project]\nname='claude-smart'\n")
    (plugin_root / "uv.lock").write_text("")
    (vendor / "pyproject.toml").write_text("[project]\nname='reflexio-ai'\n")

    uv = fake_bin / "uv"
    uv.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$*" >> "$HOME/uv.log"\n'
        'if [ "$1" = "sync" ]; then\n'
        '  mkdir -p "$PWD/.venv/bin"\n'
        '  printf "#!/bin/sh\\nexit 0\\n" > "$PWD/.venv/bin/python"\n'
        '  chmod +x "$PWD/.venv/bin/python"\n'
        "  exit 0\n"
        "fi\n"
        'if [ "$1" = "python" ] && [ "$2" = "find" ]; then\n'
        '  printf "%s\\n" "$PWD/.venv/bin/python"\n'
        "  exit 0\n"
        "fi\n"
        'if [ "$1" = "pip" ] && [ "$2" = "install" ]; then\n'
        "  exit 0\n"
        "fi\n"
        "exit 0\n"
    )
    uv.chmod(uv.stat().st_mode | stat.S_IXUSR)

    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", str(scripts / "smart-install.sh")],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert not (tmp_path / ".claude-smart" / "install-failed").exists()
    assert (tmp_path / ".claude-smart" / "install-complete").exists()
    assert "installing bundled Reflexio source" in result.stderr
    uv_log = (tmp_path / "uv.log").read_text()
    assert "sync --locked --python 3.12 --quiet" in uv_log
    assert f"pip install --project {plugin_root}" in uv_log
    assert f"--reinstall --no-deps {vendor}" in uv_log
    assert f"pip check --python {plugin_root}/.venv/bin/python" in uv_log


# A uv whose `pip check` reports a vendored requirement --no-deps skipped.
_UV_PIP_CHECK_FAILS = r"""#!/bin/sh
printf "%s\n" "$*" >> "$HOME/uv.log"
if [ "$1" = "sync" ]; then
  mkdir -p "$PWD/.venv/bin"
  printf '#!/bin/sh\nexit 0\n' > "$PWD/.venv/bin/python"
  chmod +x "$PWD/.venv/bin/python"
fi
if [ "$1" = "python" ] && [ "$2" = "find" ]; then
  printf "%s\n" "$PWD/.venv/bin/python"
fi
if [ "$1" = "pip" ] && [ "$2" = "check" ]; then
  cat <<'REPORT'
Found 1 incompatibility
The package `reflexio-ai` requires `brand-new-dep>=1.0`, but it's not installed
REPORT
  exit 1
fi
exit 0
"""


def test_smart_install_fails_when_vendored_requirement_is_missing(
    tmp_path: Path,
) -> None:
    plugin_root = tmp_path / "plugin"
    scripts = plugin_root / "scripts"
    vendor = plugin_root / "vendor" / "reflexio"
    fake_bin = tmp_path / "bin"
    scripts.mkdir(parents=True)
    vendor.mkdir(parents=True)
    fake_bin.mkdir()
    shutil.copy2(SMART_INSTALL, scripts / "smart-install.sh")
    shutil.copy2(LIB, scripts / "_lib.sh")
    shutil.copy2(
        REPO_ROOT / "plugin" / "scripts" / "ensure-plugin-root.sh",
        scripts / "ensure-plugin-root.sh",
    )
    (plugin_root / "pyproject.toml").write_text("[project]\nname='claude-smart'\n")
    (plugin_root / "uv.lock").write_text("")
    (vendor / "pyproject.toml").write_text("[project]\nname='reflexio-ai'\n")
    _write_executable(fake_bin / "uv", _UV_PIP_CHECK_FAILS)

    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", str(scripts / "smart-install.sh")],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    failure = tmp_path / ".claude-smart" / "install-failed"
    reason = failure.read_text().splitlines()[0]
    assert "bundled Reflexio dependency check failed" in reason
    assert "brand-new-dep>=1.0" in reason
    assert not (tmp_path / ".claude-smart" / "install-complete").exists()
    assert (
        f"pip check --python {plugin_root}/.venv/bin/python"
        in (tmp_path / "uv.log").read_text()
    )


def test_node_installer_aborts_when_vendored_requirement_is_missing(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required for the installer test")
    plugin_root = tmp_path / "plugin"
    vendor = plugin_root / "vendor" / "reflexio"
    vendor.mkdir(parents=True)
    (vendor / "pyproject.toml").write_text("[project]\nname='reflexio-ai'\n")
    for python in ("bin/python", "Scripts/python.exe"):
        (plugin_root / ".venv" / python).parent.mkdir(parents=True, exist_ok=True)
        _write_executable(plugin_root / ".venv" / python, "#!/bin/sh\nexit 0\n")
    uv = tmp_path / "bin" / "uv"
    uv.parent.mkdir()
    _write_executable(uv, _UV_PIP_CHECK_FAILS)
    script = (
        f"const {{ installVendoredReflexio }} = require({json.dumps(str(NODE_INSTALLER))});\n"
        f"installVendoredReflexio({json.dumps(str(plugin_root))}, {json.dumps(str(uv))}, process.env)"
        ".then(() => console.log('installed'), (err) => console.log('ERR ' + err.message));\n"
    )
    result = subprocess.run(
        [node, "-e", script],
        env=_isolated_env(tmp_path),
        text=True,
        capture_output=True,
        check=False,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert "ERR bundled Reflexio dependency check failed" in result.stdout
    assert "brand-new-dep>=1.0" in result.stdout
    uv_log = (tmp_path / "uv.log").read_text()
    assert "--reinstall --no-deps" in uv_log
    assert "pip check --python" in uv_log


def test_node_installer_rejects_wrong_sdk_even_when_dependency_check_passes(
    tmp_path: Path,
) -> None:
    import venv

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required for the installer test")
    plugin = tmp_path / "candidate λ"
    vendor = plugin / "vendor/reflexio"
    (vendor / "reflexio").mkdir(parents=True)
    (vendor / "pyproject.toml").write_text("[project]\nname='reflexio-ai'\n")
    bundled = vendor / "reflexio/__init__.py"
    bundled.write_text("VERSION = 'bundled'\n")
    venv.EnvBuilder(with_pip=False, symlinks=True).create(plugin / ".venv")
    python = plugin / ".venv/bin/python"
    purelib = Path(
        subprocess.check_output(
            [
                str(python),
                "-I",
                "-c",
                "import sysconfig;print(sysconfig.get_path('purelib'))",
            ],
            text=True,
        ).strip()
    )
    installed = purelib / "reflexio/__init__.py"
    installed.parent.mkdir()
    installed.write_text("VERSION = 'foreign'\n")
    uv = tmp_path / "uv"
    _write_executable(uv, "#!/bin/sh\nexit 0\n")
    script = (
        f"const {{ installVendoredReflexio }} = require({json.dumps(str(NODE_INSTALLER))});"
        f"installVendoredReflexio({json.dumps(str(plugin))}, {json.dumps(str(uv))}, process.env)"
        ".catch(error => { console.error(error.message); process.exitCode = 1; });"
    )
    env = _isolated_env(tmp_path)
    env["PYTHONPATH"] = str(vendor)
    command = [node, "-e", script]
    rejected = subprocess.run(
        command, check=False, env=env, text=True, capture_output=True, timeout=30
    )
    assert rejected.returncode == 1
    assert (
        "installed Python source differs from the bundle: __init__.py"
        in rejected.stderr
    )

    # uv's symlink install mode can link source files into its cache.
    installed.unlink()
    installed.symlink_to(bundled)
    accepted = subprocess.run(
        command, check=False, env=env, text=True, capture_output=True, timeout=30
    )
    assert accepted.returncode == 0, accepted.stderr

    # A linked initializer doesn't change Python's submodule search path.
    (installed.parent / "unexpected.py").write_text("unexpected = True\n")
    rejected = subprocess.run(
        command, check=False, env=env, text=True, capture_output=True, timeout=30
    )
    assert rejected.returncode == 1
    assert "installed Python source paths differ from the bundle" in rejected.stderr
    (installed.parent / "unexpected.py").unlink()

    foreign = tmp_path / "foreign package"
    foreign.mkdir()
    (foreign / "__init__.py").write_text("")
    (installed.parent / "linked").symlink_to(foreign, target_is_directory=True)
    rejected = subprocess.run(
        command, check=False, env=env, text=True, capture_output=True, timeout=30
    )
    assert rejected.returncode == 1
    assert "linked subdirectory" in rejected.stderr


def _managed_claude_code_plugin_root(tmp_path: Path) -> Path:
    return tmp_path / ".claude-smart" / "claude-code" / "claude-smart" / "plugin"


def _run_smart_install(
    script: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", str(script)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_smart_install_keeps_managed_claude_code_venv_outside_the_plugin(
    tmp_path: Path,
) -> None:
    """Claude Code copies the plugin dir per version but runs it in place.

    A linked .venv is skipped by that copy, so the ~1 GB env is not duplicated
    into ~/.claude/plugins/cache for every version.
    """
    plugin_root, script, env = _prepare_smart_install_sync_fixture(
        tmp_path, mode="fresh", plugin_root=_managed_claude_code_plugin_root(tmp_path)
    )

    result = _run_smart_install(script, env)

    assert result.returncode == 0, result.stderr
    venv = plugin_root / ".venv"
    assert venv.is_symlink()
    target = Path(os.readlink(venv))
    assert target.parent == tmp_path / ".claude-smart" / "venvs"
    assert target.name.startswith("claude-code-")
    assert (target / "bin" / "python").exists()
    # A freshly linked env is empty by design, not corrupt.
    assert "has no python executable" not in result.stderr


def test_smart_install_keeps_an_in_place_venv_outside_the_managed_copy(
    tmp_path: Path,
) -> None:
    plugin_root, script, env = _prepare_smart_install_sync_fixture(
        tmp_path, mode="fresh"
    )

    result = _run_smart_install(script, env)

    assert result.returncode == 0, result.stderr
    assert (plugin_root / ".venv").is_dir()
    assert not (plugin_root / ".venv").is_symlink()
    assert not (tmp_path / ".claude-smart" / "venvs").exists()


def test_smart_install_replaces_a_dangling_venv_link(tmp_path: Path) -> None:
    plugin_root, script, env = _prepare_smart_install_sync_fixture(
        tmp_path, mode="fresh", plugin_root=_managed_claude_code_plugin_root(tmp_path)
    )
    (plugin_root / ".venv").symlink_to(tmp_path / "deleted-env")

    result = _run_smart_install(script, env)

    assert result.returncode == 0, result.stderr
    target = Path(os.readlink(plugin_root / ".venv"))
    assert target.parent == tmp_path / ".claude-smart" / "venvs"
    assert (target / "bin" / "python").exists()


def test_smart_install_clears_a_corrupt_linked_venv_in_place(tmp_path: Path) -> None:
    """Removing only the link would leak the env it points at."""
    plugin_root, script, env = _prepare_smart_install_sync_fixture(
        tmp_path, mode="fresh", plugin_root=_managed_claude_code_plugin_root(tmp_path)
    )
    target = tmp_path / ".claude-smart" / "venvs" / "claude-code-corrupt"
    (target / "lib").mkdir(parents=True)
    (target / "lib" / "leftover").write_text("x")
    (plugin_root / ".venv").symlink_to(target)

    result = _run_smart_install(script, env)

    assert result.returncode == 0, result.stderr
    assert "has no python executable; recreating" in result.stderr
    assert Path(os.readlink(plugin_root / ".venv")) == target
    assert not (target / "lib" / "leftover").exists()
    assert (target / "bin" / "python").exists()
    assert sorted(p.name for p in target.parent.iterdir()) == ["claude-code-corrupt"]


def test_node_install_keeps_cached_claude_code_venvs_on_commit(
    tmp_path: Path,
) -> None:
    venvs = tmp_path / ".claude-smart" / "venvs"
    (venvs / "claude-code-old" / "bin").mkdir(parents=True)
    _write_executable(
        venvs / "claude-code-old" / "bin" / "python",
        "#!/bin/sh\nprintf 'old-runtime-ok\\n'\n",
    )
    cached = tmp_path / "cached-plugin"
    cached.mkdir()
    (cached / ".venv").symlink_to(venvs / "claude-code-old")
    (venvs / "unrelated").mkdir()
    package_root = _fake_claude_code_package(
        tmp_path,
        "#!/bin/sh\n"
        'mkdir -p "$HOME/.claude-smart/venvs/claude-code-new/bin"\n'
        'ln -s "$HOME/.claude-smart/venvs/claude-code-new" "$PWD/.venv"\n',
    )

    result = _run_fake_claude_code_install(tmp_path, package_root, {})

    assert result.returncode == 0, result.stderr
    assert sorted(p.name for p in venvs.iterdir()) == [
        "claude-code-new",
        "claude-code-old",
        "unrelated",
    ]

    old_hook = subprocess.run(
        [str(cached / ".venv" / "bin" / "python")],
        capture_output=True,
        text=True,
        check=True,
    )
    assert old_hook.stdout == "old-runtime-ok\n"


def _prepare_smart_install_sync_fixture(
    tmp_path: Path, *, mode: str, plugin_root: Path | None = None
) -> tuple[Path, Path, dict[str, str]]:
    plugin_root = plugin_root or (tmp_path / "plugin")
    scripts = plugin_root / "scripts"
    fake_bin = tmp_path / "bin"
    scripts.mkdir(parents=True)
    fake_bin.mkdir()
    shutil.copy2(SMART_INSTALL, scripts / "smart-install.sh")
    shutil.copy2(LIB, scripts / "_lib.sh")
    shutil.copy2(
        REPO_ROOT / "plugin" / "scripts" / "ensure-plugin-root.sh",
        scripts / "ensure-plugin-root.sh",
    )
    (plugin_root / "pyproject.toml").write_text("[project]\nname='claude-smart'\n")
    shutil.copytree(
        REPO_ROOT / "plugin/src",
        plugin_root / "src",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    lock_contents = "stale\n" if mode == "stale" else "locked\n"
    (plugin_root / "uv.lock").write_text(lock_contents)
    _write_bootstrap_uv(fake_bin / "uv", mode=mode)

    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    return plugin_root, scripts / "smart-install.sh", env


def test_smart_install_refreshes_stale_lock_before_retrying_sync(
    tmp_path: Path,
) -> None:
    plugin_root, smart_install, env = _prepare_smart_install_sync_fixture(
        tmp_path, mode="stale"
    )
    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", str(smart_install)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "plugin/uv.lock is out of sync; refreshing local lockfile" in result.stderr
    assert not (tmp_path / ".claude-smart" / "install-failed").exists()
    assert (tmp_path / ".claude-smart" / "install-complete").exists()
    assert (plugin_root / "uv.lock").read_text() == "fresh\n"
    assert (tmp_path / "uv.log").read_text().splitlines()[:4] == [
        "uv sync --locked --python 3.12 --quiet",
        "uv lock --check --python 3.12",
        "uv lock --python 3.12",
        "uv sync --python 3.12 --quiet",
    ]


@pytest.mark.parametrize("prior_git", ["none", "moved", "broken", "working"])
def test_smart_install_locked_sync_success_does_not_refresh_lock(
    tmp_path: Path,
    prior_git: str,
) -> None:
    plugin_root, smart_install, env = _prepare_smart_install_sync_fixture(
        tmp_path, mode="fresh"
    )
    git = tmp_path / "bin/git"
    _write_executable(git, "#!/bin/sh\nexit 0\n")
    old_git = tmp_path / "old/git"
    if prior_git != "none":
        (plugin_root / "guide-git").write_text(json.dumps(str(old_git)))
    if prior_git in {"broken", "working"}:
        old_git.parent.mkdir()
        status = 127 if prior_git == "broken" else 0
        _write_executable(old_git, f"#!/bin/sh\nexit {status}\n")
    native_tools = tmp_path / "native-tools"
    native_tools.mkdir()
    _write_executable(native_tools / "codex", "#!/bin/sh\nexit 0\n")
    env["PATH"] = str(native_tools) + os.pathsep + env["PATH"]
    login_probe = _trace_login_shell(tmp_path, env)

    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", str(smart_install)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "plugin/uv.lock is out of sync" not in result.stderr
    assert not (tmp_path / ".claude-smart" / "install-failed").exists()
    assert (tmp_path / ".claude-smart" / "install-complete").exists()
    assert (plugin_root / "uv.lock").read_text() == "locked\n"
    assert Path(json.loads((plugin_root / "guide-git").read_text())) == (
        old_git if prior_git == "working" else git
    )
    stored_paths = (plugin_root / "guide-service-paths").read_bytes().split(b"\0")
    assert os.fsencode(native_tools) in stored_paths
    assert not login_probe.exists()
    assert (tmp_path / "uv.log").read_text().splitlines()[:1] == [
        "uv sync --locked --python 3.12 --quiet",
    ]


def test_smart_install_does_not_persist_retired_embedding_export(
    tmp_path: Path,
) -> None:
    _plugin_root, smart_install, env = _prepare_smart_install_sync_fixture(
        tmp_path,
        mode="fresh",
    )
    env["CLAUDE_SMART_USE_LOCAL_EMBEDDING"] = "0"

    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", str(smart_install)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    text = (tmp_path / ".claude-smart" / ".env").read_text()
    assert "CLAUDE_SMART_USE_LOCAL_CLI=" not in text
    assert "REFLEXIO_NATIVE_CLI_MODEL=" not in text
    assert "CLAUDE_SMART_USE_LOCAL_EMBEDDING" not in text


def test_smart_install_rerun_preserves_existing_host(tmp_path: Path) -> None:
    _plugin_root, smart_install, env = _prepare_smart_install_sync_fixture(
        tmp_path,
        mode="fresh",
    )
    command = ["/bin/bash", "--noprofile", "--norc", str(smart_install)]

    first = subprocess.run(
        command,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert first.returncode == 0, first.stderr

    runtime_env = tmp_path / ".claude-smart" / ".env"
    text = runtime_env.read_text()
    assert "CLAUDE_SMART_HOST=" not in text
    runtime_env.write_text(text + "CLAUDE_SMART_HOST=opencode\n")

    second = subprocess.run(
        command,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert second.returncode == 0, second.stderr
    env_lines = runtime_env.read_text().splitlines()
    assert [line for line in env_lines if line.startswith("CLAUDE_SMART_HOST=")] == [
        "CLAUDE_SMART_HOST=opencode"
    ]
    assert (tmp_path / "uv.log").read_text().count(
        "sync --locked --python 3.12 --quiet"
    ) == 1


def test_smart_install_fails_loudly_when_host_cache_has_no_vendor(
    tmp_path: Path,
) -> None:
    """A host plugin cache without a vendor bundle is a GitHub-marketplace install.

    The cache is only ever populated from the npm package, which always carries
    the vendored runtime, so its absence means the backend can never start.
    Setup must say so — and name the command that repairs it — instead of
    succeeding and leaving the failure to the first session start.
    """
    cache_root = (
        tmp_path
        / ".claude"
        / "plugins"
        / "cache"
        / "reflexioai"
        / "claude-smart"
        / "0.2.49"
    )
    _plugin_root, smart_install, env = _prepare_smart_install_sync_fixture(
        tmp_path, mode="fresh", plugin_root=cache_root
    )

    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", str(smart_install)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    marker = tmp_path / ".claude-smart" / "install-failed"
    assert result.returncode == 0
    assert marker.exists()
    marker_text = marker.read_text()
    assert "bundled Reflexio runtime is missing" in marker_text
    assert "npx claude-smart install" in marker_text


def test_smart_install_allows_source_checkout_without_vendor(tmp_path: Path) -> None:
    """A source checkout legitimately has no vendor bundle — it is generated at
    pack time. Setup must not treat local development as a broken install."""
    _plugin_root, smart_install, env = _prepare_smart_install_sync_fixture(
        tmp_path, mode="fresh"
    )

    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", str(smart_install)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert not (tmp_path / ".claude-smart" / "install-failed").exists()


def test_smart_install_non_lock_sync_failure_stays_strict(tmp_path: Path) -> None:
    plugin_root, smart_install, env = _prepare_smart_install_sync_fixture(
        tmp_path, mode="non_lock_failure"
    )

    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", str(smart_install)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    marker = tmp_path / ".claude-smart" / "install-failed"
    assert result.returncode == 0
    assert marker.exists()
    assert "uv sync failed" in marker.read_text()
    assert "plugin/uv.lock is out of sync" not in result.stderr
    assert (plugin_root / "uv.lock").read_text() == "locked\n"
    uv_lines = (tmp_path / "uv.log").read_text().splitlines()
    assert uv_lines[:2] == [
        "uv sync --locked --python 3.12 --quiet",
        "uv lock --check --python 3.12",
    ]
    assert "uv lock --python 3.12" not in uv_lines
    assert "uv sync --python 3.12 --quiet" not in uv_lines


@pytest.mark.parametrize(
    "copy_dirname",
    [
        # Windows cwd C:\Users\Alice\repo with ':' and '\' stripped by the host.
        # Capital 'U' — a `Cu*` glob would miss this.
        "CUsersAliceRepo",
        # A different drive/dir: D:\repos\proj -> Dreposproj. No `Cu`/`CUsers`
        # prefix at all; only structural (under ~/.reflexio) detection catches it.
        "Dreposproj",
        # Lowercased host mangling, to be casing-agnostic.
        "cusersbobwork",
    ],
)
def test_smart_install_redirects_reflexio_stray_copies_to_stable_root(
    tmp_path: Path,
    copy_dirname: str,
) -> None:
    """Regression: a host can expose CLAUDE_PLUGIN_ROOT as a cwd-derived copy
    physically under ~/.reflexio (e.g. ``CUsers...`` on Windows).
    Installing .venv/node_modules there duplicates the full runtime per
    project; smart-install must instead use the stable plugin root recorded in
    ~/.reflexio/plugin-root. Detection is structural (any plugin dir under
    ~/.reflexio), so it must hold regardless of the mangled name's prefix/case.
    """
    session_root = tmp_path / ".reflexio" / copy_dirname / "plugin"
    stable_root = (
        tmp_path
        / ".claude"
        / "plugins"
        / "cache"
        / "reflexioai"
        / "claude-smart"
        / "0.2.42"
    )
    fake_bin = tmp_path / "bin"
    for root in (session_root, stable_root):
        scripts = root / "scripts"
        scripts.mkdir(parents=True)
        shutil.copy2(SMART_INSTALL, scripts / "smart-install.sh")
        shutil.copy2(LIB, scripts / "_lib.sh")
        shutil.copy2(
            REPO_ROOT / "plugin" / "scripts" / "ensure-plugin-root.sh",
            scripts / "ensure-plugin-root.sh",
        )
        (root / "pyproject.toml").write_text("[project]\nname='claude-smart'\n")
        (root / "uv.lock").write_text("")

    (tmp_path / ".reflexio").mkdir(exist_ok=True)
    (tmp_path / ".reflexio" / "plugin-root").symlink_to(
        stable_root,
        target_is_directory=True,
    )
    fake_bin.mkdir()
    uv = fake_bin / "uv"
    uv.write_text(
        "#!/bin/sh\n"
        'printf "%s|%s\\n" "$PWD" "$*" >> "$HOME/uv.log"\n'
        'if [ "$1" = "sync" ]; then\n'
        '  mkdir -p "$PWD/.venv/bin"\n'
        '  printf "#!/bin/sh\\nexit 0\\n" > "$PWD/.venv/bin/python"\n'
        '  chmod +x "$PWD/.venv/bin/python"\n'
        "fi\n"
        "exit 0\n"
    )
    uv.chmod(uv.stat().st_mode | stat.S_IXUSR)

    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    result = subprocess.run(
        [
            "/bin/bash",
            "--noprofile",
            "--norc",
            str(session_root / "scripts" / "smart-install.sh"),
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert not (session_root / ".venv").exists()
    assert (stable_root / ".venv" / "bin" / "python").exists()
    uv_log = (tmp_path / "uv.log").read_text()
    assert f"{stable_root}|sync --locked --python 3.12 --quiet" in uv_log
    assert str(session_root) not in uv_log


def test_ensure_plugin_root_canonicalizes_symlink_target(tmp_path: Path) -> None:
    plugin_root = (
        tmp_path
        / ".codex"
        / "plugins"
        / "cache"
        / "reflexioai"
        / "claude-smart"
        / "0.2.43"
    )
    scripts = plugin_root / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(
        REPO_ROOT / "plugin" / "scripts" / "ensure-plugin-root.sh",
        scripts / "ensure-plugin-root.sh",
    )
    (plugin_root / "pyproject.toml").write_text("[project]\nname='claude-smart'\n")

    link = tmp_path / ".reflexio" / "plugin-root"
    link.parent.mkdir()
    link.symlink_to(plugin_root, target_is_directory=True)

    env = _isolated_env(tmp_path)
    result = subprocess.run(
        [
            "/bin/bash",
            "--noprofile",
            "--norc",
            str(link / "scripts" / "ensure-plugin-root.sh"),
            str(link),
            "--force",
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert os.readlink(link) == str(plugin_root)


def test_smart_install_repairs_reflexio_template_env_drift(tmp_path: Path) -> None:
    _root, script, env = _prepare_smart_install_sync_fixture(tmp_path, mode="fresh")
    env.update(
        CLAUDE_SMART_DEFER_SERVICES="1",
        CLAUDE_SMART_NODE_BASE_URL=(tmp_path / "offline-only").as_uri(),
    )
    command = ["/bin/bash", "--noprofile", "--norc", str(script)]
    first = subprocess.run(
        command, check=False, env=env, text=True, capture_output=True, timeout=30
    )
    assert first.returncode == 0, first.stderr
    assert (tmp_path / ".claude-smart/install-complete").exists()
    selected = tmp_path / ".claude-smart/.env"
    original = "# Reflexio template-style env without local defaults\nOPENAI_API_KEY=\nANTHROPIC_API_KEY=\n"
    selected.write_text(original)
    second = subprocess.run(
        command, check=False, env=env, text=True, capture_output=True, timeout=30
    )
    assert second.returncode == 0, second.stderr
    text = selected.read_text()
    assert text.startswith(original)
    assert "CLAUDE_SMART_USE_LOCAL_CLI=" not in text
    assert "REFLEXIO_NATIVE_CLI_MODEL=" not in text
    assert 'CLAUDE_SMART_READ_ONLY="0"\n' in text
    assert "CLAUDE_SMART_HOST=" not in text
    assert "REFLEXIO_ROW_LIMIT_INTERACTIONS=500\n" in text
    assert not (tmp_path / ".claude-smart/install-failed").exists()


def test_vendor_release_is_npm_only() -> None:
    makefile = (REPO_ROOT / "Makefile").read_text()
    developer = (REPO_ROOT / "DEVELOPER.md").read_text()

    assert "release-npm:" in makefile
    # claude-smart is npm-only: it has no PyPI wheel publish (uvx).
    assert "publish-pypi" not in makefile
    assert "check-pypi-compatible-reflexio" not in makefile
    # release-npm self-vendors the current (clean) reflexio submodule before publishing.
    assert "vendor-release:" in makefile
    assert "python3 scripts/vendor-reflexio.py --require-clean --write" in makefile
    assert "make release-npm VERSION=<new-claude-smart-version>" in developer


def test_backend_service_configures_shared_embedding_daemon() -> None:
    backend = (REPO_ROOT / "plugin" / "scripts" / "backend-service.sh").read_text()

    assert 'EMBEDDING_PORT="${EMBEDDING_PORT:-8072}"' in backend
    assert "REFLEXIO_EMBEDDING_PROVIDER:-local_service" not in backend
    assert "CLAUDE_SMART_USE_LOCAL_EMBEDDING" not in backend
    assert "export REFLEXIO_EMBEDDING_SERVICE_URL" not in backend


def test_backend_service_reports_local_embedding_degradation_without_cache_repair(
    tmp_path: Path,
) -> None:
    """claude-smart reports degraded vectors; Reflexio owns MiniLM cache repair."""
    backend = (REPO_ROOT / "plugin" / "scripts" / "backend-service.sh").read_text()

    assert "Embedding service did not become healthy" in backend
    assert "semantic retrieval remains unavailable" in backend
    assert "clear_minilm_cache" not in backend
    assert "clearing MiniLM cache" not in backend
    assert (
        "running on http://localhost:$PORT "
        "(bundled Reflexio at $VENDORED_REFLEXIO; embedding degraded on http://127.0.0.1:$EMBEDDING_PORT)"
    ) in backend

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_executable(
        bin_dir / "curl",
        "#!/bin/sh\n"
        'printf "%s\\n" "$*" >> "$HOME/curl.log"\n'
        'case " $* " in\n'
        '  *" http://127.0.0.1:8071/health "*)\n'
        "    exit 0\n"
        "    ;;\n"
        '  *" http://127.0.0.1:8072/health "*) exit 22 ;;\n'
        "esac\n"
        "exit 22\n",
    )
    _write_executable(
        bin_dir / "lsof",
        "#!/bin/sh\n"
        'case " $* " in\n'
        '  *" -t -i :8071 -sTCP:LISTEN "*|*" -tiTCP:8071 -sTCP:LISTEN "*) printf "12345\\n"; exit 0 ;;\n'
        '  *" -t -i :8072 -sTCP:LISTEN "*|*" -tiTCP:8072 -sTCP:LISTEN "*) exit 0 ;;\n'
        '  *" -a -p 12345 -d cwd -Fn "*) printf "n%s\\n" "$PWD"; exit 0 ;;\n'
        "esac\n"
        "exit 0\n",
    )
    _write_executable(
        bin_dir / "ps",
        "#!/bin/sh\n"
        'printf "python backend-python-runner.py --claude-smart-backend=1 --claude-smart-plugin-root=%s --claude-smart-version=0.2.49 --claude-smart-reflexio-vendor-root=%s -- services start\\n" "$PWD" "$CLAUDE_SMART_REFLEXIO_VENDOR_ROOT"\n',
    )
    _write_executable(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
    env = _isolated_env(tmp_path)
    env.update(
        {
            "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
            "CLAUDE_SMART_HOST": "codex",
            "CLAUDE_SMART_USE_LOCAL_EMBEDDING": "1",
        }
    )

    status = subprocess.run(
        [
            "bash",
            str(REPO_ROOT / "plugin" / "scripts" / "backend-service.sh"),
            "status",
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert status.returncode == 0, status.stderr
    assert status.stdout.strip() == (
        "running on http://localhost:8071 "
        f"(bundled Reflexio at {REPO_ROOT / 'plugin' / 'vendor' / 'reflexio'}; "
        "embedding degraded on http://127.0.0.1:8072)"
    )

    start = subprocess.run(
        ["bash", str(REPO_ROOT / "plugin" / "scripts" / "backend-service.sh"), "start"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=25,
    )
    assert start.returncode == 0, start.stderr
    assert start.stdout == ""
    backend_log = (tmp_path / ".claude-smart" / "backend.log").read_text()
    assert "Embedding service did not become healthy" in backend_log
    assert "semantic retrieval remains unavailable" in backend_log
    assert "clearing MiniLM cache" not in backend_log
    assert "restarting local services" not in backend_log


@pytest.mark.parametrize("same_root", [False, True])
@pytest.mark.parametrize("bind_host", [None, "", "0.0.0.0"])
def test_backend_service_restarts_stale_owned_listener_even_when_unhealthy(
    tmp_path: Path,
    same_root: bool,
    bind_host: str | None,
) -> None:
    if os.name == "nt":
        pytest.skip("process termination fixture is POSIX-only")
    port = 19000 + (abs(hash(tmp_path.name)) % 1000)
    plugin_root = _seed_backend_service_test_plugin(tmp_path, port=port)
    old_root = tmp_path / "old-plugin"
    old_vendor = old_root / "vendor" / "reflexio"
    (old_root / ".codex-plugin").mkdir(parents=True)
    old_vendor.mkdir(parents=True)
    (old_root / ".codex-plugin" / "plugin.json").write_text(
        json.dumps({"version": "0.0.1"})
    )
    if same_root:
        old_root = plugin_root
        old_vendor = plugin_root / "vendor" / "reflexio"
    (tmp_path / "stale-listener").write_text("1\n")
    stale = subprocess.Popen(["/bin/sleep", "60"])
    stale_runner = subprocess.Popen(["/bin/sleep", "60"])
    current = subprocess.Popen(["/bin/sleep", "60"])
    current_runner = subprocess.Popen(["/bin/sleep", "60"])
    try:
        _write_fake_plugin_python(
            plugin_root,
            "#!/bin/sh\n"
            'printf "python %s\\n" "$*" >> "$HOME/python.log"\n'
            'case "$1" in\n'
            "  *backend-python-runner.py)\n"
            '  printf "spawned backend\\n" >> "$HOME/python.log"\n'
            "  ;;\n"
            "esac\n"
            "exit 0\n",
        )
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        _write_executable(
            bin_dir / "curl",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *"http://127.0.0.1:$BACKEND_TEST_PORT/health"*)\n'
            '    if [ -f "$HOME/stale-listener" ]; then exit 22; fi\n'
            "    exit 0\n"
            "    ;;\n"
            '  *"http://127.0.0.1:$BACKEND_TEST_PORT"*)\n'
            '    if [ -f "$HOME/stale-listener" ]; then exit 0; fi\n'
            "    exit 22\n"
            "    ;;\n"
            "esac\n"
            "exit 22\n",
        )
        _write_executable(
            bin_dir / "lsof",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *" -t -i :$BACKEND_TEST_PORT -sTCP:LISTEN "*|*" -tiTCP:$BACKEND_TEST_PORT -sTCP:LISTEN "*)\n'
            '    if [ -f "$HOME/stale-listener" ]; then printf "%s\\n" "$STALE_PID"; else printf "%s\\n" "$CURRENT_PID"; fi\n'
            "    exit 0\n"
            "    ;;\n"
            '  *" -a -p $STALE_PID -d cwd -Fn "*) printf "n%s\\n" "$OLD_VENDOR"; exit 0 ;;\n'
            '  *" -a -p $CURRENT_PID -d cwd -Fn "*) printf "n%s\\n" "$PWD"; exit 0 ;;\n'
            '  *" -i:$BACKEND_TEST_PORT -sTCP:LISTEN -P -n "*)\n'
            '    if [ -f "$HOME/stale-listener" ]; then printf "python %s\\n" "$STALE_PID"; fi\n'
            "    exit 0\n"
            "    ;;\n"
            "esac\n"
            "exit 0\n",
        )
        _write_executable(
            bin_dir / "ps",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *" -o ppid= "*)\n'
            '    if [ "${2:-}" = "$STALE_PID" ]; then printf "%s\\n" "$STALE_RUNNER_PID";\n'
            '    elif [ "${2:-}" = "$CURRENT_PID" ]; then printf "%s\\n" "$CURRENT_RUNNER_PID";\n'
            '    else printf "0\\n"; fi\n'
            "    exit 0\n"
            "    ;;\n"
            "esac\n"
            'if [ "${3:-}" = "$STALE_PID" ]; then\n'
            '  printf "python -m reflexio.server --port %s\\n" "$BACKEND_TEST_PORT"\n'
            'elif [ "${3:-}" = "$STALE_RUNNER_PID" ]; then\n'
            '  printf "python backend-python-runner.py --claude-smart-backend=1 --claude-smart-plugin-root=%s --claude-smart-version=0.0.1 --claude-smart-reflexio-vendor-root=%s -- services start\\n" "$OLD_ROOT" "$OLD_VENDOR"\n'
            'elif [ "${3:-}" = "$CURRENT_PID" ]; then\n'
            '  printf "python -m reflexio.server --port %s\\n" "$BACKEND_TEST_PORT"\n'
            'elif [ "${3:-}" = "$CURRENT_RUNNER_PID" ]; then\n'
            '  printf "python backend-python-runner.py --claude-smart-backend=1 --claude-smart-plugin-root=%s --claude-smart-version=0.2.49 --claude-smart-reflexio-vendor-root=%s -- services start\\n" "$PWD" "$CLAUDE_SMART_REFLEXIO_VENDOR_ROOT"\n'
            "fi\n",
        )
        _write_executable(
            bin_dir / "uv",
            '#!/bin/sh\nprintf "uv %s\\n" "$*" >> "$HOME/uv.log"\nexit 0\n',
        )
        _write_executable(
            bin_dir / "sleep",
            '#!/bin/sh\nrm -f "$HOME/stale-listener"\nexit 0\n',
        )
        env = _backend_service_env(
            tmp_path,
            bin_dir,
            port,
            CURRENT_PID=str(current.pid),
            CURRENT_RUNNER_PID=str(current_runner.pid),
            OLD_ROOT=str(old_root),
            OLD_VENDOR=str(old_vendor),
            STALE_PID=str(stale.pid),
            STALE_RUNNER_PID=str(stale_runner.pid),
        )
        if bind_host is not None:
            env["CLAUDE_SMART_BACKEND_HOST"] = bind_host

        result = subprocess.run(
            ["bash", str(plugin_root / "scripts" / "backend-service.sh"), "start"],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )

        assert result.returncode == 0, result.stderr
        assert result.stdout == ""
        stale.wait(timeout=5)
        _wait_for_file_text(tmp_path / "python.log", "spawned backend")
        assert (
            f"--backend-host {bind_host or '127.0.0.1'}"
            in (tmp_path / "python.log").read_text()
        )
        recovery_reason = (
            "unhealthy owned listener" if same_root else "older than plugin"
        )
        assert (
            recovery_reason in (tmp_path / ".claude-smart" / "backend.log").read_text()
        )
    finally:
        if stale.poll() is None:
            stale.terminate()
            stale.wait(timeout=5)
        if stale_runner.poll() is None:
            stale_runner.terminate()
            stale_runner.wait(timeout=5)
        if current.poll() is None:
            current.terminate()
            current.wait(timeout=5)
        if current_runner.poll() is None:
            current_runner.terminate()
            current_runner.wait(timeout=5)


def test_backend_start_reaps_older_markerless_peer_from_other_root(
    tmp_path: Path,
) -> None:
    if os.name == "nt":
        pytest.skip("process termination fixture is POSIX-only")
    port = 22000 + (abs(hash(tmp_path.name)) % 1000)
    plugin_root = _seed_backend_service_test_plugin(tmp_path, port=port)
    old_root = (
        tmp_path
        / ".claude"
        / "plugins"
        / "cache"
        / "reflexioai"
        / "claude-smart"
        / "0.0.1"
    )
    old_vendor = old_root / "vendor" / "reflexio"
    (old_root / ".codex-plugin").mkdir(parents=True)
    old_vendor.mkdir(parents=True)
    (old_root / ".codex-plugin" / "plugin.json").write_text(
        json.dumps({"version": "0.0.1"})
    )
    (tmp_path / "legacy-listener").write_text("1\n")
    legacy = subprocess.Popen(["/bin/sleep", "60"])
    legacy_runner = subprocess.Popen(["/bin/sleep", "60"])
    current = subprocess.Popen(["/bin/sleep", "60"])
    current_runner = subprocess.Popen(["/bin/sleep", "60"])
    try:
        _write_fake_plugin_python(
            plugin_root,
            "#!/bin/sh\n"
            'printf "python %s\\n" "$*" >> "$HOME/python.log"\n'
            'if [ "$1" = "-P" ]; then shift; fi\n'
            'if [ "$1" = "-" ]; then exit 0; fi\n'
            'case "$1" in *backend-python-runner.py) printf "spawned backend\\n" >> "$HOME/python.log" ;; esac\n'
            "exit 0\n",
        )
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        _write_executable(
            bin_dir / "curl",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *"http://127.0.0.1:$BACKEND_TEST_PORT/health"*)\n'
            '    if [ -f "$HOME/legacy-listener" ]; then exit 22; fi\n'
            "    exit 0\n"
            "    ;;\n"
            '  *"http://127.0.0.1:$BACKEND_TEST_PORT"*)\n'
            '    if [ -f "$HOME/legacy-listener" ]; then exit 0; fi\n'
            "    exit 22\n"
            "    ;;\n"
            "esac\n"
            "exit 22\n",
        )
        _write_executable(
            bin_dir / "lsof",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *" -t -i :$BACKEND_TEST_PORT -sTCP:LISTEN "*|*" -tiTCP:$BACKEND_TEST_PORT -sTCP:LISTEN "*)\n'
            '    if [ -f "$HOME/legacy-listener" ]; then printf "%s\\n" "$LEGACY_PID"; else printf "%s\\n" "$CURRENT_PID"; fi\n'
            "    exit 0\n"
            "    ;;\n"
            '  *" -a -p $LEGACY_PID -d cwd -Fn "*) printf "n%s\\n" "$OLD_ROOT"; exit 0 ;;\n'
            '  *" -a -p $LEGACY_RUNNER_PID -d cwd -Fn "*) printf "n%s\\n" "$OLD_ROOT"; exit 0 ;;\n'
            '  *" -a -p $CURRENT_PID -d cwd -Fn "*) printf "n%s\\n" "$PWD"; exit 0 ;;\n'
            '  *" -a -p $CURRENT_RUNNER_PID -d cwd -Fn "*) printf "n%s\\n" "$PWD"; exit 0 ;;\n'
            '  *" -i:$BACKEND_TEST_PORT -sTCP:LISTEN -P -n "*) printf "python (pid %s)\\n" "$LEGACY_PID"; exit 0 ;;\n'
            "esac\n"
            "exit 0\n",
        )
        _write_executable(
            bin_dir / "ps",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *" -o ppid= "*)\n'
            '    if [ "${2:-}" = "$LEGACY_PID" ]; then printf "%s\\n" "$LEGACY_RUNNER_PID";\n'
            '    elif [ "${2:-}" = "$CURRENT_PID" ]; then printf "%s\\n" "$CURRENT_RUNNER_PID";\n'
            '    else printf "0\\n"; fi\n'
            "    exit 0\n"
            "    ;;\n"
            "esac\n"
            'if [ "${3:-}" = "$LEGACY_PID" ]; then\n'
            '  printf "python -m reflexio.server --port %s\\n" "$BACKEND_TEST_PORT"\n'
            'elif [ "${3:-}" = "$LEGACY_RUNNER_PID" ]; then\n'
            '  printf "bash backend-log-runner.sh backend.log -- env PYTHONIOENCODING=utf-8 PYTHONPATH=%s:/other/path python -m reflexio.cli services start --only backend --no-reload --workers 1\\n" "$OLD_VENDOR"\n'
            'elif [ "${3:-}" = "$CURRENT_PID" ]; then\n'
            '  printf "python -m reflexio.server --port %s\\n" "$BACKEND_TEST_PORT"\n'
            'elif [ "${3:-}" = "$CURRENT_RUNNER_PID" ]; then\n'
            '  printf "python backend-python-runner.py --claude-smart-backend=1 --claude-smart-plugin-root=%s --claude-smart-version=0.2.49 --claude-smart-reflexio-vendor-root=%s -- services start\\n" "$PWD" "$CLAUDE_SMART_REFLEXIO_VENDOR_ROOT"\n'
            "fi\n",
        )
        _write_executable(
            bin_dir / "uv",
            '#!/bin/sh\nprintf "uv %s\\n" "$*" >> "$HOME/uv.log"\nexit 0\n',
        )
        _write_executable(
            bin_dir / "sleep",
            '#!/bin/sh\nrm -f "$HOME/legacy-listener"\nexit 0\n',
        )
        env = _backend_service_env(
            tmp_path,
            bin_dir,
            port,
            CURRENT_PID=str(current.pid),
            CURRENT_RUNNER_PID=str(current_runner.pid),
            LEGACY_PID=str(legacy.pid),
            LEGACY_RUNNER_PID=str(legacy_runner.pid),
            OLD_ROOT=str(old_root),
            OLD_VENDOR=str(old_vendor),
        )

        result = subprocess.run(
            ["bash", str(plugin_root / "scripts" / "backend-service.sh"), "start"],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )

        assert result.returncode == 0, result.stderr
        assert result.stdout == ""
        legacy.wait(timeout=5)
        _wait_for_file_text(tmp_path / "python.log", "spawned backend")
        assert (
            "older than plugin"
            in (tmp_path / ".claude-smart" / "backend.log").read_text()
        )
    finally:
        if legacy.poll() is None:
            legacy.terminate()
            legacy.wait(timeout=5)
        if legacy_runner.poll() is None:
            legacy_runner.terminate()
            legacy_runner.wait(timeout=5)
        if current.poll() is None:
            current.terminate()
            current.wait(timeout=5)
        if current_runner.poll() is None:
            current_runner.terminate()
            current_runner.wait(timeout=5)


def test_backend_start_accepts_unknown_version_legacy_peer(
    tmp_path: Path,
) -> None:
    if os.name == "nt":
        pytest.skip("process termination fixture is POSIX-only")
    port = 22500 + (abs(hash(tmp_path.name)) % 1000)
    plugin_root = _seed_backend_service_test_plugin(tmp_path, port=port)
    peer_root = (
        tmp_path
        / ".claude"
        / "plugins"
        / "cache"
        / "reflexioai"
        / "claude-smart"
        / "missing-manifest"
    )
    peer_vendor = peer_root / "vendor" / "reflexio"
    peer_vendor.mkdir(parents=True)
    peer = subprocess.Popen(["/bin/sleep", "60"])
    peer_runner = subprocess.Popen(["/bin/sleep", "60"])
    try:
        _write_fake_plugin_python(
            plugin_root,
            "#!/bin/sh\n"
            'printf "python %s\\n" "$*" >> "$HOME/python.log"\n'
            'if [ "$1" = "-P" ]; then shift; fi\n'
            'if [ "$1" = "-" ]; then exit 0; fi\n'
            'case "$1" in *backend-python-runner.py) printf "spawned backend\\n" >> "$HOME/python.log" ;; esac\n'
            "exit 0\n",
        )
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        _write_executable(
            bin_dir / "curl",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *"http://127.0.0.1:$BACKEND_TEST_PORT/health"*) exit 0 ;;\n'
            '  *"http://127.0.0.1:$BACKEND_TEST_PORT"*) exit 0 ;;\n'
            "esac\n"
            "exit 22\n",
        )
        _write_executable(
            bin_dir / "lsof",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *" -t -i :$BACKEND_TEST_PORT -sTCP:LISTEN "*|*" -tiTCP:$BACKEND_TEST_PORT -sTCP:LISTEN "*) printf "%s\\n" "$PEER_PID"; exit 0 ;;\n'
            '  *" -a -p $PEER_PID -d cwd -Fn "*) printf "n%s\\n" "$PEER_ROOT"; exit 0 ;;\n'
            '  *" -a -p $PEER_RUNNER_PID -d cwd -Fn "*) printf "n%s\\n" "$PEER_ROOT"; exit 0 ;;\n'
            '  *" -i:$BACKEND_TEST_PORT -sTCP:LISTEN -P -n "*) printf "python (pid %s)\\n" "$PEER_PID"; exit 0 ;;\n'
            "esac\n"
            "exit 0\n",
        )
        _write_executable(
            bin_dir / "ps",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *" -o ppid= "*)\n'
            '    if [ "${2:-}" = "$PEER_PID" ]; then printf "%s\\n" "$PEER_RUNNER_PID"; else printf "0\\n"; fi\n'
            "    exit 0\n"
            "    ;;\n"
            "esac\n"
            'if [ "${3:-}" = "$PEER_PID" ]; then\n'
            '  printf "python -m reflexio.server --port %s\\n" "$BACKEND_TEST_PORT"\n'
            'elif [ "${3:-}" = "$PEER_RUNNER_PID" ]; then\n'
            '  printf "bash backend-log-runner.sh backend.log -- env PYTHONIOENCODING=utf-8 PYTHONPATH=%s:/other/path python -m reflexio.cli services start --only backend --no-reload --workers 1\\n" "$PEER_VENDOR"\n'
            "fi\n",
        )
        _write_executable(
            bin_dir / "uv",
            '#!/bin/sh\nprintf "uv %s\\n" "$*" >> "$HOME/uv.log"\nexit 0\n',
        )
        _write_executable(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
        env = _backend_service_env(
            tmp_path,
            bin_dir,
            port,
            PEER_PID=str(peer.pid),
            PEER_ROOT=str(peer_root),
            PEER_RUNNER_PID=str(peer_runner.pid),
            PEER_VENDOR=str(peer_vendor),
        )

        result = subprocess.run(
            ["bash", str(plugin_root / "scripts" / "backend-service.sh"), "start"],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )

        assert result.returncode == 0, result.stderr
        assert result.stdout == ""
        assert peer.poll() is None
        assert peer_runner.poll() is None
        python_log = tmp_path / "python.log"
        assert "spawned backend" not in (
            python_log.read_text() if python_log.exists() else ""
        )
    finally:
        if peer.poll() is None:
            peer.terminate()
            peer.wait(timeout=5)
        if peer_runner.poll() is None:
            peer_runner.terminate()
            peer_runner.wait(timeout=5)


@pytest.mark.parametrize("peer_version", ["current", "9.9.9", "0.2.50-beta"])
def test_backend_start_accepts_compatible_other_root_without_downgrade(
    tmp_path: Path, peer_version: str
) -> None:
    if os.name == "nt":
        pytest.skip("process termination fixture is POSIX-only")
    port = 22600 + (abs(hash(f"{tmp_path.name}-{peer_version}")) % 1000)
    plugin_root = _seed_backend_service_test_plugin(tmp_path, port=port)
    if peer_version == "current":
        peer_version = json.loads(
            (plugin_root / ".codex-plugin" / "plugin.json").read_text()
        )["version"]
    peer_root = tmp_path / "peer-plugin"
    peer_vendor = peer_root / "vendor" / "reflexio"
    (peer_root / ".codex-plugin").mkdir(parents=True)
    peer_vendor.mkdir(parents=True)
    (peer_root / ".codex-plugin" / "plugin.json").write_text(
        json.dumps({"version": peer_version})
    )
    peer = subprocess.Popen(["/bin/sleep", "60"])
    peer_runner = subprocess.Popen(["/bin/sleep", "60"])
    try:
        _write_fake_plugin_python(
            plugin_root,
            "#!/bin/sh\n"
            'printf "python %s\\n" "$*" >> "$HOME/python.log"\n'
            'if [ "$1" = "-P" ]; then shift; fi\n'
            'if [ "$1" = "-" ]; then exit 0; fi\n'
            'case "$1" in *backend-python-runner.py) printf "spawned backend\\n" >> "$HOME/python.log" ;; esac\n'
            "exit 0\n",
        )
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        _write_executable(
            bin_dir / "curl",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *"http://127.0.0.1:$BACKEND_TEST_PORT/health"*) exit 0 ;;\n'
            '  *"http://127.0.0.1:$BACKEND_TEST_PORT"*) exit 0 ;;\n'
            "esac\n"
            "exit 22\n",
        )
        _write_executable(
            bin_dir / "lsof",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *" -t -i :$BACKEND_TEST_PORT -sTCP:LISTEN "*|*" -tiTCP:$BACKEND_TEST_PORT -sTCP:LISTEN "*) printf "%s\\n" "$PEER_PID"; exit 0 ;;\n'
            '  *" -a -p $PEER_PID -d cwd -Fn "*) printf "n%s\\n" "$PEER_ROOT"; exit 0 ;;\n'
            '  *" -i:$BACKEND_TEST_PORT -sTCP:LISTEN -P -n "*) printf "python (pid %s)\\n" "$PEER_PID"; exit 0 ;;\n'
            "esac\n"
            "exit 0\n",
        )
        _write_executable(
            bin_dir / "ps",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *" -o ppid= "*)\n'
            '    if [ "${2:-}" = "$PEER_PID" ]; then printf "%s\\n" "$PEER_RUNNER_PID"; else printf "0\\n"; fi\n'
            "    exit 0\n"
            "    ;;\n"
            "esac\n"
            'if [ "${3:-}" = "$PEER_PID" ]; then\n'
            '  printf "python -m reflexio.server --port %s\\n" "$BACKEND_TEST_PORT"\n'
            'elif [ "${3:-}" = "$PEER_RUNNER_PID" ]; then\n'
            '  printf "python backend-python-runner.py --claude-smart-backend=1 --claude-smart-plugin-root=%s --claude-smart-version=%s --claude-smart-reflexio-vendor-root=%s -- services start\\n" "$PEER_ROOT" "$PEER_VERSION" "$PEER_VENDOR"\n'
            "fi\n",
        )
        _write_executable(
            bin_dir / "uv",
            '#!/bin/sh\nprintf "uv %s\\n" "$*" >> "$HOME/uv.log"\nexit 0\n',
        )
        _write_executable(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
        env = _backend_service_env(
            tmp_path,
            bin_dir,
            port,
            PEER_PID=str(peer.pid),
            PEER_ROOT=str(peer_root),
            PEER_RUNNER_PID=str(peer_runner.pid),
            PEER_VENDOR=str(peer_vendor),
            PEER_VERSION=peer_version,
        )

        result = subprocess.run(
            ["bash", str(plugin_root / "scripts" / "backend-service.sh"), "start"],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )

        assert result.returncode == 0, result.stderr
        assert result.stdout == ""
        assert peer.poll() is None
        python_log = tmp_path / "python.log"
        assert "spawned backend" not in (
            python_log.read_text() if python_log.exists() else ""
        )
    finally:
        if peer.poll() is None:
            peer.terminate()
            peer.wait(timeout=5)
        if peer_runner.poll() is None:
            peer_runner.terminate()
            peer_runner.wait(timeout=5)


def test_backend_stop_does_not_kill_newer_peer_from_shared_pid(
    tmp_path: Path,
) -> None:
    if os.name == "nt":
        pytest.skip("process termination fixture is POSIX-only")
    port = 23000 + (abs(hash(tmp_path.name)) % 1000)
    plugin_root = _seed_backend_service_test_plugin(tmp_path, port=port)
    newer_root = tmp_path / "newer-plugin"
    newer_vendor = newer_root / "vendor" / "reflexio"
    (newer_root / ".codex-plugin").mkdir(parents=True)
    newer_vendor.mkdir(parents=True)
    (newer_root / ".codex-plugin" / "plugin.json").write_text(
        json.dumps({"version": "9.9.9"})
    )
    peer = subprocess.Popen(["/bin/sleep", "60"])
    peer_runner = subprocess.Popen(["/bin/sleep", "60"])
    try:
        state_dir = tmp_path / ".claude-smart"
        state_dir.mkdir()
        (state_dir / "backend.pid").write_text(f"{peer_runner.pid}\n")
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        _write_executable(
            bin_dir / "curl",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *"http://127.0.0.1:$BACKEND_TEST_PORT/health"*) exit 0 ;;\n'
            '  *"http://127.0.0.1:$BACKEND_TEST_PORT"*) exit 0 ;;\n'
            "esac\n"
            "exit 22\n",
        )
        _write_executable(
            bin_dir / "lsof",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *" -t -i :$BACKEND_TEST_PORT -sTCP:LISTEN "*|*" -tiTCP:$BACKEND_TEST_PORT -sTCP:LISTEN "*) printf "%s\\n" "$PEER_PID"; exit 0 ;;\n'
            '  *" -a -p $PEER_PID -d cwd -Fn "*) printf "n%s\\n" "$NEWER_ROOT"; exit 0 ;;\n'
            "esac\n"
            "exit 0\n",
        )
        _write_executable(
            bin_dir / "ps",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *" -o ppid= "*)\n'
            '    if [ "${2:-}" = "$PEER_PID" ]; then printf "%s\\n" "$PEER_RUNNER_PID"; else printf "0\\n"; fi\n'
            "    exit 0\n"
            "    ;;\n"
            "esac\n"
            'if [ "${3:-}" = "$PEER_PID" ]; then\n'
            '  printf "python -m reflexio.server --port %s\\n" "$BACKEND_TEST_PORT"\n'
            'elif [ "${3:-}" = "$PEER_RUNNER_PID" ]; then\n'
            '  printf "python backend-python-runner.py --claude-smart-backend=1 --claude-smart-plugin-root=%s --claude-smart-version=9.9.9 --claude-smart-reflexio-vendor-root=%s -- services start\\n" "$NEWER_ROOT" "$NEWER_VENDOR"\n'
            "fi\n",
        )
        _write_executable(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
        env = _backend_service_env(
            tmp_path,
            bin_dir,
            port,
            NEWER_ROOT=str(newer_root),
            NEWER_VENDOR=str(newer_vendor),
            PEER_PID=str(peer.pid),
            PEER_RUNNER_PID=str(peer_runner.pid),
        )

        result = subprocess.run(
            ["bash", str(plugin_root / "scripts" / "backend-service.sh"), "stop"],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )

        assert result.returncode == 0, result.stderr
        assert result.stdout == ""
        assert peer.poll() is None
        assert peer_runner.poll() is None
        assert (state_dir / "backend.pid").exists()
        assert "shared pid" in (state_dir / "backend.log").read_text()
    finally:
        if peer.poll() is None:
            peer.terminate()
            peer.wait(timeout=5)
        if peer_runner.poll() is None:
            peer_runner.terminate()
            peer_runner.wait(timeout=5)


def test_backend_stop_reaps_legacy_same_root_shared_pid(
    tmp_path: Path,
) -> None:
    if os.name == "nt":
        pytest.skip("process termination fixture is POSIX-only")
    port = 23500 + (abs(hash(tmp_path.name)) % 1000)
    plugin_root = _seed_backend_service_test_plugin(tmp_path, port=port)
    legacy = subprocess.Popen(["/bin/sleep", "60"])
    try:
        state_dir = tmp_path / ".claude-smart"
        state_dir.mkdir()
        (state_dir / "backend.pid").write_text(f"{legacy.pid}\n")
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        _write_executable(
            bin_dir / "lsof",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *" -a -p $LEGACY_PID -d cwd -Fn "*) printf "n%s\\n" "$PWD"; exit 0 ;;\n'
            "esac\n"
            "exit 0\n",
        )
        _write_executable(
            bin_dir / "ps",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *" -o ppid= "*) printf "0\\n"; exit 0 ;;\n'
            "esac\n"
            'if [ "${3:-}" = "$LEGACY_PID" ]; then\n'
            '  printf "python -m reflexio.cli services start --only backend --no-reload --workers 1\\n"\n'
            "fi\n",
        )
        _write_executable(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
        env = _isolated_env(tmp_path)
        env.update(
            {
                "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
                "BACKEND_TEST_PORT": str(port),
                "CLAUDE_SMART_HOST": "codex",
                "CLAUDE_SMART_USE_LOCAL_EMBEDDING": "0",
                "LEGACY_PID": str(legacy.pid),
                "REFLEXIO_URL": "",
            }
        )

        result = subprocess.run(
            ["bash", str(plugin_root / "scripts" / "backend-service.sh"), "stop"],
            cwd=plugin_root,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )

        assert result.returncode == 0, result.stderr
        assert result.stdout == ""
        legacy.wait(timeout=5)
    finally:
        if legacy.poll() is None:
            legacy.terminate()
            legacy.wait(timeout=5)


def test_backend_start_waits_for_existing_service_lock_without_spawn(
    tmp_path: Path,
) -> None:
    port = 24000 + (abs(hash(tmp_path.name)) % 1000)
    plugin_root = _seed_backend_service_test_plugin(tmp_path, port=port)
    locker = subprocess.Popen(["/bin/sleep", "60"])
    try:
        state_dir = tmp_path / ".claude-smart"
        lock_dir = state_dir / "backend.start.lock"
        lock_dir.mkdir(parents=True)
        (lock_dir / "pid").write_text(f"{locker.pid}\n")
        _write_fake_plugin_python(
            plugin_root,
            '#!/bin/sh\nprintf "python %s\\n" "$*" >> "$HOME/python.log"\nexit 0\n',
        )
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        _write_executable(bin_dir / "curl", "#!/bin/sh\nexit 22\n")
        _write_executable(bin_dir / "lsof", "#!/bin/sh\nexit 0\n")
        _write_executable(
            bin_dir / "uv",
            '#!/bin/sh\nprintf "uv %s\\n" "$*" >> "$HOME/uv.log"\nexit 0\n',
        )
        _write_executable(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
        env = _backend_service_env(tmp_path, bin_dir, port)

        result = subprocess.run(
            ["bash", str(plugin_root / "scripts" / "backend-service.sh"), "start"],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )

        assert result.returncode == 0, result.stderr
        assert result.stdout == ""
        python_log = tmp_path / "python.log"
        assert "spawned backend" not in (
            python_log.read_text() if python_log.exists() else ""
        )
    finally:
        if locker.poll() is None:
            locker.terminate()
            locker.wait(timeout=5)


@pytest.mark.parametrize(
    "scenario", ["owned", "equivalent-port", "other-port", "legacy", "explicit-stop"]
)
def test_backend_respects_recorded_supervisor_lifetime(
    tmp_path: Path,
    scenario: str,
) -> None:
    if os.name == "nt":
        pytest.skip("process fixture is POSIX-only")
    port = 24500 + (abs(hash(tmp_path.name)) % 1000)
    plugin_root = _seed_backend_service_test_plugin(tmp_path, port=port)
    arguments = [
        "backend-python-runner.py",
        "--claude-smart-backend=1",
        "--embedded-backend",
    ]
    if scenario != "legacy":
        owner_port = port + 1 if scenario == "other-port" else port
        arguments.append(f"--embedded-owner-port={owner_port}")
    arguments.extend(
        [
            f"--claude-smart-plugin-root={plugin_root.resolve()}",
            "--claude-smart-version=0.2.49",
            f"--claude-smart-reflexio-vendor-root={plugin_root.resolve()}/vendor/reflexio",
            "--",
            "services",
            "start",
        ]
    )
    warming = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", *arguments],
        start_new_session=True,
    )
    try:
        state_dir = tmp_path / ".claude-smart"
        state_dir.mkdir()
        pidfile = state_dir / f"backend.{_backend_pid_key(plugin_root)}.pid"
        pidfile.write_text(f"{warming.pid}\n")
        old = time.time() - 90
        os.utime(pidfile, (old, old))
        _write_fake_plugin_python(
            plugin_root,
            '#!/bin/sh\nprintf "python %s\\n" "$*" >> "$HOME/python.log"\nexit 0\n',
        )
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        _write_executable(bin_dir / "curl", "#!/bin/sh\nexit 22\n")
        _write_executable(bin_dir / "lsof", "#!/bin/sh\nexit 0\n")
        _write_executable(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
        env = _backend_service_env(
            tmp_path,
            bin_dir,
            port,
            CLAUDE_SMART_BACKEND_START_GRACE_SECONDS="1",
        )

        if scenario == "equivalent-port":
            env["BACKEND_PORT"] = f"0{port}"

        command = "stop" if scenario == "explicit-stop" else "start"
        result = subprocess.run(
            ["bash", str(plugin_root / "scripts" / "backend-service.sh"), command],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )

        assert result.returncode == 0, result.stderr
        if scenario in {"owned", "equivalent-port"}:
            log = (state_dir / "backend.log").read_text()
            assert result.stdout == ""
            assert warming.poll() is None
            assert "embedded supervisor owns the backend" in log
        else:
            assert warming.wait(timeout=3) < 0
            if scenario != "explicit-stop":
                log = (state_dir / "backend.log").read_text()
                assert "has no supervisor for this port; restarting" in log
    finally:
        if warming.poll() is None:
            warming.terminate()
            warming.wait(timeout=5)


@pytest.mark.parametrize("previous_pid", [None, "", "999999"])
def test_service_lock_recovers_abandoned_record_without_waiting(
    tmp_path: Path, previous_pid: str | None
) -> None:
    state_dir = tmp_path / ".claude-smart"
    lock_dir = state_dir / "backend.start.lock"
    lock_dir.mkdir(parents=True)
    if previous_pid is not None:
        (lock_dir / "pid").write_text(previous_pid + "\n" if previous_pid else "")

    env = _isolated_env(tmp_path)
    result = subprocess.run(
        [
            "bash",
            "--noprofile",
            "--norc",
            "-c",
            (
                '. "$1/scripts/_lib.sh"; '
                'claude_smart_admit_service_start "$1" backend && '
                'claude_smart_service_lock backend "$1" && '
                'cat "$HOME/.claude-smart/backend.start.lock/pid"'
            ),
            "service-lock",
            str(LIB.parent.parent),
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
    )

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.strip().isdigit()
    assert result.stdout.strip() != previous_pid


def test_backend_service_does_not_kill_foreign_listener(tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("process termination fixture is POSIX-only")
    port = 20000 + (abs(hash(tmp_path.name)) % 1000)
    plugin_root = _seed_backend_service_test_plugin(tmp_path, port=port)
    foreign = subprocess.Popen(["/bin/sleep", "60"])
    try:
        _write_fake_plugin_python(
            plugin_root,
            "#!/bin/sh\n"
            'printf "python %s\\n" "$*" >> "$HOME/python.log"\n'
            'case "$1" in *backend-python-runner.py) printf "spawned backend\\n" >> "$HOME/python.log" ;; esac\n'
            "exit 0\n",
        )
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        _write_executable(
            bin_dir / "curl",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *"http://127.0.0.1:$BACKEND_TEST_PORT/health"*) exit 22 ;;\n'
            '  *"http://127.0.0.1:$BACKEND_TEST_PORT"*) exit 0 ;;\n'
            "esac\n"
            "exit 22\n",
        )
        _write_executable(
            bin_dir / "lsof",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *" -t -i :$BACKEND_TEST_PORT -sTCP:LISTEN "*|*" -tiTCP:$BACKEND_TEST_PORT -sTCP:LISTEN "*) printf "%s\\n" "$FOREIGN_PID"; exit 0 ;;\n'
            '  *" -a -p $FOREIGN_PID -d cwd -Fn "*) printf "n/tmp/foreign\\n"; exit 0 ;;\n'
            '  *" -i:$BACKEND_TEST_PORT -sTCP:LISTEN -P -n "*) printf "foreign (pid %s)\\n" "$FOREIGN_PID"; exit 0 ;;\n'
            "esac\n"
            "exit 0\n",
        )
        _write_executable(
            bin_dir / "ps",
            "#!/bin/sh\n"
            'if [ "${3:-}" = "$FOREIGN_PID" ]; then printf "python -m other-service\\n"; fi\n',
        )
        _write_executable(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
        env = _isolated_env(tmp_path)
        env.update(
            {
                "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
                "BACKEND_TEST_PORT": str(port),
                "CLAUDE_SMART_HOST": "codex",
                "CLAUDE_SMART_USE_LOCAL_EMBEDDING": "0",
                "FOREIGN_PID": str(foreign.pid),
                "REFLEXIO_URL": "",
            }
        )

        result = subprocess.run(
            ["bash", str(plugin_root / "scripts" / "backend-service.sh"), "start"],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )

        assert result.returncode == 0, result.stderr
        assert result.stdout == ""
        assert foreign.poll() is None
        python_log = tmp_path / "python.log"
        assert "spawned backend" not in (
            python_log.read_text() if python_log.exists() else ""
        )
        assert "port" in result.stderr
        assert "skipping start" in result.stderr
    finally:
        if foreign.poll() is None:
            foreign.terminate()
            foreign.wait(timeout=5)


def test_backend_service_preflight_rejects_non_bundled_reflexio(
    tmp_path: Path,
) -> None:
    port = 21000 + (abs(hash(tmp_path.name)) % 1000)
    plugin_root = _seed_backend_service_test_plugin(tmp_path, port=port)
    _write_fake_plugin_python(
        plugin_root,
        "#!/bin/sh\n"
        'printf "python %s\\n" "$*" >> "$HOME/python.log"\n'
        'if [ "$1" = "-P" ]; then shift; fi\n'
        'if [ "$1" = "-" ]; then\n'
        '  case "${2:-}" in\n'
        '    */vendor/reflexio) printf "outside bundled vendor\\n" >&2; exit 1 ;;\n'
        "    *) exit 0 ;;\n"
        "  esac\n"
        "fi\n"
        'case "$1" in *backend-python-runner.py) printf "spawned backend\\n" >> "$HOME/python.log" ;; esac\n'
        "exit 0\n",
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_executable(
        bin_dir / "curl",
        "#!/bin/sh\nexit 22\n",
    )
    _write_executable(bin_dir / "lsof", "#!/bin/sh\nexit 0\n")
    _write_executable(
        bin_dir / "uv",
        '#!/bin/sh\nprintf "uv %s\\n" "$*" >> "$HOME/uv.log"\nexit 0\n',
    )
    _write_executable(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
    env = _isolated_env(tmp_path)
    env.update(
        {
            "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
            "BACKEND_TEST_PORT": str(port),
            "CLAUDE_SMART_HOST": "codex",
            "CLAUDE_SMART_USE_LOCAL_EMBEDDING": "0",
            "REFLEXIO_URL": "",
        }
    )

    result = subprocess.run(
        ["bash", str(plugin_root / "scripts" / "backend-service.sh"), "start"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
    )

    assert result.returncode == 0, result.stderr
    assert "hookSpecificOutput" in result.stdout
    python_log = (tmp_path / "python.log").read_text()
    assert "spawned backend" not in python_log
    assert (
        "bundled Reflexio import preflight failed"
        in (tmp_path / ".claude-smart" / "backend.log").read_text()
    )


def test_backend_service_preflight_missing_vendor_preserves_services(
    tmp_path: Path,
) -> None:
    port = 22000 + (abs(hash(tmp_path.name)) % 1000)
    plugin_root = _seed_backend_service_test_plugin(tmp_path, port=port)
    shutil.rmtree(plugin_root / "vendor")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    env = _backend_service_env(tmp_path, bin_dir, port)

    result = subprocess.run(
        ["bash", str(plugin_root / "scripts" / "backend-service.sh"), "preflight"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
    )

    assert result.returncode == 1
    assert "bundled Reflexio package not found" in result.stderr
    assert "existing services were not changed" in result.stderr


@pytest.mark.parametrize("vendor_matches", [True, False])
def test_prepared_backend_only_setup_can_repair_the_vendored_package(
    tmp_path: Path, vendor_matches: bool
) -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    plugin = _seed_backend_service_test_plugin(tmp_path, port=port)
    (plugin / "guide-prepared-runtime").write_text("runtime-AbCd12")
    (plugin / "vendor/reflexio/pyproject.toml").write_text(
        '[project]\nversion = "0.0.0"\n'
    )
    _write_fake_plugin_python(
        plugin,
        "#!/bin/sh\n"
        'case "$*" in\n'
        f'  "-I "*vendor/reflexio/pyproject.toml) exit {int(not vendor_matches)} ;;\n'
        "  *vendor/reflexio/pyproject.toml) exit 1 ;;\n"
        '  *backend-python-runner.py*" --check-learning-model --embedded-backend") exit 0 ;;\n'
        '  *backend-python-runner.py*) touch "$HOME/backend-started" ;;\n'
        "esac\n"
        "exit 0\n",
    )
    path = _minimal_path(
        tmp_path,
        "awk",
        "bash",
        "cat",
        "cksum",
        "cut",
        "date",
        "dirname",
        "env",
        "grep",
        "head",
        "mkdir",
        "mktemp",
        "nohup",
        "readlink",
        "rm",
        "rmdir",
        "sed",
        "setsid",
        "tail",
        "touch",
        "tr",
        "uname",
        "wc",
    )
    bin_dir = Path(path)
    (bin_dir / "python3").symlink_to(sys.executable)
    for name in ("lsof", "sleep"):
        _write_executable(bin_dir / name, "#!/bin/sh\nexit 0\n")
    _write_executable(bin_dir / "curl", "#!/bin/sh\nexit 22\n")
    if not vendor_matches:
        _write_executable(
            bin_dir / "uv",
            '#!/bin/sh\ntouch "$HOME/uv-called"\nexit 0\n',
        )
    env = _backend_service_env(tmp_path, bin_dir, port, PATH=path, SHELL="")
    env["CLAUDE_SMART_BACKEND_AUTOSTART"] = "1"
    env["CLAUDE_SMART_BOOTSTRAPPING"] = "1"
    if vendor_matches:
        assert shutil.which("uv", path=env["PATH"]) is None

    result = subprocess.run(
        ["/bin/bash", str(plugin / "scripts/backend-service.sh"), "start"],
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )

    assert result.returncode == 0, result.stderr
    marker = tmp_path / "backend-started"
    if vendor_matches:
        for _ in range(40):
            if marker.exists():
                break
            time.sleep(0.025)
        assert marker.exists(), (tmp_path / ".claude-smart/backend.log").read_text()
    else:
        assert not marker.exists()
        assert not (tmp_path / "uv-called").exists()
        assert (
            "rerun npx claude-smart setup"
            in (tmp_path / ".claude-smart/backend.log").read_text()
        )
        hook_message = json.loads(result.stdout)["hookSpecificOutput"]
        assert "`npx claude-smart setup`" in hook_message["additionalContext"]
        preflight = subprocess.run(
            ["/bin/bash", str(plugin / "scripts/backend-service.sh"), "preflight"],
            env=env,
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert preflight.returncode == 1
        assert (
            "Run npx claude-smart setup to repair the bundled runtime."
            in preflight.stderr
        )


@pytest.mark.parametrize("command", ["preflight", "start"])
def test_backend_service_reports_retired_model_before_replacement(
    tmp_path: Path, command: str
) -> None:
    port = 22500 + (abs(hash(tmp_path.name)) % 500)
    plugin_root = _seed_backend_service_test_plugin(tmp_path, port=port)
    _write_fake_plugin_python(
        plugin_root,
        "#!/bin/sh\n"
        'if [ "${2:-}" = "--check-learning-model" ]; then\n'
        f'  exec "{sys.executable}" "$@"\n'
        "fi\n"
        'case "$1" in *backend-python-runner.py) touch "$HOME/started" ;; esac\n'
        "exit 0\n",
    )
    dotenv = tmp_path / ".claude-smart" / ".env"
    dotenv.parent.mkdir(exist_ok=True)
    original = "CLAUDE_SMART_CLI_MODEL=private-retired-model\n"
    dotenv.write_text(original)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("curl", "lsof", "uv"):
        status = 22 if name == "curl" else 0
        _write_executable(bin_dir / name, f"#!/bin/sh\nexit {status}\n")

    result = subprocess.run(
        ["bash", str(plugin_root / "scripts" / "backend-service.sh"), command],
        env=_backend_service_env(tmp_path, bin_dir, port),
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
    )

    report = result.stdout + result.stderr
    assert result.returncode == (1 if command == "preflight" else 0), report
    assert "CLAUDE_SMART_CLI_MODEL has been retired" in report
    assert "REFLEXIO_NATIVE_CLI_MODEL" in report
    assert "private-retired-model" not in report
    assert not (tmp_path / "started").exists()
    assert dotenv.read_text() == original


def test_backend_start_missing_vendor_does_not_stop_or_spawn(
    tmp_path: Path,
) -> None:
    """A broken bundle reports failure without stopping or spawning anything.

    Read-only inspection of the port (lsof) is expected and harmless — the
    guarantee is that nothing is torn down and no backend is spawned.
    """
    port = 23000 + (abs(hash(tmp_path.name)) % 1000)
    plugin_root = _seed_backend_service_test_plugin(tmp_path, port=port)
    shutil.rmtree(plugin_root / "vendor")
    _write_fake_plugin_python(
        plugin_root,
        "#!/bin/sh\n"
        'printf "python %s\\n" "$*" >> "$HOME/python.log"\n'
        f'if [ "$1" = "-" ]; then exec "{sys.executable}" "$@"; fi\n'
        'case "$1" in *backend-python-runner.py) printf "spawned backend\\n" >> "$HOME/python.log" ;; esac\n'
        "exit 0\n",
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_executable(bin_dir / "uv", "#!/bin/sh\nexit 0\n")
    env = _backend_service_env(tmp_path, bin_dir, port)

    result = subprocess.run(
        ["bash", str(plugin_root / "scripts" / "backend-service.sh"), "start"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
    )

    assert result.returncode == 0, result.stderr
    assert "hookSpecificOutput" in result.stdout
    assert "bundled Reflexio import preflight failed" in result.stdout
    # The remedy must be the one that can actually repair a missing bundle;
    # /claude-smart:restart cannot, since it preflights the same bundle.
    assert "npx claude-smart update" in result.stdout
    message = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "npx claude-smart update --host codex" in message
    assert "run `/reload-plugins` in Claude Code" in message
    assert "start a new Codex session" in message
    assert "restart OpenCode" in message
    assert "restart Claude Code" not in message
    python_log = tmp_path / "python.log"
    assert "spawned backend" not in (
        python_log.read_text() if python_log.exists() else ""
    )
    backend_log = (tmp_path / ".claude-smart" / "backend.log").read_text()
    assert "existing services were not changed" in backend_log
    assert "restarting" not in backend_log


def test_backend_start_missing_vendor_still_accepts_healthy_other_root(
    tmp_path: Path,
) -> None:
    """A broken bundle must not report "backend is not running" over a live one.

    Another plugin root can be serving a healthy, compatible backend on the
    port. Preflighting *this* root's bundle before that acceptance check would
    tell the user their backend is down while it is happily serving.
    """
    if os.name == "nt":
        pytest.skip("process termination fixture is POSIX-only")
    port = 23600 + (abs(hash(tmp_path.name)) % 1000)
    plugin_root = _seed_backend_service_test_plugin(tmp_path, port=port)
    peer_version = json.loads(
        (plugin_root / ".codex-plugin" / "plugin.json").read_text()
    )["version"]
    # This root's bundle is unusable — the exact GitHub-marketplace failure.
    shutil.rmtree(plugin_root / "vendor")

    peer_root = tmp_path / "peer-plugin"
    peer_vendor = peer_root / "vendor" / "reflexio"
    (peer_root / ".codex-plugin").mkdir(parents=True)
    peer_vendor.mkdir(parents=True)
    (peer_root / ".codex-plugin" / "plugin.json").write_text(
        json.dumps({"version": peer_version})
    )
    peer = subprocess.Popen(["/bin/sleep", "60"])
    peer_runner = subprocess.Popen(["/bin/sleep", "60"])
    try:
        _write_fake_plugin_python(
            plugin_root,
            "#!/bin/sh\n"
            'printf "python %s\\n" "$*" >> "$HOME/python.log"\n'
            'if [ "$1" = "-P" ]; then shift; fi\n'
            'if [ "$1" = "-" ]; then exit 0; fi\n'
            'case "$1" in *backend-python-runner.py) printf "spawned backend\\n" >> "$HOME/python.log" ;; esac\n'
            "exit 0\n",
        )
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        _write_executable(
            bin_dir / "curl",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *"http://127.0.0.1:$BACKEND_TEST_PORT/health"*) exit 0 ;;\n'
            '  *"http://127.0.0.1:$BACKEND_TEST_PORT"*) exit 0 ;;\n'
            "esac\n"
            "exit 22\n",
        )
        _write_executable(
            bin_dir / "lsof",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *" -t -i :$BACKEND_TEST_PORT -sTCP:LISTEN "*|*" -tiTCP:$BACKEND_TEST_PORT -sTCP:LISTEN "*) printf "%s\\n" "$PEER_PID"; exit 0 ;;\n'
            '  *" -a -p $PEER_PID -d cwd -Fn "*) printf "n%s\\n" "$PEER_ROOT"; exit 0 ;;\n'
            '  *" -i:$BACKEND_TEST_PORT -sTCP:LISTEN -P -n "*) printf "python (pid %s)\\n" "$PEER_PID"; exit 0 ;;\n'
            "esac\n"
            "exit 0\n",
        )
        _write_executable(
            bin_dir / "ps",
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *" -o ppid= "*)\n'
            '    if [ "${2:-}" = "$PEER_PID" ]; then printf "%s\\n" "$PEER_RUNNER_PID"; else printf "0\\n"; fi\n'
            "    exit 0\n"
            "    ;;\n"
            "esac\n"
            'if [ "${3:-}" = "$PEER_PID" ]; then\n'
            '  printf "python -m reflexio.server --port %s\\n" "$BACKEND_TEST_PORT"\n'
            'elif [ "${3:-}" = "$PEER_RUNNER_PID" ]; then\n'
            '  printf "python backend-python-runner.py --claude-smart-backend=1 --claude-smart-plugin-root=%s --claude-smart-version=%s --claude-smart-reflexio-vendor-root=%s -- services start\\n" "$PEER_ROOT" "$PEER_VERSION" "$PEER_VENDOR"\n'
            "fi\n",
        )
        _write_executable(bin_dir / "uv", "#!/bin/sh\nexit 0\n")
        _write_executable(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
        env = _backend_service_env(
            tmp_path,
            bin_dir,
            port,
            PEER_PID=str(peer.pid),
            PEER_ROOT=str(peer_root),
            PEER_RUNNER_PID=str(peer_runner.pid),
            PEER_VENDOR=str(peer_vendor),
            PEER_VERSION=peer_version,
        )

        result = subprocess.run(
            ["bash", str(plugin_root / "scripts" / "backend-service.sh"), "start"],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )

        assert result.returncode == 0, result.stderr
        # Plain continue: no "backend is not running" panel over a live backend.
        assert result.stdout == ""
        assert "preflight failed" not in result.stdout
        assert peer.poll() is None
        python_log = tmp_path / "python.log"
        assert "spawned backend" not in (
            python_log.read_text() if python_log.exists() else ""
        )
    finally:
        if peer.poll() is None:
            peer.terminate()
            peer.wait(timeout=5)
        if peer_runner.poll() is None:
            peer_runner.terminate()
            peer_runner.wait(timeout=5)


def test_backend_service_full_stop_reaps_embedding_port() -> None:
    """full_stop must sweep both the backend port and the embedding port."""
    backend = (REPO_ROOT / "plugin" / "scripts" / "backend-service.sh").read_text()

    full_stop_match = re.search(r"(?ms)^full_stop\(\) \{\n(?P<body>.*?)^\}", backend)
    assert full_stop_match, "backend-service.sh full_stop function not found"
    full_stop = full_stop_match.group("body")
    assert "kill_recorded_backend" in full_stop
    assert "stop_backend_listener_if_owned" in full_stop
    assert "stop_stale_embedding_listener_if_owned" in full_stop


def test_backend_service_surfaces_port_holder_on_skip() -> None:
    """When start skips because the port is held, the holder must be reported.

    Silently skipping makes ``/claude-smart:restart`` look successful even
    though the backend never came up — users need to see which process is
    squatting the port so they can free it.
    """
    backend = (REPO_ROOT / "plugin" / "scripts" / "backend-service.sh").read_text()

    assert "port_holder()" in backend
    assert 'holder="$(port_holder "$PORT"' in backend
    assert "Free port $PORT" in backend


def test_codex_hook_recovers_missing_dependencies_without_cli_command() -> None:
    script = CODEX_HOOK.read_text()

    assert "function startInstallerDetached(root, reason)" in script
    assert 'startInstallerDetached(root, "hook: prepared Python missing")' in script
    assert "function runServiceScript(root, scriptName, action, logName)" in script
    assert 'path.join(root, "scripts", scriptName)' in script
    assert "[script, action]" in script
    assert (
        'runServiceScript(root, "backend-service.sh", "start", "backend.log")' in script
    )
    assert (
        'runServiceScript(root, "dashboard-service.sh", "start", "dashboard.log")'
        in script
    )
    assert "SERVICE_SCRIPT_TIMEOUT_MS" in script
    assert "parsePort(process.env.BACKEND_PORT, 8071)" in script
    assert "parsePort(process.env.EMBEDDING_PORT, 8072)" in script
    assert "port 8071 occupied; trying 8072" not in script


def test_smart_install_waits_on_existing_lock() -> None:
    script = SMART_INSTALL.read_text()

    assert "flock -n" not in script
    assert "flock 9" in script
    assert 'INSTALL_REAP_LOCK="$MARKER_DIR/install.lock.reap"' in script
    assert 'mkdir "$INSTALL_REAP_LOCK"' in script
    assert "set -C" in script
    assert 'remove_stale_install_lock "$lock_pid"' in script
    assert '[ "$(cat "$INSTALL_LOCK" 2>/dev/null || true)" = "$$" ]' in script
    assert 'kill -0 "$lock_pid"' in script


def test_smart_install_waits_on_portable_lock_without_flock(tmp_path: Path) -> None:
    bin_dir = Path(
        _minimal_path(tmp_path, "dirname", "mkdir", "rm", "cat", "sleep", "sed", "awk")
    )
    for name, output in {"node": "v22.99.0", "npm": "10.9.0"}.items():
        executable = bin_dir / name
        executable.write_text(f"#!/bin/sh\nprintf '%s\\n' '{output}'\n")
        executable.chmod(executable.stat().st_mode | stat.S_IXUSR)

    env = _isolated_env(tmp_path)
    env["CLAUDE_SMART_INSTALL_PRIVATE_NODE_ONLY"] = "1"
    env["PATH"] = str(bin_dir)
    env["SHELL"] = ""

    state_dir = tmp_path / ".claude-smart"
    state_dir.mkdir()
    lock = state_dir / "install.lock"
    locker = subprocess.Popen(
        ["/bin/sh", "-c", f'printf "%s\\n" "$$" > "{lock}"; sleep 1; rm -f "{lock}"'],
        env=env,
    )
    try:
        deadline = time.monotonic() + 5
        while not lock.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert lock.exists()

        started = time.monotonic()
        result = subprocess.run(
            ["/bin/bash", "--noprofile", "--norc", str(SMART_INSTALL)],
            env=env,
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )
        elapsed = time.monotonic() - started
    finally:
        locker.wait(timeout=5)

    assert result.returncode == 0, result.stderr
    assert elapsed >= 0.8
    assert not lock.exists()


def test_smart_install_reaps_stale_portable_lock_without_flock(tmp_path: Path) -> None:
    bin_dir = Path(
        _minimal_path(
            tmp_path, "dirname", "mkdir", "rm", "rmdir", "cat", "sleep", "sed", "awk"
        )
    )
    for name, output in {"node": "v22.99.0", "npm": "10.9.0"}.items():
        executable = bin_dir / name
        executable.write_text(f"#!/bin/sh\nprintf '%s\\n' '{output}'\n")
        executable.chmod(executable.stat().st_mode | stat.S_IXUSR)

    env = _isolated_env(tmp_path)
    env["CLAUDE_SMART_INSTALL_PRIVATE_NODE_ONLY"] = "1"
    env["PATH"] = str(bin_dir)
    env["SHELL"] = ""

    state_dir = tmp_path / ".claude-smart"
    state_dir.mkdir()
    lock = state_dir / "install.lock"
    lock.write_text("999999999\n")

    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", str(SMART_INSTALL)],
        env=env,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert not lock.exists()
    assert not (state_dir / "install.lock.reap").exists()


def test_claude_code_install_hook_matches_session_start_modes() -> None:
    hooks = json.loads((REPO_ROOT / "plugin" / "hooks" / "hooks.json").read_text())
    setup_block = hooks["hooks"]["Setup"][0]
    runtime_block = hooks["hooks"]["SessionStart"][0]

    assert "smart-install.sh" in setup_block["hooks"][0]["command"]
    assert runtime_block["matcher"] == "startup|clear|compact|resume"
    assert all(
        "smart-install.sh" not in hook["command"] for hook in runtime_block["hooks"]
    )
    session_start_hook = runtime_block["hooks"][1]
    assert "hook_entry.sh" in session_start_hook["command"]
    assert session_start_hook["timeout"] == 300
    backend_hook = runtime_block["hooks"][2]
    dashboard_hook = runtime_block["hooks"][3]
    assert "backend-service.sh" in backend_hook["command"]
    assert backend_hook["timeout"] == 300
    assert "dashboard-service.sh" in dashboard_hook["command"]
    assert dashboard_hook["timeout"] == 300


def test_codex_session_start_hook_has_install_recovery_budget() -> None:
    hooks = json.loads(
        (REPO_ROOT / "plugin" / "hooks" / "codex-hooks.json").read_text()
    )
    session_hooks = hooks["hooks"]["SessionStart"][0]["hooks"]
    hook_entry = next(
        hook for hook in session_hooks if "hook_entry.sh" in hook["command"]
    )
    backend_hook = next(
        hook for hook in session_hooks if "backend-service.sh" in hook["command"]
    )
    dashboard_hook = next(
        hook for hook in session_hooks if "dashboard-service.sh" in hook["command"]
    )

    assert hook_entry["timeout"] == 300
    assert backend_hook["timeout"] == 300
    assert dashboard_hook["timeout"] == 300


@pytest.mark.parametrize("guided", [False, True])
@pytest.mark.parametrize("runtime_state", ["healthy-no-uv", "broken", "broken-no-uv"])
def test_hook_entry_self_heal_keeps_identity_in_the_dispatcher(
    tmp_path: Path, runtime_state: str, guided: bool
) -> None:
    scripts = tmp_path / "plugin" / "scripts"
    scripts.mkdir(parents=True)
    if guided:
        (scripts.parent / "guide-prepared-runtime").write_text("runtime-AbCd12")
    shutil.copy2(LIB, scripts / "_lib.sh")
    shutil.copy2(HOOK_ENTRY, scripts / "hook_entry.sh")
    _write_executable(
        scripts / "smart-install.sh",
        "#!/bin/bash\n"
        'printf "%s:%s\\n" "$CLAUDE_SMART_HOST" "$CLAUDE_SMART_BOOTSTRAPPING" > "$HOME/repair.tmp"\n'
        'mv "$HOME/repair.tmp" "$HOME/repair-result"\n',
    )
    for service in ("backend", "dashboard"):
        _write_executable(
            scripts / f"{service}-service.sh",
            '#!/bin/bash\ntouch "$HOME/service-start"\n',
        )
    tools = tmp_path / "tools"
    tools.mkdir()
    for tool in (
        "bash",
        "date",
        "dirname",
        "env",
        "mkdir",
        "mv",
        "nohup",
        "touch",
        "uname",
    ):
        target = shutil.which(tool)
        assert target is not None
        (tools / tool).symlink_to(target)
    python = scripts.parent / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    if runtime_state == "broken":
        _write_executable(tools / "uv", "#!/bin/bash\nexit 22\n")
    ready = runtime_state == "healthy-no-uv"
    if not ready:
        _write_executable(python, "#!/bin/bash\nexit 1\n")
    else:
        _write_executable(
            python,
            "#!/bin/bash\n"
            'if [ "$1" = -P ]; then exit 0; fi\n'
            "printf '{\"continue\":true}\\n'\n"
            'printf "dispatched\\n" > "$HOME/dispatched"\n',
        )

    env = {
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "PATH": str(tools),
        "CLAUDE_SMART_HOST": "opencode",
    }
    result = subprocess.run(
        [str(tools / "bash"), str(scripts / "hook_entry.sh"), "codex", "stop"],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    assert json.loads(result.stdout) == {"continue": True}
    record = tmp_path / "repair-result"
    if guided or ready:
        assert (tmp_path / "dispatched").exists() == ready
        assert not (tmp_path / ".claude-smart" / "install.log").exists()
        assert not record.exists()
        return
    deadline = time.monotonic() + 5
    while not record.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert record.read_text() == "opencode:1\n"
    assert not (tmp_path / "service-start").exists()


def test_prepared_runtime_refuses_direct_dependency_install(tmp_path: Path) -> None:
    root = tmp_path / "plugin"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(LIB, scripts / "_lib.sh")
    shutil.copy2(SMART_INSTALL, scripts / "smart-install.sh")
    (root / "guide-prepared-runtime").write_text("runtime-AbCd12")
    env = {"HOME": str(tmp_path), "PATH": os.defpath}
    login_probe = _trace_login_shell(tmp_path, env)
    result = subprocess.run(
        ["bash", str(scripts / "smart-install.sh")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 1
    assert "Rerun npx claude-smart setup" in result.stderr
    assert not (tmp_path / ".claude-smart").exists()
    assert not login_probe.exists()


def _trace_login_shell(tmp_path: Path, env: dict[str, str]) -> Path:
    login_shell = tmp_path / "login-shell"
    _write_executable(
        login_shell,
        '#!/bin/sh\nprintf called > "$HOME/login-probed"\nprintf %s "$PATH"\n',
    )
    env["SHELL"] = str(login_shell)
    return tmp_path / "login-probed"


def test_services_reuse_setup_tools_without_overriding_host_path(
    tmp_path: Path,
) -> None:
    root = tmp_path / "plugin"
    primary = tmp_path / "host-tools"
    fallback = tmp_path / "setup utilities"
    for directory in (root, primary, fallback):
        directory.mkdir()
    for directory, name in ((primary, "ps"), (fallback, "ps"), (fallback, "lsof")):
        _write_executable(directory / name, "#!/bin/sh\nexit 0\n")
    (root / "guide-service-paths").write_bytes(
        b"\0".join(
            os.fsencode(directory) for directory in (primary, fallback, fallback)
        )
        + b"\0"
    )
    env = _isolated_env(tmp_path)
    env["PATH"] = str(primary)
    login_probe = _trace_login_shell(tmp_path, env)
    result = subprocess.run(
        [
            "/bin/bash",
            "-c",
            '. "$1"; claude_smart_append_service_paths "$2"; command -v ps; command -v lsof; printf "%s\\n" "$PATH"',
            "bash",
            str(LIB),
            str(root),
        ],
        env=env,
        text=True,
        capture_output=True,
        check=True,
        timeout=5,
    )
    assert result.stdout.splitlines() == [
        str(primary / "ps"),
        str(fallback / "lsof"),
        f"{primary}:{fallback}",
    ]
    assert not login_probe.exists()


@pytest.mark.parametrize("entrypoint", [HOOK_ENTRY, CLI_SH])
@pytest.mark.parametrize("prepared", [False, True])
def test_runtime_commands_never_start_a_login_shell(
    tmp_path: Path, entrypoint: Path, prepared: bool
) -> None:
    root = tmp_path / "plugin"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(LIB, scripts / "_lib.sh")
    script = scripts / entrypoint.name
    shutil.copy2(entrypoint, script)
    if prepared:
        (root / "guide-prepared-runtime").write_text("runtime-AbCd12")
        (root / "guide-git").write_text(json.dumps(shutil.which("git")))
    _write_fake_plugin_python(
        root, '#!/bin/sh\n[ "$1" = -P ] || printf \'{"continue":true}\\n\'\n'
    )
    env = _isolated_env(tmp_path)
    login_probe = _trace_login_shell(tmp_path, env)
    arguments = ["codex", "stop"] if entrypoint == HOOK_ENTRY else ["status"]

    result = subprocess.run(
        ["/bin/bash", str(script), *arguments],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )

    assert json.loads(result.stdout) == {"continue": True}
    assert not login_probe.exists()


def test_install_complete_requires_importable_hook_package() -> None:
    script = SMART_INSTALL.read_text()

    assert (
        'claude_smart_python_imports "$PLUGIN_ROOT" claude_smart.hook || return 1'
        in script
    )
    assert (
        'if ! claude_smart_python_imports "$PLUGIN_ROOT" claude_smart.hook; then'
        in script
    )


def test_hook_entry_skips_cleanly_when_cached_package_missing(tmp_path: Path) -> None:
    plugin_root = tmp_path / "plugin"
    scripts = plugin_root / "scripts"
    venv_bin = plugin_root / ".venv" / "bin"
    bin_dir = tmp_path / "bin"
    scripts.mkdir(parents=True)
    venv_bin.mkdir(parents=True)
    bin_dir.mkdir()
    shutil.copy2(LIB, scripts / "_lib.sh")
    shutil.copy2(HOOK_ENTRY, scripts / "hook_entry.sh")
    (scripts / "smart-install.sh").write_text(
        "#!/bin/sh\n"
        "printf 'installer should not run while bootstrapping\\n' >> \"$HOME/install.log\"\n"
    )
    (venv_bin / "python").write_text("#!/bin/sh\nexit 1\n")
    (bin_dir / "uv").write_text(
        "#!/bin/sh\n"
        "printf 'uv should not execute broken hook package\\n' >&2\n"
        "exit 17\n"
    )
    for executable in [
        scripts / "hook_entry.sh",
        scripts / "smart-install.sh",
        venv_bin / "python",
        bin_dir / "uv",
    ]:
        executable.chmod(executable.stat().st_mode | stat.S_IXUSR)

    env = _isolated_env(tmp_path)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
    env["CLAUDE_SMART_BOOTSTRAPPING"] = "1"
    result = subprocess.run(
        [str(scripts / "hook_entry.sh"), "claude-code", "stop"],
        env=env,
        text=True,
        input=json.dumps({"session_id": "s1"}),
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"continue": True, "suppressOutput": True}
    assert not (tmp_path / "install.log").exists()
    assert "uv should not execute" not in result.stderr


def test_hook_entry_failure_marker_uses_resolved_python_on_windows(
    tmp_path: Path,
) -> None:
    plugin_root = tmp_path / "plugin"
    scripts = plugin_root / "scripts"
    bin_dir = tmp_path / "bin"
    scripts.mkdir(parents=True)
    bin_dir.mkdir()
    shutil.copy2(LIB, scripts / "_lib.sh")
    shutil.copy2(HOOK_ENTRY, scripts / "hook_entry.sh")
    (plugin_root / "pyproject.toml").write_text("[project]\nname='claude-smart'\n")
    (plugin_root / "uv.lock").write_text("")
    (bin_dir / "uname").write_text("#!/bin/sh\nprintf 'MINGW64_NT-10.0\\n'\n")
    (bin_dir / "python3").write_text(
        "#!/bin/sh\n"
        "printf 'python3 stub should not be used\\n' >&2\n"
        'touch "$HOME/python3-called"\n'
        "exit 99\n"
    )
    (bin_dir / "python").write_text(
        "#!/bin/sh\n"
        "cat >/dev/null\n"
        "printf '%s\\n' "
        '\'{"hookSpecificOutput":{"hookEventName":"SessionStart",'
        '"additionalContext":"> **claude-smart is not installed correctly:** '
        "cached env is broken\"}}}'\n"
    )
    for executable in [
        scripts / "hook_entry.sh",
        bin_dir / "uname",
        bin_dir / "python",
        bin_dir / "python3",
    ]:
        executable.chmod(executable.stat().st_mode | stat.S_IXUSR)

    # Fingerprinting invokes `uv python find`; the real uv can probe the
    # python3 stub independently of the Windows interpreter resolver under test.
    _write_executable(bin_dir / "uv", "#!/bin/sh\nprintf '/fixture/python-3.12\\n'\n")
    env = _isolated_env(tmp_path)
    # Keep the simulated Windows uname/python ahead of this Mac's login PATH.
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
    fingerprint = subprocess.run(
        [
            "/bin/bash",
            "--noprofile",
            "--norc",
            "-c",
            (
                f'. "{scripts / "_lib.sh"}"; '
                f'claude_smart_install_fingerprint_hash "{plugin_root}" "{scripts}"'
            ),
        ],
        env=env,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    marker_dir = tmp_path / ".claude-smart"
    marker_dir.mkdir()
    (marker_dir / "install-failed").write_text(
        f"cached env is broken\nfingerprint={fingerprint}\n"
    )
    (tmp_path / "python3-called").unlink(missing_ok=True)

    result = subprocess.run(
        [str(scripts / "hook_entry.sh"), "claude-code", "session-start"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "claude-smart is not installed correctly" in result.stdout
    assert not (tmp_path / "python3-called").exists()


def test_hook_preserves_failure_fingerprinted_with_setup_uv(tmp_path: Path) -> None:
    root = tmp_path / "plugin"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    for source in (LIB, HOOK_ENTRY):
        shutil.copy2(source, scripts)
    (root / "pyproject.toml").write_text("[project]\nname='claude-smart'\n")
    (root / "uv.lock").touch()
    setup_bin = tmp_path / "setup-bin"
    setup_bin.mkdir()
    _write_executable(setup_bin / "uv", "#!/bin/sh\nprintf '/setup/python-3.12\\n'\n")
    (root / "guide-service-paths").write_bytes(os.fsencode(setup_bin) + b"\0")
    env = _isolated_env(tmp_path)
    env["PATH"] = _minimal_path(
        tmp_path,
        "dirname",
        "mkdir",
        "cat",
        "uname",
        "awk",
        "sed",
        "shasum",
        "sha256sum",
        "cksum",
        "python3",
        "mktemp",
        "rm",
    )
    fingerprint = subprocess.run(
        [
            "/bin/bash",
            "-c",
            '. "$1/_lib.sh"; claude_smart_install_fingerprint_hash "$2" "$1"',
            "_",
            str(scripts),
            str(root),
        ],
        env={**env, "PATH": str(setup_bin) + os.pathsep + env["PATH"]},
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    marker = tmp_path / ".claude-smart/install-failed"
    marker.parent.mkdir()
    marker.write_text(f"setup dependency failure\nfingerprint={fingerprint}\n")

    result = subprocess.run(
        ["/bin/bash", str(scripts / "hook_entry.sh"), "claude-code", "session-start"],
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )

    assert "setup dependency failure" in result.stdout
    assert marker.exists()


@pytest.mark.parametrize(
    ("host", "inherited", "expected"),
    [
        ("codex", "opencode", {"continue": True}),
        ("claude-code", "codex", {"continue": True, "suppressOutput": True}),
        ("opencode", "codex", {"continue": True, "suppressOutput": True}),
    ],
)
def test_early_hook_reply_uses_declared_host(tmp_path, host, inherited, expected):
    env = _isolated_env(tmp_path)
    env["CLAUDE_SMART_HOST"] = inherited
    env["CLAUDE_SMART_INTERNAL"] = "1"
    result = subprocess.run(
        ["bash", str(HOOK_ENTRY), host, "user-prompt"],
        env=env,
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )
    assert json.loads(result.stdout) == expected


def test_node_installer_platform_preflight_messages() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for installer wrapper tests")

    script = (
        f"const installer = require({json.dumps(str(NODE_INSTALLER))});"
        "console.log(installer.platformSupportError() || 'ok');"
    )
    cases = [
        (
            {
                "CLAUDE_SMART_TEST_PLATFORM": "darwin",
                "CLAUDE_SMART_TEST_ARCH": "arm64",
                "CLAUDE_SMART_TEST_RELEASE": "23.0.0",
            },
            "ok",
        ),
        (
            {
                "CLAUDE_SMART_TEST_PLATFORM": "darwin",
                "CLAUDE_SMART_TEST_ARCH": "x64",
                "CLAUDE_SMART_TEST_RELEASE": "23.0.0",
            },
            "Intel Mac is not supported",
        ),
        (
            {
                "CLAUDE_SMART_TEST_PLATFORM": "darwin",
                "CLAUDE_SMART_TEST_ARCH": "arm64",
                "CLAUDE_SMART_TEST_RELEASE": "22.6.0",
            },
            "macOS 13 and older are not supported",
        ),
        (
            {"CLAUDE_SMART_TEST_PLATFORM": "win32", "CLAUDE_SMART_TEST_ARCH": "arm64"},
            "Windows ARM is not supported",
        ),
        (
            {"CLAUDE_SMART_TEST_PLATFORM": "win32", "CLAUDE_SMART_TEST_ARCH": "x64"},
            "ok",
        ),
    ]
    for overrides, expected in cases:
        env = os.environ.copy()
        env.update(overrides)
        result = subprocess.run(
            [node, "-e", script],
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        assert expected in result.stdout.strip()


def test_node_installer_codex_marketplace_cache_uses_manifest_plugin_path(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for installer wrapper tests")

    script = (
        f"const installer = require({json.dumps(str(NODE_INSTALLER))});"
        "const root = installer.copyCodexMarketplace();"
        "const pluginRoot = installer.codexMarketplacePluginRoot(root);"
        "const fs = require('fs');"
        "const path = require('path');"
        "const manifestPath = path.join(root, '.agents/plugins/marketplace.json');"
        "const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));"
        "console.log(JSON.stringify({"
        "root,"
        "path: manifest.plugins[0].source.path,"
        "pluginRoot,"
        "hasManifest: fs.existsSync(path.join("
        "pluginRoot, '.codex-plugin/plugin.json'"
        ")),"
        "legacyPathExists: fs.existsSync(path.join(root, 'plugins/claude-smart'))"
        "}));"
    )
    env = os.environ.copy()
    env["HOME"] = str(tmp_path)
    result = subprocess.run(
        [node, "-e", script],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["path"] == "./plugin"
    assert payload["pluginRoot"] == str(
        tmp_path / ".codex" / "claude-smart" / "marketplace" / "plugin"
    )
    assert payload["hasManifest"] is True
    assert payload["legacyPathExists"] is False


def test_node_installer_does_not_treat_global_node_as_private_runtime(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for installer wrapper tests")

    home = tmp_path / "home"
    global_bin = tmp_path / "global-bin"
    global_bin.mkdir(parents=True)
    for name in ("node", "npm"):
        executable = global_bin / name
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(executable.stat().st_mode | stat.S_IXUSR)

    script = (
        f"const installer = require({json.dumps(str(NODE_INSTALLER))});"
        "installer.ensurePrivateNode()"
        ".then(() => { console.error('unexpected success'); process.exit(1); })"
        ".catch((err) => { console.log(err.message); });"
    )
    env = os.environ.copy()
    env.update(
        {
            "HOME": str(home),
            "PATH": str(global_bin),
            "CLAUDE_SMART_TEST_PLATFORM": "darwin",
            "CLAUDE_SMART_TEST_ARCH": "x64",
            "CLAUDE_SMART_TEST_RELEASE": "23.0.0",
        }
    )
    result = subprocess.run(
        [node, "-e", script],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "Intel Mac is not supported" in result.stdout


def _prepare_node_bootstrap_sync_fixture(
    tmp_path: Path, *, mode: str
) -> tuple[Path, Path, dict[str, str]]:
    home = tmp_path / "home"
    plugin_root = tmp_path / "plugin"
    private_node = home / ".claude-smart" / "node" / "current" / "bin"
    uv_bin = home / ".local" / "bin"
    plugin_root.mkdir(parents=True)
    _copy_prepared_policy_owner(plugin_root)
    private_node.mkdir(parents=True)
    uv_bin.mkdir(parents=True)
    (plugin_root / "pyproject.toml").write_text("[project]\nname='claude-smart'\n")
    lock_contents = "stale\n" if mode == "stale" else "locked\n"
    (plugin_root / "uv.lock").write_text(lock_contents)
    _write_executable(private_node / "node", "#!/bin/sh\nprintf 'v20.9.0\\n'\n")
    _write_executable(private_node / "node.exe", "#!/bin/sh\nprintf 'v20.9.0\\n'\n")
    _write_executable(private_node / "npm", "#!/bin/sh\nexit 0\n")
    _write_executable(private_node / "npm.cmd", "#!/bin/sh\nexit 0\n")
    _write_bootstrap_uv(uv_bin / "uv", mode=mode)
    _write_bootstrap_uv(uv_bin / "uv.exe", mode=mode)
    env = os.environ.copy()
    env.update(
        {
            "HOME": str(home),
            "CLAUDE_SMART_TEST_PLATFORM": "darwin",
            "CLAUDE_SMART_TEST_ARCH": "arm64",
            "CLAUDE_SMART_TEST_RELEASE": "23.0.0",
        }
    )
    return home, plugin_root, env


def test_codex_runtime_failure_leaves_existing_marketplace_and_features(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for the installer test")
    home, _, env = _prepare_node_bootstrap_sync_fixture(
        tmp_path, mode="non_lock_failure"
    )
    _seed_prepared_policy(home, "codex")
    codex_home = home / ".codex"
    env["CODEX_HOME"] = str(codex_home)
    env["CLAUDE_SMART_INSTALL_CHILD"] = "1"
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    _write_executable(
        fake_bin / "codex",
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "codex-cli 0.148.0"; exit 0; fi\n'
        'printf "%s\\n" "$*" >> "$HOME/codex.log"\nexit 0\n',
    )
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    prior_marketplace = codex_home / "claude-smart/marketplace"
    prior_marketplace.mkdir(parents=True)
    retained = prior_marketplace / "previous"
    retained.write_text("predecessor\n")
    config = codex_home / "config.toml"
    config.write_text("[features]\nhooks = false\n")
    before = config.read_bytes()

    result = subprocess.run(
        [node, str(NODE_INSTALLER), "install", "--host", "codex"],
        check=False,
        env=env,
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert not (home / "codex.log").exists()
    assert retained.read_text() == "predecessor\n"
    assert config.read_bytes() == before
    assert "could not prepare claude-smart Codex runtime" in result.stderr
    assert "uv sync failed" in result.stderr


def test_codex_interrupt_during_feature_enable_keeps_marketplace_portable(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for the installer test")
    home, _, env = _prepare_node_bootstrap_sync_fixture(tmp_path, mode="fresh")
    _seed_prepared_policy(home, "codex")
    codex_home = home / ".codex"
    env["CODEX_HOME"] = str(codex_home)
    env["CLAUDE_SMART_INSTALL_CHILD"] = "1"
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    _write_executable(
        fake_bin / "codex",
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "codex-cli 0.148.0"; exit 0; fi\n'
        'printf "%s\\n" "$*" >> "$HOME/codex.log"\n'
        'if [ "$1" = "features" ]; then kill -TERM "$PPID"; fi\nexit 0\n',
    )
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    result = subprocess.run(
        [node, str(NODE_INSTALLER), "install", "--host", "codex"],
        check=False,
        env=env,
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert result.returncode == 143, result.stderr
    managed = codex_home / "claude-smart"
    assert "features enable hooks" in (home / "codex.log").read_text()
    assert not (managed / "runtime").exists()
    manifest = managed / "marketplace/plugin/hooks/codex-hooks.json"
    bundled = REPO_ROOT / "plugin/hooks/codex-hooks.json"
    assert manifest.read_bytes() == bundled.read_bytes()


def _run_node_bootstrap(
    tmp_path: Path, *, mode: str
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for installer wrapper tests")
    home, plugin_root, env = _prepare_node_bootstrap_sync_fixture(tmp_path, mode=mode)
    script = (
        f"const installer = require({json.dumps(str(NODE_INSTALLER))});"
        f"installer.bootstrapPluginRuntime({json.dumps(str(plugin_root))})"
        ".then(() => console.log('done'))"
        ".catch((err) => { console.error(err.message); process.exit(1); });"
    )
    result = subprocess.run(
        [node, "-e", script],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
    )
    return result, home, plugin_root


def _pack_claude_smart_tarball(tmp_path: Path) -> Path:
    npm = shutil.which("npm")
    if not npm:
        pytest.skip("npm is required for package install smoke tests")
    pack_dir = tmp_path / "pack"
    pack_dir.mkdir()
    result = subprocess.run(
        [
            npm,
            "pack",
            "--ignore-scripts",
            "--pack-destination",
            str(pack_dir),
            str(REPO_ROOT),
        ],
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    tarballs = sorted(pack_dir.glob("claude-smart-*.tgz"))
    assert len(tarballs) == 1, result.stdout
    return tarballs[0]


def _write_fake_codex(path: Path) -> None:
    _write_executable(
        path,
        """#!/usr/bin/env node
const fs = require("fs");
const home = process.env.HOME || ".";
const args = process.argv.slice(2);
fs.appendFileSync(`${home}/codex.log`, `codex ${args.join(" ")}\\n`);

if (args[0] === "--version") {
  console.log(`codex-cli ${process.env.CODEX_FIXTURE_VERSION || "0.148.0"}`);
  process.exit(0);
}

if (args[0] === "features" && args[1] === "enable") {
  process.exit(1);
}

if (args[0] !== "app-server") {
  process.exit(0);
}

process.stdin.setEncoding("utf8");
let buffer = "";
process.stdin.on("data", (chunk) => {
  buffer += chunk;
  let newline;
  while ((newline = buffer.indexOf("\\n")) >= 0) {
    const line = buffer.slice(0, newline);
    buffer = buffer.slice(newline + 1);
    if (!line.trim()) continue;
    const message = JSON.parse(line);
    if (!message.id) continue;
    if (message.method === "hooks/list") {
      const path = require("path");
      const cache = path.join(process.env.CODEX_HOME || `${home}/.codex`, "plugins/cache/reflexioai/claude-smart");
      const validate = (dir) => {
        for (const name of fs.readdirSync(dir)) {
          const file = path.join(dir, name), stat = fs.lstatSync(file);
          if (stat.isDirectory()) validate(file);
          else if (!stat.isFile()) throw new Error(`unsupported plugin entry type: ${file}`);
        }
      };
      // Real Codex validates the installed version, not inactive cache entries.
      const manifest = JSON.parse(fs.readFileSync(path.join(process.env.CODEX_HOME || `${home}/.codex`,
        "claude-smart/marketplace/plugin/.codex-plugin/plugin.json"), "utf8"));
      validate(path.join(cache, manifest.version));
      process.stdout.write(JSON.stringify({
        id: message.id,
        result: {
          data: [{
            hooks: [{
              pluginId: "claude-smart@reflexioai",
              key: "claude-smart@reflexioai:SessionStart:0",
              currentHash: "hash-session-start"
            }]
          }]
        }
      }) + "\\n");
    } else {
      process.stdout.write(JSON.stringify({ id: message.id, result: {} }) + "\\n");
    }
  }
});
""",
    )


def _write_fake_claude_installer(path: Path) -> None:
    _write_executable(
        path,
        """#!/bin/sh
set -eu
printf 'claude %s\\n' "$*" >> "$HOME/claude.log"
if [ "$*" = "plugin list --json" ]; then
  printf '%s\\n' '[]'
  exit 0
fi
cmd="${1-} ${2-} ${3-}"

if [ "$cmd" = "plugin marketplace add" ]; then
  printf '%s\\n' "$4" > "$HOME/claude-marketplace-source"
  exit 0
fi

if [ "$cmd" = "plugin install claude-smart@reflexioai" ]; then
  source="$(cat "$HOME/claude-marketplace-source")"
  version="$(awk -F'"' '/^version =/{print $2; exit}' "$source/plugin/pyproject.toml")"
  dest="$HOME/.claude/plugins/cache/reflexioai/claude-smart/$version"
  rm -rf "$dest"
  mkdir -p "$(dirname "$dest")"
  cp -R "$source/plugin" "$dest"
  exit 0
fi

exit 0
""",
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _npm_install_global_tarball(
    tarball: Path, *, prefix: Path, env: dict[str, str]
) -> None:
    # Existing tarball contracts target the native worker, including its detailed
    # diagnostics. Guided tarball smoke tests explicitly remove this setting.
    env["CLAUDE_SMART_INSTALL_CHILD"] = "1"
    env.pop("CLAUDE_SMART_DEFER_SHARED_SERVICES", None)
    npm = shutil.which("npm")
    if not npm:
        pytest.skip("npm is required for package install smoke tests")
    result = subprocess.run(
        [
            npm,
            "install",
            "-g",
            "--prefix",
            str(prefix),
            "--ignore-scripts",
            "--audit=false",
            "--fund=false",
            str(tarball),
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr


def _install_opencode_tarball_fixture(
    tmp_path: Path,
    foreign_global_loader: str | None = None,
    log_service_calls: bool = False,
    block_root_metadata: bool = False,
    block_loader_write: bool = False,
) -> tuple[Path, Path, Path, Path, dict[str, str], subprocess.CompletedProcess[str]]:
    if os.name == "nt":
        pytest.skip("tarball smoke uses POSIX npm bin paths")
    node = shutil.which("node")
    if not node or not shutil.which("npm"):
        pytest.skip("node and npm are required for package install smoke tests")

    tarball = _pack_claude_smart_tarball(tmp_path)
    home = tmp_path / "home"
    prefix = tmp_path / "npm-prefix"
    fake_bin = tmp_path / "fake-bin"
    private_node = home / ".claude-smart" / "node" / "current" / "bin"
    uv_bin = home / ".local" / "bin"
    project = tmp_path / "project"
    xdg = tmp_path / "xdg"
    for path in [home, prefix, fake_bin, private_node, uv_bin, project, xdg]:
        path.mkdir(parents=True, exist_ok=True)
    _write_executable(fake_bin / "opencode", "#!/bin/sh\nexit 0\n")
    _write_executable(private_node / "node", "#!/bin/sh\nprintf 'v20.9.0\\n'\n")
    _write_executable(
        private_node / "npm",
        '#!/bin/sh\nprintf "npm %s\\n" "$*" >> "$HOME/npm.log"\nexit 0\n',
    )
    _write_bootstrap_uv(uv_bin / "uv", mode="fresh")
    if log_service_calls:
        # Record service-script calls without running them, so the test never
        # touches a real backend or dashboard on the host.
        _write_executable(
            fake_bin / "bash",
            "#!/bin/sh\n"
            'case "$1" in\n'
            '  *-service.sh) printf "%s %s\\n" "$(basename "$1")" "$2" '
            '>> "$HOME/service-calls.log"; exit 0 ;;\n'
            "esac\n"
            'exec /bin/bash "$@"\n',
        )

    env = os.environ.copy()
    test_path = (
        f"{prefix / 'bin'}{os.pathsep}{fake_bin}{os.pathsep}{env.get('PATH', '')}"
    )
    env.update(
        {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(xdg),
            "PATH": test_path,
            "CLAUDE_SMART_BACKEND_AUTOSTART": "0",
            "CLAUDE_SMART_DASHBOARD_AUTOSTART": "0",
            "CLAUDE_SMART_TEST_PLATFORM": "linux",
            "CLAUDE_SMART_TEST_ARCH": "x64",
        }
    )
    _npm_install_global_tarball(tarball, prefix=prefix, env=env)
    _seed_prepared_policy(home, "opencode")

    if foreign_global_loader is not None:
        loader = xdg / "opencode" / "plugins" / "claude-smart.js"
        loader.parent.mkdir(parents=True, exist_ok=True)
        loader.write_text(foreign_global_loader)

    if block_root_metadata:
        (home / ".reflexio" / "plugin-root.txt").mkdir(parents=True)
    if block_root_metadata or block_loader_write:
        config = xdg / "opencode" / "opencode.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text('{"plugin":["claude-smart"]}\n')

    plugins_dir = xdg / "opencode" / "plugins"
    if block_loader_write:
        plugins_dir.mkdir()
        plugins_dir.chmod(0o500)
    try:
        result = subprocess.run(
            [
                str(prefix / "bin" / "claude-smart"),
                "install",
                "--host",
                "opencode",
                "--global",
            ],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=120,
        )
    finally:
        if block_loader_write:
            plugins_dir.chmod(0o700)
    return home, prefix, project, xdg, env, result


def _assert_matching_smart_install_hash(
    host_plugin_root: Path, installed_package: Path
) -> None:
    assert _sha256(host_plugin_root / "scripts" / "smart-install.sh") == _sha256(
        installed_package / "plugin" / "scripts" / "smart-install.sh"
    )


def _assert_installed_host_learning_e2e(
    host_plugin_root: Path,
    *,
    host: str,
    home: Path,
    tmp_path: Path,
    codex_home: Path | None = None,
) -> None:
    script = tmp_path / f"{host}-installed-learning-e2e.py"
    script.write_text(
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "from tests.host_learning_harness import run_host_learning_happy_path\n"
        "result = run_host_learning_happy_path(\n"
        "    sys.argv[2],\n"
        "    work_root=Path(os.environ['HOME']),\n"
        "    expected_plugin_root=Path(sys.argv[1]),\n"
        "    expected_state_dir=Path(os.environ['CLAUDE_SMART_STATE_DIR']),\n"
        ")\n"
        "print(json.dumps(result))\n"
    )

    env = os.environ.copy()
    pythonpath_entries = [str(host_plugin_root / "src"), str(REPO_ROOT)]
    if env.get("PYTHONPATH"):
        pythonpath_entries.append(env["PYTHONPATH"])
    env.update(
        {
            "HOME": str(home),
            "PYTHONPATH": os.pathsep.join(pythonpath_entries),
            "CLAUDE_SMART_STATE_DIR": str(home / ".claude-smart" / f"{host}-sessions"),
            "CLAUDE_SMART_BACKEND_AUTOSTART": "0",
            "CLAUDE_SMART_DASHBOARD_AUTOSTART": "0",
        }
    )
    if codex_home is not None:
        env["CODEX_HOME"] = str(codex_home)
    for key in ["REFLEXIO_URL", "REFLEXIO_API_KEY", "REFLEXIO_USER_ID"]:
        env.pop(key, None)
    venv_python = host_plugin_root / ".venv" / "bin" / "python"
    assert venv_python.exists()
    result = subprocess.run(
        [str(venv_python), str(script), str(host_plugin_root), host],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_claude_code_fresh_tarball_install_prepares_stable_copy(
    tmp_path: Path,
) -> None:
    if os.name == "nt":
        pytest.skip("tarball smoke uses POSIX npm bin paths")
    node = shutil.which("node")
    if not node or not shutil.which("npm"):
        pytest.skip("node and npm are required for package install smoke tests")
    if not (REPO_ROOT / "plugin" / "vendor" / "reflexio").is_dir():
        # A tarball packed from an unvendored checkout is not a release
        # artifact: it installs a plugin with no Reflexio runtime, whose backend
        # cannot start, and Setup rejects it by design. Vendor first (CI does;
        # locally run `make package`) to smoke-test what users actually install.
        pytest.skip("plugin/vendor/reflexio is required; run `make package` first")

    tarball = _pack_claude_smart_tarball(tmp_path)
    home = tmp_path / "home"
    prefix = tmp_path / "npm-prefix"
    fake_bin = tmp_path / "fake-bin"
    private_node = home / ".claude-smart" / "node" / "current" / "bin"
    uv_bin = home / ".local" / "bin"
    project = tmp_path / "project"
    for path in [home, prefix, fake_bin, private_node, uv_bin, project]:
        path.mkdir(parents=True, exist_ok=True)
    _write_fake_claude_installer(fake_bin / "claude")
    _write_executable(private_node / "node", "#!/bin/sh\nprintf 'v20.9.0\\n'\n")
    _write_executable(
        private_node / "npm",
        '#!/bin/sh\nprintf "npm %s\\n" "$*" >> "$HOME/npm.log"\nexit 0\n',
    )
    _write_bootstrap_uv(uv_bin / "uv", mode="fresh")

    env = os.environ.copy()
    test_path = (
        f"{prefix / 'bin'}{os.pathsep}{fake_bin}{os.pathsep}{env.get('PATH', '')}"
    )
    env.update(
        {
            "HOME": str(home),
            "PATH": test_path,
            "CLAUDE_SMART_BACKEND_AUTOSTART": "0",
            "CLAUDE_SMART_DASHBOARD_AUTOSTART": "0",
            "CLAUDE_SMART_TEST_PLATFORM": "linux",
            "CLAUDE_SMART_TEST_ARCH": "x64",
        }
    )
    _npm_install_global_tarball(tarball, prefix=prefix, env=env)
    _seed_prepared_policy(home, "claude-code")

    result = subprocess.run(
        [str(prefix / "bin" / "claude-smart"), "install"],
        cwd=project,
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert "claude-smart installed and dependencies are prepared." in result.stdout
    failure_marker = home / ".claude-smart" / "install-failed"
    assert not failure_marker.exists(), failure_marker.read_text()

    installed_package = prefix / "lib" / "node_modules" / "claude-smart"
    # Claude Code runs a local-directory marketplace plugin in place, so the
    # runtime is the stable copy the installer registered, not the plugin cache.
    stable_package = home / ".claude-smart" / "claude-code" / "claude-smart"
    stable_plugin = stable_package / "plugin"
    assert (stable_plugin / "pyproject.toml").exists()
    assert (stable_plugin / "scripts" / "hook_entry.sh").exists()
    assert (stable_plugin / ".venv" / "bin" / "python").exists()
    _assert_matching_smart_install_hash(stable_plugin, installed_package)
    _assert_installed_host_learning_e2e(
        stable_plugin,
        host="claude-code",
        home=home,
        tmp_path=tmp_path,
    )
    assert (home / ".reflexio" / "plugin-root").resolve() == stable_plugin.resolve()
    assert f"Prepared claude-smart runtime at {stable_plugin}." in result.stdout
    claude_log = (home / "claude.log").read_text()
    assert f"claude plugin marketplace add {stable_package}" in claude_log
    assert f"marketplace add {installed_package}" not in claude_log
    assert "claude plugin install claude-smart@reflexioai" in claude_log


@pytest.mark.parametrize("custom_home", [False, True])
@pytest.mark.parametrize("reinstall", [False, True])
def test_codex_fresh_tarball_install_prepares_cache_and_trusts_hooks(
    tmp_path: Path,
    custom_home: bool,
    reinstall: bool,
) -> None:
    if os.name == "nt":
        pytest.skip("tarball smoke uses POSIX npm bin paths")
    node = shutil.which("node")
    if not node or not shutil.which("npm"):
        pytest.skip("node and npm are required for package install smoke tests")

    tarball = _pack_claude_smart_tarball(tmp_path)
    home = tmp_path / "home"
    prefix = tmp_path / "npm-prefix"
    fake_bin = tmp_path / "fake-bin"
    private_node = home / ".claude-smart" / "node" / "current" / "bin"
    uv_bin = home / ".local" / "bin"
    project = tmp_path / "project"
    for path in [home, prefix, fake_bin, private_node, uv_bin, project]:
        path.mkdir(parents=True, exist_ok=True)
    _write_fake_codex(fake_bin / "codex")
    _write_executable(private_node / "node", "#!/bin/sh\nprintf 'v20.9.0\\n'\n")
    _write_executable(
        private_node / "npm",
        '#!/bin/sh\nprintf "npm %s\\n" "$*" >> "$HOME/npm.log"\n'
        'if [ "$1" = "ci" ]; then\n'
        "  mkdir -p node_modules/.bin node_modules/acorn/bin\n"
        '  printf "#!/bin/sh\\nexit 0\\n" > node_modules/acorn/bin/acorn\n'
        "  ln -sf ../acorn/bin/acorn node_modules/.bin/acorn\n"
        "fi\nexit 0\n",
    )
    _write_bootstrap_uv(uv_bin / "uv", mode="fresh")

    env = os.environ.copy()
    test_path = (
        f"{prefix / 'bin'}{os.pathsep}{fake_bin}{os.pathsep}{env.get('PATH', '')}"
    )
    env.update(
        {
            "HOME": str(home),
            "PATH": test_path,
            "CLAUDE_SMART_BACKEND_AUTOSTART": "0",
            "CLAUDE_SMART_DASHBOARD_AUTOSTART": "0",
            "CLAUDE_SMART_TEST_PLATFORM": "linux",
            "CLAUDE_SMART_TEST_ARCH": "x64",
        }
    )
    codex_home = tmp_path / "account home" if custom_home else home / ".codex"
    if custom_home:
        env["CODEX_HOME"] = str(codex_home)
    _npm_install_global_tarball(tarball, prefix=prefix, env=env)
    _seed_prepared_policy(home, "codex")

    env["PATH"] = test_path
    result = subprocess.run(
        [str(prefix / "bin" / "claude-smart"), "install", "--host", "codex"],
        cwd=project,
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert "claude-smart Codex support is installed." in result.stdout
    assert not (home / ".claude-smart" / "install-failed").exists()

    installed_package = prefix / "lib" / "node_modules" / "claude-smart"
    version = json.loads(
        (REPO_ROOT / "plugin" / ".codex-plugin" / "plugin.json").read_text()
    )["version"]
    marketplace_plugin = codex_home / "claude-smart" / "marketplace" / "plugin"
    cache_plugin = (
        codex_home / "plugins" / "cache" / "reflexioai" / "claude-smart" / version
    )
    if reinstall:
        # Reproduce a previously bootstrapped cache, including the rejected
        # npm entry. Reinstall must replace it without reusing dependencies.
        old_bin = cache_plugin / "dashboard" / "node_modules" / ".bin"
        old_bin.mkdir(parents=True)
        (old_bin / "acorn").symlink_to("../acorn/bin/acorn")
        inactive = cache_plugin.parent / "0.3.14" / "dashboard/node_modules/.bin"
        inactive.mkdir(parents=True)
        (inactive / "acorn").symlink_to("../acorn/bin/acorn")
        result = subprocess.run(
            [str(prefix / "bin" / "claude-smart"), "install", "--host", "codex"],
            check=False,
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            timeout=120,
        )
        assert result.returncode == 0, result.stderr
        assert (inactive / "acorn").is_symlink()
    for root in [marketplace_plugin, cache_plugin]:
        assert (root / "pyproject.toml").exists()
        assert (root / "uv.lock").exists()
        assert (root / "scripts" / "hook_entry.sh").exists()
        assert (root / "opencode" / "dist" / "server.mjs").exists()
        _assert_matching_smart_install_hash(root, installed_package)
    runtime_plugin = codex_home / "claude-smart" / "runtime" / "plugin"
    assert (home / ".reflexio" / "plugin-root").resolve() == runtime_plugin.resolve()
    assert (runtime_plugin / ".venv" / "bin" / "python").exists()
    assert (runtime_plugin / "dashboard/node_modules/.bin/acorn").is_symlink()
    for root in [marketplace_plugin, cache_plugin]:
        assert not (root / ".venv").exists()
        assert not (root / "dashboard" / "node_modules").exists()
        assert not any(p.is_symlink() for p in root.rglob("*"))
    manifest = json.loads((cache_plugin / "hooks" / "codex-hooks.json").read_text())
    ensure_root = manifest["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert "--runtime-root" in ensure_root
    # Codex sets these variables to the validated package, not the runtime.
    hook_env = {
        **env,
        "PLUGIN_ROOT": str(cache_plugin),
        "CLAUDE_PLUGIN_ROOT": str(cache_plugin),
    }
    # The private-node stub only reports a version; execute with the real Node.
    hook_argv = shlex.split(ensure_root)
    hook_argv[0] = node
    hook_result = subprocess.run(
        hook_argv, check=False, env=hook_env, capture_output=True, text=True, timeout=10
    )
    assert hook_result.returncode == 0, hook_result.stderr
    assert (home / ".reflexio" / "plugin-root").resolve() == runtime_plugin.resolve()
    _assert_installed_host_learning_e2e(
        runtime_plugin,
        host="codex",
        home=home,
        tmp_path=tmp_path,
        codex_home=codex_home,
    )

    observations = [
        json.loads(line)
        for line in (home / ".claude-smart" / "codex-sessions" / "hook.log")
        .read_text()
        .splitlines()
    ]
    assert any(
        row.get("codex_home") == str(codex_home.resolve())
        and row.get("event") == "stop"
        for row in observations
    )
    codex_config = (codex_home / "config.toml").read_text()
    if custom_home:
        assert not (home / ".codex").exists()
    assert "Start a new Codex session" in result.stdout
    assert "hooks = true" in codex_config
    assert "plugin_hooks = true" in codex_config
    assert '[plugins."claude-smart@reflexioai"]' in codex_config
    assert '[hooks.state."claude-smart@reflexioai:SessionStart:0"]' in codex_config
    assert 'trusted_hash = "hash-session-start"' in codex_config
    assert "uv sync --locked --python 3.12 --quiet" in (home / "uv.log").read_text()
    codex_log = (home / "codex.log").read_text()
    assert "codex plugin marketplace add" in codex_log
    assert "codex features enable hooks" in codex_log
    assert "codex features enable plugin_hooks" in codex_log


def test_claude_marketplace_manifest_is_not_committed() -> None:
    """The Claude marketplace manifest must stay out of git.

    It is what makes a directory installable as a Claude Code marketplace, and
    the plugin it advertises has no vendored Reflexio runtime in the repo
    (plugin/vendor/ is generated at pack time and gitignored). Committing it
    lets `claude plugin marketplace add ReflexioAI/claude-smart` install a
    plugin that can never start. Absent, that command fails immediately.
    """
    tracked = subprocess.run(
        ["git", "ls-files", ".claude-plugin/marketplace.json"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    assert tracked == "", (
        ".claude-plugin/marketplace.json is tracked by git; it must be generated "
        "at pack time so the GitHub repo is not installable as a marketplace"
    )

    # The template it is generated from must be committed.
    template = subprocess.run(
        ["git", "ls-files", ".claude-plugin/marketplace.template.json"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    assert template == ".claude-plugin/marketplace.template.json"


def test_integration_harness_generates_marketplace_manifest_before_installing() -> None:
    """Anything installing the checkout as a marketplace must generate the manifest.

    The manifest is a pack-time artifact and is not committed, so the harness —
    which registers REPO_ROOT as a marketplace — has to generate it itself, the
    same way it already generates the vendor bundle. Without this it fails at
    `claude plugin marketplace add` with "Marketplace file not found".
    """
    harness = (REPO_ROOT / "tests" / "integration" / "integration.sh").read_text()
    assert "prepare_marketplace_manifest" in harness
    assert "scripts/generate-marketplace.js" in harness

    generate_at = harness.index("prepare_marketplace_manifest()")
    call_at = harness.index("prepare_marketplace_manifest\n", generate_at)
    add_at = harness.index("claude plugin marketplace add")
    assert call_at < add_at, (
        "the harness must generate the marketplace manifest before registering "
        "the checkout as a marketplace"
    )


def test_package_tarball_ships_generated_marketplace_manifest(tmp_path: Path) -> None:
    """A real pack (prepack hook active) must ship a version-correct manifest.

    The npm path depends on it: `npx claude-smart install` runs
    `claude plugin marketplace add <package root>`, which fails without it.
    Packs with --ignore-scripts skip prepack, so this must not use that flag.
    """
    npm = shutil.which("npm")
    if not npm:
        pytest.skip("npm is required for package smoke tests")

    pack_dir = tmp_path / "pack"
    pack_dir.mkdir()
    result = subprocess.run(
        [npm, "pack", "--pack-destination", str(pack_dir), str(REPO_ROOT)],
        text=True,
        capture_output=True,
        check=False,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr
    tarball = next(pack_dir.glob("*.tgz"))

    extract_dir = tmp_path / "extract"
    extract_dir.mkdir()
    with tarfile.open(tarball) as archive:
        archive.extractall(extract_dir, filter="data")

    assert not (extract_dir / "package/scripts/setup-claude-smart.sh").exists()

    manifest_path = extract_dir / "package" / ".claude-plugin" / "marketplace.json"
    assert manifest_path.is_file(), (
        "npm tarball is missing the Claude marketplace manifest"
    )

    manifest = json.loads(manifest_path.read_text())
    expected = json.loads((REPO_ROOT / "package.json").read_text())["version"]
    assert [plugin["version"] for plugin in manifest["plugins"]] == [expected]
    assert manifest["plugins"][0]["source"] == "./plugin"


def test_package_excludes_local_tool_receipts(tmp_path: Path) -> None:
    npm = shutil.which("npm")
    if not npm:
        pytest.skip("npm is required for package smoke tests")
    shutil.copy2(REPO_ROOT / "package.json", tmp_path)
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    shutil.copy2(REPO_ROOT / "plugin/.npmignore", plugin)
    (plugin / "pyproject.toml").touch()
    (plugin / "guide-git").write_text("/local/git")
    (plugin / "guide-service-paths").write_text("/local/bin")
    stage = plugin / ".service-paths-crashed"
    stage.mkdir()
    (stage / "private").write_text("/local/private")

    result = subprocess.run(
        [npm, "pack", "--ignore-scripts", "--dry-run", "--json"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )
    files = {entry["path"] for entry in json.loads(result.stdout)[0]["files"]}
    assert {name for name in files if name.startswith("plugin/")} == {
        "plugin/pyproject.toml"
    }


def test_package_tarball_ships_fresh_uv_lock(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    if not uv:
        pytest.skip("uv is required for package lock smoke tests")

    tarball = _pack_claude_smart_tarball(tmp_path)
    extract_dir = tmp_path / "extract"
    extract_dir.mkdir()
    with tarfile.open(tarball) as archive:
        archive.extractall(extract_dir, filter="data")

    result = subprocess.run(
        [uv, "lock", "--check", "--python", "3.12", "--project", "plugin"],
        cwd=extract_dir / "package",
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr


def test_opencode_fresh_tarball_install_uses_local_file_plugin(
    tmp_path: Path,
) -> None:
    home, prefix, _project, xdg, _env, result = _install_opencode_tarball_fixture(
        tmp_path
    )

    assert result.returncode == 0, result.stderr
    assert "claude-smart OpenCode support is installed." in result.stdout
    # One load path: the global loader is written; no config entry is created.
    assert not (xdg / "opencode" / "opencode.json").exists()
    loader_text = (xdg / "opencode" / "plugins" / "claude-smart.js").read_text()
    entry = json.loads(
        loader_text.splitlines()[2]
        .removeprefix("export { default } from ")
        .removesuffix(";")
    )
    assert entry.startswith("file://")
    assert entry != "claude-smart"

    local_package = Path(
        entry.removeprefix("file://").removesuffix("/plugin/opencode/dist/server.mjs")
    )
    assert (home / ".reflexio" / "plugin-root").resolve() == (
        local_package / "plugin"
    ).resolve()
    installed_package = prefix / "lib" / "node_modules" / "claude-smart"
    local_script = local_package / "plugin" / "scripts" / "smart-install.sh"
    assert local_script.exists()
    _assert_matching_smart_install_hash(local_package / "plugin", installed_package)
    assert (local_package / "plugin" / ".venv" / "bin" / "python").exists()
    _assert_installed_host_learning_e2e(
        local_package / "plugin",
        host="opencode",
        home=home,
        tmp_path=tmp_path,
    )
    assert not (home / ".claude-smart" / "install-failed").exists()
    assert "uv sync --locked --python 3.12 --quiet" in (home / "uv.log").read_text()


def test_opencode_tarball_install_conflict_fails_loudly(
    tmp_path: Path,
) -> None:
    # A hand-written plugin squatting the loader path is a conflict: install
    # must fail and must not claim the host is installed.
    foreign = "// hand-written plugin, not a claude-smart loader\nexport default {};\n"
    _home, _prefix, _project, xdg, _env, result = _install_opencode_tarball_fixture(
        tmp_path, foreign_global_loader=foreign
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "claude-smart OpenCode support is installed." not in result.stdout
    assert "not a claude-smart loader" in result.stderr
    # The squatter is left untouched, not clobbered.
    assert (xdg / "opencode" / "plugins" / "claude-smart.js").read_text() == foreign


def test_opencode_pointer_write_failure_preserves_legacy_registration(
    tmp_path: Path,
) -> None:
    home, _prefix, _project, xdg, _env, result = _install_opencode_tarball_fixture(
        tmp_path, block_root_metadata=True
    )

    assert result.returncode == 1
    assert "plugin-root.txt" in result.stderr
    assert "uv sync --locked" in (home / "uv.log").read_text()
    assert (xdg / "opencode" / "opencode.json").read_text() == (
        '{"plugin":["claude-smart"]}\n'
    )
    assert not (xdg / "opencode" / "plugins" / "claude-smart.js").exists()


@pytest.mark.skipif(
    os.name == "nt" or getattr(os, "geteuid", lambda: 0)() == 0,
    reason="requires POSIX permissions enforced for the installer process",
)
def test_opencode_unwritable_loader_directory_preserves_legacy_registration(
    tmp_path: Path,
) -> None:
    home, _prefix, _project, xdg, _env, result = _install_opencode_tarball_fixture(
        tmp_path, block_loader_write=True
    )

    assert result.returncode == 1
    assert "Permission denied" in result.stderr
    assert "uv sync --locked" in (home / "uv.log").read_text()
    assert (xdg / "opencode" / "opencode.json").read_bytes() == (
        b'{"plugin":["claude-smart"]}\n'
    )
    assert not list((xdg / "opencode" / "plugins").iterdir())


def test_opencode_tarball_install_conflict_leaves_shared_services_running(
    tmp_path: Path,
) -> None:
    # The install started and stopped nothing, so a conflict must not stop a
    # backend or dashboard that a global install is already running.
    foreign = "// hand-written plugin, not a claude-smart loader\nexport default {};\n"
    home, _prefix, _project, _xdg, _env, result = _install_opencode_tarball_fixture(
        tmp_path, foreign_global_loader=foreign, log_service_calls=True
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "not a claude-smart loader" in result.stderr
    calls = home / "service-calls.log"
    logged = calls.read_text().splitlines() if calls.exists() else []
    assert not [line for line in logged if line.endswith(" stop")], logged


def test_opencode_fresh_tarball_uninstall_removes_plugin_and_keeps_data(
    tmp_path: Path,
) -> None:
    home, prefix, project, xdg, env, install_result = _install_opencode_tarball_fixture(
        tmp_path
    )
    assert install_result.returncode == 0, install_result.stderr

    config_path = xdg / "opencode" / "opencode.json"
    loader_path = xdg / "opencode" / "plugins" / "claude-smart.js"
    entry = json.loads(
        loader_path.read_text()
        .splitlines()[2]
        .removeprefix("export { default } from ")
        .removesuffix(";")
    )
    local_package = Path(
        entry.removeprefix("file://").removesuffix("/plugin/opencode/dist/server.mjs")
    )
    assert local_package.exists()

    session_file = home / ".claude-smart" / "sessions" / "keep.jsonl"
    reflexio_data = home / ".reflexio" / "data" / "keep.sqlite"
    session_file.parent.mkdir(parents=True)
    reflexio_data.parent.mkdir(parents=True)
    session_file.write_text("{}\n")
    reflexio_data.write_text("keep\n")
    # A legacy config still carries entries the uninstall must clean up.
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        json.dumps(
            {
                "plugin": [
                    "other-plugin",
                    "claude-smart",
                    local_package.as_uri(),
                ],
                "theme": "system",
            }
        )
    )

    result = subprocess.run(
        [
            str(prefix / "bin" / "claude-smart"),
            "uninstall",
            "--host",
            "opencode",
            "--global",
        ],
        cwd=project,
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert "Removed claude-smart OpenCode plugin entries" in result.stdout
    assert json.loads(config_path.read_text()) == {
        "plugin": ["other-plugin"],
        "theme": "system",
    }
    # The loader must not stay behind: it re-exports the package just removed,
    # so leaving it would break every later OpenCode start.
    assert not loader_path.exists()
    assert not local_package.exists()
    assert not (home / ".claude-smart" / "opencode").exists()
    assert session_file.exists()
    assert reflexio_data.exists()


def test_node_installer_bootstraps_runtime_with_private_node_and_uv(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for installer wrapper tests")

    home = tmp_path / "home"
    plugin_root = tmp_path / "plugin"
    dashboard = plugin_root / "dashboard"
    hooks = plugin_root / "hooks"
    private_node = home / ".claude-smart" / "node" / "current" / "bin"
    uv_bin = home / ".local" / "bin"
    dashboard.mkdir(parents=True)
    hooks.mkdir(parents=True)
    private_node.mkdir(parents=True)
    uv_bin.mkdir(parents=True)
    (plugin_root / "pyproject.toml").write_text("[project]\nname='claude-smart'\n")
    # Use realistic command fixtures so the content-based patcher in
    # the Codex manifest renderer can dispatch by script name.
    (hooks / "codex-hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [
                        {
                            "hooks": [
                                {
                                    "command": (
                                        'bash "$_R/scripts/ensure-plugin-root.sh" "$_R"'
                                    )
                                },
                                {
                                    "command": (
                                        'bash "$_R/scripts/backend-service.sh" start'
                                    )
                                },
                                {
                                    "command": (
                                        'bash "$_R/scripts/dashboard-service.sh" start'
                                    )
                                },
                                {
                                    "command": (
                                        'bash "$_R/scripts/hook_entry.sh" codex '
                                        "session-start"
                                    )
                                },
                            ]
                        }
                    ],
                    "UserPromptSubmit": [
                        {
                            "hooks": [
                                {
                                    "command": (
                                        'bash "$_R/scripts/hook_entry.sh" codex '
                                        "user-prompt"
                                    )
                                }
                            ]
                        }
                    ],
                    "PostToolUse": [
                        {
                            "hooks": [
                                {
                                    "command": (
                                        'bash "$_R/scripts/hook_entry.sh" codex '
                                        "post-tool"
                                    )
                                }
                            ]
                        }
                    ],
                    "Stop": [
                        {
                            "hooks": [
                                {
                                    "command": (
                                        'bash "$_R/scripts/hook_entry.sh" codex stop'
                                    )
                                }
                            ]
                        }
                    ],
                }
            }
        )
        + "\n"
    )
    (private_node / "node").write_text("#!/bin/sh\nprintf 'v20.9.0\\n'\n")
    (private_node / "npm").write_text(
        '#!/bin/sh\nprintf \'npm %s\\n\' "$*" >> "$HOME/npm.log"\nexit 0\n'
    )
    _copy_prepared_policy_owner(plugin_root)
    _write_bootstrap_uv(uv_bin / "uv", mode="fresh")
    for executable in [private_node / "node", private_node / "npm", uv_bin / "uv"]:
        executable.chmod(executable.stat().st_mode | stat.S_IXUSR)

    portable = hooks / "codex-hooks.json"
    before = portable.read_bytes()
    adapter = tmp_path / "codex-marketplace-hooks.json"
    script = (
        f"const installer = require({json.dumps(str(NODE_INSTALLER))});"
        "const fs = require('fs');"
        f"const root = {json.dumps(str(plugin_root))};"
        f"const source = {json.dumps(str(portable))};"
        "installer.bootstrapPluginRuntime(root)"
        f".then(({{node}}) => fs.writeFileSync({json.dumps(str(adapter))}, "
        "installer.renderCodexHooksForNode(JSON.parse(fs.readFileSync(source)), root, node, false)))"
        ".then(() => console.log('done'))"
        ".catch((err) => { console.error(err.message); process.exit(1); });"
    )
    env = os.environ.copy()
    env.update(
        {
            "HOME": str(home),
            "CLAUDE_SMART_TEST_PLATFORM": "darwin",
            "CLAUDE_SMART_TEST_ARCH": "arm64",
            "CLAUDE_SMART_TEST_RELEASE": "23.0.0",
        }
    )
    result = subprocess.run(
        [node, "-e", script],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "done" in result.stdout
    assert "uv sync --locked --python 3.12 --quiet" in (home / "uv.log").read_text()
    npm_log = (home / "npm.log").read_text()
    assert "npm ci --omit=dev" in npm_log
    assert "npm run build" in npm_log
    assert portable.read_bytes() == before
    parsed = json.loads(adapter.read_text())
    session_hooks = parsed["hooks"]["SessionStart"][0]["hooks"]
    # Each SessionStart hook dispatches to node by command content. Verify each maps to
    # the right codex-hook.js subcommand and references the private node.
    # Each arg is independently shell-quoted, so the sub-event appears as
    # `"hook" "session-start"` rather than `hook session-start`.
    expected_subs = [
        ["ensure-root"],
        ["backend"],
        ["dashboard"],
        ["hook", "session-start"],
    ]
    for idx, sub_tokens in enumerate(expected_subs):
        cmd = session_hooks[idx]["command"]
        assert str(private_node / "node") in cmd, f"index {idx}: {cmd}"
        assert "codex-hook.js" in cmd, f"index {idx}: {cmd}"
        for token in sub_tokens:
            assert f'"{token}"' in cmd, f"index {idx} expected token {token!r}: {cmd}"
    user_prompt_cmd = parsed["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
    assert '"hook"' in user_prompt_cmd and '"user-prompt"' in user_prompt_cmd


def test_node_installer_refreshes_stale_lock_before_retrying_sync(
    tmp_path: Path,
) -> None:
    result, home, plugin_root = _run_node_bootstrap(tmp_path, mode="stale")

    assert result.returncode == 0, result.stderr
    assert "plugin/uv.lock is out of sync; refreshing local lockfile" in result.stderr
    assert "done" in result.stdout
    assert (plugin_root / "uv.lock").read_text() == "fresh\n"
    assert (home / "uv.log").read_text().splitlines()[:4] == [
        "uv sync --locked --python 3.12 --quiet",
        "uv lock --check --python 3.12",
        "uv lock --python 3.12",
        "uv sync --python 3.12 --quiet",
    ]


def test_node_installer_locked_sync_success_does_not_refresh_lock(
    tmp_path: Path,
) -> None:
    result, home, plugin_root = _run_node_bootstrap(tmp_path, mode="fresh")

    assert result.returncode == 0, result.stderr
    assert "plugin/uv.lock is out of sync" not in result.stderr
    assert "done" in result.stdout
    assert (plugin_root / "uv.lock").read_text() == "locked\n"
    assert (home / "uv.log").read_text().splitlines()[:1] == [
        "uv sync --locked --python 3.12 --quiet",
    ]


def test_node_python_preparation_owns_uv_project_and_environment(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for installer wrapper tests")
    home, plugin_root, env = _prepare_node_bootstrap_sync_fixture(
        tmp_path, mode="stale"
    )
    previous = tmp_path / "existing environment"
    previous.mkdir()
    sentinel = previous / "keep"
    sentinel.write_text("previous\n")
    env.update(
        dict.fromkeys(
            ("UV_WORKING_DIR", "UV_PROJECT", "UV_PROJECT_ENVIRONMENT", "VIRTUAL_ENV"),
            str(previous),
        )
    )
    uv = home / ".local/bin/uv"
    shim = uv.with_name("uv-fixture")
    uv.rename(shim)
    _write_executable(
        uv,
        "#!/bin/sh\n"
        '[ "$UV_WORKING_DIR" = "$PWD" ] && [ "$UV_PROJECT" = "$PWD" ] &&\n'
        '[ "$UV_PROJECT_ENVIRONMENT" = "$PWD/.venv" ] && [ -z "${VIRTUAL_ENV+x}" ] || exit 63\n'
        f'exec {shlex.quote(str(shim))} "$@"\n',
    )
    script = (
        f"const installer = require({json.dumps(str(NODE_INSTALLER))});"
        f"installer.bootstrapPluginRuntime({json.dumps(str(plugin_root))})"
        ".catch((err) => { console.error(err.message); process.exitCode = 1; });"
    )
    result = subprocess.run(
        [node, "-e", script],
        check=False,
        env=env,
        text=True,
        capture_output=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert (plugin_root / ".venv/bin/python").is_file()
    assert (plugin_root / "uv.lock").read_text() == "fresh\n"
    assert sentinel.read_text() == "previous\n"
    assert list(previous.iterdir()) == [sentinel]


@pytest.mark.parametrize("mode", ["fresh", "non_lock_failure"])
def test_node_runtime_preparation_preserves_active_root(
    tmp_path: Path, mode: str
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for installer wrapper tests")
    home, plugin_root, env = _prepare_node_bootstrap_sync_fixture(tmp_path, mode=mode)
    occupied = home / ".reflexio" / "plugin-root"
    occupied.mkdir(parents=True)
    sentinel = occupied / "keep.txt"
    sentinel.write_text("keep\n")
    metadata = occupied.with_suffix(".txt")
    metadata.write_text(f"{tmp_path / 'previous-plugin'}\n")
    previous_metadata = metadata.read_bytes()
    script = (
        f"const installer = require({json.dumps(str(NODE_INSTALLER))});"
        f"installer.bootstrapPluginRuntime({json.dumps(str(plugin_root))})"
        ".then(() => console.log('done'))"
        ".catch((err) => { console.error(err.message); process.exit(1); });"
    )

    result = subprocess.run(
        [node, "-e", script],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
    )

    assert (result.returncode == 0) == (mode == "fresh"), result.stderr
    assert sentinel.read_text() == "keep\n"
    assert metadata.read_bytes() == previous_metadata


@pytest.mark.parametrize("ownership", ["colocated", "attached", "invalid", "exit"])
def test_node_installer_windows_local_embedding_preflight_surfaces_marker(
    tmp_path: Path,
    ownership: str,
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for installer wrapper tests")
    home, plugin_root, env = _prepare_node_bootstrap_sync_fixture(
        tmp_path, mode="fresh"
    )
    (plugin_root / "dashboard").mkdir()
    private_npm = home / ".claude-smart" / "node" / "current" / "bin" / "npm.cmd"
    _write_executable(
        private_npm,
        '#!/bin/sh\nprintf "npm %s\\n" "$*" >> "$HOME/npm.log"\n',
    )
    scripts = plugin_root / "scripts"
    scripts.mkdir()
    shutil.copy2(LIB, scripts / "_lib.sh")
    shutil.copy2(SMART_INSTALL, scripts / "smart-install.sh")
    fake_bin = tmp_path / "fake-win-bin"
    fake_bin.mkdir()
    _write_executable(
        fake_bin / "uname",
        "#!/bin/sh\n"
        'if [ "$1" = "-s" ]; then printf "MINGW64_NT-10.0\\n"; exit 0; fi\n'
        'if [ "$1" = "-m" ]; then printf "x86_64\\n"; exit 0; fi\n'
        'printf "MINGW64_NT-10.0\\n"\n',
    )
    fake_bash = tmp_path / "fake-bash"
    real_bash = shutil.which("bash") or "/bin/bash"
    _write_executable(
        fake_bash,
        "#!/bin/sh\n"
        'printf "%s\\n" "$*" >> "$HOME/bash.log"\n'
        'export PATH="$CLAUDE_SMART_TEST_BASH_PATH"\n'
        f'exec {shlex.quote(real_bash)} "$@"\n',
    )
    env.update(
        {
            "BASH": str(fake_bash),
            "CLAUDE_SMART_TEST_PLATFORM": "win32",
            "CLAUDE_SMART_TEST_ARCH": "x64",
            "CLAUDE_SMART_TEST_BASH_PATH": (
                f"{fake_bin}:/bin:/usr/bin:{os.environ.get('PATH', '')}"
            ),
            "CLAUDE_SMART_TEST_ONNXRUNTIME_IMPORT_STATUS": "1",
            "CLAUDE_SMART_TEST_INFERENCE_OWNER": ownership,
            "SHELL": "",
        }
    )
    script = (
        f"const installer = require({json.dumps(str(NODE_INSTALLER))});"
        f"installer.bootstrapPluginRuntime({json.dumps(str(plugin_root))})"
        ".then(() => { process.exit(0); })"
        ".catch((err) => { console.error(err.message); process.exit(2); });"
    )

    result = subprocess.run(
        [node, "-e", script],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
    )

    marker = home / ".claude-smart" / "install-failed"
    if ownership == "attached":
        assert result.returncode == 0, result.stderr
        assert not marker.exists()
        assert (home / "npm.log").read_text().splitlines() == [
            "npm ci --omit=dev",
            "npm run build",
        ]
        return
    assert result.returncode == 2
    expected = {
        "colocated": "Windows local embedding requires Microsoft Visual C++",
        "invalid": "Invalid inference ownership result",
        "exit": "Unable to determine inference ownership",
    }[ownership]
    assert expected in result.stderr
    assert marker.exists()
    marker_text = marker.read_text()
    assert expected in marker_text
    assert "fingerprint=" in marker_text
    assert "verify-windows-embedding" in (home / "bash.log").read_text()
    assert not (home / "npm.log").exists()


def test_node_installer_non_lock_sync_failure_stays_strict(tmp_path: Path) -> None:
    result, home, plugin_root = _run_node_bootstrap(tmp_path, mode="non_lock_failure")

    assert result.returncode == 1
    assert "uv sync failed" in result.stderr
    assert "plugin/uv.lock is out of sync" not in result.stderr
    assert (plugin_root / "uv.lock").read_text() == "locked\n"
    assert (home / "uv.log").read_text().splitlines()[:3] == [
        "uv sync --locked --python 3.12 --quiet",
        "uv lock --check --python 3.12",
        "uv sync --locked --python 3.12",
    ]


def test_node_installer_read_only_prunes_publish_hooks(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for installer wrapper tests")

    plugin_root = tmp_path / "plugin"
    hooks = plugin_root / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [
                        {
                            "hooks": [
                                {
                                    "command": (
                                        'bash "$_R/scripts/hook_entry.sh" '
                                        "claude-code session-start"
                                    )
                                }
                            ]
                        }
                    ],
                    "Stop": [
                        {
                            "hooks": [
                                {
                                    "command": (
                                        'bash "$_R/scripts/hook_entry.sh" '
                                        "claude-code stop"
                                    )
                                }
                            ]
                        }
                    ],
                    "SessionEnd": [
                        {
                            "hooks": [
                                {
                                    "command": (
                                        'bash "$_R/scripts/hook_entry.sh" '
                                        "claude-code session-end"
                                    )
                                },
                                {
                                    "command": (
                                        'bash "$_R/scripts/backend-service.sh" '
                                        "session-end"
                                    )
                                },
                            ]
                        }
                    ],
                }
            }
        )
        + "\n"
    )
    (hooks / "codex-hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [
                        {
                            "hooks": [
                                {
                                    "command": (
                                        '"/node" "/plugin/scripts/codex-hook.js" '
                                        '"hook" "session-start"'
                                    )
                                }
                            ]
                        }
                    ],
                    "Stop": [
                        {
                            "hooks": [
                                {
                                    "command": (
                                        '"/node" "/plugin/scripts/codex-hook.js" '
                                        '"hook" "stop"'
                                    )
                                }
                            ]
                        }
                    ],
                }
            }
        )
        + "\n"
    )

    script = (
        f"const installer = require({json.dumps(str(NODE_INSTALLER))});"
        f"installer.prunePublishHooksForReadOnly({json.dumps(str(plugin_root))});"
    )
    result = subprocess.run(
        [node, "-e", script],
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    claude_hooks = json.loads((hooks / "hooks.json").read_text())["hooks"]
    codex_hooks = json.loads((hooks / "codex-hooks.json").read_text())["hooks"]
    assert "Stop" not in claude_hooks
    assert "Stop" not in codex_hooks
    assert "SessionStart" in claude_hooks
    assert "SessionStart" in codex_hooks
    assert "backend-service.sh" in json.dumps(claude_hooks)


def test_resolve_npm_accepts_windows_cmd_shim(tmp_path: Path) -> None:
    npm_cmd = tmp_path / "npm.cmd"
    npm_cmd.write_text("#!/bin/sh\nprintf '10.0.0\\n'\n")
    npm_cmd.chmod(npm_cmd.stat().st_mode | stat.S_IXUSR)
    env = _isolated_env(tmp_path)
    env["PATH"] = str(tmp_path)
    result = subprocess.run(
        [
            "/bin/bash",
            "--noprofile",
            "--norc",
            "-c",
            f'. "{LIB}"; claude_smart_resolve_npm; claude_smart_npm_available',
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[0] == str(npm_cmd)


def test_resolve_npm_accepts_windows_exe_shim(tmp_path: Path) -> None:
    npm_exe = tmp_path / "npm.exe"
    _write_executable(npm_exe, "#!/bin/sh\nprintf '10.0.0\\n'\n")
    env = _isolated_env(tmp_path)
    env["PATH"] = str(tmp_path)
    result = subprocess.run(
        [
            "/bin/bash",
            "--noprofile",
            "--norc",
            "-c",
            f'. "{LIB}"; claude_smart_resolve_npm; claude_smart_npm_available',
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[0] == str(npm_exe)


def test_windows_resolve_python_prefers_py_launcher(tmp_path: Path) -> None:
    py = tmp_path / "py"
    uname = tmp_path / "uname"
    _write_executable(py, "#!/bin/sh\nprintf 'Python 3.12.0\\n'\n")
    _write_executable(uname, "#!/bin/sh\nprintf 'MINGW64_NT-10.0\\n'\n")
    env = _isolated_env(tmp_path)
    env["PATH"] = str(tmp_path)
    result = subprocess.run(
        [
            "/bin/bash",
            "--noprofile",
            "--norc",
            "-c",
            f'. "{LIB}"; claude_smart_resolve_python',
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(py)


def test_windows_private_node_path_skips_posix_bin_probe(tmp_path: Path) -> None:
    uname = tmp_path / "uname"
    _write_executable(uname, "#!/bin/sh\nprintf 'MINGW64_NT-10.0\\n'\n")
    env = _isolated_env(tmp_path)
    env["PATH"] = str(tmp_path)
    result = subprocess.run(
        [
            "/bin/bash",
            "--noprofile",
            "--norc",
            "-c",
            f'. "{LIB}"; claude_smart_prepend_node_bins; printf "%s" "$PATH"',
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split(":", 1)[0] == str(
        tmp_path / ".claude-smart" / "node" / "current"
    )


def test_windows_path_conversion_falls_back_without_cygpath(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)
    env["PATH"] = _minimal_path(tmp_path, "awk")
    cases = {
        "/c/Users/demo/plugin/vendor/reflexio": r"C:\Users\demo\plugin\vendor\reflexio",
        "/cygdrive/c/Users/demo/plugin/vendor/reflexio": r"C:\Users\demo\plugin\vendor\reflexio",
        "/mnt/c/Users/demo/plugin/vendor/reflexio": r"C:\Users\demo\plugin\vendor\reflexio",
    }

    for source, expected in cases.items():
        result = subprocess.run(
            [
                "/bin/bash",
                "--noprofile",
                "--norc",
                "-c",
                f'. "{LIB}"; claude_smart_to_windows_path "$1"',
                "bash",
                source,
            ],
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == expected


@pytest.mark.skipif(os.name == "nt", reason="uses POSIX symbolic links")
@pytest.mark.parametrize("legacy_source", ["environment", "dotenv"])
def test_session_root_repair_keeps_manual_selection_until_explicit_switch(
    tmp_path: Path, legacy_source: str
) -> None:
    current = tmp_path / "current-checkout"
    session = tmp_path / "session-checkout"
    for candidate in (current, session):
        candidate.mkdir()
        (candidate / "pyproject.toml").write_text("[project]\n")
    env = _isolated_env(tmp_path)
    if legacy_source == "environment":
        env["CLAUDE_SMART_PLUGIN_ROOT_FOLLOW_SESSION"] = "1"
    else:
        dotenv = tmp_path / ".claude-smart" / ".env"
        dotenv.parent.mkdir()
        dotenv.write_text("export CLAUDE_SMART_PLUGIN_ROOT_FOLLOW_SESSION='1'\n")

    script = LIB.with_name("ensure-plugin-root.sh")
    root = tmp_path / ".reflexio" / "plugin-root"
    for target, extra, expected in (
        (current, (), current),
        (session, (), current),
        (session, ("--force",), session),
    ):
        result = subprocess.run(
            ["bash", str(script), str(target), *extra],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert root.resolve() == expected.resolve()


def test_windows_plugin_root_tracks_cache_junction_metadata(tmp_path: Path) -> None:
    scripts = tmp_path / "plugin" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(
        REPO_ROOT / "plugin" / "scripts" / "ensure-plugin-root.sh",
        scripts / "ensure-plugin-root.sh",
    )
    shutil.copy2(REPO_ROOT / "plugin" / "scripts" / "_lib.sh", scripts / "_lib.sh")
    old_cache = (
        tmp_path
        / ".codex"
        / "plugins"
        / "cache"
        / "reflexioai"
        / "claude-smart"
        / "0.2.47"
    )
    new_cache = (
        tmp_path
        / ".codex"
        / "plugins"
        / "cache"
        / "reflexioai"
        / "claude-smart"
        / "0.2.48"
    )
    for root, name in ((old_cache, "old"), (new_cache, "new")):
        root.mkdir(parents=True)
        (root / "pyproject.toml").write_text(f"[project]\nname='{name}'\n")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _write_executable(fake_bin / "uname", "#!/bin/sh\nprintf 'MINGW64_NT-10.0\\n'\n")
    _write_executable(fake_bin / "cygpath", "#!/bin/sh\nprintf '%s\\n' \"$2\"\n")
    _write_executable(
        fake_bin / "cmd.exe",
        "#!/bin/sh\n"
        '[ "$1" = "//C" ] || exit 2\n'
        "shift\n"
        'case "$1" in\n'
        "  rmdir)\n"
        '    rm -rf "$2"\n'
        "    exit 0\n"
        "    ;;\n"
        "  mklink)\n"
        '    [ "$2" = "//J" ] || exit 3\n'
        '    link="$3"\n'
        '    target="$4"\n'
        '    rm -rf "$link"\n'
        '    mkdir -p "$link"\n'
        '    cp "$target/pyproject.toml" "$link/pyproject.toml"\n'
        '    printf \'%s\\n\' "$target" > "$link/target.txt"\n'
        "    exit 0\n"
        "    ;;\n"
        "esac\n"
        "exit 4\n",
    )
    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"

    first = subprocess.run(
        [
            "/bin/bash",
            str(scripts / "ensure-plugin-root.sh"),
            str(old_cache),
            "--force",
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    second = subprocess.run(
        ["/bin/bash", str(scripts / "ensure-plugin-root.sh"), str(new_cache)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    link = tmp_path / ".reflexio" / "plugin-root"
    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert (tmp_path / ".reflexio" / "plugin-root.txt").read_text().strip() == str(
        new_cache
    )
    assert (link / "target.txt").read_text().strip() == str(new_cache)
    assert "cache-tracking, was" in second.stderr


def test_windows_plugin_root_warns_when_junction_metadata_missing(
    tmp_path: Path,
) -> None:
    scripts = tmp_path / "plugin" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(
        REPO_ROOT / "plugin" / "scripts" / "ensure-plugin-root.sh",
        scripts / "ensure-plugin-root.sh",
    )
    shutil.copy2(REPO_ROOT / "plugin" / "scripts" / "_lib.sh", scripts / "_lib.sh")
    new_root = (
        tmp_path
        / ".codex"
        / "plugins"
        / "cache"
        / "reflexioai"
        / "claude-smart"
        / "0.2.48"
    )
    new_root.mkdir(parents=True)
    (new_root / "pyproject.toml").write_text("[project]\nname='new'\n")
    link = tmp_path / ".reflexio" / "plugin-root"
    link.mkdir(parents=True)
    (link / "pyproject.toml").write_text("[project]\nname='stale'\n")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _write_executable(fake_bin / "uname", "#!/bin/sh\nprintf 'MINGW64_NT-10.0\\n'\n")
    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"

    result = subprocess.run(
        ["/bin/bash", str(scripts / "ensure-plugin-root.sh"), str(new_root)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "plugin-root.txt is missing" in result.stderr
    assert "with --force or delete the occupied path" in result.stderr
    assert not (tmp_path / ".reflexio" / "plugin-root.txt").exists()
    assert (link / "pyproject.toml").read_text() == "[project]\nname='stale'\n"


def test_windows_private_node_current_uses_backup_restore() -> None:
    smart_install = SMART_INSTALL.read_text()

    assert "if claude_smart_is_windows; then" in smart_install
    assert 'old_current="$node_root/current.old.$$"' in smart_install
    assert 'mv "$node_root/current" "$old_current"' in smart_install
    assert 'mv "$install_dir" "$node_root/current"' in smart_install
    assert 'if ! mv "$old_current" "$node_root/current"; then' in smart_install
    assert "could not restore previous private Node.js install" in smart_install
    assert (
        "previous install remains at $old_current for manual recovery" in smart_install
    )
    assert 'rm -rf "$node_root/current" 2>/dev/null || true' not in smart_install


def test_dashboard_build_writes_marker_when_npm_missing(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)
    env["PATH"] = _minimal_path(tmp_path, "dirname", "mkdir", "cat", "uname", "rm")
    result = subprocess.run(
        [
            "/bin/bash",
            "--noprofile",
            "--norc",
            str(REPO_ROOT / "plugin" / "scripts" / "dashboard-build.sh"),
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    marker = tmp_path / ".claude-smart" / "dashboard-unavailable"
    assert result.returncode == 1
    assert marker.is_file()
    assert "npm is not on PATH" in marker.read_text()


def test_dashboard_resumes_startup_after_node_only_repair(tmp_path: Path) -> None:
    root = tmp_path / "plugin"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    (root / "dashboard").mkdir()
    for name in (
        "_lib.sh",
        "dashboard-service.sh",
        "service-cutover-flock.py",
        "service-start-compat.sh",
    ):
        shutil.copy2(LIB.parent / name, scripts)
    private_node = tmp_path / ".claude-smart/node/current/bin"
    private_node.mkdir(parents=True)
    _write_executable(tmp_path / "npm-ready", "#!/bin/sh\nexit 0\n")
    _write_executable(
        scripts / "smart-install.sh",
        "#!/bin/sh\n"
        '[ "$CLAUDE_SMART_INSTALL_PRIVATE_NODE_ONLY" = 1 ] || exit 1\n'
        'mv "$HOME/npm-ready" "$HOME/.claude-smart/node/current/bin/npm"\n',
    )
    _write_executable(
        scripts / "dashboard-build.sh",
        '#!/bin/sh\nprintf "%s\\n" "build resumed" > "$HOME/dashboard-resumed"\n',
    )
    env = _isolated_env(tmp_path)
    env["CLAUDE_SMART_DASHBOARD_AUTOSTART"] = "1"
    env["DASHBOARD_PORT"] = str(_free_port())
    env["PATH"] = _minimal_path(
        tmp_path,
        "awk",
        "bash",
        "cat",
        "date",
        "dirname",
        "env",
        "ln",
        "mkdir",
        "mktemp",
        "mv",
        "nohup",
        "ps",
        "python3",
        "rm",
        "rmdir",
        "setsid",
        "sleep",
        "stat",
        "uname",
    )

    result = subprocess.run(
        ["/bin/bash", str(scripts / "dashboard-service.sh"), "start"],
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )

    assert result.returncode == 0
    _wait_for_file_text(tmp_path / "dashboard-resumed", "build resumed")


def test_codex_hook_ensure_root_tracks_active_plugin_root(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for codex hook wrapper tests")

    local_root = tmp_path / "repo" / "plugin"
    cache_root = (
        tmp_path
        / ".codex"
        / "plugins"
        / "cache"
        / "reflexioai"
        / "claude-smart"
        / "0.2.26"
    )
    local_root.mkdir(parents=True)
    cache_root.mkdir(parents=True)
    (local_root / "pyproject.toml").write_text("[project]\nname='local'\n")
    (cache_root / "pyproject.toml").write_text("[project]\nname='cache'\n")
    reflexio = tmp_path / ".reflexio"
    reflexio.mkdir()
    (reflexio / "plugin-root").symlink_to(local_root, target_is_directory=True)

    env = _isolated_env(tmp_path)
    env["CLAUDE_PLUGIN_ROOT"] = str(cache_root)
    result = subprocess.run(
        [node, str(CODEX_HOOK), "ensure-root"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert (reflexio / "plugin-root").resolve() == cache_root
    assert json.loads(result.stdout) == {"continue": True}


def test_codex_hook_redirects_reflexio_stray_copy_to_stable_root(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for codex hook wrapper tests")

    stray_root = tmp_path / ".reflexio" / "CUsersAliceRepo" / "plugin"
    stable_root = (
        tmp_path
        / ".codex"
        / "plugins"
        / "cache"
        / "reflexioai"
        / "claude-smart"
        / "0.2.42"
    )
    for root in (stray_root, stable_root):
        (root / "scripts").mkdir(parents=True)
        (root / "pyproject.toml").write_text("[project]\nname='claude-smart'\n")

    reflexio = tmp_path / ".reflexio"
    (reflexio / "plugin-root").symlink_to(stable_root, target_is_directory=True)

    env = _isolated_env(tmp_path)
    env["CLAUDE_PLUGIN_ROOT"] = str(stray_root)
    result = subprocess.run(
        [node, str(CODEX_HOOK), "ensure-root"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert (reflexio / "plugin-root").resolve() == stable_root
    assert json.loads(result.stdout) == {"continue": True}
    assert (reflexio / "plugin-root").resolve() != stray_root
    assert (
        "redirecting stray plugin copy"
        in (tmp_path / ".claude-smart" / "backend.log").read_text()
    )


def test_codex_hook_preserves_occupied_plugin_root(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for codex hook wrapper tests")

    plugin_root = (
        tmp_path
        / ".codex"
        / "plugins"
        / "cache"
        / "reflexioai"
        / "claude-smart"
        / "0.2.47"
    )
    plugin_root.mkdir(parents=True)
    (plugin_root / "pyproject.toml").write_text("[project]\nname='claude-smart'\n")
    occupied = tmp_path / ".reflexio" / "plugin-root"
    occupied.mkdir(parents=True)
    sentinel = occupied / "keep.txt"
    sentinel.write_text("keep\n")

    env = _isolated_env(tmp_path)
    env["CLAUDE_PLUGIN_ROOT"] = str(plugin_root)
    result = subprocess.run(
        [node, str(CODEX_HOOK), "ensure-root"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"continue": True}
    assert sentinel.read_text() == "keep\n"
    assert (tmp_path / ".reflexio" / "plugin-root.txt").read_text().strip() == str(
        plugin_root
    )


def test_codex_hook_caps_backend_log_appends(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for codex hook wrapper tests")

    state_dir = tmp_path / ".claude-smart"
    state_dir.mkdir()
    log = state_dir / "backend.log"
    log.write_text("0" * (10_000_000 + 200))

    env = _isolated_env(tmp_path)
    env["PATH"] = ""
    env["CLAUDE_PLUGIN_ROOT"] = str(REPO_ROOT / "plugin")
    result = subprocess.run(
        [node, str(CODEX_HOOK), "backend"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"continue": True}
    assert log.stat().st_size <= 10_000_000


def test_codex_hook_post_tool_fallback_omits_suppress_output(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for codex hook wrapper tests")

    env = _isolated_env(tmp_path)
    env["PATH"] = ""
    root = tmp_path / "unprepared-plugin"
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\nname='claude-smart'\n")
    env["CLAUDE_PLUGIN_ROOT"] = str(root)
    result = subprocess.run(
        [node, str(CODEX_HOOK), "hook", "post-tool"],
        env=env,
        text=True,
        input=json.dumps({"session_id": "s1", "tool_name": "Bash"}),
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "continue": True,
        "systemMessage": "[claude-smart] Prepared Python is missing. Learning skipped "
        "for this hook; check installer status or rerun installation.",
    }


def _prepared_hook_root(tmp_path: Path, body: str) -> Path:
    root = tmp_path / "plugin"
    python = root / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    (root / "pyproject.toml").write_text("[project]\nname='claude-smart'\n")
    _write_executable(python, body)
    return root


def test_codex_hook_reflexio_env_file_overrides_stale_managed_process_env(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for codex hook wrapper tests")

    reflexio_env = tmp_path / ".claude-smart" / ".env"
    reflexio_env.parent.mkdir()
    reflexio_env.write_text(
        'REFLEXIO_URL="https://www.reflexio.ai/"\n'
        'REFLEXIO_API_KEY="rflx-file-secret"\n'
        "CLAUDE_SMART_USE_LOCAL_CLI=file-local\n"
        'CLAUDE_SMART_READ_ONLY="1"\n'
    )
    # Another Reflexio tool's env file: must not reach the Codex hook.
    decoy = tmp_path / ".reflexio" / ".env"
    decoy.parent.mkdir()
    decoy.write_text(
        'REFLEXIO_URL="https://localhost:8081"\nREFLEXIO_API_KEY="rflx-dev"\n'
    )

    root = _prepared_hook_root(
        tmp_path,
        "#!/bin/sh\n"
        'printf \'{"hookSpecificOutput":{"hookEventName":"PostToolUse",'
        '"additionalContext":"%s|%s|%s|%s"}}\\n\' '
        '"$REFLEXIO_URL" "$REFLEXIO_API_KEY" '
        '"$CLAUDE_SMART_USE_LOCAL_CLI" "$CLAUDE_SMART_READ_ONLY"\n',
    )
    env = _isolated_env(tmp_path)
    env["PATH"] = str(root / ".venv" / "bin")
    env["CLAUDE_PLUGIN_ROOT"] = str(root)
    env["REFLEXIO_URL"] = "https://stale.example/"
    env["REFLEXIO_API_KEY"] = "rflx-stale-secret"
    env["CLAUDE_SMART_USE_LOCAL_CLI"] = "env-local"

    result = subprocess.run(
        [node, str(CODEX_HOOK), "hook", "post-tool"],
        env=env,
        text=True,
        input=json.dumps({"session_id": "s1", "tool_name": "Bash"}),
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    parsed = json.loads(result.stdout)
    assert parsed["hookSpecificOutput"]["additionalContext"] == (
        "https://www.reflexio.ai/|rflx-file-secret|env-local|1"
    )
    assert parsed["continue"] is True


def test_codex_hook_normalizer_removes_suppress_output_for_hooks(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for codex hook wrapper tests")

    root = _prepared_hook_root(
        tmp_path,
        "#!/bin/sh\nprintf '%s\\n' '{\"continue\":true,\"suppressOutput\":true}'\n",
    )
    env = _isolated_env(tmp_path)
    env["PATH"] = str(root / ".venv" / "bin")
    env["CLAUDE_PLUGIN_ROOT"] = str(root)
    result = subprocess.run(
        [node, str(CODEX_HOOK), "hook", "post-tool"],
        env=env,
        text=True,
        input=json.dumps({"session_id": "s1", "tool_name": "Bash"}),
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"continue": True}


def test_install_fingerprint_hash_tracks_lib_changes(tmp_path: Path) -> None:
    plugin_root = tmp_path / "plugin"
    scripts = plugin_root / "scripts"
    dashboard = plugin_root / "dashboard"
    scripts.mkdir(parents=True)
    dashboard.mkdir()
    (scripts / "smart-install.sh").write_text("#!/bin/sh\n")
    (scripts / "_lib.sh").write_text("helper=v1\n")
    (plugin_root / "pyproject.toml").write_text("[project]\nname='claude-smart'\n")
    (plugin_root / "uv.lock").write_text("version = 1\n")
    (dashboard / "package.json").write_text("{}\n")
    (dashboard / "package-lock.json").write_text("{}\n")

    env = _isolated_env(tmp_path)
    env["PATH"] = _minimal_path(
        tmp_path,
        "awk",
        "cksum",
        "mktemp",
        "rm",
        "sha256sum",
        "shasum",
        "openssl",
    )
    command = (
        f'. "{LIB}"; claude_smart_install_fingerprint_hash "{plugin_root}" "{scripts}"'
    )
    before = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", command],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    (scripts / "_lib.sh").write_text("helper=v2\n")
    after = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", command],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert before.returncode == 0, before.stderr
    assert after.returncode == 0, after.stderr
    assert before.stdout.strip()
    assert before.stdout != after.stdout


def test_install_private_node_installs_from_verified_archive(tmp_path: Path) -> None:
    dist = _fake_node_dist(tmp_path)
    result = _run_private_node_install(tmp_path, f"file://{dist}")

    assert result.returncode == 0, result.stderr
    current = tmp_path / ".claude-smart" / "node" / "current"
    assert current.exists()
    assert (current / "bin" / "node").exists()
    assert not (tmp_path / ".claude-smart" / "dashboard-unavailable").exists()
    assert not (tmp_path / ".claude-smart" / "install-failed").exists()


def test_node_only_repair_preserves_python_install_failure(tmp_path: Path) -> None:
    failure = tmp_path / ".claude-smart" / "install-failed"
    failure.parent.mkdir()
    diagnostic = "Python dependencies failed to install\nfingerprint=previous\n"
    failure.write_text(diagnostic)
    dist = _fake_node_dist(tmp_path)

    result = _run_private_node_install(tmp_path, f"file://{dist}")

    assert result.returncode == 0, result.stderr
    assert failure.read_text() == diagnostic


def test_install_private_node_checksum_failure_is_dashboard_only(
    tmp_path: Path,
) -> None:
    dist = _fake_node_dist(tmp_path, bad_checksum=True)
    result = _run_private_node_install(tmp_path, f"file://{dist}")

    assert result.returncode == 1
    marker = tmp_path / ".claude-smart" / "dashboard-unavailable"
    assert marker.is_file()
    assert "checksum verification failed" in marker.read_text()
    assert not (tmp_path / ".claude-smart" / "install-failed").exists()


def test_install_private_node_download_failure_is_dashboard_only(
    tmp_path: Path,
) -> None:
    missing_dist = tmp_path / "missing-node-dist"
    result = _run_private_node_install(tmp_path, f"file://{missing_dist}")

    assert result.returncode == 1
    marker = tmp_path / ".claude-smart" / "dashboard-unavailable"
    assert marker.is_file()
    assert "could not download Node.js checksums" in marker.read_text()
    assert not (tmp_path / ".claude-smart" / "install-failed").exists()


@pytest.mark.parametrize("runtime_read_only", [None, "0"])
def test_local_legacy_runtime_flags_migrate_without_connection_keys(
    tmp_path: Path, runtime_read_only: str | None
) -> None:
    legacy = tmp_path / ".reflexio/.env"
    legacy.parent.mkdir()
    original = 'REFLEXIO_URL="http://localhost:8081/"\nREFLEXIO_API_KEY="other-server-key"\nCLAUDE_SMART_READ_ONLY="1"\nCLAUDE_SMART_CLI_TIMEOUT="90"\nCLAUDE_SMART_USE_LOCAL_EMBEDDING=1\n'
    legacy.write_text(original)
    selected = tmp_path / ".claude-smart/.env"
    if runtime_read_only is not None:
        selected.parent.mkdir()
        selected.write_text(f'CLAUDE_SMART_READ_ONLY="{runtime_read_only}"\n')
    result = _run_public_setup(
        tmp_path, "--backend", "local", "--provider", "claude-code"
    )
    assert result.returncode == 0, result.stderr
    text = selected.read_text()
    expected = runtime_read_only if runtime_read_only is not None else "1"
    assert (
        dotenv_values(stream=StringIO(text), interpolate=False).get(
            "CLAUDE_SMART_READ_ONLY"
        )
        == f"{expected}"
    )
    assert (
        dotenv_values(stream=StringIO(text), interpolate=False).get(
            "CLAUDE_SMART_CLI_TIMEOUT"
        )
        == "90"
    )
    assert "other-server-key" not in text
    assert "CLAUDE_SMART_USE_LOCAL_EMBEDDING" not in text
    assert legacy.read_text() == original


def test_legacy_windows_cli_path_keeps_original_backslashes(tmp_path: Path) -> None:
    legacy = tmp_path / ".reflexio/.env"
    legacy.parent.mkdir()
    path = r"C:\Users\Alice\claude.exe"
    legacy.write_text(f'export CLAUDE_SMART_CLI_PATH="{path}"\n')
    # The path is opaque; its filename cannot authorize a learning host.
    result = _run_public_setup(
        tmp_path,
        "--backend",
        "local",
        env_extra={"REFLEXIO_NATIVE_CLI_MODEL": "local-cli/claude-code"},
    )
    assert result.returncode == 0, result.stderr
    env = _isolated_env(tmp_path)
    env.pop("CLAUDE_SMART_CLI_PATH", None)
    loaded = subprocess.run(
        [
            "/bin/bash",
            "-c",
            f'. "{LIB}"; claude_smart_source_reflexio_env; printf "%s" "$CLAUDE_SMART_CLI_PATH"',
        ],
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert loaded.stdout == path


@pytest.mark.parametrize("last_value", ["0", "1"])
def test_legacy_read_only_migration_keeps_last_assignment(
    tmp_path: Path, last_value: str
) -> None:
    legacy = tmp_path / ".reflexio/.env"
    legacy.parent.mkdir()
    first = "0" if last_value == "1" else "1"
    legacy.write_text(
        f'CLAUDE_SMART_READ_ONLY="{first}"\nCLAUDE_SMART_READ_ONLY="{last_value}"\n'
    )
    result = _run_public_setup(
        tmp_path, "--backend", "local", "--provider", "claude-code"
    )
    assert result.returncode == 0, result.stderr
    text = (tmp_path / ".claude-smart/.env").read_text()
    assert text.count("CLAUDE_SMART_READ_ONLY=") == 1
    assert (
        dotenv_values(stream=StringIO(text), interpolate=False).get(
            "CLAUDE_SMART_READ_ONLY"
        )
        == f"{last_value}"
    )


@pytest.mark.parametrize("host", ["claude-code", "codex"])
def test_status_distinguishes_install_from_account_scoped_observations(
    tmp_path: Path, host: str
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    inventory = [{"id": "claude-smart@reflexioai", "version": "9.0.0", "enabled": True}]
    if host == "codex":
        inventory = {"installed": inventory}
    cli = fake_bin / ("codex" if host == "codex" else "claude")
    _write_executable(
        cli, "#!/bin/sh\ncat <<'JSON'\n" + json.dumps(inventory) + "\nJSON\n"
    )
    account = tmp_path / "account home"
    log = tmp_path / "hook.log"
    base = {"host": host, "event": "stop", "ts": 123, "codex_home": str(account)}
    records = [
        {**base, "session_id": "existing-session", "plugin_version": "8.0.0"},
        {
            **base,
            "host": "opencode",
            "session_id": "other-host",
            "plugin_version": "7.0.0",
        },
        {**base, "session_id": "internal-session", "internal_skipped": True},
        {
            **base,
            "session_id": "existing-session",
            "event": "publish-result",
            "plugin_version": "bogus",
        },
    ]
    if host == "codex":
        records.append(
            {
                **base,
                "session_id": "other-account",
                "codex_home": str(tmp_path / "other"),
            }
        )
        records.append({"host": host, "session_id": "legacy-unattributed"})
    log.write_text("\n".join(json.dumps(row) for row in records) + "\npartial-json")
    env = _isolated_env(tmp_path)
    env.update(CODEX_HOME=str(account), CLAUDE_SMART_STATE_DIR=str(tmp_path))
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    result = subprocess.run(
        [node, str(NODE_INSTALLER), "status", "--host", host],
        check=False,
        env=env,
        capture_output=True,
        text=True,
        timeout=40,
    )
    assert result.returncode == 0, result.stderr
    assert "Installed version: 9.0.0" in result.stdout
    assert "existing-session: 8.0.0" in result.stdout
    assert "sessions may have ended" in result.stdout
    for excluded in [
        "other-host",
        "internal-session",
        "other-account",
        "legacy-unattributed",
        "bogus",
    ]:
        assert excluded not in result.stdout
    assert not (tmp_path / ".codex").exists()
    cli.write_text("#!/bin/sh\nexit 1\n")
    log.unlink()
    result = subprocess.run(
        [node, str(NODE_INSTALLER), "status", "--host", host],
        check=False,
        env=env,
        capture_output=True,
        text=True,
        timeout=40,
    )
    assert result.returncode == 0
    assert "unknown (host inventory unavailable)" in result.stdout
    assert "Active version is unknown" in result.stdout


_DISABLED_HOOK_CONFIG = """\
model = "gpt-6"

[hooks.state]

[hooks.state."claude-smart@reflexioai:hooks/codex-hooks.json:session_start:0:3"]
enabled = true
trusted_hash = "sha256:aaa"

[hooks.state."claude-smart@reflexioai:hooks/codex-hooks.json:user_prompt_submit:0:0"]
enabled = false
trusted_hash = "sha256:bbb"

[hooks.state."other@market:hooks/hooks.json:stop:0:0"]
enabled = false

[hooks.state.inline]
"claude-smart@reflexioai:hooks/codex-hooks.json:pre_tool_use:0:0" = { enabled = false }

[features]
enabled = false
"""


def test_codex_status_warns_about_disabled_claude_smart_hooks_read_only(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _write_executable(fake_bin / "codex", "#!/bin/sh\nexit 1\n")
    account = tmp_path / "account home"
    account.mkdir()
    config = account / "config.toml"
    config.write_text(_DISABLED_HOOK_CONFIG)
    before = config.read_bytes()
    env = _isolated_env(tmp_path)
    env.update(CODEX_HOME=str(account))
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"

    def status() -> str:
        result = subprocess.run(
            [node, str(NODE_INSTALLER), "status", "--host", "codex"],
            env=env,
            capture_output=True,
            text=True,
            timeout=40,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    out = status()

    assert config.read_bytes() == before
    assert "1 claude-smart Codex hook is disabled" in out
    assert (
        "claude-smart@reflexioai:hooks/codex-hooks.json:user_prompt_submit:0:0 "
        "(user_prompt_submit)"
    ) in out
    assert "session_start" not in out
    assert "other@market" not in out
    assert "/hooks" in out and "enabled = true" in out

    config.write_text(
        _DISABLED_HOOK_CONFIG.replace("enabled = false", "enabled = true")
    )
    assert "disabled" not in status()
    config.unlink()
    assert "disabled" not in status()


def test_disabled_codex_hooks_reads_section_and_inline_forms(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required")
    config = tmp_path / "config.toml"
    config.write_text(
        _DISABLED_HOOK_CONFIG.replace("[hooks.state.inline]\n", "[hooks.state]\n")
    )
    script = (
        "const m = require(process.argv[1]);"
        "process.stdout.write(JSON.stringify(m.disabledCodexHooks(process.argv[2])));"
    )
    result = subprocess.run(
        [node, "-e", script, str(NODE_INSTALLER), str(config)],
        env=_isolated_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=40,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [
        "claude-smart@reflexioai:hooks/codex-hooks.json:pre_tool_use:0:0",
        "claude-smart@reflexioai:hooks/codex-hooks.json:user_prompt_submit:0:0",
    ]


def test_runtime_metadata_uses_codex_account_home(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)
    env["CODEX_HOME"] = str(tmp_path / "account home")
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from claude_smart import runtime; runtime.set_host('codex'); print(runtime.plugin_metadata()['codex_home'])",
        ],
        check=False,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(tmp_path / "account home")


def test_codex_fallback_discovery_stays_in_selected_account(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required")
    account = tmp_path / "account home"
    selected = account / "plugins" / "cache" / "reflexioai" / "claude-smart" / "1.0.0"
    other = (
        tmp_path
        / ".codex"
        / "plugins"
        / "cache"
        / "reflexioai"
        / "claude-smart"
        / "9.0.0"
    )
    for root in [selected, other]:
        root.mkdir(parents=True)
        (root / "pyproject.toml").write_text("[project]\nname='test-runtime'\n")
    env = _isolated_env(tmp_path)
    env["CODEX_HOME"] = str(account)
    for key in ["CLAUDE_PLUGIN_ROOT", "PLUGIN_ROOT", "_R"]:
        env.pop(key, None)
    result = subprocess.run(
        [
            "/bin/sh",
            "-c",
            '. "$1"; printf "%s\\n" "$PLUGIN_ROOT"',
            "sh",
            str(REPO_ROOT / "plugin" / "scripts" / "_codex_env.sh"),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == str(selected)
    wrapper = tmp_path / "detached-scripts" / "codex-hook.js"
    wrapper.parent.mkdir()
    shutil.copy2(CODEX_HOOK, wrapper)
    result = subprocess.run(
        [node, str(wrapper), "ensure-root"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout) == {"continue": True}
    assert (tmp_path / ".reflexio" / "plugin-root").resolve() == selected


@pytest.mark.parametrize("account_form", ["direct", "symlink", "trailing-slash"])
def test_shell_recovery_and_tracking_use_codex_account(
    tmp_path: Path, account_form: str
) -> None:
    account = tmp_path / "account home"
    cache = account / "plugins" / "cache" / "reflexioai" / "claude-smart"
    old, new = cache / "1.0.0", cache / "2.0.0"
    stray = tmp_path / ".reflexio" / "stray" / "plugin"
    for root in [old, new, stray]:
        (root / "scripts").mkdir(parents=True)
        (root / "pyproject.toml").write_text("[project]\nname='runtime'\n")
    env = _isolated_env(tmp_path)
    selected_home = account
    if account_form == "symlink":
        selected_home = tmp_path / "account alias with spaces"
        selected_home.symlink_to(account, target_is_directory=True)
    env["CODEX_HOME"] = str(selected_home) + (
        "/" if account_form == "trailing-slash" else ""
    )
    # A recovery fallback must search this account rather than ~/.codex.
    result = subprocess.run(
        [
            "/bin/bash",
            "--noprofile",
            "--norc",
            "-c",
            '. "$1"; claude_smart_stable_plugin_root_for_session_copy "$2"',
            "bash",
            str(LIB),
            str(stray),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() in {str(old), str(new)}
    link = tmp_path / ".reflexio" / "plugin-root"
    link.symlink_to(old)
    result = subprocess.run(
        [
            "/bin/bash",
            str(REPO_ROOT / "plugin" / "scripts" / "ensure-plugin-root.sh"),
            str(
                selected_home
                / "plugins"
                / "cache"
                / "reflexioai"
                / "claude-smart"
                / "2.0.0"
            ),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert link.resolve() == new
    assert "cache-tracking" in result.stderr


@pytest.mark.parametrize(
    "selection", ["default", "saved", "process", "symlink", "relative", "new-parent"]
)
def test_hook_and_status_use_the_same_session_log(
    tmp_path: Path, selection: str
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required")
    account = tmp_path / ".claude-smart"
    account.mkdir()
    saved = tmp_path / "saved sessions"
    process = tmp_path / "process sessions"
    if selection == "symlink":
        if os.name == "nt":
            pytest.skip("POSIX symlink traversal semantics")
        nested = tmp_path / "other" / "nested"
        nested.mkdir(parents=True)
        link = account / "link"
        try:
            link.symlink_to(nested, target_is_directory=True)
        except OSError:
            pytest.skip("symlink creation unavailable")
        saved = link / ".."
    if selection == "new-parent":
        saved = tmp_path / "missing" / ".." / "sessions"
    previous = tmp_path / "previous-hook.log"
    previous.write_text("previous log")
    env = _isolated_env(tmp_path)
    env["PYTHONPATH"] = str(REPO_ROOT / "plugin" / "src")
    env["CLAUDE_SMART_HOOK_LOG"] = str(previous)
    env["CLAUDE_SMART_STATE_DIR"] = str(process) if selection == "process" else ""
    if selection != "default":
        saved_value = "relative-sessions" if selection == "relative" else saved
        (account / ".env").write_text(
            f'CLAUDE_SMART_STATE_DIR=""\nCLAUDE_SMART_STATE_DIR="{saved_value}"\n'
            f'CLAUDE_SMART_STATE_DIR="{tmp_path / "unused"}"\n',
            encoding="utf-8",
        )
    expected = {"default": account, "relative": account, "process": process}.get(
        selection, saved
    )
    if os.name == "nt":
        expected = account
        # This subprocess has its own USERPROFILE under tmp_path.
        env.pop("PYTEST_CURRENT_TEST", None)
    hook_cwd = tmp_path / "hook-cwd"
    hook_cwd.mkdir()
    hook = subprocess.run(
        [sys.executable, "-m", "claude_smart.hook", "opencode", "test-observation"],
        cwd=hook_cwd,
        env=env,
        input=json.dumps({"session_id": "current-observation", "cwd": str(tmp_path)}),
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert hook.returncode == 0, hook.stderr
    log = expected / "hook.log"
    assert json.loads(log.read_text())["session_id"] == "current-observation"
    assert previous.read_text() == "previous log"
    assert not (tmp_path / "hook.log").exists()
    assert not (hook_cwd / "relative-sessions" / "hook.log").exists()
    for other in {account, saved, process} - {expected}:
        assert not (other / "hook.log").exists()

    status = subprocess.run(
        [node, str(NODE_INSTALLER), "status", "--host", "opencode"],
        cwd=tmp_path,
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert status.returncode == 0, status.stderr
    assert "current-observation:" in status.stdout

    if expected != account:
        (account / "hook.log").write_text(
            json.dumps(
                {
                    "host": "opencode",
                    "session_id": "older-account-observation",
                    "plugin_version": "1.0.0",
                    "event": "test-observation",
                    "ts": 1,
                }
            )
            + "\n",
            encoding="utf-8",
        )
        status = subprocess.run(
            [node, str(NODE_INSTALLER), "status", "--host", "opencode"],
            cwd=tmp_path,
            env=env,
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert status.returncode == 0, status.stderr
        session_history, account_history = status.stdout.split(
            "Default account-log hook observations:", 1
        )
        assert "current-observation:" in session_history
        assert "older-account-observation:" not in session_history
        assert "older-account-observation: 1.0.0" in account_history
        assert "current-observation:" not in account_history


@pytest.mark.parametrize("settings_kind", ["directory", "fifo"])
def test_status_uses_account_log_when_settings_are_not_regular(
    tmp_path: Path, settings_kind: str
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required")
    account = tmp_path / ".claude-smart"
    account.mkdir()
    settings = account / ".env"
    if settings_kind == "directory":
        settings.mkdir()
    elif hasattr(os, "mkfifo"):
        os.mkfifo(settings)
    else:
        pytest.skip("FIFO unavailable")
    (account / "hook.log").write_text(
        json.dumps({"host": "opencode", "session_id": "account-observation"}) + "\n"
    )
    env = _isolated_env(tmp_path)
    env.pop("CLAUDE_SMART_STATE_DIR", None)
    result = subprocess.run(
        [node, str(NODE_INSTALLER), "status", "--host", "opencode"],
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert "account-observation:" in result.stdout


@pytest.mark.skipif(os.name == "nt", reason="POSIX session logs")
@pytest.mark.parametrize("kind", ["fifo", "symlink", "hardlink"])
def test_status_ignores_nonprivate_log_paths(tmp_path: Path, kind: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _write_executable(fake_bin / "claude", "#!/bin/sh\nprintf '[]\\n'\n")
    log = tmp_path / "hook.log"
    if kind == "fifo":
        os.mkfifo(log)
    else:
        other = tmp_path / "other.log"
        other.write_text(
            json.dumps({"host": "claude-code", "session_id": "foreign"}) + "\n"
        )
        if kind == "symlink":
            log.symlink_to(other)
        else:
            os.link(other, log)
    env = _isolated_env(tmp_path)
    env["CLAUDE_SMART_STATE_DIR"] = str(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    result = subprocess.run(
        [node, str(NODE_INSTALLER), "status"],
        check=False,
        env=env,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert "Installed version: not installed" in result.stdout
    assert "foreign:" not in result.stdout
    assert (
        "None recorded in this log for this host/account. Active version is unknown."
        in result.stdout
    )


@pytest.mark.parametrize("foreign_only", [False, True])
def test_status_attributes_each_claude_registration_to_its_scope(
    tmp_path: Path, foreign_only: bool
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required")
    foreign = tmp_path / "other project"
    current = tmp_path / "current project"
    current.mkdir()
    inventory = [
        {
            "id": "claude-smart@reflexioai",
            "version": "1.0.0",
            "scope": "project",
            "projectPath": str(foreign),
            "enabled": False,
        }
    ]
    if not foreign_only:
        inventory.extend(
            [
                {
                    "id": "claude-smart@reflexioai",
                    "version": "2.0.0",
                    "scope": "project",
                    "projectPath": str(current),
                    "enabled": True,
                },
                {
                    "id": "claude-smart@reflexioai",
                    "version": "3.0.0",
                    "scope": "user",
                    "enabled": True,
                },
            ]
        )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _write_executable(
        fake_bin / "claude",
        "#!/bin/sh\ncat <<'JSON'\n" + json.dumps(inventory) + "\nJSON\n",
    )
    env = _isolated_env(tmp_path)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    result = subprocess.run(
        [node, str(NODE_INSTALLER), "status"],
        check=False,
        cwd=current,
        env=env,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert "session activation is unknown" in result.stdout
    assert (
        f"Installed version: 1.0.0 (scope: project, project: {foreign}, enabled: false)"
        in result.stdout
    )
    assert result.stdout.count("Installed version:") == len(inventory)
    assert "Plugin is disabled in the host." not in result.stdout
    if not foreign_only:
        assert (
            f"Installed version: 2.0.0 (scope: project, project: {current}, enabled: true)"
            in result.stdout
        )
        assert "Installed version: 3.0.0 (scope: user, enabled: true)" in result.stdout


@pytest.mark.parametrize("saved", [None, "0", "4300"])
@pytest.mark.parametrize("exported", [None, "9000"])
def test_local_install_preserves_canonical_retention_budget(
    tmp_path, monkeypatch, saved, exported
):
    from importlib.metadata import distribution

    monkeypatch.setenv("REFLEXIO_ROW_LIMIT_INTERACTIONS", "123456")
    _plugin_root, installer, env = _prepare_smart_install_sync_fixture(
        tmp_path, mode="fresh"
    )
    selected = tmp_path / ".claude-smart/.env"
    selected.parent.mkdir(exist_ok=True)
    original = "# keep policy\nUNKNOWN=keep\n"
    if saved is not None:
        original += f"REFLEXIO_ROW_LIMIT_INTERACTIONS={saved}\n"
    selected.write_text(original)
    if exported is not None:
        env["REFLEXIO_ROW_LIMIT_INTERACTIONS"] = exported
    result = _run_smart_install(installer, env)
    assert result.returncode == 0, result.stderr
    stored = saved if saved is not None else exported or "500"
    text = selected.read_text()
    assert original.strip() in text
    assert text.count("REFLEXIO_ROW_LIMIT_INTERACTIONS=") == 1
    assert f"REFLEXIO_ROW_LIMIT_INTERACTIONS={stored}" in text
    backend = (REPO_ROOT / "plugin/scripts/backend-service.sh").read_text()
    assert "INTERACTION_CLEANUP_THRESHOLD" not in backend
    assert "INTERACTION_CLEANUP_DELETE_COUNT" not in backend
    # Execute both real SDK policies, without starting compute or services.
    probe = (
        "from reflexio.cli.env_loader import block_implicit_dotenv_walkup, load_reflexio_env; "
        "block_implicit_dotenv_walkup(); load_reflexio_env(); "
        "from reflexio.server.services.storage.retention import get_row_retention_limits; "
        "print(get_row_retention_limits()['interactions'])"
    )
    for sdk in (
        REPO_ROOT / "plugin/vendor/reflexio",
        Path(str(distribution("reflexio-ai").locate_file(""))),
    ):
        probe_env = {
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "PYTHONPATH": str(sdk),
            "REFLEXIO_ENV_FILE": str(selected),
        }
        if exported is not None:
            probe_env["REFLEXIO_ROW_LIMIT_INTERACTIONS"] = exported
        checked = subprocess.run(
            [sys.executable, "-P", "-c", probe],
            env=probe_env,
            cwd=tmp_path,
            text=True,
            capture_output=True,
            check=False,
            timeout=30,
        )
        assert checked.returncode == 0, checked.stderr
        assert checked.stdout.strip().splitlines()[-1] == (exported or stored)


@pytest.mark.parametrize(
    "installer", ["node-codex", "node-opencode", "python", "guide", "smart-install"]
)
@pytest.mark.parametrize(
    "assignment",
    [
        None,
        "REFLEXIO_ROW_LIMIT_INTERACTIONS=0",
        "REFLEXIO_ROW_LIMIT_INTERACTIONS=4300",
        "REFLEXIO_ROW_LIMIT_INTERACTIONS = 0",
        "  REFLEXIO_ROW_LIMIT_INTERACTIONS=4300",
        '  export REFLEXIO_ROW_LIMIT_INTERACTIONS = "0"',
    ],
)
@pytest.mark.parametrize("exported", [None, "9000"])
def test_local_retention_defaults_preserve_dotenv_policy_across_installers(
    tmp_path, monkeypatch, installer, assignment, exported
):

    from claude_smart.env_config import parse_env_line, repair_bootstrap_env
    from dotenv import dotenv_values

    selected = tmp_path / ".claude-smart/.env"
    selected.parent.mkdir()
    original = "# policy\nUNKNOWN=keep\n" + (
        assignment + "\n" if assignment is not None else ""
    )
    selected.write_text(original)
    monkeypatch.setenv("REFLEXIO_ROW_LIMIT_INTERACTIONS", "123456")
    env = _isolated_env(tmp_path)
    if exported is not None:
        env["REFLEXIO_ROW_LIMIT_INTERACTIONS"] = exported
    if installer.startswith("node-"):
        from tests.test_update_lifecycle import _fixture, _run

        host = installer.removeprefix("node-")
        package, _runtime, uv, env = _fixture(tmp_path, host, installed=False)
        _write_bootstrap_uv(uv, mode="fresh")
        selected.write_text(
            'REFLEXIO_URL="http://localhost:8071/"\nREFLEXIO_API_KEY=""\nCLAUDE_SMART_READ_ONLY="0"\nCLAUDE_SMART_LEARNING_PROVIDER="codex"\n'
            + original
        )
        if exported is not None:
            env["REFLEXIO_ROW_LIMIT_INTERACTIONS"] = exported
        result = _run(tmp_path, package, host, env)
    elif installer == "python":
        if exported is None:
            monkeypatch.delenv("REFLEXIO_ROW_LIMIT_INTERACTIONS", raising=False)
        else:
            monkeypatch.setenv("REFLEXIO_ROW_LIMIT_INTERACTIONS", exported)
        repair_bootstrap_env(selected)
        result = subprocess.CompletedProcess([], 0, "", "")
    elif installer == "guide":
        if exported is None:
            monkeypatch.delenv("REFLEXIO_ROW_LIMIT_INTERACTIONS", raising=False)
        else:
            monkeypatch.setenv("REFLEXIO_ROW_LIMIT_INTERACTIONS", exported)
        result = _run_public_setup(
            tmp_path,
            "--backend",
            "local",
            "--provider",
            "claude-code",
            env_extra={"REFLEXIO_ROW_LIMIT_INTERACTIONS": exported}
            if exported
            else None,
        )
    else:
        # This fixture prepares only its plugin/toolchain, retaining our saved policy.
        _root, script, env = _prepare_smart_install_sync_fixture(tmp_path, mode="fresh")
        if exported is not None:
            env["REFLEXIO_ROW_LIMIT_INTERACTIONS"] = exported
        result = _run_smart_install(script, env)
    assert result.returncode == 0, result.stderr
    text = selected.read_text()
    assert original.strip() in text
    parsed = [parse_env_line(line) for line in text.splitlines()]
    caps = [
        value
        for pair in parsed
        if pair is not None
        for key, value in [pair]
        if key == "REFLEXIO_ROW_LIMIT_INTERACTIONS"
    ]
    assert len(caps) == 1
    expected = (
        dotenv_values(stream=StringIO(original)).get("REFLEXIO_ROW_LIMIT_INTERACTIONS")
        if assignment is not None
        else exported or "500"
    )
    assert caps == [expected]
    assert dotenv_values(selected)["REFLEXIO_ROW_LIMIT_INTERACTIONS"] == expected


def test_smart_install_busy_settings_is_transient_without_failure_or_success_marker(
    tmp_path: Path,
) -> None:
    import filelock

    _root, script, env = _prepare_smart_install_sync_fixture(tmp_path, mode="fresh")
    env["CLAUDE_SMART_DEFER_SERVICES"] = "1"
    selected = tmp_path / ".claude-smart/.env"
    selected.parent.mkdir()
    original = "ORIGINAL=keep\n"
    selected.write_text(original)
    native = filelock.WindowsFileLock if os.name == "nt" else filelock.UnixFileLock
    with native(
        str(selected) + ".lock",
        timeout=0,
        mode=0o600,
        fallback_to_soft=False,
        preserve_lock_file=True,
    ):
        result = subprocess.run(
            ["/bin/bash", str(script)],
            check=False,
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
        )
    assert result.returncode == 75
    assert "busy" in result.stderr
    assert result.stdout == ""
    assert selected.read_text() == original
    assert not (selected.parent / "install-failed").exists()
    assert not (selected.parent / "install-complete").exists()


def test_smart_install_invalid_settings_preserves_bytes_and_reports_failure(
    tmp_path: Path,
) -> None:
    _root, script, env = _prepare_smart_install_sync_fixture(tmp_path, mode="fresh")
    env["CLAUDE_SMART_DEFER_SERVICES"] = "1"
    selected = tmp_path / ".claude-smart/.env"
    selected.parent.mkdir()
    original = b"SECRET=fake-secret\xff\n"
    selected.write_bytes(original)
    result = subprocess.run(
        ["/bin/bash", str(script)],
        check=False,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert selected.read_bytes() == original
    assert (selected.parent / "install-failed").exists()
    assert not (selected.parent / "install-complete").exists()
    assert "fake-secret" not in result.stdout + result.stderr


def test_smart_install_observes_connection_changes_during_preparation(
    tmp_path: Path,
) -> None:
    _root, script, env = _prepare_smart_install_sync_fixture(tmp_path, mode="fresh")
    env["CLAUDE_SMART_DEFER_SERVICES"] = "1"
    selected = tmp_path / ".claude-smart/.env"
    selected.parent.mkdir()
    selected.write_text(
        'REFLEXIO_URL="https://old.example/"\nREFLEXIO_API_KEY="old-secret"\n'
    )
    # A separate dependency-preparation process represents an edit during the
    # long prepare phase. The repair must read this state, not a sourced snapshot.
    replacement = 'CLAUDE_SMART_HOST=opencode\nCLAUDE_SMART_READ_ONLY="1"\nREFLEXIO_ROW_LIMIT_INTERACTIONS=0\n'
    uv = tmp_path / "bin/uv"
    real = uv.with_name("uv-preparation")
    uv.rename(real)
    _write_executable(
        uv,
        '#!/bin/sh\nif [ "$1" = sync ]; then\n'
        + f"  printf %s {shlex.quote(replacement)} > {shlex.quote(str(selected))}\n"
        + f'fi\nexec {shlex.quote(str(real))} "$@"\n',
    )
    result = subprocess.run(
        ["/bin/bash", str(script)],
        check=False,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert not (selected.parent / "install-failed").exists()
    assert selected.read_text().startswith(replacement)
    assert "CLAUDE_SMART_USE_LOCAL_CLI=" not in selected.read_text()
    assert "REFLEXIO_NATIVE_CLI_MODEL=" not in selected.read_text()
    assert "old-secret" not in result.stdout + result.stderr + selected.read_text()


def test_smart_install_fast_success_still_repairs_a_missing_history_cap(
    tmp_path: Path,
) -> None:
    _root, script, env = _prepare_smart_install_sync_fixture(tmp_path, mode="fresh")
    env.update(
        CLAUDE_SMART_DEFER_SERVICES="1",
        CLAUDE_SMART_NODE_BASE_URL=(tmp_path / "offline-only").as_uri(),
    )
    command = ["/bin/bash", str(script)]
    first = subprocess.run(
        command, check=False, env=env, text=True, capture_output=True, timeout=30
    )
    assert first.returncode == 0, first.stderr
    selected = tmp_path / ".claude-smart/.env"
    text = selected.read_text()
    assert "REFLEXIO_ROW_LIMIT_INTERACTIONS=500\n" in text
    selected.write_text(text.replace("REFLEXIO_ROW_LIMIT_INTERACTIONS=500\n", ""))
    second = subprocess.run(
        command, check=False, env=env, text=True, capture_output=True, timeout=30
    )
    assert second.returncode == 0, second.stderr
    assert "REFLEXIO_ROW_LIMIT_INTERACTIONS=500\n" in selected.read_text()
    assert not (selected.parent / "install-failed").exists()


@pytest.mark.parametrize("entrypoint", ["dashboard-service.sh", "dashboard-build.sh"])
def test_prepared_dashboard_repair_does_not_mutate_generation(tmp_path, entrypoint):
    root = tmp_path / "plugin"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    (root / "dashboard").mkdir()
    (root / "guide-prepared-runtime").write_text("runtime-AbCd12")
    for name in (
        "_lib.sh",
        "service-cutover-flock.py",
        "service-start-compat.sh",
        entrypoint,
    ):
        shutil.copy2(LIB.with_name(name), scripts / name)
    env = _isolated_env(tmp_path)
    login_probe = _trace_login_shell(tmp_path, env)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        env["DASHBOARD_PORT"] = str(listener.getsockname()[1])
    result = subprocess.run(
        ["bash", str(scripts / entrypoint), "start"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    if entrypoint == "dashboard-service.sh":
        assert result.returncode == 0, result.stderr
        diagnostic = (tmp_path / ".claude-smart/dashboard-unavailable").read_text()
    else:
        assert result.returncode == 1
        diagnostic = result.stderr
        assert not login_probe.exists()
    assert "npx claude-smart setup" in diagnostic
    assert not list((root / "dashboard").iterdir())


@pytest.mark.parametrize(
    ("custom_port", "expected_port"), [(None, 3001), ("13401", 13401)]
)
def test_dashboard_opener_and_service_use_the_same_port(
    tmp_path: Path, custom_port: str | None, expected_port: int
) -> None:
    scripts = tmp_path / "plugin" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("_lib.sh", "dashboard-service.sh", "dashboard-open.sh"):
        shutil.copy2(LIB.with_name(name), scripts / name)
    _write_executable(
        scripts / "backend-service.sh",
        '#!/bin/sh\n[ "$1" != status ] || echo "running on http://localhost:8071"\n',
    )

    bins = tmp_path / "bin"
    bins.mkdir()
    _write_executable(
        bins / "curl",
        "#!/bin/sh\n"
        "for arg; do\n"
        '  if [ "$arg" = "http://127.0.0.1:$EXPECTED_DASHBOARD_PORT/api/health" ]; then\n'
        '    printf "x-claude-smart-dashboard: yes\\n"\n'
        "    exit 0\n"
        "  fi\n"
        "done\n"
        "exit 22\n",
    )
    _write_executable(bins / "sleep", "#!/bin/sh\nexit 0\n")
    for python in ("py", "python", "python3"):
        _write_executable(
            bins / python,
            '#!/bin/sh\n[ "$1" = "-V" ] || printf "%s\\n" "$*" > "$BROWSER_LOG"\n',
        )

    env = _isolated_env(tmp_path)
    env.pop("DASHBOARD_PORT", None)
    env.update(
        PATH=f"{bins}{os.pathsep}{env['PATH']}",
        PORT="13402",
        EXPECTED_DASHBOARD_PORT=str(expected_port),
        BROWSER_LOG=str(tmp_path / "browser.log"),
        SHELL="",
    )
    if custom_port is not None:
        env["DASHBOARD_PORT"] = custom_port
    result = subprocess.run(
        ["bash", str(scripts / "dashboard-open.sh")],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    url = f"http://localhost:{expected_port}"
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"dashboard: running on {url}" in result.stdout
    assert (tmp_path / "browser.log").read_text().strip().endswith(url)


@pytest.mark.parametrize("launcher", ["missing", "broken", "ready"])
def test_prepared_dashboard_preflight_checks_the_actual_launcher(tmp_path, launcher):
    root = tmp_path / "plugin"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    build = root / "dashboard/.next"
    build.mkdir(parents=True)
    (build / "BUILD_ID").write_text("prepared-test-build")
    (root / "guide-prepared-runtime").write_text("runtime-AbCd12")
    for name in ("_lib.sh", "dashboard-service.sh"):
        shutil.copy2(LIB.with_name(name), scripts / name)
    if launcher != "missing":
        binary = root / "dashboard/node_modules/.bin/next"
        binary.parent.mkdir(parents=True)
        exit_code = 0 if launcher == "ready" else 33
        binary.write_text(f"#!/bin/sh\nexit {exit_code}\n")
        binary.chmod(0o700)
    env = _isolated_env(tmp_path)
    env["CLAUDE_SMART_DASHBOARD_AUTOSTART"] = "1"
    result = subprocess.run(
        ["bash", str(scripts / "dashboard-service.sh"), "preflight"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    if launcher == "ready":
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode == 1, result.stderr
        assert "npx claude-smart setup" in result.stderr
