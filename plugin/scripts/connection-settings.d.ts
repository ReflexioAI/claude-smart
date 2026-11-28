type Connection = { url: string; apiKey: string };
type Source = "local" | "managed";

export const connectionKeys: string[];
export function isRemoteReflexioUrl(url: string): boolean;
export function sameOrigin(left: string, right: string): boolean;
export function keyForOrigin(connection: Connection, requestedUrl: string): string;
export function rotateConnections(
  values: ReadonlyMap<string, string>,
  active: Connection,
  nextUrl: string,
  defaultLocalUrl: string,
  discardActiveKey?: boolean,
): Record<string, string | null>;
type Connections = { defaultSource: Source; local: Connection; managed: Connection };
export function snapshotConnections(
  values: ReadonlyMap<string, string>,
  active: Connection,
): Connections;
export function migrationConnections(
  values: ReadonlyMap<string, string>,
  active: Connection,
  defaultLocalUrl: string,
): Connections;
export function validateLocalUrl(value: string): string;
