/** A CAN device's output is commanded on that device, whatever underscores the ids hold. */
import { describe, expect, it } from 'vitest';
import { remoteTarget } from './remoteTarget';

describe('remoteTarget', () => {
  it('splits at the slash, not at an underscore of either id', () => {
    expect(remoteTarget('remote_black_22fda742/OUT_18')).toEqual(['black_22fda742', 'OUT_18']);
    expect(remoteTarget('remote_black_22fda742/Cover01')).toEqual(['black_22fda742', 'Cover01']);
    expect(remoteTarget('remote_slave/buzzer')).toEqual(['slave', 'buzzer']);
  });
});
