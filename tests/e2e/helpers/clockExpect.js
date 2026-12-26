import { expect as playwrightExpect } from '@playwright/test';
import { askAfterClock, clockIsRunning, FrameWaitTimeout, startLooks, waitAtEachFrame } from './clockScope.js';

// Playwright's expect, which looks once per frame while a clock runs (clockScope.js). The looks end the wait; then
// Playwright's own assertion is asked at once for its verdict, which is awaited after the clock's end. A verdict that
// disagrees fails the case, so no condition is weakened here. The looks are plain reads where there is one, because a
// failed Playwright assertion describes the whole page, which on a large library costs more than the wait it ends.
const DEFAULT_TIMEOUT_MS = 5000;
// A poll reads through a function, not a locator, so it names no page whose frames could pace it.
const POLL_INTERVAL_MS = 16;

const text = (value) => String(value).replace(/\s+/gu, ' ').trim();
const matches = (expected, actual, holds) => (expected instanceof RegExp ? expected.test(actual) : holds(actual, text(expected)));

// One element's state; a missing element has none, and only Playwright decides what that means.
// parity-check: allow-read-only-measurement-evaluate -- dynamic function: the look given by each entry of LOOKS below; every one only reads the element
const readElement = async (locator, read, arg) => (await locator.evaluateAll(read, arg))[0];

const LOOKS = {
  toBeVisible: (locator) => locator.isVisible(),
  toBeHidden: async (locator) => !await locator.isVisible(),
  toHaveCount: async (locator, [count]) => await locator.count() === count,
  toBeInViewport: (locator) => readElement(locator, (elements) => Promise.all(elements.map((element) => new Promise((resolve) => {
    const observer = new IntersectionObserver(([entry]) => {
      observer.disconnect();
      resolve(entry.intersectionRatio > 0);
    });
    observer.observe(element);
  })))),
  toBeEnabled: (locator) => readElement(locator, (elements) => elements.map((element) => !element.matches(':disabled'))),
  toBeDisabled: (locator) => readElement(locator, (elements) => elements.map((element) => element.matches(':disabled'))),
  toBeFocused: (locator) => readElement(locator, (elements) => elements.map((element) => element.getRootNode().activeElement === element)),
  toHaveAttribute: async (locator, [attribute, value]) => {
    const actual = await readElement(locator, (elements, name) => elements.map((element) => element.getAttribute(name)), attribute);
    if (actual === undefined || actual === null) return false;
    return value === undefined || (value instanceof RegExp ? value.test(actual) : actual === value);
  },
  toHaveValue: async (locator, [value]) => {
    const actual = await readElement(locator, (elements) => elements.map((element) => element.value));
    return actual !== undefined && (value instanceof RegExp ? value.test(actual) : actual === value);
  },
  toHaveText: async (locator, [value]) => {
    const actual = await readElement(locator, (elements) => elements.map((element) => element.textContent));
    return actual !== undefined && matches(value, text(actual), (shown, expected) => shown === expected);
  },
  toContainText: async (locator, [value]) => {
    const actual = await readElement(locator, (elements) => elements.map((element) => element.textContent));
    return actual !== undefined && matches(value, text(actual), (shown, expected) => shown.includes(expected));
  },
};

// What a missing element settles: Playwright asks every other negated assertion of an element that is there.
const NEGATED = new Set(['toBeVisible', 'toBeHidden', 'toHaveCount']);

const isOptions = (value) => Object.prototype.toString.call(value) === '[object Object]';
const isLocator = (value) => typeof value?.evaluateAll === 'function' && typeof value?.page === 'function';

// The plain read of an assertion, or null when only Playwright can judge it: another kind, a list, an option.
function plainLook(locator, name, values, options, expected) {
  const known = Object.hasOwn(LOOKS, name) && (expected || NEGATED.has(name));
  if (!known || values.some(Array.isArray) || Object.keys(options).some((key) => key !== 'timeout')) return null;
  return async () => await LOOKS[name](locator, values) === expected;
}

// A verdict that fails right after its look held is a page that changed again, not a slow one, and says so first.
function sayBothTimes(error, startedAt, heldAt) {
  const since = (time) => Math.round(time - startedAt);
  const said = `The look held at ${since(heldAt)} ms, Playwright's verdict failed at ${since(performance.now())} ms: the page changed again in between.\n`;
  const { message, stack } = error;
  error.message = `${said}${message}`;
  error.stack = String(stack).replace(message, () => error.message);
  throw error;
}

// When the look never holds, Playwright asks a last time and words the failure, or passes what the look misread.
function framed(locator, name, assertion, expected) {
  return async (...args) => {
    const options = args.length && isOptions(args.at(-1)) ? args.at(-1) : {};
    const values = args.length && isOptions(args.at(-1)) ? args.slice(0, -1) : args;
    // Playwright's first look is never cut short, so 1 ms is exactly one look, however busy the page is.
    const once = { ...options, timeout: 1 };
    const verdict = () => assertion(...values, once);
    const plain = plainLook(locator, name, values, options, expected);
    const asked = expected ? playwrightExpect(locator) : playwrightExpect(locator).not;
    const startedAt = performance.now();
    const look = plain || (() => asked[name](...values, once).then(() => true, () => false));
    try {
      await waitAtEachFrame(locator.page(), look, {
        timeout: options.timeout ?? DEFAULT_TIMEOUT_MS, message: `${expected ? '' : 'not '}${name} of ${locator}`,
      });
    } catch (error) {
      if (!(error instanceof FrameWaitTimeout)) throw error;
      await verdict();
      return;
    }
    const heldAt = performance.now();
    if (plain) askAfterClock(verdict().catch((error) => sayBothTimes(error, startedAt, heldAt)));
  };
}

function watchedAssertions(assertions, locator, expected = true) {
  return new Proxy(assertions, {
    get(target, name) {
      const assertion = Reflect.get(target, name);
      if (name === 'not') return watchedAssertions(assertion, locator, !expected);
      return typeof assertion === 'function' && clockIsRunning() ? framed(locator, name, assertion, expected) : assertion;
    },
  });
}

function watched(ask) {
  return (actual, ...message) => {
    const assertions = ask(actual, ...message);
    if (isLocator(actual)) return watchedAssertions(assertions, actual);
    // toPass repeats whole steps, so it can neither be asked per frame nor say how late it ended.
    if (typeof actual !== 'function' || !clockIsRunning()) return assertions;
    return new Proxy(assertions, {
      get(target, name) {
        if (name === 'toPass') throw new Error('No toPass while a clock runs: wait for one condition.');
        return Reflect.get(target, name);
      },
    });
  };
}

// expect.poll inside a clock: Playwright asks every POLL_INTERVAL_MS, and the wait records its looks as the others do.
// Playwright empties the list of intervals it is given, so every poll gets its own.
function poll(look, options = {}) {
  if (!clockIsRunning()) return playwrightExpect.poll(look, options);
  const looks = startLooks(null, options.message || (typeof options === 'string' ? options : 'expect.poll'));
  let asked = false;
  const recorded = () => {
    if (asked) looks.missed();
    asked = true;
    looks.began();
    return look();
  };
  const settings = typeof options === 'string' ? { message: options } : options;
  const recordEnd = (assertions) => new Proxy(assertions, {
    get(target, name) {
      const assertion = Reflect.get(target, name);
      if (name === 'not') return recordEnd(assertion);
      return async (...args) => {
        await assertion(...args);
        looks.held();
      };
    },
  });
  return recordEnd(playwrightExpect.poll(recorded, { ...settings, intervals: [POLL_INTERVAL_MS] }));
}

export const expect = new Proxy(watched(playwrightExpect), {
  get(target, name) {
    if (name === 'poll') return poll;
    if (name === 'soft') return watched(playwrightExpect.soft);
    return Reflect.get(playwrightExpect, name);
  },
});
