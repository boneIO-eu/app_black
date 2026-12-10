/** How a Zigbee entity and its values are named and drawn: icons, Polish names, steps. */
import {
  ArrowDown, ArrowUp, CalendarClock, Droplets, Fan, Flame, Hand, Leaf, Lock, LockOpen, Moon, Plane, Power,
  RefreshCw, Rocket, Snowflake, Sofa, Square, SunSnow, type LucideIcon,
} from 'lucide-react';
import { entityLabel, type ZigbeeEntity } from './zigbeeEntries';

type T = (key: string) => string;

const ICONS: Record<string, { icon: LucideIcon; tone?: string }> = {
  off: { icon: Power },
  heat: { icon: Flame, tone: 'text-orange-500' },
  cool: { icon: Snowflake, tone: 'text-sky-500' },
  auto: { icon: RefreshCw },
  heat_cool: { icon: SunSnow },
  fan_only: { icon: Fan },
  dry: { icon: Droplets, tone: 'text-sky-500' },
  eco: { icon: Leaf, tone: 'text-green-600' },
  comfort: { icon: Sofa },
  boost: { icon: Rocket, tone: 'text-orange-500' },
  away: { icon: Plane },
  manual: { icon: Hand },
  schedule: { icon: CalendarClock },
  sleep: { icon: Moon },
  open: { icon: ArrowUp },
  close: { icon: ArrowDown },
  stop: { icon: Square },
  lock: { icon: Lock },
  unlock: { icon: LockOpen },
};

/** The icon (and its colour) for a value Zigbee2MQTT commonly uses; none for the rest. */
export const iconOf = (value: string) => ICONS[value.toLowerCase()];

/** `key` translated, or `fallback` where no translation exists. */
const translated = (t: T, key: string, fallback: string): string => {
  const text = t(key);
  return text === key ? fallback : text;
};

/** A value as the panel names it: "heat" → "Grzanie"; an unknown one as it came. */
export const valueText = (t: T, value: string): string => translated(t, `zigbee_look.value.${value.toLowerCase()}`, value);

/** "system_mode" → "System mode"; a label that already reads as words stays. */
const humanize = (label: string): string =>
  /\s/.test(label) || !label.includes('_') ? label : label.charAt(0).toUpperCase() + label.slice(1).replace(/_/g, ' ');

/** The row's label: a known property translated, else its label made readable, with its channel. */
export const shownLabel = (t: T, entity: ZigbeeEntity): string =>
  entityLabel({ ...entity, label: translated(t, `zigbee_look.property.${entity.property}`, humanize(entity.label)) });

/** How far one press of − or + moves a number. */
export const stepOf = (entity: ZigbeeEntity): number => entity.value_step || (entity.unit === '°C' ? 0.5 : 1);
