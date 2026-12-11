'use strict';

// A Chrome that a test launches itself (at a native device scale, say) must still close within the
// test. On Windows, Chrome's crashpad-handler can outlive the browser and keep Playwright's stdio pipe
// open, so browser.close() never resolves. Its command line names the browser's profile folder
// (--database=<profile>\Crashpad), which is how this helper finds the handler of its own launch.
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const CLOSE_GRACE_MS = 5000;
const PROFILE_PREFIX = 'playwright_chromiumdev_profile-';

function listProfiles(tmpdir) {
  try {
    return fs.readdirSync(tmpdir).filter((name) => name.startsWith(PROFILE_PREFIX));
  } catch {
    return [];
  }
}

// Playwright creates the profile folder under os.tmpdir() during launch. A folder another worker
// created at the same moment may be listed too: only a handler whose browser is already gone is ever
// stopped, so that costs nothing. Should Playwright rename the folder, no profile is found and close
// is a plain browser.close() again.
async function launchOwnedChrome(browserType, launchOptions) {
  const tmpdir = os.tmpdir();
  const before = new Set(listProfiles(tmpdir));
  const browser = await browserType.launch(launchOptions);
  const profiles = listProfiles(tmpdir).filter((name) => !before.has(name))
    .map((name) => path.join(tmpdir, name));
  return { browser, profiles, close: () => closeOwnedChrome(browser, profiles) };
}

// Closes the browser. If it has not closed after the grace period, stops the orphaned crash
// reporters of its profiles and keeps waiting: a close that still hangs fails on the test's timeout.
async function closeOwnedChrome(browser, profiles, options = {}) {
  const graceMs = options.graceMs ?? CLOSE_GRACE_MS;
  const platform = options.platform || process.platform;
  const closing = browser.close();
  if (platform !== 'win32' || !profiles.length) return closing;
  let timer;
  const slow = await Promise.race([
    closing.then(() => false, () => false),
    new Promise((resolve) => { timer = setTimeout(resolve, graceMs, true); }),
  ]);
  clearTimeout(timer);
  if (slow) {
    // Loaded only here, so a worker that never sees a slow close never loads the wrapper.
    const release = options.releaseFn
      || require('../../../scripts/run-playwright.cjs')._private.releaseOrphanedCrashpadHandlers;
    // The profile folder may already be gone; its spelled path still matches the handler.
    const realpathFn = (folder) => { try { return fs.realpathSync.native(folder); } catch { return folder; } };
    for (const profile of profiles) release(profile, { realpathFn });
  }
  return closing;
}

module.exports = { closeOwnedChrome, launchOwnedChrome };
