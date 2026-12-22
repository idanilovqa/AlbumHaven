// The CI planner: one plan per run, made in review_scope from the units the run selected and the measured
// times (scripts/ci/ci-times.cjs). Every job runs exactly its plan's units, writes which it ran, and the
// Cloud Verification Gate checks each planned unit ran exactly once in its planned job (verifyRan). A rerun
// of failed jobs reads the same plan (review_scope is not rerun); `--plan <run>` replays a run's plan;
// a push to main takes over the merged pull request run's plan when it fits (inheritPlan), so main reuse
// compares like with like. Only constraints are checked in; no placement is.
//
// Usage:
//   node scripts/ci/plan-ci.cjs plan [--selection <file>] --out <file> [--store <file>] [--inherit <file>]
//                                    [--replay] [--github-output <file>] [--summary <file>]
//     (without --selection, PLAN_SELECTION_JSON holds the classifier's performance selection)
//   node scripts/ci/plan-ci.cjs verify --plan <file> --reports <dir> [--jobs <json list of shards that ran>]
const fs = require('node:fs');
const path = require('node:path');

const ciTimes = require('./ci-times.cjs');
const { planPerformance } = require('./pack-performance-shards.cjs');
const { PERFORMANCE_PROFILES } = require('./resolve-ci-shard.cjs');
const { targetVariants } = require('../run-performance-playwright.cjs');

const SCHEMA_VERSION = 1;

function planSuites({ selection, store, previousPlan }) {
  const profiles = {};
  for (const [profile, targets] of Object.entries(selection.performance || {})) {
    if (!PERFORMANCE_PROFILES[profile]) throw new Error(`unknown performance profile ${profile}`);
    if (targets.length) profiles[profile] = { libraryImage: PERFORMANCE_PROFILES[profile].libraryImage === true, targets };
  }
  return planPerformance({ profiles, store, previousPlan });
}

function planRun({ selection, store, storeSource, run = {} }) {
  const planned = planSuites({ selection, store, previousPlan: store.plan || null });
  return {
    schemaVersion: SCHEMA_VERSION,
    runId: run.runId ? String(run.runId) : null,
    headSha: run.headSha || null,
    times: { source: storeSource.source, ...(storeSource.reason ? { reason: storeSource.reason } : {}) },
    jobs: planned.jobs,
    moves: planned.moves,
    warnings: planned.warnings,
    estimated: planned.estimated,
  };
}

function selectedTargets(selection) {
  return [...new Set(Object.values(selection.performance || {}).flat())];
}

// Takes over another run's plan when it runs exactly the selected targets, each whole or as one declared way to
// split it. Main uses it for the merged pull request run's plan; --replay for a run's plan replayed for a flake.
function inheritPlan(plan, { selection, replay = false }) {
  if (!plan || plan.schemaVersion !== SCHEMA_VERSION || !Array.isArray(plan.jobs)) {
    return { ok: false, reason: 'the plan cannot be read' };
  }
  const pieces = plan.jobs.flatMap((job) => job.units.map((unit) => {
    const [target, groups] = unit.slice('performance:'.length).split('#');
    return { target, groups: groups ? groups.split('+') : null };
  }));
  const held = [...new Set(pieces.map((piece) => piece.target))];
  const wanted = selectedTargets(selection);
  const missing = wanted.find((target) => !held.includes(target));
  if (missing) return { ok: false, reason: `the plan does not hold performance:${missing}` };
  const extra = held.find((target) => !wanted.includes(target));
  if (extra) return { ok: false, reason: `the plan holds performance:${extra}, which is not selected` };
  const key = (piece) => `${piece.target}#${piece.groups?.join('+')}`;
  const broken = held.find((target) => !targetVariants(target).some((variant) => JSON.stringify(variant.map(key).sort())
    === JSON.stringify(pieces.filter((piece) => piece.target === target).map(key).sort())));
  if (broken) return { ok: false, reason: `the plan does not run performance:${broken} exactly once` };
  return {
    ok: true,
    plan: { ...plan, moves: [], ...(replay ? { replayOf: plan.runId } : { inheritedFrom: plan.runId }) },
  };
}

// Every planned unit ran exactly once, in the job it was planned for, and nothing else ran. A report lists
// the units one job ran, passed or failed; a job without a report ran none of its units.
function verifyRan(plan, reports, { jobs } = {}) {
  // Only the jobs that ran in this run: a job main reused was proved in the pull request run.
  const checked = jobs ? plan.jobs.filter((job) => jobs.includes(job.id)) : plan.jobs;
  const reused = new Set(plan.jobs.filter((job) => !checked.includes(job)).map((job) => job.id));
  const plannedJob = new Map(checked.flatMap((job) => job.units.map((unit) => [unit, job.id])));
  const seen = new Map();
  const errors = [];
  for (const report of reports.filter((entry) => !reused.has(entry.job))) {
    for (const { unit } of report.units || []) {
      if (!plannedJob.has(unit)) {
        errors.push(`${unit} ran but was not planned`);
        continue;
      }
      if (plannedJob.get(unit) !== report.job) errors.push(`${unit} ran in ${report.job} but was planned for ${plannedJob.get(unit)}`);
      seen.set(unit, (seen.get(unit) || 0) + 1);
    }
  }
  for (const unit of plannedJob.keys()) {
    const count = seen.get(unit) || 0;
    if (count === 0) errors.push(`${unit} did not run`);
    else if (count > 1) errors.push(`${unit} ran ${count} times`);
  }
  return errors;
}

// Each job's report from its latest attempt: a rerun of a failed job ran its units again, once.
function latestAttempts(reports) {
  const latest = new Map();
  for (const report of reports) {
    const held = latest.get(report.job);
    if (!held || Number(report.attempt) > Number(held.attempt)) latest.set(report.job, report);
  }
  return [...latest.values()];
}

// Each job's sorted units: main reuse reuses a job only with the same id and the same units.
function jobUnits(plan) {
  return Object.fromEntries(plan.jobs.map((job) => [job.id, [...job.units].sort()]));
}

function targetSpec(target) {
  return target.groups ? `${target.name}#${target.groups.join('+')}` : target.name;
}

function matrixOutputs(plan) {
  const performance = plan.jobs.filter((job) => job.suite === 'performance');
  return {
    performance_shards_json: JSON.stringify(performance.map((job) => job.shard)),
    performance_plan_json: JSON.stringify(Object.fromEntries(performance.map((job) => [job.shard, {
      profile: job.profile,
      targets: job.targets.map(targetSpec),
    }]))),
  };
}

function minutes(seconds) {
  return (seconds / 60).toFixed(1);
}

function formatSummary(plan) {
  const lines = ['## CI plan', ''];
  const times = plan.times.source === 'store' ? 'times: measured store' : `times: fallback (${plan.times.reason || 'no store'})`;
  lines.push(`- ${times}`);
  if (plan.inheritedFrom) lines.push(`- plan taken over from run ${plan.inheritedFrom}`);
  if (plan.replayOf) lines.push(`- plan replayed from run ${plan.replayOf}`);
  lines.push('', '| job | units | prepared hit | raw hit | both missed |', '|---|---|---|---|---|');
  for (const { id, units, predicted } of plan.jobs) {
    lines.push(`| ${id} | ${units.map((unit) => unit.slice(unit.indexOf(':') + 1)).join(', ')} | `
      + `${minutes(predicted.prepared)} | ${minutes(predicted.raw)} | ${minutes(predicted.built)} |`);
  }
  if (plan.estimated.length) {
    lines.push('', 'Estimated (no measured time yet):');
    for (const { unit, source } of plan.estimated) lines.push(`- ${unit}: ${source}`);
  }
  if (plan.moves.length) {
    lines.push('', 'Moved against the previous plan:');
    for (const move of plan.moves) lines.push(`- ${move.unit}: ${move.from} → ${move.to} (${move.reason})`);
  }
  for (const warning of plan.warnings) lines.push('', `> [!WARNING]\n> ${warning}`);
  return `${lines.join('\n')}\n`;
}

function argument(args, name) {
  const at = args.indexOf(name);
  return at >= 0 ? args[at + 1] : undefined;
}

function main(args = process.argv.slice(2)) {
  const [command, ...rest] = args;
  if (command === 'plan') {
    // The classifier's performance selection (profile -> targets), from a file or the workflow's env.
    const selectionFile = argument(rest, '--selection');
    const selection = { performance: JSON.parse(selectionFile ? fs.readFileSync(selectionFile, 'utf8') : (process.env.PLAN_SELECTION_JSON || '{}')) };
    const { store, source, reason } = ciTimes.readStore(argument(rest, '--store'));
    let plan = null;
    const inherit = argument(rest, '--inherit');
    if (inherit && fs.existsSync(inherit)) {
      const taken = inheritPlan(JSON.parse(fs.readFileSync(inherit, 'utf8')), { selection, replay: rest.includes('--replay') });
      if (taken.ok) plan = taken.plan;
      else process.stdout.write(`[ci-plan] not taking over ${inherit}: ${taken.reason}; planning anew\n`);
    }
    plan ||= planRun({
      selection,
      store,
      storeSource: { source, reason },
      run: { runId: process.env.GITHUB_RUN_ID, headSha: process.env.GITHUB_SHA },
    });
    const out = argument(rest, '--out');
    fs.mkdirSync(path.dirname(out), { recursive: true });
    fs.writeFileSync(out, `${JSON.stringify(plan, null, 2)}\n`, 'utf8');
    const output = argument(rest, '--github-output');
    if (output) {
      fs.appendFileSync(output, Object.entries(matrixOutputs(plan)).map(([key, value]) => `${key}=${value}`).join('\n') + '\n', 'utf8');
    }
    const summary = argument(rest, '--summary');
    if (summary) fs.appendFileSync(summary, formatSummary(plan), 'utf8');
    return 0;
  }
  if (command === 'verify') {
    const plan = JSON.parse(fs.readFileSync(argument(rest, '--plan'), 'utf8'));
    const jobs = argument(rest, '--jobs');
    const errors = verifyRan(plan, latestAttempts(ciTimes.readReports(argument(rest, '--reports'))),
      jobs ? { jobs: JSON.parse(jobs).map((shard) => `performance:${shard}`) } : {});
    for (const error of errors) process.stderr.write(`[ci-plan] ${error}\n`);
    return errors.length ? 1 : 0;
  }
  throw new Error('Usage: plan-ci.cjs <plan|verify> ...');
}

if (require.main === module) process.exitCode = main();

module.exports = {
  SCHEMA_VERSION,
  formatSummary,
  inheritPlan,
  jobUnits,
  latestAttempts,
  matrixOutputs,
  planRun,
  verifyRan,
};
