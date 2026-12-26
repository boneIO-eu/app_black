import { beforeEach, describe, expect, it, vi } from 'vitest';
import { clearNotApplied, forgetNotApplied, inputRecorder, notApplied, notAppliedList, recorder, recordNotApplied, reloadSections } from './notApplied';

const net = vi.hoisted(() => ({ post: vi.fn() }));
vi.mock('@/api/axios', () => ({ default: { post: net.post } }));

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

it('reads an answer the controller did not write as no answer', () => {
  const proxy = { response: { status: 502, data: '<html>Bad Gateway</html>' }, message: 'Request failed with status code 502' };
  expect(notApplied(['output'], proxy)).toEqual([{ section: 'output', error: '' }]);
});

it('drops what the answer says was put right beside what was asked', () => {
  recordNotApplied(['remote_outputs'], [{ section: 'remote_outputs', error: 'old' }]);
  recorder(['remote_devices'])({ status: 'success', failed_sections: [], cleared_sections: ['remote_outputs'] });
  expect(notAppliedList()).toEqual([]);
});

it('drops it also when what was asked failed whole', async () => {
  recordNotApplied(['remote_outputs'], [{ section: 'remote_outputs', error: 'old' }]);
  net.post.mockRejectedValueOnce({ response: { status: 500, data: {
    detail: 'Reload: output: no pin', cleared_sections: ['remote_outputs'],
  } } });
  await reloadSections(['output']);
  expect(notAppliedList().map(({ section, error }) => ({ section, error }))).toEqual([{ section: 'output', error: 'no pin' }]);
});

describe('inputRecorder', () => {
  beforeEach(() => recordNotApplied(['event'], [{ section: 'event', error: 'old' }]));

  it('keeps what a save of the inputs found until the answer says it was put right', () => {
    expect(inputRecorder()({ applied: true, section: 'event' })).toEqual([]);
    expect(notAppliedList()).toHaveLength(1);
    expect(inputRecorder()({ applied: true, section: 'event', cleared_sections: ['input'] })).toEqual([]);
    expect(notAppliedList()).toEqual([]);
  });

  it('leaves the local inputs alone when it was a remote one', () => {
    const failed = [{ section: 'remote_inputs', error: 'no device' }];
    expect(inputRecorder()({ applied: false, section: 'remote_inputs', not_applied: failed })).toEqual(failed);
    expect(notAppliedList().map((i) => i.section)).toEqual(['event', 'remote_inputs']);
  });
});

it('keeps what another save is told while one notice is closed', () => {
  const record = recorder(['output']);
  clearNotApplied();
  record({ applied: false, not_applied: [{ section: 'output', error: 'no' }] });
  expect(notAppliedList()).toHaveLength(1);
});

it.each([
  ['an answer', () => Promise.resolve({ data: { status: 'partial', failed_sections: [{ section: 'output', error: 'whole' }] } })],
  ['an error', () => Promise.reject({ response: { status: 401, data: { detail: 'Not authenticated' } } })],
])('does not record %s to a request from before the session ended', async (_, answer) => {
  // As the interceptor does on a 401: the session is over before the request settles.
  net.post.mockImplementationOnce(() => { forgetNotApplied(); return answer(); });
  await reloadSections(['output']);
  expect(notAppliedList()).toEqual([]);
});
