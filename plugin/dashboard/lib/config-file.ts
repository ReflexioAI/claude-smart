/**
 * Read/write ~/.claude-smart/.env — the env file claude-smart's hooks and
 * backend read — preserving unknown keys, comments, and blank
 * lines. Used by the Configure page.
 */

import { execFile } from "node:child_process";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import type { ClaudeSmartConfig } from "./types";
import {
  conflictingLegacyConnection,
  connectionKeys,
  isRemoteReflexioUrl,
  keyForOrigin,
  migrationConnections,
  resolveBackendUrl,
  sameOrigin,
  rotateConnections,
  savedLocalUrl,
  snapshotConnections,
} from "../../scripts/connection-settings.js";

export { isRemoteReflexioUrl };

const KNOWN_KEYS = [
  "REFLEXIO_URL",
  "REFLEXIO_API_KEY",
  "CLAUDE_SMART_READ_ONLY",
  "CLAUDE_SMART_CLI_PATH",
  "REFLEXIO_NATIVE_CLI_MODEL",
  "CLAUDE_SMART_CLI_TIMEOUT",
  "CLAUDE_SMART_STATE_DIR",
] as const;

const KNOWN = new Set<string>(KNOWN_KEYS);

const BOOL_KEYS = new Set([
  "CLAUDE_SMART_READ_ONLY",
]);

function defaultReflexioUrl(): string {
  return `http://localhost:${process.env.BACKEND_PORT || "8071"}/`;
}

function envPath(): string {
  return path.join(os.homedir(), ".claude-smart", ".env");
}

export function parseLine(line: string): { key: string; value: string } | null {
  const trimmed = line.trim();
  if (!trimmed || trimmed.startsWith("#")) return null;
  const eq = trimmed.indexOf("=");
  if (eq < 0) return null;
  // `export KEY=value` is valid in this file; _lib.sh and env_config.py
  // strip the prefix too.
  const key = trimmed
    .slice(0, eq)
    .trim()
    .replace(/^export\s+/, "");
  let value = trimmed.slice(eq + 1).trim();
  if (
    (value.startsWith('"') && value.endsWith('"')) ||
    (value.startsWith("'") && value.endsWith("'"))
  ) {
    value = value.slice(1, -1);
  }
  return { key, value };
}

export async function readConfig(): Promise<ClaudeSmartConfig> {
  const defaults: ClaudeSmartConfig = {
    REFLEXIO_URL: defaultReflexioUrl(),
    REFLEXIO_API_KEY: "",
    REFLEXIO_NATIVE_CLI_MODEL: "",
    nativeSelectionNeedsConfirmation: true,
    CLAUDE_SMART_READ_ONLY: false,
    CLAUDE_SMART_CLI_PATH: "",
    CLAUDE_SMART_STATE_DIR: "",
  };
  let text: string;
  try {
    text = await fs.readFile(envPath(), "utf-8");
  } catch {
    return defaults;
  }
  const out: ClaudeSmartConfig = { ...defaults };
  for (const line of text.split("\n")) {
    const pair = parseLine(line);
    if (!pair) continue;
    if (!KNOWN.has(pair.key)) continue;
    if (pair.key === "CLAUDE_SMART_CLI_TIMEOUT" && !pair.value.trim()) {
      delete out.CLAUDE_SMART_CLI_TIMEOUT;
    } else if (BOOL_KEYS.has(pair.key)) {
      out[pair.key] = pair.value === "1" || pair.value.toLowerCase() === "true";
    } else {
      out[pair.key] = pair.value;
    }
  }
  const header: string[] = [];
  for (const line of text.split("\n")) {
    const trimmed = line.trim();
    if (trimmed && !trimmed.startsWith("#")) break;
    header.push(trimmed);
  }
  const retired = text.split("\n").some((line) => {
    const key = parseLine(line)?.key;
    return key && ["CLAUDE_SMART_LEARNING_PROVIDER", "CLAUDE_SMART_LEARNING_MODEL", "CLAUDE_SMART_USE_LOCAL_CLI"].includes(key);
  });
  const hasTarget = text.split("\n").some((line) => parseLine(line)?.key === "REFLEXIO_NATIVE_CLI_MODEL");
  out.nativeSelectionNeedsConfirmation = Boolean(retired || !hasTarget || (
    !String(out.REFLEXIO_NATIVE_CLI_MODEL ?? "").trim() &&
    !header.includes("# claude-smart: native learning confirmed v1")
  ));
  return out;
}

/**
 * The Reflexio URL and key the hooks resolve: a key present in the env file
 * wins (even when empty), otherwise this process's environment. The file is
 * read on every call, so a save on the Configure page takes effect without a
 * restart instead of losing to the values this process inherited at launch.
 */
export async function dashboardConnectionSnapshot() {
  const values = new Map<string, string>();
  try {
    for (const line of (await fs.readFile(envPath(), "utf-8")).split("\n")) {
      const pair = parseLine(line);
      if (pair) values.set(pair.key, pair.value);
    }
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
  }
  const pick = (key: string): string =>
    values.has(key) ? (values.get(key) ?? "") : (process.env[key] ?? "");
  const active = {
    url: deriveFromBackendPort(pick("REFLEXIO_URL")),
    apiKey: pick("REFLEXIO_API_KEY"),
  };
  return {
    active,
    connections: snapshotConnections(values, {
      url: active.url || defaultReflexioUrl(),
      apiKey: active.url ? active.apiKey : "",
    }),
  };
}

export async function managedReflexioSettings() {
  return (await dashboardConnectionSnapshot()).active;
}

/**
 * Mirror of claude_smart_derive_reflexio_url_from_backend_port (_lib.sh): the
 * 8071 spellings on localhost/127.0.0.1 mean the bundled backend, which runs
 * on BACKEND_PORT. The hooks rewrite them the same way. (An empty URL stays
 * empty: the proxy then uses its own default and sends no key.)
 */
export function deriveFromBackendPort(url: string): string {
  return resolveBackendUrl(url, defaultReflexioUrl());
}

export async function writeConfig(
  update: Partial<ClaudeSmartConfig>,
): Promise<void> {
  const file = envPath();

  const safeUpdate = Object.fromEntries(
    Object.entries(update).filter(([k]) => KNOWN.has(k)),
  );

  let existing = "";
  try {
    existing = await fs.readFile(file, "utf-8");
  } catch {
    existing = "";
  }

  const lines = existing.split(/\r?\n/);

  // Clearing the API key means local mode, but the hooks and service scripts
  // pick the mode from the URL: a remote URL left without a key would keep
  // them remote with no credentials. Drop that URL so the result is local.
  const current = new Map<string, string>();
  for (const line of lines) {
    const pair = parseLine(line);
    if (pair) current.set(pair.key, pair.value);
  }
  // The prepared Python publisher validates the canonical target with the SDK.
  // Keep opaque host model IDs out of a second dashboard grammar.
  await fs.mkdir(path.dirname(file), { recursive: true });

  const defaultLocalUrl = defaultReflexioUrl();
  const currentUrl = current.get("REFLEXIO_URL") || defaultLocalUrl;
  const requestedUrl = String(safeUpdate.REFLEXIO_URL || currentUrl);
  const active = {
    url: currentUrl,
    apiKey: current.get("REFLEXIO_URL") ? current.get("REFLEXIO_API_KEY") || "" : "",
  };
  // Missing local settings are distinct from an explicitly saved pair.
  const saved = migrationConnections(current, active, "");
  if (
    (!current.get("REFLEXIO_URL") ||
      (currentUrl !== requestedUrl && !sameOrigin(currentUrl, requestedUrl, defaultLocalUrl))) &&
    !("REFLEXIO_API_KEY" in safeUpdate)
  ) {
    const source = isRemoteReflexioUrl(requestedUrl) ? "managed" : "local";
    const conflict = conflictingLegacyConnection(current, active, defaultLocalUrl);
    const rememberedKey = keyForOrigin(saved[source], requestedUrl, defaultLocalUrl) ||
      (conflict ? keyForOrigin(conflict, requestedUrl, defaultLocalUrl) : "");
    if (source === "managed" && !rememberedKey) {
      throw new Error("Changing managed endpoints requires an API key for that endpoint");
    }
    safeUpdate.REFLEXIO_API_KEY = rememberedKey;
  }
  const finalValue = (key: string): string =>
    key in safeUpdate
      ? String(safeUpdate[key] ?? "")
      : (current.get(key) ?? "");
  const returnToLocal =
    !finalValue("REFLEXIO_API_KEY").trim() &&
    isRemoteReflexioUrl(finalValue("REFLEXIO_URL") || currentUrl);
  const dropUrl = returnToLocal && !saved.local.url;
  if (dropUrl) {
    delete safeUpdate.REFLEXIO_URL;
  } else if (returnToLocal) {
    safeUpdate.REFLEXIO_URL = savedLocalUrl(saved.local.url, defaultLocalUrl);
    safeUpdate.REFLEXIO_API_KEY = saved.local.apiKey;
  }
  const providedKey = String(update.REFLEXIO_API_KEY ?? "").trim();
  const updates: Record<string, string | null> = {
    ...Object.fromEntries(
      Object.entries(safeUpdate).map(([key, value]) => [key, formatValue(key, value)]),
    ),
    ...rotateConnections(
      current,
      active,
      dropUrl ? defaultLocalUrl : finalValue("REFLEXIO_URL"),
      defaultLocalUrl,
      {
        discardActiveKey: returnToLocal || ("REFLEXIO_API_KEY" in update && !providedKey),
        confirmActiveEndpoint: Boolean(update.REFLEXIO_URL && providedKey),
      },
    ),
  };
  if (updates.CLAUDE_SMART_CLI_TIMEOUT?.trim() === "") {
    updates.CLAUDE_SMART_CLI_TIMEOUT = null;
  }
  if (dropUrl) updates.REFLEXIO_URL = null;
  // Connection decisions above depend on these originals too. Compare them
  // under the publisher's lock so a concurrent save cannot mix endpoint keys.
  const dependencies = new Set([...Object.keys(updates), ...connectionKeys]);
  if ("REFLEXIO_NATIVE_CLI_MODEL" in updates) {
    for (const key of ["CLAUDE_SMART_LEARNING_PROVIDER", "CLAUDE_SMART_LEARNING_MODEL", "CLAUDE_SMART_USE_LOCAL_CLI"]) {
      updates[key] = null;
      dependencies.add(key);
    }
  }
  const expected: Record<string, string[]> = Object.fromEntries(
    [...dependencies].map((key) => [key, []]),
  );
  for (const line of lines) {
    const pair = parseLine(line);
    if (pair && dependencies.has(pair.key)) expected[pair.key].push(line);
  }
  await publishSettings({ updates, expected });
}

function formatValue(key: string, raw: unknown): string {
  if (BOOL_KEYS.has(key)) {
    return raw === true || raw === "1" || raw === "true" ? "1" : "0";
  }
  return String(raw ?? "");
}

export { KNOWN_KEYS };

/** The service launches Next from <prepared plugin>/dashboard. */
function publishSettings(request: {
  updates: Record<string, string | null>;
  expected: Record<string, string[]>;
}): Promise<void> {
  const pluginRoot = path.dirname(process.cwd());
  const python = path.join(
    pluginRoot,
    ".venv",
    process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
  );
  return new Promise((resolve, reject) => {
    const child = execFile(
      python,
      ["-I", "-m", "claude_smart.env_config", "publish"],
      { timeout: 30_000, maxBuffer: 65_536, windowsHide: true },
      (error, stdout, stderr) => {
        if (error) {
          reject(
            new Error(
              stderr.trim() ||
                "Settings publisher unavailable; run npx claude-smart update",
            ),
          );
          return;
        }
        try {
          if (JSON.parse(stdout).ok !== true)
            throw new Error("Invalid publisher response");
          resolve();
        } catch {
          reject(new Error("Settings publisher did not confirm the save"));
        }
      },
    );
    child.stdin?.on("error", () => {});
    child.stdin?.end(JSON.stringify(request));
  });
}
