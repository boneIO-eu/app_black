// @vitest-environment jsdom
/**
 * The 48x4 has a third expander, mcp_middle. A change in the form must come
 * back with every expander and every field, or saving drops the 16 outputs
 * the form does not know by name.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';

vi.mock('@/hooks/useTranslation', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock('@/api/axios', () => ({ default: { get: vi.fn().mockResolvedValue({ data: {} }) } }));

const { default: Mcp23017Form } = await import('../Mcp23017Form');

const MCP_48X4 = [
  { id: 'mcp_left', address: 35, inverted: true, init_sleep: '10ms' },
  { id: 'mcp_middle', address: 36, inverted: true },
  { id: 'mcp_right', address: 37, inverted: true },
];

describe('Mcp23017Form', () => {
  afterEach(cleanup);

  it('shows a card for every configured expander', () => {
    render(<Mcp23017Form data={MCP_48X4} onChange={() => {}} />);
    expect(screen.getByText('mcp_middle')).toBeTruthy();
    expect(screen.getAllByRole('combobox')).toHaveLength(3);
  });

  it('keeps every expander and field when one address changes', () => {
    const onChange = vi.fn();
    render(<Mcp23017Form data={MCP_48X4} onChange={onChange} />);
    fireEvent.change(screen.getAllByRole('combobox')[1], { target: { value: '0x26' } });
    expect(onChange).toHaveBeenCalledWith([
      { id: 'mcp_left', address: '0x23', inverted: true, init_sleep: '10ms' },
      { id: 'mcp_middle', address: '0x26', inverted: true },
      { id: 'mcp_right', address: '0x25', inverted: true },
    ]);
  });

  it('invents no expanders for an empty section', () => {
    // A made-up pair at 0x20/0x21 would be saved over the board's real addresses.
    render(<Mcp23017Form data={[]} onChange={() => {}} />);
    expect(screen.queryByText('mcp_left')).toBeNull();
  });

  it('adds an external expander at the first free address', () => {
    const onChange = vi.fn();
    render(<Mcp23017Form data={MCP_48X4.slice(0, 2)} onChange={onChange} />);
    fireEvent.click(screen.getByText('+ mcp.add'));
    const added = onChange.mock.calls[0][0];
    expect(added[added.length - 1]).toEqual({ id: 'mcp_ext_1', address: '0x20' });
  });

  it('removes an external expander, never a board one', () => {
    const onChange = vi.fn();
    const data = [...MCP_48X4.slice(0, 2), { id: 'mcp_ext_1', address: 32 }];
    render(<Mcp23017Form data={data} onChange={onChange} />);
    const remove = screen.getAllByText('mcp.remove');
    expect(remove).toHaveLength(1);
    fireEvent.click(remove[0]);
    expect(onChange.mock.calls[0][0].map((e: { id: string }) => e.id)).toEqual(['mcp_left', 'mcp_middle']);
  });

  it('will not remove an expander an output still uses', () => {
    const data = [{ id: 'mcp2_left', address: 32 }];
    const outputs = [{ id: 'roleta_01_up', kind: 'mcp', mcp_id: 'mcp2_left' }];
    render(<Mcp23017Form data={data} onChange={() => {}} outputs={outputs} />);
    expect((screen.getByText('mcp.remove') as HTMLButtonElement).disabled).toBe(true);
  });
});
