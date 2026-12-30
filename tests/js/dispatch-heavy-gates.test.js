const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const {
  MAX_ACTIVE_HEAVY_JOBS, GATES, MAX_REPEAT, RUNS_ENDPOINT, buildSelection, selectFocusedCases, runName, workflowInputs, decide, main,
} = require('../../scripts/ci/dispatch-heavy-gates.cjs');
const { gateJobs: sumGateJobs } = require('../../scripts/ci/heavy-gate-parts.cjs');

// The lanes of the split gates as planned on the day the split was made; the helper plans them from the registry.
const gateJobs = (gates) => sumGateJobs(gates, (gate) => ({ search: 9, 'problematic-files': 3, 'edit-tags': 14 })[gate]);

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
  const exitCode = main(argv, { gh, resolveCommit: () => SHA, log: (line) => lines.push(line), approvedTitles, gateJobs });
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
    repeat: 1,
    installed: '',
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
    ['--ref', 'main', '--gates', 'search', '--repeat', '3'],
    ['--ref', 'main', '--cases', 'FTC-TAGS-015', '--repeat', '0'],
    ['--ref', 'main', '--cases', 'FTC-TAGS-015', '--repeat', String(MAX_REPEAT + 1)],
    ['--ref', 'main', '--cases', 'FTC-TAGS-015', '--repeat', 'two'],
    ['--ref', 'main', '--cases', 'FTC-TAGS-015', '--installed', 'android/stable/13'],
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

// A focused run's concurrency group holds its own run id, so GitHub never queues two identical focused runs behind
// each other: this refusal is their only guard.
test('a focused duplicate that is still queued or running is refused', () => {
  for (const status of ['queued', 'in_progress']) {
    const { exitCode, calls, output } = run(['--ref', SHA, '--gates', 'focused', '--cases', 'FTC-TAGS-015', '--repeat', '5'],
      [activeRun(status, { gates: ['focused'], cases: ['FTC-TAGS-015'], repeat: 5 })]);
    assert.equal(exitCode, 1);
    assert.equal(calls.length, 1, 'a refusal spends only the one read');
    assert.match(output, new RegExp(`Already ${status}`));
  }
});

test('a duplicate is found when GitHub shows its run-name cut at 512 characters', () => {
  // Run 51390577131's title came back as its first 509 characters and "...".
  const cases = Array.from({ length: 12 }, (_, index) => `tests/py/test_problematic_files_scanned_rows_postgres.py::test_live_detail_${index}_reads_by_key`);
  const shown = (name) => (name.length > 512 ? `${name.slice(0, 509)}...` : name);
  const long = activeRun('queued', { gates: ['focused'], cases });
  assert.ok(long.display_title.length > 512);
  const { exitCode, output } = run(['--ref', SHA, '--gates', 'focused', '--cases', cases.join(',')],
    [{ ...long, display_title: shown(long.display_title) }], () => cases);
  assert.equal(exitCode, 1);
  assert.match(output, /Already queued/);
});

// The workflow's concurrency group, as GitHub evaluates it before any job exists: under 400 characters or the
// run fails at once with no job ("Concurrency group name must be less than 400 characters", run 51432752078).
test('the concurrency group stays under 400 characters for every selection, a focused run by its own run id', () => {
  assert.match(workflow, /^concurrency:\n  group: heavy-gates-\$\{\{ inputs\.ref \}\}-\$\{\{ inputs\.gates \}\}-\$\{\{ inputs\.repeat \}\}-\$\{\{ inputs\.installed \}\}\$\{\{ \(inputs\.cases != '' \|\| inputs\.targets != '' \|\| inputs\.plan_job != ''\) && format\('-run-\{0\}', github\.run_id\) \|\| '' \}\}\n/m);
  const group = (inputs, runId) => `heavy-gates-${inputs.ref}-${inputs.gates}-${inputs.repeat || '1'}-${inputs.installed || ''}`
    + (inputs.cases || inputs.targets || inputs.plan_job ? `-run-${runId}` : '');
  const cases = Array.from({ length: 40 }, (_, index) => `tests/py/test_route_library_sql_scans_postgres.py::test_route_reads_${index}_by_key`);
  const widest = [
    buildSelection({ ref: SHA, gates: GATES.filter((gate) => gate !== 'focused'), repeat: MAX_REPEAT, installed: SHA }),
    buildSelection({ ref: SHA, gates: ['focused'], cases, targets: ['artist-family', 'search-browse'], repeat: MAX_REPEAT }),
  ];
  for (const selection of widest) {
    assert.ok(group(workflowInputs(selection), '99999999999').length < 400, group(workflowInputs(selection), '99999999999'));
  }
});

test(`the queued and running heavy runs hold at most ${MAX_ACTIVE_HEAVY_JOBS} runner slots account-wide, counted in jobs`, () => {
  assert.equal(MAX_ACTIVE_HEAVY_JOBS, 30);
  const OTHER = 'f'.repeat(40);
  const all = ['search', 'problematic-files', 'html-reload', 'edit-tags', 'bounded-interactions'];
  const full = { status: 'in_progress', display_title: runName(buildSelection({ ref: OTHER, gates: all })), html_url: 'https://example.test/full' };
  const focused = (count) => Array.from({ length: count }, (_, index) => activeRun(index % 2 ? 'queued' : 'in_progress', { cases: [`FTC-X-${index}`] }));

  // One full five-gate run holds 26 slots: 4 more jobs fit, a second split gate does not.
  const fits = run(['--ref', SHA, '--gates', 'html-reload,bounded-interactions', '--cases', 'FTC-TAGS-015'], [...focused(1), full, activeRun('completed', { gates: ['search'] })]);
  assert.equal(fits.exitCode, 0);
  assert.match(fits.output, /It asks for 3 jobs; the heavy runs then hold 30 of 30\./);
  const over = run(['--ref', SHA, '--gates', 'problematic-files'], [...focused(1), full]);
  assert.equal(over.exitCode, 1);
  assert.equal(over.calls.length, 1, 'a refusal costs the one read');
  assert.match(over.output, /This run asks for 4 jobs and the queued and running heavy runs hold 27 \(limit 30\); wait for one to finish:/);
  assert.match(over.output, /in_progress 26 jobs Heavy gates \["search","problematic-files","html-reload","edit-tags","bounded-interactions"\] on f{40} https:\/\/example\.test\/full/);

  // Many focused runs are one job each; a run whose name does not hold its gates counts as one full gate.
  assert.equal(run(['--ref', SHA, '--gates', 'html-reload'], focused(29)).exitCode, 0);
  assert.equal(run(['--ref', SHA, '--gates', 'html-reload'], focused(30)).exitCode, 1);
  const unnamed = [{ status: 'queued', display_title: 'Heavy Regression Gates', html_url: 'https://example.test/unnamed' }];
  assert.match(decide(buildSelection({ ref: SHA, gates: ['html-reload'] }), unnamed, { gateJobs }).reason, /then hold 11 of 30/);
  // A dry run prints the count too, so a dispatch can be sized before it is made.
  assert.match(run(['--ref', SHA, '--gates', all.join(','), '--dry-run']).output, /It asks for 26 jobs; the heavy runs then hold 26 of 30\./);
});

// Run 52456665319: created while GitHub answered with server errors, refused by both cancel calls, and set up only after
// about 45 minutes.
test('a run GitHub has not set up holds no place, once it is old enough and until GitHub itself reports a job', () => {
  const minutesAgo = (minutes) => new Date(Date.now() - minutes * 60_000).toISOString();
  const notSetUp = { id: 700, status: 'queued', created_at: minutesAgo(11), display_title: 'Heavy Regression Gates', html_url: 'https://example.test/700' };
  const jobsCall = 'repos/{owner}/{repo}/actions/runs/700/jobs?per_page=1';
  const dispatch = (listed, jobs, argv = ['--gates', 'html-reload']) => {
    const calls = [];
    const lines = [];
    const gh = (args) => {
      calls.push(args[1]);
      if (args.includes('POST')) return '';
      if (args[1] === RUNS_ENDPOINT) return JSON.stringify([listed]);
      if (args[1].includes('/jobs')) return jobs();
      return '[]';
    };
    main(['--ref', SHA, '--dry-run', ...argv], { gh, resolveCommit: () => SHA, log: (line) => lines.push(line), approvedTitles: () => TITLES, gateJobs });
    return { asked: calls.filter((endpoint) => endpoint.includes('/jobs')), output: lines.join('\n') };
  };
  const noJob = () => '0\n';
  const counted = /the heavy runs then hold 11 of 30/;

  const waiting = dispatch(notSetUp, noJob);
  assert.deepEqual(waiting.asked, [jobsCall], 'one question for the one such run');
  assert.match(waiting.output, /the heavy runs then hold 1 of 30/);

  // Just created, set up late, or unanswered: it counts as before.
  const young = dispatch({ ...notSetUp, created_at: minutesAgo(5) }, noJob);
  assert.deepEqual(young.asked, []);
  assert.match(young.output, counted);
  assert.match(dispatch(notSetUp, () => '1\n').output, counted);
  assert.match(dispatch(notSetUp, () => { throw new Error('HTTP 502'); }).output, counted);
  assert.match(dispatch(notSetUp, () => '').output, counted);
  assert.match(dispatch({ ...notSetUp, created_at: undefined }, noJob).output, counted);

  // A run that is under way, or that carries its own title, is never asked about.
  for (const listed of [{ ...notSetUp, status: 'in_progress' }, { ...notSetUp, display_title: `Heavy gates ["search"] on ${'f'.repeat(40)}` }]) {
    const { asked, output } = dispatch(listed, noJob);
    assert.deepEqual(asked, []);
    assert.match(output, counted);
  }

  // A refusal still lists it, with the reason it counts nothing.
  const selection = buildSelection({ ref: SHA, gates: ['html-reload'] });
  const refusal = decide(selection, [{ ...notSetUp, notSetUp: true }, activeRun('in_progress', { cases: ['FTC-X-1'] })], { limit: 1, gateJobs });
  assert.equal(refusal.dispatch, false);
  assert.match(refusal.reason, /heavy runs hold 1 \(limit 1\)/);
  assert.match(refusal.reason, /queued 0 jobs \(not set up by GitHub yet\) Heavy Regression Gates https:\/\/example\.test\/700/);
});

function dispatchWithProof(argv, prGates, runs = []) {
  const calls = [];
  const lines = [];
  const gh = (args) => {
    calls.push(args);
    if (args.includes('POST')) return '';
    return JSON.stringify(args[1] === RUNS_ENDPOINT ? runs : prGates);
  };
  const exitCode = main(['--ref', SHA, ...argv], { gh, resolveCommit: () => SHA, log: (line) => lines.push(line), approvedTitles: () => TITLES, gateJobs });
  return { exitCode, calls, output: lines.join('\n'), sent: (calls.find((args) => args.includes('POST')) || []).filter((value) => value.startsWith('inputs[proof_run]')) };
}

test('a gate dispatch names the commit\'s newest PR Gates run, whose proven cases it takes over', () => {
  const { exitCode, calls, output, sent } = dispatchWithProof(['--gates', 'search,html-reload'], [{ id: 900, status: 'in_progress', conclusion: null }, { id: 800, status: 'completed', conclusion: 'success' }]);
  assert.equal(exitCode, 0);
  assert.deepEqual(sent, ['inputs[proof_run]=900']);
  assert.equal(calls.length, 3);
  assert.equal(calls[1][1], `repos/{owner}/{repo}/actions/workflows/pr-gates.yml/runs?head_sha=${SHA}&event=pull_request&per_page=5`);
  assert.match(output, /takes over what PR Gates run 900 proved on this commit/);
  assert.equal(runName({ ...buildSelection({ ref: SHA, gates: ['search'] }), proofRun: '900' }), `Heavy gates ["search"] on ${SHA} proof 900`);
});

test('of two PR Gates runs started in one second, the later one is the newest, however they are listed', () => {
  const twins = [{ id: 899, status: 'completed', conclusion: 'cancelled' }, { id: 900, status: 'in_progress', conclusion: null }];
  for (const listed of [twins, [...twins].reverse()]) {
    assert.deepEqual(dispatchWithProof(['--gates', 'search'], listed).sent, ['inputs[proof_run]=900']);
  }
});

test('without a usable PR Gates run, or with --no-proof, every case runs', () => {
  for (const prGates of [[], [{ id: 900, status: 'completed', conclusion: 'cancelled' }, { id: 800, status: 'completed', conclusion: 'success' }]]) {
    const { sent, output } = dispatchWithProof(['--gates', 'search'], prGates);
    assert.deepEqual(sent, []);
    assert.match(output, /runs every case/);
  }
  const { sent, calls } = dispatchWithProof(['--gates', 'search', '--no-proof'], [{ id: 900, status: 'in_progress', conclusion: null }]);
  assert.deepEqual(sent, []);
  assert.equal(calls.length, 2);
});

test('a focused, replayed or repeated selection and a gate with nothing to take over ask for no proof', () => {
  for (const argv of [['--gates', 'search', '--cases', 'FTC-TAGS-015'], ['--targets', 'search-browse'], ['--cases', 'FTC-TAGS-015', '--repeat', '3'],
    ['--gates', 'search,android-update', '--repeat', '3'], ['--gates', 'html-reload,android-update']]) {
    const { sent, calls } = dispatchWithProof(argv, [{ id: 900, status: 'in_progress', conclusion: null }]);
    assert.deepEqual(sent, [], argv.join(' '));
    assert.equal(calls.length, 2, argv.join(' '));
  }
});

test('a run of the same selection is a duplicate whatever proof it names', () => {
  const active = activeRun('queued', { gates: ['search'] });
  const { exitCode, output } = dispatchWithProof(['--gates', 'search'], [], [{ ...active, display_title: `${active.display_title} proof 900` }]);
  assert.equal(exitCode, 1);
  assert.match(output, /Already queued/);
});

test('a dry run reads the run list but never dispatches', () => {
  const { exitCode, calls, output } = run(['--ref', SHA, '--gates', 'search', '--dry-run']);
  assert.equal(exitCode, 0);
  assert.deepEqual(calls.map((args) => args[1].replace(/\?.*/, '')), ['heavy-gates.yml', 'pr-gates.yml'].map((name) => `repos/{owner}/{repo}/actions/workflows/${name}/runs`));
  assert.match(output, /Dry run/);
});

test('a diagnosis repeat is one run of one selection, named with its count and installed build', () => {
  const selection = buildSelection({ ref: SHA, gates: ['android-update'], cases: ['FTC-TAGS-015'], repeat: 5, installed: 'f'.repeat(40) });
  assert.deepEqual(selection.gates, ['focused', 'android-update']);
  assert.equal(runName(selection),
    `Heavy gates ["focused","android-update"] on ${SHA} cases FTC-TAGS-015 repeat 5 installed ${'f'.repeat(40)}`);
  assert.deepEqual(workflowInputs(selection), {
    ref: SHA, gates: '["focused","android-update"]', cases: 'FTC-TAGS-015', targets: '', repeat: '5', installed: 'f'.repeat(40),
  });
  // Unset, they are not sent, so a workflow ref from before these inputs still takes the dispatch.
  assert.deepEqual(Object.keys(workflowInputs(buildSelection({ ref: SHA, gates: ['search'] }))), ['ref', 'gates', 'cases', 'targets']);
  const { calls } = run(['--ref', SHA, '--gates', 'android-update', '--repeat', '3', '--installed', 'android/stable/13']);
  assert.ok(calls[1].includes('inputs[repeat]=3'));
  assert.ok(calls[1].includes(`inputs[installed]=${SHA}`), 'the installed ref is pinned to its commit');
});

test('the workflow names each run exactly as the helper does, so duplicates are found', () => {
  const expression = (input, label, unset = "''") => `\\$\\{\\{ inputs\\.${input} != ${unset} && format\\(' ${label} \\{0\\}', inputs\\.${input}\\) \\|\\| '' \\}\\}`;
  assert.match(workflow, new RegExp('^run-name: "Heavy gates \\$\\{\\{ inputs\\.gates \\}\\} on \\$\\{\\{ inputs\\.ref \\}\\}'
    + expression('cases', 'cases') + expression('targets', 'targets') + expression('repeat', 'repeat', "'1'")
    + expression('installed', 'installed')
    + "\\$\\{\\{ inputs\\.plan_job != '' && format\\(' plan \\{0\\} job \\{1\\}', inputs\\.plan_run, inputs\\.plan_job\\) \\|\\| '' \\}\\}"
    + expression('proof_run', 'proof') + '"$', 'm'));
  assert.match(workflow, /repeat:\n {8}description: [^\n]+\n {8}required: false\n {8}default: "1"/);
});

test('every job validates the selection first, and the plan job takes no Windows runner', () => {
  const plan = workflow.slice(workflow.indexOf('\n  plan:\n'), workflow.indexOf('\n  gate:\n'));
  assert.match(plan, /^ {4}runs-on: ubuntu-latest\n {4}timeout-minutes: 10$/m);
  const steps = workflow.slice(workflow.indexOf('    steps:\n'));
  assert.ok(steps.startsWith('    steps:\n      # Every job checks the whole selection'), 'validation is the first step');
  assert.match(steps, /^ {6}- &validate-selection\n {8}name: Validate gate selection/m);
  assert.ok(workflow.includes('    steps: &gate-steps\n      - *validate-selection\n'), 'and the first step of every gate job');
});

function validationScript() {
  const start = workflow.indexOf('        name: Validate gate selection\n');
  const body = workflow.slice(start).split("node -e '\n")[1].split("\n          '\n")[0];
  return body.split('\n').map((line) => line.slice(12)).join('\n');
}

test('the workflow validator accepts what the helper dispatches and rejects the rest', () => {
  const script = validationScript();
  assert.match(script, new RegExp(`const allowed = ${JSON.stringify(GATES).replace(/[[\]]/g, '\\$&').replace(/,/g, ', ')};`));
  const validate = (gates, cases = '', targets = '', repeat = '1', installed = '') => spawnSync(process.execPath, ['-e', script], {
    env: { ...process.env, GATES: gates, CASES: cases, TARGETS: targets, REPEAT: repeat, INSTALLED: installed }, encoding: 'utf8',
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
  assert.equal(validate('["focused"]', 'FTC-TAGS-015', '', '5'), 0);
  assert.equal(validate('["android-update"]', '', '', String(MAX_REPEAT), 'abc'), 0);
  assert.equal(validate('["android-return"]', '', '', String(MAX_REPEAT)), 0);
  assert.equal(validate('["android-update","android-return"]', '', '', '3'), 0);
  assert.equal(validate('["android-handover"]', '', '', String(MAX_REPEAT)), 0);
  assert.notEqual(validate('["search"]', '', '', '2'), 0, 'only focused and the Android gates repeat');
  assert.notEqual(validate('["android-return"]', '', '', '1', 'abc'), 0, 'installed goes with android-update');
  assert.notEqual(validate('["focused"]', 'FTC-TAGS-015', '', '0'), 0);
  assert.notEqual(validate('["focused"]', 'FTC-TAGS-015', '', String(MAX_REPEAT + 1)), 0);
  assert.notEqual(validate('["search"]', '', '', '1', 'abc'), 0, 'installed goes with android-update');
  const replay = (gates, planRun, planJob) => spawnSync(process.execPath, ['-e', script], {
    env: { ...process.env, GATES: gates, CASES: '', TARGETS: '', REPEAT: '1', INSTALLED: '', PLAN_RUN: planRun, PLAN_JOB: planJob },
    encoding: 'utf8',
  }).status;
  assert.equal(replay('["focused"]', '8765', 'functional-job-3'), 0, 'a replayed functional job is a focused selection');
  assert.notEqual(replay('["search"]', '8765', 'functional-job-3'), 0, 'a replayed plan goes with the focused gate');
  assert.notEqual(replay('["focused"]', '8765', ''), 0, 'plan_run and plan_job go together');
  const proof = (gates, proofRun, { ref = SHA, repeat = '1', cases = '' } = {}) => spawnSync(process.execPath, ['-e', script], {
    env: { ...process.env, GATES: gates, CASES: cases, TARGETS: '', REPEAT: repeat, INSTALLED: '', PLAN_RUN: '', PLAN_JOB: '', PROOF_RUN: proofRun, REF: ref },
    encoding: 'utf8',
  }).status;
  assert.equal(proof('["search","bounded-interactions"]', '900'), 0);
  assert.notEqual(proof('["search"]', '900; whoami'), 0);
  assert.notEqual(proof('["search"]', '900', { ref: 'main' }), 0, 'a proof is of one commit');
  assert.notEqual(proof('["search","focused"]', '900', { cases: 'FTC-TAGS-015' }), 0, 'a focused selection exists to run again');
  assert.notEqual(proof('["search","android-update"]', '900', { repeat: '2' }), 0);
});

test('android-update runs in its own emulator job, validated first, and starts no Windows job alone', () => {
  // Every Windows job needs the plan job, which a run of android-update alone skips, and no matrix holds that gate.
  const windowsGates = GATES.filter((gate) => !gate.startsWith('android-')).map((gate) => `contains(inputs.gates, '"${gate}"')`);
  assert.ok(workflow.includes(`    if: \${{ ${windowsGates.join(' || ')} }}\n    runs-on: ubuntu-latest`), 'the plan job runs for every other gate');
  const windows = workflow.match(/^ {4}needs: .+\n {4}if: .+\n {4}runs-on: windows-2025$/gm);
  assert.equal(workflow.match(/^ {4}runs-on: windows-2025$/gm).length, windows.length);
  for (const head of windows) {
    // A job that needs only the plan job is skipped with it; one that also needs the remainder job asks for its success.
    assert.match(head, /^ {4}needs: plan\n {4}if: \$\{\{ (?!.*(?:always|cancelled))|^ {4}needs: \[plan, remainder\]\n {4}if: \$\{\{ !cancelled\(\) && needs\.plan\.result == 'success' && /, head);
  }
  assert.deepEqual(require('../../scripts/ci/heavy-gate-parts.cjs').gateMatrix(['android-update'], 'plans').whole, []);
  const job = workflow.slice(workflow.indexOf('\n  android-update:\n'));
  assert.match(job, /if: \$\{\{ contains\(fromJSON\(inputs\.gates\), 'android-update'\) \}\}/);
  assert.ok(job.includes('    steps:\n      - *validate-selection\n'), 'the shared validator is its first step');
  assert.ok(workflow.includes('      - &validate-selection\n        name: Validate gate selection'));
  assert.match(job, /python3 \.\.\/\.\.\/scripts\/ci\/android-update-e2e\.py/);
});

test('android-return repeats the real-server return leg in its own emulator job, and starts no Windows job alone', () => {
  const { gateMatrix } = require('../../scripts/ci/heavy-gate-parts.cjs');
  assert.deepEqual(gateMatrix(['android-return'], 'plans').whole, []);
  assert.deepEqual(gateMatrix(['android-update', 'android-return', 'html-reload'], 'plans').whole, [{ gate: 'html-reload' }]);
  const selection = buildSelection({ ref: SHA, gates: ['android-return'], repeat: MAX_REPEAT });
  assert.deepEqual(selection.gates, ['android-return']);
  assert.equal(runName(selection), `Heavy gates ["android-return"] on ${SHA} repeat ${MAX_REPEAT}`);
  // The helper sends the gates in GATES' order, without spaces.
  assert.equal(workflowInputs(buildSelection({ ref: SHA, gates: ['android-return', 'android-update'] })).gates,
    '["android-update","android-return"]');
  assert.throws(() => buildSelection({ ref: SHA, gates: ['android-return'], installed: SHA }), /--installed goes with android-update/);
  const normalized = workflow.replace(/\r\n/g, '\n');
  const job = normalized.split('\n  android-real-server:\n')[1];
  assert.ok(job, 'the workflow has the job');
  assert.match(job, /^ {4}if: \$\{\{ contains\(fromJSON\(inputs\.gates\), 'android-return'\) \|\| contains\(fromJSON\(inputs\.gates\), 'android-handover'\) \}\}$/m);
  assert.ok(job.includes('    steps:\n      - *validate-selection\n'), 'the shared validator is its first step');
  // No workflow starts on a push: the gate exists only behind the dispatch helper.
  assert.match(normalized, /^on:\n  workflow_dispatch:\n/m);
  // The same leg, script, server and guard as PR Gates' "API 36 real server return".
  const prGates = fs.readFileSync(path.resolve(__dirname, '../../.github/workflows/pr-gates.yml'), 'utf8').replace(/\r\n/g, '\n');
  const legs = JSON.parse(fs.readFileSync(path.resolve(__dirname, '../ci/android-connected-jobs.json'), 'utf8')).jobs;
  assert.ok(legs.some((leg) => leg.id === 'api36-real-server-return' && leg.title === 'API 36 real server return'));
  const repeat = job.split(/\n(?= {6}- )/).find((step) => step.includes('name: Repeat the real-server cases on an API 36 emulator'));
  assert.match(repeat, /for i in \$\(seq 1 "\$REPEAT"\); do /);
  assert.match(repeat, /bash \.\.\/\.\.\/scripts\/ci\/android-real-server-e2e\.sh 18765 "\$REPORTS\/\$i" "\$RUNNER_TEMP\/test-server-tls\/ca\.pem" "\$LEG" \|\| status=\$\?/);
  assert.match(repeat, /python3 \.\.\/\.\.\/scripts\/ci\/android_connected_job\.py verify \$VERIFY --results "app=\$REPORTS\/\$i" \|\| status=1/);
  assert.ok(repeat.includes("LEG: ${{ matrix.gate == 'android-handover' && 'api36-real-server-handover' || 'api36-real-server-return' }}\n"));
  assert.ok(repeat.includes("VERIFY: ${{ matrix.gate == 'android-handover' && '--job api36-real-server --class PhoneWebHandoverTest' || '--job api36-real-server-return' }}\n"));
  // A failed repetition names its failed tests in the log; naming them never changes the repetition's result.
  assert.match(repeat, /else echo "\$i failed" >> "\$RESULTS"; node \.\.\/\.\.\/scripts\/ci\/android-failed-tests\.cjs "\$REPORTS\/\$i" "repetition \$i of \$REPEAT" \|\| true; fi; done/);
  for (const shared of [
    'nohup python tests/e2e/support/phase7AuthApp.py --port 18765 --smtp-port 18767 --control-port 18768 --android-handover-media --tls-cert "$tls/server.pem" --tls-key "$tls/server.key" > "$RUNNER_TEMP/real-server.log" 2>&1 &',
    'emulator-options: -no-window -gpu guest -no-snapshot -noaudio -no-boot-anim',
    'bash scripts/ci/make-test-server-certificate.sh "$tls"',
    "CREATE DATABASE album_haven_fake_e2e OWNER album_haven_migrator;",
    'image: postgres:18',
  ]) {
    assert.ok(prGates.includes(shared), `PR Gates: ${shared}`);
    assert.ok(job.includes(shared), `android-return: ${shared}`);
  }
});

test("android-handover repeats the phone-and-web pair alone, with PR Gates' web side", () => {
  const { gateMatrix } = require('../../scripts/ci/heavy-gate-parts.cjs');
  assert.deepEqual(gateMatrix(['android-handover'], 'plans').whole, []);
  const read = (file) => fs.readFileSync(path.resolve(__dirname, '../..', file), 'utf8').replace(/\r\n/g, '\n');
  const job = workflow.replace(/\r\n/g, '\n').split('\n  android-real-server:\n')[1];
  const prGates = read('.github/workflows/pr-gates.yml');
  // One matrix job per asked gate, whatever the other one asks.
  assert.ok(job.includes(`gate: \${{ fromJSON(!contains(fromJSON(inputs.gates), 'android-handover') && '["android-return"]' || !contains(fromJSON(inputs.gates), 'android-return') && '["android-handover"]' || '["android-return","android-handover"]') }}\n`));
  assert.match(job, /^ {6}fail-fast: false$/m);
  for (const shared of ['        id: handover_chrome\n        uses: browser-actions/setup-chrome@v2\n        with:\n          chrome-version: "151.0.7922.138"\n',
    '          PLAYWRIGHT_BROWSER: chrome\n          PLAYWRIGHT_CHROME_EXECUTABLE: ${{ steps.handover_chrome.outputs.chrome-path }}\n']) {
    assert.ok(prGates.includes(shared), `PR Gates: ${shared}`);
    assert.ok(job.includes(shared), `android-handover: ${shared}`);
  }
  // The script's own leg of that name skips the classes the phone runs alone, and nothing of the pair.
  const script = read('scripts/ci/android-real-server-e2e.sh');
  const [, alone] = script.match(/\nif \[ "\$leg" = api36-real-server \]; then\n([\s\S]*?)\nfi\n/);
  assert.deepEqual([...alone.matchAll(/run_phone (\w+)/g)].map(([, name]) => name), ['PhoneOutageAndFocusTest', 'MediaControlsTest', 'PlayerFollowsPhoneTest']);
  assert.match(script, /\n {2}api36-real-server \| api36-real-server-handover\) ;;\n/);
  assert.match(script.slice(script.indexOf(alone)), /\nrun_phone PhoneWebHandoverTest \|\| phone=\$\?\n/);
});

test('the real-server report fails on a failed or missing repetition, and its reports are kept either way', (t) => {
  const normalized = workflow.replace(/\r\n/g, '\n');
  const steps = normalized.split('\n  android-real-server:\n')[1].split(/\n(?= {6}- )/);
  const upload = steps.find((step) => step.includes("name: Upload the real-server cases' reports"));
  assert.ok(upload, 'the job uploads the reports');
  assert.ok(steps.indexOf(upload) > steps.findIndex((step) => step.includes('name: Report each real-server repetition')));
  assert.match(upload, /\n {8}if: \$\{\{ always\(\) \}\}\n/);
  assert.match(upload, /\n {12}\$\{\{ runner\.temp \}\}\/real-server-e2e\/\n {12}\$\{\{ runner\.temp \}\}\/real-server\.log\n/);
  const bash = spawnSync('bash', ['-c', 'command -v awk']).status === 0 ? 'bash' : null;
  if (!bash) return t.skip('needs bash and awk');
  const script = stepScript('Report each real-server repetition');
  const report = (lines) => {
    const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'android-return-repeat-'));
    t.after(() => fs.rmSync(temp, { recursive: true, force: true }));
    fs.mkdirSync(path.join(temp, 'real-server-e2e'));
    fs.writeFileSync(path.join(temp, 'real-server-e2e', 'repetitions.txt'), lines.map((line) => `${line}\n`).join(''));
    const summary = path.join(temp, 'summary.md');
    const toBash = (file) => file.replace(/\\/g, '/');
    const status = spawnSync(bash, ['-c', script], {
      env: { ...process.env, GATE: 'android-return', REPEAT: '3', RUNNER_TEMP: toBash(temp), GITHUB_STEP_SUMMARY: toBash(summary) }, encoding: 'utf8',
    }).status;
    return { status, summary: fs.readFileSync(summary, 'utf8') };
  };
  assert.equal(report(['1 passed', '2 passed', '3 passed']).status, 0);
  const failed = report(['1 passed', '2 failed', '3 passed']);
  assert.notEqual(failed.status, 0);
  assert.match(failed.summary, /## android-return: 3 repetitions/);
  assert.match(failed.summary, /\| 1 \| passed \|\n\| 2 \| failed \|\n\| 3 \| passed \|/);
  const missing = report(['1 passed', '2 passed']);
  assert.notEqual(missing.status, 0, 'an emulator that ends mid-run fails the job');
  assert.match(missing.summary, /\| 3 \| missing \|/);
});

function stepScript(name, indent = 10) {
  const start = workflow.indexOf(`      - name: ${name}\n`);
  assert.notEqual(start, -1, name);
  const body = workflow.slice(start).split('run: |\n')[1].split(/\n(?! {10}| *$)/)[0];
  return body.split('\n').map((line) => line.slice(indent)).join('\n');
}

function powershell() {
  for (const candidate of ['pwsh', 'powershell']) {
    if (spawnSync(candidate, ['-NoProfile', '-Command', 'exit 0']).status === 0) return candidate;
  }
  return null;
}

test('a focused repeat runs every repetition, keeps each result apart and fails on any failed one', {
  skip: (process.platform !== 'win32' || !powershell()) && 'the gate job runs PowerShell on Windows',
}, (t) => {
  const shell = powershell();
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'focused-repeat-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  fs.mkdirSync(path.join(root, 'scripts'));
  // A stand-in gate runner: repetition 2 of 3 fails, and each leaves its own result file.
  fs.writeFileSync(path.join(root, 'scripts', 'run-regression-gate.ps1'), [
    'param($Gate, $Cases, $Targets, $PostgresMajor)',
    '$count = 1 + [int](Get-Content -LiteralPath count.txt -ErrorAction SilentlyContinue)',
    'Set-Content -LiteralPath count.txt -Value $count',
    'New-Item -ItemType Directory -Force -Path test-results/regression-gates | Out-Null',
    'Set-Content -LiteralPath "test-results/regression-gates/run.txt" -Value "$Gate $Cases|$Targets $count"',
    'if ($count -eq 2) { exit 1 }',
    'exit 0',
  ].join('\n'));
  const script = stepScript('Run ${{ matrix.gate }} gate')
    .replaceAll('${{ matrix.gate }}', 'focused')
    .replace('pwsh -NoProfile', `${shell} -NoProfile`);
  const summary = path.join(root, 'summary.md');
  const result = spawnSync(shell, ['-NoProfile', '-Command', script], {
    cwd: root, encoding: 'utf8',
    env: { ...process.env, REPEAT: '3', FOCUSED_CASES: 'FTC-TAGS-015', FOCUSED_TARGETS: '', GITHUB_STEP_SUMMARY: summary, pythonLocation: root },
  });
  assert.notEqual(result.status, 0, 'one failed repetition fails the job');
  assert.equal(fs.readFileSync(path.join(root, 'count.txt'), 'utf8').trim(), '3', 'every repetition still runs');
  for (const repetition of [1, 2, 3]) {
    assert.equal(fs.readFileSync(path.join(root, 'test-results', 'repetitions', String(repetition), 'regression-gates', 'run.txt'), 'utf8').trim(),
      `focused FTC-TAGS-015| ${repetition}`);
  }
  const report = fs.readFileSync(summary, 'utf8');
  assert.match(report, /\| 1 \| passed \|/);
  assert.match(report, /\| 2 \| failed \(exit 1\) \|/);
  assert.match(report, /\| 3 \| passed \|/);
  assert.match(result.stdout + result.stderr, /focused repetitions failed: 2 of 3/);
});

test('the android-update report fails on a failed or missing repetition and lists each one', (t) => {
  const bash = spawnSync('bash', ['-c', 'command -v awk']).status === 0 ? 'bash' : null;
  if (!bash) return t.skip('needs bash and awk');
  const script = stepScript('Report each repetition');
  const report = (lines) => {
    const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'android-repeat-'));
    t.after(() => fs.rmSync(temp, { recursive: true, force: true }));
    fs.mkdirSync(path.join(temp, 'update-e2e'));
    fs.writeFileSync(path.join(temp, 'update-e2e', 'repetitions.txt'), lines.map((line) => `${line}\n`).join(''));
    const summary = path.join(temp, 'summary.md');
    const toBash = (file) => file.replace(/\\/g, '/');
    const status = spawnSync(bash, ['-c', script], {
      env: { ...process.env, REPEAT: '3', RUNNER_TEMP: toBash(temp), GITHUB_STEP_SUMMARY: toBash(summary) }, encoding: 'utf8',
    }).status;
    return { status, summary: fs.readFileSync(summary, 'utf8') };
  };
  assert.equal(report(['1 passed', '2 passed', '3 passed']).status, 0);
  const failed = report(['1 passed', '2 failed', '3 passed']);
  assert.notEqual(failed.status, 0);
  assert.match(failed.summary, /\| 1 \| passed \|\n\| 2 \| failed \|\n\| 3 \| passed \|/);
  const missing = report(['1 passed', '2 passed']);
  assert.notEqual(missing.status, 0, 'an emulator that ends mid-run fails the job');
  assert.match(missing.summary, /\| 3 \| missing \|/);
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

test('--plan <run> --job <shard> replays one planned performance job: its units, pieces included, as focused targets', () => {
  const plan = { schemaVersion: 1, jobs: [
    { id: 'performance:synthetic-production-library-1', suite: 'performance', shard: 'synthetic-production-library-1',
      targets: [{ name: 'artist-family', groups: null }, { name: 'artist-tree-scroll-navigation', groups: ['back-and-scroll'] }] },
    { id: 'performance:scan-library', suite: 'performance', shard: 'scan-library', targets: [{ name: 'scan-cold', groups: null }] },
    { id: 'components:1', suite: 'browser', group: 'components', shard: '1', units: ['components:tests/components/a.spec.js'] },
  ] };
  const reads = [];
  const { gh, calls } = fakeGh([]);
  const lines = [];
  const exitCode = main(['--ref', SHA, '--plan', '8765', '--job', 'synthetic-production-library-1'], {
    gh, resolveCommit: () => SHA, log: (line) => lines.push(line), approvedTitles: () => TITLES,
    readPlan: (runId) => { reads.push(runId); return plan; },
  });
  assert.equal(exitCode, 0);
  assert.deepEqual(reads, ['8765']);
  assert.deepEqual(calls.at(-1).slice(-2), ['-f', 'inputs[targets]=artist-family,artist-tree-scroll-navigation#back-and-scroll']);
  assert.match(lines.join('\n'), /replaying synthetic-production-library-1 of run 8765/);
  assert.throws(() => main(['--ref', SHA, '--plan', '8765', '--job', 'missing'], {
    gh, resolveCommit: () => SHA, log: () => {}, approvedTitles: () => TITLES, readPlan: () => plan,
  }), /run 8765's plan has no performance job missing; it has synthetic-production-library-1, scan-library$/);
  // A browser job's shard is not a performance job.
  assert.throws(() => main(['--ref', SHA, '--plan', '8765', '--job', '1'], {
    gh, resolveCommit: () => SHA, log: () => {}, approvedTitles: () => TITLES, readPlan: () => plan,
  }), /run 8765's plan has no performance job 1;/);
  assert.throws(() => main(['--ref', SHA, '--plan', '8765'], { gh, resolveCommit: () => SHA, log: () => {}, readPlan: () => plan }),
    /--plan and --job go together/);
});

test('--plan <run> --job <name> also replays one planned functional job exactly: the focused gate gets the run and the job', () => {
  const plan = { schemaVersion: 1, jobs: [
    { id: 'functional:functional-job-3', suite: 'functional', name: 'functional-job-3', lanes: [{ name: 'functional-5' }, { name: 'functional-9' }] },
    { id: 'performance:scan-library', suite: 'performance', shard: 'scan-library', targets: [{ name: 'scan-cold', groups: null }] },
  ] };
  const { gh, calls } = fakeGh([]);
  const lines = [];
  const exitCode = main(['--ref', SHA, '--plan', '8765', '--job', 'functional-job-3'], {
    gh, resolveCommit: () => SHA, log: (line) => lines.push(line), approvedTitles: () => TITLES, readPlan: () => plan,
  });
  assert.equal(exitCode, 0);
  const sent = calls.at(-1);
  assert.ok(sent.includes('inputs[plan_run]=8765') && sent.includes('inputs[plan_job]=functional-job-3'), sent.join(' '));
  assert.ok(sent.includes('inputs[gates]=["focused"]') && sent.includes('inputs[cases]=') && sent.includes('inputs[targets]='));
  assert.match(lines.join('\n'), /replaying functional-job-3 \(lanes functional-5, functional-9\) of run 8765/);
  const selection = buildSelection({ ref: SHA, planRun: '8765', planJob: 'functional-job-3' });
  assert.equal(runName(selection), `Heavy gates ["focused"] on ${SHA} plan 8765 job functional-job-3`);
  assert.deepEqual(workflowInputs(buildSelection({ ref: SHA, cases: ['FTC-TAGS-015'] })),
    { ref: SHA, gates: '["focused"]', cases: 'FTC-TAGS-015', targets: '' }, 'a dispatch without a plan sends the inputs it always sent');
  // The workflow names the run the same way, and runs each of the job's lanes from that run's plan.
  const workflow = fs.readFileSync(path.join(__dirname, '..', '..', '.github', 'workflows', 'heavy-gates.yml'), 'utf8');
  assert.ok(workflow.includes("${{ inputs.plan_job != '' && format(' plan {0} job {1}', inputs.plan_run, inputs.plan_job) || '' }}"));
  assert.match(workflow, /run-id: \$\{\{ inputs\.plan_run \}\}/);
  // Only a replay passes -Plan and -PlanJob, so a ref whose gate runner predates them still takes the others.
  assert.match(workflow, /if \(\$env:PLAN_JOB\) \{ \$selection\.Plan = \$env:REPLAYED_PLAN; \$selection\.PlanJob = \$env:PLAN_JOB \}/);
});

// A failed update case must leave its evidence: the script writes its logs to UPDATE_E2E_REPORTS, and only that folder
// is uploaded (update-e2e/ also holds the two APKs).
test('the android-update job keeps the update E2E\'s reports, and only them, also when a repetition fails', () => {
  const job = workflow.replace(/\r\n/g, '\n').split('\n  android-update:\n')[1];
  const steps = job.split(/\n(?= {6}- )/);
  const repeat = steps.find((step) => step.includes('name: Repeat the in-app update E2E on an API 36 emulator'));
  assert.match(repeat, /\n {10}UPDATE_E2E_REPORTS: \$\{\{ runner\.temp \}\}\/update-e2e\/reports\n/);
  const upload = steps.find((step) => step.includes("name: Upload the update E2E's reports"));
  assert.ok(upload, 'the job uploads the reports');
  assert.ok(steps.indexOf(upload) > steps.findIndex((step) => step.includes('name: Report each repetition')));
  assert.match(upload, /\n {8}if: \$\{\{ always\(\) \}\}\n/);
  assert.match(upload, /\n {10}path: \$\{\{ runner\.temp \}\}\/update-e2e\/reports\n/);
  assert.equal(upload.match(/update-e2e/g).length, 1);
});
