const { defineConfig } = require('@playwright/test');
const baseline = require('./playwright.mobile-layout.config.js');
module.exports = defineConfig({
  ...baseline,
  testDir: './tests/e2e/mobile-feedback',
  outputDir: './test-results/mobile-feedback',
  // JUnit, not JSON: Playwright's JSON report copies the web server's whole environment.
  reporter: [['list'], ['junit', { outputFile: 'test-results/mobile-feedback-results.xml' }]],
  webServer: { ...baseline.webServer, command: baseline.webServer.command + ' --extended-mobile-media' },
});
