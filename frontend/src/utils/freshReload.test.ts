// @vitest-environment jsdom
import { beforeEach, expect, it, vi } from 'vitest';
import { showFailureOf } from './freshReload';

const unregister = vi.fn(async () => true);
const getRegistration = vi.fn(async () => ({ scope: 'http://192.0.2.1/', unregister }));
Object.defineProperty(navigator, 'serviceWorker', { value: { getRegistration } });
// jsdom cannot reload, and says so on the console.
vi.spyOn(console, 'error').mockImplementation(() => {});

beforeEach(() => {
  sessionStorage.clear();
  unregister.mockClear();
});

const failed = { response: { status: 503, headers: { 'x-boneio-failure': 'crash-1' } } };

it('leaves a stored panel for what the controller serves, once', async () => {
  showFailureOf(failed);
  await vi.waitFor(() => expect(unregister).toHaveBeenCalledTimes(1));
  showFailureOf(failed);
  await Promise.resolve();
  expect(getRegistration).toHaveBeenCalledTimes(1);
});

it('keeps the panel while the controller only does not answer', () => {
  getRegistration.mockClear();
  showFailureOf(new Error('Network Error'));
  showFailureOf({ response: { status: 502, headers: {} } });
  showFailureOf(undefined);
  expect(getRegistration).not.toHaveBeenCalled();
});
