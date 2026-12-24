const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');

const recorded = require('../../scripts/ci/performance-recorded-maxima.cjs');
const timesContract = require('../../scripts/performance-times-contract.cjs');

const readJson = (file) => JSON.parse(fs.readFileSync(file, 'utf8'));
const RULES = { margin: 1.5, minimumRoomMs: 50, minimumRuns: 2 };
const budget = (hardCeilingMs) => ({ ci: { targetMs: hardCeilingMs - 200, graceMs: 200, hardCeilingMs } });

test('a run counts by its slowest passing value, and an excluded run does not count for its measure', () => {
  const maxima = recorded.maximaFromRuns({
    1: [{ metricId: 'a.openMs', actual: 100.04 }, { metricId: 'a.openMs', actual: 140.26 }, { metricId: 'b.closeMs', actual: 30 }],
    2: [{ metricId: 'a.openMs', actual: 120 }, { metricId: 'b.closeMs', actual: 900 }],
  }, { excludedRuns: { 'b.closeMs': { runs: ['2'], reason: 'a regression period' } } });
  assert.deepEqual(maxima, {
    'a.openMs': { values: { 1: 140.3, 2: 120 }, maximumMs: 140.3 },
    'b.closeMs': { values: { 1: 30 }, maximumMs: 30 },
  });
});

test('a ceiling may be the margin times the recorded maximum, and at least the minimum room above it', () => {
  assert.equal(recorded.allowedCeilingMs(1000, RULES), 1500);
  assert.equal(recorded.allowedCeilingMs(11, RULES), 61);
  assert.equal(recorded.allowedCeilingMs(100.5, RULES), 151);
});

test('a ceiling above its limit is named, widest first; one at its limit passes', () => {
  const maxima = { measures: {
    'a.openMs': { values: { 1: 400, 2: 380 }, maximumMs: 400 },
    'b.closeMs': { values: { 1: 10, 2: 11 }, maximumMs: 11 },
    'c.readyMs': { values: { 1: 800, 2: 790 }, maximumMs: 800 },
  } };
  const contract = { 'a.openMs': budget(900), 'b.closeMs': budget(1200), 'c.readyMs': budget(1200) };
  assert.deepEqual(recorded.ceilingErrors(contract, maxima, RULES), [
    'b.closeMs: ceiling 1200 ms is above 61 ms (recorded maximum 11 ms, margin 1.5, room 50 ms)',
    'a.openMs: ceiling 900 ms is above 600 ms (recorded maximum 400 ms, margin 1.5, room 50 ms)',
  ]);
});

test('a measure with too few runs or a listed exception keeps its ceiling, with the reason', () => {
  const maxima = { measures: {
    'a.openMs': { values: { 1: 400 }, maximumMs: 400 },
    'b.closeMs': { values: { 1: 10, 2: 11 }, maximumMs: 11 },
  } };
  const rules = { ...RULES, exceptions: { 'b.closeMs': { reason: 'two speeds, not diagnosed' } } };
  assert.deepEqual(recorded.ceilingErrors({ 'a.openMs': budget(900), 'b.closeMs': budget(1200) }, maxima, rules), []);
  assert.equal(recorded.unjudged('a.openMs', maxima.measures['a.openMs'], rules), '1 recorded runs, under 2');
  assert.equal(recorded.unjudged('b.closeMs', maxima.measures['b.closeMs'], rules), 'two speeds, not diagnosed');
});

test('a budget above its limit is lowered to it; one within it, and the local contract, stay as they are', () => {
  const today = { targetMs: 800, graceMs: 400, hardCeilingMs: 1200 };
  assert.deepEqual(recorded.loweredBudget(today, 11, RULES), { targetMs: 15, graceMs: 46, hardCeilingMs: 61 });
  assert.deepEqual(recorded.loweredBudget(today, 126, RULES), { targetMs: 130, graceMs: 59, hardCeilingMs: 189 });
  assert.equal(recorded.loweredBudget(today, 800, RULES), today);
  assert.equal(recorded.loweredBudget(today, 2000, RULES), today);
  // In grace on main: the target stays today's, never raised to the maximum.
  assert.deepEqual(recorded.loweredBudget({ targetMs: 100, graceMs: 200, hardCeilingMs: 300 }, 163, RULES),
    { targetMs: 100, graceMs: 145, hardCeilingMs: 245 });
  // A slow measure: the grace is the rest up to the ceiling, over the local contract's 400 ms.
  assert.deepEqual(recorded.loweredBudget({ targetMs: 4600, graceMs: 400, hardCeilingMs: 5000 }, 1210, RULES),
    { targetMs: 1250, graceMs: 565, hardCeilingMs: 1815 });

  const text = [
    '{',
    '  "a.openMs": { "local": { "targetMs": 800, "graceMs": 400, "hardCeilingMs": 1200 }, "ci": { "targetMs": 800, "graceMs": 400, "hardCeilingMs": 1200 } },',
    '  "b.closeMs": {',
    '    "local": { "targetMs": 100, "graceMs": 200, "hardCeilingMs": 300 },',
    '    "ci": { "targetMs": 100, "graceMs": 200, "hardCeilingMs": 300 }',
    '  }',
    '}',
  ].join('\r\n');
  const maxima = { measures: { 'a.openMs': { values: { 1: 11, 2: 9 }, maximumMs: 11 }, 'b.closeMs': { values: { 1: 250, 2: 240 }, maximumMs: 250 } } };
  const lowered = recorded.lowerContractText(text, maxima, RULES);
  assert.equal(lowered.text, text.replace(
    '"ci": { "targetMs": 800, "graceMs": 400, "hardCeilingMs": 1200 }', '"ci": { "targetMs": 15, "graceMs": 46, "hardCeilingMs": 61 }',
  ));
  assert.deepEqual(lowered.changes.map((change) => change.metricId), ['a.openMs']);
});

// The checked-in budgets against the checked-in maxima. The maxima file is generated (its `command`); a measure of
// the contract that the recorded runs did not measure keeps its budget, as does an exception of the rules file.
test('no checked-in "ci" ceiling is above its limit over the recorded maximum', () => {
  const maxima = readJson(recorded.MAXIMA_PATH);
  const rules = readJson(recorded.RULES_PATH);
  const contract = timesContract.loadPerformanceTimesContract();
  assert.deepEqual(Object.keys(maxima.measures).filter((metricId) => !contract[metricId]), []);
  for (const metricId of [...Object.keys(rules.exceptions), ...Object.keys(rules.excludedRuns)]) {
    assert.ok(contract[metricId], `${metricId} of the rules file is not a measure of the contract`);
  }
  assert.deepEqual(recorded.ceilingErrors(contract, maxima, rules), []);
});

// The Cloud Verification Gate's report: this run's measures that left TARGET MET, set against the recorded runs.
// It only reports; a measure over its ceiling fails in its own job.
test('the report lists each measure that left TARGET MET with the last recorded run\'s value and the recorded maximum', () => {
  const os = require('node:os');
  const path = require('node:path');
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'grace-used-report-'));
  try {
    const writeAttempt = (artifact, results) => {
      const run = path.join(directory, artifact, 'history', 'report', 'runs', 'one');
      fs.mkdirSync(run, { recursive: true });
      fs.writeFileSync(path.join(run, 'metrics.json'), JSON.stringify({ rawMetrics: { benchmarkValidation: { results } } }));
    };
    const row = (metricId, actual, performanceStatus, targetMaximum, hardCeiling) => ({
      metricId, key: metricId.split('.')[1], contractName: 'ci', units: 'ms', actual, performanceStatus, targetMaximum, hardCeiling,
      passed: performanceStatus !== 'hard-fail',
    });
    writeAttempt('performance-result-a-1', [
      row('a.openMs', 700, 'hard-fail', 400, 600), row('a.closeMs', 30, 'target-met', 40, 90),
      { key: 'peakBytes', units: 'bytes', actual: 9, hardCeiling: 10, passed: true, performanceStatus: 'target-met' },
    ]);
    writeAttempt('performance-result-a-2', [row('a.openMs', 450.4, 'grace-used', 400, 600), row('a.closeMs', 31, 'target-met', 40, 90)]);
    writeAttempt('performance-result-b-1', [row('b.readyMs', 52, 'grace-used', 50, 100), row('b.newMs', 12, 'grace-used', 10, 60)]);
    const maxima = { runs: ['7', '8'], measures: {
      'a.openMs': { values: { 7: 390, 8: 380 }, maximumMs: 390 },
      'a.closeMs': { values: { 7: 30, 8: 33 }, maximumMs: 33 },
      'b.readyMs': { values: { 7: 48 }, maximumMs: 48 },
    } };
    assert.equal(recorded.formatLeftTargetMet(recorded.runRows(directory), maxima), [
      '## Measures that left TARGET MET',
      '',
      '3 of 4 measured times are above their target. Compared with run 8, the last of the 2 recorded runs '
        + '(tests/ci/performance-recorded-maxima.json), and with the slowest value in all of them; a target is about that '
        + 'slowest value. Report only: a measure over its hard ceiling fails in its own job.',
      '',
      '| measure | this run | status | target | hard ceiling | run 8 | recorded maximum |',
      '|---|---|---|---|---|---|---|',
      '| a.openMs | 700 ms | HARD FAIL (2 attempts) | 400 ms | 600 ms | 380 ms | 390 ms |',
      '| b.newMs | 12 ms | GRACE USED | 10 ms | 60 ms | not recorded | not recorded |',
      '| b.readyMs | 52 ms | GRACE USED | 50 ms | 100 ms | not counted | 48 ms |',
      '',
    ].join('\n'));
    assert.equal(recorded.formatLeftTargetMet([row('a.closeMs', 30, 'target-met', 40, 90)], maxima),
      '## Measures that left TARGET MET\n\nNone: all 1 measured times met their target.\n');
    assert.equal(recorded.formatLeftTargetMet([], maxima), '## Measures that left TARGET MET\n\nNo measured time in this run.\n');
    // Artifacts that were never downloaded are no rows, not an error.
    assert.deepEqual(recorded.runRows(path.join(directory, 'missing')), []);
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
});

test('the Cloud Verification Gate reports the measures that left TARGET MET from the artifacts its flake report downloaded, and never fails for it', () => {
  const workflow = require('../../scripts/ci/workflow-source.cjs').readPrGates().replace(/\r\n/g, '\n');
  const start = workflow.indexOf('- name: Report the measures that left TARGET MET');
  assert.ok(start > workflow.indexOf('- name: Build flake report'), 'after the flake report, which downloads the artifacts');
  const step = workflow.slice(start, workflow.indexOf('- name: Upload flake report'));
  assert.ok(step.length > 0 && start < workflow.indexOf('- name: Upload flake report'));
  assert.match(step, /if: \$\{\{ !cancelled\(\) && steps\.flake_report\.conclusion != 'skipped' \}\}/);
  assert.match(step, /continue-on-error: true/);
  assert.match(step, /node scripts\/ci\/performance-recorded-maxima\.cjs report\s+--artifacts "\$RUNNER_TEMP\/flake-report-inputs"\s+--summary "\$GITHUB_STEP_SUMMARY"/);
});

// Byte ceilings. The benchmarks' own ceilings (tests/e2e/helpers/syntheticPerformanceBenchmark.js) were measured on a
// full-size library and stay the "local" contract; a hosted run measures a third to a half of them, so the "ci"
// contract has its own, generated from the recorded runs (tests/ci/performance-byte-ceilings.json).
const byteCeilings = require('../../scripts/performance-byte-ceilings.cjs');

test('a run counts for a byte measure by its largest passing value, under its benchmark\'s name', () => {
  const rules = { byteReports: { reportA: 'benchmark-a' } };
  assert.deepEqual(recorded.byteMaximaFromRuns({
    1: [{ report: 'reportA', key: 'peakBytes', actual: 100 }, { report: 'reportA', key: 'peakBytes', actual: 140 }],
    2: [{ report: 'reportA', key: 'peakBytes', actual: 120 }, { report: 'unlisted', key: 'peakBytes', actual: 999 }],
  }, rules), { 'benchmark-a.peakBytes': { values: { 1: 140, 2: 120 }, maximumBytes: 140 } });
});

test('a ci byte ceiling above 1.5 times its recorded maximum, a missing one and a stale one fail by name', () => {
  const rules = { margin: 1.5, minimumRuns: 2 };
  const maxima = { byteMeasures: {
    'a.peakBytes': { values: { 1: 100, 2: 101 }, maximumBytes: 101 },
    'a.newBytes': { values: { 1: 100 }, maximumBytes: 100 },
  } };
  assert.equal(recorded.allowedCeilingBytes(101, rules), 152);
  assert.deepEqual(recorded.byteCeilingErrors({ 'a.peakBytes': 152 }, maxima, rules), []);
  assert.deepEqual(recorded.byteCeilingErrors({ 'a.peakBytes': 153 }, maxima, rules),
    ['a.peakBytes: its "ci" ceiling of 153 bytes is above 152, 1.5 times its recorded maximum of 101']);
  assert.deepEqual(recorded.byteCeilingErrors({}, maxima, rules),
    ['a.peakBytes: no "ci" ceiling, though 2 runs recorded it (at most 152 bytes)']);
  assert.deepEqual(recorded.byteCeilingErrors({ 'a.peakBytes': 150, 'a.goneBytes': 9 }, maxima, rules),
    ['a.goneBytes: a "ci" ceiling for a measure no recorded run holds']);
  assert.deepEqual(recorded.loweredByteCeilings({ 'a.peakBytes': 120, 'a.goneBytes': 9 }, maxima, rules), { 'a.peakBytes': 120 });
  assert.deepEqual(recorded.loweredByteCeilings({ 'a.peakBytes': 900 }, maxima, rules), { 'a.peakBytes': 152 });
});

test('the checked-in ci byte ceilings are within their limit and cover every byte measure of the benchmarks', async () => {
  const maxima = readJson(recorded.MAXIMA_PATH);
  const rules = readJson(recorded.RULES_PATH);
  const ceilings = readJson(byteCeilings.BYTE_CEILINGS_PATH).ceilings;
  assert.deepEqual(recorded.byteCeilingErrors(ceilings, maxima, rules), []);
  // The response size follows the fixture, so the file says what a fixture release that grows it needs.
  assert.match(readJson(byteCeilings.BYTE_CEILINGS_PATH).purpose, /problematicResponseBytes follows the fixture: a fixture release that grows it past its ceiling needs the runs recorded again/);
  const benchmarks = await import('../../tests/e2e/helpers/syntheticPerformanceBenchmark.js');
  const local = {};
  for (const benchmark of Object.values(benchmarks).filter((value) => value?.id && Array.isArray(value.expectations))) {
    for (const expectation of benchmark.expectations.filter((entry) => entry.units === 'bytes')) {
      local[`${benchmark.id}.${expectation.key}`] = expectation.maxAllowed;
    }
  }
  // Imported without a contract, the benchmarks carry the "local" ceilings, which this change does not move.
  assert.equal(local['all-artists-local-managed-chrome.initialIdleMemoryBytes'], 18 * 1024 * 1024);
  assert.deepEqual(Object.keys(ceilings).sort(), Object.keys(local).sort());
  assert.deepEqual(Object.values(rules.byteReports).sort(), [...new Set(Object.keys(local).map((id) => id.split('.')[0]))].sort());
  for (const [metricId, ceiling] of Object.entries(ceilings)) {
    assert.ok(ceiling < local[metricId], `${metricId}: the "ci" ceiling is under the "local" one`);
    assert.ok(ceiling > maxima.byteMeasures[metricId].maximumBytes, `${metricId}: above every recorded value`);
  }
});

test('a benchmark resolves its byte ceiling from the selected contract and never above its own', async () => {
  const metricId = 'all-artists-local-managed-chrome.initialIdleMemoryBytes';
  const ceiling = readJson(byteCeilings.BYTE_CEILINGS_PATH).ceilings[metricId];
  assert.equal(byteCeilings.performanceByteCeiling(metricId, 'local', 1e9), 1e9);
  assert.equal(byteCeilings.performanceByteCeiling(metricId, 'ci', 1e9), ceiling);
  assert.equal(byteCeilings.performanceByteCeiling(metricId, 'ci', 1000), 1000);
  assert.equal(byteCeilings.performanceByteCeiling('unknown.peakBytes', 'ci', 1e9), 1e9);
  const before = [process.env.PLAYWRIGHT_PERFORMANCE_CONTRACT, process.env.PLAYWRIGHT_PERFORMANCE_CONTRACT_TRUSTED];
  process.env.PLAYWRIGHT_PERFORMANCE_CONTRACT = 'ci';
  process.env.PLAYWRIGHT_PERFORMANCE_CONTRACT_TRUSTED = '1';
  try {
    const underCi = await import('../../tests/e2e/helpers/syntheticPerformanceBenchmark.js?contract=ci');
    const expectation = underCi.ALL_ARTISTS_LOCAL_BENCHMARK.expectations.find((entry) => entry.key === 'initialIdleMemoryBytes');
    assert.equal(expectation.maxAllowed, ceiling);
    const judge = (bytes) => underCi.evaluateAllArtistsLocalBenchmark({ initialMemory: { peakBytes: bytes } })
      .results.find((entry) => entry.key === 'initialIdleMemoryBytes');
    assert.equal(judge(ceiling).passed, true);
    assert.equal(judge(ceiling + 1).passed, false);
    assert.equal(judge(ceiling + 1).hardCeiling, ceiling);
  } finally {
    for (const [index, name] of ['PLAYWRIGHT_PERFORMANCE_CONTRACT', 'PLAYWRIGHT_PERFORMANCE_CONTRACT_TRUSTED'].entries()) {
      if (before[index] === undefined) delete process.env[name]; else process.env[name] = before[index];
    }
  }
});

// The proof that the budgets fit the runs they were made from: every recorded value replayed against today's "ci"
// budgets. A hard fail here means a ceiling was typed under a value the app really produced.
test('the replay counts each measure\'s recorded values over its ceiling and over its target', () => {
  const contract = { 'a.openMs': { ci: { targetMs: 100, graceMs: 50, hardCeilingMs: 150 } }, 'a.newMs': { local: {} } };
  const maxima = { runs: ['1', '2', '3'], measures: {
    'a.openMs': { values: { 1: 90, 2: 120, 3: 151 }, maximumMs: 151 },
    'a.newMs': { values: { 1: 5 }, maximumMs: 5 },
  } };
  assert.deepEqual(recorded.replayRecorded(contract, maxima),
    [{ metricId: 'a.openMs', runs: 3, hardFails: 1, inGrace: 1, targetMs: 100, hardCeilingMs: 150, maximumMs: 151 }]);
  assert.equal(recorded.formatReplay(recorded.replayRecorded(contract, maxima), maxima, 1), [
    '## The recorded runs replayed against the "ci" budgets',
    '',
    '3 recorded runs, 1 measures, 3 values: 1 over a hard ceiling, 1 in grace.',
    '',
    'Over a hard ceiling:',
    '',
    '| measure | runs | over ceiling | in grace | target | hard ceiling | recorded maximum |',
    '|---|---|---|---|---|---|---|',
    '| a.openMs | 3 | 1 | 1 | 100 ms | 150 ms | 151 ms |',
    '',
    'In grace in more than 1 of its runs: none.',
    '',
  ].join('\n'));
});

test('no recorded value is over its checked-in ci ceiling', () => {
  const rows = recorded.replayRecorded(timesContract.loadPerformanceTimesContract(), readJson(recorded.MAXIMA_PATH));
  assert.ok(rows.length > 100);
  assert.deepEqual(rows.filter((row) => row.hardFails > 0), []);
});

// How often runner variation alone would break a ceiling: each recorded value judged by the limit the other runs
// give its measure. It is what the rule's two constants are chosen by, so the choice can be redone at any time.
test('leave-one-out judges each recorded value by the limit made from the other runs', () => {
  const maxima = { runs: ['1', '2', '3'], measures: {
    'a.openMs': { values: { 1: 100, 2: 100, 3: 151 }, maximumMs: 151 },
    'a.tinyMs': { values: { 1: 4, 2: 5, 3: 60 }, maximumMs: 60 },
    'a.onceMs': { values: { 1: 9 }, maximumMs: 9 },
    'a.exceptMs': { values: { 1: 1, 2: 1, 3: 900 }, maximumMs: 900 },
  } };
  const rules = { margin: 1.5, minimumRoomMs: 50, minimumRuns: 2, exceptions: { 'a.exceptMs': { reason: 'listed' } } };
  assert.deepEqual(recorded.leaveOneOut(maxima, rules), { values: 6, failures: [
    { metricId: 'a.openMs', run: '3', value: 151, limit: 150 },
    { metricId: 'a.tinyMs', run: '3', value: 60, limit: 55 },
  ] });
  assert.deepEqual(recorded.leaveOneOut(maxima, { ...rules, margin: 2 }).failures.map((failure) => failure.metricId), ['a.tinyMs']);
  assert.deepEqual(recorded.leaveOneOut(maxima, { ...rules, minimumRoomMs: 100 }).failures, []);
  assert.equal(recorded.formatLeaveOneOut(maxima, rules), [
    '## Leave-one-out: each recorded value against the limit from the other runs',
    '',
    '| margin | minimum room | values over their limit | runs hit | of values |',
    '|---|---|---|---|---|',
    '| 1.5 (committed) | 50 ms (committed) | 2 | 1 of 3 | 6 |',
    '| 1.5 (committed) | 100 ms | 0 | 0 of 3 | 6 |',
    '| 2 | 50 ms (committed) | 1 | 1 of 3 | 6 |',
    '| 2 | 100 ms | 0 | 0 of 3 | 6 |',
    '',
    'Over their limit at the committed rule:',
    '',
    '| measure | run | value | limit from the other runs |',
    '|---|---|---|---|',
    '| a.openMs | 3 | 151 ms | 150 ms |',
    '| a.tinyMs | 3 | 60 ms | 55 ms |',
    '',
  ].join('\n'));
});

// A "ci" budget follows the values recorded under its measure. A spec that judged some other value by a benchmark's
// budget (a first-use search by the budget of a warm one) was failed by the lowering, with values nobody had recorded.
test('a performance spec judges by a benchmark\'s budget only when it is that benchmark\'s own spec', () => {
  const path = require('node:path');
  const e2e = path.resolve(__dirname, '..', 'e2e');
  const benchmarks = Object.entries(require('../e2e/helpers/syntheticPerformanceBenchmark.js'))
    .filter(([, value]) => value && typeof value === 'object' && value.id && Array.isArray(value.expectations));
  assert.ok(benchmarks.length >= 6);
  const specs = ['syntheticLargeLibrary', 'utilityProblematicFiles', 'scanPerformance', 'performance']
    .flatMap((folder) => fs.readdirSync(path.join(e2e, folder), { recursive: true })
      .filter((file) => String(file).endsWith('.js')).map((file) => path.join(e2e, folder, String(file))));
  assert.ok(specs.length > 20);
  const borrowed = specs.flatMap((file) => {
    const source = fs.readFileSync(file, 'utf8');
    return [...source.matchAll(/performanceTimingBudget\(\s*'([^']+)'/g)].map(([, metricId]) => metricId)
      .filter((metricId) => benchmarks.some(([name, benchmark]) => metricId.startsWith(`${benchmark.id}.`) && !source.includes(name)))
      .map((metricId) => `${path.basename(file)}: ${metricId}`);
  });
  assert.deepEqual(borrowed, []);
});

test('the specs that borrowed a budget have measures of their own, at the budgets they were judged by before', () => {
  const times = require('../ci/performance-times.json');
  const triplet = (targetMs, graceMs) => ({ targetMs, graceMs, hardCeilingMs: targetMs + graceMs });
  for (const [metricId, targetMs, graceMs] of [
    ['search-browse.searchAutoSelectionMs', 100, 200], ['search-browse.searchGalleryReadyMs', 800, 400],
    ['problematic-files-focused.searchReadyMs', 1000, 400], ['problematic-files-focused.cachedReenterMs', 1000, 200],
  ]) assert.deepEqual(times[metricId], { local: triplet(targetMs, graceMs), ci: triplet(targetMs, graceMs) }, metricId);
});

// The whole paged list is judged by the approved fixture budget, not by the hosted ceiling of the first page.
test('a bytes expectation keeps its approved ceiling beside the one its contract judges by', () => {
  const { UTILITY_PROBLEMATIC_FILES_LOCAL_BENCHMARK: benchmark } = require('../e2e/helpers/syntheticPerformanceBenchmark.js');
  const payload = benchmark.expectations.find((expectation) => expectation.key === 'problematicResponseBytes');
  assert.equal(payload.approvedMaxAllowed, 2 * 1024 * 1024);
  assert.ok(payload.maxAllowed <= payload.approvedMaxAllowed);
  const spec = fs.readFileSync(require.resolve('../e2e/utilityProblematicFiles/utilitiesResponsiveness.spec.js'), 'utf8');
  assert.match(spec, /pages of the whole list'\)\s*\.toBeLessThanOrEqual\(payloadBudget\.approvedMaxAllowed\)/);
});
