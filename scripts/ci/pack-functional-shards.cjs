// Assigns functional E2E cases to CI shards by measured cost (P9-CI-034).
//
// The unit of assignment is a complete invocation group, exactly as the shard runner executes it
// (validate-functional-shards.cjs functionalInvocationGroups): each mutator and each isolated
// setup group is one invocation that stays whole; read-only cases share one invocation per shard,
// so a shard pays that invocation's setup only once. A group costs its cases' measured seconds
// plus the measured per-invocation setup; a shard also pays the measured per-job setup.
// Groups are placed longest first onto the shard where they finish earliest, never into a wave
// whose ownership rules they would break. A full repack also lists the shards longest first.
//
// Refresh the weights from complete runs (the way tests/py/pytest_shards.py does for Python):
//   gh run download <run> -p "functional-blob-*" -D <dir>
//   gh api repos/<owner>/<repo>/actions/runs/<run>/jobs --paginate -q ".jobs[]" > <dir>/jobs.jsonl
//   node scripts/ci/pack-functional-shards.cjs refresh <dir> [<dir> ...]
// A case missing from the weights (a new one) weighs the median case.
//
// The assignment is stable (P9-CI-031). `pack` is incremental: every case keeps the shard it has in
// the base contract (by default the one on origin/main), a removed case just leaves, and each new
// case (one written anywhere into the contract) goes where it finishes earliest. No other case moves
// and the shards keep their names. Moving cases is always an explicit, owner-approved request:
//   node scripts/ci/pack-functional-shards.cjs pack [--base=<git ref>]
//   node scripts/ci/pack-functional-shards.cjs rebalance --max-moves=<N>
//   node scripts/ci/pack-functional-shards.cjs pack-full [--shards=N] [--exclusive-shards=M]
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const { readShardBlobs } = require('./playwright-blob-timings.cjs');
const { functionalInvocationGroups, executionWavesForShard } = require('./validate-functional-shards.cjs');

const repoRoot = path.resolve(__dirname, '..', '..');
const CONTRACT_PATH = path.join(repoRoot, 'tests', 'ci', 'functional-shards.json');
const WEIGHTS_PATH = path.join(repoRoot, 'tests', 'ci', 'functional-shard-weights.json');
const MATRIX_PATH = path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json');
const CASE_FIELDS = ['config', 'project', 'test', 'case', 'area', 'relatedAreas', 'suite', 'appEnvironment', 'runnerExclusive'];

function readJson(filePath) {
  return JSON.parse(fs.readFileSync(filePath, 'utf8'));
}

function writeJson(filePath, value) {
  fs.writeFileSync(filePath, `${JSON.stringify(value, null, 2)}\n`, 'utf8');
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

function readJobs(runDirectory) {
  for (const name of ['jobs.jsonl', 'jobs.json']) {
    const filePath = path.join(runDirectory, name);
    if (!fs.existsSync(filePath)) continue;
    const text = fs.readFileSync(filePath, 'utf8').trim();
    const parsed = text.startsWith('[') || text.startsWith('{"jobs"')
      ? JSON.parse(text)
      : text.split(/\r?\n/).filter(Boolean).map((line) => JSON.parse(line));
    return Array.isArray(parsed) ? parsed : parsed.jobs;
  }
  return [];
}

// One run directory: functional-blob-<shard>-<attempt>/ folders of invocation blobs and the
// run's jobs (for each job's whole duration). Only passing invocations measure a case. A job
// running shards as lanes (P9-CI-041, laneJobs: shard -> job name) is set up once; its setup is
// what its longest lane leaves of the job's duration.
function measureRun(runDirectory, laneJobs = new Map()) {
  const jobs = readJobs(runDirectory);
  const cases = new Map();
  const invocationSeconds = [];
  const jobSeconds = [];
  const laneSeconds = new Map();
  for (const folder of fs.readdirSync(runDirectory)) {
    const match = folder.match(/^functional-blob-(.+)-\d+$/);
    if (!match) continue;
    const invocations = readShardBlobs(path.join(runDirectory, folder));
    for (const [index, invocation] of invocations.entries()) {
      const testSeconds = invocation.tests.reduce((sum, result) => sum + result.seconds, 0);
      // The first invocation's setup runs before its blob starts; the job total covers it.
      if (index > 0) invocationSeconds.push(invocation.wallSeconds - testSeconds);
      for (const result of invocation.tests) {
        if (result.status !== 'passed') continue;
        cases.set(weightKey({ config: invocation.config, project: invocation.project, test: result.file, case: result.title }), result.seconds);
      }
    }
    if (!invocations.length) continue;
    const jobName = laneJobs.get(match[1]) || match[1];
    const wallSeconds = invocations.reduce((sum, invocation) => sum + invocation.wallSeconds, 0);
    laneSeconds.set(jobName, Math.max(laneSeconds.get(jobName) || 0, wallSeconds));
  }
  for (const [jobName, wallSeconds] of laneSeconds) {
    const job = jobs.find((candidate) => candidate.name === `E2E: ${jobName}`);
    if (job) jobSeconds.push((Date.parse(job.completed_at) - Date.parse(job.started_at)) / 1000 - wallSeconds);
  }
  return { cases, invocationSeconds, jobSeconds };
}

function laneJobsOf(contract) {
  return new Map((contract?.jobs || []).flatMap((job) => job.lanes.map((lane) => [lane, job.name])));
}

function measureFunctionalWeights(runDirectories, source, laneJobs = new Map()) {
  const runs = runDirectories.map((directory) => measureRun(directory, laneJobs));
  const keys = [...new Set(runs.flatMap((run) => [...run.cases.keys()]))].sort();
  return {
    schemaVersion: 1,
    source,
    jobSetupSeconds: round(median(runs.flatMap((run) => run.jobSeconds))),
    invocationSetupSeconds: round(median(runs.flatMap((run) => run.invocationSeconds))),
    cases: Object.fromEntries(keys.map((key) => [
      key,
      round(median(runs.filter((run) => run.cases.has(key)).map((run) => run.cases.get(key)))),
    ])),
  };
}

function contractCases(contract) {
  return contract.shards.flatMap((shard) => shard.invocations.flatMap((invocation) => (
    invocation.cases.map((ownedCase) => ({ ...ownedCase, config: invocation.config, project: invocation.project }))
  )));
}

function caseSecondsFor(weights) {
  const fallback = median(Object.values(weights.cases));
  return (ownedCase) => weights.cases[weightKey(ownedCase)] ?? fallback;
}

// Seconds one shard takes: its job setup plus every invocation it runs, each with its setup.
function predictShardSeconds(shard, matrixRows, weights) {
  const caseSeconds = caseSecondsFor(weights);
  const invocations = executionWavesForShard(shard, matrixRows).flatMap((wave) => wave.invocations);
  return round(weights.jobSetupSeconds + invocations.reduce((sum, invocation) => (
    sum + weights.invocationSetupSeconds + invocation.cases.reduce((total, ownedCase) => total + caseSeconds(ownedCase), 0)
  ), 0));
}

// The shard's ownership of this wave once it also runs these rows, or null when that would put a
// second global mutation, or a second owner of one database or filesystem copy, in the wave.
function waveWith(shard, wave, rows) {
  const owned = shard.waves.get(wave) || { global: 0, identities: new Set() };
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
// read-only invocation on its own (it joins its shard's one shared invocation).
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
  // Ties break on case identity, never on input position, so packing a packed contract again
  // gives the same assignment.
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
    if (!best) throw new Error(`no functional shard can own ${item.cases[0].case} without breaking its wave ownership`);
    place(item, best);
  }
}

// A bin holding these cases, with their seconds, shared invocations and wave ownership.
function binOf(cases, matrixRows, weights) {
  const bin = emptyBin(weights);
  for (const item of assignmentItems(cases, matrixRows, weights)) {
    const candidate = placement(bin, item, weights);
    if (!candidate) throw new Error(`functional shard breaks wave ownership at ${item.cases[0].case}`);
    place(item, candidate);
  }
  bin.cases = [...cases];
  return bin;
}

// One contract shard for these cases, in their order: an invocation per config and project.
function formatShard(name, ownedCases, matrixRows, weights, suitePrerequisites) {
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
  // In the contract's suite order, not case order, so repacking leaves them unchanged.
  const suites = Object.keys(suitePrerequisites).filter((suite) => (
    ownedCases.some((ownedCase) => ownedCase.suite === suite)
  ));
  const shard = {
    name,
    fixtureProfile: 'functional-core',
    suitePrerequisites: [...new Set(suites.flatMap((suite) => suitePrerequisites[suite]))],
    invocations,
  };
  return { ...shard, predictedSeconds: predictShardSeconds(shard, matrixRows, weights) };
}

// A full repack from scratch, listed longest first: the shared shards first, then the
// runner-exclusive ones. It moves most cases, so it runs only on an explicit request (`pack-full`),
// as an assignment the owner approves.
function packFunctionalShards({ cases, matrixRows, weights, shardCount, exclusiveShardCount = 0, suitePrerequisites }) {
  const order = new Map(cases.map((ownedCase, index) => [ownedCase, index]));
  const bins = Array.from({ length: shardCount }, (_, index) => ({
    ...emptyBin(weights),
    exclusive: index >= shardCount - exclusiveShardCount,
  }));
  placeItems(assignmentItems(cases, matrixRows, weights), bins, weights);
  const formatted = (exclusive) => bins
    .filter((bin) => bin.exclusive === exclusive && bin.cases.length)
    .map((bin) => formatShard('', bin.cases.sort((left, right) => order.get(left) - order.get(right)), matrixRows, weights, suitePrerequisites))
    .sort((left, right) => right.predictedSeconds - left.predictedSeconds);
  return [...formatted(false), ...formatted(true)]
    .map((shard, index) => ({ ...shard, name: `functional-${index + 1}` }));
}

// A shard is runner-exclusive when it owns a case tagged @runner-exclusive.
function isExclusiveShard(shard) {
  return (shard.invocations || []).some((invocation) => invocation.cases.some((ownedCase) => ownedCase.runnerExclusive === true));
}

function assignmentKey(ownedCase) {
  return [ownedCase.config, ownedCase.project, String(ownedCase.test).replaceAll('\\', '/'), ownedCase.case].join('\0');
}

function shardCases(shard) {
  return shard.invocations.flatMap((invocation) => (
    invocation.cases.map((ownedCase) => ({ ...ownedCase, config: invocation.config, project: invocation.project }))
  ));
}

// The stable assignment: every case that a base shard owns stays there, in its order; a case the
// base does not own goes where it finishes earliest. When the cases are unchanged the base shards
// come back as they are, so the contract stays byte-identical; otherwise every shard's
// predictedSeconds is recomputed with the current weights.
function packIncrementally({ baseShards, cases, matrixRows, weights, suitePrerequisites }) {
  const current = new Map(cases.map((ownedCase) => [assignmentKey(ownedCase), ownedCase]));
  const baseKeys = new Set(baseShards.flatMap(shardCases).map(assignmentKey));
  const added = cases.filter((ownedCase) => !baseKeys.has(assignmentKey(ownedCase)));
  const kept = baseShards.map((shard) => shardCases(shard)
    .filter((ownedCase) => current.has(assignmentKey(ownedCase)))
    .map((ownedCase) => current.get(assignmentKey(ownedCase))));
  const unchanged = !added.length && kept.every((shardKept, index) => (
    JSON.stringify(shardKept) === JSON.stringify(shardCases(baseShards[index]))
  ));
  if (unchanged) return baseShards;
  const bins = kept.map((shardKept, index) => ({
    ...binOf(shardKept, matrixRows, weights),
    exclusive: isExclusiveShard(baseShards[index]),
  }));
  placeItems(assignmentItems(added, matrixRows, weights), bins, weights);
  return baseShards.map((shard, index) => (
    formatShard(shard.name, bins[index].cases, matrixRows, weights, suitePrerequisites)
  ));
}

// On request only: up to maxMoves times, move the one item from the longest shard that lowers the
// critical path most. Returns the shards and the cases it moved.
function rebalanceShards({ shards, matrixRows, weights, maxMoves, suitePrerequisites }) {
  const caseLists = shards.map(shardCases);
  const moved = [];
  for (let step = 0; step < maxMoves; step += 1) {
    const seconds = caseLists.map((cases) => binOf(cases, matrixRows, weights).seconds);
    const longest = seconds.indexOf(Math.max(...seconds));
    let best = null;
    for (const item of assignmentItems(caseLists[longest], matrixRows, weights)) {
      const itemKeys = new Set(item.cases.map(assignmentKey));
      const remaining = caseLists[longest].filter((ownedCase) => !itemKeys.has(assignmentKey(ownedCase)));
      const remainingSeconds = binOf(remaining, matrixRows, weights).seconds;
      for (const [index, cases] of caseLists.entries()) {
        if (index === longest) continue;
        const candidate = placement(binOf(cases, matrixRows, weights), item, weights);
        if (!candidate) continue;
        const peak = Math.max(remainingSeconds, candidate.finish,
          ...seconds.filter((_, other) => other !== longest && other !== index));
        if (peak < seconds[longest] && (!best || peak < best.peak)) best = { peak, item, index, remaining };
      }
    }
    if (!best) break;
    caseLists[longest] = best.remaining;
    caseLists[best.index] = [...caseLists[best.index], ...best.item.cases];
    moved.push(...best.item.cases.map((ownedCase) => ownedCase.case));
  }
  if (!moved.length) return { shards, moved };
  return {
    shards: shards.map((shard, index) => formatShard(shard.name, caseLists[index], matrixRows, weights, suitePrerequisites)),
    moved,
  };
}

// P9-CI-041 (owner-approved 2026-12-19): each CI job runs two shards side by side as lanes. The
// longest shard shares a job with the shortest, so every job's longer lane finishes near the same time.
// A runner-exclusive shard (owner, question 27) is a job of its own, after the shared jobs.
const LANES_PER_JOB = 2;
function pairShardsIntoJobs(shards) {
  const longestFirst = [...shards]
    .filter((shard) => !isExclusiveShard(shard))
    .sort((left, right) => right.predictedSeconds - left.predictedSeconds);
  const jobCount = Math.ceil(longestFirst.length / LANES_PER_JOB);
  const shared = Array.from({ length: jobCount }, (_, index) => (
    [...new Set([longestFirst[index].name, longestFirst[longestFirst.length - 1 - index].name])]
  ));
  const exclusive = shards.filter(isExclusiveShard).map((shard) => [shard.name]);
  return [...shared, ...exclusive].map((lanes, index) => ({ name: `functional-job-${index + 1}`, lanes }));
}

function repack(
  contract,
  matrixRows,
  weights,
  shardCount = contract.assignment.shardCount,
  exclusiveShardCount = contract.assignment.runnerExclusiveShardCount || 0,
) {
  const shards = packFunctionalShards({
    cases: contractCases(contract),
    matrixRows,
    weights,
    shardCount,
    exclusiveShardCount,
    suitePrerequisites: contract.suitePrerequisites,
  });
  return {
    ...contract,
    assignment: {
      ...contract.assignment,
      shardCount,
      runnerExclusiveShardCount: exclusiveShardCount,
      lanesPerJob: LANES_PER_JOB,
    },
    shards,
    jobs: pairShardsIntoJobs(shards),
  };
}

function summarize(contract, matrixRows, weights) {
  const seconds = contract.shards.map((shard) => predictShardSeconds(shard, matrixRows, weights));
  const invocations = contract.shards.map((shard) => (
    executionWavesForShard(shard, matrixRows).flatMap((wave) => wave.invocations).length
  ));
  return {
    shards: contract.shards.map((shard, index) => ({
      name: shard.name,
      cases: shard.invocations.flatMap((invocation) => invocation.cases).length,
      invocations: invocations[index],
      minutes: round(seconds[index] / 60),
    })),
    criticalPathMinutes: round(Math.max(...seconds) / 60),
    runnerMinutes: round(seconds.reduce((sum, value) => sum + value, 0) / 60),
    invocations: invocations.reduce((sum, value) => sum + value, 0),
  };
}

function main(argv = process.argv.slice(2)) {
  const [command, ...rest] = argv;
  const matrixRows = readJson(MATRIX_PATH);
  if (command === 'refresh') {
    const directories = rest.filter((argument) => !argument.startsWith('--'));
    if (!directories.length) throw new Error('refresh needs at least one run directory');
    const source = rest.find((argument) => argument.startsWith('--source='))?.slice('--source='.length)
      || directories.map((directory) => path.basename(path.resolve(directory))).join(', ');
    writeJson(WEIGHTS_PATH, measureFunctionalWeights(directories, source, laneJobsOf(readJson(CONTRACT_PATH))));
    return 0;
  }
  const contract = readJson(CONTRACT_PATH);
  const weights = readJson(WEIGHTS_PATH);
  if (command === 'pack') {
    const base = rest.find((argument) => argument.startsWith('--base='))?.slice('--base='.length)
      || execFileSync('git', ['merge-base', 'HEAD', 'origin/main'], { cwd: repoRoot, encoding: 'utf8' }).trim();
    const baseContract = JSON.parse(execFileSync('git', ['show', `${base}:tests/ci/functional-shards.json`], {
      cwd: repoRoot, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024,
    }));
    const shards = packIncrementally({
      baseShards: baseContract.shards,
      cases: contractCases(contract),
      matrixRows,
      weights,
      suitePrerequisites: contract.suitePrerequisites,
    });
    if (JSON.stringify(contract.shards) !== JSON.stringify(shards)) writeJson(CONTRACT_PATH, { ...contract, shards });
    return 0;
  }
  if (command === 'rebalance') {
    const maxMoves = Number(rest.find((argument) => argument.startsWith('--max-moves='))?.slice('--max-moves='.length));
    if (!Number.isInteger(maxMoves) || maxMoves < 1) throw new Error('rebalance needs --max-moves=<N>, N >= 1');
    const result = rebalanceShards({
      shards: contract.shards, matrixRows, weights, maxMoves, suitePrerequisites: contract.suitePrerequisites,
    });
    if (result.moved.length) writeJson(CONTRACT_PATH, { ...contract, shards: result.shards });
    process.stdout.write(`moved ${result.moved.length} case(s)${result.moved.length ? `: ${result.moved.join('; ')}` : ''}\n`);
    return 0;
  }
  if (command === 'pack-full') {
    const count = rest.find((argument) => argument.startsWith('--shards='));
    const exclusive = rest.find((argument) => argument.startsWith('--exclusive-shards='));
    writeJson(CONTRACT_PATH, repack(
      contract,
      matrixRows,
      weights,
      count ? Number(count.slice('--shards='.length)) : undefined,
      exclusive ? Number(exclusive.slice('--exclusive-shards='.length)) : undefined,
    ));
    return 0;
  }
  if (command === 'report') {
    const other = rest.find((argument) => argument.startsWith('--contract='));
    const reported = other ? readJson(other.slice('--contract='.length)) : contract;
    process.stdout.write(`${JSON.stringify(summarize(reported, matrixRows, weights), null, 2)}\n`);
    return 0;
  }
  if (command === 'compare') {
    const counts = rest.length ? rest.map(Number) : [6, 7, 8, 9, 10, 11, 12];
    for (const count of counts) {
      const summary = summarize(repack(contract, matrixRows, weights, count), matrixRows, weights);
      process.stdout.write(`${count} shards: critical path ${summary.criticalPathMinutes} min, `
        + `${summary.runnerMinutes} runner-min, ${summary.invocations} invocations\n`);
    }
    return 0;
  }
  throw new Error('Usage: pack-functional-shards.cjs <refresh <run-dir>...|pack [--base=<ref>]|rebalance --max-moves=N|pack-full [--shards=N] [--exclusive-shards=M]|report [--contract=path]|compare [N...]>');
}

if (require.main === module) process.exitCode = main();

module.exports = {
  LANES_PER_JOB,
  assignmentItems,
  binOf,
  contractCases,
  emptyBin,
  formatShard,
  isExclusiveShard,
  placeItems,
  pairShardsIntoJobs,
  measureFunctionalWeights,
  packFunctionalShards,
  packIncrementally,
  rebalanceShards,
  predictShardSeconds,
  repack,
  summarize,
  weightKey,
};
