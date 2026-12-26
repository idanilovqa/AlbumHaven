const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {
  buildCommands, evidenceErrors, keepReports, nodeReportErrors, provenanceLines, pytestReportErrors, runCommands,
} = require('../../scripts/run-bounded-interactions.cjs');

const registry = {
  interactions: [
    { id: 'drag', proof: 'contract', owners: ['music_app/static/js/runtime/a.js'], entrypoints: ['js:a#drag'], command: 'node --test tests/js/runtime/a.test.js' },
    { id: 'route', proof: 'contract', owners: ['music_app/routes/b.py'], entrypoints: ['py:b#route'], command: 'python -m pytest -q tests/py/test_b.py::test_route tests/py/test_b.py::TestB::test_cap' },
    { id: 'drag-twin', proof: 'contract', owners: ['music_app/static/js/runtime/a.js'], entrypoints: ['js:a#twin'], command: 'node --test tests/js/runtime/a.test.js' },
    { id: 'click', proof: 'static', owners: ['music_app/static/js/runtime/c.js'], entrypoints: ['js:c#click'] },
  ],
};
const args = commands => commands.filter(([command]) => command !== null).map(([, commandArgs]) => commandArgs.join(' '));
const pytestOf = commands => commands.find(([, commandArgs]) => commandArgs[0] === '-m');
const REPORTS = 'reports';

test('full run validates, then runs JS and Python contracts serially without duplicates', () => {
  const commands = buildCommands({ registry, python: 'py', reportDir: REPORTS });
  assert.equal(commands.length, 4);
  assert.equal(args(commands)[0], 'scripts/ci/validate-bounded-interactions.cjs');
  assert.match(args(commands)[1], /^--test --test-concurrency=1 --require \.\/tests\/js\/helpers\/bounded-interaction-evidence\.js --test-reporter=spec --test-reporter-destination=stdout --test-reporter=junit --test-reporter-destination=\S+ .*tests\/js\/bounded-interaction-seeded-defects\.test\.js.*tests\/js\/runtime\/a\.test\.js$/);
  assert.equal(args(commands)[1].split('tests/js/runtime/a.test.js').length, 2);
  assert.equal(commands[2][0], 'py');
  assert.match(args(commands)[2], /^-m pytest -q -rs --junitxml=\S+ /);
  assert.equal(commands[3][0], null, 'the last stage checks that every selected contract measured its entry');
});

test('Python contracts run by the exact node ids their commands name', () => {
  const pytest = pytestOf(buildCommands({ registry, changedPaths: ['music_app/routes/b.py'], python: 'py', reportDir: REPORTS }));
  assert.deepEqual(pytest[1].slice(5), ['tests/py/test_b.py::TestB::test_cap', 'tests/py/test_b.py::test_route']);
});

test('a whole selected file supersedes its node ids', () => {
  const both = { interactions: [...registry.interactions, { id: 'all-b', proof: 'contract', owners: ['music_app/routes/b.py'], entrypoints: [], command: 'python -m pytest tests/py/test_b.py' }] };
  const pytest = pytestOf(buildCommands({ registry: both, changedPaths: ['music_app/routes/b.py'], reportDir: REPORTS }));
  assert.deepEqual(pytest[1].slice(5), ['tests/py/test_b.py']);
});

test('changed owners or reachable hazard files select only their contracts; guard self-tests run only when the guard changed', () => {
  const nodeArgs = changedPaths => args(buildCommands({ registry, changedPaths, reportDir: REPORTS, discovery: { hazards: [{ entrypoint: 'js:a#drag', path: 'music_app/static/js/runtime/helper.js' }] } }));
  assert.match(nodeArgs(['music_app/static/js/runtime/a.js'])[1], /reporter-destination=\S+ tests\/js\/runtime\/a\.test\.js$/);
  assert.match(nodeArgs(['music_app/static/js/runtime/helper.js'])[1], /reporter-destination=\S+ tests\/js\/runtime\/a\.test\.js$/);
  assert.deepEqual(nodeArgs(['music_app/static/js/runtime/c.js']), ['scripts/ci/validate-bounded-interactions.cjs']);
  assert.match(nodeArgs(['tests/ci/bounded-interactions.json'])[1], /bounded-interaction-registry\.test\.js/);
});

test('a failed stage stops later stages and a signal is an error', () => {
  const calls = [];
  const failing = (command, commandArgs) => {
    calls.push(commandArgs[0]);
    return { status: calls.length === 1 ? 1 : 0 };
  };
  assert.equal(runCommands([['node', ['first']], ['node', ['second']]], failing), 1);
  assert.deepEqual(calls, ['first']);
  assert.throws(() => runCommands([['node', ['x']]], () => ({ status: null, signal: 'SIGTERM' })), /stopped by SIGTERM/);
});

test('a stage whose exit status passed still fails when its report check finds unrun tests', () => {
  const calls = [];
  const spawn = (command, commandArgs) => { calls.push(commandArgs[0]); return { status: 0 }; };
  const commands = [['node', ['first'], () => ['pytest tests.py.test_b::test_route was skipped']], ['node', ['second']]];
  assert.equal(runCommands(commands, spawn), 1);
  assert.deepEqual(calls, ['first']);
});

function report(xml) {
  const file = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'bounded-runner-test-')), 'report.xml');
  fs.writeFileSync(file, xml);
  return file;
}

test('node test reports fail on skipped or todo tests and on an empty run', () => {
  assert.deepEqual(nodeReportErrors(report('<testsuites><testcase name="a" classname="test"/></testsuites>')), []);
  assert.deepEqual(nodeReportErrors(report(`<testsuites>
    <testcase name="a &quot;quoted&quot;" classname="test"><skipped type="skipped" message="why"/></testcase>
    <testcase name="b" classname="test"><skipped type="todo" message="true"/></testcase>
  </testsuites>`)), ['node test "a "quoted"" was skipped', 'node test "b" was marked todo']);
  assert.deepEqual(nodeReportErrors(report('<testsuites></testsuites>')), ['node test run reported no tests']);
  assert.match(nodeReportErrors(path.join(os.tmpdir(), 'missing-bounded-report.xml'))[0], /was not written/);
});

test('pytest reports fail on skipped tests and on selections that were not collected', () => {
  const xml = `<testsuites><testsuite>
    <testcase classname="tests.py.test_b" name="test_route" />
    <testcase classname="tests.py.test_b" name="test_param[1]" />
    <testcase classname="tests.py.test_b.TestB" name="test_cap" />
    <testcase classname="tests.py.test_c" name="test_skip"><skipped type="pytest.skip" message="no database">x</skipped></testcase>
  </testsuite></testsuites>`;
  assert.deepEqual(pytestReportErrors(report(xml), [
    'tests/py/test_b.py::test_route',
    'tests/py/test_b.py::test_param',
    'tests/py/test_b.py::TestB::test_cap',
    'tests/py/test_b.py',
  ]), ['pytest tests.py.test_c::test_skip was skipped']);
  assert.deepEqual(pytestReportErrors(report(xml), ['tests/py/test_b.py::test_missing', 'tests/py/test_d.py']), [
    'pytest tests.py.test_c::test_skip was skipped',
    'pytest selection tests/py/test_b.py::test_missing was not collected',
    'pytest selection tests/py/test_d.py was not collected',
  ]);
});

test('every selected contract entry must be measured under its own id by its own test', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'bounded-runner-evidence-'));
  const file = path.join(dir, 'evidence.jsonl');
  const entries = [
    { id: 'py:routes/a.py#route', testIdentity: 'test_route' },
    { id: 'py:routes/a.py#twin', testIdentity: 'test_route', measures: ['py:routes/a.py#route'] },
    { id: 'py:routes/a.py#proxy', testIdentity: 'test_helper' },
    { id: 'js:a.js#drag', testIdentity: 'drag stays bounded' },
  ];
  fs.writeFileSync(file, [
    { id: 'py:routes/a.py#route', test: 'test_route' },
    // A helper test measuring something else never proves the proxied entry.
    { id: 'py:services/helper.py#helper', test: 'test_helper' },
    // Measured, but by another test than the entry's own.
    { id: 'js:a.js#drag', test: 'some other test' },
    // Measured by the entry's own test against a registry of its own: counts for a reader, never the entry's proof.
    { id: 'py:routes/a.py#proxy', test: 'test_helper', focused: true },
  ].map(line => JSON.stringify(line)).join('\n'));
  assert.deepEqual(evidenceErrors(entries, file), [
    'py:routes/a.py#proxy: its test "test_helper" did not measure py:routes/a.py#proxy',
    'js:a.js#drag: its test "drag stays bounded" did not measure js:a.js#drag',
  ]);
  assert.deepEqual(evidenceErrors(entries.slice(0, 1), path.join(dir, 'missing.jsonl')), [
    'py:routes/a.py#route: its test "test_route" did not measure py:routes/a.py#route',
  ]);
});

test('a contract is proven only by a line that carries its measured counts at both cardinalities', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'bounded-evidence-counts-'));
  const file = path.join(dir, 'evidence.jsonl');
  const entry = {
    id: 'py:routes/a.py#route', testIdentity: 'test_route',
    cardinalities: { small: 20, production: 14000 }, budgets: { sql_statements: 4, scanned_rows: 900 },
  };
  const errorsFor = (line) => {
    fs.writeFileSync(file, `${JSON.stringify({ id: entry.id, test: entry.testIdentity, ...line })}\n`);
    return evidenceErrors([entry], file);
  };
  const full = { 20: { sql_statements: 3, scanned_rows: 40 }, 14000: { sql_statements: 3, scanned_rows: 610 } };
  assert.deepEqual(errorsFor({ counts: full }), []);
  assert.deepEqual(errorsFor({}), [
    'py:routes/a.py#route: its test "test_route" recorded no count of sql_statements at 20',
  ]);
  assert.deepEqual(errorsFor({ counts: { ...full, 14000: { sql_statements: 3 } } }), [
    'py:routes/a.py#route: its test "test_route" recorded no count of scanned_rows at 14000',
  ]);
  assert.deepEqual(errorsFor({ counts: { ...full, 20: { sql_statements: '3', scanned_rows: 40 } } }), [
    'py:routes/a.py#route: its test "test_route" recorded no count of sql_statements at 20',
  ]);
  // A second, complete line of the same test proves it.
  fs.appendFileSync(file, `${JSON.stringify({ id: entry.id, test: entry.testIdentity, counts: full })}\n`);
  assert.deepEqual(evidenceErrors([entry], file), []);
  fs.rmSync(dir, { recursive: true, force: true });
});

test('a check-only stage fails the run without spawning anything', () => {
  const spawn = () => assert.fail('a check-only stage must not spawn');
  assert.equal(runCommands([[null, [], () => ['x: its test "t" did not measure x']]], spawn), 1);
  assert.equal(runCommands([[null, [], () => []]], spawn), 0);
});

test('python-evidence runs nothing and checks only the Python contracts against the recorded evidence', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'bounded-runner-python-evidence-'));
  const file = path.join(dir, 'evidence.jsonl');
  const identified = { interactions: registry.interactions.map(entry => ({ ...entry, testIdentity: `test_${entry.id}` })) };
  const commands = buildCommands({ registry: identified, python: 'py', reportDir: REPORTS, pythonEvidence: file });
  assert.deepEqual(commands.map(([command]) => command), [null]);
  assert.deepEqual(commands[0][2](), ['route: its test "test_route" did not measure route']);
  fs.writeFileSync(file, `${JSON.stringify({ id: 'route', test: 'test_route' })}\n`);
  assert.deepEqual(commands[0][2](), []);
});

test('node-only runs just the JavaScript contracts and checks only their evidence', () => {
  const commands = buildCommands({ registry, python: 'py', reportDir: REPORTS, nodeOnly: true });
  assert.deepEqual(commands.map(([command]) => command), [process.execPath, null]);
  assert.match(args(commands)[0], /^--test .*tests\/js\/runtime\/a\.test\.js$/);
  const evidence = path.join(REPORTS, 'bounded-interactions-evidence.jsonl');
  const errors = commands[1][2]();
  assert.ok(errors.every(error => !error.includes('route')), 'Python contracts are measured in the Python job');
  assert.ok(errors.some(error => error.includes('drag')), `missing JS evidence must still fail: ${errors.join('; ')}`);
  assert.equal(fs.existsSync(evidence), false);
});

test('node-evidence runs nothing and holds the complete suite\'s own reports to the node-only checks', () => {
  const identified = { interactions: registry.interactions.map(entry => ({ ...entry, testIdentity: `test ${entry.id}` })) };
  const check = (cases, evidence) => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'bounded-runner-node-evidence-'));
    const commands = buildCommands({ registry: identified, python: 'py', reportDir: REPORTS, nodeEvidence: dir });
    assert.deepEqual(commands.map(([command]) => command), [null]);
    if (cases) {
      // Two stages, two reports; a skip in a file no contract names is the suite's own business.
      const [contracts, guard] = [cases.filter(line => line.includes('a.test.js')), cases.filter(line => !line.includes('a.test.js'))];
      fs.writeFileSync(path.join(dir, 'node-tests-shared.xml'), `<testsuites>${contracts.join('')}</testsuites>`);
      fs.writeFileSync(path.join(dir, 'node-tests-alone.xml'), `<testsuites>${guard.join('')}
        <testcase classname="tests/js/other.test.js" name="windows only"><skipped type="skipped" message="x"/></testcase></testsuites>`);
    }
    fs.writeFileSync(path.join(dir, 'bounded-interactions-evidence.jsonl'), evidence.map(line => JSON.stringify(line)).join('\n'));
    return { dir, errors: commands[0][2]() };
  };
  const guards = ['discovery', 'registry', 'counter', 'seeded-defects'].map(name => `tests/js/bounded-interaction-${name}.test.js`)
    .concat('tests/js/run-bounded-interactions.test.js').map(file => `<testcase classname="${file}" name="guard"/>`);
  const contract = (name, body = '') => `<testcase classname="tests/js/runtime/a.test.js" name="${name}">${body}</testcase>`;
  const measured = [{ id: 'drag', test: 'test drag' }, { id: 'drag-twin', test: 'test drag-twin' }];
  const passing = [...guards, contract('test drag'), contract('test drag-twin')];

  assert.deepEqual(check(passing, measured).errors, []);
  assert.deepEqual(check([...guards, contract('test drag', '<skipped type="skipped" message="x"/>'), contract('test drag-twin')], measured).errors,
    ['node test "test drag" was skipped']);
  assert.deepEqual(check(passing, [measured[0], { id: 'drag', test: 'test drag-twin' }]).errors,
    ['drag-twin: its test "test drag-twin" did not measure drag-twin']);
  assert.deepEqual(check(passing.slice(1), measured).errors, ['tests/js/bounded-interaction-discovery.test.js did not run']);
  // The same title measured from another file does not prove a command naming this one.
  assert.deepEqual(check([...guards, contract('test drag'), '<testcase classname="tests/js/other.test.js" name="test drag-twin"/>'], measured).errors,
    ['drag-twin: its test "test drag-twin" did not run in the file its command names']);
  const missing = check(null, measured);
  assert.deepEqual(missing.errors, [`no Node suite report in ${missing.dir}`]);
});

test('the hosted gate keeps the stages\' JUnit files, so its tests\' times can be read from its artifact', () => {
  const reports = fs.mkdtempSync(path.join(os.tmpdir(), 'bounded-runner-reports-'));
  const kept = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'bounded-runner-kept-')), 'regression-gates', 'bounded-interactions');
  // The report names are the ones the stages write.
  const [nodeReport, pytestReport] = buildCommands({ registry, python: 'py', reportDir: reports })
    .flatMap(([, commandArgs]) => commandArgs).map(String)
    .flatMap(argument => argument.match(/bounded-interactions-(?:node|pytest)\.xml$/) ? [path.basename(argument.replace(/^.*=/, ''))] : []);
  assert.deepEqual([nodeReport, pytestReport], ['bounded-interactions-node.xml', 'bounded-interactions-pytest.xml']);
  fs.writeFileSync(path.join(reports, nodeReport), '<testsuites name="node"/>');
  fs.writeFileSync(path.join(reports, pytestReport), '<testsuites name="pytest"/>');
  fs.writeFileSync(path.join(reports, 'bounded-interaction-evidence.jsonl'), '{}');
  keepReports(reports, kept);
  assert.deepEqual(fs.readdirSync(kept).sort(), [nodeReport, pytestReport], 'the two JUnit files, and nothing else');
  assert.equal(fs.readFileSync(path.join(kept, pytestReport), 'utf8'), '<testsuites name="pytest"/>');
  // A stage that did not run left no report: nothing to keep, and no failure of its own.
  fs.rmSync(path.join(reports, pytestReport));
  keepReports(reports, path.join(kept, 'again'));
  assert.deepEqual(fs.readdirSync(path.join(kept, 'again')), [nodeReport]);
  keepReports(reports, null);
  for (const directory of [reports, path.dirname(path.dirname(kept))]) fs.rmSync(directory, { recursive: true, force: true });

  // The gate names a folder its results artifact already uploads.
  const gate = fs.readFileSync(path.join(__dirname, '../../scripts/run-regression-gate.ps1'), 'utf8').replace(/\r\n/g, '\n');
  assert.match(gate, /\$env:BOUNDED_INTERACTION_REPORTS = Join-Path \$repositoryRoot 'test-results\\regression-gates\\bounded-interactions'\n    Invoke-Checked \{ & npm run test:bounded-interactions \}/);
  const workflow = fs.readFileSync(path.join(__dirname, '../../.github/workflows/heavy-gates.yml'), 'utf8').replace(/\r\n/g, '\n');
  assert.match(workflow, /- name: Upload gate results\n(?: .*\n)*? {12}test-results\/regression-gates\n/);
});

// What the hosted gate takes over from a PR Gates run (scripts/ci/heavy-gate-proof.cjs accept).
const takenOver = (overrides = {}) => ({
  run: 100,
  tests: [{ test: 'tests/py/test_b.py::test_route', jobs: ['Python Tests: 1/8'] }],
  files: {},
  evidence: [{ id: 'route', test: 'test_route', counts: { 20: {}, 5000: {} }, job: 'Python Tests: 1/8' }],
  ...overrides,
});
const routeRegistry = {
  interactions: [
    { id: 'route', proof: 'contract', owners: [], entrypoints: [], testIdentity: 'test_route', budgets: { sql_statements: 3 },
      cardinalities: { small: 20, production: 5000 }, command: 'python -m pytest tests/py/test_b.py::test_route' },
    { id: 'other', proof: 'contract', owners: [], entrypoints: [], testIdentity: 'test_other', budgets: { sql_statements: 3 },
      cardinalities: { small: 20, production: 5000 }, command: 'python -m pytest tests/py/test_b.py::test_other' },
  ],
};
const counted = (id, name) => ({ id, test: name, counts: { 20: { sql_statements: 1 }, 5000: { sql_statements: 1 } } });

test('a test taken over from PR Gates is left out of pytest, and every other selection, the guard\'s own tests and the validation run', () => {
  const commands = buildCommands({ registry: routeRegistry, python: 'py', reportDir: REPORTS, takenOver: takenOver() });
  assert.equal(args(commands)[0], 'scripts/ci/validate-bounded-interactions.cjs');
  assert.match(args(commands)[1], /tests\/js\/bounded-interaction-seeded-defects\.test\.js/);
  assert.deepEqual(pytestOf(commands)[1].slice(5), [
    'tests/py/test_b.py::test_other', 'tests/py/test_bounded_interaction_counter.py', 'tests/py/test_bounded_interaction_discovery.py',
  ]);
  // A selected whole file runs the tests of it that were not taken over; without its list it runs whole.
  const whole = { interactions: [{ id: 'all-b', proof: 'contract', owners: [], entrypoints: [], command: 'python -m pytest tests/py/test_b.py' }] };
  const files = { 'tests/py/test_b.py': ['tests/py/test_b.py::test_route', 'tests/py/test_b.py::TestB::test_cap'] };
  const selected = proof => pytestOf(buildCommands({ registry: whole, reportDir: REPORTS, takenOver: proof }))[1].slice(5, 6);
  assert.deepEqual(selected(takenOver({ files })), ['tests/py/test_b.py::TestB::test_cap']);
  assert.deepEqual(selected(takenOver()), ['tests/py/test_b.py']);
  // The guard's own tests always run, whatever a proof lists.
  const guard = ['tests/py/test_bounded_interaction_counter.py', 'tests/py/test_bounded_interaction_discovery.py'];
  const everything = takenOver({ tests: [...takenOver().tests, { test: 'tests/py/test_b.py::test_other', jobs: [] }, ...guard.map(file => ({ test: file, jobs: [] }))] });
  assert.deepEqual(pytestOf(buildCommands({ registry: routeRegistry, reportDir: REPORTS, takenOver: everything }))[1].slice(5), guard);
});

test('the final check demands every contract, and reads a taken-over measurement exactly as one made here', (t) => {
  const reportDir = fs.mkdtempSync(path.join(os.tmpdir(), 'bounded-taken-'));
  t.after(() => fs.rmSync(reportDir, { recursive: true, force: true }));
  const write = lines => fs.writeFileSync(path.join(reportDir, 'bounded-interactions-evidence.jsonl'), lines.map(line => JSON.stringify(line)).join('\n'));
  const final = proof => buildCommands({ registry: routeRegistry, reportDir, takenOver: proof }).at(-1)[2]();
  write([counted('other', 'test_other')]);
  assert.deepEqual(final(takenOver({ evidence: [counted('route', 'test_route')] })), []);
  assert.match(final(takenOver()).join(), /route: its test "test_route" recorded no count of sql_statements at 20/);
  assert.match(final(takenOver({ evidence: [] })).join(), /route: its test "test_route" did not measure route/);
  // A line of a test that was not taken over proves nothing: its contract runs, and is measured, here.
  write([]);
  assert.match(final(takenOver({ evidence: [counted('route', 'test_route'), counted('other', 'test_other')] })).join(), /other: its test "test_other" did not measure other/);
});

test('the gate says how many contracts each side proved, naming those only PR Gates proved', () => {
  const lines = provenanceLines(routeRegistry.interactions, takenOver());
  assert.match(lines[0], /1 of 2 contracts measured here; 1 proven only by PR Gates run 100, in its layout of three test workers/);
  assert.deepEqual(lines.slice(1), ['  taken over from run 100, Python Tests: 1/8: route (tests/py/test_b.py::test_route)']);
});
