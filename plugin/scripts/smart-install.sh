#!/usr/bin/env bash
# Prepare the plugin Python runtime, repair only missing local defaults,
# then verify and start the selected services. Connection selection belongs
# to the npm installer; dependency repair never retargets saved endpoints.
#
# On failure, writes the reason to ~/.claude-smart/install-failed so
# hook_entry.sh can short-circuit and surface a user-visible message
# instead of silently no-op'ing every session.
set -eu

HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=_lib.sh
. "$HERE/_lib.sh"
PLUGIN_ROOT="$(cd "$HERE/.." && pwd)"
if [ -f "$PLUGIN_ROOT/guide-prepared-runtime" ]; then
  echo "[claude-smart] Rerun npx claude-smart setup to replace this prepared runtime." >&2
  exit 1
fi
claude_smart_reexec_stable_plugin_root_if_needed "$PLUGIN_ROOT" "smart-install.sh" "$@"
claude_smart_append_service_paths "$PLUGIN_ROOT"
claude_smart_prepend_astral_bins
claude_smart_prepend_node_bins
REPO_ROOT="$(cd "$HERE/../.." && pwd)"

MARKER_DIR="$HOME/.claude-smart"
FAILURE_MARKER="$MARKER_DIR/install-failed"
SUCCESS_MARKER="$MARKER_DIR/install-complete"
INSTALL_LOCK="$MARKER_DIR/install.lock"
INSTALL_REAP_LOCK="$MARKER_DIR/install.lock.reap"
mkdir -p "$MARKER_DIR"

remove_stale_install_lock() {
  local expected current

  expected="$1"
  if ! mkdir "$INSTALL_REAP_LOCK" 2>/dev/null; then
    sleep 1
    return 0
  fi
  current="$(cat "$INSTALL_LOCK" 2>/dev/null || true)"
  if [ "$current" = "$expected" ]; then
    rm -f "$INSTALL_LOCK"
  fi
  rmdir "$INSTALL_REAP_LOCK" 2>/dev/null || true
}

acquire_install_lock() {
  local lock_pid

  if command -v flock >/dev/null 2>&1; then
    exec 9>"$INSTALL_LOCK"
    if ! flock 9; then
      echo "[claude-smart] install lock failed; continuing without serialization" >&2
      claude_smart_emit_continue
      exit 0
    fi
    return 0
  fi

  while ! ( set -C; printf '%s\n' "$$" > "$INSTALL_LOCK" ) 2>/dev/null; do
    lock_pid="$(cat "$INSTALL_LOCK" 2>/dev/null || true)"
    case "$lock_pid" in
      ''|*[!0-9]*)
        remove_stale_install_lock "$lock_pid"
        ;;
      *)
        if kill -0 "$lock_pid" 2>/dev/null; then
          sleep 1
        else
          remove_stale_install_lock "$lock_pid"
        fi
        ;;
    esac
  done
  trap '[ "$(cat "$INSTALL_LOCK" 2>/dev/null || true)" = "$$" ] && rm -f "$INSTALL_LOCK" || true' EXIT
}

# Serialize concurrent installer runs (SessionStart hook + slash-command
# self-heal can both invoke this script). Wait for the active installer
# rather than returning early, otherwise callers can re-check uv before
# the first install has finished and report a false missing-dependency error.
acquire_install_lock

if [ "${CLAUDE_SMART_INSTALL_PRIVATE_NODE_ONLY:-}" != "1" ]; then
  rm -f "$FAILURE_MARKER"
fi

write_failure() {
  local reason fp_hash
  reason="$1"
  fp_hash="$(claude_smart_install_fingerprint_hash "$PLUGIN_ROOT" "$HERE" 2>/dev/null || true)"
  # bin/claude-smart.js reads this marker too: first line is the user-facing
  # failure reason, and fingerprint=... marks which install attempt produced it.
  {
    printf '%s\n' "$reason"
    if [ -n "$fp_hash" ]; then
      printf 'fingerprint=%s\n' "$fp_hash"
    fi
  } > "$FAILURE_MARKER"
  rm -f "$SUCCESS_MARKER"
  echo "[claude-smart] install failed: $reason" >&2
  claude_smart_emit_continue
  exit 0
}

verify_windows_local_embedding_runtime() {
  claude_smart_is_windows || return 0
  local ownership
  if claude_smart_reflexio_url_is_remote || claude_smart_reflexio_url_is_custom_local; then
    return 0
  fi
  claude_smart_prepare_backend_import_context "$PLUGIN_ROOT"
  if ! ownership="$(cd "$PLUGIN_ROOT" && PYTHONPATH="$backend_pythonpath" \
    REFLEXIO_ENV_FILE="$HOME/.claude-smart/.env" \
    "$backend_python" "$HERE/backend-inference-owner.py")"; then
    write_failure "Unable to determine inference ownership; resolve the SDK startup error before retrying."
  fi
  ownership="${ownership%$'\r'}"
  case "$ownership" in
    attached) return 0 ;;
    colocated) ;;
    *) write_failure "Invalid inference ownership result; repair the selected runtime before retrying." ;;
  esac
  if claude_smart_python_imports "$PLUGIN_ROOT" onnxruntime; then
    return 0
  fi
  write_failure "Windows local embedding requires Microsoft Visual C++ Redistributable for onnxruntime; install the x64 redistributable from https://aka.ms/vs/17/release/vc_redist.x64.exe and rerun claude-smart install."
}

if [ "${1:-}" = "verify-windows-embedding" ]; then
  # Node bootstrap runs this after uv sync so install-failed markers stay
  # consistent with the shell installer path.
  claude_smart_source_reflexio_env
  verify_windows_local_embedding_runtime
  exit 0
fi

install_fingerprint() {
  claude_smart_install_fingerprint "$PLUGIN_ROOT" "$HERE"
}

install_complete() {
  [ -f "$SUCCESS_MARKER" ] || return 1
  [ "$(cat "$SUCCESS_MARKER" 2>/dev/null || true)" = "$(install_fingerprint)" ] || return 1
  command -v uv >/dev/null 2>&1 || return 1
  [ -d "$PLUGIN_ROOT/.venv" ] || return 1
  claude_smart_python_imports "$PLUGIN_ROOT" claude_smart.hook || return 1
  if ! claude_smart_reflexio_url_is_remote; then
    [ -f "$HOME/.claude-smart/.env" ] || return 1
    grep -qE '^[[:space:]]*(export[[:space:]]+)?CLAUDE_SMART_READ_ONLY[[:space:]]*=' "$HOME/.claude-smart/.env" || return 1
    grep -qE '^[[:space:]]*(export[[:space:]]+)?REFLEXIO_ROW_LIMIT_INTERACTIONS[[:space:]]*=' "$HOME/.claude-smart/.env" || return 1
  fi
  if [ -d "$PLUGIN_ROOT/dashboard" ]; then
    [ -d "$PLUGIN_ROOT/dashboard/.next" ] || [ -f "$MARKER_DIR/dashboard-build.pid" ] || [ -f "$(claude_smart_dashboard_unavailable_marker)" ] || return 1
  fi
  return 0
}

# The npx installer sets CLAUDE_SMART_DEFER_SERVICES=1 while it prepares a
# copy it may still roll back; it starts the backend and the dashboard build
# itself once the install has committed.
start_backend_service() {
  [ "${CLAUDE_SMART_DEFER_SERVICES:-}" = "1" ] && return 0
  if [ -x "$HERE/backend-service.sh" ]; then
    # backend-service.sh decides whether a bundled backend runs at all
    # (managed mode, a custom local server, and autostart=0 skip it).
    echo "[claude-smart] requested a backend start (see backend-service.sh status)" >&2
    bash "$HERE/backend-service.sh" start >/dev/null 2>&1 || true
  fi
}

install_vendored_reflexio() {
  local VENDORED_REFLEXIO PLUGIN_PYTHON

  VENDORED_REFLEXIO="$PLUGIN_ROOT/vendor/reflexio"
  if [ ! -f "$VENDORED_REFLEXIO/pyproject.toml" ]; then
    # A host plugin cache (~/.claude/plugins/cache/..., ~/.codex/plugins/cache/...)
    # is only ever populated from the npm package, which always carries the
    # vendored runtime. Missing it there means the plugin was installed straight
    # from the GitHub marketplace, where the bundle is gitignored — the backend
    # could never start. Fail here, at Setup, rather than at first session.
    case "$PLUGIN_ROOT" in
      */plugins/cache/*)
        write_failure "bundled Reflexio runtime is missing from $VENDORED_REFLEXIO. This happens when claude-smart is installed from the GitHub marketplace, which does not carry the generated runtime. Install with: npx claude-smart install"
        ;;
    esac
    # A source checkout legitimately has no vendor bundle (it is generated at
    # pack time); reflexio comes from the plugin venv instead.
    return 0
  fi

  if claude_smart_is_windows; then
    PLUGIN_PYTHON="$PLUGIN_ROOT/.venv/Scripts/python.exe"
  else
    PLUGIN_PYTHON="$PLUGIN_ROOT/.venv/bin/python"
  fi
  if [ ! -x "$PLUGIN_PYTHON" ]; then
    write_failure "plugin Python was not created by uv sync: $PLUGIN_PYTHON"
  fi

  echo "[claude-smart] installing bundled Reflexio source from $VENDORED_REFLEXIO" >&2
  if ! uv pip install --project "$PLUGIN_ROOT" --python "$PLUGIN_PYTHON" --quiet --reinstall --no-deps "$VENDORED_REFLEXIO" >&2; then
    echo "[claude-smart] warning: quiet vendored Reflexio install failed in $PLUGIN_ROOT; retrying with full output." >&2
    if ! uv pip install --project "$PLUGIN_ROOT" --python "$PLUGIN_PYTHON" --reinstall --no-deps "$VENDORED_REFLEXIO" >&2; then
      write_failure "vendored Reflexio install failed in $PLUGIN_ROOT"
    fi
  fi
  verify_vendored_reflexio_requirements "$PLUGIN_PYTHON"
}

# --no-deps skips the bundled Reflexio's own requirements, so a requirement
# plugin/uv.lock does not install would otherwise surface only as an import
# error in the backend. Fail the install instead, naming the missing package.
verify_vendored_reflexio_requirements() {
  local python_bin report problems
  python_bin="$1"
  if report="$(uv pip check --python "$python_bin" 2>&1)"; then
    return 0
  fi
  printf '%s\n' "$report" >&2
  problems="$(printf '%s\n' "$report" | grep -E '^The package' | tr '\n' ';' | sed 's/;$//' || true)"
  write_failure "bundled Reflexio dependency check failed in $PLUGIN_ROOT/.venv: ${problems:-uv pip check failed} — this claude-smart package is missing a dependency of its bundled Reflexio; update with 'npx claude-smart update' or report it at https://github.com/ReflexioAI/claude-smart/issues"
}

write_success_marker() {
  install_fingerprint > "$SUCCESS_MARKER"
}

preflight_supported_runtime_platform() {
  local os_name machine darwin_major
  os_name="$(uname -s 2>/dev/null || echo unknown)"
  machine="$(uname -m 2>/dev/null || echo unknown)"
  case "$os_name" in
    Darwin*)
      if [ "$machine" != "arm64" ]; then
        write_failure "claude-smart currently supports Apple Silicon macOS 14+ only; Intel Mac is not supported because native ML wheels are unavailable."
      fi
      darwin_major="$(uname -r 2>/dev/null | awk -F. '{print $1}')"
      case "$darwin_major" in
        ''|*[!0-9]*)
          write_failure "claude-smart could not determine the macOS version; Apple Silicon macOS 14+ is required."
          ;;
      esac
      if [ "$darwin_major" -lt 23 ]; then
        write_failure "claude-smart currently supports macOS 14+ on Apple Silicon; macOS 13 and older are not supported because native ML wheels are unavailable."
      fi
      ;;
    MINGW*|MSYS*|CYGWIN*)
      case "$machine" in
        x86_64|amd64) : ;;
        *)
          write_failure "claude-smart currently supports Windows x64 only; Windows ARM is not supported because native ML wheels are unavailable."
          ;;
      esac
      ;;
    Linux*)
      : # Existing Linux installs remain supported when package wheels are available.
      ;;
    *)
      write_failure "claude-smart currently supports Apple Silicon macOS 14+, Windows x64, and Linux for vanilla installs."
      ;;
  esac
}

install_private_node() {
  local NODE_MIN_MAJOR NODE_MIN_MINOR NODE_LTS_MAJOR
  local node_os archive_ext reason node_arch node_platform base_url node_root
  local tmp_dir shasums_path archive_name ext_re install_dir archive_path
  local expected_hash actual_hash archive_win dest_win candidate_path next_link old_current

  NODE_MIN_MAJOR=20
  NODE_MIN_MINOR=9
  NODE_LTS_MAJOR="${CLAUDE_SMART_NODE_LTS_MAJOR:-26}"

  if claude_smart_node_satisfies "$NODE_MIN_MAJOR" "$NODE_MIN_MINOR" \
    && claude_smart_npm_available; then
    claude_smart_clear_dashboard_unavailable
    return 0
  fi

  case "$(uname -s 2>/dev/null)" in
    Darwin*) node_os="darwin"; archive_ext="tar.gz" ;;
    Linux*) node_os="linux"; archive_ext="tar.gz" ;;
    MINGW*|MSYS*|CYGWIN*)
      node_os="win"
      archive_ext="zip"
      if ! command -v powershell >/dev/null 2>&1; then
        reason="PowerShell is not on PATH, so claude-smart could not extract private Node.js on Windows."
        echo "[claude-smart] WARNING: $reason" >&2
        claude_smart_write_dashboard_unavailable "$reason"
        return 1
      fi
      ;;
    *)
      reason="unsupported OS for private Node.js install: $(uname -s 2>/dev/null || echo unknown)"
      echo "[claude-smart] WARNING: $reason" >&2
      claude_smart_write_dashboard_unavailable "$reason"
      return 1
      ;;
  esac

  case "$(uname -m 2>/dev/null)" in
    x86_64|amd64) node_arch="x64" ;;
    arm64|aarch64) node_arch="arm64" ;;
    *)
      reason="unsupported CPU for private Node.js install: $(uname -m 2>/dev/null || echo unknown)"
      echo "[claude-smart] WARNING: $reason" >&2
      claude_smart_write_dashboard_unavailable "$reason"
      return 1
      ;;
  esac

  node_platform="$node_os-$node_arch"
  base_url="${CLAUDE_SMART_NODE_BASE_URL:-https://nodejs.org/dist/latest-v${NODE_LTS_MAJOR}.x}"
  echo "[claude-smart] Node.js >=20.9 with npm not found — installing private Node.js from nodejs.org..." >&2
  node_root="$HOME/.claude-smart/node"
  mkdir -p "$node_root"
  tmp_dir=$(mktemp -d "$node_root/tmp.XXXXXX") || {
    reason="could not create temporary directory under $node_root"
    echo "[claude-smart] WARNING: $reason" >&2
    claude_smart_write_dashboard_unavailable "$reason"
    return 1
  }
  shasums_path="$tmp_dir/SHASUMS256.txt"

  if ! claude_smart_download "$base_url/SHASUMS256.txt" "$shasums_path"; then
    rm -rf "$tmp_dir"
    reason="could not download Node.js checksums from $base_url/SHASUMS256.txt"
    echo "[claude-smart] WARNING: $reason" >&2
    claude_smart_write_dashboard_unavailable "$reason"
    return 1
  fi

  ext_re=$(printf '%s' "$archive_ext" | sed 's/\./\\./g')
  archive_name=$(
    awk -v platform="$node_platform" -v ext="$ext_re" \
          '$2 ~ ("^node-v[0-9][^ ]*-" platform "\\." ext "$") { print $2; exit }' \
      "$shasums_path"
  ) || archive_name=""
  if [ -z "$archive_name" ]; then
    rm -rf "$tmp_dir"
    reason="could not resolve Node.js archive for $node_platform from $base_url"
    echo "[claude-smart] WARNING: $reason" >&2
    claude_smart_write_dashboard_unavailable "$reason"
    return 1
  fi

  install_dir="$node_root/${archive_name%.$archive_ext}"
  archive_path="$tmp_dir/$archive_name"
  expected_hash=$(awk -v name="$archive_name" '$2 == name { print $1; exit }' "$shasums_path")
  if [ -z "$expected_hash" ]; then
    rm -rf "$tmp_dir"
    reason="Node.js checksums did not include $archive_name"
    echo "[claude-smart] WARNING: $reason" >&2
    claude_smart_write_dashboard_unavailable "$reason"
    return 1
  fi

  if ! claude_smart_download "$base_url/$archive_name" "$archive_path"; then
    rm -rf "$tmp_dir"
    reason="Node.js download failed from $base_url/$archive_name"
    echo "[claude-smart] WARNING: $reason" >&2
    claude_smart_write_dashboard_unavailable "$reason"
    return 1
  fi

  actual_hash=$(claude_smart_sha256_file "$archive_path" || true)
  if [ -z "$actual_hash" ] || [ "$actual_hash" != "$expected_hash" ]; then
    rm -rf "$tmp_dir"
    reason="Node.js checksum verification failed for $archive_name"
    echo "[claude-smart] WARNING: $reason" >&2
    claude_smart_write_dashboard_unavailable "$reason"
    return 1
  fi

  rm -rf "$install_dir" "$node_root/current.next"
  if [ "$archive_ext" = "zip" ]; then
    archive_win="$archive_path"
    dest_win="$node_root"
    if command -v cygpath >/dev/null 2>&1; then
      archive_win=$(cygpath -w "$archive_path")
      dest_win=$(cygpath -w "$node_root")
    fi
    if ! ARCHIVE_PATH="$archive_win" DEST_DIR="$dest_win" powershell -NoProfile -ExecutionPolicy Bypass -Command \
      '$ProgressPreference="SilentlyContinue"; Expand-Archive -LiteralPath $env:ARCHIVE_PATH -DestinationPath $env:DEST_DIR -Force' >&2; then
      rm -rf "$tmp_dir" "$install_dir"
      reason="Node.js archive extraction failed for $archive_name"
      echo "[claude-smart] WARNING: $reason" >&2
      claude_smart_write_dashboard_unavailable "$reason"
      return 1
    fi
  elif ! tar -xzf "$archive_path" -C "$node_root"; then
    rm -rf "$tmp_dir" "$install_dir"
    reason="Node.js archive extraction failed for $archive_name"
    echo "[claude-smart] WARNING: $reason" >&2
    claude_smart_write_dashboard_unavailable "$reason"
    return 1
  fi

  if [ ! -d "$install_dir" ]; then
    rm -rf "$tmp_dir"
    reason="Node.js archive extracted without expected directory $install_dir"
    echo "[claude-smart] WARNING: $reason" >&2
    claude_smart_write_dashboard_unavailable "$reason"
    return 1
  fi

  if [ -x "$install_dir/bin/node" ]; then
    candidate_path="$install_dir/bin:$PATH"
  elif [ -x "$install_dir/node.exe" ] || [ -x "$install_dir/node" ]; then
    candidate_path="$install_dir:$PATH"
  else
    rm -rf "$tmp_dir"
    reason="Node.js archive extracted without a node executable"
    echo "[claude-smart] WARNING: $reason" >&2
    claude_smart_write_dashboard_unavailable "$reason"
    return 1
  fi

  if claude_smart_node_satisfies "$NODE_MIN_MAJOR" "$NODE_MIN_MINOR" \
    && claude_smart_npm_available; then
    : # existing PATH unexpectedly became suitable; keep going
  elif PATH="$candidate_path" claude_smart_node_satisfies "$NODE_MIN_MAJOR" "$NODE_MIN_MINOR" \
    && PATH="$candidate_path" claude_smart_npm_available; then
    : # candidate install is suitable
  else
    rm -rf "$tmp_dir"
    reason="private Node.js install completed but node/npm are still not usable"
    echo "[claude-smart] WARNING: $reason" >&2
    claude_smart_write_dashboard_unavailable "$reason"
    return 1
  fi

  if claude_smart_is_windows; then
    # Windows cannot rely on the POSIX symlink swap path; keep current recoverable.
    old_current="$node_root/current.old.$$"
    rm -rf "$old_current" 2>/dev/null || true
    if [ -e "$node_root/current" ] || [ -L "$node_root/current" ]; then
      if ! mv "$node_root/current" "$old_current"; then
        rm -rf "$tmp_dir" "$install_dir"
        reason="could not stage existing private Node.js install for replacement"
        echo "[claude-smart] WARNING: $reason" >&2
        claude_smart_write_dashboard_unavailable "$reason"
        return 1
      fi
    fi
    if mv "$install_dir" "$node_root/current"; then
      rm -rf "$old_current" 2>/dev/null || true
    else
      reason="could not activate private Node.js install at $node_root/current"
      if [ -e "$node_root/current" ] || [ -L "$node_root/current" ]; then
        if ! rm -rf "$node_root/current"; then
          reason="could not remove failed private Node.js install at $node_root/current; previous install remains at $old_current for manual recovery"
          rm -rf "$tmp_dir" "$install_dir"
          echo "[claude-smart] WARNING: $reason" >&2
          claude_smart_write_dashboard_unavailable "$reason"
          return 1
        fi
      fi
      if [ -e "$old_current" ] || [ -L "$old_current" ]; then
        if ! mv "$old_current" "$node_root/current"; then
          reason="could not restore previous private Node.js install from $old_current after activation failure; previous install remains at $old_current for manual recovery"
        fi
      fi
      rm -rf "$tmp_dir" "$install_dir"
      echo "[claude-smart] WARNING: $reason" >&2
      claude_smart_write_dashboard_unavailable "$reason"
      return 1
    fi
  else
    next_link="$node_root/current.next.$$"
    if ln -s "$install_dir" "$next_link" 2>/dev/null; then
      if mv -Tf "$next_link" "$node_root/current" 2>/dev/null; then
        :
      elif mv -hf "$next_link" "$node_root/current" 2>/dev/null; then
        :
      else
        rm -rf "$node_root/current"
        mv "$next_link" "$node_root/current"
      fi
    else
      rm -rf "$next_link" "$node_root/current"
      mv "$install_dir" "$node_root/current"
    fi
  fi

  rm -rf "$tmp_dir"
  claude_smart_prepend_node_bins
  if claude_smart_node_satisfies "$NODE_MIN_MAJOR" "$NODE_MIN_MINOR" \
    && claude_smart_npm_available; then
    claude_smart_clear_dashboard_unavailable
    echo "[claude-smart] installed private $(node -v) at $node_root/current" >&2
    return 0
  fi

  reason="private Node.js install completed but current node/npm are still not usable"
  echo "[claude-smart] WARNING: $reason" >&2
  claude_smart_write_dashboard_unavailable "$reason"
  return 1
}

if [ "${CLAUDE_SMART_INSTALL_PRIVATE_NODE_ONLY:-}" = "1" ]; then
  claude_smart_source_reflexio_env
  install_private_node
  exit $?
fi

preflight_supported_runtime_platform

record_standalone_tools() {
  local python runtime_root
  python="$(claude_smart_plugin_python "$PLUGIN_ROOT")"
  runtime_root="$PLUGIN_ROOT"
  if claude_smart_is_windows; then
    runtime_root="$(claude_smart_to_windows_path "$runtime_root")"
  fi
  "$python" -I - "$runtime_root" <<'PY'
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(sys.argv[1])
git_receipt = root / "guide-git"
service_receipt = root / "guide-service-paths"


def working_git(path: object) -> bool:
    if not isinstance(path, str) or not Path(path).is_absolute():
        return False
    try:
        result = subprocess.run(
            [path, "--version"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=3, check=False,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def record(receipt: Path, content: bytes, stage: Path) -> None:
    candidate = stage / receipt.name
    candidate.write_bytes(content)
    candidate.chmod(0o600)
    candidate.replace(receipt)


# Inherited PATH keeps precedence over these standalone setup fallbacks.
tools = ("node", "npm", "uv", "claude", "codex", "opencode", "curl", "lsof",
         "ps", "open", "xdg-open", "powershell", "pwsh", "taskkill", "tasklist", "netstat")
selected = set()
for tool in tools:
    executable = shutil.which(tool)
    if executable and Path(executable).is_absolute():
        selected.add(Path(executable).parent)
directories = dict.fromkeys(
    str(Path(directory))
    for directory in os.get_exec_path()
    if Path(directory) in selected
)

git = shutil.which("git")
try:
    previous_git = json.loads(git_receipt.read_text(encoding="utf-8"))
except (OSError, ValueError):
    previous_git = None

try:
    with tempfile.TemporaryDirectory(prefix=".service-paths-", dir=root) as work:
        stage = Path(work)
        content = b"".join(os.fsencode(directory) + b"\0" for directory in directories)
        record(service_receipt, content, stage)
        if git != previous_git and not working_git(previous_git) and working_git(git):
            record(git_receipt, json.dumps(git).encode("utf-8"), stage)
except OSError:
    # Some standalone installs run from a read-only package directory.
    pass
PY
}

if (claude_smart_source_reflexio_env; install_complete); then
  claude_smart_source_reflexio_env
  record_standalone_tools
  verify_windows_local_embedding_runtime
  start_backend_service
  claude_smart_emit_continue
  exit 0
fi

if ! command -v uv >/dev/null 2>&1; then
  echo "[claude-smart] uv not found — installing from astral.sh..." >&2
  # The astral.sh bash installer downloads a zip and unzips it. On
  # Windows-flavoured bash (Git Bash / MSYS) the bundled `unzip` corrupts
  # the Windows uv binary (bad CRC on the inflated uv.exe), leaving the
  # install half-finished. Use the official PowerShell installer
  # (install.ps1) on Windows, which writes uv.exe to ~/.local/bin
  # natively — same destination the bash installer targets on POSIX, so
  # claude_smart_prepend_astral_bins picks it up uniformly afterwards.
  if claude_smart_is_windows; then
    if ! command -v powershell >/dev/null 2>&1; then
      write_failure "uv install needs PowerShell on Windows but powershell is not on PATH — install uv manually from https://docs.astral.sh/uv/"
    fi
    if ! powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex" >&2; then
      write_failure "uv install via PowerShell failed — install manually from https://docs.astral.sh/uv/"
    fi
  else
    UV_INSTALLER="$MARKER_DIR/uv-install.sh"
    if ! claude_smart_download https://astral.sh/uv/install.sh "$UV_INSTALLER"; then
      write_failure "uv installer download failed — install manually from https://docs.astral.sh/uv/"
    fi
    if ! sh "$UV_INSTALLER" >&2; then
      write_failure "uv install failed — install manually from https://docs.astral.sh/uv/"
    fi
  fi
  claude_smart_prepend_astral_bins
  if ! command -v uv >/dev/null 2>&1; then
    UV_FOUND=""
    for candidate in "$HOME/.local/bin/uv" "$HOME/.local/bin/uv.exe" "$HOME/.cargo/bin/uv" "$HOME/bin/uv"; do
      if [ -x "$candidate" ]; then
        UV_FOUND="$candidate"
        break
      fi
    done
    if [ -n "$UV_FOUND" ]; then
      write_failure "uv installed at $UV_FOUND — add its parent directory to PATH in your shell rc"
    else
      write_failure "uv install reported success but binary not found — install manually from https://docs.astral.sh/uv/"
    fi
  fi
fi

cd "$PLUGIN_ROOT"

# Claude Code copies the plugin directory into ~/.claude/plugins/cache on every
# install/update, yet runs it in place, so an in-place .venv (~1 GB) became an
# unused duplicate per version. For the managed Claude Code copy, keep the env
# outside the plugin directory and link it from .venv: Claude Code skips the
# symlink when copying, and every "$PLUGIN_ROOT/.venv/bin/python" path still
# resolves. One directory per install, so the package an update keeps aside for
# rollback still owns its own env. Successful updates keep older envs for
# sessions using cached hooks; explicit uninstall removes them.
# Windows keeps the in-place .venv (symlinks need Developer Mode there).
CLAUDE_SMART_VENVS_DIR="$HOME/.claude-smart/venvs"
plugin_root_is_managed_claude_code_copy() {
  local managed
  claude_smart_is_windows && return 1
  managed="$(claude_smart_canonical_dir "$HOME/.claude-smart/claude-code/claude-smart/plugin" 2>/dev/null)" || return 1
  [ "$(pwd -P)" = "$managed" ]
}
plugin_venv_target() {
  [ -L "$PLUGIN_ROOT/.venv" ] || return 1
  readlink "$PLUGIN_ROOT/.venv"
}
if plugin_root_is_managed_claude_code_copy; then
  if [ -L "$PLUGIN_ROOT/.venv" ] && [ ! -d "$PLUGIN_ROOT/.venv" ]; then
    rm -f "$PLUGIN_ROOT/.venv"
  fi
  if [ ! -e "$PLUGIN_ROOT/.venv" ]; then
    mkdir -p "$CLAUDE_SMART_VENVS_DIR"
    venv_dir="$CLAUDE_SMART_VENVS_DIR/claude-code-$(date +%s)-$$"
    mkdir "$venv_dir"
    ln -s "$venv_dir" "$PLUGIN_ROOT/.venv"
    venv_freshly_linked=1
  fi
fi

# Self-heal a corrupt .venv before uv sync. uv refuses to reuse a venv that
# exists but has no python executable (e.g. partial cleanup of an npm/npx
# tree, an interrupted earlier install, or the underlying interpreter being
# uninstalled) — it errors with "not a valid Python environment" instead of
# rebuilding. Pre-clearing lets uv recreate it cleanly.
if [ -d "$PLUGIN_ROOT/.venv" ] && [ -z "${venv_freshly_linked:-}" ]; then
  if claude_smart_is_windows; then
    plugin_python_path="$PLUGIN_ROOT/.venv/Scripts/python.exe"
  else
    plugin_python_path="$PLUGIN_ROOT/.venv/bin/python"
  fi
  if [ ! -x "$plugin_python_path" ]; then
    echo "[claude-smart] .venv at $PLUGIN_ROOT/.venv has no python executable; recreating" >&2
    if venv_target="$(plugin_venv_target)"; then
      # Clear the linked env in place; removing only the link would leak it.
      find "$venv_target" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
    else
      rm -rf "$PLUGIN_ROOT/.venv"
    fi
  fi
fi
echo "[claude-smart] running uv sync..." >&2
if ! uv sync --locked --python "$CLAUDE_SMART_PYTHON_REQUEST" --quiet >&2; then
  if uv lock --check --python "$CLAUDE_SMART_PYTHON_REQUEST" >/dev/null 2>&1; then
    write_failure "uv sync failed in $PLUGIN_ROOT — run \"uv sync --locked --python '$CLAUDE_SMART_PYTHON_REQUEST'\" there to diagnose"
  fi
  echo "[claude-smart] plugin/uv.lock is out of sync; refreshing local lockfile and retrying uv sync" >&2
  if ! uv lock --python "$CLAUDE_SMART_PYTHON_REQUEST" >&2 || ! uv sync --python "$CLAUDE_SMART_PYTHON_REQUEST" --quiet >&2; then
    write_failure "uv sync failed in $PLUGIN_ROOT after refreshing plugin/uv.lock — run \"uv lock --python '$CLAUDE_SMART_PYTHON_REQUEST' && uv sync --python '$CLAUDE_SMART_PYTHON_REQUEST'\" there to diagnose"
  fi
fi
# Defend against a stale lockfile silently dropping the project install.
# When plugin/uv.lock pins a different claude-smart version than pyproject.toml,
# `uv sync --locked` exits 0 but does NOT install the claude_smart package, so
# every hook fails later with `ModuleNotFoundError: No module named 'claude_smart'`.
# Catch that here with a clear, user-visible install-failed marker.
if ! claude_smart_python_imports "$PLUGIN_ROOT" claude_smart.hook; then
  write_failure "uv sync left claude_smart uninstalled in $PLUGIN_ROOT/.venv — plugin/uv.lock is likely out of sync with pyproject.toml (regenerate with 'uv lock --project plugin' and reinstall the plugin)"
fi
install_vendored_reflexio
if ! claude_smart_python_imports "$PLUGIN_ROOT" claude_smart.hook; then
  write_failure "claude-smart package is not importable after vendored Reflexio install in $PLUGIN_ROOT/.venv"
fi

# Dependency preparation does not choose or rewrite the user's connection.
# The prepared runtime supplies missing defaults under its native settings lock.
# Discard metadata stdout so the hook emits only its own continuation payload.
PLUGIN_PYTHON="$(claude_smart_plugin_python "$PLUGIN_ROOT")"
if "$PLUGIN_PYTHON" -I -m claude_smart.env_config bootstrap-repair >/dev/null; then
  :
else
  repair_status=$?
  if [ "$repair_status" -eq 75 ]; then
    echo "[claude-smart] settings are busy; retry setup after the active save" >&2
    claude_smart_emit_continue
    exit "$repair_status"
  fi
  write_failure "Unable to repair startup settings; check the settings error above before retrying."
fi
claude_smart_source_reflexio_env
verify_windows_local_embedding_runtime

# Learning selection and errors belong to the selected SDK provider, not the
# coding integration that happened to request dependency preparation.

LEGACY_CS_CITE="$HOME/.claude-smart/bin/cs-cite"
if [ -e "$LEGACY_CS_CITE" ]; then
  rm -f "$LEGACY_CS_CITE"
  echo "[claude-smart] removed legacy cs-cite helper at $LEGACY_CS_CITE" >&2
fi

CLAUDE_SETTINGS="$HOME/.claude/settings.json"
if [ -f "$CLAUDE_SETTINGS" ] && command -v node >/dev/null 2>&1; then
  node - "$CLAUDE_SETTINGS" <<'JS' >&2 || true
const fs = require("fs");
const path = process.argv[2];
const entry = "Bash(cs-cite:*)";
let data;
try {
  data = JSON.parse(fs.readFileSync(path, "utf8") || "{}");
} catch {
  process.exit(0);
}
const allow = data?.permissions?.allow;
if (!Array.isArray(allow)) process.exit(0);
const next = allow.filter((item) => item !== entry);
if (next.length === allow.length) process.exit(0);
data.permissions.allow = next;
fs.writeFileSync(path, `${JSON.stringify(data, null, 2)}\n`);
console.error(`[claude-smart] removed legacy ${entry} permission from ${path}`);
JS
fi

# Spawn the dashboard build detached so install returns immediately and
# Claude Code's install-hook timeout never kills a half-finished
# `next build` (which would force the user into a manual /claude-smart:restart
# recovery). dashboard-service.sh will also re-spawn this on SessionStart
# if .next is still missing, and dashboard-open.sh detects the build-pid
# file to surface a "still building" message instead of a generic error.
DASHBOARD_DIR="$PLUGIN_ROOT/dashboard"
if [ -d "$DASHBOARD_DIR" ]; then
  install_private_node || true
fi
if [ "${CLAUDE_SMART_DEFER_SERVICES:-}" = "1" ]; then
  :
elif [ -d "$DASHBOARD_DIR" ] && claude_smart_npm_available; then
  echo "[claude-smart] starting dashboard build in background (~1-2 min on first install)" >&2
  claude_smart_spawn_detached bash "$HERE/dashboard-build.sh" >/dev/null 2>&1
elif [ -d "$DASHBOARD_DIR" ]; then
  reason="npm is not on PATH after private Node.js bootstrap"
  echo "[claude-smart] WARNING: $reason" >&2
  [ -f "$(claude_smart_dashboard_unavailable_marker)" ] || claude_smart_write_dashboard_unavailable "$reason"
fi

# Standalone shell installs maintain the root used by slash commands.
# The npx installer publishes its prepared root after this script returns.
if [ "${CLAUDE_SMART_DEFER_SERVICES:-}" != "1" ] &&
  ! bash "$HERE/ensure-plugin-root.sh" "$PLUGIN_ROOT"; then
  echo "[claude-smart] WARNING: failed to set ~/.reflexio/plugin-root symlink — slash commands may not resolve" >&2
fi

record_standalone_tools
start_backend_service

write_success_marker
if [ "${CLAUDE_SMART_DEFER_SERVICES:-}" = "1" ]; then
  echo "[claude-smart] install complete; the installer starts and reports services once the plugin is registered." >&2
else
  echo "[claude-smart] install complete. Services start on session start when this setup uses them; see backend-service.sh status." >&2
fi
claude_smart_emit_continue
