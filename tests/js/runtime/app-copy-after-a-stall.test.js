// After a server stall the app bar's line (#app-copy-offline-notice) goes away by itself, with nobody
// touching the page (owner report 2026-12-29: "app shows offline mode often" while the server's
// computer was overloaded). Runs the real app-copy.js and the runtime's real reachability probe
// together on this test's clock, against a server whose answers take as long as each case says.
const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const { loadPendingProjectionFetch } = require('../helpers/pending-projection-fetch.js');
const { createAppCopyClient } = require(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'app-copy.js'));

const ACCOUNT_URL = '/app-copy/account';
const NEVER = Infinity;
const settle = () => new Promise(resolve => setImmediate(resolve));

// [delayMs](url, now): how long the server takes to answer a request sent now; NEVER while it stalls.
function createWorld({ androidShell, delayMs, account = 'acct-a', unanswered = false, failsAccountAt = 0 }) {
  let now = 0;
  let nextId = 1;
  const timers = new Map();
  // The page's inline script has shown an unanswered copy's line before app-copy.js runs.
  const line = { hidden: !unanswered, getAttribute: () => null, setAttribute() {}, querySelector: () => null };
  const answeredAt = [];
  const sent = [];
  const world = {
    line, answeredAt, sent, reloads: 0,
    get now() { return now; },
    // Runs the timers due up to [at] in order; [until] ends it sooner.
    async runTo(at, until = () => false) {
      for (;;) {
        await settle();
        if (until()) return;
        const due = [...timers.entries()].filter(([, timer]) => timer.at <= at).sort((a, b) => a[1].at - b[1].at)[0];
        if (!due) break;
        timers.delete(due[0]);
        now = due[1].at;
        due[1].callback();
      }
      now = at;
    },
  };
  const setTimer = (callback, delay = 0) => { const id = nextId++; timers.set(id, { at: now + delay, callback }); return id; };
  const clearTimer = id => { timers.delete(id); };
  // A request without an answer ends only when its caller aborts it, as a real fetch does.
  const fetch = (url, { signal } = {}) => new Promise((resolve, reject) => {
    sent.push({ url, at: now });
    if (failsAccountAt && url === ACCOUNT_URL) {
      setTimer(() => resolve({ ok: false, status: 504, headers: { get: () => null } }), failsAccountAt);
      return;
    }
    const delay = delayMs(url, now);
    const answer = delay === NEVER ? 0 : setTimer(() => {
      answeredAt.push({ url, at: now });
      resolve({ ok: true, status: 200, headers: { get: () => null }, json: async () => ({ account }) });
    }, delay);
    signal?.addEventListener('abort', () => { clearTimer(answer); reject(new DOMException('aborted', 'AbortError')); });
  });
  const navigator = { onLine: true, serviceWorker: { controller: null, register: async () => ({}), getRegistration: async () => undefined, ready: new Promise(() => {}) } };
  const document = {
    visibilityState: 'visible',
    querySelector: selector => (selector.startsWith('meta[name') ? { getAttribute: name => ({ content: 'cache', 'data-account': 'acct-a', ...(unanswered ? { 'data-unanswered': '1' } : {}) })[name] ?? null } : null),
    getElementById: id => (id === 'app-copy-offline-notice' ? line : null),
    addEventListener() {},
  };
  const window = { isSecureContext: true, addEventListener() {} };
  window.AlbumHavenAppCopy = createAppCopyClient({
    document, window, navigator, fetch,
    location: { href: 'https://sandbox9.albumhaven.org/', reload() { world.reloads += 1; } },
    setTimeout: setTimer, clearTimeout: clearTimer,
    capabilities: () => ({ setReadOnly() {}, isAndroidShell: () => androidShell }),
    MessageChannel, now: () => now,
  });
  world.runtime = loadPendingProjectionFetch(vm.createContext({
    window, document, navigator, fetch, setTimeout: setTimer, clearTimeout: clearTimer, AbortController, console,
  }));
  return world;
}

for (const androidShell of [true, false]) {
  const host = androidShell ? 'the Android app' : 'a browser';

  // The stall ends at any point of a check's 10 s and the 2.5 s between checks.
  for (let endsAt = 60_000; endsAt < 72_500; endsAt += 1_250) {
    test(`in ${host}, after a stall of ${endsAt / 1000} s the line goes within a second of the first answered check`, async () => {
      const world = createWorld({ androidShell, delayMs: (_url, now) => (now < endsAt ? NEVER : 100) });
      // The runtime finds the server unreachable on its own, a little after the page's account check.
      await world.runTo(16_000);
      world.runtime.noteServerUnreachable();
      await world.runTo(endsAt);
      assert.equal(world.line.hidden, false, 'the line shows during the stall');

      await world.runTo(endsAt + 60_000, () => world.answeredAt.length > 0);
      const firstAnswer = world.now;
      assert.ok(firstAnswer - endsAt <= 12_600, `first answered check ${firstAnswer - endsAt} ms after the stall`);
      await world.runTo(firstAnswer + 60_000, () => world.line.hidden);
      assert.equal(world.line.hidden, true, 'the line goes by itself');
      assert.ok(world.now - firstAnswer <= 1_000, `the line stayed ${world.now - firstAnswer} ms after the first answered check`);
    });
  }

  // The page itself starts with the line (its copy was shown after no answer); the runtime never found
  // the server unreachable.
  test(`in ${host}, a line the page starts with goes with the first request the runtime gets answered`, async () => {
    const world = createWorld({ androidShell, unanswered: true, delayMs: (_url, now) => (now < 1_000 ? NEVER : 100) });
    await world.runTo(1_100);
    assert.equal(world.line.hidden, false);
    world.runtime.noteServerReachable();
    assert.equal(world.line.hidden, true);
    await world.runTo(1_300);
    assert.equal(world.answeredAt.filter(({ url }) => url === ACCOUNT_URL).length, 1, 'the account is asked again at once');
  });

  test(`in ${host}, a line the page starts with goes with /health, however long the account check takes`, async () => {
    const world = createWorld({ androidShell, unanswered: true, delayMs: url => (url === ACCOUNT_URL ? NEVER : 100) });
    await world.runTo(200);
    assert.equal(world.line.hidden, true);
    let shown = false;
    await world.runTo(120_000, () => { shown ||= !world.line.hidden; return shown; });
    assert.equal(shown, false, `the line came back at ${world.now} ms`);
  });

  // The runtime found the server unreachable at 5 s and its check of 7.5 s hangs on past the stall.
  test(`in ${host}, the line never comes up after the server has answered`, async () => {
    const world = createWorld({ androidShell, delayMs: (url, now) => (now < 11_000 || url === ACCOUNT_URL ? NEVER : 100) });
    await world.runTo(5_000);
    world.runtime.noteServerUnreachable();
    await world.runTo(60_000, () => world.answeredAt.length > 0);
    assert.ok(world.now < 15_000, `answered at ${world.now} ms, before the line is due`);
    assert.equal(world.runtime.isServerUnreachable(), false, 'the runtime knows it too');
    let shown = false;
    await world.runTo(120_000, () => { shown ||= !world.line.hidden; return shown; });
    assert.equal(shown, false, `the line came up at ${world.now} ms`);
  });

  test(`in ${host}, an account check that fails late still leaves /health time to answer`, async () => {
    const world = createWorld({ androidShell, failsAccountAt: 9_900, delayMs: () => 200 });
    let shown = false;
    await world.runTo(30_000, () => { shown ||= !world.line.hidden; return shown; });
    assert.equal(shown, false, `the line came up at ${world.now} ms`);
  });

  test(`in ${host}, after a stall another account's answer still loads the page again`, async () => {
    const world = createWorld({ androidShell, account: 'acct-b', delayMs: (_url, now) => (now < 61_250 ? NEVER : 100) });
    await world.runTo(16_000);
    world.runtime.noteServerUnreachable();
    await world.runTo(61_250);
    assert.equal(world.reloads, 0);
    await world.runTo(80_000, () => world.reloads > 0);
    assert.equal(world.reloads, 1);
  });

  test(`in ${host}, a slow account check never shows the line while the server's health check answers`, async () => {
    const world = createWorld({ androidShell, delayMs: url => (url === ACCOUNT_URL ? 77_000 : 100) });
    let shown = false;
    await world.runTo(180_000, () => { shown ||= !world.line.hidden; return shown; });
    assert.equal(shown, false, `the line showed at ${world.now} ms`);
  });

  // Nothing but the slow account check changes: a signed-out or other account still leaves the copy.
  for (const account of [null, 'acct-b']) {
    test(`in ${host}, an account check answering ${account || 'signed out'} loads the page again`, async () => {
      const world = createWorld({ androidShell, account, delayMs: () => 100 });
      await world.runTo(1_000);
      assert.equal(world.reloads, 1);
    });
  }

  test(`in ${host}, an answer after the stall asks for the account once, not once per check`, async () => {
    const world = createWorld({ androidShell, delayMs: (_url, now) => (now < 61_250 ? NEVER : 100) });
    await world.runTo(16_000);
    world.runtime.noteServerUnreachable();
    await world.runTo(61_250);
    const before = world.sent.length;
    await world.runTo(180_000);
    const after = world.sent.slice(before);
    assert.ok(after.filter(({ url }) => url === ACCOUNT_URL).length <= 2);
    assert.ok(after.length <= 4, `${after.length} checks after the stall`);
  });
}
