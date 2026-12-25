// @vitest-environment jsdom
/** An output that drives a cover is changed from the cover, which the form opens. */
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('../widgets/AreaSelect', () => ({ default: () => null }));

import OutputForm from '../OutputForm';

afterEach(cleanup);

const Where = () => {
  const { pathname, search } = useLocation();
  return <p data-testid="where">{pathname + search}</p>;
};

const board = { boneio_output: 'out_01', output_type: 'cover' };
const named = { ...board, id: 'salon_up' };
const other = { boneio_output: 'out_02', output_type: 'cover' };
const outputs = [named, other];

function show({ data = named as object, index = 0 as number | null, stored = outputs as object[], cover = {} }) {
  const onCancel = vi.fn();
  render(
    <MemoryRouter>
      <OutputForm
        data={data as never}
        allOutputs={stored as never}
        editingIndex={index}
        allCovers={[{ open_relay: 'salon_up', close_relay: 'out_02', ...cover }]}
        isNew={index === null}
        deviceType="cover"
        onChange={vi.fn()}
        onSave={vi.fn()}
        onCancel={onCancel}
      />
      <Where />
    </MemoryRouter>,
  );
  return onCancel;
}

const notice = () => screen.queryByText('outputs.used_in_cover_title');
const button = () => screen.getByRole('button', { name: 'outputs.open_cover' }) as HTMLButtonElement;
const where = () => screen.getByTestId('where').textContent;

it('is locked when the cover names it by its own id', () => {
  show({});
  expect(notice()).toBeTruthy();
  expect(screen.getAllByRole('combobox').every((box) => (box as HTMLButtonElement).disabled)).toBe(true);
});

it('is locked when the cover names it by its terminal, in any case', () => {
  show({ data: other, index: 1, cover: { close_relay: 'OUT_02' } });
  expect(notice()).toBeTruthy();
});

it('is free when the cover uses another output that has its terminal as id', () => {
  show({ cover: { open_relay: 'out_01' } });
  expect(notice()).toBeNull();
});

it('does not lock while an id is typed that a cover uses', () => {
  show({ data: { boneio_output: 'out_03', id: 'salon_up' }, index: null });
  expect(notice()).toBeNull();
});

it.each([
  [{ id: 'cover living' }, '/settings/cover?edit=cover%20living'],
  [{}, '/settings/cover?edit=cover_salon_up_out_02'],
])('opens the cover %o', (cover, target) => {
  const onCancel = show({ cover });
  fireEvent.click(button());
  expect(where()).toBe(target);
  expect(onCancel).toHaveBeenCalled();
});

it('keeps an edit that is not saved: the cover opens only after it', () => {
  show({ data: { ...named, name: 'New name' } });
  expect(button().disabled).toBe(true);
  expect(where()).toBe('/');
});
