'use strict';

// The CI planner's whole-run model (tests/ci/ci-run-model.json): how long a run of a plan takes on the account's slots,
// so the planner can choose the functional target and the waves from it rather than from a number set by hand.
//
// A run is drawn `draws` times with one seeded generator, so the same plan always gives the same answer:
//   - a planned job takes its predicted seconds on the reference machine, times the run's level (the fallback's times
//     were measured on a mix of machines), times the factor of a machine drawn from the measured shares, times a drawn
//     residual (what the plan and the machine do not explain);
//   - a job outside the plan (Python, Android, the JavaScript jobs, the checks) takes one of its measured times;
//   - the jobs start in waves by length: wave one holds the longest planned jobs on every slot but the reserved ones,
//     where the wave start jobs run; wave k is created when start k ends; within a wave GitHub starts jobs in no set
//     order, so each draw shuffles it.
const fs = require('node:fs');
const path = require('node:path');

const ciTimes = require('./ci-times.cjs');

const MODEL_PATH = path.join(__dirname, '..', '..', 'tests', 'ci', 'ci-run-model.json');
const MODEL = JSON.parse(fs.readFileSync(MODEL_PATH, 'utf8'));
const WAVES = 3;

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

// Every job of a run: the plan's (predicted minutes on the reference machine) and the measured ones outside it.
function runJobs(plan, model = MODEL) {
  const level = plan.times?.source === 'fallback' ? model.fallbackLevel : 1;
  const planned = plan.jobs.map((job) => ({
    id: job.id, suite: job.suite, planned: true,
    minutes: level * (job.predicted.usual ?? job.predicted.prepared) / 60,
  }));
  const unplanned = Object.entries(model.unplannedJobs).map(([id, samples]) => ({
    id, suite: 'unplanned', planned: false, samples, minutes: ciTimes.median(samples),
  }));
  return [...planned, ...unplanned];
}

// The waves by length: wave one the longest jobs on every unreserved slot, wave two the next `second`, wave three the rest.
function wavesOf(jobs, second, model = MODEL) {
  const ranked = [...jobs].sort((left, right) => right.minutes - left.minutes || left.id.localeCompare(right.id));
  const first = model.slots - model.reservedSlots;
  return [ranked.slice(0, first), ranked.slice(first, first + second), ranked.slice(first + second)];
}

// factorById: a planned job's machine factor when it is known (a finished run's own machines), else drawn.
function simulate(waves, random, model = MODEL, factorById = {}) {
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
  const unreserved = model.slots - model.reservedSlots;
  const free = [...Array(unreserved).fill(prelude), ...Array(model.reservedSlots).fill(created[created.length - 1])];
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

function summarize(waves, { draws = MODEL.draws, seed = MODEL.seed, model = MODEL, factorById = {} } = {}) {
  const random = generator(seed);
  const runs = Array.from({ length: draws }, () => simulate(waves, random, model, factorById));
  const minutes = runs.map((run) => run.minutes).sort((left, right) => left - right);
  const testsEnd = runs.map((run) => run.testsEnd).sort((left, right) => left - right);
  const slowest = runs.map((run) => run.slowestFunctional).sort((left, right) => left - right);
  return {
    medianMinutes: percentile(minutes, 0.5), p90Minutes: percentile(minutes, 0.9),
    testsEndMedianMinutes: percentile(testsEnd, 0.5), testsEndP90Minutes: percentile(testsEnd, 0.9),
    slowestFunctionalP90Minutes: percentile(slowest, 0.9),
  };
}

// The plan's waves and what the model predicts for it: wave two's size, searched in steps of two, is the one with the
// shortest p90 on a quarter of the draws; the prediction is then made on all of them.
function predictRun(plan, model = MODEL) {
  const jobs = runJobs(plan, model);
  const rest = Math.max(0, jobs.length - (model.slots - model.reservedSlots));
  let best = null;
  for (let second = 0; second <= rest; second += 2) {
    const waves = wavesOf(jobs, second, model);
    const predicted = summarize(waves, { draws: Math.ceil(model.draws / 4), model });
    if (!best || predicted.p90Minutes < best.predicted.p90Minutes) best = { second, waves, predicted };
  }
  const predicted = summarize(best.waves, { model });
  return {
    ...predicted,
    jobs: jobs.length,
    waves: best.waves.map((wave) => wave.map((job) => job.id)),
  };
}

const round = (value) => Math.round(value * 100) / 100;

// The functional target the rule takes: of the targets whose slowest functional job stays within the model's limit at
// p90, the one with the shortest whole-run p90; when none does, the one with the shortest slowest-job p90, and a warning.
function chooseFunctionalTarget(planAt, model = MODEL) {
  const { fromSeconds, toSeconds, stepSeconds } = model.functionalTargets;
  const candidates = [];
  for (let target = fromSeconds; target <= toSeconds; target += stepSeconds) {
    const predicted = predictRun(planAt(target), model);
    candidates.push({
      targetSeconds: target, jobs: predicted.jobs, medianMinutes: round(predicted.medianMinutes),
      p90Minutes: round(predicted.p90Minutes), slowestFunctionalP90Minutes: round(predicted.slowestFunctionalP90Minutes),
    });
  }
  const limit = model.slowestFunctionalP90Seconds / 60;
  const within = candidates.filter((candidate) => candidate.slowestFunctionalP90Minutes <= limit);
  const chosen = within.length
    ? within.reduce((best, candidate) => (candidate.p90Minutes < best.p90Minutes ? candidate : best))
    : candidates.reduce((best, candidate) => (candidate.slowestFunctionalP90Minutes < best.slowestFunctionalP90Minutes ? candidate : best));
  return {
    targetSeconds: chosen.targetSeconds,
    candidates,
    warning: within.length ? null
      : `no functional target keeps the slowest functional job within ${limit} min at p90; planning at ${chosen.targetSeconds / 60} min`,
  };
}

// A finished run against its plan's prediction: the plan's own waves replayed with the machines the run's planned jobs
// reported (time reports' cpu), so a lucky or unlucky draw of machines is not read as the waves' doing.
function replayWithMachines(plan, reports, model = MODEL) {
  const jobs = new Map(runJobs(plan, model).map((job) => [job.id, job]));
  const waves = plan.run.waves.map((wave) => wave.map((id) => jobs.get(id)).filter(Boolean));
  const factorById = Object.fromEntries(reports.filter((report) => typeof report.cpu === 'string')
    .map((report) => [report.job, ciTimes.cpuFactor(report.cpu)]));
  return { ...summarize(waves, { model, factorById }), machinesKnown: Object.keys(factorById).length };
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
  const fixed = (value) => value.toFixed(1);
  lines.push('Minutes from the run\'s first job to the end of its last test job.', '',
    '| | median | p90 |', '|---|---|---|',
    `| predicted before the run (machines drawn) | ${fixed(plan.run.testsEndMedianMinutes)} | ${fixed(plan.run.testsEndP90Minutes)} |`,
    `| the plan's waves with this run's machines (${replay.machinesKnown} planned jobs' machines known) | `
      + `${fixed(replay.testsEndMedianMinutes)} | ${fixed(replay.testsEndP90Minutes)} |`,
    `| this run | ${fixed(real)} | |`);
  return `${lines.join('\n')}\n`;
}

module.exports = { MODEL, formatRunAgainstModel, MODEL_PATH, WAVES, chooseFunctionalTarget, generator, predictRun, replayWithMachines, runJobs, summarize, wavesOf };
