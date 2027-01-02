// The app bar's reconnect line (#app-copy-offline-notice) in every state it passes through, in a browser
// and in the Android app: offline, back online with the server answering, back online with the server
// refusing, back online with the server silent, and the inline way back. In none of them does any script
// add a button or other content to the line: it only words its two texts and shows or hides it (no Retry
// in the line; the Android app's own screen has Retry). The template's markup has none either
// (tests/py/test_app_copy.py). The silent server's timing runs on this test's clock: the line says
// Server unavailable only when the second account check since the device came back has had no answer,
// 10 s + 2.5 s + 10 s after it came back, never sooner.
const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const js = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js');
const { createAppCopyClient } = require(path.join(js, 'app-copy.js'));
const { install: installCapabilities } = require(path.join(js, 'capability-ui.js'));
const { startReadOnly, watchOfflineLine } = require(path.join(js, 'inline', 'app-copy-offline-line.js'));

const WORDS = {
  'data-server-full': "Can't reach the server. Showing your library as last seen, changes are off until it answers",
  'data-server-short': 'Server unavailable',
  'data-offline-full': "You're offline. Showing your library as last seen, changes are off until you reconnect",
  'data-offline-short': 'Offline',
};

// The line as index.html renders it, made so any change other than hidden, data-reason and the two
// texts' textContent fails the test where it happens.
function createLine() {
  const attributes = { ...WORDS, 'data-reason': 'server' };
  const changes = [];
  const forbidden = name => () => { throw new Error(`the line was changed by ${name}`); };
  const text = (initial) => {
    let value = initial;
    const node = {};
    Object.defineProperty(node, 'textContent', { get: () => value, set: (words) => { value = String(words); } });
    for (const name of ['appendChild', 'append', 'prepend', 'insertBefore', 'replaceChildren', 'insertAdjacentHTML', 'insertAdjacentElement']) node[name] = forbidden(name);
    Object.defineProperty(node, 'innerHTML', { get: () => value, set: forbidden('innerHTML') });
    return node;
  };
  const texts = { full: text(WORDS['data-server-full']), short: text(WORDS['data-server-short']) };
  let hidden = true;
  const line = {
    texts,
    changes,
    get hidden() { return hidden; },
    set hidden(on) { hidden = Boolean(on); changes.push(`hidden=${hidden}`); },
    getAttribute: name => attributes[name] ?? null,
    setAttribute(name, value) {
      if (name !== 'data-reason') throw new Error(`the line was given the attribute ${name}`);
      attributes[name] = String(value);
    },
    querySelector: selector => ({
      '.app-bar-offline__full .offline-notice__text': texts.full,
      '.app-bar-offline__short .offline-notice__text': texts.short,
    })[selector] || null,
    reads: () => (hidden ? null : texts.short.textContent),
  };
  for (const name of ['appendChild', 'append', 'prepend', 'insertBefore', 'replaceChildren', 'insertAdjacentHTML', 'insertAdjacentElement', 'removeAttribute', 'remove']) line[name] = forbidden(name);
  Object.defineProperty(line, 'innerHTML', { get: () => '', set: forbidden('innerHTML') });
  return line;
}

// A clock that runs timers in order of their time, and a server that answers, refuses or stays silent.
// A silent server's request ends only when its caller aborts it, as a real fetch does.
function createWorld({ androidShell, onLine, server = 'answers' }) {
  let now = 1_000_000;
  let nextId = 1;
  const timers = new Map();
  const listeners = new Map();
  const line = createLine();
  const world = {
    line, server,
    get now() { return now; },
    setTimeout(callback, delay = 0) { const id = nextId++; timers.set(id, { at: now + delay, callback }); return id; },
    clearTimeout(id) { timers.delete(id); },
    fetch(_url, { signal } = {}) {
      if (!navigator.onLine) return Promise.reject(new TypeError('Failed to fetch'));
      if (world.server === 'refuses') return Promise.reject(new TypeError('Failed to fetch'));
      if (world.server === 'silent') {
        return new Promise((_resolve, reject) => signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError'))));
      }
      return Promise.resolve({ ok: true, status: 200, type: 'basic', json: async () => ({ account: 'acct-a' }) });
    },
    // Runs every timer due up to [ms] from now, letting each one's promises settle.
    async advance(ms) {
      const end = now + ms;
      for (;;) {
        await settle();
        const due = [...timers.entries()].filter(([, timer]) => timer.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
        if (!due) break;
        timers.delete(due[0]);
        now = due[1].at;
        due[1].callback();
      }
      now = end;
      await settle();
    },
    goOffline() { navigator.onLine = false; listeners.get('window:offline')(); },
    goOnline() { navigator.onLine = true; listeners.get('window:online')(); },
  };
  const navigator = { onLine, serviceWorker: { controller: null, register: async () => ({}), getRegistration: async () => undefined, ready: new Promise(() => {}) } };
  const document = {
    visibilityState: 'visible',
    querySelector: selector => (selector.startsWith('meta[name') ? { getAttribute: name => ({ content: 'cache', 'data-account': 'acct-a', 'data-unanswered': '1' })[name] ?? null } : null),
    getElementById: id => (id === 'app-copy-offline-notice' ? line : null),
    addEventListener: (name, listener) => listeners.set(`document:${name}`, listener),
  };
  world.document = document;
  world.client = createAppCopyClient({
    document,
    window: { isSecureContext: true, addEventListener: (name, listener) => listeners.set(`window:${name}`, listener) },
    navigator,
    location: { href: 'https://sandbox9.albumhaven.org/', reload() { throw new Error('the page reloaded'); } },
    fetch: (...args) => world.fetch(...args),
    setTimeout: (...args) => world.setTimeout(...args),
    clearTimeout: id => world.clearTimeout(id),
    capabilities: () => ({ setReadOnly() {}, isAndroidShell: () => androidShell }),
    MessageChannel,
    now: () => now,
  });
  return world;
}

const settle = () => new Promise(resolve => setImmediate(resolve));

for (const androidShell of [false, true]) {
  const host = androidShell ? 'the Android app' : 'a browser';

  test(`in ${host}, the reconnect line only words and shows itself in every state, and never gains a button`, async () => {
    const world = createWorld({ androidShell, onLine: false });
    await world.advance(0);
    assert.equal(world.line.reads(), 'Offline');

    // Back online, the server refuses: unavailable at once.
    world.server = 'refuses';
    world.goOnline();
    await world.advance(0);
    assert.equal(world.line.reads(), 'Server unavailable');

    // Offline again, then back online with the server answering: the line goes.
    world.goOffline();
    assert.equal(world.line.reads(), 'Offline');
    world.server = 'answers';
    world.goOnline();
    await world.advance(5_000);
    assert.equal(world.line.reads(), null);

    // The server unreachable to a connected page: the line comes back after its grace, then goes.
    world.client.setServerUnreachable(true);
    await world.advance(10_000);
    assert.equal(world.line.reads(), 'Server unavailable');
    world.client.setServerUnreachable(false);
    assert.equal(world.line.reads(), null);
    // Every change on the way was to hidden, data-reason or a text; createLine throws on anything else.
    assert.ok(world.line.changes.length > 0);
  });

  test(`in ${host}, back online with a silent server, the line says Server unavailable only at 22.5 s`, async () => {
    const world = createWorld({ androidShell, onLine: false, server: 'silent' });
    await world.advance(0);
    assert.equal(world.line.reads(), 'Offline');

    world.goOnline();
    const back = world.now;
    // The first check gives up at 10 s, the second goes out 2.5 s later and gives up 10 s after that.
    await world.advance(22_499);
    assert.equal(world.line.reads(), 'Offline', `still Offline at ${world.now - back} ms`);
    await world.advance(1);
    assert.equal(world.now - back, 22_500);
    assert.equal(world.line.reads(), 'Server unavailable');
    assert.ok(world.now - back >= 20_000 && world.now - back <= 25_000, 'about 20 s');
  });
}

test('the inline way back only hides the line, and adds nothing to it', async () => {
  const world = createWorld({ androidShell: true, onLine: true, server: 'silent' });
  world.line.hidden = false;
  world.server = 'answers';
  watchOfflineLine({
    document: world.document,
    fetch: (...args) => world.fetch(...args),
    setTimeout: (...args) => world.setTimeout(...args),
    clearTimeout: id => world.clearTimeout(id),
    appCopy: () => null,
  });
  await world.advance(2_000);
  assert.equal(world.line.hidden, true);
});

// The start every page shown from the copy makes by itself (inline in index.html), before app-copy.js runs, with
// the real owner of read-only (capability-ui.js) and one write control.
function startPage({ marker = 'cache', onLine = true, androidShell = false } = {}) {
  const line = createLine();
  const ready = [];
  const styles = new Set();
  let onClick;
  const document = {
    readyState: 'loading',
    visibilityState: 'visible',
    querySelector: selector => (selector.startsWith('meta[name') && marker
      ? { getAttribute: name => ({ content: marker, 'data-account': 'acct-a' })[name] ?? null } : null),
    getElementById: (id) => {
      if (id === 'capability-bootstrap') return { textContent: '{"allowed_actions":{},"read_only_selectors":["[data-write]"]}' };
      return id === 'app-copy-offline-notice' ? line : null;
    },
    addEventListener: (name, listener) => {
      if (name === 'DOMContentLoaded') ready.push(listener);
      if (name === 'click') onClick = listener;
    },
    createElement: () => { const style = { remove: () => styles.delete(style) }; return style; },
    head: { append: style => styles.add(style) },
  };
  const ui = { ...installCapabilities(document), isAndroidShell: () => androidShell };
  const navigator = { onLine, serviceWorker: { register: async () => ({}), getRegistration: async () => undefined, ready: new Promise(() => {}) } };
  let client = null;
  const guarded = startReadOnly({ document, navigator, capabilities: () => ui, appCopy: () => client });
  return {
    line,
    guarded,
    writes() {
      let refused = false;
      onClick({ target: { closest: () => ({}) }, preventDefault() { refused = true; }, stopImmediatePropagation() {} });
      assert.equal(styles.size > 0, refused, 'a refused write is hidden, a working one shown');
      return refused ? 'refused' : 'work';
    },
    // app-copy.js runs; the account check is not answered.
    runClient() {
      client = createAppCopyClient({
        document, navigator, window: { isSecureContext: true, addEventListener() {} }, location: { href: 'https://h.example/' },
        fetch: () => new Promise(() => {}), setTimeout: () => 0, clearTimeout() {}, capabilities: () => ui, MessageChannel,
      });
    },
    parsed: () => ready.forEach(listener => listener()),
  };
}

for (const androidShell of [false, true]) {
  for (const { onLine, words, full } of [
    { onLine: false, words: 'Offline', full: WORDS['data-offline-full'] },
    { onLine: true, words: 'Server unavailable', full: WORDS['data-server-full'] },
  ]) {
    test(`in ${androidShell ? 'the Android app' : 'a browser'}, a copy whose app-copy.js never ran refuses writes from its start and then says ${words}`, () => {
      const page = startPage({ androidShell, onLine });
      assert.equal(page.writes(), 'refused', 'before any other script');
      assert.equal(page.line.reads(), null, 'no line while the script can still take over');
      page.parsed();
      assert.equal(page.writes(), 'refused');
      assert.equal(page.line.reads(), words);
      assert.equal(page.line.texts.full.textContent, full);
    });
  }

  test(`in ${androidShell ? 'the Android app, writes work' : 'a browser, writes stay refused'} once app-copy.js took over and before the account answers, with no line`, () => {
    const page = startPage({ androidShell });
    page.runClient();
    page.parsed();
    assert.equal(page.writes(), androidShell ? 'work' : 'refused');
    assert.deepEqual(page.line.changes, []);
  });
}

test('a page from the server gets no start of its own', () => {
  for (const marker of ['network', null]) {
    const page = startPage({ marker, onLine: false });
    page.parsed();
    assert.equal(page.guarded, false);
    assert.equal(page.writes(), 'work');
    assert.deepEqual(page.line.changes, []);
  }
});
