'use strict';

// Every number the performance targets of a run report, judged or not, beside the same numbers of main's last runs.
// A target can report a value that nothing judges, and then a run stays green however slow it gets; this script shows it.
// It reads the performance-result-* artifacts of whole runs; it judges nothing and always exits 0 once it could compare.
//   node scripts/ci/performance-reported-values.cjs compare --run <id> --against <id,id,...> [--artifacts <dir>]
// lists each value of the run that is above `RATIO` times the largest of the other runs, the furthest first, each with
// the processor its job ran on: the machines differ by more than half, so compare like with like.
// With --logs it also downloads the logs of the jobs that measured those values and prints how late the runner stamped
// its log meanwhile (scripts/ci/log-stamp-delay.cjs): late stamps mean a machine held up, whatever it measured.
//   node scripts/ci/performance-reported-values.cjs unlimited --against <id,id,...> [--artifacts <dir>]
// lists each reported value without a limit, with its value in each of those runs.
// <dir> holds one folder per run id; a run it does not hold is downloaded into it.
const childProcess = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const { underTodaysNames } = require('./performance-measure-names.cjs');
const { delayAround, stampDelays } = require('./log-stamp-delay.cjs');
const { renamedMeasures } = require('../../tests/ci/performance-limit-rules.json');

const RATIO = 1.5;
// Under this many milliseconds above the largest one, a time is listed apart: one slow frame does that.
const SMALL_MS = 50;
// Not values of the app: the judged rows themselves (read on their own), the limits, and what disturbed a clock.
const NOT_REPORTED = /^(benchmark.*|timingsBeforeFailure|checkpoints|clockDisturbances|.*EpochMs|.*(Limit|Target|Grace|HardCeiling)(Ms|Bytes))$/u;

function numbersOf(value, trail, found) {
  if (Number.isFinite(value)) {
    const id = trail.join('.');
    found.set(id, Math.max(found.get(id) ?? -Infinity, value));
  } else if (Array.isArray(value)) {
    // The entries of a list are repeats of one thing: they count by the largest.
    const name = `${trail.at(-1)}[]`;
    for (const entry of value) numbersOf(entry, [...trail.slice(0, -1), name], found);
  } else if (value && typeof value === 'object') {
    for (const [key, entry] of Object.entries(value)) {
      // An album's key (artist::album) names the entry of one album, in some targets another one in each run: a list too.
      if (!NOT_REPORTED.test(key)) numbersOf(entry, [...trail, key.includes('::') ? '{album}' : key], found);
    }
  }
  return found;
}

// One report's values: { values: Map(id -> number), judged: Set(id), clocks: Map(id -> its timing checkpoint) }. A judged
// row carries its measure's id.
// A failed case keeps the rows it had measured before it ended (timingsBeforeFailure).
function valuesOfReport(report, metrics) {
  const values = new Map();
  const judged = new Set();
  const clocks = new Map();
  const taken = new Map((metrics.timingCheckpoints || []).map((checkpoint) => [checkpoint.key, checkpoint]));
  const keep = (id, value) => values.set(id, Math.max(values.get(id) ?? -Infinity, value));
  const { benchmarkValidation, timingsBeforeFailure } = metrics.rawMetrics || {};
  for (const row of [...(benchmarkValidation?.results || []), ...(timingsBeforeFailure || [])]) {
    if (!Number.isFinite(row.actual)) continue;
    const id = row.metricId || `${report}.${row.key}`;
    keep(id, row.actual);
    const clock = taken.get(row.checkpointKey) || taken.get(row.key);
    if (clock) clocks.set(id, clock);
    if (Number.isFinite(row.hardCeiling)) judged.add(id);
  }
  for (const [name, value] of numbersOf(metrics.rawMetrics || {}, [], new Map())) keep(`${report}: ${name}`, value);
  for (const { key, timingMs } of metrics.timingCheckpoints || []) {
    if (!Number.isFinite(timingMs)) continue;
    keep(`${report}: checkpoint ${key} (ms)`, timingMs);
    clocks.set(`${report}: checkpoint ${key} (ms)`, taken.get(key));
  }
  return { values, judged, clocks };
}

// The processor an artifact's job ran on, in short ("EPYC 9V74"), and its shard, as its own record says; '' where it has none.
function jobOfArtifact(directory) {
  const file = path.join(directory, 'ci-job.json');
  const { machine, shard = '' } = fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, 'utf8')) : {};
  const processor = ((machine?.before || machine?.after)?.model || '')
    .replace(/\(R\)|\bAMD\b|\bIntel\b|\bPlatinum\b|\b\d+-Core Processor\b|\bCPU\b.*/giu, ' ').trim().replace(/\s+/gu, ' ');
  return { processor, shard };
}

// A run's values over all its reports and attempts, each by its largest: { values, processors, clocks, judged, reports, failed }.
// processors holds, for each value, the processor of the job that measured that largest number; clocks its shard and when.
// failed names the reports with a failed case: such a case can end before all its values are taken, so its log must be read.
// onlyPassed leaves out a report whose case failed: its values must not widen what counts as usual.
function valuesOfRun(directory, { onlyPassed = false, renamed = renamedMeasures } = {}) {
  const run = { values: new Map(), processors: new Map(), clocks: new Map(), judged: new Set(), reports: new Set(), failed: new Set() };
  for (const artifact of fs.readdirSync(directory).filter((name) => name.startsWith('performance-result-')).sort()) {
    const history = path.join(directory, artifact, 'history');
    if (!fs.existsSync(history)) continue;
    const { processor, shard } = jobOfArtifact(path.join(directory, artifact));
    for (const report of fs.readdirSync(history)) {
      const runs = path.join(history, report, 'runs');
      if (!fs.existsSync(runs)) continue;
      for (const stamp of fs.readdirSync(runs)) {
        const file = path.join(runs, stamp, 'metrics.json');
        if (!fs.existsSync(file)) continue;
        const metrics = underTodaysNames(JSON.parse(fs.readFileSync(file, 'utf8')), renamed);
        if (metrics.status !== 'passed' || metrics.rawMetrics?.benchmarkValidation?.failureCategory) {
          run.failed.add(report);
          if (onlyPassed) continue;
        }
        run.reports.add(report);
        const { values, judged, clocks } = valuesOfReport(report, metrics);
        for (const [id, value] of values) {
          if (value <= (run.values.get(id) ?? -Infinity)) continue;
          run.values.set(id, value);
          run.processors.set(id, processor);
          if (clocks.get(id)?.recordedAt) run.clocks.set(id, { shard, ...clocks.get(id) });
          else run.clocks.delete(id);
        }
        for (const id of judged) run.judged.add(id);
      }
    }
  }
  return run;
}

// The ids to list, sorted, the judged ones first. A number that a target reports in several places (its judged row, its
// metrics, a checkpoint) is listed once: ids whose numbers are the same in every run are one, unless it never changed.
function distinctIds(runs) {
  const isJudged = (id) => runs.some((run) => run.judged.has(id));
  const seen = new Set();
  return [...new Set(runs.flatMap((run) => [...run.values.keys()]))]
    .sort((a, b) => isJudged(b) - isJudged(a) || a.localeCompare(b))
    .filter((id) => {
      const numbers = runs.map((run) => run.values.get(id));
      if (new Set(numbers.filter((value) => value !== undefined)).size < 2) return true;
      const signature = numbers.join();
      return !seen.has(signature) && Boolean(seen.add(signature));
    });
}

// The run's values above RATIO times the largest of the others: { outliers, unknown }, unknown being the values that
// none of the others reports. A value that was 0 everywhere has no ratio and is an outlier as soon as it is not 0.
function compare(run, others) {
  const outliers = [];
  const unknown = [];
  for (const id of distinctIds([run, ...others]).filter((name) => run.values.has(name))) {
    const value = run.values.get(id);
    const known = others.filter((other) => other.values.has(id));
    const before = known.map((other) => other.values.get(id));
    if (!before.length) {
      unknown.push({ id, value });
      continue;
    }
    const largest = Math.max(...before);
    if (value > largest * RATIO && value > 0) {
      outliers.push({
        id, value, before, largest, judged: run.judged.has(id), ratio: largest > 0 ? value / largest : Infinity,
        processor: run.processors.get(id), processorsBefore: known.map((other) => other.processors.get(id)),
        small: /Ms\b|\(ms\)$/u.test(id) && value - largest < SMALL_MS,
      });
    }
  }
  return { outliers: outliers.sort((a, b) => b.ratio - a.ratio || a.id.localeCompare(b.id)), unknown };
}

// Each value without a limit, with one value per run (undefined where it is missing).
function unlimited(runs) {
  return distinctIds(runs).filter((id) => runs.every((run) => !run.judged.has(id)))
    .map((id) => ({ id, values: runs.map((run) => run.values.get(id)) }));
}

const shown = (value) => (value === undefined ? '-' : String(Math.round(value * 10) / 10));
const shownOn = (value, processor) => `${shown(value)}${processor ? ` (${processor})` : ''}`;

// How late the log was stamped while each outlier was taken, as `stampDelay`. delaysOf(shard) gives that job's stamps.
function withStampDelays(outliers, clocks, delaysOf) {
  return outliers.map((row) => {
    const clock = clocks.get(row.id);
    return { ...row, stampDelay: clock ? delayAround(delaysOf(clock.shard), Date.parse(clock.recordedAt), clock.timingMs) : null };
  });
}

function formatComparison(runId, { outliers, unknown }, others, failed = new Set()) {
  const table = (rows) => ['| value | this run | times the largest | before | limit |', '|---|---|---|---|---|',
    ...rows.map((row) => `| ${row.id} | ${shownOn(row.value, row.processor)}${row.stampDelay ? `, log stamps ${shown(row.stampDelay.delayMs)} ms late` : ''} | ${Number.isFinite(row.ratio) ? shown(row.ratio) : 'was 0'} | `
      + `${row.before.map((value, index) => shownOn(value, row.processorsBefore[index])).join(', ')} | ${row.judged ? 'yes' : 'NONE'} |`)];
  const large = outliers.filter((row) => !row.small);
  const small = outliers.filter((row) => row.small);
  return `${[
    `## Reported values of run ${runId} above ${RATIO} times the largest of runs ${others.join(', ')}`, '',
    ...(failed.size ? [`Failed cases, whose values may be missing here (read their logs): ${[...failed].join(', ')}`, ''] : []),
    ...(large.length ? table(large) : ['None.']),
    ...(small.length ? ['', `Less than ${SMALL_MS} ms above it:`, '', ...table(small)] : []),
    ...(unknown.length ? ['', `Not reported by those runs: ${unknown.map((row) => `${row.id} ${shown(row.value)}`).join('; ')}`] : []),
  ].join('\n')}\n`;
}

function formatUnlimited(rows, runIds) {
  return `${[`## ${rows.length} reported values without a limit`, '', `| value | ${runIds.join(' | ')} |`, `|---|${runIds.map(() => '---|').join('')}`,
    ...rows.map((row) => `| ${row.id} | ${row.values.map(shown).join(' | ')} |`)].join('\n')}\n`;
}

function runDirectory(root, runId) {
  if (!/^\d+$/u.test(runId)) throw new Error(`not a run id: ${runId}`);
  const directory = path.join(root, runId);
  if (!fs.existsSync(directory)) {
    // Under its own name only once it is whole: a download that broke off is not read as a run.
    const partial = fs.mkdtempSync(path.join(root, `${runId}-partial-`));
    childProcess.execFileSync('gh', ['run', 'download', runId, '--pattern', 'performance-result-*', '--dir', partial], { stdio: 'inherit' });
    fs.renameSync(partial, directory);
  }
  return directory;
}

// The runner's stamps of one job of a run, its log downloaded beside the run's artifacts once.
function stampsOfJob(root, runId, shard) {
  const file = path.join(root, `${runId}-logs`, `${shard}.log`);
  if (!fs.existsSync(file)) {
    const gh = (...args) => childProcess.execFileSync('gh', args, { encoding: 'utf8', maxBuffer: 256 * 1024 * 1024 });
    const { jobs } = JSON.parse(gh('run', 'view', runId, '--json', 'jobs'));
    const job = jobs.find(({ name }) => name === `E2E Performance: ${shard}`);
    if (!job) return [];
    const log = gh('api', `repos/{owner}/{repo}/actions/jobs/${job.databaseId}/logs`);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, log);
  }
  return stampDelays(fs.readFileSync(file, 'utf8'));
}

function main(argv) {
  const option = (name) => (argv.includes(name) ? argv[argv.indexOf(name) + 1] : undefined);
  const [command] = argv;
  const against = (option('--against') || '').split(',').filter(Boolean);
  if (!['compare', 'unlimited'].includes(command) || !against.length || (command === 'compare' && !option('--run'))) {
    throw new Error('usage: performance-reported-values.cjs compare --run <id> --against <id,id,...> [--logs] | unlimited --against <id,id,...> [--artifacts <dir>]');
  }
  const root = option('--artifacts') || fs.mkdtempSync(path.join(os.tmpdir(), 'reported-values-'));
  fs.mkdirSync(root, { recursive: true });
  const others = against.map((runId) => valuesOfRun(runDirectory(root, runId), { onlyPassed: true }));
  for (const [index, other] of others.entries()) if (!other.values.size) throw new Error(`run ${against[index]} holds no reported value`);
  if (command === 'unlimited') {
    process.stdout.write(formatUnlimited(unlimited(others), against));
    return 0;
  }
  const run = valuesOfRun(runDirectory(root, option('--run')));
  if (!run.values.size) throw new Error(`run ${option('--run')} holds no reported value`);
  const comparison = compare(run, others);
  if (argv.includes('--logs')) {
    const stamps = new Map();
    comparison.outliers = withStampDelays(comparison.outliers, run.clocks, (shard) => {
      if (!stamps.has(shard)) stamps.set(shard, stampsOfJob(root, option('--run'), shard));
      return stamps.get(shard);
    });
  }
  process.stdout.write(formatComparison(option('--run'), comparison, against, run.failed));
  const missing = [...new Set(others.flatMap((other) => [...other.reports]))].filter((report) => !run.reports.has(report));
  if (missing.length) process.stdout.write(`\nReports those runs hold and this one does not: ${missing.join(', ')}\n`);
  return 0;
}

if (require.main === module) process.exitCode = main(process.argv.slice(2));

module.exports = { compare, formatComparison, formatUnlimited, unlimited, valuesOfReport, valuesOfRun, withStampDelays };
