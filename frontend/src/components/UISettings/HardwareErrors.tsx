import React from 'react';
import { FaExclamationTriangle } from 'react-icons/fa';
import { useTranslation } from '@/hooks/useTranslation';
import { alarmWords } from '@/utils/controllerAlarms';
import { SettingsCard } from './ui';

interface HardwareError {
  type: string;
  expander_type?: string;
  sensor_type?: string;
  id: string;
  name?: string;
  address?: number;
  error?: string;
  message: string;
  voltage?: number;
  temperature?: number;
  threshold?: number;
  /** Of type `config`: what the start went on without, and where in config.yaml it is. */
  kind?: string;
  section?: string;
  place?: string;
  missing?: string;
}

interface HardwareErrorsProps {
  errors: HardwareError[];
}

type Translate = (key: string, values?: Record<string, string | number>) => string;

/** How many entries with one fault are named before the rest is only counted. */
const NAMED = 3;

/** `actions.single[0].delay` as "single click, action 1, delay". */
function placeInWords(place: string, t: Translate): string {
  const [, slot, index, field] = /^actions(?:\.(\w+))?(?:\[(\d+)\])?(?:\.(.+))?$/.exec(place) ?? [];
  if (!slot && !index) return place;
  return [
    slot && t(`system_update.config_place.${slot}`, { defaultValue: slot }),
    index && t('system_update.config_place.action', { n: Number(index) + 1 }),
    field,
  ].filter(Boolean).join(', ');
}

/** What a start left out of config.yaml, one line for each kind of fault in a section. */
function configFaults(errors: HardwareError[], t: Translate): string[] {
  const alike = new Map<string, HardwareError[]>();
  for (const err of errors) {
    const field = err.place?.replace(/^actions(\.\w+)?(\[\d+\])?/, '');
    const key = JSON.stringify([err.kind, err.section, err.missing, field]);
    alike.set(key, [...(alike.get(key) ?? []), err]);
  }
  return [...alike.values()].map((faults) => {
    const [first] = faults;
    const names = [...new Set(faults.map((err) => err.id).filter(Boolean))].map((id) => `'${id}'`);
    const places = [...new Set(faults.map((err) => placeInWords(err.place ?? '', t)))];
    const named = names.length > NAMED
      ? t('system_update.config_place.several', {
        names: names.slice(0, NAMED).join(', '), more: names.length - NAMED, all: names.length,
      })
      : names.join(', ');
    return t(`system_update.config_left_out.${first.kind}`, {
      where: [`${first.section} ${named}`.trim(), places.length <= NAMED && places.join('; ')].filter(Boolean).join(', '),
      missing: first.missing ?? '',
    });
  });
}

function alarmLine(err: HardwareError, t: Translate): string {
  const words = alarmWords(err.id, err.voltage ?? err.temperature, err.threshold, t);
  return words ? `${words.title}: ${words.value}. ${words.text}` : err.message;
}

const HardwareErrors: React.FC<HardwareErrorsProps> = ({ errors }) => {
  const { t } = useTranslation();

  // Filter out legacy can_sudoers errors (now handled by migration system)
  const ofConfig = errors.filter(err => err.type === 'config' && err.kind);
  const hwErrors = errors.filter(err => err.type !== 'can_sudoers' && !ofConfig.includes(err));

  if (hwErrors.length + ofConfig.length === 0) {
    return null;
  }

  return (
    <SettingsCard
      variant="danger"
      icon={<FaExclamationTriangle />}
      title={t('system_update.hardware_errors_title')}
      description={t('system_update.hardware_errors_hint')}
    >
      <div className="stg-inset divide-y divide-base-content/8">
        {hwErrors.map((err, idx) => (
          <div key={idx} className="flex items-start gap-2.5 p-3 font-mono text-xs">
            <span className="text-error shrink-0 mt-px">•</span>
            <span className="min-w-0 break-words text-base-content/80">
              {err.type === 'expander' ? (
                <>
                  {err.expander_type} {err.id} (0x{err.address?.toString(16)}): {err.error}
                </>
              ) : err.type === 'output' ? (
                <>
                  Output {err.id} ({err.name}): {err.error}
                </>
              ) : err.type === 'sensor' ? (
                <>
                  {err.sensor_type?.toUpperCase()} {err.name} (0x{err.address?.toString(16)}): {err.error}
                </>
              ) : err.type === 'power' || err.type === 'temperature' ? (
                alarmLine(err, t as Translate)
              ) : err.type === 'display' ? (
                <>
                  {err.name} (0x{err.address?.toString(16)}): {err.error}
                </>
              ) : (
                err.message
              )}
            </span>
          </div>
        ))}
        {configFaults(ofConfig, t as Translate).map((text) => (
          <div key={text} className="flex items-start gap-2.5 p-3 font-mono text-xs">
            <span className="text-error shrink-0 mt-px">•</span>
            <span className="min-w-0 break-words text-base-content/80">{text}</span>
          </div>
        ))}
      </div>
    </SettingsCard>
  );
};

export default HardwareErrors;
