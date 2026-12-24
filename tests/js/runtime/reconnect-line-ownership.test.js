// The Offline line's words through a reconnect, with the runtime's health probe and the device copy's
// client wired together as on the page: only a check made since the device came back online words the
// line as the server unavailable (app-copy.js owns the words and the count of reconnects).
const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const { loadPendingProjectionFetch } = require('../helpers/pending-projection-fetch');
const { createAppCopyClient } = require(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'app-copy.js'));

function createNotice() {
  const attributes = {
    'data-server-short': 'Server unavailable', 'data-offline-short': 'Offline',
    'data-server-full': "Can't reach the server", 'data-offline-full': "You're offline", 'data-reason': 'server',
  };
  const texts = { full: { textContent: '' }, short: { textContent: '' } };
  return {
    hidden: true,
    texts,
    getAttribute: name => attributes[name] ?? null,
    setAttribute: (name, value) => { attributes[name] = String(value); },
    querySelector: selector => ({
      '.app-bar-offline__full .offline-notice__text': texts.full,
      '.app-bar-offline__short .offline-notice__text': texts.short,
    })[selector] || null,
  };
}

function page() {
  const listeners = new Map();
  const timers = [];
  const healthChecks = [];
  const notice = createNotice();
  const navigator = {
    onLine: true,
    // A worker that never finishes starting: nothing here is saved or asked of it.
    serviceWorker: { controller: null, register: async () => ({}), ready: new Promise(() => {}), getRegistration: async () => undefined },
  };
  const window = {
    isSecureContext: true,
    addEventListener: (name, listener) => listeners.set(name, [...(listeners.get(name) || []), listener]),
  };
  const fire = name => (listeners.get(name) || []).forEach(listener => listener());
  const context = {
    window,
    navigator,
    setTimeout: (callback, delay) => { timers.push({ callback, delay }); return timers.length; },
    clearTimeout() {},
    AbortController,
    fetch: (url) => {
      if (url !== '/health') throw new Error(`unexpected request ${url}`);
      let settle;
      const answer = new Promise((resolve, reject) => { settle = { resolve, reject }; });
      healthChecks.push(settle);
      return answer;
    },
  };
  vm.createContext(context);
  loadPendingProjectionFetch(context);
  const marker = { getAttribute: name => ({ content: 'cache', 'data-account': 'acct-a', 'data-unanswered': '1' })[name] };
  window.AlbumHavenAppCopy = createAppCopyClient({
    document: {
      querySelector: selector => (selector === 'meta[name="album-haven-app-copy"]' ? marker : null),
      getElementById: id => (id === 'app-copy-offline-notice' ? notice : null),
      addEventListener() {},
    },
    window,
    navigator,
    location: { href: 'https://sandbox9.albumhaven.org/albums' },
    // The account check is never answered here: only the runtime's probe decides.
    fetch: () => new Promise(() => {}),
    setTimeout: (callback, delay) => { timers.push({ callback, delay }); return timers.length; },
    clearTimeout() {},
    capabilities: () => ({ setReadOnly() {}, isAndroidShell: () => false }),
    MessageChannel,
  });
  return { context, navigator, notice, timers, healthChecks, fire };
}

const settle = () => new Promise(resolve => setTimeout(resolve, 5));

test('a health check sent before the device went offline and back never words the line, and a new check goes out at once', async () => {
  const { context, navigator, notice, timers, healthChecks, fire } = page();
  assert.equal(notice.hidden, false, 'a copy shown after no answer shows its line');

  // The runtime finds the server unreachable and probes it; that check is held.
  context.noteServerUnreachable();
  timers.filter(({ delay }) => delay === 2500).at(-1).callback();
  await settle();
  assert.equal(healthChecks.length, 1);

  navigator.onLine = false;
  fire('offline');
  assert.equal(notice.texts.short.textContent, 'Offline');

  navigator.onLine = true;
  fire('online');
  const probeTimers = timers.filter(({ delay }) => delay === 2500).length;

  // The network change ends the held check without an answer.
  healthChecks[0].reject(new TypeError('Failed to fetch'));
  await settle();
  assert.equal(notice.texts.short.textContent, 'Offline', 'nothing has asked the server since the device came back');
  assert.equal(healthChecks.length, 2, 'a check made since then goes out at once');
  assert.equal(timers.filter(({ delay }) => delay === 2500).length, probeTimers, 'not after the interval');

  // That check fails to connect: now the line says so.
  healthChecks[1].reject(new TypeError('Failed to fetch'));
  await settle();
  assert.equal(notice.texts.short.textContent, 'Server unavailable');
});
