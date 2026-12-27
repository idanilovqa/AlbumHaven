'use strict';

// A functional job's time report for the CI time store (scripts/ci/ci-times.cjs) and the gate's exactly-once
// check (plan-ci.cjs verify): each planned case its lanes ran, from the lanes' blob reports, with its time and
// whether it passed, and the setups in the planner's own terms (plan-functional-suite.cjs): an invocation's setup
// is a later invocation's wall less its tests, and the job's setup is the job's time less its longest lane, a lane
// being its cases plus one invocation setup per invocation. A failed case's once-only rerun (validate-functional-shards
// runFunctionalShard) is the same case: it is reported once, with its first attempt's time, passed only if both passed.
// The report also carries the job's memory (run-functional-job.ps1: the peak commit and the lowest available memory
// while its lanes ran), and the job's summary gets one row: predicted, actual, setup and memory.
//   node scripts/ci/functional-times-report.cjs --plan <file> --job <name> --started-at <iso> --out <file>
//                                               [--memory <file>] [--summary <file>]
//     (each lane's blobs are in $RUNNER_TEMP/functional-lane-<lane>/functional-blobs, as run-functional-lane.ps1 keeps them)
const fs = require('node:fs');
const path = require('node:path');

const ciTimes = require('./ci-times.cjs');
const { cpuModel } = require('./cpu-sample.cjs');
const { readShardBlobs } = require('./playwright-blob-timings.cjs');

function median(values) {
  const sorted = [...values].sort((left, right) => left - right);
  if (!sorted.length) return null;
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

// A blob names a test by its file's base name and title, within its invocation's config and project.
function resultKey(config, project, file, title) {
  return [config, project, path.posix.basename(String(file).replaceAll('\\', '/')), title].join('\u0000');
}

function finishFunctionalReport({ plan, job, seconds, run, attempt, lanes, memory = null, cpu = null }) {
  const planned = plan.jobs.find((entry) => entry.suite === 'functional' && entry.name === job);
  if (!planned) throw new Error(`the run's plan has no functional job ${job}`);
  // Every case of the plan by its blob name, so a case that ran in another job keeps its unit and the check names
  // where it ran.
  const owned = new Map(plan.jobs.filter((entry) => entry.suite === 'functional').flatMap((entry) => entry.lanes)
    .flatMap((lane) => lane.invocations.flatMap((invocation) => invocation.cases.map((ownedCase) => [
      resultKey(invocation.config, invocation.project, ownedCase.test, ownedCase.case),
      `functional:${invocation.config}|${invocation.project}|${String(ownedCase.test).replaceAll('\\', '/')}|${ownedCase.case}`,
    ]))));
  const units = new Map();
  const invocationSetups = [];
  const laneCases = [];
  for (const lane of planned.lanes) {
    const invocations = lanes[lane.name] || [];
    let tests = 0;
    for (const [index, invocation] of invocations.entries()) {
      const own = invocation.tests.reduce((sum, entry) => sum + entry.seconds, 0);
      tests += own;
      if (index > 0) invocationSetups.push(invocation.wallSeconds - own);
      for (const entry of invocation.tests) {
        const key = resultKey(invocation.config, invocation.project, entry.file, entry.title);
        const name = owned.get(key) || `functional:${invocation.config}|${invocation.project}|${entry.file}|${entry.title}`;
        const passed = entry.status === 'passed' || entry.status === 'skipped';
        const first = units.get(name);
        if (first) first.passed &&= passed;
        else units.set(name, { unit: name, seconds: Math.round(entry.seconds * 10) / 10, passed });
      }
    }
    laneCases.push({ tests, invocations: invocations.length });
  }
  const invocationSetup = median(invocationSetups);
  // Two lanes side by side slow each other's setups, so a job of one lane keeps its own samples (ciTimes.setupSeconds).
  const setupKey = (kind) => ciTimes.functionalSetupKey(kind, planned.lanes.length === 1);
  const longest = Math.max(0, ...laneCases.map((lane) => lane.tests + lane.invocations * (invocationSetup ?? 0)));
  return {
    run: String(run ?? ''), attempt: String(attempt ?? ''), job: `functional:${job}`, imageCase: 'usual', seconds: Math.round(seconds), units: [...units.values()],
    setups: {
      ...(invocationSetup === null ? {} : { [setupKey('invocation')]: Math.round(invocationSetup * 10) / 10 }),
      [setupKey('job')]: Math.max(0, Math.round(seconds - longest)),
    },
    ...(memory ? { memory } : {}),
    ...(cpu ? { cpu } : {}),
  };
}

const SUMMARY_HEADER = '| Job | Lanes | Predicted | Actual | Setup | Peak committed | Lowest available |\n| --- | --- | --- | --- | --- | --- | --- |\n';

function formatSummaryRow(plan, report) {
  const job = report.job.slice('functional:'.length);
  const planned = plan.jobs.find((entry) => entry.suite === 'functional' && entry.name === job);
  const minutes = (seconds) => `${(seconds / 60).toFixed(1)} min`;
  const megabytes = (value) => (Number.isFinite(value) ? `${Math.round(value)} MB` : 'not sampled');
  return `| ${job} | ${planned.lanes.map((lane) => lane.name).join(', ')} | ${minutes(planned.predicted.usual)} | ${minutes(report.seconds)} `
    + `| ${minutes(report.setups[ciTimes.functionalSetupKey('job', planned.lanes.length === 1)])} | ${megabytes(report.memory?.peakCommittedMb)} | ${megabytes(report.memory?.minAvailableMb)} |\n`;
}

// A local run's proof (plan-ci.cjs local-verify): each planned case of the lanes it ran (or only the named cases of a
// focused run) ran exactly once, in its own lane, and nothing else ran. The same check as the gate's (verifyRan).
function verifyLanes(plan, laneBlobs, { lanes, cases = [] }) {
  const named = new Set(cases);
  const planned = plan.jobs.filter((job) => job.suite === 'functional').flatMap((job) => job.lanes);
  const jobs = lanes.map((name) => {
    const lane = planned.find((entry) => entry.name === name);
    const units = lane.invocations.flatMap((invocation) => invocation.cases
      .filter((ownedCase) => !named.size || named.has(ownedCase.case))
      .map((ownedCase) => `functional:${invocation.config}|${invocation.project}|${String(ownedCase.test).replaceAll('\\', '/')}|${ownedCase.case}`));
    return { id: name, units };
  });
  // Each lane as a job of its own, so each lane's report is its own.
  const byLane = { jobs: planned.map((lane) => ({ suite: 'functional', name: lane.name, lanes: [lane] })) };
  const reports = jobs.map(({ id }) => ({
    job: id,
    units: finishFunctionalReport({ plan: byLane, job: id, seconds: 0, lanes: { [id]: laneBlobs[id] || [] } }).units,
  }));
  return require('./plan-ci.cjs').verifyRan({ jobs }, reports);
}

function argument(args, name) {
  const at = args.indexOf(name);
  return at >= 0 ? args[at + 1] : undefined;
}

function main(args = process.argv.slice(2), { env = process.env, now = Date.now() } = {}) {
  const plan = JSON.parse(fs.readFileSync(argument(args, '--plan'), 'utf8'));
  const job = argument(args, '--job');
  const started = Date.parse(argument(args, '--started-at'));
  if (!Number.isFinite(started)) throw new Error('--started-at needs the job\'s start time');
  const planned = plan.jobs.find((entry) => entry.suite === 'functional' && entry.name === job);
  const lanes = Object.fromEntries((planned?.lanes || []).map((lane) => {
    const directory = path.join(env.RUNNER_TEMP, `functional-lane-${lane.name}`, 'functional-blobs');
    return [lane.name, fs.existsSync(directory) ? readShardBlobs(directory) : []];
  }));
  const memoryFile = argument(args, '--memory');
  const memory = memoryFile && fs.existsSync(memoryFile) ? JSON.parse(fs.readFileSync(memoryFile, 'utf8').replace(/^\uFEFF/, '')) : null;
  const report = finishFunctionalReport({
    plan, job, seconds: (now - started) / 1000, run: env.GITHUB_RUN_ID, attempt: env.GITHUB_RUN_ATTEMPT, lanes, memory,
    cpu: cpuModel(),
  });
  const out = argument(args, '--out');
  fs.mkdirSync(path.dirname(out), { recursive: true });
  fs.writeFileSync(out, `${JSON.stringify(report)}\n`, 'utf8');
  const summary = argument(args, '--summary');
  if (summary) fs.appendFileSync(summary, `${SUMMARY_HEADER}${formatSummaryRow(plan, report)}`, 'utf8');
  return 0;
}

module.exports = { finishFunctionalReport, formatSummaryRow, main, verifyLanes };

if (require.main === module) process.exitCode = main();
