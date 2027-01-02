const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const repoRoot = path.resolve(__dirname, '..', '..');
const authorityPath = path.join(repoRoot, 'scripts', 'performance-threshold-classification.cjs');

let authority = null;
let authorityLoadError = null;
try {
  authority = require(authorityPath);
} catch (error) {
  authorityLoadError = error;
}

test('a shared CommonJS authority owns performance threshold classification', () => {
  assert.equal(
    authorityLoadError,
    null,
    `Expected ${path.relative(repoRoot, authorityPath)} to load: ${authorityLoadError?.message}`,
  );
  assert.equal(typeof authority?.classifyPerformanceThreshold, 'function');
  assert.deepEqual(authority?.PERFORMANCE_THRESHOLD_STATUS, {
    TARGET_MET: 'target-met',
    GRACE_USED: 'grace-used',
    HARD_FAIL: 'hard-fail',
    UNCALIBRATED: 'uncalibrated',
  });
});

test('millisecond observations classify exact target and hard-ceiling boundaries', {
  skip: !authority,
}, () => {
  const classify = authority.classifyPerformanceThreshold;
  const contract = { units: 'ms', targetMaximum: 350, hardCeiling: 550 };

  assert.equal(classify({ ...contract, actual: 350 }).performanceStatus, 'target-met');
  assert.equal(classify({ ...contract, actual: 350 }).passed, true);
  assert.equal(classify({ ...contract, actual: 350.01 }).performanceStatus, 'grace-used');
  assert.equal(classify({ ...contract, actual: 550 }).performanceStatus, 'grace-used');
  assert.equal(classify({ ...contract, actual: 550 }).passed, true);
  assert.equal(classify({ ...contract, actual: 550.01 }).performanceStatus, 'hard-fail');
  assert.equal(classify({ ...contract, actual: 550.01 }).passed, false);
});

test('invalid observations and contradictory threshold contracts fail closed', {
  skip: !authority,
}, () => {
  const classify = authority.classifyPerformanceThreshold;
  const base = { units: 'ms', targetMaximum: 350, hardCeiling: 550 };

  for (const actual of [null, undefined, '', -0.01, Number.NaN, Number.POSITIVE_INFINITY]) {
    const result = classify({ ...base, actual });
    assert.equal(result.performanceStatus, 'hard-fail');
    assert.equal(result.passed, false);
  }

  for (const contract of [
    { units: 'ms', targetMaximum: -1, hardCeiling: 550, actual: 10 },
    { units: 'ms', targetMaximum: 350, hardCeiling: -1, actual: 10 },
    { units: 'ms', targetMaximum: Number.NaN, hardCeiling: 550, actual: 10 },
    { units: 'ms', targetMaximum: 350, hardCeiling: Number.POSITIVE_INFINITY, actual: 10 },
    { units: 'ms', targetMaximum: 551, hardCeiling: 550, actual: 10 },
  ]) {
    const result = classify(contract);
    assert.equal(result.performanceStatus, 'hard-fail');
    assert.equal(result.passed, false);
  }
});

test('contradictory reported pass and status evidence is never trusted', {
  skip: !authority,
}, () => {
  const classify = authority.classifyPerformanceThreshold;
  const base = { units: 'ms', targetMaximum: 350, hardCeiling: 550 };

  for (const evidence of [
    { actual: 551, reportedPassed: true, reportedStatus: 'target-met' },
    { actual: 400, reportedPassed: true, reportedStatus: 'target-met' },
    { actual: 300, reportedPassed: false, reportedStatus: 'hard-fail' },
    { actual: 300, reportedPassed: true, reportedStatus: 'grace-used' },
  ]) {
    const result = classify({ ...base, ...evidence });
    assert.equal(result.performanceStatus, 'hard-fail');
    assert.equal(result.passed, false);
    assert.equal(result.evidenceConsistent, false);
  }
});

test('non-millisecond ceiling contracts remain supported', {
  skip: !authority,
}, () => {
  const classify = authority.classifyPerformanceThreshold;

  assert.equal(classify({ units: 'bytes', actual: 1024, hardCeiling: 1024 }).performanceStatus, 'target-met');
  assert.equal(classify({ units: 'bytes', actual: 1024, hardCeiling: 1024 }).passed, true);
  assert.equal(classify({ units: 'bytes', actual: 1025, hardCeiling: 1024 }).performanceStatus, 'hard-fail');
  assert.equal(classify({ units: 'bytes', actual: 1025, hardCeiling: 1024 }).passed, false);

  const memorySampleWindow = classify({
    units: 'bytes',
    actual: 1025,
    hardCeiling: 1024,
    reportedPassed: true,
    reportedStatus: 'hard-fail',
    classificationPolicy: 'all-artists-return-memory-sample-window',
    sampleCount: 3,
    overThresholdCount: 1,
    failingSampleCount: 2,
  });
  assert.equal(memorySampleWindow.performanceStatus, 'hard-fail');
  assert.equal(memorySampleWindow.thresholdPassed, false);
  assert.equal(memorySampleWindow.policyPassed, true);
  assert.equal(memorySampleWindow.passed, true);
});

test('classification accepts only the current millisecond and byte units', {
  skip: !authority,
}, () => {
  const classify = authority.classifyPerformanceThreshold;
  for (const units of [undefined, null, '', 'seconds', 'kilobytes', 'MS', 'Bytes']) {
    const result = classify({ units, actual: 10, targetMaximum: 10, hardCeiling: 20 });
    assert.equal(result.performanceStatus, 'hard-fail');
    assert.equal(result.passed, false);
    assert.equal(result.evidenceConsistent, false);

    const uncalibrated = classify({
      units,
      actual: 10,
      targetMaximum: null,
      hardCeiling: null,
      calibrationState: 'uncalibrated',
      blocking: false,
      processPassed: true,
    });
    assert.equal(uncalibrated.performanceStatus, 'hard-fail');
    assert.equal(uncalibrated.passed, false);
    assert.equal(uncalibrated.evidenceConsistent, false);
  }

  assert.equal(classify({ units: 'ms', actual: 10, targetMaximum: 10, hardCeiling: 20 }).passed, true);
  assert.equal(classify({ units: 'bytes', actual: 10, hardCeiling: 20 }).passed, true);
});

test('uncalibrated null thresholds are visible and nonblocking only under explicit policy', {
  skip: !authority,
}, () => {
  const classify = authority.classifyPerformanceThreshold;
  const uncalibrated = {
    units: 'ms',
    actual: 123,
    targetMaximum: null,
    graceMs: null,
    hardCeiling: null,
    calibrationState: 'uncalibrated',
  };

  const advisory = classify({ ...uncalibrated, blocking: false, processPassed: true });
  assert.equal(advisory.performanceStatus, 'uncalibrated');
  assert.equal(advisory.thresholdPassed, null);
  assert.equal(advisory.passed, true);

  const declaredGrace = classify({
    ...uncalibrated,
    graceMs: 200,
    blocking: false,
    processPassed: true,
  });
  assert.equal(declaredGrace.performanceStatus, 'hard-fail');
  assert.equal(declaredGrace.passed, false);

  const blocking = classify({ ...uncalibrated, blocking: true, processPassed: true });
  assert.equal(blocking.performanceStatus, 'uncalibrated');
  assert.equal(blocking.thresholdPassed, null);
  assert.equal(blocking.passed, false);

  const failedProcess = classify({ ...uncalibrated, blocking: false, processPassed: false });
  assert.equal(failedProcess.performanceStatus, 'uncalibrated');
  assert.equal(failedProcess.thresholdPassed, null);
  assert.equal(failedProcess.passed, false);
});

test('runner keeps all-attempt aggregation while reporter keeps majority aggregation', () => {
  const runner = require('../../scripts/run-performance-playwright.cjs')._private;
  const reporter = require('../../scripts/playwright-performance-reporter.cjs')._private;
  const results = [500, 500, 551].map((actual) => ({
    key: 'selectionMs',
    checkpointKey: 'selection',
    units: 'ms',
    actual,
    targetMaximum: 350,
    graceMs: 200,
    allowedMaximum: 550,
    passed: actual <= 550,
    performanceStatus: actual <= 550 ? 'grace-used' : 'hard-fail',
  }));
  const runnerSummary = runner.buildAggregatedThresholdEvaluation(results.map((result) => ({
    status: 0,
    validationResults: [result],
  })));
  const reporterSummary = reporter.buildVerificationMetricSummary(results.map((result) => ({
    benchmarkValidation: { results: [result] },
  })));

  assert.equal(runnerSummary.requiredPassCount, 3);
  assert.equal(runnerSummary.metrics[0].passCount, 2);
  assert.equal(runnerSummary.passed, false);
  assert.equal(reporterSummary.requiredPassCount, 2);
  assert.equal(reporterSummary.metrics[0].passCount, 2);
  assert.equal(reporterSummary.passed, true);
});

test('cold API 1200 ms ceiling retains identity through raw and aggregate classification', () => {
  const runner = require('../../scripts/run-performance-playwright.cjs')._private;
  const reporter = require('../../scripts/playwright-performance-reporter.cjs')._private;
  const metricId = 'utility-problematic-files-isolated-postgres.firstOpenProblematicApiMs';
  const row = {
    metricId, key: 'firstOpenProblematicApiMs', checkpointKey: 'problematic-files-cold-api',
    units: 'ms', actual: 1154, targetMaximum: 1000, graceMs: 200,
    hardCeiling: 1200, allowedMaximum: 1200, passed: true, performanceStatus: 'grace-used',
  };
  for (const [actual, performanceStatus, passed] of [
    [1000, 'target-met', true], [1001, 'grace-used', true],
    [1200, 'grace-used', true], [1201, 'hard-fail', false],
  ]) {
    const result = authority.classifyPerformanceThreshold({ ...row, actual });
    assert.equal(result.performanceStatus, performanceStatus);
    assert.equal(result.passed, passed);
  }
  const summarized = reporter.summarizeBenchmarkValidation({ results: [row] }, true);
  assert.equal(summarized.results[0].metricId, metricId);
  assert.equal(summarized.results[0].performanceStatus, 'grace-used');
  assert.equal(summarized.results[0].passed, true);
  const aggregators = [
    rows => runner.buildAggregatedThresholdEvaluation(rows.map(result => ({ status: 0, validationResults: [result] }))),
    rows => reporter.buildVerificationMetricSummary(rows.map(result => ({ status: 'passed', benchmarkValidation: { results: [result] } }))),
  ];
  for (const aggregate of aggregators) {
    const result = aggregate([row, row, row]);
    assert.equal(result.passed, true);
    assert.equal(result.metrics[0].metricId, metricId);
    assert.equal(result.metrics[0].medianActual, 1154);
    assert.equal(result.metrics[0].performanceStatus, 'grace-used');
    assert.equal(aggregate([row, { ...row, metricId: 'other.ready' }, row]).passed, false);
    for (const override of [
      { targetMaximum: 999 },
      { graceMs: 201 },
      { hardCeiling: 1201, allowedMaximum: 1201 },
    ]) {
      const invalid = { ...row, ...override };
      assert.equal(authority.classifyPerformanceThreshold(invalid).passed, false);
      assert.equal(reporter.summarizeBenchmarkValidation({ results: [invalid] }, true).results[0].passed, false);
      assert.equal(aggregate([invalid]).passed, false);
    }
  }
});

test('Problematic Files initial readiness classifies 1200 ms as grace-used and 1201 ms as hard-fail', () => {
  const row = {
    metricId: 'utility-problematic-files-isolated-postgres.problematicReadyMs',
    key: 'problematicReadyMs',
    units: 'ms',
    targetMaximum: 1000,
    graceMs: 200,
    hardCeiling: 1200,
    allowedMaximum: 1200,
  };
  for (const [actual, performanceStatus, passed] of [
    [1000, 'target-met', true],
    [1001, 'grace-used', true],
    [1200, 'grace-used', true],
    [1201, 'hard-fail', false],
  ]) {
    const result = authority.classifyPerformanceThreshold({ ...row, actual });
    assert.equal(result.performanceStatus, performanceStatus);
    assert.equal(result.passed, passed);
  }
});

test('timing helper, runner, and reporter delegate to the shared authority', () => {
  const consumerPaths = [
    'tests/e2e/helpers/timingBudget.js',
    'scripts/run-performance-playwright.cjs',
    'scripts/playwright-performance-reporter.cjs',
  ];
  const sources = Object.fromEntries(consumerPaths.map((relativePath) => [
    relativePath,
    fs.readFileSync(path.join(repoRoot, relativePath), 'utf8'),
  ]));

  for (const [relativePath, source] of Object.entries(sources)) {
    assert.match(
      source,
      /performance-threshold-classification\.cjs/,
      `${relativePath} must import the shared threshold authority`,
    );
    assert.match(
      source,
      /classifyPerformanceThreshold/,
      `${relativePath} must delegate observation classification`,
    );
  }

  const duplicateClassification = /medianActual\s*<=\s*(?:entry|metric)\.(?:targetMaximum|allowedMaximum)/;
  assert.doesNotMatch(sources['scripts/run-performance-playwright.cjs'], duplicateClassification);
  assert.doesNotMatch(sources['scripts/playwright-performance-reporter.cjs'], duplicateClassification);
});

test('the All Artists memory result emits its explicit sample-window policy evidence', () => {
  const source = fs.readFileSync(
    path.join(repoRoot, 'tests/e2e/helpers/syntheticPerformanceBenchmark.js'),
    'utf8',
  );
  for (const field of [
    'all-artists-return-memory-sample-window',
    'sampleCount',
    'overThresholdCount',
    'failingSampleCount',
    'thresholdPassed',
    'policyPassed',
  ]) {
    assert.match(source, new RegExp(field), `All Artists return-memory evidence must include ${field}`);
  }
});

// A "ci" ceiling follows the recorded maximum (tests/ci/performance-limit-rules.json), so its grace may be far
// under the 200 ms the "local" contract keeps.
test('a ci contract classifies with a grace under 200 ms; a local one with that grace fails closed', () => {
  const contract = { metricId: 'example.readyMs', units: 'ms', targetMaximum: 15, graceMs: 46, hardCeiling: 61 };
  const status = (contractName, actual) => authority
    .classifyPerformanceThreshold({ ...contract, contractName, actual }).performanceStatus;
  assert.equal(status('ci', 15), 'target-met');
  assert.equal(status('ci', 61), 'grace-used');
  assert.equal(status('ci', 62), 'hard-fail');
  assert.equal(authority.classifyPerformanceThreshold({ ...contract, contractName: 'ci', actual: 61 }).passed, true);
  assert.equal(authority.classifyPerformanceThreshold({ ...contract, contractName: 'local', actual: 15 }).passed, false);
  assert.equal(authority.classifyPerformanceThreshold({ ...contract, actual: 15 }).passed, false);
  assert.equal(authority.classifyPerformanceThreshold({ ...contract, contractName: 'ci', graceMs: 0, hardCeiling: 15, actual: 15 }).passed, false);
  // And over 400 ms for a slow measure.
  const slow = { metricId: 'example.scanMs', units: 'ms', targetMaximum: 1250, graceMs: 565, hardCeiling: 1815, actual: 1300 };
  assert.equal(authority.classifyPerformanceThreshold({ ...slow, contractName: 'ci' }).performanceStatus, 'grace-used');
  assert.equal(authority.classifyPerformanceThreshold({ ...slow, contractName: 'local' }).passed, false);
});

// The same small-grace "ci" budget through every place that classifies a result: the Playwright-side evaluator,
// the reporter's summary and both aggregations. A row that names no contract keeps the local grace band.
test('a ci result with a grace under 200 ms keeps its classification through evaluator, reporter and runner', async () => {
  const runner = require('../../scripts/run-performance-playwright.cjs')._private;
  const reporter = require('../../scripts/playwright-performance-reporter.cjs')._private;
  const { evaluateTimingBudget } = await import('../../tests/e2e/helpers/timingBudget.js');
  const budget = { metricId: 'example.readyMs', contractName: 'ci', targetMaximum: 15, graceMs: 46, hardCeiling: 61 };
  for (const [actual, status, passed] of [[15, 'target-met', true], [61, 'grace-used', true], [62, 'hard-fail', false]]) {
    const outcome = evaluateTimingBudget(actual, budget);
    assert.equal(outcome.status, status);
    assert.equal(outcome.passed, passed);
    assert.equal(outcome.hardCeiling, 61);
  }
  assert.throws(() => evaluateTimingBudget(15, { ...budget, contractName: 'local' }), /grace/i);
  assert.throws(() => evaluateTimingBudget(15, { ...budget, contractName: undefined }), /grace/i);

  const row = {
    ...budget, key: 'readyMs', checkpointKey: 'ready', units: 'ms', actual: 40,
    allowedMaximum: 61, passed: true, performanceStatus: 'grace-used',
  };
  const summarized = reporter.summarizeBenchmarkValidation({ results: [row] }, true);
  assert.equal(summarized.results[0].performanceStatus, 'grace-used');
  assert.equal(summarized.results[0].passed, true);
  const aggregators = [
    (rows) => runner.buildAggregatedThresholdEvaluation(rows.map((result) => ({ status: 0, validationResults: [result] }))),
    (rows) => reporter.buildVerificationMetricSummary(rows.map((result) => ({ status: 'passed', benchmarkValidation: { results: [result] } }))),
  ];
  // The reporter stores summarized rows on its manifest entries and aggregates and re-summarizes those, so a
  // summarized row still names its contract.
  const stored = summarized.results[0];
  assert.equal(stored.contractName, 'ci');
  assert.equal(reporter.summarizeBenchmarkValidation({ results: [stored] }, true).results[0].performanceStatus, 'grace-used');
  const fromStored = aggregators[1]([stored, stored, stored]);
  assert.equal(fromStored.passed, true);
  assert.equal(fromStored.metrics[0].performanceStatus, 'grace-used');
  for (const aggregate of aggregators) {
    const result = aggregate([row, row, row]);
    assert.equal(result.passed, true);
    assert.equal(result.metrics[0].performanceStatus, 'grace-used');
    assert.equal(aggregate([{ ...row, contractName: 'local' }]).passed, false);
    assert.equal(aggregate([{ ...row, actual: 62, passed: false, performanceStatus: 'hard-fail' }]).passed, false);
  }
});
