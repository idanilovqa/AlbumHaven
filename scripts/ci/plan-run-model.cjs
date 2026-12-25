'use strict';

// The CI planner's whole-run model (tests/ci/ci-run-model.json): how long a run of a plan takes on the account's slots,
// so the planner can choose the functional target and the waves from it rather than from a number set by hand.
//
// A run is drawn `draws` times with one seeded generator, so the same plan always gives the same answer:
//   - a planned job takes its predicted seconds on the reference machine, times the run's level (the fallback's times
//     were measured on a mix of machines), times the factor of a machine drawn from the measured shares, times a drawn
//     residual (what the plan and the machine do not explain);
//   - a job outside the plan (Python, Android, the JavaScript jobs, the checks) takes one of its measured times;
//   - the jobs start in the waves of tests/ci/ci-waves.json: each definition in its own wave, a split definition's
//     units, longest first, in wave one while it has a free slot (every slot but the reserved ones, where the start
//     jobs run), the rest in its copy's wave; wave k is created when start k ends; within a wave GitHub starts jobs
//     in no set order, so each draw shuffles it.
const fs = require('node:fs');
const path = require('node:path');

const ciTimes = require('./ci-times.cjs');
const ciWaves = require('./ci-waves.cjs');

const MODEL_PATH = path.join(__dirname, '..', '..', 'tests', 'ci', 'ci-run-model.json');
const MODEL = JSON.parse(fs.readFileSync(MODEL_PATH, 'utf8'));
const WAVES = 3;
// The account runs accountSlots jobs at once across all runs; the model gives a run `slots` of them, `reservedSlots` of
// those to the start jobs.
const { accountSlots: ACCOUNT_SLOTS, slots: SLOTS, reservedSlots: RESERVED } = ciWaves.WAVES;
const FIRST_WAVE = SLOTS - RESERVED;

function generator(seed) {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6D2B79F5) >>> 0;
    let value = Math.imul(state ^ (state >>> 15), 1 | state);
    value ^= value + Math.imul(value ^ (value >>> 7), 61 | value);
    return ((value ^ (value >>> 14)) >>> 0) / 4294967296;
  };
}

const pick = (random, values) => values[Math.floor(random() * values.length)];

function percentile(sorted, share) {
  return sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * share))];
}

// A planned job's workflow definition and the unit its matrix list names.
function plannedDefinition(job) {
  if (job.suite === 'functional') return { definition: 'e2e_functional', unit: job.name };
  if (job.suite === 'performance') return { definition: 'e2e_performance_ci', unit: job.shard };
  if (job.group === 'components') return { definition: 'test_components', unit: job.shard };
  if (job.group === 'mobile') return { definition: 'e2e_mobile', unit: job.shard };
  if (job.group === 'phase7') return { definition: job.shard === 'boundary' ? 'e2e_phase7_boundary' : 'e2e_phase7', unit: job.shard };
  throw new Error(`the run model has no workflow definition for ${job.id}`);
}

// Every job of a run: the plan's (predicted minutes on the reference machine) and the measured ones outside it.
// A job outside the plan counts by its slowest sample: the waves place it by that, since a long job started late ends
// the run late. A draw still takes one of its samples. Its samples are the CI Times store's measured job minutes
// (plan.times.jobMinutes, ci-times.cjs mergeJobMinutes) when the store has any, else the model's checked-in ones.
function runJobs(plan, model = MODEL) {
  const level = plan.times?.source === 'fallback' ? model.fallbackLevel : 1;
  const planned = plan.jobs.map((job) => ({
    id: job.id, suite: job.suite, planned: true, ...plannedDefinition(job),
    minutes: level * (job.predicted.usual ?? job.predicted.prepared) / 60,
  }));
  const unplanned = Object.entries(model.unplannedJobs).map(([id, { definition, unit = null, minutes }]) => {
    const samples = plan.times?.jobMinutes?.[id]?.length ? plan.times.jobMinutes[id] : minutes;
    return { id, suite: 'unplanned', planned: false, definition, unit, samples, minutes: Math.max(...samples) };
  });
  return [...planned, ...unplanned];
}

// The jobs in their waves (see the header).
function wavesOf(jobs) {
  const waves = [[], [], []];
  const split = jobs.filter((job) => ciWaves.WAVES.split[job.definition]);
  for (const job of jobs.filter((entry) => !ciWaves.WAVES.split[entry.definition])) {
    const wave = ciWaves.WAVES.fixed[job.definition];
    if (!wave) throw new Error(`tests/ci/ci-waves.json gives ${job.definition} no wave`);
    waves[wave - 1].push(job);
  }
  for (const job of [...split].sort((left, right) => right.minutes - left.minutes || left.id.localeCompare(right.id))) {
    // An original starts in wave one (ci-waves.cjs checks it).
    const { copy, copyWave } = ciWaves.WAVES.split[job.definition];
    const first = waves[0].length < FIRST_WAVE;
    waves[first ? 0 : copyWave - 1].push({ ...job, runsIn: first ? job.definition : copy });
  }
  return waves;
}

// Each split definition's matrix list, original and copy: the units the waves put in it, in the definition's own order.
function splitLists(waves) {
  const lists = {};
  for (const [original, { copy }] of Object.entries(ciWaves.WAVES.split)) {
    const order = ciWaves.unitsOf(original)?.map(ciWaves.unitName);
    for (const definition of [original, copy]) {
      const own = waves.flat().filter((job) => job.runsIn === definition).map((job) => job.unit);
      lists[definition] = order ? order.filter((unit) => own.includes(unit)) : own;
    }
  }
  return lists;
}

// factorById: a planned job's machine factor when it is known (a finished run's own machines), else drawn. slots: the
// slots the run has, the reserved ones included.
function simulate(waves, random, model = MODEL, factorById = {}, slots = SLOTS) {
  const machines = model.machines.flatMap(({ model: name, jobs }) => Array(jobs).fill(ciTimes.cpuFactor(name)));
  const prelude = pick(random, model.preludeMinutes);
  const tail = pick(random, model.tailMinutes);
  // An empty wave keeps its place: its start job still runs, so the next wave is created as late as in the workflow.
  const batches = waves.map((wave) => {
    const drawn = wave.map((job) => ({
      functional: job.suite === 'functional',
      minutes: job.planned
        ? job.minutes * (factorById[job.id] ?? pick(random, machines)) * pick(random, model.residuals)
        : pick(random, job.samples),
    }));
    for (let index = drawn.length - 1; index > 0; index -= 1) {
      const other = Math.floor(random() * (index + 1));
      [drawn[index], drawn[other]] = [drawn[other], drawn[index]];
    }
    return drawn;
  });
  const created = batches.map((_, index) => prelude + model.waveStartMinutes * index);
  const free = [...Array(slots - RESERVED).fill(prelude), ...Array(RESERVED).fill(created[created.length - 1])];
  let end = 0;
  let slowestFunctional = 0;
  batches.forEach((batch, index) => {
    for (const job of batch) {
      let slot = 0;
      for (let other = 1; other < free.length; other += 1) if (free[other] < free[slot]) slot = other;
      const start = Math.max(free[slot], created[index]);
      free[slot] = start + job.minutes;
      end = Math.max(end, free[slot]);
      if (job.functional) slowestFunctional = Math.max(slowestFunctional, job.minutes);
    }
  });
  return { minutes: end + tail, testsEnd: end, slowestFunctional };
}

function summarize(waves, { draws = MODEL.draws, seed = MODEL.seed, model = MODEL, factorById = {}, slots = SLOTS } = {}) {
  const random = generator(seed);
  const runs = Array.from({ length: draws }, () => simulate(waves, random, model, factorById, slots));
  const minutes = runs.map((run) => run.minutes).sort((left, right) => left - right);
  const testsEnd = runs.map((run) => run.testsEnd).sort((left, right) => left - right);
  const slowest = runs.map((run) => run.slowestFunctional).sort((left, right) => left - right);
  return {
    medianMinutes: percentile(minutes, 0.5), p90Minutes: percentile(minutes, 0.9),
    testsEndMedianMinutes: percentile(testsEnd, 0.5), testsEndP90Minutes: percentile(testsEnd, 0.9),
    slowestFunctionalP90Minutes: percentile(slowest, 0.9),
  };
}

// The plan's waves and what the model predicts for it.
function predictRun(plan, model = MODEL) {
  const jobs = runJobs(plan, model);
  const waves = wavesOf(jobs);
  const fromStore = Object.keys(model.unplannedJobs).filter((id) => plan.times?.jobMinutes?.[id]?.length).length;
  return {
    ...summarize(waves, { model }),
    jobs: jobs.length,
    waves: waves.map((wave) => wave.map((job) => job.id)),
    lists: splitLists(waves),
    // How many unplanned jobs each source placed.
    unplannedPlacedBy: { store: fromStore, fallback: Object.keys(model.unplannedJobs).length - fromStore },
  };
}

const round = (value) => Math.round(value * 100) / 100;

// The functional target the rule takes: of the targets whose slowest functional job stays within the model's limit at
// p90, the one with the shortest whole-run p90; when none does, the one with the shortest slowest-job p90, and a warning.
// planAt gives null for a target the functional suite cannot be planned at: it stays a candidate, never chosen.
function chooseFunctionalTarget(planAt, model = MODEL) {
  const { fromSeconds, toSeconds, stepSeconds } = model.functionalTargets;
  const candidates = [];
  const planned = [];
  for (let target = fromSeconds; target <= toSeconds; target += stepSeconds) {
    const plan = planAt(target);
    if (!plan) {
      candidates.push({ targetSeconds: target, unplannable: true });
      continue;
    }
    const predicted = predictRun(plan, model);
    planned.push({
      targetSeconds: target, jobs: predicted.jobs, medianMinutes: round(predicted.medianMinutes),
      p90Minutes: round(predicted.p90Minutes), slowestFunctionalP90Minutes: round(predicted.slowestFunctionalP90Minutes),
    });
    candidates.push(planned[planned.length - 1]);
  }
  if (!planned.length) throw new Error(`functional cannot be planned at any target from ${fromSeconds / 60} to ${toSeconds / 60} min`);
  const limit = model.slowestFunctionalP90Seconds / 60;
  const within = planned.filter((candidate) => candidate.slowestFunctionalP90Minutes <= limit);
  const chosen = within.length
    ? within.reduce((best, candidate) => (candidate.p90Minutes < best.p90Minutes ? candidate : best))
    : planned.reduce((best, candidate) => (candidate.slowestFunctionalP90Minutes < best.slowestFunctionalP90Minutes ? candidate : best));
  return {
    targetSeconds: chosen.targetSeconds,
    candidates,
    warning: within.length ? null
      : `no functional target keeps the slowest functional job within ${limit} min at p90; planning at ${chosen.targetSeconds / 60} min`,
  };
}

// A finished run against its plan's prediction: the plan's own waves replayed with the machines the run's planned jobs
// reported (time reports' cpu), so a lucky or unlucky draw of machines is not read as the waves' doing.
function replayWithMachines(plan, reports, { model = MODEL, slots = SLOTS } = {}) {
  const jobs = new Map(runJobs(plan, model).map((job) => [job.id, job]));
  const waves = plan.run.waves.map((wave) => wave.map((id) => jobs.get(id)).filter(Boolean));
  const factorById = Object.fromEntries(reports.filter((report) => typeof report.cpu === 'string')
    .map((report) => [report.job, ciTimes.cpuFactor(report.cpu)]));
  return { ...summarize(waves, { model, factorById, slots }), machinesKnown: Object.keys(factorById).length };
}

// The slots a finished run held while one of its jobs waited for one: the time-weighted median of its running jobs
// over the minutes when at least one of its jobs was created and not yet started. The account was full then, so the
// rest of its slots were taken by other runs. held is null when no job waited.
function heldSlots(jobLines) {
  const time = (value) => Date.parse(value);
  const ran = jobLines.filter((job) => job && job.conclusion !== 'skipped' && job.started_at && job.completed_at);
  const moments = [...new Set(ran.flatMap((job) => [job.created_at, job.started_at, job.completed_at].map(time)))].sort((a, b) => a - b);
  const spans = [];
  for (let index = 0; index + 1 < moments.length; index += 1) {
    const [from, to] = [moments[index], moments[index + 1]];
    const waiting = ran.some((job) => time(job.created_at) <= from && time(job.started_at) >= to);
    if (!waiting) continue;
    const running = ran.filter((job) => time(job.started_at) <= from && time(job.completed_at) >= to).length;
    spans.push({ running, minutes: (to - from) / 60000 });
  }
  const waitedMinutes = spans.reduce((sum, span) => sum + span.minutes, 0);
  if (!waitedMinutes) return { held: null, waitedMinutes: 0 };
  let seen = 0;
  const sorted = [...spans].sort((left, right) => left.running - right.running);
  const median = sorted.find((span) => (seen += span.minutes) >= waitedMinutes / 2);
  return { held: median.running, waitedMinutes: Math.round(waitedMinutes * 10) / 10 };
}

// The jobs that are not tests: they come before the tests, after them, or beside them (reviews), and the real end of the
// tests is the end of the last job that is none of them.
const NOT_TESTS = /^(PR Review Scope|Review Prerequisites|Start Wave (Two|Three)|CI Times|Cloud Verification Gate|Focused E2E Verification|PR Agent Review|Codex)/;

// The summary section: this run's real end of the tests (jobs as `gh api .../jobs --jq '.jobs[]'` lists them, one JSON
// object a line) against what the plan predicted before the run, and against the plan's waves replayed with the run's own machines.
function formatRunAgainstModel(plan, jobLines, reports) {
  if (!plan.run) return '';
  const jobs = jobLines.filter(Boolean);
  const time = (value) => Date.parse(value);
  const start = Math.min(...jobs.map((job) => time(job.created_at)));
  const tests = jobs.filter((job) => !NOT_TESTS.test(job.name) && job.completed_at && job.conclusion !== 'skipped');
  const lines = ['## The run against the model', ''];
  if (!tests.length || !Number.isFinite(start)) return `${lines.join('\n')}No finished test job to measure.\n`;
  const real = (Math.max(...tests.map((job) => time(job.completed_at))) - start) / 60000;
  const replay = replayWithMachines(plan, reports);
  const { held, waitedMinutes } = heldSlots(jobs);
  const slots = held === null ? null : Math.min(SLOTS, Math.max(RESERVED + 1, held));
  const fixed = (value) => value.toFixed(1);
  // The shared account: what other runs took while this one waited, and the waves replayed with the slots it had.
  const shared = held === null ? ['No job of this run waited for a slot.', '']
    : [`While its jobs waited (${fixed(waitedMinutes)} min), this run held ${held} of the account's ${ACCOUNT_SLOTS} slots: `
      + `other runs took ${ACCOUNT_SLOTS - held}, where the model leaves them ${ACCOUNT_SLOTS - SLOTS}.`, ''];
  lines.push('Minutes from the run\'s first job to the end of its last test job.', '',
    '| | median | p90 |', '|---|---|---|',
    `| predicted before the run (machines drawn) | ${fixed(plan.run.testsEndMedianMinutes)} | ${fixed(plan.run.testsEndP90Minutes)} |`,
    `| the plan's waves with this run's machines (${replay.machinesKnown} planned jobs' machines known), ${SLOTS} slots | `
      + `${fixed(replay.testsEndMedianMinutes)} | ${fixed(replay.testsEndP90Minutes)} |`,
    ...(slots === null ? [] : [(() => {
      const own = replayWithMachines(plan, reports, { slots });
      return `| the plan's waves with this run's machines and the ${slots} slots it held | `
        + `${fixed(own.testsEndMedianMinutes)} | ${fixed(own.testsEndP90Minutes)} |`;
    })()]),
    `| this run | ${fixed(real)} | |`);
  return `${[...lines, '', ...shared].join('\n')}`;
}

module.exports = {
  FIRST_WAVE, MODEL, MODEL_PATH, WAVES, chooseFunctionalTarget, heldSlots, formatRunAgainstModel, generator, predictRun, replayWithMachines,
  runJobs, splitLists, summarize, wavesOf,
};
