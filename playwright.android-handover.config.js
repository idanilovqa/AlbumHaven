const path = require('node:path');
const { defineConfig } = require('@playwright/test');
require('./tests/e2e/helpers/browserProfileFolder.cjs').installBrowserProfileFolder();
const { resolveBrowserProjectUse } = require('./scripts/playwright-runtime-flags.cjs');

// The web side of the emulator's phone-and-web handover cases (PhoneWebHandoverTest). The CI job
// starts the real HTTPS server (tests/e2e/support/phase7AuthApp.py --android-handover-media) before
// the emulator and this run share it, so there is no webServer here. Its certificate comes from a
// throwaway CA made in the job, which this browser is not given.
const port = Number(process.env.ANDROID_HANDOVER_SERVER_PORT || 18765);

module.exports = defineConfig({
  // On a GitHub pull request the default git diff capture shallow-fetches the base commit
  // into this checkout, cutting the history later merge-base steps read.
  captureGitInfo: { diff: false },
  testDir: path.join(__dirname, 'tests', 'e2e', 'android-handover'),
  outputDir: path.join(__dirname, 'test-results', 'playwright-artifacts', 'android-handover'),
  forbidOnly: Boolean(process.env.CI),
  fullyParallel: false,
  workers: 1,
  // No retry: this web half pairs with the phone's instrumented test, which a web-only retry
  // could not rejoin, so a failure keeps the trace of its only run.
  retries: 0,
  // The phone installs and opens the app while the web plays.
  timeout: 20 * 60 * 1000,
  expect: { timeout: 10000 },
  reporter: process.env.CI ? [['list'], ['github']] : [['list']],
  use: {
    ...resolveBrowserProjectUse(process.env.PLAYWRIGHT_BROWSER || 'chromium'),
    baseURL: `https://127.0.0.1:${port}`,
    ignoreHTTPSErrors: true,
    viewport: { width: 1440, height: 960 },
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'android-handover' }],
});
