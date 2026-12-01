# Earlier launchers can see the directory and Bash PID, but not the native lease.

claude_smart_start_observation_clear() {
  local role="$1" root="$2" processes pid status args owner_seen=false helper owner
  if claude_smart_is_windows; then
    helper="$(claude_smart_to_windows_path "$root/scripts/service-start-observe.ps1")" || return 75
    owner=$(ps -p "$$" | awk 'NR==2 {print $4}')
    [[ "$owner" =~ ^[1-9][0-9]*$ ]] || return 75
    MSYS2_ARG_CONV_EXCL='*' powershell.exe -NoProfile -NonInteractive \
      -ExecutionPolicy Bypass -File "$helper" -Role "$role" -OwnerPid "$owner" || return 75
    return 0
  fi
  processes="$(exec /bin/ps -ww -U "$UID" -o pid= -o stat= -o args=)" || return 75
  local launcher="(^|[/[:space:]])$role-service[.]sh([[:space:]]|$)"
  local forwarder="^([^[:space:]]*/)?bash[[:space:]]+-c[[:space:]].*guided-command[.]sh['\"]?[[:space:]]+$role-service[.]sh[[:space:]]+start([[:space:];]|$)"
  while read -r pid status args; do
    [[ "$pid" =~ ^[1-9][0-9]*$ && -n "$status" ]] || return 75
    if [ "$pid" = "$$" ]; then
      owner_seen=true
    elif [[ "$status" != Z* && ( -z "$args" || "$args" =~ $launcher ) ]]; then
      # Cached Claude hooks may keep their command shell as our direct
      # parent. It runs the dispatcher rather than acquiring a service lock.
      if [[ "$pid" = "$PPID" && "$args" =~ $forwarder ]]; then continue; fi
      return 75
    fi
  done <<< "$processes"
  $owner_seen || return 75
}

# A peer using the current role lease will exit when it loses admission. Give
# it a chance to exit while this process holds the lease. Every attempt still
# requires positive process evidence before this caller may start.
claude_smart_wait_for_start_observation() {
  local role="$1" root="$2" attempt
  for attempt in 1 2 3; do
    claude_smart_start_observation_clear "$role" "$root" && return 0
    [ "$attempt" = 3 ] || sleep 0.1
  done
  return 75
}

claude_smart_start_file_identity() {
  local identity
  identity="$(stat -f '%d:%i' "$1" 2>/dev/null || true)"
  if [[ ! "$identity" =~ ^[0-9]+:[1-9][0-9]*$ ]]; then
    identity="$(stat -c '%d:%i' "$1" 2>/dev/null)" || return 75
  fi
  [[ "$identity" =~ ^[0-9]+:[1-9][0-9]*$ ]] || return 75
  printf '%s\n' "$identity"
}

claude_smart_start_record_snapshot() (
  local lock="$1" identity pid=""
  if [[ ! -e "$lock" && ! -L "$lock" ]]; then
    printf 'absent\n'
    return
  fi
  [[ -d "$lock" && ! -L "$lock" ]] || return 75
  identity="$(claude_smart_start_file_identity "$lock")" || return 75
  shopt -s nullglob dotglob
  set -- "$lock"/*
  if [ "$#" -ne 0 ]; then
    [[ "$#" -eq 1 && "$1" == "$lock/pid" && -f "$1" && ! -L "$1" ]] || return 75
    pid="$(cat "$1")" || return 75
    # An older shell can exit after opening the PID file and before writing.
    [[ -z "$pid" || "$pid" =~ ^[1-9][0-9]{0,8}$ ]] || return 75
  fi
  printf '%s:%s\n' "$identity" "$pid"
)

claude_smart_publish_start_record() {
  local role="$1" root="$2" lock="$3" staging="$4"
  local before latest pid owner_identity pid_identity
  claude_smart_wait_for_start_observation "$role" "$root" || return 75
  before="$(claude_smart_start_record_snapshot "$lock")" || return 75
  if [ "$before" != absent ]; then
    pid="${before##*:}"
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then return 75; fi
  fi
  latest="$(claude_smart_start_record_snapshot "$lock")" || return 75
  [ "$latest" = "$before" ] || return 75
  if [ "$before" != absent ]; then
    mv "$lock" "$staging/previous" || return 75
    latest="$(claude_smart_start_record_snapshot "$staging/previous")" || return 75
    if [ "$latest" != "$before" ]; then
      if [[ ! -e "$lock" && ! -L "$lock" ]]; then
        mv "$staging/previous" "$lock" || return 75
      fi
      return 75
    fi
  fi
  mkdir "$lock" 2>/dev/null || return 75
  owner_identity="$(claude_smart_start_file_identity "$lock")" || return 75
  # Do not overwrite an earlier writer. An interruption after the open
  # leaves the recoverable empty PID record that earlier scripts also use.
  [[ ! -e "$lock/pid" && ! -L "$lock/pid" ]] || return 75
  ( set -C; printf '%s\n' "$$" > "$lock/pid" ) 2>/dev/null || return 75
  pid_identity="$(claude_smart_start_file_identity "$lock/pid")" || return 75
  claude_smart_wait_for_start_observation "$role" "$root" || return 75
  latest="$(claude_smart_start_record_snapshot "$lock")" || return 75
  [ "$latest" = "$owner_identity:$$" ] || return 75
  [ "$(claude_smart_start_file_identity "$lock/pid")" = "$pid_identity" ] || return 75
}
