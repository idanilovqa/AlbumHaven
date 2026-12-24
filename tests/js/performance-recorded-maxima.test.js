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
