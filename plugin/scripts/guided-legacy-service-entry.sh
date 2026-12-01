#!/usr/bin/env bash
# Stable entrypoint installed at the original cached launcher path.
set -eu
launcher_dir="$(cd "$(dirname "$0")" && pwd -P)"
. "$launcher_dir/../../../legacy-bridge/launch.sh"
