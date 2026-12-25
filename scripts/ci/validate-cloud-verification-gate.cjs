const fs = require('node:fs');
const path = require('node:path');
const { ANDROID_JOBS, LIBRARY_IMAGE_JOB, TEST_JOBS, validateClassSelection } = require('./pipeline-change-class.cjs');
const { usesPerformanceLibraryImage } = require('./resolve-ci-shard.cjs');
const { REUSABLE_JOBS } = require('./main-reuse.cjs');
const ciWaves = require('./ci-waves.cjs');

const CONTROL_JOBS = ['review_scope', 'review_prerequisites', 'pr_agent_review', 'codex_review'];
const REQUIRED_JOBS = [...TEST_JOBS.filter((job) => !ANDROID_JOBS.includes(job)), ...CONTROL_JOBS];
const REVIEW_JOBS = new Set(['pr_agent_review', 'codex_review']);
const PORTABLE_FORK_JOBS = new Set([
  'test_js', 'test_components', 'e2e_production_parity', 'review_scope', 'review_prerequisites',
]);
const REVIEW_EXPECTATIONS = {
  none: { pr_agent_review: 'skipped', codex_review: 'skipped' },
  incremental: { pr_agent_review: 'success', codex_review: 'success' },
  full: { pr_agent_review: 'success', codex_review: 'success' },
};

function validateReviewPrerequisites(input) {
  const errors = [];
  if (input?.jobResults?.review_scope !== 'success') errors.push('review_scope must be success');
  if (!['trusted', 'fork'].includes(input?.mode)) errors.push('invalid review context');
  if (!['full', 'intermediate', 'focused-e2e'].includes(input?.pipelineMode)) errors.push('invalid pipeline mode');
  if (!Object.hasOwn(REVIEW_EXPECTATIONS, input?.reviewMode)) errors.push('invalid review mode');
  if (typeof input?.isDraft !== 'boolean') errors.push('isDraft must be a boolean');
  if (input?.pipelineMode !== 'full' && input?.reviewMode !== 'none') {
    errors.push(`${input?.pipelineMode} pipeline requires none review mode`);
  }
  if (!errors.length) {
    const reviewsInapplicable = input.mode === 'fork' || input.isDraft || input.pipelineMode !== 'full';
    const expectations = REVIEW_EXPECTATIONS[reviewsInapplicable ? 'none' : input.reviewMode];
    for (const [job, expected] of Object.entries(expectations)) {
      if (input.jobResults?.[job] !== expected) errors.push(`review job ${job} must be ${expected}`);
    }
  }
  return { conclusion: errors.length ? 'failure' : 'success', errors };
}

/**
 * The recorded change class decides which test jobs may be skipped: each selected job must
 * succeed (fork runs: only where it is portable) and every other test job must be skipped.
 */
function validateSelection(input, ranInFork = () => true, reusedJobs = new Set()) {
  const errors = validateClassSelection(input.changeClass, input.selectedJobs);
  if (errors.length) return errors;
  return TEST_JOBS.flatMap((job) => {
    const selected = input.selectedJobs.includes(job) && ranInFork(job);
    const expected = selected && !reusedJobs.has(job) ? 'success' : 'skipped';
    return input.jobResults?.[job] === expected ? [] : [`${input.changeClass} job ${job} must be ${expected}`];
  });
}

/**
 * The performance shards on the production-calibration library restore the image its own job builds
 * (P9-CI-047): that job must succeed whenever such a shard ran, and is skipped otherwise.
 */
function validateLibraryImage(input, performanceRan) {
  const ran = performanceRan && input.selectedJobs?.includes?.('e2e_performance_ci');
  if (ran && !Array.isArray(input.performanceShards)) return ['performanceShards must be an array'];
  const expected = ran && input.performanceShards.some(usesPerformanceLibraryImage) ? 'success' : 'skipped';
  return input.jobResults?.[LIBRARY_IMAGE_JOB] === expected ? [] : [`${LIBRARY_IMAGE_JOB} must be ${expected}`];
}

/**
 * The run's one ownership check (ci_ownership): every functional case and performance target is owned exactly once.
 * It must succeed whenever functional or performance ran; anything else (missing, skipped, cancelled, failed)
 * blocks. It is skipped when neither ran.
 */
const OWNERSHIP_JOB = 'ci_ownership';
const OWNED_JOBS = Object.freeze(['e2e_functional', 'e2e_performance_ci']);

function validateOwnership(input, trusted) {
  const ran = trusted && OWNED_JOBS.some((job) => input.selectedJobs?.includes?.(job));
  const expected = ran ? 'success' : 'skipped';
  return input.jobResults?.[OWNERSHIP_JOB] === expected ? [] : [`${OWNERSHIP_JOB} must be ${expected}`];
}

/**
 * Split definitions (tests/ci/ci-waves.json): the planner puts each unit of a split job in its original or in its
 * copy. Each unit is in exactly one list, a definition with units must succeed and one without must be skipped
 * (ci-waves.cjs splitErrors). The original's gate result is then the two joined, for every check after this one.
 */
function joinSplitDefinitions(input, runs) {
  const errors = [];
  const jobResults = { ...input.jobResults };
  for (const [original, { unitsFrom }] of Object.entries(ciWaves.WAVES.split)) {
    const universe = ciWaves.unitsOf(original) || input[unitsFrom];
    if (!Array.isArray(universe)) {
      errors.push(`${unitsFrom} must be an array`);
      jobResults[original] = 'failure';
      continue;
    }
    const split = ciWaves.splitErrors(original, { lists: input.waveLists, universe, results: input.jobResults, runs: runs(original) });
    errors.push(...split.errors);
    jobResults[original] = split.result;
  }
  return { errors, input: { ...input, jobResults } };
}

/**
 * Start order (tests/ci/ci-waves.json): wave k's jobs wait for its start job, and each start job waits for the one
 * before. A start job must succeed whenever a job of its wave or a later one is expected to run, so a failed,
 * cancelled or missing start job blocks under its own name instead of leaving its jobs looking intentionally skipped;
 * it is skipped when none of them runs. A split definition runs only when its list has units.
 */
function validateStartWave(input, ranInFork) {
  const runs = (definition) => {
    const original = ciWaves.originalOf(definition);
    if (original === OWNERSHIP_JOB) return ranInFork(original) && OWNED_JOBS.some((owned) => input.selectedJobs?.includes?.(owned));
    if (!ranInFork(original) || !input.selectedJobs?.includes?.(original)) return false;
    return !ciWaves.WAVES.split[original] || (input.waveLists?.[definition] || []).length > 0;
  };
  return Object.keys(ciWaves.WAVES.startJobs).flatMap((wave) => {
    const start = ciWaves.startJobOf(wave);
    const later = Object.entries(ciWaves.DEFINITION_WAVES).filter(([, own]) => own >= Number(wave)).map(([definition]) => definition);
    const expected = later.some(runs) ? 'success' : 'skipped';
    return input.jobResults?.[start] === expected ? [] : [`${start} must be ${expected}`];
  });
}

function validateFork(forkInput) {
  // Android jobs need no secrets, so they run for forks too.
  const ranInFork = (job) => PORTABLE_FORK_JOBS.has(job) || ANDROID_JOBS.includes(job);
  const { errors: splitErrors, input } = joinSplitDefinitions(forkInput,
    (job) => ranInFork(job) && forkInput.selectedJobs?.includes?.(job));
  const errors = [...splitErrors, ...validateSelection(input, ranInFork)];
  errors.push(...validateLibraryImage(input, false));
  errors.push(...validateOwnership(input, false));
  errors.push(...validateStartWave(input, ranInFork));
  if (!Object.hasOwn(REVIEW_EXPECTATIONS, input.reviewMode)) {
    errors.push(`invalid review mode: ${String(input.reviewMode)}`);
  }
  for (const job of CONTROL_JOBS) {
    const expected = PORTABLE_FORK_JOBS.has(job) ? 'success' : 'skipped';
    if (input.jobResults?.[job] !== expected) errors.push(`fork job ${job} must be ${expected}`);
  }
  return {
    authoritative: false,
    conclusion: errors.length ? 'failure' : 'non-authoritative',
    errors,
  };
}

/**
 * Main-run reuse (scripts/ci/main-reuse.cjs): a push to main skips the jobs its pull request's merge-candidate run of
 * the same tree proved; the gate's "Verify main-run reuse" step has re-read that run before this check. Here the
 * reused jobs must be selected and reusable, and the functional legs that ran plus those reused must be every
 * functional job, each once. Returns the gate keys whose jobs did not run in this run.
 */
const REUSED_GATE_KEYS = Object.freeze({
  e2e_phase7: ['e2e_phase7_auth', 'e2e_phase7_admin'],
  e2e_phase7_boundary: ['e2e_phase7_admin'],
});

function validateReuse(input) {
  const reuse = input.reuseJson ? JSON.parse(input.reuseJson) : null;
  if (!reuse) return { errors: [], reused: new Set(), functionalLegs: [] };
  const errors = [];
  if (input.event !== 'push') errors.push('main-run reuse is allowed only on a push to main');
  const reused = new Set();
  for (const job of reuse.jobs || []) {
    if (!Object.hasOwn(REUSABLE_JOBS, job) && !['e2e_functional', 'e2e_performance_ci'].includes(job)) errors.push(`${job} cannot be reused`);
    for (const key of REUSED_GATE_KEYS[job] || [job]) reused.add(key);
  }
  for (const key of reused) {
    if (!input.selectedJobs?.includes?.(key)) errors.push(`reused job ${key} was not selected`);
  }
  if (!Number.isInteger(reuse.runId)) errors.push('main-run reuse must name its run');
  return { errors, reused, functionalLegs: reuse.functionalLegs || [] };
}

// P9-CI-041: a matrix job's result is success when every job it ran succeeded, so the gate also
// checks that the run's matrix was every functional job of the run's plan (plannedFunctionalJobs), not a subset.
function validateTrusted(trustedInput) {
  const reuse = validateReuse(trustedInput);
  const { errors: splitErrors, input } = joinSplitDefinitions(trustedInput,
    (job) => trustedInput.selectedJobs?.includes?.(job) && !reuse.reused.has(job));
  const errors = [...reuse.errors, ...splitErrors, ...validateSelection(input, () => true, reuse.reused)];
  errors.push(...validateLibraryImage(input, true));
  errors.push(...validateOwnership(input, true));
  errors.push(...validateStartWave(input, () => true));
  if (input.selectedJobs?.includes?.('e2e_functional')) {
    const ran = reuse.reused.has('e2e_functional') ? [] : input.functionalJobs || [];
    // Without reuse the matrix is the plan's list as it stands; with reuse the legs that ran and those reused
    // together are that list, each once.
    const legs = reuse.functionalLegs.length || reuse.reused.has('e2e_functional')
      ? [...ran, ...reuse.functionalLegs].sort() : ran;
    const planned = input.plannedFunctionalJobs || [];
    const expected = legs === ran ? planned : [...planned].sort();
    if (!planned.length) errors.push('e2e_functional was selected, but the run\'s plan has no functional job');
    else if (JSON.stringify(legs) !== JSON.stringify(expected)) {
      errors.push(`e2e_functional must run all ${planned.length} functional jobs of the run's plan`);
    }
  }
  const reviewExpectations = Object.hasOwn(REVIEW_EXPECTATIONS, input.reviewMode)
    ? REVIEW_EXPECTATIONS[input.reviewMode] : undefined;
  if (input.isDraft === true) errors.push('draft pull requests cannot authorize full verification');
  if (!reviewExpectations) errors.push(`invalid review mode: ${String(input.reviewMode)}`);
  for (const job of CONTROL_JOBS.filter((name) => !REVIEW_JOBS.has(name))) {
    if (input.jobResults?.[job] !== 'success') errors.push(`required job ${job} did not succeed`);
  }
  if (reviewExpectations) {
    for (const [job, expected] of Object.entries(reviewExpectations)) {
      if (input.jobResults?.[job] !== expected) {
        errors.push(`review job ${job} must be ${expected} in ${input.reviewMode} mode`);
      }
    }
  }
  return {
    authoritative: true,
    conclusion: errors.length ? 'failure' : 'success',
    errors,
  };
}

function validateCloudVerificationGate(input) {
  if (input?.pipelineMode === 'intermediate') {
    return {
      authoritative: input?.mode === 'trusted',
      conclusion: 'failure',
      errors: ['Intermediate tier: this run is not merge evidence. Mark the pull request ready for review or add the ci:merge-candidate label to run the complete pipeline.'],
    };
  }
  if (input?.pipelineMode !== 'full') {
    return {
      authoritative: input?.mode === 'trusted',
      conclusion: 'failure',
      errors: ['Cloud Verification Gate requires full pipeline mode'],
    };
  }
  if (!input || !['trusted', 'fork'].includes(input.mode)) {
    return { authoritative: false, conclusion: 'failure', errors: ['invalid gate mode'] };
  }
  return input.mode === 'fork' ? validateFork(input) : validateTrusted(input);
}

function cli() {
  const inputPath = process.argv[2];
  if (!inputPath) throw new Error('Usage: validate-cloud-verification-gate.cjs <input.json>');
  const input = JSON.parse(fs.readFileSync(path.resolve(inputPath), 'utf8'));
  const result = process.argv[3] === '--review-prerequisites'
    ? validateReviewPrerequisites(input) : validateCloudVerificationGate(input);
  process.stdout.write(`${JSON.stringify(result)}\n`);
  if (result.errors.length) throw new Error(result.errors.join('\n'));
}

if (require.main === module) cli();

module.exports = { ANDROID_JOBS, OWNERSHIP_JOB, REQUIRED_JOBS, REVIEW_EXPECTATIONS, validateReviewPrerequisites, validateCloudVerificationGate };
