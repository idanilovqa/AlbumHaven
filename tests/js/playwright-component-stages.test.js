const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const ROOT = path.resolve(__dirname, '..', '..');
const RUN_ID = `component-stages-test-${process.pid}`;
const PRINT_CONFIG = "const config = require('./playwright.component.config.js');"
  + 'console.log(JSON.stringify({ workers: config.workers, testMatch: config.testMatch ?? null, testIgnore: config.testIgnore ?? null }));';

// The config reads its stage when it loads, so each stage loads it in its own process.
function loadConfig(stage) {
  const env = { ...process.env, PLAYWRIGHT_COMPONENT_RUN_ID: RUN_ID };
  delete env.PLAYWRIGHT_COMPONENT_STAGE;
  if (stage !== undefined) env.PLAYWRIGHT_COMPONENT_STAGE = stage;
  return spawnSync(process.execPath, ['-e', PRINT_CONFIG], { cwd: ROOT, env, encoding: 'utf8' });
}

test.after(() => {
  // Loading the config creates its Chrome diagnostics folder.
  fs.rmSync(path.join(ROOT, 'test-results', 'playwright-artifacts', 'components', `${RUN_ID}-chrome`), { recursive: true, force: true });
});

test('without a stage one pass runs every component spec on two workers', () => {
  assert.deepEqual(JSON.parse(loadConfig().stdout), { workers: 2, testMatch: null, testIgnore: null });
});

test('the alone stage runs exactly the specs the shared stage leaves out, on one worker', () => {
  const shared = JSON.parse(loadConfig('shared').stdout);
  const alone = JSON.parse(loadConfig('alone').stdout);
  assert.equal(shared.workers, 2);
  assert.equal(shared.testMatch, null);
  assert.equal(alone.workers, 1);
  assert.equal(alone.testIgnore, null);
  assert.deepEqual(alone.testMatch, shared.testIgnore);
  assert.ok(alone.testMatch.length > 0);
  for (const spec of alone.testMatch) {
    assert.match(spec, /^\*\*\/tests\/components\/[A-Za-z]+\.spec\.js$/);
    assert.ok(fs.existsSync(path.join(ROOT, spec.slice('**/'.length))), `${spec} names no spec file`);
  }
});

test('the Loose Tracks cycle timing and the 6,000-row render it was measured beside both run alone', () => {
  const alone = JSON.parse(loadConfig('alone').stdout).testMatch.map((spec) => path.basename(spec));
  assert.ok(alone.includes('looseTracksNavigationCycles.spec.js'));
  assert.ok(alone.includes('looseTracksPerformance.spec.js'));
});

test('an unknown stage stops the run instead of running every spec', () => {
  const result = loadConfig('serial');
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /PLAYWRIGHT_COMPONENT_STAGE is "serial"/);
});

test('the alone specs are the ones the CI planner counts as one-worker time', () => {
  const { alone } = require('../ci/ci-plan-constraints.json').browser.components;
  assert.deepEqual(JSON.parse(loadConfig('alone').stdout).testMatch, alone.map((file) => `**/${file}`));
});
