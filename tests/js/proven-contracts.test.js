const assert = require('node:assert/strict');
const test = require('node:test');

const { collectContracts, sameMachine } = require('../../scripts/ci/proven-contracts.cjs');
const { zip } = require('./helpers/zip-archive.js');

const REPOSITORY = 'owner/app';
const SHA = 'a'.repeat(40);
const MERGE = 'b'.repeat(40);
const TREE = 'c'.repeat(40);
const RUN = 100;
const FILE = 'tests/py/test_b.py';
const ROUTE = `${FILE}::test_route`;
const CAP = `${FILE}::TestB::test_cap`;
const WHOLE = 'tests/py/test_whole.py';
const JOB = (shard) => `Python Tests: ${shard}/2`;

const entry = (id, command, testIdentity, extra = {}) => ({ id, proof: 'contract', testIdentity, command: `python -m pytest ${command}`,
  budgets: { sql_statements: 3 }, growth: { metric: 'sql_statements', largeMinusSmallMax: 0 }, cardinalities: { small: 20, production: 5000 }, ...extra });
const REGISTRY = { interactions: [
  entry('route', ROUTE, 'test_route'),
  entry('cap', `${ROUTE} ${CAP}`, 'test_cap'),
  { id: 'drag', proof: 'contract', command: 'node --test tests/js/a.test.js', testIdentity: 'drag' },
  { id: 'click', proof: 'static' },
] };
const COLLECTED = [`${ROUTE}[a]`, `${ROUTE}[b::c]`, CAP, `${WHOLE}::test_one`, `${WHOLE}::test_two`, 'tests/py/test_c.py::test_other'];
const line = (id, name, extra = {}) => ({ id, test: name, counts: { 20: { sql_statements: 1 }, 5000: { sql_statements: 1 } }, ...extra });
const MANIFEST = { postgresServerVersionNumber: 170012, runnerImage: 'win25' };

function junit(cases) {
  return `<testsuites>${cases.map(([node, body = '']) => {
    const [module, ...parts] = [node.slice(0, node.indexOf('::')), ...node.slice(node.indexOf('::') + 2).split(/::(?![^[]*\])/)];
    const classname = [module.replace(/\.py$/, '').replaceAll('/', '.'), ...parts.slice(0, -1)].join('.');
    return `<testcase classname="${classname}" name="${parts.at(-1)}" time="1">${body}</testcase>`;
  }).join('')}</testsuites>`;
}

function shard({ cases, lines, manifest = MANIFEST, collected }) {
  return zip({
    'pytest-results.xml': junit(cases),
    'bounded-interactions-evidence.jsonl': lines.map((item) => `${JSON.stringify(item)}\n`).join(''),
    'foundation-version-manifest-python-windows.json': JSON.stringify(manifest),
    ...(collected ? { 'pytest-collection.txt': `${collected.join('\n')}\n\n${collected.length} tests collected in 1.00s\n` } : {}),
  });
}

function prove(overrides = {}) {
  const done = (name, extra = {}) => ({ name, run_attempt: 1, status: 'completed', conclusion: 'success', ...extra });
  const state = {
    jobs: [done(JOB(1)), done(JOB(2))],
    collected: COLLECTED,
    one: { cases: [[`${ROUTE}[a]`], [`${ROUTE}[b::c]`]], lines: [line('route', 'test_route')] },
    two: { cases: [[CAP]], lines: [line('cap', 'test_cap')] },
    registry: REGISTRY,
    clocks: {},
    ...overrides,
  };
  const archives = {
    'ci-plan': zip({ 'ci-plan.json': JSON.stringify({ runId: String(RUN), headSha: MERGE, jobs: [] }) }),
    'foundation-versions-python-windows-1-1': shard({ ...state.one, collected: state.collected }),
    'foundation-versions-python-windows-2-1': shard(state.two),
    ...state.archives,
  };
  const own = { full_name: REPOSITORY };
  const api = {
    run: () => ({ id: RUN, path: '.github/workflows/pr-gates.yml', event: 'pull_request', head_sha: SHA, repository: own, head_repository: own, ...state.run }),
    jobs: () => state.jobs,
    artifacts: () => Object.keys(archives).filter((name) => archives[name]).map((name, id) => ({ id, name, expired: false })),
    commit: () => ({ tree: { sha: state.tree || TREE }, parents: [{ sha: SHA }] }),
    archive: ({ name }) => archives[name],
  };
  const proof = collectContracts(api, RUN, {
    repository: REPOSITORY, sha: SHA, tree: TREE,
    readSource: (file) => { assert.equal(file, 'tests/ci/bounded-interactions.json'); return JSON.stringify(state.registry); },
    clockReads: (tests) => Object.fromEntries(tests.map((name) => [name, name in state.clocks ? state.clocks[name] : null])),
  });
  return { proof, taken: proof.tests.map((item) => item.test).sort(), reasons: Object.fromEntries(proof.run.map((item) => [item.test, item.reason])) };
}

test('a contract test that passed once in attempt 1, with its measurement recorded by the same job, is taken over', () => {
  const { proof, taken, reasons } = prove();
  assert.deepEqual(taken, [CAP, ROUTE].sort());
  assert.deepEqual(reasons, {});
  assert.deepEqual(proof.tests.find((item) => item.test === ROUTE), { test: ROUTE, jobs: [JOB(1)] });
  assert.deepEqual(proof.evidence.map((item) => [item.id, item.job]).sort(), [['cap', JOB(2)], ['route', JOB(1)]]);
  assert.deepEqual(proof.versions, { [JOB(1)]: { postgres: 17, image: 'win25' }, [JOB(2)]: { postgres: 17, image: 'win25' } });
});

test('a failure, skip, second result or missing parameter set of a test runs it here', () => {
  const pass = [`${ROUTE}[a]`];
  for (const [cases, reason] of [
    [[pass, [`${ROUTE}[b::c]`, '<failure message="x"/>']], /did not pass/],
    [[pass, [`${ROUTE}[b::c]`, '<error message="x"/>']], /did not pass/],
    [[pass, [`${ROUTE}[b::c]`, '<skipped type="pytest.skip" message="x"/>']], /did not pass/],
    [[pass, [`${ROUTE}[b::c]`, '<skipped message="x"/>']], /did not pass/],
    [[pass, [`${ROUTE}[b::c]`], [`${ROUTE}[b::c]`]], /2 results/],
    [[pass], /no result/],
  ]) {
    const { taken, reasons } = prove({ one: { cases, lines: [line('route', 'test_route')] } });
    assert.deepEqual(taken, [CAP]);
    assert.match(reasons[ROUTE], reason);
  }
});

test('a pass without its own measurement from the same job runs here', () => {
  const cases = [[`${ROUTE}[a]`], [`${ROUTE}[b::c]`]];
  const uncounted = { ...line('route', 'test_route'), counts: { 20: { sql_statements: 1 } } };
  for (const lines of [[], [line('route', 'test_route', { focused: true })], [line('other', 'test_route')], [line('route', 'test_else')], [uncounted]]) {
    const { taken, reasons } = prove({ one: { cases, lines } });
    assert.deepEqual(taken, [CAP], JSON.stringify(lines));
    assert.match(reasons[ROUTE], /measure|recorded no/);
  }
  // The line of another job is not this test's.
  const { taken } = prove({ one: { cases, lines: [] }, two: { cases: [[CAP]], lines: [line('cap', 'test_cap'), line('route', 'test_route')] } });
  assert.deepEqual(taken, [CAP]);
});

test('a Python job that failed in any attempt, or has no readable results, proves nothing for its tests', () => {
  const job = (shardNumber, extra) => ({ name: JOB(shardNumber), run_attempt: 1, status: 'completed', conclusion: 'success', ...extra });
  for (const first of [
    [job(1, { conclusion: 'failure' }), job(1, { run_attempt: 2 })],
    [job(1), job(1, { run_attempt: 2, conclusion: 'failure' })],
    [job(1, { conclusion: 'cancelled' })],
    [job(1, { status: 'in_progress', conclusion: null })],
    [],
  ]) {
    const { taken, reasons } = prove({ jobs: [...first, job(2)] });
    assert.deepEqual(taken, [CAP], JSON.stringify(first));
    assert.ok(reasons[ROUTE]);
  }
  const unreadable = prove({ archives: { 'foundation-versions-python-windows-2-1': zip({ 'pytest-results.xml': '' }) } });
  assert.deepEqual(unreadable.taken, [ROUTE]);
  const expired = prove({ archives: { 'foundation-versions-python-windows-2-1': null } });
  assert.deepEqual(expired.taken, [ROUTE]);
});

test('a contract that reads a clock or budgets a time runs here', () => {
  const clocked = prove({ clocks: { [ROUTE]: 'it reads a clock (tests/py/test_b.py:7)' } });
  assert.deepEqual(clocked.taken, [CAP]);
  assert.match(clocked.reasons[ROUTE], /reads a clock/);
  for (const extra of [{ budgets: { sql_statements: 3, lock_wait_ms: 900 } }, { growth: { metric: 'pool_lease_ms', largeMinusSmallMax: 5 } }]) {
    const registry = { interactions: [entry('route', ROUTE, 'test_route', extra), REGISTRY.interactions[1]] };
    const { taken, reasons } = prove({ registry });
    assert.deepEqual(taken, [CAP]);
    assert.match(reasons[ROUTE], /budget of a time/);
  }
});

test('a selected whole file is taken over test by test, and one with an unknown test list runs whole', () => {
  const registry = { interactions: [entry('whole', WHOLE, 'test_one')] };
  const one = { cases: [[`${WHOLE}::test_one`], [`${WHOLE}::test_two`]], lines: [line('whole', 'test_one')] };
  const { proof, taken, reasons } = prove({ registry, one });
  assert.deepEqual(taken, [`${WHOLE}::test_one`]);
  assert.deepEqual(proof.files, { [WHOLE]: [`${WHOLE}::test_one`, `${WHOLE}::test_two`] });
  assert.match(reasons[`${WHOLE}::test_two`], /recorded no measurement/);
});

test('without a complete list of the collected tests nothing is taken over', () => {
  const text = `${COLLECTED.join('\n')}\n\n99 tests collected in 1.00s\n`;
  const broken = zip({ 'pytest-collection.txt': text });
  assert.deepEqual(prove({ archives: { 'foundation-versions-python-windows-1-1': broken } }).taken, []);
  assert.match(prove({ archives: { 'foundation-versions-python-windows-1-1': broken } }).proof.error, /list of collected tests/);
});

test('two collected tests of one name cannot be told apart in the measurements, so they run here', () => {
  const { taken, reasons } = prove({ collected: [...COLLECTED, 'tests/py/test_c.py::test_route'] });
  assert.deepEqual(taken, [CAP]);
  assert.match(reasons[ROUTE], /shares its name/);
});

test('another commit, tree or run proves nothing', () => {
  for (const overrides of [{ tree: 'f'.repeat(40) }, { run: { head_sha: MERGE } }, { run: { conclusion: 'cancelled' } }]) {
    const { taken, proof } = prove(overrides);
    assert.deepEqual(taken, []);
    assert.ok(proof.error);
  }
});

test('a test is kept only where PostgreSQL\'s major version and the runner image are recorded and the same on both sides', () => {
  const { proof } = prove({ two: { cases: [[CAP]], lines: [line('cap', 'test_cap')], manifest: { ...MANIFEST, postgresServerVersionNumber: 180001 } } });
  const kept = sameMachine(proof, { postgresServerVersionNumber: 170099, runnerImage: 'win25' });
  assert.deepEqual(kept.tests.map((item) => item.test), [ROUTE]);
  assert.deepEqual(kept.evidence.map((item) => item.id), ['route']);
  assert.match(kept.run.find((item) => item.test === CAP).reason, /PostgreSQL 18 on win25, this job has PostgreSQL 17 on win25/);
  for (const here of [{ ...MANIFEST, runnerImage: 'win22' }, { ...MANIFEST, runnerImage: undefined }, { runnerImage: 'win25' }, {}, null]) {
    assert.deepEqual(sameMachine(proof, here).tests, [], JSON.stringify(here));
  }
  const silent = prove({ one: { cases: [[`${ROUTE}[a]`], [`${ROUTE}[b::c]`]], lines: [line('route', 'test_route')], manifest: { postgresServerVersionNumber: 170012 } } });
  assert.deepEqual(silent.taken, [CAP], 'a manifest from before the runner image was recorded');
  assert.match(silent.reasons[ROUTE], /no result in a Python job that proves one/);
  assert.match(silent.proof.unusable.join(), /names no runner image/);
});
