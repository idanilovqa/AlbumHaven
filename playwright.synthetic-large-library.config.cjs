const path = require('node:path');
const { defineConfig } = require('@playwright/test');
require('./tests/e2e/helpers/browserProfileFolder.cjs').installBrowserProfileFolder();
const {
  resolveBrowserProjectUse,
  resolveRuntimeFlags,
} = require('./scripts/playwright-runtime-flags.cjs');
const { assertManagedSyntheticLargeFixtureEnv } = require('./scripts/playwright-real-data-safety.cjs');
const { PERFORMANCE_FAILURE_TRACE } = require('./scripts/playwright-trace-options.cjs');

const runtimeFlags = resolveRuntimeFlags(process.argv.slice(2), process.env);
const isHeadless = runtimeFlags.headlessOverride ?? true;
const realAppPort = Number(process.env.PLAYWRIGHT_REAL_APP_PORT || runtimeFlags.realAppPort || 5001);
const providerPort = Number(process.env.PLAYWRIGHT_PROVIDER_PORT || realAppPort + 2);
const managedAppUrl = `http://127.0.0.1:${realAppPort}`;
const isInventoryDiscovery = process.env.ALBUM_HAVEN_PLAYWRIGHT_INVENTORY_DISCOVERY === '1'
  && process.argv.includes('--list');
const isManagedSyntheticLarge = !isInventoryDiscovery
  && process.env.PLAYWRIGHT_MANAGED_APP === '1';
if (!isInventoryDiscovery && !isManagedSyntheticLarge) {
  throw new Error('Synthetic-large Playwright requires runner-managed mode or explicit list-only inventory discovery.');
}
if (process.env.PLAYWRIGHT_SERVE_REAL_APP === '1') {
  throw new Error('Synthetic-large Playwright rejects the legacy real-app webServer mode.');
}
assertManagedSyntheticLargeFixtureEnv(process.env, {
  managedSyntheticLarge: isManagedSyntheticLarge,
  expectedFixtureProfile: 'synthetic-large-library',
});
const performanceReporterPath = path.join(__dirname, 'scripts', 'playwright-performance-reporter.cjs');
const finalResultReporterPath = path.join(__dirname, 'scripts', 'playwright-final-result-reporter.cjs');
const pairedSearchReporterPath = path.join(__dirname, 'scripts', 'paired-search-calibration-reporter.cjs');
const { FINAL_RESULT_NONCE_ENV } = require(finalResultReporterPath);
const finalResultReporterOptions = { nonce: String(process.env[FINAL_RESULT_NONCE_ENV] || '') };
delete process.env[FINAL_RESULT_NONCE_ENV];
const selectedBrowser = runtimeFlags.browser;
const browserProjectUse = resolveBrowserProjectUse(selectedBrowser);
const jsonOutputFile = String(process.env.PLAYWRIGHT_JSON_OUTPUT_FILE || '').trim();

module.exports = defineConfig({
  // On a GitHub pull request the default git diff capture shallow-fetches the base commit
  // into this checkout, cutting the history later merge-base steps read.
  captureGitInfo: { diff: false },
  metadata: {
    providerBaseURL: `http://127.0.0.1:${providerPort}`,
  },
  testDir: path.join(__dirname, 'tests', 'e2e', 'syntheticLargeLibrary'),
  outputDir: path.join(__dirname, 'test-results', 'playwright-artifacts', 'synthetic-large-library'),
  snapshotPathTemplate: `{testDir}/{testFileDir}/{testFileName}-snapshots/${selectedBrowser}/{arg}-{platform}{ext}`,
  timeout: 240000,
  workers: 1,
  expect: {
    timeout: 15000,
  },
  fullyParallel: false,
  reporter: [
    ['list'],
    [performanceReporterPath],
    [finalResultReporterPath, finalResultReporterOptions],
    [pairedSearchReporterPath],
    ...(jsonOutputFile ? [['json', { outputFile: jsonOutputFile }]] : []),
  ],
  use: {
    baseURL: managedAppUrl,
    headless: isHeadless,
    viewport: { width: 1440, height: 960 },
    trace: PERFORMANCE_FAILURE_TRACE,
    screenshot: 'off',
  },
  projects: [
    {
      name: 'synthetic-large-library',
      use: {
        ...browserProjectUse,
        launchOptions: {
          ...(browserProjectUse.launchOptions || {}),
          args: [
            ...(browserProjectUse.launchOptions?.args || []),
            '--enable-features=PerformanceMeasureMemory,CDPScreenshotNewSurface',
          ],
        },
      },
    },
  ],
  webServer: undefined,
});
