const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { PERFORMANCE_TARGETS, _private } = require('../../scripts/run-performance-playwright.cjs');

const repoRoot = path.join(__dirname, '..', '..');
const table = JSON.parse(fs.readFileSync(path.join(repoRoot, 'tests', 'ci', 'performance-test-timeouts.json'), 'utf8'));

test('every performance target has a measured timeout derived by the documented headroom', () => {
  assert.deepEqual(Object.keys(table.targets).sort(), Object.keys(PERFORMANCE_TARGETS).sort());
  for (const [name, entry] of Object.entries(table.targets)) {
    if (entry.unmeasured) continue;
    const headroomMs = Math.ceil(Math.max(2 * entry.observedMaxMs, entry.observedMaxMs + 60000) / 30000) * 30000;
    assert.equal(entry.timeoutMs, Math.min(entry.previousTimeoutMs, headroomMs), name);
    assert.ok(entry.samples >= 28, `${name} needs at least 28 measured samples`);
    assert.ok(entry.timeoutMs > entry.observedMaxMs, name);
  }
});

test('an unmeasured target keeps the default hang limit, and its budgets apply from its first run', () => {
  const budgets = JSON.parse(fs.readFileSync(path.join(repoRoot, 'tests', 'ci', 'performance-times.json'), 'utf8'));
  const defaultMs = _private.resolveAttemptTimeoutMs();
  for (const [name, entry] of Object.entries(table.targets).filter(([, { unmeasured }]) => unmeasured !== undefined)) {
    assert.deepEqual(Object.keys(entry).sort(), ['samples', 'timeoutMs', 'unmeasured'], name);
    assert.equal(entry.unmeasured, true, name);
    assert.equal(entry.timeoutMs, defaultMs, name);
    assert.ok(Number.isInteger(entry.samples) && entry.samples >= 0 && entry.samples < 28, `${name} has enough samples for the formula`);
    assert.equal(_private.resolveMeasuredTestTimeoutMs([PERFORMANCE_TARGETS[name]]), defaultMs, name);
    const limits = Object.entries(budgets).filter(([metric]) => metric.startsWith(`${name}.`));
    assert.ok(limits.length > 0, `${name} needs its budgets in performance-times.json`);
    for (const [metric, contracts] of limits) {
      assert.ok(contracts.local.hardCeilingMs > 0 && contracts.ci.hardCeilingMs > 0, metric);
    }
  }
});

test('a run names each unmeasured target in its log and job summary, and no measured one', (t) => {
  const summary = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'unmeasured-timeouts-')), 'summary.md');
  t.after(() => fs.rmSync(path.dirname(summary), { recursive: true, force: true }));
  const previous = process.env.GITHUB_STEP_SUMMARY;
  process.env.GITHUB_STEP_SUMMARY = summary;
  t.after(() => {
    if (previous === undefined) delete process.env.GITHUB_STEP_SUMMARY;
    else process.env.GITHUB_STEP_SUMMARY = previous;
  });
  const log = t.mock.method(console, 'log', () => {});
  const lines = Object.entries(table.targets).filter(([, entry]) => entry.unmeasured)
    .map(([name]) => `[performance-timeout] ${name} unmeasured: default 240000 ms`);
  _private.announceUnmeasuredTimeouts(Object.keys(table.targets).map((name) => PERFORMANCE_TARGETS[name]));
  assert.deepEqual(log.mock.calls.map((call) => call.arguments[0]), lines);
  assert.equal(fs.existsSync(summary) ? fs.readFileSync(summary, 'utf8') : '', lines.map((line) => `- ${line}\n`).join(''));
});

test('the shard flag selects the measured timeout and tells specs to yield to it', () => {
  const options = _private.parseCliArgs(['--test=edit-tags-split-merge', '--prepared-fixture', '--measured-test-timeouts']);
  const target = PERFORMANCE_TARGETS['edit-tags-split-merge'];
  assert.equal(options.measuredTestTimeouts, true);
  assert.equal(_private.resolveAttemptTimeoutMs(options, [target]), table.targets['edit-tags-split-merge'].timeoutMs);
  assert.ok(_private.buildRunnerArgs(options).includes(`--timeout=${table.targets['edit-tags-split-merge'].timeoutMs}`));
  assert.equal(
    _private.resolveMeasuredTestTimeoutMs([target, PERFORMANCE_TARGETS['cold-start']]),
    table.targets['cold-start'].timeoutMs,
  );
});

test('runs without the shard flag keep the default timeout, and an explicit timeout still wins', () => {
  const target = PERFORMANCE_TARGETS['all-artists'];
  assert.equal(_private.resolveAttemptTimeoutMs(_private.parseCliArgs(['--test=all-artists']), [target]), 240000);
  assert.equal(_private.resolveAttemptTimeoutMs({ measuredTestTimeouts: true, testTimeoutMs: 5000 }, [target]), 5000);
});

test('a target without a measured timeout fails instead of falling back silently', () => {
  assert.throws(
    () => _private.resolveMeasuredTestTimeoutMs([{ kind: 'synthetic', specPath: 'tests/e2e/unknown.spec.js', aliasNames: [] }]),
    /No measured test timeout for performance target tests\/e2e\/unknown\.spec\.js/,
  );
});

test('a spec timeout yields only to a measured shard timeout', async () => {
  const { performanceTestTimeout } = await import(
    pathToFileURL(path.join(repoRoot, 'tests', 'e2e', 'helpers', 'performanceTestTimeout.js')).href
  );
  assert.equal(performanceTestTimeout(900000, {}), 900000);
  assert.equal(performanceTestTimeout(900000, { PLAYWRIGHT_PERFORMANCE_MEASURED_TIMEOUT_MS: '120000' }), 120000);
  assert.equal(performanceTestTimeout(900000, { PLAYWRIGHT_PERFORMANCE_MEASURED_TIMEOUT_MS: 'x' }), 900000);
});

test('a piece of a split target runs under its target\'s measured timeout', () => {
  const piece = _private.resolvePerformanceTarget('artist-tree-scroll-navigation#back-and-scroll');
  assert.equal(_private.resolveMeasuredTestTimeoutMs([piece]), table.targets['artist-tree-scroll-navigation'].timeoutMs);
});
