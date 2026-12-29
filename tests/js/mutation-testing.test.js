const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const test = require('node:test');
const { ignorePatterns, strykerConfig, summarize, toMarkdown } = require('../../scripts/ci/mutation-javascript.cjs');

// The manual Mutation Testing workflow (P9-TESTARCH-005): a report, never a gate.
const repoRoot = path.resolve(__dirname, '..', '..');
const read = file => fs.readFileSync(path.join(repoRoot, file), 'utf8').replaceAll('\r\n', '\n');
const OWNER = {
  id: 'sample', name: 'Sample',
  javascript: { source: 'music_app/static/js/runtime/sample.js', tests: ['tests/js/runtime/sample.test.js', 'tests/js/runtime/other.test.js'] },
};

test('the workflow starts by hand only, holds no secret and bounds every job within the hour', () => {
  const workflow = read('.github/workflows/mutation-testing.yml');
  const triggers = /^on:\n((?: .*\n|\n)+)/m.exec(workflow)[1];
  assert.deepEqual(triggers.match(/^ {2}\w+(?=:)/gm).map(name => name.trim()), ['workflow_dispatch']);
  assert.match(workflow, /^permissions:\n {2}contents: read\n/m);
  assert.doesNotMatch(workflow, /secrets\.|github\.token|pull_request|schedule:/);
  const jobs = workflow.slice(workflow.indexOf('\njobs:')).match(/^ {2}\w+:$/gm);
  const timeouts = workflow.match(/^ {4}timeout-minutes: (\d+)$/gm).map(line => Number(line.split(': ')[1]));
  assert.equal(timeouts.length, jobs.length);
  assert.ok(Math.max(...timeouts) <= 50, `${timeouts}`);
  // The longest path: the owner list, the slowest mutation job, then the report.
  assert.ok(5 + Math.max(...timeouts) + 5 <= 60);
});

test('the mutation tools are pinned and installed by this workflow alone', () => {
  const tool = JSON.parse(read('tests/ci/mutation/package.json'));
  assert.match(tool.dependencies['@stryker-mutator/core'], /^\d+\.\d+\.\d+$/);
  const lock = JSON.parse(read('tests/ci/mutation/package-lock.json'));
  assert.equal(lock.packages['node_modules/@stryker-mutator/core'].version, tool.dependencies['@stryker-mutator/core']);
  assert.match(read('requirements-mutation.txt'), /^cosmic-ray==\d/m);
  assert.doesNotMatch(read('package.json'), /stryker/i);
  for (const file of ['requirements.txt', 'requirements-runtime.txt', 'requirements-coverage.txt']) assert.doesNotMatch(read(file), /cosmic-ray/);
  const workflows = fs.readdirSync(path.join(repoRoot, '.github', 'workflows'))
    .filter(name => /requirements-mutation|tests\/ci\/mutation|mutation-(?:javascript|vm-preload)|mutation_python/.test(read(`.github/workflows/${name}`)));
  assert.deepEqual(workflows, ['mutation-testing.yml']);
});

test('Stryker copies only what the owners\' tests read, mutates one source and never fails on a score', () => {
  assert.deepEqual(ignorePatterns(['music_app/static', 'tests/js', 'package.json']), [
    '/*', '!/music_app', '!/tests', '!/package.json', '/music_app/*', '!/music_app/static', '/tests/*', '!/tests/js',
  ]);
  const config = strykerConfig(OWNER, path.join('out', 'dir'), 3);
  assert.deepEqual(config.mutate, [OWNER.javascript.source]);
  assert.equal(config.commandRunner.command,
    'node --require ./scripts/ci/mutation-vm-preload.cjs --test tests/js/runtime/sample.test.js tests/js/runtime/other.test.js');
  assert.equal(config.thresholds.break, null);
  assert.equal(config.concurrency, 3);
  assert.equal(config.jsonReporter.fileName, path.join('out', 'dir', 'mutation-javascript-sample.json'));
});

test('the summary scores judged mutants and lists the survivors by line', () => {
  const mutant = (status, line) => ({ status, mutatorName: 'ConditionalExpression', replacement: 'true', location: { start: { line, column: 1 } } });
  const summary = summarize(OWNER, { files: { [OWNER.javascript.source]: {
    mutants: [mutant('Killed', 3), mutant('Timeout', 4), mutant('Survived', 9), mutant('NoCoverage', 5), mutant('RuntimeError', 6)],
  } } });
  assert.deepEqual([summary.mutants, summary.killed, summary.survived, summary.invalid, summary.score], [5, 2, 2, 1, 50]);
  assert.deepEqual(summary.survivors.map(({ line }) => line), [5, 9]);
  const markdown = toMarkdown(summary);
  assert.match(markdown, /## Mutation testing: Sample \(JavaScript\)/);
  assert.match(markdown, /\| 5 \| 2 \| 2 \| 1 \| 50% \|/);
  assert.match(markdown, /\| 9 \| ConditionalExpression \|/);
});

test('an owner whose tests are not dedicated to its source says so above its score', () => {
  const { ownersNamed } = require('../../scripts/ci/mutation-javascript.cjs');
  const borrowed = { ...OWNER, javascript: { ...OWNER.javascript, note: 'No test file is dedicated to this source.' } };
  const markdown = toMarkdown(summarize(borrowed, { files: {} }));
  assert.ok(markdown.indexOf('No test file is dedicated to this source.') < markdown.indexOf('| Mutants found |'));
  assert.doesNotMatch(toMarkdown(summarize(OWNER, { files: {} })), /dedicated/);
  // Gallery projection and Search borrow tests written for other behaviour.
  for (const id of ['gallery-projection', 'search']) assert.match(ownersNamed(id)[0].javascript.note, /^No test file is dedicated to this source\./);
});

test('a script in a vm context of its own sees the active mutant, and the context lists no new global', () => {
  // What Stryker's instrumented source does first: find its namespace on the global it runs in.
  const probe = `
    const vm = require('node:vm');
    const read = "(function () { var g = new Function('return this')(); var ns = g.__stryker__ || {}; return ns.activeMutant; })()";
    const made = { existing: 1 };
    vm.createContext(made);
    const script = new vm.Script(read);
    console.log(JSON.stringify([
      vm.runInContext(read, made), Object.keys(made), vm.runInNewContext(read, {}), script.runInNewContext({}),
      script.runInContext(vm.createContext({})), vm.runInNewContext(read), script.runInNewContext(),
    ]));`;
  const run = env => spawnSync(process.execPath, ['--require', './scripts/ci/mutation-vm-preload.cjs', '-e', probe],
    { cwd: repoRoot, encoding: 'utf8', env: { ...process.env, ...env }, windowsHide: true });
  const active = run({ __STRYKER_ACTIVE_MUTANT__: '7' });
  assert.equal(active.status, 0, active.stderr);
  assert.deepEqual(JSON.parse(active.stdout), ['7', ['existing'], '7', '7', '7', '7', '7']);
  const { __STRYKER_ACTIVE_MUTANT__: _, ...environment } = process.env;
  const idle = spawnSync(process.execPath, ['--require', './scripts/ci/mutation-vm-preload.cjs', '-e', probe],
    { cwd: repoRoot, encoding: 'utf8', env: environment, windowsHide: true });
  assert.deepEqual(JSON.parse(idle.stdout).filter(value => typeof value === 'string'), []);
});
