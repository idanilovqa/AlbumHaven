// Change classes of the PR Gates pipeline (owner-approved class-to-job map, 2026-12-05, P9-CI-047).
// The classifier records the class and its selected jobs; Cloud Verification Gate accepts a skipped
// test job only when this table lets the recorded class skip it.
const path = require('node:path');
const ciWaves = require('./ci-waves.cjs');
const { matchesPattern } = require('./performance-change-impact.cjs');

const PIPELINE_WORKFLOW = '.github/workflows/pr-gates.yml';
const ANDROID_JOBS = Object.freeze(['test_android', 'test_android_instrumentation']);
const TEST_JOBS = Object.freeze([
  'test_js', 'test_components', 'test_node_windows', 'test_python', 'e2e_production_parity',
  'e2e_phase7_auth', 'e2e_phase7_admin', 'e2e_mobile', 'e2e_functional', 'e2e_performance_ci',
  ...ANDROID_JOBS,
]);
// Test suites that share a workflow job (P9-CI-051) report under their own names here; this maps
// each to the job that runs it. Every other suite is its own job.
const SUITE_JOBS = Object.freeze({ e2e_phase7_auth: 'e2e_phase7', e2e_phase7_admin: 'e2e_phase7' });
const workflowJobOf = (suite) => SUITE_JOBS[suite] || suite;
// A job that only prepares a test job's input runs for that job: changing it selects the test job,
// and the gate checks it against the test job's run (P9-CI-047).
const LIBRARY_IMAGE_JOB = 'e2e_performance_library_image';
const PREPARATION_JOBS = Object.freeze({ [LIBRARY_IMAGE_JOB]: 'e2e_performance_ci' });
const FULL_JOBS = Object.freeze(TEST_JOBS.filter((job) => !ANDROID_JOBS.includes(job)));
const SHARED_FIXTURE_JOBS = Object.freeze(['test_js', 'test_python', 'test_node_windows', ...ANDROID_JOBS]);

// required: jobs the class always runs. allowed: jobs it may also select. Android jobs in the full
// class follow the Android-path rule (classify-pr-review-scope.cjs isAndroidPath).
const CHANGE_CLASSES = Object.freeze({
  'docs-only': { required: [], allowed: [] },
  'ci-only': { required: ['test_js'], allowed: TEST_JOBS },
  'android-only': { required: ['test_js', ...ANDROID_JOBS], allowed: ['test_js', ...ANDROID_JOBS] },
  'shared-fixture': { required: SHARED_FIXTURE_JOBS, allowed: [...SHARED_FIXTURE_JOBS, 'e2e_performance_ci'] },
  full: { required: FULL_JOBS, allowed: TEST_JOBS },
});

const PATH_CLASSES = Object.freeze([
  ['ci-only', ['.github/workflows/**', 'scripts/ci/**']],
  ['android-only', ['apps/android-shell/**', 'packages/native/**']],
  ['shared-fixture', [
    'tests/fixtures/playback-*', 'tests/fixtures/listen-sessions-*', 'tests/fixtures/android-bridge/**',
  ]],
]);

/**
 * The class of a change: documentation never executes, so it joins any class; every other path
 * must share one class, and an empty or mixed change keeps the full matrix.
 */
function classifyChangePaths(paths, isDocumentationPath) {
  const classes = new Set(paths.filter((filePath) => !isDocumentationPath(filePath)).map((filePath) => (
    PATH_CLASSES.find(([, patterns]) => patterns.some((pattern) => matchesPattern(filePath, pattern)))?.[0] || 'full'
  )));
  if (!classes.size) return paths.length ? 'docs-only' : 'full';
  return classes.size === 1 ? [...classes][0] : 'full';
}

/** Each job of a workflow with its 1-based line range, and the line of the first job. */
function workflowJobs(workflow) {
  const lines = String(workflow || '').split(/\r?\n/);
  const jobsKey = lines.findIndex((line) => /^jobs:\s*$/.test(line));
  const starts = lines.flatMap((line, index) => {
    const job = index > jobsKey && /^ {2}([a-z0-9_]+):\s*$/.exec(line);
    return job ? [{ name: job[1], first: index + 1 }] : [];
  });
  const jobs = starts.map((job, index) => {
    const last = (starts[index + 1]?.first ?? lines.length + 1) - 1;
    return { ...job, last, text: lines.slice(job.first - 1, last).join('\n') };
  });
  return { jobs, firstJobLine: starts[0]?.first ?? lines.length + 1 };
}

/**
 * Jobs whose definition a zero-context diff of the workflow changes; `outside` when a hunk touches
 * the lines before the first job (triggers, env, concurrency), which every job inherits.
 */
function changedWorkflowJobs(workflowDiff, headWorkflow) {
  const { jobs, firstJobLine } = workflowJobs(headWorkflow);
  const changed = new Set();
  let outside = false;
  for (const hunk of String(workflowDiff || '').matchAll(/^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@/gm)) {
    const first = Number(hunk[1]);
    // A pure deletion names the head line before it, which belongs to the job it was cut from.
    const last = hunk[2] === '0' ? first : first + Number(hunk[2] ?? 1) - 1;
    if (first < firstJobLine) outside = true;
    for (const job of jobs) if (first <= job.last && last >= job.first) changed.add(job.name);
  }
  return { jobs: changed, outside };
}

/** Whether a zero-context diff of the pipeline workflow changes a line of an Android job definition. */
function changesAndroidJobs(workflowDiff, headWorkflow) {
  const { jobs } = changedWorkflowJobs(workflowDiff, headWorkflow);
  return ANDROID_JOBS.some((job) => jobs.has(job));
}

// Test files each job executes besides the commands its definition names.
const JOB_SUITES = Object.freeze({
  test_js: ['tests/js/**'],
  test_node_windows: ['tests/js/**'],
  test_python: ['tests/py/**', 'tests/*.py'],
  test_components: ['tests/components/**'],
  e2e_production_parity: ['tests/e2e/**'],
  e2e_phase7_auth: ['tests/e2e/**'],
  e2e_phase7_admin: ['tests/e2e/**'],
  e2e_mobile: ['tests/e2e/**'],
  e2e_functional: ['tests/e2e/**'],
  e2e_performance_ci: ['tests/e2e/**'],
});
// The files a named reference runs: scripts and root configs. A test or workflow that names a
// file reads it rather than runs it, and every workflow file is static-tested by test_js.
// package.json is no node: a command's `npm run` names expand in place.
const RUNNABLE_FILES = Object.freeze(['scripts/**', '*']);

function referenceTokens(text) {
  const raw = String(text || '').match(/[A-Za-z0-9_.-]+/g) || [];
  return new Set(raw.flatMap((token) => [token, ...token.split('.')]));
}

function basename(filePath) {
  return filePath.slice(filePath.lastIndexOf('/') + 1);
}

/** npm scripts a command text runs, expanded recursively into their command text. */
function expandNpmScripts(text, scripts, seen = new Set()) {
  return [...String(text).matchAll(/npm run ([\w:.-]+)/g)].map(([, name]) => {
    if (seen.has(name) || typeof scripts[name] !== 'string') return '';
    seen.add(name);
    return `\n${scripts[name]}${expandNpmScripts(scripts[name], scripts, seen)}`;
  }).join('');
}

/** The runnable files, indexed by file name and module stem, and the files each one names. */
function referenceGraph(repo) {
  const byName = new Map();
  for (const file of repo.files.filter((path) => path !== 'package.json'
    && RUNNABLE_FILES.some((pattern) => matchesPattern(path, pattern)))) {
    const name = basename(file);
    const stem = name.replace(/\.[^.]+$/, '');
    // A module stem names the file only when it is no plain word (`review`, `index`, `config`).
    for (const key of new Set([name, ...(/[-_]/.test(stem) ? [stem] : [])])) {
      byName.set(key, [...(byName.get(key) || []), file]);
    }
  }
  const named = new Map();
  const names = (text) => [...referenceTokens(`${text}${expandNpmScripts(text, repo.npmScripts)}`)]
    .flatMap((token) => byName.get(token) || []);
  return {
    files: repo.files,
    names,
    namedBy: (file) => {
      if (!named.has(file)) named.set(file, names(repo.read(file)));
      return named.get(file);
    },
  };
}

/**
 * The files a job reaches: those its definition (with npm scripts expanded) or its test suites
 * name by file name or module stem, followed through every file they name in turn. Matching by
 * name over-selects on a collision, which only runs more.
 */
function jobReach(jobText, suites, graph) {
  const reached = new Set(graph.files.filter((file) => !file.startsWith('tests/fixtures/')
    && suites.some((pattern) => matchesPattern(file, pattern))));
  const pending = [...graph.names(jobText), ...reached];
  for (let file = pending.shift(); file !== undefined; file = pending.shift()) {
    reached.add(file);
    for (const next of graph.namedBy(file)) if (!reached.has(next)) { reached.add(next); pending.push(next); }
  }
  return reached;
}

/**
 * The modules entry scripts load through relative `require` calls. The classifier's own reach is
 * what it runs, not every path it names as data.
 */
function requireReach(entries, repo) {
  const known = new Set(repo.files);
  const reached = new Set();
  const pending = entries.filter((file) => known.has(file));
  for (let file = pending.shift(); file !== undefined; file = pending.shift()) {
    if (reached.has(file)) continue;
    reached.add(file);
    const directory = file.slice(0, file.lastIndexOf('/') + 1);
    for (const [, relative] of repo.read(file).matchAll(/require\(\s*['"](\.{1,2}\/[^'"]+)['"]\s*\)/g)) {
      const resolved = path.posix.normalize(`${directory}${relative}`);
      const module = [resolved, `${resolved}.cjs`, `${resolved}.js`].find((candidate) => known.has(candidate));
      if (module) pending.push(module);
    }
  }
  return reached;
}

/**
 * The PR Gates jobs a CI-only change selects, or null when it changes what selects the jobs
 * (the classifier's own reach or the workflow outside its test jobs), which runs everything.
 */
function selectCiJobs({ changedPaths, workflowDiff, headWorkflow, repo }) {
  const { jobs } = workflowJobs(headWorkflow);
  const changed = new Set();
  if (changedPaths.includes(PIPELINE_WORKFLOW)) {
    const edited = changedWorkflowJobs(workflowDiff, headWorkflow);
    if (edited.outside || edited.jobs.has('review_scope')) return null;
    for (const job of edited.jobs) {
      // A copy (tests/ci/ci-waves.json) runs its original's tests: a change to it selects the original.
      const owner = PREPARATION_JOBS[job] || ciWaves.originalOf(job);
      if (TEST_JOBS.includes(owner)) changed.add(owner);
    }
  }
  const graph = referenceGraph(repo);
  const jobText = (name) => jobs.filter((job) => job.name === name || PREPARATION_JOBS[job.name] === name)
    .map((job) => job.text).join('\n');
  const reachOf = (name) => jobReach(jobText(name), JOB_SUITES[name] || [], graph);
  const selector = requireReach(
    [...(jobs.find((job) => job.name === 'review_scope')?.text || '').matchAll(/node (scripts\/\S+\.c?js)/g)]
      .map((match) => match[1]),
    repo,
  );
  if (changedPaths.some((file) => selector.has(file))) return null;
  for (const job of TEST_JOBS) {
    const reach = reachOf(job);
    if (changedPaths.some((file) => reach.has(file))) changed.add(job);
  }
  return TEST_JOBS.filter((job) => job === 'test_js' || changed.has(job));
}

/** The test jobs a recorded class runs. */
function selectClassJobs({ changeClass, runAndroid, ciJobs = [], impactPerformance = false }) {
  const android = runAndroid ? ANDROID_JOBS : [];
  const selected = {
    'docs-only': [],
    'ci-only': [...ciJobs, ...android],
    'android-only': ['test_js', ...ANDROID_JOBS],
    'shared-fixture': [...SHARED_FIXTURE_JOBS, ...(impactPerformance ? ['e2e_performance_ci'] : [])],
    full: [...FULL_JOBS, ...android],
  }[changeClass];
  if (!selected) throw new Error(`Unknown change class: ${changeClass}`);
  return TEST_JOBS.filter((job) => selected.includes(job));
}

// Two tiers (owner decision, 2026-12-05, P9-CI-045). The merged head, a merge-queue group, a pull
// request that becomes ready for review and one labelled ci:merge-candidate run their class's
// complete selection; every other push runs the intermediate tier, which never authorizes merge.
const MERGE_CANDIDATE_LABEL = 'ci:merge-candidate';
const INTERMEDIATE_JOBS = Object.freeze([
  'test_js', 'test_components', 'test_node_windows', 'test_python', 'e2e_functional', 'e2e_performance_ci',
  ...ANDROID_JOBS,
]);

/** Labels whose change restarts the pipeline; any other label event leaves the running pipeline alone. */
function isCiControlLabel(label) {
  const name = String(label || '');
  return name === 'run_reviews' || name === 'skip_tests' || name.startsWith('ci:');
}

function selectPipelineTier({ eventName, action, isDraft, labels }) {
  if (eventName === 'push' || eventName === 'merge_group') return 'merge-candidate';
  if (isDraft) return 'intermediate';
  if (action === 'ready_for_review' || action === 'opened') return 'merge-candidate';
  return labels.includes(MERGE_CANDIDATE_LABEL) ? 'merge-candidate' : 'intermediate';
}

/**
 * The intermediate tier keeps the class's Tier 1, Android, Python, Components and JS Windows jobs,
 * and its E2E only where the impact map names performance targets or the PR body names areas or cases.
 */
function selectIntermediateJobs(classJobs, { impactTargets, areas, cases = [] }) {
  return classJobs.filter((job) => INTERMEDIATE_JOBS.includes(job)
    && (job !== 'e2e_performance_ci' || impactTargets.length > 0)
    && (job !== 'e2e_functional' || areas.length + cases.length > 0));
}

/**
 * PR Gates runs for pull requests, main's merge-queue groups and the merged head on main only: never
 * for pull_request_target, a schedule or a dispatch, which could run unreviewed or fork code with trust.
 */
function pipelineTriggerErrors(workflow) {
  const triggers = /^on:\r?\n {2}pull_request:\r?\n(?: {4}.*\r?\n)+ {2}merge_group:\r?\n {4}types:\r?\n {6}- checks_requested\r?\n {2}push:\r?\n {4}branches:\r?\n {6}- main\r?\n\r?\n/m;
  return triggers.test(workflow) && !/^\s{2}(?:schedule|workflow_dispatch|workflow_run|pull_request_target):/m.test(workflow)
    ? [] : ['PR gates workflow must run only for pull requests, merge-queue groups and pushes to main'];
}

/** Errors when the selected jobs are not what the recorded class allows. */
function validateClassSelection(changeClass, selectedJobs) {
  const rule = CHANGE_CLASSES[changeClass];
  if (!rule) return [`unknown change class: ${String(changeClass)}`];
  if (!Array.isArray(selectedJobs)) return ['selectedJobs must be an array'];
  return [
    ...rule.required.filter((job) => !selectedJobs.includes(job))
      .map((job) => `${changeClass} change must run ${job}`),
    ...selectedJobs.filter((job) => !rule.allowed.includes(job))
      .map((job) => `${changeClass} change cannot select ${job}`),
  ];
}

module.exports = {
  ANDROID_JOBS,
  INTERMEDIATE_JOBS,
  LIBRARY_IMAGE_JOB,
  MERGE_CANDIDATE_LABEL,
  CHANGE_CLASSES,
  PIPELINE_WORKFLOW,
  TEST_JOBS,
  workflowJobOf,
  changedWorkflowJobs,
  changesAndroidJobs,
  classifyChangePaths,
  isCiControlLabel,
  jobReach,
  pipelineTriggerErrors,
  selectCiJobs,
  selectClassJobs,
  selectIntermediateJobs,
  selectPipelineTier,
  validateClassSelection,
};
