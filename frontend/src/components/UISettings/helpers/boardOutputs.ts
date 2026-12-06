/**
 * The controller's own outputs, as `boneio_output` names them, by device type.
 * An unset or unknown type has none: its outputs are written with kind/pin.
 */
export function boardOutputs(deviceType: string | undefined): string[] {
  const type = deviceType?.toLowerCase() || '';
  const covers = (n: number) =>
    Array.from({ length: n }, (_, i) => String(i + 1).padStart(2, '0')).flatMap(p => [`${p}_up`, `${p}_down`]);
  const outs = (n: number) => Array.from({ length: n }, (_, i) => `OUT_${String(i + 1).padStart(2, '0')}`);

  if (type === 'cover') return covers(16);
  if (type === 'cover mix' || type === 'cm') return covers(8);
  if (type.startsWith('24')) return outs(24);
  if (type.startsWith('32')) return outs(32);
  if (type.startsWith('48')) return outs(48);
  return [];
}
