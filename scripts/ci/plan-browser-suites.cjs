'use strict';

// The CI planner's browser suites (scripts/ci/plan-ci.cjs): the component, phone and Phase 7 Playwright suites, split
// by spec file. Every spec file under a suite's testDir is one unit (<suite>:<file>), planned exactly once; the groups,
// their workers and Phase 7's fixed jobs are tests/ci/ci-plan-constraints.json. A group takes the fewest jobs whose
// predicted time stays within JOB_LIMITS.targetSeconds; a job's time is its measured setup, a switch per further
// suite, and its files' summed test time spread over the group's workers. Files stay in their previous job unless a
// job there is over the limit, fewer jobs suffice, or the longest job gains MOVE_GAIN_SECONDS and MOVE_GAIN_SHARE.

const fs = require('node:fs');
const path = require('node:path');

const ciTimes = require('./ci-times.cjs');

const REPO_ROOT = path.join(__dirname, '..', '..');
const BROWSER_CONSTRAINTS = JSON.parse(fs.readFileSync(path.join(REPO_ROOT, 'tests', 'ci', 'ci-plan-constraints.json'), 'utf8')).browser;
const MAXIMUM_JOBS = 12;
const MOVE_GAIN_SECONDS = 60;
const MOVE_GAIN_SHARE = 0.05;

// A suite's spec files, repository-relative with forward slashes, in path order.
function browserSpecFiles(testDir, repoRoot = REPO_ROOT) {
  const root = path.join(repoRoot, testDir);
  if (!fs.existsSync(root)) return [];
  const walk = (directory) => fs.readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(directory, entry.name);
    if (entry.isDirectory()) return walk(full);
    return /\.spec\.[cm]?[jt]s$/.test(entry.name) ? [path.relative(repoRoot, full).replaceAll('\\', '/')] : [];
  });
  return walk(root).sort();
}

// The longest lane when the files are spread over the workers, the longest first.
function lanesSeconds(seconds, workers) {
  const lanes = new Array(workers).fill(0);
  for (const value of [...seconds].sort((left, right) => right - left)) lanes[lanes.indexOf(Math.min(...lanes))] += value;
  return Math.max(...lanes);
}

function groupSetup(store, group) {
  return {
    job: ciTimes.setupSeconds(store, `${group}:job`) ?? 0,
    switch: ciTimes.setupSeconds(store, `${group}:switch`) ?? 0,
  };
}

function suiteOf(unit) {
  return unit.slice(0, unit.indexOf(':'));
}

// A job's time: its setup, a switch per further suite, its files spread over the workers, and then the group's
// alone files (ci-plan-constraints.json) one after another on one worker.
function predict(units, seconds, setup, { workers, alone }) {
  const suites = new Set(units.map(suiteOf)).size;
  const shared = units.filter((unit) => !alone.has(unit)).map((unit) => seconds[unit]);
  const serial = units.filter((unit) => alone.has(unit)).reduce((sum, unit) => sum + seconds[unit], 0);
  return Math.round(setup.job + Math.max(suites - 1, 0) * setup.switch + lanesSeconds(shared, workers) + serial);
}

// The fewest jobs that fit, the files placed longest first on the job predicted to end first.
function packGroup(units, seconds, setup, workers, limits) {
  let best = null;
  for (let count = 1; count <= Math.min(MAXIMUM_JOBS, units.length); count += 1) {
    const bins = Array.from({ length: count }, () => []);
    for (const unit of [...units].sort((left, right) => seconds[right] - seconds[left] || left.localeCompare(right))) {
      const loads = bins.map((bin) => predict([...bin, unit], seconds, setup, workers));
      bins[loads.indexOf(Math.min(...loads))].push(unit);
    }
    const candidate = summary(bins, seconds, setup, workers, limits);
    if (!best || candidate.longest < best.longest) best = candidate;
    if (candidate.fit) return candidate;
  }
  return best;
}

function summary(bins, seconds, setup, workers, limits) {
  const predicted = bins.map((bin) => predict(bin, seconds, setup, workers));
  const longest = Math.max(...predicted);
  return { bins, predicted, longest, fit: longest <= limits.targetSeconds };
}

// Names the new bins after the previous jobs they share the most files with, so a kept file is not logged as moved.
function nameBins(group, bins, previousJobs) {
  const free = previousJobs.map((job) => job.id);
  const names = new Array(bins.length).fill(null);
  const pairs = bins.flatMap((bin, index) => previousJobs.map((job) => ({
    index, id: job.id, shared: bin.filter((unit) => job.units.includes(unit)).length,
  }))).filter((pair) => pair.shared > 0).sort((left, right) => right.shared - left.shared);
  for (const { index, id } of pairs) {
    if (names[index] || !free.includes(id)) continue;
    names[index] = id;
    free.splice(free.indexOf(id), 1);
  }
  let next = 1;
  return names.map((name) => {
    if (name) return name;
    while (previousJobs.some((job) => job.id === `${group}:${next}`) || names.includes(`${group}:${next}`)) next += 1;
    const id = `${group}:${next}`;
    next += 1;
    return id;
  });
}

function jobOf(group, id, units, predicted, config) {
  const files = {};
  for (const suite of Object.keys(config.suites)) {
    const own = units.filter((unit) => suiteOf(unit) === suite).map((unit) => unit.slice(suite.length + 1)).sort();
    if (own.length) files[suite] = own;
  }
  return {
    id, suite: 'browser', group, shard: id.slice(group.length + 1), files,
    units: Object.entries(files).flatMap(([suite, list]) => list.map((file) => `${suite}:${file}`)),
    predicted: { usual: predicted },
  };
}

function planGroup(group, config, { suites, store, previousPlan, limits, listFiles, estimated }) {
  const units = suites.flatMap((suite) => listFiles(config.suites[suite].testDir).map((file) => `${suite}:${file}`));
  const seconds = {};
  for (const suite of suites) {
    const measured = Object.keys(store.units).filter((key) => key.startsWith(`${suite}:`));
    for (const unit of units.filter((name) => suiteOf(name) === suite)) {
      const own = ciTimes.unitSeconds(store, unit, { suite: measured });
      seconds[unit] = own.seconds;
      if (own.source !== 'measured') estimated.push({ unit, source: own.source });
    }
  }
  const setup = groupSetup(store, group);
  const workers = { workers: config.workers || 1, alone: new Set(units.filter((unit) => (config.alone || []).includes(unit.slice(unit.indexOf(':') + 1)))) };
  if (!units.length) return { jobs: [], moves: [], warnings: [`${group} has no spec files to plan`], seconds };
  if (config.fixedJobs) {
    const placeOf = (unit) => Object.entries(config.pinned || {})
      .find(([, files]) => files.includes(unit.slice(unit.indexOf(':') + 1)))?.[0] || config.otherwise;
    const jobs = config.fixedJobs.map((name) => {
      const own = units.filter((unit) => placeOf(unit) === name);
      return jobOf(group, `${group}:${name}`, own, predict(own, seconds, setup, workers), config);
    }).filter((job) => job.units.length);
    return { jobs, moves: [], warnings: [], seconds };
  }
  const best = packGroup(units, seconds, setup, workers, limits);
  const previousJobs = (previousPlan?.jobs || []).filter((job) => job.group === group);
  let chosen = best;
  let moves = [];
  if (previousJobs.length) {
    const bins = previousJobs.map((job) => job.units.filter((unit) => units.includes(unit)));
    for (const unit of units.filter((name) => !bins.flat().includes(name))) {
      const loads = bins.map((bin) => predict([...bin, unit], seconds, setup, workers));
      bins[loads.indexOf(Math.min(...loads))].push(unit);
    }
    const kept = summary(bins.filter((bin) => bin.length), seconds, setup, workers, limits);
    const gain = kept.longest - best.longest;
    const fewer = best.fit && best.bins.length < kept.bins.length;
    const worthIt = gain >= Math.max(MOVE_GAIN_SECONDS, MOVE_GAIN_SHARE * kept.longest);
    if (kept.fit && (!best.fit || (!fewer && !worthIt))) {
      chosen = { ...kept, names: previousJobs.filter((job, index) => bins[index].length).map((job) => job.id) };
    } else {
      const reason = !kept.fit ? `a ${group} job was over the limit`
        : fewer ? `${group} needs ${kept.bins.length - best.bins.length} job fewer`
          : `the longest ${group} job drops by ${Math.round(gain)} s`;
      const names = nameBins(group, best.bins, previousJobs);
      const before = new Map(previousJobs.flatMap((job) => job.units.map((unit) => [unit, job.id])));
      moves = best.bins.flatMap((bin, index) => bin.filter((unit) => before.has(unit) && before.get(unit) !== names[index])
        .map((unit) => ({ unit, from: before.get(unit), to: names[index], reason })));
      chosen = { ...best, names };
    }
  }
  const names = chosen.names || chosen.bins.map((bin, index) => `${group}:${index + 1}`);
  const jobs = chosen.bins.map((bin, index) => jobOf(group, names[index], bin, chosen.predicted[index], config))
    .sort((left, right) => Number(left.shard) - Number(right.shard));
  const warnings = [];
  if (!chosen.fit) {
    const largest = [...units].sort((left, right) => seconds[right] - seconds[left])[0];
    warnings.push(`${group} cannot keep every job within ${limits.targetSeconds / 60} min even in ${jobs.length} jobs; `
      + `its largest unit is ${largest} (${(seconds[largest] / 60).toFixed(1)} min), so the plan takes the best it found`);
  }
  for (const job of jobs.filter((entry) => entry.predicted.usual > limits.warnSeconds)) {
    warnings.push(`${job.id} is predicted at ${(job.predicted.usual / 60).toFixed(1)} min, over the ${limits.warnSeconds / 60} min limit`);
  }
  return { jobs, moves, warnings, seconds };
}

// The group a suite runs in.
function groupOf(suite) {
  const group = Object.keys(BROWSER_CONSTRAINTS).find((name) => BROWSER_CONSTRAINTS[name].suites[suite]);
  if (!group) throw new Error(`unknown browser suite ${suite}`);
  return group;
}

// Plans the selected suites, each in its group's jobs.
function planBrowser({
  suites, store, previousPlan = null, limits = ciTimes.JOB_LIMITS, listFiles = (testDir) => browserSpecFiles(testDir),
} = {}) {
  const jobs = [];
  const moves = [];
  const warnings = [];
  const estimated = [];
  const groups = Object.keys(BROWSER_CONSTRAINTS).filter((group) => suites.some((suite) => groupOf(suite) === group));
  for (const group of groups) {
    const config = BROWSER_CONSTRAINTS[group];
    const own = Object.keys(config.suites).filter((suite) => suites.includes(suite));
    const planned = planGroup(group, config, { suites: own, store, previousPlan, limits, listFiles, estimated });
    jobs.push(...planned.jobs);
    moves.push(...planned.moves);
    warnings.push(...planned.warnings);
  }
  return { jobs, moves, warnings, estimated };
}

module.exports = { BROWSER_CONSTRAINTS, browserSpecFiles, groupOf, lanesSeconds, planBrowser, predict };
