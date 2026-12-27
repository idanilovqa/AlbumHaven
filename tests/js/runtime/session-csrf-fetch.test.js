const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const sourcePath = path.join(
  repoRoot,
  'music_app',
  'static',
  'js',
  'runtime',
  'session-csrf-fetch.js',
);

function load(cookie = '__Host-album_haven_csrf=csrf-value', fetchImpl = null) {
  const calls = [];
  const window = {
    location: { href: 'https://music.test/albums', origin: 'https://music.test' },
    fetch: async (...args) => {
      calls.push(args);
      if (fetchImpl) return fetchImpl(...args);
      return { ok: true };
    },
  };
  const context = { window, document: { cookie }, URL, Headers };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  return { window, calls, context, document: context.document };
}

// A fetch body the browser would leave waiting until the page reads it.
function unreadBody(cacheControl) {
  const state = { finished: false };
  const body = new ReadableStream({
    pull(controller) {
      controller.enqueue(new TextEncoder().encode('{"ok":true}'));
      controller.close();
      state.finished = true;
    },
  }, { highWaterMark: 0 });
  state.response = new Response(body, { headers: cacheControl ? { 'Cache-Control': cacheControl } : {} });
  return state;
}

for (const [name, url, init] of [
  ['a read', '/view-data?surface=albums', undefined],
  ['a write', '/refresh-api', { method: 'POST' }],
]) {
  for (const cookie of ['__Host-album_haven_csrf=csrf-value', 'other=value']) {
    test(`${name} answered no-store finishes though its body is never read (${cookie.split('=')[0]})`, async () => {
      const sent = unreadBody('private, no-store');
      const { window } = load(cookie, async () => sent.response);

      const response = await window.fetch(url, init);
      await new Promise(setImmediate);

      assert.equal(sent.finished, true);
      assert.equal(await response.text(), '{"ok":true}', 'the caller still reads the whole body');
    });
  }
}

test('a storable answer is left to the browser, which finishes it by itself', async () => {
  const sent = unreadBody('private, max-age=300');
  const { window } = load(undefined, async () => sent.response);

  const response = await window.fetch('/cover/AbCdEfGhIjKlMnOpQrStUv');
  await new Promise(setImmediate);

  assert.equal(sent.finished, false);
  assert.equal(response, sent.response);
});

test("another origin's answer is left alone", async () => {
  const sent = unreadBody('no-store');
  const { window } = load(undefined, async () => sent.response);

  await window.fetch('https://example.test/data');
  await new Promise(setImmediate);

  assert.equal(sent.finished, false);
});

test("a body that fails while it is read to the end is the caller's failure alone", async () => {
  const body = new ReadableStream({ pull(controller) { controller.error(new TypeError('cut')); } }, { highWaterMark: 0 });
  const { window } = load(undefined, async () => new Response(body, { headers: { 'Cache-Control': 'no-store' } }));

  const response = await window.fetch('/view-data');

  await assert.rejects(response.json(), { name: 'TypeError' });
});

test('same-origin reads retry once after a transient network failure', async () => {
  let attempts = 0;
  const { window, calls } = load(undefined, async () => {
    attempts += 1;
    if (attempts === 1) throw new TypeError('Failed to fetch');
    return { ok: true };
  });

  const response = await window.fetch('/library-settings', { headers: { Accept: 'application/json' } });

  assert.equal(response.ok, true);
  assert.equal(calls.length, 2);
  assert.equal(calls[0][0], '/library-settings');
  assert.equal(calls[1][0], '/library-settings');
});

test('same-origin reads do not retry cancellations', async () => {
  const cancelled = new Error('cancelled');
  cancelled.name = 'AbortError';
  const { window, calls } = load(undefined, async () => { throw cancelled; });

  await assert.rejects(window.fetch('/utilities/integrations'), { name: 'AbortError' });
  assert.equal(calls.length, 1);
});

test('same-origin unsafe fetch receives the readable session CSRF cookie as a header', async () => {
  const { window, calls } = load();

  await window.fetch('/refresh-api', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
  });

  assert.equal(calls.length, 1);
  assert.equal(calls[0][1].headers.get('Content-Type'), 'application/json');
  assert.equal(calls[0][1].headers.get('X-Album-Haven-CSRF'), 'csrf-value');
  assert.equal(calls[0][1].credentials, 'same-origin');
});

test('session CSRF cookie reader is shared with non-fetch browser transports', () => {
  const { window } = load('__Host-album_haven_csrf=beacon%20token');

  assert.equal(window.readSessionCsrfCookie(), 'beacon token');
});

test('safe or cross-origin fetches never receive the CSRF header', async () => {
  const { window, calls } = load();

  await window.fetch('/status');
  await window.fetch('https://example.test/write', { method: 'POST' });

  assert.equal(calls[0][1], undefined);
  assert.equal(calls[1][1].headers, undefined);
});

test('missing CSRF cookie does not synthesize a credential', async () => {
  const { window, calls } = load('other=value');

  await window.fetch('/refresh-api', { method: 'POST' });

  assert.equal(calls[0][1].headers, undefined);
});

test('URL object mutation inputs never disclose CSRF across origins', async () => {
  const { window, calls } = load();
  const external = new URL('https://external.test/write');
  const local = new URL('https://music.test/write');
  await window.fetch(external, { method: 'POST' });
  await window.fetch(local, { method: 'POST' });
  assert.equal(calls[0][0], external);
  assert.equal(calls[0][1].headers, undefined);
  assert.equal(calls[1][1].headers.get('X-Album-Haven-CSRF'), 'csrf-value');
});

for (const credentials of ['omit', 'include', 'same-origin']) {
  test(`Request mutation retains its ${credentials} credentials policy`, async () => {
    const { window, calls } = load();
    const request = new Request('https://music.test/write', { method: 'POST', credentials });
    await window.fetch(request);
    assert.equal(calls[0][0], request);
    assert.equal(calls[0][1].credentials, credentials);
    assert.equal(calls[0][1].headers.get('X-Album-Haven-CSRF'), 'csrf-value');
    await window.fetch(request, { credentials: 'omit' });
    assert.equal(calls[1][1].credentials, 'omit');
  });
}

test('external Request preserves all original credentials and headers', async () => {
  const { window, calls } = load();
  const request = new Request('https://external.test/write', {
    method: 'POST', credentials: 'omit', headers: { 'X-Caller': 'value' },
  });
  await window.fetch(request);
  assert.equal(calls[0][0], request);
  assert.equal(calls[0][1], undefined);
  assert.equal(request.headers.has('X-Album-Haven-CSRF'), false);
});

test('same-origin writes are counted while in flight so live events can wait for them', async () => {
  const releases = [];
  const { window } = load(undefined, () => new Promise((resolve, reject) => releases.push({ resolve, reject })));

  const saved = window.fetch('/utilities/edit-tags', { method: 'POST' });
  const failed = window.fetch('/loops/create', { method: 'POST' });
  const read = window.fetch('/status');
  assert.equal(window.albumHavenWritesInFlight, 2, 'reads are not counted');
  releases[2].resolve({ ok: true });
  await read;

  releases[0].resolve({ ok: true });
  await saved;
  assert.equal(window.albumHavenWritesInFlight, 1);
  releases[1].reject(new TypeError('offline'));
  await assert.rejects(failed);
  assert.equal(window.albumHavenWritesInFlight, 0);
});

// Owner (11-09): "failed to load cover art gallery" and "the artbox could not be removed" appeared now and then.
test('a write refused for a stale token is retried once with the token the refusal set', async () => {
  const refused = (detail) => ({ status: 403, ok: false, clone: () => ({ json: async () => ({ detail }) }) });
  let attempts = 0;
  const loaded = load('__Host-album_haven_csrf=stale', async () => {
    attempts += 1;
    if (attempts === 1) {
      loaded.document.cookie = '__Host-album_haven_csrf=fresh';
      return refused('CSRF validation failed.');
    }
    return { status: 200, ok: true };
  });
  const response = await loaded.window.fetch('/utilities/cover-lookup/gallery', { method: 'POST', body: '{}' });
  assert.equal(response.ok, true);
  assert.deepEqual(loaded.calls.map((call) => call[1].headers.get('X-Album-Haven-CSRF')), ['stale', 'fresh']);

  const denied = load(undefined, async () => refused('Action not permitted.'));
  assert.equal((await denied.window.fetch('/x', { method: 'POST' })).status, 403);
  assert.equal(denied.calls.length, 1, 'a permission refusal is not retried');

  const still = load(undefined, async () => refused('CSRF validation failed.'));
  assert.equal((await still.window.fetch('/x', { method: 'POST' })).status, 403);
  assert.equal(still.calls.length, 2, 'retried once, never more');
});

function refused(body) {
  return new Response(JSON.stringify(body), { status: 403 });
}

// The dialog is the shared one; here it only runs what the wrapper gave it with a typed password and code.
function loadWithDialog(fetchImpl, typed, { code } = {}) {
  const shown = [];
  const loaded = load(undefined, async (url, init) => (
    url === '/account/confirm-identity' && !init?.method
      ? new Response(JSON.stringify({ code_needed: code === undefined ? null : 'app' })) : fetchImpl(url, init)));
  loaded.context.showAppFormDialog = async (options) => {
    shown.push({ title: options.title, writes: loaded.window.albumHavenWritesInFlight });
    if (typed === null) return null;
    assert.equal(options.contentHtml.includes('name="code"'), code !== undefined);
    return options.onSubmit({
      querySelector: (selector) => (
        selector === '[name="password"]' ? { value: typed } : code === undefined ? null : { value: code }),
    });
  };
  return { ...loaded, shown };
}

test('a change that asks for a confirmation is sent again after the password was accepted', async () => {
  let confirmed = false;
  const { window, calls, shown } = loadWithDialog(async (url) => {
    if (url === '/account/confirm-identity') { confirmed = true; return new Response('{"confirmed":true}'); }
    return confirmed ? new Response('{"updated":true}') : refused({ confirm_identity: true });
  }, 'typed password');

  const response = await window.fetch('/admin/accounts/41', { method: 'PATCH', body: '{"is_active":true}' });

  assert.deepEqual(await response.json(), { updated: true });
  assert.deepEqual(shown, [{ title: 'Confirm it\u2019s you', writes: 0 }], 'live changes do not wait for the person');
  assert.deepEqual(calls.map(([url]) => url), ['/admin/accounts/41', '/account/confirm-identity', '/account/confirm-identity', '/admin/accounts/41']);
  assert.equal(calls[2][1].body, '{"password":"typed password"}');
  assert.equal(calls[3][1].body, '{"is_active":true}');
});

test('with two-step sign-in on, the confirmation also asks for a code', async () => {
  const answer = async (url, init) => (url === '/account/confirm-identity'
    ? new Response('{"confirmed":true}') : refused({ confirm_identity: true }));
  const { window, calls } = loadWithDialog(answer, 'typed password', { code: ' 481 920 ' });
  await window.fetch('/account/recovery-codes', { method: 'POST' });
  assert.equal(calls[2][1].body, '{"password":"typed password","code":"481 920"}');

  const without = loadWithDialog(answer, 'typed password', { code: '' });
  await assert.rejects(without.window.fetch('/account/recovery-codes', { method: 'POST' }), /Type the 6-digit code/);
});

test('a passkey confirms in place of the password', async () => {
  const listeners = {};
  const passkey = { addEventListener: (_name, callback) => { listeners.press = callback; } };
  const content = {
    addEventListener() {}, removeEventListener() {},
    querySelector: (selector) => (selector === '.identity-confirmation-passkey' ? passkey : { value: '' }),
  };
  let done = false;
  const answer = async (url, init) => {
    if (url === '/account/confirm-identity/passkey') return new Response('{"challenge":"AQ"}');
    if (url !== '/account/confirm-identity') return done ? new Response('{"updated":true}') : refused({ confirm_identity: true });
    if (!init?.method) return new Response('{"code_needed":"app","passkey_host":"music.test"}');
    done = init.body === '{"passkey":{"signed":"AQ"}}';
    return done ? new Response('{"confirmed":true}') : refused({ detail: 'no' });
  };
  const { window, context } = load(undefined, answer);
  window.AlbumHavenPasskeys = { available: (host) => host === 'music.test', use: async ({ challenge }) => ({ signed: challenge }) };
  context.showAppFormDialog = async (options) => {
    let submitted;
    context.document.getElementById = (id) => (id === 'app-form-submit'
      ? { click() { submitted = options.onSubmit(content); } } : { textContent: '' });
    assert.match(options.contentHtml, /Use a passkey/);
    options.onMount(content);
    await listeners.press();
    return submitted;
  };
  assert.equal((await window.fetch('/library-settings', { method: 'POST' })).status, 200);
});

test('a cancelled confirmation leaves the refused answer and sends nothing more', async () => {
  const { window, calls } = loadWithDialog(async () => refused({ detail: 'Confirm it\'s you to continue.', confirm_identity: true }), null);

  const response = await window.fetch('/library-settings', { method: 'POST', body: '{}' });

  assert.equal(response.status, 403);
  assert.equal((await response.json()).detail, "Confirm it's you to continue.");
  assert.deepEqual(calls.map(([url]) => url), ['/library-settings', '/account/confirm-identity']);
});

test('a wrong password is said in the dialog and the change is not sent again', async () => {
  const { window, calls } = loadWithDialog(async (url) => refused(
    url === '/account/confirm-identity' ? { detail: 'The password was not accepted.' } : { confirm_identity: true },
  ), 'wrong');

  await assert.rejects(window.fetch('/library-settings', { method: 'POST', body: '{}' }), /The password was not accepted/);
  assert.equal(calls.filter(([url]) => url === '/library-settings').length, 1);
});

test('any other refusal opens no dialog', async () => {
  const { window, shown } = loadWithDialog(async () => refused({ detail: 'Action not permitted.' }), 'typed');

  assert.equal((await window.fetch('/admin/accounts/41', { method: 'PATCH' })).status, 403);
  assert.deepEqual(shown, []);
});
