const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const { closeOwnedChrome, launchOwnedChrome } = require('../e2e/helpers/ownedChromeLaunch.cjs');

function fakeBrowser(closeAfter) {
  const browser = { closeCalls: 0 };
  browser.close = () => {
    browser.closeCalls += 1;
    return closeAfter;
  };
  return browser;
}

test('a close that finishes within the grace period stops nothing', async () => {
  const released = [];
  await closeOwnedChrome(fakeBrowser(Promise.resolve()), ['C:\\t\\profile-a'], {
    graceMs: 1000, platform: 'win32', releaseFn: (profile) => released.push(profile),
  });
  assert.deepEqual(released, []);
});

test('a slow close stops the orphaned handlers of its own profiles, then still waits for close', async () => {
  let finish;
  const closing = new Promise((resolve) => { finish = resolve; });
  const released = [];
  const browser = fakeBrowser(closing);
  let settled = false;
  const result = closeOwnedChrome(browser, ['C:\\t\\profile-a', 'C:\\t\\profile-b'], {
    graceMs: 5, platform: 'win32',
    releaseFn: (profile, options) => {
      released.push(profile);
      assert.equal(typeof options.realpathFn, 'function');
      assert.equal(options.realpathFn('C:\\missing\\profile'), 'C:\\missing\\profile');
      return [];
    },
  }).then(() => { settled = true; });
  await new Promise((resolve) => setTimeout(resolve, 30));
  assert.deepEqual(released, ['C:\\t\\profile-a', 'C:\\t\\profile-b']);
  assert.equal(settled, false, 'close is still awaited after the release');
  finish();
  await result;
  assert.equal(browser.closeCalls, 1);
});

test('a close that fails is reported, not swallowed', async () => {
  await assert.rejects(
    closeOwnedChrome(fakeBrowser(Promise.reject(new Error('closed twice'))), ['C:\\t\\p'], {
      graceMs: 1000, platform: 'win32', releaseFn: () => assert.fail('nothing to release'),
    }),
    /closed twice/,
  );
});

test('outside Windows, or without a known profile, close is plain', async () => {
  for (const [platform, profiles] of [['linux', ['/tmp/p']], ['win32', []]]) {
    let finish;
    const closing = new Promise((resolve) => { finish = resolve; });
    const result = closeOwnedChrome(fakeBrowser(closing), profiles, {
      graceMs: 1, platform, releaseFn: () => assert.fail('must not release'),
    });
    await new Promise((resolve) => setTimeout(resolve, 15));
    finish();
    await result;
  }
});

test('launch attributes only the profile folders that appeared during its own launch', async (t) => {
  const tmpdir = fs.mkdtempSync(path.join(os.tmpdir(), 'owned-chrome-launch-'));
  t.after(() => fs.rmSync(tmpdir, { recursive: true, force: true }));
  fs.mkdirSync(path.join(tmpdir, 'playwright_chromiumdev_profile-older'));
  const originalTmpdir = os.tmpdir;
  os.tmpdir = () => tmpdir;
  t.after(() => { os.tmpdir = originalTmpdir; });
  let finish;
  const closing = new Promise((resolve) => { finish = resolve; });
  const browser = fakeBrowser(closing);
  const browserType = {
    async launch(options) {
      assert.deepEqual(options, { headless: true });
      fs.mkdirSync(path.join(tmpdir, 'playwright_chromiumdev_profile-mine'));
      fs.mkdirSync(path.join(tmpdir, 'playwright-artifacts-mine'));
      return browser;
    },
  };
  const owned = await launchOwnedChrome(browserType, { headless: true });
  assert.equal(owned.browser, browser);
  assert.deepEqual(owned.profiles, [path.join(tmpdir, 'playwright_chromiumdev_profile-mine')]);
  finish();
  await owned.close();
  assert.equal(browser.closeCalls, 1);
});
