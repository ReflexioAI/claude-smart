"use strict";

const ALTERNATE_URL = "CLAUDE_SMART_ALTERNATE_URL";
const ALTERNATE_KEY = "CLAUDE_SMART_ALTERNATE_API_KEY";
const LEGACY = {
  local: ["CLAUDE_SMART_LOCAL_URL", "CLAUDE_SMART_LOCAL_API_KEY"],
  managed: ["CLAUDE_SMART_MANAGED_URL", "CLAUDE_SMART_MANAGED_API_KEY"],
};
const legacyConnectionKeys = Object.values(LEGACY).flat();
const connectionKeys = [
  "REFLEXIO_URL", "REFLEXIO_API_KEY", ALTERNATE_URL, ALTERNATE_KEY, ...legacyConnectionKeys,
];

// Mirror claude_smart_reflexio_url_is_remote. Existing active URLs retain
// the classification used by the hook and service launchers.
function isRemoteReflexioUrl(url) {
  return Boolean(url && !/^http:\/\/(localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(\/?|:.*)$/.test(url));
}

function role(url) {
  return isRemoteReflexioUrl(url) ? "managed" : "local";
}

function origin(value) {
  try {
    const url = new URL(value);
    // Credentials are scoped to the HTTP origin, even for an older saved
    // URL with a query or fragment. Endpoint input validation is separate.
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return null;
    return url.origin;
  } catch {
    return null;
  }
}

function validateLocalUrl(value, allowHistoricalComponents = false) {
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

function sameOrigin(left, right) {
  const leftOrigin = origin(left);
  return leftOrigin !== null && leftOrigin === origin(right);
}

function keyForOrigin(connection, requestedUrl) {
  return sameOrigin(connection.url, requestedUrl) ? connection.apiKey : "";
}

function pair(values, [urlKey, apiKey]) {
  const url = values.get(urlKey) || "";
  return { url, apiKey: url ? values.get(apiKey) || "" : "" };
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

function migrationConnections(values, active, defaultLocalUrl) {
  const connections = snapshotConnections(values, active);
  if (values.has(ALTERNATE_URL) || values.has(ALTERNATE_KEY)) return connections;
  const otherSource = connections.defaultSource === "local" ? "managed" : "local";
  const legacy = pair(values, LEGACY[otherSource]);
  if (otherSource === "local" && !legacy.url) {
    legacy.url = defaultLocalUrl;
  }
  connections[otherSource] = legacy;
  return connections;
}

function rotateConnections(values, active, nextUrl, defaultLocalUrl, discardActiveKey = false) {
  const previousRole = role(active.url);
  const hasAlternate = values.has(ALTERNATE_URL) || values.has(ALTERNATE_KEY);
  const connections = migrationConnections(values, active, defaultLocalUrl);
  if (!hasAlternate) {
    const legacyShadow = pair(values, LEGACY[previousRole]);
    const shadowOrigin = origin(legacyShadow.url);
    if (legacyShadow.apiKey && shadowOrigin && shadowOrigin !== origin(active.url)) {
      throw new Error(
        "Choose which saved endpoint to keep for the active backend before updating Claude Smart settings. The legacy settings contain another credentialed endpoint for the same backend.",
      );
    }
  } else {
    const alternate = pair(values, [ALTERNATE_URL, ALTERNATE_KEY]);
    if (alternate.url && role(alternate.url) === previousRole) {
      throw new Error(
        "The active and alternate Claude Smart endpoints have the same backend type. Restore the intended pair before updating settings.",
      );
    }
  }
  const alternate = role(nextUrl) === previousRole
    ? connections[previousRole === "local" ? "managed" : "local"]
    : { url: active.url, apiKey: discardActiveKey ? "" : active.apiKey };
  const alternateUrl = !hasAlternate && previousRole === "managed" &&
    role(nextUrl) === previousRole && alternate.url
    ? validateLocalUrl(alternate.url, true)
    : alternate.url;
  return {
    [ALTERNATE_URL]: alternateUrl,
    [ALTERNATE_KEY]: alternate.url ? alternate.apiKey : "",
    ...Object.fromEntries(legacyConnectionKeys.map(key => [key, null])),
  };
}

module.exports = {
  connectionKeys,
  isRemoteReflexioUrl,
  keyForOrigin,
  migrationConnections,
  rotateConnections,
  sameOrigin,
  snapshotConnections,
  validateLocalUrl,
};
