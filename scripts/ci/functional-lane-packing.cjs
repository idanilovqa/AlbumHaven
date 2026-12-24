'use strict';

// Packs functional cases into lanes for the CI planner (scripts/ci/plan-functional-suite.cjs).
//
// The unit placed is a complete invocation group, exactly as the lane runner executes it
// (validate-functional-shards.cjs functionalInvocationGroups): each mutator and each isolated
// setup group is one invocation that stays whole; read-only cases share one invocation per lane,
// so a lane pays that invocation's setup only once. A group costs its cases' seconds plus the
// per-invocation setup; a lane also pays the per-job setup. Groups go onto the lane where they
// finish earliest, never into a wave whose ownership rules they would break. The times come from
// the run's time store (scripts/ci/ci-times.cjs); there is no fixed assignment to keep.
const path = require('node:path');
const { functionalInvocationGroups, executionWavesForShard } = require('./validate-functional-shards.cjs');

const CASE_FIELDS = ['config', 'project', 'test', 'case', 'area', 'relatedAreas', 'suite', 'appEnvironment', 'runnerExclusive'];

// Every case of these lanes, in their order, with its invocation's config and project.
function laneCases(lanes) {
  return lanes.flatMap((lane) => lane.invocations.flatMap((invocation) => (
    invocation.cases.map((ownedCase) => ({ ...ownedCase, config: invocation.config, project: invocation.project }))
  )));
}

function median(values) {
  const sorted = [...values].sort((left, right) => left - right);
  if (!sorted.length) return 0;
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

function round(value) {
  return Math.round(value * 10) / 10;
}

function weightKey(ownedCase) {
  return [ownedCase.config, ownedCase.project, path.posix.basename(String(ownedCase.test).replaceAll('\\', '/')), ownedCase.case]
    .join(' | ');
}

function caseSecondsFor(weights) {
  const fallback = median(Object.values(weights.cases));
  return (ownedCase) => weights.cases[weightKey(ownedCase)] ?? fallback;
}

// Seconds one lane takes: its job setup plus every invocation it runs, each with its setup.
function predictLaneSeconds(lane, matrixRows, weights) {
  const caseSeconds = caseSecondsFor(weights);
  const invocations = executionWavesForShard(lane, matrixRows).flatMap((wave) => wave.invocations);
  return round(weights.jobSetupSeconds + invocations.reduce((sum, invocation) => (
    sum + weights.invocationSetupSeconds + invocation.cases.reduce((total, ownedCase) => total + caseSeconds(ownedCase), 0)
  ), 0));
}

// The lane's ownership of this wave once it also runs these rows, or null when that would put a
// second global mutation, or a second owner of one database or filesystem copy, in the wave.
function waveWith(lane, wave, rows) {
  const owned = lane.waves.get(wave) || { global: 0, identities: new Set() };
  const next = { global: owned.global, identities: new Set(owned.identities) };
  for (const row of rows) {
    if (row.stateMode === 'global-mutation') next.global += 1;
    for (const field of ['databaseIdentity', 'filesystemCopy']) {
      const identity = row.mutationOwnership?.[field];
      if (!identity) continue;
      if (next.identities.has(`${field}:${identity}`)) return null;
      next.identities.add(`${field}:${identity}`);
    }
  }
  return next.global <= 1 ? next : null;
}

// The units the packer places: each mutator or isolated invocation whole, and each case of a shared
// read-only invocation on its own (it joins its lane's one shared invocation).
function assignmentItems(cases, matrixRows, weights) {
  const caseSeconds = caseSecondsFor(weights);
  const items = [];
  for (const group of functionalInvocationGroups(cases, matrixRows)) {
    const shared = group.invocation.baselineMode === 'shared-setup';
    const members = shared ? group.invocation.cases.map((ownedCase) => [ownedCase]) : [group.invocation.cases];
    for (const memberCases of members) {
      const rows = memberCases.map((ownedCase) => group.rows[group.invocation.cases.indexOf(ownedCase)]);
      items.push({
        cases: memberCases,
        rows,
        wave: group.wave,
        sharedKey: shared ? group.key : null,
        seconds: memberCases.reduce((sum, ownedCase) => sum + caseSeconds(ownedCase), 0)
          + (shared ? 0 : weights.invocationSetupSeconds),
        identity: memberCases.map(weightKey).sort()[0],
        // P9-CI-041 follow-up (owner, question 27): a case tagged @runner-exclusive measures time or
        // loads the whole machine, so its invocation runs on a runner no other lane shares.
        exclusive: memberCases.some((ownedCase) => ownedCase.runnerExclusive === true),
      });
    }
  }
  // Ties break on case identity, never on input position, so planning the same cases again
  // gives the same lanes.
  return items.sort((left, right) => right.seconds - left.seconds
    || (left.identity < right.identity ? -1 : left.identity > right.identity ? 1 : 0));
}

function emptyBin(weights) {
  return { seconds: weights.jobSetupSeconds, sharedKeys: new Set(), waves: new Map(), cases: [] };
}

// Where the item finishes on this bin, or null when it would break the bin's wave ownership.
function placement(bin, item, weights) {
  const wave = waveWith(bin, item.wave, item.rows);
  if (!wave) return null;
  const finish = bin.seconds + item.seconds
    + (item.sharedKey && !bin.sharedKeys.has(item.sharedKey) ? weights.invocationSetupSeconds : 0);
  return { bin, finish, wave };
}

function place(item, best) {
  best.bin.seconds = best.finish;
  if (item.sharedKey) best.bin.sharedKeys.add(item.sharedKey);
  best.bin.waves.set(item.wave, best.wave);
  best.bin.cases.push(...item.cases);
}

// Each item onto the bin where it finishes earliest: a runner-exclusive item only onto an exclusive
// bin, any other item only onto a shared one.
function placeItems(items, bins, weights) {
  for (const item of items) {
    let best = null;
    for (const bin of bins) {
      if (Boolean(bin.exclusive) !== item.exclusive) continue;
      const candidate = placement(bin, item, weights);
      if (candidate && (!best || candidate.finish < best.finish)) best = candidate;
    }
    if (!best) throw new Error(`no functional lane can own ${item.cases[0].case} without breaking its wave ownership`);
    place(item, best);
  }
}

// A bin holding these cases, with their seconds, shared invocations and wave ownership.
function binOf(cases, matrixRows, weights) {
  const bin = emptyBin(weights);
  for (const item of assignmentItems(cases, matrixRows, weights)) {
    const candidate = placement(bin, item, weights);
    if (!candidate) throw new Error(`functional lane breaks wave ownership at ${item.cases[0].case}`);
    place(item, candidate);
  }
  bin.cases = [...cases];
  return bin;
}

// One lane for these cases, in their order: an invocation per config and project.
function formatLane(name, ownedCases, matrixRows, weights, suitePrerequisites) {
  const invocations = [];
  for (const ownedCase of ownedCases) {
    let invocation = invocations.find((candidate) => (
      candidate.config === ownedCase.config && candidate.project === ownedCase.project
    ));
    if (!invocation) {
      invocation = { config: ownedCase.config, project: ownedCase.project, workers: 1, cases: [] };
      invocations.push(invocation);
    }
    invocation.cases.push(Object.fromEntries(CASE_FIELDS
      .filter((field) => ownedCase[field] !== undefined)
      .map((field) => [field, ownedCase[field]])));
  }
  // In the registry's suite order, not case order, so planning again leaves them unchanged.
  const suites = Object.keys(suitePrerequisites).filter((suite) => (
    ownedCases.some((ownedCase) => ownedCase.suite === suite)
  ));
  const lane = {
    name,
    fixtureProfile: 'functional-core',
    suitePrerequisites: [...new Set(suites.flatMap((suite) => suitePrerequisites[suite]))],
    invocations,
  };
  return { ...lane, predictedSeconds: predictLaneSeconds(lane, matrixRows, weights) };
}

// A lane is runner-exclusive when it owns a case tagged @runner-exclusive.
function isExclusiveLane(lane) {
  return (lane.invocations || []).some((invocation) => invocation.cases.some((ownedCase) => ownedCase.runnerExclusive === true));
}

module.exports = {
  assignmentItems,
  binOf,
  emptyBin,
  formatLane,
  isExclusiveLane,
  laneCases,
  placeItems,
  predictLaneSeconds,
  weightKey,
};
