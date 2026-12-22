const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const test = require('node:test');
const { WALL_CLOCK_TESTS, discoverNodeTestFiles, planStages, runNodeTests } = require('../../scripts/ci/run-node-tests.cjs');
const { windowsNodeTests } = require('../../scripts/ci/windows-node-tests.cjs');

const repoRoot = path.resolve(__dirname, '..', '..');
const read = file => fs.readFileSync(path.join(repoRoot, file), 'utf8');
const allFiles = discoverNodeTestFiles(repoRoot);

function run(options, statuses = []) {
  const calls = [];
  const status = runNodeTests(repoRoot, {
    ...options,
    spawnSyncFn(executable, args, { cwd, env }) {
      calls.push({ executable, args, cwd, env });
      return { status: statuses[calls.length - 1] ?? 0 };
    },
  });
  return { status, calls, files: calls.flatMap(({ args }) => args.filter(argument => argument.endsWith('.test.js'))) };
}

test('the complete suite runs every test file under tests/js exactly once, whatever the concurrency', () => {
  assert.equal(JSON.parse(read('package.json')).scripts['test:js:all'], 'node scripts/ci/run-node-tests.cjs');
  const onDisk = fs.readdirSync(path.join(repoRoot, 'tests', 'js'), { recursive: true })
    .map(name => `tests/js/${name.replaceAll('\\', '/')}`).filter(name => name.endsWith('.test.js')).sort();
  assert.deepEqual(allFiles, onDisk);

  const serial = run({ concurrency: 1 });
  assert.equal(serial.status, 0);
  assert.equal(serial.calls.length, 1);
  assert.equal(serial.calls[0].executable, process.execPath);
  assert.equal(serial.calls[0].cwd, repoRoot);
  assert.deepEqual(serial.calls[0].args, ['--test', '--test-concurrency=1', ...allFiles]);

  const shared = run({ concurrency: 3 });
  assert.deepEqual(shared.calls.map(({ args }) => args[1]), ['--test-concurrency=3', '--test-concurrency=1']);
  assert.deepEqual(shared.files.toSorted(), allFiles);
  assert.deepEqual(shared.calls[1].args.slice(2), WALL_CLOCK_TESTS);
});

test('a failed stage still runs the next one and fails the suite', () => {
  const { status, calls } = run({ concurrency: 3 }, [1, 0]);
  assert.equal(calls.length, 2);
  assert.equal(status, 1);
  assert.equal(run({ concurrency: 3 }, [0, 7]).status, 7);
  assert.throws(() => runNodeTests(repoRoot, { spawnSyncFn: () => ({ status: null, signal: 'SIGTERM' }) }), /terminated by SIGTERM/);
});

test('every test that limits real elapsed time runs alone', () => {
  const limitsElapsedTime = /(Date|performance)\.now\(\) - \w+ <=? ?\d/;
  assert.deepEqual(allFiles.filter(file => limitsElapsedTime.test(read(file))), WALL_CLOCK_TESTS);
  assert.deepEqual(planStages(['a.test.js'], 3).map(({ name }) => name), ['shared'], 'an empty stage starts nothing');
});

test('reports record each stage, the test file of every result and which test measured which interaction', (t) => {
  const reports = fs.mkdtempSync(path.join(os.tmpdir(), 'node-test-reports-'));
  t.after(() => fs.rmSync(reports, { recursive: true, force: true }));
  const { calls } = run({ concurrency: 3, reportDir: reports });
  assert.deepEqual(calls.map(({ args }) => path.basename(args.find(argument => argument.endsWith('.xml')))),
    ['node-tests-shared.xml', 'node-tests-alone.xml']);
  for (const { args, env } of calls) {
    assert.equal(args[args.indexOf('--require') + 1], './tests/js/helpers/bounded-interaction-evidence.js');
    assert.equal(env.BOUNDED_INTERACTION_EVIDENCE, path.join(reports, 'bounded-interactions-evidence.jsonl'));
  }

  const suite = path.join(reports, 'sample.test.js');
  fs.writeFileSync(suite, `const test = require('node:test');
    test('passes', () => {});
    test('skips', { skip: 'not here' }, () => {});
    test('later', { todo: true }, () => {});
    test('parent <1>', async (t) => { await t.test('child', () => { throw new Error('bad "value"\\nsecond line'); }); });`);
  const crash = path.join(reports, 'crash.test.js');
  fs.writeFileSync(crash, "throw new Error('no test ran');");
  const env = { ...process.env };
  delete env.NODE_TEST_CONTEXT;
  const { stdout } = spawnSync(process.execPath, ['--test', '--test-reporter=./scripts/ci/node-test-reporter.cjs', crash, suite], {
    cwd: repoRoot, encoding: 'utf8', env, windowsHide: true,
  });
  const file = path.relative(repoRoot, suite).replaceAll('\\', '/');
  const cases = [...stdout.matchAll(/<testcase classname="([^"]*)" name="([^"]*)" time="[\d.]+"(?:\/>|>(<\w+ (?:type|message)="[^"]*")?)/g)]
    .map(([, classname, name, body]) => [classname === file ? 'sample' : path.posix.basename(classname), name, body]);
  assert.deepEqual(cases.slice(1), [
    ['sample', 'passes', undefined],
    ['sample', 'skips', '<skipped type="skipped"'],
    ['sample', 'later', '<skipped type="todo"'],
    ['sample', 'parent &lt;1&gt; &gt; child', '<failure message="bad &quot;value&quot;&#10;second line"'],
  ]);
  assert.deepEqual(cases[0].slice(0, 2), ['crash.test.js', '(file)']);
  assert.match(cases[0][2], /^<failure /);
});

test('coverage is recorded only when asked for', () => {
  const plain = run({ concurrency: 1 }).calls[0];
  assert.ok(!plain.args.includes('./scripts/ci/node-coverage-preload.cjs'));
  assert.equal(plain.env.NODE_V8_COVERAGE, process.env.NODE_V8_COVERAGE);
  const measured = run({ concurrency: 1, coverageDir: 'coverage-data' }).calls[0];
  assert.equal(measured.args[measured.args.indexOf('--require') + 1], './scripts/ci/node-coverage-preload.cjs');
  assert.equal(measured.env.NODE_V8_COVERAGE, 'coverage-data');
});

test('Windows repeats every test the portable job skips and every one that depends on Windows', () => {
  const selected = windowsNodeTests(repoRoot, allFiles);
  const names = selected.map(({ file }) => file);
  assert.deepEqual(run({ windows: true, concurrency: 1 }).files, names);
  // Only Windows can run these, so a rule that missed one would leave it running nowhere.
  const windowsOnly = allFiles.filter(file => /process\.platform !== 'win32'/.test(read(file)));
  assert.ok(windowsOnly.length > 0);
  assert.deepEqual(windowsOnly.filter(file => !names.includes(file)), []);
  assert.ok(names.length < allFiles.length / 2, 'the Windows job repeats a minority of the suite');
});

test('the Windows rule follows imports and named scripts into Node code but not into browser code', (t) => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'windows-node-tests-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const files = {
    'tests/js/pure.test.js': "require('../../music_app/static/js/player.js'); const folder = 'C:/Music';",
    'tests/js/direct.test.js': "require('node:child_process');",
    'tests/js/indirect.test.js': "const { run } = require('./helpers/first');",
    'tests/js/named.test.js': "require(path.join(repoRoot, 'scripts', 'third.cjs'));",
    'scripts/third.cjs': "fs.writeFileSync('out', '');",
    'tests/js/helpers/first.js': "module.exports = require('../../../scripts/second.cjs');",
    'scripts/second.cjs': "require('../tests/js/helpers/first'); module.exports.separator = path.sep;",
    'music_app/static/js/player.js': "const hint = 'Windows PowerShell';",
  };
  for (const [name, source] of Object.entries(files)) {
    fs.mkdirSync(path.dirname(path.join(root, name)), { recursive: true });
    fs.writeFileSync(path.join(root, name), source);
  }
  assert.deepEqual(windowsNodeTests(root, discoverNodeTestFiles(root)), [
    { file: 'tests/js/direct.test.js', reasons: { processes: 'tests/js/direct.test.js' } },
    { file: 'tests/js/indirect.test.js', reasons: { 'native paths': 'scripts/second.cjs' } },
    { file: 'tests/js/named.test.js', reasons: { 'real files': 'scripts/third.cjs' } },
  ]);
});
