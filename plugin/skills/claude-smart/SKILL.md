---
name: claude-smart
description: Codex-only — use when the user asks to run claude-smart commands in Codex, including claude-smart show, learn, tuner, restart, dashboard, clear-all, or slash-like requests such as /claude-smart:learn. In Claude Code the native plugin slash commands handle these; do not invoke this skill there.
---

# claude-smart Commands In Codex

Codex does not currently support plugin-provided slash commands. When the user
asks for a claude-smart command, run the equivalent shell command through the
active plugin root. This skill is Codex-specific; under Claude Code the native
`/claude-smart:*` slash commands already exist, so do not fall back to the
shell commands there.

## Command Map

- Dashboard: `bash ~/.claude-smart/guided-runtimes/guided-command.sh dashboard-open.sh`
- Load the full text of injected learnings: `bash ~/.claude-smart/guided-runtimes/guided-command.sh cli.sh load --session <session-id> <id> [<id> ...]` (the injected index header gives the exact command)
- Show learned state: `bash ~/.claude-smart/guided-runtimes/guided-command.sh cli.sh show`
- Learn from the latest turn: `bash ~/.claude-smart/guided-runtimes/guided-command.sh cli.sh learn`
- Learn with a note: `bash ~/.claude-smart/guided-runtimes/guided-command.sh cli.sh learn --note "<note>"`
- Offline tuners (status, on, off, run now, review corrections): `bash ~/.claude-smart/guided-runtimes/guided-command.sh cli.sh tuner <action>`, where `<action>` is `status` (the default), `on`, `off`, `run [skills|preferences]`, `review [cursor]`, `confirm <id>`, or `reject <id>`
- Restart backend/dashboard: `bash ~/.claude-smart/guided-runtimes/guided-command.sh cli.sh restart`
- Clear all learned state: `bash ~/.claude-smart/guided-runtimes/guided-command.sh cli.sh clear-all --yes`

## Behavior

1. Treat slash-like prompts such as `/claude-smart:show` as requests to run the
   matching shell command above.
2. For `learn`, preserve any user-provided note exactly as the note text.
3. For `clear-all`, require explicit confirmation before running it because it
   deletes all reflexio interactions, preferences, and skills.
4. For `tuner on`, tell the user the tuners make model calls with their
   learning provider (the command prints the limits). Confirm or reject a
   correction only when the user names it; run `tuner review` first so they
   can see it.
5. On a standalone install without the guided launcher, run the same script
   from `~/.reflexio/plugin-root/scripts/` instead. If the selected runtime is
   unavailable, rerun `npx claude-smart install --host codex` and start a new
   Codex session.
6. After running a command, summarize the important output concisely.
