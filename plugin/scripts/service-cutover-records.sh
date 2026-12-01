#!/usr/bin/env bash
# Setup owns the native leases. Keep their legacy-visible records until setup
# sends EOF, including when the installer process exits unexpectedly.
set -eu
root="$(cd "$(dirname "$0")/.." && pwd -P)"
. "$root/scripts/_lib.sh"

cleanup() {
    claude_smart_service_unlock dashboard
    claude_smart_service_unlock backend
}
trap cleanup EXIT
claude_smart_service_lock backend "$root"
claude_smart_service_lock dashboard "$root"
printf 'held\n'
IFS= read -r _ || true
