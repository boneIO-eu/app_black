type Translate = (key: string, values?: Record<string, string | number>) => string;

/** An alarm about the controller itself in words: what is wrong, how much, and what to do. */
export function alarmWords(id: string, value: number | null | undefined, threshold: number | undefined, t: Translate) {
  const shown = value?.toFixed(1) ?? '?';
  return id === 'overheat_alert'
    ? { title: t('controller_alarm.overheat_title'), value: `${shown} °C`, text: t('controller_alarm.overheat_text', { threshold: threshold ?? '?' }) }
    : { title: t('controller_alarm.supply_title'), value: `${shown} V`, text: t('controller_alarm.supply_text') };
}
