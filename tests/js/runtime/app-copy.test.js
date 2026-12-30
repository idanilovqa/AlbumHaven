// The page side of the Android app's copy: registration only inside a shell that offers it, saving the
// view when the app leaves the screen, server confirmation, the offline read-only state and deletion.
const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const { createAppCopyClient } = require(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'app-copy.js'));

// The app bar's notice as index.html renders it: worded for the server unavailable, with both
// wordings as data attributes for app-copy.js to choose from.
const NOTICE_WORDS = {
  'data-server-full': "Can't reach the server. Showing your library as last seen, changes are off until it answers",
  'data-server-short': 'Server unavailable',
  'data-offline-full': "You're offline. Showing your library as last seen, changes are off until you reconnect",
  'data-offline-short': 'Offline',
};
function createNotice() {
  const attributes = { ...NOTICE_WORDS, 'data-reason': 'server' };
  const texts = { full: { textContent: NOTICE_WORDS['data-server-full'] }, short: { textContent: NOTICE_WORDS['data-server-short'] } };
  // Every reason the line was worded with while shown, in order.
  const shownReasons = [];
  return {
    hidden: true,
    texts,
    shownReasons,
    getAttribute: name => attributes[name] ?? null,
    setAttribute(name, value) {
      attributes[name] = String(value);
      if (name === 'data-reason' && !this.hidden) shownReasons.push(String(value));
    },
    querySelector: selector => ({
      '.app-bar-offline__full .offline-notice__text': texts.full,
      '.app-bar-offline__short .offline-notice__text': texts.short,
    })[selector] || null,
  };
}

function setup({
  marker = null, account = 'acct-a', answer = async () => ({ ok: true, status: 200, type: 'basic', json: async () => ({ account }) }),
  androidShell = true, secure = true, workers = true, controlled = false, onLine = true, viewMissing = false, unanswered = false,
} = {}) {
  const listeners = new Map();
  const notice = createNotice();
  const timers = [];
  const posted = [];
  const reported = [];
  const registration = {
    active: {
      postMessage(message, [port]) {
        posted.push(message);
        port.postMessage({ stored: message.type === 'save' });
        port.close();
      },
      scriptURL: 'https://sandbox9.albumhaven.org/app-copy-worker.js',
    },
    unregistered: false,
    async unregister() { this.unregistered = true; return true; },
  };
  const env = {
    readOnlyCalls: [],
    registered: [],
    reloads: 0,
    probes: 0,
    clock: 5_000_000,
  };
  const location = { href: 'https://sandbox9.albumhaven.org/?artist=Broadcast', reload: () => { env.reloads += 1; } };
  const document = {
    visibilityState: 'visible',
    querySelector: selector => (selector === 'meta[name="album-haven-app-copy"]' && marker
      ? { getAttribute: name => ({ content: marker, 'data-account': 'acct-a', ...(viewMissing ? { 'data-view-missing': '1' } : {}), ...(unanswered ? { 'data-unanswered': '1' } : {}) })[name] } : null),
    getElementById: id => (id === 'app-copy-offline-notice' ? notice : null),
    addEventListener: (name, listener) => listeners.set(`document:${name}`, listener),
  };
  const navigator = workers ? {
      onLine,
      serviceWorker: {
        controller: controlled ? {} : null,
        async register(url, options) { env.registered.push({ url, options }); return registration; },
        async getRegistration() { return env.registered.length || env.hadRegistration ? registration : undefined; },
        // Settles once a worker runs, which in these tests is as soon as one is registered.
        get ready() { return env.registered.length ? Promise.resolve(registration) : new Promise(() => {}); },
      },
    } : {};
  const client = createAppCopyClient({
    document,
    window: { isSecureContext: secure, addEventListener: (name, listener) => listeners.set(`window:${name}`, listener) },
    navigator,
    location,
    fetch: async (url, options) => { env.probes += 1; env.lastProbe = { url, options }; return answer(url); },
    setTimeout: (callback, delay) => { timers.push({ callback, delay }); return timers.length; },
    clearTimeout() {},
    capabilities: () => ({ setReadOnly: on => env.readOnlyCalls.push(on), isAndroidShell: () => androidShell }),
    MessageChannel,
    now: () => env.clock,
  });
  const shell = { report: async stored => { reported.push(stored); } };
  const settle = () => new Promise(resolve => setTimeout(resolve, 5));
  const hide = () => { document.visibilityState = 'hidden'; listeners.get('document:visibilitychange')(); };
  return { client, env, listeners, notice, navigator, timers, posted, reported, registration, shell, document, location, settle, hide };
}

test('a page loaded from the network is not a copy and asks nothing of the server', async () => {
  const { client, env, settle } = setup({ marker: 'network' });
  await settle();
  assert.equal(client.startedFromCopy, false);
  assert.equal(env.probes, 0);
  assert.equal(client.isReadOnly(), false);
});

test('inside a shell that offers app copies the worker is registered at the origin root', async () => {
  const { client, env, shell, posted, reported, settle } = setup();
  client.adoptShell({ forget: false }, shell);
  await settle();
  assert.deepEqual(env.registered, [{ url: '/app-copy-worker.js', options: { scope: '/', updateViaCache: 'none' } }]);
  assert.deepEqual(posted, [{ type: 'status' }]);
  assert.deepEqual(reported, [false]);
});

test('a confirmed cover save reaches the worker, and is nothing without one', async () => {
  const { client, env, posted, settle } = setup();
  client.forgetCovers(['reference']);
  await settle();
  assert.deepEqual(posted, []);
  env.hadRegistration = true;
  client.forgetCovers([undefined, '']);
  client.forgetCovers(['reference', undefined]);
  await settle();
  assert.deepEqual(posted, [{ type: 'covers-saved', references: ['reference'] }]);
});

test('a shell without app copies gets no worker, and one left from before is removed with its copy', async () => {
  const { client, env, posted, registration, settle } = setup();
  env.hadRegistration = true;
  client.adoptShell(null);
  await settle();
  assert.deepEqual(env.registered, []);
  assert.deepEqual(posted, [{ type: 'forget' }]);
  assert.equal(registration.unregistered, true);
});

test('leaving the screen keeps the current view in the copy and tells the shell', async () => {
  const { client, listeners, document, shell, posted, reported, settle } = setup({ marker: 'network' });
  client.adoptShell({}, shell);
  await settle();
  document.visibilityState = 'hidden';
  listeners.get('document:visibilitychange')();
  await settle();
  assert.deepEqual(posted.at(-1), { type: 'save', url: 'https://sandbox9.albumhaven.org/?artist=Broadcast' });
  assert.deepEqual(reported.at(-1), true);
});

test('IAR-003: a copy confirms its account with the server and then brings the view up to date', async () => {
  const { client, env, settle } = setup({ marker: 'cache' });
  let reconciled = 0;
  assert.equal(client.startedFromCopy, true);
  await settle();
  assert.equal(env.lastProbe.url, '/app-copy/account');
  assert.equal(env.lastProbe.options.cache, 'no-store');
  assert.equal(env.lastProbe.options.redirect, 'manual');
  // The runtime may register after the server answered; it still reconciles once.
  client.onServerAnswer(() => { reconciled += 1; });
  assert.equal(reconciled, 1);
  assert.equal(client.isReadOnly(), false);
});

test('IAR-005: unreachable, the copy is read-only with its notice until the server answers', async () => {
  let online = false;
  const { client, env, notice, timers, listeners, settle } = setup({
    marker: 'cache',
    answer: async () => {
      if (!online) throw new TypeError('Failed to fetch');
      return { ok: true, status: 200, type: 'basic', json: async () => ({ account: 'acct-a' }) };
    },
  });
  let reconciled = 0;
  client.onServerAnswer(() => { reconciled += 1; });
  await settle();
  assert.equal(client.isReadOnly(), true);
  assert.equal(notice.hidden, false);
  assert.deepEqual(env.readOnlyCalls, [false, true], 'released as the script took over, read-only once unanswered');
  assert.equal(reconciled, 0);
  assert.ok(timers.length >= 1);

  // The server is asked again every 2.5 s, not after a growing wait; each check is given up
  // after the one 10 s no-answer threshold (owner, 2026-12-06). The next one that succeeds needs
  // no reload.
  await timers.at(-1).callback();
  const retries = timers.filter(timer => ![10000, 2000].includes(timer.delay)).map(timer => timer.delay);
  assert.deepEqual(retries, [2500, 2500]);
  assert.ok(timers.some(timer => timer.delay === 10000), 'each check has a 10 s limit');
  online = true;
  listeners.get('window:online')();
  await settle();
  assert.equal(client.isReadOnly(), false);
  assert.equal(notice.hidden, true);
  assert.deepEqual(env.readOnlyCalls, [false, true, false]);
  assert.equal(reconciled, 1);
  assert.equal(env.reloads, 0);
});

test('a server error is treated as not answering yet', async () => {
  const { client, settle } = setup({ marker: 'cache', answer: async () => ({ ok: false, status: 503, type: 'basic' }) });
  await settle();
  assert.equal(client.isReadOnly(), true);
});

// Owner (2026-12-05), of a server answering slowly at 100% CPU: "it is not offline". The server's
// own 5xx (its JSON 503 included) keeps the copy read-only and asks again, without the line. Owner
// (2026-12-06): a check that fails to connect or meets a gateway failure (502, a gateway's 503 page,
// 504, 524, 530) shows it.
const html = { get: name => (name === 'Content-Type' ? 'text/html' : null) };
const jsonHeaders = { get: name => (name === 'Content-Type' ? 'application/json' : null) };
for (const [name, answer, offline] of [
  ["the server's own 500", async () => ({ ok: false, status: 500, type: 'basic' }), false],
  ["the server's own 503", async () => ({ ok: false, status: 503, type: 'basic', headers: jsonHeaders }), false],
  ["a gateway's 503 page", async () => ({ ok: false, status: 503, type: 'basic', headers: html }), true],
  ['a gateway timeout (504)', async () => ({ ok: false, status: 504, type: 'basic' }), true],
  ['a gateway timeout (524)', async () => ({ ok: false, status: 524, type: 'basic' }), true],
  ['a gateway that could not connect (530)', async () => ({ ok: false, status: 530, type: 'basic' }), true],
  ['a network failure', async () => { throw new TypeError('Failed to fetch'); }, true],
]) {
  test(`an account check answered by ${name} ${offline ? 'shows' : 'never shows'} the line`, async () => {
    const { client, notice, timers, settle } = setup({ androidShell: false, marker: 'cache', answer });
    await settle();
    assert.equal(client.isReadOnly(), true);
    assert.equal(notice.hidden, !offline);
    assert.ok(timers.some(timer => timer.delay === 2500), 'asked again');
  });
}

test('an account check that fails while the server answers its health check never shows the line, and ends one', async () => {
  let failure = async () => { throw new TypeError('Failed to fetch'); };
  let healthy = true;
  const { client, notice, timers, settle } = setup({
    androidShell: false, marker: 'cache',
    answer: url => (url === '/health' && healthy ? { ok: true, status: 200, type: 'basic' } : failure()),
  });
  const again = async () => { await timers.filter(({ delay }) => delay === 2500).at(-1).callback(); await settle(); };
  await settle();
  assert.equal(notice.hidden, true, 'one dropped request is not the server unavailable');
  assert.equal(client.isReadOnly(), true);
  healthy = false;
  await again();
  assert.equal(notice.hidden, false, 'both fail');
  healthy = true;
  await again();
  assert.equal(notice.hidden, true);
  healthy = false;
  await again();
  assert.equal(notice.hidden, false);
  failure = async () => ({ ok: false, status: 503, type: 'basic', headers: jsonHeaders });
  await again();
  assert.equal(notice.hidden, true, "the server's own 503 is an answer");
  assert.equal(client.isReadOnly(), true);
});

test('a repeated check that finds the server answering asks for the account at once', async () => {
  let up = false;
  const { client, env, notice, timers, settle } = setup({
    androidShell: false, marker: 'cache',
    answer: async () => {
      if (!up) throw new TypeError('Failed to fetch');
      return { ok: true, status: 200, type: 'basic', json: async () => ({ account: 'acct-a' }) };
    },
  });
  await settle();
  assert.equal(notice.hidden, false);
  up = true;
  const before = env.probes;
  await timers.filter(({ delay }) => delay === 2500).at(-1).callback();
  assert.equal(notice.hidden, true);
  assert.equal(client.isReadOnly(), false, 'the account answered too');
  assert.equal(env.probes - before, 2, 'one /health request, one account check');
});

test('an account check that keeps failing on an answering server is asked again every 2.5 s, never in a loop', async () => {
  const { client, env, notice, timers, settle } = setup({
    androidShell: false, marker: 'cache',
    answer: async (url) => {
      if (url === '/health') return { ok: true, status: 200, type: 'basic' };
      throw new TypeError('Failed to fetch');
    },
  });
  await settle();
  for (let retry = 0; retry < 10; retry += 1) {
    const sent = env.probes;
    const retries = timers.filter(({ delay }) => delay === 2500).length;
    await timers.filter(({ delay }) => delay === 2500).at(-1).callback();
    await settle();
    assert.equal(env.probes - sent, 2, 'the account check, and /health once to tell why it failed');
    assert.equal(timers.filter(({ delay }) => delay === 2500).length - retries, 1, 'one next retry');
    assert.equal(notice.hidden, true, 'the server answers: no line');
  }
  assert.equal(client.isReadOnly(), true, 'changes stay off until the account answers');
});

// Owner (2026-12-06): no answer for 10 s, confirmed by the next check getting none either, is the
// server unavailable; one check with no answer is not.
test('an account check with no answer for 10 s shows the line only once the next check gets none either', async () => {
  const rejects = [];
  const { client, env, notice, timers, settle } = setup({
    androidShell: false, marker: 'cache',
    answer: () => new Promise((_resolve, reject) => { rejects.push(reject); }),
  });
  const giveUp = async () => {
    await settle();
    const limit = timers.filter(timer => timer.delay === 10000).at(-1);
    assert.ok(limit, 'the check has a 10 s limit');
    limit.callback();
    assert.equal(env.lastProbe.options.signal.aborted, true);
    // The account check's, and beside the second one /health's.
    rejects.splice(0).forEach(reject => reject(new DOMException('The operation was aborted.', 'AbortError')));
    await settle();
  };
  await giveUp();
  assert.ok(timers.some(timer => timer.delay === 2500), 'asked again');
  assert.equal(client.isReadOnly(), true);
  assert.equal(notice.hidden, true, 'one silent check is not yet the server unavailable');

  timers.filter(timer => timer.delay === 2500).at(-1).callback();
  await giveUp();
  assert.equal(notice.hidden, false, 'the second silent check confirms it');
});

test('IAR-006: a copy for a signed-out session or another account is deleted and the page reloads', async () => {
  for (const answer of [
    async () => ({ ok: false, status: 0, type: 'opaqueredirect' }),
    async () => ({ ok: false, status: 401, type: 'basic' }),
    async () => ({ ok: true, status: 200, type: 'basic', json: async () => ({ account: 'acct-b' }) }),
  ]) {
    const { env, posted, settle } = setup({ marker: 'cache', answer });
    env.hadRegistration = true;
    await settle();
    assert.deepEqual(posted, [{ type: 'forget' }]);
    assert.equal(env.reloads, 1);
  }
});

test('IAR-006: the shell asks to forget after a sandbox switch it could not announce', async () => {
  const { client, shell, posted, reported, env, settle } = setup({ marker: 'cache' });
  await settle();
  client.adoptShell({ forget: true }, shell);
  await settle();
  assert.deepEqual(posted.at(-1), { type: 'forget' });
  assert.deepEqual(reported.at(-1), false);
  assert.equal(env.reloads, 1);
});

test('the shell\'s forget command deletes the copy before it switches sandbox', async () => {
  const { client, shell, posted, reported, settle } = setup({ marker: 'network' });
  client.adoptShell({}, shell);
  await settle();
  assert.deepEqual(await client.forget(), {});
  assert.deepEqual(posted.at(-1), { type: 'forget' });
  assert.deepEqual(reported.at(-1), false);
});

test('nothing is saved while the copy is read-only', async () => {
  const { client, listeners, document, shell, posted, settle } = setup({ marker: 'cache', answer: async () => { throw new TypeError('offline'); } });
  client.adoptShell({}, shell);
  await settle();
  document.visibilityState = 'hidden';
  listeners.get('document:visibilitychange')();
  await settle();
  assert.ok(!posted.some(message => message.type === 'save'));
});

// ---- Ordinary browsers (IAR-W01, IAR-W07) ----

// A busy device can fire `load` late, and the network can go before anything is kept.
test('IAR-W12: in a browser over HTTPS the server-first worker is registered as the page runs, without waiting for load', async () => {
  const { env, listeners, settle } = setup({ androidShell: false, marker: 'network' });
  await settle();

  assert.equal(listeners.get('window:load'), undefined);
  assert.deepEqual(env.registered, [{ url: '/app-copy-worker.js?mode=web', options: { scope: '/', updateViaCache: 'none' } }]);
});

test('IAR-W07: without a secure context or service workers, a browser behaves as today', async () => {
  for (const options of [{ secure: false }, { workers: false }]) {
    const { env, settle } = setup({ androidShell: false, ...options });
    await settle();
    assert.deepEqual(env.registered, [], JSON.stringify(options));
  }
});

test('the Android app never registers the browser worker; its shell decides', async () => {
  const { env, settle } = setup({ androidShell: true });
  await settle();
  assert.deepEqual(env.registered, []);
});

test('in a browser, switching tabs saves the view only when it changed or ten minutes passed', async () => {
  const { env, listeners, posted, location, document, settle, hide } = setup({ androidShell: false, marker: 'network', controlled: true });
  await settle();
  const saves = () => posted.filter(message => message.type === 'save').length;

  // The worker already kept this page when it loaded.
  hide();
  await settle();
  assert.equal(saves(), 0);

  location.href = 'https://sandbox9.albumhaven.org/?artist=Mono';
  document.visibilityState = 'visible';
  hide();
  await settle();
  assert.equal(saves(), 1);

  hide();
  await settle();
  assert.equal(saves(), 1);

  env.clock += 10 * 60 * 1000;
  listeners.get('window:pagehide')();
  await settle();
  assert.equal(saves(), 2);
});

test('in a browser, a page the worker did not load is saved the first time it is hidden', async () => {
  const { posted, settle, hide } = setup({ androidShell: false, marker: null });
  await settle();

  hide();
  await settle();

  assert.deepEqual(posted.filter(message => message.type === 'save'), [{ type: 'save', url: 'https://sandbox9.albumhaven.org/?artist=Broadcast' }]);
});

// The Offline notice must not flash during an ordinary load. A connected device shows it only
// once the server has failed to answer the account check.
test('IAR-W11: in a browser a page from the copy is read-only from its first paint, without the notice while connected', async () => {
  let answer;
  const { client, notice, env, settle } = setup({
    androidShell: false, marker: 'cache', answer: () => new Promise((resolve) => { answer = resolve; }),
  });
  assert.equal(client.isReadOnly(), true);
  assert.equal(notice.hidden, true);

  answer({ ok: true, status: 200, type: 'basic', json: async () => ({ account: 'acct-a' }) });
  await settle();

  assert.equal(client.isReadOnly(), false);
  assert.equal(notice.hidden, true);
  assert.deepEqual(env.readOnlyCalls, [true, false]);
});

test('IAR-W11: in a browser a copy shows the notice at once when the device is offline', () => {
  const { client, notice } = setup({ androidShell: false, marker: 'cache', onLine: false, answer: () => new Promise(() => {}) });

  assert.equal(client.isReadOnly(), true);
  assert.equal(notice.hidden, false);
});

test('IAR-W11: in a browser a connected device shows the notice once the server cannot answer', async () => {
  const { notice, settle } = setup({
    androidShell: false, marker: 'cache', answer: async () => { throw new TypeError('Failed to fetch'); },
  });
  await settle();

  assert.equal(notice.hidden, false);
});

test('the Android app shows its copy without the notice while the server answers', async () => {
  const { client, notice } = setup({ androidShell: true, marker: 'cache', answer: () => new Promise(() => {}) });

  assert.equal(client.isReadOnly(), false);
  assert.equal(notice.hidden, true);
});

test('IAR-W09: in a browser, a page the worker did not load is saved as soon as the worker runs, without being hidden', async () => {
  const { posted, settle } = setup({ androidShell: false, marker: 'network' });
  await settle();

  assert.deepEqual(posted.filter(message => message.type === 'save'), [{ type: 'save', url: 'https://sandbox9.albumhaven.org/?artist=Broadcast' }]);
});

test('IAR-W09: a page the worker already kept is not saved again when the worker runs', async () => {
  const { posted, settle } = setup({ androidShell: false, marker: 'network', controlled: true });
  await settle();

  assert.deepEqual(posted.filter(message => message.type === 'save'), []);
});

test('bounded interaction: an unreachable copy retries one account check per tick after 1,000 failed retries', async () => {
  const { createInteractionCounter } = require('../helpers/bounded-interaction-counter.js');
  const { measureInteractionContract } = require('../helpers/request-capture');
  await measureInteractionContract('js:app-copy.js#confirmAccount', {
    async setup(failedRetries) {
      const session = { counter: createInteractionCounter(), probes: [], reconciled: 0 };
      Object.assign(session, setup({
        marker: 'cache',
        answer: async (url) => { session.counter.count('requests'); session.probes.push(url); throw new TypeError('Failed to fetch'); },
      }));
      session.client.onServerAnswer(() => { session.reconciled += 1; });
      await session.settle();
      for (let retry = 0; retry < failedRetries; retry += 1) await session.timers.at(-1).callback();
      return session;
    },
    // Ten more retry ticks.
    async act(session) {
      const { client, counter, env, probes, timers } = session;
      const before = probes.length;
      const scheduled = timers.length;
      const metrics = await counter.measure(async () => {
        // While the line shows, each asks only whether the server answers at all; the account comes then.
        for (let retry = 0; retry < 10; retry += 1) await timers.at(-1).callback();
        counter.count('timers', timers.length - scheduled);
      });
      assert.equal(client.isReadOnly(), true);
      assert.deepEqual(env.readOnlyCalls, [false, true], 'the read-only state is set once, not per retry');
      assert.equal(timers.filter(timer => timer.delay !== 10000).at(-1).delay, 2500, 'retries stay at 2.5 s, never a growing wait');
      assert.equal(env.lastProbe.url, '/health');
      assert.equal(session.reconciled, 0);
      return { requests: probes.slice(before), metrics };
    },
  });
});

// An address never kept, opened while the server is unreachable, showed another view.
test('IAR-W10: a copy standing in for an address never kept says so, so the page shows that address as unreachable', async () => {
  const offline = async () => { throw new TypeError('Failed to fetch'); };
  const standIn = setup({ androidShell: false, marker: 'cache', viewMissing: true, answer: offline });
  const ownCopy = setup({ androidShell: false, marker: 'cache', answer: offline });
  const network = setup({ androidShell: false, marker: 'network', viewMissing: true });
  await Promise.all([standIn.settle(), ownCopy.settle(), network.settle()]);

  assert.equal(standIn.client.viewMissing, true);
  assert.equal(ownCopy.client.viewMissing, false);
  assert.equal(network.client.viewMissing, false, 'only a page from the copy can stand in');
  assert.equal(standIn.client.isReadOnly(), true);
});

// No answer for 10 s: the copy the worker shows after no answer at all says Offline
// at once, and switches to live in place when the held account check is finally answered.
test('IAR-W14: a copy shown after no answer shows the notice at once and goes live in place once the server answers', async () => {
  let answerAccount;
  const { client, notice, env, settle } = setup({
    androidShell: false, marker: 'cache', unanswered: true,
    answer: () => new Promise((resolve) => { answerAccount = resolve; }),
  });
  let reconciled = 0;
  client.onServerAnswer(() => { reconciled += 1; });
  await settle();

  assert.equal(notice.hidden, false, 'Offline at once, without waiting for the account check');
  assert.equal(client.isReadOnly(), true);

  answerAccount({ ok: true, status: 200, type: 'basic', json: async () => ({ account: 'acct-a' }) });
  await settle();

  assert.equal(notice.hidden, true);
  assert.equal(client.isReadOnly(), false);
  assert.equal(reconciled, 1, 'the view is brought up to date in place');
  assert.equal(env.reloads, 0);
});

test('IAR-W14: an ordinary copy on a connected device still waits for the account check before the notice', async () => {
  const { notice, settle } = setup({ androidShell: false, marker: 'cache', answer: () => new Promise(() => {}) });
  await settle();
  assert.equal(notice.hidden, true);
});

test('a page loaded online shows the Offline line once the server stays unreachable for 10 s', async () => {
  const { client, env, notice, settle, timers } = setup({ marker: 'network' });
  await settle();
  const grace = () => timers.filter(({ delay }) => delay === 10000).at(-1);

  // A short drop: the server answers again before the grace ends, and the line never shows.
  client.setServerUnreachable(true);
  assert.equal(notice.hidden, true, 'not at once: a brief drop must not flash Offline');
  const brief = grace();
  client.setServerUnreachable(false);
  brief.callback();
  assert.equal(notice.hidden, true);

  client.setServerUnreachable(true);
  grace().callback();
  assert.equal(notice.hidden, false, 'still unreachable after the grace: the line shows');
  assert.deepEqual(env.readOnlyCalls, [], 'a page loaded online keeps its controls');

  client.setServerUnreachable(false);
  assert.equal(notice.hidden, true, 'an answer takes it away at once');
});

// The line is for a server that cannot be reached: once it answers, the line goes though the account
// check may still be slow, and that check is asked anew at once.
test('a page started from the copy drops its line as the server answers and asks for its account again, still read-only', async () => {
  const { client, env, notice, timers } = setup({ androidShell: false, marker: 'cache', answer: () => new Promise(() => {}) });

  client.setServerUnreachable(true);
  timers.filter(({ delay }) => delay === 10000).at(-1).callback();
  client.setServerUnreachable(false);

  assert.equal(notice.hidden, true);
  assert.equal(client.isReadOnly(), true, 'writes wait for the account');
  assert.equal(env.probes, 2, 'one new account check');
  assert.equal(env.lastProbe.url, '/app-copy/account');
});

test('an account check replaced by a newer one says nothing, whatever it brings', async () => {
  const answers = [];
  const { client, env, settle } = setup({
    androidShell: false, marker: 'cache', answer: () => new Promise((resolve) => { answers.push(resolve); }),
  });
  let reconciled = 0;
  client.onServerAnswer(() => { reconciled += 1; });
  client.setServerUnreachable(true);
  client.setServerUnreachable(false);
  const answer = account => ({ ok: true, status: 200, type: 'basic', json: async () => ({ account }) });
  answers[0](answer('acct-b'));
  await settle();
  assert.equal(env.reloads, 0, 'the older answer is not acted on');
  answers[1](answer('acct-a'));
  await settle();
  assert.equal(reconciled, 1);
  assert.equal(client.isReadOnly(), false);
});

// Owner (2026-12-06): "it would be better if message can distinguish between server is unavailable
// and offline". The device without a network says Offline; an online device the server does not
// answer says Server unavailable, and the line follows the device's network as it changes.
test('the line says Offline for the device offline and Server unavailable for a server an online device cannot reach', async () => {
  const offline = setup({ androidShell: false, marker: 'cache', onLine: false, answer: () => new Promise(() => {}) });
  assert.equal(offline.notice.hidden, false);
  assert.equal(offline.notice.getAttribute('data-reason'), 'offline');
  assert.equal(offline.notice.texts.full.textContent, "You're offline. Showing your library as last seen, changes are off until you reconnect");
  assert.equal(offline.notice.texts.short.textContent, 'Offline');

  const down = setup({ androidShell: false, marker: 'cache', answer: async () => { throw new TypeError('Failed to fetch'); } });
  await down.settle();
  assert.equal(down.notice.hidden, false);
  assert.equal(down.notice.getAttribute('data-reason'), 'server');
  assert.equal(down.notice.texts.full.textContent, "Can't reach the server. Showing your library as last seen, changes are off until it answers");
  assert.equal(down.notice.texts.short.textContent, 'Server unavailable');
});

test('a shown line says Offline as the device loses its network, and Server unavailable only after a check since it regained it fails', async () => {
  const { notice, navigator, settle, listeners } = setup({
    androidShell: false, marker: 'cache', answer: async () => { throw new TypeError('Failed to fetch'); },
  });
  await settle();
  assert.equal(notice.texts.short.textContent, 'Server unavailable');

  navigator.onLine = false;
  listeners.get('window:offline')();
  assert.equal(notice.getAttribute('data-reason'), 'offline');
  assert.equal(notice.texts.short.textContent, 'Offline');

  navigator.onLine = true;
  listeners.get('window:online')();
  assert.equal(notice.texts.short.textContent, 'Offline', 'coming online says nothing about the server yet');
  await settle();
  assert.equal(notice.getAttribute('data-reason'), 'server', 'the account check made since then could not connect');
  assert.equal(notice.texts.short.textContent, 'Server unavailable');
});

// Run 51309807004 (FTC-IAR-W05): back online, the line said "Can't reach the server" for a moment while
// the server answered, then went.
for (const androidShell of [false, true]) {
  const host = androidShell ? 'the Android app' : 'a browser';
  test(`in ${host}, back online, the line goes when the server answers and never says Server unavailable`, async () => {
    let release;
    const answer = new Promise((resolve) => { release = resolve; });
    let online = false;
    const page = setup({
      androidShell, marker: 'cache', onLine: false,
      answer: () => (online ? answer : Promise.reject(new TypeError('Failed to fetch'))),
    });
    await page.settle();
    assert.equal(page.notice.hidden, false);
    assert.equal(page.notice.texts.short.textContent, 'Offline');

    online = true;
    page.navigator.onLine = true;
    page.listeners.get('window:online')();
    await page.settle();
    assert.equal(page.notice.hidden, false, 'no answer yet');
    assert.equal(page.notice.texts.short.textContent, 'Offline');

    release({ ok: true, status: 200, type: 'basic', json: async () => ({ account: 'acct-a' }) });
    await page.settle();
    assert.equal(page.notice.hidden, true);
    assert.deepEqual(page.notice.shownReasons.filter(reason => reason === 'server'), []);
  });

  test(`in ${host}, back online with the server down, the line says so once a check made since then fails`, async () => {
    const page = setup({
      androidShell, marker: 'cache', onLine: false, answer: async () => { throw new TypeError('Failed to fetch'); },
    });
    await page.settle();
    assert.equal(page.notice.texts.short.textContent, 'Offline');

    page.navigator.onLine = true;
    page.listeners.get('window:online')();
    await page.settle();
    assert.equal(page.notice.hidden, false);
    assert.equal(page.notice.getAttribute('data-reason'), 'server');
    assert.equal(page.notice.texts.short.textContent, 'Server unavailable');
  });
}

test('back online, the runtime\'s health checks word the line: a failure to connect at once, no answer only twice in a row', async () => {
  const page = setup({ androidShell: false, marker: 'cache', onLine: false, answer: () => new Promise(() => {}) });
  assert.equal(page.notice.texts.short.textContent, 'Offline');
  page.navigator.onLine = true;
  page.listeners.get('window:online')();

  page.client.serverCheckSinceOnline('silent', page.client.reconnects());
  assert.equal(page.notice.texts.short.textContent, 'Offline', 'one check without an answer is not yet unavailable');
  page.client.serverCheckSinceOnline('silent', page.client.reconnects());
  assert.equal(page.notice.texts.short.textContent, 'Server unavailable');

  const other = setup({ androidShell: false, marker: 'cache', onLine: false, answer: () => new Promise(() => {}) });
  other.navigator.onLine = true;
  other.listeners.get('window:online')();
  other.client.serverCheckSinceOnline('down', other.client.reconnects());
  assert.equal(other.notice.texts.short.textContent, 'Server unavailable');
});

test('an account check sent while the device was offline never words the line after it comes back', async () => {
  let reject;
  const page = setup({
    androidShell: false, marker: 'cache', onLine: false,
    answer: () => new Promise((_resolve, fail) => { reject = fail; }),
  });
  const sentOffline = reject;
  page.navigator.onLine = true;
  page.listeners.get('window:online')();
  sentOffline(new TypeError('Failed to fetch'));
  await page.settle();
  assert.equal(page.notice.texts.short.textContent, 'Offline');
});

// The page starts read-only by itself (app-copy-offline-line.js). In the Android app this script ends that as it
// takes over; in a browser only the confirmed account does.
test('Android: the script releases the writes before the account answers, and leaves a line already shown', async () => {
  const { client, env, notice, settle } = setup({ marker: 'cache', unanswered: true, answer: () => new Promise(() => {}) });
  notice.hidden = false;
  await settle();
  assert.deepEqual(env.readOnlyCalls, [false]);
  assert.equal(client.isReadOnly(), false);
  assert.equal(notice.hidden, false);
});

test("Android: another account's copy is forgotten and the page loads again", async () => {
  const { env, posted, settle } = setup({ marker: 'cache', account: 'acct-b' });
  env.hadRegistration = true;
  await settle();
  assert.deepEqual(posted, [{ type: 'forget' }]);
  assert.equal(env.reloads, 1);
});
