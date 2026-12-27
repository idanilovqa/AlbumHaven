const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const sourcePath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'login.js',
);

function element(initial = {}) {
  const listeners = new Map();
  return {
    ...initial,
    listeners,
    attributes: {},
    addEventListener(name, callback) {
      listeners.set(name, callback);
    },
    setAttribute(name, value) {
      this.attributes[name] = value;
    },
    focus() {
      this.focused = true;
    },
  };
}

// [copyWorker]: the sign-in page names the copy's worker; [workers] stands in for
// navigator.serviceWorker, [bridge] for the Android shell's bridge.
function loadLoginRuntime({
  reply, replies = [reply], now = () => 0, copyWorker = false, workers = null, bridge = undefined, timers = [],
} = {}) {
  const csrfToken = element({ value: 'first-token' });
  const form = element({
    action: 'https://music.test/login',
    querySelector: (selector) => (selector === 'input[name="csrf_token"]' ? csrfToken : null),
  });
  const username = element({ value: 'Rendref' });
  const password = element({ type: 'password', value: 'typed-secret', focused: false });
  const toggle = element({ textContent: 'Show' });
  const submit = element({ disabled: false, textContent: 'Sign in' });
  const failure = element({ hidden: true });
  const expired = element({ hidden: false });
  const selectors = new Map([
    ['.login-form', form],
    ['#login-password', password],
    ['.login-password-toggle', toggle],
    ['.login-submit', submit],
    ['.login-alert', failure],
    ['meta[name="album-haven-app-copy-worker"]', copyWorker ? { content: '/app-copy-worker.js?mode=web' } : null],
    ['.login-expired', expired],
  ]);
  const stages = [];
  const events = new Map();
  const documentEvents = new Map();
  const doc = {
    visibilityState: 'visible',
    querySelector: (selector) => selectors.get(selector) || null,
    addEventListener: (name, fn) => documentEvents.set(name, fn),
  };
  const requests = [];
  const navigations = [];
  const nativeSubmits = [];
  const historyReplacements = [];
  const fetch = async (url, options) => {
    requests.push({
      url, options, body: options.body?.toString(), stagesAtRequest: [...stages],
      submitAtRequest: { ...submit },
    });
    const next = replies.length > 1 ? replies.shift() : replies[0];
    if (next instanceof Error) throw next;
    const { status, body, contentType = 'application/json' } = next;
    return {
      ok: status >= 200 && status < 300,
      headers: { get: (name) => (name === 'content-type' ? contentType : null) },
      json: async () => body,
    };
  };
  const context = vm.createContext({
    window: {
      AlbumHavenStartupProgress: { show: (...args) => stages.push(args), reset() {} },
      addEventListener: (name, fn) => events.set(name, fn),
      fetch,
      location: { href: 'https://music.test/login', assign: (target) => navigations.push(target) },
      history: { state: null, replaceState: (...args) => historyReplacements.push(args) },
      isSecureContext: true,
      navigator: workers ? { serviceWorker: workers } : {},
      AlbumHavenBridge: bridge,
      setTimeout: (callback, delay) => timers.push({ callback, delay }),
    },
    document: doc,
    Date: { now },
    FormData: function FormData(target) {
      assert.equal(target, form);
      return [['username', username.value], ['password', password.value], ['csrf_token', csrfToken.value]];
    },
    URLSearchParams,
    HTMLFormElement: { prototype: { submit() { nativeSubmits.push(this); } } },
  });
  vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  const submitForm = async () => {
    let prevented = false;
    await form.listeners.get('submit')({ preventDefault() { prevented = true; } });
    return prevented;
  };
  return {
    form, username, password, toggle, submit, failure, expired, csrfToken, stages, events,
    documentEvents, doc, requests, navigations, nativeSubmits, submitForm, historyReplacements,
  };
}

// Owner, 2026-12-07: reloading the "This sign-in page expired" page kept showing it, because
// Reload posted the page's used one-time token again. The page now makes Reload a plain load.
test('the sign-in page replaces its history entry so Reload loads a fresh page instead of posting again', () => {
  const ui = loadLoginRuntime();

  assert.deepEqual(ui.historyReplacements, [[null, '', 'https://music.test/login']]);
  assert.equal(ui.requests.length, 0, 'nothing is sent while the page opens');
});

test('password visibility control updates the input and accessible pressed state', () => {
  const { password, toggle } = loadLoginRuntime();

  toggle.listeners.get('click')();
  assert.equal(password.type, 'text');
  assert.equal(password.focused, true);
  assert.equal(toggle.textContent, 'Hide');
  assert.equal(toggle.attributes['aria-pressed'], 'true');

  toggle.listeners.get('click')();
  assert.equal(password.type, 'password');
  assert.equal(toggle.textContent, 'Show');
  assert.equal(toggle.attributes['aria-pressed'], 'false');
});

test('sign-in posts the form for JSON before any loading UI appears', async () => {
  const ui = loadLoginRuntime({ reply: { status: 200, body: { redirect: '/albums?view=grid' } } });
  assert.equal(await ui.submitForm(), true);

  assert.equal(ui.requests.length, 1);
  const [{ url, options, stagesAtRequest, submitAtRequest }] = ui.requests;
  assert.equal(url, 'https://music.test/login');
  assert.equal(options.method, 'POST');
  assert.equal(options.credentials, 'same-origin');
  assert.equal(options.headers.Accept, 'application/json');
  assert.equal(
    options.body.toString(),
    'username=Rendref&password=typed-secret&csrf_token=first-token',
  );
  assert.deepEqual(stagesAtRequest, [], 'no progress before the server accepts');
  assert.equal(submitAtRequest.disabled, true);
  assert.equal(submitAtRequest.textContent, 'Signing in\u2026');

  assert.deepEqual(ui.stages, [[25]]);
  assert.deepEqual(ui.navigations, ['/albums?view=grid']);
  assert.equal(ui.failure.hidden, true);
  assert.deepEqual(ui.nativeSubmits, []);
});

test('rejected credentials fail inline at once and stay ready for a retry', async () => {
  const ui = loadLoginRuntime({ reply: { status: 401, body: { csrf_token: 'next-token' } } });
  await ui.submitForm();

  assert.deepEqual(ui.stages, [], 'progress never shows for a rejected sign-in');
  assert.deepEqual(ui.navigations, []);
  assert.equal(ui.failure.hidden, false);
  assert.equal(ui.username.value, 'Rendref');
  assert.equal(ui.password.value, '');
  assert.equal(ui.password.focused, true);
  assert.equal(ui.csrfToken.value, 'next-token');
  assert.equal(ui.submit.disabled, false);
  assert.equal(ui.submit.textContent, 'Sign in');
  assert.deepEqual(ui.nativeSubmits, []);
});

for (const [name, reply] of [
  ['network failure', new Error('offline')],
  ['plain-text rejection', { status: 400, body: null, contentType: 'text/html; charset=utf-8' }],
]) {
  test(`${name} falls back to the native form post without loading UI`, async () => {
    const ui = loadLoginRuntime({ reply });
    await ui.submitForm();

    assert.deepEqual(ui.nativeSubmits, [ui.form]);
    assert.deepEqual(ui.stages, []);
    assert.deepEqual(ui.navigations, []);
    assert.equal(ui.failure.hidden, true);
  });
}

const EXPIRED = { status: 400, body: { csrf_token: 'fresh-token', expired: true } };

test('an expired sign-in token is replaced and the typed sign-in retried once', async () => {
  const ui = loadLoginRuntime({ replies: [EXPIRED, { status: 200, body: { redirect: '/' } }] });
  await ui.submitForm();

  assert.deepEqual(ui.requests.map((request) => request.body), [
    'username=Rendref&password=typed-secret&csrf_token=first-token',
    'username=Rendref&password=typed-secret&csrf_token=fresh-token',
  ]);
  assert.deepEqual(ui.navigations, ['/']);
  assert.equal(ui.failure.hidden, true);
  assert.deepEqual(ui.nativeSubmits, []);
});

for (const [name, second] of [
  ['rejected credentials', { status: 401, body: { csrf_token: 'after-failure' } }],
  ['a second expired token', { status: 400, body: { csrf_token: 'after-failure', expired: true } }],
]) {
  test(`a retry answered with ${name} shows the normal failure without a third attempt`, async () => {
    const ui = loadLoginRuntime({ replies: [EXPIRED, second] });
    await ui.submitForm();

    assert.equal(ui.requests.length, 2);
    assert.deepEqual(ui.navigations, []);
    assert.equal(ui.failure.hidden, false);
    assert.equal(ui.expired.hidden, true);
    assert.equal(ui.csrfToken.value, 'after-failure');
    assert.equal(ui.password.value, '');
    assert.equal(ui.submit.disabled, false);
    assert.deepEqual(ui.nativeSubmits, []);
  });
}

test('a sign-in started during a token refresh posts the refreshed token', async () => {
  let clock = 0;
  const ui = loadLoginRuntime({
    replies: [
      { status: 200, body: { csrf_token: 'refreshed-token' } },
      { status: 200, body: { redirect: '/' } },
    ],
    now: () => clock,
  });
  clock = 9 * 60 * 1000 + 1;
  ui.documentEvents.get('visibilitychange')();
  await ui.submitForm();

  assert.equal(ui.requests.length, 2);
  assert.equal(ui.requests[1].body, 'username=Rendref&password=typed-secret&csrf_token=refreshed-token');
  assert.deepEqual(ui.navigations, ['/']);
});

test('a page shown again after nine minutes fetches a fresh sign-in token first', async () => {
  let clock = 0;
  const ui = loadLoginRuntime({
    reply: { status: 200, body: { csrf_token: 'refreshed-token' } },
    now: () => clock,
  });

  const settle = () => new Promise((resolve) => setImmediate(resolve));
  clock = 8 * 60 * 1000;
  ui.documentEvents.get('visibilitychange')();
  await settle();
  assert.equal(ui.requests.length, 0, 'a recent token is kept');

  clock = 9 * 60 * 1000 + 1;
  ui.doc.visibilityState = 'hidden';
  ui.documentEvents.get('visibilitychange')();
  await settle();
  assert.equal(ui.requests.length, 0, 'a hidden page waits');

  ui.doc.visibilityState = 'visible';
  ui.documentEvents.get('visibilitychange')();
  await settle();
  assert.equal(ui.requests.length, 1);
  assert.equal(ui.requests[0].options.method, undefined);
  assert.equal(ui.requests[0].options.headers.Accept, 'application/json');
  assert.equal(ui.csrfToken.value, 'refreshed-token');

  clock += 9 * 60 * 1000 + 1;
  ui.events.get('pageshow')({ persisted: true });
  await settle();
  assert.equal(ui.requests.length, 2, 'a history return refreshes too');
});

test('a sign-in in flight ignores repeat submissions and history return restores controls', async () => {
  const ui = loadLoginRuntime({ reply: { status: 200, body: { redirect: '/' } } });
  ui.submit.disabled = true;
  assert.equal(await ui.submitForm(), true);
  assert.equal(ui.requests.length, 0);

  ui.events.get('pageshow')({ persisted: true });
  assert.equal(ui.submit.disabled, false);
  assert.equal(ui.submit.textContent, 'Sign in');
});


function loadStartupProgress() {
  const frameCallbacks = [];
  const fill = { style: {} };
  const percentLabel = { textContent: '' };
  const bar = element();
  const meter = element();
  const error = element({ hidden: true });
  const retry = element();
  const content = { inert: false };
  const root = element({ hidden: true, dataset: { startupProgress: '50' },
    querySelector(selector) { return ({ '.progress-fill': fill, '[role="progressbar"]': bar,
      '[data-startup-meter]': meter, '[data-startup-percent]': percentLabel,
      '[data-startup-error]': error, '[data-startup-retry]': retry })[selector]; },
  });
  const events = new Map();
  const window = { addEventListener: (name, fn) => events.set(name, fn), location: { reload() {} },
    matchMedia: () => ({ matches: false }),
    requestAnimationFrame: fn => frameCallbacks.push(fn),
    cancelAnimationFrame: id => { frameCallbacks[id - 1] = () => {}; } };
  const document = { querySelector: () => root, body: { children: [root, content] },
    addEventListener() {} };
  const source = fs.readFileSync(path.join(path.dirname(sourcePath), 'startup-progress.js'), 'utf8');
  vm.runInNewContext(source, { window, document });
  return { controller: window.AlbumHavenStartupProgress, root, bar, meter, fill, percentLabel, error, content, frameCallbacks };
}

test('startup stages are accessible, monotonic and permanently complete after first usable view', () => {
  const ui = loadStartupProgress();
  while (ui.frameCallbacks.length) ui.frameCallbacks.shift()();
  assert.equal(ui.bar.attributes['aria-valuenow'], '95');
  assert.equal(ui.content.inert, true);
  ui.controller.show(75);
  ui.controller.show(50);
  while (ui.frameCallbacks.length) ui.frameCallbacks.shift()();
  assert.equal(ui.bar.attributes['aria-valuenow'], '95');
  assert.equal(ui.percentLabel.textContent, '95%');
  ui.controller.finish();
  while (ui.frameCallbacks.length) ui.frameCallbacks.shift()();
  assert.equal(ui.bar.attributes['aria-valuenow'], '100');
  assert.equal(ui.percentLabel.textContent, '100%');
  assert.equal(ui.root.hidden, true);
  assert.equal(ui.content.inert, false);
  ui.controller.show(75);
  assert.equal(ui.root.hidden, true);
});

test('signed-in pages continue the bar forward from the server-painted 50% app stage', () => {
  const ui = loadStartupProgress();
  // The server paints 50 before this script runs (f9b7920cf), so showing the 25% sign-in stage would move back.
  assert.equal(ui.fill.style.width, '50.000%');
  assert.equal(ui.percentLabel.textContent, '50%');

  const widths = [];
  for (const time of [100, 600, 950]) {
    ui.frameCallbacks.shift()(time);
    widths.push(Number.parseFloat(ui.fill.style.width));
  }
  assert.deepEqual(widths, [...widths].sort((left, right) => left - right), 'progress never moves back');
  assert.ok(widths[0] >= 50 && widths[2] > 50 && widths[2] < 95, `expected a glide onward from 50%, saw ${widths}`);
});

test('startup bar colors resolve without login tokens or account player tokens', () => {
  const css = fs.readFileSync(
    path.join(path.dirname(sourcePath), '..', 'css', 'startup-progress.css'),
    'utf8',
  );
  // The app page loads neither login.css nor player tokens for default accounts.
  assert.doesNotMatch(css.replace(/\/\*[\s\S]*?\*\//g, ''), /--login-/);
  for (const [token, source] of [
    ['ink', 'appearance-ink'],
    ['track', 'appearance-player'],
    ['fill', 'appearance-play'],
  ]) {
    assert.match(css, new RegExp(`--startup-progress-${token}: var\\(--${source}, (?:#|rgba\\()`));
  }
});

test('startup overlay background stays stable while account appearance hydrates', () => {
  const css = fs.readFileSync(
    path.join(path.dirname(sourcePath), '..', 'css', 'startup-progress.css'),
    'utf8',
  );
  const overlayRule = css.match(/\.startup-progress\s*\{([^}]*)\}/)?.[1] || '';

  assert.match(overlayRule, /background:\s*#07101d;/);
  assert.doesNotMatch(overlayRule, /--appearance-main-surface/);
});

test('startup failure provides recovery and reset restores login interactivity', () => {
  const ui = loadStartupProgress();
  // Only a confirmed outage shows the failure (owner 2026-12-06); see startup-progress-interactivity.test.js.
  ui.controller.fail({ serverUnreachable: true });
  assert.equal(ui.error.hidden, false);
  assert.equal(ui.root.hidden, false);
  assert.equal(ui.meter.hidden, true);
  ui.controller.reset();
  assert.equal(ui.root.hidden, true);
  assert.equal(ui.meter.hidden, false);
  assert.equal(ui.content.inert, false);
});

// Signed in, the connection lost at once, then a new tab offline showed "This site
// can't be reached", because nothing kept the library page until a second render of it.
function fakeWorkers() {
  let activate;
  const registered = [];
  return {
    registered,
    activate: () => activate(),
    register: async (url, options) => { registered.push({ url, options }); },
    ready: new Promise((resolve) => { activate = resolve; }),
  };
}

const settle = () => new Promise(resolve => setImmediate(resolve));

test('IAR-W12: the sign-in page installs the copy worker and opens the library once it runs', async () => {
  const workers = fakeWorkers();
  const timers = [];
  const ui = loadLoginRuntime({ reply: { status: 200, body: { redirect: '/' } }, copyWorker: true, workers, timers });
  assert.deepEqual(JSON.parse(JSON.stringify(workers.registered)), [{ url: '/app-copy-worker.js?mode=web', options: { scope: '/', updateViaCache: 'none' } }]);

  const submitting = ui.submitForm();
  await settle();
  assert.deepEqual(ui.navigations, [], 'the library waits for the worker that keeps it');
  workers.activate();
  await submitting;

  assert.deepEqual(ui.navigations, ['/']);
});

test('IAR-W12: a worker that is late never holds sign-in past two seconds', async () => {
  const workers = fakeWorkers();
  const timers = [];
  const ui = loadLoginRuntime({ reply: { status: 200, body: { redirect: '/' } }, copyWorker: true, workers, timers });

  const submitting = ui.submitForm();
  await settle();
  assert.deepEqual(timers.map(timer => timer.delay), [2000]);
  timers[0].callback();
  await submitting;

  assert.deepEqual(ui.navigations, ['/']);
});

for (const [name, options] of [
  ['the copy is off', { copyWorker: false }],
  ['inside the Android app, which starts its own worker', { copyWorker: true, bridge: { postMessage() {}, window: {} } }],
]) {
  test(`IAR-W12: no worker is installed and sign-in never waits when ${name}`, async () => {
    const workers = fakeWorkers();
    const timers = [];
    const ui = loadLoginRuntime({ reply: { status: 200, body: { redirect: '/' } }, workers, timers, ...options });
    await ui.submitForm();

    assert.deepEqual(workers.registered, []);
    assert.deepEqual(timers, []);
    assert.deepEqual(ui.navigations, ['/']);
  });
}

test('the sign-in page takes what the device kept of the account, but not songs kept for offline play', () => {
  const removed = { local: [], session: [] };
  const source = fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/login.js'), 'utf8');
  vm.runInNewContext(source, {
    window: {
      localStorage: { removeItem: key => removed.local.push(key) },
      sessionStorage: { removeItem: key => removed.session.push(key) },
      addEventListener() {}, navigator: {},
    },
    document: { querySelector: () => null },
  });
  const runtime = path.join(__dirname, '../../../music_app/static/js/runtime');
  const named = (file, constant) => {
    const match = fs.readFileSync(path.join(runtime, file), 'utf8').match(new RegExp(`const ${constant} = '([^']+)'`));
    assert.ok(match, `${constant} in ${file}`);
    return match[1];
  };
  const { STORAGE_KEY } = require('../../../music_app/static/js/return-place.js');

  // Also what versions that kept paths saved, on a device that signs out before loading the app again.
  assert.deepEqual(removed.local, [STORAGE_KEY,
    'albumhaven.playerState.v1', named('core-state-and-helpers.js', 'PLAYER_STATE_STORAGE_KEY'),
    'albumhaven.androidNativeQueue.v1', named('android-bridge-client.js', 'ANDROID_NATIVE_ATTACHMENT_STORAGE_KEY'),
    named('utility-loaders-and-cover-lookup.js', 'LASTFM_TOTAL_STORAGE_KEY'),
    named('player-listen-session-helpers.js', 'ENDED_LISTEN_STORAGE_KEY')]);
  assert.deepEqual(removed.session, [
    named('player-state-persistence-helpers.js', 'PLAYER_TAB_STATE_STORAGE_KEY'),
    named('bootstrap-gallery-event-handlers.js', 'RECENT_SEARCH_STORAGE_KEY'),
    named('playback-ownership-helpers.js', 'PLAYBACK_HANDOFF_STORAGE_KEY'),
    named('playback-ownership-helpers.js', 'PLAYBACK_SAME_TAB_STORAGE_KEY')]);
});

test('a sign-in that needs a code opens the code page without the loading screen', async () => {
  const ui = loadLoginRuntime({ reply: { status: 200, body: { redirect: '/login?step=code&return_to=%2F', code_needed: true } } });
  await ui.submitForm();
  assert.deepEqual(ui.navigations, ['/login?step=code&return_to=%2F']);
  assert.deepEqual(ui.stages, []);
  assert.deepEqual(ui.nativeSubmits, []);
});
