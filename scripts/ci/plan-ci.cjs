// The CI planner: one plan per run, made in review_scope from the units the run selected and the measured
// times (scripts/ci/ci-times.cjs). Every job runs exactly its plan's units, writes which it ran, and the
// Cloud Verification Gate checks each planned unit ran exactly once in its planned job (verifyRan). A rerun
// of failed jobs reads the same plan (review_scope is not rerun); a push to main takes over the merged pull
// request run's plan when it fits (inheritPlan), so main reuse compares like with like.
// `dispatch-heavy-gates.cjs --plan <run> --job <shard>` reads a run's ci-plan artifact to replay one job on the
// heavy runner. The planned suites are the performance targets (pack-performance-shards.cjs), the browser
// suites' spec files (plan-browser-suites.cjs) and the functional cases (plan-functional-suite.cjs). Only
// constraints are checked in (tests/ci/ci-plan-constraints.json, the performance target registry, and the
// functional case registry with its test-data matrix); no placement is.
//
// Usage:
//   node scripts/ci/plan-ci.cjs plan [--selection <file>] --out <file> [--store <file>] [--inherit <file>]
//                                    [--github-output <file>] [--summary <file>]
//     (without --selection, PLAN_SELECTION_JSON holds the classifier's performance selection)
//     (PLAN_BROWSER_SUITES: the selected browser suites, comma-separated, of tests/ci/ci-plan-constraints.json)
//                                    [--functional-cases <file>]
//     (--functional-cases: the classifier's selected functional cases, a JSON array of
//      functional:<config>|<project>|<test>|<case>)
//     (--github-output also gets plan_sha256, the plan file's SHA-256, which every job compares after its download)
//   node scripts/ci/plan-ci.cjs check --plan <file> --sha256 <hash> --job <name>
//     (a functional job, before any setup: the plan is the run's and holds this job with the lanes in LANES_JSON)
//   node scripts/ci/plan-ci.cjs local --out <file> [--suite <suite>]... [--area <area>]... [--case <exact title>]...
//                                     [--plan <given plan> [--lane <lane>]]
//     (a local run, scripts/run-functional-e2e-local.ps1: its selection planned from tests/ci/ci-times-fallback.json,
//      every case without one; or a given plan, such as a red hosted job's, repeated byte for byte. Prints
//      {plan, sha256, lanes, cases, partial}; partial when --case narrows a given plan's lanes.)
//   node scripts/ci/plan-ci.cjs local-verify --plan <file> --blobs <dir> --lane <lane>... [--case <exact title>]...
//     (each planned case of those lanes, or only the named ones, ran exactly once in its lane: <dir>/<lane> holds its blobs)
//   node scripts/ci/plan-ci.cjs files --job <id> --suite <suite>   (BROWSER_PLAN_JSON: the plan's browser files)
//   node scripts/ci/plan-ci.cjs reused --plan <file> --reuse <main reuse claim json> --github-output <file>
//   node scripts/ci/plan-ci.cjs verify --plan <file> --reports <dir> [--reuse <main reuse claim json>]
//                                     [--functional-mode <pipeline mode>]
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const ciTimes = require('./ci-times.cjs');
const { planPerformance } = require('./pack-performance-shards.cjs');
const { PERFORMANCE_PROFILES } = require('./resolve-ci-shard.cjs');
const { targetVariants } = require('../run-performance-playwright.cjs');
const { BROWSER_CONSTRAINTS, browserSpecFiles, groupOf, planBrowser } = require('./plan-browser-suites.cjs');
const { FUNCTIONAL_LIMITS, MAXIMUM_LANES, functionalUnit, planFunctional, readPlanLanes, readRegistry } = require('./plan-functional-suite.cjs');
const { MODEL: RUN_MODEL, chooseFunctionalTarget, predictRun } = require('./plan-run-model.cjs');
const ciWaves = require('./ci-waves.cjs');
const { proveRegistry } = require('./prove-functional-registry.cjs');

const SCHEMA_VERSION = 1;

// The store's measured minutes of the jobs outside the plan (ci-times.cjs mergeJobMinutes), for the run model.
function measuredJobMinutes(store) {
  const measured = ciTimes.jobMinutes(store);
  return Object.fromEntries(Object.keys(RUN_MODEL.unplannedJobs).filter((id) => measured[id]?.length).map((id) => [id, measured[id]]));
}

function planSuites({ selection, store, previousPlan, timesSource = 'store' }) {
  const times = { source: timesSource, jobMinutes: measuredJobMinutes(store) };
  const profiles = {};
  for (const [profile, targets] of Object.entries(selection.performance || {})) {
    if (!PERFORMANCE_PROFILES[profile]) throw new Error(`unknown performance profile ${profile}`);
    if (targets.length) profiles[profile] = { libraryImage: PERFORMANCE_PROFILES[profile].libraryImage === true, targets };
  }
  const performance = planPerformance({ profiles, store, previousPlan });
  const browser = planBrowser({ suites: selection.browser || [], store, previousPlan });
  const registry = readRegistry();
  const cases = selectedCases(selection, registry);
  // The functional target from the whole-run model (plan-run-model.cjs): each candidate planned afresh, then the
  // chosen one planned against the previous plan.
  const others = [...performance.jobs, ...browser.jobs];
  const target = cases.length ? chooseFunctionalTarget((targetSeconds) => {
    try {
      return {
        times,
        jobs: [...others, ...planFunctional({ cases, store, registry, limits: { ...FUNCTIONAL_LIMITS, targetSeconds } }).jobs],
      };
    } catch (error) {
      if (error.code === 'FUNCTIONAL_LANES_EXCEEDED') return null;
      throw error;
    }
  }) : null;
  const functional = planFunctional({
    cases, store, previousPlan, registry,
    ...(target ? { limits: { ...FUNCTIONAL_LIMITS, targetSeconds: target.targetSeconds } } : {}),
  });
  const suites = [performance, browser, functional];
  const planned = Object.fromEntries(['jobs', 'moves', 'warnings', 'estimated'].map((key) => [key, suites.flatMap((suite) => suite[key])]));
  if (target?.warning) planned.warnings.push(target.warning);
  const predicted = predictRun({ times, jobs: planned.jobs });
  planned.run = {
    functionalTargetSeconds: target?.targetSeconds ?? null,
    candidates: target?.candidates ?? [],
    ...Object.fromEntries(Object.entries(predicted).filter(([key]) => key.endsWith('Minutes'))
      .map(([key, value]) => [key, Math.round(value * 100) / 100])),
    waves: predicted.waves,
    // Each split definition's units, original and copy (tests/ci/ci-waves.json): the planner alone decides them.
    lists: predicted.lists,
    unplannedPlacedBy: predicted.unplannedPlacedBy,
  };
  return planned;
}

// The registry's cases the selection names, in registry order.
function selectedCases(selection, registry) {
  const wanted = new Set(selection.functional || []);
  const held = new Set(registry.cases.map(functionalUnit));
  const unknown = [...wanted].find((unit) => !held.has(unit));
  if (unknown) throw new Error(`the functional selection names ${unknown}, which the case registry does not hold`);
  return registry.cases.filter((ownedCase) => wanted.has(functionalUnit(ownedCase)));
}

// The plan of these registry cases (by default every one) from the checked-in fallback times alone: what a run
// with no measured store plans, for a local run, a sample report or a test.
function fallbackPlan(cases = readRegistry().cases) {
  const { store } = ciTimes.readStore(null);
  return planRun({ selection: { functional: cases.map(functionalUnit) }, store, storeSource: { source: 'fallback' } });
}

function planRun({ selection, store, storeSource, run = {} }) {
  const planned = planSuites({ selection, store, previousPlan: store.plan || null, timesSource: storeSource.source });
  return {
    schemaVersion: SCHEMA_VERSION,
    runId: run.runId ? String(run.runId) : null,
    headSha: run.headSha || null,
    // Seconds on the reference machine (ci-times.cjs); unconverted: the units still planned from samples without a CPU model.
    times: { source: storeSource.source, ...(storeSource.reason ? { reason: storeSource.reason } : {}),
      reference: ciTimes.CPU_FACTORS.reference, unconverted: ciTimes.unmodelledCount(store),
      // The measured minutes the unplanned jobs were placed by; a job not named here was placed by the checked-in ones.
      jobMinutes: measuredJobMinutes(store) },
    jobs: planned.jobs,
    moves: planned.moves,
    warnings: planned.warnings,
    estimated: planned.estimated,
    // The whole-run model's choice and prediction (plan-run-model.cjs), written before the run starts.
    run: planned.run,
  };
}

// The matrix list of each split definition and its copy, as review_scope outputs (<original>_wave<n>_json): the plan's
// lists, each unit as the matrix takes it, kept to the units this run still runs (main reuses the others). runUnits:
// the run's own units of a definition whose units a run input holds (tests/ci/ci-waves.json unitsFrom). A plan without
// lists (one taken over from before the waves, or no plan), or lists made before a definition was split (no list for
// it or its copy), runs every unit in the original's wave, and so does a run with the copies turned off (the
// repository variable CI_WAVE_COPIES=off), which goes back to one definition a job without a release. A unit the run
// runs that the plan's lists put in no wave, or in both, is an error naming it.
function waveListOutputs(plan, { runUnits = {}, copies = '' }) {
  if (!['', 'off'].includes(copies)) throw new Error(`CI_WAVE_COPIES must be empty or off, not ${copies}`);
  const planLists = copies === 'off' ? null : plan?.run?.lists;
  const outputs = {};
  for (const [original, { copy, unitsFrom }] of Object.entries(ciWaves.WAVES.split)) {
    const units = ciWaves.unitsOf(original) || runUnits[unitsFrom];
    if (!Array.isArray(units)) throw new Error(`wave-lists needs the run's ${unitsFrom} for ${original}`);
    const names = units.map(ciWaves.unitName);
    const lists = planLists && [original, copy].some((definition) => Object.hasOwn(planLists, definition)) ? planLists : null;
    const planned = Object.fromEntries([original, copy].map((definition) => [definition,
      lists ? (lists[definition] || []).map(String) : (definition === original ? names : [])]));
    if (lists) {
      for (const name of names) {
        const count = [original, copy].filter((definition) => planned[definition].includes(name)).length;
        if (count !== 1) throw new Error(`${original}'s unit ${name} is in ${count === 0 ? 'no wave' : 'both waves'} of the plan`);
      }
    }
    for (const definition of [original, copy]) {
      const kept = planned[definition].filter((name) => names.includes(name));
      outputs[ciWaves.listOutput(definition)] = JSON.stringify(kept.map((name) => units[names.indexOf(name)]));
    }
  }
  return outputs;
}

function selectedTargets(selection) {
  return [...new Set(Object.values(selection.performance || {}).flat())];
}

// Why a plan's browser jobs cannot be taken over, or null: they must be the selected suites' and hold exactly
// today's spec files, each once.
function inheritBrowser(plan, selection) {
  const suites = selection.browser || [];
  const units = plan.jobs.filter((job) => job.suite === 'browser').flatMap((job) => job.units);
  const extra = [...new Set(units.map((unit) => unit.slice(0, unit.indexOf(':'))))].find((suite) => !suites.includes(suite));
  if (extra) return `the plan holds the ${extra} suite, which is not selected`;
  for (const suite of suites) {
    const wanted = browserSpecFiles(BROWSER_CONSTRAINTS[groupOf(suite)].suites[suite].testDir).map((file) => `${suite}:${file}`);
    const missing = wanted.find((unit) => !units.includes(unit));
    if (missing) return `the plan does not hold ${missing}`;
    const stale = units.find((unit) => unit.startsWith(`${suite}:`) && !wanted.includes(unit));
    if (stale) return `the plan holds ${stale}, which no longer exists`;
  }
  if (new Set(units).size !== units.length) return 'the plan runs a spec file twice';
  return null;
}

// Why a plan's functional jobs cannot be taken over, or null: they must hold exactly the selected cases, each once,
// with the constraints the registry and the test-data matrix give them today.
function inheritFunctional(plan, selection) {
  const registry = readRegistry();
  const lanes = plan.jobs.filter((job) => job.suite === 'functional').flatMap((job) => job.lanes);
  const units = plan.jobs.filter((job) => job.suite === 'functional').flatMap((job) => job.units);
  const wanted = selectedCases(selection, registry);
  const wantedUnits = new Set(wanted.map(functionalUnit));
  const extra = units.find((unit) => !wantedUnits.has(unit));
  if (extra) return `the plan holds ${extra}, which is not selected`;
  const missing = [...wantedUnits].find((unit) => !units.includes(unit));
  if (missing) return `the plan does not hold ${missing}`;
  if (new Set(units).size !== units.length) return 'the plan runs a functional case twice';
  const { errors } = proveRegistry({ shards: lanes }, { cases: wanted }, registry.matrixRows);
  return errors.length ? `the plan's functional lanes no longer match the case registry: ${errors[0].split('\n')[0]}` : null;
}

// Takes over another run's plan when it runs exactly the selected targets, each whole or as one declared way to
// split it. Main uses it for the merged pull request run's plan.
function inheritPlan(plan, { selection }) {
  if (!plan || plan.schemaVersion !== SCHEMA_VERSION || !Array.isArray(plan.jobs)) {
    return { ok: false, reason: 'the plan cannot be read' };
  }
  const refused = inheritBrowser(plan, selection) || inheritFunctional(plan, selection);
  if (refused) return { ok: false, reason: refused };
  const pieces = plan.jobs.filter((job) => job.suite === 'performance').flatMap((job) => job.units.map((unit) => {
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
    plan: { ...plan, moves: [], inheritedFrom: plan.runId },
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
  // A focused run (--grep) of a job runs only its matching files; it may leave planned units out, never run one twice.
  const partial = new Set(reports.filter((report) => report.partial === true).map((report) => report.job));
  for (const unit of plannedJob.keys()) {
    const count = seen.get(unit) || 0;
    if (count === 0 && !partial.has(plannedJob.get(unit))) errors.push(`${unit} did not run`);
    else if (count > 1) errors.push(`${unit} ran ${count} times`);
  }
  return errors;
}

// The functional cases that ran against what had to run, beside verifyRan, which checks only the plan against
// itself: on a full run the tested commit's registry, otherwise the cases the classifier selected (their titles,
// focused_run_cases_json). A job main reused ran its plan's cases in the pull request run.
function functionalCoverageErrors({ plan, reports, mode, registry, selectedTitles = [], reusedJobs = [] }) {
  const full = mode === 'full';
  const titles = new Set(selectedTitles);
  const expected = registry.cases.filter((ownedCase) => full || titles.has(ownedCase.case)).map(functionalUnit);
  const ran = new Set([
    ...reports.filter((report) => report.job.startsWith('functional:') && !reusedJobs.includes(report.job))
      .flatMap((report) => (report.units || []).map(({ unit }) => unit)),
    ...plan.jobs.filter((job) => job.suite === 'functional' && reusedJobs.includes(job.id)).flatMap((job) => job.units),
  ]);
  const wanted = new Set(expected);
  const errors = [];
  if (ran.size !== wanted.size) {
    errors.push(full ? `functional reports ran ${ran.size} cases, but the tested commit's registry holds ${wanted.size}`
      : `functional reports ran ${ran.size} cases, but the classifier selected ${wanted.size} for this ${mode} run`);
  }
  for (const unit of expected.filter((entry) => !ran.has(entry))) {
    errors.push(full ? `functional case ${unit} of the tested commit's registry did not run`
      : `functional case ${unit}, which the classifier selected for this ${mode} run, did not run`);
  }
  for (const unit of [...ran].filter((entry) => !wanted.has(entry))) {
    errors.push(full ? `functional case ${unit} ran but is not in the tested commit's registry`
      : `functional case ${unit} ran but the classifier did not select it for this ${mode} run`);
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

// The plan's jobs main reused from the pull request run (scripts/ci/main-reuse.cjs claim): a whole job family, or
// functional and performance legs one by one. Their units were proved in that run, and their times come from its reports.
const REUSED_FAMILIES = Object.freeze({
  test_components: (job) => job.group === 'components',
  e2e_mobile: (job) => job.group === 'mobile',
  e2e_phase7: (job) => job.id === 'phase7:main',
  e2e_phase7_boundary: (job) => job.id === 'phase7:boundary',
  e2e_performance_ci: (job) => job.suite === 'performance',
  e2e_functional: (job) => job.suite === 'functional',
});

function reusedJobIds(plan, claim) {
  if (!claim) return [];
  const legs = [
    ...(claim.functionalLegs || []).map((name) => `functional:${name}`),
    ...(claim.performanceLegs || []).map((shard) => `performance:${shard}`),
  ];
  return plan.jobs.filter((job) => legs.includes(job.id)
    || (claim.jobs || []).some((family) => REUSED_FAMILIES[family]?.(job))).map((job) => job.id);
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
  const browser = plan.jobs.filter((job) => job.suite === 'browser');
  const shards = (group) => JSON.stringify(browser.filter((job) => job.group === group).map((job) => job.shard));
  return {
    components_shards_json: shards('components'),
    mobile_shards_json: shards('mobile'),
    browser_plan_json: JSON.stringify(Object.fromEntries(browser.map((job) => [job.id, job.files]))),
    functional_jobs_json: JSON.stringify(plan.jobs.filter((job) => job.suite === 'functional')
      .map((job) => ({ name: job.name, lanes: job.lanes.map((lane) => lane.name) }))),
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
  if (plan.times.reference) {
    lines.push(`- seconds on the reference machine (${plan.times.reference})${plan.times.unconverted
      ? `; ${plan.times.unconverted} units still planned from samples without a CPU model` : ''}`);
  }
  if (plan.inheritedFrom) lines.push(`- plan taken over from run ${plan.inheritedFrom}`);
  // A performance job is predicted for each image case; a browser or functional job for its usual run, its units
  // counted.
  const counted = (count, noun) => `${count} ${noun}${count === 1 ? '' : 's'}`;
  lines.push('', '| job | units | predicted min |', '|---|---|---|');
  for (const { id, suite, units, lanes, predicted } of plan.jobs) {
    const named = suite === 'browser' ? counted(units.length, 'spec file')
      : suite === 'functional' ? `${counted(units.length, 'case')} in ${counted(lanes.length, 'lane')}`
        : units.map((unit) => unit.slice(unit.indexOf(':') + 1)).join(', ');
    const cases = suite !== 'performance' ? minutes(predicted.usual)
      : `prepared ${minutes(predicted.prepared)} · raw ${minutes(predicted.raw)} · both missed ${minutes(predicted.built)}`;
    lines.push(`| ${id} | ${named} | ${cases} |`);
  }
  if (plan.run) {
    const { run } = plan;
    lines.push('', '### The whole run, predicted before it starts (plan-run-model.cjs)', '',
      `- waves (tests/ci/ci-waves.json): ${run.waves.map((wave) => wave.length).join(' / ')} jobs; `
        + Object.entries(run.lists || {}).map(([definition, units]) => `${definition} ${units.length}`).join(', '),
      `- whole run: median ${run.medianMinutes} min, p90 ${run.p90Minutes} min; slowest functional job p90 ${run.slowestFunctionalP90Minutes} min`);
    if (run.unplannedPlacedBy) {
      lines.push(`- unplanned jobs placed by measured minutes: ${run.unplannedPlacedBy.store} from the store, `
        + `${run.unplannedPlacedBy.fallback} from the checked-in fallback (tests/ci/ci-run-model.json)`);
    }
    if (run.candidates.length) {
      lines.push(`- functional target ${run.functionalTargetSeconds / 60} min: the shortest whole-run p90 of the targets whose `
        + `slowest functional job stays within ${RUN_MODEL.slowestFunctionalP90Seconds / 60} min at p90`, '',
      '| functional target min | jobs | median min | p90 min | slowest functional p90 min |', '|---|---|---|---|---|');
      for (const candidate of run.candidates) {
        const mark = candidate.targetSeconds === run.functionalTargetSeconds ? ' (chosen)' : '';
        if (candidate.unplannable) {
          lines.push(`| ${candidate.targetSeconds / 60} | cannot be planned in ${MAXIMUM_LANES} lanes of one kind | | | |`);
          continue;
        }
        lines.push(`| ${candidate.targetSeconds / 60}${mark} | ${candidate.jobs} | ${candidate.medianMinutes} | ${candidate.p90Minutes} | `
          + `${candidate.slowestFunctionalP90Minutes} |`);
      }
    }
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

function main(args = process.argv.slice(2), { env = process.env, write = (text) => process.stdout.write(text) } = {}) {
  const [command, ...rest] = args;
  if (command === 'files') {
    const job = argument(rest, '--job');
    const files = JSON.parse(env.BROWSER_PLAN_JSON || '{}')[job];
    if (!files) throw new Error(`the run's plan has no browser job ${job}`);
    // --stage: a group's alone files (ci-plan-constraints.json) or the rest; a job runs each stage in its own pass.
    const stage = argument(rest, '--stage');
    if (stage && !['shared', 'alone'].includes(stage)) throw new Error(`--stage is shared or alone, not ${stage}`);
    const alone = BROWSER_CONSTRAINTS[job.slice(0, job.indexOf(':'))]?.alone || [];
    for (const file of files[argument(rest, '--suite')] || []) {
      if (!stage || alone.includes(file) === (stage === 'alone')) write(`${file}\n`);
    }
    return 0;
  }
  if (command === 'plan') {
    // The classifier's performance selection (profile -> targets), from a file or the workflow's env, and the
    // selected browser suites.
    const selectionFile = argument(rest, '--selection');
    const selection = {
      performance: JSON.parse(selectionFile ? fs.readFileSync(selectionFile, 'utf8') : (env.PLAN_SELECTION_JSON || '{}')),
      browser: String(env.PLAN_BROWSER_SUITES || '').split(',').map((suite) => suite.trim()).filter(Boolean),
      functional: argument(rest, '--functional-cases') ? JSON.parse(fs.readFileSync(argument(rest, '--functional-cases'), 'utf8')) : [],
    };
    const { store, source, reason } = ciTimes.readStore(argument(rest, '--store'));
    let plan = null;
    const inherit = argument(rest, '--inherit');
    if (inherit && fs.existsSync(inherit)) {
      const taken = inheritPlan(JSON.parse(fs.readFileSync(inherit, 'utf8')), { selection });
      if (taken.ok) plan = taken.plan;
      else process.stdout.write(`[ci-plan] not taking over ${inherit}: ${taken.reason}; planning anew\n`);
    }
    plan ||= planRun({
      selection,
      store,
      storeSource: { source, reason },
      run: { runId: env.GITHUB_RUN_ID, headSha: env.GITHUB_SHA },
    });
    const out = argument(rest, '--out');
    fs.mkdirSync(path.dirname(out), { recursive: true });
    const text = `${JSON.stringify(plan, null, 2)}\n`;
    fs.writeFileSync(out, text, 'utf8');
    const output = argument(rest, '--github-output');
    if (output) {
      const outputs = { ...matrixOutputs(plan), plan_sha256: crypto.createHash('sha256').update(text, 'utf8').digest('hex') };
      fs.appendFileSync(output, Object.entries(outputs).map(([key, value]) => `${key}=${value}`).join('\n') + '\n', 'utf8');
    }
    const summary = argument(rest, '--summary');
    if (summary) fs.appendFileSync(summary, formatSummary(plan), 'utf8');
    return 0;
  }
  if (command === 'wave-lists') {
    // --plan may be missing (no plan this run). The run's units of the definitions a run input holds: --performance-run
    // (performance_shards_run_json), --functional-jobs-run (functional_jobs_run_json), --mobile-shards (mobile_shards_json).
    const planFile = argument(rest, '--plan');
    const plan = planFile && fs.existsSync(planFile) ? JSON.parse(fs.readFileSync(planFile, 'utf8')) : null;
    const copies = argument(rest, '--copies') || '';
    const runUnits = {
      performanceRunShards: JSON.parse(argument(rest, '--performance-run') || '[]'),
      functionalJobs: JSON.parse(argument(rest, '--functional-jobs-run') || '[]'),
      mobileShards: JSON.parse(argument(rest, '--mobile-shards') || '[]'),
    };
    const outputs = waveListOutputs(plan, { runUnits, copies });
    if (copies === 'off') process.stdout.write('::notice::CI_WAVE_COPIES=off: every split job runs all its units in its original\'s wave\n');
    fs.appendFileSync(argument(rest, '--github-output'), Object.entries(outputs).map(([key, value]) => `${key}=${value}\n`).join(''), 'utf8');
    return 0;
  }
  if (command === 'local') {
    const all = (name) => rest.flatMap((value, index) => (rest[index - 1] === name ? [value] : []));
    const out = argument(rest, '--out');
    const given = argument(rest, '--plan');
    const cases = all('--case');
    const seen = new Set();
    for (const title of cases) {
      if (seen.has(title)) throw new Error(`Duplicate functional case: ${title}`);
      seen.add(title);
    }
    let lanes;
    let count;
    if (given) {
      if (all('--suite').length || all('--area').length) {
        throw new Error('a given plan already holds its selection: name a --lane or --case of it, not a --suite or --area');
      }
      const planned = readPlanLanes(given, crypto.createHash('sha256').update(fs.readFileSync(given)).digest('hex'));
      const lane = argument(rest, '--lane');
      lanes = lane ? planned.filter((entry) => entry.name === lane) : planned;
      if (lane && !lanes.length) throw new Error(`the plan ${given} has no lane ${lane}; its lanes are ${planned.map((entry) => entry.name).join(', ')}`);
      const titles = lanes.flatMap((entry) => entry.invocations.flatMap((invocation) => invocation.cases.map((ownedCase) => ownedCase.case)));
      const foreign = cases.find((title) => !titles.includes(title));
      if (foreign) throw new Error(`Functional case must match one exact approved title of the plan's lanes: ${foreign}`);
      count = cases.length || titles.length;
      fs.mkdirSync(path.dirname(out), { recursive: true });
      if (path.resolve(given) !== path.resolve(out)) fs.copyFileSync(given, out);
    } else {
      if (argument(rest, '--lane')) throw new Error('--lane names a lane of a given plan: add --plan <file>');
      const registry = readRegistry();
      const titles = new Set(registry.cases.map((ownedCase) => ownedCase.case));
      const unknown = cases.find((title) => !titles.has(title));
      if (unknown) throw new Error(`Functional case must match one exact approved title: ${unknown}`);
      const { FUNCTIONAL_SUITES, functionalCaseAreas } = require('./validate-functional-shards.cjs');
      const suites = all('--suite');
      const areas = all('--area');
      const unknownSuite = suites.find((suite) => !Object.hasOwn(FUNCTIONAL_SUITES, suite));
      if (unknownSuite) throw new Error(`Unknown functional suite: ${unknownSuite}`);
      const narrowed = cases.length || suites.length || areas.length;
      const chosen = registry.cases.filter((ownedCase) => !narrowed || cases.includes(ownedCase.case)
        || suites.includes(ownedCase.suite) || functionalCaseAreas(ownedCase).some((area) => areas.includes(area)));
      if (!chosen.length) throw new Error('Focused functional selection did not match any owned case.');
      const plan = fallbackPlan(chosen);
      fs.mkdirSync(path.dirname(out), { recursive: true });
      fs.writeFileSync(out, `${JSON.stringify(plan, null, 2)}\n`, 'utf8');
      lanes = plan.jobs.filter((job) => job.suite === 'functional').flatMap((job) => job.lanes);
      count = chosen.length;
    }
    write(`${JSON.stringify({
      plan: out,
      sha256: crypto.createHash('sha256').update(fs.readFileSync(out)).digest('hex'),
      lanes: lanes.map((lane) => lane.name),
      cases: count,
      partial: Boolean(given && cases.length),
    })}\n`);
    return 0;
  }
  if (command === 'local-verify') {
    const all = (name) => rest.flatMap((value, index) => (rest[index - 1] === name ? [value] : []));
    const plan = JSON.parse(fs.readFileSync(argument(rest, '--plan'), 'utf8'));
    const { readShardBlobs } = require('./playwright-blob-timings.cjs');
    const lanes = all('--lane');
    const blobs = Object.fromEntries(lanes.map((lane) => {
      const dir = path.join(argument(rest, '--blobs'), lane);
      return [lane, fs.existsSync(dir) ? readShardBlobs(dir) : []];
    }));
    const errors = require('./functional-times-report.cjs').verifyLanes(plan, blobs, { lanes, cases: all('--case') });
    for (const error of errors) process.stderr.write(`[ci-plan] ${error}\n`);
    if (!errors.length) write(`[ci-plan] every planned case of ${lanes.join(', ')} ran exactly once\n`);
    return errors.length ? 1 : 0;
  }
  if (command === 'check') {
    const planFile = argument(rest, '--plan');
    const job = argument(rest, '--job');
    readPlanLanes(planFile, argument(rest, '--sha256'));
    const planned = JSON.parse(fs.readFileSync(planFile, 'utf8')).jobs.find((entry) => entry.suite === 'functional' && entry.name === job);
    if (!planned) throw new Error(`the run's plan has no functional job ${job}`);
    const lanes = planned.lanes.map((lane) => lane.name);
    const given = JSON.parse(env.LANES_JSON || '[]');
    if (JSON.stringify(lanes) !== JSON.stringify(given)) {
      throw new Error(`the run's plan gives ${job} the lanes ${lanes.join(', ')}, not ${given.join(', ')}`);
    }
    write(`[ci-plan] ${job} runs ${lanes.join(' and ')} of the run's plan\n`);
    return 0;
  }
  if (command === 'reused') {
    // The plan's job ids main reused, for ci-times.cjs merge --reused-jobs, and the run they come from. claimed_run
    // is the run main reused anything of, a job outside the plan included: its job list gives those jobs' minutes.
    const reuse = JSON.parse(argument(rest, '--reuse') || 'null');
    const ids = reusedJobIds(JSON.parse(fs.readFileSync(argument(rest, '--plan'), 'utf8')), reuse);
    fs.appendFileSync(argument(rest, '--github-output'),
      `run_id=${ids.length ? reuse.runId : ''}\njobs=${JSON.stringify(ids)}\nclaimed_run=${reuse?.runId ?? ''}\n`, 'utf8');
    return 0;
  }
  if (command === 'verify') {
    const plan = JSON.parse(fs.readFileSync(argument(rest, '--plan'), 'utf8'));
    const reused = reusedJobIds(plan, JSON.parse(argument(rest, '--reuse') || 'null'));
    const reports = latestAttempts(ciTimes.readReports(argument(rest, '--reports')));
    const errors = verifyRan(plan, reports, { jobs: plan.jobs.map((job) => job.id).filter((id) => !reused.includes(id)) });
    // --functional-mode: the run's pipeline mode when it ran functional cases (FOCUSED_RUN_CASES_JSON: their titles).
    const mode = argument(rest, '--functional-mode');
    if (mode) {
      errors.push(...functionalCoverageErrors({
        plan, reports, mode, registry: readRegistry(), selectedTitles: JSON.parse(env.FOCUSED_RUN_CASES_JSON || '[]'), reusedJobs: reused,
      }));
    }
    for (const error of errors) process.stderr.write(`[ci-plan] ${error}\n`);
    return errors.length ? 1 : 0;
  }
  throw new Error('Usage: plan-ci.cjs <plan|files|check|reused|verify> ...');
}

module.exports = {
  SCHEMA_VERSION,
  fallbackPlan,
  formatSummary,
  inheritPlan,
  jobUnits,
  latestAttempts,
  main,
  matrixOutputs,
  planRun,
  reusedJobIds,
  waveListOutputs,
  functionalCoverageErrors,
  verifyRan,
};

// Last, after the exports: a module main requires back (verifyLanes calls verifyRan) must find them.
if (require.main === module) process.exitCode = main();
