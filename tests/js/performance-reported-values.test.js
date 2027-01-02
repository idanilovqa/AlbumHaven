'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const { compare, formatComparison, unlimited, valuesOfRun, withStampDelays } = require('../../scripts/ci/performance-reported-values.cjs');

const row = (key, actual, hardCeiling = 100) => ({ key, metricId: `target.${key}`, actual, units: 'ms', hardCeiling });

// A run's folder as `gh run download` leaves it, with the given reports of one target.
function runWith(t, ...reports) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'reported-values-test-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  reports.forEach(({ rows = [], raw = {}, checkpoints = [], status = 'passed', failureCategory = null }, index) => {
    const folder = path.join(directory, 'performance-result-target-1', 'history', 'targetLocal', 'runs', `stamp-${index}`);
    fs.mkdirSync(folder, { recursive: true });
    fs.writeFileSync(path.join(folder, 'metrics.json'), JSON.stringify({
      status, timingCheckpoints: checkpoints, rawMetrics: { ...raw, benchmarkValidation: { failureCategory, results: rows } },
    }));
  });
  return directory;
}

test('a value without a limit that got much slower is listed, though the run is green', (t) => {
  const usual = (value) => valuesOfRun(runWith(t, { raw: { pressP95Ms: value, openMs: 40 }, rows: [row('openMs', 40)] }));
  const run = valuesOfRun(runWith(t, { raw: { pressP95Ms: 528.8, openMs: 41 }, rows: [row('openMs', 41)] }));
  const { outliers } = compare(run, [usual(21.5), usual(21.4)]);
  assert.deepEqual(outliers.map(({ id, value, largest, judged, small }) => ({ id, value, largest, judged, small })),
    [{ id: 'targetLocal: pressP95Ms', value: 528.8, largest: 21.5, judged: false, small: false }]);
  assert.match(formatComparison('3', { outliers, unknown: [] }, ['1', '2']), /\| targetLocal: pressP95Ms \| 528\.8 \| 24\.6 \| 21\.5, 21\.4 \| NONE \|/u);
});

test('each value is printed with the processor it was measured on, a run without that record with none', (t) => {
  const on = (model, value) => {
    const directory = runWith(t, { raw: { pressMs: value } });
    if (model) fs.writeFileSync(path.join(directory, 'performance-result-target-1', 'ci-job.json'), JSON.stringify({ machine: { before: { model } } }));
    return valuesOfRun(directory);
  };
  const others = [on('INTEL(R) XEON(R) PLATINUM 8573C', 21.5), on('AMD EPYC 7763 64-Core Processor', 30), on(null, 28)];
  const text = formatComparison('3', compare(on('AMD EPYC 9V74 80-Core Processor', 298.3), others), ['1', '2', '4']);
  assert.match(text, /\| 298\.3 \(EPYC 9V74\) \| 9\.9 \| 21\.5 \(XEON 8573C\), 30 \(EPYC 7763\), 28 \|/u);
});

test('a value of an older run is compared under the name it has today', (t) => {
  const renamed = { 'target.coldMs': 'target.firstMs' };
  const usual = valuesOfRun(runWith(t, { raw: { coldMs: 20 }, rows: [row('coldMs', 20)] }), { renamed });
  const run = valuesOfRun(runWith(t, { raw: { firstMs: 200 }, rows: [row('firstMs', 200)] }), { renamed });
  const { outliers, unknown } = compare(run, [usual]);
  assert.deepEqual([outliers.map(({ id, before }) => [id, before]), unknown], [[['target.firstMs', [20]]], []]);
});

test('an outlier is printed with how late the log was stamped while its clock ran', (t) => {
  const run = valuesOfRun(runWith(t, {
    rows: [{ ...row('openMs', 300), checkpointKey: 'open' }], raw: { otherMs: 400 },
    checkpoints: [{ key: 'open', timingMs: 300, recordedAt: '2026-01-01T00:00:10.000Z' }],
  }));
  const { outliers } = compare(run, [valuesOfRun(runWith(t, { rows: [row('openMs', 100)], raw: { otherMs: 100 } }))]);
  const at = Date.parse('2026-01-01T00:00:10.000Z');
  const delays = [{ at: at - 5000, delayMs: 90 }, { at: at - 200, delayMs: 21 }, { at: at - 100, delayMs: 13 }, { at, delayMs: 2 }];
  const text = formatComparison('2', { outliers: withStampDelays(outliers, run.clocks, () => delays), unknown: [] }, ['1']);
  assert.match(text, /\| target\.openMs \| 300, log stamps 13 ms late \|/u);
  assert.match(text, /\| targetLocal: otherMs \| 400 \|/u);
});

test('of two jobs that measured one value, the processor of the larger number is printed', (t) => {
  const directory = runWith(t, { raw: { pressMs: 40 } });
  const first = path.join(directory, 'performance-result-target-1');
  const second = path.join(directory, 'performance-result-target-2');
  fs.cpSync(first, second, { recursive: true });
  const metrics = path.join(second, 'history', 'targetLocal', 'runs', 'stamp-0', 'metrics.json');
  fs.writeFileSync(metrics, fs.readFileSync(metrics, 'utf8').replace('40', '90'));
  for (const [folder, model] of [[first, 'AMD EPYC 7763 64-Core Processor'], [second, 'AMD EPYC 9V45 96-Core Processor']]) {
    fs.writeFileSync(path.join(folder, 'ci-job.json'), JSON.stringify({ machine: { before: { model } } }));
  }
  assert.equal(valuesOfRun(directory).processors.get('targetLocal: pressMs'), 'EPYC 9V45');
});

test('exactly the ratio is not above it, a small step in milliseconds is marked, a former 0 is an outlier', (t) => {
  const before = valuesOfRun(runWith(t, { raw: { atMs: 20, stepMs: 20, count: 0, rows: 2 } }));
  const run = valuesOfRun(runWith(t, { raw: { atMs: 30, stepMs: 31, count: 1, rows: 4 } }));
  assert.deepEqual(compare(run, [before]).outliers.map(({ id, small }) => [id, small]),
    [['targetLocal: count', false], ['targetLocal: rows', false], ['targetLocal: stepMs', true]]);
});

test('a judged measure is listed once, under its own id, also when a report and a checkpoint repeat its number', (t) => {
  const values = (value) => ({ raw: { openMs: value }, rows: [row('openMs', value)], checkpoints: [{ key: 'open', timingMs: value }] });
  const { outliers } = compare(valuesOfRun(runWith(t, values(300))), [valuesOfRun(runWith(t, values(100)))]);
  assert.deepEqual(outliers.map(({ id, judged }) => [id, judged]), [['target.openMs', true]]);
});

test('a chance match with a judged number in one run does not count as a limit', (t) => {
  const runs = [[7, 7], [7, 9]].map(([judged, free]) => valuesOfRun(runWith(t, { raw: { freeMs: free }, rows: [row('openMs', judged)] })));
  assert.deepEqual(unlimited(runs), [{ id: 'targetLocal: freeMs', values: [7, 9] }]);
});

test('lists and repeated attempts count by their largest; a failed report widens nothing in the runs compared with', (t) => {
  const directory = runWith(t,
    { raw: { samples: [{ ms: 5 }, { ms: 9 }] } },
    { raw: { samples: [{ ms: 90 }] }, failureCategory: 'timing-hard-ceiling' },
    { raw: { samples: [{ ms: 80 }] }, status: 'failed' });
  assert.equal(valuesOfRun(directory).values.get('targetLocal: samples[].ms'), 90);
  assert.equal(valuesOfRun(directory, { onlyPassed: true }).values.get('targetLocal: samples[].ms'), 9);
});

test('a failed case is named, because it can end before its values are written', (t) => {
  const before = valuesOfRun(runWith(t, { raw: { scrollMs: 209 } }));
  const run = valuesOfRun(runWith(t, { status: 'failed' }));
  assert.match(formatComparison('3', compare(run, [before]), ['1'], run.failed), /Failed cases, .*: targetLocal\n/u);
  assert.doesNotMatch(formatComparison('3', compare(before, [before]), ['1'], before.failed), /Failed cases/u);
});

test('what a failed case measured before it ended is compared as well', (t) => {
  const before = valuesOfRun(runWith(t, { rows: [row('scrollMs', 209)] }));
  const run = valuesOfRun(runWith(t, { status: 'failed', raw: { timingsBeforeFailure: [row('openMs', 90), row('scrollMs', 376)] } }));
  const { outliers, unknown } = compare(run, [before]);
  assert.deepEqual(outliers.map(({ id, value, judged }) => [id, value, judged]), [['target.scrollMs', 376, true]]);
  assert.deepEqual(unknown, [{ id: 'target.openMs', value: 90 }]);
});

test('the entries of single albums count together, whatever the album is called in a run', (t) => {
  const run = valuesOfRun(runWith(t, { raw: { loads: { 'artist x1::album x1': { totalMs: 57 }, 'artist x1::album x2': { totalMs: 68 } } } }));
  assert.deepEqual([...run.values], [['targetLocal: loads.{album}.totalMs', 68]]);
});

test('limits and what disturbed a clock are no reported values; a value none of the runs knows is said', (t) => {
  const run = valuesOfRun(runWith(t, { raw: { openLimitMs: 9, clockDisturbances: { gc: 4 }, newMs: 3 } }));
  assert.deepEqual([...run.values.keys()], ['targetLocal: newMs']);
  assert.deepEqual(compare(run, [valuesOfRun(runWith(t, { raw: { otherMs: 1 } }))]).unknown, [{ id: 'targetLocal: newMs', value: 3 }]);
});
