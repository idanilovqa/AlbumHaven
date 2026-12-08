// Assigns functional E2E cases to CI shards by measured cost (P9-CI-034).
//
// The unit of assignment is a complete invocation group, exactly as the shard runner executes it
// (validate-functional-shards.cjs functionalInvocationGroups): each mutator and each isolated
// setup group is one invocation that stays whole; read-only cases share one invocation per shard,
// so a shard pays that invocation's setup only once. A group costs its cases' measured seconds
// plus the measured per-invocation setup; a shard also pays the measured per-job setup.
// Groups are placed longest first onto the shard where they finish earliest, never into a wave
// whose ownership rules they would break, and the shards are listed longest first so the
// slowest jobs take runner slots first.
//
// Refresh the weights from a complete run (the way tests/py/pytest_shards.py does for Python):
//   gh run download <run> -p "functional-blob-*" -D <dir>
//   gh api repos/<owner>/<repo>/actions/runs/<run>/jobs --paginate -q ".jobs[]" > <dir>/jobs.jsonl
//   node scripts/ci/pack-functional-shards.cjs refresh <dir> [<dir> ...]
//   node scripts/ci/pack-functional-shards.cjs pack
// A case missing from the weights (a new one) weighs the median case.
const fs = require('node:fs');
const path = require('node:path');
const { readShardBlobs } = require('./playwright-blob-timings.cjs');
const { functionalInvocationGroups, executionWavesForShard } = require('./validate-functional-shards.cjs');

const repoRoot = path.resolve(__dirname, '..', '..');
const CONTRACT_PATH = path.join(repoRoot, 'tests', 'ci', 'functional-shards.json');
const WEIGHTS_PATH = path.join(repoRoot, 'tests', 'ci', 'functional-shard-weights.json');
const MATRIX_PATH = path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json');
const CASE_FIELDS = ['config', 'project', 'test', 'case', 'area', 'relatedAreas', 'suite', 'appEnvironment'];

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
// run's jobs (for each job's whole duration). Only passing invocations measure a case.
function measureRun(runDirectory) {
  const jobs = readJobs(runDirectory);
  const cases = new Map();
  const invocationSeconds = [];
  const jobSeconds = [];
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
    const job = jobs.find((candidate) => candidate.name === `E2E: ${match[1]}`);
    if (job && invocations.length) {
      const total = (Date.parse(job.completed_at) - Date.parse(job.started_at)) / 1000;
      jobSeconds.push(total - invocations.reduce((sum, invocation) => sum + invocation.wallSeconds, 0));
    }
  }
  return { cases, invocationSeconds, jobSeconds };
}

function measureFunctionalWeights(runDirectories, source) {
  const runs = runDirectories.map(measureRun);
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

function packFunctionalShards({ cases, matrixRows, weights, shardCount, suitePrerequisites }) {
  const caseSeconds = caseSecondsFor(weights);
  const order = new Map(cases.map((ownedCase, index) => [ownedCase, index]));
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
      });
    }
  }
  // Ties break on case identity, never on input position, so packing a packed contract again
  // gives the same assignment.
  items.sort((left, right) => right.seconds - left.seconds
    || (left.identity < right.identity ? -1 : left.identity > right.identity ? 1 : 0));

  const shards = Array.from({ length: shardCount }, () => ({
    seconds: weights.jobSetupSeconds,
    sharedKeys: new Set(),
    waves: new Map(),
    cases: [],
  }));
  for (const item of items) {
    let best = null;
    for (const shard of shards) {
      const wave = waveWith(shard, item.wave, item.rows);
      if (!wave) continue;
      const finish = shard.seconds + item.seconds
        + (item.sharedKey && !shard.sharedKeys.has(item.sharedKey) ? weights.invocationSetupSeconds : 0);
      if (!best || finish < best.finish) best = { shard, finish, wave };
    }
    if (!best) throw new Error(`no functional shard can own ${item.cases[0].case} without breaking its wave ownership`);
    best.shard.seconds = best.finish;
    if (item.sharedKey) best.shard.sharedKeys.add(item.sharedKey);
    best.shard.waves.set(item.wave, best.wave);
    best.shard.cases.push(...item.cases);
  }

  const packed = shards
    .filter((shard) => shard.cases.length)
    .map((shard) => {
      const ownedCases = shard.cases.sort((left, right) => order.get(left) - order.get(right));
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
      return {
        fixtureProfile: 'functional-core',
        suitePrerequisites: [...new Set(suites.flatMap((suite) => suitePrerequisites[suite]))],
        invocations,
      };
    })
    .map((shard) => ({ ...shard, predictedSeconds: predictShardSeconds(shard, matrixRows, weights) }))
    .sort((left, right) => right.predictedSeconds - left.predictedSeconds);
  return packed.map((shard, index) => ({ name: `functional-${index + 1}`, ...shard }));
}

function repack(contract, matrixRows, weights, shardCount = contract.assignment.shardCount) {
  return {
    ...contract,
    assignment: { ...contract.assignment, shardCount },
    shards: packFunctionalShards({
      cases: contractCases(contract),
      matrixRows,
      weights,
      shardCount,
      suitePrerequisites: contract.suitePrerequisites,
    }),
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
    writeJson(WEIGHTS_PATH, measureFunctionalWeights(directories, source));
    return 0;
  }
  const contract = readJson(CONTRACT_PATH);
  const weights = readJson(WEIGHTS_PATH);
  if (command === 'pack') {
    const count = rest.find((argument) => argument.startsWith('--shards='));
    writeJson(CONTRACT_PATH, repack(contract, matrixRows, weights, count ? Number(count.slice(9)) : undefined));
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
  throw new Error('Usage: pack-functional-shards.cjs <refresh <run-dir>...|pack [--shards=N]|report [--contract=path]|compare [N...]>');
}

if (require.main === module) process.exitCode = main();

module.exports = {
  contractCases,
  measureFunctionalWeights,
  packFunctionalShards,
  predictShardSeconds,
  repack,
  summarize,
  weightKey,
};
