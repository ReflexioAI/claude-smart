#!/usr/bin/env bash
# Retained at the old launcher path so cached host commands stay valid.
set -eu
here="$(cd "$(dirname "$0")" && pwd -P)"
launcher="${0##*/}"
state="$(cd "$here/../../.." && pwd -P)"
bridge="$state/legacy-bridge"
original="$here/.$launcher.pre-cutover"
[[ -f "$bridge/home" && ! -L "$bridge/home" ]] || exit 1
# The installer already found an earlier PID in its inherited shell home.
# Let the frozen stop inspect it before rebinding ordinary commands.
if [[ "${1:-}" == stop && "${2:-}" == --inherited-home ]]; then
    set -- stop
    . "$original"
    exit
fi
HOME="$(<"$bridge/home")"
if command -v cygpath >/dev/null 2>&1; then
    HOME="$(cygpath -u -- "$HOME")"
fi
export HOME
if [[ "${1:-start}" != start ]]; then
    . "$original"
    exit
fi

skip_start() {
    printf '{"continue":true}\n'
    exit 0
}

[[ -f "$state/selected" && ! -L "$state/selected" ]] || skip_start
selected="$(<"$state/selected")"
[[ "$selected" =~ ^runtime-[A-Za-z0-9]{6}$ ]] || skip_start
. "$bridge/guided-service-state.sh" || skip_start
claude_smart_guided_predecessor_drained "$state" "$selected" || skip_start
generation="${here%/plugin/scripts}"
if [[ "${generation##*/}" != "$selected" ]]; then
    # The selected script checks its own admission before starting.
    target="$state/$selected/plugin/scripts/$launcher"
    [[ ! -L "$state/$selected" && ! -L "$state/$selected/plugin" && -f "$target" ]] || skip_start
    exec bash "$target" "$@"
fi
service="${launcher%-service.sh}"
lease="$HOME/.claude-smart/$service.start.lease"
[[ ! -L "$lease" && ( ! -e "$lease" || -f "$lease" ) ]] || skip_start
if command -v cygpath >/dev/null 2>&1; then
    windows_pid="$(ps -p "$$" | awk 'NR==2 {print $4}')"
    [[ "$windows_pid" =~ ^[1-9][0-9]*$ ]] || skip_start
    helper="$(cygpath -w -- "$bridge/service-cutover-lock.ps1")" || skip_start
    lease="$(cygpath -w -- "$lease")" || skip_start
    MSYS2_ARG_CONV_EXCL='*' powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass \
      -File "$helper" -LeasePath "$lease" -OwnerPid "$windows_pid" -Mode Exclusive >/dev/null || skip_start
else
    # Frozen detachers replace stdin of the actual detached command. Unlike
    # their temporary fd 9 redirection, that does not preserve a hidden copy.
    exec 0<>"$lease" || skip_start
    if command -v flock >/dev/null 2>&1; then
        flock -n -x 0 || skip_start
    elif command -v perl >/dev/null 2>&1; then
        perl -MFcntl=:flock -e 'exit(flock(STDIN, LOCK_EX | LOCK_NB) ? 0 : 1)' || skip_start
    else
        "$here/../.venv/bin/python" -I "$bridge/service-cutover-flock.py" exclusive 0 || skip_start
    fi
fi

[[ -f "$state/selected" && ! -L "$state/selected" && "$(<"$state/selected")" == "$selected" ]] || skip_start
claude_smart_guided_predecessor_drained "$state" "$selected" || skip_start
# Keep the real lease owner and preserve the historical script's $0.
. "$original"
