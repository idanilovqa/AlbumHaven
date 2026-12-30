const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const js = (...parts) => path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', ...parts);
const run = (file, context) => vm.runInContext(fs.readFileSync(file, 'utf8'), context, { filename: file });
const buffer = (...values) => Uint8Array.from(values).buffer;
// Values made inside the page's context have its own prototypes.
const plain = (value) => JSON.parse(JSON.stringify(value));

function page({ credentials = {}, hostname = 'music.test', supported = true, ...more } = {}) {
  const window = { location: { hostname, assign(url) { window.went = url; } }, navigator: { credentials }, addEventListener() {}, btoa, ...more };
  if (supported) window.PublicKeyCredential = class {};
  const context = vm.createContext({ window, atob, btoa, URLSearchParams, document: { querySelector: () => null } });
  run(js('runtime', 'passkeys.js'), context);
  return { window, context, passkeys: window.AlbumHavenPasskeys };
}

test('passkeys are offered only at their own address in a browser that has them', () => {
  assert.equal(page().passkeys.available('music.test'), true);
  assert.equal(page({ hostname: '192.0.2.7' }).passkeys.available('music.test'), false);
  assert.equal(page({ supported: false }).passkeys.available('music.test'), false);
  assert.equal(page().passkeys.available(null), false);
});

test('adding one passes the question as bytes and the answer as text', async () => {
  let asked;
  const { passkeys } = page({ credentials: { create: async (options) => {
    asked = options.publicKey;
    return { id: '-_8', rawId: buffer(251, 255), type: 'public-key', response: {
      clientDataJSON: buffer(1), attestationObject: buffer(2), getTransports: () => ['internal'] } };
  } } });
  const answer = await passkeys.create({
    challenge: '-_8', rp: { id: 'music.test' }, user: { id: 'AQ', name: 'person' }, excludeCredentials: [{ id: 'Ag', type: 'public-key' }] });

  assert.deepEqual([...asked.challenge], [251, 255]);
  assert.deepEqual([[...asked.user.id], [...asked.excludeCredentials[0].id]], [[1], [2]]);
  assert.deepEqual(plain(answer), { id: '-_8', rawId: '-_8', type: 'public-key', clientExtensionResults: {},
    response: { clientDataJSON: 'AQ', attestationObject: 'Ag', transports: ['internal'] } });
});

test('a cancelled or repeated passkey is said in plain words', async () => {
  const failing = (name) => page({ credentials: { create: async () => { throw Object.assign(new Error('raw'), { name }); } } }).passkeys;
  const options = { challenge: 'AQ', user: { id: 'AQ' } };
  await assert.rejects(failing('NotAllowedError').create(options), /No passkey was used\. Try again\./);
  await assert.rejects(failing('InvalidStateError').create(options), /already has a passkey/);
});

function signInPage(reply) {
  const area = { dataset: { passkeyHost: 'music.test' }, hidden: true };
  const button = { disabled: false, addEventListener(_name, callback) { this.press = callback; } };
  const token = { value: 'old' };
  const message = { textContent: '' };
  const failure = { hidden: true, querySelector: () => message };
  const form = { querySelector: (selector) => (selector.includes('csrf_token') ? token : { value: '/albums' }) };
  const calls = [];
  let asked;
  const loaded = page({
    credentials: { get: async ({ publicKey }) => {
      asked = publicKey;
      return { id: 'AQ', rawId: buffer(1), type: 'public-key',
        response: { clientDataJSON: buffer(1), authenticatorData: buffer(2), signature: buffer(3), userHandle: null } };
    } },
    fetch: async (url, init) => {
      calls.push([url, init]);
      return init.method === 'POST' ? reply : new Response('{"csrf_token":"fresh"}');
    },
  });
  loaded.context.document.querySelector = (selector) => ({
    '.login-form': form, '[data-passkey-host]': area, '[data-passkey-sign-in]': button, '.login-alert': failure }[selector] || null);
  run(js('login-passkey.js'), loaded.context);
  return { ...loaded, area, button, token, failure, message, calls, asked: () => asked };
}

test('signing in asks the page\u2019s fresh one-time token and opens the page', async () => {
  const shown = signInPage(new Response('{"redirect":"/albums"}'));
  assert.equal(shown.area.hidden, false);
  await shown.button.press();
  assert.equal(Buffer.from(shown.asked().challenge).toString(), 'fresh');
  assert.equal(shown.asked().userVerification, 'required');
  const sent = shown.calls[1][1].body;
  assert.equal(sent.get('csrf_token'), 'fresh');
  assert.equal(JSON.parse(sent.get('credential')).response.signature, 'Aw');
  assert.equal(shown.window.went, '/albums');
});

test('a refused passkey says so and can be tried again', async () => {
  const shown = signInPage(new Response('{"csrf_token":"next"}', { status: 401 }));
  await shown.button.press();
  assert.match(shown.message.textContent, /not accepted/);
  assert.deepEqual([shown.failure.hidden, shown.button.disabled, shown.token.value, shown.window.went], [false, false, 'next', undefined]);
});
