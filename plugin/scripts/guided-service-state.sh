# Shared startup admission for current and cached guided launchers.
claude_smart_guided_predecessor_drained() {
    local state="$1" id="$2"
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
