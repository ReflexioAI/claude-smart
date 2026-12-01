#!/usr/bin/env bash
# Dispatch account commands and service hooks through the selected runtime.
set -eu

script="${1:-}"
service_start=false
case "$script" in
    cli.sh|dashboard-open.sh) shift ;;
    backend-service.sh|dashboard-service.sh)
        [[ $# -eq 2 && "$2" == start ]] || exit 1
        service_start=true
        shift
        ;;
    *) echo "Unknown claude-smart account command." >&2; exit 1 ;;
esac

state="$HOME/.claude-smart/guided-runtimes"
selection="$state/selected"

skip_start() {
    printf '{"continue":true}\n'
    exit 0
}

if [[ -e "$selection" || -L "$selection" ]]; then
    if [[ -f "$selection" && ! -L "$selection" ]]; then
        if id=$(<"$selection") && [[ "$id" =~ ^runtime-[A-Za-z0-9]{6}$ &&
              ! -L "$state/$id" && ! -L "$state/$id/plugin" &&
              -f "$state/$id/plugin/scripts/$script" ]]; then
            root="$state/$id/plugin"
            if $service_start; then
                # Setup owns startup until it finishes the predecessor handoff and recovery.
                for marker in "$state/pending-shutdown.json" "$state/pending-startup"; do
                    if [[ -e "$marker" || -L "$marker" ]]; then
                        skip_start
                    fi
                done
                [[ ! -L "$selection" && -f "$selection" && "$(<"$selection")" == "$id" ]] || skip_start
                export PLUGIN_ROOT="$root" CLAUDE_PLUGIN_ROOT="$root"
            fi
            exec bash "$root/scripts/$script" "$@"
        fi
    fi
    if $service_start; then skip_start; fi
    echo "The guided runtime is unavailable. Rerun npx claude-smart setup." >&2
    exit 1
fi

# A cached guided hook has no service-start authority after deselection.
if $service_start; then skip_start; fi
root="$HOME/.reflexio/plugin-root"
if [[ ! -d "$root" ]]; then
    IFS= read -r root <"$root.txt" || exit 1
    if command -v cygpath >/dev/null 2>&1; then
        root="$(cygpath -u "$root")"
    fi
fi
exec bash "$root/scripts/$script" "$@"
