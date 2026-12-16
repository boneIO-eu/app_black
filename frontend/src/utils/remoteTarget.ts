/**
 * A CAN device's output or cover is listed as `remote_<device>/<entity>`. Both
 * ids may hold underscores (`black_22fda742`, `OUT_18`); a slash is in neither.
 */
export function remoteTarget(id: string): [string, string] {
  const rest = id.slice('remote_'.length);
  const slash = rest.indexOf('/');
  return [rest.slice(0, slash), rest.slice(slash + 1)];
}
