// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import YamlImportCard from '../SystemStateComponents/YamlImportCard';

const post = vi.hoisted(() => vi.fn());
vi.mock('@/api/axios', () => ({ default: { post } }));
vi.mock('@/hooks/useTranslation', () => {
  const t = (key: string) => key;
  return { useTranslation: () => ({ t, language: 'en' }) };
});

const section = (name: string, extra = {}) => ({ section: name, problem: null, errors: [], diff: '', ...extra });
const report = (extra = {}) => ({ valid: true, sections: [], unchanged: [], skipped: [], warnings: [], ...extra });

function paste(text: string) {
  render(<YamlImportCard onSaved={() => {}} />);
  fireEvent.change(screen.getByRole('textbox'), { target: { value: text } });
  fireEvent.click(screen.getByText('yaml_import.check'));
}

afterEach(() => {
  cleanup();
  post.mockReset();
});

describe('YamlImportCard', () => {
  it('saves only the sections left ticked', async () => {
    post.mockResolvedValueOnce({ data: report({ sections: [section('output'), section('event')], unchanged: ['areas'] }) });
    paste('output: []');
    await screen.findByText('sections.event');
    post.mockResolvedValueOnce({
      data: report({ sections: [section('output')], unchanged: ['areas'], skipped: [{ section: 'event', reason: 'not_chosen' }] }),
    });
    fireEvent.click(screen.getAllByRole('checkbox')[1]);
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    expect(post.mock.calls[1][1]).toEqual({ text: 'output: []', sections: ['output', 'areas'] });

    post.mockResolvedValueOnce({ data: { saved: ['output'], restart_required: false } });
    await waitFor(() => expect(screen.getByText('yaml_import.save')).toHaveProperty('disabled', false));
    fireEvent.click(screen.getByText('yaml_import.save'));
    await screen.findByText('yaml_import.saved');
    expect(post.mock.calls[2].slice(0, 2)).toMatchObject(['/api/config/import_yaml', { sections: ['output', 'areas'] }]);
  });

  it('does not save a configuration with errors, or one checked before it was edited', async () => {
    post.mockResolvedValueOnce({ data: report({ valid: false, sections: [section('output', { errors: ['output[0]: no'] })] }) });
    paste('output: [{}]');
    await screen.findByText('output[0]: no');
    expect(screen.getByText('yaml_import.save')).toHaveProperty('disabled', true);
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'output: []' } });
    expect(screen.queryByText('yaml_import.save')).toBeNull();
  });

  it('says why the whole text was refused', async () => {
    post.mockRejectedValueOnce({ response: { data: { detail: { code: 'board', theirs: 'Cover', own: '32x10' } } } });
    paste('output: []');
    await screen.findByText('yaml_import.refused_board');
  });
});
