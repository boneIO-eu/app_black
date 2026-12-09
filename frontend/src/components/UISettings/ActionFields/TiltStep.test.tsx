// @vitest-environment jsdom
/** TILT_STEP_OPEN / TILT_STEP_CLOSE: the step field, where the step can reach the cover. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import CoverAction from './CoverAction';
import { remoteCoverEntities } from './helpers';
import { ACTION_COVER_OPTIONS } from './options';
import type { RemoteDevice } from './types';
import type { CoverEntity, OutputEntity } from '@/types/config';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

const covers: CoverEntity[] = [
  { id: 'blind', name: 'Blind', platform: 'venetian' },
  { id: 'gate', name: 'Gate', platform: 'time_based' },
];

function renderCover(action_cover: string, data?: Record<string, unknown>) {
  const onUpdate = vi.fn();
  render(
    <CoverAction
      action={{ action: 'cover', boneio_cover: 'blind', action_cover, data }}
      onUpdate={onUpdate}
      t={(key: string) => key}
      allCovers={covers}
      allAreas={[]}
      actionCoverOptions={ACTION_COVER_OPTIONS}
      isCoverSaved={() => true}
    />,
  );
  return onUpdate;
}

const stepInput = () => screen.getByPlaceholderText('10') as HTMLInputElement;

describe('CoverAction - tilt step', () => {
  afterEach(() => cleanup());

  it.each(['TILT_STEP_OPEN', 'TILT_STEP_CLOSE'])('%s asks for the step, empty by default', (cmd) => {
    renderCover(cmd);
    expect(screen.getByText('event_form.tilt_step')).toBeTruthy();
    expect(stepInput().value).toBe('');
  });

  it('shows the step already set', () => {
    renderCover('TILT_STEP_OPEN', { tilt_step: 15 });
    expect(stepInput().value).toBe('15');
  });

  it('writes the typed step into data, and clearing it leaves no data', () => {
    const onUpdate = renderCover('TILT_STEP_OPEN');
    fireEvent.change(stepInput(), { target: { value: '15' } });
    expect(onUpdate).toHaveBeenLastCalledWith('data', { tilt_step: 15 });

    cleanup();
    const onClear = renderCover('TILT_STEP_OPEN', { tilt_step: 15 });
    fireEvent.change(stepInput(), { target: { value: '' } });
    expect(onClear).toHaveBeenLastCalledWith('data', undefined);
  });

  it('asks no step for other commands', () => {
    renderCover('TILT_OPEN');
    expect(screen.queryByText('event_form.tilt_step')).toBeNull();
  });
});

function renderRemote(protocol: string) {
  const device = {
    id: 'dev', name: 'Dev', protocol,
    esphome_api: { covers: [{ id: 'blind', name: 'Blind', supports_tilt: true }] },
    mqtt: { covers: [{ id: 'blind', name: 'Blind', kind: 'venetian' }] },
    _can_covers: [{ id: 'blind', name: 'Blind', tilt: true }],
  } as unknown as RemoteDevice;
  const entry = { id: 'hall_blind', device_id: 'dev', output_id: 'blind', output_type: 'cover' } as OutputEntity;
  render(
    <CoverAction
      action={{ action: 'cover', boneio_cover: 'hall_blind', action_cover: 'TILT_STEP_CLOSE' }}
      onUpdate={vi.fn()}
      t={(key: string) => key}
      allCovers={remoteCoverEntities([entry], [device])}
      allAreas={[]}
      actionCoverOptions={ACTION_COVER_OPTIONS}
      isCoverSaved={() => true}
    />,
  );
}

describe('CoverAction on a remote cover - tilt step', () => {
  afterEach(() => cleanup());

  it.each(['esphome_api', 'can'])('over %s asks for the step', (protocol) => {
    renderRemote(protocol);
    expect(screen.getByText('event_form.tilt_step')).toBeTruthy();
  });

  it('over MQTT asks none: only the action name goes to the other boneIO', () => {
    renderRemote('mqtt');
    expect(screen.queryByText('event_form.tilt_step')).toBeNull();
  });
});
