/** Pairing with another controller: which codes are sent, and that every answer has its words. */
import { describe, expect, it, vi } from 'vitest';
import en from '@/locales/en/common.json';
import pl from '@/locales/pl/common.json';
import { LINK_STATES, PAIR_ERRORS, codeProblem, readPairFailure } from './controllers';

vi.mock('@/api/axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));

describe('codeProblem', () => {
  it('takes a code however it was pasted', () => {
    for (const code of ['BB-04106-1050r-3gg28a', '  bb 04106 1050R 3GG28A\n', 'bb041061050r3gg28a']) {
      expect(codeProblem(code)).toBeNull();
    }
  });

  it('knows a code for Home Assistant from what is no code', () => {
    expect(codeProblem('ha-04106-1050r-3gg28a')).toBe('ha_code');
    for (const code of ['', '04106-1050r-3gg28a', 'BB-04106']) expect(codeProblem(code)).toBe('not_a_controller_code');
  });
});

describe('the words', () => {
  it.each([['en', en], ['pl', pl]] as const)('are there for every refusal and every link state (%s)', (_, locale) => {
    const errors = locale.pair_controller.errors as Record<string, string>;
    const links = locale.controller_link as Record<string, string>;
    const errorTexts = [...PAIR_ERRORS, 'ha_code', 'no_answer'].map((code) => errors[code]);
    const linkTexts = LINK_STATES.map((state) => links[state]);
    for (const texts of [errorTexts, linkTexts]) {
      expect(texts.every(Boolean)).toBe(true);
      expect(new Set(texts).size).toBe(texts.length);
      expect(texts.join()).not.toMatch(/!|płyt/);
    }
    // Chosen by a key at run time, so the translation check does not see them.
    expect(locale.remote_devices.list_stored && locale.remote_devices.list_empty).toBeTruthy();
  });
});

describe('readPairFailure', () => {
  it('reads what the controller answers beside the reason', () => {
    const data = { code: 'other_address', detail: 'English', key_kept: true, host: 'a.lan', port: 443 };
    expect(readPairFailure({ response: { status: 409, data } })).toMatchObject({ code: 'other_address', keyKept: true, host: 'a.lan', port: 443 });
  });

  it('tells no answer from a refusal, and survives a page in place of JSON', () => {
    expect(readPairFailure(new Error('timeout')).code).toBe('no_answer');
    expect(readPairFailure({ message: 'Bad gateway', response: { status: 502, data: '<html>' } })).toMatchObject({ code: '', detail: 'Bad gateway' });
  });
});
