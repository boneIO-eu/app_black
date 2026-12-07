import React from 'react';
import { NumericInput } from '@/components/ui/NumericInput';
import type { CoverActionData } from './types';

/** Step of TILT_STEP_OPEN / TILT_STEP_CLOSE; left empty, the controller turns the slats 10%. */
const TiltStepField: React.FC<{
  data: CoverActionData | undefined;
  onChange: (data: CoverActionData | undefined) => void;
  t: (key: string) => string;
}> = ({ data, onChange, t }) => (
  <div className="form-control mb-3">
    <label className="label">
      <span className="label-text font-medium">{t('event_form.tilt_step')}</span>
    </label>
    <NumericInput
      min={1}
      max={100}
      placeholder="10"
      value={data?.tilt_step ?? ''}
      onChange={(v) => {
        const { tilt_step: _old, ...rest } = data || {};
        const next = v === '' ? rest : { ...rest, tilt_step: v };
        onChange(Object.keys(next).length ? next : undefined);
      }}
    />
    <label className="label">
      <span className="label-text-alt">{t('event_form.tilt_step_hint')}</span>
    </label>
  </div>
);

export default TiltStepField;
