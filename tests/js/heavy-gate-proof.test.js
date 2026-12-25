const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const { CHECK_MINUTES, WAIT_MINUTES, accept, awaitRun, check, remainder } = require('../../scripts/ci/heavy-gate-proof.cjs');

const RUN = 100;
const SHA = 'a'.repeat(40);
const TREE = 'c'.repeat(40);
const own = { full_name: 'owner/app' };
const RUN_RECORD = { id: RUN, path: '.github/workflows/pr-gates.yml', event: 'pull_request', head_sha: SHA, status: 'in_progress', conclusion: null,
  repository: own, head_repository: own };
const SUITE = 'metadata-mutations';
const registryCase = (title, suite = SUITE) => ({ config: 'playwright.config.js', project: 'functional', test: 'tests/e2e/specs/tags.spec.js', case: title, suite });
const unit = (title) => `functional:playwright.config.js|functional|tests/e2e/specs/tags.spec.js|${title}`;
const CASES = [registryCase('FTC-A'), registryCase('FTC-B'), registryCase('FTC-C', 'other-suite')];
const TESTED = { repository: 'owner/app', sha: SHA, tree: TREE, readSource: (file) => {
  assert.equal(file, 'tests/ci/functional-shards.json');
  return JSON.stringify({ cases: CASES });
} };
const planned = (name, titles) => ({ suite: 'functional', name, units: titles.map(unit), lanes: [{ name: 'functional-1' }] });
const PLAN = { runId: String(RUN), headSha: 'b'.repeat(40), jobs: [planned('functional-job-1', ['FTC-A', 'FTC-B']), planned('functional-job-2', ['FTC-C'])] };
const job = (name, extra = {}) => ({ name, run_attempt: 1, status: 'completed', conclusion: 'success', ...extra });

function temporary(t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'gate-proof-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  return directory;
}

function waiting(states, options = {}) {
  let turn = -1;
  const slept = [];
  const state = () => states[Math.min(turn, states.length - 1)];
  const api = {
    run: () => { turn += 1; if (state().error) throw new Error(state().error); return { ...RUN_RECORD, ...state().run }; },
    jobs: () => state().jobs || [],
    plan: () => state().plan,
  };
  awaitRun({ api, runId: RUN, tested: TESTED, units: [unit('FTC-A')], contracts: false, sleep: (minutes) => slept.push(minutes), log: () => {}, ...options });
  return slept;
}

test('the job waits only for the jobs that hold the gates\' cases, asking once every five minutes', () => {
  assert.equal(CHECK_MINUTES, 5);
  const running = { plan: PLAN, jobs: [job('E2E: functional-job-1', { status: 'in_progress', conclusion: null })] };
  const finished = { plan: PLAN, jobs: [job('E2E: functional-job-1'), job('E2E: functional-job-2', { status: 'in_progress' })] };
  assert.deepEqual(waiting([{}, { plan: PLAN }, running, finished]), [5, 5, 5], 'no plan yet, no job yet, the job running, the job done');
  const failed = { plan: PLAN, jobs: [job('E2E: functional-job-1', { conclusion: 'failure' })] };
  assert.deepEqual(waiting([failed]), [], 'a failed job is finished');
  const rerun = { plan: PLAN, jobs: [job('E2E: functional-job-1'), job('E2E: functional-job-1', { run_attempt: 2, status: 'queued', conclusion: null })] };
  assert.deepEqual(waiting([rerun, finished]), [5]);
});

test('for the contract tests it waits for every Python shard', () => {
  const shards = (count) => ({ plan: PLAN, jobs: Array.from({ length: count }, (_, index) => job(`Python Tests: ${index + 1}/3`)) });
  assert.deepEqual(waiting([shards(0), shards(2), shards(3)], { units: [], contracts: true }), [5, 5]);
});

test('a run that was cancelled, replaced, finished, never was, or cannot be read is not waited for', () => {
  for (const state of [
    { run: { status: 'completed', conclusion: 'cancelled' } },
    { run: { status: 'completed', conclusion: 'success' } },
    { run: { head_sha: 'e'.repeat(40) } },
    { run: { event: 'push' } },
    { error: 'HTTP 404' },
  ]) assert.deepEqual(waiting([state]), [], JSON.stringify(state));
});

test('the wait has a fixed upper limit', () => {
  const slept = waiting([{}]);
  assert.equal(slept.reduce((sum, minutes) => sum + minutes, 0), WAIT_MINUTES);
  assert.equal(WAIT_MINUTES, 45);
});

function remain(t, { taken = [], tests = [], gates = ['edit-tags'], plan } = {}) {
  const out = temporary(t);
  const proof = { runId: RUN, error: null, cases: new Map(taken.map((title) => [unit(title), { job: 'functional-job-1', lane: 'functional-1' }])) };
  const asked = [];
  const planCases = plan || ((gate, file, titles) => {
    asked.push(titles);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, JSON.stringify({ jobs: [planned('functional-job-1', titles)] }));
    return { sha256: 'd'.repeat(64), lanes: ['functional-1'] };
  });
  const lines = [];
  const outputs = remainder({ gates, tested: TESTED, proof, out, plan: planCases, log: (line) => lines.push(line),
    contracts: { runId: RUN, tests, evidence: [], files: {}, versions: {}, unusable: ['Python Tests: 2/8 ended as failure in attempt 1'], run: [{ test: 'tests/py/test_c.py::test_c', reason: 'it did not pass' }], error: null } });
  const read = (file) => (fs.existsSync(path.join(out, file)) ? JSON.parse(fs.readFileSync(path.join(out, file), 'utf8')) : null);
  return { outputs, asked, read, out, text: lines.join('\n') };
}

test('a gate\'s unproven cases are planned alone, and every case is named with where it is proven', (t) => {
  const { outputs, asked, read, text } = remain(t, { taken: ['FTC-A'] });
  assert.deepEqual(asked, [['FTC-B']]);
  assert.deepEqual(outputs, { edit_tags: [{ gate: 'edit-tags', part: 'lane', lane: 'functional-1', sha256: 'd'.repeat(64), plan: 'heavy-gate-remainder' }] });
  assert.deepEqual(read('edit-tags/proof.json'), { gate: 'edit-tags', run: RUN,
    taken: [{ unit: unit('FTC-A'), run: RUN, job: 'functional-job-1', lane: 'functional-1' }],
    left: [{ unit: unit('FTC-B'), reason: 'run 100 has no result of it' }] });
  assert.match(text, /edit-tags: 1 of 2 functional cases taken over from PR Gates run 100, 1 to run/);
  assert.match(text, /taken over from functional-job-1: .*FTC-A/);
  assert.match(text, /runs here \(run 100 has no result of it\): .*FTC-B/);
});

test('a gate with nothing proven keeps the plan of the plan job, and one with everything proven has no lanes', (t) => {
  assert.deepEqual(remain(t).outputs, {});
  assert.equal(remain(t).read('edit-tags/proof.json'), null);
  const everything = remain(t, { taken: ['FTC-A', 'FTC-B'] });
  assert.deepEqual(everything.outputs, { edit_tags: [] });
  assert.deepEqual(everything.asked, []);
  assert.match(everything.text, /every one of its 2 functional cases is taken over/);
});

test('a plan of the remainder that fails or does not hold exactly the unproven cases takes nothing over', (t) => {
  const wrong = (gate, file) => {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, JSON.stringify({ jobs: [planned('functional-job-1', ['FTC-C'])] }));
    return { sha256: 'd'.repeat(64), lanes: ['functional-1'] };
  };
  for (const plan of [wrong, () => { throw new Error('no plan'); }]) {
    const { outputs, read, text } = remain(t, { taken: ['FTC-A'], plan });
    assert.deepEqual(outputs, {});
    assert.equal(read('edit-tags/proof.json'), null);
    assert.match(text, /edit-tags: nothing is taken over/);
  }
});

test('the contract tests are handed to the bounded-interactions gate only when it was asked for and some are proven', (t) => {
  const tests = [{ test: 'tests/py/test_b.py::test_b', jobs: ['Python Tests: 1/8'] }];
  const { outputs, read, text } = remain(t, { gates: ['bounded-interactions'], tests });
  assert.deepEqual(outputs, { bounded: true });
  assert.deepEqual(read('bounded-interactions/proof.json').tests, tests);
  assert.match(text, /bounded-interactions: 1 of 2 Python contract tests/);
  assert.match(text, /proves nothing: Python Tests: 2\/8 ended as failure/);
  assert.deepEqual(remain(t, { gates: ['bounded-interactions'] }).outputs, {});
  assert.deepEqual(remain(t, { gates: ['edit-tags'], tests }).outputs, {});
});

test('the gate job keeps only what the same machine proved, and stores and names it', (t) => {
  const directory = temporary(t);
  const at = (name) => path.join(directory, name);
  const proof = { runId: RUN, tests: [{ test: 'tests/py/test_b.py::test_b', jobs: ['Python Tests: 1/8'] }], files: {}, run: [],
    evidence: [{ id: 'b', test: 'test_b', job: 'Python Tests: 1/8' }], versions: { 'Python Tests: 1/8': { postgres: 17, image: 'win25' } } };
  fs.writeFileSync(at('proof.json'), JSON.stringify(proof));
  const run = (manifest) => {
    fs.rmSync(at('env'), { force: true });
    if (manifest) fs.writeFileSync(at('versions.json'), JSON.stringify(manifest)); else fs.rmSync(at('versions.json'), { force: true });
    const lines = [];
    accept({ proof: at('proof.json'), versions: at('versions.json'), out: at('taken-over.json'), env: at('env'), log: (line) => lines.push(line) });
    return { env: fs.existsSync(at('env')) ? fs.readFileSync(at('env'), 'utf8') : '', stored: JSON.parse(fs.readFileSync(at('taken-over.json'), 'utf8')), text: lines.join('\n') };
  };
  const same = run({ postgresServerVersionNumber: 170001, runnerImage: 'win25' });
  assert.equal(same.env, `BOUNDED_INTERACTION_TAKEN_OVER=${at('taken-over.json')}\n`);
  assert.deepEqual({ run: same.stored.run, tests: same.stored.tests }, { run: RUN, tests: proof.tests });
  assert.match(same.text, /tests\/py\/test_b\.py::test_b/);
  for (const other of [run({ postgresServerVersionNumber: 180001, runnerImage: 'win25' }), run(null)]) {
    assert.equal(other.env, '');
    assert.deepEqual(other.stored.tests, []);
    assert.match(other.text, /runs here/);
  }
});

function verdict(t, { taken = ['FTC-A'], left = ['FTC-B'], jobs = [job('E2E: functional-job-1')], checks = 'success', lanes = left.length ? 'success' : 'skipped', run = {} } = {}) {
  const directory = temporary(t);
  fs.mkdirSync(path.join(directory, 'edit-tags'));
  fs.writeFileSync(path.join(directory, 'edit-tags', 'proof.json'), JSON.stringify({ gate: 'edit-tags', run: RUN,
    taken: taken.map((title) => ({ unit: unit(title), run: RUN, job: 'functional-job-1', lane: 'functional-1' })), left: [] }));
  if (left.length) fs.writeFileSync(path.join(directory, 'edit-tags', 'ci-plan.json'), JSON.stringify({ jobs: [planned('functional-job-1', left)] }));
  const lines = [];
  const errors = check({ gate: 'edit-tags', directory, tested: TESTED, checks, lanes, log: (line) => lines.push(line),
    open: () => { if (run.error) throw new Error(run.error); return { jobs }; } });
  return { errors, text: lines.join('\n') };
}

test('the verdict accepts a gate whose every case is either in the plan it ran or taken over by name', (t) => {
  const { errors, text } = verdict(t);
  assert.deepEqual(errors, []);
  assert.match(text, /1 of its 2 functional cases ran here and 1 was taken over from PR Gates run 100/);
  assert.match(text, /taken over from functional-job-1: .*FTC-A/);
  const none = verdict(t, { taken: ['FTC-A', 'FTC-B'], left: [] });
  assert.deepEqual(none.errors, []);
  assert.match(none.text, /ran none of its 2 functional cases: every one was taken over from PR Gates run 100\. Its other stages and measured targets ran here/);
});

test('the verdict fails for a case nobody proved, one proven twice, one of another gate, or a proof that no longer holds', (t) => {
  assert.match(verdict(t, { taken: [] }).errors.join(), /FTC-A was neither planned nor taken over/);
  assert.match(verdict(t, { taken: ['FTC-A', 'FTC-B'] }).errors.join(), /FTC-B was planned and taken over/);
  assert.match(verdict(t, { taken: ['FTC-A', 'FTC-C'] }).errors.join(), /FTC-C is not a case of this gate/);
  assert.match(verdict(t, { jobs: [job('E2E: functional-job-1', { conclusion: 'failure' })] }).errors.join(), /functional-job-1 ended as failure/);
  assert.match(verdict(t, { jobs: [job('E2E: functional-job-1'), job('E2E: functional-job-1', { run_attempt: 2, status: 'queued', conclusion: null })] }).errors.join(), /ended as queued in attempt 2/);
  assert.match(verdict(t, { run: { error: 'it was cancelled' } }).errors.join(), /it was cancelled/);
  assert.match(verdict(t, { checks: 'failure' }).errors.join(), /checks.*failure/);
  assert.match(verdict(t, { lanes: 'cancelled' }).errors.join(), /lanes.*cancelled/);
  assert.match(verdict(t, { lanes: 'skipped' }).errors.join(), /lanes.*skipped/);
});
