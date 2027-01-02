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

// Run 51474791425's download from the reused run saw 100 of 182 artifacts: a reused job whose report did not arrive is
// named, so its missing sample is not read as a job that took no time.
test('a reused job whose time report did not arrive is named in the summary and as a warning', () => {
  const fs = require('node:fs');
  const os = require('node:os');
  const path = require('node:path');
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'ci-times-missing-'));
  try {
    const folder = path.join(directory, 'theirs', 'ci-times-performance-playback-media-1');
    fs.mkdirSync(folder, { recursive: true });
    fs.writeFileSync(path.join(folder, 'ci-times-report.json'),
      JSON.stringify({ run: '1', attempt: '1', job: 'performance:playback-media', units: [{ unit: 'performance:playback-start', seconds: 120, passed: true }] }));
    fs.writeFileSync(path.join(directory, 'plan.json'), JSON.stringify({ schemaVersion: 1, jobs: [] }));
    const summary = path.join(directory, 'summary.md');
    const warnings = [];
    times.main(['merge', '--store', path.join(directory, 'none.json'), '--out', path.join(directory, 'store.json'), '--run', '2',
      '--reports', path.join(directory, 'ours'), '--reused-reports', path.join(directory, 'theirs'), '--reused-run', '1',
      '--reused-jobs', JSON.stringify(['performance:playback-media', 'functional:job-7', 'python:3']),
      '--run-plan', path.join(directory, 'plan.json'), '--summary', summary], { warn: (text) => warnings.push(text) });
    const why = "Reused jobs with no time report from run 1: functional:job-7 and python:3. Their samples are missing from the store, not zero";
    assert.match(fs.readFileSync(summary, 'utf8'), new RegExp(`^${why.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`, 'm'));
    assert.deepEqual(warnings, [`::warning::${why}\n`]);
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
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

test('a job list the GitHub API did not answer leaves the run against the model out and says so; the merge still succeeds', () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'ci-times-run-jobs-'));
  try {
    fs.writeFileSync(path.join(directory, 'plan.json'), JSON.stringify({ schemaVersion: 1, jobs: [] }));
    // What `gh api --paginate` left behind when GitHub answered 502 (run 51432945934, CI Times).
    fs.writeFileSync(path.join(directory, 'run-jobs.jsonl'), '{\n');
    const out = path.join(directory, 'store.json');
    const summary = path.join(directory, 'summary.md');
    const warnings = [];
    const status = times.main(['merge', '--store', path.join(directory, 'none.json'), '--out', out, '--run', '2',
      '--reports', path.join(directory, 'none'), '--run-plan', path.join(directory, 'plan.json'), '--summary', summary,
      '--run-jobs', path.join(directory, 'run-jobs.jsonl')], { warn: (text) => warnings.push(text) });
    assert.equal(status, 0);
    assert.ok(fs.existsSync(out));
    const written = fs.readFileSync(summary, 'utf8');
    assert.match(written, /The run against the model is left out: the run's job list from the GitHub API could not be read \(SyntaxError: /);
    assert.deepEqual(warnings.map((text) => text.replace(/\(SyntaxError: .*?\)\. /, '(SyntaxError). ')),
      ["::warning::The run against the model is left out: the run's job list from the GitHub API could not be read (SyntaxError). "
        + 'Run 2\'s call GET actions/runs/2/attempts/<attempt>/jobs (step "List the run\'s jobs") got no readable answer, so the table is missing, not empty\n']);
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
  assert.match(summary, /\| performance:scan-library \| built \| not named \| 600 \| 600 \| 660 \| \+60 \(\+10%\) \|  \|/);
  assert.match(summary, /\| performance:synthetic-production-library-1 \| raw \| not named \| 660 \| 660 \| 630 \| -30 \(-5%\) \|  \|/);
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
  assert.match(summary, /\| performance:a \(attempt 2\) \| prepared \| not named \| 600 \| 600 \| 780 \| \+180 \(\+30%\) \| more than 20% off \|/);
  assert.match(summary, /\| performance:b \| built \| not named \| 1000 \| 1000 \| 1100 \| \+100 \(\+10%\) \| over 18 min \|/);
});

test('a partial (focused) report gives no samples but is recorded as merged', () => {
  const report = { run: '3', attempt: '1', job: 'components:1', partial: true, units: [{ unit: 'components:a', seconds: 4, passed: true }], setups: { 'components:job': 9 } };
  const merged = times.mergeReports(times.emptyStore(), [report]);
  assert.equal(merged.units['components:a'], undefined);
  assert.equal(merged.setups['components:job'], undefined);
  assert.deepEqual(merged.merged, ['3:components:1:1']);
});

const EPYC_7763 = 'AMD EPYC 7763 64-Core Processor';
const EPYC_9V45 = 'AMD EPYC 9V45 96-Core Processor';

test('the store keeps each sample as measured with its CPU model, and plans from it on the reference machine', () => {
  assert.equal(times.cpuFactor(EPYC_9V45), 0.748);
  assert.equal(times.cpuFactor('Some Future CPU'), 1);
  const merged = times.mergeReports(times.emptyStore(), [
    { run: '1', attempt: '1', job: 'functional:functional-job-1', cpu: EPYC_9V45,
      units: [{ unit: 'functional:a', seconds: 74.8, passed: true }], setups: { 'functional:job': 187 } },
    { run: '1', attempt: '1', job: 'functional:functional-job-2', cpu: EPYC_7763,
      units: [{ unit: 'functional:a', seconds: 101, passed: true }], setups: { 'functional:job': 240 } },
  ]);
  assert.deepEqual(merged.raw.units['functional:a'], [[74.8, EPYC_9V45], [101, EPYC_7763]]);
  assert.deepEqual(merged.units['functional:a'], [100, 101]);
  assert.deepEqual(merged.raw.setups['functional:job'], [[187, EPYC_9V45], [240, EPYC_7763]]);
  assert.deepEqual(merged.setups['functional:job'], [250, 240]);
});

test('a corrected factor applies to every stored sample on the next read', () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'ci-times-factor-'));
  try {
    const file = path.join(directory, 'store.json');
    // Written with an older factor for the 9V45: units holds 98, but raw keeps what was measured.
    fs.writeFileSync(file, JSON.stringify({ ...times.emptyStore(), units: { 'functional:a': [98] },
      raw: { units: { 'functional:a': [[74.8, EPYC_9V45]] }, setups: {} } }));
    assert.deepEqual(times.readStore(file).store.units['functional:a'], [100]);
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
});

test('samples without a model are never mixed with converted ones, and a key drops them once it has one', () => {
  // A store from before reports named their machine: its samples have no model.
  const before = store({ 'functional:a': [90, 95], 'functional:b': [40] });
  assert.equal(times.unmodelledCount(before, 'functional:'), 2);
  const after = times.mergeReports(before, [{ run: '2', attempt: '1', job: 'functional:functional-job-1', cpu: EPYC_9V45,
    units: [{ unit: 'functional:a', seconds: 74.8, passed: true }] }]);
  assert.deepEqual(after.units['functional:a'], [100]);
  assert.deepEqual(after.units['functional:b'], [40]);
  assert.equal(times.unmodelledCount(after, 'functional:'), 1);
});

test('the summary shows each model\'s factor measured in the run beside the table, and names an unknown model', () => {
  const units = (count, scale) => Array.from({ length: count }, (_, index) => ({ unit: `functional:u${index}`, seconds: 100 * scale, passed: true }));
  const stored = store(Object.fromEntries(Array.from({ length: 25 }, (_, index) => [`functional:u${index}`, [100]])));
  const summary = times.formatCpuFactors(stored, [
    // A whole run 10% slower than the store: the reference's own level takes that out.
    { job: 'functional:functional-job-1', cpu: EPYC_7763, units: units(25, 1.1) },
    { job: 'functional:functional-job-2', cpu: EPYC_9V45, units: units(25, 1.1 * 0.8) },
    { job: 'functional:functional-job-3', cpu: 'Some Future CPU', units: units(3, 1) },
    { job: 'components:1', units: units(1, 1) },
  ]);
  assert.match(summary, /\| AMD EPYC 7763 64-Core Processor \| 1 \| 411 \| 25 \| 1\.000 \|/);
  assert.match(summary, /\| AMD EPYC 9V45 96-Core Processor \| 0\.748 \| 155 \| 25 \| 0\.800 \|/);
  assert.match(summary, /\| Some Future CPU \| not in the table: counts as 1 \|  \| 3 \| too few units/);
  assert.match(summary, /Reports without a CPU model \(their samples are kept apart, unconverted\): components:1\./);
});

test('the drift table sets a job against its prediction on its own machine', () => {
  const plan = { schemaVersion: 1, jobs: [{ id: 'functional:functional-job-1', predicted: { usual: 800 } }] };
  const summary = times.formatDrift(plan, [{ job: 'functional:functional-job-1', attempt: '1', imageCase: 'usual', seconds: 640, cpu: EPYC_9V45 }]);
  assert.match(summary, /\| functional:functional-job-1 \| usual \| AMD EPYC 9V45 96-Core Processor \| 800 \| 598 \| 640 \| \+42 \(\+7%\) \|  \|/);
});

// The jobs outside the plan (tests/ci/ci-run-model.json unplannedJobs) are placed in their waves by how long they
// really ran. The store keeps that from each run's job list, so no one types the minutes in.
const jobLine = (name, minutes, conclusion = 'success') => ({
  name, conclusion, created_at: '2026-12-24T05:00:00Z',
  started_at: conclusion === 'skipped' ? null : '2026-12-24T05:01:00Z',
  completed_at: conclusion === 'skipped' ? null : new Date(Date.parse('2026-12-24T05:01:00Z') + minutes * 60000).toISOString(),
});

test('the store keeps each unplanned job\'s minutes from the run\'s job list: passing runs only, one sample a run, the last five', () => {
  const names = ['Python Tests: 1/14', 'JavaScript Tests (Portable)', 'CI Ownership Check'];
  let current = times.mergeJobMinutes(times.emptyStore(), [{ run: '10', jobs: [
    jobLine('Python Tests: 1/14', 15.2),
    jobLine('JavaScript Tests (Portable)', 6.5, 'failure'),
    jobLine('CI Ownership Check', 0, 'skipped'),
    jobLine('E2E Functional (functional-job-1)', 16),
  ] }], names);
  assert.deepEqual(times.jobMinutes(current), { 'Python Tests: 1/14': [15.2] });
  // The same run again (a re-run of its failed jobs): its sample is replaced, and the job that now passed arrives.
  current = times.mergeJobMinutes(current, [{ run: '10', jobs: [jobLine('Python Tests: 1/14', 15.2), jobLine('JavaScript Tests (Portable)', 6.4)] }], names);
  assert.deepEqual(times.jobMinutes(current), { 'Python Tests: 1/14': [15.2], 'JavaScript Tests (Portable)': [6.4] });
  for (const [run, minutes] of [['11', 13.6], ['12', 18.52], ['13', 14], ['14', 14.1], ['15', 14.2]]) {
    current = times.mergeJobMinutes(current, [{ run, jobs: [jobLine('Python Tests: 1/14', minutes)] }], names);
  }
  assert.deepEqual(times.jobMinutes(current)['Python Tests: 1/14'], [13.6, 18.52, 14, 14.1, 14.2]);
  // The unit and setup samples and the merged list are untouched, and the store still validates and merges.
  const merged = times.mergeMeasurements(current, { units: { 'performance:p': { seconds: 10, passed: true } } });
  assert.deepEqual(times.jobMinutes(merged), times.jobMinutes(current));
  assert.doesNotThrow(() => times.validateStore(JSON.parse(JSON.stringify(merged))));
  assert.throws(() => times.validateStore({ ...merged, jobMinutes: { 'Python Tests: 1/14': [[-1, '10']] } }), /jobMinutes/);
});

test('a job main reused takes its minutes from the reused run\'s list; one that ran again takes main\'s own', () => {
  const names = ['Python Tests: 1/14', 'Python Tests: 2/14'];
  const current = times.mergeJobMinutes(times.emptyStore(), [
    { run: '20', jobs: [jobLine('Python Tests: 1/14', 0, 'skipped'), jobLine('Python Tests: 2/14', 9.1)] },
    { run: '19', jobs: [jobLine('Python Tests: 1/14', 15.5), jobLine('Python Tests: 2/14', 9.9)] },
  ], names);
  assert.deepEqual(current.jobMinutes, { 'Python Tests: 1/14': [[15.5, '19']], 'Python Tests: 2/14': [[9.1, '20']] });
});

test('the merge stores the job minutes from --run-jobs and --reused-run-jobs, with or without a summary', () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'ci-times-job-minutes-'));
  try {
    const write = (name, lines) => {
      fs.writeFileSync(path.join(directory, name), lines.map((line) => JSON.stringify(line)).join('\n'));
      return path.join(directory, name);
    };
    const out = path.join(directory, 'store.json');
    assert.equal(times.main(['merge', '--store', path.join(directory, 'none.json'), '--out', out, '--run', '20',
      '--reports', path.join(directory, 'none'), '--claimed-run', '19',
      '--run-jobs', write('run.jsonl', [jobLine('Python Tests: 1/14', 0, 'skipped'), jobLine('Python Tests: 2/14', 9.1)]),
      '--reused-run-jobs', write('reused.jsonl', [jobLine('Python Tests: 1/14', 15.5)])]), 0);
    assert.deepEqual(JSON.parse(fs.readFileSync(out, 'utf8')).jobMinutes,
      { 'Python Tests: 1/14': [[15.5, '19']], 'Python Tests: 2/14': [[9.1, '20']] });
    // An unreadable list costs only its samples: the store is written and keeps what it had.
    fs.writeFileSync(path.join(directory, 'run.jsonl'), '{\n');
    assert.equal(times.main(['merge', '--store', out, '--out', out, '--run', '21', '--reports', path.join(directory, 'none'),
      '--run-jobs', path.join(directory, 'run.jsonl')], { warn: () => {} }), 0);
    assert.deepEqual(JSON.parse(fs.readFileSync(out, 'utf8')).jobMinutes,
      { 'Python Tests: 1/14': [[15.5, '19']], 'Python Tests: 2/14': [[9.1, '20']] });
    // The reused run's list too, and the run says which list it could not read.
    const warnings = [];
    assert.equal(times.main(['merge', '--store', out, '--out', out, '--run', '22', '--reports', path.join(directory, 'none'),
      '--claimed-run', '19', '--reused-run-jobs', path.join(directory, 'run.jsonl')], { warn: (text) => warnings.push(text) }), 0);
    assert.deepEqual(warnings.map((text) => text.replace(/\(SyntaxError: .*?\)\. /, '(SyntaxError). ')),
      ["::warning::The reused jobs' minutes are left out: run 19's job list from the GitHub API could not be read (SyntaxError). "
        + 'The store keeps the samples it had\n']);
    assert.deepEqual(JSON.parse(fs.readFileSync(out, 'utf8')).jobMinutes,
      { 'Python Tests: 1/14': [[15.5, '19']], 'Python Tests: 2/14': [[9.1, '20']] });
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
});
