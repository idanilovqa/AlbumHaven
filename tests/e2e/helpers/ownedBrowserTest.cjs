'use strict';

// The test base of the component and phone suites. The worker's shared browser is launched and closed through
// ownedChromeLaunch.cjs, so a crash reporter that outlives Chrome cannot hold the worker until Playwright kills
// it and fails a job whose tests all passed. The browser itself is the built-in one: launch options, headless
// and channel come from the config.
const { test: base, expect } = require('@playwright/test');
const { launchOwnedChrome } = require('./ownedChromeLaunch.cjs');

const test = base.extend({
  // No fixture timeout, as Playwright's own browser has none; the close keeps its own limit.
  browser: [async ({ playwright, browserName }, use) => {
    const { browser, close } = await launchOwnedChrome(playwright[browserName]);
    await use(browser);
    await close();
  }, { scope: 'worker', timeout: 0 }],
});

module.exports = { expect, test };
