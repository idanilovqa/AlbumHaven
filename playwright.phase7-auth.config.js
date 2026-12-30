const path = require('node:path');
const { defineConfig } = require('@playwright/test');
const { resolvePlaywrightPython } = require('./scripts/playwright-python.cjs');
const { resolveBrowserProjectUse } = require('./scripts/playwright-runtime-flags.cjs');
const { FAILURE_ONLY_CAPTURE, FAILURE_ONLY_TRACE } = require('./scripts/playwright-trace-options.cjs');
const { withTimesReporter } = require('./scripts/ci/playwright-times-reporter.cjs');

const port = Number(process.env.PHASE7_AUTH_PORT || 6180);
const smtpPort = Number(process.env.PHASE7_AUTH_SMTP_PORT || 6181);
const controlPort = Number(process.env.PHASE7_AUTH_CONTROL_PORT || 6182);
const workerPort = Number(process.env.PHASE7_AUTH_WORKER_PORT || 6183);
const pythonExe = resolvePlaywrightPython(process.env);
const launcher = path.join(__dirname, 'tests', 'e2e', 'support', 'phase7AuthApp.py');
const browserUse = resolveBrowserProjectUse(process.env.PLAYWRIGHT_BROWSER || 'chromium');
const setupDatabaseURL = process.env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL
  || 'postgresql://album_haven_migrator@localhost:5432/album_haven_fake_e2e';
const runtimeDatabaseURL = process.env.ALBUM_HAVEN_FAKE_E2E_DATABASE_URL
  || 'postgresql://album_haven_app@localhost:5432/album_haven_fake_e2e';

process.env.PHASE7_AUTH_CONTROL_URL = `http://127.0.0.1:${controlPort}`;
// By name: a browser makes passkeys for a host name, never for an IP address.
process.env.PHASE7_AUTH_WORKER_URL = `http://localhost:${workerPort}`;

module.exports = defineConfig({
  // On a GitHub pull request the default git diff capture shallow-fetches the base commit
  // into this checkout, cutting the history later merge-base steps read.
  captureGitInfo: { diff: false },
  testDir: path.join(__dirname, 'tests', 'e2e', 'phase7', 'auth-lifecycle'),
  outputDir: path.join(__dirname, 'test-results', 'playwright-artifacts', 'phase7-auth'),
  forbidOnly: Boolean(process.env.CI),
  fullyParallel: false,
  workers: 1,
  ...FAILURE_ONLY_CAPTURE,
  timeout: 120000,
  expect: { timeout: 10000 },
  reporter: withTimesReporter(process.env.CI ? [['list'], ['github']] : [['list']], 'phase7-auth'),
  use: {
    ...browserUse,
    baseURL: `http://localhost:${port}`,
    trace: FAILURE_ONLY_TRACE,
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'phase7-auth-lifecycle' }],
  webServer: {
    command: `"${pythonExe}" "${launcher}" --port ${port} --smtp-port ${smtpPort} --control-port ${controlPort} --worker-port ${workerPort} --two-step`,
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
