const fs = require('node:fs');
const path = require('node:path');
const { defineConfig } = require('@playwright/test');
const { FAILURE_ONLY_CAPTURE, FAILURE_ONLY_TRACE } = require('./scripts/playwright-trace-options.cjs');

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

module.exports = defineConfig({
  // On a GitHub pull request the default git diff capture shallow-fetches the base commit
  // into this checkout, cutting the history later merge-base steps read.
  captureGitInfo: { diff: false },
  testDir: path.join(__dirname, 'tests', 'components'),
  outputDir: path.join(componentArtifactsRoot, componentRunId),
  snapshotPathTemplate: '{testDir}/{testFileDir}/{testFileName}-snapshots/{projectName}/{arg}-{platform}{ext}',
  timeout: 30000,
  ...FAILURE_ONLY_CAPTURE,
  workers: 1,
  fullyParallel: false,
  reporter: [['list']],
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
