'use strict';
// Main-run reuse: a push to main whose exact tree already ran the merge-candidate tier on its pull request reuses
// that run's successful jobs and runs every other job again. The rule and its limits are in AGENTS.md
// ("Review-first CI execution") and docs/ci-pipeline-labels-and-deferred-review.md.
//
//   candidate (scope job, push to main): names the pull request run whose plan main takes over, or none.
//   decide (scope job, push to main): writes reuse_json and the matrices to run; any doubt or API error runs everything.
//   verify (gate job): reads the named run again and fails unless every reused job or leg is still proven there.
//   selection-artifact (scope job, merge-candidate pull request): prints the artifact name that records the run's
//     selection, so a later main push can tell that the run selected exactly what main selects.
const crypto = require('node:crypto');
const fs = require('node:fs');
const { execFileSync } = require('node:child_process');

const { unitsOf } = require('./ci-waves.cjs');
const { ARTWORK_DIVERSITY_CACHE_FILES } = require('./resolve-ci-shard.cjs');

const PIPELINE_WORKFLOW = '.github/workflows/pr-gates.yml';
const MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000;
const SELECTION_ARTIFACT_PREFIX = 'pipeline-selection-';
const FORCE_TRAILER = /^CI-Full-Run:\s*true\s*$/im;

// Every scope output that decides what runs and how. Two runs with the same digest selected the same jobs.
const SELECTION_FIELDS = Object.freeze([
  'pipeline_mode', 'skip_tests', 'change_class', 'selected_jobs_json', 'functional_case_count', 'performance_selection_json',
  'run_functional', 'run_performance', 'run_phase7_auth', 'run_phase7_admin', 'run_mobile_e2e', 'run_android',
  'run_test_js', 'run_components', 'run_node_windows', 'run_python', 'run_production_parity',
  'focused_stage', 'focused_run_cases_json', 'focused_performance_targets_json',
]);

// The instrumentation legs' names, from the one list of them (tests/ci/ci-waves.json unitsOf): the job and its copy
// for wave two carry the same names, and the copy whose list is empty, skipped with a placeholder leg, carries none.
const INSTRUMENTATION_NAMES = new Set(unitsOf('test_android_instrumentation').map(({ title }) => `Android Instrumentation (${title})`));
// The Android unit legs' names the same way: a pattern would also take the empty copy's placeholder ("Android ").
const ANDROID_UNIT_NAMES = new Set(unitsOf('test_android').map(({ title }) => `Android ${title}`));

// Workflow jobs main may reuse, each with the names its jobs carry. Matrix jobs are reused whole, except the
// functional and performance matrices, which scope can cut to the legs that still have to run. A split job
// (tests/ci/ci-waves.json) is reused by its jobs' names, whichever of its definitions ran them.
const REUSABLE_JOBS = Object.freeze({
  test_js: (name) => name === 'JavaScript Tests (Portable)',
  test_node_windows: (name) => name === 'JavaScript Tests (Windows Contract)',
  test_components: (name) => /^Component Tests \(Pinned Chrome\): shard \d+$/.test(name),
  test_python: (name) => /^Python Tests: \d+\/\d+$/.test(name),
  e2e_production_parity: (name) => name === 'E2E: Production Parity',
  e2e_phase7: (name) => name === 'E2E: Phase 7 Auth and Admin',
  e2e_phase7_boundary: (name) => name === 'E2E: Phase 7 Admin Capability Boundary',
  e2e_mobile: (name) => /^E2E: Phone Layout and Feedback: shard \d+$/.test(name),
  test_android: (name) => ANDROID_UNIT_NAMES.has(name),
  test_android_instrumentation: (name) => INSTRUMENTATION_NAMES.has(name),
});
const LEG_JOBS = Object.freeze({
  e2e_functional: { legName: (leg) => `E2E: ${leg}`, selectionKey: 'functionalLegs' },
  e2e_performance_ci: { legName: (leg) => `E2E Performance: ${leg}`, selectionKey: 'performanceShards' },
});
// The scope job's selection keys these jobs by: e2e_phase7 and its boundary job run for the two Phase 7 suites.
const SELECTION_KEYS = Object.freeze({
  e2e_phase7: ['e2e_phase7_auth', 'e2e_phase7_admin'],
  e2e_phase7_boundary: ['e2e_phase7_admin'],
});

// Caches only main's runs save for everyone: when a push changes a key's inputs, the job that saves it runs.
const CACHE_OWNERS = Object.freeze([
  { paths: /^package-lock\.json$/, jobs: ['test_js', 'test_node_windows'] },
  { paths: /^apps\/android-shell\/(.*\.gradle(\.kts)?|gradle\/.*|gradle\.properties)$/, jobs: ['test_android', 'test_android_instrumentation'] },
  { paths: new RegExp(`^(${ARTWORK_DIVERSITY_CACHE_FILES.map((file) => file.replace(/[.\\/-]/g, '\\$&')).join('|')})$`), legs: { e2e_performance_ci: ['gallery-artwork-diversity'] } },
]);

function selectionDigest(selection) {
  const canonical = SELECTION_FIELDS.map((field) => [field, String(selection[field] ?? '')]);
  return crypto.createHash('sha256').update(JSON.stringify(canonical)).digest('hex').slice(0, 32);
}

function selectionArtifactName(selection) {
  return `${SELECTION_ARTIFACT_PREFIX}${selectionDigest(selection)}`;
}

function selectedKeys(job, selectedJobs) {
  return (SELECTION_KEYS[job] || [job]).filter((key) => selectedJobs.includes(key));
}

/**
 * The newest completed merge-candidate run of this repository's own pull request for exactly this tree. A pull-request
 * run tests its merge ref, merge(base, head), not its head. An equal tree alone does not prove that ref was the head:
 * main may have gained and then reverted a change after the run. So main's previous tip must also be inside the run's
 * head. Every base that run could have merged with is then an ancestor of that tip, hence of the head, and
 * merge(base, head) was the head itself.
 */
async function candidateRun(api, { repository, tree, now, digest, base, contains }) {
  const runs = await api.listRuns();
  const fresh = runs.filter((run) => run.path === PIPELINE_WORKFLOW
    && run.event === 'pull_request'
    && run.status === 'completed'
    && run.repository?.full_name === repository
    && run.head_repository?.full_name === repository
    && run.head_commit?.tree_id === tree
    && now - Date.parse(run.created_at) <= MAX_AGE_MS);
  fresh.sort((left, right) => right.id - left.id);
  for (const run of fresh) {
    if (!(await contains(base, run.head_sha))) continue;
    if ((await api.listArtifactNames(run.id)).includes(`${SELECTION_ARTIFACT_PREFIX}${digest}`)) return run;
  }
  return null;
}

/**
 * Each job's latest execution, or an error when the run's history is ambiguous: a job that had already succeeded and
 * ran again means a complete re-run, which our rules never allow, so nothing of that run is reused. (A re-run of failed
 * jobs that also re-ran a succeeded dependent looks the same: that run is then not reused either, which is safe.)
 */
function latestExecutions(executions) {
  const byName = new Map();
  for (const job of executions) {
    if (job.status !== 'completed') return { error: `job ${job.name} did not complete` };
    if (!byName.has(job.name)) byName.set(job.name, []);
    byName.get(job.name).push(job);
  }
  const latest = new Map();
  for (const [name, jobs] of byName) {
    jobs.sort((left, right) => left.run_attempt - right.run_attempt);
    if (new Set(jobs.map((job) => job.run_attempt)).size !== jobs.length) return { error: `job ${name} is listed twice in one attempt` };
    if (jobs.slice(0, -1).some((job) => job.conclusion === 'success')) {
      return { error: `job ${name} succeeded in attempt ${jobs[0].run_attempt} and ran again: not a re-run of failed jobs` };
    }
    latest.set(name, jobs.at(-1));
  }
  return { latest };
}

// A functional or performance leg is the same job in both runs only when both plans give it the same units: main
// takes over the pull request run's plan (scripts/ci/plan-ci.cjs inheritPlan), and without both plans no leg is reused.
function samePlannedLegs(plan, reusedPlan, legs, suite) {
  if (!plan || !reusedPlan) return [];
  const { jobUnits } = require('./plan-ci.cjs');
  const ours = jobUnits(plan);
  const theirs = jobUnits(reusedPlan);
  return legs.filter((leg) => {
    const id = `${suite}:${leg}`;
    return ours[id] && theirs[id] && JSON.stringify(ours[id]) === JSON.stringify(theirs[id]);
  });
}

function proven(latest, names) {
  return names.length > 0 && names.every((name) => latest.get(name)?.conclusion === 'success');
}

/**
 * What main may reuse from `run`: every selected job whose jobs all succeeded in their latest execution, and the
 * functional and performance legs that did. Jobs that save a cache whose inputs this push changed always run.
 */
function provenSelection(run, executions, { selectedJobs, functionalLegs, performanceShards, changedPaths = [], plan, reusedPlan }) {
  const { latest, error } = latestExecutions(executions);
  if (error) return { error };
  const keep = new Set();
  const keepLegs = { e2e_functional: new Set(), e2e_performance_ci: new Set() };
  for (const owner of CACHE_OWNERS) {
    if (!changedPaths.some((file) => owner.paths.test(file))) continue;
    (owner.jobs || []).forEach((job) => keep.add(job));
    for (const [job, legs] of Object.entries(owner.legs || {})) legs.forEach((leg) => keepLegs[job].add(leg));
  }
  const jobs = [];
  for (const [job, matches] of Object.entries(REUSABLE_JOBS)) {
    if (keep.has(job) || !selectedKeys(job, selectedJobs).length) continue;
    if (proven(latest, [...latest.keys()].filter(matches))) jobs.push(job);
  }
  // Both Phase 7 jobs report the admin suite's shards into one gate result, so they are reused together or not at all.
  if (selectedKeys('e2e_phase7_boundary', selectedJobs).length && jobs.includes('e2e_phase7') !== jobs.includes('e2e_phase7_boundary')) {
    jobs.splice(0, jobs.length, ...jobs.filter((job) => !job.startsWith('e2e_phase7')));
  }
  const legs = {};
  const selectedLegs = { functionalLegs, performanceShards };
  const sameLegs = {
    functionalLegs: samePlannedLegs(plan, reusedPlan, functionalLegs, 'functional'),
    performanceShards: samePlannedLegs(plan, reusedPlan, performanceShards, 'performance'),
  };
  for (const [job, { legName, selectionKey }] of Object.entries(LEG_JOBS)) {
    if (!selectedJobs.includes(job)) continue;
    const all = selectedLegs[selectionKey];
    const reused = all.filter((leg) => sameLegs[selectionKey].includes(leg) && !keepLegs[job].has(leg) && proven(latest, [legName(leg)]));
    if (reused.length === all.length && all.length) jobs.push(job);
    legs[job] = reused;
  }
  const attempt = Math.max(...executions.map((job) => job.run_attempt));
  return {
    reuse: jobs.length || Object.values(legs).some((list) => list.length)
      ? { runId: run.id, runAttempt: attempt, url: run.html_url, jobs: jobs.sort(), functionalLegs: legs.e2e_functional || [], performanceLegs: legs.e2e_performance_ci || [] }
      : null,
  };
}

async function decideReuse(api, input) {
  if (input.forced) return { reuse: null, reason: `complete run forced: ${input.forced}` };
  if (!knownTip(input.base)) return { reuse: null, reason: "main's previous tip is unknown: main runs everything" };
  const run = await candidateRun(api, { ...input, digest: selectionDigest(input.selection) });
  if (!run) return { reuse: null, reason: 'no merge-candidate run of this pull request tested this tree with this selection in the last 7 days' };
  const { reuse, error } = provenSelection(run, await api.listJobs(run.id), input);
  if (error) return { reuse: null, reason: `run ${run.id} is ambiguous: ${error}` };
  return reuse ? { reuse, reason: `reuses run ${run.id} attempt ${reuse.runAttempt}` } : { reuse: null, reason: `run ${run.id} proved nothing main selects` };
}

/** decideReuse, except that any error (API, git, parsing) means no reuse: main then runs everything. */
async function safeDecide(api, input, prepare = async () => {}) {
  try {
    await prepare(input);
    return await decideReuse(api, input);
  } catch (error) {
    return { reuse: null, reason: `main runs everything: ${error.message}` };
  }
}

/** The gate's own check of scope's claim: the run must still prove every job and leg main reused from it. */
async function verifyReuse(api, claim, input) {
  if (!claim) return [];
  if (!knownTip(input.base)) return ["main's previous tip is unknown, so no run can be reused"];
  const errors = [];
  const run = await candidateRun(api, { ...input, digest: selectionDigest(input.selection) });
  if (!run || run.id !== claim.runId) return [`reused run ${claim.runId} is not the merge-candidate run for this tree and selection`];
  const { latest, error } = latestExecutions(await api.listJobs(run.id));
  if (error) return [`reused run ${claim.runId}: ${error}`];
  for (const job of claim.jobs) {
    if (LEG_JOBS[job]) continue;
    if (!REUSABLE_JOBS[job]) errors.push(`${job} cannot be reused`);
    else if (!proven(latest, [...latest.keys()].filter(REUSABLE_JOBS[job]))) errors.push(`${job} did not succeed in run ${claim.runId}`);
  }
  for (const [job, legs] of [['e2e_functional', claim.functionalLegs], ['e2e_performance_ci', claim.performanceLegs]]) {
    const all = claim.jobs.includes(job) ? input[LEG_JOBS[job].selectionKey] : legs;
    for (const leg of all) if (!proven(latest, [LEG_JOBS[job].legName(leg)])) errors.push(`${job} leg ${leg} did not succeed in run ${claim.runId}`);
  }
  return errors;
}

/** A 40-character commit, not the all-zero `before` of a new branch. */
function knownTip(sha) {
  return /^[0-9a-f]{40}$/.test(sha || '') && !/^0+$/.test(sha);
}

/** Whether `ancestor` is inside `descendant` in the checkout at `cwd`; anything git cannot answer is an error. */
function gitContains(cwd) {
  return async (ancestor, descendant) => {
    try {
      execFileSync('git', ['merge-base', '--is-ancestor', ancestor, descendant], { cwd, stdio: 'ignore' });
      return true;
    } catch (error) {
      if (error.status === 1) return false;
      throw new Error(`git cannot tell whether ${ancestor} is inside ${descendant}`);
    }
  };
}

const READ_ATTEMPTS = 3;
const RETRY_WAIT_MS = 2000;

function githubApi({ token, repository, fetchFn = fetch, wait = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); }) }) {
  const ask = async (path) => {
    const response = await fetchFn(`https://api.github.com/repos/${repository}${path}`, {
      headers: { authorization: `Bearer ${token}`, accept: 'application/vnd.github+json', 'x-github-api-version': '2022-11-28' },
    });
    return response;
  };
  // GitHub answers a read with a 5xx now and then; the same read a few seconds later is answered. Any other
  // refusal, or a 5xx on the last try, ends the read (and main then runs everything).
  const get = async (path) => {
    for (let attempt = 1; ; attempt += 1) {
      const response = await ask(path);
      if (response.ok) return response.json();
      if (response.status < 500 || attempt === READ_ATTEMPTS) throw new Error(`GitHub API ${path.split('?')[0]}: HTTP ${response.status}`);
      await wait(RETRY_WAIT_MS * attempt);
    }
  };
  const pages = async (path, key) => {
    const items = [];
    for (let page = 1; ; page += 1) {
      const body = await get(`${path}${path.includes('?') ? '&' : '?'}per_page=100&page=${page}`);
      items.push(...body[key]);
      if (body[key].length < 100) return items;
    }
  };
  return {
    listRuns() {
      const since = new Date(Date.now() - MAX_AGE_MS).toISOString().slice(0, 10);
      return pages(`/actions/workflows/pr-gates.yml/runs?event=pull_request&status=completed&created=%3E%3D${since}`, 'workflow_runs');
    },
    async listArtifactNames(runId) {
      return (await pages(`/actions/runs/${runId}/artifacts`, 'artifacts')).map((artifact) => artifact.name);
    },
    listJobs: (runId) => pages(`/actions/runs/${runId}/jobs?filter=all`, 'jobs'),
  };
}

function selectionFromEnv(env) {
  return Object.fromEntries(SELECTION_FIELDS.map((field) => [field, env[`SELECTION_${field.toUpperCase()}`] ?? '']));
}

function readPlan(file) {
  if (!file || !fs.existsSync(file)) return null;
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch {
    return null;
  }
}

function inputFromEnv(env) {
  const selection = selectionFromEnv(env);
  const functionalJobs = JSON.parse(env.FUNCTIONAL_JOBS_JSON || '[]');
  const forced = env.CI_MAIN_REUSE === 'off' ? 'repository variable CI_MAIN_REUSE is off'
    : FORCE_TRAILER.test(env.HEAD_COMMIT_MESSAGE || '') ? 'commit trailer CI-Full-Run: true' : '';
  return {
    forced,
    repository: env.GITHUB_REPOSITORY,
    tree: env.HEAD_TREE,
    base: env.BASE_SHA,
    contains: gitContains(process.cwd()),
    now: Date.now(),
    selection,
    selectedJobs: JSON.parse(selection.selected_jobs_json || '[]'),
    // The planned functional and performance jobs (scripts/ci/plan-ci.cjs) and the two plans main reuse compares.
    functionalJobs,
    functionalLegs: functionalJobs.map((job) => job.name),
    performanceShards: JSON.parse(env.PERFORMANCE_SHARDS_JSON || '[]'),
    plan: readPlan(env.CI_PLAN_PATH),
    reusedPlan: readPlan(env.REUSED_PLAN_PATH),
  };
}

function writeOutputs(outputs) {
  const lines = Object.entries(outputs).map(([key, value]) => `${key}=${String(value).replace(/\s*[\r\n]+\s*/g, ' ')}`).join('\n');
  if (process.env.GITHUB_OUTPUT) fs.appendFileSync(process.env.GITHUB_OUTPUT, `${lines}\n`);
  process.stdout.write(`${lines}\n`);
}

async function cli(argv = process.argv.slice(2), env = process.env) {
  const command = argv[0];
  if (command === 'selection-artifact') {
    writeOutputs({ name: selectionArtifactName(selectionFromEnv(env)) });
    return 0;
  }
  const input = inputFromEnv(env);
  const api = githubApi({ token: env.GITHUB_TOKEN, repository: input.repository });
  // The pull request run whose plan main takes over: the same run decide looks for. Any doubt names none.
  if (command === 'candidate') {
    let runId = '';
    try {
      if (!input.forced && knownTip(input.base)) {
        input.tree = execFileSync('git', ['rev-parse', `${env.HEAD_SHA}^{tree}`], { encoding: 'utf8' }).trim();
        runId = String((await candidateRun(api, { ...input, digest: selectionDigest(input.selection) }))?.id || '');
      }
    } catch (error) {
      process.stdout.write(`No candidate run: ${error.message}\n`);
    }
    writeOutputs({ run_id: runId });
    return 0;
  }
  if (command === 'decide') {
    const decision = await safeDecide(api, input, async (target) => {
      const head = env.HEAD_SHA;
      target.tree = execFileSync('git', ['rev-parse', `${head}^{tree}`], { encoding: 'utf8' }).trim();
      target.changedPaths = execFileSync('git', ['diff', '--name-only', env.BASE_SHA, head], { encoding: 'utf8' }).split('\n').filter(Boolean);
    });
    const { reuse } = decision;
    const functional = input.functionalJobs;
    const shards = input.performanceShards;
    writeOutputs({
      reason: decision.reason,
      reuse_json: JSON.stringify(reuse),
      reused_jobs_json: JSON.stringify(reuse?.jobs || []),
      // A job reused whole is skipped; its matrix stays the full list, so that it never expands to nothing.
      functional_jobs_run_json: JSON.stringify(reuse && !reuse.jobs.includes('e2e_functional') ? functional.filter((job) => !reuse.functionalLegs.includes(job.name)) : functional),
      performance_shards_run_json: JSON.stringify(reuse && !reuse.jobs.includes('e2e_performance_ci') ? shards.filter((shard) => !reuse.performanceLegs.includes(shard)) : shards),
    });
    return 0;
  }
  if (command === 'verify') {
    const claim = JSON.parse(env.REUSE_JSON || 'null');
    input.tree = env.HEAD_TREE;
    const errors = await verifyReuse(api, claim, input);
    if (errors.length) throw new Error(errors.join('\n'));
    process.stdout.write(claim ? `Relies on run ${claim.runId} attempt ${claim.runAttempt} (${claim.url}) for: ${[...claim.jobs, ...claim.functionalLegs, ...claim.performanceLegs].join(', ')}\n` : 'No reuse: every selected job ran in this run.\n');
    return 0;
  }
  throw new Error('Usage: main-reuse.cjs candidate | decide | verify | selection-artifact');
}

if (require.main === module) cli().then((code) => { process.exitCode = code; }, (error) => { console.error(error.message); process.exitCode = 1; });

module.exports = {
  CACHE_OWNERS, FORCE_TRAILER, MAX_AGE_MS, REUSABLE_JOBS, SELECTION_FIELDS,
  candidateRun, decideReuse, safeDecide, gitContains, githubApi, inputFromEnv, latestExecutions, provenSelection, selectionArtifactName, selectionDigest, verifyReuse,
};
