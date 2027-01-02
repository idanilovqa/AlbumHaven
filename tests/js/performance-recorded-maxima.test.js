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

test('a measure taken another way starts a new history: the runs before are kept beside it and count for nothing', () => {
  const rules = {
    ...RULES,
    methodChanges: { 'a.jumpMs': { reason: 'its clock ended on a 100 and 250 ms retry step (143-150, 175-219, 420-453 ms)' } },
  };
  // A value is of the new method only when its own run says so (newMethod, from the run's checkpoint).
  const results = (jumpMs, newMethod = false) => [{ metricId: 'a.jumpMs', actual: jumpMs, newMethod }, { metricId: 'a.openMs', actual: 100 }];
  const before = recorded.maximaFromRuns({ 1: results(420.2), 2: results(145) }, rules);
  assert.deepEqual(before['a.jumpMs'], { values: {}, maximumMs: null, valuesBeforeMethodChange: { 1: 420.2, 2: 145 } });
  assert.deepEqual(before['a.openMs'], { values: { 1: 100, 2: 100 }, maximumMs: 100 });

  // No maximum yet: the rule neither judges nor lowers the measure, whatever its ceiling.
  const contract = { 'a.jumpMs': budget(2000), 'a.openMs': budget(150) };
  assert.match(
    recorded.unjudged('a.jumpMs', before['a.jumpMs'], rules),
    /^0 recorded runs since its measuring method changed, under 2: its clock ended on a 100 and 250 ms retry step/u,
  );
  assert.deepEqual(recorded.ceilingErrors(contract, { measures: before }, rules), []);
  assert.deepEqual(recorded.leaveOneOut({ measures: before }, rules).failures, []);

  // One later run is still under the minimum; with two the new values alone make the limit, and the old 420 does not.
  const one = recorded.maximaFromRuns({ 1: results(420.2), 2: results(145), 3: results(160, true) }, rules);
  assert.deepEqual(one['a.jumpMs'], { values: { 3: 160 }, maximumMs: 160, valuesBeforeMethodChange: { 1: 420.2, 2: 145 } });
  assert.deepEqual(recorded.ceilingErrors(contract, { measures: one }, rules), []);
  const two = recorded.maximaFromRuns({ 1: results(420.2), 2: results(145), 3: results(160, true), 4: results(170.5, true) }, rules);
  assert.equal(recorded.unjudged('a.jumpMs', two['a.jumpMs'], rules), null);
  assert.deepEqual(recorded.ceilingErrors(contract, { measures: two }, rules), [
    'a.jumpMs: ceiling 2000 ms is above 256 ms (recorded maximum 170.5 ms, margin 1.5, room 50 ms)',
  ]);

  // A run of the old method recorded after the change (a branch without it) never counts as new, whatever its id.
  const late = recorded.maximaFromRuns({ 3: results(160, true), 4: results(170.5, true), 5: results(419.9) }, rules);
  assert.deepEqual(late['a.jumpMs'], { values: { 3: 160, 4: 170.5 }, maximumMs: 170.5, valuesBeforeMethodChange: { 5: 419.9 } });
});

test('a run says which measures it took the new way: the measure-method-changed checkpoint of its own report', () => {
  const os = require('node:os');
  const path = require('node:path');
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'maxima-method-'));
  const write = (report, timingCheckpoints) => {
    const run = path.join(directory, `performance-result-${report}`, 'history', report, 'runs', '2026-01-01T00-00-00-000Z');
    fs.mkdirSync(run, { recursive: true });
    fs.writeFileSync(path.join(run, 'metrics.json'), JSON.stringify({
      timingCheckpoints,
      rawMetrics: { benchmarkValidation: { results: ['jumpMs', 'searchMs'].map((key) => ({
        key, metricId: `${report}.${key}`, contractName: 'ci', units: 'ms', actual: 150, passed: true,
      })) } },
    }));
  };
  try {
    write('a', [{ key: 'measure-method-changed', details: { measures: ['jumpMs'], change: 'read on the page\'s clock' } }]);
    write('b', [{ key: 'something-else', details: null }]);
    write('c', [{ key: 'measure-method-changed', details: { measures: ['searchMs'], change: 'a stricter end' } }]);
    assert.deepEqual(recorded.runResults(directory), [
      { metricId: 'a.jumpMs', actual: 150, newMethod: true },
      { metricId: 'a.searchMs', actual: 150, newMethod: false },
      { metricId: 'b.jumpMs', actual: 150, newMethod: false },
      { metricId: 'b.searchMs', actual: 150, newMethod: false },
      { metricId: 'c.jumpMs', actual: 150, newMethod: false },
      { metricId: 'c.searchMs', actual: 150, newMethod: true },
    ]);
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
});

test('a renamed measure keeps its history: a run recorded under the old name counts for the new one', (t) => {
  const os = require('node:os');
  const path = require('node:path');
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'maxima-renamed-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  const run = path.join(directory, 'performance-result-a', 'history', 'a', 'runs', '2026-01-01T00-00-00-000Z');
  fs.mkdirSync(run, { recursive: true });
  const result = (key, actual) => ({ key, metricId: `a.${key}`, contractName: 'ci', units: 'ms', actual, passed: true });
  fs.writeFileSync(path.join(run, 'metrics.json'), JSON.stringify({
    rawMetrics: { benchmarkValidation: { results: [result('coldMs', 120), result('jumpMs', 150)] } },
  }));
  assert.deepEqual(recorded.runResults(directory, { 'a.coldMs': 'a.firstMs' }).map(({ metricId, actual }) => [metricId, actual]),
    [['a.firstMs', 120], ['a.jumpMs', 150]]);
});

test('no committed file still uses the old name of a renamed measure, and each new name has a budget', () => {
  const rules = JSON.parse(fs.readFileSync(recorded.RULES_PATH, 'utf8'));
  const contract = timesContract.loadPerformanceTimesContract();
  const maxima = fs.readFileSync(recorded.MAXIMA_PATH, 'utf8');
  const { renamedMeasures, ...others } = rules;
  assert.ok(Object.keys(renamedMeasures).length > 0);
  for (const [before, today] of Object.entries(renamedMeasures)) {
    assert.ok(contract[today]?.ci, `${today} has its budget`);
    assert.equal(before in contract, false, before);
    assert.equal(maxima.includes(`"${before}"`) || JSON.stringify(others).includes(`"${before}"`), false, before);
  }
});

test('Problematic Files opened right after a start is recorded in every run and judged by no budget yet', () => {
  const spec = fs.readFileSync(require.resolve('../e2e/utilityProblematicFiles/utilitiesResponsiveness.spec.js'), 'utf8');
  const id = 'utility-problematic-files-isolated-postgres.duringStartupProblematicApiMs';
  assert.match(spec, /key: 'recorded-measure',[\s\S]{0,300}metricId: 'utility-problematic-files-isolated-postgres\.duringStartupProblematicApiMs'/);
  assert.equal(id in timesContract.loadPerformanceTimesContract(), false);
  // It comes last: the restart must not change what the measures before it read.
  const restart = spec.indexOf('await managedAppLifecycle.restart();');
  assert.ok(restart > spec.indexOf('await settingsModalAppBarActions.closeSettings();'));
  assert.ok(restart > spec.indexOf('setMetricsPayload('));
  // Only an open that began before the warm-up's end is this measure.
  assert.match(spec.slice(restart), /startup_warmup_complete/);
  assert.equal(spec.slice(restart).includes('waitForStartupWarmupComplete('), false);
});

test('a measure a run only records has no budget: it is read from its own checkpoint and must get a ceiling once it has the runs', () => {
  const os = require('node:os');
  const path = require('node:path');
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'maxima-recorded-only-'));
  try {
    for (const [stamp, timingMs] of [['2026-01-01T00-00-00-000Z', 181], ['2026-01-01T00-01-00-000Z', 173]]) {
      const run = path.join(directory, 'performance-result-a', 'history', 'a', 'runs', stamp);
      fs.mkdirSync(run, { recursive: true });
      fs.writeFileSync(path.join(run, 'metrics.json'), JSON.stringify({
        timingCheckpoints: [
          { key: 'recorded-measure', timingMs, details: { metricId: 'a.shownMs' } },
          { key: 'recorded-measure', timingMs: null, details: { metricId: 'a.absentMs' } },
          { key: 'recorded-measure', timingMs: 5, details: {} },
        ],
        rawMetrics: { benchmarkValidation: { results: [{ key: 'jumpMs', metricId: 'a.jumpMs', contractName: 'ci', units: 'ms', actual: 150, passed: true }] } },
      }));
    }
    assert.deepEqual(recorded.runResults(directory).filter((result) => result.recordedOnly), [
      { metricId: 'a.shownMs', actual: 181, newMethod: false, recordedOnly: true },
      { metricId: 'a.shownMs', actual: 173, newMethod: false, recordedOnly: true },
    ]);
    // It is not a row of the report: nothing judged it in its run.
    assert.deepEqual(recorded.runRows(directory).map((row) => row.metricId), ['a.jumpMs', 'a.jumpMs']);
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
  const maxima = { measures: recorded.maximaFromRuns({
    1: [{ metricId: 'a.shownMs', actual: 181, recordedOnly: true }, { metricId: 'a.jumpMs', actual: 150 }],
    2: [{ metricId: 'a.shownMs', actual: 173, recordedOnly: true }, { metricId: 'a.jumpMs', actual: 140 }],
  }, RULES) };
  assert.deepEqual(maxima.measures['a.shownMs'], { values: { 1: 181, 2: 173 }, maximumMs: 181, recordedOnly: true });
  assert.equal('recordedOnly' in maxima.measures['a.jumpMs'], false);
  // Under the runs the rule asks for it stays unjudged; with them, having no ceiling is an error that names the limit.
  assert.deepEqual(recorded.ceilingErrors({ 'a.jumpMs': budget(225) }, maxima, { ...RULES, minimumRuns: 3 }), []);
  assert.deepEqual(recorded.ceilingErrors({ 'a.jumpMs': budget(225) }, maxima, RULES), [
    'a.shownMs: 2 recorded runs and no "ci" ceiling: make it a judged row with a ceiling of at most 272 ms (recorded maximum 181 ms, margin 1.5, room 50 ms)',
  ]);
  assert.deepEqual(recorded.ceilingErrors({ 'a.jumpMs': budget(225), 'a.shownMs': budget(272) }, maxima, RULES), []);
});

test('the All Artists selected-artist gallery measure keeps its recorded history; the shown gallery is recorded beside it', () => {
  const rules = readJson(recorded.RULES_PATH);
  const maxima = readJson(recorded.MAXIMA_PATH);
  const id = 'all-artists-local-managed-chrome.selectedArtistGalleryMs';
  assert.equal(id in rules.methodChanges, false);
  const { values, valuesBefore = {} } = maxima.measures[id];
  assert.deepEqual(Object.keys({ ...valuesBefore, ...values }).sort(), [...maxima.runs].sort());
  assert.equal('valuesBeforeMethodChange' in maxima.measures[id], false);
  assert.equal('all-artists-local-managed-chrome.selectedArtistShownGalleryMs' in timesContract.loadPerformanceTimesContract(), false, 'no budget is invented for it');
});

test('a run\'s machine samples are read per job and target from each result\'s ci-job.json', () => {
  const os = require('node:os');
  const path = require('node:path');
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'maxima-machines-'));
  const write = (target, job) => {
    fs.mkdirSync(path.join(directory, `performance-result-${target}-1`), { recursive: true });
    fs.writeFileSync(path.join(directory, `performance-result-${target}-1`, 'ci-job.json'), JSON.stringify(job));
  };
  const steady = (hashMs) => ({ version: 2, rounds: 5, hashMs, loopMs: 480, hashSpreadMs: 2, loopSpreadMs: 30, cpus: 4, model: 'Fixture CPU' });
  try {
    write('a', { target: 'a', shard: 'library-1', conclusion: 'success', machine: { before: steady(40), after: steady(44) } });
    write('b', { target: 'b', shard: 'library-1', conclusion: 'success', machine: { before: steady(41), after: null } });
    write('c', { target: 'c', shard: 'library-2', conclusion: 'success' });
    assert.deepEqual(recorded.runMachines(directory), {
      'library-1': {
        model: 'Fixture CPU',
        targets: {
          a: { before: { hashMs: 40, loopMs: 480, hashSpreadMs: 2, loopSpreadMs: 30 }, after: { hashMs: 44, loopMs: 480, hashSpreadMs: 2, loopSpreadMs: 30 } },
          b: { before: { hashMs: 41, loopMs: 480, hashSpreadMs: 2, loopSpreadMs: 30 }, after: null },
        },
      },
    });
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
});

test('only a full run of main is recorded: a push to main, or a pull request run whose head is on main', () => {
  assert.equal(recorded.runRefusal({ event: 'push', headBranch: 'main', onMain: true }), null);
  assert.equal(recorded.runRefusal({ event: 'pull_request', onMain: true }), null);
  assert.equal(recorded.runRefusal({ event: 'pull_request', onMain: false }),
    'a pull request run whose head is not on main');
  assert.equal(recorded.runRefusal({ event: 'push', headBranch: 'feature', onMain: false }), 'a push to feature, not to main');
  assert.equal(recorded.runRefusal({ event: 'workflow_dispatch', headBranch: 'main', onMain: true }), 'a workflow_dispatch run');
  assert.equal(recorded.runRefusal(undefined), 'its event, branch and head are not recorded');
});

test('a recorded run holds every measure the runs before it held, unless the rules name the absence', () => {
  const facts = { event: 'push', headBranch: 'main', headSha: 'f'.repeat(40), onMain: true };
  const measure = (...runs) => ({ values: Object.fromEntries(runs.map((run) => [run, 100])), maximumMs: 100 });
  const maxima = (measures, runFacts = { 1: { ...facts, measures: 3 }, 2: { ...facts, measures: 3 }, 3: { ...facts, measures: 3 } }) => (
    { runs: ['1', '2', '3'], runFacts, measures });
  const whole = { 'a.openMs': measure('1', '2', '3'), 'a.closeMs': measure('1', '2', '3'), 'b.readyMs': measure('2', '3') };
  // b.readyMs first appears in run 2: run 1 does not lack it.
  assert.deepEqual(recorded.recordedRunErrors(maxima(whole), {}), []);

  const partial = { ...whole, 'a.closeMs': measure('1', '3'), 'b.readyMs': measure('2') };
  assert.deepEqual(recorded.recordedRunErrors(maxima(partial), {}), [
    'run 2 lacks a.closeMs, which an earlier recorded run holds: a partial run is not recorded (name the absence in absentMeasures with its reason, or leave the run out)',
    'run 3 lacks b.readyMs, which an earlier recorded run holds: a partial run is not recorded (name the absence in absentMeasures with its reason, or leave the run out)',
  ]);
  // Named absences, a regression period's excluded value and a value from before a method change are not lacks.
  assert.deepEqual(recorded.recordedRunErrors(maxima({
    ...whole,
    'a.closeMs': measure('1', '3'),
    'b.readyMs': { values: {}, maximumMs: null, valuesBeforeMethodChange: { 2: 90 } },
    'a.openMs': measure('1', '2'),
  }), {
    absentMeasures: { 2: { measures: ['a.closeMs'], reason: 'its job failed' }, 3: { measures: ['b.readyMs'], reason: 'its job failed' } },
    excludedRuns: { 'a.openMs': { runs: ['3'], reason: 'a regression period' } },
  }), []);

  assert.deepEqual(recorded.recordedRunErrors(maxima(whole, { 1: { ...facts, measures: 2 }, 2: { ...facts, event: 'workflow_dispatch', measures: 3 } }), {}), [
    'run 2 may not be recorded: a workflow_dispatch run',
    'run 3 may not be recorded: its event, branch and head are not recorded',
  ]);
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

test('an attempt over its ceiling is kept with its run even when a later attempt passed', () => {
  assert.deepEqual(recorded.failedAttempts({
    1: [{ metricId: 'a.openMs', actual: 341.04, hardCeiling: 300, passed: false }, { metricId: 'a.openMs', actual: 199, hardCeiling: 300, passed: true }],
    2: [{ metricId: 'a.openMs', actual: 180, hardCeiling: 300, passed: true }],
  }), [{ run: '1', metricId: 'a.openMs', valueMs: 341, hardCeilingMs: 300 }]);
});

test('only the newest runs of the window are recorded, whatever order they are given in', () => {
  assert.deepEqual(recorded.windowOfRuns(['30', '9', '100', '20'], { windowRuns: 3 }), { runs: ['20', '30', '100'], dropped: ['9'] });
  assert.deepEqual(recorded.windowOfRuns(['30', '9', '30'], { windowRuns: 3 }), { runs: ['9', '30'], dropped: [] });
  assert.equal(readJson(recorded.RULES_PATH).windowRuns, 10);
});

test('a limit never goes up when the runs that made it drop out of the window', () => {
  const contract = '{ "a.openMs": { "ci": { "targetMs": 100, "graceMs": 80, "hardCeilingMs": 180 } } }';
  const slower = { measures: { 'a.openMs': { values: { 11: 170, 12: 175 }, maximumMs: 175 } } };
  assert.deepEqual(recorded.lowerContractText(contract, slower, RULES), { text: contract, changes: [] });
  const bytes = { byteMeasures: { 'a.peakBytes': { values: { 11: 900, 12: 950 }, maximumBytes: 950 } } };
  assert.deepEqual(recorded.loweredByteCeilings({ 'a.peakBytes': 1000 }, bytes, RULES), { 'a.peakBytes': 1000 });
});

test('a speed-up counts only the runs whose head contains its commit, and waits for enough of them', () => {
  const commit = 'c'.repeat(40);
  const rules = { ...RULES, byteReports: { reportA: 'a' }, speedUps: {
    'a.openMs': { commit, reason: 'the gallery is read once' }, 'a.peakBytes': { commit, reason: 'smaller rows' },
  } };
  const results = (openMs) => [{ metricId: 'a.openMs', actual: openMs }, { metricId: 'b.closeMs', actual: 30 }];
  const runs = { 1: results(400), 2: results(390), 3: results(100), 4: results(110) };
  const contains = (upTo) => (run, asked) => { assert.equal(asked, commit); return Number(run) >= 3 && Number(run) <= upTo; };
  const contract = { 'a.openMs': budget(600), 'b.closeMs': budget(80) };

  const { 4: _last, ...three } = runs;
  const waiting = recorded.maximaFromRuns(three, rules, contains(3));
  assert.deepEqual(waiting, {
    'a.openMs': { values: { 3: 100 }, maximumMs: 100, countedFrom: commit, valuesBefore: { 1: 400, 2: 390 } },
    'b.closeMs': { values: { 1: 30, 2: 30, 3: 30 }, maximumMs: 30 },
  });
  assert.equal(recorded.unjudged('a.openMs', waiting['a.openMs'], rules), 'waiting for 1 more run that contains cccccccccccc: the gallery is read once');
  assert.deepEqual(recorded.ceilingErrors(contract, { measures: waiting }, rules), []);

  const enough = recorded.maximaFromRuns(runs, rules, contains(4));
  assert.deepEqual(recorded.ceilingErrors(contract, { measures: enough }, rules), [
    'a.openMs: ceiling 600 ms is above 165 ms (recorded maximum 110 ms, margin 1.5, room 50 ms)',
  ]);

  // The same for a byte measure; while it waits it keeps the ceiling it has.
  const byteRuns = { 1: [{ report: 'reportA', key: 'peakBytes', actual: 400 }], 3: [{ report: 'reportA', key: 'peakBytes', actual: 100 }] };
  const byteMeasures = recorded.byteMaximaFromRuns(byteRuns, rules, contains(4));
  assert.deepEqual(byteMeasures, { 'a.peakBytes': { values: { 3: 100 }, maximumBytes: 100, countedFrom: commit, valuesBefore: { 1: 400 } } });
  assert.deepEqual(recorded.byteCeilingErrors({ 'a.peakBytes': 600 }, { byteMeasures }, rules), []);
  assert.deepEqual(recorded.loweredByteCeilings({ 'a.peakBytes': 600 }, { byteMeasures }, rules), { 'a.peakBytes': 600 });
});

test('a speed-up named after the runs were recorded asks for them to be recorded again', () => {
  const commit = 'c'.repeat(40);
  const facts = { event: 'push', headBranch: 'main', headSha: 'f'.repeat(40), onMain: true };
  const maxima = (measure) => ({ runs: ['1', '2'], runFacts: { 1: facts, 2: facts }, measures: { 'a.openMs': measure }, byteMeasures: {} });
  const rules = { ...RULES, speedUps: { 'a.openMs': { commit, reason: 'faster' } } };
  assert.deepEqual(recorded.recordedRunErrors(maxima({ values: { 1: 400, 2: 100 }, maximumMs: 400 }), rules), [
    `a.openMs: the recorded file does not separate the runs before ${commit}: record the runs again`,
  ]);
  // A value from before the speed-up is held by its run, not lacking.
  assert.deepEqual(recorded.recordedRunErrors(maxima({ values: { 2: 100 }, maximumMs: 100, countedFrom: commit, valuesBefore: { 1: 400 } }), rules), []);
  assert.deepEqual(recorded.recordedRunErrors(maxima({ values: { 1: 100 }, maximumMs: 100, countedFrom: commit, valuesBefore: { 2: 400 } }), rules), []);
});

test('a measure whose newest five runs are all clearly under the older ones is listed with the limit it would get', () => {
  const runs = ['1', '2', '3', '4', '5', '6', '7', '8'];
  const facts = Object.fromEntries(runs.map((run) => [run, { headSha: run.repeat(40) }]));
  const values = (...list) => Object.fromEntries(list.map((value, index) => [runs[index], value]));
  const measure = (...list) => ({ values: values(...list), maximumMs: Math.max(...list) });
  const maxima = { runs, runFacts: facts, measures: {
    'a.fasterMs': measure(400, 420, 390, 200, 210, 190, 205, 199),
    'a.oneSlowMs': measure(400, 420, 390, 200, 210, 395, 205, 199),
    'a.slightlyMs': measure(400, 420, 390, 380, 385, 379, 381, 370),
    'a.tightMs': measure(400, 420, 390, 200, 210, 190, 205, 199),
    'a.slowerMs': measure(200, 210, 190, 400, 420, 390, 401, 402),
    'a.fewMs': measure(400, 200, 210, 190, 205, 199),
  }, byteMeasures: { 'a.peakBytes': { values: values(900, 910, 905, 500, 501, 502, 503, 504), maximumBytes: 910 } } };
  const contract = Object.fromEntries(Object.keys(maxima.measures).map((id) => [id, budget(id === 'a.tightMs' ? 300 : 630)]));
  const rules = { ...RULES, minimumRuns: 5 };
  assert.deepEqual(recorded.unannouncedSpeedUps(contract, { 'a.peakBytes': 1365 }, maxima, rules), [
    { metricId: 'a.fasterMs', unit: 'ms', olderMinimum: 390, newestMaximum: 210, ceiling: 630, wouldBe: 315, after: '3'.repeat(40), firstRun: '4', firstHead: '4'.repeat(40) },
    { metricId: 'a.peakBytes', unit: 'bytes', olderMinimum: 900, newestMaximum: 504, ceiling: 1365, wouldBe: 756, after: '3'.repeat(40), firstRun: '4', firstHead: '4'.repeat(40) },
  ]);
  assert.equal(recorded.formatUnannouncedSpeedUps([]), 'No measure became clearly faster or smaller in its newest runs.\n');
  assert.equal(recorded.formatUnannouncedSpeedUps(recorded.unannouncedSpeedUps(contract, {}, { ...maxima, byteMeasures: {} }, rules)), [
    '1 measure became clearly faster or smaller in its newest runs. If that is a real change, name its commit in speedUps (tests/ci/performance-limit-rules.json) and record again:',
    'a.fasterMs: at least 390 ms before, at most 210 ms since run 4; its limit would go from 630 to 315 ms; the change is after 333333333333, up to 444444444444',
    '',
  ].join('\n'));
});

test('the limits report puts every ceiling beside the slowest recent value, widest first, and marks the ones above the rule', () => {
  const contract = { 'a.wideMs': budget(900), 'a.tightMs': budget(600), 'a.shortMs': budget(61), 'a.twoSpeedsMs': budget(500), 'a.newMs': budget(700) };
  const maxima = { runs: ['1', '2'], measures: {
    'a.wideMs': { values: { 1: 300, 2: 290 }, maximumMs: 300 },
    'a.tightMs': { values: { 1: 400, 2: 390 }, maximumMs: 400 },
    'a.shortMs': { values: { 1: 11, 2: 10 }, maximumMs: 11 },
    'a.twoSpeedsMs': { values: { 1: 40, 2: 100 }, maximumMs: 100 },
  }, byteMeasures: { 'a.peakBytes': { values: { 1: 1000, 2: 900 }, maximumBytes: 1000 } } };
  const rules = { ...RULES, exceptions: { 'a.twoSpeedsMs': { reason: 'two speeds' } } };
  const rows = recorded.limitRows(contract, { 'a.peakBytes': 1600 }, maxima, rules);
  assert.deepEqual(rows.map(({ metricId, ratio, allowed, wide, note }) => ({ metricId, ratio, allowed, wide, note })), [
    { metricId: 'a.shortMs', ratio: 5.55, allowed: 61, wide: false, note: null },
    { metricId: 'a.twoSpeedsMs', ratio: 5, allowed: 150, wide: true, note: 'two speeds' },
    { metricId: 'a.wideMs', ratio: 3, allowed: 450, wide: true, note: null },
    { metricId: 'a.peakBytes', ratio: 1.6, allowed: 1500, wide: true, note: null },
    { metricId: 'a.tightMs', ratio: 1.5, allowed: 600, wide: false, note: null },
    { metricId: 'a.newMs', ratio: null, allowed: null, wide: false, note: 'no recorded value counts for it' },
  ]);
  assert.equal(recorded.formatLimits(rows, maxima), [
    '## Limits beside the slowest recorded value', '',
    '6 limits, 2 recorded runs (1 to 2). 3 are above the rule (marked), 1 has no recorded value. Report only.', '',
    '| | measure | slowest | limit | ratio | the rule allows | why it is not lowered |',
    '|---|---|---|---|---|---|---|',
    '| | a.shortMs | 11 ms | 61 ms | 5.55 | 61 ms | |',
    '| WIDE | a.twoSpeedsMs | 100 ms | 500 ms | 5 | 150 ms | two speeds |',
    '| WIDE | a.wideMs | 300 ms | 900 ms | 3 | 450 ms | |',
    '| WIDE | a.peakBytes | 1000 bytes | 1600 bytes | 1.6 | 1500 bytes | |',
    '| | a.tightMs | 400 ms | 600 ms | 1.5 | 600 ms | |',
    '| | a.newMs | | 700 ms | | | no recorded value counts for it |',
    '',
  ].join('\n'));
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
  for (const metricId of [...Object.keys(rules.exceptions), ...Object.keys(rules.excludedRuns), ...Object.keys(rules.methodChanges)]) {
    assert.ok(contract[metricId], `${metricId} of the rules file is not a measure of the contract`);
  }
  assert.deepEqual(recorded.recordedRunErrors(maxima, rules), []);
  // A named run is a recorded one, or one that has left the window since.
  const leftWindow = (run) => Number(run) < Number(maxima.runs[0]);
  for (const [run, { measures }] of Object.entries(rules.absentMeasures).filter(([named]) => !leftWindow(named))) {
    assert.ok(maxima.runs.includes(run), `${run} of absentMeasures is not a recorded run`);
    assert.deepEqual(measures.filter((metricId) => !maxima.measures[metricId] || run in maxima.measures[metricId].values), [], run);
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
  // Every run's summary, a release's included, also carries every limit beside its slowest recorded value.
  assert.match(step, /&& node scripts\/ci\/performance-recorded-maxima\.cjs limits\s+--summary "\$GITHUB_STEP_SUMMARY"/);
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

test('the specs that borrowed a budget have measures of their own, at the budgets they were judged by before or under them', () => {
  const times = require('../ci/performance-times.json');
  const triplet = (targetMs, graceMs) => ({ targetMs, graceMs, hardCeilingMs: targetMs + graceMs });
  for (const [metricId, targetMs, graceMs] of [
    // A first use and a repeated search are measures of their own: one record for both would be set by the first use.
    ['search-browse.firstUseSearchAutoSelectionMs', 100, 200], ['search-browse.repeatedSearchAutoSelectionMs', 100, 200],
    ['search-browse.firstUseSearchGalleryReadyMs', 800, 400], ['search-browse.repeatedSearchGalleryReadyMs', 800, 400],
    ['problematic-files-focused.searchReadyMs', 1000, 400], ['problematic-files-focused.cachedReenterMs', 1000, 200],
  ]) {
    assert.deepEqual(times[metricId].local, triplet(targetMs, graceMs), metricId);
    assert.ok(times[metricId].ci.hardCeilingMs <= targetMs + graceMs, `${metricId}: a recorded run only lowers the hosted limit`);
  }
  for (const replaced of ['search-browse.searchAutoSelectionMs', 'search-browse.searchGalleryReadyMs']) {
    assert.equal(times[replaced], undefined, `${replaced} is replaced by its first-use and repeated measures`);
  }
});

// A measure is recorded from a report row (benchmarkValidation.results with its metric id). A check that only asserts
// leaves no row, so no run records it and the rule can never judge it.
test('the measures those specs judge are written as report rows, each under its own id', () => {
  const path = require('node:path');
  const read = (...parts) => fs.readFileSync(path.resolve(__dirname, '..', ...parts), 'utf8').replace(/\r\n/g, '\n');
  const fixtures = read('e2e', 'support', 'performanceFixtures.js');
  const declared = (fixtureName) => {
    const block = fixtures.slice(fixtures.indexOf(`  ${fixtureName}: async (`));
    const ids = block.slice(0, block.indexOf('\n  },\n')).match(/expectedTimingMetricIds: \[([^\]]*)\]/)?.[1] || '';
    return [...ids.matchAll(/'([^']+)'/g)].map(([, id]) => id);
  };

  const search = read('e2e', 'syntheticLargeLibrary', 'searchBrowse.spec.js');
  const searchIds = ['search-browse.firstUseSearchAutoSelectionMs', 'search-browse.firstUseSearchGalleryReadyMs',
    'search-browse.repeatedSearchAutoSelectionMs', 'search-browse.repeatedSearchGalleryReadyMs',
    'search-browse.searchBrowseReadyMs', 'search-browse.searchPopulatedReadyMs'];
  assert.deepEqual(declared('searchBrowseFocusedLocalReport').sort(), [...searchIds].sort());
  for (const metricId of searchIds) assert.ok(search.includes(`performanceTimingBudget('${metricId}')`), metricId);
  const rows = [...search.matchAll(/recordTerminalTimingOutcome\(\s*([A-Z_]+)\.metricId,\s*'([A-Za-z]+)',\s*expectTimingBudget\(\s*expect\.soft,\s*([A-Za-z]+),\s*([A-Z_]+),/g)];
  assert.equal(rows.length, 6, 'every timing the case judges is a row');
  for (const [, idBudget, , , judgedBudget] of rows) assert.equal(idBudget, judgedBudget, 'a row is judged by the budget it is recorded under');
  assert.deepEqual(rows.map(([, , key, value]) => [key, value]).filter(([key]) => /^(firstUse|repeated)/.test(key)), [
    ['firstUseSearchAutoSelectionMs', 'coldSearchAutoSelectionMs'], ['firstUseSearchGalleryReadyMs', 'coldSearchGalleryReadyMs'],
    ['repeatedSearchAutoSelectionMs', 'warmSearchAutoSelectionMs'], ['repeatedSearchGalleryReadyMs', 'warmSearchGalleryReadyMs'],
  ]);
  assert.equal([...search.matchAll(/expectTimingBudget\(/g)].length, 6, 'no timing is judged without a row');
  // The published page shows a report's first row: it stays the committed-query readiness it has always shown.
  assert.deepEqual(rows.map(([, , key]) => key).slice(0, 2), ['searchBrowseReadyMs', 'searchPopulatedReadyMs']);

  // The search and re-entry case of Problematic Files has a report of its own: one row a measure, its slowest value.
  const problems = read('e2e', 'utilityProblematicFiles', 'utilityProblematicFiles.spec.js');
  assert.deepEqual(declared('problematicFilesSearchLocalReport'),
    ['problematic-files-focused.searchReadyMs', 'problematic-files-focused.cachedReenterMs']);
  const body = problems.slice(problems.indexOf("test('FTC-UTIL-PROBLEMS-016 "));
  assert.match(body.slice(0, body.indexOf('}, testInfo) => {')), /\n    problematicFilesSearchLocalReport,\n/);
  assert.ok(body.includes('const slowestSearch = slowestTimingOutcome(timings, SEARCH_BUDGET);'));
  assert.ok(body.includes('const slowestReenter = slowestTimingOutcome(timings, REENTER_BUDGET);'));
  const searchRow = body.indexOf("problematicFilesSearchLocalReport.recordTerminalTimingOutcome(SEARCH_BUDGET.metricId, 'searchReadyMs', slowestSearch);");
  const reenterRow = body.indexOf("problematicFilesSearchLocalReport.recordTerminalTimingOutcome(REENTER_BUDGET.metricId, 'cachedReenterMs', slowestReenter);");
  const complete = body.indexOf('problematicFilesSearchLocalReport.recordContractCompletion();');
  const verdicts = body.indexOf('for (const [label, outcome] of timings) expectTimingBudgetOutcome(');
  assert.ok(searchRow > 0 && reenterRow > searchRow && complete > reenterRow && verdicts > complete,
    'the rows are retained before the verdicts, so a hard failure keeps its evidence');
  assert.equal([...body.matchAll(/evaluateTimingBudget\([^;]+, SEARCH_BUDGET\)/g)].length, 4, 'four searches');
  assert.equal([...body.matchAll(/evaluateTimingBudget\([^;]+, REENTER_BUDGET\)/g)].length, 1, 'the re-entry rounds');

  const rules = require('../ci/performance-limit-rules.json');
  assert.doesNotMatch(rules.workList.join('\n'), /not written as report rows/);
  assert.match(rules.workList.join('\n'), /search-browse\.repeatedSearchGalleryReadyMs[^\n]*record five runs/i);
});

test('a measure whose clock could end late counts only the runs that hold the clock that ends at the frame', () => {
  const commit = 'c'.repeat(40);
  const rules = { ...RULES, speedUps: { 'a.openMs': { commit: 'b'.repeat(40), reason: 'faster' } }, frameClock: { commit, reason: 'its clock could end late', ids: ['a.openMs', 'a.waitMs'] } };
  const contains = (run, wanted) => (wanted === commit ? Number(run) >= 3 : true);
  const results = (value) => [{ metricId: 'a.openMs', actual: value }, { metricId: 'a.waitMs', actual: value }, { metricId: 'a.markMs', actual: value }];
  const one = recorded.maximaFromRuns({ 1: results(400), 2: results(390), 3: results(100) }, rules, contains);
  for (const id of ['a.openMs', 'a.waitMs']) {
    assert.deepEqual(one[id], { values: { 3: 100 }, maximumMs: 100, countedFrom: commit, valuesBefore: { 1: 400, 2: 390 } }, id);
    assert.equal(recorded.unjudged(id, one[id], rules), `waiting for 1 more run that contains ${commit.slice(0, 12)}: its clock could end late`);
  }
  assert.deepEqual(one['a.markMs'], { values: { 1: 400, 2: 390, 3: 100 }, maximumMs: 400 });
  const contract = { 'a.openMs': budget(600), 'a.waitMs': budget(600), 'a.markMs': budget(600) };
  assert.deepEqual(recorded.ceilingErrors(contract, { measures: one }, rules), [], 'the limit stays until the rule has its runs');
  const two = recorded.maximaFromRuns({ 1: results(400), 2: results(390), 3: results(100), 4: results(110) }, rules, contains);
  assert.match(recorded.ceilingErrors(contract, { measures: two }, rules)[0], /^a\.\w+Ms: ceiling 600 ms is above 165 ms/u);
  // A recorded file made before the clock was named does not separate its runs.
  const stale = { runs: [], measures: { 'a.waitMs': { values: { 1: 400 }, maximumMs: 400 } }, byteMeasures: {} };
  assert.deepEqual(recorded.recordedRunErrors(stale, rules), [`a.waitMs: the recorded file does not separate the runs before ${commit}: record the runs again`]);
});

test('from one commit on every time measure counts only the runs that contain it; byte measures count as before', () => {
  const [own, every] = ['b'.repeat(40), 'e'.repeat(40)];
  const rules = {
    ...RULES, byteReports: { report: 'a' }, speedUps: { 'a.openMs': { commit: own, reason: 'faster' } },
    timeValuesFrom: { commit: every, reason: 'another drive' },
  };
  // Run 1 holds neither commit, 2 only its own, 3 only the common one, 4 and 5 both.
  const holds = { 1: [], 2: [own], 3: [every], 4: [own, every], 5: [own, every] };
  const contains = (run, commit) => holds[run].includes(commit);
  const results = (value) => [{ metricId: 'a.openMs', actual: value }, { metricId: 'a.closeMs', actual: value }];
  const upTo = (last) => recorded.maximaFromRuns(
    Object.fromEntries(Object.keys(holds).slice(0, last).map((run) => [run, results(1000 - 100 * Number(run))])), rules, contains);
  assert.deepEqual(upTo(5), {
    'a.closeMs': { values: { 3: 700, 4: 600, 5: 500 }, maximumMs: 700, valuesBefore: { 1: 900, 2: 800 } },
    'a.openMs': { values: { 4: 600, 5: 500 }, maximumMs: 600, countedFrom: own, valuesBefore: { 1: 900, 2: 800, 3: 700 } },
  });
  const contract = { 'a.openMs': budget(2000), 'a.closeMs': budget(2000) };
  assert.deepEqual(recorded.ceilingErrors(contract, { measures: upTo(2) }, rules), [], 'no limit is judged by the older values');
  assert.equal(recorded.unjudged('a.closeMs', upTo(3)['a.closeMs'], rules), `waiting for 1 more run that contains ${every.slice(0, 12)}: another drive`);
  assert.equal(recorded.ceilingErrors(contract, { measures: upTo(5) }, rules).length, 2, 'enough runs judge the limits again');

  const bytes = recorded.byteMaximaFromRuns({ 1: [{ report: 'report', key: 'bytes', actual: 10 }] }, rules, contains);
  assert.deepEqual(bytes['a.bytes'], { values: { 1: 10 }, maximumBytes: 10 });

  const file = { runs: [], measures: {}, byteMeasures: {} };
  assert.deepEqual(recorded.recordedRunErrors(file, rules), [], 'a file from before the rule');
  assert.deepEqual(recorded.recordedRunErrors({ ...file, timeValuesFrom: every }, rules), []);
  assert.match(recorded.recordedRunErrors({ ...file, timeValuesFrom: own }, rules)[0], /record the runs again/);
  const real = readJson(recorded.RULES_PATH).timeValuesFrom;
  assert.match(real.commit, /^[0-9a-f]{40}$/u);
  assert.ok(real.reason);
});

test('every measure whose clock could end late is named, and its limit waits for runs with the new clock', () => {
  const rules = readJson(recorded.RULES_PATH);
  const maxima = readJson(recorded.MAXIMA_PATH);
  const { ids, commit } = rules.frameClock;
  assert.match(commit, /^[0-9a-f]{40}$/u);
  const contract = timesContract.loadPerformanceTimesContract();
  assert.deepEqual(ids, [...new Set(ids)].sort());
  for (const id of ids) {
    assert.ok(contract[id], id);
    assert.equal(id in rules.speedUps, false, `${id}: one commit a measure, and the clock is the later one`);
    if (maxima.measures[id]) assert.equal(maxima.measures[id].countedFrom, commit, id);
  }
  // Clocks known to have ended on a retrying wait, on a click in the tree that checks the tree first, and in a scroll loop.
  for (const id of ['selected-artist.tagEditorFocusMs', 'selected-artist.galleryReturnMs', 'artist-family-local-managed-chrome.cosmicChipAddReadyMs']) assert.ok(ids.includes(id), id);
  // The two scan targets time their searches with one shared step, and the two searches of search-browse wait alike.
  for (const key of ['scanSearchMs', 'scanArtistSearchMs']) {
    for (const target of ['search-during-scan', 'presses-during-scan-worker']) assert.ok(ids.includes(`${target}.${key}`), `${target}.${key}`);
  }
  for (const key of ['searchBrowseReadyMs', 'firstUseSearchGalleryReadyMs', 'repeatedSearchGalleryReadyMs']) assert.ok(ids.includes(`search-browse.${key}`), key);
  assert.equal(ids.includes('all-artists-local-managed-chrome.startupFirstAlbumsMs'), false, 'a clock read on the page is judged');
  for (const id of rules.waitingForCoverReads.ids) assert.equal(recorded.unjudged(id, maxima.measures[id], rules), rules.waitingForCoverReads.reason, id);
});

// The settle wait before the timed close ended the two speeds of these closes; the exception is not for ever.
test('each named speed-up is recorded from its commit on, by the runs its rule names', () => {
  const rules = readJson(recorded.RULES_PATH);
  const maxima = readJson(recorded.MAXIMA_PATH);
  assert.ok(Object.keys(rules.speedUps).length >= 1);
  for (const [metricId, { commit, runs, reason }] of Object.entries(rules.speedUps)) {
    assert.match(commit, /^[0-9a-f]{40}$/u, metricId);
    assert.ok(reason, metricId);
    assert.equal(runs.length, rules.minimumRuns, metricId);
    const measure = maxima.measures[metricId] || maxima.byteMeasures[metricId];
    assert.equal(measure.countedFrom, commit, metricId);
    const leftWindow = (run) => Number(run) < Number(maxima.runs[0]);
    assert.deepEqual(runs.filter((run) => !(run in measure.values) && !leftWindow(run)), [], metricId);
  }
  for (const metricId of Object.keys(rules.watchList)) assert.ok(timesContract.loadPerformanceTimesContract()[metricId], metricId);
});

test('the slowest value of a measure is the row a case with several values of it reports', async () => {
  const { evaluateTimingBudget, slowestTimingOutcome } = await import('../e2e/helpers/timingBudget.js');
  const search = { metricId: 'x.searchReadyMs', targetMaximum: 100, graceMs: 200 };
  const reenter = { metricId: 'x.reenterMs', targetMaximum: 100, graceMs: 200 };
  const timings = [['a', evaluateTimingBudget(40, search)], ['b', evaluateTimingBudget(90, reenter)],
    ['c', evaluateTimingBudget(250, search)], ['d', evaluateTimingBudget(120, search)]];
  assert.equal(slowestTimingOutcome(timings, search).actualMs, 250);
  assert.equal(slowestTimingOutcome(timings, reenter).actualMs, 90);
  // A value that could not be measured is the worst one: it is never hidden behind a valid one.
  const invalid = slowestTimingOutcome([...timings, ['e', evaluateTimingBudget(undefined, search)]], search);
  assert.equal(invalid.status, 'hard-fail');
  assert.ok(Number.isNaN(invalid.actualMs));
  assert.throws(() => slowestTimingOutcome(timings, { metricId: 'x.neverMeasuredMs' }), /no timing of x\.neverMeasuredMs was measured/);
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

// The notification history case opens Cover Lookup twice: from a notification and, after the history traversal, from
// Album Details in the gallery. Both are judged; the second was judged under the first one's id and written nowhere.
test('the gallery Cover Lookup of the notification history case is a row of its own, judged as before', () => {
  const path = require('node:path');
  const read = (...parts) => fs.readFileSync(path.resolve(__dirname, '..', ...parts), 'utf8').replace(/\r\n/g, '\n');
  const fixtures = read('e2e', 'support', 'performanceFixtures.js');
  const block = fixtures.slice(fixtures.indexOf('  notificationHistoryLocalReport: async ('));
  const declared = block.slice(0, block.indexOf('\n  },\n')).match(/expectedTimingMetricIds: \[([^\]]*)\]/)[1];
  const id = 'notification-history.galleryCoverLookupModalReadyMs';
  assert.ok(declared.includes(`'${id}'`), 'the report expects the row');
  const spec = read('e2e', 'syntheticLargeLibrary', 'notificationHistoryPerformance.spec.js');
  assert.ok(spec.includes(`const GALLERY_COVER_LOOKUP_BUDGET = performanceTimingBudget('${id}');`));
  // Each open is judged by its own budget, and each judged value is the one its row records.
  assert.ok(spec.includes("expectTimingBudget(expect, notificationCoverLookup.durationMs, COVER_LOOKUP_BUDGET, 'notification Cover Lookup modal ready');"));
  assert.ok(spec.includes("expectTimingBudget(expect, coverLookup.durationMs, GALLERY_COVER_LOOKUP_BUDGET, 'gallery Cover Lookup modal ready');"));
  assert.ok(spec.includes('coverLookupModalReadyMs: notificationCoverLookup.durationMs,'));
  assert.ok(spec.includes('galleryCoverLookupModalReadyMs: coverLookup.durationMs,'));
  assert.ok(spec.includes("['galleryCoverLookupModalReadyMs', metrics.galleryCoverLookupModalReadyMs, GALLERY_COVER_LOOKUP_BUDGET],"));
  // The same limits the check had under the borrowed id: what fails, and at what time, does not change.
  const times = JSON.parse(read('ci', 'performance-times.json'));
  assert.deepEqual(times[id], times['notification-history.coverLookupModalReadyMs']);
  assert.deepEqual(times[id].ci, { targetMs: 1000, graceMs: 400, hardCeilingMs: 1400 });
});

// A hard judgement that throws ends the case before its rows are written. The measure is noted the moment it is
// measured, in memory and with no work in the page, and judged on the next line as before: the failure is the same
// line, moment and budget, and the number it failed with is already in the report.
test('a measure of the notification history case is noted before its hard judgement, never judged later or softly instead', () => {
  const path = require('node:path');
  const spec = fs.readFileSync(path.resolve(__dirname, '..', 'e2e', 'syntheticLargeLibrary', 'notificationHistoryPerformance.spec.js'), 'utf8')
    .replace(/\r\n/g, '\n');
  const judged = [
    ["expectTimingBudget(expect, drawerOpen.durationMs, DRAWER_BUDGET, 'notification drawer open');", "notificationHistoryLocalReport.recordMeasuredTiming(DRAWER_BUDGET, 'drawerOpenMs', drawerOpen.durationMs);"],
    ["expectTimingBudget(expect, durationMs, PAGE_BUDGET, 'notification history page');", "notificationHistoryLocalReport.recordMeasuredTiming(PAGE_BUDGET, 'paginationMaximumMs', Math.max(...paginationTimings));"],
    ["expectTimingBudget(expect, search.durationMs, SEARCH_BUDGET, 'post-notification search gallery ready');", "notificationHistoryLocalReport.recordMeasuredTiming(SEARCH_BUDGET, 'searchGalleryReadyMs', search.durationMs);"],
    ["expectTimingBudget(expect, treeSelection.durationMs, TREE_BUDGET, 'post-notification tree selection gallery ready');", "notificationHistoryLocalReport.recordMeasuredTiming(TREE_BUDGET, 'treeGalleryReadyMs', treeSelection.durationMs);"],
    ["expectTimingBudget(expect, notificationCoverLookup.durationMs, COVER_LOOKUP_BUDGET, 'notification Cover Lookup modal ready');", "notificationHistoryLocalReport.recordMeasuredTiming(COVER_LOOKUP_BUDGET, 'coverLookupModalReadyMs', notificationCoverLookup.durationMs);"],
    ["expectTimingBudget(expect, coverLookup.durationMs, GALLERY_COVER_LOOKUP_BUDGET, 'gallery Cover Lookup modal ready');", "notificationHistoryLocalReport.recordMeasuredTiming(GALLERY_COVER_LOOKUP_BUDGET, 'galleryCoverLookupModalReadyMs', coverLookup.durationMs);"],
    ["expectTimingBudget(expect, galleryScroll.durationMs, GALLERY_SCROLL_BUDGET, 'post-notification gallery scroll');", "notificationHistoryLocalReport.recordMeasuredTiming(GALLERY_SCROLL_BUDGET, 'galleryScrollMs', galleryScroll.durationMs);"],
    // The longest browser task of each interaction, by its own budget.
    ["expectTimingBudget(expect, drawerOpen.maxLongTaskMs, LONG_TASK_BUDGETS.drawerOpenLongTaskMs, 'notification drawer long task');", "notificationHistoryLocalReport.recordMeasuredTiming(LONG_TASK_BUDGETS.drawerOpenLongTaskMs, 'drawerOpenLongTaskMs', drawerOpen.maxLongTaskMs);"],
    ["expectTimingBudget(expect, historyScroll.maxLongTaskMs, LONG_TASK_BUDGETS.historyScrollLongTaskMs, 'notification history scroll long task');", "notificationHistoryLocalReport.recordMeasuredTiming(LONG_TASK_BUDGETS.historyScrollLongTaskMs, 'historyScrollLongTaskMs', historyScroll.maxLongTaskMs);"],
    ["expectTimingBudget(expect, search.maxLongTaskMs, LONG_TASK_BUDGETS.searchLongTaskMs, 'post-notification search long task');", "notificationHistoryLocalReport.recordMeasuredTiming(LONG_TASK_BUDGETS.searchLongTaskMs, 'searchLongTaskMs', search.maxLongTaskMs);"],
    ["expectTimingBudget(expect, treeSelection.maxLongTaskMs, LONG_TASK_BUDGETS.treeSelectionLongTaskMs, 'post-notification tree selection long task');", "notificationHistoryLocalReport.recordMeasuredTiming(LONG_TASK_BUDGETS.treeSelectionLongTaskMs, 'treeSelectionLongTaskMs', treeSelection.maxLongTaskMs);"],
    ["expectTimingBudget(expect, notificationCoverLookup.maxLongTaskMs, LONG_TASK_BUDGETS.coverLookupLongTaskMs, 'notification Cover Lookup long task');", "notificationHistoryLocalReport.recordMeasuredTiming(LONG_TASK_BUDGETS.coverLookupLongTaskMs, 'coverLookupLongTaskMs', notificationCoverLookup.maxLongTaskMs);"],
    ["expectTimingBudget(expect, coverLookup.maxLongTaskMs, LONG_TASK_BUDGETS.galleryCoverLookupLongTaskMs, 'gallery Cover Lookup long task');", "notificationHistoryLocalReport.recordMeasuredTiming(LONG_TASK_BUDGETS.galleryCoverLookupLongTaskMs, 'galleryCoverLookupLongTaskMs', coverLookup.maxLongTaskMs);"],
    ["expectTimingBudget(expect, galleryScroll.maxLongTaskMs, LONG_TASK_BUDGETS.galleryScrollLongTaskMs, 'post-notification gallery scroll long task');", "notificationHistoryLocalReport.recordMeasuredTiming(LONG_TASK_BUDGETS.galleryScrollLongTaskMs, 'galleryScrollLongTaskMs', galleryScroll.maxLongTaskMs);"],
  ];
  for (const [judgement, note] of judged) {
    const at = spec.indexOf(judgement);
    assert.ok(at > 0 && spec.indexOf(judgement, at + 1) === -1, `judged once, hard: ${judgement}`);
    const before = spec.slice(0, at).trimEnd().split('\n').at(-1).trim();
    assert.equal(before, note, 'the line before the judgement notes the same value under the same budget');
  }
});

test('timings noted before a failure reach the report apart from a completed case\'s rows', async () => {
  const path = require('node:path');
  const vm = require('node:vm');
  const { evaluateTimingBudget } = await import('../e2e/helpers/timingBudget.js');
  const fixtures = fs.readFileSync(path.resolve(__dirname, '..', 'e2e', 'support', 'performanceFixtures.js'), 'utf8').replace(/\r\n/g, '\n');
  const from = fixtures.indexOf('async function useSyntheticPerformanceReportFixture(');
  const source = fixtures.slice(from, fixtures.indexOf('\nexport const test = base.extend(', from));
  const run = async (body) => {
    const published = [];
    const fixture = vm.runInNewContext(`(${source})`, {
      noteTimingCheckpoint: () => {}, writeCaseLoad: async () => {}, writeSlowMeasures: async () => [],
      evaluateTimingBudget,
      sampleMemoryPoint: async () => ({}),
      createPerformanceCheckpointRecorder: () => ({ checkpoints: [], recordTimingCheckpoint: () => {}, recordTextCheckpoint: () => {} }),
    });
    const config = { runLabel: 'r', reportId: 'report', caseId: 'case', title: 't', intro: 'i', buildSummaryCards: () => [], expectedTimingMetricIds: ['m.a', 'm.b'] };
    let failure = null;
    await fixture({ page: {}, performanceReport: { publishRun: (run) => published.push(run) } }, async (report) => {
      // Playwright runs a fixture's teardown after a body that threw.
      try { await body(report); } catch (error) { failure = error; }
    }, config);
    return { rawMetrics: published[0].rawMetrics, failure };
  };
  const budget = (metricId) => ({ metricId, contractName: 'ci', targetMaximum: 100, graceMs: 50, hardCeiling: 150 });
  const failed = await run(async (report) => {
    report.recordMeasuredTiming(budget('m.a'), 'aMs', 80);
    report.recordMeasuredTiming(budget('m.b'), 'bMaximumMs', 120);
    // A running maximum replaces its earlier note: one row a measure.
    assert.equal(report.recordMeasuredTiming(budget('m.b'), 'bMaximumMs', 400).passed, false);
    throw new Error('hard ceiling');
  });
  assert.match(failed.failure.message, /hard ceiling/);
  assert.equal(failed.rawMetrics.benchmarkValidation, undefined, 'an unfinished case never publishes its rows as complete');
  assert.deepEqual(JSON.parse(JSON.stringify(failed.rawMetrics.timingsBeforeFailure)), [
    { key: 'aMs', metricId: 'm.a', contractName: 'ci', units: 'ms', actual: 80, targetMaximum: 100, graceMs: 50, hardCeiling: 150, performanceStatus: 'target-met', passed: true },
    { key: 'bMaximumMs', metricId: 'm.b', contractName: 'ci', units: 'ms', actual: 400, targetMaximum: 100, graceMs: 50, hardCeiling: 150, performanceStatus: 'hard-fail', passed: false },
  ]);
  const complete = await run(async (report) => {
    report.recordMeasuredTiming(budget('m.a'), 'aMs', 80);
    report.recordTerminalTimingOutcome('m.a', 'aMs', evaluateTimingBudget(80, budget('m.a')));
    report.recordTerminalTimingOutcome('m.b', 'bMaximumMs', evaluateTimingBudget(120, budget('m.b')));
    report.recordContractCompletion();
  });
  assert.equal(complete.rawMetrics.timingsBeforeFailure, undefined);
  assert.deepEqual(Array.from(complete.rawMetrics.benchmarkValidation.results, (row) => row.metricId), ['m.a', 'm.b']);
});

// config.reportedTimings: a time the case only reported is judged as the case completes, by the slowest value under its
// name, and a value that is missing fails.
test('a reported time becomes a judged row of its report as the case completes', async () => {
  const path = require('node:path');
  const vm = require('node:vm');
  const { evaluateTimingBudget, expectTimingBudget } = await import('../e2e/helpers/timingBudget.js');
  const fixtures = fs.readFileSync(path.resolve(__dirname, '..', 'e2e', 'support', 'performanceFixtures.js'), 'utf8').replace(/\r\n/g, '\n');
  const from = fixtures.indexOf('async function useSyntheticPerformanceReportFixture(');
  const source = fixtures.slice(from, fixtures.indexOf('\nexport const test = base.extend(', from));
  const run = async (body) => {
    const failures = [];
    const judge = (actual, message) => ({
      toBeGreaterThanOrEqual: (limit) => { if (!(actual >= limit)) failures.push(message); },
      toBeLessThanOrEqual: (limit) => { if (!(actual <= limit)) failures.push(message); },
    });
    const published = [];
    const checkpoints = [];
    const fixture = vm.runInNewContext(`(${source})`, {
      writeCaseLoad: async () => {}, writeSlowMeasures: async () => [],
      evaluateTimingBudget, expectTimingBudget, expect: { soft: judge }, noteTimingCheckpoint: () => {}, sampleMemoryPoint: async () => ({}),
      performanceTimingBudget: (metricId) => ({ metricId, contractName: 'ci', targetMaximum: 100, graceMs: 50, hardCeiling: 150 }),
      createPerformanceCheckpointRecorder: () => ({ checkpoints, recordTimingCheckpoint: (entry) => checkpoints.push(entry) }),
    });
    await fixture({ page: {}, performanceReport: { publishRun: (entry) => published.push(entry) } }, body, {
      runLabel: 'r', reportId: 'report', caseId: 'case', title: 't', intro: 'i', buildSummaryCards: () => [], expectedTimingMetricIds: ['m.first'],
      reportedTimings: [['m.payloadMs', 'payloadMs', 'From the metrics'], ['m.checkpointMs', 'a-checkpoint', 'From a checkpoint']],
    });
    return { validation: published[0].rawMetrics.benchmarkValidation, failures };
  };
  const finish = async (report, payload, times) => {
    for (const timingMs of times) await report.recordTimingCheckpoint({ key: 'a-checkpoint', label: 'l', timingMs });
    report.setMetricsPayload(payload);
    report.recordTerminalTimingOutcome('m.first', 'first', evaluateTimingBudget(10, { metricId: 'm.first', contractName: 'ci', targetMaximum: 100, graceMs: 50, hardCeiling: 150 }));
    report.recordContractCompletion();
  };
  const good = await run((report) => finish(report, { payloadMs: 0 }, [30, 120, 60]));
  assert.deepEqual(good.failures, []);
  assert.deepEqual(Array.from(good.validation.expectedMetricIds), ['m.first', 'm.payloadMs', 'm.checkpointMs']);
  assert.deepEqual(Array.from(good.validation.results, ({ metricId, key, actual, passed }) => [metricId, key, actual, passed]),
    [['m.first', 'first', 10, true], ['m.payloadMs', 'payloadMs', 0, true], ['m.checkpointMs', 'checkpointMs', 120, true]]);
  const slow = await run((report) => finish(report, { payloadMs: 151 }, [30]));
  assert.equal(slow.failures.length, 1);
  assert.match(slow.failures[0], /HARD FAIL: From the metrics took 151 ms/);
  const missing = await run((report) => finish(report, {}, [30]));
  assert.ok(missing.failures.length > 0 && missing.failures.every((line) => line.includes('From the metrics')), missing.failures.join());
  assert.equal(missing.validation.results[1].passed, false);
  const unfinished = await run((report) => { report.setMetricsPayload({ payloadMs: 400 }); });
  assert.deepEqual([unfinished.validation, unfinished.failures], [undefined, []], 'a case that did not complete judges nothing more');
});

test('each value the reports held without a limit is judged, within the rule from its recorded runs', () => {
  const path = require('node:path');
  const read = (...parts) => fs.readFileSync(path.resolve(__dirname, '..', ...parts), 'utf8').replace(/\r\n/g, '\n');
  const rules = JSON.parse(read('ci', 'performance-limit-rules.json'));
  const times = JSON.parse(read('ci', 'performance-times.json'));
  const { runs, maximumMs } = rules.reportedMaxima;
  assert.ok(runs.length >= rules.minimumRuns);
  const judges = ['support/performanceFixtures.js', 'helpers/syntheticPerformanceBenchmark.js', 'utilityProblematicFiles/utilityProblematicFiles.spec.js']
    .map((file) => read('e2e', ...file.split('/')));
  for (const [metricId, maximum] of Object.entries(maximumMs)) {
    assert.ok(times[metricId].ci.hardCeilingMs <= recorded.allowedCeilingMs(maximum, rules), metricId);
    const [report, key] = metricId.split('.');
    assert.ok(judges.some((source) => source.includes(`['${metricId}', `) || source.includes(`performanceTimingBudget('${metricId}')`)
      || (source.includes(`id: '${report}'`) && source.includes(`key: '${key}'`))), `${metricId} is judged`);
  }
  // Every source a report names is one its case writes.
  const declared = [...judges[0].matchAll(/^ {8}\['([^']+)', '([^']+)', '[^']+'\],$/gm)].filter(([, id]) => id in maximumMs);
  assert.equal(declared.length, 27);
  const specs = ['scanPerformance/scanPerformance.spec.js', ...['coldStartFirstPage', 'gallerySourceSwitch', 'searchBrowse', 'editTagsPostEditPerformance']
    .map((name) => `syntheticLargeLibrary/${name}.spec.js`)].map((file) => read('e2e', ...file.split('/')));
  for (const [, metricId, source] of declared) {
    assert.ok(specs.some((spec) => (source.includes('-') ? spec.includes(`key: '${source}'`) : new RegExp(`\\b${source}\\b`).test(spec))), `${metricId}: ${source}`);
  }
});

// The Artist Tree target holds the HTML reload gate's measures. It keeps the runner's handling (no report of its
// own, no attempt evidence), and each judging case publishes a small run under a report id of its own.
test('the Artist Tree cases publish every timing they judge, under report ids the runner carries', () => {
  const path = require('node:path');
  const read = (...parts) => fs.readFileSync(path.resolve(__dirname, '..', ...parts), 'utf8').replace(/\r\n/g, '\n');
  const { _private } = require('../../scripts/run-performance-playwright.cjs');
  const target = _private.resolvePerformanceTarget('artist-tree-scroll-navigation');
  assert.equal(target.reportId, undefined, 'the runner expects no report of the target itself');
  assert.deepEqual(target.extraReportIds, ['artistTreeJumpsLocal', 'artistTreeContinuationLocal', 'artistTreeWindowsLocal']);
  const runner = read('..', 'scripts', 'run-performance-playwright.cjs');
  assert.ok(runner.includes("relocateTargetHistory(path.join(batchRoot, 'history'), targetRoot, [target.reportId, ...(target.extraReportIds || [])])"));

  const fixtures = read('e2e', 'support', 'performanceFixtures.js');
  const spec = read('e2e', 'syntheticLargeLibrary', 'artistTreeScrollNavigation.spec.js');
  const ROOT = 'artist-tree-scroll-navigation.rootHtmlResponseMs';
  const expected = {
    artistTreeJumpsLocal: [ROOT, 'artist-tree-scroll-navigation.rootHtmlAfterBrowsingMs', 'artist-tree-scroll-navigation.jumpAlignedMs'],
    artistTreeContinuationLocal: [ROOT, 'artist-tree-scroll-navigation.continuationCommittedMs'],
    artistTreeWindowsLocal: [ROOT],
  };
  for (const [reportId, ids] of Object.entries(expected)) {
    const block = fixtures.slice(fixtures.indexOf(`  ${reportId}Report: async (`));
    const body = block.slice(0, block.indexOf('\n  },\n'));
    assert.ok(body.includes(`reportId: '${reportId}'`), reportId);
    const declared = [...body.match(/expectedTimingMetricIds: \[([^\]]*)\]/)[1].matchAll(/'([^']+)'/g)].map(([, id]) => id);
    assert.deepEqual(declared.sort(), [...ids].sort(), reportId);
    assert.ok(spec.includes(`${reportId}Report,`), `a case asks for ${reportId}Report`);
  }
  // First load and after browsing stay two measures, with the same limits.
  const times = JSON.parse(read('ci', 'performance-times.json'));
  assert.deepEqual(times['artist-tree-scroll-navigation.rootHtmlAfterBrowsingMs'], times[ROOT]);
  assert.deepEqual(times[ROOT].ci, { targetMs: 150, graceMs: 50, hardCeilingMs: 200 });
  assert.ok(spec.includes("'Root HTML after browsing', { budget: ROOT_HTML_AFTER_BROWSING_BUDGET,"));
  // Judged hard where it was judged: the same judgement lines, each once or as often as before.
  const count = (text) => spec.split(text).length - 1;
  assert.equal(count('expectTimingBudgetOutcome(expect, timing, `Artist jump to ${artist}`);'), 1);
  assert.equal(count("expectTimingBudgetOutcome(expect, htmlTiming, 'Root HTML response');"), 3);
  assert.equal(count("expectTimingBudgetOutcome(expect, reloadTiming, 'Root HTML after browsing');"), 1);
  assert.equal(count("expectTimingBudgetOutcome(expect, continuationTiming, 'Root gallery continuation commit');"), 1);
  assert.equal(count('expect.soft'), 0, 'no judgement became soft');
  // Each value is noted the moment it is measured: in the helper that measures it, before anything else is awaited.
  assert.match(spec, /const timing = evaluateTimingBudget\(performance\.now\(\) - jumpStartedAt, JUMP_ALIGNED_BUDGET\);\n  await stopClock\(\);\n  onTiming\?\.\(timing\.actualMs\);\n/);
  assert.match(spec, /const htmlTiming = evaluateTimingBudget\(response\.request\(\)\.timing\(\)\.responseEnd, budget\);\n  onTiming\?\.\(htmlTiming\.actualMs\);\n/);
  assert.match(spec, /CONTINUATION_COMMITTED_BUDGET,\n    \);\n    artistTreeContinuationLocalReport\.recordMeasuredTiming\(CONTINUATION_COMMITTED_BUDGET, 'continuationCommittedMs', continuationDuration\);\n/);
  // The jump row is a maximum, and its label says of what.
  assert.ok(spec.includes("['jumpAlignedMaximumMs', 'Slowest artist jump of the case (maximum of its jumps)', JUMP_ALIGNED_BUDGET, Math.max(...jumpTimings)],"));
});

test('two cases that publish one measure in a run end as that run\'s single maximum', () => {
  const path = require('node:path');
  const directory = fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'two-reports-one-measure-'));
  const metricId = 'artist-tree-scroll-navigation.rootHtmlResponseMs';
  const write = (artifact, report, actual) => {
    const folder = path.join(directory, artifact, 'history', report, 'runs', 'stamp');
    fs.mkdirSync(folder, { recursive: true });
    fs.writeFileSync(path.join(folder, 'metrics.json'), JSON.stringify({ rawMetrics: { benchmarkValidation: { results: [
      { metricId, contractName: 'ci', units: 'ms', actual, passed: true },
    ] } } }));
  };
  // Two cases in one job, and a third in the job of another part of the same target.
  write('performance-result-part-1', 'artistTreeJumpsLocal', 91.4);
  write('performance-result-part-1', 'artistTreeContinuationLocal', 133.2);
  write('performance-result-part-2', 'artistTreeWindowsLocal', 118);
  const results = recorded.runResults(directory);
  assert.equal(results.length, 3);
  const maxima = recorded.maximaFromRuns({ 501: results }, { excludedRuns: {} });
  assert.deepEqual(maxima[metricId], { values: { 501: 133.2 }, maximumMs: 133.2 });
  fs.rmSync(directory, { recursive: true, force: true });
});

// The Edit Tags post-edit case judged five values hard under budgets written in the spec, with no measure id, so no
// run recorded them. The same numbers are now measures of the contract, noted before each judgement.
test('the Edit Tags post-edit case notes and reports the five values it judges hard, under the budgets it had', () => {
  const path = require('node:path');
  const read = (...parts) => fs.readFileSync(path.resolve(__dirname, '..', ...parts), 'utf8').replace(/\r\n/g, '\n');
  const spec = read('e2e', 'syntheticLargeLibrary', 'editTagsPostEditPerformance.spec.js');
  const fixtures = read('e2e', 'support', 'performanceFixtures.js');
  const times = JSON.parse(read('ci', 'performance-times.json'));
  const had = {
    concurrentProbeMaximumMs: [800, 400], saveCommitMs: [600, 300], saveGalleryPatchMs: [200, 200],
    typoSaveResponseToSavedMs: [100, 200], saveResponseToSavedMaximumMs: [100, 200],
  };
  const block = fixtures.slice(fixtures.indexOf('  editTagsPostEditLocalReport: async ('));
  const declared = block.slice(0, block.indexOf('\n  },\n'));
  for (const [key, [targetMs, graceMs]] of Object.entries(had)) {
    const triplet = { targetMs, graceMs, hardCeilingMs: targetMs + graceMs };
    assert.deepEqual(times[`edit-tags-post-edit.${key}`], { local: triplet, ci: triplet }, key);
    assert.ok(declared.includes(`'edit-tags-post-edit.${key}'`), `${key} is a declared row`);
    assert.ok(spec.includes(`['${key}', `), `${key} is written as a row`);
  }
  assert.doesNotMatch(spec, /defineTimingBudget/, 'no budget of the case is written in the spec');
  // Each hard judgement is still there, once, and the statement before it notes the value it judges.
  const judged = [
    ['for (const probe of exactIncidentProbes) {', "judged.concurrentProbeMaximumMs = editTagsPostEditLocalReport.recordMeasuredTiming(\n          CONCURRENT_PROBE_BUDGET, 'concurrentProbeMaximumMs', metrics.exactIncidentProbeMaxMs);"],
    ["expectTimingBudget(\n          expect,\n          result.payload.phase_timings_ms?.postgres_commit,\n          SAVE_COMMIT_BUDGET,", "judged.saveCommitMs = editTagsPostEditLocalReport.recordMeasuredTiming(\n          SAVE_COMMIT_BUDGET, 'saveCommitMs', result.payload.phase_timings_ms?.postgres_commit);"],
    ["expectTimingBudget(\n          expect,\n          commitStages['relation_publication.gallery_membership'],\n          SAVE_GALLERY_PATCH_BUDGET,", "judged.saveGalleryPatchMs = editTagsPostEditLocalReport.recordMeasuredTiming(\n          SAVE_GALLERY_PATCH_BUDGET, 'saveGalleryPatchMs', commitStages['relation_publication.gallery_membership']);"],
    ["expectTimingBudget(\n          expect,\n          result.postSaveTimeline.responseToSavedMs,\n          TYPO_RESPONSE_TO_SAVED_BUDGET,", "judged.typoSaveResponseToSavedMs = editTagsPostEditLocalReport.recordMeasuredTiming(\n          TYPO_RESPONSE_TO_SAVED_BUDGET, 'typoSaveResponseToSavedMs', result.postSaveTimeline.responseToSavedMs);"],
    ["expectTimingBudget(\n            expect,\n            result.postSaveTimeline.responseToSavedMs,\n            RESPONSE_TO_SAVED_BUDGET,", "judged.saveResponseToSavedMaximumMs = editTagsPostEditLocalReport.recordMeasuredTiming(\n            RESPONSE_TO_SAVED_BUDGET, 'saveResponseToSavedMaximumMs', Math.max(...responseToSavedTimingsMs));"],
  ];
  for (const [judgement, note] of judged) {
    const at = spec.indexOf(judgement);
    assert.ok(at > 0 && spec.indexOf(judgement, at + 1) === -1, `judged once, hard: ${judgement}`);
    assert.ok(spec.slice(0, at).trimEnd().endsWith(note), `noted just before: ${judgement}`);
  }
});

// The All Artists case judged the Album Details shell and decoded cover under their contract budgets and handed the
// outcomes to a report that only writes the benchmark's rows, so neither value was ever recorded.
test('the All Artists benchmark writes the Album Details shell and cover it judges', async () => {
  const path = require('node:path');
  const { ALL_ARTISTS_LOCAL_BENCHMARK, evaluateAllArtistsLocalBenchmark, buildBenchmarkValidationPayload } = await import('../e2e/helpers/syntheticPerformanceBenchmark.js');
  const rows = Object.fromEntries(ALL_ARTISTS_LOCAL_BENCHMARK.expectations.map((expectation) => [expectation.key, expectation]));
  for (const [key, checkpointKey] of [['albumDetailsShellMs', 'album-details-shell'], ['albumDetailsCoverMs', 'album-details-cover']]) {
    assert.equal(rows[key].metricId, `all-artists-local-managed-chrome.${key}`);
    assert.equal(rows[key].checkpointKey, checkpointKey);
    assert.equal(rows[key].metricPath, key);
  }
  const payload = buildBenchmarkValidationPayload(evaluateAllArtistsLocalBenchmark({ albumDetailsShellMs: 61, albumDetailsCoverMs: 240 }));
  const written = Object.fromEntries(payload.results.map((row) => [row.metricId, row.actual]));
  assert.equal(written['all-artists-local-managed-chrome.albumDetailsShellMs'], 61);
  assert.equal(written['all-artists-local-managed-chrome.albumDetailsCoverMs'], 240);
  const spec = fs.readFileSync(path.resolve(__dirname, '..', 'e2e', 'syntheticLargeLibrary', 'allArtistsResponsiveness.spec.js'), 'utf8');
  assert.doesNotMatch(spec, /allArtistsLocalReport\.recordTerminalTimingOutcome/, 'no outcome is handed to a report that drops it');
  assert.match(spec, /expectTimingBudget\(expect\.soft, timingMs, ALBUM_DETAILS_BUDGETS\[key\], label\);/, 'judged where it was');
});

// The selected-artist target judged three timings that no run recorded: the cold selected gallery and the cold Home
// of its stale-projection case (hard, from attachments only) and the Album Details close of its measured case.
test('the selected-artist cases write the cold gallery, the cold Home and the Album Details close they judge', () => {
  const path = require('node:path');
  const read = (...parts) => fs.readFileSync(path.resolve(__dirname, '..', ...parts), 'utf8').replace(/\r\n/g, '\n');
  const spec = read('e2e', 'syntheticLargeLibrary', 'selectedArtist.spec.js');
  const fixtures = read('e2e', 'support', 'performanceFixtures.js');
  const declared = (reportId) => {
    const block = fixtures.slice(fixtures.indexOf(`  ${reportId}Report: async (`));
    const body = block.slice(0, block.indexOf('\n  },\n'));
    assert.ok(body.includes(`reportId: '${reportId}'`), reportId);
    return [...body.match(/expectedTimingMetricIds: \[([^\]]*)\]/)[1].matchAll(/'([^']+)'/g)].map(([, id]) => id);
  };
  assert.deepEqual(declared('selectedArtistColdLocal'), ['selected-artist.coldSelectedGalleryMs', 'selected-artist.coldHomeMs']);
  assert.ok(declared('selectedArtistFocusedLocal').includes('selected-artist.albumDetailsCloseMs'));
  // The runner still reads the target's measurement from its one report; the cold case's report is beside it.
  const { _private } = require('../../scripts/run-performance-playwright.cjs');
  assert.equal(_private.resolvePerformanceTarget('selected-artist').reportId, 'selectedArtistFocusedLocal');
  // Hard judgements where they were, each value noted on the line before the call that judges it.
  for (const [note, judgement] of [
    ["selectedArtistColdLocalReport.recordMeasuredTiming(COLD_SELECTED_GALLERY_BUDGET, 'coldSelectedGalleryMs', selectedGalleryReadyMs);",
      "await expectAttachedTimingBudget(\n      testInfo,\n      'cold-selected-gallery-timing',\n      selectedGalleryReadyMs,\n      COLD_SELECTED_GALLERY_BUDGET,"],
    ["selectedArtistColdLocalReport.recordMeasuredTiming(COLD_HOME_BUDGET, 'coldHomeMs', homeMs);",
      "await expectAttachedTimingBudget(\n      testInfo,\n      'cold-home-timing',\n      homeMs,\n      COLD_HOME_BUDGET,"],
  ]) {
    const at = spec.indexOf(judgement);
    assert.ok(at > 0 && spec.indexOf(judgement, at + 1) === -1, judgement);
    assert.ok(spec.slice(0, at).trimEnd().endsWith(note), note);
  }
  assert.match(spec, /return expectTimingBudgetOutcome\(expect, outcome, label\);/, 'the attached judgement stays hard');
  // Beside it, when the press was sent inside that clock: recorded, judged by no budget.
  assert.match(spec, /async \(\) => measureActionTime\(\s+\(\) => \{\s+homeBreakdown\.noteClockStart\(\);\s+return navigationPanelActions\.clickAllArtists\(/);
  assert.match(spec, /key: 'recorded-measure',[\s\S]{0,200}timingMs: homeTimeline\.pressAfterClockStartMs,\s+details: \{ metricId: 'selected-artist\.coldHomePressSentMs'/);
  assert.equal('selected-artist.coldHomePressSentMs' in timesContract.loadPerformanceTimesContract(), false);
  assert.match(spec, /recordTerminalTimingOutcome\(\n      ALBUM_DETAILS_CLOSE_BUDGET\.metricId,\n      'albumDetailsCloseMs',\n      expectTimingBudget\(\n        expect\.soft,\n        albumDetailsClose\.durationMs,\n        ALBUM_DETAILS_CLOSE_BUDGET,/);
});

test('a case that judges where it measures writes its rows through one helper', async () => {
  const { publishJudgedTimings } = await import('../e2e/helpers/timingBudget.js');
  const calls = [];
  const report = {
    setMetricsPayload: (payload) => calls.push(['payload', payload]),
    recordTimingCheckpoint: async (checkpoint) => calls.push(['checkpoint', checkpoint.key, checkpoint.label, checkpoint.timingMs]),
    recordTerminalTimingOutcome: (metricId, key, outcome) => calls.push(['row', metricId, key, outcome.actualMs, outcome.status]),
    recordContractCompletion: () => calls.push(['complete']),
  };
  const budget = { metricId: 'm.a', contractName: 'ci', targetMaximum: 100, graceMs: 50, hardCeiling: 150 };
  await publishJudgedTimings(report, [['aMs', 'A', budget, 120]]);
  assert.deepEqual(calls, [
    ['payload', { aMs: 120 }], ['checkpoint', 'aMs', 'A', 120], ['row', 'm.a', 'aMs', 120, 'grace-used'], ['complete'],
  ]);
});

// The gallery artwork diagnostic judged its first decoded cover and its slowest window recovery hard and kept them in
// an attachment only. Its rows are written after the diagnostic's own final memory sample, so they add nothing to it.
test('the gallery artwork diagnostic writes the two timings it judges, after its final sample', () => {
  const path = require('node:path');
  const read = (...parts) => fs.readFileSync(path.resolve(__dirname, '..', ...parts), 'utf8').replace(/\r\n/g, '\n');
  const spec = read('e2e', 'syntheticLargeLibrary', 'longSessionGalleryMemory.spec.js');
  const fixtures = read('e2e', 'support', 'performanceFixtures.js');
  const block = fixtures.slice(fixtures.indexOf('  galleryArtworkDiversityLocalReport: async ('));
  const body = block.slice(0, block.indexOf('\n  },\n'));
  assert.ok(body.includes("reportId: 'galleryArtworkDiversityLocal'"));
  assert.ok(body.includes("expectedTimingMetricIds: ['gallery-artwork-diversity.firstVisibleDecodedMs', 'gallery-artwork-diversity.windowRecoveryMs']"));
  assert.match(spec, /FIRST_VISIBLE_DECODED_BUDGET,\n    \);\n    galleryArtworkDiversityLocalReport\.recordMeasuredTiming\(\n      FIRST_VISIBLE_DECODED_BUDGET, 'firstVisibleDecodedMs', firstVisibleDecodedTiming\.actualMs\);\n/);
  assert.match(spec, /WINDOW_RECOVERY_BUDGET,\n    \);\n    galleryArtworkDiversityLocalReport\.recordMeasuredTiming\(\n      WINDOW_RECOVERY_BUDGET, 'windowRecoveryMaximumMs', slowestWindowRecoveryTiming\.actualMs\);\n/);
  const count = (text) => spec.split(text).length - 1;
  assert.equal(count("expectTimingBudgetOutcome(expect, firstVisibleDecodedTiming, 'First visible decoded gallery artwork');"), 1);
  assert.equal(count("expectTimingBudgetOutcome(expect, slowestWindowRecoveryTiming, 'Slowest decoded gallery window');"), 1);
  const publish = spec.indexOf('await publishJudgedTimings(galleryArtworkDiversityLocalReport, [');
  assert.ok(publish > spec.indexOf("await sample('final')") && publish > spec.indexOf('await cdp.detach()'));
  assert.ok(spec.includes("['windowRecoveryMaximumMs', 'Slowest decoded gallery window (maximum of the traversal)', WINDOW_RECOVERY_BUDGET, slowestWindowRecoveryTiming.actualMs],"));
});

test('the longest browser task of each measured interaction is a report row at its 200 ms limit, kept out of lowering by name', () => {
  const path = require('node:path');
  const rules = require('../ci/performance-limit-rules.json');
  const times = require('../ci/performance-times.json');
  const fixtures = fs.readFileSync(path.join(__dirname, '../e2e/support/performanceFixtures.js'), 'utf8');
  const ids = rules.heldFromLowering.ids;
  assert.equal(ids.length, 25);
  assert.deepEqual(Object.keys(times).filter((id) => id.endsWith('LongTaskMs')).sort(), [...ids].sort());
  const limit = { targetMs: 0, graceMs: 200, hardCeilingMs: 200 };
  for (const id of ids) {
    assert.deepEqual(times[id], { local: limit, ci: limit }, id);
    assert.ok(fixtures.includes(`'${id}'`), `${id} is not a row of a report`);
    const measure = { maximumMs: 0, values: { 1: 0, 2: 0, 3: 0, 4: 0, 5: 0 } };
    assert.equal(recorded.unjudged(id, measure, rules), rules.heldFromLowering.reason);
  }
  assert.match(rules.heldFromLowering.reason, /50 ms/);
  // The spec judges by the contract's number, not a second one of its own.
  for (const spec of ['selectedArtist', 'coverLookupPerformance', 'looseTracksOpenPerformance', 'searchDuringScanPerformance', 'notificationHistoryPerformance']) {
    const source = fs.readFileSync(path.join(__dirname, `../e2e/syntheticLargeLibrary/${spec}.spec.js`), 'utf8');
    assert.doesNotMatch(source, /MAX_INTERACTION_LONG_TASK_MS|defineTimingBudget/, spec);
    assert.match(source, /LongTaskMs/, spec);
  }
});
