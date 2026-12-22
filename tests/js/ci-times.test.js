const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const times = require('../../scripts/ci/ci-times.cjs');

function store(units = {}, setups = {}) {
  return { ...times.emptyStore(), units, setups };
}

test('a unit plans from the median of its last five passing samples', () => {
  let current = store();
  for (const seconds of [10, 11, 12, 13, 14, 15, 16]) {
    current = times.mergeMeasurements(current, { units: { 'python:tests/py/test_a.py': { seconds, passed: true } } });
  }
  assert.deepEqual(current.units['python:tests/py/test_a.py'], [12, 13, 14, 15, 16]);
  assert.equal(times.unitSeconds(current, 'python:tests/py/test_a.py').seconds, 14);
});

test('one slow runner does not move the planned time', () => {
  const current = store({ 'performance:cold-start': [200, 198, 205, 202, 900] });
  assert.equal(times.unitSeconds(current, 'performance:cold-start').seconds, 201);
});

test('a test that grew moves its planned time once its samples show it', () => {
  let current = store({ 'performance:selected-artist': [85, 86, 84, 85, 85] });
  for (let run = 0; run < 3; run += 1) {
    current = times.mergeMeasurements(current, { units: { 'performance:selected-artist': { seconds: 160, passed: true } } });
  }
  assert.equal(times.unitSeconds(current, 'performance:selected-artist').seconds, 160);
});

test('only passed units give samples', () => {
  const current = times.mergeMeasurements(store({ 'functional:a': [20] }), {
    units: {
      'functional:a': { seconds: 400, passed: false },
      'functional:b': { seconds: 30, passed: false },
    },
  });
  assert.deepEqual(current.units, { 'functional:a': [20] });
});

test('a partial selection keeps the times of the units it did not run', () => {
  const before = store({ 'functional:a': [20, 21], 'functional:b': [30] }, { 'functional:job': [100] });
  const after = times.mergeMeasurements(before, { units: { 'functional:a': { seconds: 22, passed: true } } });
  assert.deepEqual(after.units['functional:b'], [30]);
  assert.deepEqual(after.setups['functional:job'], [100]);
  assert.deepEqual(after.units['functional:a'], [20, 21, 22]);
});

test('a new test is estimated from its own file, else its suite, and says so', () => {
  const current = store({
    'functional:spec-a.js|case 1': [10],
    'functional:spec-a.js|case 2': [14],
    'functional:spec-b.js|case 1': [40],
  });
  assert.deepEqual(
    times.unitSeconds(current, 'functional:spec-a.js|case 3', { siblings: ['functional:spec-a.js|case 1', 'functional:spec-a.js|case 2'] }),
    { seconds: 12, source: 'sibling estimate' },
  );
  assert.deepEqual(
    times.unitSeconds(current, 'functional:spec-c.js|case 1', { siblings: [], suite: Object.keys(current.units) }),
    { seconds: 14, source: 'suite estimate' },
  );
});

test('the plan is stored next to the times and kept until a run brings a new one', () => {
  const plan = { jobs: [{ id: 'performance:synthetic-production-library-1', units: ['performance:selected-artist'] }] };
  const saved = times.mergeMeasurements(store(), { units: {} }, { plan });
  assert.deepEqual(times.mergeMeasurements(saved, { units: {} }).plan, plan);
});

test('a missing or unreadable store falls back to the checked-in times and says why', () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'ci-times-'));
  const fallback = path.join(directory, 'fallback.json');
  fs.writeFileSync(fallback, JSON.stringify(store({ 'python:tests/py/test_a.py': [3] })));
  assert.deepEqual(
    { source: times.readStore(path.join(directory, 'absent.json'), fallback).source, reason: times.readStore(path.join(directory, 'absent.json'), fallback).reason },
    { source: 'fallback', reason: 'no store restored' },
  );
  const broken = path.join(directory, 'broken.json');
  fs.writeFileSync(broken, '{"schemaVersion": 99}');
  assert.match(times.readStore(broken, fallback).reason, /^unreadable store: /);
  const good = path.join(directory, 'good.json');
  fs.writeFileSync(good, JSON.stringify(store({ 'python:tests/py/test_b.py': [4] })));
  assert.equal(times.readStore(good, fallback).source, 'store');
});

test('the checked-in fallback is a valid store', () => {
  times.validateStore(JSON.parse(fs.readFileSync(times.FALLBACK_PATH, 'utf8')));
});
