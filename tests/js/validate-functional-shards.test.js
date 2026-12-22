const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const repoRoot = path.resolve(__dirname, '..', '..');
const validatorPath = path.join(repoRoot, 'scripts', 'ci', 'validate-functional-shards.cjs');
const shardContractPath = path.join(repoRoot, 'tests', 'ci', 'functional-shards.json');
const workflowPath = path.join(repoRoot, '.github', 'workflows', 'pr-gates.yml');
const runnerPath = path.join(repoRoot, 'scripts', 'run-playwright.cjs');
const isolatedAppPath = path.join(repoRoot, 'tests', 'e2e', 'support', 'isolatedLibraryApp.py');
const baseFixturesPath = path.join(repoRoot, 'tests', 'e2e', 'support', 'baseFixtures.js');
const autoplayConfigPath = path.join(repoRoot, 'playwright.autoplay-allowed.config.js');
const validatorExists = fs.existsSync(validatorPath);
const validatorTest = validatorExists ? test : test.skip;
const MUSICBRAINZ_FIXTURE_CASE = 'FTC-MBID-003 an Unconfirmed match and its filter are in the first Problematic Files page';
const { FUNCTIONAL_SHARDS } = require('../../scripts/ci/resolve-ci-shard.cjs');

const {
  LANES_PER_JOB,
  contractCases,
  packIncrementally,
  pairShardsIntoJobs,
  predictShardSeconds,
  rebalanceShards,
  summarize,
} = require('../../scripts/ci/pack-functional-shards.cjs');

const EXPECTED_SUITE_COUNTS = new Map([
  ['gallery-search-visual', 165],
  ['cover-providers', 74],
  ['metadata-mutations', 64],
  ['playback-utilities', 122],
]);
const EXPECTED_FUNCTIONAL_CONFIGS = [
  'playwright.config.js',
  'playwright.autoplay-allowed.config.js',
  'playwright.cover-rescan.config.js',
  'playwright.lastfm-auto-timezone.config.js',
  'playwright.non-album-rescan.config.js',
];
const FIXTURE_RELEASE = 'fixtures-v1.0.30';
const FIXTURE_MANIFEST_SHA256 = '0CBF9D17930C0347B40415A5B367DEBD93EC5CA7D8439CFAB7060A7E0BB13752';

function readJson(filePath) {
  return JSON.parse(fs.readFileSync(filePath, 'utf8'));
}

const GOLDEN_IMAGE_KEY = 'a'.repeat(64);
function mediaReport(changed = []) {
  return { status: 0, signal: null, stdout: `${JSON.stringify({ restored: 0, removed: changed.length, unchanged: 1, changed })}\n` };
}

function writesReport(writes = []) {
  return { status: 0, signal: null, stdout: `${JSON.stringify({ golden_image: 'writes', writes, catalog_problems: [] })}\n` };
}

// What functional-golden-image.py backfills reports: both one-time backfills complete, the seeded tracks
// without a file as the fixture marks them.
function backfillsReport(state = {}) {
  const report = {
    golden_image: 'backfills', complete: true, file_identity: 'completed', folder_file_counts: true,
    missing_track_files: 0, ...state,
  };
  return { status: 0, signal: null, stdout: `${JSON.stringify(report)}\n` };
}

function touchedReport(tables = {}) {
  return { status: 0, signal: null, stdout: `${JSON.stringify({ golden_image: 'touched', tables })}\n` };
}

function goldenImageBuilt() {
  return { status: 0, signal: null, stdout: `${JSON.stringify({ golden_image: 'built', key: GOLDEN_IMAGE_KEY })}
` };
}

// A shard's Playwright call that runs cases (a settle-only start selects none).
function isTestInvocation(call) {
  return call.args[0].endsWith('run-playwright.cjs') && call.args.includes('--grep');
}

function loadValidator() {
  return require(validatorPath);
}

// The contract's own cases as a stand-in for Playwright discovery: the registry, in its order (each file's cases
// as Playwright declares them), when the contract has one.
function ownedCases(contract) {
  if (Array.isArray(contract.cases)) return contract.cases.map((ownedCase) => ({ ...ownedCase }));
  return contract.shards.flatMap((shard) => shard.invocations.flatMap((invocation) => (
    invocation.cases.map((ownedCase) => ({ ...ownedCase }))
  )));
}

function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

// Every case of one suite as one shard, the way the area shard that owned it ran them.
function suiteShard(contract, suite) {
  const invocations = [];
  for (const ownedCase of contractCases(contract).filter((candidate) => candidate.suite === suite)) {
    let invocation = invocations.find((candidate) => (
      candidate.config === ownedCase.config && candidate.project === ownedCase.project
    ));
    if (!invocation) {
      invocation = { config: ownedCase.config, project: ownedCase.project, workers: 1, cases: [] };
      invocations.push(invocation);
    }
    invocation.cases.push(ownedCase);
  }
  return { name: suite, fixtureProfile: 'functional-core', invocations };
}

// One suite's invocations as the generated shards run them, wave by wave across every shard.
function suiteWaves(contract, matrix, suite) {
  const validator = loadValidator();
  const waves = new Map();
  for (const shard of contract.shards) {
    for (const wave of validator.executionWavesForShard(shard, matrix)) {
      const invocations = wave.invocations
        .map((invocation) => ({
          ...invocation,
          cases: invocation.cases.filter((ownedCase) => ownedCase.suite === suite),
        }))
        .filter((invocation) => invocation.cases.length);
      if (!invocations.length) continue;
      if (!waves.has(wave.wave)) waves.set(wave.wave, { wave: wave.wave, invocations: [] });
      waves.get(wave.wave).invocations.push(...invocations);
    }
  }
  return [...waves.values()].sort((left, right) => left.wave - right.wave);
}

function invocationIsolationFixture() {
  const rows = [
    {
      case: MUSICBRAINZ_FIXTURE_CASE,
      stateMode: 'owned-mutation',
      setupScope: 'isolated',
      databaseScenarios: ['musicbrainz:unconfirmed-match'],
    },
    { case: 'reads baseline B', stateMode: 'read-only', setupScope: 'suite' },
    { case: 'mutates baseline A', stateMode: 'owned-mutation' },
    { case: 'mutates baseline B', stateMode: 'owned-mutation' },
    { case: 'explicit isolated A', stateMode: 'owned-mutation', appProcessScope: 'isolated', appProcessOrder: 'after-shared' },
    { case: 'explicit isolated B', stateMode: 'owned-mutation', appProcessScope: 'isolated', appProcessOrder: 'after-shared' },
    { case: 'global mutation', stateMode: 'global-mutation' },
  ];
  const matrix = rows.map((row, index) => ({
    config: 'playwright.config.js',
    project: 'functional',
    test: 'tests/e2e/specs/invocationIsolation.spec.js',
    setupScope: 'isolated',
    setupGroup: 'same-prepared-fixture',
    executionWave: 1,
    ...(row.stateMode === 'read-only' ? {} : {
      mutationOwnership: {
        databaseIdentity: `declared-row-${index}`,
        filesystemCopy: `declared-copy-${index}`,
      },
    }),
    ...row,
  }));
  return {
    matrix,
    shard: {
      name: 'invocation-isolation',
      invocations: [{
        config: 'playwright.config.js',
        project: 'functional',
        workers: 1,
        cases: matrix.map(({ config, project, test, case: title }) => ({
          config, project, test, case: title,
        })),
      }],
    },
  };
}

function errorText(errors) {
  return errors.map((error) => String(error)).join('\n');
}

function functionalJobSource() {
  const workflow = fs.readFileSync(workflowPath, 'utf8');
  const start = workflow.indexOf('  e2e_functional:');
  const end = workflow.indexOf('\n  e2e_performance_ci:', start);
  assert.notEqual(start, -1, 'pr-gates.yml must define e2e_functional');
  assert.notEqual(end, -1, 'e2e_functional must remain independently bounded');
  // P9-CI-041: the job runs its shards as lanes; each lane prepares, provisions, runs and tears down its shard.
  const jobScript = fs.readFileSync(path.join(repoRoot, 'scripts', 'ci', 'run-functional-job.ps1'), 'utf8');
  const lane = fs.readFileSync(path.join(repoRoot, 'scripts', 'ci', 'run-functional-lane.ps1'), 'utf8');
  return { workflow, job: workflow.slice(start, end), jobScript, lane };
}

function packingInputs() {
  const contract = readJson(shardContractPath);
  return {
    contract,
    matrix: readJson(path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json')),
    weights: readJson(path.join(repoRoot, 'tests', 'ci', 'functional-shard-weights.json')),
  };
}

function shardOfEachCase(shards) {
  return new Map(shards.flatMap((shard) => shard.invocations.flatMap((invocation) => (
    invocation.cases.map((ownedCase) => [`${invocation.config}|${ownedCase.test}|${ownedCase.case}`, shard.name])
  ))));
}

test('functional shard contract is the stable packer assignment of all 425 cases', () => {
  const { contract, matrix, weights } = packingInputs();
  assert.equal(contract.browser, 'chrome');
  assert.equal(contract.workersPerInvocation, 1);
  assert.equal(contract.assignment.item, 'P9-CI-034');
  assert.equal(contract.shards.length, contract.assignment.shardCount);
  // Regenerate with: node scripts/ci/pack-functional-shards.cjs pack
  assert.equal(packIncrementally({
    baseShards: contract.shards,
    cases: contractCases(contract),
    matrixRows: matrix,
    weights,
    suitePrerequisites: contract.suitePrerequisites,
  }), contract.shards, 'packing the checked-in assignment again must leave it exactly as it is');

  for (const shard of contract.shards) {
    assert.ok(shard.invocations.length > 0, `${shard.name} must not be empty`);
    assert.ok(shard.suitePrerequisites.length > 0, `${shard.name} must declare prerequisites`);
  }
  const cases = ownedCases(contract);
  assert.equal(cases.length, 425);
  for (const [suite, count] of EXPECTED_SUITE_COUNTS) {
    assert.equal(cases.filter((ownedCase) => ownedCase.suite === suite).length, count, suite);
  }
  for (const ownedCase of cases) {
    assert.match(ownedCase.area, /^[a-z]+(?:-[a-z]+)*$/, ownedCase.case);
  }
  const multiArea = cases.find((ownedCase) => (
    ownedCase.case.startsWith('FTC-UTIL-PROBLEMS-007 ')
  ));
  assert.deepEqual([multiArea.area, ...multiArea.relatedAreas], ['problematic-files', 'tag-edit']);

  const autoplayOwners = contract.shards.filter((shard) => shard.invocations.some(
    (invocation) => invocation.config === 'playwright.autoplay-allowed.config.js',
  ));
  assert.equal(autoplayOwners.length, 1);
  const autoplayInvocation = autoplayOwners[0].invocations.find(
    (invocation) => invocation.config === 'playwright.autoplay-allowed.config.js',
  );
  assert.equal(autoplayInvocation.project, 'reload-autoplay-allowed');
  assert.equal(autoplayInvocation.workers, 1);
  assert.equal(autoplayInvocation.cases.length, 1);
  assert.equal(autoplayInvocation.cases[0].suite, 'playback-utilities');
});

// Owner questions 40 and 55, re-packed for 10.5-min jobs (P9 CI follow-up): 56 shards on 33 runners, 46 shared two
// to a job and 10 runner-exclusive one to a job.
test('functional jobs pair the longest shard with the shortest, two lanes to a runner', () => {
  const contract = readJson(shardContractPath);
  assert.equal(contract.assignment.lanesPerJob, LANES_PER_JOB);
  assert.equal(LANES_PER_JOB, 2);
  assert.equal(contract.shards.length, 56);
  assert.equal(contract.assignment.runnerExclusiveShardCount, 10);
  assert.equal(contract.jobs.length, 33);
  // The pairing is the approved assignment: an incremental pack keeps it while shard predictions drift.
  assert.ok(contract.jobs.slice(0, 23).every((job) => job.lanes.length === LANES_PER_JOB));
  assert.deepEqual(contract.jobs[0], { name: 'functional-job-1', lanes: ['functional-1', 'functional-46'] });
  assert.deepEqual(contract.jobs[22], { name: 'functional-job-23', lanes: ['functional-23', 'functional-24'] });
  // Question 27: each runner-exclusive pack runs alone on its runner.
  assert.deepEqual(contract.jobs.slice(23), [47, 48, 49, 50, 51, 52, 53, 54, 55, 56].map((shard, index) => (
    { name: `functional-job-${24 + index}`, lanes: [`functional-${shard}`] })));
  assert.deepEqual(loadValidator().validateFunctionalShardContract(contract, null).filter((error) => /job|lane/.test(error)), []);

  const odd = pairShardsIntoJobs([
    { name: 'functional-1', predictedSeconds: 30 }, { name: 'functional-2', predictedSeconds: 20 },
    { name: 'functional-3', predictedSeconds: 10 },
  ]);
  assert.deepEqual(odd, [
    { name: 'functional-job-1', lanes: ['functional-1', 'functional-3'] },
    { name: 'functional-job-2', lanes: ['functional-2'] },
  ], 'an odd shard out runs alone');

  const withCases = (name, predictedSeconds, runnerExclusive) => ({
    name, predictedSeconds, invocations: [{ cases: [{ case: `${name} case`, runnerExclusive }] }],
  });
  assert.deepEqual(pairShardsIntoJobs([
    withCases('functional-1', 40, false), withCases('functional-2', 30, false), withCases('functional-3', 20, false),
    withCases('functional-4', 10, false), withCases('functional-5', 50, true), withCases('functional-6', 45, true),
  ]), [
    { name: 'functional-job-1', lanes: ['functional-1', 'functional-4'] },
    { name: 'functional-job-2', lanes: ['functional-2', 'functional-3'] },
    { name: 'functional-job-3', lanes: ['functional-5'] },
    { name: 'functional-job-4', lanes: ['functional-6'] },
  ], 'runner-exclusive shards never pair and follow the shared jobs');
});

test('functional job validation rejects a shard run twice, a missing shard, an unknown lane and too many lanes', () => {
  const { validateFunctionalShardContract } = loadValidator();
  const jobErrors = (mutate) => {
    const contract = readJson(shardContractPath);
    mutate(contract);
    return validateFunctionalShardContract(contract, null).filter((error) => /job|lane/.test(error));
  };
  assert.match(jobErrors((contract) => { contract.jobs[1].lanes[1] = 'functional-1'; }).join('\n'),
    /functional-1 runs in both functional-job-1 and functional-job-2[\s\S]*functional-45 must run in a functional job/);
  assert.match(jobErrors((contract) => { contract.jobs[0].lanes.push('functional-61'); }).join('\n'),
    /functional-job-1 must run 1 through 2 lanes[\s\S]*unknown shard functional-61/);
  assert.match(jobErrors((contract) => { contract.jobs[0].name = 'functional-1'; }).join('\n'),
    /named functional-job-1 through functional-job-N/);
  assert.match(jobErrors((contract) => { delete contract.assignment.lanesPerJob; }).join('\n'), /must state lanesPerJob/);
});

test('a focused selection runs only the jobs of its shards, each with only its selected lanes', () => {
  const { functionalJobsForShards } = loadValidator();
  const contract = readJson(shardContractPath);
  assert.deepEqual(functionalJobsForShards(contract, ['functional-46', 'functional-2', 'functional-45', 'functional-49']), [
    { name: 'functional-job-1', lanes: ['functional-46'] },
    { name: 'functional-job-2', lanes: ['functional-2', 'functional-45'] },
    { name: 'functional-job-26', lanes: ['functional-49'] },
  ]);
  assert.deepEqual(functionalJobsForShards(contract, []), []);
  assert.deepEqual(functionalJobsForShards(contract, contract.shards.map((shard) => shard.name)), contract.jobs);
});

test('removing or adding one functional case moves no other case and keeps every shard name', () => {
  const { contract, matrix, weights } = packingInputs();
  const cases = contractCases(contract);
  const before = shardOfEachCase(contract.shards);
  const pack = (baseShards, packedCases) => packIncrementally({
    baseShards, cases: packedCases, matrixRows: matrix, weights, suitePrerequisites: contract.suitePrerequisites,
  });
  // One case of every suite, config and setup kind (shared read-only, owned or global mutation,
  // isolated app process), so each kind of placement unit is removed and added once.
  const rowOf = (ownedCase) => matrix.find((row) => row.case === ownedCase.case && row.test === ownedCase.test);
  const samples = [...new Map(cases.map((ownedCase) => {
    const row = rowOf(ownedCase);
    return [[ownedCase.suite, ownedCase.config, row.stateMode, row.appProcessScope || ''].join('|'), ownedCase];
  })).values()];
  assert.ok(['read-only', 'owned-mutation', 'global-mutation'].every((mode) => (
    samples.some((ownedCase) => rowOf(ownedCase).stateMode === mode)
  )));
  for (const target of samples) {
    const targetKey = `${target.config}|${target.test}|${target.case}`;
    const without = pack(contract.shards, cases.filter((ownedCase) => ownedCase !== target));
    const afterRemoval = shardOfEachCase(without);
    assert.equal(afterRemoval.has(targetKey), false);
    const readded = pack(without, cases);
    const afterAddition = shardOfEachCase(readded);
    assert.ok(afterAddition.has(targetKey), `${target.case} is placed again`);
    for (const shards of [without, readded]) {
      assert.deepEqual(shards.map((shard) => shard.name), contract.shards.map((shard) => shard.name));
    }
    for (const [key, shard] of before) {
      if (key === targetKey) continue;
      assert.equal(afterRemoval.get(key), shard, `removing ${target.case} moved ${key}`);
      assert.equal(afterAddition.get(key), shard, `adding ${target.case} moved ${key}`);
    }
  }
});

test('a requested rebalance moves only the cases it reports and lowers the critical path', () => {
  const { contract, matrix, weights } = packingInputs();
  // Unrounded seconds: criticalPathMinutes rounds to 0.1 min, which hides a move that saves a few seconds.
  const peakSeconds = (shards) => Math.max(...shards.map((shard) => predictShardSeconds(shard, matrix, weights)));
  const before = peakSeconds(contract.shards);
  const { shards, moved } = rebalanceShards({
    shards: contract.shards, matrixRows: matrix, weights, maxMoves: 2, suitePrerequisites: contract.suitePrerequisites,
  });
  if (!moved.length) {
    assert.equal(shards, contract.shards);
    return;
  }
  assert.ok(peakSeconds(shards) < before);
  const after = shardOfEachCase(shards);
  const changed = [...shardOfEachCase(contract.shards)].filter(([key, shard]) => after.get(key) !== shard);
  assert.deepEqual(changed.map(([key]) => key.split('|').pop()).sort(), [...moved].sort());
});

validatorTest('every functional case is owned exactly once and every invocation group stays on one shard', () => {
  const validator = loadValidator();
  const contract = readJson(shardContractPath);
  const matrix = readJson(path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json'));
  const discovered = ownedCases(contract);
  assert.deepEqual(validator.validateFunctionalShardContract(contract, discovered, matrix), []);

  const cases = contract.shards.flatMap((shard) => shard.invocations.flatMap((invocation) => (
    invocation.cases.map((ownedCase) => `${invocation.config} ${ownedCase.test} ${ownedCase.case}`)
  )));
  assert.equal(new Set(cases).size, cases.length, 'no case runs twice');

  const groups = validator.functionalInvocationGroups(
    contract.shards.flatMap((shard) => shard.invocations.flatMap((invocation) => invocation.cases.map((ownedCase) => ({
      ...ownedCase, config: invocation.config, project: invocation.project, shard: shard.name,
    })))),
    matrix,
  ).filter((group) => group.invocation.baselineMode !== 'shared-setup');
  const setupGroups = groups.filter((group) => group.invocation.cases.length > 1);
  assert.ok(setupGroups.length > 0, 'the contract has multi-case setup groups to keep whole');
  for (const group of groups) {
    assert.equal(new Set(group.invocation.cases.map((ownedCase) => ownedCase.shard)).size, 1, group.invocation.cases[0].case);
  }

  // Moving one case of a multi-case setup group to another shard splits the group.
  const split = clone(contract);
  const [movedCase] = setupGroups[0].invocation.cases;
  const from = split.shards.find((shard) => shard.name === movedCase.shard);
  const invocation = from.invocations.find((candidate) => candidate.config === movedCase.config);
  invocation.cases.splice(invocation.cases.findIndex((ownedCase) => ownedCase.case === movedCase.case), 1);
  const to = split.shards.find((shard) => shard.name !== movedCase.shard);
  to.invocations.find((candidate) => candidate.config === 'playwright.config.js').cases.push(
    Object.fromEntries(Object.entries(movedCase).filter(([key]) => key !== 'shard')),
  );
  assert.match(
    errorText(validator.validateFunctionalShardContract(split, discovered, matrix)),
    /invocation group is split across/,
  );

  const unknownSuite = clone(contract);
  unknownSuite.shards[0].invocations[0].cases[0].suite = 'unknown-suite';
  assert.match(errorText(validator.validateFunctionalShardContract(unknownSuite, discovered)), /known suite/);
  const renamed = clone(contract);
  renamed.shards[0].name = 'gallery-search-visual-1';
  assert.match(errorText(validator.validateFunctionalShardContract(renamed, discovered)), /functional-1 through functional-N/);
});

test('functional shard validator module exists', () => {
  assert.equal(validatorExists, true, 'Missing scripts/ci/validate-functional-shards.cjs');
});

validatorTest('validator discovers every approved functional config through Playwright --list', () => {
  const calls = [];
  const discovered = loadValidator().discoverFunctionalCases({
    repoRoot,
    spawnSyncFn(executable, args, options) {
      calls.push({ executable, args, options });
      const configArg = args.find((arg) => String(arg).startsWith('--config='));
      const config = configArg.slice('--config='.length);
      return {
        status: 0,
        stdout: `[project] › tests/e2e/specs/${config}.spec.js:1:1 › ${config} case\nTotal: 1 test\n`,
        stderr: '',
      };
    },
  });

  assert.deepEqual(
    calls.map((call) => call.args.find((arg) => String(arg).startsWith('--config=')).slice(9)),
    EXPECTED_FUNCTIONAL_CONFIGS,
  );
  for (const call of calls) {
    assert.match(String(call.executable), /node(?:\.exe)?$/i);
    assert.ok(call.args.includes('test'));
    assert.ok(call.args.includes('--list'));
    assert.match(call.args[0], /node_modules[\\/]@playwright[\\/]test[\\/]cli\.js$/);
    assert.equal(call.options.cwd, repoRoot);
  }
  assert.equal(discovered.length, EXPECTED_FUNCTIONAL_CONFIGS.length);
});

validatorTest('validator accepts the exact approved ownership and rejects every ownership drift class', () => {
  const validator = loadValidator();
  const contract = readJson(shardContractPath);
  const discovered = ownedCases(contract);
  assert.deepEqual(validator.validateFunctionalShardContract(contract, discovered), []);

  const playwrightRelativeDiscovery = discovered.map((discoveredCase) => ({
    ...discoveredCase,
    test: discoveredCase.test.replace(/^tests\/e2e\/specs\//, ''),
  }));
  assert.deepEqual(
    validator.validateFunctionalShardContract(contract, playwrightRelativeDiscovery),
    [],
  );

  const duplicate = clone(contract);
  duplicate.shards[1].invocations[0].cases.push(clone(duplicate.shards[0].invocations[0].cases[0]));
  assert.match(errorText(validator.validateFunctionalShardContract(duplicate, discovered)), /duplicate/i);

  const missing = clone(contract);
  missing.shards[0].invocations[0].cases.pop();
  assert.match(errorText(validator.validateFunctionalShardContract(missing, discovered)), /missing|unassigned/i);

  const orphan = clone(contract);
  orphan.shards[0].invocations[0].cases.push({
    config: 'playwright.config.js',
    project: 'functional',
    test: 'tests/e2e/specs/orphan.spec.js',
    case: 'orphan case',
  });
  assert.match(errorText(validator.validateFunctionalShardContract(orphan, discovered)), /orphan|unknown/i);

  const empty = clone(contract);
  empty.shards[2].invocations = [];
  assert.match(errorText(validator.validateFunctionalShardContract(empty, discovered)), /empty|must not be empty/i);

  const unknownConfig = clone(contract);
  unknownConfig.shards[0].invocations[0].config = 'playwright.unknown.config.js';
  for (const ownedCase of unknownConfig.shards[0].invocations[0].cases) {
    ownedCase.config = 'playwright.unknown.config.js';
  }
  assert.match(errorText(validator.validateFunctionalShardContract(unknownConfig, discovered)), /unknown.*config/i);

  const mismatch = clone(contract);
  mismatch.shards[0].invocations[0].cases[0].project = 'wrong-project';
  assert.match(errorText(validator.validateFunctionalShardContract(mismatch, discovered)), /mismatch|disagree/i);
});

validatorTest('execution waves share readers and isolate each mutator despite shared setup groups', () => {
  const { shard, matrix } = invocationIsolationFixture();
  const [wave] = loadValidator().executionWavesForShard(shard, matrix);
  const musicbrainzInvocation = wave.invocations.find((invocation) => (
    invocation.cases.some((ownedCase) => ownedCase.case === MUSICBRAINZ_FIXTURE_CASE)
  ));
  const readerInvocation = wave.invocations.find((invocation) => (
    invocation.cases.some((ownedCase) => ownedCase.case === 'reads baseline B')
  ));
  assert.deepEqual(musicbrainzInvocation.cases.map((ownedCase) => ownedCase.case), [MUSICBRAINZ_FIXTURE_CASE]);
  assert.deepEqual(readerInvocation.cases.map((ownedCase) => ownedCase.case), ['reads baseline B']);
  assert.equal(wave.invocations.length, 7);
  for (const row of matrix.filter((candidate) => candidate.stateMode !== 'read-only')) {
    const invocation = wave.invocations.find((candidate) => (
      candidate.cases.some((ownedCase) => ownedCase.case === row.case)
    ));
    assert.deepEqual(invocation.cases.map((ownedCase) => ownedCase.case), [row.case]);
    if (row.appProcessScope === 'isolated') {
      assert.equal(invocation.baselineMode, 'isolated-app-process');
      assert.equal(invocation.appProcessOrder, 'after-shared');
      assert.ok(wave.invocations.indexOf(invocation) > wave.invocations.indexOf(readerInvocation));
    }
  }
  assert.equal(wave.invocations.at(-1).baselineMode, 'global-mutation');
});

validatorTest('MusicBrainz SQL fixture scenarios reject suite/read-only ownership before grouping', () => {
  const { shard, matrix } = invocationIsolationFixture();
  const fixtureRow = matrix.find((row) => row.case === MUSICBRAINZ_FIXTURE_CASE);
  fixtureRow.setupScope = 'suite';
  fixtureRow.stateMode = 'read-only';
  assert.throws(
    () => loadValidator().executionWavesForShard(shard, matrix),
    /MusicBrainz fixture.*isolated.*owned-mutation/i,
  );
});

for (const [failureCode, name] of [
  [1, 'single-wave shard runner restores before each later invocation even after a failed mutator'],
  [2, 'single-wave shard runner stops before later cases or restoration when process cleanup fails'],
]) {
validatorTest(name, () => {
  const validator = loadValidator();
  const { shard, matrix } = invocationIsolationFixture();
  shard.invocations[0].cases = shard.invocations[0].cases.slice(0, 4).map((ownedCase) => ({
    ...ownedCase,
    appEnvironment: { ALBUM_HAVEN_COVER_REPAIR_MIN_EDGE: '2000' },
  }));
  const runnerTemp = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-functional-shard-'));
  const fixtureWorkRoot = path.join(runnerTemp, 'fixture-work');
  const fixtureRoot = path.join(fixtureWorkRoot, 'shared');
  const sourceFixtureRoot = path.join(runnerTemp, 'downloaded-fixture');
  fs.mkdirSync(path.join(fixtureRoot, 'media'), { recursive: true });
  fs.mkdirSync(path.join(sourceFixtureRoot, 'media'), { recursive: true });
  fs.writeFileSync(path.join(fixtureRoot, 'manifest.json'), '{}', 'utf8');
  const calls = [];
  const touchedCalls = [];
  try {
    const result = validator.runFunctionalShard({ shards: [shard] }, shard.name, {
      repoRoot,
      caseMatrix: matrix,
      env: {
        RUNNER_TEMP: runnerTemp,
        ALBUM_HAVEN_FUNCTIONAL_OUTPUT_ROOT: path.join(runnerTemp, 'output'),
        ALBUM_HAVEN_FUNCTIONAL_BLOB_ROOT: path.join(runnerTemp, 'blob'),
        ALBUM_HAVEN_FUNCTIONAL_FIXTURE_WORK_ROOT: fixtureWorkRoot,
        ALBUM_HAVEN_FUNCTIONAL_SOURCE_FIXTURE_ROOT: sourceFixtureRoot,
        ALBUM_HAVEN_FUNCTIONAL_PORT_BASE: '5200',
        ALBUM_HAVEN_FIXTURE_ROOT: fixtureRoot,
        ALBUM_HAVEN_MEDIA_ROOT: path.join(fixtureRoot, 'media'),
        MUSIC_DIR: 'C:\\Users\\owner\\Music',
        MUSIC_APP_DATA_DIR: 'C:\\Users\\owner\\AppData',
        PLAYWRIGHT_REAL_APP_URL: 'https://owner-library.example.test',
        DATABASE_MIGRATOR_URL:
          'postgresql://album_haven_migrator_f_123@localhost/album_haven_ci_f_123',
        DATABASE_IMAGE_CLONER_URL: 'postgresql://album_haven_cloner_f_123@localhost/postgres',
        PLAYWRIGHT_PYTHON: 'fixture-python',
      },
      spawnSyncFn(executable, args, options) {
        if (args.includes('--mode=writes')) return writesReport();
        if (args.includes('--mode=backfills')) return backfillsReport();
        if (args.includes('--mode=touched')) {
          touchedCalls.push(args);
          return touchedReport();
        }
        calls.push({ executable, args, options });
        if (args[0].endsWith('restore-functional-media.cjs') && args.includes('--mode=restore')) {
          return mediaReport();
        }
        if (args.includes('--mode=build')) return goldenImageBuilt();
        return {
          status: args[0].endsWith('run-playwright.cjs')
            && args[args.indexOf('--grep') + 1].includes('mutates baseline A') ? failureCode : 0,
          signal: null,
        };
      },
    });

    const cleanupFailed = failureCode === 2;
    assert.deepEqual(result, { exitCode: failureCode, signal: null });
    assert.equal(calls.length, cleanupFailed ? 9 : 16);
    const checkpointCalls = calls.filter((call) => call.executable === 'fixture-python');
    const playwrightCalls = calls.filter((call) => call.args[0].endsWith('run-playwright.cjs'));
    const mediaCalls = calls.filter((call) => call.args[0].endsWith('restore-functional-media.cjs'));
    assert.equal(checkpointCalls.length, cleanupFailed ? 3 : 6);
    assert.equal(playwrightCalls.length, cleanupFailed ? 3 : 4);
    const musicbrainzCall = playwrightCalls.find((call) => (
      call.args[call.args.indexOf('--grep') + 1].includes(MUSICBRAINZ_FIXTURE_CASE)
    ));
    assert.equal(musicbrainzCall.options.env.MUSICBRAINZ_ENRICHMENT_ENABLED, '1');
    assert.equal(musicbrainzCall.options.env.MUSICBRAINZ_ENRICHMENT_WORKER_ENABLED, '1');
    const ordinaryCall = playwrightCalls.find((call) => (
      call.args[call.args.indexOf('--grep') + 1].includes('mutates baseline A')
    ));
    assert.equal(ordinaryCall.options.env.MUSICBRAINZ_ENRICHMENT_ENABLED, undefined);
    assert.equal(ordinaryCall.options.env.MUSICBRAINZ_ENRICHMENT_WORKER_ENABLED, undefined);
    const musicbrainzFixtureCall = calls.find((call) => (
      call.args[0]?.endsWith('musicbrainzIdentityFixture.js')
    ));
    assert.ok(musicbrainzFixtureCall, 'MusicBrainz SQL fixture must run before its production app');
    assert.ok(musicbrainzFixtureCall.args.includes(`--case=${MUSICBRAINZ_FIXTURE_CASE}`));
    assert.ok(calls.indexOf(musicbrainzFixtureCall) < calls.indexOf(musicbrainzCall));
    assert.deepEqual(mediaCalls.map((call) => call.args[1]), cleanupFailed ? [
      '--mode=restore', '--mode=restore',
    ] : [
      '--mode=restore', '--mode=restore', '--mode=restore', '--mode=restore', '--mode=verify',
    ]);
    assert.deepEqual(
      checkpointCalls.map((call) => call.args.find((arg) => arg.startsWith('--mode='))),
      cleanupFailed ? ['--mode=build', '--mode=restore', '--mode=restore'] : [
        '--mode=build', '--mode=restore', '--mode=restore', '--mode=restore', '--mode=restore', '--mode=verify',
      ],
    );
    const expectedCalls = [
      'database:--mode=build',
      'reads baseline B',
      'media:--mode=restore',
      'database:--mode=restore',
      `fixture:${MUSICBRAINZ_FIXTURE_CASE}`,
      MUSICBRAINZ_FIXTURE_CASE,
      'media:--mode=restore',
      'database:--mode=restore',
      'mutates baseline A',
      'media:--mode=restore',
      'database:--mode=restore',
      'mutates baseline B',
      'media:--mode=restore',
      'database:--mode=restore',
      'media:--mode=verify',
      'database:--mode=verify',
    ];
    assert.deepEqual(calls.map((call) => {
      if (call.args[0].endsWith('musicbrainzIdentityFixture.js')) {
        return `fixture:${call.args.find((arg) => arg.startsWith('--case=')).slice('--case='.length)}`;
      }
      if (call.args[0].endsWith('run-playwright.cjs')) {
        const pattern = new RegExp(call.args[call.args.indexOf('--grep') + 1]);
        return shard.invocations[0].cases
          .filter((ownedCase) => pattern.test(ownedCase.case))
          .map((ownedCase) => ownedCase.case).join(', ');
      }
      const authority = call.executable === 'fixture-python' ? 'database' : 'media';
      return `${authority}:${call.args.find((arg) => arg.startsWith('--mode='))}`;
    }), cleanupFailed ? expectedCalls.slice(0, 9) : expectedCalls);
    for (const call of checkpointCalls) {
      assert.match(call.args[0], /scripts[\\/]ci[\\/]functional-golden-image\.py$/);
      assert.ok(call.args.some((arg) => arg.includes('album_haven_ci_f_123')));
    }
    for (const call of playwrightCalls) {
      assert.equal(call.executable, process.execPath);
      assert.match(call.args[0], /scripts[\\/]run-playwright\.cjs$/);
      assert.ok(call.args.includes('--workers=1'));
      assert.ok(call.args.includes('--browser=chrome'));
      assert.ok(call.args.includes('--headless'));
      assert.ok(call.args.includes('--real-app-port=5200'));
      assert.equal(call.options.cwd, repoRoot);
      assert.equal(call.options.windowsHide, true);
      assert.equal(call.options.env.ALBUM_HAVEN_FIXTURE_PROFILE, 'functional-core');
      assert.equal(call.options.env.ALBUM_HAVEN_FIXTURE_ROOT, fixtureRoot);
      assert.equal(
        call.options.env.ALBUM_HAVEN_MEDIA_ROOT,
        path.join(call.options.env.ALBUM_HAVEN_FIXTURE_ROOT, 'media'),
      );
      assert.equal(call.options.env.PLAYWRIGHT_REAL_APP_PORT, '5200');
      assert.equal(call.options.env.PLAYWRIGHT_PROVIDER_PORT, '5202');
      assert.equal(call.options.env.ALBUM_HAVEN_COVER_REPAIR_MIN_EDGE, '2000');
      for (const key of [
        'MUSIC_DIR',
        'MUSIC_APP_DATA_DIR',
        'PLAYWRIGHT_REAL_APP_URL',
      ]) {
        assert.equal(call.options.env[key], '', `${key} must not reach the managed fixture child`);
      }
      assert.ok(call.options.env.PLAYWRIGHT_BLOB_OUTPUT_FILE.startsWith(path.join(runnerTemp, 'blob')));
    }
  } finally {
    fs.rmSync(runnerTemp, { recursive: true, force: true });
  }
});
}

validatorTest('shard runner can isolate one exact owned case for CI diagnosis', () => {
  const validator = loadValidator();
  const contract = readJson(shardContractPath);
  const shard = clone(contract.shards.find((candidate) => candidate.invocations.some((invocation) => (
    invocation.cases.some((ownedCase) => ownedCase.case.startsWith('FTC-ALBUM-TRACK-CREDITS-001'))
  ))));
  const focusedCase = shard.invocations
    .flatMap((invocation) => invocation.cases)
    .find((ownedCase) => ownedCase.case.startsWith('FTC-ALBUM-TRACK-CREDITS-001'));
  assert.ok(focusedCase);

  const filtered = validator.filterFunctionalShardCases(shard, [focusedCase.case]);
  assert.equal(filtered.invocations.length, 1);
  assert.deepEqual(filtered.invocations[0].cases.map((ownedCase) => ownedCase.case), [focusedCase.case]);
  assert.throws(
    () => validator.filterFunctionalShardCases(shard, ['FTC-NOT-OWNED']),
    new RegExp(`not owned by functional shard ${shard.name}`, 'i'),
  );
});

validatorTest('shard runner reuses one prepared fixture across three metadata waves', () => {
  const validator = loadValidator();
  const contract = readJson(shardContractPath);
  const matrix = readJson(path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json'));
  const shard = clone(suiteShard(contract, 'metadata-mutations'));
  const runnerTemp = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-functional-waves-'));
  const fixtureWorkRoot = path.join(runnerTemp, 'fixture-work');
  const fixtureRoot = path.join(fixtureWorkRoot, 'shared');
  const sourceFixtureRoot = path.join(runnerTemp, 'downloaded-fixture');
  fs.mkdirSync(path.join(fixtureRoot, 'media'), { recursive: true });
  fs.mkdirSync(path.join(sourceFixtureRoot, 'media'), { recursive: true });
  fs.writeFileSync(path.join(fixtureRoot, 'manifest.json'), '{}', 'utf8');
  const calls = [];
  const touchedCalls = [];
  let failedOnePlaywright = false;

  try {
    const result = validator.runFunctionalShard({ shards: [shard] }, shard.name, {
      repoRoot,
      caseMatrix: matrix,
      // Grouping alone: the committed known-polluter list isolates its own cases (tested apart).
      knownPolluters: { schemaVersion: 1, enforced: false, entries: [] },
      env: {
        RUNNER_TEMP: runnerTemp,
        ALBUM_HAVEN_FUNCTIONAL_OUTPUT_ROOT: path.join(runnerTemp, 'output'),
        ALBUM_HAVEN_FUNCTIONAL_BLOB_ROOT: path.join(runnerTemp, 'blob'),
        ALBUM_HAVEN_FUNCTIONAL_FIXTURE_WORK_ROOT: fixtureWorkRoot,
        ALBUM_HAVEN_FUNCTIONAL_SOURCE_FIXTURE_ROOT: sourceFixtureRoot,
        ALBUM_HAVEN_FUNCTIONAL_PORT_BASE: '5200',
        ALBUM_HAVEN_FIXTURE_ROOT: fixtureRoot,
        ALBUM_HAVEN_MEDIA_ROOT: path.join(fixtureRoot, 'media'),
        MUSIC_DIR: 'C:\\Users\\owner\\Music',
        MUSIC_APP_DATA_DIR: 'C:\\Users\\owner\\AppData',
        PLAYWRIGHT_REAL_APP_URL: 'https://owner-library.example.test',
        DATABASE_MIGRATOR_URL:
          'postgresql://album_haven_migrator_f_123@localhost/album_haven_ci_f_123',
        DATABASE_IMAGE_CLONER_URL: 'postgresql://album_haven_cloner_f_123@localhost/postgres',
        PLAYWRIGHT_PYTHON: 'fixture-python',
      },
      spawnSyncFn(executable, args, options) {
        if (args.includes('--mode=writes')) return writesReport();
        if (args.includes('--mode=backfills')) return backfillsReport();
        if (args.includes('--mode=touched')) {
          touchedCalls.push(args);
          return touchedReport();
        }
        calls.push({ executable, args, options });
        if (args[0].endsWith('restore-functional-media.cjs') && args.includes('--mode=restore')) {
          return mediaReport();
        }
        if (args.includes('--mode=build')) return goldenImageBuilt();
        if (args[0].endsWith('run-playwright.cjs') && args.includes('--grep') && !failedOnePlaywright) {
          failedOnePlaywright = true;
          return { status: 1, signal: null };
        }
        return { status: 0, signal: null };
      },
    });

    assert.deepEqual(result, { exitCode: 1, signal: null });
  const checkpointCalls = calls.filter((call) => call.args[0].endsWith('functional-golden-image.py'));
    const playwrightCalls = calls.filter(isTestInvocation);
    const mediaCalls = calls.filter((call) => call.args[0].endsWith('restore-functional-media.cjs'));
  const invocationCount = 62;
  assert.equal(shard.invocations.flatMap((invocation) => invocation.cases).length, 64);
    // The build, the started image's playback caches and freeze, a restore before every invocation, the started
    // image's restore and its cache check, the final restore, and the verify.
    assert.equal(checkpointCalls.length, invocationCount + 7);
    assert.deepEqual(
      checkpointCalls.map((call) => call.args.find((arg) => arg.startsWith('--mode='))),
      ['--mode=build', '--mode=prepare', '--mode=freeze', ...Array(invocationCount + 1).fill('--mode=restore'),
        '--mode=playback-caches', '--mode=restore', '--mode=verify'],
    );
    assert.ok(checkpointCalls.every((call) => (
      call.args[0].endsWith(path.join('scripts', 'ci', 'functional-golden-image.py'))
      && call.args.some((arg) => arg.includes('album_haven_ci_f_123'))
    )));
    assert.equal(playwrightCalls.length, invocationCount, 'a failed invocation must not hide later cases');
    const modes = mediaCalls.map((call) => call.args[1]);
    // The settled start's media captured, put back after the proving start, a restore after every
    // invocation (and one more wherever the next invocation's image keeps other media), then the verify.
    assert.deepEqual(modes.slice(0, 2), ['--mode=capture', '--mode=restore']);
    assert.equal(modes.at(-1), '--mode=verify');
    assert.ok(modes.slice(2, -1).every((mode) => mode === '--mode=restore'));
    assert.ok(modes.length >= invocationCount + 3);
    const startedMedia = path.join(runnerTemp, 'fixture-work', 'started-media', 'media');
    const sourceOf = (call) => call.args.find((arg) => arg.startsWith('--source-media-root=')).split('=').slice(1).join('=');
    assert.ok(mediaCalls.every((call) => (
      [path.join(sourceFixtureRoot, 'media'), startedMedia].includes(sourceOf(call))
      && call.args.includes(`--writable-media-root=${path.join(fixtureRoot, 'media')}`)
    )));
    // Each restore keeps its source's hashes under the job's work root, one inventory per source (P9-CI-033).
    const inventoryOf = (call) => call.args.find((arg) => arg.startsWith('--source-inventory='))?.split('=').slice(1).join('=');
    for (const call of mediaCalls) {
      const expected = sourceOf(call) === startedMedia ? 'started.json' : 'ready.json';
      assert.equal(inventoryOf(call), call.args.includes('--mode=restore')
        ? path.join(runnerTemp, 'fixture-work', 'media-inventory', expected) : undefined);
    }
    // The job ends on the fixture's own media.
    assert.equal(sourceOf(mediaCalls.at(-2)), path.join(sourceFixtureRoot, 'media'));
    assert.equal(sourceOf(mediaCalls.at(-1)), path.join(sourceFixtureRoot, 'media'));
  const scenarios = calls.filter((call) => call.args[0].endsWith('load-fixture-profile.py'));
  assert.equal(scenarios.length, 1);
  assert.ok(scenarios[0].args.includes('--scenario=notificationIdentity'));
  assert.equal(scenarios[0].options.windowsHide, true);
  const scenarioIndex = calls.indexOf(scenarios[0]);
  assert.ok(calls[scenarioIndex + 1].args[0].endsWith('run-playwright.cjs'));
    for (const call of playwrightCalls) {
      assert.equal(call.options.env.ALBUM_HAVEN_FIXTURE_ROOT, fixtureRoot);
      assert.equal(call.options.env.ALBUM_HAVEN_MEDIA_ROOT, path.join(fixtureRoot, 'media'));
      assert.ok(call.args.includes('--workers=1'));
      assert.ok(call.args.includes('--browser=chrome'));
      assert.ok(call.options.env.PLAYWRIGHT_BLOB_OUTPUT_FILE.startsWith(path.join(runnerTemp, 'blob')));
    }
    assert.ok(playwrightCalls.every((call) => (
      call.options.env.ALBUM_HAVEN_FUNCTIONAL_BROWSER_WARMUP === '1'
    )), 'every fresh Playwright browser process must receive the read-only warmup');
  } finally {
    fs.rmSync(runnerTemp, { recursive: true, force: true });
  }
});

test('functional cold-browser warmup is one read-only worker setup rather than per-test shaping', () => {
  const source = fs.readFileSync(baseFixturesPath, 'utf8');
  const helperSource = fs.readFileSync(
    path.join(repoRoot, 'scripts', 'playwright-functional-browser-warmup.mjs'),
    'utf8',
  );
  assert.match(source, /functionalBrowserWarmupFixtures\s*=\s*\([\s\S]*ALBUM_HAVEN_FUNCTIONAL_BROWSER_WARMUP[\s\S]*functionalBrowserWarmup:\s*\[async\s*\(\{\s*browser,[^}]*startupRelationProjectionReadiness/);
  assert.match(source, /process\.env\.ALBUM_HAVEN_FUNCTIONAL_BROWSER_WARMUP\s*===\s*['"]1['"]/);
  assert.match(source, /warmFunctionalBrowser\(/);
  assert.match(helperSource, /browser\.newContext\(/);
  assert.match(helperSource, /storageState/);
  assert.doesNotMatch(helperSource, /authenticateProductionContext/);
  assert.match(helperSource, /#artist-groups \.album-card/);
  assert.match(helperSource, /__ALBUM_HAVEN_STARTUP_METRICS__/);
  assert.match(source, /\{\s*scope:\s*['"]worker['"],\s*auto:\s*true\s*\}/);
});

test('native functional discovery preserves nested leaf titles and area tags', () => {
  const vm = require('node:vm');
  const reporterPath = path.join(repoRoot, 'scripts/ci/playwright-functional-list-reporter.cjs');
  const moduleObject = { exports: {} };
  let output = '';
  vm.runInNewContext(fs.readFileSync(reporterPath, 'utf8'), {
    require, module: moduleObject,
    process: { cwd: () => repoRoot, stdout: { write(value) { output += value; } } },
  });
  const title = 'FTC-ALBUM-DETAILS-022 touch artwork controls open full cover and Cover Lookup without hover';
  const file = 'tests/e2e/specs/albumDetailsComponents.functional.spec.js';
  new moduleObject.exports().onBegin({}, { allTests: () => [{
    title, titlePath: () => ['', 'functional', file, 'touch artwork actions', title],
    parent: { project: () => ({ name: 'functional' }) },
    location: { file: path.join(repoRoot, file) }, tags: ['@area:album-details'],
  }] });
  assert.deepEqual(loadValidator().parseListOutput(output, 'playwright.config.js'), [{
    config: 'playwright.config.js', project: 'functional', test: file, case: title, areas: ['album-details'],
    runnerExclusive: false,
  }]);
});

validatorTest('a runner-exclusive case runs only in a one-lane job and agrees with its native tag', () => {
  const validator = loadValidator();
  const contract = readJson(shardContractPath);
  const exclusive = ownedCases(contract).find((ownedCase) => ownedCase.runnerExclusive === true);
  const shared = ownedCases(contract).find((ownedCase) => ownedCase.runnerExclusive !== true);
  assert.ok(exclusive && shared);
  const discovered = ownedCases(contract).map((ownedCase) => ({
    ...ownedCase, areas: [ownedCase.area, ...(ownedCase.relatedAreas || [])], runnerExclusive: ownedCase.runnerExclusive === true,
  }));
  assert.deepEqual(validator.validateFunctionalShardContract(contract, discovered)
    .filter((error) => /runner-exclusive|runnerExclusive/.test(error)), []);

  const untagged = discovered.map((entry) => (entry.case === exclusive.case ? { ...entry, runnerExclusive: false } : entry));
  assert.match(errorText(validator.validateFunctionalShardContract(contract, untagged)),
    /runnerExclusive in the contract but has no @runner-exclusive tag/);
  const tagged = discovered.map((entry) => (entry.case === shared.case ? { ...entry, runnerExclusive: true } : entry));
  assert.match(errorText(validator.validateFunctionalShardContract(contract, tagged)),
    /tagged @runner-exclusive but its contract entry is not runnerExclusive/);

  const paired = readJson(shardContractPath);
  for (const ownedCase of paired.shards.flatMap((shard) => shard.invocations.flatMap((invocation) => invocation.cases))) {
    if (ownedCase.case === shared.case) ownedCase.runnerExclusive = true;
  }
  assert.match(errorText(validator.validateFunctionalShardContract(paired, null)),
    /runner-exclusive case runs in two-lane job functional-job-\d+/);
});

validatorTest('validator rejects a contract area missing from native Playwright tags', () => {
  const validator = loadValidator();
  const contract = readJson(shardContractPath);
  const discovered = ownedCases(contract).map((ownedCase) => ({
    ...ownedCase,
    areas: [ownedCase.area],
  }));
  discovered[0].areas = [];
  assert.match(
    errorText(validator.validateFunctionalShardContract(contract, discovered)),
    /missing native @area:/i,
  );
});

validatorTest('product-area selection crosses shard boundaries and keeps only tagged cases', () => {
  const validator = loadValidator();
  const contract = readJson(shardContractPath);
  const selection = validator.selectFunctionalCases(contract, {
    areas: ['playback'],
  });
  assert.ok(selection.shards.length >= 2, 'playback coverage must not be defined by one runner shard');
  assert.ok(selection.shards.flatMap((shard) => shard.invocations)
    .flatMap((invocation) => invocation.cases).length > 1);
  for (const ownedCase of selection.shards.flatMap((shard) => shard.invocations)
    .flatMap((invocation) => invocation.cases)) {
    assert.equal(ownedCase.area, 'playback');
  }
});

validatorTest('exact selection resolves one case ID without expanding to its runner shard', () => {
  const validator = loadValidator();
  const contract = readJson(shardContractPath);
  const selection = validator.selectFunctionalCases(contract, {
    exactCases: ['FTC-UTIL-PROBLEMS-007'],
  });
  assert.equal(selection.selectedCases.length, 1);
  assert.match(selection.selectedCases[0].case, /^FTC-UTIL-PROBLEMS-007 /);
});

test('functional fixtures restore one genuine worker login into every production browser context', () => {
  const source = fs.readFileSync(baseFixturesPath, 'utf8');

  assert.match(
    source,
    /import \{ createWorkerAuthentication \} from '.*playwright-worker-authentication\.mjs';/,
  );
  assert.match(
    source,
    /workerAuthentication:\s*\[async[\s\S]*createWorkerAuthentication\([\s\S]*scope:\s*'worker'/,
  );
  assert.match(
    source,
    /freshBrowserSession:[\s\S]*storageState: authenticateFreshBrowserSession \? storageState : withArtistTreePreference\(\s*\{ cookies: \[\], origins: \[\] \}, configuredBaseUrl, initialArtistTreeFolded/,
  );
  assert.match(
    source,
    /startupRelationProjectionReadiness:[\s\S]*readAuthenticatedStartupRelationProjectionReadiness/,
  );
  assert.match(source, /storageState: async \(\{ reuseAuthentication, workerAuthentication, baseURL, initialArtistTreeFolded \}, use\)/);
  assert.match(source, /initialArtistTreeFolded: \[null, \{ option: true \}\]/);
  assert.match(source, /await use\(reuseAuthentication\s*\? authentication\s*: withArtistTreePreference\(authentication, baseURL, initialArtistTreeFolded\)\)/);
  assert.match(source, /\? await workerAuthentication\.getStorageState\(\)\s*: \{ cookies: \[\], origins: \[\] \}/);
  assert.doesNotMatch(source, /authenticateProductionContext\(page\)/);
});

test('phase 7 fixtures retain ownership of their authentication lifecycle', () => {
  const source = fs.readFileSync(
    path.join(repoRoot, 'tests/e2e/phase7/support/baseFixtures.js'),
    'utf8',
  );

  assert.match(
    source,
    /reuseAuthentication:\s*false/,
  );
  assert.match(
    source,
    /authenticateFreshBrowserSession:\s*false/,
  );
});

validatorTest('metadata shard uses one fixture setup with three effect-compatible waves', () => {
  const validator = loadValidator();
  const contract = readJson(shardContractPath);
  const matrix = readJson(path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json'));
  const shard = suiteShard(contract, 'metadata-mutations');
  const waves = validator.executionWavesForShard(shard, matrix, new Set(validator.loadFirstStartCases()));
  const matrixByCase = new Map(matrix.map((row) => [row.case, row]));
  const waveByCase = new Map();

  assert.equal(waves.length, 3);
  assert.deepEqual(waves.map((wave) => wave.wave), [1, 2, 3]);
  const sharedReaders = waves[0].invocations.find((invocation) => (
    invocation.baselineMode === 'shared-setup'
  ));
  assert.ok(sharedReaders, 'unsaved editor interactions must share the prepared fixture');
  assert.deepEqual(sharedReaders.cases.map((ownedCase) => ownedCase.case).sort(), [
    'FTC-TAGS-022 derives Start at from filename then deterministic editor position',
    'FTC-TAGS-016 tag editor backdrop closes only when no tag changes are pending',
    'FTC-TAGS-049 a desktop owner sees and opens Edit Tags on Album Details, also after widening a page loaded at 800 px, and the phone width hides it',
  ].sort());
  for (const wave of waves) {
    const cases = wave.invocations.flatMap((invocation) => invocation.cases);
    const rows = cases.map((ownedCase) => matrixByCase.get(ownedCase.case));
    const databaseIdentities = rows
      .map((row) => row.mutationOwnership?.databaseIdentity)
      .filter(Boolean);
    const filesystemCopies = rows
      .map((row) => row.mutationOwnership?.filesystemCopy)
      .filter(Boolean);
    const globalMutations = rows.filter((row) => row.stateMode === 'global-mutation');
    assert.equal(new Set(databaseIdentities).size, databaseIdentities.length);
    assert.equal(new Set(filesystemCopies).size, filesystemCopies.length);
    assert.ok(globalMutations.length <= 1);
    for (const ownedCase of cases) waveByCase.set(ownedCase.case, wave.wave);
  }
  assert.equal(waveByCase.size, 64);
  for (const caseName of [
    'FTC-TAGS-009 restores tracks from distinct temporary albums without duplicate cards',
    'FTC-TAGS-010 keeps an album-only edit sparse and retains its optimistic split',
  ]) {
    const invocation = waves
      .flatMap((wave) => wave.invocations)
      .find((candidate) => candidate.cases.some((ownedCase) => ownedCase.case === caseName));
    assert.equal(invocation.baselineMode, 'isolated-app-process');
    assert.deepEqual(invocation.cases.map((ownedCase) => ownedCase.case), [caseName]);
  }
  assert.equal(
    waveByCase.get('FTC-TAGS-009 restores tracks from distinct temporary albums without duplicate cards'),
    1,
  );
  assert.equal(
    waveByCase.get('FTC-TAGS-010 keeps an album-only edit sparse and retains its optimistic split'),
    3,
  );
  // Wave 1 starts its isolated app processes (in contract order) before the shared readers.
  const albumDetailsIndex = waves[0].invocations.findIndex((invocation) => invocation.cases.some((ownedCase) => (
    ownedCase.case.startsWith('FTC-ALBUM-DETAILS-029 ')
  )));
  assert.equal(waves[0].invocations[0].baselineMode, 'isolated-app-process');
  assert.equal(waves[0].invocations[albumDetailsIndex].baselineMode, 'isolated-app-process');
  assert.ok(albumDetailsIndex < waves[0].invocations.indexOf(sharedReaders));
  assert.equal(
    waves[2].invocations[0].cases[0].case,
    'FTC-TAGS-010 keeps an album-only edit sparse and retains its optimistic split',
  );
  assert.equal(waves[1].invocations.at(-1).baselineMode, 'global-mutation');
  assert.equal(waves[2].invocations.at(-1).baselineMode, 'global-mutation');
  assert.notEqual(
    waveByCase.get('FTC-TAGS-008 completes an album rename before reporting the save task complete'),
    waveByCase.get('FTC-TAGS-008 returns one terminal saved response after optimistic rename persistence'),
  );
  assert.equal(
    waveByCase.get('FTC-ALBUM-TASTE-013 keeps app ratings authoritative while the scan seeds missing ratings'),
    2,
  );
  assert.equal(
    waveByCase.get('FTC-TAGS-013 keeps a year-only edit sparse and retains its optimistic split'),
    3,
  );
  assert.notEqual(
    waveByCase.get('FTC-TAGS-009 restores tracks from distinct temporary albums without duplicate cards'),
    waveByCase.get('FTC-TAGS-015 / FTC-UTIL-PROBLEMS-012 keeps one stable destination through five selected-track moves and restores'),
  );
  assert.notEqual(
    waveByCase.get('FTC-TAGS-022 derives Start at from filename then deterministic editor position'),
    waveByCase.get('FTC-TAGS-022 restarts one consecutive selection for each disc'),
  );
  assert.notEqual(
    waveByCase.get('FTC-ALBUM-TASTE-013 keeps app ratings authoritative while the scan seeds missing ratings'),
    waveByCase.get('FTC-TAGS-013 keeps a year-only edit sparse and retains its optimistic split'),
  );
});

validatorTest('cover baseline-sensitive cases use separate app processes after ordinary mutations', () => {
  const validator = loadValidator();
  const contract = readJson(shardContractPath);
  const matrix = readJson(path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json'));
  const waves = suiteWaves(contract, matrix, 'cover-providers');
  const expectedCases = new Set([
    'FTC-COVERS-019 automatic improvement preserves a user-owned cover and clears after gallery open',
    'FTC-COVERS-019 later automatic improvement restores the unseen indicator',
    'FTC-COVERS-019 manual lookup leaves the user-owned cover unchanged before Save',
    'FTC-COVERS-016 lookup matching rejects larger false Metallica releases before provider autoselection',
    "FTC-COVERS-025 a persisted inherited cover from a rejected mixed folder is repaired by a production rescan",
    "FTC-ALBUM-DETAILS-023 mixed and orphan copies stay outside album details while CD siblings and complete album sources survive reload and rescan",
    "FTC-COVERS-026 an explicit adequate local cover remains user-owned and makes no automatic provider queries after reload and rescan",
    "FTC-COVERS-027 poor automatic in-folder cover upgrades to different adequate artwork on automatic search",
    "FTC-COVERS-029 duplicate physical sources keep Cover Lookup and saved cover inside the selected release folder",
    "FTC-COVERS-043 differently tagged CD siblings expose only their own local cover",
    "SMALL-SOUNDTRACK-GUEST a guest copy stays off the gallery and beside its soundtrack source in Problematic Files",
  ]);
  const isolatedInvocations = waves.flatMap((wave) => wave.invocations).filter(
    (invocation) => invocation.baselineMode === 'isolated-app-process',
  );

  assert.equal(isolatedInvocations.length, 11);
  assert.deepEqual(
    new Set(isolatedInvocations.flatMap((invocation) => invocation.cases.map(({ case: name }) => name))),
    expectedCases,
  );
  assert.deepEqual(
    isolatedInvocations.map((invocation) => invocation.cases.length),
    [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1],
  );
  const secondWaveInvocations = waves
    .filter((wave) => wave.wave === 2)
    .flatMap((wave) => wave.invocations);
  assert.deepEqual(
    secondWaveInvocations
      .filter((invocation) => invocation.baselineMode === 'isolated-app-process')
      .flatMap((invocation) => invocation.cases.map((ownedCase) => ownedCase.case))
      .sort(),
    [
      'FTC-COVERS-019 manual lookup leaves the user-owned cover unchanged before Save',
      'FTC-COVERS-016 lookup matching rejects larger false Metallica releases before provider autoselection',
      "FTC-COVERS-025 a persisted inherited cover from a rejected mixed folder is repaired by a production rescan",
      "FTC-ALBUM-DETAILS-023 mixed and orphan copies stay outside album details while CD siblings and complete album sources survive reload and rescan",
      "FTC-COVERS-026 an explicit adequate local cover remains user-owned and makes no automatic provider queries after reload and rescan",
      "FTC-COVERS-027 poor automatic in-folder cover upgrades to different adequate artwork on automatic search",
      "FTC-COVERS-029 duplicate physical sources keep Cover Lookup and saved cover inside the selected release folder",
      "FTC-COVERS-043 differently tagged CD siblings expose only their own local cover",
      "SMALL-SOUNDTRACK-GUEST a guest copy stays off the gallery and beside its soundtrack source in Problematic Files",
    ].sort(),
  );
  assert.equal(
    secondWaveInvocations.filter((invocation) => invocation.baselineMode === 'global-mutation').length,
    2,
  );
});

validatorTest('gallery startup projections share one early app process before isolated Appearance and DDT mutations', () => {
  const validator = loadValidator();
  const contract = readJson(shardContractPath);
  const matrix = readJson(path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json'));
  const waves = validator.executionWavesForShard(suiteShard(contract, 'gallery-search-visual'), matrix);

  assert.equal(waves.length, 4);
  assert.deepEqual(waves.map((wave) => wave.wave), [1, 2, 3, 4]);
  const isolatedFirstWave = waves[0].invocations.filter((invocation) => (
    invocation.baselineMode === 'isolated-app-process'
  ));
  assert.equal(isolatedFirstWave.length, 4);
  const sharedReaderNames = waves[0].invocations
    .filter((invocation) => invocation.baselineMode === 'shared-setup')
    .flatMap((invocation) => invocation.cases.map((ownedCase) => ownedCase.case));
  assert.equal(sharedReaderNames.length, 80);
  // Loose Tracks cases that need real loose tracks seed the looseTracks scenario on their own app: functional-core
  // has none, so a shared reader would find All Loose Tracks empty (CI #270).
  for (const looseCase of [
    'FTC-NON-ALBUM-018 ends Loose Tracks range selection after release outside the table',
    'FTC-LOOSE-NAV-002 reopening the Artist Tree over Loose Tracks selects no artist after a search',
  ]) {
    const owned = waves.flatMap(wave => wave.invocations).filter(invocation => invocation.cases.some(ownedCase => ownedCase.case === looseCase));
    assert.equal(owned.length, 1, looseCase);
    assert.equal(owned[0].fixtureScenario, 'looseTracks', looseCase);
    assert.equal(owned[0].baselineMode, 'owned-mutation', looseCase);
  }
  const directCollectionCase = 'FTC-NON-ALBUM-019 direct Custom Collection URL repaints its tree after deferred projection hydration';
  assert.equal(sharedReaderNames.includes(directCollectionCase), false);
  const directCollectionInvocations = waves[1].invocations.filter(invocation => invocation.cases.some(ownedCase => ownedCase.case === directCollectionCase));
  assert.equal(directCollectionInvocations.length, 1);
  assert.equal(directCollectionInvocations[0].baselineMode, 'isolated-app-process');
  assert.equal(directCollectionInvocations[0].appProcessOrder, 'after-shared');
  assert.deepEqual(directCollectionInvocations[0].cases.map(ownedCase => ownedCase.case), [directCollectionCase]);
  const artistTreeCase = 'FTC-ARTIST-TREE-002 preserves collapsed and expanded preferences after reload';
  assert.equal(sharedReaderNames.includes(artistTreeCase), false);
  const artistTreeInvocations = waves[1].invocations.filter(invocation => invocation.cases.some(ownedCase => ownedCase.case === artistTreeCase));
  assert.equal(artistTreeInvocations.length, 1);
  assert.equal(artistTreeInvocations[0].baselineMode, 'owned-mutation');
  assert.deepEqual(artistTreeInvocations[0].cases.map(ownedCase => ownedCase.case), [artistTreeCase]);
  for (const caseName of [
    'FTC-SEARCH-NAV-025 keeps committed searches in an app-owned keyboard and mouse popover',
    'FTC-SEARCH-NAV-025 persists only an explicitly submitted completed query after debounced prefixes',
  ]) {
    assert.ok(sharedReaderNames.includes(caseName), `${caseName} must share the prepared gallery fixture`);
  }
  // Each isolated app process keeps its whole setup group, in the group's own case order.
  assert.deepEqual(
    isolatedFirstWave.map((invocation) => invocation.cases.map((ownedCase) => ownedCase.case))
      .sort((left, right) => left[0].localeCompare(right[0])),
    [
      [
        'FTC-SEARCH-NAV-020 resolves punctuation-credit aliases through startup and keeps both raw credits',
        'FTC-SEARCH-NAV-021 keeps empty normalized artist keys isolated',
        'FTC-SEARCH-NAV-022 starts with a collapsed scan identity and browses its repeated-space artist family',
        'FTC-ARTIST-FAMILY-015 excludes compilation track credits from family relations while keeping ordinary shared releases related',
      ],
      ['FTC-COVERS-014 keeps a decoded gallery cover stable across real gallery interactions'],
      [
        'FTC-COVERS-015 shows the exact Joseph 2023 cover decoded in the card, modal, and fullscreen lightbox',
        'FTC-COVERS-030 keeps a usable preview and exposes Retry when local full-size art is unavailable',
      ],
      ['FTC-SEARCH-NAV-002 keeps every projected family artist in the tree for a non-exact best match'],
    ].sort((left, right) => left[0].localeCompare(right[0])),
  );
  const mobileInvocationIndex = waves[1].invocations.findIndex((invocation) => invocation.cases.some(
    ({ case: name }) => name.startsWith('FTC-MOBILE-WEB-007 '),
  ));
  const ddtInvocationIndex = waves[1].invocations.findIndex((invocation) => invocation.cases.some(
    ({ case: name }) => name.startsWith('FTC-TAGS-020 '),
  ));
  assert.ok(mobileInvocationIndex >= 0);
  assert.ok(ddtInvocationIndex >= 0);
  assert.deepEqual(
    waves[1].invocations[mobileInvocationIndex].cases.map((ownedCase) => ownedCase.case),
    ['FTC-MOBILE-WEB-007 keeps ratings on one line while narrower galleries preserve selected card scale'],
  );
  assert.deepEqual(
    waves[1].invocations[ddtInvocationIndex].cases.map((ownedCase) => ownedCase.case),
    ['FTC-TAGS-020 keeps the 60-album DDT gallery stable through Studio Records splits and restores'],
  );
});

validatorTest('playback restores three wave baselines and isolates conflicting exclusion mutations', () => {
  const validator = loadValidator();
  const contract = readJson(shardContractPath);
  const matrix = readJson(path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json'));
  const shards = contract.shards;
  const waves = suiteWaves(contract, matrix, 'playback-utilities');
  const matrixByCase = new Map(matrix.map((row) => [row.case, row]));
  const waveInvocations = (waveNumber) => waves
    .filter((wave) => wave.wave === waveNumber)
    .flatMap((wave) => wave.invocations);
  const groupInvocations = (setupGroup) => waveInvocations(2).filter((invocation) => (
    invocation.cases.some((ownedCase) => matrixByCase.get(ownedCase.case).setupGroup === setupGroup)
  ));

  assert.deepEqual([...new Set(waves.map((wave) => wave.wave))].sort(), [1, 2, 3, 4, 5, 6]);
  assert.deepEqual(
    waveInvocations(1).flatMap((invocation) => invocation.cases.map(({ case: name }) => name)).sort(),
    [
      'FTC-ALBUM-DETAILS-022 touch artwork controls open full cover and Cover Lookup without hover',
      'FTC-ALBUM-DETAILS-030 two fingers pinch the full cover in and out, and below fit it rests at fit',
      'FTC-ALBUM-DETAILS-031 a pinch goes on from a double tap zoom, out and in',
      'FTC-ALBUM-DETAILS-032 a double tap still zooms out and in after a pinch',
      'FTC-ALBUM-DETAILS-033 one finger drags the zoomed cover, which stays zoomed where it is left',
      'FTC-ALBUM-DETAILS-034 a swipe at fit moves to the next and the previous gallery cover',
      'FTC-ALBUM-DETAILS-035 a cover dragged far while zoomed drifts back as the wheel zooms out and is centred at fit',
      'FTC-ALBUM-DETAILS-036 Album Details open at phone width is open again for the same album when its address loads in a new page',
      'FTC-PLAYBACK-TAKEOVER-004 after a playing browser closes without a word, the first press in another browser plays the song and never stops it',
      'FTC-SETTINGS-H04 Period includes complete local dates across skipped midnight',
      'FTC-SETTINGS-I02 Scrobbling statistics and readable Foobar help retain disabled playlist import',
      'FTC-SETTINGS-S06 searches preserve independent tab queries and unsaved editors',
      'FTC-TAGS-024 completes a verified Album and Exception intent during app restart',
      'FTC-UTIL-PROBLEMS-001 scopes exclusions with optimistic persistence and reload',
      'FTC-UTIL-PROBLEMS-011 hides dead problem actions for a generated excluded album',
      'FTC-UTIL-PROBLEMS-011 opens the exact problematic track from album details',
      'FTC-UTIL-PROBLEMS-021 a search shows why each entry matched and the detail controls match Album Details',
      'FTC-UTIL-PROBLEMS-022 the phone Problematic Files list scrolls by touch past its first screen',
      'FTC-ANCHOR-JOIN-001 every desktop dropdown joins its trigger in one square outline at 1440 px and DPR 1',
      'FTC-ANCHOR-JOIN-001 every desktop dropdown joins its trigger in one square outline at 1440 px and DPR 1.25',
      'FTC-ANCHOR-JOIN-001 every desktop dropdown joins its trigger in one square outline at 1440 px and DPR 2',
      'FTC-ANCHOR-JOIN-002 every phone dropdown joins its trigger in one square outline at 390 px',
      'FTC-SETTINGS-I04 Integrations tabs use PF section headings and golden Library subsections at 1440 px',
      'FTC-SETTINGS-I05 phone Integrations sections keep PF headings and golden Library subsections at 390 px',
      'FTC-PAGE-HEADERS-001 desktop account and admin page headers are the Gallery header at 1440 px',
      'FTC-PAGE-HEADERS-002 phone Settings and admin headers keep the Gallery hamburger slot then Back then the title at 360 390 and 412 px',
      'FTC-PAGE-HEADERS-003 phone artist header centres hamburger name and info on one line with the count under the name',
      'FTC-SHARED-SPINNER-001 every spinner the library shell mounts is the shared spinner',
      'FTC-APPEARANCE-ANCHOR-001 the phone Appearance section picker joins its menu with square corners and no grey or rounded bits',
      'FTC-SETTINGS-NAV-002 the phone Admin page opens and its menu opens on the first tap within budget',
      'FTC-PLAYBACK-OFFLINE-001 a seek past the received audio offline stays playing silently, resumes by itself when the network returns, and one Play press continues a paused one',
      'FTC-PLAYER-029 The playing song keeps sounding through a press until the pressed song starts',
    ].sort(),
  );
  assert.deepEqual(
    waveInvocations(3).flatMap((invocation) => invocation.cases.map(({ case: name }) => name)).sort(),
    [
      'FTC-PLAYER-037 an OGG Vorbis, an Opus and an AAC track each play and seek to the middle in the browser as their own audio',
      'FTC-PLAYER-038 Play on a restored CUE track before it has opened plays it from its saved place',
      'FTC-LIBROOTS-016 / 017 / 018 reconciles filesystem changes and confirms missing-album removal',
      'FTC-LIBROOTS-026 removing a root hides its albums from the gallery, search, the Artist Tree and Problematic Files until it is added back',
      'FTC-LIBROOTS-022 a deleted New Arrivals album leaves by itself while a deleted Hoard album waits for confirmed removal',
      'FTC-LIBROOTS-023 an unplugged root keeps its albums and a dismissed watcher warning stays dismissed until Full Rescan recovers it',
      'FTC-LIBROOTS-024 a root used by another category or nested in one is refused and roots saved together index once',
      'FTC-UTIL-PROBLEMS-001 rolls back failed exclusion creation and reversion',
      'FTC-UTIL-PROBLEMS-014 a watcher-found problem album appears in the open Problematic Files list without a reload',
      'FTC-UTIL-PROBLEMS-015 an exclusion the library cannot save after a held scan comes back and is reported in Rules, while the other applies',
      'FTC-SOURCE-MARKERS-001 Hoard and New Arrivals markers in Album Details are the Gallery badges on desktop and phone',
      'FTC-SPLIT-ALBUMS-001 a split release sits in both main discographies and the Split albums switch cycles Show Separate Hide',
      'FTC-ALBUM-DETAILS-041 Album Details gives a named second disc its own length in disc-tag order, keeps a long title on one line without moving Close, and pans only overflowing track credits',
      'FTC-PLAYBACK-OFFLINE-004 owner round 7 with Wi-Fi off and on: a click in the received audio plays at once, the head never jumps to the start, the song plays on by itself when the server is back, one Play continues it, and one press plays another song',
      'FTC-PLAYBACK-OFFLINE-005 owner round 7 with the server answering 530 for a minute after Wi-Fi returns: a click in the received audio plays at once, the head never jumps to the start, the song plays on by itself when the server is back, one Play continues it, and one press plays another song',
      'FTC-PLAYER-028 A press on the next track of the playing album starts it as soon as the server confirms the press',
      'FTC-PLAYER-031 each track of a CUE album in one WAV image is heard within the press budget',
      'FTC-PLAYER-032 a CUE album in one WAV image plays across every track boundary without stalling',
      'FTC-PLAYER-033 another computer shows the song playing elsewhere while it plays through a slow, loaded stream',
      "FTC-PLAYER-034 a weakening and recovering connection changes the playing song's step without a pause or stall, on a 4x slower processor, while another computer shows it playing elsewhere",
      'FTC-PLAYER-035 a song whose file was removed says "Playback unavailable for this track" in the player, and a playable song restores it',
      'FTC-PLAYER-036 a WavPack and TTA album appears in the gallery with its tags and lengths, and both formats play',
      "FTC-UTIL-PROBLEMS-023 A rule whose file left the library is shown as inactive: its row looks disabled (dimmed, with a 'no longer in the library' line), its file name is shown, no path, and Revert rule stays enabled and removes it (it stays gone after a reload)",
      'FTC-UTIL-PROBLEMS-025 a scanned CUE sheet whose audio has no album is listed in Problematic Files with its type and message, and never in the library',
    ].sort(),
  );
  assert.deepEqual(waveInvocations(4).flatMap((invocation) => invocation.cases.map(({ case: name }) => name)).sort(), [
    'FTC-LIBROOTS-025 a retag that drops one file year keeps one album card with its year',
    'FTC-PLAYBACK-TAKEOVER-005 while another browser really plays, a press on a song shows the playing-elsewhere overlay at once and never starts the song here',
    'FTC-SETTINGS-I01 real folder picking preserves Cancel and validates saved root membership',
    'FTC-PLAYBACK-NAV-001 play, open another artist in a new page load, and one press on a song plays it at once',
    'FTC-PLAYBACK-TAKEOVER-003 after a playing tab closes, one press on a song in another browser plays it within seconds',
  ].sort());
  assert.deepEqual(waveInvocations(5).flatMap((invocation) => invocation.cases.map(({ case: name }) => name)).sort(), [
    'FTC-PLAYER-030 Pressing Play after Pause asks the server and plays the paused song on from its place, on a normal and a 4x slower processor',
    'FTC-PLAYBACK-OFFLINE-006 offline, seeks forward and back inside the received audio play, seeks past it wait silently at their place, Play is never dimmed or disabled, and the song plays on by itself when the network returns',
    'FTC-PREVIEW-STORAGE-001 / 002 relocates generated previews safely and denies non-owner access',
    'FTC-PLAYBACK-TITLE-001 pressing another song while one plays never shows the playing song again once the pressed one shows',
  ].sort());
  assert.deepEqual(waveInvocations(6).flatMap((invocation) => invocation.cases.map(({ case: name }) => name)).sort(), [
    'FTC-PLAYBACK-OFFLINE-007 with the app server stopped mid-song and started again, the head never goes back, the button stays Pause, Playback unavailable never shows, and the song plays on by itself within 3 s of the server answering',
    'FTC-LIBROOTS-027 a tag edited while the app is stopped shows after the restart without a scan',
    'FTC-PLAYBACK-OFFLINE-008 while the tunnel takes every connection and answers none, a seek past the received audio waits silently at its place on Pause and plays on by itself within 3 s of the server answering, a song pressed in the hang starts with that one press within 3 s of the server answering, and Playback unavailable never shows',
    "FTC-PLAYBACK-TAKEOVER-001 Play on the playing-elsewhere overlay continues the other device's song here at its place and stops the other device",
  ].sort());
  const overflow = matrix.map(row => row.case.startsWith('FTC-SETTINGS-I01 ') ? { ...row, executionWave: 7 } : row);
  const overflowShard = shards.find((shard) => shard.invocations.some((invocation) => invocation.cases.some(
    ({ case: name }) => name.startsWith('FTC-SETTINGS-I01 '),
  )));
  assert.throws(() => validator.executionWavesForShard(overflowShard, overflow), /executionWave 1 through 6/);
  const expiryInvocations = groupInvocations('loop-edit-expiry');
  assert.deepEqual(expiryInvocations.map((invocation) => invocation.cases.length), [1, 1, 1]);
  assert.deepEqual(
    expiryInvocations.flatMap((invocation) => invocation.cases.map(({ case: name }) => name)).sort(),
    [
      'FTC-PLAYER-017 / FTC-UTIL-LOOPS-024 loop creation expires through the shared production session controller',
      'FTC-PLAYER-017 / FTC-UTIL-LOOPS-024 page reload exits bottom-player loop edit mode',
      'FTC-PLAYER-017 / FTC-UTIL-LOOPS-024 returning to a suspended tab reconciles an overdue loop edit lease',
    ].sort(),
  );
  const lateNonAlbumInvocations = groupInvocations('late-non-album-mutations');
  assert.deepEqual(lateNonAlbumInvocations.map((invocation) => invocation.cases.length), [1, 1, 1, 1, 1, 1, 1]);
  assert.deepEqual(
    lateNonAlbumInvocations.flatMap((invocation) => invocation.cases.map(({ case: name }) => name)).sort(),
    [
      'FTC-NON-ALBUM-012 renders exception groups as the approved compact track table',
      'FTC-NON-ALBUM-016 keeps named Custom Collections out of Gallery and in library-wide Loose Tracks',
      'FTC-GALLERY-NAV-042 browser Back and Forward move between collections, All Loose Tracks and a search gallery',
      'FTC-NON-ALBUM-011 permits a nonempty Album rename from post-rarity Problematic Files',
      'FTC-NON-ALBUM-014 clears Album durably and refreshes Problematic Files',
      'FTC-TAGS-004 and FTC-NON-ALBUM-014 preserve rapid Album and Exception edits across gallery transitions',
      'FTC-NON-ALBUM-010 / FTC-NON-ALBUM-009 / FTC-NON-ALBUM-008 / FTC-NON-ALBUM-007 / FTC-NON-ALBUM-006 / FTC-TAGS-007 / FTC-NON-ALBUM-005 keeps rarity modal transitions and sibling album state canonical',
    ].sort(),
  );
  const failedSaveRetryInvocation = waveInvocations(2).find(
    (invocation) => invocation.baselineMode === 'isolated-app-process'
      && invocation.cases.some(({ case: name }) => name.includes('failed tag saves preserve')),
  );
  assert.deepEqual(
    failedSaveRetryInvocation?.cases.map(({ case: name }) => name),
    ['FTC-TAGS-023 failed tag saves preserve the source modal for a successful retry'],
  );
  const rescanInvocation = waveInvocations(2).find(
    (invocation) => invocation.config === 'playwright.non-album-rescan.config.js',
  );
  assert.deepEqual(
    rescanInvocation.cases.map(({ case: name }) => name),
    ['FTC-NON-ALBUM-013 keeps a strongly inferred blank-Album track in Other and Album Details'],
  );
});

validatorTest('every generated shard keeps its suites inside their effect-compatible wave budgets', () => {
  const validator = loadValidator();
  const contract = readJson(shardContractPath);
  const matrix = readJson(path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json'));
  const expected = new Map([
    ['gallery-search-visual', [1, 2, 3, 4]],
    ['cover-providers', [1, 2, 3, 4]],
    ['metadata-mutations', [1, 2, 3]],
    ['playback-utilities', [1, 2, 3, 4, 5, 6]],
  ]);
  for (const [suite, waves] of expected) {
    assert.deepEqual(suiteWaves(contract, matrix, suite).map((wave) => wave.wave), waves, suite);
  }
  const matrixByCase = new Map(matrix.map((row) => [row.case, row]));

  for (const shard of contract.shards) {
    const waves = validator.executionWavesForShard(shard, matrix);
    assert.equal(
      waves.flatMap((wave) => wave.invocations.flatMap((invocation) => invocation.cases)).length,
      shard.invocations.flatMap((invocation) => invocation.cases).length,
    );
    for (const wave of waves) {
      const rank = (invocation) => ({
        'isolated-app-process': invocation.appProcessOrder === 'after-shared' ? 3 : 0,
        'shared-setup': 1,
        'owned-mutation': 2,
        'global-mutation': 4,
      }[invocation.baselineMode]);
      assert.deepEqual(wave.invocations.map(rank), wave.invocations.map(rank).sort());
      for (const invocation of wave.invocations) {
        const invocationRows = invocation.cases.map((ownedCase) => matrixByCase.get(ownedCase.case));
        if (invocationRows.some((row) => row.stateMode !== 'read-only')) {
          assert.equal(invocation.cases.length, 1, `${shard.name}: ${invocation.cases[0].case}`);
        } else {
          assert.ok(invocationRows.every((row) => row.setupScope === 'suite'));
        }
      }
      const ordered = wave.invocations.flatMap((invocation) => invocation.cases);
      const rows = ordered.map((ownedCase) => matrixByCase.get(ownedCase.case));
      assert.ok(rows.every((row) => (
        row.setupScope !== 'isolated' || Number.isInteger(row.executionWave)
      )));
      assert.ok(rows.filter((row) => row.stateMode === 'global-mutation').length <= 1);
      const globalIndex = rows.findIndex((row) => row.stateMode === 'global-mutation');
      assert.ok(globalIndex === -1 || globalIndex === rows.length - 1);
    }
  }
  assert.doesNotMatch(
    String(validator.runFunctionalShard),
    /hasCompleteWaveAssignment/,
  );
});

validatorTest('read-only shard cases reuse one prepared fixture and restore once after the shard', () => {
  const validator = loadValidator();
  const contract = readJson(shardContractPath);
  const matrix = readJson(path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json'));
  const matrixByCase = new Map(matrix.map((row) => [row.case, row]));
  const sourceShard = contract.shards[0];
  const readOnlyCases = sourceShard.invocations
    .flatMap((invocation) => invocation.cases.map((ownedCase) => ({ invocation, ownedCase })))
    .filter(({ ownedCase }) => {
      const row = matrixByCase.get(ownedCase.case);
      return row.setupScope === 'suite' && row.stateMode === 'read-only';
    })
    // Two readers that share one invocation: the same config, project and app environment.
    .filter(({ invocation, ownedCase }, _, readers) => (
      invocation === readers[0].invocation
      && JSON.stringify(ownedCase.appEnvironment || {}) === JSON.stringify(readers[0].ownedCase.appEnvironment || {})
    ))
    .slice(0, 2);
  const shard = {
    ...sourceShard,
    invocations: readOnlyCases.map(({ invocation, ownedCase }) => ({
      config: invocation.config,
      project: invocation.project,
      workers: 1,
      cases: [ownedCase],
    })),
  };
  const runnerTemp = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-functional-read-only-'));
  const fixtureWorkRoot = path.join(runnerTemp, 'fixture-work');
  const fixtureRoot = path.join(fixtureWorkRoot, 'shared');
  const sourceFixtureRoot = path.join(runnerTemp, 'downloaded-fixture');
  fs.mkdirSync(path.join(fixtureRoot, 'media'), { recursive: true });
  fs.mkdirSync(path.join(sourceFixtureRoot, 'media'), { recursive: true });
  fs.writeFileSync(path.join(fixtureRoot, 'manifest.json'), '{}', 'utf8');
  const calls = [];
  const touchedCalls = [];

  try {
    const result = validator.runFunctionalShard({ shards: [shard] }, shard.name, {
      repoRoot,
      caseMatrix: matrix,
      // Grouping alone: the committed known-polluter list isolates its own cases (tested apart).
      knownPolluters: { schemaVersion: 1, enforced: false, entries: [] },
      provesSettledStart: false,
      env: {
        RUNNER_TEMP: runnerTemp,
        ALBUM_HAVEN_FUNCTIONAL_OUTPUT_ROOT: path.join(runnerTemp, 'output'),
        ALBUM_HAVEN_FUNCTIONAL_BLOB_ROOT: path.join(runnerTemp, 'blob'),
        ALBUM_HAVEN_FUNCTIONAL_FIXTURE_WORK_ROOT: fixtureWorkRoot,
        ALBUM_HAVEN_FUNCTIONAL_SOURCE_FIXTURE_ROOT: sourceFixtureRoot,
        ALBUM_HAVEN_FUNCTIONAL_PORT_BASE: '5300',
        ALBUM_HAVEN_FIXTURE_ROOT: fixtureRoot,
        ALBUM_HAVEN_MEDIA_ROOT: path.join(fixtureRoot, 'media'),
        DATABASE_MIGRATOR_URL:
          'postgresql://album_haven_migrator_f_456@localhost/album_haven_ci_f_456',
        DATABASE_IMAGE_CLONER_URL: 'postgresql://album_haven_cloner_f_456@localhost/postgres',
        PLAYWRIGHT_PYTHON: 'fixture-python',
      },
      spawnSyncFn(executable, args, options) {
        if (args.includes('--mode=writes')) return writesReport();
        if (args.includes('--mode=backfills')) return backfillsReport();
        if (args.includes('--mode=touched')) {
          touchedCalls.push(args);
          return touchedReport();
        }
        calls.push({ executable, args, options });
        if (args[0].endsWith('restore-functional-media.cjs') && args.includes('--mode=restore')) {
          return mediaReport();
        }
        if (args.includes('--mode=build')) return goldenImageBuilt();
        return { status: 0, signal: null };
      },
    });

    assert.deepEqual(result, { exitCode: 0, signal: null });
    const checkpointCalls = calls.filter((call) => call.executable === 'fixture-python');
    const playwrightCalls = calls.filter(isTestInvocation);
    const mediaCalls = calls.filter((call) => call.args[0].endsWith('restore-functional-media.cjs'));
    assert.deepEqual(
      checkpointCalls.map((call) => call.args.find((arg) => arg.startsWith('--mode='))),
      // The readers run on the started image: one settled start freezes it, then one restore per
      // invocation, the playback cache check on a restored started image, and the final restore.
      ['--mode=build', '--mode=prepare', '--mode=freeze', '--mode=restore', '--mode=restore',
        '--mode=playback-caches', '--mode=restore', '--mode=verify'],
    );
    assert.equal(playwrightCalls.length, 1);
    assert.deepEqual(
      mediaCalls.map((call) => call.args[1]),
      // The settled start's media captured with the started image, then the same restores as the image.
      ['--mode=capture', '--mode=restore', '--mode=restore', '--mode=verify'],
    );
    assert.equal(playwrightCalls[0].options.env.ALBUM_HAVEN_FIXTURE_ROOT, fixtureRoot);
    assert.deepEqual(
      playwrightCalls[0].args.filter((arg) => arg.startsWith('tests/e2e/')),
      [...new Set(readOnlyCases.map(({ ownedCase }) => ownedCase.test))],
    );
    const grepIndex = playwrightCalls[0].args.indexOf('--grep');
    assert.notEqual(grepIndex, -1);
    const titlePattern = playwrightCalls[0].args[grepIndex + 1];
    assert.ok(readOnlyCases.every(({ ownedCase }) => new RegExp(titlePattern).test(ownedCase.case)));
    assert.ok(readOnlyCases.every(({ ownedCase }) => new RegExp(titlePattern).test(
      `functional ${ownedCase.test} nested describe ${ownedCase.case} @area:${ownedCase.area}`,
    )), 'leaf selection must match Playwright space-delimited nested titles and area tags');
  } finally {
    fs.rmSync(runnerTemp, { recursive: true, force: true });
  }
});

function runImageVariantShard(validator, {
  buildResult = goldenImageBuilt(), mediaChanged = () => [], writeAllowlist, touchedTables = {}, rowAudit,
  firstStartCases, settleResult = { status: 0, signal: null }, startWrites = () => [], provesSettledStart,
  expectedFullRescanWrites = [],
  writeDetail = true, backfills = () => ({}),
  playwright = () => ({ status: 0, signal: null }),
} = {}) {
  const { shard, matrix } = invocationIsolationFixture();
  const rebuild = matrix.find((row) => row.case === 'explicit isolated A');
  rebuild.setupGroup = 'startup-projection-rebuild';
  rebuild.appProcessOrder = 'before-shared';
  if (rowAudit) for (const row of matrix) row.preparationAudit = rowAudit(row);
  shard.invocations[0].cases = shard.invocations[0].cases
    .filter((ownedCase) => ['reads baseline B', 'explicit isolated A', 'mutates baseline A'].includes(ownedCase.case));
  const runnerTemp = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-functional-shard-'));
  const fixtureWorkRoot = path.join(runnerTemp, 'fixture-work');
  const fixtureRoot = path.join(fixtureWorkRoot, 'shared');
  const sourceFixtureRoot = path.join(runnerTemp, 'downloaded-fixture');
  fs.mkdirSync(path.join(fixtureRoot, 'media'), { recursive: true });
  fs.mkdirSync(path.join(sourceFixtureRoot, 'media'), { recursive: true });
  const calls = [];
  const touchedCalls = [];
  const writesCalls = [];
  const backfillsCalls = [];
  const output = [];
  const write = process.stdout.write;
  process.stdout.write = (chunk) => { output.push(String(chunk)); return true; };
  try {
    const result = validator.runFunctionalShard({ shards: [shard] }, shard.name, {
      repoRoot,
      caseMatrix: matrix,
      ...(writeAllowlist ? { writeAllowlist } : {}),
      ...(firstStartCases ? { firstStartCases } : {}),
      ...(provesSettledStart === undefined ? {} : { provesSettledStart }),
      expectedFullRescanWrites,
      env: {
        RUNNER_TEMP: runnerTemp,
        ALBUM_HAVEN_FUNCTIONAL_OUTPUT_ROOT: path.join(runnerTemp, 'output'),
        ALBUM_HAVEN_FUNCTIONAL_BLOB_ROOT: path.join(runnerTemp, 'blob'),
        ALBUM_HAVEN_FUNCTIONAL_FIXTURE_WORK_ROOT: fixtureWorkRoot,
        ALBUM_HAVEN_FUNCTIONAL_SOURCE_FIXTURE_ROOT: sourceFixtureRoot,
        ALBUM_HAVEN_FUNCTIONAL_PORT_BASE: '5400',
        ALBUM_HAVEN_FIXTURE_ROOT: fixtureRoot,
        ALBUM_HAVEN_MEDIA_ROOT: path.join(fixtureRoot, 'media'),
        DATABASE_MIGRATOR_URL: 'postgresql://album_haven_migrator_f_789@localhost/album_haven_ci_f_789',
        DATABASE_IMAGE_CLONER_URL: 'postgresql://album_haven_cloner_f_789@localhost/postgres',
        PLAYWRIGHT_PYTHON: 'fixture-python',
        ...(writeDetail ? { ALBUM_HAVEN_FUNCTIONAL_WRITE_DETAIL: '1' } : {}),
      },
      spawnSyncFn(executable, args, options) {
        if (args.includes('--mode=writes')) {
          writesCalls.push(args);
          return args.includes('--detail') ? writesReport(startWrites(args)) : writesReport();
        }
        if (args.includes('--mode=touched')) {
          touchedCalls.push(args);
          return touchedReport(touchedTables);
        }
        if (args.includes('--mode=backfills')) {
          backfillsCalls.push(args);
          return backfillsReport(backfills(backfillsCalls.length));
        }
        calls.push({ executable, args, options });
        if (args.includes('--mode=build')) return buildResult;
        if (args[0].endsWith('run-playwright.cjs') && !args.includes('--grep')) return settleResult;
        if (args[0].endsWith('restore-functional-media.cjs')) {
          return args.includes('--mode=restore') ? mediaReport(mediaChanged(args)) : { status: 0, signal: null };
        }
        if (args[0].endsWith('run-playwright.cjs')) return playwright(args, options);
        return { status: 0, signal: null };
      },
    });
    return { result, calls, shard, matrix, touchedCalls, writesCalls, output: output.join('') };
  } finally {
    process.stdout.write = write;
    fs.rmSync(runnerTemp, { recursive: true, force: true });
  }
}

function imageSequence(calls) {
  return calls.filter((call) => call.args[0].endsWith('functional-golden-image.py'))
    .map((call) => call.args.filter((arg) => /^--(mode|variant)=/.test(arg)).join(':'));
}

validatorTest('a settle-only start runs the default functional start with no cases and reports what each start wrote', () => {
  const validator = loadValidator();
  const { result, calls, writesCalls, output } = runImageVariantShard(validator, {
    startWrites: (args) => (args.includes('--variant=started') ? [] : [{
      table: 'app.accounts', op: 'update', rows: 1, owner: { account: 'worker' }, samples: ['1'],
    }]),
  });
  assert.deepEqual(result, { exitCode: 0, signal: null });
  const settles = calls.filter((call) => call.args[0].endsWith('run-playwright.cjs') && !isTestInvocation(call));
  assert.equal(settles.length, 3);
  for (const settle of settles) {
    assert.equal(settle.options.env.ALBUM_HAVEN_E2E_SETTLE_ONLY, '1');
    assert.ok(settle.args.includes('--config=playwright.config.js') && settle.args.includes('--project=functional'));
    assert.ok(!settle.args.some((arg) => arg.startsWith('tests/')), 'a settle-only start selects no spec');
    assert.equal(settle.options.env.DATABASE_IMAGE_CLONER_URL, undefined);
  }
  // No settle start scans (a quick scan marked the fixture's seeded tracks without a file missing, P9-CI-033
  // run 50984334316) except the proving shard's third, the run's one Full Rescan. Cases never scan from the runner.
  assert.deepEqual(settles.map((settle) => settle.options.env.ALBUM_HAVEN_E2E_SETTLE_SCAN), [undefined, undefined, 'full']);
  assert.ok(calls.filter(isTestInvocation).every((call) => call.options.env.ALBUM_HAVEN_E2E_SETTLE_ONLY === undefined
    && call.options.env.ALBUM_HAVEN_E2E_SETTLE_SCAN === undefined));
  // The three start reports come first; the invocations' own reports (with detail too) follow.
  const detailed = writesCalls.filter((args) => args.includes('--detail'));
  assert.deepEqual(detailed.slice(0, 3).map((args) => args.find((arg) => arg.startsWith('--variant='))),
    ['--variant=ready', '--variant=started', '--variant=started']);
  const reports = output.split('\n').filter((line) => line.startsWith('[functional-shard-start-writes] '))
    .map((line) => JSON.parse(line.slice(line.indexOf('{'))));
  assert.deepEqual(reports.map(({ start, variant, writes }) => [start, variant, writes.length]),
    [[1, 'ready', 1], [2, 'started', 0], [3, 'started', 0]]);
  assert.match(output, /\[functional-shard-settled-start\] \{"shard":"invocation-isolation","settledInvocations":2,"secondStartWrites":0,"secondStartTables":\[\],"fullRescanWrites":0,"fullRescanTables":\[\],"fullRescanChange":\{"added":\[\],"removed":\[\]\}\}/);
  // The backfills are read on the ready image and after the settled start.
  const backfills = output.split('\n').filter((line) => line.startsWith('[functional-shard-backfills] '))
    .map((line) => JSON.parse(line.slice(line.indexOf('{'))));
  assert.deepEqual(backfills.map(({ phase, complete }) => [phase, complete]), [['ready', true], ['settled', true]]);
});

validatorTest('the settled-start line names how the Full Rescan\'s writes differ from the expected list', () => {
  const validator = loadValidator();
  const { result, output } = runImageVariantShard(validator, {
    expectedFullRescanWrites: ['library.local_albums:update', 'library.local_tracks:update'],
    startWrites: (args) => (args.includes('--variant=started') ? [
      { table: 'library.local_tracks', op: 'update', rows: 2, owner: { kind: 'aggregate' }, samples: ['1'] },
      { table: 'library.libraries', op: 'update', rows: 1, owner: { kind: 'global' }, samples: ['1'] },
    ] : []),
  });
  assert.deepEqual(result, { exitCode: 0, signal: null });
  const line = output.split('\n').find((entry) => entry.startsWith('[functional-shard-settled-start] '));
  assert.deepEqual(JSON.parse(line.slice(line.indexOf('{'))).fullRescanChange,
    { added: ['library.libraries:update'], removed: ['library.local_albums:update'] });
});

validatorTest('a settled start that leaves a backfill unfinished or marks a track file missing builds no started image', () => {
  const validator = loadValidator();
  for (const settled of [
    { complete: false, file_identity: 'running' },
    { complete: false, file_identity: null },
    { complete: false, folder_file_counts: false },
    { missing_track_files: 6083 },
  ]) {
    const { result, calls, output } = runImageVariantShard(validator, {
      backfills: (call) => (call === 1 ? {} : settled),
    });
    assert.deepEqual(result, { exitCode: 1, signal: null }, JSON.stringify(settled));
    assert.ok(!imageSequence(calls).includes('--mode=freeze'), JSON.stringify(settled));
    assert.match(output, /\[functional-shard-backfills\] \{"shard":"invocation-isolation","phase":"settled"/);
  }
});

validatorTest('a start report names at most three folders per write, the busiest, with how many it left out', () => {
  const validator = loadValidator();
  // A scan can write every seeded folder (P9-CI-033): one line per start stays readable in a job log.
  const folders = Object.fromEntries(Array.from({ length: 600 }, (_, index) => [`Artist ${index}/Album`, index + 1]));
  const { result, output } = runImageVariantShard(validator, {
    startWrites: (args) => (args.includes('--variant=started') ? [] : [{
      table: 'library.local_tracks', op: 'update', rows: 7200, owner: { folders, match: 'prefix' }, samples: ['1'],
    }]),
  });
  assert.deepEqual(result, { exitCode: 0, signal: null });
  const line = output.split('\n').find((entry) => entry.startsWith('[functional-shard-start-writes] '));
  assert.ok(line.length < 2000, `start report is ${line.length} characters`);
  const [write] = JSON.parse(line.slice(line.indexOf('{'))).writes;
  assert.deepEqual(write.owner, {
    folders: Object.fromEntries(Array.from({ length: 3 }, (_, index) => [`Artist ${599 - index}/Album`, 600 - index])),
    foldersOmitted: 597,
    match: 'prefix',
  });
});

validatorTest('a shard that does not prove the settled start makes one settle-only start and keeps its media', () => {
  const validator = loadValidator();
  const { result, calls, output } = runImageVariantShard(validator, { provesSettledStart: false });
  assert.deepEqual(result, { exitCode: 0, signal: null });
  assert.equal(calls.filter((call) => call.args[0].endsWith('run-playwright.cjs') && !isTestInvocation(call)).length, 1);
  assert.doesNotMatch(output, /functional-shard-settled-start/);
  const media = calls.filter((call) => call.args[0].endsWith('restore-functional-media.cjs')).map((call) => call.args[1]);
  assert.equal(media[0], '--mode=capture');
  const invocations = calls.filter(isTestInvocation);
  assert.ok(invocations.length > 0);
});

validatorTest('a case that asserts the first start keeps the unsettled ready image', () => {
  const validator = loadValidator();
  const { result, calls } = runImageVariantShard(validator, { firstStartCases: new Set(['reads baseline B']) });
  assert.deepEqual(result, { exitCode: 0, signal: null });
  assert.deepEqual(imageSequence(calls), [
    '--mode=build', '--mode=prepare', '--mode=freeze',
    '--mode=restore:--variant=missing', '--mode=restore:--variant=ready', '--mode=restore:--variant=started',
    '--mode=restore:--variant=started', '--mode=playback-caches', '--mode=restore:--variant=ready', '--mode=verify',
  ]);
});

validatorTest('no settle-only start runs when no invocation can start settled', () => {
  const validator = loadValidator();
  const { result, calls } = runImageVariantShard(validator, {
    firstStartCases: new Set(['reads baseline B', 'mutates baseline A']),
  });
  assert.deepEqual(result, { exitCode: 0, signal: null });
  assert.ok(!calls.some((call) => call.args[0].endsWith('run-playwright.cjs') && !isTestInvocation(call)));
  assert.ok(!imageSequence(calls).includes('--mode=freeze'));
});

validatorTest('a failed settle-only start fails the shard and every case still runs on the ready image', () => {
  const validator = loadValidator();
  const { result, calls } = runImageVariantShard(validator, { settleResult: { status: 1, signal: null } });
  assert.deepEqual(result, { exitCode: 1, signal: null });
  assert.equal(calls.filter(isTestInvocation).length, 3);
  assert.ok(!imageSequence(calls).some((step) => step.includes('started') || step.includes('freeze')));
  // The failed start's files go back before the first case.
  const settleAt = calls.findIndex((call) => call.args[0].endsWith('run-playwright.cjs') && !isTestInvocation(call));
  const firstCaseAt = calls.findIndex(isTestInvocation);
  assert.ok(calls.slice(settleAt, firstCaseAt).some((call) => (
    call.args[0].endsWith('restore-functional-media.cjs') && call.args.includes('--mode=restore')
    && !call.args.some((arg) => arg.includes('started-media'))
  )));
});

validatorTest('only a default functional start without app environment, scenario or cover-miss seeding starts settled', () => {
  const { startsSettled } = loadValidator();
  const invocation = (overrides = {}) => ({
    imageVariant: 'ready', config: 'playwright.config.js', project: 'functional', fixtureCases: [],
    cases: [{ case: 'a case', test: 'tests/e2e/specs/a.spec.js' }], ...overrides,
  });
  const none = new Set();
  assert.equal(startsSettled(invocation(), none), true);
  assert.equal(startsSettled(invocation(), new Set(['a case'])), false);
  assert.equal(startsSettled(invocation({ imageVariant: 'missing' }), none), false);
  assert.equal(startsSettled(invocation({ config: 'playwright.cover-rescan.config.js' }), none), false);
  assert.equal(startsSettled(invocation({ appEnvironment: { ALBUM_HAVEN_COVER_REPAIR_MIN_EDGE: '1' } }), none), false);
  assert.equal(startsSettled(invocation({ fixtureScenario: 'notificationIdentity' }), none), false);
  assert.equal(startsSettled(invocation({ fixtureCases: ['FTC-MBID-001 x'] }), none), false);
  assert.equal(startsSettled(invocation({
    cases: [{ case: 'b', test: 'tests/e2e/specs/sparseTagEditReconciliation.spec.js' }],
  }), none), false);
});

validatorTest('start-up rebuild cases start on the missing-projection image and the rest on the settled started one', () => {
  const validator = loadValidator();
  const { result, calls, shard, touchedCalls } = runImageVariantShard(validator);
  assert.deepEqual(result, { exitCode: 0, signal: null });
  // One report of the tables each invocation wrote, without the cloner login or the image key.
  assert.equal(touchedCalls.length, 3);
  assert.ok(touchedCalls.every((args) => args[0].endsWith('functional-golden-image.py')
    && !args.some((arg) => arg.startsWith('--cloner-url=') || arg.startsWith('--expected-key='))));
  const sequence = calls.map((call) => {
    if (call.args[0].endsWith('run-playwright.cjs')) {
      if (!isTestInvocation(call)) return `settle:${call.options.env.ALBUM_HAVEN_E2E_SETTLE_ONLY}`;
      const pattern = new RegExp(call.args[call.args.indexOf('--grep') + 1]);
      return shard.invocations[0].cases.filter((ownedCase) => pattern.test(ownedCase.case))
        .map((ownedCase) => ownedCase.case).join(', ');
    }
    if (call.args[0].endsWith('restore-functional-media.cjs')) {
      const started = call.args.some((arg) => arg.startsWith('--source-media-root=') && arg.includes('started-media'));
      return `media:${call.args[1]}${started ? ':started' : ''}`;
    }
    return ['image', ...call.args.filter((arg) => /^--(mode|variant)=/.test(arg))].join(':');
  });
  assert.deepEqual(sequence, [
    'image:--mode=build',
    // One settled start on ready, its playback caches built, frozen as started with the media it wrote;
    // this proving shard then makes a second start that must write nothing and a third whose Full Rescan
    // is reported, and puts the started media back.
    'settle:1',
    'image:--mode=prepare',
    'media:--mode=capture',
    'image:--mode=freeze',
    'settle:1',
    'settle:1',
    'media:--mode=restore:started',
    // The isolated before-shared rebuild case runs first, on the image taken before preparation and
    // the fixture's own media.
    'media:--mode=restore',
    'image:--mode=restore:--variant=missing',
    'explicit isolated A',
    'media:--mode=restore',
    'media:--mode=restore:started',
    'image:--mode=restore:--variant=started',
    'reads baseline B',
    'media:--mode=restore:started',
    'image:--mode=restore:--variant=started',
    'mutates baseline A',
    'media:--mode=restore:started',
    // The started image's playback caches still match their files after every restore of the shard.
    'image:--mode=restore:--variant=started',
    'image:--mode=playback-caches',
    'media:--mode=restore',
    'image:--mode=restore:--variant=ready',
    'media:--mode=verify',
    'image:--mode=verify',
  ]);
  const imageCalls = calls.filter((call) => call.args[0].endsWith('functional-golden-image.py'));
  // The playback cache preparation and check work on the job database alone: no image key, no cloner.
  const imageModeCalls = imageCalls.filter((call) => (
    !call.args.includes('--mode=prepare') && !call.args.includes('--mode=playback-caches')));
  assert.ok(imageModeCalls.filter((call) => !call.args.includes('--mode=build'))
    .every((call) => call.args.includes(`--expected-key=${GOLDEN_IMAGE_KEY}`)));
  assert.ok(imageModeCalls.filter((call) => !call.args.includes('--mode=verify'))
    .every((call) => call.args.includes('--cloner-url=postgresql://album_haven_cloner_f_789@localhost/postgres')));
  assert.deepEqual(imageCalls.filter((call) => call.args.includes('--mode=prepare'))
    .map((call) => call.args.filter((arg) => arg.startsWith('--') && !arg.startsWith('--database-url='))),
  [['--mode=prepare', '--preparation=playback']]);
  for (const call of calls.filter((candidate) => !candidate.args[0].endsWith('functional-golden-image.py'))) {
    assert.equal(call.options.env.DATABASE_IMAGE_CLONER_URL, undefined, 'only the image tool may hold the cloner login');
    assert.ok(!call.args.some((arg) => arg.includes('album_haven_cloner_')));
  }
});

validatorTest('a golden image build without its identity stops the shard before any case', () => {
  const validator = loadValidator();
  const { result, calls } = runImageVariantShard(validator, {
    buildResult: { status: 0, signal: null, stdout: '{"golden_image":"built"}\n' },
  });
  assert.deepEqual(result, { exitCode: 1, signal: null });
  assert.deepEqual(calls.map((call) => path.basename(call.args[0])), ['functional-golden-image.py']);
});

validatorTest('shard runner rejects missing or root-level output ownership', () => {
  const validator = loadValidator();
  const contract = readJson(shardContractPath);
  const runnerTemp = path.join(os.tmpdir(), 'album-haven-functional-owner');
  const baseEnv = {
    RUNNER_TEMP: runnerTemp,
    ALBUM_HAVEN_FUNCTIONAL_OUTPUT_ROOT: path.join(runnerTemp, 'output'),
    ALBUM_HAVEN_FUNCTIONAL_BLOB_ROOT: path.join(runnerTemp, 'blob'),
    ALBUM_HAVEN_FUNCTIONAL_PORT_BASE: '5200',
  };

  assert.throws(
    () => validator.runFunctionalShard(contract, 'functional-1', {
      repoRoot,
      env: { ...baseEnv, ALBUM_HAVEN_FUNCTIONAL_OUTPUT_ROOT: '' },
    }),
    /non-root child of RUNNER_TEMP/,
  );
  assert.throws(
    () => validator.runFunctionalShard(contract, 'functional-1', {
      repoRoot,
      env: { ...baseEnv, ALBUM_HAVEN_FUNCTIONAL_BLOB_ROOT: runnerTemp },
    }),
    /non-root child of RUNNER_TEMP/,
  );
});

test('functional workflow runs every generated job at once on Windows, each shard a lane with isolated names and ports', () => {
  const { workflow, job, jobScript, lane } = functionalJobSource();
  const contract = readJson(shardContractPath);
  assert.match(job, /name:\s*["']E2E:\s*\$\{\{\s*matrix\.job\.name\s*\}\}["']/);
  assert.match(workflow, /e2e_production_parity:\s*\r?\n\s+name:\s*["']E2E:\s*Production Parity["']/);
  assert.match(job, /runs-on:\s*windows-2025/);
  assert.match(job, /fail-fast:\s*false/);
  assert.match(job, new RegExp(`max-parallel:\\s*${contract.jobs.length}\\b`), 'every job takes a runner at once');
  assert.doesNotMatch(job, /--browser(?:=|\s+)edge\b/i);
  assert.doesNotMatch(job, /if:\s*\$\{\{\s*false\s*\}\}|if:\s*false/);

  assert.match(job, /job:\s*\$\{\{\s*fromJSON\(needs\.review_scope\.outputs\.functional_jobs_run_json\)\s*\}\}/);
  assert.match(job, /LANES_JSON:\s*\$\{\{\s*toJSON\(matrix\.job\.lanes\)\s*\}\}/);
  assert.match(job, /run-functional-job\.ps1[\s\S]*?-Lanes @\(\$env:LANES_JSON \| ConvertFrom-Json\)/);
  assert.match(jobScript, /run-functional-lane\.ps1/);
  assert.match(jobScript, /Start-Process -FilePath 'pwsh'[\s\S]*?-RedirectStandardOutput \$log/, 'every lane runs in its own process');
  assert.match(lane, /resolve-ci-shard\.cjs functional \$Shard/);
  assert.match(lane, /\$env:RUNNER_TEMP = \$laneTemp/, 'every lane has its own RUNNER_TEMP');
  const matrix = Object.entries(FUNCTIONAL_SHARDS).map(([shard, value]) => ({ shard, ...value }));
  assert.deepEqual(matrix.map((entry) => entry.shard), contract.shards.map((shard) => shard.name));
  assert.deepEqual(
    matrix.map((entry) => entry.displayName),
    contract.shards.map((_, index) => `Functional ${index + 1}`),
  );
  for (const field of ['portBase']) {
    const values = matrix.map((entry) => entry[field]);
    assert.ok(values.every(Boolean), `every functional matrix row must define ${field}`);
    assert.equal(new Set(values).size, contract.shards.length, `${field} must be unique per functional shard`);
  }
  assert.ok(matrix.every((entry) => Number(entry.portBase) > 1024));
  // Run 50479496018: functional-17's base reached 6000, which Chrome refuses (ERR_UNSAFE_PORT), and all its cases failed.
  const { isKnownUnsafeBrowserPort } = require('../../scripts/unsafe-browser-ports.cjs');
  for (const entry of matrix) {
    const block = Array.from({ length: 50 }, (_, offset) => entry.portBase + offset);
    assert.deepEqual(block.filter(isKnownUnsafeBrowserPort), [], `${entry.shard} port block ${entry.portBase}`);
  }
  assert.ok(matrix.every((entry, index) => index === 0 || entry.portBase >= matrix[index - 1].portBase + 50), 'port blocks never overlap');
  assert.match(lane, /validate-functional-shards\.cjs "--run-shard=\$Shard" @runArguments/);
  assert.match(lane, /ALBUM_HAVEN_FUNCTIONAL_FIXTURE_WORK_ROOT/);
  assert.match(lane, /album-haven-e2e-functional-fixtures-/);
  // A focused or intermediate selection reaches the lanes through the run's plan, which holds only the selected cases
  // (classify-pr-review-scope.cjs functional_cases_file, plan-ci.cjs --functional-cases): the job adds no selection.
  assert.match(job, /-RunArguments @\("--plan=\$env:RUNNER_TEMP\\ci-plan\\ci-plan\.json", "--plan-sha256=\$env:PLAN_SHA256"\)/);
  assert.match(job, /PLAN_SHA256: \$\{\{ needs\.review_scope\.outputs\.plan_sha256 \}\}/);
  assert.doesNotMatch(job, /--run-(?:suite|area|case)=/);
});

// As measured in run 50425719251: a base backup of the service taken over 127.0.0.1 before any lane
// provisions, served on localhost (a refused ::1 costs about 2 s, more than the app's 1 s pool timeout).
test('functional lanes after the first get a bounded base-backup server on localhost, and nothing is retried', () => {
  const { job, jobScript, lane } = functionalJobSource();
  assert.match(jobScript, /pg_basebackup\.exe'\) `\s*@\('-h', '127\.0\.0\.1', '-p', '5432', '-U', 'postgres', '-w'/);
  assert.match(jobScript, /listen_addresses=localhost/);
  assert.match(jobScript, /Port = 9430 \+ \$lane/, 'a lane port below the expanded dynamic range');
  for (const step of ['basebackup', 'grant', 'start', 'stop']) {
    assert.match(jobScript, new RegExp(`Invoke-BoundedStep "lane-\\$lane-${step}"[^\\n]*(?:\\n[^\\n]*?)?\\) \\d+\\r?\\n`), step);
  }
  assert.ok(jobScript.indexOf('lane-$lane-basebackup') < jobScript.indexOf('$laneScript = '), 'servers start before any lane provisions');
  // A runner's service is disabled and stopped until a provision enables and starts it. Before the base backups
  // the job runs only the bootstrap's own preflight for that, and never a copy of it.
  assert.match(jobScript, /Invoke-BoundedStep 'service-ready' 'pwsh' [\s\S]*?bootstrap-windows-postgres\.ps1[\s\S]*?'-Mode', 'Ready'/);
  assert.ok(jobScript.indexOf("Invoke-BoundedStep 'service-ready'") < jobScript.indexOf('lane-$lane-basebackup'));
  assert.doesNotMatch(jobScript, /sc\.exe|pg_isready|Start-Service|Set-Service|Get-Service/i, 'the bootstrap alone starts and waits for the service');
  const bootstrap = fs.readFileSync(path.join(repoRoot, 'scripts', 'ci', 'bootstrap-windows-postgres.ps1'), 'utf8');
  assert.match(bootstrap, /ValidateSet\('Contract', 'Ready', 'Provision', 'Teardown'\)/);
  assert.match(bootstrap, /'Ready' \{ Wait-ServiceReady \$contract \}/);
  assert.match(bootstrap, /function Assert-ProvisionPreflight\(\[object\]\$Contract\) \{\r?\n\s+Wait-ServiceReady \$Contract/, 'Provision waits through the same function');
  assert.doesNotMatch(jobScript, /\|\s*Out-Null[^\n]*pg_ctl|pg_ctl[^\n]*\|/, 'pg_ctl never runs through a pipe');
  assert.match(lane, /ExpectedDataDirectory = \$ExpectedDataDirectory/);
  for (const source of [job, jobScript, lane]) assert.doesNotMatch(source, /retr(?:y|ies)\b/i);
  assert.match(jobScript, /Write-Host "::group::Lane/, 'every lane log is printed into the step log');
  assert.match(jobScript, /if \(\$processes\.Count -ne \$Lanes\.Count -or \$failed\.Count -gt 0\) \{ exit 1 \}/);
  // A lane's time is its own process's, not when the job's in-order wait reached it.
  assert.match(jobScript, /\$ended = if \(\$entry\.Process\.HasExited\) \{ \$entry\.Process\.ExitTime \}/);
  assert.match(jobScript, /after \$\(\[math\]::Round\(\(\$ended - \$entry\.Started\)\.TotalSeconds\)\) s/);
  // Item 10: wall-clock bounds, so the two lanes line up.
  assert.match(jobScript, /\$entry\.Started\.ToUniversalTime\(\)\.ToString\('o'\)\) to \$\(\$ended\.ToUniversalTime\(\)\.ToString\('o'\)\)/);
});

// Item 2 (FTC-COVERS-028): a server process killed under a lane shows in its app log only as "recovery mode".
test('every functional lane prints its own Postgres server log, before any server stop can throw', () => {
  const { jobScript } = functionalJobSource();
  const finallyBlock = jobScript.slice(jobScript.indexOf('} finally {'));
  const printed = finallyBlock.indexOf('& $serverLog');
  assert.ok(printed >= 0 && printed < finallyBlock.indexOf('lane-$lane-stop'), 'printed before the lane servers stop');
  assert.match(finallyBlock, /for \(\$lane = 1; \$lane -le \$Lanes\.Count; \$lane\+\+\) \{\r?\n\s+\$data = \$servers\[\$lane - 1\]\.DataDirectory\r?\n\s+if \(-not \$data\) \{ & \$serverLog -Label /);
  assert.match(finallyBlock, /& \$serverLog -Label "lane \$lane, port [^"]+" -DataDirectory \$data `\r?\n\s+-ServerLogFile \(Join-Path \(Split-Path -Parent \$data\) 'server\.log'\)/);
  assert.match(jobScript, /'-l', "`"\$root\\server\.log`""/, 'the pg_ctl log it reads is the one each lane server writes');
  const serverLog = fs.readFileSync(path.join(repoRoot, 'scripts', 'ci', 'write-postgres-server-log.ps1'), 'utf8');
  assert.match(serverLog, /\[string\]\$DataDirectory = ''/);
  assert.match(serverLog, /Select-String -Pattern '[^']*\|server process\|terminat\|[^']*FATAL\|PANIC'/, 'crash lines, not only errors');
  assert.doesNotMatch(serverLog, /Write-Host[^\n]*FullName/, 'file names only, never paths');
});

test('PR gates run for pull requests and the merged head only and never expose heavy jobs to forked code', () => {
  const { workflow, job } = functionalJobSource();
  const { pipelineTriggerErrors } = require('../../scripts/ci/pipeline-change-class.cjs');
  assert.deepEqual(pipelineTriggerErrors(workflow), []);
  assert.match(
    job,
    /if:\s*\$\{\{[^\r\n]*\(github\.event_name == 'push' \|\| github\.event_name == 'merge_group' \|\| github\.event\.pull_request\.head\.repo\.full_name\s*==\s*github\.repository\)[^\r\n]*\}\}/,
  );
});

test('functional workflow pins fixture and toolchain safety before one-worker execution', () => {
  const { workflow, job: jobStep, lane } = functionalJobSource();
  const job = `${jobStep}\n${lane}`;
  assert.match(job, new RegExp(FIXTURE_RELEASE.replaceAll('.', '\\.')));
  assert.match(job, new RegExp(FIXTURE_MANIFEST_SHA256));
  assert.match(job, /ExpectedMajorVersion(?:\s+|:\s*|\s*=\s*')17\b/);
  assert.match(job, /bootstrap-windows-postgres\.ps1[\s\S]*?(?:Provision|-Mode\s+Provision)/i);
  assert.match(
    job,
    /PLAYWRIGHT_PROVIDER_PORT[\s\S]*?\$portBase[\s\S]*?\+\s*2[\s\S]*?bootstrap-windows-postgres\.ps1/i,
    'fixture loading must bind provider snapshot URLs to the job-owned provider port',
  );
  assert.match(job, /load-fixture-profile\.py/);
  assert.match(job, /bootstrap-windows-postgres\.ps1[\s\S]*?(?:Teardown|-Mode\s+Teardown)/i);
  assert.match(job, /validate-functional-shards\.cjs/);
  assert.match(job, /browser-actions\/setup-chrome@v2/);
  assert.match(job, /chrome-version:\s*["']151\.0\.7922\.138["']/);
  assert.match(job, /steps\.setup_functional_chrome\.outputs\.chrome-path/);
  assert.match(job, /PLAYWRIGHT_CHROME_EXECUTABLE/);
  assert.match(lane, /write-foundation-version-manifest\.cjs --profile=windows "--output=\$\(Join-Path \$JobRunnerTemp "foundation-version-manifest-functional-\$Shard\.json"\)"/);
  assert.match(jobStep, /path: \$\{\{ runner\.temp \}\}\\foundation-version-manifest-functional-\*\.json/);
  assert.doesNotMatch(workflow, /pull_request_target/);
});

test('functional workflow expands the Windows IPv4 dynamic port range before execution', () => {
  const { job } = functionalJobSource();
  const portRangeStep = job.match(
    /- name:\s*Expand Windows IPv4 dynamic port range[\s\S]*?(?=\n\s+- name:)/i,
  )?.[0] || '';
  assert.ok(portRangeStep, 'functional shards require a wider disposable-runner port range');
  assert.match(
    portRangeStep,
    /netsh\s+interface\s+ipv4\s+set\s+dynamicport\s+tcp\s+start=10000\s+num=55535/i,
  );
  assert.ok(job.indexOf(portRangeStep) < job.indexOf('- name: Run functional lanes'));
});

test('every functional lane prepares its own immutable and writable fixture before PostgreSQL projection', () => {
  const { lane } = functionalJobSource();
  const provision = lane.indexOf('-Mode Provision');
  const prepare = lane.slice(0, provision);
  assert.ok(provision > 0, 'the lane provisions PostgreSQL after preparing its fixture');
  assert.match(prepare, /Join-Path \$JobRunnerTemp "functional-lane-\$Shard"/);
  assert.match(prepare, /\$immutableRoot = Join-Path \$laneTemp 'source-fixture'/);
  assert.match(prepare, /\$workRoot = Join-Path \$laneTemp "album-haven-e2e-functional-fixtures-\$Shard"/);
  assert.match(prepare, /\$sharedRoot = Join-Path \$workRoot 'shared'/);
  assert.match(prepare, /Copy-Item -LiteralPath \$SourceFixtureRoot -Destination \$immutableRoot -Recurse/);
  assert.match(prepare, /Copy-Item -LiteralPath \$SourceFixtureRoot -Destination \$sharedRoot -Recurse/);
  assert.match(prepare, /manifest\.json/);
  assert.match(prepare, /Join-Path \$Root 'database'/);
  assert.match(prepare, /Join-Path \$Root 'media'/);
  for (const root of ['Downloaded', 'Immutable', 'Writable']) assert.match(prepare, new RegExp(`Assert-Fixture \\$\\w+ '${root}'`));
  assert.match(prepare, /\$env:ALBUM_HAVEN_FUNCTIONAL_FIXTURE_WORK_ROOT = \$workRoot/);
  assert.match(prepare, /\$env:ALBUM_HAVEN_FUNCTIONAL_SOURCE_FIXTURE_ROOT = \$immutableRoot/);
  assert.match(prepare, /\$env:ALBUM_HAVEN_FIXTURE_ROOT = \$sharedRoot/);
  assert.match(prepare, /\$env:ALBUM_HAVEN_MEDIA_ROOT = Join-Path \$sharedRoot 'media'/);
});

test('functional workflow fetches the exact read-only fixture through a trusted base-revision downloader', () => {
  const { job } = functionalJobSource();
  const jobHeader = job.split(/\r?\n    steps:/, 1)[0];
  assert.equal((job.match(/secrets\.ALBUM_HAVEN_FIXTURES_TOKEN/g) || []).length, 1);
  assert.doesNotMatch(jobHeader, /ALBUM_HAVEN_FIXTURES_TOKEN/);
  const trustedCheckout = job.match(
    /- name:\s*Checkout trusted fixture downloader[\s\S]*?(?=\n\s+- name:)/i,
  )?.[0] || '';
  assert.match(trustedCheckout, /TRUSTED_BASE_SHA:\s*\$\{\{\s*github\.event\.pull_request\.base\.sha \|\| github\.event\.merge_group\.base_sha \|\| github\.event\.before\s*\}\}/);
  assert.match(trustedCheckout, /TRUSTED_ROOT:\s*\$\{\{\s*github\.workspace\s*\}\}\\\.trusted-ci\s/);
  assert.match(trustedCheckout, /git --no-replace-objects archive --format=zip "--output=\$archive" \$env:TRUSTED_BASE_SHA -- scripts\/ci\s/);
  assert.doesNotMatch(trustedCheckout, /secrets\./);

  const fetchStep = job.match(/- name:\s*Fetch functional fixture[\s\S]*?(?=\n\s+- name:)/i)?.[0] || '';
  assert.match(fetchStep, /ALBUM_HAVEN_FIXTURES_TOKEN:\s*\$\{\{\s*secrets\.ALBUM_HAVEN_FIXTURES_TOKEN\s*\}\}/);
  assert.match(fetchStep, /\.trusted-ci[\\/]scripts[\\/]ci[\\/]fetch-test-fixtures\.ps1/);
  assert.match(fetchStep, new RegExp(`-Release\\s+['"]?${FIXTURE_RELEASE.replaceAll('.', '\\.')}['"]?`));
  assert.match(fetchStep, /-Profile\s+['"]?functional-core['"]?/);
  assert.match(fetchStep, new RegExp(`-ManifestSha256\\s+['"]?${FIXTURE_MANIFEST_SHA256}['"]?`));
  assert.doesNotMatch(fetchStep, /(?:Invoke-RestMethod|gh\s+api)[^\r\n]*(?:-Method|--method)\s+(?:POST|PUT|PATCH|DELETE)/i);
  assert.ok(job.indexOf('Fetch functional fixture') < job.indexOf('Install Node dependencies'));
  assert.ok(job.indexOf('Fetch functional fixture') < job.indexOf('Run functional lanes'));
  assert.doesNotMatch(job.slice(job.indexOf(fetchStep) + fetchStep.length), /ALBUM_HAVEN_FIXTURES_TOKEN/);
});

test('functional lane teardown consumes the exact provision receipt for its shard', () => {
  const { job, lane } = functionalJobSource();
  assert.doesNotMatch(job, /bootstrap-windows-postgres/, 'only the lanes provision and tear down');
  assert.match(lane, /\$statePath = Join-Path \$laneTemp 'postgres\.state\.json'/);
  assert.match(lane, /StatePath = \$statePath/);
  assert.equal((lane.match(/bootstrap-windows-postgres\.ps1 -Mode (?:Provision|Teardown) @bootstrapCommon/g) || []).length, 2);
  assert.match(lane, /finally \{\s*if \(Test-Path -LiteralPath \$statePath -PathType Leaf\) \{\s*& scripts\/ci\/bootstrap-windows-postgres\.ps1 -Mode Teardown @bootstrapCommon/);
});

test('all functional configs route functional-core through the preloaded preserved baseline', () => {
  const runnerSource = fs.readFileSync(runnerPath, 'utf8');
  const isolatedSource = fs.readFileSync(isolatedAppPath, 'utf8');
  const runner = require(runnerPath)._private;
  const previousProfile = process.env.ALBUM_HAVEN_FIXTURE_PROFILE;
  process.env.ALBUM_HAVEN_FIXTURE_PROFILE = 'functional-core';
  try {
    for (const config of EXPECTED_FUNCTIONAL_CONFIGS) {
      assert.equal(
        runner.resolveManagedFixtureProfile([`--config=${config}`]),
        'functional-core',
        `${config} must select functional-core`,
      );
    }
  } finally {
    if (previousProfile === undefined) {
      delete process.env.ALBUM_HAVEN_FIXTURE_PROFILE;
    } else {
      process.env.ALBUM_HAVEN_FIXTURE_PROFILE = previousProfile;
    }
  }
  assert.match(runnerSource, /preservesPreloadedDatabase:\s*Boolean\(resolveManagedFixtureProfile\(passthroughArgv\)\)/);
  assert.match(isolatedSource, /PRELOADED_FIXTURE_PROFILES\s*=\s*frozenset\([\s\S]{0,180}?["']functional-core["']/);
  assert.match(isolatedSource, /if\s+is_preloaded_fixture:[\s\S]{0,180}?configure_preloaded_fixture\(\)/);
  assert.match(isolatedSource, /if\s+not\s+is_preloaded_fixture\s+and\s+not\s+reuse_state:/);
});

test('allowed-autoplay functional config selects installed Chrome rather than bundled Chromium', () => {
  const source = fs.readFileSync(autoplayConfigPath, 'utf8');
  assert.match(source, /browserName:\s*['"]chromium['"]/);
  assert.match(
    source,
    /channel:\s*baseProject\.use\.launchOptions\?\.executablePath\s*\?\s*undefined\s*:\s*['"]chrome['"]/,
  );
  assert.match(source, /\.\.\.baseProject\.use\.launchOptions/);
});

test('functional workflow retains every lane blob always and its debug evidence only for failed runners', () => {
  const { job } = functionalJobSource();
  const contract = readJson(shardContractPath);
  const uploads = [...job.matchAll(/- name:\s*Upload functional (blob|debug) \(lane (\d)\)[\s\S]*?(?=\n\s+- name:|$)/gi)];
  assert.equal(uploads.length, 2 * contract.assignment.lanesPerJob);
  for (const [source, kind, laneNumber] of uploads) {
    const lane = `matrix\\.job\\.lanes\\[${Number(laneNumber) - 1}\\]`;
    assert.match(source, /uses:\s*actions\/upload-artifact@v4/);
    assert.match(source, /if-no-files-found:\s*error/);
    assert.match(source, new RegExp(`name: functional-${kind.toLowerCase()}-\\$\\{\\{ ${lane} \\}\\}-\\$\\{\\{ github\\.run_attempt \\}\\}`));
    assert.match(source, new RegExp(`path: \\$\\{\\{ runner\\.temp \\}\\}\\\\functional-lane-\\$\\{\\{ ${lane} \\}\\}\\\\`));
    if (kind.toLowerCase() === 'blob') {
      assert.match(source, new RegExp(`if:\\s*\\$\\{\\{\\s*!cancelled\\(\\)${laneNumber === '1' ? '' : ` && ${lane}`}\\s*\\}\\}`));
      assert.match(source, /retention-days:\s*14\b/);
    } else {
      assert.match(source, new RegExp(`if:\\s*\\$\\{\\{\\s*failure\\(\\)\\s*&&\\s*!cancelled\\(\\)${laneNumber === '1' ? '' : ` && ${lane}`}\\s*\\}\\}`));
      assert.match(source, /retention-days:\s*7\b/);
    }
  }
});

// A shard that owns neither FTC-UTIL-PROBLEMS-007 nor any case of one product area.
const caseAreas = (ownedCase) => [ownedCase.area, ...(ownedCase.relatedAreas || [])];
const wrongShardContract = readJson(shardContractPath);
const allAreas = [...new Set(ownedCases(wrongShardContract).flatMap(caseAreas))].sort();
const { wrongShard, absentArea } = wrongShardContract.shards.map((shard) => {
  const shardCases = shard.invocations.flatMap((invocation) => invocation.cases);
  return {
    wrongShard: shard,
    owns007: shardCases.some((ownedCase) => ownedCase.case.startsWith('FTC-UTIL-PROBLEMS-007 ')),
    absentArea: allAreas.find((area) => !shardCases.some((ownedCase) => caseAreas(ownedCase).includes(area))),
  };
}).find((candidate) => !candidate.owns007 && candidate.absentArea);
const wrongShardCaseId = wrongShard.invocations[0].cases[0].case;
for (const selector of [
  ['--run-case=FTC-UTIL-PROBLEMS-007'],
  [`--run-area=${absentArea}`],
  [`--run-case=${wrongShardCaseId}`, '--run-case=FTC-UTIL-PROBLEMS-007'],
]) {
  validatorTest(`functional CLI rejects a wrong-shard focused selection ${selector}`, () => {
    const vm = require('node:vm');
    const { createRequire } = require('node:module');
    const nativeRequire = createRequire(validatorPath);
    const contract = readJson(shardContractPath);
    const moduleObject = { exports: {} };
    const fixtureRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'wrong-shard-fixture-'));
    const workRoot = path.join(fixtureRoot, 'work');
    const sourceRoot = path.join(fixtureRoot, 'source');
    fs.mkdirSync(path.join(workRoot, 'shared', 'media'), { recursive: true });
    fs.mkdirSync(path.join(sourceRoot, 'media'), { recursive: true });
    const env = {
      RUNNER_TEMP: fixtureRoot,
      ALBUM_HAVEN_FUNCTIONAL_OUTPUT_ROOT: path.join(fixtureRoot, 'output'),
      ALBUM_HAVEN_FUNCTIONAL_BLOB_ROOT: path.join(fixtureRoot, 'blobs'),
      ALBUM_HAVEN_FUNCTIONAL_FIXTURE_WORK_ROOT: workRoot,
      ALBUM_HAVEN_FUNCTIONAL_SOURCE_FIXTURE_ROOT: sourceRoot,
      ALBUM_HAVEN_FIXTURE_ROOT: path.join(workRoot, 'shared'),
      DATABASE_MIGRATOR_URL: 'postgresql://fixture-setup@127.0.0.1/album_haven_e2e',
      PLAYWRIGHT_PYTHON: 'fixture-python-never-launched',
      ALBUM_HAVEN_FUNCTIONAL_PORT_BASE: '17201',
    };
    const discoveryCalls = [];
    const spawnCalls = [];
    const spawnSync = (_executable, args) => {
      if (args.includes('--list')) {
        discoveryCalls.push(args);
        const config = args.find((arg) => arg.startsWith('--config=')).slice(9);
        const cases = ownedCases(contract).filter((ownedCase) => ownedCase.config === config);
        return { status: 0, stdout: [
          ...cases.map((ownedCase) => `ALBUM_HAVEN_FUNCTIONAL_CASE=${JSON.stringify(ownedCase)}`),
          `ALBUM_HAVEN_FUNCTIONAL_LIST_END=${JSON.stringify({ count: cases.length })}`,
        ].join('\n') };
      }
      spawnCalls.push(args);
      throw new Error('Unexpected fixture or test subprocess');
    };
    // Discovery lists through playwright-list.cjs's file-backed spawn; every other subprocess uses child_process.
    const localRequire = (name) => {
      if (name === 'node:child_process') return { spawnSync };
      if (name === './playwright-list.cjs') return { spawnSyncWithFileStdout: spawnSync };
      return nativeRequire(name);
    };
    localRequire.main = moduleObject;
    const output = { write() {} };
    try {
      assert.throws(() => vm.runInNewContext(fs.readFileSync(validatorPath, 'utf8'), {
        require: localRequire, module: moduleObject, __dirname: path.dirname(validatorPath),
        process: {
          argv: [process.execPath, validatorPath, `--run-shard=${wrongShard.name}`, ...selector],
          execPath: process.execPath, env, stdout: output, stderr: output,
        },
      }, { filename: validatorPath }), new RegExp(`focused.*(?:not owned|does not belong|no cases|did not match).*${wrongShard.name}`, 'i'));
      assert.equal(discoveryCalls.length, EXPECTED_FUNCTIONAL_CONFIGS.length);
      assert.deepEqual(spawnCalls, [], 'wrong-shard selection must fail before any fixture or test launch');
    } finally {
      fs.rmSync(fixtureRoot, { recursive: true, force: true });
    }
  });
}

validatorTest('discovery refuses a functional listing that was cut off or lost its end-of-list line', () => {
  const line = (title) => `ALBUM_HAVEN_FUNCTIONAL_CASE=${JSON.stringify({ project: 'functional', test: 'tests/e2e/specs/a.spec.js', case: title })}`;
  const discover = (stdout) => loadValidator().discoverFunctionalCases({
    repoRoot,
    spawnSyncFn: () => ({ status: 0, stdout, stderr: '' }),
  });
  assert.throws(() => discover(`${line('FTC-A one')}\n${line('FTC-B two')}\n`), /incomplete: listed 2 cases, without the end-of-list line/);
  assert.throws(() => discover(`${line('FTC-A one')}\nALBUM_HAVEN_FUNCTIONAL_LIST_END={"count":2}\n`),
    /incomplete: listed 1 cases, but the reporter ended at 2/);
  const complete = discover(`${line('FTC-A one')}\nALBUM_HAVEN_FUNCTIONAL_LIST_END={"count":1}\n`);
  assert.equal(complete.length, EXPECTED_FUNCTIONAL_CONFIGS.length);
});

test('the file-backed spawn returns everything a child wrote before it exited', () => {
  const { spawnSyncWithFileStdout } = require('../../scripts/ci/playwright-list.cjs');
  const lines = 20000;
  const result = spawnSyncWithFileStdout(process.execPath, ['-e',
    `for (let i = 0; i < ${lines}; i += 1) process.stdout.write('line ' + i + '\\n'); process.exit(0);`]);
  assert.equal(result.status, 0);
  const written = result.stdout.trimEnd().split('\n');
  assert.equal(written.length, lines);
  assert.equal(written.at(-1), `line ${lines - 1}`);
});

validatorTest('the row guard names writes outside declared ownership and enforces only fully verified invocations', () => {
  const validator = loadValidator();
  const allowlist = {
    enforced: true,
    tables: { 'app.account_sessions': { ops: ['insert', 'update'] } },
  };
  const verified = (tables) => ({ preparationAudit: { classification: 'verified', owns: { tables } } });
  const owner = verified([{ table: 'library.local_albums', ops: ['update'] }]);
  const reader = verified([]);
  const touched = {
    'library.local_albums': { inserted: 0, updated: 2, deleted: 1 },
    'app.account_sessions': { inserted: 0, updated: 5, deleted: 0 },
    'app.saved_loops': { inserted: 1, updated: 0, deleted: 0 },
  };

  assert.deepEqual(validator.unownedTableWrites(touched, [owner, reader], allowlist), {
    unowned: ['app.saved_loops:insert', 'library.local_albums:delete'],
    enforced: true,
  });
  // A read-only case owns nothing, so anything it wrote outside the allowlist is unowned.
  assert.deepEqual(
    validator.unownedTableWrites({ 'app.account_sessions': { inserted: 1, updated: 0, deleted: 0 } }, [reader], allowlist),
    { unowned: [], enforced: true },
  );
  // An unverified or unaudited case, or an allowlist not yet measured, only reports.
  const unverified = { preparationAudit: { classification: 'unverified', owns: { tables: [] } } };
  assert.equal(validator.unownedTableWrites(touched, [owner, unverified], allowlist).enforced, false);
  assert.equal(validator.unownedTableWrites(touched, [owner, {}], allowlist).enforced, false);
  assert.equal(validator.unownedTableWrites(touched, [owner], { ...allowlist, enforced: false }).enforced, false);
});

validatorTest('the committed write allowlist stays report-only until its side effects are measured', () => {
  const allowlist = readJson(path.join(repoRoot, 'tests', 'ci', 'functional-write-allowlist.json'));
  assert.equal(allowlist.enforced, false);
  for (const [table, entry] of Object.entries(allowlist.tables)) {
    assert.match(table, /^(app|integration|library|ops)\.[a-z_]+$/);
    assert.ok(entry.ops.length && entry.ops.every((op) => ['insert', 'update', 'delete'].includes(op)), table);
    assert.ok(entry.reason, table);
  }
});

validatorTest('an enforced row guard fails the shard naming the cases and keeps running the rest', () => {
  const validator = loadValidator();
  const { result, calls } = runImageVariantShard(validator, {
    writeAllowlist: { enforced: true, tables: {} },
    rowAudit: () => ({ classification: 'verified', owns: { tables: [] } }),
    touchedTables: { 'app.saved_loops': { inserted: 1, updated: 0, deleted: 0 } },
  });
  assert.deepEqual(result, { exitCode: 1, signal: null });
  assert.equal(calls.filter(isTestInvocation).length, 3);
});

validatorTest('a row guard that is not enforced only reports', () => {
  const validator = loadValidator();
  const { result } = runImageVariantShard(validator, {
    writeAllowlist: { enforced: false, tables: {} },
    rowAudit: () => ({ classification: 'verified', owns: { tables: [] } }),
    touchedTables: { 'app.saved_loops': { inserted: 1, updated: 0, deleted: 0 } },
  });
  assert.deepEqual(result, { exitCode: 0, signal: null });
});

validatorTest('media ownership covers declared copies, owns.files globs and the shared cache, case-insensitively', () => {
  const validator = loadValidator();
  const allowlist = { enforced: true, media: [{ glob: '**/.album-haven/cover_variants/**' }], tables: {} };
  const rows = [
    { mutationOwnership: { filesystemCopy: 'media/cases/case-a' },
      preparationAudit: { classification: 'verified', owns: { files: [
        { root: 'media', path: 'Owned Artist/Owned Album/**' },
        { root: 'data', path: 'loops/**' },
      ] } } },
  ];
  const changed = [
    'cases/case-a/copy.mp3',
    'CASES/Case-A/second.mp3',
    'owned artist/owned album/01.mp3',
    'Owned Artistic/Album/01.mp3',
    'Shared/Album/.album-haven/cover_variants/ab/ab.jpg',
    'loops/x.mp3',
  ];
  assert.deepEqual(validator.unownedMediaChanges(changed, rows, allowlist), {
    unowned: ['Owned Artistic/Album/01.mp3', 'loops/x.mp3'],
    enforced: true,
  });
  assert.equal(validator.unownedMediaChanges(changed, [{}], allowlist).enforced, false);
});

validatorTest('an enforced media guard fails the shard naming the cases and later cases still run', () => {
  const validator = loadValidator();
  const verified = () => ({ classification: 'verified', owns: { tables: [], files: [] } });
  const failing = runImageVariantShard(validator, {
    writeAllowlist: { enforced: true, media: [], tables: {} },
    rowAudit: verified,
    mediaChanged: () => ['Shared Artist/Shared Album/01.mp3'],
  });
  assert.deepEqual(failing.result, { exitCode: 1, signal: null });
  assert.equal(failing.calls.filter(isTestInvocation).length, 3);
  const reporting = runImageVariantShard(validator, {
    writeAllowlist: { enforced: false, media: [], tables: {} },
    rowAudit: verified,
    mediaChanged: () => ['Shared Artist/Shared Album/01.mp3'],
  });
  assert.deepEqual(reporting.result, { exitCode: 0, signal: null });
});

validatorTest('every reviewed first-start case names a functional matrix case, says why, and runs alone', () => {
  const validator = loadValidator();
  const matrix = JSON.parse(fs.readFileSync(path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json'), 'utf8'));
  const firstStart = validator.loadFirstStartCases();
  assert.ok(firstStart.size > 0);
  for (const name of firstStart) assert.ok(matrix.some((row) => row.case === name), `${name} is not a matrix case`);
  const contract = JSON.parse(fs.readFileSync(path.join(repoRoot, 'tests', 'ci', 'functional-shards.json'), 'utf8'));
  for (const shard of contract.shards) {
    for (const wave of validator.executionWavesForShard(shard, matrix)) {
      for (const invocation of wave.invocations) {
        if (invocation.cases.some((ownedCase) => firstStart.has(ownedCase.case))) assert.equal(invocation.cases.length, 1);
      }
    }
  }
  const listPath = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'first-start-')), 'list.json');
  fs.writeFileSync(listPath, JSON.stringify({ cases: [{ case: 'FTC-X-001 a case' }] }));
  assert.throws(() => validator.loadFirstStartCases(listPath), /first-start behavior it asserts/);
});

validatorTest('only starts on the started image reuse the worker session, from the temp work root', () => {
  const validator = loadValidator();
  const { calls } = runImageVariantShard(validator);
  const appCalls = calls.filter((call) => call.args[0].endsWith('run-playwright.cjs'));
  const sessionFile = (call) => call.options.env.ALBUM_HAVEN_E2E_WORKER_SESSION_FILE;
  const settles = appCalls.filter((call) => !isTestInvocation(call));
  assert.ok(settles.length && settles.every((call) => /fixture-work[\\/]worker-session[\\/]started\.json$/.test(sessionFile(call))));
  const tests = appCalls.filter(isTestInvocation);
  const imageBefore = (call) => {
    const at = calls.indexOf(call);
    const restore = calls.slice(0, at).reverse().find((candidate) => candidate.args.includes('--mode=restore')
      && candidate.args[0].endsWith('functional-golden-image.py'));
    return restore?.args.find((arg) => arg.startsWith('--variant=')).split('=')[1];
  };
  for (const call of tests) {
    if (imageBefore(call) === 'started') assert.equal(sessionFile(call), sessionFile(settles[0]));
    else assert.equal(sessionFile(call), undefined);
  }
  assert.ok(tests.some((call) => sessionFile(call)) && tests.some((call) => !sessionFile(call)));
});

validatorTest('the worker session is removed when the shard ends, however it ends', () => {
  const validator = loadValidator();
  const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'session-work-'));
  fs.mkdirSync(path.join(workRoot, 'worker-session'));
  fs.writeFileSync(path.join(workRoot, 'worker-session', 'started.json'), '{}');
  assert.throws(
    () => validator.runFunctionalShard({ shards: [] }, 'functional-x', { env: { ALBUM_HAVEN_FUNCTIONAL_FIXTURE_WORK_ROOT: workRoot } }),
    /Unknown functional shard/,
  );
  assert.equal(fs.existsSync(path.join(workRoot, 'worker-session')), false);
  fs.rmSync(workRoot, { recursive: true, force: true });
});

validatorTest('the worker session root is outside every path the functional job uploads', () => {
  const { job } = functionalJobSource();
  const uploads = [...job.slice(job.indexOf('name: Run functional lanes'))
    .matchAll(/uses: actions\/upload-artifact@\S+\s+(?:[^\n]*\n\s+)*?path: ([^\n]+)/g)]
    .map((match) => match[1].trim());
  assert.equal(uploads.length, 6, 'the functional job uploads its time report, its manifests and the blobs and debug output of each lane');
  const shardPath = (value) => value.replace(/\$\{\{ runner\.temp \}\}[\\/]?/, 'TEMP/').replace(/\\/g, '/')
    .replace(/\$\{\{ matrix\.job\.lanes\[\d\] \}\}/g, 'functional-1');
  // A lane's RUNNER_TEMP is TEMP/functional-lane-<shard> (scripts/ci/run-functional-lane.ps1).
  const sessionRoot = 'TEMP/functional-lane-functional-1/album-haven-e2e-functional-fixtures-functional-1/worker-session';
  for (const upload of uploads.map(shardPath)) {
    if (upload.endsWith('/functional-output-functional-1')) continue; // the output root, which the runner checks
    assert.ok(upload.startsWith('TEMP/') && !sessionRoot.startsWith(upload) && !upload.startsWith(sessionRoot), upload);
  }
  // The runner refuses a session root inside (or holding) the output or blob roots.
  const validator = loadValidator();
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'session-upload-'));
  try {
    assert.throws(() => validator.runFunctionalShard({ shards: [{ name: 's', invocations: [] }] }, 's', {
      env: {
        RUNNER_TEMP: temp,
        ALBUM_HAVEN_FUNCTIONAL_OUTPUT_ROOT: path.join(temp, 'work'),
        ALBUM_HAVEN_FUNCTIONAL_BLOB_ROOT: path.join(temp, 'blob'),
        ALBUM_HAVEN_FUNCTIONAL_FIXTURE_WORK_ROOT: path.join(temp, 'work'),
      },
      caseMatrix: [],
    }), /outside every uploaded functional root/);
  } finally {
    fs.rmSync(temp, { recursive: true, force: true });
  }
});

validatorTest('the proving second start runs on the shard the assignment predicts finishes first', () => {
  const { settleProvingShard } = loadValidator();
  assert.equal(settleProvingShard({ shards: [
    { name: 'functional-1', predictedSeconds: 2469 }, { name: 'functional-2', predictedSeconds: 2400 },
    { name: 'functional-3', predictedSeconds: 2450 },
  ] }), 'functional-2');
});

validatorTest('every case on the committed known-polluter list runs in an invocation of its own', () => {
  // The real list, matrix and assignment: the grouping tests that pass an empty list rely on this one.
  const validator = loadValidator();
  const contract = readJson(shardContractPath);
  const matrix = readJson(path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json'));
  const listed = require('../../scripts/ci/functional-write-guard.cjs').knownPolluterCases();
  assert.ok(listed.size > 0, 'the committed list names cases');
  const scheduled = new Set();
  for (const shard of contract.shards) {
    for (const invocation of validator.executionWavesForShard(shard, matrix).flatMap((wave) => wave.invocations)) {
      const names = invocation.cases.map((ownedCase) => ownedCase.case);
      for (const name of names.filter((caseName) => listed.has(caseName))) {
        assert.deepEqual(names, [name], `${shard.name}: a listed case shares an invocation`);
        scheduled.add(name);
      }
    }
  }
  assert.deepEqual([...listed].filter((name) => !scheduled.has(name)), [], 'every listed case is scheduled');
});

validatorTest('write reports carry column detail only when asked, on the images that keep their rows', () => {
  const validator = loadValidator();
  const { writesCalls } = runImageVariantShard(validator);
  const variantOf = (args) => args.find((arg) => arg.startsWith('--variant=')).split('=')[1];
  assert.ok(writesCalls.some((args) => variantOf(args) === 'started'));
  for (const args of writesCalls) {
    assert.equal(args.includes('--detail'), ['ready', 'started'].includes(variantOf(args)), args.join(' '));
  }
  assert.ok(writesCalls.some((args) => !['ready', 'started'].includes(variantOf(args))), 'a missing-image report has no detail');
  const plain = runImageVariantShard(validator, { writeDetail: false }).writesCalls;
  assert.ok(plain.length === writesCalls.length && plain.every((args) => !args.includes('--detail')),
    'without ALBUM_HAVEN_FUNCTIONAL_WRITE_DETAIL no report carries detail');
});

// The rerun traces its one attempt through the shared trace options (playwright-trace-options.cjs).
const tracedRerun = (options) => options?.env?.ALBUM_HAVEN_E2E_TRACE_RERUN === '1';

// A Playwright blob report holding only report.jsonl, stored uncompressed.
function blobReport(tests) {
  const events = [
    { method: 'onProject', params: { project: { suites: [{ title: 'spec.js', entries: [{
      title: 'describe', entries: tests.map(({ id, title }) => ({ testId: id, title })),
    }] }] } } },
    ...tests.flatMap(({ id, statuses }) => statuses.map((status) => ({
      method: 'onTestEnd', params: { test: { testId: id, expectedStatus: 'passed' }, result: { status } },
    }))),
  ];
  const name = Buffer.from('report.jsonl');
  const data = Buffer.from(events.map((event) => JSON.stringify(event)).join('\n'));
  const local = Buffer.alloc(30);
  local.writeUInt32LE(0x04034b50, 0);
  local.writeUInt32LE(data.length, 18);
  local.writeUInt32LE(data.length, 22);
  local.writeUInt16LE(name.length, 26);
  const central = Buffer.alloc(46);
  central.writeUInt32LE(0x02014b50, 0);
  central.writeUInt32LE(data.length, 20);
  central.writeUInt32LE(data.length, 24);
  central.writeUInt16LE(name.length, 28);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(1, 8);
  end.writeUInt16LE(1, 10);
  end.writeUInt32LE(central.length + name.length, 12);
  end.writeUInt32LE(local.length + name.length + data.length, 16);
  return Buffer.concat([local, name, data, central, name, end]);
}

validatorTest('only the cases whose final result failed are named for the rerun', () => {
  const validator = loadValidator();
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-failed-cases-'));
  try {
    const blobFile = path.join(directory, 'wave.zip');
    fs.writeFileSync(blobFile, blobReport([
      { id: 'a', title: 'FTC-A one', statuses: ['failed'] },
      { id: 'b', title: 'FTC-B two @area:tag-edit', statuses: ['timedOut'] },
      { id: 'c', title: 'FTC-C three', statuses: ['passed'] },
      { id: 'd', title: 'FTC-D four', statuses: ['failed', 'passed'] },
      { id: 'e', title: 'FTC-E five', statuses: ['skipped'] },
    ]));
    const cases = ['FTC-A one', 'FTC-B two', 'FTC-C three', 'FTC-D four', 'FTC-E five', 'FTC-F not run']
      .map((title) => ({ case: title, test: 'tests/e2e/specs/spec.js' }));
    const names = (owned) => owned.map((ownedCase) => ownedCase.case);
    const reported = validator.functionalCaseResults(blobFile, cases);
    assert.equal(reported.reportPresent, true);
    assert.deepEqual(names(reported.failed), ['FTC-A one', 'FTC-B two']);
    assert.deepEqual(names(reported.withoutResult), ['FTC-F not run'], 'a case the run never ended has no result');
    // No report (the run stopped before writing it) fails nothing to rerun: every case is without a result.
    fs.writeFileSync(path.join(directory, 'broken.zip'), 'not a zip');
    for (const unreadable of ['missing.zip', 'broken.zip']) {
      assert.deepEqual(validator.functionalCaseResults(path.join(directory, unreadable), cases), {
        reportPresent: false, failed: [], withoutResult: cases,
      }, unreadable);
    }
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
});

validatorTest('a failed case reruns once, traced, from its restored media and image', () => {
  const validator = loadValidator();
  const playwrightRuns = [];
  const { result, calls } = runImageVariantShard(validator, {
    playwright(args, options) {
      const pattern = new RegExp(args[args.indexOf('--grep') + 1]);
      const cases = ['explicit isolated A', 'reads baseline B', 'mutates baseline A'].filter((title) => pattern.test(title));
      playwrightRuns.push({ args, cases, blob: options.env.PLAYWRIGHT_BLOB_OUTPUT_FILE, traced: tracedRerun(options) });
      const firstMutation = cases.includes('mutates baseline A') && !tracedRerun(options);
      if (!firstMutation) return { status: 0, signal: null };
      fs.mkdirSync(path.dirname(options.env.PLAYWRIGHT_BLOB_OUTPUT_FILE), { recursive: true });
      fs.writeFileSync(options.env.PLAYWRIGHT_BLOB_OUTPUT_FILE, blobReport([
        { id: 'a', title: 'mutates baseline A', statuses: ['failed'] },
      ]));
      return { status: 1, signal: null };
    },
  });
  // The rerun is the retry: a pass on it still fails the shard (failOnFlakyTests).
  assert.deepEqual(result, { exitCode: 1, signal: null });
  const sequence = calls.map((call) => {
    if (call.args[0].endsWith('run-playwright.cjs') && !call.args.includes('--grep')) return 'settle-start';
    if (call.args[0].endsWith('run-playwright.cjs')) {
      return `${playwrightRuns.find((run) => run.args === call.args).cases.join(', ')}`
        + `${tracedRerun(call.options) ? ' (retry)' : ''}`;
    }
    if (call.args[0].endsWith('restore-functional-media.cjs')) return `media:${call.args[1]}`;
    return ['image', ...call.args.filter((arg) => /^--(mode|variant)=/.test(arg))].join(':');
  });
  assert.deepEqual(sequence.slice(sequence.indexOf('mutates baseline A')), [
    'mutates baseline A',
    'media:--mode=restore',
    'image:--mode=restore:--variant=started',
    'mutates baseline A (retry)',
    'media:--mode=restore',
    'image:--mode=restore:--variant=started',
    'image:--mode=playback-caches',
    'media:--mode=restore',
    'image:--mode=restore:--variant=ready',
    'media:--mode=verify',
    'image:--mode=verify',
  ]);
  const byCases = (title) => playwrightRuns.filter((run) => run.cases.join() === title);
  const [attempt, retry] = byCases('mutates baseline A');
  assert.ok(attempt.args.includes('--retries=0') && !attempt.traced);
  assert.ok(retry.args.includes('--retries=0') && retry.traced);
  assert.ok(!retry.args.some((arg) => arg.startsWith('--trace')), 'a timed spec keeps its own lean trace');
  assert.notEqual(retry.blob, attempt.blob, 'the retry keeps its own blob beside the failed attempt');
  assert.match(retry.blob, /-retry\.zip$/);
  // Every invocation runs without an in-run retry; a passing one never reruns.
  for (const title of ['reads baseline B', 'explicit isolated A']) {
    assert.equal(byCases(title).length, 1, title);
    assert.ok(byCases(title)[0].args.includes('--retries=0') && !byCases(title)[0].traced, title);
  }
});

// P9-CI-033 fix d: the worker-account reset is a per-test fixture (baseFixtures.js), so a rerun must hand
// it what it needs: one worker and the job's environment. Each run here calls the real fixture helper
// for every case its --grep selects, with that run's --workers and env.
validatorTest('a declaring case captures and restores its worker-account rows on its rerun too', async () => {
  const { openWorkerAccountReset } = await import(require('node:url').pathToFileURL(
    path.join(__dirname, '..', 'e2e', 'helpers', 'workerAccountReset.js'),
  ).href);
  const declaring = 'mutates baseline A';
  const resets = new Map([[declaring, ['app.user_client_layout_preferences']]]);
  const validator = loadValidator();
  const resetCalls = [];
  runImageVariantShard(validator, {
    playwright(args, options) {
      const pattern = new RegExp(args[args.indexOf('--grep') + 1]);
      const workers = Number(args.find((arg) => arg.startsWith('--workers=')).split('=')[1]);
      const attempt = tracedRerun(options) ? 'rerun' : 'attempt';
      const run = (mode, tableArgs, input, env) => {
        resetCalls.push({ attempt, mode, tableArgs, input, python: env.PLAYWRIGHT_PYTHON });
        return mode === 'capture' ? `capture-${attempt}` : { tables: {} };
      };
      for (const title of ['explicit isolated A', 'reads baseline B', declaring].filter((t) => pattern.test(t))) {
        const reset = openWorkerAccountReset({ title, config: { workers } }, { env: options.env, run, resets });
        reset?.restore();
      }
      if (!pattern.test(declaring) || tracedRerun(options)) return { status: 0, signal: null };
      fs.mkdirSync(path.dirname(options.env.PLAYWRIGHT_BLOB_OUTPUT_FILE), { recursive: true });
      fs.writeFileSync(options.env.PLAYWRIGHT_BLOB_OUTPUT_FILE, blobReport([
        { id: 'a', title: declaring, statuses: ['failed'] },
      ]));
      return { status: 1, signal: null };
    },
  });
  // Each call carries the job's environment (its Python, here), as the reset's child needs.
  const python = 'fixture-python';
  assert.deepEqual(resetCalls, ['attempt', 'rerun'].flatMap((attempt) => [
    { attempt, mode: 'capture', tableArgs: ['--table=app.user_client_layout_preferences'], input: undefined, python },
    // The restore puts back what that attempt's own capture read.
    { attempt, mode: 'restore', tableArgs: [], input: `capture-${attempt}`, python },
  ]));
});

validatorTest('a passing case and a failure without a report never rerun', () => {
  const validator = loadValidator();
  const passing = runImageVariantShard(validator);
  assert.equal(passing.calls.filter((call) => tracedRerun(call.options)).length, 0);
  const unreported = runImageVariantShard(validator, {
    playwright: (args) => ({ status: args.join(' ').includes('mutates baseline A') ? 1 : 0, signal: null }),
  });
  assert.deepEqual(unreported.result, { exitCode: 1, signal: null });
  assert.equal(unreported.calls.filter((call) => tracedRerun(call.options)).length, 0);
});

// Item 10 (run 50587190619): a wrapper that ended before Playwright's onBegin left no blob, no output and no
// line naming its exit; the lane failed with `cases: []`.
validatorTest('every invocation names its exit, its blob and its cases, and a case without a result fails by name', () => {
  const validator = loadValidator();
  const errors = [];
  const writeError = process.stderr.write;
  process.stderr.write = (chunk) => { errors.push(String(chunk)); return true; };
  let run;
  try {
    run = runImageVariantShard(validator, {
      playwright(args) {
        // A native crash (STATUS_ACCESS_VIOLATION) before any report was written.
        return { status: args.join(' ').includes('mutates baseline A') ? 0xC0000005 : 0, signal: null };
      },
    });
  } finally {
    process.stderr.write = writeError;
  }
  assert.deepEqual(run.result, { exitCode: 1, signal: null });
  assert.equal(run.calls.filter((call) => tracedRerun(call.options)).length, 0, 'a case without a result is not rerun');
  const results = reportLines(run.output, 'functional-shard-invocation-result');
  const invocations = reportLines(run.output, 'functional-shard-timing').filter((line) => line.phase === 'invocation');
  assert.deepEqual(results.map((line) => line.invocation), invocations.map((line) => line.invocation), 'one per invocation');
  const crashed = results.find((line) => line.status !== 0);
  assert.deepEqual(crashed, {
    shard: crashed.shard,
    invocation: crashed.invocation,
    status: 0xC0000005,
    statusHex: '0xC0000005',
    signal: null,
    errorCode: null,
    blobPresent: false,
    cases: 1,
    casesWithResult: 0,
    casesWithoutResult: 1,
  });
  const reason = 'no-result: no blob report, invocation exited 3221225477 (0xC0000005)';
  assert.deepEqual(reportLines(run.output, 'functional-shard-rerun'), [{
    shard: crashed.shard, invocation: crashed.invocation, cases: [], noResult: [{ case: 'mutates baseline A', reason }],
  }]);
  assert.deepEqual(errors.filter((line) => line.includes('no-result')), [`functional-shards: mutates baseline A: ${reason}\n`]);
});

validatorTest('a case its run never ended is named without a result even when the blob has the others', () => {
  const validator = loadValidator();
  const errors = [];
  const writeError = process.stderr.write;
  process.stderr.write = (chunk) => { errors.push(String(chunk)); return true; };
  let run;
  try {
    run = runImageVariantShard(validator, {
      playwright(args, options) {
        if (!args.join(' ').includes('mutates baseline A')) return { status: 0, signal: null };
        fs.mkdirSync(path.dirname(options.env.PLAYWRIGHT_BLOB_OUTPUT_FILE), { recursive: true });
        fs.writeFileSync(options.env.PLAYWRIGHT_BLOB_OUTPUT_FILE, blobReport([]));
        return { status: 1, signal: null };
      },
    });
  } finally {
    process.stderr.write = writeError;
  }
  const crashed = reportLines(run.output, 'functional-shard-invocation-result').find((line) => line.status === 1);
  assert.equal(crashed.blobPresent, true);
  assert.equal(crashed.casesWithoutResult, 1);
  assert.deepEqual(reportLines(run.output, 'functional-shard-rerun')[0].noResult, [
    { case: 'mutates baseline A', reason: 'no-result: no test end, invocation exited 1 (0x1)' },
  ]);
});

validatorTest('lane timing lines carry wall-clock start and end so two lanes line up', () => {
  const validator = loadValidator();
  const before = Date.now();
  const { output } = runImageVariantShard(validator);
  const after = Date.now();
  const lines = reportLines(output, 'functional-shard-timing');
  assert.ok(lines.length > 0);
  for (const line of lines) {
    const started = Date.parse(line.startedAt);
    const ended = Date.parse(line.endedAt);
    assert.equal(new Date(ended).toISOString(), line.endedAt, `${line.phase} ends in ISO form`);
    assert.ok(before - 1 <= started && started <= ended && ended <= after, `${line.phase} within the run`);
    assert.ok(Math.abs(ended - started - line.ms) <= 1, `${line.phase} bounds match its ms`);
  }
});

// Fails each named case's first attempt (its blob names it failed) and passes its rerun; the media
// restore right after a failed attempt finds `changed`.
function failingFirstAttempts(titles, changed = []) {
  let afterFailure = false;
  return {
    mediaChanged: () => {
      const found = afterFailure ? changed : [];
      afterFailure = false;
      return found;
    },
    playwright(args, options) {
      const blob = options.env.PLAYWRIGHT_BLOB_OUTPUT_FILE;
      const pattern = new RegExp(args[args.indexOf('--grep') + 1]);
      const failing = titles.filter((title) => pattern.test(title));
      if (!failing.length || blob.endsWith('-retry.zip')) return { status: 0, signal: null };
      fs.mkdirSync(path.dirname(blob), { recursive: true });
      fs.writeFileSync(blob, blobReport(failing.map((title, index) => ({ id: String(index), title, statuses: ['failed'] }))));
      afterFailure = true;
      return { status: 1, signal: null };
    },
  };
}

function reportLines(output, tag) {
  return output.split('\n').filter((line) => line.startsWith(`[${tag}]`))
    .map((line) => JSON.parse(line.slice(line.indexOf('{'))));
}

validatorTest('a failed shared reader and a failed isolated case rerun from the image each started from, guarded', () => {
  const validator = loadValidator();
  const { result, calls, output } = runImageVariantShard(
    validator, failingFirstAttempts(['reads baseline B', 'explicit isolated A']),
  );
  assert.deepEqual(result, { exitCode: 1, signal: null });
  const blobOf = (call) => path.basename(call.options?.env?.PLAYWRIGHT_BLOB_OUTPUT_FILE || '');
  const reruns = calls.filter((call) => blobOf(call).endsWith('-retry.zip'));
  assert.equal(reruns.length, 2);
  // Each rerun restores the image its first attempt started from: missing for the isolated rebuild,
  // started for the shared reader.
  const restoredBefore = (rerun) => calls.slice(0, calls.indexOf(rerun)).reverse()
    .find((call) => call.args[0].endsWith('functional-golden-image.py') && call.args.includes('--mode=restore'))
    .args.find((arg) => arg.startsWith('--variant='));
  assert.deepEqual(reruns.map(restoredBefore), ['--variant=missing', '--variant=started']);
  for (const rerun of reruns) assert.ok(rerun.args.includes('--retries=0') && tracedRerun(rerun.options));
  // The write guard and the ownership report run on each rerun too.
  const rerunNames = reruns.map((rerun) => blobOf(rerun).replace(/\.zip$/, ''));
  const guarded = reportLines(output, 'functional-shard-write-guard').map((line) => line.invocation);
  const owned = reportLines(output, 'functional-shard-ownership').map((line) => line.invocation);
  for (const name of rerunNames) {
    assert.ok(guarded.includes(name), `write guard on ${name}`);
    assert.ok(owned.includes(name), `ownership on ${name}`);
  }
});

validatorTest('the media restore before a rerun charges the failed attempt its media writes', () => {
  const validator = loadValidator();
  const strayPath = 'media/Another Artist/track.mp3';
  const { output } = runImageVariantShard(validator, failingFirstAttempts(['mutates baseline A'], [strayPath]));
  assert.deepEqual(reportLines(output, 'functional-shard-rerun').map((line) => line.cases), [['mutates baseline A']]);
  const charged = reportLines(output, 'functional-shard-media-ownership')
    .filter((line) => (line.unowned || []).includes(strayPath));
  assert.equal(charged.length, 1);
  // Reported for the failed attempt's case, before its rerun runs.
  assert.equal(charged[0].cases, 1);
  const chargedAt = output.indexOf(strayPath);
  const rerunGuardAt = output.search(/"invocation":"[^"]*-retry"/u);
  assert.ok(chargedAt >= 0 && rerunGuardAt > chargedAt);
});

test('every trusted fixture downloader reads the base from its checkout and fetches only a lagging base, authenticated', () => {
  const workflow = fs.readFileSync(path.join(__dirname, '..', '..', '.github', 'workflows', 'pr-gates.yml'), 'utf8').replace(/\r\n/g, '\n');
  const steps = workflow.match(/- name: Checkout trusted fixture downloader\n[\s\S]*?(?=\n\s+- name:)/g) || [];
  assert.equal(steps.length, 3);
  // A step's body ends before the comment lines that introduce the next step.
  const bodies = steps.map((step) => step.slice(step.indexOf('        run: |')).replace(/(?:\n(?:\s*|      #.*))+$/, ''));
  assert.equal(new Set(bodies).size, 1, 'the three trusted downloaders must stay identical');
  const [body] = bodies;
  // Run 51074597324: an anonymous fetch from github.com answered 403. The first parent needs no network.
  assert.doesNotMatch(body, /git init|sparse-checkout|--filter=blob:none/);
  assert.match(body, /\$parent = git --no-replace-objects rev-parse HEAD\^1\n/);
  assert.match(body, /git --no-replace-objects archive /);
  const lagging = body.slice(body.indexOf('if ($parent -ne $env:TRUSTED_BASE_SHA) {'), body.indexOf('$archive = '));
  assert.match(lagging, /GIT_CONFIG_KEY_0 = 'http\.https:\/\/github\.com\/\.extraheader'/);
  assert.match(lagging, /git fetch --quiet --no-tags --depth=1 origin \$env:TRUSTED_BASE_SHA\n/);
  assert.match(lagging, /Remove-Item Env:GIT_CONFIG_COUNT, Env:GIT_CONFIG_KEY_0, Env:GIT_CONFIG_VALUE_0\n/);
  assert.equal((body.match(/git fetch /g) || []).length, 1, 'the only fetch is the lagging-base path');
  for (const step of steps) {
    assert.match(step, /GITHUB_TOKEN: \$\{\{ github\.token \}\}\n/);
    assert.doesNotMatch(step, /secrets\./);
  }
  for (const job of ['e2e_performance_library_image', 'e2e_performance_ci', 'e2e_functional']) {
    const start = workflow.indexOf(`\n  ${job}:\n`);
    const checkout = workflow.slice(start).match(/uses: actions\/checkout@v5\n\s+with:\n[\s\S]*?(?=\n\s+- name:)/)[0];
    assert.match(checkout, /^\s+fetch-depth: 2$/m, `${job} must check out the trusted base as the first parent`);
    // Straight after the checkout, before any script of the tested commit could change what .git answers.
    const names = workflow.slice(start + 1).split(/\n  [a-z_0-9]+:\n/)[0].match(/^      - name: .*$/gm).map((line) => line.slice(14));
    assert.deepEqual(names.slice(0, 2), ['Checkout pull request', 'Checkout trusted fixture downloader'], job);
  }
});
