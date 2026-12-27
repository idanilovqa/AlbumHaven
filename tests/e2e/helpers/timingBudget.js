import thresholdClassification from '../../../scripts/performance-threshold-classification.cjs';
import performanceTimesContract from '../../../scripts/performance-times-contract.cjs';
import { noteOverTarget } from './slowAttemptRecord.js';

const {
  PERFORMANCE_THRESHOLD_STATUS,
  classifyPerformanceThreshold,
} = thresholdClassification;
const {
  MAX_GRACE_MS,
  MIN_GRACE_MS,
  listRequiredPerformanceTimingMetricIds,
  maximumGraceMs,
  minimumGraceMs,
  resolvePerformanceContractName,
  resolveTimingBudget,
} = performanceTimesContract;

export const MIN_PERFORMANCE_GRACE_MS = MIN_GRACE_MS;
export const MAX_PERFORMANCE_GRACE_MS = MAX_GRACE_MS;

export const TIMING_BUDGET_STATUS = PERFORMANCE_THRESHOLD_STATUS;

export function selectedPerformanceContractName(env = process.env) {
  return resolvePerformanceContractName({
    requestedContract: env.PLAYWRIGHT_PERFORMANCE_CONTRACT || 'local',
    trustedCi: env.PLAYWRIGHT_PERFORMANCE_CONTRACT_TRUSTED === '1',
  });
}

export function performanceTimingBudget(metricId, env = process.env) {
  return resolveTimingBudget(metricId, selectedPerformanceContractName(env));
}

export function defaultPerformanceGraceMs(targetMaximum) {
  const target = Number(targetMaximum);
  if (!Number.isFinite(target) || target < 0) {
    throw new TypeError(`Timing target must be a finite non-negative number, received ${targetMaximum}.`);
  }
  return target < 1000 ? MIN_PERFORMANCE_GRACE_MS : MAX_PERFORMANCE_GRACE_MS;
}

// A budget resolved from the "ci" contract carries its contractName and follows that contract's grace rule (its
// ceiling comes from the recorded maximum); one defined in a spec names no contract and keeps the 200-400 ms band.
export function defineTimingBudget({ metricId, contractName, targetMaximum, graceMs, hardCeiling } = {}) {
  const target = Number(targetMaximum);
  const grace = graceMs === undefined
    ? defaultPerformanceGraceMs(target)
    : Number(graceMs);
  if (!Number.isFinite(target) || target < 0) {
    throw new TypeError(`Timing target must be a finite non-negative number, received ${targetMaximum}.`);
  }
  if (!Number.isFinite(grace)
    || grace < minimumGraceMs(metricId, contractName)
    || grace > maximumGraceMs(contractName)) {
    throw new RangeError(
      `Timing grace must be between ${minimumGraceMs(metricId, contractName)} and ${maximumGraceMs(contractName)} ms, received ${graceMs}.`,
    );
  }
  return Object.freeze({
    targetMaximum: target,
    graceMs: grace,
    hardCeiling: target + grace,
  });
}

// Strict continuity mode (owner, 2026-12-09): only for frame-level continuity limits, such as how long
// the playback position may stand still or how long a track boundary may show buffering. The limit is
// the target and the hard ceiling at once: no grace band, and anything over it is a hard fail. Its
// metric id names the surface and `continuity` (`<surface>.continuity.<measure>Ms`), so it can never
// stand in for a page-ready or response budget from the performance-times contract, which keep their
// grace through defineTimingBudget: 200-400 ms in the local contract, except the owner-approved floors in
// MIN_GRACE_MS_BY_METRIC (scripts/performance-times-contract.cjs), and the rest up to the ceiling in "ci".
export const STRICT_CONTINUITY_MODE = 'strict-continuity';
const STRICT_CONTINUITY_METRIC_ID = /^[a-z][a-z0-9-]*\.continuity\.[a-z][A-Za-z0-9]*Ms$/;

function strictContinuityBudget({ metricId, targetMaximum }) {
  const target = Number(targetMaximum);
  if (!STRICT_CONTINUITY_METRIC_ID.test(String(metricId || ''))) {
    throw new RangeError(
      `A strict continuity budget needs a "<surface>.continuity.<measure>Ms" metric id, received ${metricId}.`,
    );
  }
  if (listRequiredPerformanceTimingMetricIds().includes(metricId)) {
    throw new RangeError(`${metricId} is a performance-times budget and keeps its grace; it cannot be strict.`);
  }
  if (!Number.isFinite(target) || target < 0) {
    throw new TypeError(`Timing target must be a finite non-negative number, received ${targetMaximum}.`);
  }
  return Object.freeze({
    metricId,
    mode: STRICT_CONTINUITY_MODE,
    targetMaximum: target,
    graceMs: 0,
    hardCeiling: target,
  });
}

export function defineStrictContinuityBudget(contract = {}) {
  for (const key of ['graceMs', 'hardCeiling', 'mode']) {
    if (Object.hasOwn(contract, key)) {
      throw new RangeError(`A strict continuity budget takes no ${key}: its target is its hard ceiling.`);
    }
  }
  return strictContinuityBudget(contract);
}

export function evaluateTimingBudget(actualMs, contract) {
  const actualMissing = actualMs === null
    || actualMs === undefined
    || (typeof actualMs === 'string' && actualMs.trim() === '');
  const actual = actualMissing ? Number.NaN : Number(actualMs);
  const strict = contract?.mode === STRICT_CONTINUITY_MODE;
  if (strict && (contract.graceMs !== 0 || contract.hardCeiling !== contract.targetMaximum)) {
    throw new RangeError('A strict continuity budget has no grace; build it with defineStrictContinuityBudget.');
  }
  const budget = strict ? strictContinuityBudget(contract) : defineTimingBudget(contract);
  const classification = classifyPerformanceThreshold({
    metricId: contract?.metricId,
    contractName: contract?.contractName,
    units: 'ms',
    actual,
    targetMaximum: budget.targetMaximum,
    // Strict mode declares no grace, so the classifier's only bands are target met and hard fail.
    graceMs: strict ? undefined : budget.graceMs,
    hardCeiling: budget.hardCeiling,
  });
  const status = classification.performanceStatus;
  noteOverTarget({
    metricId: contract?.metricId, actualMs: actual, targetMaximum: budget.targetMaximum,
    targetMet: status === TIMING_BUDGET_STATUS.TARGET_MET,
  });
  return {
    actualMs: actual,
    metricId: contract?.metricId,
    contractName: contract?.contractName,
    ...budget,
    status,
    targetMet: status === TIMING_BUDGET_STATUS.TARGET_MET,
    graceUsed: status === TIMING_BUDGET_STATUS.GRACE_USED,
    passed: classification.passed,
  };
}

// A caller that gives no label still gets a line that names its measure, never "undefined took ...".
export function formatTimingBudgetOutcome(givenLabel, outcome) {
  const label = givenLabel || outcome.metricId || 'the measured interaction';
  const actualText = Number.isFinite(outcome.actualMs)
    ? `${Math.round(outcome.actualMs)} ms`
    : 'an invalid timing value';
  if (outcome.mode === STRICT_CONTINUITY_MODE) {
    return outcome.status === TIMING_BUDGET_STATUS.TARGET_MET
      ? `TARGET MET: ${label} took ${actualText}, at or below the ${outcome.targetMaximum} ms strict limit (no grace).`
      : `HARD FAIL: ${label} took ${actualText}, above the ${outcome.targetMaximum} ms strict limit (no grace).`;
  }
  if (outcome.status === TIMING_BUDGET_STATUS.TARGET_MET) {
    return `TARGET MET: ${label} took ${actualText}, at or below the ${outcome.targetMaximum} ms target (hard ceiling ${outcome.hardCeiling} ms).`;
  }
  if (outcome.status === TIMING_BUDGET_STATUS.GRACE_USED) {
    return `GRACE USED: ${label} took ${actualText}, above the ${outcome.targetMaximum} ms target but within the ${outcome.hardCeiling} ms hard ceiling (${outcome.graceMs} ms grace).`;
  }
  return `HARD FAIL: ${label} took ${actualText}, above the ${outcome.targetMaximum} ms target plus ${outcome.graceMs} ms grace (${outcome.hardCeiling} ms hard ceiling).`;
}

// The outcome a case reports for a measure it took several times: its slowest value, and a value that could not be
// measured before any other. `timings` are [label, outcome] pairs.
export function slowestTimingOutcome(timings, budget) {
  const outcomes = timings.map(([, outcome]) => outcome).filter((outcome) => outcome.metricId === budget.metricId);
  if (!outcomes.length) throw new Error(`no timing of ${budget.metricId} was measured`);
  return outcomes.find((outcome) => !Number.isFinite(outcome.actualMs))
    || outcomes.reduce((slowest, outcome) => (outcome.actualMs > slowest.actualMs ? outcome : slowest));
}

export function expectTimingBudget(expect, actualMs, contract, label) {
  const outcome = evaluateTimingBudget(actualMs, contract);
  return expectTimingBudgetOutcome(expect, outcome, label);
}

export function expectTimingBudgetOutcome(expect, outcome, label) {
  expect(
    outcome.actualMs,
    formatTimingBudgetOutcome(label, outcome),
  ).toBeGreaterThanOrEqual(0);
  expect(
    outcome.actualMs,
    formatTimingBudgetOutcome(label, outcome),
  ).toBeLessThanOrEqual(outcome.hardCeiling);
  return outcome;
}

// The key and the contract id suffix of the longest browser main-thread task of the interaction measured as `key`.
export const longTaskKey = (key) => key.replace(/Ms$/, 'LongTaskMs');

// Judges the longest browser main-thread task of one measured interaction by its own budget; the outcome is its row.
export function expectLongTaskBudget(expect, measurement, budget, label) {
  const outcome = evaluateTimingBudget(measurement.maxLongTaskMs, budget);
  expect(
    measurement.maxLongTaskMs,
    `${label} produced a ${measurement.maxLongTaskMs} ms browser main-thread task. `
      + `Longest tasks: ${JSON.stringify(measurement.longTasks)}. `
      + `Longest frames: ${JSON.stringify(measurement.longFrames)}`,
  ).toBeLessThanOrEqual(outcome.hardCeiling);
  return outcome;
}

// The report rows of a case that judges each timing where it measures it: [key, label, budget, timingMs] each, written
// after the case's last judgement, and the report's contract is complete.
export async function publishJudgedTimings(report, rows) {
  report.setMetricsPayload(Object.fromEntries(rows.map(([key, , , timingMs]) => [key, timingMs])));
  for (const [key, label, budget, timingMs] of rows) {
    await report.recordTimingCheckpoint({ key, label, timingMs });
    report.recordTerminalTimingOutcome(budget.metricId, key, evaluateTimingBudget(timingMs, budget));
  }
  report.recordContractCompletion();
}
