const assert = require('node:assert/strict');
const test = require('node:test');

const { collectProof, splitCases, timeLimit } = require('../../scripts/ci/proven-cases.cjs');
const { zip } = require('./helpers/zip-archive.js');

const REPOSITORY = 'owner/app';
const SHA = 'a'.repeat(40);
const MERGE = 'b'.repeat(40);
const TREE = 'c'.repeat(40);
const RUN = 100;
const SPEC = 'tests/e2e/specs/search.spec.js';
const SOURCE = [
  "test('FTC-A finds an artist', async ({ page }) => {",
  '  expect(page.count).toBe(1);',
  '});',
  "test('FTC-B opens an album', async ({ page }) => {",
  '  expect(box.width)',
  '    .toBeLessThanOrEqual(390);',
  '});',
].join('\n');

const registryCase = (title, extra = {}) => ({ config: 'playwright.config.js', project: 'functional', test: SPEC, case: title, ...extra });
const unit = (title) => `functional:playwright.config.js|functional|${SPEC}|${title}`;
const A = 'FTC-A finds an artist';
const B = 'FTC-B opens an album';

const PLAN = { runId: String(RUN), headSha: MERGE, jobs: [{ suite: 'functional', name: 'functional-job-1', lanes: [{ name: 'functional-1',
  invocations: [{ config: 'playwright.config.js', project: 'functional', cases: [registryCase(A), registryCase(B)] }] }] }] };

function blob(tests, { commit = MERGE, run = RUN, end = 'passed' } = {}) {
  const location = (line, file = 'search.spec.js') => ({ file, line, column: 1 });
  const events = [
    { method: 'onConfigure', params: { config: {
      configFile: '..\\..\\..\\playwright.config.js', rootDir: 'D:\\work\\app\\tests\\e2e\\specs',
      metadata: { ci: { commitHash: commit, buildHref: `https://github.com/${REPOSITORY}/actions/runs/${run}` } },
    } } },
    { method: 'onProject', params: { project: { name: 'functional', suites: [{ title: 'search.spec.js', entries: [{ title: 'a group',
      entries: tests.map((entry, index) => ({ testId: `t${index}`, title: entry.title, location: location(entry.line || 1) })) }] }] } } },
    ...tests.flatMap((entry, index) => [
      ...(entry.steps || [{ line: 2 }]).map((step) => ({ method: 'onStepBegin', params: { testId: `t${index}`,
        step: { category: 'expect', title: step.title || 'a check', ...(step.line ? { location: location(step.line, step.file) } : {}) } } })),
      ...(entry.ends || ['passed']).map((status) => ({ method: 'onTestEnd', params: {
        test: { testId: `t${index}`, expectedStatus: entry.expected || 'passed' }, result: { status, duration: 1000 } } })),
    ]),
    ...(end ? [{ method: 'onEnd', params: { result: { status: end, startTime: 1, duration: 2 } } }] : []),
  ];
  return zip({ 'report.jsonl': events.map((event) => JSON.stringify(event)).join('\n') });
}

function world(overrides = {}) {
  const state = {
    run: {
      id: RUN, path: '.github/workflows/pr-gates.yml', event: 'pull_request', head_sha: SHA, html_url: 'https://example.test/run',
      repository: { full_name: REPOSITORY }, head_repository: { full_name: REPOSITORY },
    },
    jobs: [{ name: 'E2E: functional-job-1', run_attempt: 1, status: 'completed', conclusion: 'success' }],
    plan: PLAN,
    commit: { tree: { sha: TREE }, parents: [{ sha: 'd'.repeat(40) }, { sha: SHA }] },
    blobs: { 'functional-blob-functional-1-1': { 'one.zip': blob([{ title: A }, { title: B, line: 4, steps: [{ line: 6 }] }]) } },
    tested: { repository: REPOSITORY, sha: SHA, tree: TREE, readSource: (file) => {
      if (file !== SPEC) throw new Error(`no ${file}`);
      return SOURCE;
    } },
    ...overrides,
  };
  const names = ['ci-plan', ...Object.keys(state.blobs)];
  const api = {
    run: () => state.run,
    jobs: () => state.jobs,
    artifacts: () => state.artifacts || names.map((name, id) => ({ id, name, expired: false })),
    commit: (sha) => { assert.equal(sha, state.plan.headSha); return state.commit; },
    archive: ({ name }) => {
      if (name === 'ci-plan') return zip({ 'ci-plan.json': JSON.stringify(state.plan) });
      const files = state.blobs[name];
      return Buffer.isBuffer(files) ? files : zip(files);
    },
  };
  return { api, tested: state.tested };
}

function outcome(overrides, cases = [registryCase(A), registryCase(B)]) {
  const { api, tested } = world(overrides);
  const split = splitCases(cases, collectProof(api, RUN, tested));
  return {
    taken: split.taken.map((entry) => entry.unit),
    reasons: Object.fromEntries(split.run.map((entry) => [entry.unit, entry.reason])),
    split,
  };
}

const withTests = (tests, options) => ({ blobs: { 'functional-blob-functional-1-1': { 'one.zip': blob(tests, options) } } });

test('a case that passed on its first attempt on the same commit and tree is taken over, with its run and job', () => {
  const { taken, split } = outcome();
  assert.deepEqual(taken, [unit(A), unit(B)]);
  assert.deepEqual(split.taken[0], { unit: unit(A), run: RUN, job: 'functional-job-1', lane: 'functional-1' });
  assert.deepEqual(split.run, []);
});

test('a case that failed and passed its rerun runs, and its neighbour in the failed job runs too', () => {
  const { taken, reasons } = outcome({
    jobs: [{ name: 'E2E: functional-job-1', run_attempt: 1, status: 'completed', conclusion: 'failure' }],
    blobs: { 'functional-blob-functional-1-1': { 'one.zip': blob([{ title: A, ends: ['failed'] }, { title: B }], { end: 'failed' }), 'one-retry.zip': blob([{ title: A }]) } },
  });
  assert.deepEqual(taken, []);
  assert.match(reasons[unit(A)], /ended as failure in attempt 1/);
  assert.match(reasons[unit(B)], /ended as failure in attempt 1/);
});

test('inside a job that says success, a second result, a failure, a skip or an expected failure is still no proof', () => {
  for (const [entry, reason] of [
    [{ ends: ['passed', 'passed'] }, /2 results/],
    [{ ends: ['failed'] }, /failed/],
    [{ ends: ['skipped'] }, /skipped/],
    [{ ends: ['failed'], expected: 'failed' }, /failed/],
    [{ ends: [] }, /no result/],
  ]) {
    const { taken, reasons } = outcome(withTests([{ title: A, ...entry }, { title: B, line: 4 }]));
    assert.deepEqual(taken, [unit(B)]);
    assert.match(reasons[unit(A)], reason);
  }
});

test('a later attempt never hides a failed first attempt, and a first attempt without a result is no proof', () => {
  const second = { name: 'E2E: functional-job-1', run_attempt: 2, status: 'completed', conclusion: 'success' };
  for (const jobs of [
    [{ ...second, run_attempt: 1, conclusion: 'failure' }, second],
    [{ ...second, run_attempt: 1, conclusion: 'cancelled' }, second],
    [{ ...second, run_attempt: 1 }, { ...second, conclusion: 'failure' }],
    [{ ...second, run_attempt: 1 }, { ...second, status: 'in_progress', conclusion: null }],
    [second],
    [],
  ]) assert.deepEqual(outcome({ jobs }).taken, [], JSON.stringify(jobs));
  // Only the second attempt uploaded results.
  assert.deepEqual(outcome({ blobs: { 'functional-blob-functional-1-2': { 'one.zip': blob([{ title: A }]) } } }).taken, []);
});

test('a job red elsewhere leaves the proof of a job that succeeded', () => {
  const { taken } = outcome({ jobs: [
    { name: 'E2E: functional-job-1', run_attempt: 1, status: 'completed', conclusion: 'success' },
    { name: 'E2E Performance: other', run_attempt: 1, status: 'completed', conclusion: 'failure' },
  ] });
  assert.equal(taken.length, 2);
});

test('another commit, tree, workflow, event, repository or a fork proves nothing', () => {
  const run = { id: RUN, path: '.github/workflows/pr-gates.yml', event: 'pull_request', head_sha: SHA,
    repository: { full_name: REPOSITORY }, head_repository: { full_name: REPOSITORY } };
  for (const overrides of [
    { run: { ...run, head_sha: 'e'.repeat(40) } },
    { run: { ...run, path: '.github/workflows/other.yml' } },
    { run: { ...run, event: 'workflow_dispatch' } },
    { run: { ...run, repository: { full_name: 'other/app' } } },
    { run: { ...run, head_repository: { full_name: 'fork/app' } } },
    { run: { ...run, head_repository: null } },
    { run: { ...run, id: 7 } },
    { commit: { tree: { sha: 'f'.repeat(40) }, parents: [{ sha: SHA }] } },
    { commit: { tree: { sha: TREE }, parents: [{ sha: 'd'.repeat(40) }] } },
  ]) {
    const { taken, reasons } = outcome(overrides);
    assert.deepEqual(taken, []);
    assert.equal(Object.keys(reasons).length, 2);
  }
});

test('a plan or a result file of another run or commit proves nothing', () => {
  assert.deepEqual(outcome({ plan: { ...PLAN, runId: '7' } }).taken, []);
  assert.deepEqual(outcome(withTests([{ title: A }], { commit: SHA })).taken, []);
  assert.deepEqual(outcome(withTests([{ title: A }], { run: 7 })).taken, []);
  assert.deepEqual(outcome(withTests([{ title: A }], { run: `${RUN}0` })).taken, []);
});

test('a missing, expired, doubled, unreadable or unfinished result file proves nothing', () => {
  const artifact = { id: 1, name: 'functional-blob-functional-1-1', expired: false };
  const plan = { id: 0, name: 'ci-plan', expired: false };
  for (const overrides of [
    { artifacts: [plan] },
    { artifacts: [plan, { ...artifact, expired: true }] },
    { artifacts: [plan, artifact, { ...artifact, id: 2 }] },
    { artifacts: [artifact] },
    { blobs: { 'functional-blob-functional-1-1': Buffer.from('not a zip') } },
    { blobs: { 'functional-blob-functional-1-1': { 'one.zip': 'not a zip' } } },
    withTests([{ title: A }, { title: B }], { end: null }),
    withTests([{ title: A }, { title: B }], { end: 'interrupted' }),
  ]) assert.deepEqual(outcome(overrides).taken, [], JSON.stringify(Object.keys(overrides)));
});

test('an error of the API proves nothing and names itself', () => {
  const { api, tested } = world();
  const proof = collectProof({ ...api, jobs: () => { throw new Error('HTTP 500'); } }, RUN, tested);
  const split = splitCases([registryCase(A)], proof);
  assert.deepEqual(split.taken, []);
  assert.match(split.run[0].reason, /HTTP 500/);
});

test('a renamed case, another file, config or project has no proof under its new identity', () => {
  for (const changed of [
    registryCase('FTC-A finds an artist quickly'),
    registryCase(A, { test: 'tests/e2e/specs/other.spec.js' }),
    registryCase(A, { config: 'playwright.cover-rescan.config.js' }),
    registryCase(A, { project: 'mobile' }),
  ]) {
    const { taken, split } = outcome({}, [changed]);
    assert.deepEqual(taken, []);
    assert.match(split.run[0].reason, /no result/);
  }
});

test('a case that checks a time limit always runs', () => {
  const lines = [
    "test('FTC-A finds an artist', async () => {",
    '  expect(shownAt - pressedAt)',
    '    .toBeLessThan(2000);',
    '});',
  ].join('\n');
  const { tested } = world();
  const timed = { tested: { ...tested, readSource: () => lines } };
  assert.match(outcome({ ...withTests([{ title: A, steps: [{ line: 3 }] }]), ...timed }).reasons[unit(A)], /time limit/);
  // The shared budget check, wherever a helper calls it from.
  assert.match(outcome({
    ...withTests([{ title: A, steps: [{ line: 2 }, { line: 1, file: '..\\helpers\\timingBudget.js' }] }]),
  }).reasons[unit(A)], /time limit/);
  // A budget the case only passes on, to a helper or as a wait.
  assert.match(outcome({ ...withTests([{ title: A }]), tested: { ...tested,
    readSource: () => "test('FTC-A finds an artist', async () => {\n  const budget = performanceTimingBudget('x');\n},\n);\ntest('next')" } }).reasons[unit(A)], /time limit/);
});

test('a check whose source cannot be read counts as a time limit', () => {
  assert.match(outcome(withTests([{ title: A, steps: [{ line: 2, file: '..\\helpers\\gone.js' }] }])).reasons[unit(A)], /cannot be read/);
  assert.match(outcome(withTests([{ title: A, steps: [{ line: 999 }] }])).reasons[unit(A)], /cannot be read/);
  assert.match(outcome(withTests([{ title: A, steps: [{}] }])).reasons[unit(A)], /cannot be read/);
  assert.match(outcome(withTests([{ title: A, steps: [{ title: 'Expect "toBeLessThan"' }] }])).reasons[unit(A)], /cannot be read/);
  // Without a place, the matcher's own name still says that it is no limit.
  assert.deepEqual(outcome(withTests([{ title: A, steps: [{ title: 'Expect "toBe"' }, { title: 'Expect "not toBe"' }] }])).taken, [unit(A)]);
});

test('timeLimit knows a limit on time from a limit on a place or a count', () => {
  for (const line of ['expect(Date.now() - started).toBeLessThan(5000);', 'expect(readyMs).toBeLessThanOrEqual(CEILING);',
    'expect(elapsed).toBeLessThanOrEqual(5);', 'expect(first.at - since).toBeLessThan(within);', 'expect(x).toBeLessThan(WITHIN_MS);']) {
    assert.equal(timeLimit([line], 1), true, line);
  }
  for (const line of ['expect(box.x + box.width).toBeLessThanOrEqual(390);', 'expect(requests.length).toBeLessThanOrEqual(1);',
    'expect(albums.length).toBeLessThan(total);',
    'expect(elapsed).toBeGreaterThan(0);']) assert.equal(timeLimit([line], 1), false, line);
});
