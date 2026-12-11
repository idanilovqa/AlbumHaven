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
  databaseMutatingTargets,
  jobSeconds,
  measurePerformanceWeights,
  planPerformanceShards,
  selfRestoringTargets,
  splitProfile,
};
