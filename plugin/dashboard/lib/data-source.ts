import { createHash } from "node:crypto";
import {
  dashboardConnectionSnapshot,
  isRemoteReflexioUrl,
  deriveFromBackendPort,
} from "./config-file";

export type DataSource = "local" | "managed";
export function connectionIdentity(connection: {
  url: string;
  apiKey: string;
}): string {
  return createHash("sha256")
    .update(`${connection.url}\0${connection.apiKey}`)
    .digest("hex");
}

export async function dataSources() {
  const { connections } = await dashboardConnectionSnapshot();
  return {
    ...connections,
    local: {
      ...connections.local,
      url: deriveFromBackendPort(connections.local.url) ||
        `http://localhost:${process.env.BACKEND_PORT || "8071"}/`,
    },
  };
}

export async function selectedConnection(request: Request) {
  const sources = await dataSources();
  const selection =
    request.headers.get("x-claude-smart-source") || sources.defaultSource;
  if (selection !== "local" && selection !== "managed")
    throw new Error("Unknown data source");
  const connection = sources[selection];
  const identity = request.headers.get("x-claude-smart-connection");
  if (identity && identity !== connectionIdentity(connection))
    throw new Error(
      "This backend connection changed. Reload the dashboard before continuing.",
    );
  if (!connection.url || (selection === "managed" && !connection.apiKey)) {
    throw new Error(
      "Managed Reflexio is not configured. Configure a managed connection first.",
    );
  }
  const url = new URL(connection.url);
  if (url.username || url.password || url.search || url.hash)
    throw new Error("Invalid backend endpoint");
  if (selection === "local" && isRemoteReflexioUrl(connection.url))
    throw new Error("Local Reflexio requires a loopback endpoint");
  if (selection === "managed" && url.protocol !== "https:")
    throw new Error("Managed Reflexio requires HTTPS");
  return { source: selection, url: url.origin, apiKey: connection.apiKey };
}
