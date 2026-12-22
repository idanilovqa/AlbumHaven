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

test('a run\'s job reports merge as units and setups, failed units giving no sample', () => {
  const store = times.emptyStore();
  const merged = times.mergeReports(store, [
    { job: 'performance:scan-library', units: [{ unit: 'performance:scan-cold', seconds: 70, passed: true }, { unit: 'performance:scan-page', seconds: 900, passed: false }],
      setups: { 'performance:scan-library:prepare:built': 50, 'performance:scan-library:restore': [12, 14] } },
  ], { savedBy: { runId: '7' } });
  assert.deepEqual(merged.units, { 'performance:scan-cold': [70] });
  assert.deepEqual(merged.setups, { 'performance:scan-library:prepare:built': [50], 'performance:scan-library:restore': [12, 14] });
  assert.deepEqual(merged.savedBy, { runId: '7' });
});

test('after a completely reused main run the store holds the new test\'s real time', () => {
  // The pull request run measured series-tree-navigation for the first time; main reused every job, so its
  // times come only from that run's reports.
  const before = times.readStore(null).store;
  assert.equal(times.sampleCount(before, 'performance:series-tree-navigation'), 0);
  const prReports = [{ job: 'performance:synthetic-production-library-2', units: [{ unit: 'performance:series-tree-navigation', seconds: 133, passed: true }] }];
  const after = times.mergeReports(before, prReports, { savedBy: { runId: 'main', timesFrom: 'pull request run 9' } });
  assert.deepEqual(after.units['performance:series-tree-navigation'], [133]);
  assert.deepEqual(times.unitSeconds(after, 'performance:series-tree-navigation'), { seconds: 133, source: 'measured' });
});

test('a report merges once: a rerun of failed jobs restores this run\'s own save and adds only the new attempt', () => {
  const report = (attempt, seconds) => ({ run: '42', attempt: String(attempt), job: 'performance:scan-library',
    units: [{ unit: 'performance:scan-cold', seconds, passed: true }] });
  const first = times.mergeReports(times.emptyStore(), [report(1, 70)]);
  const again = times.mergeReports(first, [report(1, 70), report(2, 72)]);
  assert.deepEqual(again.units['performance:scan-cold'], [70, 72]);
  assert.deepEqual(again.merged, ['42:performance:scan-library:1', '42:performance:scan-library:2']);
});

test('the list of merged reports stays bounded', () => {
  let store = times.emptyStore();
  for (let run = 0; run < times.MERGED_KEPT + 20; run += 1) {
    store = times.mergeReports(store, [{ run: String(run), attempt: '1', job: 'performance:p', units: [] }]);
  }
  assert.equal(store.merged.length, times.MERGED_KEPT);
  assert.equal(store.merged.at(-1), `${times.MERGED_KEPT + 19}:performance:p:1`);
});

test('the merge command takes this run\'s reports and, on main, the reused jobs\' reports from the pull request run', () => {
  const fs = require('node:fs');
  const os = require('node:os');
  const path = require('node:path');
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'ci-times-merge-'));
  try {
    const write = (file, value) => {
      fs.mkdirSync(path.dirname(file), { recursive: true });
      fs.writeFileSync(file, JSON.stringify(value));
    };
    const report = (run, shard, unit, seconds) => ({ run, attempt: '1', job: `performance:${shard}`, units: [{ unit, seconds, passed: true }] });
    write(path.join(directory, 'ours', 'ci-times-performance-scan-library-1', 'ci-times-report.json'), report('2', 'scan-library', 'performance:scan-cold', 71));
    write(path.join(directory, 'theirs', 'ci-times-performance-scan-library-1', 'ci-times-report.json'), report('1', 'scan-library', 'performance:scan-cold', 69));
    write(path.join(directory, 'theirs', 'ci-times-performance-playback-media-1', 'ci-times-report.json'), report('1', 'playback-media', 'performance:playback-start', 120));
    write(path.join(directory, 'plan.json'), { schemaVersion: 1, jobs: [] });
    const out = path.join(directory, 'store.json');
    times.main(['merge', '--store', path.join(directory, 'none.json'), '--out', out, '--run', '2',
      '--reports', path.join(directory, 'ours'), '--reused-reports', path.join(directory, 'theirs'),
      '--reused-jobs', JSON.stringify(['performance:playback-media']), '--plan', path.join(directory, 'plan.json')]);
    const store = JSON.parse(fs.readFileSync(out, 'utf8'));
    // scan-library ran again on main: only main's own sample; playback-media was reused: the pull request run's.
    assert.deepEqual(store.units['performance:scan-cold'].slice(-1), [71]);
    assert.equal(store.units['performance:scan-cold'].includes(69), false);
    assert.deepEqual(store.units['performance:playback-start'].slice(-1), [120]);
    assert.deepEqual(store.plan, { schemaVersion: 1, jobs: [] });
    assert.deepEqual(store.savedBy, { run: '2', reusedJobs: ['performance:playback-media'] });
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
});

test('a report written with a byte order mark is read', () => {
  const fs = require('node:fs');
  const os = require('node:os');
  const path = require('node:path');
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'ci-times-bom-'));
  try {
    fs.writeFileSync(path.join(directory, 'report.json'), `\uFEFF${JSON.stringify({ run: '1', attempt: '1', job: 'performance:p', units: [] })}`);
    assert.deepEqual(times.readReports(directory).map((report) => report.job), ['performance:p']);
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
});

test('the merge summary sets each job\'s predicted seconds against what it took', () => {
  const plan = { schemaVersion: 1, jobs: [
    { id: 'performance:scan-library', shard: 'scan-library', units: ['performance:scan-cold'], predicted: { prepared: 600, raw: 600, built: 600 } },
    { id: 'performance:synthetic-production-library-1', shard: 'synthetic-production-library-1', units: ['performance:artist-family'],
      predicted: { prepared: 540, raw: 660, built: 900 } },
  ] };
  const reports = [
    { run: '9', attempt: '1', job: 'performance:scan-library', imageCase: 'built', seconds: 660, units: [] },
    { run: '9', attempt: '1', job: 'performance:synthetic-production-library-1', imageCase: 'raw', seconds: 630, units: [] },
  ];
  const summary = times.formatDrift(plan, reports);
  assert.match(summary, /\| performance:scan-library \| built \| 600 \| 660 \| \+60 \(\+10%\) \|  \|/);
  assert.match(summary, /\| performance:synthetic-production-library-1 \| raw \| 660 \| 630 \| -30 \(-5%\) \|  \|/);
});

test('the drift table marks a job over 18 min and one more than 20% off, each job from one attempt only', () => {
  const plan = { schemaVersion: 1, jobs: [
    { id: 'performance:a', predicted: { prepared: 600, raw: 700, built: 900 } },
    { id: 'performance:b', predicted: { prepared: 1000, raw: 1000, built: 1000 } },
  ] };
  const summary = times.formatDrift(plan, [
    { job: 'performance:a', attempt: '1', imageCase: 'prepared', seconds: 300 },
    // A rerun of a failed job: only its latest attempt is set against the plan, never a sum of both.
    { job: 'performance:a', attempt: '2', imageCase: 'prepared', seconds: 780 },
    { job: 'performance:b', attempt: '1', imageCase: 'built', seconds: 1100 },
  ]);
  assert.match(summary, /\| performance:a \(attempt 2\) \| prepared \| 600 \| 780 \| \+180 \(\+30%\) \| more than 20% off \|/);
  assert.match(summary, /\| performance:b \| built \| 1000 \| 1100 \| \+100 \(\+10%\) \| over 18 min \|/);
});

test('a partial (focused) report gives no samples but is recorded as merged', () => {
  const report = { run: '3', attempt: '1', job: 'components:1', partial: true, units: [{ unit: 'components:a', seconds: 4, passed: true }], setups: { 'components:job': 9 } };
  const merged = times.mergeReports(times.emptyStore(), [report]);
  assert.equal(merged.units['components:a'], undefined);
  assert.equal(merged.setups['components:job'], undefined);
  assert.deepEqual(merged.merged, ['3:components:1:1']);
});
