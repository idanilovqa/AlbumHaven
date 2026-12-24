const fs = require('node:fs');
const path = require('node:path');
const { defineConfig } = require('@playwright/test');
const { FAILURE_ONLY_CAPTURE, FAILURE_ONLY_TRACE } = require('./scripts/playwright-trace-options.cjs');
const { withTimesReporter } = require('./scripts/ci/playwright-times-reporter.cjs');

if (process.env.COMPONENT_COVERAGE_DIR) require('./tests/components/helpers/componentCoverage.js');

const chromeExecutable = String(process.env.PLAYWRIGHT_CHROME_EXECUTABLE || '').trim();
const componentRunId = String(process.env.PLAYWRIGHT_COMPONENT_RUN_ID || `pid-${process.pid}`)
  .replace(/[^a-zA-Z0-9_.-]+/g, '-');
const componentArtifactsRoot = path.join(__dirname, 'test-results', 'playwright-artifacts', 'components');
// The one shared Chrome has died mid-run (anchorJoinGeometry: "Target page, context or browser has been
// closed") with nothing saying why: its profile, crash reports included, is deleted with it. Each worker's
// Chrome writes its log and crash dumps beside the run's output, which the CI uploads when a run fails.
// The run's output folder itself is emptied at the start of a run, so these sit next to it.
const chromeDiagnosticsDir = path.join(componentArtifactsRoot, `${componentRunId}-chrome`);
fs.mkdirSync(path.join(chromeDiagnosticsDir, 'crash-dumps'), { recursive: true });
const chromeDiagnosticArgs = [
  '--enable-logging',
  '--v=0',
  `--log-file=${path.join(chromeDiagnosticsDir, `chrome-${process.pid}.log`)}`,
  `--crash-dumps-dir=${path.join(chromeDiagnosticsDir, 'crash-dumps')}`,
];

// A spec title tagged @matrix runs once per look instead of once. mountTheme and mountViewport are the component
// SDK's options (tests/components/sdk).
const matrixProjects = ['light', 'dark'].flatMap(mountTheme => ['desktop', 'phone'].map(mountViewport => ({
  name: `${mountTheme}-${mountViewport}`, grep: /@matrix/, use: { mountTheme, mountViewport },
})));

module.exports = defineConfig({
  // On a GitHub pull request the default git diff capture shallow-fetches the base commit
  // into this checkout, cutting the history later merge-base steps read.
  captureGitInfo: { diff: false },
  testDir: path.join(__dirname, 'tests', 'components'),
  outputDir: path.join(componentArtifactsRoot, componentRunId),
  snapshotPathTemplate: '{testDir}/{testFileDir}/{testFileName}-snapshots/{projectName}/{arg}-{platform}{ext}',
  timeout: 30000,
  ...FAILURE_ONLY_CAPTURE,
  // Each worker runs whole spec files in its own browser, and no spec shares state outside its page (P9-CI-025-03).
  // Two, not more: the runner has four cores, some specs assert real timing, and the longest file
  // (artistTreeFoldCardSharpness, 167 s) sets the floor of its shard, so a third worker saves it nothing.
  workers: 2,
  fullyParallel: false,
  reporter: withTimesReporter([['list']], 'components'),
  projects: [{ name: '', grepInvert: /@matrix/ }, ...matrixProjects],
  use: {
    browserName: 'chromium',
    launchOptions: { ...(chromeExecutable ? { executablePath: chromeExecutable } : {}), args: chromeDiagnosticArgs },
    ...(chromeExecutable ? {} : { channel: 'chrome' }),
    headless: true,
    viewport: { width: 480, height: 640 },
    trace: FAILURE_ONLY_TRACE,
    screenshot: 'only-on-failure',
  },
});
