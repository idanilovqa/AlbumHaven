const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const root = path.resolve(__dirname, '..', '..');
const throughput = require(path.join(root, 'scripts', 'ci', 'measure-ci-throughput.cjs'));
const fixture = JSON.parse(fs.readFileSync(path.join(root, 'tests', 'fixtures', 'ci-throughput', 'sweep.json'), 'utf8'));

const WINDOW = ['--since', '2026-01-01T00:00:00Z', '--until', '2026-01-01T01:00:00Z'];
const NOW = Date.parse('2026-02-01T00:00:00Z');

function options(extra = []) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'ci-throughput-test-'));
  return throughput.parseArgs([...WINDOW, '--checkpoint', path.join(directory, 'checkpoint.json'), ...extra]);
}

// Serves the fixture as the GitHub API would and records every path asked for.
function fakeApi({ failOn = () => null } = {}) {
  const calls = [];
  const request = async (apiPath) => {
    calls.push(apiPath);
    const failure = failOn(apiPath, calls.length);
    if (failure) throw failure;
    const jobs = /actions\/runs\/(\d+)\/jobs/u.exec(apiPath);
    if (jobs) return { total_count: fixture.jobs[jobs[1]].length, jobs: fixture.jobs[jobs[1]] };
    const run = /actions\/runs\/(\d+)$/u.exec(apiPath);
    if (run) return fixture.runs.find((item) => String(item.id) === run[1]);
    return { total_count: fixture.runs.length, workflow_runs: fixture.runs };
  };
  return { calls, request };
}

const httpError = (status, message = `HTTP ${status}`) => Object.assign(new Error(message), { status });
const rateLimit = (remaining) => async () => ({ limit: 5000, remaining, reset: 1767225600 });
const noWait = async () => {};
const minutes = (hours) => Math.round(hours * 60 * 1e6) / 1e6;

// Job 1006 was cancelled while queued: it has timestamps ten minutes apart but
// no runner, so it must not count as runner time or as a busy slot. Job 1009 is
// run 103's second attempt listing job 1007 again (same name and times, the
// re-run's created_at): it is dropped so its runner time counts once.
test('summarize reproduces demand, conclusions, timings, saturation and full-run cost', async () => {
  const opts = options(['--saturation-threshold', '3', '--full-min-windows', '2']);
  const api = fakeApi();
  const state = await throughput.sweep({ options: opts, request: api.request, rateLimit: rateLimit(5000), wait: noWait });
  const report = throughput.summarize(state, opts, NOW);

  const { runnerHours, runnerHoursPerDay, ...counts } = report.totals;
  assert.deepEqual(counts, { runs: 4, nonSkippedRuns: 3, incompleteRuns: 0, jobRecords: 8, carriedOverCopies: 1, jobsRan: 5 });
  assert.deepEqual([minutes(runnerHours), minutes(runnerHoursPerDay / 24)], [98, 98]);
  assert.deepEqual(report.runsByWorkflow.find((row) => row.workflow === 'PR Gates'),
    { workflow: 'PR Gates', runs: 2, skipped: 0, success: 1, failure: 0, cancelled: 1, incomplete: 0, reruns: 0 });
  assert.equal(report.runsByWorkflow.find((row) => row.workflow === 'Heavy Regression Gates').reruns, 1);

  const demand = Object.fromEntries(report.demand.map((row) => [`${row.workflow}|${row.label}`, [row.jobs, minutes(row.runnerHours)]]));
  assert.deepEqual(demand, {
    'PR Gates|windows-2025': [3, 58],
    'PR Gates|ubuntu-latest': [1, 10],
    'Heavy Regression Gates|windows-2025': [1, 30],
  });
  const cancelled = report.byConclusion.find((row) => row.workflow === 'PR Gates' && row.conclusion === 'cancelled');
  assert.deepEqual([cancelled.os, cancelled.jobs, minutes(cancelled.runnerHours)], ['windows', 1, 8]);

  const python = report.timings.find((row) => row.job === 'Python shard (1)');
  assert.deepEqual([python.jobs, python.medianQueueMinutes, python.medianRunMinutes], [2, 3.5, 19]);
  const focused = report.timings.find((row) => row.job === 'Gate: focused');
  assert.deepEqual([focused.jobs, focused.medianQueueMinutes, focused.medianRunMinutes], [1, 0, 30]);

  // Busy jobs per minute: >= 3 at minutes 10 and 12-29; idle at 0 and 50-59.
  assert.equal(report.saturation.minutes, 60);
  assert.equal(report.saturation.saturatedShare, 19 / 60);
  assert.equal(report.saturation.idleShare, 11 / 60);
  assert.equal(report.saturation.peak, 3);
  assert.deepEqual(report.saturation.queuedHoursByDay.map((row) => [row.day, row.os, minutes(row.queuedHours)]),
    [['2026-01-01', 'ubuntu', 1], ['2026-01-01', 'windows', 17]]);

  assert.deepEqual(report.fullRun, {
    workflow: 'PR Gates', minWindowsJobs: 2, runs: 1,
    medianJobs: 3, medianWindowsJobs: 2, medianWindowsMinutes: 50, medianUbuntuMinutes: 10,
    medianWallMinutes: 35, minWallMinutes: 35, maxWallMinutes: 35, medianMaxWindowsQueueMinutes: 10,
  });

  const text = throughput.formatReport(report);
  assert.match(text, /\| PR Gates +\| windows-2025 +\| 3 /u);
  assert.match(text, /at or above 3 busy jobs 31\.7%, idle 18\.3%, peak 3/u);
  assert.match(text, /1 runs: median 3 jobs \(2 Windows\), 50 Windows runner-min plus 10 Ubuntu, 35 min median wall clock/u);
});

test('an interrupted sweep resumes from its checkpoint without repeating calls', async () => {
  const opts = options();
  const broken = fakeApi({ failOn: (apiPath) => (apiPath.includes('/runs/103/jobs') ? httpError(404) : null) });
  await assert.rejects(throughput.sweep({ options: opts, request: broken.request, rateLimit: rateLimit(5000), wait: noWait }), /HTTP 404/u);
  const saved = JSON.parse(fs.readFileSync(opts.checkpoint, 'utf8'));
  assert.deepEqual(Object.keys(saved.jobs).sort(), ['101', '102']);

  const resumed = fakeApi();
  const state = await throughput.sweep({ options: opts, request: resumed.request, rateLimit: rateLimit(5000), wait: noWait });
  assert.deepEqual(resumed.calls.map((call) => /runs\/(\d+)\/jobs/u.exec(call)?.[1]), ['103', '104']);
  assert.equal(throughput.summarize(state, opts, NOW).totals.jobsRan, 5);
});

test('a run still running is refreshed, left out until it completes, and fetched on a later sweep', async () => {
  const opts = options();
  const running = { ...fixture.runs[0], status: 'in_progress', conclusion: null };
  let finished = false;
  const api = fakeApi();
  const serve = api.request;
  api.request = async (apiPath) => {
    if (finished) return serve(apiPath);
    api.calls.push(apiPath);
    if (apiPath.includes('created=')) return { total_count: 4, workflow_runs: [running, ...fixture.runs.slice(1)] };
    if (apiPath.endsWith('/runs/101')) return running;
    return serve(apiPath);
  };
  const partial = await throughput.sweep({ options: opts, request: api.request, rateLimit: rateLimit(5000), wait: noWait });
  assert.equal(partial.jobs[101], undefined);
  assert.equal(throughput.summarize(partial, opts, NOW).totals.incompleteRuns, 1);

  finished = true;
  api.calls.length = 0;
  const state = await throughput.sweep({ options: opts, request: api.request, rateLimit: rateLimit(5000), wait: noWait });
  assert.deepEqual(api.calls, ['repos/idanilovqa/AlbumHaven/actions/runs/101',
    'repos/idanilovqa/AlbumHaven/actions/runs/101/jobs?filter=all&per_page=100&page=1']);
  assert.equal(state.runs[101].conclusion, 'success');
  assert.equal(throughput.summarize(state, opts, NOW).totals.jobsRan, 5);
});

test('transient failures are retried with backoff; rate limits stop at once', async () => {
  const delays = [];
  const wait = async (ms) => { delays.push(ms); };
  const flaky = fakeApi({ failOn: (apiPath, count) => (count === 2 ? httpError(502) : null) });
  const client = throughput.budgetedClient({ request: flaky.request, allowedCalls: 10, wait });
  await client.get('repos/o/r/actions/runs/101/jobs');
  await client.get('repos/o/r/actions/runs/102/jobs');
  assert.deepEqual(delays, [2000]);
  assert.equal(client.calls, 3);

  const limited = fakeApi({ failOn: () => httpError(403, 'API rate limit exceeded (HTTP 403)') });
  const stopped = throughput.budgetedClient({ request: limited.request, allowedCalls: 10, wait });
  await assert.rejects(stopped.get('rate'), (error) => error instanceof throughput.StopError && /rate limit/u.test(error.message));
  assert.equal(limited.calls.length, 1);
});

test('the sweep stops before exceeding its share of the remaining budget', async () => {
  const opts = options(['--budget-share', '0.5']);
  const api = fakeApi();
  // 8 remaining x 0.5 = 4 calls; one listing call plus four job calls do not fit.
  await assert.rejects(throughput.sweep({ options: opts, request: api.request, rateLimit: rateLimit(8), wait: noWait }),
    (error) => error instanceof throughput.StopError && /needs about 5 calls but only 4 fit/u.test(error.message));
  assert.equal(api.calls.length, 1);

  const client = throughput.budgetedClient({ request: api.request, allowedCalls: 1 });
  await client.get('a');
  await assert.rejects(client.get('b'), /stopped at the call budget \(1 calls\)/u);
});

test('listing splits a span whose results exceed the API cap', async () => {
  const opts = throughput.parseArgs(['--since', '2026-01-01T00:00:00Z', '--until', '2026-01-01T04:00:00Z',
    '--checkpoint', path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'ci-throughput-test-')), 'c.json')]);
  const api = fakeApi();
  const request = api.request;
  api.request = async (apiPath) => {
    if (!apiPath.includes('created=')) return request(apiPath);
    api.calls.push(apiPath);
    const [from, to] = decodeURIComponent(/created=([^&]+)/u.exec(apiPath)[1]).split('..').map(Date.parse);
    const runs = fixture.runs.filter((run) => Date.parse(run.created_at) >= from && Date.parse(run.created_at) <= to);
    return { total_count: to - from > 2 * 3600 * 1000 ? 1500 : runs.length, workflow_runs: runs };
  };
  const state = await throughput.sweep({ options: opts, request: api.request, rateLimit: rateLimit(5000), wait: noWait });
  const spans = api.calls.filter((call) => call.includes('created=')).map((call) => decodeURIComponent(/created=([^&]+)/u.exec(call)[1]));
  assert.deepEqual(spans, [
    '2026-01-01T00:00:00.000Z..2026-01-01T03:59:59.999Z',
    '2026-01-01T00:00:00.000Z..2026-01-01T01:59:59.999Z',
    '2026-01-01T02:00:00.000Z..2026-01-01T03:59:59.999Z',
  ]);
  assert.equal(Object.keys(state.runs).length, 4);
});

test('checkpoints stay outside the repository and DATA_DIR; arguments are validated', () => {
  const base = { repo: 'o/r', sinceMs: 0, untilMs: 1000 };
  assert.ok(throughput.resolveCheckpointPath(base, {}).startsWith(os.tmpdir()));
  assert.throws(() => throughput.resolveCheckpointPath({ ...base, checkpoint: path.join(root, 'c.json') }, {}), /inside the repository/u);
  const dataDir = path.join(os.tmpdir(), 'album-haven-data');
  assert.throws(() => throughput.resolveCheckpointPath({ ...base, checkpoint: path.join(dataDir, 'c.json') }, { DATA_DIR: dataDir }), /inside DATA_DIR/u);

  assert.throws(() => throughput.parseArgs(['--since', 'yesterday']), /ISO times/u);
  assert.throws(() => throughput.parseArgs([...WINDOW, '--budget-share', '2']), /budget-share/u);
  assert.throws(() => throughput.parseArgs([...WINDOW, '--bogus']), /unknown argument/u);
  const other = options();
  fs.writeFileSync(other.checkpoint, JSON.stringify({ repo: 'someone/else', since: other.sinceMs, until: other.untilMs }));
  assert.throws(() => throughput.loadCheckpoint(other.checkpoint, other), /another repository or window/u);
  fs.writeFileSync(other.checkpoint, JSON.stringify({ version: 1, repo: other.repo, since: other.sinceMs, until: other.untilMs }));
  assert.throws(() => throughput.loadCheckpoint(other.checkpoint, other), /another version of this script/u);
});
