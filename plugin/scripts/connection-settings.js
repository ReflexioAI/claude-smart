"use strict";

const ALTERNATE_URL = "CLAUDE_SMART_ALTERNATE_URL";
const ALTERNATE_KEY = "CLAUDE_SMART_ALTERNATE_API_KEY";
const activeConnectionKeys = ["REFLEXIO_URL", "REFLEXIO_API_KEY"];
const LEGACY = {
  local: ["CLAUDE_SMART_LOCAL_URL", "CLAUDE_SMART_LOCAL_API_KEY"],
  managed: ["CLAUDE_SMART_MANAGED_URL", "CLAUDE_SMART_MANAGED_API_KEY"],
};
const legacyConnectionKeys = Object.values(LEGACY).flat();
const connectionKeys = [
  ...activeConnectionKeys, ALTERNATE_URL, ALTERNATE_KEY, ...legacyConnectionKeys,
];
// These spellings are also interpreted as the bundled backend by _lib.sh.
const bundledUrls = new Set([
  "http://localhost:8071", "http://localhost:8071/",
  "http://127.0.0.1:8071", "http://127.0.0.1:8071/",
]);

function resolveBackendUrl(url, defaultLocalUrl) {
  return bundledUrls.has(url) ? defaultLocalUrl : url;
}

// Mirror claude_smart_reflexio_url_is_remote. Existing active URLs retain
// the classification used by the hook and service launchers.
function isRemoteReflexioUrl(url) {
  return Boolean(url && !/^http:\/\/(localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(\/?|:.*)$/.test(url));
}

function role(url) {
  return isRemoteReflexioUrl(url) ? "managed" : "local";
}

function origin(value, defaultLocalUrl) {
  try {
    const url = new URL(resolveBackendUrl(value, defaultLocalUrl));
    // Credentials are scoped to the HTTP origin, even for an older saved
    // URL with a query or fragment. Endpoint input validation is separate.
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return null;
    return url.origin;
  } catch {
    return null;
  }
}

function parseLocalUrl(value, allowHistoricalComponents) {
  let parsed;
  try {
    parsed = new URL(value);
  } catch {
    throw new Error("Local endpoint must be a valid URL");
  }
  if (
    parsed.protocol !== "http:" ||
    !["localhost", "127.0.0.1", "0.0.0.0", "[::1]"].includes(parsed.hostname) ||
    parsed.username ||
    parsed.password ||
    (!allowHistoricalComponents && (parsed.search || parsed.hash))
  ) {
    throw new Error(
      "Local endpoint must use an HTTP loopback address without credentials, query parameters, or a fragment",
    );
  }
  // Preserve a historical spelling that already passes runtime classification.
  // Normalizing an explicit port such as :08071 can create a bundled alias.
  if (role(value) === "local" && (allowHistoricalComponents ||
      (bundledUrls.has(parsed.href) && !bundledUrls.has(value)))) return value;
  // Persist the validated loopback spelling that the runtime's raw-string
  // classifier recognizes; do not reclassify existing files when reading.
  // WHATWG URL drops :80. Runtime readers require an explicit port for
  // non-root resources; preserve the entire resource, including empty
  // query/fragment delimiters, without reinterpreting historical files.
  const resource = parsed.href.slice(parsed.origin.length);
  return !parsed.port && resource !== "/"
    ? `${parsed.protocol}//${parsed.hostname}:80${resource}`
    : parsed.href;
}

function sameConnectionScope(left, right, defaultLocalUrl) {
  // The bundled alias follows BACKEND_PORT. A literal endpoint never does.
  if (bundledUrls.has(left) !== bundledUrls.has(right)) return false;
  const leftOrigin = origin(left, defaultLocalUrl);
  return leftOrigin !== null && leftOrigin === origin(right, defaultLocalUrl);
}

function keepDestination(value, validated, defaultLocalUrl) {
  if (!sameConnectionScope(value, validated, defaultLocalUrl)) {
    throw new Error(
      "Converting the saved local endpoint would change its destination. Use an explicit loopback URL for the intended port before migrating the saved connection.",
    );
  }
  return validated;
}

function validateLocalUrl(value, defaultLocalUrl, allowHistoricalComponents = false) {
  return keepDestination(value, parseLocalUrl(value, allowHistoricalComponents), defaultLocalUrl);
}

function restoreLocalUrl(value, defaultLocalUrl) {
  const endpoint = value.split(/[?#]/, 1)[0];
  let restored = parseLocalUrl(endpoint, false);
  if (!bundledUrls.has(value) && bundledUrls.has(restored)) {
    // Removing historical URL components can leave a spelling that follows
    // BACKEND_PORT. Keep its literal port using the accepted explicit spelling.
    const fixed = new URL(restored);
    restored = `${fixed.protocol}//${fixed.hostname}:0${fixed.port}${fixed.pathname}`;
  }
  return keepDestination(value, restored, defaultLocalUrl);
}

function keyForOrigin(connection, requestedUrl, defaultLocalUrl) {
  return sameConnectionScope(connection.url, requestedUrl, defaultLocalUrl) ? connection.apiKey : "";
}

function pair(values, [urlKey, apiKey]) {
  const url = values.get(urlKey) || "";
  return { url, apiKey: url ? values.get(apiKey) || "" : "" };
}

function activeConnection(values, launchEnv) {
  if (!launchEnv || activeConnectionKeys.some(key => values.has(key))) {
    return pair(values, activeConnectionKeys);
  }
  const url = launchEnv.REFLEXIO_URL || "";
  return { url, apiKey: url ? launchEnv.REFLEXIO_API_KEY || "" : "" };
}

function snapshotConnections(env, active) {
  const defaultSource = role(active.url);
  const otherSource = defaultSource === "local" ? "managed" : "local";
  const url = env.get(ALTERNATE_URL) || "";
  const alternate = { url, apiKey: url ? env.get(ALTERNATE_KEY) || "" : "" };
  return {
    defaultSource,
    [defaultSource]: active,
    [otherSource]: alternate.url && role(alternate.url) === otherSource
      ? alternate
      : { url: "", apiKey: "" },
  };
}

function migrationConnections(values, active) {
  const connections = snapshotConnections(values, active);
  if (values.has(ALTERNATE_URL) || values.has(ALTERNATE_KEY)) return connections;
  const otherSource = connections.defaultSource === "local" ? "managed" : "local";
  connections[otherSource] = pair(values, LEGACY[otherSource]);
  return connections;
}

function conflictingLegacyConnection(values, active, defaultLocalUrl) {
  if (values.has(ALTERNATE_URL) || values.has(ALTERNATE_KEY)) return null;
  const activeRole = role(active.url);
  const legacy = pair(values, LEGACY[activeRole]);
  if (!legacy.apiKey || !origin(legacy.url, defaultLocalUrl) ||
      sameConnectionScope(legacy.url, active.url, defaultLocalUrl)) return null;
  return legacy;
}

function rotateConnections(
  values, active, nextUrl, defaultLocalUrl, { discardActiveKey = false, confirmActiveEndpoint = false } = {},
) {
  const previousRole = role(active.url);
  const nextRole = role(nextUrl);
  const hasAlternate = values.has(ALTERNATE_URL) || values.has(ALTERNATE_KEY);
  const connections = migrationConnections(values, active);
  let preservedConflict;
  if (!hasAlternate) {
    const conflict = conflictingLegacyConnection(values, active, defaultLocalUrl);
    const keptLegacy = conflict && nextRole === previousRole &&
      sameConnectionScope(nextUrl, conflict.url, defaultLocalUrl);
    const keptActive = confirmActiveEndpoint && sameConnectionScope(nextUrl, active.url, defaultLocalUrl);
    if (conflict && !keptLegacy && !keptActive) {
      if (!discardActiveKey || nextRole === previousRole) {
        throw new Error(
          "Choose which saved endpoint to keep for the active backend before updating Claude Smart settings. The legacy settings contain another credentialed endpoint for the same backend.",
        );
      }
      preservedConflict = conflict;
    }
  } else {
    const alternate = pair(values, [ALTERNATE_URL, ALTERNATE_KEY]);
    if (alternate.url && role(alternate.url) === previousRole) {
      throw new Error(
        "The active and alternate Claude Smart endpoints have the same backend type. Restore the intended pair before updating settings.",
      );
    }
  }
  const alternate = preservedConflict ?? (nextRole === previousRole
    ? connections[previousRole === "local" ? "managed" : "local"]
    : { url: active.url, apiKey: discardActiveKey ? "" : active.apiKey });
  const alternateUrl = !hasAlternate && previousRole === "managed" &&
    nextRole === previousRole && alternate.url
    ? validateLocalUrl(alternate.url, defaultLocalUrl, true)
    : alternate.url;
  return {
    [ALTERNATE_URL]: alternateUrl || null,
    [ALTERNATE_KEY]: alternateUrl ? alternate.apiKey : null,
    ...Object.fromEntries(legacyConnectionKeys.map(key => [key, null])),
  };
}

module.exports = {
  activeConnection,
  conflictingLegacyConnection,
  connectionKeys,
  isRemoteReflexioUrl,
  keyForOrigin,
  migrationConnections,
  resolveBackendUrl,
  restoreLocalUrl,
  rotateConnections,
  sameConnectionScope,
  snapshotConnections,
  validateLocalUrl,
};
