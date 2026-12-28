const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

test('synthetic search enforces the owner-approved 500 ms boundary', async () => {
  const { performanceTimingBudget, evaluateTimingBudget, defineTimingBudget } =
    await import('../../tests/e2e/helpers/timingBudget.js');
  const budget = performanceTimingBudget('search-preview.syntheticFirstVisibleMs');
  assert.equal(budget.targetMaximum, 400);
  assert.equal(budget.graceMs, 100);
  assert.equal(budget.hardCeiling, 500);
  for (const [actual, status] of [[400, 'target-met'], [447, 'grace-used'],
    [500, 'grace-used'], [501, 'hard-fail']]) {
    assert.equal(evaluateTimingBudget(actual, budget).status, status);
  }
  assert.throws(() => defineTimingBudget({
    metricId: 'unrelated.metric', targetMaximum: 400, graceMs: 100, hardCeiling: 500,
  }), /grace/i);
});

test('the root HTML response enforces the owner-approved 200 ms boundary', async () => {
  const { performanceTimingBudget, evaluateTimingBudget, defineTimingBudget } =
    await import('../../tests/e2e/helpers/timingBudget.js');
  const budget = performanceTimingBudget('artist-tree-scroll-navigation.rootHtmlResponseMs');
  assert.equal(budget.targetMaximum, 150);
  assert.equal(budget.graceMs, 50);
  assert.equal(budget.hardCeiling, 200);
  for (const [actual, status] of [[150, 'target-met'], [151, 'grace-used'],
    [200, 'grace-used'], [201, 'hard-fail']]) {
    assert.equal(evaluateTimingBudget(actual, budget).status, status);
  }
  assert.throws(() => defineTimingBudget({
    metricId: 'unrelated.metric', targetMaximum: 150, graceMs: 50, hardCeiling: 200,
  }), /grace/i);
});

function listSpecFiles(root) {
  return fs.readdirSync(root, { withFileTypes: true }).flatMap((entry) => {
    const entryPath = path.join(root, entry.name);
    if (entry.isDirectory()) {
      return listSpecFiles(entryPath);
    }
    return entry.name.endsWith('.spec.js') ? [entryPath] : [];
  });
}

test('timing budgets use 200 ms grace below one second and 400 ms at or above one second', async () => {
  const {
    defaultPerformanceGraceMs,
    defineTimingBudget,
  } = await import('../../tests/e2e/helpers/timingBudget.js');

  assert.equal(defaultPerformanceGraceMs(999), 200);
  assert.equal(defaultPerformanceGraceMs(1000), 400);
  assert.deepEqual({ ...defineTimingBudget({ targetMaximum: 350 }) }, {
    targetMaximum: 350,
    graceMs: 200,
    hardCeiling: 550,
  });
  assert.deepEqual({ ...defineTimingBudget({ targetMaximum: 1000 }) }, {
    targetMaximum: 1000,
    graceMs: 400,
    hardCeiling: 1400,
  });
});

test('timing budgets preserve explicit owner-approved grace within 200-400 ms', async () => {
  const { defineTimingBudget } = await import('../../tests/e2e/helpers/timingBudget.js');

  assert.deepEqual({ ...defineTimingBudget({ targetMaximum: 1000, graceMs: 200 }) }, {
    targetMaximum: 1000,
    graceMs: 200,
    hardCeiling: 1200,
  });
  assert.throws(() => defineTimingBudget({ targetMaximum: 1000, graceMs: 199 }), /between 200 and 400 ms/);
  assert.throws(() => defineTimingBudget({ targetMaximum: 1000, graceMs: 401 }), /between 200 and 400 ms/);
});

test('cold Problematic Files API preserves the 1000 ms target and 1200 ms ceiling', async () => {
  const { defineTimingBudget, evaluateTimingBudget } = await import('../../tests/e2e/helpers/timingBudget.js');
  const metricId = 'utility-problematic-files-isolated-postgres.firstOpenProblematicApiMs';
  const contract = { metricId, targetMaximum: 1000, graceMs: 200, hardCeiling: 1200 };
  for (const contractName of ['local', 'ci']) {
    for (const [actual, status, passed] of [
      [1000, 'target-met', true], [1001, 'grace-used', true],
      [1200, 'grace-used', true], [1201, 'hard-fail', false],
    ]) {
      const result = evaluateTimingBudget(actual, { ...contract, contractName });
      assert.equal(result.status, status);
      assert.equal(result.passed, passed);
      assert.equal(result.metricId, metricId);
      assert.equal(result.contractName, contractName);
    }
  }
  assert.throws(
    () => defineTimingBudget({ ...contract, graceMs: 401 }),
    /grace|ceiling/i,
  );
});

test('timing results distinguish target met, grace used, and hard fail at exact boundaries', async () => {
  const {
    evaluateTimingBudget,
    formatTimingBudgetOutcome,
  } = await import('../../tests/e2e/helpers/timingBudget.js');
  const contract = {
    metricId: 'example.readyMs',
    contractName: 'ci',
    targetMaximum: 350,
    graceMs: 200,
  };

  const targetMet = evaluateTimingBudget(350, contract);
  const graceUsed = evaluateTimingBudget(550, contract);
  const hardFail = evaluateTimingBudget(550.01, contract);

  assert.equal(targetMet.status, 'target-met');
  assert.equal(targetMet.passed, true);
  assert.equal(targetMet.metricId, 'example.readyMs');
  assert.equal(targetMet.contractName, 'ci');
  assert.equal(graceUsed.status, 'grace-used');
  assert.equal(graceUsed.passed, true);
  assert.equal(hardFail.status, 'hard-fail');
  assert.equal(hardFail.passed, false);
  assert.match(formatTimingBudgetOutcome('All Artists selection', graceUsed), /^GRACE USED:/);
  assert.match(formatTimingBudgetOutcome('All Artists selection', hardFail), /^HARD FAIL:/);
});

test('timing results fail closed for invalid observations and contracts', async () => {
  const {
    defineTimingBudget,
    evaluateTimingBudget,
  } = await import('../../tests/e2e/helpers/timingBudget.js');

  for (const actual of [-0.01, undefined, null, '', Number.NaN, Number.POSITIVE_INFINITY]) {
    assert.equal(evaluateTimingBudget(actual, { targetMaximum: 350 }).status, 'hard-fail');
  }
  assert.throws(() => defineTimingBudget({ targetMaximum: -1 }), /finite non-negative/);
  assert.throws(() => defineTimingBudget({ targetMaximum: Number.NaN }), /finite non-negative/);
});

test('Playwright specs do not bypass the shared helper with direct millisecond upper-bound assertions', () => {
  const specsRoot = path.resolve(__dirname, '..', 'e2e');
  const forbidden = [];
  for (const specPath of listSpecFiles(specsRoot)) {
    const source = fs.readFileSync(specPath, 'utf8');
    const matches = source.matchAll(
      /expect\([\s\S]{0,160}?(?:elapsed|duration|timing|ready|[A-Za-z_$][\w$]*Ms)\b[\s\S]{0,160}?\)\.toBeLessThan(?:OrEqual)?\(/g,
    );
    for (const match of matches) {
      forbidden.push(`${path.relative(specsRoot, specPath)}: ${match[0].replace(/\s+/g, ' ')}`);
    }
  }
  assert.deepEqual(forbidden, []);
});

test('strict continuity budgets have no grace: the target is the hard ceiling', async () => {
  const {
    defineStrictContinuityBudget,
    evaluateTimingBudget,
    formatTimingBudgetOutcome,
  } = await import('../../tests/e2e/helpers/timingBudget.js');
  const limit = defineStrictContinuityBudget({ metricId: 'playback-cue-image.continuity.longestStillMs', targetMaximum: 500 });

  assert.deepEqual({ ...limit }, {
    metricId: 'playback-cue-image.continuity.longestStillMs',
    mode: 'strict-continuity',
    targetMaximum: 500,
    graceMs: 0,
    hardCeiling: 500,
  });
  for (const [actual, status, passed] of [[0, 'target-met', true], [500, 'target-met', true],
    [500.01, 'hard-fail', false], [700, 'hard-fail', false]]) {
    const outcome = evaluateTimingBudget(actual, limit);
    assert.equal(outcome.status, status);
    assert.equal(outcome.passed, passed);
    assert.equal(outcome.graceUsed, false);
    assert.equal(outcome.hardCeiling, 500);
  }
  for (const actual of [-1, undefined, null, '', Number.NaN]) {
    assert.equal(evaluateTimingBudget(actual, limit).status, 'hard-fail');
  }
  assert.match(formatTimingBudgetOutcome('Longest still', evaluateTimingBudget(501, limit)),
    /^HARD FAIL: .* above the 500 ms strict limit \(no grace\)\.$/);
});

test('strict continuity budgets reject grace, a separate ceiling, and page-ready metrics', async () => {
  const {
    defineStrictContinuityBudget,
    evaluateTimingBudget,
    performanceTimingBudget,
  } = await import('../../tests/e2e/helpers/timingBudget.js');
  const metricId = 'playback-cue-image.continuity.longestBufferingMs';

  for (const extra of [{ graceMs: 0 }, { graceMs: 200 }, { hardCeiling: 700 }, { mode: 'strict-continuity' }]) {
    assert.throws(() => defineStrictContinuityBudget({ metricId, targetMaximum: 500, ...extra }), /takes no/);
  }
  for (const badId of [undefined, 'playback-cue-image.longestStillMs', 'gallery.readyMs', 'x.continuity.readyCount']) {
    assert.throws(() => defineStrictContinuityBudget({ metricId: badId, targetMaximum: 500 }), /continuity/);
  }
  assert.throws(() => defineStrictContinuityBudget({ metricId, targetMaximum: -1 }), /finite non-negative/);
  // A strict contract altered to carry grace is refused rather than evaluated with it.
  const limit = defineStrictContinuityBudget({ metricId, targetMaximum: 2 * (1000 / 60) });
  for (const altered of [{ ...limit, graceMs: 200 }, { ...limit, hardCeiling: limit.targetMaximum + 200 }]) {
    assert.throws(() => evaluateTimingBudget(10, altered), /no grace/);
  }
  // Page-ready budgets from the performance-times contract keep their grace and never become strict.
  const pageReady = performanceTimingBudget('search-preview.syntheticFirstVisibleMs');
  assert.throws(() => evaluateTimingBudget(10, { ...pageReady, mode: 'strict-continuity', graceMs: 0,
    hardCeiling: pageReady.targetMaximum }), /continuity/);
});

test('a timing line always names what was measured: the label, or without one the budget\'s measure', async () => {
  const { defineStrictContinuityBudget, evaluateTimingBudget, formatTimingBudgetOutcome, expectTimingBudget } = await import('../../tests/e2e/helpers/timingBudget.js');
  const contract = { metricId: 'notification-history.drawerOpenMs', contractName: 'ci', targetMaximum: 350, graceMs: 200 };
  for (const actual of [100, 400, 900, undefined]) {
    const outcome = evaluateTimingBudget(actual, contract);
    assert.match(formatTimingBudgetOutcome(undefined, outcome), /^(TARGET MET|GRACE USED|HARD FAIL): notification-history\.drawerOpenMs took /);
    assert.match(formatTimingBudgetOutcome('', outcome), /: notification-history\.drawerOpenMs took /);
    assert.match(formatTimingBudgetOutcome('drawer open', outcome), /: drawer open took /);
    // A budget defined in a spec has no measure id; the line still reads as a sentence.
    const local = evaluateTimingBudget(actual, { targetMaximum: 0, graceMs: 200 });
    assert.match(formatTimingBudgetOutcome(undefined, local), /: the measured interaction took /);
    assert.match(formatTimingBudgetOutcome(undefined, evaluateTimingBudget(actual, defineStrictContinuityBudget({ metricId: 'x.continuity.gapMs', targetMaximum: 50 }))), /: x\.continuity\.gapMs took /);
  }
  const messages = [];
  const expect = (value, message) => { messages.push(message); return { toBeGreaterThanOrEqual() {}, toBeLessThanOrEqual() {} }; };
  expectTimingBudget(expect, 900, contract);
  assert.equal(messages.length, 2);
  for (const message of messages) assert.doesNotMatch(message, /undefined/);
});

test('the notification history case labels every timing it judges', () => {
  const spec = fs.readFileSync(path.join(__dirname, '../e2e/syntheticLargeLibrary/notificationHistoryPerformance.spec.js'), 'utf8');
  const calls = [...spec.matchAll(/expectTimingBudget\((expect(?:\.soft)?), ([^,]+), ([^,)]+)(, [^)]+)?\)/g)];
  assert.equal(calls.length, 16);
  for (const call of calls) assert.ok(call[4], `${call[0]} names what it measured`);
});
