'use strict';

// The recorded maxima of the measured performance budgets (tests/ci/performance-recorded-maxima.json) and the rule
// that ties each hard ceiling to them (tests/ci/performance-limit-rules.json): a ceiling is at most `margin` times
// the slowest value of its measure in the recorded runs, so it comes down when the app gets faster. The rule judges
// a measure with enough recorded runs and no listed exception; the others keep the ceiling they have.
//
// The maxima file is generated, never typed. This script is its source:
//   node scripts/ci/performance-recorded-maxima.cjs record --runs <id,id,...> [--artifacts <dir>]
// reads each run's performance-result-* artifacts (downloading the ones <dir> does not hold with `gh run download`)
// and writes the file. A run counts for a measure when the measure passed its budget in it; a run that measured
// it more than once (two cases, or a retried attempt) counts by its slowest passing value. Only a full run of main
// is recorded: a push to main, or a pull request's run whose head is on main (read against origin/main, so fetch
// first), holding every measure the runs before it held unless the rules name the absence (absentMeasures). The
// file keeps each run's event, head and measure count, and a push's branch (runFacts). Of the runs given, the newest `windowRuns`
// count and the others are left out, so a value from before a speed-up does not hold a limit wide for good. A measure
// the rules name in speedUps counts only the runs whose head contains the named commit; the others are kept beside it.
// record also lists each measure whose newest runs are all clearly under its older ones: a speed-up nobody named.
// The rule does not read a run's tier: a run that holds every measure on a head that is on main is a complete
// performance run of main's code, whatever pipeline tier produced it.
//   node scripts/ci/performance-recorded-maxima.cjs check
// prints every ceiling above its limit, widest first, and exits 1 when there is one.
//   node scripts/ci/performance-recorded-maxima.cjs lower
// rewrites the "ci" budgets of tests/ci/performance-times.json that are above their limit, and prints each change.
// A budget only moves down: a ceiling at or under its limit, a measure the rule does not judge and the "local"
// contract are left as they are. The "ci" byte ceilings (tests/ci/performance-byte-ceilings.json) follow the same
// rule without the minimum room: record keeps each byte measure's largest passing value, check judges the file, and
// lower writes it (scripts/performance-byte-ceilings.cjs says how a benchmark reads it).
//   node scripts/ci/performance-recorded-maxima.cjs replay
// prints every recorded value judged by today's "ci" budgets: how many are over a hard ceiling (none, unless a
// ceiling was set under a value the app produced) and which measures are in grace in more than three of their runs.
// Then leave-one-out: each recorded value judged by the limit the other runs give its measure, for the committed
// margin and room and their neighbours. That count is how often runner variation alone would break a ceiling.
//   node scripts/ci/performance-recorded-maxima.cjs report --artifacts <dir> [--summary <file>]
// writes the measures of the run whose artifacts <dir> holds that left TARGET MET, each with its value in the last
// recorded run and its recorded maximum (the Cloud Verification Gate's summary). It only reports and exits 0.
//   node scripts/ci/performance-recorded-maxima.cjs limits [--summary <file>]
// writes every "ci" limit beside the slowest (or largest) value that counts for it, widest first, and marks each one
// above what the rule allows, with the reason when the rule does not lower it. It only reports and exits 0.
const childProcess = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const { BYTE_CEILINGS_PATH } = require('../performance-byte-ceilings.cjs');
const timesContract = require('../performance-times-contract.cjs');
const { underTodaysNames } = require('./performance-measure-names.cjs');

const ROOT = path.join(__dirname, '..', '..');
const MAXIMA_PATH = path.join(ROOT, 'tests', 'ci', 'performance-recorded-maxima.json');
const RULES_PATH = path.join(ROOT, 'tests', 'ci', 'performance-limit-rules.json');
const CONTRACT_NAME = 'ci';
const COMMAND = 'node scripts/ci/performance-recorded-maxima.cjs record --runs <id,id,...>';
const METHOD_CHANGED_CHECKPOINT_KEY = 'measure-method-changed';
// A measure a run takes and nothing judges yet: a timing checkpoint under this key whose details name the measure
// (metricId). It is recorded like a row; once it has the runs the rules ask for, having no ceiling is an error.
const RECORDED_MEASURE_CHECKPOINT_KEY = 'recorded-measure';

const readJson = (file) => JSON.parse(fs.readFileSync(file, 'utf8'));
const round = (value) => Math.round(value * 10) / 10;

// Every "ci" result the performance-result-* artifacts under a directory hold, one per measure and attempt, each with
// the report it belongs to and under the name its measure has today.
function runReportResults(runDirectory, renamed = readJson(RULES_PATH).renamedMeasures) {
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
        const metrics = underTodaysNames(readJson(file), renamed);
        // The measures this report says it took another way than before (its measure-method-changed checkpoint).
        const newMethodKeys = new Set((metrics.timingCheckpoints || [])
          .filter((checkpoint) => checkpoint.key === METHOD_CHANGED_CHECKPOINT_KEY)
          .flatMap((checkpoint) => checkpoint.details?.measures || []));
        for (const result of metrics.rawMetrics?.benchmarkValidation?.results || []) {
          if (result.contractName === CONTRACT_NAME && Number.isFinite(result.actual)) {
            results.push({ ...result, report, newMethod: newMethodKeys.has(result.key) });
          }
        }
        for (const checkpoint of metrics.timingCheckpoints || []) {
          if (checkpoint.key === RECORDED_MEASURE_CHECKPOINT_KEY && checkpoint.details?.metricId && Number.isFinite(checkpoint.timingMs)) {
            results.push({ metricId: checkpoint.details.metricId, actual: checkpoint.timingMs, report, newMethod: false, recordedOnly: true });
          }
        }
      }
    }
  }
  return results;
}

// The machine samples a run's performance jobs took as each target's turn began and after its cases (ci-job.json beside
// each result): { job: { model, targets: { target: { before, after } } } }. Kept with the run; nothing is judged or
// scaled by them.
function runMachines(runDirectory) {
  const machines = {};
  if (!fs.existsSync(runDirectory)) return machines;
  const figures = (taken) => (taken ? {
    hashMs: taken.hashMs, loopMs: taken.loopMs, hashSpreadMs: taken.hashSpreadMs, loopSpreadMs: taken.loopSpreadMs,
  } : null);
  for (const artifact of fs.readdirSync(runDirectory).filter((name) => name.startsWith('performance-result-')).sort()) {
    const file = path.join(runDirectory, artifact, 'ci-job.json');
    if (!fs.existsSync(file)) continue;
    const { target, shard, machine } = readJson(file);
    if (!machine?.before && !machine?.after) continue;
    const job = (machines[shard] ||= { model: (machine.before || machine.after).model, targets: {} });
    job.targets[target] = { before: figures(machine.before), after: figures(machine.after) };
  }
  return machines;
}

// The time rows among them.
function runRows(runDirectory, renamed) {
  return runReportResults(runDirectory, renamed).filter((result) => result.units === 'ms' && result.metricId);
}

// Every time over its ceiling, whatever a later attempt of the same run took: a passing value alone would hide it.
function failedAttempts(rowsByRun) {
  return Object.entries(rowsByRun).flatMap(([run, rows]) => rows.filter((row) => row.passed !== true)
    .map(({ metricId, actual, hardCeiling }) => ({ run, metricId, valueMs: round(actual), hardCeilingMs: hardCeiling })));
}

// The passing byte rows among them: [{ report, key, actual }]. A byte row names no measure, only its report and key.
function runByteResults(runDirectory) {
  return runReportResults(runDirectory).filter((result) => result.units === 'bytes' && result.passed === true)
    .map(({ report, key, actual }) => ({ report, key, actual }));
}

// The results one run's artifacts hold: [{ metricId, actual, newMethod }] for every passing "ci" time measure, and
// the measures the run only recorded (recordedOnly).
function runResults(runDirectory, renamed) {
  return [
    ...runRows(runDirectory, renamed).filter((row) => row.passed === true)
      .map(({ metricId, actual, newMethod }) => ({ metricId, actual, newMethod })),
    ...runReportResults(runDirectory, renamed).filter((result) => result.recordedOnly)
      .map(({ metricId, actual, newMethod }) => ({ metricId, actual, newMethod, recordedOnly: true })),
  ];
}

// The summary section: each measure of a run (runRows) whose slowest attempt left TARGET MET, the furthest over its
// target first, beside its value in the last recorded run and its recorded maximum.
function formatLeftTargetMet(rows, maxima, watchList = {}) {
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
    `${heading}${left.length} of ${measures.size} measured times are above their target. Compared with run ${lastRun}, the last of the `
      + `${maxima.runs.length} recorded runs (tests/ci/performance-recorded-maxima.json), and with the slowest value in all of them; `
      + 'a target is about that slowest value. Report only: a measure over its hard ceiling fails in its own job.',
    '',
    `| measure | this run | status | target | hard ceiling | run ${lastRun} | recorded maximum |`,
    '|---|---|---|---|---|---|---|',
    ...left.map(({ attempts, worst }) => {
      const known = maxima.measures[worst.metricId];
      const status = `${worst.performanceStatus === 'hard-fail' ? 'HARD FAIL' : 'GRACE USED'}${attempts > 1 ? ` (${attempts} attempts)` : ''}`;
      return `| ${worst.metricId}${watchList[worst.metricId] ? ` (watched: ${watchList[worst.metricId]})` : ''} | ${ms(worst.actual)} | ${status} | ${ms(worst.targetMaximum)} | ${ms(worst.hardCeiling)} | `
        + `${!known ? 'not recorded' : known.values[lastRun] === undefined ? 'not counted' : ms(known.values[lastRun])} | `
        + `${known?.maximumMs == null ? 'not recorded' : ms(known.maximumMs)} |`;
    }),
  ].join('\n')}\n`;
}

// The newest `windowRuns` of the given runs, oldest first (a run id grows with time), and the ones left out.
function windowOfRuns(given, rules) {
  const sorted = [...new Set(given)].sort((a, b) => Number(a) - Number(b));
  return { runs: sorted.slice(-rules.windowRuns), dropped: sorted.slice(0, -rules.windowRuns) };
}

// The commit a measure is counted from: the clock that ends at the page's frame, for a measure whose clock could end
// late before it, or a named speed-up.
function countedFrom(metricId, rules) {
  return rules.frameClock?.ids.includes(metricId) ? rules.frameClock : rules.speedUps?.[metricId];
}

// Keeps the values from before that commit apart from the ones that count. `everyMeasure` is a commit that every
// measure is counted from besides its own.
function valueSplitter(rules, contains, everyMeasure) {
  const before = {};
  return {
    // Where a run's value belongs when its head does not contain the measure's commit; null when it counts.
    valuesBefore(metricId, run) {
      const commits = [countedFrom(metricId, rules), everyMeasure].filter(Boolean).map((from) => from.commit);
      return commits.every((commit) => contains(run, commit)) ? null : (before[metricId] ||= {});
    },
    metricIds: () => Object.keys(before),
    fields: (metricId) => ({
      ...(countedFrom(metricId, rules) ? { countedFrom: countedFrom(metricId, rules).commit } : {}),
      ...(before[metricId] ? { valuesBefore: before[metricId] } : {}),
    }),
  };
}

// resultsByRun: { runId: [{ metricId, actual }] } in the order the runs were given. A rule's excludedRuns leaves a
// measure's values from those runs out (a known regression period). A rule's methodChanges names a measure that is
// now taken another way: a value counts only when its own run says it was taken the new way (newMethod); every
// other value is kept beside the measure (valuesBeforeMethodChange) and counts for nothing, so the measure starts
// a new history and has no maximum until such a run records one. A rule's speedUps names the commit that made a measure
// faster, and frameClock the commit whose clock ends at the page's frame, for the measures whose clock could end late
// before it: a value counts only when its run's head contains the commit (contains(run, commit)), the others are kept
// beside the measure (valuesBefore). timeValuesFrom does the same for every time measure at once: the commit from which
// all of them are taken under other conditions. Byte measures do not depend on it.
function maximaFromRuns(resultsByRun, rules, contains) {
  const measures = {};
  const before = {};
  const speedUps = valueSplitter(rules, contains, rules.timeValuesFrom);
  const recordedOnly = new Set();
  for (const [run, results] of Object.entries(resultsByRun)) {
    for (const { metricId, actual, newMethod, recordedOnly: unjudgedInItsRun } of results) {
      if (unjudgedInItsRun) recordedOnly.add(metricId);
      if (rules.excludedRuns?.[metricId]?.runs.includes(run)) continue;
      const values = rules.methodChanges?.[metricId] && !newMethod
        ? (before[metricId] ||= {})
        : speedUps.valuesBefore(metricId, run) || (measures[metricId] ||= {});
      values[run] = Math.max(values[run] ?? 0, round(actual));
    }
  }
  return Object.fromEntries([...new Set([...Object.keys(measures), ...Object.keys(before), ...speedUps.metricIds()])].sort().map((metricId) => {
    const values = measures[metricId] || {};
    return [metricId, {
      values,
      maximumMs: Object.keys(values).length ? Math.max(...Object.values(values)) : null,
      ...(before[metricId] ? { valuesBeforeMethodChange: before[metricId] } : {}),
      ...speedUps.fields(metricId),
      ...(recordedOnly.has(metricId) ? { recordedOnly: true } : {}),
    }];
  }));
}

// byteResultsByRun: { runId: [{ report, key, actual }] }. A byte measure is named after its benchmark, which the
// rules give for its report (byteReports); other reports' byte rows are not benchmark ceilings and are left out.
function byteMaximaFromRuns(byteResultsByRun, rules, contains) {
  const measures = {};
  const speedUps = valueSplitter(rules, contains);
  for (const [run, results] of Object.entries(byteResultsByRun)) {
    for (const { report, key, actual } of results) {
      if (!rules.byteReports[report]) continue;
      const metricId = `${rules.byteReports[report]}.${key}`;
      const values = speedUps.valuesBefore(metricId, run) || (measures[metricId] ||= {});
      values[run] = Math.max(values[run] ?? 0, actual);
    }
  }
  return Object.fromEntries([...new Set([...Object.keys(measures), ...speedUps.metricIds()])].sort().map((metricId) => {
    const values = measures[metricId] || {};
    return [metricId, {
      values, maximumBytes: Object.keys(values).length ? Math.max(...Object.values(values)) : null, ...speedUps.fields(metricId),
    }];
  }));
}

const allowedCeilingBytes = (maximumBytes, rules) => Math.ceil(maximumBytes * rules.margin);
const judgedByteMeasures = (maxima, rules) => Object.entries(maxima.byteMeasures)
  .filter(([, measure]) => Object.keys(measure.values).length >= rules.minimumRuns);

// Every "ci" byte ceiling above its limit, every judged byte measure without one, and every ceiling without a measure.
function byteCeilingErrors(ceilings, maxima, rules) {
  const errors = [];
  for (const [metricId, measure] of judgedByteMeasures(maxima, rules)) {
    const allowed = allowedCeilingBytes(measure.maximumBytes, rules);
    if (ceilings[metricId] === undefined) {
      errors.push(`${metricId}: no "${CONTRACT_NAME}" ceiling, though ${Object.keys(measure.values).length} runs recorded it (at most ${allowed} bytes)`);
    } else if (ceilings[metricId] > allowed) {
      errors.push(`${metricId}: its "${CONTRACT_NAME}" ceiling of ${ceilings[metricId]} bytes is above ${allowed}, ${rules.margin} times its recorded maximum of ${measure.maximumBytes}`);
    }
  }
  for (const metricId of Object.keys(ceilings).filter((id) => !maxima.byteMeasures[id])) {
    errors.push(`${metricId}: a "${CONTRACT_NAME}" ceiling for a measure no recorded run holds`);
  }
  return errors;
}

// The ceilings file's content: each judged byte measure at its limit, or at today's ceiling when that is lower. A
// recorded measure without the runs to judge it keeps today's.
function loweredByteCeilings(today, maxima, rules) {
  const judged = new Set(judgedByteMeasures(maxima, rules).map(([metricId]) => metricId));
  return Object.fromEntries(Object.entries(maxima.byteMeasures)
    .filter(([metricId]) => judged.has(metricId) || today[metricId] !== undefined)
    .map(([metricId, measure]) => [metricId, judged.has(metricId)
      ? Math.min(today[metricId] ?? Infinity, allowedCeilingBytes(measure.maximumBytes, rules)) : today[metricId]]));
}

// The highest ceiling the rule allows a measure: margin times its recorded maximum, and at least minimumRoomMs
// above that maximum.
function allowedCeilingMs(maximumMs, rules) {
  return Math.ceil(Math.max(maximumMs * rules.margin, maximumMs + rules.minimumRoomMs));
}

// Why the rule does not yet judge a measure (too few runs, a listed exception, or a measure held from lowering by
// name), or null when it does.
function unjudged(metricId, measure, rules) {
  if (rules.exceptions?.[metricId]) return rules.exceptions[metricId].reason;
  for (const hold of [rules.heldFromLowering, rules.waitingForCoverReads]) {
    if (hold?.ids.includes(metricId)) return hold.reason;
  }
  const runs = Object.keys(measure.values).length;
  if (runs >= rules.minimumRuns) return null;
  const from = countedFrom(metricId, rules) || (measure.valuesBefore && rules.timeValuesFrom);
  if (from) {
    const missing = rules.minimumRuns - runs;
    return `waiting for ${missing} more run${missing === 1 ? '' : 's'} that contain${missing === 1 ? 's' : ''} ${from.commit.slice(0, 12)}: ${from.reason}`;
  }
  const changed = rules.methodChanges?.[metricId];
  return changed
    ? `${runs} recorded runs since its measuring method changed, under ${rules.minimumRuns}: ${changed.reason}`
    : `${runs} recorded runs, under ${rules.minimumRuns}`;
}

// Every "ci" ceiling above its limit, widest first.
function ceilingErrors(contract, maxima, rules) {
  const errors = [];
  for (const [metricId, measure] of Object.entries(maxima.measures)) {
    const budget = contract[metricId]?.[CONTRACT_NAME];
    if (!budget && measure.recordedOnly && !unjudged(metricId, measure, rules)) {
      errors.push({
        metricId, slack: Infinity,
        message: `${metricId}: ${Object.keys(measure.values).length} recorded runs and no "${CONTRACT_NAME}" ceiling: make it a judged row with a ceiling `
          + `of at most ${allowedCeilingMs(measure.maximumMs, rules)} ms (recorded maximum ${measure.maximumMs} ms, margin ${rules.margin}, room ${rules.minimumRoomMs} ms)`,
      });
    }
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

// Every recorded value judged by the "ci" budget of its measure: one row a measure that has one.
function replayRecorded(contract, maxima) {
  return Object.entries(maxima.measures).filter(([metricId]) => contract[metricId]?.[CONTRACT_NAME]).map(([metricId, measure]) => {
    const { targetMs, hardCeilingMs } = contract[metricId][CONTRACT_NAME];
    const values = Object.values(measure.values);
    return {
      metricId, runs: values.length, hardFails: values.filter((value) => value > hardCeilingMs).length,
      inGrace: values.filter((value) => value > targetMs && value <= hardCeilingMs).length,
      targetMs, hardCeilingMs, maximumMs: measure.maximumMs,
    };
  });
}

function formatReplay(rows, maxima, graceRuns = 3) {
  const sum = (field) => rows.reduce((total, row) => total + row[field], 0);
  const table = (title, chosen) => (chosen.length ? [
    `${title}:`, '',
    '| measure | runs | over ceiling | in grace | target | hard ceiling | recorded maximum |',
    '|---|---|---|---|---|---|---|',
    ...chosen.map((row) => `| ${row.metricId} | ${row.runs} | ${row.hardFails} | ${row.inGrace} | ${row.targetMs} ms | ${row.hardCeilingMs} ms | ${row.maximumMs} ms |`),
    '',
  ] : [`${title}: none.`, '']);
  return `${[
    `## The recorded runs replayed against the "${CONTRACT_NAME}" budgets`, '',
    `${maxima.runs.length} recorded runs, ${rows.length} measures, ${sum('runs')} values: ${sum('hardFails')} over a hard ceiling, ${sum('inGrace')} in grace.`, '',
    ...table('Over a hard ceiling', rows.filter((row) => row.hardFails > 0)),
    ...table(`In grace in more than ${graceRuns} of its runs`, rows.filter((row) => row.inGrace > graceRuns).sort((a, b) => b.inGrace - a.inGrace || a.metricId.localeCompare(b.metricId))),
  ].join('\n')}`;
}

// Each judged measure's recorded values against the limit made from its other runs.
function leaveOneOut(maxima, rules) {
  const failures = [];
  let values = 0;
  for (const [metricId, measure] of Object.entries(maxima.measures)) {
    const entries = Object.entries(measure.values);
    if (unjudged(metricId, measure, rules)) continue;
    for (const [run, value] of entries) {
      const limit = allowedCeilingMs(Math.max(...entries.filter(([other]) => other !== run).map(([, other]) => other)), rules);
      values += 1;
      if (value > limit) failures.push({ metricId, run, value, limit });
    }
  }
  return { values, failures };
}

function formatLeaveOneOut(maxima, rules) {
  const mark = (value, committed, unit) => `${value}${unit}${value === committed ? ' (committed)' : ''}`;
  const pairs = [...new Set([rules.margin, 1.5, 2])].sort().flatMap((margin) => [...new Set([rules.minimumRoomMs, 50, 100])]
    .sort((a, b) => a - b).map((minimumRoomMs) => ({ margin, minimumRoomMs })));
  const committed = leaveOneOut(maxima, rules).failures;
  return `${[
    '## Leave-one-out: each recorded value against the limit from the other runs', '',
    '| margin | minimum room | values over their limit | runs hit | of values |',
    '|---|---|---|---|---|',
    ...pairs.map((pair) => {
      const { values, failures } = leaveOneOut(maxima, { ...rules, ...pair });
      return `| ${mark(pair.margin, rules.margin, '')} | ${mark(pair.minimumRoomMs, rules.minimumRoomMs, ' ms')} | ${failures.length} | `
        + `${new Set(failures.map((failure) => failure.run)).size} of ${maxima.runs.length} | ${values} |`;
    }),
    '',
    ...(committed.length ? [
      'Over their limit at the committed rule:', '',
      '| measure | run | value | limit from the other runs |',
      '|---|---|---|---|',
      ...committed.map((failure) => `| ${failure.metricId} | ${failure.run} | ${failure.value} ms | ${failure.limit} ms |`),
      '',
    ] : ['Over their limit at the committed rule: none.', '']),
  ].join('\n')}`;
}

// Every limit of the contract and of the byte ceilings beside the slowest (largest) value that counts for it, widest
// first; `wide` when it is above what the rule allows, `note` when the rule does not judge it.
function limitRows(contract, byteCeilings, maxima, rules) {
  const row = (metricId, unit, ceiling, measure, maximum, allowed) => (maximum == null
    ? { metricId, unit, ceiling, maximum: null, ratio: null, allowed: null, wide: false, note: (measure && unjudged(metricId, measure, rules)) || 'no recorded value counts for it' }
    : { metricId, unit, ceiling, maximum, ratio: Math.round((ceiling / maximum) * 100) / 100, allowed: allowed(maximum, rules), wide: ceiling > allowed(maximum, rules), note: unjudged(metricId, measure, rules) });
  return [
    ...Object.entries(contract).filter(([, budgets]) => budgets[CONTRACT_NAME]).map(([metricId, budgets]) => row(
      metricId, 'ms', budgets[CONTRACT_NAME].hardCeilingMs, maxima.measures[metricId], maxima.measures[metricId]?.maximumMs, allowedCeilingMs)),
    ...Object.entries(byteCeilings).map(([metricId, ceiling]) => row(
      metricId, 'bytes', ceiling, maxima.byteMeasures[metricId], maxima.byteMeasures[metricId]?.maximumBytes, allowedCeilingBytes)),
  ].sort((a, b) => (b.maximum ? b.ceiling / b.maximum : 0) - (a.maximum ? a.ceiling / a.maximum : 0) || a.metricId.localeCompare(b.metricId));
}

function formatLimits(rows, maxima) {
  const wide = rows.filter((row) => row.wide).length;
  const without = rows.filter((row) => row.maximum === null).length;
  const cell = (text) => (text === null ? '|' : ` ${text} |`);
  const amount = (value, unit) => (value === null ? null : `${value} ${unit}`);
  return [
    '## Limits beside the slowest recorded value', '',
    `${rows.length} limits, ${maxima.runs.length} recorded runs (${maxima.runs[0]} to ${maxima.runs.at(-1)}). ${wide} ${wide === 1 ? 'is' : 'are'} above the rule (marked), `
      + `${without} ${without === 1 ? 'has' : 'have'} no recorded value. Report only.`, '',
    '| | measure | slowest | limit | ratio | the rule allows | why it is not lowered |',
    '|---|---|---|---|---|---|---|',
    ...rows.map((row) => `|${[row.wide ? 'WIDE' : null, row.metricId, amount(row.maximum, row.unit), amount(row.ceiling, row.unit), row.ratio,
      amount(row.allowed, row.unit), row.note].map((text) => cell(text).replace(/^\|$/u, ' |')).join('')}`),
    '',
  ].join('\n');
}

// A measure is clearly faster when the slowest of its newest runs is at least a tenth under the fastest of its older
// ones; three older runs at the least, so one odd run is not a "before".
const CLEARLY_UNDER = 0.9;
const MINIMUM_OLDER_RUNS = 3;

// Every measure whose newest `minimumRuns` counted runs are all clearly under all its older ones and whose limit would
// come down if only they counted, with the two heads the change lies between.
function unannouncedSpeedUps(contract, byteCeilings, maxima, rules) {
  const found = (metricId, unit, measure, ceiling, allowed) => {
    const runs = maxima.runs.filter((run) => run in measure.values);
    const newest = runs.slice(-rules.minimumRuns);
    const older = runs.slice(0, -rules.minimumRuns);
    if (ceiling === undefined || older.length < MINIMUM_OLDER_RUNS) return [];
    const newestMaximum = Math.max(...newest.map((run) => measure.values[run]));
    const olderMinimum = Math.min(...older.map((run) => measure.values[run]));
    const wouldBe = allowed(newestMaximum, rules);
    if (newestMaximum > olderMinimum * CLEARLY_UNDER || wouldBe >= ceiling) return [];
    return [{ metricId, unit, olderMinimum, newestMaximum, ceiling, wouldBe, after: maxima.runFacts[older.at(-1)].headSha,
      firstRun: newest[0], firstHead: maxima.runFacts[newest[0]].headSha }];
  };
  return [
    ...Object.entries(maxima.measures).flatMap(([id, measure]) => found(id, 'ms', measure, contract[id]?.[CONTRACT_NAME]?.hardCeilingMs, allowedCeilingMs)),
    ...Object.entries(maxima.byteMeasures).flatMap(([id, measure]) => found(id, 'bytes', measure, byteCeilings[id], allowedCeilingBytes)),
  ];
}

function formatUnannouncedSpeedUps(found) {
  if (!found.length) return 'No measure became clearly faster or smaller in its newest runs.\n';
  return [
    `${found.length} measure${found.length === 1 ? '' : 's'} became clearly faster or smaller in ${found.length === 1 ? 'its' : 'their'} newest runs. `
      + 'If that is a real change, name its commit in speedUps (tests/ci/performance-limit-rules.json) and record again:',
    ...found.map((entry) => `${entry.metricId}: at least ${entry.olderMinimum} ${entry.unit} before, at most ${entry.newestMaximum} ${entry.unit} since run ${entry.firstRun}; `
      + `its limit would go from ${entry.ceiling} to ${entry.wouldBe} ${entry.unit}; the change is after ${entry.after.slice(0, 12)}, up to ${entry.firstHead.slice(0, 12)}`),
    '',
  ].join('\n');
}

// Why a run may not be recorded, or null: the recorded runs are full runs of main.
function runRefusal(facts) {
  if (!facts) return 'its event, branch and head are not recorded';
  if (facts.event === 'push') return facts.headBranch === 'main' ? null : `a push to ${facts.headBranch}, not to main`;
  if (facts.event === 'pull_request') return facts.onMain ? null : 'a pull request run whose head is not on main';
  return `a ${facts.event} run`;
}

// Every reason the recorded file may not stand as it is: a run that may not be recorded, and a run that lacks a
// measure an earlier run holds (a partial run) where the rules do not name the absence.
function recordedRunErrors(maxima, rules) {
  const errors = [];
  const seen = new Set();
  for (const run of maxima.runs) {
    const refusal = runRefusal(maxima.runFacts?.[run]);
    if (refusal) errors.push(`run ${run} may not be recorded: ${refusal}`);
    const held = Object.entries(maxima.measures).filter(([metricId, measure]) => run in measure.values
      || run in (measure.valuesBeforeMethodChange || {}) || run in (measure.valuesBefore || {}) || rules.excludedRuns?.[metricId]?.runs.includes(run))
      .map(([metricId]) => metricId);
    const named = rules.absentMeasures?.[run]?.measures || [];
    for (const metricId of [...seen].filter((id) => !held.includes(id) && !named.includes(id)).sort()) {
      errors.push(`run ${run} lacks ${metricId}, which an earlier recorded run holds: a partial run is not recorded `
        + '(name the absence in absentMeasures with its reason, or leave the run out)');
    }
    for (const metricId of held) seen.add(metricId);
  }
  // A file recorded before the rule was made says nothing of it, and holds only runs from before it.
  if (maxima.timeValuesFrom && maxima.timeValuesFrom !== rules.timeValuesFrom?.commit) {
    errors.push(`the recorded file separates the time values at ${maxima.timeValuesFrom}, not where the rules do: record the runs again`);
  }
  for (const metricId of new Set([...Object.keys(rules.speedUps || {}), ...(rules.frameClock?.ids || [])])) {
    const { commit } = countedFrom(metricId, rules);
    const measure = maxima.measures[metricId] || maxima.byteMeasures[metricId];
    if (measure && measure.countedFrom !== commit) {
      errors.push(`${metricId}: the recorded file does not separate the runs before ${commit}: record the runs again`);
    }
  }
  return errors;
}

// One run's event, branch and head as GitHub gives them, and whether that head is on main (origin/main here).
function readRunFacts(run) {
  const { event, headBranch, headSha } = JSON.parse(childProcess.execFileSync('gh', ['run', 'view', run, '--json', 'event,headBranch,headSha'], { encoding: 'utf8' }));
  const onMain = childProcess.spawnSync('git', ['merge-base', '--is-ancestor', headSha, 'origin/main'], { cwd: ROOT }).status === 0;
  // Only a push is judged by its branch.
  return { event, ...(event === 'push' && { headBranch }), headSha, onMain };
}

// Whether a run's head contains a commit. A commit this clone does not hold is an error, not a "no".
function headContains(commit, headSha) {
  const { status } = childProcess.spawnSync('git', ['merge-base', '--is-ancestor', commit, headSha], { cwd: ROOT });
  if (status !== 0 && status !== 1) throw new Error(`git cannot say whether ${headSha} contains ${commit}: fetch both first`);
  return status === 0;
}

function record({ runs: given, artifacts }) {
  const rules = readJson(RULES_PATH);
  const { runs, dropped } = windowOfRuns(given, rules);
  if (dropped.length) console.log(`left out, older than the newest ${rules.windowRuns} runs: ${dropped.join(', ')}`);
  const runFacts = {};
  const resultsByRun = {};
  const byteResultsByRun = {};
  const rowsByRun = {};
  for (const run of runs) {
    const directory = path.join(artifacts, run);
    if (!fs.existsSync(directory)) {
      fs.mkdirSync(directory, { recursive: true });
      childProcess.execFileSync('gh', ['run', 'download', run, '--pattern', 'performance-result-*', '--dir', directory], { stdio: 'inherit' });
    }
    resultsByRun[run] = runResults(directory);
    rowsByRun[run] = runRows(directory);
    byteResultsByRun[run] = runByteResults(directory);
    if (!resultsByRun[run].length) throw new Error(`run ${run} holds no passing "${CONTRACT_NAME}" time measure`);
    runFacts[run] = { ...readRunFacts(run), measures: new Set(resultsByRun[run].map((result) => result.metricId)).size };
    const machines = runMachines(directory);
    if (Object.keys(machines).length) runFacts[run].machines = machines;
  }
  // Asked of git once for each commit and run, not once for each value.
  const answers = new Map();
  const contains = (run, commit) => {
    const asked = `${run} ${commit}`;
    if (!answers.has(asked)) answers.set(asked, headContains(commit, runFacts[run].headSha));
    return answers.get(asked);
  };
  const payload = {
    purpose: 'The slowest passing value of every measured "ci" time budget, and the largest of every benchmark byte measure, in the recorded full runs. Generated; do not edit.',
    command: COMMAND,
    contract: CONTRACT_NAME,
    ...(rules.timeValuesFrom && { timeValuesFrom: rules.timeValuesFrom.commit }),
    runs,
    runFacts,
    failedAttempts: failedAttempts(rowsByRun),
    measures: maximaFromRuns(resultsByRun, rules, contains),
    byteMeasures: byteMaximaFromRuns(byteResultsByRun, rules, contains),
  };
  const errors = recordedRunErrors(payload, rules);
  if (errors.length) throw new Error(`nothing written:\n${errors.join('\n')}`);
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
    console.log(`${Object.keys(payload.measures).length} measures from ${payload.runs.length} runs written to ${path.relative(ROOT, MAXIMA_PATH)}`);
    for (const failed of payload.failedAttempts) {
      console.log(`failed attempt: ${failed.metricId} took ${failed.valueMs} ms in run ${failed.run}, over its ceiling of ${failed.hardCeilingMs} ms`);
    }
    process.stdout.write(formatUnannouncedSpeedUps(unannouncedSpeedUps(
      timesContract.loadPerformanceTimesContract(), readJson(BYTE_CEILINGS_PATH).ceilings, payload, readJson(RULES_PATH))));
    return 0;
  }
  if (command === 'check') {
    const errors = [
      ...recordedRunErrors(readJson(MAXIMA_PATH), readJson(RULES_PATH)),
      ...ceilingErrors(timesContract.loadPerformanceTimesContract(), readJson(MAXIMA_PATH), readJson(RULES_PATH)),
      ...byteCeilingErrors(readJson(BYTE_CEILINGS_PATH).ceilings, readJson(MAXIMA_PATH), readJson(RULES_PATH)),
    ];
    for (const error of errors) console.error(error);
    console.log(errors.length ? `${errors.length} errors: a ceiling above its limit, or a run that may not be recorded` : 'every judged ceiling is within its limit');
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
    const today = fs.existsSync(BYTE_CEILINGS_PATH) ? readJson(BYTE_CEILINGS_PATH).ceilings : {};
    const ceilings = loweredByteCeilings(today, readJson(MAXIMA_PATH), readJson(RULES_PATH));
    fs.writeFileSync(BYTE_CEILINGS_PATH, `${JSON.stringify({
      purpose: 'The "ci" contract\'s byte ceilings of the benchmarks: at most the rules\' margin times each measure\'s recorded maximum (tests/ci/performance-recorded-maxima.json). problematicResponseBytes follows the fixture: a fixture release that grows it past its ceiling needs the runs recorded again. Generated; do not edit.',
      command: 'node scripts/ci/performance-recorded-maxima.cjs lower',
      contract: CONTRACT_NAME,
      ceilings,
    }, null, 1)}\n`);
    for (const [metricId, ceiling] of Object.entries(ceilings)) {
      if (ceiling !== today[metricId]) console.log(`${metricId}: byte ceiling ${today[metricId] ?? 'none'} -> ${ceiling}`);
    }
    return 0;
  }
  if (command === 'replay') {
    const maxima = readJson(MAXIMA_PATH);
    process.stdout.write(formatReplay(replayRecorded(timesContract.loadPerformanceTimesContract(), maxima), maxima));
    process.stdout.write(`\n${formatLeaveOneOut(maxima, readJson(RULES_PATH))}`);
    return 0;
  }
  if (command === 'report') {
    const text = formatLeftTargetMet(runRows(option('--artifacts')), readJson(MAXIMA_PATH), readJson(RULES_PATH).watchList);
    if (option('--summary')) fs.appendFileSync(option('--summary'), `\n${text}`, 'utf8');
    else process.stdout.write(text);
    return 0;
  }
  if (command === 'limits') {
    const maxima = readJson(MAXIMA_PATH);
    const text = formatLimits(limitRows(timesContract.loadPerformanceTimesContract(), readJson(BYTE_CEILINGS_PATH).ceilings, maxima, readJson(RULES_PATH)), maxima);
    if (option('--summary')) fs.appendFileSync(option('--summary'), `\n${text}`, 'utf8');
    else process.stdout.write(text);
    return 0;
  }
  throw new Error('usage: performance-recorded-maxima.cjs record|check|lower|replay|report|limits');
}

if (require.main === module) process.exitCode = main(process.argv.slice(2));

module.exports = {
  MAXIMA_PATH, RULES_PATH, allowedCeilingBytes, allowedCeilingMs, byteCeilingErrors, byteMaximaFromRuns, ceilingErrors,
  formatLeftTargetMet, lowerContractText, loweredBudget, loweredByteCeilings, maximaFromRuns, replayRecorded, formatReplay, leaveOneOut, formatLeaveOneOut, runResults, runRows, unjudged, runRefusal, recordedRunErrors, runMachines,
  failedAttempts, windowOfRuns, limitRows, formatLimits, unannouncedSpeedUps, formatUnannouncedSpeedUps,
};
