type Translate = (key: string, values?: Record<string, string | number>) => string;

/**
 * An alarm about the controller itself in words: what is wrong, how much, and
 * what to do. Null for one this version of the panel does not know.
 */
export function alarmWords(id: string, value: number | null | undefined, threshold: number | undefined, t: Translate) {
  const shown = value?.toFixed(1) ?? '?';
  switch (id) {
    case 'supply_alert':
      return { title: t('controller_alarm.supply_title'), value: `${shown} V`, text: t('controller_alarm.supply_text') };
    case 'overheat_alert':
      return {
        title: t('controller_alarm.overheat_title'),
        value: `${shown} °C`,
        text: t('controller_alarm.overheat_text', { threshold: threshold ?? '?' }),
      };
    default:
      return null;
  }
}
