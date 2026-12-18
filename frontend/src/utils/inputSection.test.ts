import { describe, expect, it } from 'vitest';
import { inputSettingsSection } from './inputSection';

describe('inputSettingsSection', () => {
  it('opens a threshold in its own section, not in remote inputs', () => {
    expect(inputSettingsSection({ pin: 'threshold:temp_salon', remote: true })).toBe('threshold');
  });
  it('keeps remote and local inputs where they were', () => {
    expect(inputSettingsSection({ pin: 'IN_01', remote: true })).toBe('remote_inputs');
    expect(inputSettingsSection({ pin: 'P8_30', remote: false })).toBe('local_inputs');
    expect(inputSettingsSection({ pin: 'P8_30' })).toBe('local_inputs');
  });
});
