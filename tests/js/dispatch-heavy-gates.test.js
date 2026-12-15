const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const {
  MAX_ACTIVE_HEAVY_RUNS, GATES, RUNS_ENDPOINT, buildSelection, selectFocusedCases, runName, main,
} = require('../../scripts/ci/dispatch-heavy-gates.cjs');

const SHA = '0123456789abcdef0123456789abcdef01234567';
const workflow = fs.readFileSync(path.resolve(__dirname, '../../.github/workflows/heavy-gates.yml'), 'utf8')
  .replace(/\r\n/g, '\n');

function fakeGh(runs) {
  const calls = [];
  const gh = (args) => {
    calls.push(args);
    return args.includes('POST') ? '' : JSON.stringify(runs);
  };
  return { gh, calls };
}

const TITLES = [
  'FTC-SEARCH-NAV-002 keeps every projected family artist in the tree',
  'FTC-SEARCH-NAV-002, FTC-SEARCH-NAV-003, and FTC-SEARCH-NAV-026 keep one-family search narrow',
  'FTC-SEARCH-NAV-0021 is another case',
  'FTC-TAGS-015 saves tags',
];

function run(argv, runs = [], approvedTitles = () => TITLES) {
  const { gh, calls } = fakeGh(runs);
  const lines = [];
  const exitCode = main(argv, { gh, resolveCommit: () => SHA, log: (line) => lines.push(line), approvedTitles });
  return { exitCode, calls, output: lines.join('\n') };
}

function activeRun(status, selection) {
  return { status, display_title: runName(buildSelection({ ref: SHA, ...selection })), html_url: `https://example.test/${status}` };
}

test('every gate, case and target for one commit goes into one ordered, deduplicated selection', () => {
  const selection = buildSelection({
    ref: SHA,
    gates: ['edit-tags,search', ' search '],
    cases: ['FTC-TAGS-015, FTC-ART-002', 'FTC-TAGS-015'],
    targets: ['search-browse'],
  });
  assert.deepEqual(selection, {
    ref: SHA,
    gates: ['search', 'edit-tags', 'focused'],
    cases: ['FTC-ART-002', 'FTC-TAGS-015'],
    targets: ['search-browse'],
  });
  assert.equal(runName(selection),
    `Heavy gates ["search","edit-tags","focused"] on ${SHA} cases FTC-ART-002,FTC-TAGS-015 targets search-browse`);
});

test('a selection the workflow would reject is refused before any API call', () => {
  for (const argv of [
    ['--ref', 'main', '--gates', 'serach'],
    ['--ref', 'main', '--gates', 'focused'],
    ['--ref', 'main'],
    ['--gates', 'search'],
  ]) {
    const { gh, calls } = fakeGh([]);
    assert.throws(() => main(argv, { gh, resolveCommit: () => SHA, log: () => {} }));
    assert.equal(calls.length, 0, argv.join(' '));
  }
});

test('a dispatch reads the run list once and posts one run pinned to the resolved commit', () => {
  const { exitCode, calls } = run(['--ref', 'my-branch', '--gates', 'search', '--cases', 'FTC-TAGS-015', '--workflow-ref', 'feature']);
  assert.equal(exitCode, 0);
  assert.equal(calls.length, 2);
  assert.deepEqual(calls[0].slice(0, 2), ['api', RUNS_ENDPOINT]);
  assert.match(RUNS_ENDPOINT, /per_page=100$/);
  assert.deepEqual(calls[1], [
    'api', '--method', 'POST', 'repos/{owner}/{repo}/actions/workflows/heavy-gates.yml/dispatches',
    '-f', 'ref=feature',
    '-f', `inputs[ref]=${SHA}`,
    '-f', 'inputs[gates]=["search","focused"]',
    '-f', 'inputs[cases]=FTC-TAGS-015',
    '-f', 'inputs[targets]=',
  ]);
});

test('a queued or in-progress run with the same run-name is a duplicate and is refused', () => {
  for (const status of ['queued', 'in_progress']) {
    const { exitCode, calls, output } = run(['--ref', SHA, '--gates', 'search'], [activeRun(status, { gates: ['search'] })]);
    assert.equal(exitCode, 1);
    assert.equal(calls.length, 1, 'a refusal spends only the one read');
    assert.match(output, new RegExp(`Already ${status}`));
  }
  const finished = { ...activeRun('completed', { gates: ['search'] }) };
  const otherSelection = activeRun('queued', { gates: ['search', 'edit-tags'] });
  assert.equal(run(['--ref', SHA, '--gates', 'search'], [finished, otherSelection]).exitCode, 0);
});

test(`at most ${MAX_ACTIVE_HEAVY_RUNS} heavy runs are queued or running account-wide`, () => {
  assert.equal(MAX_ACTIVE_HEAVY_RUNS, 4, 'K is the owner-approved 4 (2026-12-05)');
  const others = (count) => Array.from({ length: count }, (_, index) => activeRun(index % 2 ? 'queued' : 'in_progress', { cases: [`FTC-X-${index}`] }));
  const belowCap = run(['--ref', SHA, '--gates', 'html-reload'], [...others(MAX_ACTIVE_HEAVY_RUNS - 1), activeRun('completed', { gates: ['search'] })]);
  assert.equal(belowCap.exitCode, 0);
  const atCap = run(['--ref', SHA, '--gates', 'html-reload'], others(MAX_ACTIVE_HEAVY_RUNS));
  assert.equal(atCap.exitCode, 1);
  assert.equal(atCap.calls.length, 1);
  assert.match(atCap.output, /4 heavy runs are queued or running \(limit 4\)/);
});

test('a dry run reads the run list but never dispatches', () => {
  const { exitCode, calls, output } = run(['--ref', SHA, '--gates', 'search', '--dry-run']);
  assert.equal(exitCode, 0);
  assert.equal(calls.length, 1);
  assert.match(output, /Dry run/);
});

test('the workflow names each run exactly as the helper does, so duplicates are found', () => {
  assert.match(workflow, /^run-name: "Heavy gates \$\{\{ inputs\.gates \}\} on \$\{\{ inputs\.ref \}\}\$\{\{ inputs\.cases != '' && format\(' cases \{0\}', inputs\.cases\) \|\| '' \}\}\$\{\{ inputs\.targets != '' && format\(' targets \{0\}', inputs\.targets\) \|\| '' \}\}"$/m);
});

test('the gate job validates the selection first and no plan job takes a runner slot', () => {
  assert.doesNotMatch(workflow, /^ {2}plan:/m);
  assert.match(workflow, /gate: \$\{\{ fromJSON\(inputs\.gates\) \}\}/);
  const steps = workflow.slice(workflow.indexOf('    steps:\n'));
  assert.ok(steps.startsWith('    steps:\n      # Every leg checks the whole selection'), 'validation is the first step');
  assert.match(steps, /^ {6}- name: Validate gate selection/m);
});

function validationScript() {
  const start = workflow.indexOf('      - name: Validate gate selection\n');
  const body = workflow.slice(start).split("node -e '\n")[1].split("\n          '\n")[0];
  return body.split('\n').map((line) => line.slice(12)).join('\n');
}

test('the workflow validator accepts what the helper dispatches and rejects the rest', () => {
  const script = validationScript();
  assert.match(script, new RegExp(`const allowed = ${JSON.stringify(GATES).replace(/[[\]]/g, '\\$&').replace(/,/g, ', ')};`));
  const validate = (gates, cases = '', targets = '') => spawnSync(process.execPath, ['-e', script], {
    env: { ...process.env, GATES: gates, CASES: cases, TARGETS: targets }, encoding: 'utf8',
  }).status;
  assert.equal(validate('["search","edit-tags"]'), 0);
  assert.equal(validate('["focused"]', 'FTC-TAGS-015'), 0);
  assert.equal(validate('["search","focused"]', '', 'search-browse'), 0);
  assert.notEqual(validate('search'), 0, 'comma-separated gates are no longer accepted');
  assert.notEqual(validate('[]'), 0);
  assert.notEqual(validate('["serach"]'), 0);
  assert.notEqual(validate('["search","search"]'), 0);
  assert.notEqual(validate('["focused"]'), 0);
  assert.notEqual(validate('["search"]', 'FTC-TAGS-015'), 0);
});

test('a case id selects every title that carries it, also one naming several ids', () => {
  assert.deepEqual(selectFocusedCases('FTC-SEARCH-NAV-002', TITLES), TITLES.slice(0, 2));
  assert.deepEqual(selectFocusedCases('FTC-SEARCH-NAV-026', TITLES), [TITLES[1]]);
  assert.deepEqual(selectFocusedCases('FTC-SEARCH-NAV-00', TITLES), []);
  assert.deepEqual(selectFocusedCases('FTC-TAGS-015 saves', TITLES), [TITLES[3]]);
  assert.deepEqual(selectFocusedCases(TITLES[3], TITLES), [TITLES[3]]);
});

test('a comma inside a title splits it, and the pieces are refused before any API call', () => {
  const { gh, calls } = fakeGh([]);
  assert.throws(
    () => main(['--ref', SHA, '--cases', TITLES[1]], { gh, resolveCommit: () => SHA, log: () => {}, approvedTitles: () => TITLES }),
    /No approved functional case matches: and FTC-SEARCH-NAV-026 keep one-family search narrow\. .*name its case id/,
  );
  assert.equal(calls.length, 0);
  assert.equal(run(['--ref', SHA, '--cases', 'FTC-SEARCH-NAV-003,tests/py/test_x.py::test_y', '--dry-run']).exitCode, 0);
});

test('the gate runner selects focused cases by the same rule as the helper', () => {
  const runner = fs.readFileSync(path.resolve(__dirname, '../../scripts/run-regression-gate.ps1'), 'utf8');
  assert.match(runner, /\$selector -cmatch '\^FTC-\[A-Z0-9\]\+\(\?:-\[A-Z0-9\]\+\)\*\$'/);
  assert.match(runner, /"\(\?:\^\|\[\^A-Z0-9-\]\)\$\(\[regex\]::Escape\(\$selector\)\)\(\?:\$\|\[\^A-Z0-9-\]\)"/);
  assert.match(runner, /\$_\.Title\.StartsWith\("\$selector ", \[StringComparison\]::Ordinal\)/);
});
