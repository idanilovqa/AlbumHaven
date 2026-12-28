// The CI planner's time store (P9-CI planner): measured seconds per test unit and per setup, kept in
// the Actions cache under the prefix ci-times-v1-. The cache's own scope is the trust rule: a push run
// on main saves the entry every branch and pull request reads; a pull request's run saves an entry only
// that pull request's later runs read, so neither a fork nor another pull request writes what others plan
// from. tests/ci/ci-times-fallback.json is read only when no entry can be restored, and the plan says so.
//
// The ci_times job merges a run's job reports into the store it restored and saves the result:
//   node scripts/ci/ci-times.cjs merge --store <file> --out <file> --run <id> --reports <dir>
//     [--reused-reports <dir> --reused-run <id> --reused-jobs <json list of shards>] [--plan <file>]
//     [--run-plan <file> --summary <file>]
//     [--run-jobs <file>] [--reused-run-jobs <file> --claimed-run <id>]
// On main, --reused-reports holds the pull request run's reports and --reused-jobs the jobs main reused from
// it; --plan stores main's plan, which the next plans keep to unless a move is worth it.
//
// The jobs outside the plan (tests/ci/ci-run-model.json unplannedJobs: Python, Android, JavaScript, the checks) have
// no report. The store keeps how long each really ran (jobMinutes), from the run's job list (--run-jobs, and on main
// --reused-run-jobs for the jobs it reused from run --claimed-run); plan-run-model.cjs places them in their waves by
// that.
//
// Each unit keeps its last SAMPLES_KEPT passing samples. The planner uses their median, leaving out a
// sample above OUTLIER_FACTOR times the median of all samples, so one slow runner does not move a plan.
//
// One hosted job runs on several CPU models of different speed. Each report names its machine's model, and the
// store keeps every sample as measured with that model (raw) and as seconds on the reference machine (units and
// setups), divided by the model's factor in tests/ci/ci-cpu-factors.json. The reference seconds are derived again
// from raw on every read, so a corrected factor applies to every stored sample. A sample without a model (a report
// from before reports named one, or the fallback) is never mixed with converted ones: a key keeps it only while it
// has no converted sample.
const fs = require('node:fs');
const path = require('node:path');

const SCHEMA_VERSION = 1;
const SAMPLES_KEPT = 5;
// Every suite's job limits (owner rule: about 15 min a job, 17-18 acceptable, the pipeline under 20; the worst case
// set to 16 min on 2026-12-22). A job is planned within targetSeconds in the usual case and worstCaseSeconds when
// its caches miss; a suite that cannot meet that takes its best plan and warns, and a job predicted above
// warnSeconds warns with its cause.
const JOB_LIMITS = Object.freeze({ targetSeconds: 15 * 60, worstCaseSeconds: 16 * 60, warnSeconds: 18 * 60 });
const OUTLIER_FACTOR = 3;
// Reports already merged, by run, job and attempt: a rerun of failed jobs restores this run's own save.
const MERGED_KEPT = 400;
const FALLBACK_PATH = path.join(__dirname, '..', '..', 'tests', 'ci', 'ci-times-fallback.json');
const CPU_FACTORS_PATH = path.join(__dirname, '..', '..', 'tests', 'ci', 'ci-cpu-factors.json');
const RUN_MODEL_PATH = path.join(__dirname, '..', '..', 'tests', 'ci', 'ci-run-model.json');
const CPU_FACTORS = JSON.parse(fs.readFileSync(CPU_FACTORS_PATH, 'utf8'));
const FACTOR_BY_MODEL = new Map(CPU_FACTORS.models.map(({ model, factor }) => [model, factor]));

// A model's factor, and whether the table knows it: an unknown model counts as 1.
function cpuFactor(model) {
  return FACTOR_BY_MODEL.has(model) ? FACTOR_BY_MODEL.get(model) : 1;
}

// The stored samples of one field as [seconds as measured, model or null] pairs: raw when the store has it, else
// its plain samples (a store written before raw existed), which have no model.
function rawSamples(store, field) {
  const raw = store.raw?.[field];
  if (raw) return raw;
  return Object.fromEntries(Object.entries(store[field] || {}).map(([key, samples]) => [key, samples.map((value) => [value, null])]));
}

// One key's samples kept and converted: the last SAMPLES_KEPT, and only the converted ones once it has any.
function keptSamples(pairs) {
  const modelled = pairs.filter(([, model]) => typeof model === 'string');
  return (modelled.length ? modelled : pairs).slice(-SAMPLES_KEPT);
}

function convert(rawField) {
  return Object.fromEntries(Object.entries(rawField).map(([key, pairs]) => [key,
    pairs.map(([seconds, model]) => Math.round((model ? seconds / cpuFactor(model) : seconds) * 10) / 10)]));
}

function median(values) {
  const sorted = [...values].sort((left, right) => left - right);
  if (!sorted.length) return null;
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

// The planning value of a unit's samples: their median without samples above OUTLIER_FACTOR times it.
function plannedSeconds(samples) {
  if (!Array.isArray(samples) || !samples.length) return null;
  const all = median(samples);
  return median(samples.filter((sample) => sample <= OUTLIER_FACTOR * all));
}

function emptyStore() {
  return { schemaVersion: SCHEMA_VERSION, savedBy: null, units: {}, setups: {}, plan: null, merged: [] };
}

function validateStore(store) {
  if (!store || store.schemaVersion !== SCHEMA_VERSION) throw new Error('ci times store has another schema version');
  for (const field of ['units', 'setups']) {
    for (const [key, pairs] of Object.entries(store.raw?.[field] || {})) {
      if (!Array.isArray(pairs) || !pairs.length || pairs.some((pair) => !Array.isArray(pair) || !Number.isFinite(pair[0])
        || pair[0] < 0 || (pair[1] !== null && typeof pair[1] !== 'string'))) {
        throw new Error(`ci times store raw ${field} ${key} needs [seconds, model or null] samples`);
      }
    }
  }
  for (const [name, pairs] of Object.entries(store.jobMinutes || {})) {
    if (!Array.isArray(pairs) || pairs.some((pair) => !Array.isArray(pair) || !Number.isFinite(pair[0]) || pair[0] < 0 || typeof pair[1] !== 'string')) {
      throw new Error(`ci times store jobMinutes ${name} needs [minutes, run] samples`);
    }
  }
  if (store.merged !== undefined && (!Array.isArray(store.merged) || store.merged.some((id) => typeof id !== 'string'))) {
    throw new Error('ci times store needs a list of merged report ids');
  }
  for (const field of ['units', 'setups']) {
    if (!store[field] || typeof store[field] !== 'object' || Array.isArray(store[field])) {
      throw new Error(`ci times store needs an object ${field}`);
    }
    for (const [key, samples] of Object.entries(store[field])) {
      if (!Array.isArray(samples) || !samples.length || samples.some((value) => !Number.isFinite(value) || value < 0)) {
        throw new Error(`ci times store ${field} ${key} needs non-negative samples`);
      }
    }
  }
  return store;
}

// Reads the restored store, or the checked-in fallback when none was restored. Never throws for a
// missing store: a run without one plans from the fallback and says so.
function readStore(storePath, fallbackPath = FALLBACK_PATH) {
  const read = (file) => withReferenceSeconds(validateStore(JSON.parse(fs.readFileSync(file, 'utf8'))));
  if (storePath && fs.existsSync(storePath)) {
    try {
      return { store: read(storePath), source: 'store' };
    } catch (error) {
      return { store: read(fallbackPath), source: 'fallback', reason: `unreadable store: ${error.message}` };
    }
  }
  return { store: read(fallbackPath), source: 'fallback', reason: 'no store restored' };
}

// The store with units and setups derived from raw by the current factors.
function withReferenceSeconds(store) {
  const raw = {};
  for (const field of ['units', 'setups']) {
    raw[field] = Object.fromEntries(Object.entries(rawSamples(store, field)).map(([key, pairs]) => [key, keptSamples(pairs)]));
  }
  return { ...store, units: convert(raw.units), setups: convert(raw.setups), raw };
}

// How many planned keys have only samples without a model: the plan names them until a run converts them.
function unmodelledCount(store, prefix = '') {
  return Object.entries(rawSamples(store, 'units'))
    .filter(([key, pairs]) => key.startsWith(prefix) && pairs.every(([, model]) => model === null)).length;
}


// Merges one run's measurements into the store. Only passed units give samples; a unit the run did not
// run (an intermediate or focused selection) keeps its samples untouched. The plan field is replaced only
// when the run brings one (main's plan, planned or inherited).
// A unit or setup entry may name its machine's CPU model (cpu); without one its samples have no model.
function mergeMeasurements(store, measurements, { savedBy = null, plan } = {}) {
  validateStore(store);
  const raw = { units: { ...rawSamples(store, 'units') }, setups: { ...rawSamples(store, 'setups') } };
  const add = (field, key, seconds, cpu) => {
    raw[field][key] = [...(raw[field][key] || []), [seconds, typeof cpu === 'string' ? cpu : null]];
  };
  // Units as { key: entry }, or as [key, entry] pairs when one key has several samples.
  const units = Array.isArray(measurements.units) ? measurements.units : Object.entries(measurements.units || {});
  for (const [key, entry] of units) {
    if (entry.passed !== true || !Number.isFinite(entry.seconds) || entry.seconds < 0) continue;
    add('units', key, entry.seconds, entry.cpu);
  }
  // Setups as { key: seconds or list }, or as [key, seconds or list, cpu] triples from reports of several machines.
  const setups = Array.isArray(measurements.setups) ? measurements.setups
    : Object.entries(measurements.setups || {}).map(([key, seconds]) => [key, seconds, measurements.cpu]);
  for (const [key, seconds, cpu] of setups) {
    for (const value of (Array.isArray(seconds) ? seconds : [seconds])) {
      if (Number.isFinite(value) && value >= 0) add('setups', key, value, cpu);
    }
  }
  return withReferenceSeconds({
    schemaVersion: SCHEMA_VERSION,
    savedBy,
    units: {},
    setups: {},
    raw,
    ...(store.jobMinutes ? { jobMinutes: store.jobMinutes } : {}),
    plan: plan === undefined ? store.plan : plan,
    merged: [...(store.merged || [])],
  });
}

// The jobs outside the plan, by name: the ones whose minutes the store keeps.
const unplannedJobNames = () => Object.keys(JSON.parse(fs.readFileSync(RUN_MODEL_PATH, 'utf8')).unplannedJobs);

// Each unplanned job's started-to-completed minutes as [minutes, run] pairs: the last SAMPLES_KEPT runs it passed
// in, one sample a run (a run merged again replaces its sample). `lists` are job lists as the Actions API gives
// them, { run, jobs }: the run's own first, then the run main reused, which counts for a job the first did not pass.
function mergeJobMinutes(store, lists, names = unplannedJobNames()) {
  const jobMinutes = { ...(store.jobMinutes || {}) };
  for (const name of names) {
    for (const { run, jobs } of lists) {
      const job = jobs.find((line) => line?.name === name && line.conclusion === 'success');
      const minutes = job ? (Date.parse(job.completed_at) - Date.parse(job.started_at)) / 60000 : Number.NaN;
      if (!Number.isFinite(minutes) || minutes < 0) continue;
      jobMinutes[name] = [...(jobMinutes[name] || []).filter(([, sampleRun]) => sampleRun !== String(run)),
        [Math.round(minutes * 100) / 100, String(run)]].slice(-SAMPLES_KEPT);
      break;
    }
  }
  return { ...store, jobMinutes };
}

// The stored job minutes as plain samples, oldest first: { name: [minutes, ...] }.
function jobMinutes(store) {
  return Object.fromEntries(Object.entries(store.jobMinutes || {}).map(([name, pairs]) => [name, pairs.map(([minutes]) => minutes)]));
}

// A job list as `gh api .../jobs --jq '.jobs[]'` wrote it, one JSON object a line: { jobs } or { error }; null when
// there is no file. An unanswered API call (a 502 leaves part of a page) is an error to name, never an empty list.
function readJobList(file) {
  if (!file || !fs.existsSync(file)) return null;
  try {
    return { jobs: fs.readFileSync(file, 'utf8').split(/\r?\n/).filter((line) => line.trim()).map((line) => JSON.parse(line)) };
  } catch (error) {
    return { error };
  }
}

// A report's identity in the store's merged list: one per run, job and attempt.
function reportId(report) {
  return `${report.run}:${report.job}:${report.attempt}`;
}

// Merges the reports a run's jobs wrote (one per job and attempt: the units it ran, passed or not, and its
// setups), each report once. On main, a job reused from the pull request run brings that run's report, so the
// store learns its times.
function mergeReports(store, reports, { savedBy = null, plan } = {}) {
  const done = new Set(store.merged || []);
  const fresh = reports.filter((report) => !done.has(reportId(report)));
  // A unit two reports ran (a failed job's earlier attempt) gives one sample from each. A focused (partial) report
  // ran only some tests of its files and gives no samples.
  const measurements = { units: [], setups: [] };
  for (const report of fresh.filter((entry) => entry.partial !== true)) {
    for (const { unit, seconds, passed } of report.units || []) measurements.units.push([unit, { seconds, passed, cpu: report.cpu }]);
    for (const [key, seconds] of Object.entries(report.setups || {})) measurements.setups.push([key, seconds, report.cpu]);
  }
  const merged = mergeMeasurements(store, measurements, { savedBy, plan });
  merged.merged = [...merged.merged, ...fresh.map(reportId)].slice(-MERGED_KEPT);
  return merged;
}

// The seconds the planner uses for a unit, and where they came from: its own samples, else the median of
// its siblings (the units of its own file or target), else the suite's median unit. A unit planned without
// samples of its own is named in the plan, so a new test is visible on its first run.
function unitSeconds(store, key, { siblings = [], suite = [] } = {}) {
  const own = plannedSeconds(store.units[key]);
  if (own !== null) return { seconds: own, source: 'measured' };
  const near = median(siblings.map((name) => plannedSeconds(store.units[name])).filter((value) => value !== null));
  if (near !== null) return { seconds: near, source: 'sibling estimate' };
  const wide = median(suite.map((name) => plannedSeconds(store.units[name])).filter((value) => value !== null));
  if (wide !== null) return { seconds: wide, source: 'suite estimate' };
  return { seconds: 0, source: 'no estimate' };
}

// What the plan predicted for each job that reported, in the image case it met, against what the job took. The plan
// predicts seconds on the reference machine; the job is set against them times its own machine's factor. Each job is
// read from its latest attempt alone: a rerun of a failed job is never added to its first attempt.
const DRIFT_SHARE = 0.2;

function formatDrift(plan, reports) {
  const lines = ['## CI plan against the run', '',
    `Predicted seconds are on the reference machine (${CPU_FACTORS.reference}); each job is set against them times its machine's factor.`, '',
    '| job | case | machine | predicted s | on its machine s | took s | difference | mark |', '|---|---|---|---|---|---|---|---|'];
  for (const job of plan.jobs) {
    const report = reports.filter((entry) => entry.job === job.id && Number.isFinite(entry.seconds))
      .sort((left, right) => Number(right.attempt) - Number(left.attempt))[0];
    const reference = report && job.predicted?.[report.imageCase];
    if (!Number.isFinite(reference)) continue;
    const predicted = reference * cpuFactor(report.cpu);
    const difference = Math.round(report.seconds - predicted);
    const share = predicted > 0 ? difference / predicted : 0;
    const marks = [
      ...(report.seconds > JOB_LIMITS.warnSeconds ? [`over ${JOB_LIMITS.warnSeconds / 60} min`] : []),
      ...(Math.abs(share) > DRIFT_SHARE ? [`more than ${DRIFT_SHARE * 100}% off`] : []),
    ];
    const sign = difference >= 0 ? '+' : '';
    lines.push(`| ${job.id}${Number(report.attempt) > 1 ? ` (attempt ${report.attempt})` : ''} | ${report.imageCase} | `
      + `${report.cpu || 'not named'} | ${Math.round(reference)} | ${Math.round(predicted)} | ${Math.round(report.seconds)} | ${sign}${difference} (${sign}${Math.round(share * 100)}%) | `
      + `${marks.join(', ')} |`);
  }
  return `${lines.join('\n')}\n`;
}

// Each CPU model's factor as this run measured it, beside the table's: every passed unit's seconds against the stored
// reference seconds it was planned from, the median per model, divided by the reference model's median in the same run
// (which takes out how fast the whole run was). A model the table does not know counts as 1 and is named.
const MIN_UNITS_FOR_A_FACTOR = 20;

function formatCpuFactors(store, reports) {
  const ratios = new Map();
  for (const report of reports.filter((entry) => entry.partial !== true && typeof entry.cpu === 'string')) {
    for (const { unit, seconds, passed } of report.units || []) {
      const planned = plannedSeconds(store.units[unit]);
      if (passed !== true || !(planned >= 1) || !(seconds >= 1)) continue;
      ratios.set(report.cpu, [...(ratios.get(report.cpu) || []), seconds / planned]);
    }
  }
  const lines = ['## CPU factors', '',
    `Seconds against the reference machine (${CPU_FACTORS.reference}): the table in tests/ci/ci-cpu-factors.json `
      + `(${CPU_FACTORS.measured}) and this run's own measurement, each model's units against the stored times, `
      + `relative to the reference machine's units in this run.`, '',
    '| CPU model | table factor | table observations | this run: units | this run: factor |', '|---|---|---|---|---|'];
  const level = median(ratios.get(CPU_FACTORS.reference) || []);
  const models = [...new Set([...CPU_FACTORS.models.map(({ model }) => model), ...ratios.keys()])];
  for (const model of models) {
    const known = CPU_FACTORS.models.find((entry) => entry.model === model);
    const own = ratios.get(model) || [];
    const measured = own.length >= MIN_UNITS_FOR_A_FACTOR && level
      ? (median(own) / level).toFixed(3)
      : own.length ? `too few units or no reference machine (median ${median(own).toFixed(3)} against the store)` : '';
    lines.push(`| ${model} | ${known ? known.factor : 'not in the table: counts as 1'} | ${known ? known.observations : ''} | `
      + `${own.length} | ${measured} |`);
  }
  const unnamed = reports.filter((entry) => entry.partial !== true && typeof entry.cpu !== 'string').map((entry) => entry.job);
  if (unnamed.length) lines.push('', `Reports without a CPU model (their samples are kept apart, unconverted): ${unnamed.join(', ')}.`);
  return `${lines.join('\n')}\n`;
}

// Every JSON report under a directory (one artifact folder per job and attempt).
function readReports(directory) {
  if (!directory || !fs.existsSync(directory)) return [];
  return fs.readdirSync(directory, { recursive: true })
    .map((entry) => path.join(directory, String(entry)))
    .filter((file) => file.endsWith('.json') && fs.statSync(file).isFile())
    // Windows PowerShell writes UTF-8 with a byte order mark.
    .map((file) => JSON.parse(fs.readFileSync(file, 'utf8').replace(/^\uFEFF/, '')));
}

function argument(args, name) {
  const at = args.indexOf(name);
  return at >= 0 ? args[at + 1] : undefined;
}

function main(args = process.argv.slice(2), { warn = (text) => process.stdout.write(text) } = {}) {
  const [command, ...rest] = args;
  if (command !== 'merge') throw new Error('Usage: ci-times.cjs merge --store <file> --out <file> --run <id> --reports <dir> ...');
  // --reused-jobs: the plan's job ids main reused (plan-ci.cjs reused); their reports come from the reused run.
  const reusedJobs = JSON.parse(argument(rest, '--reused-jobs') || '[]');
  const reused = readReports(argument(rest, '--reused-reports')).filter((report) => reusedJobs.includes(report.job));
  const planFile = argument(rest, '--plan');
  const restored = readStore(argument(rest, '--store')).store;
  const run = String(argument(rest, '--run') || '');
  // --run-jobs: the run's jobs from the Actions API; --reused-run-jobs: those of the run main reused (--claimed-run).
  const runJobs = readJobList(argument(rest, '--run-jobs'));
  const reusedRunJobs = readJobList(argument(rest, '--reused-run-jobs'));
  const merged = mergeJobMinutes(mergeReports(restored, [...readReports(argument(rest, '--reports')), ...reused], {
    savedBy: { run, ...(reusedJobs.length ? { reusedJobs } : {}) },
    plan: planFile && fs.existsSync(planFile) ? JSON.parse(fs.readFileSync(planFile, 'utf8')) : undefined,
  }), [
    ...(runJobs?.jobs ? [{ run, jobs: runJobs.jobs }] : []),
    ...(reusedRunJobs?.jobs ? [{ run: String(argument(rest, '--claimed-run') || ''), jobs: reusedRunJobs.jobs }] : []),
  ]);
  const out = argument(rest, '--out');
  // Written beside the store and moved over it, so a failed merge leaves the restored store as it was. The
  // workflow saves the path it restored: actions/cache versions an entry by its path, so another path never restores.
  fs.mkdirSync(path.dirname(out), { recursive: true });
  fs.writeFileSync(`${out}.tmp`, `${JSON.stringify(merged)}\n`, 'utf8');
  fs.renameSync(`${out}.tmp`, out);
  // --run-plan: this run's plan, set against this run's own reports in --summary.
  const runPlan = argument(rest, '--run-plan');
  const summary = argument(rest, '--summary');
  // --reused-run: the run main reused. A reused job whose report did not arrive is named, never read as no time.
  const unreported = reusedJobs.filter((job) => !reused.some((report) => report.job === job));
  if (unreported.length) {
    const names = unreported.length > 1 ? `${unreported.slice(0, -1).join(', ')} and ${unreported.at(-1)}` : unreported[0];
    const why = `Reused jobs with no time report from run ${argument(rest, '--reused-run') || '(not named)'}: ${names}. `
      + 'Their samples are missing from the store, not zero';
    if (summary) fs.appendFileSync(summary, `\n${why}\n`, 'utf8');
    warn(`::warning::${why}\n`);
  }
  if (reusedRunJobs?.error) {
    const { error } = reusedRunJobs;
    warn(`::warning::The reused jobs' minutes are left out: run ${argument(rest, '--claimed-run')}'s job list from the GitHub API could not be read `
      + `(${error.name}: ${error.message}). The store keeps the samples it had\n`);
  }
  if (summary && runPlan && fs.existsSync(runPlan)) {
    const reports = readReports(argument(rest, '--reports'));
    fs.appendFileSync(summary, formatDrift(JSON.parse(fs.readFileSync(runPlan, 'utf8')), reports), 'utf8');
    fs.appendFileSync(summary, `\n${formatCpuFactors(restored, reports)}`, 'utf8');
    // The run against the model, from the run's job list.
    if (runJobs) {
      const { jobs, error } = runJobs;
      if (error) {
        // An unanswered API call costs only this table and the run's job minutes, never the run or the store's save.
        const why = `The run against the model is left out: the run's job list from the GitHub API could not be read (${error.name}: ${error.message}). `
          + `Run ${run}'s call GET actions/runs/${run}/attempts/<attempt>/jobs (step "List the run's jobs") got no readable answer, `
          + 'so the table is missing, not empty';
        fs.appendFileSync(summary, `\n${why}\n`, 'utf8');
        warn(`::warning::${why}\n`);
      }
      if (jobs) {
        const { formatRunAgainstModel } = require('./plan-run-model.cjs');
        fs.appendFileSync(summary, `\n${formatRunAgainstModel(JSON.parse(fs.readFileSync(runPlan, 'utf8')), jobs, reports)}`, 'utf8');
      }
    }
  }
  return 0;
}

function setupSeconds(store, key) {
  return plannedSeconds(store.setups[key]);
}

// A functional job's setups (`job`, `invocation`). A job of one lane has its own: its setup is shorter than that of
// two lanes side by side (215 s against 257 s in the runs of 2026-12-26), and one shared sample list held whichever
// jobs reported last.
function functionalSetupKey(kind, oneLane) {
  return `functional:${kind}${oneLane ? ':one-lane' : ''}`;
}

// The setup's planned seconds; a store with no job of one lane yet gives that job the shared setups.
function functionalSetupSeconds(store, kind, oneLane) {
  return setupSeconds(store, functionalSetupKey(kind, oneLane)) ?? setupSeconds(store, functionalSetupKey(kind, false)) ?? 0;
}

function sampleCount(store, key) {
  return (store.units[key] || []).length;
}

module.exports = {
  CPU_FACTORS,
  CPU_FACTORS_PATH,
  FALLBACK_PATH,
  JOB_LIMITS,
  MERGED_KEPT,
  OUTLIER_FACTOR,
  SAMPLES_KEPT,
  SCHEMA_VERSION,
  cpuFactor,
  emptyStore,
  formatCpuFactors,
  formatDrift,
  jobMinutes,
  median,
  mergeJobMinutes,
  mergeMeasurements,
  mergeReports,
  main,
  plannedSeconds,
  readReports,
  readStore,
  sampleCount,
  setupSeconds,
  functionalSetupKey,
  functionalSetupSeconds,
  unitSeconds,
  unmodelledCount,
  validateStore,
  withReferenceSeconds,
};

if (require.main === module) process.exitCode = main();
