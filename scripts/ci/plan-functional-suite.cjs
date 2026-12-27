'use strict';

// The CI planner's functional suite (scripts/ci/plan-ci.cjs). The units are the registry's cases
// (tests/ci/functional-shards.json `cases`), `functional:<config>|<project>|<test>|<case>`. What is placed is what
// the shard runner executes whole: each mutator or isolated invocation group, in its order, and each shared
// read-only case, which joins its lane's one shared invocation (functional-lane-packing.cjs assignmentItems). No
// lane gets a second global mutation or a second owner of a database or media copy in one wave (placeItems).
//
// A lane (`functional-<n>`) is what the shard runner runs; a job (`functional-job-<n>`) runs two lanes side by side, or one
// lane of runner-exclusive cases (tests/ci/ci-plan-constraints.json `functional`). A lane's time is the job's
// setup plus each invocation's setup and its cases; a job takes its longest lane. The plan takes the fewest lanes
// whose every lane stays within the functional target (FUNCTIONAL_LIMITS), but for a lane holding only one invocation too long for
// it, which is warned about; cases stay in their previous lane unless a lane there is
// over the limit, fewer jobs suffice, or the longest job gains MOVE_GAIN_SECONDS and MOVE_GAIN_SHARE.

const fs = require('node:fs');
const path = require('node:path');

const ciTimes = require('./ci-times.cjs');
const pack = require('./functional-lane-packing.cjs');
const { executionWavesForShard } = require('./validate-functional-shards.cjs');
const { MAXIMUM_FUNCTIONAL_LANE } = require('./resolve-ci-shard.cjs');

const REPO_ROOT = path.join(__dirname, '..', '..');
const readJson = (...parts) => JSON.parse(fs.readFileSync(path.join(REPO_ROOT, ...parts), 'utf8'));
const CONSTRAINTS = readJson('tests', 'ci', 'ci-plan-constraints.json').functional;
const MAXIMUM_LANES = 60;
// The highest job number a plan names, as lanes stop at MAXIMUM_FUNCTIONAL_LANE (their port blocks). The functional
// job's max-parallel (pr-gates.yml) is this, so every planned job takes a runner at once. Both are checked when a
// name is made (nameLanes, pairLanes), so a plan never hands a job a lane or name it cannot run.
const MAXIMUM_FUNCTIONAL_JOBS = MAXIMUM_FUNCTIONAL_LANE;
const MOVE_GAIN_SECONDS = 60;
const MOVE_GAIN_SHARE = 0.05;

function normalizeTest(test) {
  return String(test).replaceAll('\\', '/');
}

function functionalUnit(ownedCase) {
  return `functional:${ownedCase.config}|${ownedCase.project}|${normalizeTest(ownedCase.test)}|${ownedCase.case}`;
}

function readRegistry() {
  const contract = readJson('tests', 'ci', 'functional-shards.json');
  return { cases: contract.cases, suitePrerequisites: contract.suitePrerequisites, matrixRows: readJson('tests', 'ci', 'test-data-matrix.json') };
}

// The packer's weights from the store: each case's planned seconds (its own, else its file's median, else the
// suite's), and the measured job and invocation setups: `shared` for lanes that run two to a job, `exclusive` for a
// lane that is a job of its own. A case without its own time is named in `estimated`.
function weightsFrom(store, cases, estimated) {
  const measured = Object.keys(store.units).filter((key) => key.startsWith('functional:'));
  const byFile = new Map();
  for (const key of measured) {
    const file = key.split('|').slice(0, 3).join('|');
    byFile.set(file, [...(byFile.get(file) || []), key]);
  }
  const caseSeconds = {};
  for (const ownedCase of cases) {
    const unit = functionalUnit(ownedCase);
    const own = ciTimes.unitSeconds(store, unit, { siblings: byFile.get(unit.split('|').slice(0, 3).join('|')) || [], suite: measured });
    caseSeconds[pack.weightKey(ownedCase)] = own.seconds;
    if (own.source !== 'measured') estimated.push({ unit, source: own.source });
  }
  const withSetups = (oneLane) => ({
    jobSetupSeconds: ciTimes.functionalSetupSeconds(store, 'job', oneLane),
    invocationSetupSeconds: ciTimes.functionalSetupSeconds(store, 'invocation', oneLane),
    cases: caseSeconds,
  });
  return { shared: withSetups(false), exclusive: withSetups(true) };
}

function weightsOf(weights, exclusive) {
  return exclusive ? weights.exclusive : weights.shared;
}

// The cases as the packer's items, each weighed as the kind of lane it runs in.
function itemsOf(cases, matrixRows, weights) {
  return [false, true].flatMap((exclusive) => pack.assignmentItems(cases, matrixRows, weightsOf(weights, exclusive))
    .filter((item) => Boolean(item.exclusive) === exclusive));
}

// Lanes for these items, `count` of them, or null when the items cannot keep their wave ownership in so few.
function packLanes(items, count, exclusive, weights) {
  const own = weightsOf(weights, exclusive);
  const bins = Array.from({ length: count }, () => ({ ...pack.emptyBin(own), exclusive }));
  try {
    pack.placeItems(items, bins, own);
  } catch {
    return null;
  }
  return bins.filter((bin) => bin.cases.length);
}

function longest(bins) {
  return bins.length ? Math.max(...bins.map((bin) => bin.seconds)) : 0;
}

// Invocations too long for the target even alone in a lane.
function oversizedItems(items, weights, limits) {
  return items.filter((item) => longest(packLanes([item], 1, item.exclusive, weights)) > limits.targetSeconds);
}

// A lane fits within the target, or holds only one oversized invocation.
function laneFits(bin, oversized, limits) {
  return bin.seconds <= limits.targetSeconds
    || oversized.some((item) => bin.cases.length === item.cases.length && bin.cases.includes(item.cases[0]));
}

// The fewest lanes of one kind that all fit.
function fewestLanes(items, exclusive, weights, limits, oversized) {
  for (let count = 1; items.length && count <= MAXIMUM_LANES; count += 1) {
    const bins = packLanes(items, count, exclusive, weights);
    if (bins && bins.every((bin) => laneFits(bin, oversized, limits))) return bins;
  }
  // A code of its own: the target chooser skips a target that cannot be planned (plan-ci.cjs).
  if (items.length) {
    throw Object.assign(new Error(`functional cannot be planned in ${MAXIMUM_LANES} lanes of one kind`), { code: 'FUNCTIONAL_LANES_EXCEEDED' });
  }
  return [];
}

// The previous plan's lanes, each with the cases it still runs, and the new items placed where they end first;
// null when that cannot hold: an invocation group that now spans lanes or gained a case, a lane that loses its
// wave ownership, or a new case with no lane of its kind.
function keptLanes(previousLanes, items, cases, matrixRows, weights) {
  const selected = new Map(cases.map((ownedCase) => [functionalUnit(ownedCase), ownedCase]));
  const laneOf = new Map(previousLanes.flatMap((lane) => pack.laneCases([lane])
    .map((ownedCase) => [functionalUnit(ownedCase), lane.name])));
  for (const item of items) {
    const lanes = new Set(item.cases.map((ownedCase) => laneOf.get(functionalUnit(ownedCase))));
    if (lanes.size > 1) return null;
  }
  const bins = [];
  try {
    for (const lane of previousLanes) {
      const own = pack.laneCases([lane]).map(functionalUnit).filter((unit) => selected.has(unit));
      if (!own.length) continue;
      const exclusive = pack.isExclusiveLane(lane);
      bins.push({ ...pack.binOf(own.map((unit) => selected.get(unit)), matrixRows, weightsOf(weights, exclusive)), exclusive, name: lane.name });
    }
    const fresh = items.filter((item) => !laneOf.has(functionalUnit(item.cases[0])));
    for (const exclusive of [false, true]) {
      pack.placeItems(fresh.filter((item) => Boolean(item.exclusive) === exclusive), bins, weightsOf(weights, exclusive));
    }
  } catch {
    return null;
  }
  return bins;
}

// Lane names for new bins: the previous lane each shares the most cases with, else the next free number.
function nameLanes(bins, previousLanes) {
  const previous = previousLanes.map((lane) => ({ name: lane.name, units: new Set(pack.laneCases([lane]).map(functionalUnit)) }));
  const names = bins.map((bin) => bin.name || null);
  const pairs = bins.flatMap((bin, index) => previous.map((lane) => ({
    index, name: lane.name, shared: bin.cases.filter((ownedCase) => lane.units.has(functionalUnit(ownedCase))).length,
  }))).filter((pair) => pair.shared > 0 && !names[pair.index]).sort((left, right) => right.shared - left.shared);
  for (const { index, name } of pairs) if (!names[index] && !names.includes(name)) names[index] = name;
  let next = 1;
  return names.map((name) => {
    if (name) return name;
    while (names.includes(`functional-${next}`) || previous.some((lane) => lane.name === `functional-${next}`)) next += 1;
    if (next > MAXIMUM_FUNCTIONAL_LANE) {
      throw new Error(`the functional plan would name lane functional-${next}, above functional-${MAXIMUM_FUNCTIONAL_LANE}: lanes beyond it `
        + 'have no port block below the dynamic port range (resolve-ci-shard.cjs); plan fewer lanes or free a name');
    }
    names.push(`functional-${next}`);
    return `functional-${next}`;
  });
}

// Jobs for these lanes ({name, seconds, exclusive}). A previous job that is full (lanesPerJob shared lanes) or
// runner-exclusive, with all its lanes still here, keeps them and its name; every other shared lane, a partner of
// one that emptied or a lane left alone by an odd count included, is paired anew, the longest with the shortest;
// each runner-exclusive lane is a job of its own. A new job takes the name of a previous job with the same
// lanes, else the next number no previous job used.
function pairLanes(lanes, previousJobs) {
  const here = new Map(lanes.map((lane) => [lane.name, lane]));
  const laneNames = (job) => job.lanes.map((lane) => (typeof lane === 'string' ? lane : lane.name));
  const whole = (job) => laneNames(job).every((name) => here.has(name))
    && (laneNames(job).length === CONSTRAINTS.lanesPerJob || laneNames(job).every((name) => here.get(name).exclusive));
  const jobs = previousJobs.filter(whole).map((job) => ({ name: job.name, lanes: laneNames(job) }));
  const taken = new Set(jobs.flatMap((job) => job.lanes));
  const free = lanes.filter((lane) => !taken.has(lane.name));
  const shared = free.filter((lane) => !lane.exclusive).sort((left, right) => right.seconds - left.seconds);
  const pairs = [];
  while (shared.length) pairs.push([shared.shift(), shared.pop()].filter(Boolean).map((lane) => lane.name));
  pairs.push(...free.filter((lane) => lane.exclusive).map((lane) => [lane.name]));
  const used = new Set([...jobs, ...previousJobs].map((job) => job.name));
  let next = 1;
  for (const pair of pairs) {
    const same = previousJobs.find((job) => JSON.stringify([...laneNames(job)].sort()) === JSON.stringify([...pair].sort()));
    if (same && !jobs.some((job) => job.name === same.name)) {
      jobs.push({ name: same.name, lanes: pair });
      continue;
    }
    while (used.has(`functional-job-${next}`)) next += 1;
    if (next > MAXIMUM_FUNCTIONAL_JOBS) {
      throw new Error(`the functional plan would name job functional-job-${next}, above functional-job-${MAXIMUM_FUNCTIONAL_JOBS}: `
        + `the functional job's max-parallel (pr-gates.yml) runs at most ${MAXIMUM_FUNCTIONAL_JOBS} at once; plan fewer jobs or free a name`);
    }
    used.add(`functional-job-${next}`);
    jobs.push({ name: `functional-job-${next}`, lanes: pair });
  }
  return jobs;
}

// The functional jobs' own target (ci-plan-constraints.json `functional.targetSeconds`, with its reason), within the
// run's job limits.
const FUNCTIONAL_LIMITS = Object.freeze({ ...ciTimes.JOB_LIMITS, targetSeconds: CONSTRAINTS.targetSeconds });

function planFunctional({ cases, store, previousPlan = null, limits = FUNCTIONAL_LIMITS, registry = readRegistry() }) {
  const estimated = [];
  const warnings = [];
  if (!cases.length) return { jobs: [], moves: [], warnings, estimated };
  const { matrixRows, suitePrerequisites } = registry;
  const weights = weightsFrom(store, cases, estimated);
  const items = itemsOf(cases, matrixRows, weights);
  const oversized = oversizedItems(items, weights, limits);
  const shared = fewestLanes(items.filter((item) => !item.exclusive), false, weights, limits, oversized);
  const exclusive = fewestLanes(items.filter((item) => item.exclusive), true, weights, limits, oversized);
  const best = [...shared, ...exclusive];
  const bestJobs = Math.ceil(shared.length / CONSTRAINTS.lanesPerJob) + exclusive.length;

  const previousJobs = (previousPlan?.jobs || []).filter((job) => job.suite === 'functional');
  const previousLanes = previousJobs.flatMap((job) => job.lanes);
  let chosen = best;
  let moves = [];
  if (previousLanes.length) {
    const kept = keptLanes(previousLanes, items, cases, matrixRows, weights);
    const keptFit = kept && kept.every((bin) => laneFits(bin, oversized, limits));
    const keptJobs = kept && pairLanes(kept, previousJobs).length;
    const gain = kept ? longest(kept) - longest(best) : 0;
    const fewer = kept && bestJobs < keptJobs;
    const worthIt = gain >= Math.max(MOVE_GAIN_SECONDS, MOVE_GAIN_SHARE * longest(kept || []));
    if (keptFit && !fewer && !worthIt) {
      chosen = kept;
    } else {
      const reason = !kept ? 'the previous lanes cannot hold the selected cases with their constraints'
        : !keptFit ? 'a functional lane was over the limit'
          : fewer ? `functional needs ${keptJobs - bestJobs} fewer job${keptJobs - bestJobs === 1 ? '' : 's'}`
            : `the longest functional job drops by ${Math.round(gain)} s`;
      const before = new Map(previousLanes.flatMap((lane) => pack.laneCases([lane]).map((ownedCase) => [functionalUnit(ownedCase), lane.name])));
      const names = nameLanes(best, previousLanes);
      moves = best.flatMap((bin, index) => bin.cases.map(functionalUnit)
        .filter((unit) => before.has(unit) && before.get(unit) !== names[index])
        .map((unit) => ({ unit, from: before.get(unit), to: names[index], reason })));
      best.forEach((bin, index) => { bin.name = names[index]; });
    }
  }
  const names = chosen.some((bin) => !bin.name) ? nameLanes(chosen, previousLanes) : chosen.map((bin) => bin.name);
  const order = new Map(cases.map((ownedCase, index) => [functionalUnit(ownedCase), index]));
  const lanes = chosen.map((bin, index) => pack.formatLane(names[index],
    [...bin.cases].sort((left, right) => order.get(functionalUnit(left)) - order.get(functionalUnit(right))),
    matrixRows, weightsOf(weights, bin.exclusive), suitePrerequisites));
  for (const lane of lanes) executionWavesForShard(lane, matrixRows);
  const planned = pack.laneCases(lanes).map(functionalUnit);
  if (planned.length !== cases.length || new Set(planned).size !== cases.length) {
    throw new Error(`the functional plan holds ${planned.length} case runs for ${cases.length} cases`);
  }
  const byName = new Map(lanes.map((lane) => [lane.name, lane]));
  const jobs = pairLanes(lanes.map((lane) => ({ name: lane.name, seconds: lane.predictedSeconds, exclusive: pack.isExclusiveLane(lane) })),
    previousJobs).map((job) => {
    const own = job.lanes.map((name) => byName.get(name));
    return {
      id: `functional:${job.name}`, suite: 'functional', name: job.name, lanes: own,
      units: pack.laneCases(own).map(functionalUnit),
      predicted: { usual: Math.max(...own.map((lane) => lane.predictedSeconds)) },
    };
  }).sort((left, right) => Number(left.name.split('-').pop()) - Number(right.name.split('-').pop()));
  for (const item of oversized) {
    warnings.push(`functional cannot keep every job within ${limits.targetSeconds / 60} min: ${item.cases[0].case} `
      + `(${(item.seconds / 60).toFixed(1)} min) runs alone in its lane`);
  }
  for (const job of jobs.filter((entry) => entry.predicted.usual > limits.warnSeconds)) {
    warnings.push(`${job.id} is predicted at ${(job.predicted.usual / 60).toFixed(1)} min, over the ${limits.warnSeconds / 60} min limit`);
  }
  return { jobs, moves, warnings, estimated };
}

// The functional lanes of the run's plan file, after its SHA-256 matches the one the run planned (plan-ci.cjs
// plan_sha256). A functional job never plans by itself: a missing or different plan stops it.
function readPlanLanes(planFile, expectedSha256) {
  const never = 'a functional job runs only the plan made for its run and never plans by itself';
  if (!/^[0-9a-f]{64}$/.test(String(expectedSha256 || ''))) throw new Error(`the run's plan SHA-256 is missing; ${never}`);
  if (!fs.existsSync(planFile)) throw new Error(`the run's plan ${planFile} is missing; ${never}`);
  const bytes = fs.readFileSync(planFile);
  const actual = require('node:crypto').createHash('sha256').update(bytes).digest('hex');
  if (actual !== expectedSha256) throw new Error(`the plan ${planFile} has SHA-256 ${actual}, not the run's ${expectedSha256}: ${never}`);
  return JSON.parse(bytes.toString('utf8')).jobs.filter((job) => job.suite === 'functional').flatMap((job) => job.lanes);
}

module.exports = { FUNCTIONAL_LIMITS, MAXIMUM_FUNCTIONAL_JOBS, MAXIMUM_LANES, functionalUnit, nameLanes, pairLanes, planFunctional, readPlanLanes, readRegistry };
