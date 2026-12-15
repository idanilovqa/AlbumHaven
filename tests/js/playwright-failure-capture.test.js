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

test('timed functional specs record their failure retry without page copies', () => {
  const traceOptions = require(path.join(repoRoot, 'scripts', 'playwright-trace-options.cjs'));
  assert.deepEqual(traceOptions.TIMED_FUNCTIONAL_FAILURE_TRACE, {
    mode: traceOptions.FAILURE_ONLY_TRACE,
    screenshots: true,
    snapshots: false,
    sources: true,
  });
  const specsDir = path.join(repoRoot, 'tests', 'e2e', 'specs');
  const timedSpecs = fs.readdirSync(specsDir).filter((name) => fs
    .readFileSync(path.join(specsDir, name), 'utf8')
    .includes('test.use({ trace: TIMED_FUNCTIONAL_FAILURE_TRACE });'));
  assert.ok(timedSpecs.length >= 17, timedSpecs.join(', '));
});

test('the functional shard rerun traces its one attempt, in each spec\'s own trace shape', () => {
  const optionsPath = path.join(repoRoot, 'scripts', 'playwright-trace-options.cjs');
  const previous = process.env.ALBUM_HAVEN_E2E_TRACE_RERUN;
  try {
    process.env.ALBUM_HAVEN_E2E_TRACE_RERUN = '1';
    delete require.cache[require.resolve(optionsPath)];
    const rerun = require(optionsPath);
    assert.equal(rerun.FAILURE_ONLY_TRACE, 'on');
    assert.deepEqual(rerun.TIMED_FUNCTIONAL_FAILURE_TRACE, { mode: 'on', screenshots: true, snapshots: false, sources: true });
    assert.equal(loadConfig('playwright.config.js').use.trace, 'on');
  } finally {
    if (previous === undefined) delete process.env.ALBUM_HAVEN_E2E_TRACE_RERUN;
    else process.env.ALBUM_HAVEN_E2E_TRACE_RERUN = previous;
    delete require.cache[require.resolve(optionsPath)];
    loadConfig('playwright.config.js');
  }
});
