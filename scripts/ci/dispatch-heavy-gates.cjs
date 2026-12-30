#!/usr/bin/env node
'use strict';

// Starts Heavy Regression Gates (.github/workflows/heavy-gates.yml) the one allowed way: one run
// per commit carrying every gate, case and target it needs. Before dispatching it reads the
// workflow's most recent runs in one API call and refuses when
//   - a queued or in-progress run already has the same run-name (same commit and selection), or
//   - the run's jobs would take the heavy runs past MAX_ACTIVE_HEAVY_JOBS runner slots (every heavy
//     run lives in this repository, so this is the account-wide count). A gate with a functional
//     stage runs as several jobs side by side (scripts/ci/heavy-gate-parts.cjs), so jobs are counted,
//     not runs; each dispatch prints how many it asks for.
// A dispatch therefore costs two requests of the shared 5,000/hour API budget: that read and the
// dispatch itself, and a third to find the PR Gates run below. A refusal costs one. Each old queued
// run without a title of its own costs one more (markNotSetUp); normally there is none.
//
// A run of a gate that can take cases over names the commit's newest PR Gates run (scripts/ci/heavy-gate-proof.cjs): the
// gates do not repeat a functional case or a contract test it proved on its first attempt. The run's name shows it.
// --no-proof runs every case, and so does a focused, replayed or repeated selection, which exists to run again.
//
//   node scripts/ci/dispatch-heavy-gates.cjs --ref <commit> --gates search,edit-tags \
//     --cases FTC-TAGS-015 --targets artist-family [--repeat 5] [--no-proof] [--dry-run] [--workflow-ref main]
//
// --gates, --cases and --targets may repeat and take comma-separated lists; everything is merged
// into one run. Cases or targets imply the focused gate. --cases takes FTC ids, exact functional
// titles and pytest node ids (tests/py/test_x.py::test_name). A long list is fine: the workflow's
// concurrency group leaves it out, and GitHub cuts only the shown run-name, never the input.
//
// Diagnosis repeats: --repeat N runs the focused case set, and the android-update gate's in-app
// update E2E, N times in one job, reporting each repetition and failing on any failed one.
// --installed <ref> makes the android-update gate install that build first (default: the tested
// commit), e.g. --installed android/stable/13 for the owner's update path. The android-return gate
// repeats PR Gates' "API 36 real server return" leg the same way, against one real server, and
// android-handover the phone-and-web pair (PhoneWebHandoverTest) of its "API 36 real server" leg.
//
// Plan replay: --plan <run-id> --job <shard> runs one performance job of that PR Gates run's plan
// (its ci-plan artifact, scripts/ci/plan-ci.cjs) as focused targets: the same units, a split
// target's piece included, in the plan's order (run-regression-gate.ps1 orders them by profile, as
// the planner does). It is used to diagnose a flake. --job <functional-job-N> names a functional job
// instead: the focused gate downloads that run's plan and runs each of the job's lanes from it, with
// their cases, order and neighbours in the lane (run-regression-gate.ps1 -Plan -PlanJob). The lanes run one after
// another, where the original job ran them side by side: the same cases, not the same load, so a failure that
// needed the other lane's load on the runner may not repeat.

const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const { MAX_PARALLEL, gateJobs: plannedGateJobs } = require('./heavy-gate-parts.cjs');
const { PROOF_GATES } = require('./heavy-gate-proof.cjs');

// The most runner slots the queued and running heavy runs may hold together, account-wide, of the 40 the account
// has for every workflow.
const MAX_ACTIVE_HEAVY_JOBS = 30;

// The workflow's gate order; the run-name and the dispatched array always use it.
const GATES = ['search', 'problematic-files', 'html-reload', 'edit-tags', 'bounded-interactions', 'focused', 'android-update', 'android-return', 'android-handover'];
const REPEATABLE_GATES = ['focused', 'android-update', 'android-return', 'android-handover'];
const MAX_REPEAT = 10;
const WORKFLOW = 'heavy-gates.yml';
// The newest page of runs; queued and running runs are always among the newest.
const RUNS_ENDPOINT = `repos/{owner}/{repo}/actions/workflows/${WORKFLOW}/runs?per_page=100`;
const proofEndpoint = (sha) => `repos/{owner}/{repo}/actions/workflows/pr-gates.yml/runs?head_sha=${sha}&event=pull_request&per_page=5`;
const jobsEndpoint = (id) => `repos/{owner}/{repo}/actions/runs/${id}/jobs?per_page=1`;
// GitHub normally gives a run its jobs and its own title within seconds.
const SET_UP_WITHIN_MS = 10 * 60_000;
const ACTIVE_STATUSES = new Set(['queued', 'in_progress', 'waiting', 'pending', 'requested']);

function splitList(values) {
  return [...new Set(values.flatMap((value) => value.split(',')).map((item) => item.trim()).filter(Boolean))];
}

const CASE_ID = /^FTC-[A-Z0-9]+(?:-[A-Z0-9]+)*$/;

function escapeRegExp(text) {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

// The approved titles a focused selector runs, by the rule run-regression-gate.ps1 applies: a case id
// selects every title that carries it, also one naming several ids ("FTC-A, FTC-B, and FTC-C ...");
// any other selector is an exact title or its leading words.
function selectFocusedCases(selector, titles) {
  const carriesId = CASE_ID.test(selector)
    ? new RegExp(`(?:^|[^A-Z0-9-])${escapeRegExp(selector)}(?:$|[^A-Z0-9-])`)
    : null;
  return titles.filter((title) => title === selector || title.startsWith(`${selector} `)
    || Boolean(carriesId && carriesId.test(title)));
}

// The approved titles at the tested commit, which may list cases this checkout does not.
function approvedFunctionalTitles(ref) {
  const contract = JSON.parse(execFileSync('git', ['show', `${ref}:tests/ci/functional-shards.json`], {
    encoding: 'utf8', maxBuffer: 64 * 1024 * 1024,
  }));
  // The case registry; a commit from before it lists its cases only in its shards.
  const cases = contract.cases || contract.shards.flatMap((shard) => shard.invocations.flatMap((invocation) => invocation.cases));
  return cases.map(({ case: title }) => title);
}

// Lists are comma-separated, so a title that contains a comma arrives in pieces; each piece must
// still select a case here, or the run would fail on its runner after waiting for a slot.
function checkFocusedCases(cases, titles) {
  const unmatched = cases.filter((selector) => !selector.startsWith('tests/py/')
    && selectFocusedCases(selector, titles).length === 0);
  if (unmatched.length > 0) {
    throw new Error(`No approved functional case matches: ${unmatched.join(' | ')}. `
      + 'A title containing a comma cannot be passed whole; name its case id, which selects every title that carries it.');
  }
}

function buildSelection({ ref, gates = [], cases = [], targets = [], repeat = 1, installed = '', planRun = '', planJob = '' }) {
  const selection = { ref, cases: splitList(cases).sort(), targets: splitList(targets).sort(), repeat, installed };
  if (planJob) Object.assign(selection, { planRun, planJob });
  const requested = splitList(gates);
  const unknown = requested.filter((gate) => !GATES.includes(gate));
  if (unknown.length > 0) throw new Error(`Unknown gate: ${unknown.join(', ')}. Allowed: ${GATES.join(', ')}`);
  const focusedSelection = selection.cases.length > 0 || selection.targets.length > 0 || Boolean(planJob);
  if (focusedSelection) requested.push('focused');
  else if (requested.includes('focused')) throw new Error('The focused gate needs --cases or --targets.');
  if (requested.length === 0) throw new Error('Name at least one gate, case or target.');
  selection.gates = GATES.filter((gate) => requested.includes(gate));
  if (!Number.isInteger(repeat) || repeat < 1 || repeat > MAX_REPEAT) throw new Error(`--repeat takes 1 to ${MAX_REPEAT}.`);
  if (repeat > 1 && !selection.gates.some((gate) => REPEATABLE_GATES.includes(gate))) {
    throw new Error(`--repeat goes with ${REPEATABLE_GATES.join(' or ')}.`);
  }
  if (installed && !selection.gates.includes('android-update')) throw new Error('--installed goes with android-update.');
  return selection;
}

// Must stay identical to run-name in heavy-gates.yml (tests/js/dispatch-heavy-gates.test.js).
function runName({ ref, gates, cases, targets, repeat, installed, planRun, planJob, proofRun }) {
  return `Heavy gates ${JSON.stringify(gates)} on ${ref}`
    + (cases.length > 0 ? ` cases ${cases.join(',')}` : '')
    + (targets.length > 0 ? ` targets ${targets.join(',')}` : '')
    + (repeat > 1 ? ` repeat ${repeat}` : '')
    + (installed ? ` installed ${installed}` : '')
    + (planJob ? ` plan ${planRun} job ${planJob}` : '')
    + (proofRun ? ` proof ${proofRun}` : '');
}

// repeat, installed, the replayed plan and the proof are sent only when set, so a workflow ref from before them still accepts
// the dispatch.
function workflowInputs({ ref, gates, cases, targets, repeat, installed, planRun, planJob, proofRun }) {
  return {
    ref, gates: JSON.stringify(gates), cases: cases.join(','), targets: targets.join(','),
    ...(repeat > 1 ? { repeat: String(repeat) } : {}),
    ...(installed ? { installed } : {}),
    ...(planJob ? { plan_run: planRun, plan_job: planJob } : {}),
    ...(proofRun ? { proof_run: proofRun } : {}),
  };
}

// GitHub shows a run-name over 512 characters as its first 509 and "..." (run 51390577131).
function shownRunName(name) {
  return name.length > 512 ? `${name.slice(0, 509)}...` : name;
}

// The gates of a run, from the name the workflow gave it. A name that does not hold them counts as one full gate.
function runJobs(title, gateJobs) {
  const listed = /^Heavy gates (\[[^\]]*\]) on /.exec(title || '');
  try {
    return gateJobs(JSON.parse(listed[1]).filter((gate) => GATES.includes(gate)));
  } catch {
    return MAX_PARALLEL;
  }
}

// A run created while GitHub was failing can stay queued without a job or its own title, and GitHub refuses to cancel it.
// It holds no runner, so it counts nothing meanwhile. GitHub can still set it up much later (run 52456665319 after about
// 45 minutes); it then counts like any other run. Until enough runs end, the total can be over the limit by its jobs: new
// starts are refused, and what the account has no runner for waits in GitHub's queue. Without a clear answer of no jobs
// a run counts as before.
function markNotSetUp(runs, gh) {
  return runs.map((run) => {
    const suspect = run.status === 'queued' && !run.display_title?.startsWith('Heavy gates ')
      && Date.now() - Date.parse(run.created_at) > SET_UP_WITHIN_MS;
    if (!suspect) return run;
    try {
      return { ...run, notSetUp: gh(['api', jobsEndpoint(run.id), '--jq', '.total_count']).trim() === '0' };
    } catch {
      return run;
    }
  });
}

// The slots are counted for a run's whole life, from its dispatch: its lane jobs exist only once its plan job ends. The
// job that waits for a proof is not counted: it ends before the lanes or the gate that wait for it start.
function decide(selection, runs, { limit = MAX_ACTIVE_HEAVY_JOBS, gateJobs = plannedGateJobs } = {}) {
  const name = shownRunName(runName(selection));
  const active = runs.filter((run) => ACTIVE_STATUSES.has(run.status));
  // The same selection is the same run, whatever proof it names.
  const duplicate = active.find((run) => run.display_title?.replace(/ proof \d+$/, '') === name);
  if (duplicate) return { dispatch: false, reason: `Already ${duplicate.status}: ${duplicate.html_url}` };
  const asked = gateJobs(selection.gates);
  const held = active.map((run) => ({ ...run, jobs: run.notSetUp ? 0 : runJobs(run.display_title, gateJobs) }));
  const inUse = held.reduce((sum, run) => sum + run.jobs, 0);
  if (inUse + asked > limit) {
    return {
      dispatch: false,
      reason: `This run asks for ${asked} jobs and the queued and running heavy runs hold ${inUse} (limit ${limit}); `
        + 'wait for one to finish:\n'
        + held.map((run) => `  ${run.status} ${run.jobs} jobs ${run.notSetUp ? '(not set up by GitHub yet) ' : ''}${run.display_title} ${run.html_url}`).join('\n'),
    };
  }
  return { dispatch: true, reason: `Starting: ${name}\nIt asks for ${asked} jobs; the heavy runs then hold ${inUse + asked} of ${limit}.` };
}

// The commit's newest PR Gates run, for the gates that can take over what it proved. A cancelled one proves nothing.
function findProof({ ref, gates, repeat }, gh) {
  if (gates.includes('focused') || repeat > 1 || !gates.some((gate) => PROOF_GATES.includes(gate))) return null;
  // By id: a pull request opened with its label starts two runs in one second, and the listing puts either first.
  const [newest] = JSON.parse(gh(['api', proofEndpoint(ref), '--jq', '[.workflow_runs[] | {id, status, conclusion}]']))
    .sort((left, right) => right.id - left.id);
  const usable = newest && newest.conclusion !== 'cancelled';
  return {
    proofRun: usable ? String(newest.id) : '',
    reason: usable ? `It takes over what PR Gates run ${newest.id} proved on this commit; --no-proof runs every case.`
      : `It runs every case: ${newest ? `PR Gates run ${newest.id} was cancelled` : 'this commit has no PR Gates run'}.`,
  };
}

// One planned performance job's units, as the focused gate's targets.
function planJobTargets(plan, runId, shard) {
  const performance = (plan.jobs || []).filter((entry) => entry.suite === 'performance');
  const job = performance.find((entry) => entry.shard === shard);
  if (!job) {
    throw new Error(`run ${runId}'s plan has no performance job ${shard}; it has ${performance.map((entry) => entry.shard).join(', ')}`);
  }
  return job.targets.map((target) => (target.groups ? `${target.name}#${target.groups.join('+')}` : target.name));
}

// The run's ci-plan artifact, downloaded into a new empty folder and parsed as data.
function defaultReadPlan(runId) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'ci-plan-'));
  try {
    execFileSync('gh', ['run', 'download', String(runId), '--name', 'ci-plan', '--dir', directory], { stdio: 'ignore' });
    return JSON.parse(fs.readFileSync(path.join(directory, 'ci-plan.json'), 'utf8'));
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
}

function parseArgs(argv) {
  const options = { gates: [], cases: [], targets: [], repeat: 1, installed: '', dryRun: false, noProof: false, workflowRef: 'main', plan: '', job: '' };
  const lists = { '--gates': 'gates', '--cases': 'cases', '--targets': 'targets' };
  for (let index = 0; index < argv.length; index += 1) {
    const flag = argv[index];
    if (flag === '--dry-run') { options.dryRun = true; continue; }
    if (flag === '--no-proof') { options.noProof = true; continue; }
    const value = argv[index + 1];
    if (value === undefined || value.startsWith('--')) throw new Error(`${flag} needs a value.`);
    index += 1;
    if (lists[flag]) options[lists[flag]].push(value);
    else if (flag === '--ref') options.ref = value;
    else if (flag === '--workflow-ref') options.workflowRef = value;
    else if (flag === '--repeat') options.repeat = /^\d+$/.test(value) ? Number(value) : NaN;
    else if (flag === '--installed') options.installed = value;
    else if (flag === '--plan') options.plan = value;
    else if (flag === '--job') options.job = value;
    else throw new Error(`Unknown option: ${flag}`);
  }
  if (!options.ref) throw new Error('--ref <commit> is required.');
  if (Boolean(options.plan) !== Boolean(options.job)) throw new Error('--plan and --job go together.');
  return options;
}

function defaultGh(args) {
  return execFileSync('gh', args, { encoding: 'utf8' });
}

function defaultResolveCommit(ref) {
  return execFileSync('git', ['rev-parse', '--verify', `${ref}^{commit}`], { encoding: 'utf8' }).trim();
}

function main(argv, {
  gh = defaultGh, resolveCommit = defaultResolveCommit, log = console.log, approvedTitles = approvedFunctionalTitles,
  readPlan = defaultReadPlan, gateJobs = plannedGateJobs,
} = {}) {
  const options = parseArgs(argv);
  if (options.plan) {
    const plan = readPlan(options.plan);
    const functional = (plan.jobs || []).find((entry) => entry.suite === 'functional' && entry.name === options.job);
    if (functional) {
      Object.assign(options, { planRun: options.plan, planJob: options.job });
      log(`Plan replay: replaying ${options.job} (lanes ${functional.lanes.map((lane) => lane.name).join(', ')}) of run ${options.plan}`);
    } else {
      options.targets.push(planJobTargets(plan, options.plan, options.job).join(','));
      log(`Plan replay: replaying ${options.job} of run ${options.plan}`);
    }
  }
  // One commit per run: a branch name is pinned to its commit so duplicates compare equal.
  const selection = buildSelection({
    ...options, ref: resolveCommit(options.ref), installed: options.installed && resolveCommit(options.installed),
  });
  checkFocusedCases(selection.cases, approvedTitles(selection.ref));
  const runs = markNotSetUp(JSON.parse(gh(['api', RUNS_ENDPOINT, '--jq',
    '[.workflow_runs[] | {id, status, created_at, display_title, html_url}]'])), gh);
  const decision = decide(selection, runs, { gateJobs });
  log(decision.reason);
  if (!decision.dispatch) return 1;
  const proof = options.noProof ? null : findProof(selection, gh);
  if (proof) {
    selection.proofRun = proof.proofRun;
    log(proof.reason);
  }
  if (options.dryRun) {
    log(`Dry run; would dispatch on ${options.workflowRef}: ${JSON.stringify(workflowInputs(selection))}`);
    return 0;
  }
  const fields = Object.entries(workflowInputs(selection)).flatMap(([name, value]) => ['-f', `inputs[${name}]=${value}`]);
  gh(['api', '--method', 'POST', `repos/{owner}/{repo}/actions/workflows/${WORKFLOW}/dispatches`,
    '-f', `ref=${options.workflowRef}`, ...fields]);
  log(`Dispatched. Find it with: gh run list --workflow ${WORKFLOW} --limit 5`);
  return 0;
}

module.exports = {
  MAX_ACTIVE_HEAVY_JOBS, GATES, MAX_REPEAT, RUNS_ENDPOINT, buildSelection, selectFocusedCases, runName, workflowInputs, decide, main,
};

if (require.main === module) {
  try {
    process.exitCode = main(process.argv.slice(2));
  } catch (error) {
    console.error(error.message);
    process.exitCode = 2;
  }
}
