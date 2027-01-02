'use strict';
const assert = require('node:assert/strict');
const test = require('node:test');
const { readPrGates } = require('../../scripts/ci/workflow-source.cjs');
const { copies, originalOf } = require('../../scripts/ci/ci-waves.cjs');
const {
  decideReuse, inputFromEnv, safeDecide, selectionArtifactName, verifyReuse,
} = require('../../scripts/ci/main-reuse.cjs');

const REPO = 'owner/repo';
const TREE = 'a'.repeat(40);
const NOW = Date.parse('2026-12-22T12:00:00Z');
const FUNCTIONAL = ['functional-job-1', 'functional-job-2'];
const SHARDS = ['scan-library', 'gallery-artwork-diversity'];
const SELECTED = ['test_js', 'test_python', 'test_android', 'e2e_functional', 'e2e_performance_ci'];

function selection(overrides = {}) {
  return {
    pipeline_mode: 'full', skip_tests: 'false', change_class: 'full', selected_jobs_json: JSON.stringify(SELECTED),
    functional_case_count: '428',
    performance_selection_json: JSON.stringify({ 'scan-library': ['scan-cold'], 'gallery-artwork-diversity': ['gallery-artwork-diversity'] }),
    ...overrides,
  };
}

// The run's plan (scripts/ci/plan-ci.cjs): main takes over the pull request run's plan, so both are equal.
function plan(
  units = { 'scan-library': ['performance:scan-cold'], 'gallery-artwork-diversity': ['performance:gallery-artwork-diversity'] },
  functional = Object.fromEntries(FUNCTIONAL.map((name) => [name, [`functional:c|p|${name}.spec.js|FTC-1 one`]])),
) {
  return { schemaVersion: 1, runId: '100', jobs: [
    ...Object.entries(units).map(([shard, list]) => ({ id: `performance:${shard}`, suite: 'performance', shard, units: list })),
    ...Object.entries(functional).map(([name, list]) => ({ id: `functional:${name}`, suite: 'functional', name, units: list })),
  ] };
}

function input(overrides = {}) {
  return {
    forced: '', repository: REPO, tree: TREE, now: NOW, selection: selection(), selectedJobs: SELECTED,
    functionalLegs: FUNCTIONAL, performanceShards: SHARDS, changedPaths: ['music_app/app.py'],
    plan: { ...plan(), inheritedFrom: '100' }, reusedPlan: plan(),
    base: 'f'.repeat(40), contains: async () => true, ...overrides,
  };
}

function run(overrides = {}) {
  return {
    id: 100, path: '.github/workflows/pr-gates.yml', event: 'pull_request', status: 'completed', conclusion: 'success',
    created_at: '2026-12-22T10:00:00Z', html_url: 'https://example.test/runs/100',
    repository: { full_name: REPO }, head_repository: { full_name: REPO }, head_commit: { tree_id: TREE }, ...overrides,
  };
}

const ALL_JOBS = [
  'JavaScript Tests (Portable)', 'Python Tests: 1/2', 'Python Tests: 2/2',
  'Android Build, Lint and Stable Unit Tests', 'Android Sandbox Unit Tests',
  'E2E: functional-job-1', 'E2E: functional-job-2', 'E2E Performance: scan-library', 'E2E Performance: gallery-artwork-diversity',
];

function jobs(conclusions = {}, extra = []) {
  return [...ALL_JOBS.map((name) => ({ name, status: 'completed', conclusion: conclusions[name] || 'success', run_attempt: 1 })), ...extra];
}

function api({ runs = [run()], executions = jobs(), artifacts = { 100: [selectionArtifactName(selection())] }, fail } = {}) {
  return {
    listRuns: async () => { if (fail) throw new Error(fail); return runs; },
    listArtifactNames: async (id) => artifacts[id] || [],
    listJobs: async () => executions,
  };
}

test('a green merge-candidate run of the same tree and selection is reused whole', async () => {
  const { reuse, reason } = await decideReuse(api(), input());
  assert.deepEqual(reuse.jobs, ['e2e_functional', 'e2e_performance_ci', 'test_android', 'test_js', 'test_python']);
  assert.deepEqual(reuse.functionalLegs, FUNCTIONAL);
  assert.equal(reuse.runId, 100);
  assert.match(reason, /reuses run 100 attempt 1/);
});

test('the plan taken over on main leads to full reuse of the performance legs', async () => {
  const { reuse } = await decideReuse(api(), input());
  assert.ok(reuse.jobs.includes('e2e_performance_ci'));
  assert.deepEqual(reuse.performanceLegs, SHARDS);
});

test('a performance leg runs again when the two plans give it other units, or a plan is missing', async () => {
  const moved = plan({ 'scan-library': ['performance:scan-cold', 'performance:scan-page'], 'gallery-artwork-diversity': ['performance:gallery-artwork-diversity'] });
  const changed = await decideReuse(api(), input({ plan: moved }));
  assert.ok(!changed.reuse.jobs.includes('e2e_performance_ci'));
  assert.deepEqual(changed.reuse.performanceLegs, ['gallery-artwork-diversity']);
  for (const missing of [{ plan: null }, { reusedPlan: null }]) {
    const { reuse } = await decideReuse(api(), input(missing));
    assert.deepEqual(reuse.performanceLegs, [], JSON.stringify(missing));
    assert.ok(!reuse.jobs.includes('e2e_performance_ci'));
  }
});

test('another tree, an old run, a fork, a push or a dispatch run is never reused', async () => {
  for (const other of [
    run({ head_commit: { tree_id: 'b'.repeat(40) } }),
    run({ created_at: '2026-12-14T11:00:00Z' }),
    run({ head_repository: { full_name: 'fork/repo' } }),
    run({ event: 'push' }),
    run({ event: 'workflow_dispatch' }),
    run({ status: 'in_progress' }),
  ]) {
    assert.equal((await decideReuse(api({ runs: [other] }), input())).reuse, null, JSON.stringify(other));
  }
});

test('an intermediate-tier run or another selection is never reused', async () => {
  for (const names of [[], [selectionArtifactName(selection({ pipeline_mode: 'intermediate' }))],
    [selectionArtifactName(selection({ selected_jobs_json: '["test_js"]' }))]]) {
    assert.equal((await decideReuse(api({ artifacts: { 100: names } }), input())).reuse, null);
  }
});

test('a failed job, a failed leg and a cancelled run run again on main', async () => {
  const { reuse } = await decideReuse(api({ executions: jobs({
    'Python Tests: 2/2': 'failure', 'E2E: functional-job-2': 'failure', 'E2E Performance: scan-library': 'cancelled',
  }) }), input());
  assert.deepEqual(reuse.jobs, ['test_android', 'test_js']);
  assert.deepEqual(reuse.functionalLegs, ['functional-job-1']);
  assert.deepEqual(reuse.performanceLegs, ['gallery-artwork-diversity']);
  const cancelled = await decideReuse(api({ runs: [run({ conclusion: 'cancelled' })], executions: jobs(
    Object.fromEntries(ALL_JOBS.map((name) => [name, 'cancelled'])),
  ) }), input());
  assert.equal(cancelled.reuse, null);
});

test('a job the pull request skipped for its change class runs on main when main selects it', async () => {
  const { reuse } = await decideReuse(api({ executions: jobs({ 'Python Tests: 1/2': 'skipped', 'Python Tests: 2/2': 'skipped' }) }), input());
  assert.ok(!reuse.jobs.includes('test_python'));
  const unselected = await decideReuse(api(), input({ selectedJobs: ['test_js'] }));
  assert.deepEqual(unselected.reuse.jobs, ['test_js']);
});

test('a re-run of failed jobs counts; a complete re-run makes the run ambiguous', async () => {
  const rerunFailed = jobs({ 'Python Tests: 2/2': 'failure' }, [{ name: 'Python Tests: 2/2', status: 'completed', conclusion: 'success', run_attempt: 2 }]);
  const { reuse } = await decideReuse(api({ executions: rerunFailed }), input());
  assert.ok(reuse.jobs.includes('test_python'));
  assert.equal(reuse.runAttempt, 2);
  const rerunAll = jobs({}, [{ name: 'JavaScript Tests (Portable)', status: 'completed', conclusion: 'success', run_attempt: 2 }]);
  const ambiguous = await decideReuse(api({ executions: rerunAll }), input());
  assert.equal(ambiguous.reuse, null);
  assert.match(ambiguous.reason, /not a re-run of failed jobs/);
});

test('an API error or a forced complete run means main runs everything', async () => {
  const failed = await safeDecide(api({ fail: 'HTTP 502' }), input());
  assert.equal(failed.reuse, null);
  assert.match(failed.reason, /main runs everything: HTTP 502/);
  const gitFailed = await safeDecide(api(), input(), async () => { throw new Error('bad revision'); });
  assert.equal(gitFailed.reuse, null);
  for (const env of [{ CI_MAIN_REUSE: 'off' }, { HEAD_COMMIT_MESSAGE: 'Merge pull request #1\n\nCI-Full-Run: true' }]) {
    const forced = inputFromEnv({ GITHUB_REPOSITORY: REPO, ...env });
    assert.ok(forced.forced);
    assert.equal((await decideReuse(api(), { ...input(), forced: forced.forced })).reuse, null);
  }
  assert.equal(inputFromEnv({ HEAD_COMMIT_MESSAGE: 'CI-Full-Run: false' }).forced, '');
});

test('a push that changes a main-only cache input runs the job that saves that cache', async () => {
  const lock = await decideReuse(api(), input({ changedPaths: ['package-lock.json'] }));
  assert.ok(!lock.reuse.jobs.includes('test_js'));
  const gradle = await decideReuse(api(), input({ changedPaths: ['apps/android-shell/app/build.gradle.kts'] }));
  assert.ok(!gradle.reuse.jobs.includes('test_android'));
  const { ARTWORK_DIVERSITY_CACHE_FILES } = require('../../scripts/ci/resolve-ci-shard.cjs');
  assert.deepEqual(ARTWORK_DIVERSITY_CACHE_FILES, ['scripts/ci/prepare-artwork-diversity-fixture.ps1', 'requirements-runtime.txt']);
  for (const file of ARTWORK_DIVERSITY_CACHE_FILES) {
    const artwork = await decideReuse(api(), input({ changedPaths: [file] }));
    assert.deepEqual(artwork.reuse.performanceLegs, ['scan-library'], file);
    assert.ok(!artwork.reuse.jobs.includes('e2e_performance_ci'), file);
  }
});

test('a requirements file the artwork-diversity generator never reads leaves its cached fixture and its leg alone', async () => {
  const untouched = (await decideReuse(api(), input())).reuse;
  // requirements.txt adds only the test runner to the runtime file; the performance job installs the runtime file.
  for (const file of ['requirements.txt', 'requirements-coverage.txt', 'requirements-mutation.txt', 'requirements-new-tool.txt', 'docs/requirements-runtime.txt']) {
    const { reuse } = await decideReuse(api(), input({ changedPaths: [file] }));
    assert.deepEqual(reuse.performanceLegs, untouched.performanceLegs, file);
    assert.deepEqual(reuse.jobs, untouched.jobs, file);
  }
});

test('the gate re-reads the run and refuses a claim it no longer proves', async () => {
  const { reuse } = await decideReuse(api(), input());
  assert.deepEqual(await verifyReuse(api(), reuse, input()), []);
  assert.deepEqual(await verifyReuse(api(), null, input()), []);
  const failedNow = api({ executions: jobs({ 'E2E: functional-job-2': 'failure' }) });
  assert.match((await verifyReuse(failedNow, reuse, input())).join('\n'), /e2e_functional leg functional-job-2 did not succeed/);
  assert.match((await verifyReuse(api(), { ...reuse, runId: 7 }, input())).join('\n'), /not the merge-candidate run/);
  assert.match((await verifyReuse(api(), { ...reuse, jobs: ['ci_ownership'] }, input())).join('\n'), /ci_ownership cannot be reused/);
  await assert.rejects(verifyReuse(api({ fail: 'HTTP 500' }), reuse, input()), /HTTP 500/);
});

test('the workflow runs reuse only on main pushes and every reusable job honours it', () => {
  const fs = require('node:fs');
  const path = require('node:path');
  const { REUSABLE_JOBS } = require('../../scripts/ci/main-reuse.cjs');
  const workflow = readPrGates();
  // Without a reuse decision the matrices are scope's classification, unchanged.
  assert.match(workflow, /reused_jobs_json: \$\{\{ steps\.reuse\.outputs\.reused_jobs_json \|\| '\[\]' \}\}/);
  assert.match(workflow, /functional_jobs_run_json: \$\{\{ steps\.reuse\.outputs\.functional_jobs_run_json \|\| steps\.plan\.outputs\.functional_jobs_json \|\| '\[\]' \}\}/);
  assert.match(workflow, /performance_shards_run_json: \$\{\{ steps\.reuse\.outputs\.performance_shards_run_json \|\| steps\.plan\.outputs\.performance_shards_json \|\| '\[\]' \}\}/);
  assert.match(workflow, /- name: Decide main-run reuse\r?\n\s+if: \$\{\{ github\.event_name == 'push' && github\.ref == 'refs\/heads\/main' && steps\.classify\.outputs\.pipeline_mode == 'full' \}\}/);
  assert.match(workflow, /- name: Verify main-run reuse\r?\n\s+if: \$\{\{ github\.event_name == 'push' && needs\.review_scope\.outputs\.reuse_json != 'null' \}\}/);
  // Both decide and verify check main's previous tip against the run's head, in a checkout that holds main's history.
  for (const step of ['Decide main-run reuse', 'Verify main-run reuse']) {
    const block = workflow.slice(workflow.indexOf(`- name: ${step}`)).split(/\r?\n\s+- name: /)[0];
    assert.match(block, /BASE_SHA: \$\{\{ github\.event\.before \}\}/, step);
  }
  assert.match(workflow, /- name: Checkout pull request history\r?\n[\s\S]*?fetch-depth: 0\r?\n/);
  assert.match(workflow, /- name: Checkout trusted pull request\r?\n[\s\S]*?fetch-depth: \$\{\{ github\.event_name == 'push' && '0' \|\| '1' \}\}\r?\n/);
  // A copy (tests/ci/ci-waves.json) is skipped when its original is reused.
  for (const job of [...Object.keys(REUSABLE_JOBS), 'e2e_functional', 'e2e_performance_ci', ...copies()]) {
    const block = workflow.split(/\r?\n(?=  [a-z_0-9]+:\r?\n)/).find((part) => part.startsWith(`  ${job}:`));
    assert.ok(block, job);
    assert.match(block.split(/\r?\n/).find((line) => line.startsWith('    if: ')), new RegExp(`!contains\\(fromJSON\\(needs\\.review_scope\\.outputs\\.reused_jobs_json \\|\\| '\\[\\]'\\), '${originalOf(job)}'\\) \\}\\}$`), job);
  }
  // The image job keeps the main-scoped image cache current, so it is never reused.
  assert.doesNotMatch(workflow.split(/\r?\n(?=  [a-z_0-9]+:\r?\n)/).find((part) => part.startsWith('  e2e_performance_library_image:')), /reused_jobs_json/);
});

test('a draft labelled ci:merge-candidate runs the intermediate tier, so main never reuses it', async () => {
  // Reuse keys on the recorded pipeline mode, never on the label: the intermediate run's selection has another digest.
  const draft = selectionArtifactName(selection({ pipeline_mode: 'intermediate' }));
  assert.notEqual(draft, selectionArtifactName(selection()));
  assert.equal((await decideReuse(api({ artifacts: { 100: [draft] } }), input())).reuse, null);
  const fs = require('node:fs');
  const path = require('node:path');
  const workflow = readPrGates();
  assert.match(workflow, /- name: Name the recorded pipeline selection\r?\n\s+if: \$\{\{ github\.event_name == 'pull_request' && github\.event\.pull_request\.head\.repo\.full_name == github\.repository && steps\.classify\.outputs\.pipeline_mode == 'full' \}\}/);
});

/**
 * A real repository for the revert case: the pull request's run tested merge(B1, H) while main held x; main then
 * reverted x, so merge(B2, H) has exactly H's tree although that run tested another tree.
 */
function revertRepository() {
  const fs = require('node:fs');
  const os = require('node:os');
  const path = require('node:path');
  const { execFileSync } = require('node:child_process');
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'main-reuse-revert-'));
  const git = (...args) => execFileSync('git', ['-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'init.defaultBranch=main',
    '-c', 'core.autocrlf=false', ...args], { cwd: dir, encoding: 'utf8' }).trim();
  const write = (name, text) => fs.writeFileSync(path.join(dir, name), text);
  git('init', '-q');
  write('app.txt', 'app\n'); git('add', '-A'); git('commit', '-qm', 'B0');
  git('switch', '-qc', 'pr'); write('y.txt', 'y\n'); git('add', '-A'); git('commit', '-qm', 'H');
  const head = git('rev-parse', 'HEAD');
  git('switch', '-q', 'main'); write('x.txt', 'x\n'); git('add', '-A'); git('commit', '-qm', 'B1');
  const b1 = git('rev-parse', 'HEAD');
  const testedTree = git('merge-tree', '--write-tree', b1, head);
  git('revert', '--no-edit', 'HEAD'); const b2 = git('rev-parse', 'HEAD');
  git('merge', '-q', '--no-ff', '-m', 'M', 'pr');
  const mergedTree = git('rev-parse', 'HEAD^{tree}');
  return { dir, git, head, b1, b2, testedTree, mergedTree, headTree: git('rev-parse', `${head}^{tree}`),
    cleanup: () => fs.rmSync(dir, { recursive: true, force: true }) };
}

test('a reverted main gives the head tree to a merge its run never tested: main runs everything', async (t) => {
  const repo = revertRepository();
  t.after(repo.cleanup);
  assert.equal(repo.mergedTree, repo.headTree);
  assert.notEqual(repo.testedTree, repo.headTree, 'the run tested merge(B1, H), another tree');
  const { gitContains } = require('../../scripts/ci/main-reuse.cjs');
  const runs = [run({ head_sha: repo.head, head_commit: { tree_id: repo.headTree } })];
  const contains = gitContains(repo.dir);
  const decision = await decideReuse(api({ runs }), input({ tree: repo.mergedTree, base: repo.b2, contains }));
  assert.equal(decision.reuse, null);
  assert.match(decision.reason, /no merge-candidate run/);
});

test("main's previous tip must be inside the run's head, and a missing or zero before runs everything", async (t) => {
  const repo = revertRepository();
  t.after(repo.cleanup);
  const { gitContains } = require('../../scripts/ci/main-reuse.cjs');
  const contains = gitContains(repo.dir);
  // A head that contains main's tip: merge(base, H) is H exactly, so its run tested this tree.
  repo.git('switch', '-q', 'pr'); repo.git('merge', '-q', '--no-ff', '-m', 'catch up', repo.b2);
  const head = repo.git('rev-parse', 'HEAD');
  const tree = repo.git('rev-parse', 'HEAD^{tree}');
  const runs = [run({ head_sha: head, head_commit: { tree_id: tree } })];
  assert.equal((await decideReuse(api({ runs }), input({ tree, base: repo.b2, contains }))).reuse.runId, 100);
  for (const base of [undefined, '', '0'.repeat(40)]) {
    const decision = await decideReuse(api({ runs }), input({ tree, base, contains }));
    assert.equal(decision.reuse, null, String(base));
    assert.match(decision.reason, /main's previous tip is unknown/);
  }
  // The gate's own check refuses the same run once main's tip is outside its head, and an unknown tip.
  const claim = { runId: 100, runAttempt: 1, url: 'u', jobs: ['test_js'], functionalLegs: [], performanceLegs: [] };
  assert.deepEqual(await verifyReuse(api({ runs }), claim, input({ tree, base: repo.b2, contains })), []);
  assert.match((await verifyReuse(api({ runs }), claim, input({ tree, base: repo.b1, contains: async () => false })))[0], /is not the merge-candidate run/);
  assert.match((await verifyReuse(api({ runs }), claim, input({ tree, base: '0'.repeat(40), contains })))[0], /previous tip is unknown/);
  // An object this checkout lacks is an error, which safeDecide turns into a complete run.
  const unknown = await safeDecide(api({ runs }), input({ tree, base: '1'.repeat(40), contains }));
  assert.equal(unknown.reuse, null);
  assert.match(unknown.reason, /main runs everything/);
});

test('a functional job is reused only when both plans give it the same cases', async () => {
  const changed = plan(undefined, { 'functional-job-1': ['functional:c|p|functional-job-1.spec.js|FTC-1 one'], 'functional-job-2': ['functional:c|p|other.spec.js|FTC-2 two'] });
  const { reuse } = await decideReuse(api(), input({ plan: { ...changed, inheritedFrom: '100' } }));
  assert.deepEqual(reuse.functionalLegs, ['functional-job-1']);
  assert.equal(reuse.jobs.includes('e2e_functional'), false);
  const unplanned = await decideReuse(api(), input({ reusedPlan: null }));
  assert.deepEqual(unplanned.reuse.functionalLegs, [], 'without both plans no functional job is reused');
});

// A split job (tests/ci/ci-waves.json) ran its legs in two definitions: main reuses it by its legs' names, whichever
// definition ran each, and a copy skipped for an empty list (its placeholder leg, however GitHub names it) counts for nothing.
test('a split job is reused by its legs, and the skipped copy of an empty list does not count', () => {
  const { provenSelection } = require('../../scripts/ci/main-reuse.cjs');
  const { unitsOf } = require('../../scripts/ci/ci-waves.cjs');
  const legs = unitsOf('test_android_instrumentation').map(({ title }) => `Android Instrumentation (${title})`);
  const executions = (conclusions = {}) => [
    ...legs.map((name) => ({ name, status: 'completed', conclusion: conclusions[name] || 'success', run_attempt: 1 })),
    ...['Android Instrumentation ()', 'Android Instrumentation (${{ matrix.leg.title }})'].map((name) => ({ name, status: 'completed', conclusion: 'skipped', run_attempt: 1 })),
  ];
  const options = { selectedJobs: ['test_android_instrumentation'], functionalLegs: [], performanceShards: [] };
  assert.deepEqual(provenSelection(run(), executions(), options).reuse.jobs, ['test_android_instrumentation']);
  assert.equal(provenSelection(run(), executions({ [legs[2]]: 'failure' }), options).reuse, null);
});

// The copies of 0.12.211: a Python shard, phone shard or Android unit leg moved to wave two keeps its name, so main
// reuses the job by those names whichever definition ran it; the empty copy's skipped placeholder counts for nothing.
test('the Python, phone and Android unit jobs are reused by their units\' names, not by an empty copy\'s placeholder', () => {
  const { provenSelection } = require('../../scripts/ci/main-reuse.cjs');
  const { unitsOf } = require('../../scripts/ci/ci-waves.cjs');
  const cases = {
    test_python: {
      names: unitsOf('test_python').map((shard) => `Python Tests: ${shard}/10`),
      placeholders: ['Python Tests: none/10', 'Python Tests: ${{ matrix.shard }}/10'],
    },
    e2e_mobile: {
      names: ['1', '2', '3'].map((shard) => `E2E: Phone Layout and Feedback: shard ${shard}`),
      placeholders: ['E2E: Phone Layout and Feedback: shard none', 'E2E: Phone Layout and Feedback: shard ${{ matrix.shard }}'],
    },
    test_android: {
      names: unitsOf('test_android').map(({ title }) => `Android ${title}`),
      placeholders: ['Android ', 'Android ${{ matrix.leg.title }}'],
    },
  };
  for (const [job, { names, placeholders }] of Object.entries(cases)) {
    const executions = (conclusions = {}) => [
      ...names.map((name) => ({ name, status: 'completed', conclusion: conclusions[name] || 'success', run_attempt: 1 })),
      ...placeholders.map((name) => ({ name, status: 'completed', conclusion: 'skipped', run_attempt: 1 })),
    ];
    const options = { selectedJobs: [job], functionalLegs: [], performanceShards: [] };
    assert.deepEqual(provenSelection(run(), executions(), options).reuse?.jobs, [job], job);
    assert.equal(provenSelection(run(), executions({ [names.at(-1)]: 'failure' }), options).reuse, null, job);
  }
  // A functional job moved to wave two keeps its leg; the copy's placeholder is no leg of the plan.
  const legs = ['functional-job-1', 'functional-job-2'];
  const executions = [
    ...legs.map((leg) => ({ name: `E2E: ${leg}`, status: 'completed', conclusion: 'success', run_attempt: 1 })),
    ...['E2E: ', 'E2E: ${{ matrix.job.name }}'].map((name) => ({ name, status: 'completed', conclusion: 'skipped', run_attempt: 1 })),
  ];
  const plan = { jobs: legs.map((name) => ({ id: `functional:${name}`, suite: 'functional', name, units: [`functional:${name}-case`] })) };
  const functional = provenSelection(run(), executions, { selectedJobs: ['e2e_functional'], functionalLegs: legs, performanceShards: [], plan, reusedPlan: plan });
  assert.deepEqual(functional.reuse?.functionalLegs, legs);
});

// GitHub answers a read with a 5xx now and then (main's run of 0.12.211 lost its whole reuse to one HTTP 502 on the
// reused run's job list). The same read is asked again before the run gives up and runs everything.
test('a read GitHub answers with a 5xx is asked again; any other refusal, or a third 5xx, ends it', async () => {
  const { githubApi } = require('../../scripts/ci/main-reuse.cjs');
  const answers = (statuses) => {
    const calls = [];
    const waits = [];
    const fetchFn = async (url) => {
      const status = statuses[calls.length] ?? 200;
      calls.push(url);
      return { ok: status === 200, status, json: async () => ({ jobs: [{ name: 'a' }] }) };
    };
    return { calls, waits, api: githubApi({ repository: 'o/r', fetchFn, wait: async (ms) => { waits.push(ms); } }) };
  };
  const twice = answers([502, 503]);
  assert.deepEqual(await twice.api.listJobs(7), [{ name: 'a' }]);
  assert.equal(twice.calls.length, 3);
  assert.deepEqual(twice.waits, [2000, 4000]);
  const always = answers([502, 502, 502]);
  await assert.rejects(always.api.listJobs(7), /GitHub API \/actions\/runs\/7\/jobs: HTTP 502/);
  assert.equal(always.calls.length, 3);
  const refused = answers([404]);
  await assert.rejects(refused.api.listJobs(7), /HTTP 404/);
  assert.equal(refused.calls.length, 1);
});
