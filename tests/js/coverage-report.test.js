const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const test = require('node:test');
const { buildReport, toMarkdown } = require('../../scripts/ci/coverage-report.cjs');
const { CoverageMerger, applicationSources, sourceMatcher } = require('../../scripts/ci/v8-coverage.cjs');

const repoRoot = path.resolve(__dirname, '..', '..');
const FILE = 'music_app/static/js/sample.js';
const SOURCE = `// comment
function used(flag) {
  if (flag) {
    return 'yes';
  }
  return 'no';
}

function unused() {
  return 1;
}
`;
const range = (text, count) => ({ startOffset: SOURCE.indexOf(text), endOffset: SOURCE.indexOf(text) + text.length, count });
const run = branch => [
  { functionName: '', ranges: [{ startOffset: 0, endOffset: SOURCE.length, count: 1 }] },
  { functionName: 'used', ranges: [range(SOURCE.slice(SOURCE.indexOf('function used'), SOURCE.indexOf('\n\nfunction')), 1), range(branch, 0)] },
  { functionName: 'unused', ranges: [range('function unused() {\n  return 1;\n}', 0)] },
];

function scratch(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'coverage-report-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  return root;
}

test('a line covered by any test is covered, and an inner range overrides its function', () => {
  const merger = new CoverageMerger(new Map([[FILE, SOURCE], ['music_app/static/js/other.js', 'run();\n']]));
  merger.add(FILE, run("return 'no';"));
  // used, if, return yes, return no, unused, return 1: comments and closing braces do not count.
  const [first, other] = merger.summary();
  assert.deepEqual(first, { file: FILE, lines: 6, coveredLines: 3, functions: 2, coveredFunctions: 1, loaded: true });
  assert.deepEqual(other, { file: 'music_app/static/js/other.js', lines: 1, coveredLines: 0, functions: 0, coveredFunctions: 0, loaded: false });
  merger.add(FILE, run("return 'yes';"));
  assert.equal(merger.summary()[0].coveredLines, 4);
  merger.add('tests/js/not-an-application-file.js', []);
  assert.equal(merger.summary().length, 2);
});

test('the application sources leave out the generated bundle and vendored code', () => {
  const names = [...applicationSources().keys()];
  assert.ok(names.includes('music_app/static/js/button-component.js'));
  assert.deepEqual(names.filter(name => /vendor|runtime-bundle/.test(name)), []);
});

test('a script is recognised by its text, with the sourceURL line Playwright appends', () => {
  const fileOf = sourceMatcher(new Map([[FILE, SOURCE]]));
  assert.equal(fileOf(SOURCE), FILE);
  assert.equal(fileOf(`${SOURCE}\n//# sourceURL=C:\\repo\\sample.js`), FILE);
  assert.equal(fileOf(`${SOURCE}changed();`), undefined);
});

test('a Node run attributes an unnamed vm script to its application file', (t) => {
  const root = scratch(t);
  const file = 'music_app/static/js/runtime/alert-components.js';
  const env = { ...process.env, NODE_V8_COVERAGE: path.join(root, 'node') };
  const result = spawnSync(process.execPath, ['--require', './scripts/ci/node-coverage-preload.cjs', '-e', `
    const vm = require('node:vm');
    const source = require('node:fs').readFileSync(${JSON.stringify(file)}, 'utf8');
    try { vm.runInContext(source, vm.createContext({})); } catch {}`], { cwd: repoRoot, encoding: 'utf8', env, windowsHide: true });
  assert.equal(result.status, 0, result.stderr);
  const [suite] = buildReport({ node: path.join(root, 'node') });
  assert.deepEqual(suite.files.filter(({ loaded }) => loaded).map(entry => entry.file), [file]);
});

test('the report names each suite, the least covered files and those never loaded', (t) => {
  const root = scratch(t);
  for (const name of ['node', 'components']) fs.mkdirSync(path.join(root, name));
  fs.writeFileSync(path.join(root, 'components', 'page.json'), JSON.stringify([{ file: FILE, functions: run("return 'no';") }]));
  fs.writeFileSync(path.join(root, 'python.json'), JSON.stringify({
    files: { 'music_app\\app.py': { summary: { num_statements: 10, covered_lines: 9 } } },
  }));
  const sources = new Map([[FILE, SOURCE], ['music_app/static/js/other.js', 'run();\n']]);
  const suites = buildReport({ node: path.join(root, 'node'), components: path.join(root, 'components'), python: path.join(root, 'python.json') }, sources);
  const markdown = toMarkdown(suites);
  assert.match(markdown, /\| Node unit tests \| 2 \| 0 \| 0\.0% \(0 of 7\) \|/);
  assert.match(markdown, /\| Component tests \| 2 \| 1 \| 42\.9% \(3 of 7\) \|/);
  assert.match(markdown, /\| Python tests \| 1 \| 1 \| 90\.0% \(9 of 10\) \|/);
  assert.match(markdown, /### Node and component tests: most uncovered lines/);
  assert.doesNotMatch(markdown, /### Component tests/);
  assert.match(markdown, /\| music_app\/static\/js\/other\.js \| 1 \| never loaded \|/);
  assert.match(markdown, /Never loaded by these tests \(1\): music_app\/static\/js\/other\.js/);
});

test('coverage.py is installed only by the weekly report, never by a gating job', () => {
  const read = file => fs.readFileSync(path.join(repoRoot, file), 'utf8');
  assert.match(read('requirements-coverage.txt'), /^coverage==/m);
  for (const file of ['requirements.txt', 'requirements-runtime.txt']) assert.doesNotMatch(read(file), /^coverage\b/m);
  const workflows = path.join('.github', 'workflows');
  const users = fs.readdirSync(path.join(repoRoot, workflows))
    .filter(name => /requirements-coverage|\bcoverage[=>]=|-m coverage\b/.test(read(path.join(workflows, name))));
  assert.deepEqual(users.filter(name => name !== 'coverage.yml'), []);
});

test('the coverage workflow starts by hand or on its schedule only, and judges nothing', () => {
  const read = file => fs.readFileSync(path.join(repoRoot, file), 'utf8');
  const workflow = read('.github/workflows/coverage.yml');
  const triggers = /^on:\n((?: .*\n|\n)+)/m.exec(workflow.replaceAll('\r\n', '\n'))[1];
  assert.deepEqual(triggers.match(/^ {2}\w+(?=:)/gm).map(name => name.trim()), ['workflow_dispatch', 'schedule']);
  assert.match(workflow, /^permissions:\r?\n {2}contents: read\r?\n/m);
  assert.doesNotMatch(workflow, /secrets\.|fail[-_]under|--fail-under/);
  assert.doesNotMatch(`${read('tests/ci/coverage.ini')}${read('requirements-coverage.txt')}`, /fail_under/);
});

test('the Python measurement combines the data of every pytest worker and shard, with the tests PR Gates runs', () => {
  const read = file => fs.readFileSync(path.join(repoRoot, file), 'utf8');
  const workflow = read('.github/workflows/coverage.yml');
  assert.match(read('requirements-coverage.txt'), /^pytest-cov==\d/m);
  for (const file of ['requirements.txt', 'requirements-runtime.txt']) assert.doesNotMatch(read(file), /^pytest-cov\b/m);
  // pytest-cov gives each pytest-xdist worker a data file of its own; `parallel` keeps them apart.
  assert.match(read('tests/ci/coverage.ini'), /^parallel = true$/m);
  assert.match(workflow, /python -m pytest .*-n \$env:PYTEST_WORKERS --dist worksteal .*--cov --cov-config=tests\/ci\/coverage\.ini --cov-report= /);
  assert.match(workflow, /ALBUM_HAVEN_PYTEST_SHARD: \$\{\{ matrix\.shard \}\}\/\$\{\{ strategy\.job-total \}\}/);
  assert.match(workflow, /python -m coverage combine --rcfile=tests\/ci\/coverage\.ini /);
  // The per-test data stays a one-day hand-off between jobs; the kept report holds only summaries.
  assert.match(workflow, /name: python-coverage-data-\$\{\{ matrix\.shard \}\}\r?\n(?: {10}.*\r?\n)*? {10}retention-days: 1\r?\n/);
  assert.match(workflow, /scripts\/ci\/python_test_contexts\.py --data /);
});
