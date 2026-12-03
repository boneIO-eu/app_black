// @vitest-environment jsdom
/** A slave set up in the panel names its master; without it, it runs no output commands. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import CANForm from './CANForm';

vi.mock('@/hooks/useTranslation', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn(() => Promise.resolve({ data: { interfaces: [] } })) } }));

describe('CANForm', () => {
  afterEach(() => cleanup());

  it('a slave asks for its master and its network, a master for relaying slave outputs', () => {
    const onChange = vi.fn();
    const { rerender } = render(<CANForm data={{ enabled: true, mode: 'slave' }} onChange={onChange} />);
    expect(screen.queryByText('can_config.relay_to_mqtt')).toBeNull();
    expect(screen.getByText('can_config.own_network')).toBeTruthy();
    const master = screen.getByPlaceholderText('1');
    fireEvent.change(master, { target: { value: '10' } });
    expect(onChange).toHaveBeenLastCalledWith({ enabled: true, mode: 'slave', master_node_id: 10 });
    rerender(<CANForm data={{ enabled: true, mode: 'slave', master_node_id: 10 }} onChange={onChange} />);
    fireEvent.change(screen.getByPlaceholderText('1'), { target: { value: '' } });
    expect(onChange).toHaveBeenLastCalledWith({ enabled: true, mode: 'slave' });

    rerender(<CANForm data={{ enabled: true, mode: 'master' }} onChange={onChange} />);
    expect(screen.queryByPlaceholderText('1')).toBeNull();
    expect(screen.getByText('can_config.relay_to_mqtt')).toBeTruthy();
    expect(screen.queryByText('can_config.own_network')).toBeNull();
  });
});
