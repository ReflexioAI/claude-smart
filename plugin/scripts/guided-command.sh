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

predecessor_drained() {
    local shutdown="$state/pending-shutdown.json" startup="$state/pending-startup" node
    [[ -e "$shutdown" || -L "$shutdown" ]] || return 0
    [[ -f "$shutdown" && ! -L "$shutdown" ]] || return 1
    # Setup records startup only after stopping the predecessor.
    if [[ -f "$startup" && ! -L "$startup" && "$(<"$startup")" == "$id" ]]; then
        return 0
    fi
    # Older registrations can leave a pending shutdown for a candidate that
    # never became selected. That record must not suppress predecessor startup.
    node="$HOME/.claude-smart/node/current/bin/node"
    if [[ ! -x "$node" ]]; then node="$HOME/.claude-smart/node/current/node.exe"; fi
    if [[ ! -x "$node" ]]; then node=$(command -v node) || return 1; fi
    "$node" -e '
      const fs = require("node:fs");
      const [file, selected] = process.argv.slice(1);
      try {
        const { id, root } = JSON.parse(fs.readFileSync(file, "utf8"));
        if (typeof id !== "string" || !/^runtime-[a-zA-Z0-9]{6}$/.test(id) ||
            (id === selected && root !== null))
          process.exitCode = 1;
      } catch (error) {
        if (error.code !== "ENOENT") process.exitCode = 1;
      }
    ' "$shutdown" "$id"
}

if [[ -e "$selection" || -L "$selection" ]]; then
    if [[ -f "$selection" && ! -L "$selection" ]]; then
        if id=$(<"$selection") && [[ "$id" =~ ^runtime-[A-Za-z0-9]{6}$ &&
              ! -L "$state/$id" && ! -L "$state/$id/plugin" &&
              -f "$state/$id/plugin/scripts/$script" ]]; then
            root="$state/$id/plugin"
            if $service_start; then
                predecessor_drained || skip_start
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
