import React, { useState } from 'react';
import { FaPlay } from 'react-icons/fa';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import axios from '@/api/axios';
import { MELODIES, formatActionLabel } from './helpers';
import type { ActionUpdate } from './types';

interface MelodyFieldProps {
  /** The buzzer the action drives. */
  output: string;
  melody?: string;
  onUpdate: ActionUpdate;
  t: (key: string) => string;
}

/** The text for a melody the controller did not play. */
const refusedKey = (err: unknown): string => {
  const { status, data } = (err as { response?: { status?: number; data?: { detail?: { code?: string } } } })?.response ?? {};
  const code = status === 404 ? 'gone' : data?.detail?.code;
  return code && ['on', 'interlock', 'gone'].includes(code) ? `actions.melody_refused_${code}` : 'actions.melody_failed';
};

/** What a buzzer plays instead of being turned on, with a button that plays it now. */
const MelodyField: React.FC<MelodyFieldProps> = ({ output, melody, onUpdate, t }) => {
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState('');

  const play = async () => {
    setBusy(true);
    setRefused('');
    try {
      await axios.post(`/api/outputs/${encodeURIComponent(output)}/melody`, { melody });
    } catch (err) {
      setRefused(refusedKey(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="form-control mb-3">
      <label className="label">
        <span className="label-text font-medium">{t('actions.melody')}</span>
      </label>
      <div className="flex items-center gap-2">
        <div className="flex-1 min-w-0">
          <Select
            value={melody ?? 'none'}
            onValueChange={(value) => {
              setRefused('');
              onUpdate('__batch', value === 'none' ? { melody: undefined } : { melody: value, action_output: 'ON' });
            }}
          >
            <SelectTrigger className="w-full" aria-label={t('actions.melody')}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="none">{t('actions.melody_none')}</SelectItem>
              {MELODIES.map((name) => (
                <SelectItem key={name} value={name}>{formatActionLabel(`melody_${name}`, t)}</SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <button type="button" className="btn btn-outline btn-sm shrink-0" disabled={!melody || busy} onClick={play}>
          <FaPlay className="w-3 h-3" aria-hidden />
          {t('actions.melody_play')}
        </button>
      </div>
      {refused && <p role="alert" className="text-sm text-error mt-1">{t(refused)}</p>}
      <p className="text-xs text-base-content/60 mt-1">{t('actions.melody_hint')}</p>
    </div>
  );
};

export default MelodyField;
