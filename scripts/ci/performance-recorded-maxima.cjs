'use strict';

// The recorded maxima of the measured performance budgets (tests/ci/performance-recorded-maxima.json) and the rule
// that ties each hard ceiling to them (tests/ci/performance-limit-rules.json): a ceiling is at most `margin` times
// the slowest value of its measure in the recorded runs, is never raised, and comes down when the app gets faster.
//
// The maxima file is generated, never typed. This script is its source:
//   node scripts/ci/performance-recorded-maxima.cjs record --runs <id,id,...> [--artifacts <dir>]
// reads each run's performance-result-* artifacts (downloading the ones <dir> does not hold with `gh run download`)
// and writes the file. A run counts for a measure when the measure passed its budget in it; a run that measured
// it more than once (two cases, or a retried attempt) counts by its slowest passing value.
//   node scripts/ci/performance-recorded-maxima.cjs check
// prints every ceiling above its limit, widest first, and exits 1 when there is one.
//   node scripts/ci/performance-recorded-maxima.cjs lower
// rewrites the "ci" budgets of tests/ci/performance-times.json that are above their limit, and prints each change.
// A budget only moves down: a ceiling at or under its limit, a measure the rule does not judge and the "local"
// contract are left as they are.
//   node scripts/ci/performance-recorded-maxima.cjs report --artifacts <dir> [--summary <file>]
// writes the measures of the run whose artifacts <dir> holds that left TARGET MET, each with its value in the last
// recorded run and its recorded maximum (the Cloud Verification Gate's summary). It only reports and exits 0.
const childProcess = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const timesContract = require('../performance-times-contract.cjs');

const ROOT = path.join(__dirname, '..', '..');
const MAXIMA_PATH = path.join(ROOT, 'tests', 'ci', 'performance-recorded-maxima.json');
const RULES_PATH = path.join(ROOT, 'tests', 'ci', 'performance-limit-rules.json');
const CONTRACT_NAME = 'ci';
const COMMAND = 'node scripts/ci/performance-recorded-maxima.cjs record --runs <id,id,...>';

const readJson = (file) => JSON.parse(fs.readFileSync(file, 'utf8'));
const round = (value) => Math.round(value * 10) / 10;

// Every "ci" time row the performance-result-* artifacts under a directory hold, one per measure and attempt.
function runRows(runDirectory) {
  const results = [];
  if (!fs.existsSync(runDirectory)) return results;
  for (const artifact of fs.readdirSync(runDirectory).filter((name) => name.startsWith('performance-result-')).sort()) {
    const history = path.join(runDirectory, artifact, 'history');
    if (!fs.existsSync(history)) continue;
    for (const report of fs.readdirSync(history)) {
      const runs = path.join(history, report, 'runs');
      if (!fs.existsSync(runs)) continue;
      for (const stamp of fs.readdirSync(runs)) {
        const file = path.join(runs, stamp, 'metrics.json');
        if (!fs.existsSync(file)) continue;
        for (const result of readJson(file).rawMetrics?.benchmarkValidation?.results || []) {
          if (result.contractName === CONTRACT_NAME && result.units === 'ms' && result.metricId && Number.isFinite(result.actual)) results.push(result);
        }
      }
    }
  }
  return results;
}

// The results one run's artifacts hold: [{ metricId, actual }] for every passing "ci" time measure.
function runResults(runDirectory) {
  return runRows(runDirectory).filter((row) => row.passed === true).map(({ metricId, actual }) => ({ metricId, actual }));
}

// The summary section: each measure of a run (runRows) whose slowest attempt left TARGET MET, the furthest over its
// target first, beside its value in the last recorded run and its recorded maximum.
function formatLeftTargetMet(rows, maxima) {
  const heading = '## Measures that left TARGET MET\n\n';
  const measures = new Map();
  for (const row of rows) {
    const measure = measures.get(row.metricId) || { attempts: 0, worst: row };
    measures.set(row.metricId, { attempts: measure.attempts + 1, worst: row.actual > measure.worst.actual ? row : measure.worst });
  }
  if (!measures.size) return `${heading}No measured time in this run.\n`;
  const left = [...measures.values()].filter(({ worst }) => worst.performanceStatus !== 'target-met')
    .sort((a, b) => b.worst.actual / b.worst.targetMaximum - a.worst.actual / a.worst.targetMaximum
      || a.worst.metricId.localeCompare(b.worst.metricId));
  if (!left.length) return `${heading}None: all ${measures.size} measured times met their target.\n`;
  const ms = (value) => `${round(value)} ms`;
  const lastRun = maxima.runs.at(-1);
  return `${[
    `${heading}${left.length} of ${measures.size} measured times are above their target. A target is at most the slowest value of the `
      + 'recorded runs (tests/ci/performance-recorded-maxima.json); the last two columns set this run against them. Report only: '
      + 'a measure over its hard ceiling fails in its own job.',
    '',
    `| measure | this run | status | target | hard ceiling | run ${lastRun} | recorded maximum |`,
    '|---|---|---|---|---|---|---|',
    ...left.map(({ attempts, worst }) => {
      const known = maxima.measures[worst.metricId];
      const status = `${worst.performanceStatus === 'hard-fail' ? 'HARD FAIL' : 'GRACE USED'}${attempts > 1 ? ` (${attempts} attempts)` : ''}`;
      return `| ${worst.metricId} | ${ms(worst.actual)} | ${status} | ${ms(worst.targetMaximum)} | ${ms(worst.hardCeiling)} | `
        + `${!known ? 'not recorded' : known.values[lastRun] === undefined ? 'not counted' : ms(known.values[lastRun])} | `
        + `${known ? ms(known.maximumMs) : 'not recorded'} |`;
    }),
  ].join('\n')}\n`;
}

// resultsByRun: { runId: [{ metricId, actual }] } in the order the runs were given. A rule's excludedRuns leaves a
// measure's values from those runs out (a known regression period).
function maximaFromRuns(resultsByRun, rules) {
  const measures = {};
  for (const [run, results] of Object.entries(resultsByRun)) {
    for (const { metricId, actual } of results) {
      if (rules.excludedRuns?.[metricId]?.runs.includes(run)) continue;
      const values = (measures[metricId] ||= {});
      values[run] = Math.max(values[run] ?? 0, round(actual));
    }
  }
  return Object.fromEntries(Object.keys(measures).sort().map((metricId) => [metricId, {
    values: measures[metricId], maximumMs: Math.max(...Object.values(measures[metricId])),
  }]));
}

// The highest ceiling the rule allows a measure: margin times its recorded maximum, and at least minimumRoomMs
// above that maximum.
function allowedCeilingMs(maximumMs, rules) {
  return Math.ceil(Math.max(maximumMs * rules.margin, maximumMs + rules.minimumRoomMs));
}

// Why the rule does not yet judge a measure (too few runs, or a listed exception), or null when it does.
function unjudged(metricId, measure, rules) {
  if (rules.exceptions?.[metricId]) return rules.exceptions[metricId].reason;
  const runs = Object.keys(measure.values).length;
  return runs < rules.minimumRuns ? `${runs} recorded runs, under ${rules.minimumRuns}` : null;
}

// Every "ci" ceiling above its limit, widest first.
function ceilingErrors(contract, maxima, rules) {
  const errors = [];
  for (const [metricId, measure] of Object.entries(maxima.measures)) {
    const budget = contract[metricId]?.[CONTRACT_NAME];
    if (!budget || unjudged(metricId, measure, rules)) continue;
    const allowed = allowedCeilingMs(measure.maximumMs, rules);
    if (budget.hardCeilingMs > allowed) {
      errors.push({
        metricId, slack: budget.hardCeilingMs / measure.maximumMs,
        message: `${metricId}: ceiling ${budget.hardCeilingMs} ms is above ${allowed} ms `
          + `(recorded maximum ${measure.maximumMs} ms, margin ${rules.margin}, room ${rules.minimumRoomMs} ms)`,
      });
    }
  }
  return errors.sort((left, right) => right.slack - left.slack).map((error) => error.message);
}

// The readable step a target is rounded up to.
const targetStepMs = (maximumMs) => (maximumMs < 100 ? 5 : maximumMs < 1000 ? 10 : 50);

// Today's budget lowered to the rule, or today's budget itself when its ceiling is already within the limit. The
// ceiling becomes the limit; the target becomes the recorded maximum rounded up to a readable step, never above
// today's target; the grace is the rest.
function loweredBudget(today, maximumMs, rules) {
  const hardCeilingMs = allowedCeilingMs(maximumMs, rules);
  if (today.hardCeilingMs <= hardCeilingMs) return today;
  const step = targetStepMs(maximumMs);
  const targetMs = Math.min(today.targetMs, Math.ceil(maximumMs / step) * step);
  return { targetMs, graceMs: hardCeilingMs - targetMs, hardCeilingMs };
}

// The contract file's text with each judged measure's "ci" budget lowered; `changes` lists them.
function lowerContractText(text, maxima, rules) {
  const contract = JSON.parse(text);
  const changes = [];
  let lowered = text;
  for (const [metricId, measure] of Object.entries(maxima.measures)) {
    const today = contract[metricId]?.[CONTRACT_NAME];
    if (!today || unjudged(metricId, measure, rules)) continue;
    const next = loweredBudget(today, measure.maximumMs, rules);
    if (next === today) continue;
    const entryAt = lowered.indexOf(`"${metricId}"`);
    const from = lowered.indexOf(`"${CONTRACT_NAME}":`, entryAt);
    const to = lowered.indexOf('}', from) + 1;
    lowered = `${lowered.slice(0, from)}"${CONTRACT_NAME}": { "targetMs": ${next.targetMs}, "graceMs": ${next.graceMs}, "hardCeilingMs": ${next.hardCeilingMs} }${lowered.slice(to)}`;
    changes.push({ metricId, maximumMs: measure.maximumMs, from: today, to: next });
  }
  return { text: lowered, changes };
}

function record({ runs, artifacts }) {
  const rules = readJson(RULES_PATH);
  const resultsByRun = {};
  for (const run of runs) {
    const directory = path.join(artifacts, run);
    if (!fs.existsSync(directory)) {
      fs.mkdirSync(directory, { recursive: true });
      childProcess.execFileSync('gh', ['run', 'download', run, '--pattern', 'performance-result-*', '--dir', directory], { stdio: 'inherit' });
    }
    resultsByRun[run] = runResults(directory);
    if (!resultsByRun[run].length) throw new Error(`run ${run} holds no passing "${CONTRACT_NAME}" time measure`);
  }
  const payload = {
    purpose: 'The slowest passing value of every measured "ci" time budget in the recorded full runs. Generated; do not edit.',
    command: COMMAND,
    contract: CONTRACT_NAME,
    runs,
    measures: maximaFromRuns(resultsByRun, rules),
  };
  fs.writeFileSync(MAXIMA_PATH, `${JSON.stringify(payload, null, 1)}\n`);
  return payload;
}

function main(argv) {
  const [command, ...rest] = argv;
  const option = (name) => (rest.includes(name) ? rest[rest.indexOf(name) + 1] : null);
  if (command === 'record') {
    const runs = String(option('--runs') || '').split(',').map((run) => run.trim()).filter(Boolean);
    if (!runs.length) throw new Error(`usage: ${COMMAND} [--artifacts <dir>]`);
    const payload = record({ runs, artifacts: option('--artifacts') || fs.mkdtempSync(path.join(os.tmpdir(), 'performance-maxima-')) });
    console.log(`${Object.keys(payload.measures).length} measures from ${runs.length} runs written to ${path.relative(ROOT, MAXIMA_PATH)}`);
    return 0;
  }
  if (command === 'check') {
    const errors = ceilingErrors(timesContract.loadPerformanceTimesContract(), readJson(MAXIMA_PATH), readJson(RULES_PATH));
    for (const error of errors) console.error(error);
    console.log(errors.length ? `${errors.length} ceilings are above their limit` : 'every judged ceiling is within its limit');
    return errors.length ? 1 : 0;
  }
  if (command === 'lower') {
    const contractPath = path.join(ROOT, 'tests', 'ci', 'performance-times.json');
    const { text, changes } = lowerContractText(fs.readFileSync(contractPath, 'utf8'), readJson(MAXIMA_PATH), readJson(RULES_PATH));
    fs.writeFileSync(contractPath, text);
    for (const { metricId, maximumMs, from, to } of changes) {
      console.log(`${metricId}: maximum ${maximumMs} ms; ${from.targetMs}/${from.graceMs}/${from.hardCeilingMs} -> ${to.targetMs}/${to.graceMs}/${to.hardCeilingMs}`);
    }
    console.log(`${changes.length} "ci" budgets lowered`);
    return 0;
  }
  if (command === 'report') {
    const text = formatLeftTargetMet(runRows(option('--artifacts')), readJson(MAXIMA_PATH));
    if (option('--summary')) fs.appendFileSync(option('--summary'), `\n${text}`, 'utf8');
    else process.stdout.write(text);
    return 0;
  }
  throw new Error('usage: performance-recorded-maxima.cjs record|check|lower|report');
}

if (require.main === module) process.exitCode = main(process.argv.slice(2));

module.exports = {
  MAXIMA_PATH, RULES_PATH, allowedCeilingMs, ceilingErrors, formatLeftTargetMet, lowerContractText, loweredBudget, maximaFromRuns,
  runResults, runRows, unjudged,
};
