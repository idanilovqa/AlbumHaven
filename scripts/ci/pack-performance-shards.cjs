// The performance suite's part of the CI planner (scripts/ci/plan-ci.cjs, P9-CI planner).
//
// A performance job prepares its profile once, then runs its targets in the profile's reviewed
// order; after a database-mutating target (run-performance-shard.ps1 $databaseMutatingTargets)
// the next target first gets the prepared database back, unless it reloads its own fixture
// ($selfRestoringTargets). A job therefore costs its setup, its preparation, every target and every
// restore between targets, all read from the measured time store (scripts/ci/ci-times.cjs). A profile
// takes the fewest jobs that fit PERFORMANCE_LIMITS, each keeping the profile's target order and its
// own preparation, so every target still starts from the same prepared database with its own cold
// and warm phases.
const fs = require('node:fs');
const path = require('node:path');
const { PERFORMANCE_PROFILES } = require('./resolve-ci-shard.cjs');
const ciTimes = require('./ci-times.cjs');

const repoRoot = path.resolve(__dirname, '..', '..');
const RUNNER_PATH = path.join(repoRoot, 'scripts', 'ci', 'run-performance-shard.ps1');
const MAXIMUM_PARTS = 6;

function databaseMutatingTargets(source = fs.readFileSync(RUNNER_PATH, 'utf8')) {
  const block = source.match(/\$databaseMutatingTargets = @\(([\s\S]*?)\n\)/);
  if (!block) throw new Error('run-performance-shard.ps1 must list $databaseMutatingTargets');
  return [...block[1].matchAll(/^\s*'([a-z0-9-]+)'/gm)].map((match) => match[1]);
}

function selfRestoringTargets(source = fs.readFileSync(RUNNER_PATH, 'utf8')) {
  const list = source.match(/^\$selfRestoringTargets = @\(([^)]*)\)/m);
  if (!list) throw new Error('run-performance-shard.ps1 must list $selfRestoringTargets');
  return [...list[1].matchAll(/'([a-z0-9-]+)'/g)].map((match) => match[1]);
}

// Whether the shard restores the prepared database before targets[index].
function restoresBefore(targets, index, mutating, selfRestoring) {
  return index > 0 && mutating.includes(targets[index - 1]) && !selfRestoring.includes(targets[index]);
}

function jobSeconds(targets, profile, jobSetupSeconds, mutating, selfRestoring = []) {
  return targets.reduce((sum, target, index) => (
    sum + profile.targetSeconds[target]
      + (restoresBefore(targets, index, mutating, selfRestoring) ? profile.restoreSeconds : 0)
  ), jobSetupSeconds + profile.prepareSeconds + (profile.statesSeconds ? profile.statesSeconds(targets) : 0));
}

// The fewest order-preserving parts whose longest job fits the limit (or the shortest possible).
// Any target may join any part; a part keeps the profile's order. Branch and bound, longest target
// first: a part's setup, preparation and targets bound it from below (restores only add), and a
// target joins at most one empty part, so no split is tried twice under different part numbers.
// A target that passes the limit even alone gets a job of its own, and the rest still fit the limit.
function splitProfile(targets, profile, jobSetupSeconds, mutating, limitSeconds, selfRestoring = []) {
  const fixed = jobSetupSeconds + profile.prepareSeconds;
  const alone = targets.filter((target) => fixed + profile.targetSeconds[target] > limitSeconds);
  if (alone.length && alone.length < targets.length) {
    const rest = splitProfile(targets.filter((target) => !alone.includes(target)),
      profile, jobSetupSeconds, mutating, limitSeconds, selfRestoring);
    const named = [...rest.parts.map((part, at) => ({ part, seconds: rest.seconds[at] })),
      ...alone.map((target) => ({ part: [target], seconds: fixed + profile.targetSeconds[target] }))]
      .sort((left, right) => targets.indexOf(left.part[0]) - targets.indexOf(right.part[0]));
    const seconds = named.map(({ seconds: value }) => value);
    return {
      parts: named.map(({ part }) => part),
      seconds,
      longest: Math.max(...seconds),
      total: seconds.reduce((sum, value) => sum + value, 0),
    };
  }
  const order = [...targets].sort((left, right) => (
    profile.targetSeconds[right] - profile.targetSeconds[left] || targets.indexOf(left) - targets.indexOf(right)));
  const inProfileOrder = (part) => targets.filter((target) => part.includes(target));
  let best = null;
  for (let parts = 1; parts <= Math.min(MAXIMUM_PARTS, targets.length); parts += 1) {
    const split = Array.from({ length: parts }, () => []);
    const bound = Array(parts).fill(fixed);
    const place = (index) => {
      if (index === order.length) {
        if (split.some((part) => !part.length)) return;
        const ordered = split.map(inProfileOrder);
        const seconds = ordered.map((part) => jobSeconds(part, profile, jobSetupSeconds, mutating, selfRestoring));
        const longest = Math.max(...seconds);
        const total = seconds.reduce((sum, value) => sum + value, 0);
        if (!best || longest < best.longest || (longest === best.longest && total < best.total)) {
          // Part 1 holds the profile's first target, the rest follow their first targets' order.
          const named = ordered.map((part, at) => ({ part, seconds: seconds[at] }))
            .sort((left, right) => targets.indexOf(left.part[0]) - targets.indexOf(right.part[0]));
          best = { parts: named.map(({ part }) => part), seconds: named.map(({ seconds: value }) => value), longest, total };
        }
        return;
      }
      const target = order[index];
      const cost = profile.targetSeconds[target];
      for (let part = 0; part < parts; part += 1) {
        if (bound[part] + cost > (best ? best.longest : Infinity)) continue;
        split[part].push(target);
        bound[part] += cost;
        place(index + 1);
        bound[part] -= cost;
        split[part].pop();
        if (!split[part].length) break;
      }
    };
    place(0);
    if (best && best.longest <= limitSeconds) break;
  }
  return best;
}

// The CI planner's performance suite (scripts/ci/plan-ci.cjs): one plan per run from the time store
// (scripts/ci/ci-times.cjs). A job is planned for the usual case, a raw library image restored, and must
// also stay within the worst case, both image levels missed and the library built in the job. A target
// that declares split groups (run-performance-playwright.cjs PERFORMANCE_TARGETS[...].split) may run as
// pieces cut only before a group marked cutBefore, each piece in another job with its own app start.
const PERFORMANCE_LIMITS = ciTimes.JOB_LIMITS;
// A move against the previous plan must gain at least this much on the longest job (P9-CI-031's reason:
// tests stay where they are unless moving them is worth it).
const MOVE_GAIN_SECONDS = 60;
const MOVE_GAIN_SHARE = 0.05;
const IMAGE_CASES = Object.freeze(['prepared', 'raw', 'built']);

function unitKey(piece) {
  return piece.groups ? `performance:${piece.target}#${piece.groups.join('+')}` : `performance:${piece.target}`;
}

function pieceTarget(name) {
  return name.split('#')[0];
}

function targetVariants(name, definition) {
  return require('../run-performance-playwright.cjs').targetVariants(name, definition);
}

function cartesian(lists) {
  return lists.reduce((combos, list) => combos.flatMap((combo) => list.map((item) => [...combo, item])), [[]]);
}

// A target that declares a fixtureState (run-performance-playwright.cjs) starts from that variant of the library,
// which its shard restores or builds beside 'ready': a cost of the shard, once for each state its targets declare.
// It counts only in an image case where the shard measures it on its own (performance:<profile>:state:<state>:<case>);
// elsewhere it is still inside that case's prepare time.
function profileSetup(store, profile, libraryImage, targets, definitions) {
  const prepare = {};
  for (const imageCase of IMAGE_CASES) {
    const key = `performance:${profile}:prepare:${libraryImage ? imageCase : 'built'}`;
    prepare[imageCase] = ciTimes.setupSeconds(store, key) ?? ciTimes.setupSeconds(store, `performance:${profile}:prepare:built`) ?? 0;
  }
  const stateOf = Object.fromEntries(targets.filter((target) => definitions[target]?.fixtureState)
    .map((target) => [target, definitions[target].fixtureState]));
  const state = Object.fromEntries([...new Set(Object.values(stateOf))].map((name) => [name, Object.fromEntries(IMAGE_CASES
    .map((imageCase) => [imageCase, ciTimes.setupSeconds(store, `performance:${profile}:state:${name}:${imageCase}`) ?? 0]))]));
  return {
    job: ciTimes.setupSeconds(store, 'performance:job') ?? 0,
    prepare,
    restore: ciTimes.setupSeconds(store, `performance:${profile}:restore`) ?? 0,
    stateOf,
    state,
  };
}

// The declared fixture states' cost for one part of a profile, in one image case.
function statesSeconds(setup, targets, imageCase) {
  return [...new Set(targets.map((target) => setup.stateOf[target]).filter(Boolean))]
    .reduce((sum, name) => sum + setup.state[name][imageCase], 0);
}

// A unit's planned seconds: its own samples; for a split target without them, its groups' samples scaled so
// that they add up to the whole target's latest time, plus one app start per piece.
function pieceSeconds(store, piece, definitions, suiteUnits, estimated) {
  const key = unitKey(piece);
  const own = ciTimes.unitSeconds(store, key, { suite: suiteUnits });
  if (own.source === 'measured') return own.seconds;
  const groups = definitions[piece.target]?.split?.groups;
  // A group's time inside a whole run (performance:<target>@<group>), never a piece's key (<target>#<groups>).
  const groupKey = (name) => `performance:${piece.target}@${name}`;
  if (groups && groups.every((group) => ciTimes.sampleCount(store, groupKey(group.name)))) {
    const groupTime = (name) => ciTimes.unitSeconds(store, groupKey(name)).seconds;
    const start = ciTimes.unitSeconds(store, groupKey('start')).seconds;
    const all = groups.reduce((sum, group) => sum + groupTime(group.name), 0);
    const whole = ciTimes.plannedSeconds(store.units[`performance:${piece.target}`]);
    const scale = whole !== null && all > 0 ? Math.max(whole - start, 0) / all : 1;
    return (piece.groups || groups.map((group) => group.name)).reduce((sum, name) => sum + groupTime(name) * scale, 0) + start;
  }
  estimated.set(key, own.source);
  return own.seconds;
}

// One part's predicted seconds for each image case.
function predictPart(pieces, setup, seconds, mutating, selfRestoring) {
  const names = pieces.map(unitKey);
  const work = names.reduce((sum, name, index) => sum + seconds[name]
    + (index > 0 && mutating.includes(pieceTarget(pieces[index - 1].target)) && !selfRestoring.includes(pieces[index].target) ? setup.restore : 0), 0);
  const targets = pieces.map((piece) => piece.target);
  return Object.fromEntries(IMAGE_CASES.map((imageCase) => [imageCase,
    Math.round(setup.job + setup.prepare[imageCase] + statesSeconds(setup, targets, imageCase) + work)]));
}

function fits(predicted, limits) {
  return predicted.raw <= limits.targetSeconds && predicted.built <= limits.worstCaseSeconds;
}

function partsSummary(parts, limits) {
  const longest = Math.max(...parts.map((part) => part.predicted.built));
  return { parts, longest, fit: parts.every((part) => fits(part.predicted, limits)) };
}

// The fewest parts that fit, for one profile: every split variant of its splittable targets through
// splitProfile, whose limit folds both cases into one (the built case's preparation is the larger).
function planProfile(profile, config, store, definitions, mutating, selfRestoring, suiteUnits, estimated, limits) {
  const setup = profileSetup(store, profile, config.libraryImage === true, config.targets, definitions);
  const limit = Math.min(limits.worstCaseSeconds, limits.targetSeconds - setup.prepare.raw + setup.prepare.built);
  let best = null;
  for (const variant of cartesian(config.targets.map((target) => targetVariants(target, definitions[target])))) {
    const pieces = variant.flat();
    const seconds = Object.fromEntries(pieces.map((piece) => [unitKey(piece), pieceSeconds(store, piece, definitions, suiteUnits, estimated)]));
    const names = pieces.map(unitKey);
    const pieceMutating = names.filter((name) => mutating.includes(pieceTarget(name.slice('performance:'.length))));
    const split = splitProfile(names, {
      prepareSeconds: setup.prepare.built, restoreSeconds: setup.restore, targetSeconds: seconds,
      statesSeconds: (part) => statesSeconds(setup, part.map((name) => pieceTarget(name.slice('performance:'.length))), 'built'),
    },
      setup.job, pieceMutating, limit, names.filter((name) => selfRestoring.includes(name.slice('performance:'.length))));
    // Two pieces of one target in one part are the coarser variant, tried on its own.
    if (split.parts.some((part) => new Set(part.map(pieceTarget)).size !== part.length)) continue;
    const byName = Object.fromEntries(pieces.map((piece) => [unitKey(piece), piece]));
    const parts = split.parts.map((part) => {
      const partPieces = part.map((name) => byName[name]);
      return { pieces: partPieces, predicted: predictPart(partPieces, setup, seconds, mutating, selfRestoring) };
    });
    const candidate = { ...partsSummary(parts, limits), pieceCount: pieces.length, seconds };
    const better = !best
      || (candidate.fit && !best.fit)
      || (candidate.fit === best.fit && (candidate.parts.length < best.parts.length
        || (candidate.parts.length === best.parts.length && (candidate.longest < best.longest
          || (candidate.longest === best.longest && candidate.pieceCount < best.pieceCount)))));
    if (better) best = candidate;
  }
  return { ...best, setup };
}

// Whether a target's pieces in a plan are exactly one way it may run, every group once.
function isVariant(target, pieces, definitions) {
  const keys = pieces.map(unitKey).sort();
  return targetVariants(target, definitions[target]).some((variant) => JSON.stringify(variant.map(unitKey).sort()) === JSON.stringify(keys));
}

// The previous plan's parts for this profile, with targets no longer selected dropped and new ones placed
// where the predicted built time is lowest; null when a target's pieces there are no longer a way it may run.
function previousParts(previousJobs, setup, store, definitions, mutating, selfRestoring, suiteUnits, estimated, targets, limits) {
  if (!previousJobs.length) return null;
  const parts = previousJobs.map((job) => job.targets
    .filter((entry) => targets.includes(entry.name))
    .map((entry) => ({ target: entry.name, groups: entry.groups })));
  const placed = [...new Set(parts.flat().map((piece) => piece.target))];
  if (placed.some((target) => !isVariant(target, parts.flat().filter((piece) => piece.target === target), definitions))) return null;
  const seconds = {};
  for (const part of parts) for (const piece of part) seconds[unitKey(piece)] = pieceSeconds(store, piece, definitions, suiteUnits, estimated);
  for (const target of targets.filter((name) => !placed.includes(name))) {
    const piece = { target, groups: null };
    seconds[unitKey(piece)] = pieceSeconds(store, piece, definitions, suiteUnits, estimated);
    let at = 0;
    let lowest = Infinity;
    parts.forEach((part, index) => {
      const load = predictPart(part, setup, seconds, mutating, selfRestoring).built;
      if (load < lowest) { lowest = load; at = index; }
    });
    parts[at].push(piece);
  }
  const ordered = parts.filter((part) => part.length)
    .map((part) => [...part].sort((left, right) => targets.indexOf(left.target) - targets.indexOf(right.target)));
  return {
    ...partsSummary(ordered.map((part) => ({ pieces: part, predicted: predictPart(part, setup, seconds, mutating, selfRestoring) })), limits),
    seconds,
  };
}

// A profile that restores the shared library image always numbers its jobs, so the workflow can tell them by
// prefix (synthetic-production-library-<n>); another profile numbers them only when it runs as more than one.
function shardNames(profile, parts, targets, numbered) {
  const ordered = parts.map((part, index) => ({ part, index }))
    .sort((left, right) => targets.indexOf(left.part.pieces[0].target) - targets.indexOf(right.part.pieces[0].target)
      || left.index - right.index);
  return ordered.map(({ part }, at) => ({ part, shard: parts.length === 1 && !numbered ? profile : `${profile}-${at + 1}` }));
}

function jobOf(profile, shard, part) {
  return {
    id: `performance:${shard}`,
    suite: 'performance',
    shard,
    profile,
    targets: part.pieces.map((piece) => ({ name: piece.target, groups: piece.groups })),
    units: part.pieces.map(unitKey),
    predicted: part.predicted,
  };
}

function largestUnit(job, seconds) {
  return [...job.units].sort((left, right) => seconds[right] - seconds[left])[0];
}

function planPerformance({
  profiles = PERFORMANCE_PROFILES,
  store,
  previousPlan = null,
  definitions = require('../run-performance-playwright.cjs').PERFORMANCE_TARGETS,
  mutating = databaseMutatingTargets(),
  selfRestoring = selfRestoringTargets(),
  limits = PERFORMANCE_LIMITS,
} = {}) {
  const jobs = [];
  const moves = [];
  const warnings = [];
  const estimated = new Map();
  // A new target's estimate: the median whole target, never a piece or a group inside a run.
  const suiteUnits = Object.keys(store.units).filter((key) => key.startsWith('performance:') && !/[#@]/.test(key));
  for (const [profile, config] of Object.entries(profiles)) {
    const best = planProfile(profile, config, store, definitions, mutating, selfRestoring, suiteUnits, estimated, limits);
    const previousJobs = (previousPlan?.jobs || []).filter((job) => job.suite === 'performance' && job.profile === profile);
    const previous = previousParts(previousJobs, best.setup, store, definitions, mutating, selfRestoring, suiteUnits, estimated, config.targets, limits);
    // Tests stay where the previous plan put them unless a job there is over the limit, the new plan needs a
    // job fewer, or it shortens the longest job by MOVE_GAIN_SECONDS and MOVE_GAIN_SHARE.
    const gain = previous ? previous.longest - best.longest : 0;
    const fewer = previous && best.fit && best.parts.length < previous.parts.length;
    const worthIt = gain >= Math.max(MOVE_GAIN_SECONDS, MOVE_GAIN_SHARE * (previous?.longest ?? 0));
    const keep = previous && previous.fit && (!best.fit || (!fewer && !worthIt));
    const chosen = keep ? previous : best;
    const named = shardNames(profile, chosen.parts, config.targets, config.libraryImage === true).map(({ part, shard }) => jobOf(profile, shard, part));
    if (previous && !keep) {
      const before = new Map(previousJobs.flatMap((job) => job.units.map((unit) => [unit, job.shard])));
      const reason = !previous.fit ? `a ${profile} job was over the limit`
        : fewer ? `${profile} needs ${previous.parts.length - best.parts.length} job fewer`
          : `the longest ${profile} job drops by ${Math.round(gain)} s`;
      for (const job of named) {
        for (const unit of job.units) {
          if (before.has(unit) && before.get(unit) !== job.shard) moves.push({ unit, from: before.get(unit), to: job.shard, reason });
        }
      }
    }
    for (const job of named) {
      if (job.predicted.built > limits.warnSeconds) {
        const unit = largestUnit(job, chosen.seconds);
        const prepare = best.setup.job + best.setup.prepare.built;
        const cause = chosen.seconds[unit] >= prepare
          ? `its largest unit is ${unit.slice('performance:'.length)} (${(chosen.seconds[unit] / 60).toFixed(1)} min)`
          : `its setup and library build take ${(prepare / 60).toFixed(1)} min`;
        warnings.push(`${job.id} is predicted at ${(job.predicted.built / 60).toFixed(1)} min when both image levels miss, `
          + `over the ${limits.warnSeconds / 60} min limit; ${cause}`);
      }
    }
    if (!chosen.fit) {
      const unit = largestUnit({ units: named.flatMap((job) => job.units) }, chosen.seconds);
      warnings.push(`${profile} cannot keep every job within ${limits.worstCaseSeconds / 60} min even in `
        + `${named.length} job${named.length === 1 ? '' : 's'}; its largest unit is ${unit.slice('performance:'.length)} `
        + `(${(chosen.seconds[unit] / 60).toFixed(1)} min), so the plan takes the best it found`);
    }
    jobs.push(...named);
  }
  // Only units the plan runs: other split variants were weighed, not planned.
  const planned = new Set(jobs.flatMap((job) => job.units));
  return {
    jobs,
    moves,
    warnings,
    estimated: [...estimated].filter(([unit]) => planned.has(unit)).map(([unit, source]) => ({ unit, source })),
  };
}

module.exports = {
  PERFORMANCE_LIMITS,
  databaseMutatingTargets,
  jobSeconds,
  pieceSeconds,
  planPerformance,
  selfRestoringTargets,
  splitProfile,
};
