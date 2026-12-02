---
name: tuner
description: Switch on, run, or review claude-smart's local offline tuners for skills and preferences
argument-hint: "[status | on | off | run [skills|preferences] | review [cursor] | confirm <id> | reject <id>]"
allowed-tools: Bash(bash:*)
---

Manage the local offline tuners. They are off until switched on, and they make
model calls with your configured learning provider. With no argument this shows
their status. Run the bash command below and show its output verbatim.

!`launcher="$HOME/.claude-smart/guided-runtimes/guided-command.sh"; if [ -f "$launcher" ]; then bash "$launcher" cli.sh tuner "$ARGUMENTS"; else root="$HOME/.reflexio/plugin-root"; if [ ! -d "$root" ]; then IFS= read -r root <"$root.txt" || exit 1; if command -v cygpath >/dev/null 2>&1; then root="$(cygpath -u "$root")"; fi; fi; bash "$root/scripts/cli.sh" tuner "$ARGUMENTS"; fi`
