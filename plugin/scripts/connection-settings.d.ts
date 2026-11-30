type Connection = { url: string; apiKey: string };
type Source = "local" | "managed";

export const bundledBackendAlias: string;
export const connectionKeys: string[];
export function activeConnection(
  values: ReadonlyMap<string, string>, launchEnv?: Record<string, string | undefined>,
): Connection;
export function isRemoteReflexioUrl(url: string): boolean;
export function resolveBackendUrl(url: string, defaultLocalUrl: string): string;
export function sameConnectionScope(left: string, right: string, defaultLocalUrl: string): boolean;
export function keyForOrigin(
  connection: Connection, requestedUrl: string, defaultLocalUrl: string,
): string;
export function conflictingLegacyConnection(
  values: ReadonlyMap<string, string>, active: Connection, defaultLocalUrl: string,
): Connection | null;
export function rotateConnections(
  values: ReadonlyMap<string, string>,
  active: Connection,
  nextUrl: string,
  defaultLocalUrl: string,
  options?: { discardActiveKey?: boolean; confirmActiveEndpoint?: boolean },
): Record<string, string | null>;
type Connections = { defaultSource: Source; local: Connection; managed: Connection };
export function snapshotConnections(
  values: ReadonlyMap<string, string>,
  active: Connection,
): Connections;
export function migrationConnections(
  values: ReadonlyMap<string, string>,
  active: Connection,
): Connections;
export function validateLocalUrl(
  value: string, defaultLocalUrl: string, allowHistoricalComponents?: boolean,
): string;
export function restoreLocalUrl(value: string, defaultLocalUrl: string): string;
