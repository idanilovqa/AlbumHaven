const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createRequire } = require('node:module');
const { readPrGates } = require('../../scripts/ci/workflow-source.cjs');
const { copies, unitsOf } = require('../../scripts/ci/ci-waves.cjs');
const { applyPipelineSkips } = require('../../scripts/ci/classify-pr-review-scope.cjs');
const { ANDROID_JOBS, REQUIRED_JOBS, validateCloudVerificationGate } = require('../../scripts/ci/validate-cloud-verification-gate.cjs');
// The run's planned functional jobs (scripts/ci/plan-ci.cjs functional_jobs_json names).
const FUNCTIONAL_JOBS = ['functional-job-1', 'functional-job-2'];
const { FUNCTIONAL_CASE_COUNT } = require('../../scripts/ci/validate-functional-shards.cjs');
const { workflowJobOf } = require('../../scripts/ci/pipeline-change-class.cjs');
const { PERFORMANCE_PROFILES } = require('../../scripts/ci/resolve-ci-shard.cjs');

const scope = { mode: 'full', pipelineMode: 'full', functionalChange: true, functionalLines: 500 };
const trusted = { repository: 'owner/app', headRepository: 'owner/app' };

for (const [labels, skipReviews, skipTests] of [
  [[], true, false], [['skip_reviews'], true, false], [['run_reviews'], false, false],
  [['skip_reviews', 'run_reviews'], false, false], [['skip_tests'], true, true],
  [['skip_reviews', 'skip_tests'], true, true], [['skip_review'], true, false],
]) test(`pipeline controls honor exact labels: ${labels.join(',') || 'none'}`, () => {
  assert.deepEqual(applyPipelineSkips(scope, { ...trusted, labels }), {
    ...scope, mode: skipReviews ? 'none' : 'full', skipReviews, skipTests,
  });
  assert.equal(scope.mode, 'full', 'classification must not mutate the original review scope');
});

test('fork or missing repository context cannot activate pipeline skips', () => {
  for (const context of [{}, { repository: 'owner/app', headRepository: 'fork/app' }]) {
    assert.deepEqual(applyPipelineSkips(scope, { ...context, labels: ['skip_reviews', 'run_reviews', 'skip_tests'] }), {
      ...scope, skipReviews: false, skipTests: false,
    });
  }
});

test('review waiver permits complete tests but skipped tests never authorize release', () => {
  const jobResults = Object.fromEntries(REQUIRED_JOBS.map(name => [name, 'success']));
  jobResults.pr_agent_review = jobResults.codex_review = 'skipped';
  for (const name of ANDROID_JOBS) jobResults[name] = 'success';
  // The production-calibration performance shards restore the image its own job builds (P9-CI-047).
  jobResults.e2e_performance_library_image = 'success';
  jobResults.ci_ownership = 'success';
  jobResults.start_wave_two = 'success';
  jobResults.start_wave_three = 'success';
  // Every unit of the split jobs (tests/ci/ci-waves.json) in the original's wave; the copies have none and are skipped.
  for (const copy of copies()) jobResults[copy] = 'skipped';
  const selectedJobs = [...REQUIRED_JOBS, ...ANDROID_JOBS].filter(name => name.startsWith('test_') || name.startsWith('e2e_'));
  const performanceShards = ['synthetic-production-library-1', ...Object.keys(PERFORMANCE_PROFILES).filter((profile) => profile !== 'synthetic-production-library')];
  const mobileShards = ['1', '2', '3'];
  const waveLists = {
    ...Object.fromEntries(copies().map((copy) => [copy, []])),
    e2e_performance_ci: performanceShards,
    test_android_instrumentation: unitsOf('test_android_instrumentation'),
    test_python: unitsOf('test_python'),
    e2e_functional: FUNCTIONAL_JOBS.map((name) => ({ name, lanes: [`${name}-lane`] })),
    e2e_mobile: mobileShards,
    test_android: unitsOf('test_android'),
  };
  const input = { mode: 'trusted', pipelineMode: 'full', reviewMode: 'none', isDraft: false, changeClass: 'full', selectedJobs, functionalJobs: FUNCTIONAL_JOBS, plannedFunctionalJobs: FUNCTIONAL_JOBS, performanceShards, performanceRunShards: performanceShards, mobileShards, waveLists, jobResults };
  assert.equal(validateCloudVerificationGate(input).conclusion, 'success');
  for (const name of [...REQUIRED_JOBS, ...ANDROID_JOBS].filter(name => name.startsWith('test_') || name.startsWith('e2e_'))) {
    assert.equal(validateCloudVerificationGate({ ...input, jobResults: { ...jobResults, [name]: 'skipped' } }).conclusion, 'failure');
  }
  for (const reviewMode of ['full', 'incremental']) {
    assert.equal(validateCloudVerificationGate({ ...input, reviewMode }).conclusion, 'failure', `run_reviews ${reviewMode} mode requires reviews`);
  }
});

test('workflow honors test skips without publishing a false reviewed baseline', () => {
  const workflow = readPrGates();
  const suites = [...REQUIRED_JOBS, ...ANDROID_JOBS].filter(name => name.startsWith('test_') || name.startsWith('e2e_'));
  for (const name of new Set(suites.map(workflowJobOf))) {
    const start = workflow.indexOf(`  ${name}:`);
    const next = workflow.slice(start + 3).search(/^  [a-z0-9_]+:\s*$/m);
    const block = workflow.slice(start, next < 0 ? undefined : start + 3 + next);
    assert.match(block, /needs\.review_scope\.outputs\.skip_tests != 'true'/, name);
  }
  assert.match(workflow, /skip_reviews: \$\{\{ steps\.classify\.outputs\.skip_reviews \}\}/);
  assert.match(workflow, /skip_tests: \$\{\{ steps\.classify\.outputs\.skip_tests \}\}/);
  const marker = workflow.slice(workflow.indexOf('      - name: Record successfully reviewed head'));
  assert.match(marker.split('uses:')[0], /needs\.review_scope\.outputs\.skip_reviews != 'true'/);
  assert.match(workflow, /name === 'skip_reviews'\) \? 'skip_reviews' : 'default'/);
  assert.match(workflow, /skipped by default; add the run_reviews label/);
  assert.match(workflow, /name: pr1-review-waiver-\$\{\{ github\.run_id \}\}-\$\{\{ github\.run_attempt \}\}/);
});

test('CLI emits independent controls while retaining every full test family', () => {
  const filename = path.join(__dirname, '../../scripts/ci/classify-pr-review-scope.cjs');
  const localRequire = createRequire(filename);
  for (const labels of [[], ['skip_reviews'], ['run_reviews'], ['skip_reviews', 'run_reviews'], ['skip_tests'], ['skip_reviews', 'skip_tests']]) {
    let output = '';
    const module = { exports: {} };
    vm.runInNewContext(fs.readFileSync(filename, 'utf8'), {
      module, __dirname: path.dirname(filename),
      require(name) {
        if (name === 'node:fs') return {
          readFileSync: () => JSON.stringify({ pull_request: { head: { repo: { full_name: 'owner/app' } } } }),
          appendFileSync: (_filename, value) => { output += value; },
          // The selected functional cases' file (classify-pr-review-scope.cjs functional_cases_file).
          mkdirSync: () => {},
          writeFileSync: () => {},
        };
        if (name === 'node:child_process') return { execFileSync: (_command, args) => (
          args[0] === 'merge-base' ? 'a'.repeat(40) : '10\t2\tmusic_app/app.py\n'
        ) };
        return localRequire(name);
      },
      process: { stdout: { write() {} }, stderr: { write() {} } },
    }, { filename });
    module.exports.runCli({
      // A pull request becoming ready for review runs the merge-candidate tier.
      PR_EVENT_ACTION: 'ready_for_review', PR_BASE_SHA: 'a'.repeat(40), PR_HEAD_SHA: 'b'.repeat(40),
      PR_LABELS_JSON: JSON.stringify(labels), GITHUB_EVENT_PATH: 'event.json',
      GITHUB_REPOSITORY: 'owner/app', GITHUB_OUTPUT: 'output',
    });
    const values = Object.fromEntries(output.trim().split('\n').map(line => {
      const split = line.indexOf('='); return [line.slice(0, split), line.slice(split + 1)];
    }));
    const runReviews = labels.includes('run_reviews');
    assert.equal(values.mode, runReviews ? 'full' : 'none');
    assert.equal(values.skip_reviews, String(!runReviews));
    assert.equal(values.skip_tests, String(labels.includes('skip_tests')));
    assert.equal(values.pipeline_mode, 'full');
    assert.equal(values.functional_change, 'true');
    assert.equal(values.functional_case_count, String(FUNCTIONAL_CASE_COUNT), 'every functional case');
    assert.deepEqual(JSON.parse(values.performance_selection_json),
      Object.fromEntries(Object.entries(PERFORMANCE_PROFILES).map(([profile, config]) => [profile, config.targets])));
    assert.equal(values.run_phase7_auth, 'true');
    assert.equal(values.run_phase7_admin, 'true');
    assert.equal(values.run_mobile_e2e, 'true');
    assert.equal(values.run_android, 'false');
  }
});
