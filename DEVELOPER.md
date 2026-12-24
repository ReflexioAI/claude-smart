# Developer Guide

Internal notes for maintainers of `claude-smart`. End-user install instructions live in [README.md](./README.md); this file covers per-host install details and the release loop.

## Repository layout

| Path | Purpose |
| --- | --- |
| `plugin/` | Claude Code plugin — hooks, slash commands, install script, and the Python package |
| `plugin/src/claude_smart/` | Python package — hook handler, CLI, reflexio adapter |
| `plugin/pyproject.toml` | Python manifest for the plugin (deps + console scripts for the plugin venv); npm-only, not published to PyPI |
| `tests/` | Pytest suite for the Python package (see [Tests](#tests) for bundle preparation and commands) |
| `bin/claude-smart.js` | Node wrapper so `npx claude-smart install` works |
| `bin/install-guide.js` | Dependency-free guided install/uninstall UI and configuration selection |
| `package.json` | npm manifest — ships `bin/`, marketplace metadata, `plugin/`, `README.md`, and `LICENSE` |
| `plugin/.claude-plugin/plugin.json` | Plugin metadata read by Claude Code |
| `.claude-plugin/marketplace.template.json` | Source of the marketplace entry, minus the version |
| `.claude-plugin/marketplace.json` | Marketplace entry `claude plugin marketplace add` reads — **generated at pack time, gitignored** (see below) |
| `scripts/generate-marketplace.js` | Builds the marketplace entry from the template + `package.json` version; runs via npm's `prepack` |
| `reflexio.lock.json` | Reflexio provenance — records the PyPI baseline or generated vendor bundle commit |
| `plugin/vendor/reflexio/` | Generated release-only Reflexio bundle for npm artifacts; gitignored, not committed |
| `plugin/dashboard/` | Next.js management UI for interactions, preferences, skills, configuration |
| `Makefile` | Release automation |
| `.agents/skills/`, `.agents/rules/` | Repo-local agent config -- the single stored copy |
| `.agents/plugins/marketplace.json` | Codex marketplace manifest read by `bin/claude-smart.js` and the CLI -- **not** agent config |
| `.claude/skills`, `.claude/rules` | Symlinks into `.agents/`, so there is one stored copy |

Codex reads the skills directly from `.agents/skills`. It does **not** read
`.agents/rules`: Codex takes durable repository guidance from a root
`AGENTS.md`, and this repo deliberately keeps that file untracked
(`.gitignore` lists `/AGENTS.md` under local settings), so the Python rules
apply to Claude Code only.

**Windows contributors:** `.claude/skills` and `.claude/rules` are Git symlinks. A
checkout with `core.symlinks=false` -- the default on Windows without Developer Mode
or an elevated shell -- materializes them as plain text files: `.claude/skills`
holding the literal text `../.agents/skills`, `.claude/rules` holding
`../.agents/rules`. Claude Code then finds no project config. Clone with
`git clone -c core.symlinks=true`, or run `git config core.symlinks true` followed by
`git checkout -- .claude` in an existing checkout. This affects a repo checkout only;
the published npm package ships neither directory.

## Internal invocation provenance

Native SDK subprocesses carry `CLAUDE_SMART_INTERNAL=1`; known headless Claude
entrypoints and Codex metadata prompts retain their existing guards. The hook
skips internal calls before loading handlers, so they cannot publish extractor
prompts or call the memory API. A working directory does not establish internal
origin: interactive coding inside Reflexio is eligible under the same learning
and read-only policy as any other project.

`CLAUDE_SMART_REFLEXIO_DIR` is retired. Its directory exclusion is removed,
without a fixed replacement path or selector; old assignments have no effect
and can be removed. No saved configuration is rewritten by hook startup.

## Invocation host authority

The hook dispatcher binds its declared host before loading settings; established
Cursor metadata can refine the Claude-compatible entrypoint. That context owns
attribution and event formatting. A fresh, unbound process has unknown
attribution. `CLAUDE_SMART_HOST` no longer selects either behavior, and saved
assignments remain opaque rather than being rewritten at startup.

Shared backend/dashboard services do not belong to one coding host. Installation,
start, stop and rollback use their existing ownership checks and exit status;
service commands do not emit host-specific hook JSON. Cached service hooks may
succeed with empty output. Actual event hooks keep their declared formatter.
The installer no longer guesses a missing learner from coding-host metadata:
confirmed learning selection, SDK admission and provider errors own that policy.

Native learning remains selected by `REFLEXIO_NATIVE_CLI_MODEL`. Restoring a
previous package restores its original settings; that runtime owns its historical
interpretation. Rollback tests use the frozen predecessor loader from `104bc462`,
while current startup tests exercise the actual bundled SDK admission boundary.
No new setting, host heuristic or fixed learner replaces the retired selector.
The [SDK producer cleanup](https://github.com/ReflexioAI/reflexio/pull/1159)
is independent: an older qualified bundle may still emit unused host metadata,
which current dispatchers ignore. It does not restore a configuration selector.

## Environment variables

Citation prompts use Markdown links in all hosts. The transcript reader still
recognizes older OSC 8 markers. Remove the retired
`CLAUDE_SMART_CITATION_LINK_STYLE` assignment from hook settings.

Tunables read by the plugin at runtime. Most users don't need to touch these — the confirmed guide saves policy in `~/.claude-smart/.env`, while one Python repair owner supplies genuinely missing local defaults for every host. Hook-side variables must be set in the Claude Code process environment, such as a project `.claude/settings.local.json` `env` block or user-scoped `~/.claude/settings.json`, because hooks do not read Reflexio's backend `.env` file.

| Variable | Default | Purpose |
| --- | --- | --- |
| `REFLEXIO_NATIVE_CLI_MODEL` | explicit selection required | Native generation target: `local-cli/claude-code`, `local-cli/codex`, or `local-cli/opencode`, optionally followed by `/model`. Omit the model to delegate to the selected CLI. The prepared bundled SDK validates the target. Explicit caller values, including empty opt-out, override saved settings; a save hidden by a conflicting caller refuses. The guide serializes confirmed provider/model choices into this field. |
| `CLAUDE_SMART_ALTERNATE_URL`, `CLAUDE_SMART_ALTERNATE_API_KEY` | unset | Private saved connection for the other backend. Setup and Configure rotate this pair with the active `REFLEXIO_URL` and `REFLEXIO_API_KEY` on a mode switch. Each key stays with its endpoint origin. Selecting a dashboard view leaves the active runtime unchanged. |
| `REFLEXIO_EMBEDDING_PROVIDER` | model-derived when unset | Embedding provider mode: `cloud`, `local_service`, `internal_service`, or `off`. |
| `REFLEXIO_EMBEDDING_SERVICE_URL` | `http://127.0.0.1:$EMBEDDING_PORT` | OpenAI-compatible embedding endpoint used by `local_service` and `internal_service`. |
| `REFLEXIO_ROW_LIMIT_INTERACTIONS` | `500` (local installer) | Existing SDK interaction-row cap, saved in `~/.claude-smart/.env`; `0` disables cap cleanup. Existing file and process overrides remain authoritative. |
| `EMBEDDING_PORT` | `8072` | Local embedding daemon port. Shared by Claude Code and Codex on the same machine. |
| `REFLEXIO_RERANK_DEVICE` | `off` in the bundled backend | claude-smart disables Reflexio's shared-service cross-encoder completely, so the local inference process skips reranker model loading and prewarm. The bundled backend owns this setting. Setup and update remove the generated predecessor default. Remove a custom `REFLEXIO_RERANK_ENABLED` assignment before upgrading. |
| `CLAUDE_SMART_CITATIONS` | `on` | Controls the final `✨ claude-smart rule applied` marker instruction. `on` (default) injects a compact instruction asking the assistant to cite only memories that materially changed the answer. `off` skips injection of the citation instruction entirely and strips any stray marker line from the assistant text before publishing. Legacy values `auto` and `marker-only` are accepted as enabled aliases. Set in Claude Code settings (hook env), not `~/.reflexio/.env`. |
| `CLAUDE_SMART_DASHBOARD_URL` | Local URL using `DASHBOARD_PORT` (3001 by default) | Base URL for local citation links and learning-stall notices. Set it for a public dashboard origin such as a reverse proxy. Model-facing citation links use short `/rules/{citationId}` resolver URLs; canonical direct links remain `/skills/project/{id}`, `/skills/shared/{id}`, and `/preferences/project/{id}`. `/preferences/{id}` remains a compatibility alias. |
| `CLAUDE_SMART_CLI_PATH` | Selected native host executable | Override the native-learning executable independently of the coding integration. For OpenCode, select the executable itself. The launcher resolves known Windows npm shims and uses the bundled adapter for other Windows batch launchers adopted from an existing setup. |
| `CLAUDE_SMART_MAX_INJECTED_ITEMS` | `6` | Total results one UserPromptSubmit or PreToolUse search may return across its three collections. Enforced as a per-collection `top_k` of `cap // 3` (at least 1), so nothing the server marks as served is dropped. `0` removes the cap (`top_k` 5); empty or invalid values use the default. Hook env. |
| `CLAUDE_SMART_STATE_DIR` | `~/.claude-smart/sessions/` | Where the per-session JSONL buffer lives. On POSIX, an absolute directory also owns the diagnostic `hook.log`. Windows and relative or default paths use `~/.claude-smart/hook.log` for diagnostics. |
| `CLAUDE_SMART_NODE_LTS_MAJOR` | `26` | Major version used when the installer downloads private Node.js/npm into `~/.claude-smart/node/current`. |
| `CLAUDE_SMART_NODE_BASE_URL` | `https://nodejs.org/dist/latest-v${CLAUDE_SMART_NODE_LTS_MAJOR}.x` | Override the Node.js download base URL for tests, mirrors, or recovery. |
| `CLAUDE_SMART_BACKEND_AUTOSTART` | `1` | Set to `0` to stop the SessionStart hook from spawning the reflexio backend on `localhost:8071`. |
| `CLAUDE_SMART_DASHBOARD_AUTOSTART` | `1` | Set to `0` to stop the SessionStart hook from spawning the Next.js dashboard on `localhost:3001`. |
| `REFLEXIO_URL` | `http://localhost:8071/` | Point the plugin at a non-local reflexio backend. |

When upgrading, confirm setup before opening the new dashboard. Setup converts
the previously saved connection for the other backend and removes the old
role-specific rows. Configure saves can perform the same conversion. If the
old file has a separate credentialed endpoint for the active backend as well,
pass the endpoint to retain with Setup's `--url` option. In Configure, enter
the legacy endpoint to use its saved key, or re-enter the active endpoint's
key to confirm that you want to keep it. Unrelated saves leave both entries
available for that choice.
Saving a blank key for the active managed endpoint returns the runtime to the
saved local connection if one exists, and erases the managed credential.

Keep the settings file private when rolling back. Older releases can use the
current active pair, and their dashboard needs the fallback pair re-entered
under the old fields for its role. The fallback URL and key remain together in
the saved settings.

The bundled Claude Smart backend serves its bound SQLite database through
one supervised application. For users who set `CLAUDE_SMART_BACKEND_WORKERS`
above one, the bundled preflight preserves the existing service and asks
them to choose how to run it. Remove the retired setting to use the bundled
backend.

For multiple workers, first verify that the settings address is already bound
to the Claude Smart SQLite database. Use the same exported Reflexio home for
verification and launch. It defaults to `$HOME` for the bundled backend.
If you started the bundled backend with a custom exported `REFLEXIO_LOG_DIR`,
set that same value here. From the standalone Reflexio installation's Python
environment, run:

```sh
export REFLEXIO_ENV_FILE="$HOME/.claude-smart/.env"
export REFLEXIO_LOG_DIR="${REFLEXIO_LOG_DIR:-$HOME}"
python -c 'import os; from pathlib import Path; from reflexio.local_instance import configured_local_org_id; raise SystemExit(configured_local_org_id(address=Path(os.environ["REFLEXIO_ENV_FILE"])) != "claude-smart")'
```

If this check fails because an older install has no binding, remove the retired
worker setting and start the current bundled backend once during a maintenance
window. Its startup pins the existing database and records the binding. Repeat
the check before switching.

Once the binding verifies, save `CLAUDE_SMART_BACKEND_AUTOSTART=0` in
`~/.claude-smart/.env` and clear or disable any exported overrides in your
coding hosts and shells. Verify that the bundled backend stays stopped before
launching standalone Reflexio. Keep autostart disabled until Setup saves the
standalone endpoint so both processes cannot open the same database.

If you use native learning, verify the intended CLI executable. Put it on
the standalone process's `PATH` or set `CLAUDE_SMART_CLI_PATH` to its absolute
path. A guided runtime's launcher receipt is specific to that runtime.

Run standalone Reflexio on a different loopback port. Use a directory without
a `.env` file so the explicit settings path is selected, including when
`~/.claude-smart` is a symlink.

```sh
reflexio services start --only backend --backend-port 18071 --no-reload --workers 2
```

Select that explicit local URL in Setup. If the standalone endpoint requires
an API key, save its key for that endpoint in Configure. The CLI uses the
existing SQLite binding at that settings-file address.

The recorded embedded launcher owns its port through instance preparation,
model warmup, database recovery, and listener retries. Session hooks let it
continue until it exits. Remove any old `CLAUDE_SMART_BACKEND_START_GRACE_SECONDS`
assignment. If startup itself stalls outside SQLite recovery, the SDK
supervisor stops it and a later session can start the backend. If the listener
stalls after bind, the supervisor restarts that child. Use Setup to restart a
launcher that is itself unresponsive.

Backend and dashboard services are shared across sessions and coding hosts.
Session completion publishes its tail and releases session state; it does not
stop shared services or background learning. OpenCode disposal follows the same
boundary. The former `CLAUDE_SMART_BACKEND_STOP_ON_END` and
`CLAUDE_SMART_DASHBOARD_STOP_ON_END` settings are retired and ignored. Existing
assignments can be removed; updates do not rewrite the saved environment.

Use the existing explicit service controls when teardown is intended:
`bash <active-plugin-root>/scripts/backend-service.sh stop` and
`bash <active-plugin-root>/scripts/dashboard-service.sh stop`. Installation
replacement, restart and uninstall retain their existing stop/ownership checks.
Cached old service `session-end` commands return before loading configuration or
probing processes; current hook manifests and adapters no longer call them.

On POSIX, hook diagnostics follow the selected absolute session directory. If you previously set
`CLAUDE_SMART_HOOK_LOG`, remove that assignment and point any log consumer at
the selected absolute directory's `hook.log` (or `~/.claude-smart/hook.log` on Windows or for a default
or relative session location). Existing logs and session buffers stay at their previous paths.

Native admission lives in `plugin/src/claude_smart/native_selection.py` and
is reused by prepared validation and backend startup. The bundled SDK owns
native syntax; `env_config.py` owns confirmed settings publication and recovery.

The backend child reads the canonical native target directly. Coding-host
identity never chooses learning execution. Hook, dashboard and installer parents
do not export a file-loaded target into their long-lived environment. Workers
retain the selected target, including empty opt-out. Invalid native intent
refuses rather than falling back to an HTTP provider.

`CLAUDE_SMART_USE_LOCAL_CLI`, `CLAUDE_SMART_LEARNING_PROVIDER`, and
`CLAUDE_SMART_LEARNING_MODEL` are retired runtime selectors. Confirmed
`npx claude-smart setup` / `update` converts an unambiguous saved selection,
preserving host, model and cloud opt-out. A coding-host-only fallback cannot
establish learning intent; choose its provider explicitly. Conflicting saved
choices require an explicit canonical target or provider selection. Remove
obsolete exported selectors from the calling shell; normal starts reject saved
retired fields, including empty assignments, and nonempty exported selectors.
They do not rewrite saved settings.

Conversion validates staged settings through the prepared SDK under the shared
settings lock and compare-and-swap. It keeps the exact original file in private
`~/.claude-smart/native-selection-history/<sha256>.env` recovery storage before
publication; these files contain secrets and must not be published. Failed
validation leaves the original intact. Existing model roles, accounts,
executable overrides and learned data are preserved. The dashboard's explicit
"Choose cloud models" action selects an empty native target; Save then confirms
conversion, while unrelated settings saves keep legacy choices untouched.

Old missing or blank target fields do not prove cloud intent: earlier launchers
could still select a local CLI. Setup therefore requires an explicit provider or
canonical target, including an explicitly empty caller value for cloud models.
The settings owner records confirmation using a generated leading comment,
`# claude-smart: native learning confirmed v1`, so saved empty targets remain
unambiguous on restart. This is file-format metadata, not another setting.
Initial confirmation also archives the exact original file. The legacy-import
sentinel remains first when present. Unattended setup never infers a learning
provider from `--host`.
For an ambiguous legacy file with a custom executable, supply the canonical
native target explicitly to confirmed setup to retain the executable binding.
An explicit `--provider` choice replaces that binding by design.

`CLAUDE_SMART_CLI_MODEL` remains rejected: record the effective model, choose its
canonical native target, and remove the obsolete assignment. An incomplete SDK
bundle refuses native admission before an existing backend is replaced.
A saved Claude Code Sonnet role pin needs `local-cli/claude-code/sonnet`;
leaving the target model unspecified does not override that pin.

For OpenCode use `local-cli/opencode/provider/model#variant`, or
`local-cli/opencode/#variant` to retain the default model. Move obsolete
`CLAUDE_SMART_OPENCODE_VARIANT` into this reference and remove the old setting.
The bridge passes the SDK model argument unchanged, including plain model IDs.


## Embeddings

claude-smart uses one shared local inference daemon by default. Reflexio's launcher owns a local child when `REFLEXIO_EMBEDDING_SERVICE_URL` is unset; an explicit URL attaches to a separately owned process, including when that URL is loopback. Model selection and process ownership are separate: reranking can also use the shared daemon.

`plugin/scripts/backend-inference-owner.py` asks the selected SDK launcher for that same ownership decision. Backend health/compatibility checks and stale-child cleanup follow it rather than `CLAUDE_SMART_USE_LOCAL_EMBEDDING`. Attached inference does not require or clean up a child on the default loopback port. Unknown ownership reports degraded health and skips child cleanup. The shell accepts both LF and native Windows CRLF output. The decision is cached for one backend command, and the query does not create a missing environment file. It uses the backend launcher's plugin working directory and selected environment file, with implicit dotenv discovery blocked.

`CLAUDE_SMART_USE_LOCAL_EMBEDDING` is retired. The selected embedding model owns execution, the explicit service URL owns attachment, and existing timeout settings retain their budgets. The installer checks local native dependencies only for a plugin-owned colocated inference process. The dashboard no longer offers a second embedding switch. Workers call the selected service's OpenAI-compatible `/v1/embeddings` endpoint instead of loading a model in each process.

### Upgrade from the old embedding flag

Before upgrading, record the effective embedding model, endpoint, provider and
request timeout, and preserve any explicit values through their existing settings.
Stop the local backend/dashboard before editing the selected `~/.claude-smart/.env`.
Remove the retired assignment and parent-process exports; the bundled SDK rejects
active old assignments, including blanks, before normal startup. No automatic
configuration rewrite or permanent conversion command is installed.

- False never meant embeddings off or prevented the SDK launcher from owning a
  child. Removing it preserves model-based routing. Deliberate disabling uses
  canonical `REFLEXIO_EMBEDDING_PROVIDER=off`.
- Exact `1` and empty/default values made the old plugin shell choose
  `local_service` before the SDK loaded canonical file settings. A written `off`
  could be shadowed. To retain actual old behavior choose canonical local service;
  to honor the written off deliberately keep off. Resolve that policy explicitly
  before removing the old assignment; do not infer intent from the file alone.
- Other truthy spellings, such as `true`, reached SDK normalization after file
  loading and did not shadow a written provider in the same way. Preserve that
  canonical setting. When no canonical setting existed, preserve the former local
  preference with the existing `REFLEXIO_EMBEDDING_PROVIDER=local_service`.
- Keep explicit cloud models and remote endpoints. A canonical remote service
  defaults to two seconds, whereas direct library callers using the former flag
  could default to 30 seconds. Preserve any required old/default/custom budget
  explicitly with `REFLEXIO_EMBEDDING_SERVICE_TIMEOUT_MS`. Do not apply a raw
  library migration blindly to plugin startup, which already normalized modes.

The newer bundled SDK rejects retired field names in saved organization JSON.
The bundled startup runner prepares supported previous-generation local files
before its strict SQLite identity check. It preserves the old agent optimizer
switches' conjunction in `agent_playbooks_enabled`, keeps independent user
consent and custom budgets, and writes format metadata outside the logical
configuration API. Normal reads reject the retired pair. An ambiguous unmarked
file already containing the formerly ignored new name requires deliberate
offline conversion; startup must not infer consent from it.

The path pin uses the SDK's locked raw file edit, preserving extensions and an
already selected database. Its legacy-versus-derived SQLite selection is
unchanged. The actual requested backend port is checked before preparation,
including forwarded `--backend-port`; an occupied port leaves the file alone.
Stop old writers before upgrading: this check is not a reservation or a
cross-port writer detector. A failed preparation or identity pin now aborts
startup, preventing an unpinned resolver from choosing an empty derived file
beside existing history. Fix the saved policy/permissions and retry rather than
continuing into another database. With an SDK that has retired
`REFLEXIO_DEFAULT_ORG_ID`, the Claude Smart launcher drops an inherited
assignment and uses the SDK's saved local binding for `claude-smart`. Remove
any hand-written assignment from the dotenv file before upgrading.

Untagged SQLite still selects SQLite. If startup reports historical aliases such
as `storage_type`, use its existing
offline `python -m reflexio.cli config upgrade-file INPUT --output COPY` command with
the plugin virtualenv Python. Keep the original, inspect the separate canonical
copy (including the SQLite path and backend tag), then back up and replace the
selected JSON only after verification. Stop services first. This operation does
not migrate env files or choose a different database; the plugin retains its
existing explicit legacy SQLite path pin after conversion.

The launcher no longer exports the retired `INTERACTION_CLEANUP_THRESHOLD` or
unused `INTERACTION_CLEANUP_DELETE_COUNT`. Local installation records its existing
500-row interaction budget through `REFLEXIO_ROW_LIMIT_INTERACTIONS` only when
that setting is absent. Preserve custom old caps with the canonical setting and
remove old assignments before startup. Existing canonical file values are never
replaced by a launcher default; zero still disables cap cleanup. This is retention
compatibility for the SDK upgrade and earns no configuration-count reduction.

The bundled old and new SDKs both choose MiniLM when the embedding model is
unconfigured. Credential availability must not silently replace an explicit
cloud model. The authenticated local-CLI opt-in remains independent.

Supported local models are `local/nomic-embed-v1.5`, `local/nomic-embed-text-v1.5`, and `local/minilm-l6-v2`. The daemon owns exactly one model for its lifetime; start a second daemon on another port if you need to serve a different model concurrently.

Hosted Reflexio deployments should use a managed embedding provider or a scalable `REFLEXIO_EMBEDDING_PROVIDER=internal_service` endpoint instead of a single-machine daemon. The local claude-smart install path assumes the shared local daemon.

## Install dependency policy

The Claude Code, Codex and OpenCode Node installers prepare their runtime
dependencies before selecting the shared plugin root. Standalone Claude Code
shell installation still maintains the pointer for slash commands.
OpenCode stages a new loader beside its destination or opens an existing
generated loader for refresh before removing legacy registrations. Failure
to prepare the loader preserves the existing registration.

`install`, `update`, `setup`, and `uninstall` use the guided coordinator. It invokes
the existing per-agent workers sequentially, captures their output in private log
files, and starts shared services once after successful installation. Each worker
retains its runtime and rollback boundary; dependency downloads reuse caches.
Terminal configuration is collected and confirmed before writes. Noninteractive
first installs require an explicit backend; multi-agent local installs also need
a saved or explicit learning provider. Secrets are accepted via hidden input or a
named environment variable, persisted in the private `.env`, and never included
in the configuration summary. Run `node --test tests/install-guide.test.js` for
the guide's selection and partial-failure contracts.

Vanilla install support means the user has installed the host (`claude`,
`codex`, or `opencode`) and the installer runner (`npx`, which needs Node), but
does not need global Python, uv, Node/npm for plugin runtime, npm packages, or
embedding model files. The plugin bootstraps runtime dependencies into user
state:

| Dependency | Installed/managed by | Location |
| --- | --- | --- |
| Python 3.12 env and Python packages | `uv sync --locked --python 3.12` | plugin `.venv`; for the Claude Code install (macOS/Linux) a symlink to `~/.claude-smart/venvs/claude-code-<id>`, so Claude Code's per-version plugin cache copy skips it. Successful updates retain prior Claude environments until explicit uninstall because cached hook roots may still reference them. |
| Runtime uv | installer if missing | `~/.local/bin` or `~/.cargo/bin` |
| Runtime Node.js/npm | installer if missing | `~/.claude-smart/node/current` |
| Dashboard packages/build | installer or first dashboard start | `plugin/dashboard/node_modules`, `plugin/dashboard/.next` |
| Local embedding model | Chroma/ONNX on first use | `~/.cache/chroma/onnx_models/all-MiniLM-L6-v2/` |

Supported native vanilla targets are Apple Silicon macOS 14+ and Windows x64;
Linux remains supported when host hooks run locally and wheels are available.
Intel Mac, macOS 13 or older, and Windows ARM should fail before dependency sync
with a visible unsupported-platform message because the current ML dependency
stack does not publish a complete native wheel set for those targets.

On native Windows, Claude Code and OpenCode hooks still need a Git
Bash-compatible `bash` for the bundled shell scripts. The installers bootstrap
claude-smart-owned runtime dependencies, but do not install host CLIs (`claude`,
`codex`, `opencode`) or Git Bash.

### Vendored Reflexio requirements

Installs run `uv sync --locked` (the PyPI `reflexio-ai` baseline and its
dependencies), then install the generated `plugin/vendor/reflexio` over it with
`--no-deps`. A requirement the vendored Reflexio adds or raises beyond the PyPI
baseline is therefore installed only if `plugin/uv.lock` already provides it.
Two checks cover every requirement, so `plugin/pyproject.toml` lists only what
claude-smart itself imports:

- `make check-vendor-requirements` (`scripts/check-vendor-requirements.py`)
  reads the vendored `pyproject.toml` `[project].dependencies` and walks the
  locked graph for Linux x86_64/aarch64, macOS arm64 and Windows x64 on Python
  3.12. It runs in CI after vendoring, in `scripts/release-with-reflexio.sh`,
  and in `make release-npm` / `publish-npm`. With no vendor bundle it passes and
  says so. On failure, add the named requirement to `plugin/pyproject.toml` and
  run `make relock`.
- After each `--no-deps` install (`smart-install.sh`, `backend-service.sh`,
  `bin/claude-smart.js`), `uv pip check --python <plugin python>` must pass;
  otherwise the install aborts naming the missing package.

When changing dependencies, verify:

```bash
uv sync --project plugin --locked --dry-run --python 3.12 --python-platform x86_64-pc-windows-msvc
uv sync --project plugin --locked --dry-run --python 3.12
make check-vendor-requirements
cd plugin/dashboard && npm ci --omit=dev && npm run build   # what user installs run
```

Also check the published package surface:

```bash
npm pack --dry-run --json
```

## Host install notes

Condensed install/uninstall commands live in the [README Quick Start](./README.md#quick-start); this section holds the per-host details behind them.

The public guide confirms connection/learning/read-only/sharing policy once.
Private host workers consume saved connection fields and reject incomplete policy
before package/service effects. The prepared Python `env_config bootstrap-repair`
owner supplies missing local defaults under its native lock for every host;
standalone shell repair retains the same owner. Workers do not default/rewrite
saved HOST or compensate it on failure/removal. Existing HOST text remains a
legacy target fallback for the pinned SDK, not the identity of the last installed
integration. No guided-config marker is required. Removal can complete with broken
settings and report that shared-service refresh needs repair instead of guessing.

The guide records the Git executable it discovers for each prepared runtime.
Hooks and slash commands use it to keep project IDs stable in linked worktrees
when the host starts them with a smaller PATH. If Git moves to a location
available only from your login profile, rerun setup to discover it. Standalone
hooks and slash commands request installation repair when their Python module
cannot load. Standalone repair refreshes unusable Git bindings and records the
service tools it resolves, including Node, npm, uv, and native host launchers.

For the bundled backend, setup also records the default Claude Code or Codex
launcher it resolves. The backend uses that executable for the matching native
host and checks that it is still available before replacing a running service.
Explicit launcher overrides take precedence.

Hooks, slash commands, and services inherit the host's PATH. The npm installer
records fallback directories for service tools it finds during setup. If your
tools are available through a shell-specific shim, run setup from a terminal
that can resolve them. Standalone shell repair can install `uv` and Node in
their existing per-user locations. The old
`CLAUDE_SMART_LOGIN_PATH_TIMEOUT_SECONDS` assignment has no effect.

### Claude Code

`npx claude-smart install` copies the npm package to
`~/.claude-smart/claude-code/claude-smart`, registers that copy as the
`reflexioai` local marketplace, installs the plugin, and bootstraps
`<copy>/plugin`. Claude Code runs a local-directory marketplace plugin in place,
so that dir is the runtime root (`~/.reflexio/plugin-root` points at it); the
`~/.claude/plugins/cache` entry Claude Code records is not used. The copy exists
because the npx dir the installer runs from may be pruned by npm.

`ReflexioAI/claude-smart` cannot be installed as a GitHub marketplace: the
generated `plugin/vendor/reflexio` runtime is gitignored and exists only in
packaged npm artifacts, so the marketplace manifest is generated at pack time
rather than committed (see [Versioning](#versioning)). `claude plugin
marketplace add ReflexioAI/claude-smart` therefore fails with `Marketplace file
not found` instead of installing a plugin whose backend can never start.

For anyone already in that state from an earlier release, rerunning
`npx claude-smart install` repairs it: re-adding the marketplace re-points the
existing `reflexioai` entry at the packaged copy, which carries the vendor bundle.

`npx claude-smart uninstall` uninstalls the plugin, stops services, removes the
`reflexioai` marketplace, and deletes the copy; learned data under `~/.reflexio/`
and `~/.claude-smart/` is preserved.

A standalone session keeps a valid manually selected compatibility root and
repairs missing links or stale managed-cache targets. To switch to a different
development checkout intentionally, run
`bash /path/to/claude-smart/plugin/scripts/ensure-plugin-root.sh /path/to/claude-smart/plugin --force`.
Remove the old `CLAUDE_SMART_PLUGIN_ROOT_FOLLOW_SESSION` assignment from your
environment or dotenv file. Guided setups select their runtime through the
existing installer.

Broken `~/.reflexio/plugin-root` repair also reads Claude's bounded
`plugin list --json` inventory, using `readFromFolder` when declared and otherwise
`installPath`, before the existing stable/Codex fallbacks. Malformed, foreign,
errored or unavailable source records do not supply a root; an unavailable declared
folder does not fall back to that record's older cache. This is read-only source
discovery, not ownership for source deletion, a complete list of already-running
sessions, or qualification for a configuration-format cutover.

### Codex

Installers and hook discovery use `CODEX_HOME` when set, falling back to `~/.codex`. Configuration, plugin caches, and hook trust remain in that account home. Run the installer with the same `CODEX_HOME` as the Codex session you want to update.

The installer prepares the npm package at `$CODEX_HOME/claude-smart/runtime`
(default `~/.codex/claude-smart/runtime`). Its `plugin/` owns the Python venv
and dashboard dependencies/build. The marketplace under `$CODEX_HOME/claude-smart/marketplace` and versioned plugin cache
contain only package files: Codex validates their entire tree and rejects
dependency symlinks such as `node_modules/.bin/acorn`. Patched hook commands
pass `--runtime-root` to the external runner, overriding the cache path Codex
supplies through `PLUGIN_ROOT`/`CLAUDE_PLUGIN_ROOT`. Reinstall/update uses the
existing package lock, runtime reuse, and rollback mechanism; uninstall removes
the account runtime along with the cache.

`npx claude-smart uninstall --host codex` stops local claude-smart services and removes plugin/cache/config state; learned data under `~/.reflexio/` and `~/.claude-smart/` is preserved and shared with the other hosts.

### OpenCode

**Config resolution.** The installer writes one loader into the selected scope's
plugins directory: `.opencode/plugins/claude-smart.js` for a project, or
`$XDG_CONFIG_HOME/opencode/plugins/claude-smart.js` (default
`~/.config/opencode/plugins/claude-smart.js`) with `--global`. It removes legacy
claude-smart entries from every config read by that scope, after validating all
existing files. Other plugin entries remain. OpenCode 1.x and V2 both load this
single entry.

**Runtime copy.** The installer prepares `~/.claude-smart/opencode/claude-smart`
and points the loader at its compiled server. The OpenCode CLI must already be
installed. Confirmed setup preserves an effective saved executable path and its
duplicates; discovery fills only a missing saved path when OpenCode is selected
as an integration or learning provider. A nonempty caller path remains an
execution override. An unavailable explicitly configured executable requires
repair rather than silently choosing a different executable from PATH.

**Model selection.** OpenCode support uses OpenCode's plugin loader to inject relevant learned context into the system prompt of the first model request after each prompt. Learning extraction runs `opencode run` with `OPENCODE_PURE=1` from an isolated temp project. On OpenCode 1.x that skips external plugins; V2 has no pure mode, so there the extraction run loads the user's global plugins. For a new OpenCode learning setup,
`claude-smart install --provider opencode --model provider/model` saves the
model used for local learning. With no model selected,
OpenCode resolves its own default. A direct bridge invocation can pass
`--model provider/model`.

When upgrading an installation that used `CLAUDE_SMART_OPENCODE_MODEL`, record
the effective model. Move an effective legacy override to
`REFLEXIO_NATIVE_CLI_MODEL=local-cli/opencode/<model>` in `~/.claude-smart/.env`
for the existing OpenCode learning route, or pass the model directly to a standalone bridge.
If a saved learning model already overrode the legacy value, preserve that effective
model. Clear the retired OpenCode assignment from the saved environment and shell,
then run confirmed `claude-smart setup` to convert the saved provider/model/native
selection into `REFLEXIO_NATIVE_CLI_MODEL`. Keep the executable override. Restart
the local backend after successful conversion; do not retain the three retired
learning selector assignments.

**V2 plugin reload mid-turn.** OpenCode closes the old plugin instance, awaiting its cleanup and then closing its event streams, before it loads the new instance, and it holds plugin readiness until the swap is done. The old event stream therefore cannot run until the turn ends. Instead, cleanup in `plugin/opencode/v2.ts` hands each open turn, with the V1 hooks that captured it, to the next `setup()` for the same directory. That instance publishes the turn once, at its `session.execution.*` event. Events published during the swap reach no instance. If the terminal event is lost that way, the turn is published when the session's next prompt arrives. A turn that no new instance takes over is not published.

**Context injection: `session.instructions` is not used (decision for #216).** OpenCode V2 (2.2.0 and later) lets plugins attach keyed, per-session context entries with `ctx.session.instructions.entry.put`. It is an API, not a hook: OpenCode reads the entries at every step boundary and renders them as `<context key="...">` blocks after its own instruction sources, ordered by key. The first read goes into the system prompt. Later changes become durable transcript messages ("The context under … changed and supersedes the previous value"), and forks copy the entries. The bridge keeps using the `prompt` hook to search and the `context` hook to inject, for these reasons:
- The API is new and experimental. Plugins gained it on 2026-10-21, and its client methods moved under `client.experimental` a week later. OpenCode 2.1.x, which the bridge supports, does not have it.
- It would change what claude-smart stores. Today, injected learnings reach one model call and are never persisted ("Changes affect only the outgoing model call, not persisted history"). Entries are written to OpenCode's session database and transcript, and copied into forks.
- Its semantics conflict with per-search results. With one key, each new search "supersedes" the previous one and tells the model to drop learnings the server will not serve again, because of its per-session dedup. With a key per prompt, the entries grow for the life of the session. The #213 cap limits each search, not that total.
- Ordering does not decide it. Entries render after OpenCode's instruction sources, and every plugin's `context` hook runs after that, in registration order. The current append lands at the end in either case.

The `context` hook runs for every model call in a turn, but the V1 server drops a session's pending context after the first call. So tool-driven continuations, and later prompts whose learnings the server's per-session dedup suppresses, run without them. Instruction entries would close that gap. Revisit them once the API is stable and you can check on a real V2 host how they interact with compaction and session sharing.

**Windows.** On native Windows, install Git for Windows and make `bash.exe` available on `PATH` before starting OpenCode, or run OpenCode from WSL. The installer also checks the Windows local embedding runtime and writes actionable setup failures to `~/.claude-smart/install-failed`.

**Uninstall.** `npx claude-smart uninstall --host opencode` removes the `claude-smart` entry from OpenCode's plugin list and deletes the copied OpenCode package; learned data under `~/.reflexio/` and `~/.claude-smart/` is preserved.

## Public terminology and storage names

User-facing surfaces should use these names:

- **Preference** — project-scoped facts or preferences ("prefers anyio over asyncio"). Free-form bullets.
- **Project-specific skill** — project-scoped rules with trigger and rationale ("when writing a script, use pathlib because os.path is error-prone").
- **Shared skill** — cross-project rollups of project-specific skills. Shared skills can be auto generated, persisted, or rejected.

Reflexio still exposes legacy storage/API names, and claude-smart keeps those identifiers in code because they are wire-format names:

| Public term | Reflexio storage/API term |
| --- | --- |
| Preference | `user_profiles`, `profile_id`, `UserProfile` |
| Project-specific skill | `user_playbooks`, `user_playbook_id`, `UserPlaybook` |
| Shared skill | `agent_playbooks`, `agent_playbook_id`, `AgentPlaybook` |

Do not use the storage/API terms in README copy, dashboard labels, slash-command descriptions, or injected context unless documenting raw Reflexio fields for maintainers.

## Dashboard

A standalone Next.js app at `plugin/dashboard/` that gives a visual view of what
claude-smart has learned:

- **Interactions** — session list + transcript reader backed by
  `~/.claude-smart/sessions/*.jsonl` (read server-side in
  `plugin/dashboard/app/api/sessions/route.ts`).
- **Preferences / Skills** — reflexio data fetched via a proxy route
  (`plugin/dashboard/app/api/reflexio/[...path]/route.ts`) that forwards to the URL
  configured in the top bar; defaults to `http://localhost:8071`.
- **Configure** — reads and writes backend/provider settings in `~/.claude-smart/.env`
  and hook-side Claude Code settings in `.claude/settings.local.json`. Unknown
  `.env` keys (API secrets, user additions) are preserved on write and never
  returned to the browser.

Stack mirrors `reflexio/docs/` exactly (Next.js 16, Tailwind v4, shadcn
base-nova, Base UI primitives, Lucide icons, `next-themes`). Runs on port
3001 so it can coexist with reflexio's docs site on 3000.

```bash
cd plugin/dashboard
npm install
npm run dev     # http://localhost:3001
npm run build
npm run lint
```

User installs run `npm ci --omit=dev` before `npm run build`, so everything
`next build` needs belongs in `dependencies`, including `tailwindcss`,
`typescript`, `@types/react` and `@types/node` (with `tsconfig.json` present,
`next build` would otherwise install a missing one over the network).
`devDependencies` hold developer-only tools (`eslint`, `eslint-config-next`,
`@types/react-dom`, `typescript7`). The shadcn CLI is not a
dependency: `app/shadcn.css` is a copy of the `shadcn/tailwind.css` export; its
header names the source version.

TypeScript 7 ships no compiler API, and `eslint-config-next` (through
typescript-eslint) still needs one, so the dashboard follows the TypeScript 7.0
release's side-by-side setup: `typescript` is an alias of
`@typescript/typescript6` (the API for ESLint, and the `tsc6` that `next build`
runs), and `typescript7` is TypeScript 7, which `npm run typecheck` runs. The
TypeScript 7 alias is not named `@typescript/native`: typescript-eslint declares
an optional peer under that name for TypeScript 7.1, and npm 10 (Node 20/22)
then rejects the lockfile in `npm ci`. Drop both aliases once typescript-eslint
supports TypeScript 7.

`npm run lint` uses ESLint 10, which needs Node.js `^20.19.0 || ^22.13.0 ||
>=24` (the dashboard itself still builds and runs on `>=20.9.0`). The React,
import and jsx-a11y plugins that `eslint-config-next` 16.4 pulls in do not yet
list ESLint 10 in their peer ranges, so npm prints `ERESOLVE overriding peer
dependency` warnings; their rules load and report under ESLint 10.

The `postcss` override in `package.json` pins the PostCSS that Next.js uses
internally (Next.js declares an exact older internal PostCSS). It was added by
the npm audit fix in PR #42 and raised to `8.5.23` in PR #225 to clear the
PostCSS advisories up to `<=8.5.22`. Raising it further or removing it (or the
Next.js upgrade that makes it unnecessary) needs an owner decision.

**Next.js 16 caveat** — the same one reflexio/docs flags: APIs and
conventions differ from anything pre-16. Before touching route handlers or
dynamic-param types, consult `plugin/dashboard/node_modules/next/dist/docs/`.

## Versioning

`claude-smart` uses [semver](https://semver.org/). Release metadata must stay
in lockstep — if it drifts, the npm wrapper, plugin metadata, vendor bundle, and
marketplace entry can claim different versions, and users see confusing
mismatches in `claude plugin list` vs. `npm view claude-smart version`.

| File | Field |
| --- | --- |
| `package.json` | `.version` |
| `plugin/pyproject.toml` | `project.version` |
| `plugin/.claude-plugin/plugin.json` | `.version` |
| `plugin/.codex-plugin/plugin.json` | `.version` |
| `package-lock.json` | root package version |
| `plugin/uv.lock` | `claude-smart` package version |
| `README.md` | version badge |

Don't edit these by hand — use `make bump`.

`.claude-plugin/marketplace.json` is deliberately absent from this table: it does
not exist in the repo. It is generated at pack time by
`scripts/generate-marketplace.js` (npm's `prepack` hook), which stamps it with
`package.json`'s version — so it cannot drift, and there is nothing to bump.

### Why the marketplace entry is generated, not committed

The manifest is what makes a directory installable as a Claude Code marketplace.
The plugin it advertises is **incomplete in git**: `plugin/vendor/reflexio` is
generated at pack time and gitignored. If the manifest were committed,
`claude plugin marketplace add ReflexioAI/claude-smart` would install a plugin
with no Reflexio runtime — one that can never start its backend.

With the manifest absent from the repo, that command fails immediately
(`Marketplace file not found`), and the only way in is the npm package, which
carries both the manifest and the vendor bundle. `npx claude-smart install`
copies the npm package to `~/.claude-smart/claude-code/claude-smart` and
registers that copy as the marketplace, so the supported path is unaffected.
Claude Code runs a plugin from a local-directory marketplace **in place**
(`<marketplace>/plugin`), not from `~/.claude/plugins/cache`, which is why the
installer bootstraps the copy and never the npx dir (npm may prune it). As a backstop, `smart-install.sh` fails Setup outright if a host
plugin cache (`*/plugins/cache/*`) is missing the vendor bundle, since that can
only mean a GitHub-marketplace install.

Anything that installs **the checkout itself** as a marketplace must generate the
manifest first — exactly as it already generates `plugin/vendor/reflexio`. Both
artifacts are pack-time products, and neither is in git:

- `make package` / `npm pack` / `npm publish` — the `prepack` hook handles it.
- `tests/integration/integration.sh` — `prepare_marketplace_manifest` handles it,
  alongside `prepare_vendored_reflexio`.

To generate it by hand: `npm run gen:marketplace`.

## Release flow

### Prerequisites — one-time setup

1. **npm**: `npm login` (writes a token to `~/.npmrc`). claude-smart is distributed via npm only — there is no PyPI publish of claude-smart itself.
2. **uv** + **Python 3.12**: on `PATH`. The release flow shells out to `uv` (e.g. `bump` regenerates the standalone `plugin/uv.lock` via `scripts/standalone-lock.sh`; `scripts/release-with-reflexio.sh` runs `uv sync`/`uv pip install` into the plugin `.venv`) and to `python3` (`scripts/vendor-reflexio.py`, `scripts/check-reflexio-lock.py`).
3. **git**: push access to `origin` for the tag push at the end of `make release`.

### Path A: release claude-smart only

Use this path when the claude-smart changes work with the already-pinned
`reflexio-ai` dependency. Do not run `scripts/release-with-reflexio.sh` for this
path.

```bash
# 1. Make sure you're on a clean main (no staged/unstaged edits).
git checkout main
git pull --ff-only

# 2. Dry-run to confirm what will ship.
make publish-dry
#   → npm: tarball includes bin/, .agents/plugins/marketplace.json, plugin/, LICENSE, README.md, package.json

# 3. Bump, commit, tag, publish to npm, then push commit + tag.
make release VERSION=<new-claude-smart-version>
```

### Path B: release claude-smart with a published Reflexio update

Use this path when claude-smart needs a newer `reflexio-ai` version and that
Reflexio version should be a normal PyPI dependency. The Reflexio package must
be released first; `release-with-reflexio.sh` only syncs claude-smart to that
already-published release.

```bash
# 1. Release Reflexio from the Reflexio repo.
cd ../reflexio
git checkout main
git pull --ff-only
make release VERSION=<new-reflexio-version>

# 2. Sync claude-smart to the published Reflexio release.
cd ../claude-smart
git checkout main
git pull --ff-only
REFLEXIO_RELEASE_SOURCE=pypi bash scripts/release-with-reflexio.sh

# 3. Release claude-smart.
make release VERSION=<new-claude-smart-version>
```

In step 2, `release-with-reflexio.sh` verifies that the Reflexio checkout is
clean, equals `origin/main`, is tagged `v<new-reflexio-version>`, and that
`reflexio-ai==<new-reflexio-version>` exists on PyPI. It updates and commits:

```text
plugin/pyproject.toml
plugin/uv.lock
reflexio.lock.json
```

The generated commit message is:

```text
Sync Reflexio release metadata
```

Then `make release VERSION=<new-claude-smart-version>` creates the separate
claude-smart release commit and tag.

### What make release does

`make release` is an alias for `make release-npm` — claude-smart is published to
npm only. It runs these steps in order (Make evaluates the prerequisites
left-to-right) and aborts on the first failure:

1. `check-version` — regex-validates `VERSION` as semver.
2. `check-clean` — refuses to run with a dirty `claude-smart` working tree. Runs
   **before** `vendor-release`, so the tree must be clean before vendoring
   refreshes `reflexio.lock.json`.
3. `check-npm-auth` — `NPM_TOKEN` is set or `npm whoami` succeeds.
4. `vendor-release` — `python3 scripts/vendor-reflexio.py --require-clean --write`
   self-vendors the reflexio working tree (which must equal committed HEAD,
   enforced by `--require-clean`) and refreshes `reflexio.lock.json`, so a stale
   vendor bundle can never block the release.
5. `check-reflexio-lock` — `plugin/pyproject.toml`'s `reflexio-ai` pin matches
   the lock.
6. `check-reflexio-pin` — the vendored reflexio version exists on PyPI.
7. `check-vendor-reflexio` — the vendor bundle is present and its version matches
   the lock.
8. `check-vendor-requirements` — `plugin/uv.lock` installs every runtime
   requirement of the vendor bundle (see "Vendored Reflexio requirements").
9. `bump` — rewrites release metadata (and regenerates the standalone `plugin/uv.lock`).
10. `check-locked-project-version` — `plugin/uv.lock`'s claude-smart version matches
   `plugin/pyproject.toml`.
11. `git add` (`VERSION_FILES` + `LOCK_FILES`, which includes the refreshed
    `reflexio.lock.json`) + `git commit -m "Release v$VERSION"`.
12. `git tag -a v$VERSION`.
13. `publish-npm` → reruns the vendor checks, then `npm run build:opencode` +
    `npm publish --access public`.
14. `git push --follow-tags`.

### Vendor mode: unpublished Reflexio update

claude-smart is distributed via npm only, so `make release-npm` (aliased as
`make release`) is always the release command. Use vendor mode when claude-smart
needs Reflexio changes that should not or cannot be published to PyPI first: the
generated Reflexio bundle is shipped inside the npm tarball rather than pulled
from PyPI as a dependency.

```bash
bash scripts/release-with-reflexio.sh
make release-npm VERSION=<new-claude-smart-version>
```

The helper copies the committed Reflexio `HEAD` into `plugin/vendor/reflexio`,
updates and commits `reflexio.lock.json`, and leaves the generated vendor bundle
in the working tree. `make release-npm` then self-vendors again via its
`vendor-release` step (`scripts/vendor-reflexio.py --require-clean --write`),
which refuses a dirty Reflexio tree so the vendored bundle always equals the
committed Reflexio `HEAD` — a stale bundle can never block a release. Keep
`plugin/vendor/reflexio` in place until npm publish completes.

Because publish happens **before** the push, a registry failure (e.g. auth expired) leaves the commit and tag local — you can fix the cause and re-run `make publish && git push --follow-tags` without re-bumping.

### Partial / advanced flows

```bash
# Just bump the version. Useful when you want to edit CHANGELOG, amend the
# commit message, or split the bump across branches.
make bump VERSION=0.1.1
git diff                                          # inspect
git commit -am "Release v0.1.1"
git tag -a v0.1.1 -m "Release v0.1.1"
make publish                                      # npm publish (== publish-npm)
git push --follow-tags

# Full vendor-and-release in one step (npm only).
make release-npm VERSION=0.1.1

# Preview without uploading anything.
make publish-dry
```

`make help` prints the full target list.

### How users pick up the new release

Once published, end users update to the latest version with:

```bash
npx claude-smart update
```

The command re-registers the bundled npm package, repairs an incomplete Claude
cache for that version when necessary, and reinstalls the plugin. Users
run `/reload-plugins` in Claude Code to apply. Codex users run
`npx claude-smart update --host codex`, review `/hooks` if trust needs attention,
then start a new session after `/plugins` shows the installed update.

### Desktop app (claude.ai) — manual plugin upload

The Claude **desktop app** (Cowork / "local agent mode") installs plugins from a
claude.ai marketplace, and a marketplace can only sync from **git**. This repo is
deliberately non-installable from git — the vendored Reflexio runtime
(`plugin/vendor/reflexio`) and the marketplace manifest are gitignored and produced
only at pack time (see [Why the marketplace entry is generated, not
committed](#why-the-marketplace-entry-is-generated-not-committed)). So the desktop
app **cannot track the npm release automatically**; it has its own plugin store,
separate from the CLI (`npx claude-smart`) and from npm. Update it by uploading a
built plugin bundle:

```bash
# Builds a fresh npm tarball, then zips its plugin payload for upload.
make package-desktop
# → dist/claude-smart-desktop-<version>.zip
```

`make package-desktop` derives the zip from the npm tarball's file set, so it
matches what npm ships (no `.venv` / `node_modules` / build caches). The underlying
`scripts/build-desktop-plugin.sh` also runs standalone (`--skip-build` reuses the
newest existing tarball, `--output PATH` overrides the destination).

Then, in the Claude desktop app:

1. **Settings → Customize → Plugins → Add ▾ → Upload plugin**
2. Drop `dist/claude-smart-desktop-<version>.zip` → **Upload**
3. Uninstall any older **Claude smart** plugin (and, under **Directory → Personal**,
   `⋯` → **Remove** a stale git-synced `claude-smart` marketplace), then **restart
   the desktop app**.

This step is manual per release — there is no auto-update path for the desktop app
as long as the git repo stays npm-only by design.

## Pre-release checklist

Before running `make release`:

- [ ] `README.md` reflects any user-visible changes.
- [ ] Hook behavior, CLI flags, env vars are unchanged — or a migration note is in the README.
- [ ] `plugin/hooks/hooks.json` and `plugin/commands/*.md` render correctly in a local Claude Code session (smoke test: install from a local `directory` marketplace, start a session, run `/show`).
- [ ] If claude-smart needs new Reflexio behavior, choose a Reflexio release mode:
  - PyPI mode: `reflexio-ai` is published, then `REFLEXIO_RELEASE_SOURCE=pypi bash scripts/release-with-reflexio.sh` updates and commits `plugin/pyproject.toml`, `plugin/uv.lock`, and `reflexio.lock.json`.
  - Vendor mode: `bash scripts/release-with-reflexio.sh` generates `plugin/vendor/reflexio` and updates and commits `reflexio.lock.json`; keep the generated vendor directory in place until npm publish completes.
- [ ] `python scripts/check-reflexio-lock.py` passes.
- [ ] `npm pack --dry-run --json` includes the root wrapper, marketplace metadata, plugin payload, dashboard sources, README, and LICENSE, and excludes `.venv`, `node_modules`, `.next/cache`, and Python caches.
- [ ] If you touched `pyproject.toml` dependencies, `uv build` succeeds locally and the wheel's `METADATA` does not carry any local path dependency.
- [ ] If the Claude desktop app needs this release, run `make package-desktop` and re-upload the zip (see [Desktop app (claude.ai) — manual plugin upload](#desktop-app-claudeai--manual-plugin-upload)).

## Common failures and fixes

**`npm publish` fails with `403 Forbidden`.**
Usually means the version already exists. Check `npm view claude-smart versions`. npm does not allow re-uploading the same version — bump and re-release.

**`uv build` produces a wheel that fails to install with `No matching distribution found for reflexio-ai`.**
The committed `plugin/pyproject.toml` must resolve `reflexio-ai` from PyPI. If this release only needs Reflexio through the npm plugin artifact, use vendor mode instead of raising the PyPI dependency to an unpublished Reflexio version:

```bash
bash scripts/release-with-reflexio.sh
```

If this release needs the PyPI package dependency itself to require a newer published Reflexio version, publish that Reflexio version first, then run:

```bash
REFLEXIO_RELEASE_SOURCE=pypi bash scripts/release-with-reflexio.sh
```

For non-standard worktree layouts, point the helper at the intended Reflexio checkout:

```bash
REFLEXIO_PATH=/path/to/reflexio-main bash scripts/release-with-reflexio.sh
```

Vendor mode verifies that the Reflexio checkout is clean, exports the committed HEAD into `plugin/vendor/reflexio`, and records the commit in `reflexio.lock.json`. PyPI mode additionally verifies that the Reflexio checkout matches `origin/main`, is tagged `v<version>`, and that `reflexio-ai==version` exists on PyPI.

Manual equivalent:

```bash
python scripts/sync-reflexio-dep.py --write --check-pypi --release-checks
uv lock --project plugin --upgrade-package reflexio-ai
python scripts/check-reflexio-lock.py
git add plugin/pyproject.toml plugin/uv.lock reflexio.lock.json
git commit -m "Sync Reflexio release metadata"
```

**`make release` committed and tagged but `npm publish` failed after.**
`publish` runs before `git push --follow-tags`, so nothing was pushed. Fix the cause (auth, network, registry), then:
```bash
make publish           # re-runs npm publish
git push --follow-tags
```
If you need to *unwind* the local commit and tag:
```bash
git tag -d v$VERSION
git reset --hard HEAD~1
```

**`make bump` left `.bak` files behind.**
A sed failure mid-run can leave `*.bak` siblings. Safe to delete:
```bash
rm -f package.json.bak pyproject.toml.bak .claude-plugin/*.bak
```

## Developing locally

There are two local validation paths. Use the isolated integration harness for
day-to-day source debugging, and use a private tarball install when you need to
prove the code exactly as a user would run it.

### Safe source e2e

Run the integration harness directly from the checkout:

```bash
bash tests/integration/integration.sh
```

The harness uses a temporary `HOME`, isolated Reflexio storage, and test-only
ports by default:

| Service | Production port | Integration port |
| --- | ---: | ---: |
| Backend | `8071` | `18071` |
| Embedding daemon | `8072` | `18072` |
| Dashboard | `3001` | `13001` |

This path is for safely debugging source changes while your installed
production claude-smart keeps running on the default ports. The harness refuses
to use `8071`, `8072`, or `3001` unless you explicitly opt in:

```bash
CLAUDE_SMART_INTEGRATION_ALLOW_PROD_PORTS=1 \
  BACKEND_PORT=8071 EMBEDDING_PORT=8072 DASHBOARD_PORT=3001 \
  bash tests/integration/integration.sh
```

Do not use production ports for normal source debugging. If the goal is to
validate the code as production, build and install a tarball instead.

If local embedding startup is slow, set
`EMBEDDING_HEALTH_TIMEOUT_SECONDS=<seconds>` before running the harness. The
default is `240`.

### Production-like tarball validation

Build the npm tarball from this checkout and install it. The tarball bundles
the plugin plus a Reflexio source snapshot, so installing it exercises your
local plugin code end-to-end on real host paths and production ports.

```bash
make package
# → prints the absolute path of the resulting claude-smart-<version>.tgz
```

`make package` vendors the **local Reflexio working tree** for testing:
`python3 scripts/vendor-reflexio.py --bundle-only --write` then `npm pack`.
Uncommitted Reflexio edits **are** included, it does not require a PyPI-published
Reflexio version, and it does not touch `reflexio.lock.json` (`--bundle-only`
regenerates only the bundle).

Install the tarball globally and run the host installer:

```bash
npm install -g /abs/path/claude-smart-<version>.tgz   # path or ./prefix, not a bare name
claude-smart install                   # Claude Code
claude-smart install --host codex      # Codex
claude-smart install --host opencode   # OpenCode
```

npm decides the source from the *shape* of the argument: a filesystem path (absolute, or relative with a `./` prefix) is installed as a local tarball, while a bare `claude-smart-<version>.tgz` is treated as a registry package name and fails. Always pass a path.

Activate with `/reload-plugins` in Claude Code, a new Codex session, or an OpenCode restart. `claude-smart install` (Claude Code) registers the bundled package root as a local marketplace and runs `claude plugin install claude-smart@reflexioai`; the Codex variant copies the bundled plugin into Codex's marketplace cache; the OpenCode variant copies the active npm package to `~/.claude-smart/opencode/claude-smart` and registers that package with a `file://` plugin entry. In all three hosts, your local plugin changes are what gets loaded after rerunning the host installer.

To iterate: edit plugin code, rerun `make package`, reinstall the tarball, rerun `claude-smart install`, activate through `/reload-plugins` in Claude Code, a new Codex session, or an OpenCode restart.

### Reinstalling a rebuilt tarball (same name/version)

During active development you'll often rebuild the tarball without bumping the version. A plain `npm install -g` can then be a no-op, because npm sees the version already satisfied. Force the overwrite, or uninstall first:

```bash
npm install -g --force /abs/path/claude-smart-<version>.tgz   # force overwrite
# or, most predictable:
npm uninstall -g claude-smart && npm install -g /abs/path/claude-smart-<version>.tgz
```

Reinstalling the npm package only refreshes the `claude-smart` CLI wrapper — the plugin payload the host loads is whatever `claude-smart install` last copied in, so always re-run `claude-smart install` and activate through `/reload-plugins` in Claude Code, a new Codex session, or an OpenCode restart afterward. If a same-version change still doesn't take effect (the host may dedupe the plugin by version), force a clean re-ingest:

```bash
claude plugin uninstall claude-smart@reflexioai   # Claude Code
claude-smart install
claude-smart install --host codex                  # Codex
claude-smart install --host opencode               # OpenCode
```

`claude-smart update` is the same reinstall as `claude-smart install` (it also retries once after `claude plugin uninstall` if the install step fails), not a fetch from a registry. Both finish with `claude plugin update claude-smart@reflexioai`, which only re-records the version Claude Code lists: `claude plugin install` is a no-op for an installed plugin, so without it `claude plugin list` and `/plugin` keep showing the previous version even though the new copy is what loads. Bumping the patch version with `make bump` sidesteps version-dedup ambiguity if you'd rather not uninstall first.

For Reflexio backend changes, edit `open_source/reflexio/` and either:
- Publish `reflexio-ai` to PyPI and use [Path B](#path-b-release-claude-smart-with-a-published-reflexio-update), or
- Use [vendor mode](#vendor-mode-unpublished-reflexio-update) — `make package` bundles the local Reflexio working tree into `plugin/vendor/reflexio` so the tarball install picks it up (uncommitted edits included).

What's picked up after each reinstall + host activation:

- `plugin/src/claude_smart/`, `plugin/commands/*.md`, `plugin/hooks/`, `plugin/dashboard/` — loaded from the freshly installed tarball after host activation. There is no editable code path; existing sessions may still use previous cached runtime roots until they reload the plugin or a new session starts.

### Sanity check

Inside Claude Code:

```
/show
```

On a fresh project: `_No skills or preferences yet for project <name>._`. Have a conversation, correct Claude on something (e.g. `"no, don't use X — use Y"`), then run `/learn` — this flags the previous turn as a correction and forces extraction immediately. After ~20–30 seconds, `/show` surfaces the new skill or preference.

To check which Reflexio source is loaded (PyPI vs vendored bundle):

```bash
uv run --project plugin --no-sync python -c "import reflexio, os; print(reflexio.__version__); print(os.path.dirname(reflexio.__file__))"
```

## Tests

From a fresh checkout, prepare the exact locked SDK and the historical source
used by compatibility tests, as CI does. The private temporary checkout is
removed afterward. Bundle generation does not replace the locked PyPI test
interpreter with the vendor package.

```bash
(
  set -eu
  npm ci
  test_sdk_root=$(mktemp -d -t claude-smart-test-sdk.XXXXXX)
  trap 'rm -rf "$test_sdk_root"' EXIT
  test_sdk_repo=$(uv run --project plugin python -c 'import json; print(json.load(open("reflexio.lock.json"))["repo"])')
  test_sdk_commit=$(uv run --project plugin python -c 'import json; print(json.load(open("reflexio.lock.json"))["commit"])')
  git clone --quiet "$test_sdk_repo" "$test_sdk_root/current"
  git -C "$test_sdk_root/current" checkout --quiet --detach "$test_sdk_commit"
  test "$(git -C "$test_sdk_root/current" rev-parse HEAD)" = "$test_sdk_commit"
  uv run --project plugin python scripts/vendor-reflexio.py \
    --reflexio-path "$test_sdk_root/current" --require-clean --bundle-only --write
  mkdir "$test_sdk_root/predecessor"
  git -C "$test_sdk_root/current" archive --format=tar \
    --output="$test_sdk_root/predecessor.tar" 70daf32c2b47b35dd0fe7be1d6f64d648a67eb8a
  tar -xf "$test_sdk_root/predecessor.tar" -C "$test_sdk_root/predecessor"
  CLAUDE_SMART_TEST_CURRENT_SDK="$test_sdk_root/current" \
  CLAUDE_SMART_TEST_PREDECESSOR_SDK="$test_sdk_root/predecessor" \
    uv run --project plugin pytest --rootdir . -o addopts= tests/ -q
)
```

For SDK changes, also run its relevant tests from your SDK development checkout
that contains those changes, not the temporary checkout removed above, before release. The GitHub integration workflow gates the locked dependencies, pytest
suite, and cross-platform installation/health checks.

### Exercising a hook handler directly

Useful for debugging without a live Claude Code session:

```bash
echo '{"session_id":"dev-1","source":"startup","cwd":"'"$PWD"'"}' \
  | uv run --project plugin --no-sync python -m claude_smart.hook session-start
```

## Manual smoke tests — credit-stall notification

These exercise the credit-stall detection path end-to-end against real reflexio state.

### 1. Force a stall via SQLite

```bash
sqlite3 ~/.reflexio/data/reflexio.db <<'SQL'
UPDATE stall_state SET stalled=1, reason='billing_error',
  stalled_at=datetime('now'), notified_in_cc=0,
  error_message='manual smoke test';
SQL
```

Open `http://localhost:3001` — the banner should appear. Start a new Claude Code session — the SessionStart banner should appear once. Start a second session immediately — no banner (notified_in_cc was flipped).

Clear:

```bash
sqlite3 ~/.reflexio/data/reflexio.db "UPDATE stall_state SET stalled=0, reason=NULL, notified_in_cc=0 WHERE id=1;"
```

### 2. Real auth stall

`claude /logout`, then trigger any reflexio extraction (e.g. `/learn`). Expect `reason='auth_error'`, then a `/login` banner on the next SessionStart.

### 3. Real billing stall

Reproducible only against an exhausted Agent SDK credit pool. Capture the stream-json output as a fixture under `reflexio/tests/server/llm/fixtures/` so the integration test stays current as Anthropic's error format evolves.

### Local backend binding

The bundled backend starts with `--backend-host 127.0.0.1`. Set
`CLAUDE_SMART_BACKEND_HOST=0.0.0.0` only when deliberately exposing it to other
machines; the default local installation has no API authentication. The value
can be exported or stored in `~/.claude-smart/.env`; an empty value uses the
loopback default. Managed Reflexio connections do not start this backend.

The backend starts a guided runtime with its prepared interpreter. Setup owns
the installed package, so rerun `npx claude-smart setup` if a guided runtime
fails the vendored Reflexio check. Standalone installs can still repair their
vendored package with `uv` before starting the backend.

### Dashboard sources in packaged installs

Dashboard status in a prepared runtime uses its private Node executable to
check the ownership header on loopback. The same check recognizes a running
dashboard even when the host omits `curl` from PATH.

`npm run build` first runs `scripts/prepare-tailwind-sources.cjs`. It prepends
`!**` to the dashboard's own `.gitignore` so ancestor dotfiles repositories do
not hide its source files from Tailwind, and retains local exclusions. npm omits
`.gitignore` from package payloads, so this step also creates one for installs.
The CSS regression test compiles the actual app inside an ignored home repo.

### Legacy runtime configuration

On the first migration check, the npm installer copies missing `CLAUDE_SMART_*`
keys from `~/.reflexio/.env` to `~/.claude-smart/.env`, including local read-only
settings. Existing runtime values win. The legacy file is unchanged, and another
local server's URL and API key are not imported.

### Update activation and diagnostics

```bash
npx claude-smart status
npx claude-smart status --host codex
```

Status reads the host plugin inventory and recent hook observations. Each hook records the version and root of the runtime actually executing it. Codex observations are scoped to `CODEX_HOME`; older records without account attribution are skipped. These are historical observations, not proof that a session is still running or has activated an update. Missing inventory or history is reported as unknown. The hook writer and status both use the selected absolute session directory’s `hook.log`. Windows and relative or default session locations use the account log. When an absolute session directory is selected, status lists matching account-log observations separately so recent activity from older hooks remains visible.

Claude Code can register different plugin versions in user and project scopes. Status lists every matching registration with its scope, project path when provided, and enabled state. It does not infer which registration an existing session has loaded.

Use the host's activation mechanism: [Claude Code `/reload-plugins`](https://code.claude.com/docs/en/plugins/loading) refreshes the plugin in an existing session; [Codex plugins](https://learn.chatgpt.com/docs/plugins) load in a new session. Changed Codex hook definitions require the host's current trust hash; the installer registers its own hooks and reports any failure with `/hooks` review instructions. There is no custom background switch of hooks or prompts inside a conversation.

Backend and dashboard services refresh separately from host plugin activation. Successful Claude Code updates retain older external Python environments because cached hook roots may still reference them. A failed update removes only its new environment and restores the previous package; explicit uninstall removes retained Claude environments. Repeated updates can therefore consume additional disk space until uninstall.

### Reinstall artifact reuse

Stable-package reinstalls clone prepared POSIX virtualenvs before `uv sync`
revalidates them; console-script paths are relocated in the clone. The previous
install is retained for rollback. Windows uses a fresh environment. Dashboard
builds are reusable only when source files, lockfiles, platform/architecture, Node
version and `NEXT_PUBLIC_*` build inputs match, and build/dependency artifacts
exist. The content/runtime cache check runs before install-time file freshness
checks, so extracting a fresh package does not force `npm ci` for unchanged
sources. Compatible artifacts are copied independently rather than moved or shared
writably with the rollback package. Cache markers contain hashes, not environment
values. Runtime reuse tests run on native Windows and macOS CI.

Retry tests replace the Stop handler's local time reference, not the global
`time.sleep` function. Persistence/file-lock sleeps must not be counted as
transcript retries. Native executable fallback tests run on the Windows and
macOS dependency-platform jobs.

## GEPA helper retirement

The GEPA-only local optimizer helper and its console entrypoint are removed with
the server optimizer. Native CLI execution for extraction and learning remains
owned by the existing runtime and SDK. The rule-evidence tuner owns playbook
improvement; no plugin hook enables or configures the retired engine.

## Retrieval candidate budget

The bundled SDK uses `retrieval_floor.candidate_pool_size`: zero disables
cross-encoder flooring, and a positive value selects a candidate pool per search
arm when the server reranker is available. Request top-k and recency pools can
require more candidates. Other search thresholds remain independent.

The server configuration page edits this budget directly, preserving nullable
calibrated score floors, exact numeric overrides and opaque nested fields. It
no longer turns a toggle into an arbitrary capacity or three fixed score values.
An older connected server that does not return the canonical budget keeps the
control disabled until upgraded; editing unrelated settings does not synthesize
a new ignored candidate field for that server.

SDK #813 owns local-file generation2 and targeted upgrades from generations0/1.
The runner prepares before database identity pinning through the shared raw-file
owner. Existing database selection, exact originals and inactive saved policies
are preserved. An old-generation file already carrying the previously ignored
candidate name requires deliberate explicit conversion. Publish/install of this
plugin bundle is separate from source merge and is not performed by this change.


The server settings editor uses the current singular `profile_extractor_config`
and `user_playbook_extractor_config` objects. Editing a prompt preserves the
other object fields; retired plural arrays are not interpreted as aliases. A
blank or invalid candidate-budget edit blocks Save rather than disabling retrieval.
Only explicit zero disables it. Help, stop and docs-only runner commands do not
prepare, initialize, upgrade or pin a selected backend configuration; backend
startup retains exact originals and database identity preparation.

### Native Codex learning

The bundled SDK executes Codex directly, without a Codex-to-Claude wrapper or
its nested timer. Backend learning follows the saved learning provider and model,
independently of the coding host that started it. Hooks retain their own coding
identity. An unset model delegates to Codex; explicit learning models are forwarded
through the existing CLI model setting. Explicit generation executable overrides
remain authoritative; custom optimizer executables retain their Claude protocol.
OpenCode continues to use its existing bridge, including model/variant selection.

The bundled SDK no longer uses `CLAUDE_SMART_CODEX_PATH` or plugin roots to
select a Codex executable. Use `CLAUDE_SMART_CLI_PATH` or PATH. A nonblank old
path assignment without a valid canonical override refuses when Codex learning
is reached; move its intended path to the canonical setting before removing it.
An existing valid canonical override keeps precedence over that unused old key.
The guard does not print the old value or start a model call.
