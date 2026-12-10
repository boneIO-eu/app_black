/** Controls for a Zigbee entity on the remote devices screen: a choice, a cover, a number. */
import React, { useEffect, useRef, useState } from 'react';
import { Minus, Plus } from 'lucide-react';
import { cn } from '@/lib/utils';
import { useTranslation } from '@/hooks/useTranslation';
import { NumericInput } from '@/components/ui/NumericInput';
import { Select, SelectContent, SelectItem, SelectTrigger } from '@/components/ui/select';
import type { ZigbeeEntity } from './helpers/zigbeeEntries';
import { iconOf, stepOf, valueText } from './helpers/zigbeeLook';

interface ControlProps {
  entity: ZigbeeEntity;
  onSet: (value: unknown) => void;
  label: string;
}

const ValueIcon: React.FC<{ value: string; muted?: boolean }> = ({ value, muted }) => {
  const look = iconOf(value);
  if (!look) return null;
  const Icon = look.icon;
  return <Icon className={cn('size-4 shrink-0', !muted && look.tone)} aria-hidden="true" />;
};

/** Up to three options side by side, one press each; more in a menu behind a tile. */
export const ChoiceControl: React.FC<ControlProps> = ({ entity, onSet, label }) => {
  const { t } = useTranslation();
  const options = entity.values || [];
  const current = typeof entity.value === 'string' ? entity.value : null;

  if (options.length <= 3) {
    return (
      <div role="radiogroup" aria-label={label} className="flex w-full gap-1 rounded-xl border sm:inline-flex sm:w-auto border-(--input-border) bg-base-100 p-1">
        {options.map((v) => {
          const on = v === current;
          return (
            <button
              key={v}
              type="button"
              role="radio"
              aria-checked={on}
              onClick={() => { if (!on) onSet(v); }}
              className={cn(
                // On a phone: icon over the word, so three of them fit the row.
                'flex min-h-9 flex-1 flex-col items-center justify-center gap-0.5 rounded-lg px-2 py-1 text-xs transition-colors sm:flex-none sm:flex-row sm:gap-1.5 sm:px-3 sm:py-0 sm:text-sm',
                on ? 'bg-primary/12 font-medium text-primary' : 'text-base-content/60 hover:bg-base-200 hover:text-base-content',
              )}
            >
              <ValueIcon value={v} muted={!on} />
              {valueText(t, v)}
            </button>
          );
        })}
      </div>
    );
  }

  return (
    <Select value={current ?? ''} onValueChange={(v) => onSet(v)}>
      <SelectTrigger
        aria-label={label}
        className="w-auto min-w-44 gap-3 rounded-xl bg-base-100 px-3.5 data-[size=default]:h-11"
      >
        <span className="flex items-center gap-2.5 text-sm font-medium">
          {current && <ValueIcon value={current} />}
          {current ? valueText(t, current) : '—'}
        </span>
      </SelectTrigger>
      <SelectContent>
        {options.map((v) => (
          <SelectItem key={v} value={v} label={valueText(t, v)}>
            <span className="flex items-center gap-2.5"><ValueIcon value={v} />{valueText(t, v)}</span>
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
};

/** A round button: white with a hairline, so it stands out on the tinted device card. */
const ROUND = 'btn btn-circle border-(--input-border) bg-base-100 shadow-none hover:bg-base-200';

const COVER_ORDER = ['OPEN', 'STOP', 'CLOSE'];

/** Is this a cover's open / stop / close command? */
export const isCoverCommand = (e: ZigbeeEntity): boolean =>
  e.kind === 'cover' && (e.values || []).some((v) => COVER_ORDER.includes(v.toUpperCase()));

/** A cover's commands as round buttons: up, stop, down. */
export const CoverControl: React.FC<ControlProps> = ({ entity, onSet }) => {
  const { t } = useTranslation();
  const commands = COVER_ORDER.filter((c) => (entity.values || []).some((v) => v.toUpperCase() === c));
  return (
    <div className="flex gap-2">
      {commands.map((c) => (
        <button
          key={c}
          type="button"
          aria-label={valueText(t, c)}
          title={valueText(t, c)}
          onClick={() => onSet(entity.values!.find((v) => v.toUpperCase() === c))}
          className={ROUND}
        >
          <ValueIcon value={c} />
        </button>
      ))}
    </div>
  );
};

/** Sent this long after the last − or + press, so five presses wake a sleepy device once. */
export const STEP_SEND_DELAY_MS = 1000;

/** A number as − value +; a press on the value types it in. */
export const StepperControl: React.FC<ControlProps> = ({ entity, onSet, label }) => {
  const { t, language } = useTranslation();
  const step = stepOf(entity);
  const decimals = (String(step).split('.')[1] || '').length;
  const min = entity.value_min ?? undefined;
  const max = entity.value_max ?? undefined;
  const reading = typeof entity.value === 'number' ? entity.value : null;

  // What was set here and not yet read back from the device.
  const [draft, setDraft] = useState<number | null>(null);
  const [typed, setTyped] = useState<number | '' | null>(null);
  const pending = useRef<{ value: number; timer: number } | null>(null);
  const sendRef = useRef(onSet);
  sendRef.current = onSet;

  // A new reading replaces the draft, unless something is being typed or waits to be sent.
  useEffect(() => {
    if (typed === null && !pending.current) setDraft(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reading]);

  // Leaving the screen still sends what was pressed.
  useEffect(() => () => {
    if (pending.current) {
      window.clearTimeout(pending.current.timer);
      sendRef.current(pending.current.value);
    }
  }, []);

  const fit = (v: number) => {
    const clamped = Math.min(max ?? Infinity, Math.max(min ?? -Infinity, v));
    return Number(clamped.toFixed(decimals));
  };
  const shown = draft ?? reading;

  const press = (direction: 1 | -1) => {
    const value = fit((shown ?? min ?? 0) + direction * step);
    setDraft(value);
    if (pending.current) window.clearTimeout(pending.current.timer);
    pending.current = {
      value,
      timer: window.setTimeout(() => {
        pending.current = null;
        if (value !== reading) sendRef.current(value);
      }, STEP_SEND_DELAY_MS),
    };
  };

  const commitTyped = () => {
    if (typed === null) return;
    setTyped(null);
    if (typed === '') return;
    const value = fit(typed);
    if (pending.current) { window.clearTimeout(pending.current.timer); pending.current = null; }
    setDraft(value);
    if (value !== reading) onSet(value);
  };

  const format = (v: number) =>
    v.toLocaleString(language === 'pl' ? 'pl-PL' : 'en-US', { minimumFractionDigits: decimals, maximumFractionDigits: decimals });

  return (
    <div className="flex items-center gap-2">
      <button type="button" className={ROUND} aria-label={t('zigbee_look.less')} onClick={() => press(-1)}>
        <Minus className="size-4" aria-hidden="true" />
      </button>
      {typed !== null ? (
        <NumericInput
          decimal
          autoFocus
          className="input-sm w-24 text-center text-base"
          aria-label={label}
          value={typed}
          min={min}
          max={max}
          onChange={setTyped}
          onBlur={commitTyped}
          onKeyDown={(ev) => { if (ev.key === 'Enter') commitTyped(); }}
        />
      ) : (
        <button
          type="button"
          aria-label={label}
          className="min-w-24 rounded-lg px-1 text-center text-xl font-medium tabular-nums hover:bg-base-200"
          onClick={() => setTyped(shown ?? '')}
        >
          {shown === null ? '—' : format(shown)}
          {entity.unit && <span className="ml-1 text-sm font-normal opacity-60">{entity.unit}</span>}
        </button>
      )}
      <button type="button" className={ROUND} aria-label={t('zigbee_look.more')} onClick={() => press(1)}>
        <Plus className="size-4" aria-hidden="true" />
      </button>
    </div>
  );
};
