'use strict';

// The test base of the component and phone suites. The worker's shared browser is launched and closed through
// ownedChromeLaunch.cjs, so a crash reporter that outlives Chrome cannot hold the worker until Playwright kills
// it and fails a job whose tests all passed. The browser itself is the built-in one: launch options, headless
// and channel come from the config.
const { test: base, expect } = require('@playwright/test');
const { launchOwnedChrome } = require('./ownedChromeLaunch.cjs');

// Loaded before the browser starts: it notes how each Chrome of this worker started and ended.
const loadDiagnostics = () => import('./chromeFailureDiagnostics.js');

const test = base.extend({
  // No fixture timeout, as Playwright's own browser has none; the close keeps its own limit.
  browser: [async ({ playwright, browserName }, use) => {
    await loadDiagnostics();
    const { browser, close } = await launchOwnedChrome(playwright[browserName]);
    await use(browser);
    await close();
  }, { scope: 'worker', timeout: 0 }],
  // Automatic, so it ends after the test's page and context: a Chrome lost while they close is reported too.
  lostBrowserReport: [async ({ browser }, use, testInfo) => {
    const { watchForLostBrowser } = await loadDiagnostics();
    const report = watchForLostBrowser(browser);
    await use();
    await report.attachIfLost(testInfo);
  }, { auto: true, timeout: 240000 }],
});

module.exports = { expect, test };
