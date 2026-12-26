/** What index.html shows by itself when the panel's bundle does not run. */
import { readFileSync } from 'node:fs';
import path from 'node:path';
// @ts-expect-error jsdom ships no types
import { JSDOM } from 'jsdom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const html = readFileSync(path.resolve(import.meta.dirname, '../index.html'), 'utf8')
  .replace(/<script type="module".*<\/script>/, '');

type DomWindow = Window & typeof globalThis;
const own = 'http://192.0.2.1:8090/assets/index-1.js';
let dom: { window: DomWindow };
function open(language: string, before: (window: DomWindow) => void) {
  dom = new JSDOM(html, {
    url: 'http://192.0.2.1:8090/',
    runScripts: 'dangerously',
    beforeParse(window: DomWindow) {
      Object.defineProperty(window.navigator, 'language', { value: language });
      window.setTimeout = setTimeout as unknown as typeof window.setTimeout;
      before(window);
    },
  });
  return dom.window.document;
}
const modern = (window: DomWindow) => {
  Object.defineProperty(window.HTMLScriptElement.prototype, 'noModule', { value: false, configurable: true });
};

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { vi.useRealTimers(); dom.window.close(); });

it('stays out of the way of a panel that opens', () => {
  const document = open('en-US', modern);
  expect(document.querySelector('[role=alert]')).toBeNull();
  document.getElementById('root')!.innerHTML = '<main>panel</main>';
  dom.window.dispatchEvent(new dom.window.ErrorEvent('error', { message: 'later', filename: own }));
  vi.advanceTimersByTime(60_000);
  expect(document.querySelector('[role=alert]')).toBeNull();
});

it('says that a script failed, as text and not as markup', () => {
  const document = open('en-US', modern);
  dom.window.dispatchEvent(new dom.window.ErrorEvent('error', { message: '<img src=x> is not a function', filename: own }));
  expect(document.querySelector('[role=alert]')).toBeNull();
  vi.advanceTimersByTime(3_000);
  const alert = document.querySelector('[role=alert]')!;
  expect(alert.textContent).toContain('<img src=x> is not a function');
  expect(alert.querySelector('img')).toBeNull();
  expect(alert.querySelector('button')!.textContent).toBe('Reload');
});

it('says that a script did not load, in Polish', () => {
  const document = open('pl-PL', modern);
  const script = document.createElement('script');
  script.setAttribute('src', own);
  document.body.appendChild(script);
  script.dispatchEvent(new dom.window.Event('error'));
  vi.advanceTimersByTime(3_000);
  expect(document.querySelector('[role=alert]')!.textContent).toContain('Skrypt panelu się nie wczytał.');
});

it('says so when nothing happens for long, and when the browser is too old', () => {
  const document = open('en-US', modern);
  vi.advanceTimersByTime(30_000);
  expect(document.querySelector('[role=alert] h1')!.textContent).toBe('The panel is still loading');
  // What stops it after that is said in its place.
  dom.window.dispatchEvent(new dom.window.ErrorEvent('error', { message: 'x is not defined', filename: own }));
  vi.advanceTimersByTime(3_000);
  expect(document.querySelectorAll('[role=alert]')).toHaveLength(1);
  expect(document.querySelector('[role=alert]')!.textContent).toContain('x is not defined');
  dom.window.close();
  const old = open('en-US', (window) => {
    delete (window.HTMLScriptElement.prototype as { noModule?: boolean }).noModule;
  });
  expect(old.querySelector('[role=alert]')!.textContent).toContain('too old');
});

it('leaves errors of browser extensions alone', () => {
  const document = open('en-US', modern);
  const extension = document.createElement('script');
  extension.setAttribute('src', 'chrome-extension://abc/inject.js');
  document.body.appendChild(extension);
  extension.dispatchEvent(new dom.window.Event('error'));
  for (const filename of ['chrome-extension://abc/x.js', '', undefined]) {
    dom.window.dispatchEvent(new dom.window.ErrorEvent('error', { message: 'Script error.', filename }));
  }
  vi.advanceTimersByTime(10_000);
  expect(document.querySelector('[role=alert]')).toBeNull();
});
