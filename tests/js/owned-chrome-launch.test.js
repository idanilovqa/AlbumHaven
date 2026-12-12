const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const { closeOwnedChrome, launchOwnedChrome } = require('../e2e/helpers/ownedChromeLaunch.cjs');

const HANDLER = { pid: 41, started: '1', parentPid: 40, parentStarted: '0' };

function fakeBrowser(closeAfter) {
  const browser = { closeCalls: 0 };
  browser.close = () => {
    browser.closeCalls += 1;
    return closeAfter;
  };
  return browser;
}

function pendingClose() {
  let finish;
  const closing = new Promise((resolve) => { finish = resolve; });
  return { closing, finish };
}

const tick = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

test('a close that finishes within the grace period releases and reports nothing', async () => {
  const warnings = [];
  await closeOwnedChrome(fakeBrowser(Promise.resolve()), Promise.resolve({ found: [HANDLER] }), {
    graceMs: 1000, releaseFn: () => assert.fail('nothing to release'), warnFn: (line) => warnings.push(line),
  });
  assert.deepEqual(warnings, []);
});

test('a slow close releases its own launch handlers, reports it, then still waits for close', async () => {
  const { closing, finish } = pendingClose();
  const browser = fakeBrowser(closing);
  const released = [];
  const warnings = [];
  let settled = false;
  const result = closeOwnedChrome(browser, Promise.resolve({ found: [HANDLER] }), {
    graceMs: 5,
    releaseFn: async (handlers) => { released.push(...handlers); return { browserAlive: false, stopped: HANDLER.pid }; },
    warnFn: (line) => warnings.push(line),
  }).then(() => { settled = true; });
  await tick(30);
  assert.deepEqual(released, [HANDLER]);
  assert.deepEqual(warnings, ['[owned-chrome-close] {"graceMs":5,"found":1,"browserAlive":false,"released":[41]}']);
  assert.equal(settled, false, 'close is still awaited after the release');
  finish();
  await result;
  assert.equal(browser.closeCalls, 1);
});

test('a release that times out is reported and does not fail the close', async () => {
  const { closing, finish } = pendingClose();
  const warnings = [];
  const result = closeOwnedChrome(fakeBrowser(closing), Promise.resolve({ found: [HANDLER] }), {
    graceMs: 1,
    releaseFn: async () => {
      throw Object.assign(new Error('spawn powershell.exe ETIMEDOUT'), { code: 'ETIMEDOUT' });
    },
    warnFn: (line) => warnings.push(line),
  });
  await tick(20);
  finish('closed');
  assert.equal(await result, 'closed');
  assert.equal(warnings.length, 1);
  assert.deepEqual(JSON.parse(warnings[0].replace('[owned-chrome-close] ', '')).error,
    { name: 'Error', code: 'ETIMEDOUT', message: 'spawn powershell.exe ETIMEDOUT' });
});

test('a failed handler lookup skips the release, is reported, and does not fail the close', async () => {
  const { closing, finish } = pendingClose();
  const warnings = [];
  // The shape execFile gives a query it killed at its timeout.
  const lookupError = Object.assign(new Error('Command failed: powershell.exe -Command $markers\n$records'), {
    code: null, killed: true, signal: 'SIGTERM',
  });
  const result = closeOwnedChrome(fakeBrowser(closing), Promise.resolve({ error: lookupError }), {
    graceMs: 1, releaseFn: () => assert.fail('nothing was found'), warnFn: (line) => warnings.push(line),
  });
  await tick(20);
  finish();
  await result;
  assert.deepEqual(JSON.parse(warnings[0].replace('[owned-chrome-close] ', '')), {
    graceMs: 1,
    found: null,
    released: [],
    error: { name: 'Error', code: 'ETIMEDOUT', message: 'Command failed: powershell.exe -Command $markers' },
  });
});

test('a slow close with no handler found releases nothing', async () => {
  const { closing, finish } = pendingClose();
  const warnings = [];
  const result = closeOwnedChrome(fakeBrowser(closing), Promise.resolve({ found: [] }), {
    graceMs: 1, releaseFn: () => assert.fail('nothing was found'), warnFn: (line) => warnings.push(line),
  });
  await tick(20);
  finish();
  await result;
  assert.deepEqual(warnings, ['[owned-chrome-close] {"graceMs":1,"found":0,"released":[]}']);
});

test('a close that fails is reported, not swallowed', async () => {
  await assert.rejects(
    closeOwnedChrome(fakeBrowser(Promise.reject(new Error('closed twice'))), Promise.resolve({ found: [] }), {
      graceMs: 1000, releaseFn: () => assert.fail('nothing to release'),
    }),
    /closed twice/,
  );
});

test('launch looks up handlers only on Windows for the profile folders its own launch created', async (t) => {
  const tmpdir = fs.mkdtempSync(path.join(os.tmpdir(), 'owned-chrome-launch-'));
  t.after(() => fs.rmSync(tmpdir, { recursive: true, force: true }));
  fs.mkdirSync(path.join(tmpdir, 'playwright_chromiumdev_profile-older'));
  const originalTmpdir = os.tmpdir;
  os.tmpdir = () => tmpdir;
  t.after(() => { os.tmpdir = originalTmpdir; });
  const mine = path.join(tmpdir, 'playwright_chromiumdev_profile-mine');
  for (const [platform, expectedLookups] of [['win32', [[mine]]], ['linux', []]]) {
    fs.rmSync(mine, { recursive: true, force: true });
    const browser = fakeBrowser(Promise.resolve());
    const lookups = [];
    const browserType = {
      async launch(options) {
        assert.deepEqual(options, { headless: true });
        fs.mkdirSync(mine);
        fs.mkdirSync(path.join(tmpdir, `playwright-artifacts-${platform}`));
        return browser;
      },
    };
    const owned = await launchOwnedChrome(browserType, { headless: true }, {
      platform, findHandlersFn: async (profiles) => { lookups.push(profiles); return []; },
    });
    assert.equal(owned.browser, browser);
    assert.deepEqual(lookups, expectedLookups);
    await owned.close();
    assert.equal(browser.closeCalls, 1);
  }
});
