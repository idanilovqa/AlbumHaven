const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { jobSource, readPrGates } = require('../../scripts/ci/workflow-source.cjs');

const root = path.resolve(__dirname, '..', '..');
const workflowPath = path.join(root, '.github', 'workflows', 'pr-gates.yml');
const validatorPath = path.join(root, 'scripts', 'ci', 'validate-cloud-verification-gate.cjs');
const { pipelineTriggerErrors, workflowJobOf } = require(path.join(root, 'scripts', 'ci', 'pipeline-change-class.cjs'));
// The performance jobs of a complete run as the planner makes them from the checked-in times.
const PLANNED_PERFORMANCE_SHARDS = require(path.join(root, 'scripts', 'ci', 'pack-performance-shards.cjs'))
  .planPerformance({ store: require(path.join(root, 'scripts', 'ci', 'ci-times.cjs')).readStore(null).store }).jobs.map((job) => job.shard);
const LIBRARY_IMAGE_JOB = 'e2e_performance_library_image';
const OWNERSHIP_JOB = 'ci_ownership';
const START_WAVE_JOB = 'start_wave_two';
const START_WAVE_THREE_JOB = 'start_wave_three';
const ciWaves = require(path.join(root, 'scripts', 'ci', 'ci-waves.cjs'));
// The run's planned functional jobs (scripts/ci/plan-ci.cjs functional_jobs_json names) and phone shards.
const PLANNED_FUNCTIONAL_JOBS = Array.from({ length: 24 }, (_, index) => `functional-job-${index + 1}`);
const PLANNED_MOBILE_SHARDS = ['1', '2', '3'];
// The split definitions (tests/ci/ci-waves.json) as a plan may split them: performance, Python and functional over both
// their waves, every instrumentation leg, Android unit leg and phone shard in the original's wave and none in its copy's.
// A functional unit is its matrix entry, {name, lanes}.
const LEGS = ciWaves.unitsOf('test_android_instrumentation');
const half = Math.ceil(PLANNED_PERFORMANCE_SHARDS.length / 2);
const FUNCTIONAL_UNITS = PLANNED_FUNCTIONAL_JOBS.map((name) => ({ name, lanes: [`${name}-lane`] }));
const WAVE_LISTS = {
  e2e_performance_ci: PLANNED_PERFORMANCE_SHARDS.slice(0, half),
  e2e_performance_ci_wave3: PLANNED_PERFORMANCE_SHARDS.slice(half),
  test_android_instrumentation: LEGS,
  test_android_instrumentation_wave2: [],
  test_python: [6],
  test_python_wave2: [1, 2, 3, 4, 5, 7, 8],
  e2e_functional: FUNCTIONAL_UNITS.slice(0, 20),
  e2e_functional_wave2: FUNCTIONAL_UNITS.slice(20),
  e2e_mobile: PLANNED_MOBILE_SHARDS,
  e2e_mobile_wave2: [],
  test_android: ciWaves.unitsOf('test_android'),
  test_android_wave2: [],
};
// A copy's result as its original's when its list has units, else skipped.
function withCopies(jobResults) {
  for (const [original, { copy }] of Object.entries(ciWaves.WAVES.split)) {
    jobResults[copy] = WAVE_LISTS[copy].length ? jobResults[original] : 'skipped';
  }
  // Each start job succeeds when a job of its wave or a later one ran.
  for (const [wave, start] of Object.entries(ciWaves.WAVES.startJobs)) {
    jobResults[start] = Object.entries(ciWaves.DEFINITION_WAVES)
      .some(([definition, own]) => own >= Number(wave) && jobResults[definition] === 'success') ? 'success' : 'skipped';
  }
  return jobResults;
}

const REQUIRED_JOBS = [
  'test_js', 'test_components', 'test_node_windows', 'test_python', 'e2e_production_parity',
  'e2e_phase7_auth', 'e2e_phase7_admin', 'e2e_mobile', 'e2e_functional', 'e2e_performance_ci',
  'review_scope', 'review_prerequisites', 'pr_agent_review', 'codex_review',
];

const REVIEW_JOBS = ['pr_agent_review', 'codex_review'];
const ANDROID_JOBS = ['test_android', 'test_android_instrumentation'];


function validInput(mode = 'trusted', reviewMode = 'full') {
  const trusted = mode === 'trusted';
  const reviewExpectations = {
    none: ['skipped', 'skipped'],
    incremental: ['success', 'success'],
    full: ['success', 'success'],
  }[reviewMode];
  const jobResults = Object.fromEntries(REQUIRED_JOBS.map((job) => [job, trusted ? 'success' : (
    ['test_js', 'test_components', 'e2e_production_parity', 'review_scope', 'review_prerequisites'].includes(job) ? 'success' : 'skipped'
  )]));
  if (trusted) REVIEW_JOBS.forEach((job, index) => { jobResults[job] = reviewExpectations[index]; });
  for (const job of ANDROID_JOBS) jobResults[job] = 'skipped';
  jobResults[LIBRARY_IMAGE_JOB] = trusted ? 'success' : 'skipped';
  jobResults[OWNERSHIP_JOB] = trusted ? 'success' : 'skipped';
  // test_js runs in every full run, fork included, so the wave jobs always succeed here.
  withCopies(jobResults);
  return {
    mode,
    pipelineMode: 'full',
    reviewMode,
    changeClass: 'full',
    selectedJobs: REQUIRED_JOBS.filter((job) => job.startsWith('test_') || job.startsWith('e2e_')),
    functionalJobs: PLANNED_FUNCTIONAL_JOBS,
    plannedFunctionalJobs: PLANNED_FUNCTIONAL_JOBS,
    performanceShards: PLANNED_PERFORMANCE_SHARDS,
    performanceRunShards: PLANNED_PERFORMANCE_SHARDS,
    mobileShards: PLANNED_MOBILE_SHARDS,
    waveLists: structuredClone(WAVE_LISTS),
    jobResults,
  };
}

// The run's functional jobs, and the functional lists cut to them as review_scope cuts them (plan-ci.cjs wave-lists).
function withFunctionalJobs(input, functionalJobs) {
  const waveLists = { ...input.waveLists };
  for (const definition of ciWaves.definitionsOf('e2e_functional')) {
    waveLists[definition] = (WAVE_LISTS[definition] || []).filter(({ name }) => (functionalJobs || []).includes(name));
  }
  const extra = (functionalJobs || []).filter((name) => !PLANNED_FUNCTIONAL_JOBS.includes(name));
  waveLists.e2e_functional = [...waveLists.e2e_functional, ...extra.map((name) => ({ name, lanes: [`${name}-lane`] }))];
  return { ...input, functionalJobs, waveLists };
}

test('a trusted full run passes only when its functional matrix was every functional job of the run\'s plan', () => {
  const { validateCloudVerificationGate } = require(validatorPath);
  assert.equal(validateCloudVerificationGate(validInput()).conclusion, 'success');
  const planned = `e2e_functional must run all ${PLANNED_FUNCTIONAL_JOBS.length} functional jobs of the run's plan`;
  for (const functionalJobs of [[], PLANNED_FUNCTIONAL_JOBS.slice(1), [...PLANNED_FUNCTIONAL_JOBS, 'functional-job-32']]) {
    const input = withFunctionalJobs(validInput(), functionalJobs);
    // With no functional job left, both functional definitions are skipped.
    if (!functionalJobs.length) Object.assign(input.jobResults, { e2e_functional: 'skipped', e2e_functional_wave2: 'skipped' });
    const result = validateCloudVerificationGate(input);
    assert.equal(result.conclusion, 'failure');
    assert.deepEqual(result.errors.filter((error) => error !== 'full job e2e_functional must be success'), [planned], String(functionalJobs.length));
  }
  // Without the run's functional jobs the split lists cannot be checked either.
  assert.deepEqual(validateCloudVerificationGate({ ...validInput(), functionalJobs: undefined }).errors,
    ['functionalJobs must be an array', 'full job e2e_functional must be success', planned]);
  for (const plannedFunctionalJobs of [undefined, []]) {
    const input = { ...withFunctionalJobs(validInput(), []), plannedFunctionalJobs };
    Object.assign(input.jobResults, { e2e_functional: 'skipped', e2e_functional_wave2: 'skipped' });
    const result = validateCloudVerificationGate(input);
    assert.deepEqual(result.errors.filter((error) => error !== 'full job e2e_functional must be success'),
      ['e2e_functional was selected, but the run\'s plan has no functional job']);
  }
  const workflow = readPrGates();
  const gate = workflow.slice(workflow.indexOf('- name: Validate trusted cloud conclusion'));
  assert.match(gate, /\n {10}FUNCTIONAL_JOBS_JSON: \$\{\{ needs\.review_scope\.outputs\.functional_jobs_run_json \}\}/);
  assert.match(gate, /\n {10}PLANNED_FUNCTIONAL_JOBS_JSON: \$\{\{ needs\.review_scope\.outputs\.functional_jobs_json \}\}/);
  assert.match(gate, /functionalJobs = @\(\$env:FUNCTIONAL_JOBS_JSON \| ConvertFrom-Json \| ForEach-Object \{ \$_\.name \}\)/);
  assert.match(gate, /plannedFunctionalJobs = @\(\$env:PLANNED_FUNCTIONAL_JOBS_JSON \| ConvertFrom-Json \| ForEach-Object \{ \$_\.name \}\)/);
});

test('workflow defines the cancellable Cloud Verification Gate for pull-request, merge-queue and merged-head runs', () => {
  const workflow = readPrGates();
  assert.deepEqual(pipelineTriggerErrors(workflow), []);
  assert.match(workflow, /cloud_verification_gate:\s*\r?\n\s+name: \$\{\{ \([^\n]*\) && 'Ignored label event' \|\| 'Cloud Verification Gate' \}\}/);
  const gate = workflow.slice(workflow.indexOf('  cloud_verification_gate:'));
  // Skipped only with the classifier, which only an ignored label event skips.
  assert.match(gate, /if: \$\{\{ !cancelled\(\) && needs\.review_scope\.result != 'skipped' \}\}/);
  // One job runs both Phase 7 suites; the gate reads each suite's own result from its outputs.
  for (const job of new Set(REQUIRED_JOBS.map(workflowJobOf))) {
    assert.match(gate, new RegExp(`\\s+- ${job}\\r?$`, 'm'));
  }
  assert.match(gate, /e2e_phase7_auth = \$env:PHASE7_AUTH_RESULT/);
  assert.ok(gate.includes('e2e_phase7_auth: needs.e2e_phase7.outputs.auth_result || "skipped",'));
  // Question 41: the admin suite runs as two shards; the gate reads both shards' joined result.
  assert.match(gate, /\s+- e2e_phase7_boundary\r?$/m);
  assert.ok(gate.includes('e2e_phase7_admin = [string](node scripts/ci/join-shard-results.cjs $env:PHASE7_ADMIN_RESULT $env:PHASE7_ADMIN_BOUNDARY_RESULT)'));
  assert.ok(gate.includes("PHASE7_ADMIN_BOUNDARY_RESULT: ${{ needs.e2e_phase7_boundary.outputs.admin_result || 'skipped' }}"));
  assert.match(gate, /e2e_phase7_admin: require\("\.\/scripts\/ci\/join-shard-results\.cjs"\)\.joinShardResults\(\[\s*needs\.e2e_phase7\.outputs\.admin_result \|\| "skipped",\s*needs\.e2e_phase7_boundary\.outputs\.admin_result \|\| "skipped",/);
  assert.doesNotMatch(gate, /merge_cloud_reports|deploy_cloud_reports|cloud-test-report-/);
  assert.match(gate, new RegExp(`\\s+- ${LIBRARY_IMAGE_JOB}\\r?$`, 'm'));
  assert.match(gate, /PERFORMANCE_LIBRARY_IMAGE_RESULT: \$\{\{ needs\.e2e_performance_library_image\.result \}\}/);
  assert.match(gate, /e2e_performance_library_image = \$env:PERFORMANCE_LIBRARY_IMAGE_RESULT/);
  assert.match(gate, /PERFORMANCE_SHARDS_JSON: \$\{\{ needs\.review_scope\.outputs\.performance_shards_json \}\}/);
  assert.match(gate, /performanceShards = @\(\$env:PERFORMANCE_SHARDS_JSON \| ConvertFrom-Json\)/);
  assert.match(gate, /Non-authoritative fork conclusion/);
  assert.match(gate, /Non-authoritative fork conclusion:[\s\S]*maintainer must move or retrigger the pull request head in the trusted same-repository context[\s\S]*exit 1/);
  assert.match(gate, /validate-cloud-verification-gate\.cjs/);
});

test('workflow holds every test family behind successful review prerequisites', () => {
  const workflow = readPrGates();
  assert.match(workflow, /review_scope:\s*\r?\n\s+name: PR Review Scope/);
  assert.match(workflow, /node scripts\/ci\/classify-pr-review-scope\.cjs/);
  assert.match(workflow, /mode: \$\{\{ steps\.classify\.outputs\.mode \}\}/);
  assert.match(workflow, /PR_LAST_REVIEWED_SHA: \$\{\{ steps\.baseline\.outputs\.result \}\}/);
  assert.match(workflow, /album-haven-reviewed-head:/);
  assert.match(workflow, /listWorkflowRunsForRepo/);
  assert.match(workflow, /run\.conclusion === 'success'/);
  assert.match(workflow, /run\.pull_requests\?\.some\(\(pr\) => pr\.number === context\.payload\.pull_request\.number\)/);
  assert.match(workflow, /startedAt <= commentUpdatedAt/);
  assert.match(workflow, /commentUpdatedAt <= completedAt/);

  const prAgent = workflow.slice(workflow.indexOf('  pr_agent_review:'), workflow.indexOf('  codex_review_plan:'));
  const codex = workflow.slice(workflow.indexOf('  codex_review:'), workflow.indexOf('  review_prerequisites:'));
  assert.doesNotMatch(workflow, /ai_code_review|AI_CODE_REVIEW|deep-review\.md/);
  assert.equal((workflow.match(/uses: \.\/\.tmp\/codex-action/g) || []).length, 2);
  assert.equal((workflow.match(/ref: 86365089eb2b84e0a8fb0717b304f8bdcb13b20e/g) || []).length, 2);
  for (const block of [prAgent, codex]) {
    assert.match(block, /needs\.review_scope\.result == 'success'/);
    assert.doesNotMatch(block, /needs\.(?:e2e_|review_prerequisites)/);
    assert.match(block, /if: \$\{\{ !cancelled\(\)/);
    assert.equal((block.match(/^      - (?:review_scope|pr_agent_review|codex_review)$/gm) || []).length, 1);
  }
  assert.match(prAgent, /github_action_config\.handle_push_trigger: "\$\{\{ github\.event\.action == 'synchronize' \}\}"/);
  assert.match(prAgent, /\["\/review -i"\]/);
  assert.match(prAgent, /\["\/review"\]/);
  assert.match(codex, /BASE_SHA: \$\{\{ needs\.review_scope\.outputs\.base_sha \}\}/);
  assert.match(codex, /HEAD_SHA: \$\{\{ needs\.review_scope\.outputs\.head_sha \}\}/);
  assert.match(codex, /validate-codex-review-verdict\.cjs codex-output\.md/);

  for (const jobName of [
    'test_js', 'test_components', 'test_node_windows', 'test_python', 'e2e_production_parity',
    'e2e_phase7', 'e2e_mobile', 'e2e_functional', 'e2e_performance_ci',
  ]) {
    const start = workflow.indexOf(`  ${jobName}:`);
    const nextJob = workflow.slice(start + 3).match(/^  [a-z0-9_]+:\s*$/m);
    const next = nextJob ? start + 3 + nextJob.index : -1;
    const block = workflow.slice(start, next < 0 ? workflow.length : next);
    assert.match(block, /pr_agent_review/);
    assert.match(block, /codex_review/);
    assert.match(block, /^      - review_prerequisites\r?$/m);
    assert.match(block, /if: \$\{\{ !cancelled\(\) && needs\.review_prerequisites\.result == 'success'/);
  }

  const gate = workflow.slice(workflow.indexOf('  cloud_verification_gate:'));
  assert.match(gate, /REVIEW_MODE: \$\{\{ needs\.review_scope\.outputs\.mode \}\}/);
  assert.match(gate, /reviewMode = \$env:REVIEW_MODE/);
  assert.match(gate, /Record successfully reviewed head/);
});

test('Phase 7 focused exact runs grep requested FTC cases and related runs expand to the suite', () => {
  const workflow = readPrGates();
  const jobBlock = (name) => {
    const start = workflow.indexOf(`  ${name}:`);
    const nextJob = workflow.slice(start + 3).match(/^  [a-z0-9_]+:\s*$/m);
    return workflow.slice(start, nextJob ? start + 3 + nextJob.index : workflow.length);
  };
  // Each suite step carries its own focused selection; the admin suite runs in two shard jobs.
  for (const [job, suite] of [['e2e_phase7', 'auth'], ['e2e_phase7', 'admin'], ['e2e_phase7_boundary', 'admin']]) {
    const block = jobBlock(job);
    const from = block.indexOf(`        id: phase7_${suite}`);
    const step = block.slice(from, from + block.slice(from).search(new RegExp(`node node_modules/@playwright/test/cli\\.js test --config=playwright\\.phase7-${suite}\\.config\\.js(?: @files)?\\r?\\n`)));
    if (suite === 'admin') assert.match(step, /--grep \$casePattern --pass-with-no-tests @files/);
    assert.match(step, /FOCUSED_STAGE: \$\{\{ needs\.review_scope\.outputs\.focused_stage \}\}/);
    assert.match(step, /FOCUSED_EXACT_CASES_JSON: \$\{\{ needs\.review_scope\.outputs\.focused_exact_cases_json \}\}/);
    assert.match(step, /if \(\$env:FOCUSED_STAGE -eq "exact"\)/);
    assert.match(step, /\[regex\]::Escape/);
    assert.match(step, new RegExp(`node node_modules/@playwright/test/cli\\.js test --config=playwright\\.phase7-${suite}\\.config\\.js --grep`));
  }
});

test('trusted gate accepts the reviewer matrix for each review mode', () => {
  assert.equal(fs.existsSync(validatorPath), true, 'cloud gate validator must exist');
  const { validateCloudVerificationGate } = require(validatorPath);
  for (const reviewMode of ['none', 'incremental', 'full']) {
    assert.deepEqual(validateCloudVerificationGate(validInput('trusted', reviewMode)), {
      authoritative: true,
      conclusion: 'success',
      errors: [],
    });
  }
});

test('trusted full gate rejects focused pipeline mode', () => {
  const { validateCloudVerificationGate } = require(validatorPath);
  const input = validInput();
  input.pipelineMode = 'focused-e2e';
  assert.equal(validateCloudVerificationGate(input).conclusion, 'failure');
});

test('trusted gate fails closed for missing and non-success foundation or E2E results', () => {
  const { validateCloudVerificationGate } = require(validatorPath);
  for (const job of REQUIRED_JOBS.filter((name) => !REVIEW_JOBS.includes(name))) {
    for (const conclusion of [undefined, 'failure', 'cancelled', 'skipped']) {
      const input = validInput();
      input.jobResults[job] = conclusion;
      const result = validateCloudVerificationGate(input);
      assert.equal(result.authoritative, true);
      assert.equal(result.conclusion, 'failure');
      assert.ok(result.errors.length > 0);
    }
  }
});

test('trusted gate rejects reviewer results that do not match the selected mode', () => {
  const { validateCloudVerificationGate } = require(validatorPath);
  for (const reviewMode of ['none', 'incremental', 'full']) {
    for (const job of REVIEW_JOBS) {
      const input = validInput('trusted', reviewMode);
      input.jobResults[job] = input.jobResults[job] === 'success' ? 'skipped' : 'success';
      assert.equal(validateCloudVerificationGate(input).conclusion, 'failure');
    }
  }
  assert.equal(validateCloudVerificationGate({ ...validInput(), reviewMode: 'unknown' }).conclusion, 'failure');
  assert.equal(validateCloudVerificationGate({ ...validInput(), reviewMode: undefined }).conclusion, 'failure');
});

test('fork conclusion is non-authoritative, portable-only, and deterministic', () => {
  const { validateCloudVerificationGate } = require(validatorPath);
  assert.deepEqual(validateCloudVerificationGate(validInput('fork')), {
    authoritative: false,
    conclusion: 'non-authoritative',
    errors: [],
  });
  const portableFailure = validInput('fork');
  portableFailure.jobResults.test_js = 'failure';
  assert.equal(validateCloudVerificationGate(portableFailure).conclusion, 'failure');
  const secretJobRan = validInput('fork');
  secretJobRan.jobResults.test_python = 'success';
  assert.equal(validateCloudVerificationGate(secretJobRan).conclusion, 'failure');
});


function prerequisiteInput({ mode = 'trusted', pipelineMode = 'full', reviewMode = 'full', isDraft = false } = {}) {
  const input = validInput(mode, reviewMode);
  Object.assign(input, { pipelineMode, isDraft });
  if (mode === 'fork' || isDraft || pipelineMode === 'focused-e2e') {
    for (const job of REVIEW_JOBS) input.jobResults[job] = 'skipped';
  }
  return input;
}

test('review prerequisites accept only the exact applicable reviewer matrix in every supported context', () => {
  const { validateReviewPrerequisites } = require(validatorPath);
  for (const mode of ['trusted', 'fork']) {
    for (const isDraft of [false, true]) {
      for (const reviewMode of ['none', 'incremental', 'full']) {
        const input = prerequisiteInput({ mode, isDraft, reviewMode });
        assert.equal(validateReviewPrerequisites(input).conclusion, 'success', JSON.stringify(input));
        for (const job of REVIEW_JOBS) {
          for (const result of [undefined, 'failure', 'cancelled', 'skipped', 'success']) {
            if (result === input.jobResults[job]) continue;
            const changed = { ...input, jobResults: { ...input.jobResults, [job]: result } };
            assert.equal(validateReviewPrerequisites(changed).conclusion, 'failure', JSON.stringify(changed));
          }
        }
      }
      const focused = prerequisiteInput({ mode, isDraft, reviewMode: 'none', pipelineMode: 'focused-e2e' });
      assert.equal(validateReviewPrerequisites(focused).conclusion, 'success');
      focused.jobResults.codex_review = 'success';
      assert.equal(validateReviewPrerequisites(focused).conclusion, 'failure');
    }
  }
});

test('review prerequisites reject unavailable scope and malformed applicability context', () => {
  const { validateReviewPrerequisites } = require(validatorPath);
  for (const result of [undefined, 'failure', 'cancelled', 'skipped']) {
    const input = prerequisiteInput();
    input.jobResults.review_scope = result;
    assert.equal(validateReviewPrerequisites(input).conclusion, 'failure');
  }
  for (const patch of [
    { mode: undefined }, { mode: 'other' }, { pipelineMode: undefined }, { pipelineMode: 'other' },
    { reviewMode: undefined }, { reviewMode: 'other' }, { reviewMode: 'constructor' },
    { isDraft: undefined }, { isDraft: 'false' },
    { pipelineMode: 'focused-e2e', reviewMode: 'full' },
  ]) assert.equal(validateReviewPrerequisites({ ...prerequisiteInput(), ...patch }).conclusion, 'failure');
});

test('workflow review prerequisite uses explicit PR context and final gates require its result', () => {
  const workflow = readPrGates();
  const gate = workflow.slice(workflow.indexOf('  review_prerequisites:'), workflow.indexOf('  focused_e2e_gate:'));
  assert.match(gate, /if: \$\{\{ !cancelled\(\) && needs\.review_scope\.result != 'skipped' \}\}/);
  assert.match(gate, /--review-prerequisites/);
  assert.match(gate, /IS_DRAFT: \$\{\{ github\.event\.pull_request\.draft == true \}\}/);
  // The merged head is pushed by this repository, so it is trusted like a same-repository pull request.
  assert.match(gate, /REVIEW_CONTEXT: \$\{\{ \(github\.event_name == 'push' \|\| github\.event_name == 'merge_group' \|\| github\.event\.pull_request\.head\.repo\.full_name == github\.repository\) && 'trusted' \|\| 'fork' \}\}/);
  assert.doesNotMatch(gate, /secrets\.|issues: write|pull-requests: write/);
  for (const name of ['review_scope', ...REVIEW_JOBS]) assert.match(gate, new RegExp(`^      - ${name}\\r?$`, 'm'));
  for (const name of ['focused_e2e_gate', 'cloud_verification_gate']) {
    const start = workflow.indexOf(`  ${name}:`);
    const block = workflow.slice(start, name === 'focused_e2e_gate' ? workflow.indexOf('  cloud_verification_gate:') : undefined);
    assert.match(block, /^      - review_prerequisites\r?$/m);
    assert.match(block, /REVIEW_PREREQUISITES_RESULT: \$\{\{ needs\.review_prerequisites\.result \}\}/);
    assert.match(block, /review_prerequisites = \$env:REVIEW_PREREQUISITES_RESULT/);
  }
  assert.doesNotMatch(workflow, /^    if: .*always\(\)/m, 'job conditions must permit cancellation');
  assert.match(workflow, /^        if: .*always\(\)/m, 'step cleanup and artifact collection remain unconditional');
});

test('Android jobs must succeed exactly when the classifier selected them, for trusted and fork runs', () => {
  const { validateCloudVerificationGate, ANDROID_JOBS: exported } = require(validatorPath);
  assert.deepEqual(exported, ANDROID_JOBS);
  for (const mode of ['trusted', 'fork']) {
    const passing = mode === 'trusted' ? 'success' : 'non-authoritative';
    const unchanged = validInput(mode);
    assert.equal(validateCloudVerificationGate(unchanged).conclusion, passing);
    const changed = { ...unchanged, selectedJobs: [...unchanged.selectedJobs, ...ANDROID_JOBS], jobResults: { ...unchanged.jobResults } };
    for (const job of ANDROID_JOBS) changed.jobResults[job] = 'success';
    assert.equal(validateCloudVerificationGate(changed).conclusion, passing);
    for (const job of ANDROID_JOBS) {
      for (const result of [undefined, 'failure', 'cancelled', 'skipped']) {
        const input = { ...changed, jobResults: { ...changed.jobResults, [job]: result } };
        assert.equal(validateCloudVerificationGate(input).conclusion, 'failure', `${mode} ${job} ${result}`);
      }
      const ranUnneeded = { ...unchanged, jobResults: { ...unchanged.jobResults, [job]: 'success' } };
      assert.equal(validateCloudVerificationGate(ranUnneeded).conclusion, 'failure');
    }
    for (const selectedJobs of [undefined, 'test_js']) {
      assert.equal(validateCloudVerificationGate({ ...unchanged, selectedJobs }).conclusion, 'failure');
    }
  }
});

const TEST_JOBS = [...REQUIRED_JOBS.filter((job) => job.startsWith('test_') || job.startsWith('e2e_')), ...ANDROID_JOBS];

function classInput(changeClass, selectedJobs, mode = 'trusted') {
  const input = validInput(mode, 'none');
  const portable = ['test_js', 'test_components', 'e2e_production_parity', ...ANDROID_JOBS];
  for (const job of TEST_JOBS) {
    input.jobResults[job] = selectedJobs.includes(job) && (mode === 'trusted' || portable.includes(job)) ? 'success' : 'skipped';
  }
  input.jobResults[LIBRARY_IMAGE_JOB] = input.jobResults.e2e_performance_ci;
  input.jobResults[OWNERSHIP_JOB] = [input.jobResults.e2e_functional, input.jobResults.e2e_performance_ci].includes('success') ? 'success' : 'skipped';
  withCopies(input.jobResults);
  return { ...input, changeClass, selectedJobs };
}

test('the library image job must succeed exactly when a shard that restores it ran', () => {
  const { validateCloudVerificationGate } = require(validatorPath);
  const conclusion = (input) => validateCloudVerificationGate(input).conclusion;
  const withImage = (input, result, performanceShards = input.performanceShards) => ({
    ...input, performanceShards, jobResults: { ...input.jobResults, [LIBRARY_IMAGE_JOB]: result },
  });
  const full = validInput();
  for (const result of [undefined, 'failure', 'cancelled', 'skipped']) {
    assert.deepEqual(validateCloudVerificationGate(withImage(full, result)).errors, [`${LIBRARY_IMAGE_JOB} must be success`]);
  }
  // Only the production-calibration shards restore it; a run of the other shards skips the job.
  assert.equal(conclusion(withImage(full, 'skipped', ['synthetic-large-library', 'scan-library'])), 'success');
  assert.equal(conclusion(withImage(full, 'success', ['synthetic-large-library'])), 'failure');
  assert.equal(conclusion(withImage(full, 'success', ['synthetic-production-library-3'])), 'success');
  assert.deepEqual(validateCloudVerificationGate(withImage(full, 'success', null)).errors, ['performanceShards must be an array']);
  // Without the performance job, and in a fork, the image job never runs.
  const sharedFixture = classInput('shared-fixture', ['test_js', 'test_node_windows', 'test_python', ...ANDROID_JOBS]);
  assert.equal(conclusion(sharedFixture), 'success');
  assert.equal(conclusion(withImage(sharedFixture, 'success')), 'failure');
  assert.equal(conclusion(withImage(validInput('fork'), 'success')), 'failure');
});

test('the one ownership check must succeed whenever functional or performance ran', () => {
  const { validateCloudVerificationGate } = require(validatorPath);
  const withOwnership = (input, result) => ({ ...input, jobResults: { ...input.jobResults, [OWNERSHIP_JOB]: result } });
  const full = validInput();
  assert.equal(validateCloudVerificationGate(full).conclusion, 'success');
  // Missing, skipped, cancelled and failed all block.
  for (const result of [undefined, 'skipped', 'cancelled', 'failure']) {
    assert.deepEqual(validateCloudVerificationGate(withOwnership(full, result)).errors, [`${OWNERSHIP_JOB} must be success`]);
  }
  // Functional alone (ci-only) still needs it; without functional and performance it must not run.
  const ciOnly = classInput('ci-only', ['test_js', 'e2e_functional']);
  assert.equal(validateCloudVerificationGate(ciOnly).conclusion, 'success');
  assert.equal(validateCloudVerificationGate(withOwnership(ciOnly, 'skipped')).conclusion, 'failure');
  const docsOnly = classInput('docs-only', []);
  assert.equal(validateCloudVerificationGate(docsOnly).conclusion, 'success');
  assert.equal(validateCloudVerificationGate(withOwnership(docsOnly, 'success')).conclusion, 'failure');
  // A fork runs neither suite, so the check never runs there.
  assert.ok(validateCloudVerificationGate(withOwnership(validInput('fork'), 'success')).errors.includes(`${OWNERSHIP_JOB} must be skipped`));
});

test('each start wave job blocks under its own name when it did not succeed, and must not run alone', () => {
  const { validateCloudVerificationGate } = require(validatorPath);
  assert.deepEqual(Object.values(ciWaves.WAVES.startJobs), [START_WAVE_JOB, START_WAVE_THREE_JOB]);
  const withWave = (input, start, result) => ({ ...input, jobResults: { ...input.jobResults, [start]: result } });
  for (const [wave, start] of Object.entries(ciWaves.WAVES.startJobs)) {
    // Its jobs, and those of the later waves, were skipped because it failed or was cancelled: the gate names it.
    const waveFailed = (input, result) => {
      const failed = withWave(input, start, result);
      for (const [definition, own] of Object.entries(ciWaves.DEFINITION_WAVES)) if (own >= Number(wave)) failed.jobResults[definition] = 'skipped';
      return failed;
    };
    for (const mode of ['trusted', 'fork']) {
      for (const result of [undefined, 'skipped', 'cancelled', 'failure']) {
        const { conclusion, errors } = validateCloudVerificationGate(waveFailed(validInput(mode), result));
        assert.equal(conclusion, 'failure');
        assert.ok(errors.includes(`${start} must be success`), `${mode} ${start} ${result}: ${errors}`);
      }
    }
  }
  // A class whose selection has no job after wave one skips the start jobs, and a run of either then fails.
  const docsOnly = classInput('docs-only', []);
  assert.equal(validateCloudVerificationGate(docsOnly).conclusion, 'success');
  for (const start of [START_WAVE_JOB, START_WAVE_THREE_JOB]) {
    assert.equal(docsOnly.jobResults[start], 'skipped');
    assert.deepEqual(validateCloudVerificationGate(withWave(docsOnly, start, 'success')).errors, [`${start} must be skipped`]);
  }
});

// Seeded defects of a split definition (tests/ci/ci-waves.json): each unit in exactly one list, counted over the original
// and its copy together; a definition with units must succeed and one without must be skipped.
test('a split job passes only when each unit is in one list and each definition ran exactly its list', () => {
  const { validateCloudVerificationGate } = require(validatorPath);
  // The Android jobs run, so both split jobs have their units.
  const errors = (change) => {
    const input = validInput();
    input.selectedJobs = [...input.selectedJobs, ...ANDROID_JOBS];
    for (const job of ANDROID_JOBS) input.jobResults[job] = 'success';
    change(input);
    return validateCloudVerificationGate(input).errors;
  };
  const [first, second] = WAVE_LISTS.e2e_performance_ci;
  const [leg] = LEGS;
  assert.deepEqual(errors(() => {}), []);
  // An empty list skips its definition, and the gate accepts the skip; a list split over both runs both.
  assert.deepEqual(errors((input) => {
    input.waveLists.test_android_instrumentation = LEGS.slice(0, 2);
    input.waveLists.test_android_instrumentation_wave2 = LEGS.slice(2);
    input.jobResults.test_android_instrumentation_wave2 = 'success';
  }), []);
  // A copy with planned units that was skipped, cancelled, failed or is missing is red under its own name.
  for (const result of ['skipped', 'cancelled', 'failure', undefined]) {
    assert.ok(errors((input) => { input.jobResults.e2e_performance_ci_wave3 = result; })
      .includes(`e2e_performance_ci_wave3 must be success: its list has ${WAVE_LISTS.e2e_performance_ci_wave3.length} units`), String(result));
  }
  // A definition that ran without planned units, or was skipped with them, is red.
  assert.ok(errors((input) => { input.jobResults.test_android_instrumentation_wave2 = 'success'; })
    .includes('test_android_instrumentation_wave2 must be skipped: its list has 0 units'));
  assert.ok(errors((input) => { input.waveLists.test_android_instrumentation_wave2 = LEGS; input.waveLists.test_android_instrumentation = []; })
    .includes(`test_android_instrumentation_wave2 must be success: its list has ${LEGS.length} units`));
  // A unit in both lists, in neither, or one the run does not run.
  assert.ok(errors((input) => { input.waveLists.e2e_performance_ci_wave3.push(first); })
    .includes(`e2e_performance_ci's lists must hold ${first} exactly once, not 2 times`));
  assert.ok(errors((input) => { input.waveLists.e2e_performance_ci = input.waveLists.e2e_performance_ci.filter((shard) => shard !== second); })
    .includes(`e2e_performance_ci's lists must hold ${second} exactly once, not 0 times`));
  assert.ok(errors((input) => { input.performanceRunShards = input.performanceRunShards.filter((shard) => shard !== first); })
    .includes(`e2e_performance_ci's lists name ${first}, which this run does not run`));
  assert.ok(errors((input) => { input.waveLists.test_android_instrumentation = LEGS.slice(1); })
    .includes(`test_android_instrumentation's lists must hold ${leg.job} exactly once, not 0 times`));
  assert.ok(errors((input) => { input.waveLists.test_android_instrumentation_wave2 = [{ job: 'api30-new', title: 'API 30 new', api: 30 }]; input.jobResults.test_android_instrumentation_wave2 = 'success'; })
    .includes("test_android_instrumentation's lists name api30-new, which this run does not run"));
  // Lists the gate was not handed are red.
  assert.deepEqual(errors((input) => { delete input.waveLists.test_android_instrumentation_wave2; }).slice(0, 1),
    ['waveLists must give test_android_instrumentation_wave2 its list']);
  assert.ok(errors((input) => { delete input.performanceRunShards; }).includes('performanceRunShards must be an array'));
  // A whole job main reused is skipped in both definitions, whatever its lists hold.
  const reused = { ...validInput('trusted', 'none'), event: 'push', reuseJson: JSON.stringify({ runId: 7, runAttempt: 1, jobs: ['e2e_performance_ci'], functionalLegs: [], performanceLegs: [] }) };
  reused.jobResults = { ...reused.jobResults, e2e_performance_ci: 'skipped', e2e_performance_ci_wave3: 'skipped' };
  assert.deepEqual(validateCloudVerificationGate(reused).errors, []);
  reused.jobResults.e2e_performance_ci_wave3 = 'success';
  assert.ok(validateCloudVerificationGate(reused).errors.includes(`e2e_performance_ci_wave3 must be skipped: its list has ${WAVE_LISTS.e2e_performance_ci_wave3.length} units`));
});

// The four copies of 0.12.211 (Python, functional, phone, Android unit): each with all its units in the original and
// none in the copy, and with none in the original and all in the copy. The gate accepts a skipped definition only for
// an empty list.
test('each new copy and its original pass skipped only with an empty list, in both directions', () => {
  const { validateCloudVerificationGate } = require(validatorPath);
  for (const original of ['test_python', 'e2e_functional', 'e2e_mobile', 'test_android']) {
    const { copy } = ciWaves.WAVES.split[original];
    const all = [...WAVE_LISTS[original], ...WAVE_LISTS[copy]];
    for (const [empty, full] of [[copy, original], [original, copy]]) {
      const run = (results) => {
        const input = validInput();
        input.selectedJobs = [...input.selectedJobs, ...ANDROID_JOBS];
        for (const job of ANDROID_JOBS) input.jobResults[job] = 'success';
        withCopies(input.jobResults);
        input.waveLists[empty] = [];
        input.waveLists[full] = all;
        Object.assign(input.jobResults, { [empty]: 'skipped', [full]: 'success' }, results);
        return validateCloudVerificationGate(input).errors;
      };
      assert.deepEqual(run({}), [], `${empty} empty`);
      // The empty one ran: red under its own name.
      assert.ok(run({ [empty]: 'success' }).includes(`${empty} must be skipped: its list has 0 units`), `${empty} ran`);
      // The one with every unit skipped, cancelled, failed or missing: red under its own name, and the job is red.
      for (const result of ['skipped', 'cancelled', 'failure', undefined]) {
        const errors = run({ [full]: result });
        assert.ok(errors.includes(`${full} must be success: its list has ${all.length} units`), `${full} ${result}`);
        assert.ok(errors.includes(`full job ${original} must be success`), `${original} ${result}`);
      }
    }
  }
});

test('the gate accepts skipped test jobs only where the recorded change class skips them', () => {
  const { validateCloudVerificationGate } = require(validatorPath);
  const classes = {
    'docs-only': [],
    'android-only': ['test_js', ...ANDROID_JOBS],
    'shared-fixture': ['test_js', 'test_node_windows', 'test_python', ...ANDROID_JOBS],
    'ci-only': ['test_js', 'e2e_functional'],
  };
  for (const [changeClass, selected] of Object.entries(classes)) {
    for (const mode of ['trusted', 'fork']) {
      const input = classInput(changeClass, selected, mode);
      assert.equal(validateCloudVerificationGate(input).conclusion, mode === 'trusted' ? 'success' : 'non-authoritative', `${changeClass} ${mode}`);
    }
    const input = classInput(changeClass, selected);
    // Recording a class that skips more than the jobs that actually ran never passes the gate.
    for (const job of selected) {
      assert.equal(validateCloudVerificationGate({ ...input, jobResults: { ...input.jobResults, [job]: 'skipped' } }).conclusion, 'failure', `${changeClass} ${job}`);
    }
    // The skipped jobs of the full matrix pass only under a class whose map skips them.
    assert.equal(validateCloudVerificationGate({ ...input, changeClass: 'full' }).conclusion, 'failure', changeClass);
  }
  assert.equal(validateCloudVerificationGate(classInput('shared-fixture', [...classes['shared-fixture'], 'e2e_performance_ci'])).conclusion, 'success');
  for (const [changeClass, selected] of [
    ['docs-only', ['test_js']],
    ['android-only', ['test_js', 'test_python', ...ANDROID_JOBS]],
    ['android-only', ['test_js', 'test_android']],
    ['shared-fixture', ['test_js', 'test_python', ...ANDROID_JOBS]],
    ['shared-fixture', [...classes['shared-fixture'], 'e2e_functional']],
    ['ci-only', ['e2e_functional']],
    ['unknown', []],
    [undefined, []],
  ]) assert.equal(validateCloudVerificationGate(classInput(changeClass, selected)).conclusion, 'failure', `${changeClass} ${selected}`);
});

test('workflow runs the Android jobs behind reviews only for Android changes and gates on them', () => {
  const workflow = readPrGates();
  assert.match(workflow, /run_android: \$\{\{ steps\.classify\.outputs\.run_android \}\}/);
  // Each Android job's copy for wave two (tests/ci/ci-waves.json) waits for its start job and runs its own list.
  for (const job of ANDROID_JOBS.flatMap(ciWaves.definitionsOf)) {
    const block = jobSource(workflow, job);
    assert.match(block, /^      - review_prerequisites\r?$/m);
    const wave = ciWaves.DEFINITION_WAVES[job];
    const startCondition = wave === 1 ? '' : `needs\\.${ciWaves.startJobOf(wave)}\\.result == 'success' && `;
    const listCondition = ciWaves.WAVES.split[ciWaves.originalOf(job)] ? ` && ${ciWaves.listCondition(job).replace(/[.[\]]/g, '\\$&')}` : '';
    assert.match(block, new RegExp(`if: \\$\\{\\{ !cancelled\\(\\) && needs\\.review_prerequisites\\.result == 'success' && ${startCondition}needs\\.review_scope\\.result == 'success' && needs\\.review_scope\\.outputs\\.skip_tests != 'true' && needs\\.review_scope\\.outputs\\.run_android == 'true'${listCondition} && !contains\\(fromJSON\\(needs\\.review_scope\\.outputs\\.reused_jobs_json \\|\\| '\\[\\]'\\), '${ciWaves.originalOf(job)}'\\) \\}\\}`), job);
    assert.doesNotMatch(block, /secrets\./);
    // android-promote builds the head commit, so the Android jobs verify exactly it, not the merge.
    assert.match(block, /uses: actions\/checkout@v5\r?\n {8}with:\r?\n {10}ref: \$\{\{ github\.event\.pull_request\.head\.sha \}\}\r?\n/);
  }
  const unit = workflow.slice(workflow.indexOf('  test_android:'), workflow.indexOf('  test_android_instrumentation:'));
  for (const task of ['assembleStableRelease', 'assembleSandboxRelease', 'lintStableRelease', 'lintSandboxRelease', 'testStableDebugUnitTest', 'testSandboxDebugUnitTest']) {
    assert.match(unit, new RegExp(task));
  }
  // The browser side of the shared fixtures runs once, in test_js's complete Node suite.
  assert.doesNotMatch(unit, /setup-node|node --test/);
  // The repository is public: APKs are never uploaded, only their checksums.
  assert.doesNotMatch(unit, /\.apk\s*$/m);
  assert.doesNotMatch(unit, /android-unsigned-apks-/);
  assert.match(unit, /sha256sum "\$\{apks\[@\]\}"/);
  assert.match(unit, /unsigned-apk-sha256\.txt/);
  // The sandbox flavor's unit tests run in their own leg, under the names android-promote requires. The legs are
  // tests/ci/ci-waves.json's units of test_android, which the plan splits over the job and its copy for wave two.
  const { BUILD_JOB_SETS } = require(path.join(root, 'scripts', 'ci', 'android-promotion.cjs'));
  const buildLegs = ciWaves.unitsOf('test_android').map(({ leg, title }) => [leg, `Android ${title}`]);
  assert.deepEqual(buildLegs, [['build', BUILD_JOB_SETS[0][0]], ['sandbox-unit-tests', BUILD_JOB_SETS[0][1]]]);
  for (const definition of ciWaves.definitionsOf('test_android')) {
    assert.ok(jobSource(workflow, definition).includes(`\n${ciWaves.matrixLine(definition, 'leg')}\n`), definition);
  }
  assert.match(unit, /name: Android \$\{\{ matrix\.leg\.title \}\}/);
  assert.match(unit, /fail-fast: false/);
  assert.match(unit, /if: \$\{\{ matrix\.leg\.leg == 'build' \}\}\r?\n {8}working-directory: apps\/android-shell\r?\n {8}run: \.\/gradlew --no-daemon --console=plain testStableDebugUnitTest :playback-engine:testDebugUnitTest\r?\n/);
  assert.match(unit, /if: \$\{\{ matrix\.leg\.leg == 'sandbox-unit-tests' \}\}\r?\n {8}working-directory: apps\/android-shell\r?\n {8}run: \.\/gradlew --no-daemon --console=plain testSandboxDebugUnitTest\r?\n/);
  assert.doesNotMatch(unit, /matrix\.(leg|title)\b(?!\.)/);
  const instrumentation = jobSource(workflow, 'test_android_instrumentation');
  // One leg per job of tests/ci/android-connected-jobs.json, named as android-promote requires them: the plan splits
  // the file's legs over the job and its copy for wave two (tests/ci/ci-waves.json), each once (the gate's lists check).
  const legs = JSON.parse(fs.readFileSync(path.join(root, 'tests', 'ci', 'android-connected-jobs.json'), 'utf8')).jobs;
  assert.deepEqual(ciWaves.unitsOf('test_android_instrumentation'), legs.map(({ id, title, api }) => ({ job: id, title, api })));
  for (const definition of ciWaves.definitionsOf('test_android_instrumentation')) {
    assert.ok(jobSource(workflow, definition).includes(`\n${ciWaves.matrixLine(definition, 'leg')}\n`), definition);
  }
  const { INSTRUMENTATION_JOB_SETS } = require(path.join(root, 'scripts', 'ci', 'android-promotion.cjs'));
  assert.deepEqual(legs.map(({ title }) => `Android Instrumentation (${title})`), [...INSTRUMENTATION_JOB_SETS[0]]);
  assert.match(instrumentation, /name: Android Instrumentation \(\$\{\{ matrix\.leg\.title \}\}\)/);
  assert.match(instrumentation, /fail-fast: false/);
  assert.match(instrumentation, /timeout-minutes: 15\r?\n/);
  // A comma-separated class list ran only its first entry (Q50): legs select by annotation, and the
  // guard fails a leg whose selected tests did not all report a result.
  assert.doesNotMatch(instrumentation, /testInstrumentationRunnerArguments\.class=/);
  assert.match(instrumentation, /python3 scripts\/ci\/android_connected_job\.py coverage\r?\n/);
  assert.equal(instrumentation.match(/android_connected_job\.py run --job \$\{\{ matrix\.leg\.job \}\} --reports "\$RUNNER_TEMP\/reports\/\$\{\{ matrix\.leg\.job \}\}"/g).length, 2);
  assert.match(instrumentation, /android-real-server-e2e\.sh [^\n]+\|\| status=\$\?; python3 \.\.\/\.\.\/scripts\/ci\/android_connected_job\.py verify --job \$\{\{ matrix\.leg\.job \}\} --results "app=\$RUNNER_TEMP\/reports\/api-36-real-server" && exit "\$status"\r?\n/);
  assert.match(instrumentation, /name: android-instrumentation-reports-\$\{\{ matrix\.leg\.job \}\}-/);
  assert.match(instrumentation, /\$\{\{ runner\.temp \}\}\/reports\/\r?\n/);
  const gate = workflow.slice(workflow.indexOf('  cloud_verification_gate:'));
  for (const job of [...ANDROID_JOBS, ...ciWaves.copies()]) assert.match(gate, new RegExp(`^      - ${job}\\r?$`, 'm'));
  assert.match(gate, /changeClass = \$env:CHANGE_CLASS/);
  assert.match(gate, /selectedJobs = @\(\$env:SELECTED_JOBS_JSON \| ConvertFrom-Json\)/);
  assert.match(gate, /test_android = \$env:ANDROID_RESULT/);
  // A fork's conclusion uses the base commit's validator with every needed job's result.
  assert.match(gate, /ref: \$\{\{ github\.event\.pull_request\.base\.sha \}\}[\s\S]*GATE_INPUT: \$\{\{ toJSON\(needs\) \}\}[\s\S]*mode: "fork"/);
});

// The results come from the step's own text: a job the validator requires but the step does not hand over fails here,
// as it failed every complete run before 0.12.209 although the job itself had passed.
test('the workflow hands every result the validator requires to it, so a green run gives a green gate', () => {
  const { validateCloudVerificationGate } = require(validatorPath);
  const workflow = readPrGates().replace(/\r\n/g, '\n');
  const gate = workflow.slice(workflow.indexOf('\n  cloud_verification_gate:\n'));
  const needs = [...gate.match(/\n    needs:\n((?:      - \w+\n)+)/)[1].matchAll(/- (\w+)/g)].map(([, job]) => job);
  const step = gate.slice(gate.indexOf('- name: Validate trusted cloud conclusion\n')).split('\n      - name: ', 1)[0];
  const jobOfVariable = new Map([...step.matchAll(/^ {10}(\w+): \$\{\{ needs\.(\w+)\.(?:result|outputs\.\w+_result)\b/gm)]
    .map(([, variable, job]) => [variable, job]));
  const handedOver = [...step.match(/jobResults = @\{\n([\s\S]*?)\n {12}\}/)[1].matchAll(/^ +(\w+) = (.+)$/gm)];
  const jobResults = {};
  for (const [, key, value] of handedOver) {
    const jobs = [...value.matchAll(/\$env:(\w+)/g)].map(([, variable]) => jobOfVariable.get(variable));
    assert.ok(jobs.length > 0 && jobs.every((job) => needs.includes(job)), `${key} must come from a job the gate needs`);
    jobResults[key] = REVIEW_JOBS.includes(key) || WAVE_LISTS[key]?.length === 0 ? 'skipped' : 'success';
  }
  // Each split definition's list and the run's performance shards reach the gate from review_scope.
  for (const definition of Object.keys(WAVE_LISTS)) {
    assert.match(step, new RegExp(`"${definition}": \\$\\{\\{ needs\\.review_scope\\.outputs\\.${ciWaves.listOutput(definition)} \\|\\| 'null' \\}\\}`));
  }
  assert.match(step, /waveLists = \$env:WAVE_LISTS_JSON \| ConvertFrom-Json/);
  assert.match(step, /PERFORMANCE_SHARDS_RUN_JSON: \$\{\{ needs\.review_scope\.outputs\.performance_shards_run_json \}\}/);
  assert.match(step, /performanceRunShards = @\(\$env:PERFORMANCE_SHARDS_RUN_JSON \| ConvertFrom-Json\)/);
  const input = {
    ...validInput('trusted', 'none'),
    selectedJobs: [...validInput().selectedJobs, ...ANDROID_JOBS],
    jobResults,
  };
  assert.deepEqual(validateCloudVerificationGate(input).errors, []);
  for (const key of Object.keys(jobResults)) {
    const { [key]: _missing, ...others } = jobResults;
    assert.equal(validateCloudVerificationGate({ ...input, jobResults: others }).conclusion, 'failure', `${key} is required`);
  }
});

test('draft reviews remain inapplicable without authorizing the final cloud gate', () => {
  const { validateCloudVerificationGate } = require(validatorPath);
  assert.equal(validateCloudVerificationGate({ ...validInput('trusted', 'none'), isDraft: true }).conclusion, 'failure');
});

test('an intermediate run is never merge evidence and needs no hosted review', () => {
  const { validateCloudVerificationGate, validateReviewPrerequisites } = require(validatorPath);
  for (const mode of ['trusted', 'fork']) {
    const result = validateCloudVerificationGate({ ...validInput(mode, 'none'), pipelineMode: 'intermediate' });
    assert.equal(result.conclusion, 'failure');
    assert.match(result.errors.join('\n'), /ci:merge-candidate/);
  }
  const prerequisites = prerequisiteInput({ reviewMode: 'none', pipelineMode: 'intermediate' });
  assert.equal(validateReviewPrerequisites(prerequisites).conclusion, 'success');
  assert.equal(validateReviewPrerequisites({ ...prerequisites, reviewMode: 'full' }).conclusion, 'failure');
  const reviewed = { ...prerequisites, jobResults: { ...prerequisites.jobResults, codex_review: 'success' } };
  assert.equal(validateReviewPrerequisites(reviewed).conclusion, 'failure');
});

test('a push to main may skip only the jobs its verified reuse names, and must still cover every functional job', () => {
  const { validateCloudVerificationGate } = require(validatorPath);
  const FUNCTIONAL_JOBS = PLANNED_FUNCTIONAL_JOBS;
  const reusedRun = (jobs, functionalLegs = []) => JSON.stringify({ runId: 42, runAttempt: 1, jobs, functionalLegs, performanceLegs: [] });
  // A reused or skipped split job is skipped in both its definitions.
  const push = (jobs, functionalLegs, results = {}, extra = {}) => {
    const base = { ...validInput('trusted', 'none'), event: 'push', reuseJson: reusedRun(jobs, functionalLegs) };
    const input = { ...(extra.functionalJobs ? withFunctionalJobs(base, extra.functionalJobs) : base), ...extra };
    if (extra.functionalJobs) input.waveLists = withFunctionalJobs(base, extra.functionalJobs).waveLists;
    input.jobResults = { ...input.jobResults, ...results };
    for (const [original, { copy }] of Object.entries(ciWaves.WAVES.split)) {
      if (results[original] === 'skipped' && !Object.hasOwn(results, copy)) input.jobResults[copy] = 'skipped';
    }
    return validateCloudVerificationGate(input);
  };
  assert.equal(push(['test_python', 'e2e_phase7', 'e2e_phase7_boundary'], [], {
    test_python: 'skipped', e2e_phase7_auth: 'skipped', e2e_phase7_admin: 'skipped',
  }).conclusion, 'success');
  // A reused job whose copy still ran is red under the copy's name.
  assert.ok(push(['test_python'], [], { test_python: 'skipped', test_python_wave2: 'success' }).errors
    .includes('test_python_wave2 must be skipped: its list has 7 units'));
  // Functional legs: those that ran and those reused are every functional job, each once.
  const [first, ...rest] = FUNCTIONAL_JOBS;
  assert.equal(push([], [first], {}, { functionalJobs: rest }).conclusion, 'success');
  assert.equal(push(['e2e_functional'], FUNCTIONAL_JOBS, { e2e_functional: 'skipped' }, { functionalJobs: [] }).conclusion, 'success');
  for (const [jobs, legs, results, extra, message] of [
    [['test_python'], [], {}, {}, /test_python must be skipped/],
    [[], [], { test_python: 'skipped' }, {}, /test_python must be success/],
    [['ci_ownership'], [], {}, {}, /ci_ownership cannot be reused/],
    [['test_android'], [], {}, {}, /reused job test_android was not selected/],
    [[], [first], {}, { functionalJobs: FUNCTIONAL_JOBS }, /must run all 24 functional jobs of the run's plan/],
    [[], [], {}, { functionalJobs: rest }, /must run all 24 functional jobs of the run's plan/],
    [['test_python'], [], { test_python: 'skipped' }, { event: 'pull_request' }, /allowed only on a push to main/],
  ]) {
    const result = push(jobs, legs, results, extra);
    assert.equal(result.conclusion, 'failure', String(message));
    assert.match(result.errors.join('\n'), message);
  }
});
