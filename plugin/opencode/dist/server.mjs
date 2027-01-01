import { spawn } from "node:child_process";
import { existsSync, readFileSync, realpathSync } from "node:fs";
import { homedir } from "node:os";
import { delimiter, dirname, isAbsolute, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { AssistantBuffer } from "./assistant-buffer.js";
import { eventProperties, sessionIDFrom } from "./internal.js";
import { chatMessagePayload, eventPayload, stopPayload, toolAfterPayload } from "./payload.js";
import { createSetup } from "./v2.js";
const MODULE_DIR = dirname(fileURLToPath(import.meta.url));
function homeDir() {
    return process.env.HOME || homedir();
}
function textFilePluginRoot() {
    try {
        return readFileSync(join(homeDir(), ".reflexio", "plugin-root.txt"), "utf8").trim() || undefined;
    }
    catch {
        return undefined;
    }
}
function isPluginRoot(candidate) {
    return !!candidate
        && existsSync(join(candidate, "pyproject.toml"))
        && existsSync(join(candidate, "uv.lock"))
        && existsSync(join(candidate, "scripts", "hook_entry.sh"));
}
function canonicalPluginRoot(candidate) {
    if (!isPluginRoot(candidate))
        return undefined;
    try {
        return realpathSync(candidate);
    }
    catch {
        return undefined;
    }
}
function pathParts(candidate) {
    return candidate.split(/[\\/]+/).filter(Boolean);
}
function isDescendantOrSame(child, parent) {
    const path = relative(parent, child);
    return path === "" || (!path.startsWith("..") && !isAbsolute(path));
}
function isReflexioSessionCopy(candidate) {
    try {
        const reflexioRoot = realpathSync(join(homeDir(), ".reflexio"));
        return isDescendantOrSame(candidate, reflexioRoot);
    }
    catch {
        return false;
    }
}
function isTransientPackageRoot(candidate) {
    return pathParts(candidate).includes("_npx") || isReflexioSessionCopy(candidate);
}
function resolvePluginRoot() {
    const current = resolve(MODULE_DIR, "../..");
    const explicit = canonicalPluginRoot(process.env.CLAUDE_SMART_PLUGIN_ROOT);
    if (explicit)
        return explicit;
    const currentRoot = canonicalPluginRoot(current);
    if (currentRoot && !isTransientPackageRoot(currentRoot))
        return currentRoot;
    const candidates = [
        join(homeDir(), ".reflexio", "plugin-root"),
        textFilePluginRoot(),
    ];
    for (const candidate of candidates) {
        const root = canonicalPluginRoot(candidate);
        if (root)
            return root;
    }
    if (currentRoot)
        return currentRoot;
    try {
        return realpathSync(current);
    }
    catch {
        return current;
    }
}
const PLUGIN_ROOT = resolvePluginRoot();
const SCRIPTS_DIR = resolve(PLUGIN_ROOT, "scripts");
const HOOK_ENTRY = resolve(SCRIPTS_DIR, "hook_entry.sh");
const BACKEND_SERVICE = resolve(SCRIPTS_DIR, "backend-service.sh");
const DASHBOARD_SERVICE = resolve(SCRIPTS_DIR, "dashboard-service.sh");
function commandPath(names) {
    const pathParts = (process.env.PATH || "").split(delimiter).filter(Boolean);
    for (const dir of pathParts) {
        for (const name of names) {
            const candidate = join(dir, name);
            if (existsSync(candidate))
                return candidate;
        }
    }
    return undefined;
}
const WINDOWS_SYSTEM_BASH_SUFFIXES = [
    "\\windows\\system32\\bash.exe",
    "\\windows\\sysnative\\bash.exe",
    "\\windows\\syswow64\\bash.exe",
];
function windowsPathText(path) {
    return path.replace(/\//g, "\\").toLowerCase();
}
function isWindowsSystemBash(path) {
    const normalized = windowsPathText(path);
    return WINDOWS_SYSTEM_BASH_SUFFIXES.some((suffix) => normalized.endsWith(suffix));
}
function pathCommandCandidates(names) {
    // Return every PATH match so Windows can skip System32 bash and still find Git Bash.
    const pathParts = (process.env.PATH || "").split(delimiter).filter(Boolean);
    const candidates = [];
    for (const dir of pathParts) {
        for (const name of names) {
            const candidate = join(dir, name);
            if (existsSync(candidate))
                candidates.push(candidate);
        }
    }
    return candidates;
}
function firstUsableBash(candidates) {
    for (const candidate of candidates) {
        const resolved = existsSync(candidate) ? candidate : commandPath([candidate]);
        if (resolved && !isWindowsSystemBash(resolved))
            return resolved;
    }
    return undefined;
}
function bashPath() {
    if (process.platform !== "win32")
        return commandPath(["bash"]);
    const bashEnv = (process.env.BASH || "").trim();
    return firstUsableBash([
        ...(bashEnv ? [bashEnv] : []),
        "C:\\Program Files\\Git\\bin\\bash.exe",
        "C:\\Program Files (x86)\\Git\\bin\\bash.exe",
        ...pathCommandCandidates(["bash.exe", "bash"]),
        "bash.exe",
        "bash",
    ]);
}
const RESOLVED_BASH = bashPath();
// V1 hook entries are list entries: when OpenCode loads this module twice for
// one directory (a config entry and a plugins-directory loader are two load
// specs, and 1.x auto-loads the plugins directory as well), every instance's
// hooks run and each turn publishes once per instance. The newest instance per
// directory wins and earlier ones go inert — including on dispose, so a
// superseded unload cannot stop services the survivor needs. The registry is
// process-global because each load spec gets its own module instance.
const LIVE_SERVERS_KEY = Symbol.for("claude-smart.opencode.live-servers");
function liveServerTokens() {
    const store = globalThis;
    let tokens = store[LIVE_SERVERS_KEY];
    if (!tokens)
        tokens = store[LIVE_SERVERS_KEY] = new Map();
    return tokens;
}
function contextFrom(result) {
    const hookOutput = result.hookSpecificOutput;
    if (!hookOutput || typeof hookOutput !== "object")
        return "";
    const additional = hookOutput.additionalContext;
    return typeof additional === "string" ? additional : "";
}
function parseFirstJsonObject(text) {
    for (const line of text.split(/\r?\n/)) {
        const trimmed = line.trim();
        if (!trimmed.startsWith("{"))
            continue;
        try {
            const parsed = JSON.parse(trimmed);
            if (parsed && typeof parsed === "object")
                return parsed;
        }
        catch {
            continue;
        }
    }
    return {};
}
function runScript(script, args, payload) {
    return new Promise((resolvePromise) => {
        const child = spawn(RESOLVED_BASH || "bash", [script, ...args], {
            cwd: PLUGIN_ROOT,
            env: {
                ...process.env,
                CLAUDE_PLUGIN_ROOT: PLUGIN_ROOT,
            },
            stdio: ["pipe", "pipe", "pipe"],
            // Without this, Windows opens a visible console window for bash.exe on
            // every tool call (#348).
            windowsHide: true,
        });
        let stdout = "";
        child.stdout.on("data", (chunk) => {
            stdout += chunk.toString();
        });
        child.stderr.on("data", (chunk) => {
            process.stderr.write(chunk);
        });
        child.stdin.on("error", () => {
            // Hooks can exit before reading stdin on marker-gated setup failures.
        });
        child.on("error", () => resolvePromise({}));
        child.on("close", () => resolvePromise(parseFirstJsonObject(stdout)));
        try {
            if (payload)
                child.stdin.write(JSON.stringify(payload));
            child.stdin.end();
        }
        catch {
            resolvePromise({});
        }
    });
}
function runService(script, subcommand) {
    return runScript(script, [subcommand]).then(() => undefined);
}
function cacheContext(cache, sessionID, result) {
    const context = contextFrom(result);
    if (!sessionID || !context)
        return;
    const pending = cache.get(sessionID) ?? [];
    pending.push(context);
    cache.set(sessionID, pending);
}
// The agent both extractor launchers define and run.
const EXTRACTOR_AGENT = "claude-smart-extractor";
// `opencode run` joins the shared OpenCode 2 background service, so plugins run
// there and never see the extractor's CLAUDE_SMART_INTERNAL. Its working
// directory is what does reach them: both extractor launchers
// (scripts/opencode-claude-compat.js and the SDK's OpenCode provider) define
// this agent in the private directory they create for each call.
function isExtractorDirectory(directory) {
    try {
        const config = JSON.parse(readFileSync(join(directory, ".opencode", "opencode.json"), "utf8"));
        return Boolean(config?.agent?.[EXTRACTOR_AGENT]);
    }
    catch {
        return false;
    }
}
async function server(input) {
    // Capturing these sessions would feed learning its own prompts, without end.
    if (isExtractorDirectory(input.directory)) {
        console.warn(`[claude-smart] capture is off for extraction directory ${input.directory}`);
        return {};
    }
    const pendingContext = new Map();
    const activeSessions = new Set();
    const completedAssistantText = new Map();
    const assistant = new AssistantBuffer();
    const cwd = input.directory;
    const tokens = liveServerTokens();
    const token = Symbol("claude-smart-server");
    tokens.set(cwd, token);
    const isLive = () => tokens.get(cwd) === token;
    // A superseded instance only serves sessions it admitted; anything else it
    // would buffer but never flush or clear.
    const serves = (sessionID) => isLive() || activeSessions.has(sessionID);
    async function flushStop(sessionID) {
        if (!sessionID || !activeSessions.has(sessionID))
            return;
        activeSessions.delete(sessionID);
        const text = assistant.text(sessionID) || completedAssistantText.get(sessionID) || "";
        completedAssistantText.delete(sessionID);
        await runScript(HOOK_ENTRY, ["opencode", "stop"], stopPayload({ properties: { sessionID, info: { directory: cwd } } }, cwd, text));
        assistant.clear(sessionID);
    }
    return {
        event: async ({ event }) => {
            const type = event.type;
            // Capture stays live for superseded instances, but only for sessions
            // they admitted, so a V2 reload overlap still lets the old instance
            // finish its ongoing turn.
            if (serves(sessionIDFrom(eventProperties(event))))
                assistant.update(event);
            if (type === "session.created") {
                if (!isLive())
                    return;
                // OpenCode 2 sends this to every project's instance, not only the
                // extractor directory's. An unadmitted session is never flushed.
                if (eventProperties(event).agent === EXTRACTOR_AGENT)
                    return;
                const payload = eventPayload(event, cwd);
                const sessionID = String(payload.session_id || "");
                if (!sessionID)
                    return;
                activeSessions.add(sessionID);
                await runService(BACKEND_SERVICE, "start");
                await runService(DASHBOARD_SERVICE, "start");
                const result = await runScript(HOOK_ENTRY, ["opencode", "session-start"], payload);
                cacheContext(pendingContext, sessionID, result);
                return;
            }
            if (type === "session.idle") {
                const payload = eventPayload(event, cwd);
                const sessionID = String(payload.session_id || "");
                if (!sessionID)
                    return;
                await flushStop(sessionID);
            }
        },
        "chat.message": async (hookInput, output) => {
            if (!isLive())
                return;
            const payload = chatMessagePayload(hookInput, output, cwd);
            if (!payload.session_id || !payload.prompt)
                return;
            activeSessions.add(String(payload.session_id || ""));
            const result = await runScript(HOOK_ENTRY, ["opencode", "user-prompt"], payload);
            cacheContext(pendingContext, String(payload.session_id || ""), result);
        },
        "experimental.chat.system.transform": async (hookInput, output) => {
            const sessionID = sessionIDFrom(hookInput);
            const pending = pendingContext.get(sessionID);
            if (!pending?.length)
                return;
            output.system.push(...pending);
            pendingContext.delete(sessionID);
        },
        "tool.execute.after": async (hookInput, output) => {
            const payload = toolAfterPayload(hookInput, output, cwd);
            if (!payload.session_id || !payload.tool_name)
                return;
            // A superseded instance keeps serving only the sessions it admitted
            // (a V2 reload hands the slot to a new instance mid-turn); a plain
            // double load never admitted any, so it stays silent.
            if (!isLive() && !activeSessions.has(String(payload.session_id)))
                return;
            await runScript(HOOK_ENTRY, ["opencode", "post-tool"], payload);
        },
        "experimental.text.complete": async (hookInput, output) => {
            const sessionID = typeof hookInput.sessionID === "string" ? hookInput.sessionID : "";
            if (!sessionID || !serves(sessionID))
                return;
            if (typeof output.text === "string")
                completedAssistantText.set(sessionID, output.text);
        },
        dispose: async (options) => {
            // Flush in-flight sessions even when superseded (a reload hands the slot
            // over mid-turn). Shared services have their own lifetime. `keep`
            // names turns the V2 bridge handed to a reloaded instance, which
            // publishes them at their terminal event through these same hooks.
            const keep = options?.keep;
            await Promise.all([...activeSessions].filter((sessionID) => !keep?.has(sessionID)).map((sessionID) => flushStop(sessionID)));
            // A newer instance may have taken the slot while sessions were flushed.
            if (isLive())
                tokens.delete(cwd);
        },
    };
}
export default {
    id: "claude-smart",
    server,
    // V1 calls server(). OpenCode V2 reads setup() and ignores server().
    setup: createSetup(server),
};
