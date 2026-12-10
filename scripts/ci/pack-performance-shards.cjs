// Splits a performance profile's targets across CI jobs by measured cost (P9-CI-034).
//
// A performance job prepares its profile once, then runs its targets in the profile's reviewed
// order; after a database-mutating target (run-performance-shard.ps1 $databaseMutatingTargets)
// the next target first gets the prepared database back, unless it reloads its own fixture
// ($selfRestoringTargets). A job therefore costs its setup, its
// preparation, every target and every restore between targets. A profile stays in one job unless
// that job would outlast the longest functional shard; then it takes the fewest jobs that fit,
// each keeping the profile's target order and its own preparation, so every target still starts
// from the same prepared database with its own cold and warm phases.
//
// Refresh the weights from a complete run:
//   gh api repos/<owner>/<repo>/actions/runs/<run>/jobs --paginate -q ".jobs[]" > <dir>/jobs.jsonl
//   gh api repos/<owner>/<repo>/actions/jobs/<job>/logs > <dir>/perf-<job>.log   (each performance job)
//   node scripts/ci/pack-performance-shards.cjs refresh <dir>
//   node scripts/ci/pack-performance-shards.cjs plan
const fs = require('node:fs');
const path = require('node:path');
const { PERFORMANCE_PROFILES, PERFORMANCE_SHARDS } = require('./resolve-ci-shard.cjs');
const { planSharedAppUnits } = require('../performance-shared-app-batch.cjs');

const repoRoot = path.resolve(__dirname, '..', '..');
const WEIGHTS_PATH = path.join(repoRoot, 'tests', 'ci', 'performance-shard-weights.json');
const RUNNER_PATH = path.join(repoRoot, 'scripts', 'ci', 'run-performance-shard.ps1');
const MAXIMUM_PARTS = 3;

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
// A shared-app batch (performance-shared-app-batch.cjs) is one unit placed whole in one job: its
// members share one app start, which their measured weights already count once.
function splitProfile(targets, profile, jobSetupSeconds, mutating, limitSeconds, selfRestoring = []) {
  const units = planSharedAppUnits(targets);
  let best = null;
  for (let parts = 1; parts <= Math.min(MAXIMUM_PARTS, units.length); parts += 1) {
    for (let code = 0; code < parts ** units.length; code += 1) {
      const split = Array.from({ length: parts }, () => []);
      let rest = code;
      for (const unit of units) {
        split[rest % parts].push(...unit);
        rest = Math.floor(rest / parts);
      }
      // Part 1 keeps the profile's first target; empty parts are not jobs.
      if (split.some((part) => !part.length) || split[0][0] !== targets[0]) continue;
      const seconds = split.map((part) => jobSeconds(part, profile, jobSetupSeconds, mutating, selfRestoring));
      const longest = Math.max(...seconds);
      const total = seconds.reduce((sum, value) => sum + value, 0);
      if (!best || longest < best.longest || (longest === best.longest && total < best.total)) {
        best = { parts: split, seconds, longest, total };
      }
    }
    if (best.longest <= limitSeconds) break;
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
    const split = splitProfile(config.targets, profile, weights.jobSetupSeconds, mutating, limitSeconds, selfRestoring);
    split.parts.forEach((targets, index) => planned.push({
      shard: split.parts.length === 1 ? name : `${name}-${index + 1}`,
      config: { ...config, targets },
      seconds: split.seconds[index],
    }));
  }
  return planned.sort((left, right) => right.seconds - left.seconds);
}

function readJobs(runDirectory) {
  return fs.readFileSync(path.join(runDirectory, 'jobs.jsonl'), 'utf8')
    .split(/\r?\n/).filter(Boolean).map((line) => JSON.parse(line));
}

// Each target's span runs from the previous target's Playwright summary (or the step start) to
// its own; a span the shard restored before also holds that restore, the first holds preparation.
function measureJob(job, log, targets, mutating, selfRestoring) {
  const step = job.steps.find((candidate) => /^Run sequential isolated performance shard/.test(candidate.name));
  if (!step || job.conclusion !== 'success') return null;
  const start = Date.parse(step.started_at);
  const end = Date.parse(step.completed_at);
  const summaries = [];
  for (const line of log.split(/\r?\n/)) {
    const at = Date.parse(line.slice(0, 28));
    const summary = line.slice(29).match(/^\s+\d+ passed \((?:(\d+(?:\.\d+)?)m)?\s*(?:(\d+(?:\.\d+)?)s)?\)/);
    if (summary && at >= start && at <= end) {
      summaries.push({ at, seconds: Number(summary[1] || 0) * 60 + Number(summary[2] || 0) });
    }
  }
  if (summaries.length !== targets.length) return null;
  const spans = summaries.map((summary, index) => ({
    target: targets[index],
    seconds: summary.seconds,
    span: (summary.at - (index ? summaries[index - 1].at : start)) / 1000,
    afterMutation: restoresBefore(targets, index, mutating, selfRestoring),
  }));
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
) {
  const jobs = readJobs(runDirectory);
  const measured = [];
  for (const job of jobs) {
    const shard = String(job.name).match(/^E2E Performance: (.+)$/)?.[1];
    const logPath = path.join(runDirectory, `perf-${job.id}.log`);
    if (!shard || !fs.existsSync(logPath)) continue;
    const profile = profileOf(shard, profileShards);
    const targets = PERFORMANCE_SHARDS[shard]?.targets || profileShards[profile]?.targets;
    const result = targets && measureJob(job, fs.readFileSync(logPath, 'utf8'), targets, mutating, selfRestoring);
    if (result) measured.push({ profile, ...result });
  }
  const harness = median(measured.flatMap(({ spans }) => spans
    .filter((span, index) => index > 0 && !span.afterMutation)
    .map((span) => span.span - span.seconds)));
  const profiles = {};
  for (const name of Object.keys(profileShards)) {
    const runs = measured.filter((entry) => entry.profile === name);
    if (!runs.length) continue;
    const spans = runs.flatMap((entry) => entry.spans);
    const prepareSeconds = median(runs.map(({ spans: [first] }) => first.span - first.seconds - harness));
    const restoreSeconds = median(spans.filter((span) => span.afterMutation)
      .map((span) => span.span - span.seconds - harness)) ?? 0;
    // A target owns its whole span except the preparation or restore that came before it, so
    // work a target does for itself (cold-start restores the deploy state) stays its own.
    const targetSeconds = {};
    for (const target of new Set(spans.map((span) => span.target))) {
      targetSeconds[target] = round(median(runs.flatMap((entry) => entry.spans
        .map((span, index) => ({ span, index })))
        .filter(({ span }) => span.target === target)
        .map(({ span, index }) => span.span
          - (index === 0 ? prepareSeconds : 0)
          - (span.afterMutation ? restoreSeconds : 0))));
    }
    profiles[name] = {
      prepareSeconds: round(prepareSeconds),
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
    const functional = require('../../tests/ci/functional-shards.json');
    const limit = Math.max(...functional.shards.map((shard) => shard.predictedSeconds));
    for (const { shard, config, seconds } of planPerformanceShards(PERFORMANCE_PROFILES, weights, limit)) {
      process.stdout.write(`${shard}: ${(seconds / 60).toFixed(1)} min  ${config.targets.join(',')}\n`);
    }
    return 0;
  }
  throw new Error('Usage: pack-performance-shards.cjs <refresh <run-dir>|plan>');
}

if (require.main === module) process.exitCode = main();

module.exports = {
  databaseMutatingTargets,
  jobSeconds,
  measurePerformanceWeights,
  planPerformanceShards,
  selfRestoringTargets,
  splitProfile,
};
