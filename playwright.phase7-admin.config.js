const path = require('node:path');
const { defineConfig } = require('@playwright/test');
require('./tests/e2e/helpers/browserProfileFolder.cjs').installBrowserProfileFolder();
const { resolvePlaywrightPython } = require('./scripts/playwright-python.cjs');
const { resolveBrowserProjectUse } = require('./scripts/playwright-runtime-flags.cjs');
const { FAILURE_ONLY_CAPTURE, FAILURE_ONLY_TRACE } = require('./scripts/playwright-trace-options.cjs');
const { withTimesReporter } = require('./scripts/ci/playwright-times-reporter.cjs');

const port = Number(process.env.PHASE7_ADMIN_PORT || 6190);
const smtpPort = Number(process.env.PHASE7_ADMIN_SMTP_PORT || 6191);
const providerPort = Number(process.env.PHASE7_ADMIN_PROVIDER_PORT || 6194);
const controlPort = Number(process.env.PHASE7_ADMIN_CONTROL_PORT || 6192);
const pythonExe = resolvePlaywrightPython(process.env);
const launcher = path.join(__dirname, 'tests', 'e2e', 'support', 'phase7AuthApp.py');
const browserUse = resolveBrowserProjectUse(process.env.PLAYWRIGHT_BROWSER || 'chromium');
const setupDatabaseURL = process.env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL
  || 'postgresql://album_haven_migrator@localhost:5432/album_haven_fake_e2e';
const runtimeDatabaseURL = process.env.ALBUM_HAVEN_FAKE_E2E_DATABASE_URL
  || 'postgresql://album_haven_app@localhost:5432/album_haven_fake_e2e';

process.env.PHASE7_AUTH_CONTROL_URL = `http://127.0.0.1:${controlPort}`;

module.exports = defineConfig({
  // On a GitHub pull request the default git diff capture shallow-fetches the base commit
  // into this checkout, cutting the history later merge-base steps read.
  captureGitInfo: { diff: false },
  metadata: { providerBaseURL: `http://127.0.0.1:${providerPort}` },
  testDir: path.join(__dirname, 'tests', 'e2e', 'phase7', 'admin-management'),
  outputDir: path.join(__dirname, 'test-results', 'playwright-artifacts', 'phase7-admin'),
  forbidOnly: Boolean(process.env.CI),
  fullyParallel: false,
  workers: 1,
  ...FAILURE_ONLY_CAPTURE,
  timeout: 120000,
  expect: { timeout: 10000 },
  reporter: withTimesReporter(process.env.CI ? [['list'], ['github']] : [['list']], 'phase7-admin'),
  use: {
    ...browserUse,
    baseURL: `http://127.0.0.1:${port}`,
    trace: FAILURE_ONLY_TRACE,
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'phase7-admin-management' }],
  webServer: {
    command: `"${pythonExe}" "${launcher}" --port ${port} --smtp-port ${smtpPort} --control-port ${controlPort} --provider-port ${providerPort} --playback-media`,
    url: `http://127.0.0.1:${port}/health`,
    reuseExistingServer: false,
    stdout: 'pipe',
    stderr: 'pipe',
    timeout: 120000,
    env: {
      ...process.env,
      ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL: setupDatabaseURL,
      ALBUM_HAVEN_FAKE_E2E_DATABASE_URL: runtimeDatabaseURL,
    },
  },
});
