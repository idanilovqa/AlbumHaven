const os = require('node:os');
const path = require('node:path');
const { defineConfig } = require('@playwright/test');

// Component SDK specs (tests/component-sdk). Each worker runs its own fixture server, so the specs
// run fully parallel. Four default projects; tablet and palettes are opt-in per spec.
const chromeExecutable = String(process.env.PLAYWRIGHT_CHROME_EXECUTABLE || '').trim();
const runId = String(process.env.PLAYWRIGHT_COMPONENT_RUN_ID || `pid-${process.pid}`).replace(/[^a-zA-Z0-9_.-]+/g, '-');
const viewports = { desktop: { width: 1280, height: 800 }, phone: { width: 390, height: 844 } };

module.exports = defineConfig({
  testDir: path.join(__dirname, 'tests', 'component-sdk', 'specs'),
  outputDir: path.join(__dirname, 'test-results', 'playwright-artifacts', 'component-sdk', runId),
  snapshotPathTemplate: '{testDir}/{testFileDir}/{testFileName}-snapshots/{projectName}/{arg}-{platform}{ext}',
  timeout: 30000,
  fullyParallel: true,
  workers: process.env.CI ? 4 : Math.max(2, Math.min(6, os.availableParallelism() - 2)),
  reporter: [['list']],
  use: {
    browserName: 'chromium',
    ...(chromeExecutable ? { launchOptions: { executablePath: chromeExecutable } } : { channel: 'chrome' }),
    headless: true,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: ['light', 'dark'].flatMap((theme) => Object.entries(viewports).map(([device, viewport]) => ({
    name: `${theme}-${device}`,
    use: { theme, viewport, isMobile: device === 'phone', hasTouch: device === 'phone' },
  }))),
});
