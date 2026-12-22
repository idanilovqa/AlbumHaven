// The CI planner's time store (P9-CI planner): measured seconds per test unit and per setup, kept in
// the Actions cache under the prefix ci-times-v1-. The cache's own scope is the trust rule: a push run
// on main saves the entry every branch and pull request reads; a pull request's run saves an entry only
// that pull request's later runs read, so neither a fork nor another pull request writes what others plan
// from. tests/ci/ci-times-fallback.json is read only when no entry can be restored, and the plan says so.
//
// The ci_times job merges a run's job reports into the store it restored and saves the result:
//   node scripts/ci/ci-times.cjs merge --store <file> --out <file> --run <id> --reports <dir>
//     [--reused-reports <dir> --reused-jobs <json list of shards>] [--plan <file>] [--run-plan <file> --summary <file>]
// On main, --reused-reports holds the pull request run's reports and --reused-jobs the jobs main reused from
// it; --plan stores main's plan, which the next plans keep to unless a move is worth it.
//
// Each unit keeps its last SAMPLES_KEPT passing samples. The planner uses their median, leaving out a
// sample above OUTLIER_FACTOR times the median of all samples, so one slow runner does not move a plan.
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
  if (storePath && fs.existsSync(storePath)) {
    try {
      return { store: validateStore(JSON.parse(fs.readFileSync(storePath, 'utf8'))), source: 'store' };
    } catch (error) {
      return { store: validateStore(JSON.parse(fs.readFileSync(fallbackPath, 'utf8'))), source: 'fallback', reason: `unreadable store: ${error.message}` };
    }
  }
  return { store: validateStore(JSON.parse(fs.readFileSync(fallbackPath, 'utf8'))), source: 'fallback', reason: 'no store restored' };
}

function appendSamples(existing, seconds) {
  return [...(existing || []), ...seconds].slice(-SAMPLES_KEPT);
}

// Merges one run's measurements into the store. Only passed units give samples; a unit the run did not
// run (an intermediate or focused selection) keeps its samples untouched. The plan field is replaced only
// when the run brings one (main's plan, planned or inherited).
function mergeMeasurements(store, measurements, { savedBy = null, plan } = {}) {
  validateStore(store);
  const merged = {
    schemaVersion: SCHEMA_VERSION,
    savedBy,
    units: { ...store.units },
    setups: { ...store.setups },
    plan: plan === undefined ? store.plan : plan,
    merged: [...(store.merged || [])],
  };
  // Units as { key: entry }, or as [key, entry] pairs when one key has several samples.
  const units = Array.isArray(measurements.units) ? measurements.units : Object.entries(measurements.units || {});
  for (const [key, entry] of units) {
    if (entry.passed !== true || !Number.isFinite(entry.seconds) || entry.seconds < 0) continue;
    merged.units[key] = appendSamples(merged.units[key], [entry.seconds]);
  }
  for (const [key, seconds] of Object.entries(measurements.setups || {})) {
    const values = (Array.isArray(seconds) ? seconds : [seconds]).filter((value) => Number.isFinite(value) && value >= 0);
    if (values.length) merged.setups[key] = appendSamples(merged.setups[key], values);
  }
  return merged;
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
  const measurements = { units: [], setups: {} };
  for (const report of fresh.filter((entry) => entry.partial !== true)) {
    for (const { unit, seconds, passed } of report.units || []) measurements.units.push([unit, { seconds, passed }]);
    for (const [key, seconds] of Object.entries(report.setups || {})) {
      measurements.setups[key] = [...(measurements.setups[key] || []), ...(Array.isArray(seconds) ? seconds : [seconds])];
    }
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

// What the plan predicted for each job that reported, in the image case it met, against what the job took. Each job is
// read from its latest attempt alone: a rerun of a failed job is never added to its first attempt.
const DRIFT_SHARE = 0.2;

function formatDrift(plan, reports) {
  const lines = ['## CI plan against the run', '',
    '| job | case | predicted s | took s | difference | mark |', '|---|---|---|---|---|---|'];
  for (const job of plan.jobs) {
    const report = reports.filter((entry) => entry.job === job.id && Number.isFinite(entry.seconds))
      .sort((left, right) => Number(right.attempt) - Number(left.attempt))[0];
    const predicted = report && job.predicted?.[report.imageCase];
    if (!Number.isFinite(predicted)) continue;
    const difference = Math.round(report.seconds - predicted);
    const share = predicted > 0 ? difference / predicted : 0;
    const marks = [
      ...(report.seconds > JOB_LIMITS.warnSeconds ? [`over ${JOB_LIMITS.warnSeconds / 60} min`] : []),
      ...(Math.abs(share) > DRIFT_SHARE ? [`more than ${DRIFT_SHARE * 100}% off`] : []),
    ];
    const sign = difference >= 0 ? '+' : '';
    lines.push(`| ${job.id}${Number(report.attempt) > 1 ? ` (attempt ${report.attempt})` : ''} | ${report.imageCase} | `
      + `${Math.round(predicted)} | ${Math.round(report.seconds)} | ${sign}${difference} (${sign}${Math.round(share * 100)}%) | `
      + `${marks.join(', ')} |`);
  }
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

function main(args = process.argv.slice(2)) {
  const [command, ...rest] = args;
  if (command !== 'merge') throw new Error('Usage: ci-times.cjs merge --store <file> --out <file> --run <id> --reports <dir> ...');
  // --reused-jobs: the plan's job ids main reused (plan-ci.cjs reused); their reports come from the reused run.
  const reusedJobs = JSON.parse(argument(rest, '--reused-jobs') || '[]');
  const reused = readReports(argument(rest, '--reused-reports')).filter((report) => reusedJobs.includes(report.job));
  const planFile = argument(rest, '--plan');
  const merged = mergeReports(readStore(argument(rest, '--store')).store, [...readReports(argument(rest, '--reports')), ...reused], {
    savedBy: { run: String(argument(rest, '--run') || ''), ...(reusedJobs.length ? { reusedJobs } : {}) },
    plan: planFile && fs.existsSync(planFile) ? JSON.parse(fs.readFileSync(planFile, 'utf8')) : undefined,
  });
  const out = argument(rest, '--out');
  // Written beside the store and moved over it, so a failed merge leaves the restored store as it was. The
  // workflow saves the path it restored: actions/cache versions an entry by its path, so another path never restores.
  fs.mkdirSync(path.dirname(out), { recursive: true });
  fs.writeFileSync(`${out}.tmp`, `${JSON.stringify(merged)}\n`, 'utf8');
  fs.renameSync(`${out}.tmp`, out);
  // --run-plan: this run's plan, set against this run's own reports in --summary.
  const runPlan = argument(rest, '--run-plan');
  const summary = argument(rest, '--summary');
  if (summary && runPlan && fs.existsSync(runPlan)) {
    fs.appendFileSync(summary, formatDrift(JSON.parse(fs.readFileSync(runPlan, 'utf8')), readReports(argument(rest, '--reports'))), 'utf8');
  }
  return 0;
}

function setupSeconds(store, key) {
  return plannedSeconds(store.setups[key]);
}

function sampleCount(store, key) {
  return (store.units[key] || []).length;
}

module.exports = {
  FALLBACK_PATH,
  JOB_LIMITS,
  MERGED_KEPT,
  OUTLIER_FACTOR,
  SAMPLES_KEPT,
  SCHEMA_VERSION,
  emptyStore,
  formatDrift,
  median,
  mergeMeasurements,
  mergeReports,
  main,
  plannedSeconds,
  readReports,
  readStore,
  sampleCount,
  setupSeconds,
  unitSeconds,
  validateStore,
};

if (require.main === module) process.exitCode = main();
