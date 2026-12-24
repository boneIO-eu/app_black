/** Each protocol of a remote device as the panel names it, and the colour of its badge. */
const PROTOCOLS: Record<string, { label: string; badge: string }> = {
  mqtt: { label: 'MQTT', badge: 'badge-primary' },
  esphome_api: { label: 'ESPHome API', badge: 'badge-secondary' },
  wled: { label: 'WLED', badge: 'badge-accent' },
  can: { label: 'CAN', badge: 'badge-warning' },
  zigbee2mqtt: { label: 'Zigbee2MQTT', badge: 'badge-primary' },
  boneio_api: { label: 'boneIO API', badge: 'badge-info' },
};

/** A device without a protocol is on MQTT. */
export const protocolLabel = (protocol?: string): string => PROTOCOLS[protocol || 'mqtt']?.label ?? protocol!;

export const protocolBadge = (protocol?: string): string => PROTOCOLS[protocol || 'mqtt']?.badge ?? 'badge-ghost';
