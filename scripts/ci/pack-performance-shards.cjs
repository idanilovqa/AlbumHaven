// Splits a performance profile's targets across CI jobs by measured cost (P9-CI-034).
//
// A performance job prepares its profile once, then runs its targets in the profile's reviewed
// order; after a database-mutating target (run-performance-shard.ps1 $databaseMutatingTargets)
// the next target first gets the prepared database back, unless it reloads its own fixture
// ($selfRestoringTargets). A job therefore costs its setup, its
// preparation, every target and every restore between targets. A profile stays in one job unless
// that job would pass the owner's per-job cap (JOB_CAP_SECONDS); then it takes the fewest jobs
// that fit, each keeping the profile's target order and its own preparation, so every target
// still starts from the same prepared database with its own cold and warm phases.
//
// Refresh the weights from complete runs (several run directories may be merged into one):
//   gh api repos/<owner>/<repo>/actions/runs/<run>/jobs --paginate -q ".jobs[]" > <dir>/jobs.jsonl
//   gh api repos/<owner>/<repo>/actions/jobs/<job>/logs > <dir>/perf-<job>.log   (each performance job)
//   node scripts/ci/pack-performance-shards.cjs refresh <dir>
//   node scripts/ci/pack-performance-shards.cjs plan
const fs = require('node:fs');
const path = require('node:path');
const { PERFORMANCE_PROFILES, PERFORMANCE_SHARDS } = require('./resolve-ci-shard.cjs');
const { planSharedAppUnits, sharedAppBatchGrep } = require('../performance-shared-app-batch.cjs');
const ciTimes = require('./ci-times.cjs');

const repoRoot = path.resolve(__dirname, '..', '..');
const WEIGHTS_PATH = path.join(repoRoot, 'tests', 'ci', 'performance-shard-weights.json');
const RUNNER_PATH = path.join(repoRoot, 'scripts', 'ci', 'run-performance-shard.ps1');
// Owner, 2026-12-07: no CI job over 15 minutes. The cap wins over the job count.
const JOB_CAP_SECONDS = 15 * 60;
const MAXIMUM_PARTS = 6;

function median(values) {
  const sorted = [...values].sort((left, right) => left - right);
  if (!sorted.length) return null;
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

function round(value) {
  return Math.round(value);
}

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

// The profile a CI performance shard runs: a split shard is named <profile>-<part>.
function profileOf(shard, profiles) {
  return Object.hasOwn(profiles, shard) ? shard : shard.replace(/-\d+$/, '');
}

function jobSeconds(targets, profile, jobSetupSeconds, mutating, selfRestoring = []) {
  return targets.reduce((sum, target, index) => (
    sum + profile.targetSeconds[target]
      + (restoresBefore(targets, index, mutating, selfRestoring) ? profile.restoreSeconds : 0)
  ), jobSetupSeconds + profile.prepareSeconds);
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

// Profile shards in, CI shards out, longest first so the slowest jobs take runner slots first.
function planPerformanceShards(
  profileShards,
  weights,
  limitSeconds,
  mutating = databaseMutatingTargets(),
  selfRestoring = selfRestoringTargets(),
) {
  const planned = [];
  for (const [name, config] of Object.entries(profileShards)) {
    const profile = weights.profiles[name];
    if (!profile) throw new Error(`performance profile ${name} has no measured weights`);
    // The cap holds for the slowest preparation measured, not only the median one.
    const slack = (profile.slowestPrepareSeconds ?? profile.prepareSeconds) - profile.prepareSeconds;
    const split = splitProfile(config.targets, profile, weights.jobSetupSeconds, mutating, limitSeconds - slack, selfRestoring);
    split.parts.forEach((targets, index) => planned.push({
      shard: split.parts.length === 1 ? name : `${name}-${index + 1}`,
      config: { ...config, targets },
      seconds: split.seconds[index],
      slowestSeconds: split.seconds[index] + slack,
    }));
  }
  return planned.sort((left, right) => right.seconds - left.seconds);
}

// The CI planner's performance suite (scripts/ci/plan-ci.cjs): one plan per run from the time store
// (scripts/ci/ci-times.cjs). A job is planned for the usual case, a raw library image restored, and must
// also stay within the worst case, both image levels missed and the library built in the job. A target
// that declares split groups (run-performance-playwright.cjs PERFORMANCE_TARGETS[...].split) may run as
// pieces cut only before a group marked cutBefore, each piece in another job with its own app start.
const PERFORMANCE_LIMITS = Object.freeze({ targetSeconds: 15 * 60, worstCaseSeconds: 17 * 60, warnSeconds: 18 * 60 });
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

// Every way a target may run: whole, or cut at any subset of its declared cut points.
function targetVariants(name, definition) {
  const groups = definition?.split?.groups;
  if (!groups) return [[{ target: name, groups: null }]];
  const cuts = groups.map((group, index) => (index > 0 && group.cutBefore ? index : null)).filter((index) => index !== null);
  const variants = [];
  for (let mask = 0; mask < 2 ** cuts.length; mask += 1) {
    const bounds = [0, ...cuts.filter((_, bit) => mask & (2 ** bit)), groups.length];
    variants.push(mask === 0
      ? [{ target: name, groups: null }]
      : bounds.slice(0, -1).map((start, at) => ({ target: name, groups: groups.slice(start, bounds[at + 1]).map((group) => group.name) })));
  }
  return variants;
}

function cartesian(lists) {
  return lists.reduce((combos, list) => combos.flatMap((combo) => list.map((item) => [...combo, item])), [[]]);
}

function profileSetup(store, profile, libraryImage) {
  const prepare = {};
  for (const imageCase of IMAGE_CASES) {
    const key = `performance:${profile}:prepare:${libraryImage ? imageCase : 'built'}`;
    prepare[imageCase] = ciTimes.setupSeconds(store, key) ?? ciTimes.setupSeconds(store, `performance:${profile}:prepare:built`) ?? 0;
  }
  return {
    job: ciTimes.setupSeconds(store, 'performance:job') ?? 0,
    prepare,
    restore: ciTimes.setupSeconds(store, `performance:${profile}:restore`) ?? 0,
  };
}

function pieceSeconds(store, piece, definitions, suiteUnits, estimated) {
  const groups = definitions[piece.target]?.split?.groups;
  const key = unitKey(piece);
  const groupSeconds = (names) => names.reduce((sum, name) => sum + ciTimes.unitSeconds(store, `performance:${piece.target}#${name}`).seconds, 0)
    + (ciTimes.unitSeconds(store, `performance:${piece.target}#start`).seconds);
  if (piece.groups) return groupSeconds(piece.groups);
  const own = ciTimes.unitSeconds(store, key, { suite: suiteUnits });
  if (own.source === 'measured') return own.seconds;
  if (groups && groups.every((group) => ciTimes.sampleCount(store, `performance:${piece.target}#${group.name}`))) {
    return groupSeconds(groups.map((group) => group.name));
  }
  estimated.set(key, own.source);
  return own.seconds;
}

// One part's predicted seconds for each image case.
function predictPart(pieces, setup, seconds, mutating, selfRestoring) {
  const names = pieces.map(unitKey);
  const work = names.reduce((sum, name, index) => sum + seconds[name]
    + (index > 0 && mutating.includes(pieceTarget(pieces[index - 1].target)) && !selfRestoring.includes(pieces[index].target) ? setup.restore : 0), 0);
  return Object.fromEntries(IMAGE_CASES.map((imageCase) => [imageCase, Math.round(setup.job + setup.prepare[imageCase] + work)]));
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
  const setup = profileSetup(store, profile, config.libraryImage === true);
  const limit = Math.min(limits.worstCaseSeconds, limits.targetSeconds - setup.prepare.raw + setup.prepare.built);
  let best = null;
  for (const variant of cartesian(config.targets.map((target) => targetVariants(target, definitions[target])))) {
    const pieces = variant.flat();
    const seconds = Object.fromEntries(pieces.map((piece) => [unitKey(piece), pieceSeconds(store, piece, definitions, suiteUnits, estimated)]));
    const names = pieces.map(unitKey);
    const pieceMutating = names.filter((name) => mutating.includes(pieceTarget(name.slice('performance:'.length))));
    const split = splitProfile(names, { prepareSeconds: setup.prepare.built, restoreSeconds: setup.restore, targetSeconds: seconds },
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

// The previous plan's parts for this profile, with units that no longer exist dropped and new units
// placed where the predicted built time is lowest; null when its pieces are no longer a variant.
function previousParts(previousJobs, setup, store, definitions, mutating, selfRestoring, suiteUnits, estimated, targets, limits) {
  if (!previousJobs.length) return null;
  const pieceByKey = new Map();
  for (const job of previousJobs) {
    for (const entry of job.targets) {
      if (!targets.includes(entry.name)) continue;
      pieceByKey.set(unitKey({ target: entry.name, groups: entry.groups }), { target: entry.name, groups: entry.groups });
    }
  }
  for (const [key, piece] of pieceByKey) {
    if (piece.groups && !targetVariants(piece.target, definitions[piece.target]).some((variant) => variant.some((candidate) => unitKey(candidate) === key))) return null;
  }
  const placed = new Set([...pieceByKey.values()].map((piece) => piece.target));
  const parts = previousJobs.map((job) => job.targets
    .filter((entry) => targets.includes(entry.name))
    .map((entry) => pieceByKey.get(unitKey({ target: entry.name, groups: entry.groups }))));
  const seconds = {};
  for (const part of parts) for (const piece of part) seconds[unitKey(piece)] = pieceSeconds(store, piece, definitions, suiteUnits, estimated);
  for (const target of targets.filter((name) => !placed.has(name))) {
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
  // A piece's whole target must still run: every group exactly once.
  return partsSummary(ordered.map((part) => ({ pieces: part, predicted: predictPart(part, setup, seconds, mutating, selfRestoring) })), limits);
}

function shardNames(profile, parts, targets) {
  const ordered = parts.map((part, index) => ({ part, index }))
    .sort((left, right) => targets.indexOf(left.part.pieces[0].target) - targets.indexOf(right.part.pieces[0].target)
      || left.index - right.index);
  return ordered.map(({ part }, at) => ({ part, shard: parts.length === 1 ? profile : `${profile}-${at + 1}` }));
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
  return [...job.units].sort((left, right) => (seconds[right] ?? 0) - (seconds[left] ?? 0))[0];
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
  const suiteUnits = Object.keys(store.units).filter((key) => key.startsWith('performance:') && !key.includes('#'));
  for (const [profile, config] of Object.entries(profiles)) {
    const best = planProfile(profile, config, store, definitions, mutating, selfRestoring, suiteUnits, estimated, limits);
    const previousJobs = (previousPlan?.jobs || []).filter((job) => job.suite === 'performance' && job.profile === profile);
    const previous = previousParts(previousJobs, best.setup, store, definitions, mutating, selfRestoring, suiteUnits, estimated, config.targets, limits);
    const gain = previous ? previous.longest - best.longest : 0;
    const keep = previous && previous.fit
      && previous.parts.length <= best.parts.length + (best.fit ? 0 : 1)
      && gain < Math.max(MOVE_GAIN_SECONDS, MOVE_GAIN_SHARE * previous.longest);
    const chosen = keep ? previous : best;
    const named = shardNames(profile, chosen.parts, config.targets).map(({ part, shard }) => jobOf(profile, shard, part));
    if (previous && !keep) {
      const before = new Map(previousJobs.flatMap((job) => job.units.map((unit) => [unit, job.shard])));
      const reason = previous.fit
        ? `the longest ${profile} job drops by ${Math.round(gain)} s`
        : `a ${profile} job was over the limit`;
      for (const job of named) {
        for (const unit of job.units) {
          if (before.has(unit) && before.get(unit) !== job.shard) moves.push({ unit, from: before.get(unit), to: job.shard, reason });
        }
      }
    }
    for (const job of named) {
      if (job.predicted.built > limits.warnSeconds) {
        const unit = largestUnit(job, best.seconds);
        const prepare = best.setup.job + best.setup.prepare.built;
        const cause = (best.seconds[unit] ?? 0) >= prepare
          ? `its largest unit is ${unit.slice('performance:'.length)} (${((best.seconds[unit] ?? 0) / 60).toFixed(1)} min)`
          : `its setup and library build take ${(prepare / 60).toFixed(1)} min`;
        warnings.push(`${job.id} is predicted at ${(job.predicted.built / 60).toFixed(1)} min when both image levels miss, over the 18 min limit; ${cause}`);
      }
    }
    jobs.push(...named);
  }
  return {
    jobs,
    moves,
    warnings,
    estimated: [...estimated].map(([unit, source]) => ({ unit, source })),
  };
}

function readJobs(runDirectory) {
  return fs.readFileSync(path.join(runDirectory, 'jobs.jsonl'), 'utf8')
    .split(/\r?\n/).filter(Boolean).map((line) => JSON.parse(line));
}

// The members of a shared-app unit share one Playwright summary; each member's span ends at its own
// last passing test, so a member owns its own tests and the first member also the one app start.
function memberEnds(members, passes, unitEnd, targetsByName) {
  const ends = members.map((member) => {
    const pattern = new RegExp(sharedAppBatchGrep([targetsByName[member]]));
    return passes.filter(({ title }) => pattern.test(title)).at(-1)?.at;
  });
  ends[ends.length - 1] = unitEnd;
  return ends.every((at, index) => at !== undefined && (index === 0 || at >= ends[index - 1])) ? ends : null;
}

// Each unit's span runs from the previous unit's Playwright summary (or the step start) to its own;
// a span the shard restored before also holds that restore, the first holds preparation. A
// golden-image shard logs where its preparation and each restore end (the "verified" line after
// the build or the clone), so there the lead before a target is measured, not estimated.
function measureJob(job, log, targets, mutating, selfRestoring, targetsByName) {
  const step = job.steps.find((candidate) => /^Run sequential isolated performance shard/.test(candidate.name));
  if (!step || job.conclusion !== 'success') return null;
  const start = Date.parse(step.started_at);
  const end = Date.parse(step.completed_at);
  const summaries = [];
  const verified = [];
  const passes = [];
  for (const line of log.split(/\r?\n/)) {
    const at = Date.parse(line.slice(0, 28));
    if (!(at >= start && at <= end)) continue;
    const text = line.slice(29).replace(/^\[performance-progress [^\]]*\]/, '');
    if (/^\[performance-image\] .*"golden_image": "verified"/.test(text)) verified.push(at);
    const pass = text.match(/^\s+ok\s+\d+ \[[^\]]*\] › (.*)$/);
    if (pass) passes.push({ at, title: pass[1] });
    const summary = text.match(/^\s+\d+ passed \((?:(\d+(?:\.\d+)?)m)?\s*(?:(\d+(?:\.\d+)?)s)?\)/);
    if (summary) summaries.push({ at, seconds: Number(summary[1] || 0) * 60 + Number(summary[2] || 0) });
  }
  const units = planSharedAppUnits(targets);
  if (summaries.length !== units.length) return null;
  const spans = [];
  let index = 0;
  for (const [at, unit] of units.entries()) {
    const from = at ? summaries[at - 1].at : start;
    const afterMutation = restoresBefore(targets, index, mutating, selfRestoring);
    // The first verification after the previous unit ends the build or clone; any later one
    // belongs to the unit's own work.
    const ready = (index === 0 || afterMutation)
      ? verified.find((value) => value > from && value < summaries[at].at)
      : undefined;
    const lead = ready === undefined ? null : (ready - from) / 1000;
    if (unit.length === 1) {
      spans.push({ target: unit[0], seconds: summaries[at].seconds, span: (summaries[at].at - from) / 1000, afterMutation, lead });
    } else {
      const ends = memberEnds(unit, passes.filter((pass) => pass.at > from && pass.at <= summaries[at].at), summaries[at].at, targetsByName);
      if (!ends) return null;
      // A member's own Playwright time is not logged, so members never estimate the harness.
      unit.forEach((target, member) => spans.push({
        target,
        seconds: null,
        span: (ends[member] - (member ? ends[member - 1] : from)) / 1000,
        afterMutation: member === 0 && afterMutation,
        lead: member === 0 ? lead : null,
      }));
    }
    index += unit.length;
  }
  return {
    setup: (Date.parse(job.completed_at) - Date.parse(job.started_at)) / 1000 - (end - start) / 1000,
    spans,
  };
}

function measurePerformanceWeights(
  runDirectory,
  profileShards,
  source,
  mutating = databaseMutatingTargets(),
  selfRestoring = selfRestoringTargets(),
  targetsByName = require('../run-performance-playwright.cjs').PERFORMANCE_TARGETS,
) {
  const jobs = readJobs(runDirectory);
  const measured = [];
  for (const job of jobs) {
    const shard = String(job.name).match(/^E2E Performance: (.+)$/)?.[1];
    const logPath = path.join(runDirectory, `perf-${job.id}.log`);
    if (!shard || !fs.existsSync(logPath)) continue;
    const profile = profileOf(shard, profileShards);
    const log = fs.readFileSync(logPath, 'utf8');
    // The targets this job ran, as its target loop logged them: the plan may have moved since.
    const ran = log.match(/Run foreach \(\$target in "([a-z0-9,-]+)"\.Split\(','\)\)/)?.[1]?.split(',');
    const targets = ran || PERFORMANCE_SHARDS[shard]?.targets || profileShards[profile]?.targets;
    const result = targets && measureJob(job, log, targets, mutating, selfRestoring, targetsByName);
    if (result) measured.push({ profile, ...result });
  }
  const harness = median(measured.flatMap(({ spans }) => spans
    .filter((span, index) => index > 0 && !span.afterMutation && span.seconds !== null)
    .map((span) => span.span - span.seconds)));
  const profiles = {};
  for (const name of Object.keys(profileShards)) {
    const runs = measured.filter((entry) => entry.profile === name);
    if (!runs.length) continue;
    const spans = runs.flatMap((entry) => entry.spans);
    const lead = (span) => span.lead ?? span.span - span.seconds - harness;
    const prepareSeconds = median(runs.map(({ spans: [first] }) => lead(first)));
    const restoreSeconds = median(spans.filter((span) => span.afterMutation).map(lead)) ?? 0;
    // A target owns its whole span except the preparation or restore that came before it, so
    // work a target does for itself (cold-start restores the deploy state) stays its own. A
    // measured lead is that job's own; an estimated one is the profile's median.
    const targetSeconds = {};
    for (const target of new Set(spans.map((span) => span.target))) {
      targetSeconds[target] = round(median(runs.flatMap((entry) => entry.spans
        .map((span, index) => ({ span, index })))
        .filter(({ span }) => span.target === target)
        .map(({ span, index }) => {
          if (index > 0 && !span.afterMutation) return span.span;
          return span.span - (span.lead ?? (index === 0 ? prepareSeconds : restoreSeconds));
        })));
    }
    profiles[name] = {
      prepareSeconds: round(prepareSeconds),
      slowestPrepareSeconds: round(Math.max(...runs.map(({ spans: [first] }) => lead(first)))),
      restoreSeconds: round(restoreSeconds),
      targetSeconds,
    };
  }
  return {
    schemaVersion: 1,
    source,
    jobSetupSeconds: round(median(measured.map((entry) => entry.setup))),
    profiles,
  };
}

function main(argv = process.argv.slice(2)) {
  const [command, ...rest] = argv;
  if (command === 'refresh') {
    const directory = rest.find((argument) => !argument.startsWith('--'));
    if (!directory) throw new Error('refresh needs a run directory');
    const source = rest.find((argument) => argument.startsWith('--source='))?.slice('--source='.length)
      || path.basename(path.resolve(directory));
    const weights = measurePerformanceWeights(directory, PERFORMANCE_PROFILES, source);
    fs.writeFileSync(WEIGHTS_PATH, `${JSON.stringify(weights, null, 2)}\n`, 'utf8');
    return 0;
  }
  if (command === 'plan') {
    const weights = JSON.parse(fs.readFileSync(WEIGHTS_PATH, 'utf8'));
    for (const { shard, config, seconds, slowestSeconds } of planPerformanceShards(PERFORMANCE_PROFILES, weights, JOB_CAP_SECONDS)) {
      const over = slowestSeconds > JOB_CAP_SECONDS ? '  OVER THE CAP' : '';
      process.stdout.write(`${shard}: ${(seconds / 60).toFixed(1)} min (slowest preparation ${(slowestSeconds / 60).toFixed(1)})${over}  ${config.targets.join(',')}\n`);
    }
    return 0;
  }
  throw new Error('Usage: pack-performance-shards.cjs <refresh <run-dir>|plan>');
}

if (require.main === module) process.exitCode = main();

module.exports = {
  JOB_CAP_SECONDS,
  PERFORMANCE_LIMITS,
  planPerformance,
  targetVariants,
  databaseMutatingTargets,
  jobSeconds,
  measurePerformanceWeights,
  planPerformanceShards,
  selfRestoringTargets,
  splitProfile,
};
