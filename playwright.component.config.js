const fs = require('node:fs');
const path = require('node:path');
const { defineConfig } = require('@playwright/test');
require('./tests/e2e/helpers/browserProfileFolder.cjs').installBrowserProfileFolder();
const { FAILURE_ONLY_CAPTURE, FAILURE_ONLY_TRACE } = require('./scripts/playwright-trace-options.cjs');
const { CHROME_LAUNCH_ARGS } = require('./scripts/playwright-runtime-flags.cjs');
const { withTimesReporter } = require('./scripts/ci/playwright-times-reporter.cjs');

if (process.env.COMPONENT_COVERAGE_DIR) require('./tests/components/helpers/componentCoverage.js');

const chromeExecutable = String(process.env.PLAYWRIGHT_CHROME_EXECUTABLE || '').trim();
const componentRunId = String(process.env.PLAYWRIGHT_COMPONENT_RUN_ID || `pid-${process.pid}`)
  .replace(/[^a-zA-Z0-9_.-]+/g, '-');
const componentArtifactsRoot = path.join(__dirname, 'test-results', 'playwright-artifacts', 'components');
// The one shared Chrome has died mid-run (anchorJoinGeometry: "Target page, context or browser has been
// closed") with nothing saying why. Each worker's Chrome writes its log beside the run's output, which the CI
// uploads when a run fails; the run's output folder itself is emptied at the start of a run, so the log sits next to
// it. A crash dump is never written here: it holds process memory (ownedBrowserTest.cjs summarizes and deletes it).
const chromeDiagnosticsDir = path.join(componentArtifactsRoot, `${componentRunId}-chrome`);
fs.mkdirSync(chromeDiagnosticsDir, { recursive: true });
const chromeDiagnosticArgs = [
  '--enable-logging',
  '--v=0',
  `--log-file=${path.join(chromeDiagnosticsDir, `chrome-${process.pid}.log`)}`,
];

// These assert a limit on real elapsed time (a ratio between cycles, or milliseconds), so nothing else may compete
// for the machine: beside another worker's test they measure that test too. looseTracksNavigationCycles opened
// 3,000 rows in 166-199 ms for nine cycles and in 239-296 ms for the three that ran while the other worker drew
// looseTracksPerformance's 6,000 rows, with every node, listener, observer and timer count flat (PR Gates run
// 51516459140). A job runs the suite in two stages, as scripts/ci/run-node-tests.cjs does for the Node tests:
// PLAYWRIGHT_COMPONENT_STAGE=shared is the two-worker pass without these, =alone the one-worker pass of just
// these. Unset, one pass runs every spec, as the local gates do with --workers=1.
// The list is the CI planner's, which counts these files as one-worker time (tests/ci/ci-plan-constraints.json).
const WALL_CLOCK_SPECS = Object.freeze(
  require('./tests/ci/ci-plan-constraints.json').browser.components.alone.map((file) => `**/${file}`),
);
const stage = String(process.env.PLAYWRIGHT_COMPONENT_STAGE || '').trim();
if (!['', 'shared', 'alone'].includes(stage)) {
  throw new Error(`PLAYWRIGHT_COMPONENT_STAGE is "${stage}"; it is "shared", "alone" or unset.`);
}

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
  workers: stage === 'alone' ? 1 : 2,
  ...(stage === 'alone' ? { testMatch: WALL_CLOCK_SPECS } : {}),
  ...(stage === 'shared' ? { testIgnore: WALL_CLOCK_SPECS } : {}),
  fullyParallel: false,
  reporter: withTimesReporter([['list']], 'components'),
  use: {
    browserName: 'chromium',
    launchOptions: { ...(chromeExecutable ? { executablePath: chromeExecutable } : {}), args: [...CHROME_LAUNCH_ARGS, ...chromeDiagnosticArgs] },
    ...(chromeExecutable ? {} : { channel: 'chrome' }),
    headless: true,
    viewport: { width: 480, height: 640 },
    trace: FAILURE_ONLY_TRACE,
    screenshot: 'only-on-failure',
  },
});
