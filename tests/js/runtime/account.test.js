const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const sourcePath = path.join(
  __dirname, '..', '..', '..', 'music_app', 'static', 'js', 'account.js',
);

function element(initial = {}) {
  const listeners = new Map();
  return {
    ...initial,
    listeners,
    attributes: {},
    addEventListener(name, callback) { listeners.set(name, callback); },
    setAttribute(name, value) { this.attributes[name] = value; },
    focus() { this.focused = true; },
  };
}

function loadRuntime() {
  const current = element({ type: 'password', focused: false });
  const toggle = element({ dataset: { passwordToggle: 'current-password' }, textContent: 'Show' });
  const password = element({ value: 'one' });
  const confirmation = element({ value: 'two', validity: '' });
  confirmation.setCustomValidity = (message) => { confirmation.validity = message; };
  const error = element({ textContent: '' });
  const controls = new Map([
    ['[name="new_password"]', password],
    ['[name="confirm_password"]', confirmation],
    ['[data-password-match-error]', error],
  ]);
  const form = element({ querySelector: (selector) => controls.get(selector) || null });
  const context = vm.createContext({
    window: {},
    document: {
      querySelectorAll: () => [toggle],
      getElementById: (id) => (id === 'current-password' ? current : null),
      querySelector: (selector) => (selector === '[data-password-form]' ? form : null),
    },
  });
  vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  return { current, toggle, password, confirmation, error, form };
}

test('account password visibility control preserves accessible pressed state', () => {
  const runtime = loadRuntime();

  runtime.toggle.listeners.get('click')();

  assert.equal(runtime.current.type, 'text');
  assert.equal(runtime.current.focused, true);
  assert.equal(runtime.toggle.textContent, 'Hide');
  assert.equal(runtime.toggle.attributes['aria-pressed'], 'true');
});

test('account form blocks mismatched confirmation without submitting secrets', () => {
  const runtime = loadRuntime();
  let prevented = false;

  runtime.form.listeners.get('submit')({ preventDefault: () => { prevented = true; } });

  assert.equal(prevented, true);
  assert.equal(runtime.confirmation.validity, 'Passwords do not match.');
  assert.equal(runtime.error.textContent, 'Passwords do not match.');

  runtime.confirmation.value = 'one';
  runtime.confirmation.listeners.get('input')();
  assert.equal(runtime.confirmation.validity, '');
  assert.equal(runtime.error.textContent, '');
});

function loadTwoStep({ replies, dialog = async () => null, confirmed = true, passkeys = false }) {
  const passkeyArea = { hidden: true, dataset: { passkeyHost: 'music.test' } };
  const alert = { hidden: true, querySelector: () => message };
  const message = { textContent: '' };
  const section = element({ querySelector: (selector) => ({
    '[data-passkey-host]': passkeys ? passkeyArea : null, '[data-without-passkeys]': null }[selector] ?? (selector.startsWith('[data-two-step') ? alert : null)) });
  const requests = [];
  const dialogs = [];
  let reloads = 0;
  const context = vm.createContext({
    window: {
      confirm: () => confirmed,
      location: { reload() { reloads += 1; } },
      fetch: async (url, init) => {
        requests.push([url, JSON.parse(init.body)]);
        const { status = 200, body } = replies[url];
        return { ok: status < 400, json: async () => body };
      },
      showAppFormDialog: async (options) => { dialogs.push(options); return dialog(options); },
    },
    document: {
      querySelectorAll: () => [],
      querySelector: (selector) => (selector === '[data-two-step]' ? section : null),
    },
  });
  context.window.AlbumHavenPasskeys = { available: () => passkeys, create: async (options) => ({ made: options.challenge }) };
  vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  const press = async (action, details = {}) => {
    const button = { dataset: { twoStepAction: action, ...details }, disabled: false };
    await section.listeners.get('click')({ target: { closest: () => button } });
    assert.equal(button.disabled, false);
  };
  return { press, requests, dialogs, passkeyArea, alert, message, reloads: () => reloads };
}

const BEGUN = { body: { key: 'JBSWY3DPEHPK3PXP', picture: 'data:image/svg+xml,picture' } };

test('setting up shows the picture and key, sends the typed code and then the recovery codes once', async () => {
  const runtime = loadTwoStep({
    replies: {
      '/account/authenticator/begin': BEGUN,
      '/account/authenticator/finish': { body: { recovery_codes: ['ABCD-EFGH', 'JKLM-NPQR'] } },
    },
    dialog: (options) => (options.onSubmit
      ? options.onSubmit({ querySelector: () => ({ value: ' 481 920 ' }) }) : true),
  });
  await runtime.press('set-up');

  assert.deepEqual(runtime.requests, [
    ['/account/authenticator/begin', {}], ['/account/authenticator/finish', { code: '481 920' }]]);
  assert.match(runtime.dialogs[0].contentHtml, /src="data:image\/svg\+xml,picture"/);
  assert.match(runtime.dialogs[0].contentHtml, /JBSW Y3DP EHPK 3PXP/);
  assert.match(runtime.dialogs[1].contentHtml, /ABCD-EFGH<\/code><code>JKLM-NPQR/);
  assert.equal(runtime.reloads(), 1);
});

test('closing the set-up dialog changes nothing', async () => {
  const runtime = loadTwoStep({ replies: { '/account/authenticator/begin': BEGUN } });
  await runtime.press('set-up');
  assert.equal(runtime.requests.length, 1);
  assert.equal(runtime.dialogs.length, 1);
  assert.equal(runtime.reloads(), 0);
});

test('turning it off asks first, and a refusal is shown on the page', async () => {
  const unsure = loadTwoStep({ replies: {}, confirmed: false });
  await unsure.press('turn-off');
  assert.deepEqual(unsure.requests, []);

  const runtime = loadTwoStep({
    replies: { '/account/authenticator/turn-off': { status: 503, body: { detail: 'Try again shortly.' } } } });
  await runtime.press('turn-off');
  assert.equal(runtime.message.textContent, 'Try again shortly.');
  assert.equal(runtime.alert.hidden, false);
  assert.equal(runtime.reloads(), 0);
});

test('a first passkey is made from the server\u2019s question and then shows the recovery codes once', async () => {
  const runtime = loadTwoStep({
    replies: { '/account/passkeys/begin': { body: { challenge: 'AQ' } }, '/account/passkeys/finish': { body: { recovery_codes: ['ABCD-EFGH'] } } },
    dialog: () => true });
  await runtime.press('add-passkey');
  assert.deepEqual(runtime.requests, [['/account/passkeys/begin', {}], ['/account/passkeys/finish', { passkey: { made: 'AQ' } }]]);
  assert.match(runtime.dialogs[0].contentHtml, /ABCD-EFGH/);
  assert.equal(runtime.reloads(), 1);
});

test('a passkey is renamed and, after a question, removed', async () => {
  const input = {};
  const content = { querySelector: () => input };
  const details = { passkeyId: '7', passkeyName: 'Windows <b>', passkeyNameLength: '60' };
  const runtime = loadTwoStep({
    replies: { '/account/passkeys/7/rename': { body: {} }, '/account/passkeys/7/remove': { body: { recovery_codes: [] } } },
    dialog: (options) => {
      options.onMount(content);
      assert.deepEqual({ ...input }, { maxLength: 60, value: 'Windows <b>' });
      input.value = 'Kitchen tablet';
      return options.onSubmit(content);
    } });
  await runtime.press('rename-passkey', details);
  await runtime.press('remove-passkey', details);
  assert.deepEqual(runtime.requests, [['/account/passkeys/7/rename', { name: 'Kitchen tablet' }], ['/account/passkeys/7/remove', {}]]);
  assert.equal(runtime.reloads(), 2);

  const unsure = loadTwoStep({ replies: {}, confirmed: false });
  await unsure.press('remove-passkey', details);
  assert.deepEqual(unsure.requests, []);
});

test('a page that offers a passkey without the line for browsers that have none shows the button', () => {
  const runtime = loadTwoStep({ replies: {}, passkeys: true });
  assert.equal(runtime.passkeyArea.hidden, false);
});
