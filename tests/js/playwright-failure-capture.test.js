const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const repoRoot = path.join(__dirname, '..', '..');
// The handover web test pairs with the phone's instrumented test; a web-only retry could not rejoin it.
const NO_RETRY_CONFIGS = new Set(['playwright.android-handover.config.js']);

function loadConfig(file) {
  const modulePath = path.join(repoRoot, file);
  delete require.cache[require.resolve(modulePath)];
  return require(modulePath);
}

const configFiles = fs.readdirSync(repoRoot).filter((name) => /^playwright\..*config\.js$/.test(name)).sort();

test('every Playwright config records a trace only for a failed test and never passes on a retry', () => {
  assert.ok(configFiles.length >= 11, configFiles.join(', '));
  for (const file of configFiles) {
    const config = loadConfig(file);
    const uses = [config.use || {}, ...(config.projects || []).map((project) => project.use || {})];
    for (const use of uses) {
      assert.ok(!use.video || use.video === 'off', `${file} records video`);
      assert.ok(['off', 'only-on-failure', undefined].includes(use.screenshot), `${file} screenshot ${use.screenshot}`);
    }
    if (NO_RETRY_CONFIGS.has(file)) {
      assert.equal(config.retries, 0, file);
      assert.equal(config.use.trace, 'retain-on-failure', file);
      continue;
    }
    assert.equal(config.retries, 1, file);
    assert.equal(config.failOnFlakyTests, true, file);
    assert.equal(config.use.trace, 'on-first-retry', file);
    assert.ok(uses.every((use) => use.trace === undefined || use.trace === 'on-first-retry'), file);
  }
});
