#!/usr/bin/env bash
# Setup owns the native leases. Keep their legacy-visible records until setup
# sends EOF, including when the installer process exits unexpectedly.
set -eu
root="$(cd "$(dirname "$0")/.." && pwd -P)"
. "$root/scripts/_lib.sh"

states=()
for state; do
    if claude_smart_is_windows; then
        state="$(cygpath -u -- "$state")"
    fi
    states+=("$state")
done

cleanup() {
    local state
    for state in "${states[@]}"; do
        claude_smart_service_unlock dashboard "$state"
        claude_smart_service_unlock backend "$state"
    done
}
trap cleanup EXIT
for state in "${states[@]}"; do
    claude_smart_service_lock backend "$root" "$state"
    claude_smart_service_lock dashboard "$root" "$state"
done
printf 'held\n'
IFS= read -r _ || true
