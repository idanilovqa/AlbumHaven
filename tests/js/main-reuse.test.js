'use strict';
const assert = require('node:assert/strict');
const test = require('node:test');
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
    functional_jobs_json: JSON.stringify(FUNCTIONAL.map((name) => ({ name }))), performance_shards_json: JSON.stringify(SHARDS),
    ...overrides,
  };
}

function input(overrides = {}) {
  return {
    forced: '', repository: REPO, tree: TREE, now: NOW, selection: selection(), selectedJobs: SELECTED,
    functionalLegs: FUNCTIONAL, performanceShards: SHARDS, changedPaths: ['music_app/app.py'], ...overrides,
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
  const artwork = await decideReuse(api(), input({ changedPaths: ['requirements.txt'] }));
  assert.deepEqual(artwork.reuse.performanceLegs, ['scan-library']);
  assert.ok(!artwork.reuse.jobs.includes('e2e_performance_ci'));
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
  const workflow = fs.readFileSync(path.join(__dirname, '..', '..', '.github', 'workflows', 'pr-gates.yml'), 'utf8');
  // Without a reuse decision the matrices are scope's classification, unchanged.
  assert.match(workflow, /reused_jobs_json: \$\{\{ steps\.reuse\.outputs\.reused_jobs_json \|\| '\[\]' \}\}/);
  assert.match(workflow, /functional_jobs_run_json: \$\{\{ steps\.reuse\.outputs\.functional_jobs_run_json \|\| steps\.classify\.outputs\.functional_jobs_json \}\}/);
  assert.match(workflow, /performance_shards_run_json: \$\{\{ steps\.reuse\.outputs\.performance_shards_run_json \|\| steps\.classify\.outputs\.performance_shards_json \}\}/);
  assert.match(workflow, /- name: Decide main-run reuse\r?\n\s+if: \$\{\{ github\.event_name == 'push' && github\.ref == 'refs\/heads\/main' && steps\.classify\.outputs\.pipeline_mode == 'full' \}\}/);
  assert.match(workflow, /- name: Verify main-run reuse\r?\n\s+if: \$\{\{ github\.event_name == 'push' && needs\.review_scope\.outputs\.reuse_json != 'null' \}\}/);
  for (const job of [...Object.keys(REUSABLE_JOBS), 'e2e_functional', 'e2e_performance_ci']) {
    const block = workflow.split(/\r?\n(?=  [a-z_0-9]+:\r?\n)/).find((part) => part.startsWith(`  ${job}:`));
    assert.ok(block, job);
    assert.match(block.split(/\r?\n/).find((line) => line.startsWith('    if: ')), new RegExp(`!contains\\(fromJSON\\(needs\\.review_scope\\.outputs\\.reused_jobs_json \\|\\| '\\[\\]'\\), '${job}'\\) \\}\\}$`), job);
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
  const workflow = fs.readFileSync(path.join(__dirname, '..', '..', '.github', 'workflows', 'pr-gates.yml'), 'utf8');
  assert.match(workflow, /- name: Name the recorded pipeline selection\r?\n\s+if: \$\{\{ github\.event_name == 'pull_request' && github\.event\.pull_request\.head\.repo\.full_name == github\.repository && steps\.classify\.outputs\.pipeline_mode == 'full' \}\}/);
});
