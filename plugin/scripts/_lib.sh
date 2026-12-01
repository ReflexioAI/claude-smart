# Shared helpers for claude-smart plugin scripts. Source, do not execute.

# Setup records directories for the service utilities it resolved. Append
# them so a host's own working utilities keep their original precedence.
claude_smart_append_service_paths() {
  local plugin_root="$1" directory
  [ -f "$plugin_root/guide-service-paths" ] || return 0
  while IFS= read -r -d '' directory; do
    if claude_smart_is_windows; then
      directory="$(cygpath -u -- "$directory" 2>/dev/null)" || continue
    fi
    case "$directory" in
      /*) ;;
      *) continue ;;
    esac
    [ -d "$directory" ] || continue
    case ":${PATH:-}:" in
      *":$directory:"*) ;;
      *) export PATH="${PATH:+$PATH:}$directory" ;;
    esac
  done < "$plugin_root/guide-service-paths"
}

# Prepend the astral.sh installer's default bin directories to PATH so a
# freshly-installed `uv` is reachable before the user re-sources their
# shell rc. Prepend (not append) so the just-installed binary wins over
# any stale copy earlier in PATH. Literals only — no subshell, so safe
# under `set -u`.
claude_smart_prepend_astral_bins() {
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
}

# Prepend claude-smart's private Node.js install, if present. The Setup
# hook installs Node here when the user does not already have a suitable
# node/npm on PATH, so later hook-spawned dashboard scripts can run without
# requiring nvm/brew/global npm to be visible from Claude Code's shell.
claude_smart_prepend_node_bins() {
  local _CS_NODE_ROOT
  _CS_NODE_ROOT="$HOME/.claude-smart/node/current"
  if claude_smart_is_windows; then
    export PATH="$_CS_NODE_ROOT:$PATH"
  else
    export PATH="$_CS_NODE_ROOT/bin:$_CS_NODE_ROOT:$PATH"
  fi
}

claude_smart_dashboard_port() {
  printf '%s\n' "${DASHBOARD_PORT:-3001}"
}

claude_smart_env_unquote() {
  local value first last
  value="$1"
  first="${value%"${value#?}"}"
  last="${value#"${value%?}"}"
  if { [ "$first" = '"' ] && [ "$last" = '"' ]; } || { [ "$first" = "'" ] && [ "$last" = "'" ]; }; then
    value="${value#?}"
    value="${value%?}"
  fi
  printf '%s\n' "$value"
}

claude_smart_source_reflexio_env() {
  # claude-smart's env lives at ~/.claude-smart/.env (kept separate from the OSS
  # reflexio default ~/.reflexio/.env). Stays in sync with
  # env_config.CLAUDE_SMART_ENV_PATH and the REFLEXIO_ENV_FILE export in
  # backend-service.sh.
  local env_file line key value
  env_file="$HOME/.claude-smart/.env"
  [ -f "$env_file" ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line#"${line%%[![:space:]]*}"}"
    # UTF-8 BOM metadata must not become part of the first assignment's key.
    line="${line#$'\xEF\xBB\xBF'}"
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    [ -n "$line" ] || continue
    case "$line" in
      \#*) continue ;;
      export[[:space:]]*)
        line="${line#export}"
        line="${line#"${line%%[![:space:]]*}"}"
        ;;
    esac
    key="${line%%=*}"
    [ "$key" != "$line" ] || continue
    value="${line#*=}"
    key="${key%"${key##*[![:space:]]}"}"
    value="${value#"${value%%[![:space:]]*}"}"
    value="${value%"${value##*[![:space:]]}"}"
    case "$key" in
      # Shared connection settings: file wins over values inherited
      # by a long-lived backend/dashboard or exported by a per-agent hook.
      REFLEXIO_URL|REFLEXIO_API_KEY|REFLEXIO_USER_ID|CLAUDE_SMART_READ_ONLY)
        value="$(claude_smart_env_unquote "$value")"
        export "$key=$value"
        ;;
      # CLAUDE_SMART_* flags: respect anything the caller already exported so
      # per-session overrides (e.g., a manual test) take precedence over the file.
      CLAUDE_SMART_BACKEND_AUTOSTART|CLAUDE_SMART_DASHBOARD_AUTOSTART|CLAUDE_SMART_CLI_PATH|CLAUDE_SMART_CLI_TIMEOUT|CLAUDE_SMART_STATE_DIR)
        if [ -z "$(eval "printf '%s' \"\${$key:-}\"")" ]; then
          value="$(claude_smart_env_unquote "$value")"
          export "$key=$value"
        fi
        ;;
    esac
  done < "$env_file"
}

claude_smart_reflexio_url_is_remote() {
  local url
  url="${REFLEXIO_URL:-}"
  [ -n "$url" ] || return 1
  case "$url" in
    http://localhost|http://localhost/|http://localhost:*|http://127.0.0.1|http://127.0.0.1/|http://127.0.0.1:*|http://0.0.0.0|http://0.0.0.0/|http://0.0.0.0:*|http://\[::1\]|http://\[::1\]/|http://\[::1\]:*)
      return 1
      ;;
  esac
  return 0
}

# True for a plain-HTTP loopback REFLEXIO_URL that is not the bundled
# backend's endpoint: the user's own local Reflexio server, which hooks call
# directly, so claude-smart must not start (or report) its bundled backend
# for it. The Reflexio client urljoins absolute /api/... paths, so only the
# origin matters: the bundled endpoint is http://localhost or
# http://127.0.0.1 on BACKEND_PORT, plus the exact 8071 spellings that
# claude_smart_derive_reflexio_url_from_backend_port rewrites to it.
# Mirrors isBundledBackendUrl in bin/claude-smart.js.
claude_smart_reflexio_url_is_custom_local() {
  local url port hostport
  url="${REFLEXIO_URL:-}"
  port="${BACKEND_PORT:-8071}"
  [ -n "$url" ] || return 1
  claude_smart_reflexio_url_is_remote && return 1
  case "$url" in
    "http://localhost:8071"|"http://localhost:8071/"|"http://127.0.0.1:8071"|"http://127.0.0.1:8071/")
      return 1
      ;;
  esac
  hostport="${url#http://}"
  hostport="${hostport%%/*}"
  hostport="${hostport%%\?*}"
  hostport="${hostport%%#*}"
  case "$hostport" in
    *:*) ;;
    *) hostport="$hostport:80" ;;
  esac
  case "$hostport" in
    "localhost:$port"|"127.0.0.1:$port") return 1 ;;
  esac
  return 0
}

claude_smart_derive_reflexio_url_from_backend_port() {
  local port default_url
  port="${BACKEND_PORT:-8071}"
  default_url="http://localhost:$port/"
  case "${REFLEXIO_URL:-}" in
    ""|"http://localhost:8071"|"http://localhost:8071/"|"http://127.0.0.1:8071"|"http://127.0.0.1:8071/")
      export REFLEXIO_URL="$default_url"
      ;;
  esac
}

claude_smart_is_internal_invocation_env() {
  if [ "${CLAUDE_SMART_INTERNAL:-}" = "1" ]; then
    return 0
  fi
  case "${CLAUDE_CODE_ENTRYPOINT:-}" in
    ""|"cli"|"claude-desktop"|"claude-vscode"|"claude-jetbrains") return 1 ;;
    *) return 0 ;;
  esac
}

claude_smart_emit_continue() {
  # Service/install commands signal success by exit status, without hook output.
  [ "$#" -gt 0 ] || return 0
  if [ "$1" = "codex" ]; then
    echo '{"continue":true}'
  else
    echo '{"continue":true,"suppressOutput":true}'
  fi
}

claude_smart_dashboard_unavailable_marker() {
  printf '%s\n' "$HOME/.claude-smart/dashboard-unavailable"
}

claude_smart_node_recovery_hint() {
  printf '%s\n' \
    "Recovery:" \
    "  1. Rerun npx claude-smart install (add --host codex or --host opencode for those hosts) to retry private Node.js setup." \
    "  2. If the retry is blocked by your network or OS policy, install Node.js 20.9+ manually:"
  if claude_smart_is_windows; then
    printf '%s\n' \
      "     - winget install OpenJS.NodeJS.LTS" \
      "     - or download the LTS installer from https://nodejs.org/"
  elif [ "$(uname -s 2>/dev/null)" = "Darwin" ]; then
    printf '%s\n' \
      "     - brew install node" \
      "     - or download the LTS installer from https://nodejs.org/"
  else
    printf '%s\n' \
      "     - use your distro package manager for nodejs/npm" \
      "     - or download the LTS archive from https://nodejs.org/"
  fi
  printf '%s\n' "  3. Run /claude-smart:restart, then /claude-smart:dashboard."
}

claude_smart_write_dashboard_unavailable() {
  local reason marker
  reason="$1"
  marker="$(claude_smart_dashboard_unavailable_marker)"
  mkdir -p "$(dirname "$marker")"
  {
    printf 'claude-smart dashboard is unavailable: %s\n\n' "$reason"
    printf 'The learning backend and hooks can still work; only the dashboard UI is affected.\n\n'
    printf 'Private Node.js location: %s\n\n' "$HOME/.claude-smart/node/current"
    claude_smart_node_recovery_hint
  } > "$marker"
}

claude_smart_clear_dashboard_unavailable() {
  rm -f "$(claude_smart_dashboard_unavailable_marker)"
}

# Return 0 (true) if running under a Windows-flavoured bash (Git Bash,
# MSYS, Cygwin). Used to gate POSIX-only primitives (setsid, process
# groups) and route around Windows-specific potholes (the python3 App
# Execution Alias stub at WindowsApps\python3.exe).
claude_smart_is_windows() {
  case "$(uname -s 2>/dev/null)" in
    MINGW*|MSYS*|CYGWIN*) return 0 ;;
    *) return 1 ;;
  esac
}

claude_smart_to_windows_path() {
  local path
  path="$1"
  if command -v cygpath >/dev/null 2>&1; then
    cygpath -w "$path"
    return $?
  fi
  # Convert MSYS/Cygwin/WSL-style paths to native Windows paths for cmd.exe.
  printf '%s\n' "$path" | awk '
  function slash_to_backslash(value) {
    gsub(/\//, "\\", value)
    return value
  }
  function drive_path(drive, rest) {
    drive = toupper(drive)
    sub(/^\//, "", rest)
    if (rest == "") {
      return drive ":\\"
    }
    return drive ":\\" slash_to_backslash(rest)
  }
  {
    normalized = $0
    gsub(/\\/, "/", normalized)
    if (normalized ~ /^[A-Za-z]:($|\/)/) {
      print drive_path(substr(normalized, 1, 1), substr(normalized, 3))
    } else if (normalized ~ /^\/cygdrive\/[A-Za-z]($|\/)/) {
      print drive_path(substr(normalized, 11, 1), substr(normalized, 12))
    } else if (normalized ~ /^\/mnt\/[A-Za-z]($|\/)/) {
      print drive_path(substr(normalized, 6, 1), substr(normalized, 7))
    } else if (normalized ~ /^\/[A-Za-z]($|\/)/) {
      print drive_path(substr(normalized, 2, 1), substr(normalized, 3))
    } else {
      print slash_to_backslash(normalized)
    }
  }'
}

# Print the absolute path of a working python interpreter, or nothing
# (and return non-zero) if none is usable. On Windows, `python3` is
# usually the Microsoft Store "App Execution Alias" stub at
# %LocalAppData%\Microsoft\WindowsApps\python3.exe — `command -v python3`
# returns truthy but invoking it just prints a "Python was not found"
# message and exits non-zero. We probe with `-V` to filter the stub out
# and prefer the Windows `py` launcher before `python`/`python3`.
claude_smart_resolve_python() {
  if claude_smart_is_windows; then
    for cand in py python python3; do
      if command -v "$cand" >/dev/null 2>&1 && "$cand" -V >/dev/null 2>&1; then
        command -v "$cand"
        return 0
      fi
    done
    return 1
  fi
  for cand in python3 python; do
    if command -v "$cand" >/dev/null 2>&1 && "$cand" -V >/dev/null 2>&1; then
      command -v "$cand"
      return 0
    fi
  done
  return 1
}

claude_smart_plugin_python() {
  local plugin_root
  plugin_root="$1"
  if claude_smart_is_windows; then
    printf '%s\n' "$plugin_root/.venv/Scripts/python.exe"
  else
    printf '%s\n' "$plugin_root/.venv/bin/python"
  fi
}

# The launcher, ownership probe and installer must import the same SDK.
claude_smart_prepare_backend_import_context() {
  local plugin_root vendor_pythonpath pythonpath_sep
  plugin_root="$(cd "$1" && pwd -P)" || return 1
  backend_pythonpath="${PYTHONPATH:-}"
  if [ -d "$plugin_root/vendor/reflexio/reflexio" ]; then
    vendor_pythonpath="$plugin_root/vendor/reflexio"
    pythonpath_sep=":"
    if claude_smart_is_windows; then
      pythonpath_sep=";"
      vendor_pythonpath="$(claude_smart_to_windows_path "$vendor_pythonpath")"
    fi
    backend_pythonpath="$vendor_pythonpath${backend_pythonpath:+$pythonpath_sep$backend_pythonpath}"
  fi
  backend_python="$(claude_smart_plugin_python "$plugin_root")"
}

claude_smart_python_imports() {
  local plugin_root module python_bin
  plugin_root="$1"
  module="$2"
  python_bin="$(claude_smart_plugin_python "$plugin_root")"
  [ -x "$python_bin" ] || return 1
  "$python_bin" -P - "$module" <<'PY' >/dev/null 2>&1
import importlib
import sys

importlib.import_module(sys.argv[1])
PY
}

claude_smart_canonical_dir() {
  local dir
  dir="$1"
  [ -d "$dir" ] || return 1
  (cd "$dir" 2>/dev/null && pwd -P)
}

# True when $1 canonicalizes to a plugin directory that physically lives
# *inside* ~/.reflexio. claude-smart's real install never places the live
# plugin tree there: the only entry under ~/.reflexio is the `plugin-root`
# symlink, whose `pwd -P` resolves to a cache dir *outside* ~/.reflexio
# (~/.claude, ~/.codex, or the npm global). So any plugin root that resolves
# to a descendant of ~/.reflexio is a stray host-made copy — e.g. the Windows
# cwd-derived `CUsers...` directories — that we must not
# bootstrap a heavy .venv/node_modules into.
#
# Detection is structural (descendant-of-~/.reflexio + plugin markers) rather
# than name-based on purpose: the host mangles the cwd differently per drive
# and user dir (C:\Users -> CUsers..., D:\repos -> Drepos..., varying case),
# so matching a fixed prefix like `Cu*` misses most real copies.
claude_smart_is_reflexio_session_copy() {
  local plugin_root reflexio_root
  plugin_root="$(claude_smart_canonical_dir "$1" 2>/dev/null || true)"
  [ -n "$plugin_root" ] || return 1
  # Must look like a plugin root — not ~/.reflexio/data, /configs, or .env.
  [ -f "$plugin_root/pyproject.toml" ] || return 1
  [ -d "$plugin_root/scripts" ] || return 1
  reflexio_root="$(claude_smart_canonical_dir "$HOME/.reflexio" 2>/dev/null || true)"
  [ -n "$reflexio_root" ] || return 1
  # Descendant of ~/.reflexio. The trailing slash on the subject plus the
  # "/" before * pins the boundary so a sibling like ~/.reflexio-bak/plugin
  # does not match.
  case "$plugin_root/" in
    "$reflexio_root"/*) return 0 ;;
  esac
  return 1
}

claude_smart_stable_plugin_root_for_session_copy() {
  local current candidate current_real candidate_real glob
  current="$1"
  if ! claude_smart_is_reflexio_session_copy "$current"; then
    return 1
  fi
  current_real="$(claude_smart_canonical_dir "$current" 2>/dev/null || true)"

  for candidate in \
    "$HOME/.reflexio/plugin-root" \
    "$HOME/.claude/plugins/marketplaces/reflexioai/plugin" \
    "${CODEX_HOME:-$HOME/.codex}/plugins/cache/reflexioai/claude-smart/current"
  do
    [ -f "$candidate/pyproject.toml" ] || continue
    candidate_real="$(claude_smart_canonical_dir "$candidate" 2>/dev/null || true)"
    [ -n "$candidate_real" ] || continue
    [ "$candidate_real" != "$current_real" ] || continue
    if claude_smart_is_reflexio_session_copy "$candidate_real"; then
      continue
    fi
    printf '%s\n' "$candidate_real"
    return 0
  done

  for glob in "$HOME/.claude/plugins/cache/reflexioai/claude-smart"/* "${CODEX_HOME:-$HOME/.codex}/plugins/cache/reflexioai/claude-smart"/*; do
    [ -f "$glob/pyproject.toml" ] || continue
    candidate_real="$(claude_smart_canonical_dir "$glob" 2>/dev/null || true)"
    [ -n "$candidate_real" ] || continue
    [ "$candidate_real" != "$current_real" ] || continue
    if claude_smart_is_reflexio_session_copy "$candidate_real"; then
      continue
    fi
    printf '%s\n' "$candidate_real"
    return 0
  done
  return 1
}

claude_smart_reexec_stable_plugin_root_if_needed() {
  local plugin_root script stable
  plugin_root="$1"
  script="$2"
  stable="$(claude_smart_stable_plugin_root_for_session_copy "$plugin_root" 2>/dev/null || true)"
  [ -n "$stable" ] || return 0
  # `-f` not `-x`: we re-run via `exec bash <script>`, which does not need the
  # executable bit. Cached copies on Windows/NTFS often lack +x, so requiring
  # -x would no-op the guard on the platform where stray copies appear.
  [ -f "$stable/scripts/$script" ] || return 0
  echo "[claude-smart] redirecting stray plugin copy under ~/.reflexio ($plugin_root) to stable root $stable" >&2
  shift 2
  exec bash "$stable/scripts/$script" "$@"
}

claude_smart_download() {
  local url dest src _CS_PY
  url="$1"
  dest="$2"
  mkdir -p "$(dirname "$dest")"
  case "$url" in
    file://*)
      src="${url#file://}"
      cp "$src" "$dest"
      return $?
      ;;
  esac
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL "$url" -o "$dest"
    return $?
  fi
  if command -v wget >/dev/null 2>&1; then
    wget -q -O "$dest" "$url"
    return $?
  fi
  if command -v powershell >/dev/null 2>&1; then
    URL="$url" DEST="$dest" powershell -NoProfile -ExecutionPolicy Bypass -Command \
      '$ProgressPreference="SilentlyContinue"; Invoke-WebRequest -Uri $env:URL -OutFile $env:DEST'
    return $?
  fi
  if command -v pwsh >/dev/null 2>&1; then
    URL="$url" DEST="$dest" pwsh -NoProfile -Command \
      '$ProgressPreference="SilentlyContinue"; Invoke-WebRequest -Uri $env:URL -OutFile $env:DEST'
    return $?
  fi
  _CS_PY=$(claude_smart_resolve_python || true)
  if [ -n "$_CS_PY" ]; then
    "$_CS_PY" - "$url" "$dest" <<'PY'
import sys
import urllib.request

url, dest = sys.argv[1], sys.argv[2]
with urllib.request.urlopen(url, timeout=60) as response:
    data = response.read()
with open(dest, "wb") as fh:
    fh.write(data)
PY
    return $?
  fi
  return 1
}

claude_smart_sha256_file() {
  local path _CS_PY
  path="$1"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$path" | awk '{print $1}'
    return ${PIPESTATUS[0]}
  fi
  if command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$path" | awk '{print $1}'
    return ${PIPESTATUS[0]}
  fi
  if command -v openssl >/dev/null 2>&1; then
    openssl dgst -sha256 "$path" | awk '{print $NF}'
    return ${PIPESTATUS[0]}
  fi
  _CS_PY=$(claude_smart_resolve_python || true)
  if [ -n "$_CS_PY" ]; then
    "$_CS_PY" - "$path" <<'PY'
import hashlib
import sys

h = hashlib.sha256()
with open(sys.argv[1], "rb") as fh:
    for chunk in iter(lambda: fh.read(1024 * 1024), b""):
        h.update(chunk)
print(h.hexdigest())
PY
    return $?
  fi
  return 1
}

# Print a short fingerprint line for a file ("<cksum>:<size>" or "missing").
claude_smart_fingerprint_file() {
  local path
  path="$1"
  if [ -f "$path" ]; then
    cksum "$path" 2>/dev/null | awk '{print $1 ":" $2}'
  else
    printf 'missing\n'
  fi
}

# Print a multi-line fingerprint covering every input that determines
# whether smart-install.sh can succeed. Order is stable so the hash is
# reproducible. Args: $1 = plugin_root, $2 = scripts_dir.
claude_smart_install_fingerprint() {
  local plugin_root script_dir
  plugin_root="$1"
  script_dir="$2"
  printf 'plugin_root=%s\n' "$plugin_root"
  printf 'smart_install=%s\n' "$(claude_smart_fingerprint_file "$script_dir/smart-install.sh")"
  printf 'lib=%s\n' "$(claude_smart_fingerprint_file "$script_dir/_lib.sh")"
  printf 'pyproject=%s\n' "$(claude_smart_fingerprint_file "$plugin_root/pyproject.toml")"
  printf 'uv_lock=%s\n' "$(claude_smart_fingerprint_file "$plugin_root/uv.lock")"
  printf 'vendor_reflexio_pyproject=%s\n' \
    "$(claude_smart_fingerprint_file "$plugin_root/vendor/reflexio/pyproject.toml")"
  # Resolved python interpreter — catches a system upgrade (3.12.4 → 3.12.5)
  # that would otherwise let install_complete return true against a venv
  # built against a now-deleted interpreter.
  if command -v uv >/dev/null 2>&1; then
    printf 'python=%s\n' "$(uv python find 3.12 2>/dev/null || echo missing)"
  else
    printf 'python=no-uv\n'
  fi
  if [ -d "$plugin_root/dashboard" ]; then
    printf 'dashboard_pkg=%s\n' "$(claude_smart_fingerprint_file "$plugin_root/dashboard/package.json")"
    printf 'dashboard_lock=%s\n' "$(claude_smart_fingerprint_file "$plugin_root/dashboard/package-lock.json")"
  else
    printf 'dashboard_pkg=none\n'
    printf 'dashboard_lock=none\n'
  fi
}

# Hash the install fingerprint to a single short hex string. Used by the
# install-failed marker so hook_entry.sh can detect when inputs change and
# auto-clear a stale marker. Args: $1 = plugin_root, $2 = scripts_dir.
claude_smart_install_fingerprint_hash() {
  local plugin_root script_dir tmp rc
  plugin_root="$1"
  script_dir="$2"
  tmp=$(mktemp 2>/dev/null) || return 1
  claude_smart_install_fingerprint "$plugin_root" "$script_dir" > "$tmp"
  claude_smart_sha256_file "$tmp"
  rc=$?
  rm -f "$tmp"
  return $rc
}

# Return 0 if `node` exists and satisfies the minimum major/minor pair.
# Patch versions are intentionally ignored because our requirement is a
# floor, not an exact runtime pin.
claude_smart_node_satisfies() {
  local min_major min_minor version major minor
  min_major="$1"
  min_minor="$2"
  command -v node >/dev/null 2>&1 || return 1
  version=$(node -v 2>/dev/null | sed 's/^v//') || return 1
  major=$(printf '%s' "$version" | awk -F. '{print $1}')
  minor=$(printf '%s' "$version" | awk -F. '{print $2}')
  [ -n "$major" ] && [ -n "$minor" ] || return 1
  case "$major:$minor" in
    *[!0-9:]*|:*|*:) return 1 ;;
  esac
  [ "$major" -gt "$min_major" ] && return 0
  [ "$major" -eq "$min_major" ] && [ "$minor" -ge "$min_minor" ]
}

claude_smart_resolve_npm() {
  local cand
  for cand in npm npm.cmd npm.exe; do
    if command -v "$cand" >/dev/null 2>&1; then
      command -v "$cand"
      return 0
    fi
  done
  return 1
}

claude_smart_opencode_compat_path() {
  local plugin_root filename
  plugin_root="$1"
  filename="opencode-claude-compat"
  if claude_smart_is_windows; then
    filename="opencode-claude-compat.cmd"
  fi
  printf '%s\n' "$plugin_root/scripts/$filename"
}

claude_smart_npm_available() {
  local npm_bin
  npm_bin=$(claude_smart_resolve_npm || true)
  [ -n "$npm_bin" ] || return 1
  "$npm_bin" --version >/dev/null 2>&1
}

claude_smart_log_max_bytes() {
  printf '%s\n' "10000000"
}

claude_smart_trim_log_file() {
  local file max_bytes size tmp
  file="$1"
  max_bytes="${2:-$(claude_smart_log_max_bytes)}"
  case "$max_bytes" in
    ''|*[!0-9]*) return 0 ;;
  esac
  [ -f "$file" ] || return 0
  size=$(wc -c < "$file" 2>/dev/null | tr -d '[:space:]') || return 0
  case "$size" in
    ''|*[!0-9]*) return 0 ;;
  esac
  [ "$size" -le "$max_bytes" ] && return 0

  tmp="${file}.trim.$$"
  if tail -c "$max_bytes" "$file" > "$tmp" 2>/dev/null; then
    # Rewrite the existing path instead of replacing it, so a process with
    # this file already open in append mode keeps writing to the capped file.
    cat "$tmp" > "$file"
  fi
  rm -f "$tmp"
}

claude_smart_append_capped_log() {
  local file max_bytes
  file="$1"
  max_bytes="${2:-$(claude_smart_log_max_bytes)}"
  shift 2
  mkdir -p "$(dirname "$file")"
  claude_smart_trim_log_file "$file" "$max_bytes"
  printf '%s\n' "$*" >> "$file"
  claude_smart_trim_log_file "$file" "$max_bytes"
}

# Spawn a command fully detached from the current shell so a hook timeout
# (Claude Code's install/SessionStart budget) cannot kill it mid-flight.
# POSIX: setsid → python3 os.setsid → nohup (in that order of strength).
# Windows: nohup alone — Git Bash has no setsid, no process groups, and
# `os.setsid()` is POSIX-only; nohup ignores SIGHUP which is enough to
# survive the parent console closing. The python3 fallback is gated on a
# real-interpreter probe (-V) so the Windows App Execution Alias stub doesn't
# get invoked. Stdin is closed so the child cannot inherit a tty. Use `$!`
# after this call to capture the pid.
#
# On EVERY platform stdout/stderr are closed too, unless the caller sets
# CLAUDE_SMART_SPAWN_KEEP_OUTPUT=1 to point them at a log file. Claude Code
# hands a hook a socketpair for stdout/stderr and waits for EOF on it; a
# detached daemon that inherits those fds never closes them, so the session
# hangs on "running SessionStart hooks" forever. The hook's own timeout does
# not save it -- the hook's shell has already exited while the daemon holds
# the fds.
#
# On POSIX, fd 9 is closed for the same reason: smart-install.sh holds its
# install lock through `flock 9` while it starts services, and a daemon that
# inherits the fd keeps that lock after the installer exits, so every later
# install waits on it forever. (Windows has no flock; the pid-file lock there
# opens no fd.)
_claude_smart_exec_detached_posix() {
  # Permanently close inside the child. A temporary function redirection can
  # leave a saved copy open across exec in Bash 3.2.
  exec 9>&-
  if command -v setsid >/dev/null 2>&1; then
    exec setsid nohup "$@"
  elif _CS_PY=$(claude_smart_resolve_python) && [ -n "$_CS_PY" ]; then
    exec "$_CS_PY" -c 'import os,sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' "$@"
  else
    exec nohup "$@"
  fi
}

claude_smart_spawn_detached() {
  if claude_smart_is_windows; then
    if [ "${CLAUDE_SMART_SPAWN_KEEP_OUTPUT:-}" = "1" ]; then
      nohup "$@" < /dev/null &
    else
      nohup "$@" < /dev/null > /dev/null 2>&1 &
    fi
    return 0
  fi
  # `$!` is a shell-global "most recent background pid", so it survives the
  # extra function layer and callers can still read it after this returns.
  if [ "${CLAUDE_SMART_SPAWN_KEEP_OUTPUT:-}" = "1" ]; then
    (_claude_smart_exec_detached_posix "$@") < /dev/null &
  else
    (_claude_smart_exec_detached_posix "$@") < /dev/null > /dev/null 2>&1 &
  fi
}

# Terminate a process and (on POSIX) its whole process group, escalating
# from TERM to KILL after a short grace period. On Windows there are no
# POSIX process groups, so we use `taskkill /T /F /PID` which walks the
# child-process tree via the Windows job-object/parent-pid relationships
# — the closest equivalent to a group kill.
#
# Windows-specific subtlety: in Git Bash / MSYS, `$!` for a backgrounded
# job returns the MSYS pid (an internal counter), NOT the native Windows
# pid that taskkill needs. `ps -W` (or `-o winpid=`) exposes the WINPID
# column for the translation. If the lookup fails we fall back to
# treating the input as a native pid, so callers can pass either an MSYS
# pid (recorded via $!) or a Windows pid (from tasklist) interchangeably.
# The `//T //F //PID` syntax escapes Git Bash's MSYS path-mangling of
# arguments that begin with `/`.
claude_smart_kill_tree() {
  pid="$1"
  [ -z "$pid" ] && return 0
  if claude_smart_is_windows; then
    # Git Bash's `ps` is the procps fork, not BSD/Linux ps; it has no
    # -o option but its default header is `PID PPID PGID WINPID TTY ...`,
    # so column 4 of the data row is the Windows pid. awk extracts it
    # without depending on -o support.
    target=""
    if command -v ps >/dev/null 2>&1; then
      target=$(ps -p "$pid" 2>/dev/null | awk 'NR==2 {print $4}' | tr -d ' \r\n' || true)
    fi
    [ -z "$target" ] && target="$pid"
    if command -v taskkill >/dev/null 2>&1; then
      taskkill //T //F //PID "$target" >/dev/null 2>&1 || true
    else
      kill -TERM "$pid" 2>/dev/null || true
      sleep 0.5
      kill -KILL "$pid" 2>/dev/null || true
    fi
    return 0
  fi
  current_pgid=""
  if command -v ps >/dev/null 2>&1; then
    current_pgid=$(ps -o pgid= -p "$$" 2>/dev/null | tr -d ' ')
  fi
  if [ -n "$current_pgid" ] && [ "$pid" = "$current_pgid" ]; then
    return 0
  fi
  if ! kill -TERM -- "-$pid" 2>/dev/null; then
    kill -TERM "$pid" 2>/dev/null || true
    sleep 0.5
    kill -KILL "$pid" 2>/dev/null || true
    return 0
  fi
  for _ in 1 2 3 4 5; do
    kill -0 -- "-$pid" 2>/dev/null || return 0
    sleep 0.2
  done
  kill -KILL -- "-$pid" 2>/dev/null || true
}

claude_smart_now_epoch() {
  date +%s 2>/dev/null || {
    _CS_PY=$(claude_smart_resolve_python 2>/dev/null || true)
    [ -n "$_CS_PY" ] || return 1
    "$_CS_PY" - <<'PY'
import time

print(int(time.time()))
PY
  }
}

claude_smart_path_mtime_epoch() {
  path="$1"
  mtime=""
  [ -e "$path" ] || return 1
  mtime="$(stat -f %m "$path" 2>/dev/null || true)"
  case "$mtime" in
    ''|*[!0-9]*) ;;
    *) printf '%s\n' "$mtime"; return 0 ;;
  esac
  mtime="$(stat -c %Y "$path" 2>/dev/null || true)"
  case "$mtime" in
    ''|*[!0-9]*) ;;
    *) printf '%s\n' "$mtime"; return 0 ;;
  esac
  _CS_PY=$(claude_smart_resolve_python 2>/dev/null || true)
  [ -n "$_CS_PY" ] || return 1
  "$_CS_PY" - "$path" <<'PY'
import os
import sys

print(int(os.path.getmtime(sys.argv[1])))
PY
}

# Authenticated by the physical prepared root, independent of whichever
# host starts it. Keep session attribution in the host's registered package.
claude_smart_route_guided_service() {
  local root="$1" script="$2" action="$3" account native_account id state physical expected selected
  local capability="$root/guide-service-cutover" receipt="$root/guide-service-account-home"
  [[ -e "$capability" || -L "$capability" ]] || return 0
  [[ -f "$capability" && ! -L "$capability" && -f "$receipt" && ! -L "$receipt" ]] || return 1
  id="$(<"$capability")"
  [[ "$id" =~ ^runtime-[A-Za-z0-9]{6}$ ]] || return 1
  native_account="$(<"$receipt")"
  account="$native_account"
  if claude_smart_is_windows; then
    account="$(cygpath -u -- "$native_account")" || return 1
  fi
  [[ "$account" == /* ]] || return 1
  state="$account/.claude-smart/guided-runtimes"
  physical="$(cd "$root" && pwd -P)" || return 1
  expected="$(cd "$state" && pwd -P)/$id/plugin" || return 1
  [ "$physical" = "$expected" ] || return 1
  export HOME="$account"
  if claude_smart_is_windows; then
    export USERPROFILE="$native_account"
  fi

  [[ "$action" == start ]] || return 0
  [[ -f "$state/selected" && ! -L "$state/selected" ]] || return 1
  selected="$(<"$state/selected")"
  if [[ "$selected" != "$id" ]]; then
    exec bash "$root/scripts/guided-command.sh" "$script" start
  fi
}

# Own the service start in the Bash process that may launch the child.
claude_smart_acquire_service_lease() {
  local root="$1" service="$2" lease helper windows_pid python status=1
  lease="$HOME/.claude-smart/$service.start.lease"
  [ ! -L "$lease" ] || return 1
  if claude_smart_is_windows; then
    windows_pid="$(ps -p "$$" | awk 'NR==2 {print $4}')"
    [[ "$windows_pid" =~ ^[1-9][0-9]*$ ]] || return 1
    helper="$(claude_smart_to_windows_path "$root/scripts/service-cutover-lock.ps1")" || return 1
    lease="$(claude_smart_to_windows_path "$lease")" || return 1
    MSYS2_ARG_CONV_EXCL='*' powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass \
      -File "$helper" -LeasePath "$lease" -OwnerPid "$windows_pid" -Mode Exclusive >/dev/null || return $?
  else
    # The actual service script owns fd 9. Its detacher closes that fd
    # permanently before starting a long-lived child.
    exec 9<>"$lease" || return 1
    if command -v flock >/dev/null 2>&1; then
      flock -n -x -E 75 9 2>/dev/null && return 0
      status=$?
      if [ "$status" = 75 ]; then
        exec 9>&-
        return 75
      fi
    fi
    python="$(claude_smart_plugin_python "$root")"
    if [ ! -x "$python" ]; then
      python="$(claude_smart_resolve_python)" || python=""
    fi
    if [ -n "$python" ]; then
      "$python" -I "$root/scripts/service-cutover-flock.py" exclusive 9 && return 0
      status=$?
    elif command -v perl >/dev/null 2>&1; then
      perl -MFcntl=:flock -e '
        open(my $lease, "<&=9") or die $!;
        exit(flock($lease, LOCK_EX | LOCK_NB) ? 0 : ($!{EWOULDBLOCK} ? 75 : 1));
      ' && return 0
      status=$?
    fi
    exec 9>&-
    return "$status"
  fi
}

# Verify guided selection while holding the same native lease as standalone.
claude_smart_admit_service_start() {
  local root="$1" service="$2" state generation runtime_path account_path id
  state="$HOME/.claude-smart/guided-runtimes"
  if [[ ! -e "$root/guide-service-cutover" && ! -L "$root/guide-service-cutover" ]]; then
    claude_smart_acquire_service_lease "$root" "$service"
    return $?
  fi
  [ -f "$root/guide-prepared-runtime" ] && [ -d "$state" ] || return 1
  account_path="$(cd "$state" && pwd -P)" || return 1
  runtime_path="$(cd "$root" && pwd -P)" || return 1
  generation="${runtime_path%/plugin}"
  id="${generation##*/}"
  [[ "$generation" == "$account_path/$id" && "$id" =~ ^runtime-[A-Za-z0-9]{6}$ ]] || return 1
  [ "$(<"$root/guide-prepared-runtime")" = "$id" ] || return 1
  claude_smart_acquire_service_lease "$root" "$service" || return $?
  [ -f "$state/selected" ] && [ ! -L "$state/selected" ] && [ "$(<"$state/selected")" = "$id" ] || return 1
  . "$root/scripts/guided-service-state.sh" || return 1
  claude_smart_guided_predecessor_drained "$state" "$id"
}

claude_smart_service_lock_stale_seconds() {
  value="${CLAUDE_SMART_SERVICE_LOCK_STALE_SECONDS:-60}"
  case "$value" in
    ''|*[!0-9]*) printf '%s\n' "60" ;;
    *) printf '%s\n' "$value" ;;
  esac
}

claude_smart_service_lock() {
  local name="$1" root="${2:-}" python
  if ! claude_smart_is_windows; then
    python="$(claude_smart_plugin_python "$root")"
    if [ ! -x "$python" ]; then
      python="$(claude_smart_resolve_python)" || return 1
    fi
    "$python" -I "$root/scripts/service-start-compat.py" "$HOME/.claude-smart" "$name" "$$"
    return $?
  fi
  lock_dir="$HOME/.claude-smart/$name.start.lock"
  pid_file="$lock_dir/pid"
  mkdir -p "$HOME/.claude-smart"
  for _ in 1 2 3; do
    if mkdir "$lock_dir" 2>/dev/null; then
      printf '%s\n' "$$" > "$pid_file"
      return 0
    fi

    lock_pid="$(cat "$pid_file" 2>/dev/null || true)"
    now="$(claude_smart_now_epoch 2>/dev/null || printf '%s\n' "0")"
    mtime="$(claude_smart_path_mtime_epoch "$lock_dir" 2>/dev/null || printf '%s\n' "$now")"
    age=$((now - mtime))
    stale_after="$(claude_smart_service_lock_stale_seconds)"

    if [ -n "$lock_pid" ] && kill -0 "$lock_pid" 2>/dev/null; then
      return 1
    fi
    if [ -z "$lock_pid" ] && [ "$age" -lt "$stale_after" ]; then
      return 1
    fi
    if [ -n "$lock_pid" ] || [ "$age" -ge "$stale_after" ]; then
      stale_dir="$lock_dir.stale.$$"
      if mv "$lock_dir" "$stale_dir" 2>/dev/null; then
        rm -rf "$stale_dir"
        continue
      fi
    fi
    return 1
  done
  return 1
}

claude_smart_service_unlock() {
  name="$1"
  lock_dir="$HOME/.claude-smart/$name.start.lock"
  pid_file="$lock_dir/pid"
  [ -d "$lock_dir" ] || return 0
  lock_pid="$(cat "$pid_file" 2>/dev/null || true)"
  [ "$lock_pid" = "$$" ] || return 0
  rm -rf "$lock_dir"
}

claude_smart_powershell_bin() {
  for cand in powershell.exe powershell pwsh.exe pwsh; do
    if command -v "$cand" >/dev/null 2>&1; then
      command -v "$cand"
      return 0
    fi
  done
  return 1
}

claude_smart_port_listener_pids() {
  port="$1"
  if claude_smart_is_windows; then
    ps_bin="$(claude_smart_powershell_bin 2>/dev/null || true)"
    if [ -n "$ps_bin" ]; then
      PORT="$port" "$ps_bin" -NoProfile -ExecutionPolicy Bypass -Command \
        '$ErrorActionPreference="SilentlyContinue"; Get-NetTCPConnection -LocalPort $env:PORT -State Listen | Select-Object -ExpandProperty OwningProcess' \
        2>/dev/null | tr -d '\r' | awk 'NF && !seen[$1]++ {print $1}'
      return 0
    fi
    if command -v netstat >/dev/null 2>&1; then
      netstat -ano 2>/dev/null | awk -v port=":$port" '
        $1 ~ /^TCP/ && $2 ~ port "$" && $4 == "LISTENING" && !seen[$5]++ {print $5}
      '
      return 0
    fi
  fi
  command -v lsof >/dev/null 2>&1 || return 0
  lsof -tiTCP:"$port" -sTCP:LISTEN -P -n 2>/dev/null | awk 'NF && !seen[$1]++ {print $1}'
}

claude_smart_pid_command() {
  pid="$1"
  if claude_smart_is_windows; then
    ps_bin="$(claude_smart_powershell_bin 2>/dev/null || true)"
    if [ -n "$ps_bin" ]; then
      PID="$pid" "$ps_bin" -NoProfile -ExecutionPolicy Bypass -Command \
        '$ErrorActionPreference="SilentlyContinue"; $p=Get-CimInstance Win32_Process -Filter "ProcessId=$env:PID"; if ($p) { $p.CommandLine }' \
        2>/dev/null | tr -d '\r'
      return 0
    fi
    if command -v tasklist >/dev/null 2>&1; then
      tasklist //FI "PID eq $pid" //FO CSV //NH 2>/dev/null \
        | awk -F, 'NR==1 {gsub(/^"|"$/, "", $1); print $1}'
      return 0
    fi
  fi
  command -v ps >/dev/null 2>&1 || return 0
  ps -ww -p "$pid" -o command= 2>/dev/null || true
}

claude_smart_pid_parent() {
  pid="$1"
  if claude_smart_is_windows; then
    ps_bin="$(claude_smart_powershell_bin 2>/dev/null || true)"
    if [ -n "$ps_bin" ]; then
      PID="$pid" "$ps_bin" -NoProfile -ExecutionPolicy Bypass -Command \
        '$ErrorActionPreference="SilentlyContinue"; $p=Get-CimInstance Win32_Process -Filter "ProcessId=$env:PID"; if ($p) { $p.ParentProcessId }' \
        2>/dev/null | tr -d '\r'
      return 0
    fi
  fi
  command -v ps >/dev/null 2>&1 || return 0
  ps -p "$pid" -o ppid= 2>/dev/null | awk 'NF {print $1; exit}' || true
}

claude_smart_port_holder() {
  port="$1"
  pid="$(claude_smart_port_listener_pids "$port" | head -n1)"
  [ -n "$pid" ] || return 0
  cmdline="$(claude_smart_pid_command "$pid" | head -n1)"
  [ -n "$cmdline" ] || cmdline="unknown"
  printf '%s (pid %s)\n' "$cmdline" "$pid"
}

claude_smart_reap_port_listeners_matching() {
  port="$1"
  shift || true
  [ "$#" -gt 0 ] || return 1
  killed=1
  pids="$(claude_smart_port_listener_pids "$port" || true)"
  [ -n "$pids" ] || return 1
  for pid in $pids; do
    cmdline="$(claude_smart_pid_command "$pid" | tr '\n' ' ' || true)"
    [ -n "$cmdline" ] || continue
    for pattern in "$@"; do
      if [[ "$cmdline" == $pattern ]]; then
        claude_smart_kill_tree "$pid"
        killed=0
        break
      fi
    done
  done
  return "$killed"
}

# Return 0 (true) if $1 names a pid file whose pid is currently alive.
# Silent on missing/empty/stale files.
claude_smart_pid_alive_file() {
  pid_file="$1"
  [ -f "$pid_file" ] || return 1
  pid=$(cat "$pid_file" 2>/dev/null || echo "")
  [ -n "$pid" ] || return 1
  kill -0 "$pid" 2>/dev/null
}
