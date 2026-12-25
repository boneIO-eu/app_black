import { beforeEach, describe, expect, it } from 'vitest';
import { clearNotApplied, notApplied, notAppliedList, recordNotApplied } from './notApplied';

const refused = (detail: string) => ({ response: { status: 500, data: { detail } } });

beforeEach(() => clearNotApplied());

describe('notApplied', () => {
  it('reads a partial reload and a save that was not applied', () => {
    const failed = [{ section: 'output', error: "output 'a': no expander" }];
    expect(notApplied(['output'], { status: 'partial', failed_sections: failed })).toEqual(failed);
    expect(notApplied(['output'], { applied: false, not_applied: failed })).toEqual(failed);
  });

  it('finds nothing in a success, or in a save that waits for a restart', () => {
    expect(notApplied(['output'], {})).toEqual([]);
    expect(notApplied(['output'], { status: 'success', failed_sections: [] })).toEqual([]);
    expect(notApplied(['can'], { applied: false, restart_required: true, not_applied: [{ section: 'can', error: 'x' }] })).toEqual([]);
  });

  it('splits the reason of a 500 at sections only', () => {
    expect(notApplied(['template'], refused("Reload: template: thermostat 't': gone; see: log; irrigation: no zone"))).toEqual([
      { section: 'template', error: "thermostat 't': gone; see: log" },
      { section: 'irrigation', error: 'no zone' },
    ]);
  });

  it('puts a reason that names no section on the ones asked for', () => {
    expect(notApplied(['output'], refused('Error reloading config: boom'))).toEqual([{ section: 'output', error: 'boom' }]);
    expect(notApplied(['output'], new Error('timeout of 30000ms exceeded'))).toEqual([{ section: 'output', error: '' }]);
  });
});

describe('recordNotApplied', () => {
  it('keeps a reason until its section is saved well', () => {
    recordNotApplied(['template'], [{ section: 'irrigation', error: 'no zone' }]);
    recordNotApplied(['event'], [{ section: 'input', error: 'no pin' }]);
    recordNotApplied(['output'], []);
    expect(notAppliedList().map((e) => e.section)).toEqual(['irrigation', 'input']);
    recordNotApplied(['binary_sensor'], []);
    recordNotApplied(['template'], []);
    expect(notAppliedList()).toEqual([]);
  });
});

it('replaces what another save said of a section it names again', () => {
  recordNotApplied(['remote_outputs'], [{ section: 'remote_outputs', error: 'old' }]);
  recordNotApplied(['remote_devices'], [{ section: 'remote_outputs', error: 'new' }]);
  expect(notAppliedList().map((e) => e.error)).toEqual(['new']);
});
