const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const resolverPath = path.resolve(__dirname, '..', '..', 'scripts', 'ci', 'resolve-ci-shard.cjs');

test('functional shard resolver gives each generated shard its own port block and artifacts', () => {
  const { resolveFunctionalShard, FUNCTIONAL_SHARDS } = require(resolverPath);
  const contract = require('../ci/functional-shards.json');
  assert.deepEqual(Object.keys(FUNCTIONAL_SHARDS), contract.shards.map((shard) => shard.name));
  assert.deepEqual(resolveFunctionalShard('functional-1'), {
    shard: 'functional-1',
    displayName: 'Functional 1',
    portBase: 5200,
    outputDir: 'functional-output-functional-1',
    blobName: 'functional-blob-functional-1',
  });
  assert.equal(resolveFunctionalShard('functional-9').portBase, 5600);
  assert.throws(() => resolveFunctionalShard('gallery-search-visual-1'), /Unknown functional shard/);
  assert.throws(() => resolveFunctionalShard('unknown'), /Unknown functional shard/);
});

test('performance shard resolver preserves the existing fixture and target mapping', () => {
  const { resolvePerformanceShard, selectFocusedPerformanceTargets } = require(resolverPath);
  assert.deepEqual(resolvePerformanceShard('playback-media'), {
    shard: 'playback-media',
    fixtureProfile: 'playback-media',
    fixtureDownloadProfile: 'synthetic-large-library',
    fixtureMode: 'generated-isolated',
    harness: 'managed-app',
    basePort: 4213,
    targets: ['playback-start', 'gapless-playback'],
  });
  // The library-size targets run on the full-size library; the rest keep the standard one.
  assert.equal(resolvePerformanceShard('synthetic-large-library').targets.length, 9);
  // The full-size library runs as five jobs, each preparing the profile and keeping its target order.
  assert.deepEqual(resolvePerformanceShard('synthetic-production-library-1').targets, [
    'selected-artist', 'edit-tags-post-edit',
  ]);
  assert.deepEqual(resolvePerformanceShard('synthetic-production-library-2').targets, [
    'cover-lookup', 'cold-start',
  ]);
  assert.deepEqual(resolvePerformanceShard('synthetic-production-library-3').targets, [
    'search-browse', 'notification-history', 'series-tree-navigation', 'loose-tracks-open',
  ]);
  assert.deepEqual(resolvePerformanceShard('synthetic-production-library-4').targets, [
    'search-all-artists', 'artist-family', 'edit-tags-split-merge', 'edit-tags-api-consecutive',
    'search-during-scan',
  ]);
  assert.deepEqual(resolvePerformanceShard('synthetic-production-library-5').targets, [
    'artist-tree-scroll-navigation',
  ]);
  assert.throws(() => resolvePerformanceShard('synthetic-production-library'), /Unknown performance shard/);
  assert.deepEqual(resolvePerformanceShard('gallery-artwork-diversity'), {
    shard: 'gallery-artwork-diversity',
    fixtureProfile: 'synthetic-large-library',
    fixtureDownloadProfile: 'synthetic-large-library',
    fixtureMode: 'preloaded-derived',
    harness: 'managed-app',
    basePort: 4333,
    targets: ['gallery-artwork-diversity'],
    generatorRepository: 'idanilovqa/album-haven-test-data',
    generatorCommit: '38aa02ef034c6235362950946fdf15a4a9a65dc4',
    variantCount: 512,
    sourceMaxEdge: 960,
  });
  assert.throws(() => resolvePerformanceShard('unknown'), /Unknown performance shard/);
  assert.deepEqual(
    selectFocusedPerformanceTargets(resolvePerformanceShard('scan-library'), ['scan-cached'], 'exact').targets,
    ['scan-cached'],
  );
  assert.deepEqual(
    selectFocusedPerformanceTargets(resolvePerformanceShard('scan-library'), ['scan-cached'], 'related').targets,
    ['scan-cold', 'scan-cached', 'scan-add-album', 'scan-metadata', 'scan-page', 'scan-health', 'scan-error'],
  );
  assert.throws(
    () => selectFocusedPerformanceTargets(resolvePerformanceShard('scan-library'), ['playback-start'], 'exact'),
    /does not own a requested focused target/i,
  );
});

test('CLI writes scalar and ten-slot target outputs for GitHub Actions', () => {
  const { runCli } = require(resolverPath);
  const writes = [];
  const githubOutput = process.env.GITHUB_OUTPUT;
  delete process.env.GITHUB_OUTPUT;
  let result;
  try {
    result = runCli(['performance', 'utility-problematic-files'], (text) => writes.push(text));
  } finally {
    if (githubOutput === undefined) delete process.env.GITHUB_OUTPUT;
    else process.env.GITHUB_OUTPUT = githubOutput;
  }
  assert.equal(result.targets.length, 2);
  const output = writes.join('');
  assert.match(output, /fixture_profile=utility-problematic-files/);
  assert.match(output, /target1=utility-problematic-files/);
  assert.match(output, /target2=problematic-files-focused/);
  assert.match(output, /target3=none/);
  assert.match(output, /target11=none/);
  assert.match(output, /target16=none/);
  assert.match(output, /target17=none/);
  assert.match(output, /target19=none/);
});

test('performance jobs are the measured plan: a profile splits only to fit the 15-minute job cap', () => {
  const { PERFORMANCE_PROFILES, PERFORMANCE_SHARDS } = require(resolverPath);
  const { JOB_CAP_SECONDS, planPerformanceShards } = require('../../scripts/ci/pack-performance-shards.cjs');
  const weights = require('../ci/performance-shard-weights.json');
  assert.equal(JOB_CAP_SECONDS, 15 * 60);
  // Regenerate with: node scripts/ci/pack-performance-shards.cjs plan
  const plan = planPerformanceShards(PERFORMANCE_PROFILES, weights, JOB_CAP_SECONDS);
  assert.deepEqual(
    Object.entries(PERFORMANCE_SHARDS).map(([shard, config]) => [shard, config.targets]),
    plan.map(({ shard, config }) => [shard, config.targets]),
  );
  // No job passes the cap, with the median or the slowest preparation measured, except a split
  // profile's target that passes it alone: that one gets a job of its own, which no split shortens.
  for (const { shard, config, seconds, slowestSeconds } of plan) {
    if (config.targets.length === 1 && !Object.hasOwn(PERFORMANCE_PROFILES, shard)) continue;
    assert.ok(seconds <= JOB_CAP_SECONDS && slowestSeconds <= JOB_CAP_SECONDS, shard);
  }
  // Every profile's targets run exactly once, in the profile's reviewed order.
  for (const [profile, config] of Object.entries(PERFORMANCE_PROFILES)) {
    const parts = Object.entries(PERFORMANCE_SHARDS)
      .filter(([shard]) => shard === profile || shard.replace(/-\d+$/, '') === profile)
      .map(([, part]) => part);
    assert.deepEqual(parts.flatMap((part) => part.targets).sort(), [...config.targets].sort(), profile);
    for (const part of parts) {
      assert.deepEqual(part.targets, config.targets.filter((target) => part.targets.includes(target)), profile);
      assert.deepEqual({ ...part, targets: [] }, { ...config, targets: [] }, profile);
    }
  }
});

test('performance weights split each target from the preparation or restore before it', () => {
  const { splitProfile, jobSeconds, selfRestoringTargets } = require('../../scripts/ci/pack-performance-shards.cjs');
  assert.deepEqual(selfRestoringTargets(), ['cold-start']);
  const profile = { prepareSeconds: 400, restoreSeconds: 350, targetSeconds: { a: 50, b: 300, c: 40, d: 30 } };
  // Ordered a, b (mutating), c, d: one job pays one restore after b.
  assert.equal(jobSeconds(['a', 'b', 'c', 'd'], profile, 100, ['b']), 100 + 400 + 420 + 350);
  // A job ending on its mutating target pays no restore.
  assert.equal(jobSeconds(['a', 'b'], profile, 100, ['b']), 100 + 400 + 350);
  // Nor does a target that reloads its own fixture (run-performance-shard.ps1 $selfRestoringTargets).
  assert.equal(jobSeconds(['a', 'b', 'c', 'd'], profile, 100, ['b'], ['c']), 100 + 400 + 420);
  const unsplit = splitProfile(['a', 'b', 'c', 'd'], profile, 100, ['b'], 5000);
  assert.deepEqual(unsplit.parts, [['a', 'b', 'c', 'd']], 'a profile that fits stays in one job');
  const split = splitProfile(['a', 'b', 'c', 'd'], profile, 100, ['b'], 900);
  assert.equal(split.parts.length, 2);
  assert.equal(split.parts[0][0], 'a', 'the first part keeps the first target of the profile');
  assert.ok(split.longest <= 900);
});

test('performance splitting reaches four or more parts and keeps each part in profile order', () => {
  const { splitProfile, planPerformanceShards } = require('../../scripts/ci/pack-performance-shards.cjs');
  const targetSeconds = { a: 150, b: 40, c: 120, d: 60, e: 100, f: 90, g: 130 };
  const targets = Object.keys(targetSeconds);
  const profile = { prepareSeconds: 200, restoreSeconds: 20, targetSeconds };
  // Each part pays 300 s before its targets, so 500 s leaves at most 200 s of targets per part.
  const split = splitProfile(targets, profile, 100, ['c', 'e'], 500);
  assert.equal(split.parts.length, 5);
  assert.ok(split.longest <= 500, `${split.longest}`);
  assert.deepEqual(split.parts.flat().sort(), [...targets].sort());
  for (const part of split.parts) assert.deepEqual(part, targets.filter((target) => part.includes(target)));
  assert.equal(split.parts[0][0], 'a');
  // The cap holds for the slowest preparation measured: 60 s more preparation takes two more jobs.
  const config = { p: { targets } };
  const median = planPerformanceShards(config, { jobSetupSeconds: 100, profiles: { p: profile } }, 560, ['c', 'e']);
  const slowest = planPerformanceShards(config,
    { jobSetupSeconds: 100, profiles: { p: { ...profile, slowestPrepareSeconds: 260 } } }, 560, ['c', 'e']);
  assert.equal(median.length, 3);
  assert.equal(slowest.length, 5);
  assert.ok(slowest.every(({ seconds, slowestSeconds }) => slowestSeconds === seconds + 60 && slowestSeconds <= 560));
});

test('a target that passes the cap alone gets its own job and the rest still fit the cap', () => {
  const { splitProfile } = require('../../scripts/ci/pack-performance-shards.cjs');
  const targetSeconds = { a: 120, b: 250, c: 90, d: 100 };
  const targets = Object.keys(targetSeconds);
  const profile = { prepareSeconds: 200, restoreSeconds: 0, targetSeconds };
  // 300 s before any target leaves 200 s per part: b can never fit, the others must.
  const split = splitProfile(targets, profile, 100, [], 500);
  assert.deepEqual(split.parts, [['a'], ['b'], ['c', 'd']]);
  assert.deepEqual(split.seconds, [420, 550, 490]);
  assert.equal(split.longest, 550);
});

test('performance weights read preparation and restores from the golden image log', () => {
  const fs = require('node:fs');
  const os = require('node:os');
  const path = require('node:path');
  const { measurePerformanceWeights } = require('../../scripts/ci/pack-performance-shards.cjs');
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'performance-weights-'));
  try {
    const at = (seconds) => new Date(Date.UTC(2026, 11, 8, 6, 0, 0) + seconds * 1000).toISOString().replace('Z', '0000Z');
    const job = {
      id: 7,
      name: 'E2E Performance: p-1',
      conclusion: 'success',
      started_at: at(-60).replace(/\.\d+Z$/, 'Z'),
      completed_at: at(1000).replace(/\.\d+Z$/, 'Z'),
      steps: [{ name: 'Run sequential isolated performance shard', started_at: at(0).replace(/\.\d+Z$/, 'Z'), completed_at: at(1000).replace(/\.\d+Z$/, 'Z') }],
    };
    fs.writeFileSync(path.join(directory, 'jobs.jsonl'), `${JSON.stringify(job)}\n`);
    // The job ran x then y, as its target loop logged, whatever the current plan says.
    // Preparation ends at 400 s; x runs to 460; y (after mutating x) is restored by 475 and ends at 535.
    fs.writeFileSync(path.join(directory, 'perf-7.log'), [
      `${at(1)} ##[group]Run foreach ($target in "x,y".Split(',')) {`,
      `${at(390)} [performance-image] {"golden_image": "built"}`,
      `${at(400)} [performance-image] {"golden_image": "verified", "tables": 138}`,
      `${at(460)}   1 passed (20.0s)`,
      `${at(470)} [performance-image] {"golden_image": "restored"}`,
      `${at(475)} [performance-image] {"golden_image": "verified", "tables": 138}`,
      `${at(535)}   1 passed (30.0s)`,
    ].join('\n'));
    const weights = measurePerformanceWeights(directory, { p: { targets: ['y', 'x'] } }, 'test', ['x']);
    assert.deepEqual(weights.profiles.p, {
      prepareSeconds: 400, slowestPrepareSeconds: 400, restoreSeconds: 15, targetSeconds: { x: 60, y: 60 },
    });
    assert.equal(weights.jobSetupSeconds, 60);
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
});

test('performance weights give each shared-app member its own tests and the first one the app start', () => {
  const fs = require('node:fs');
  const os = require('node:os');
  const path = require('node:path');
  const { measurePerformanceWeights } = require('../../scripts/ci/pack-performance-shards.cjs');
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'performance-weights-'));
  try {
    const at = (seconds) => new Date(Date.UTC(2026, 11, 11, 6, 0, 0) + seconds * 1000).toISOString().replace('Z', '0000Z');
    const plain = (seconds) => at(seconds).replace(/\.\d+Z$/, 'Z');
    const job = {
      id: 8,
      name: 'E2E Performance: p-2',
      conclusion: 'success',
      started_at: plain(-60),
      completed_at: plain(1000),
      steps: [{ name: 'Run sequential isolated performance shard', started_at: plain(0), completed_at: plain(1000) }],
    };
    fs.writeFileSync(path.join(directory, 'jobs.jsonl'), `${JSON.stringify(job)}\n`);
    const progress = (seconds) => `${at(seconds)} [performance-progress ${plain(seconds)} +${seconds}.0s]`;
    // search-all-artists and artist-family run as one unit with one summary; z runs alone after it.
    fs.writeFileSync(path.join(directory, 'perf-8.log'), [
      `${at(1)} ##[group]Run foreach ($target in "search-all-artists,artist-family,z".Split(',')) {`,
      `${at(400)} [performance-image] {"golden_image": "verified", "tables": 139}`,
      `${progress(430)}   ok  1 [synthetic-large-library] › a.spec.js:1:1 › FTC-A first (2.0s)`,
      `${progress(440)}   ok  2 [synthetic-large-library] › a.spec.js:9:1 › FTC-A second (2.0s)`,
      `${progress(470)}   ok  3 [synthetic-large-library] › b.spec.js:1:1 › FTC-B only (20.0s)`,
      `${progress(480)}   3 passed (1.2m)`,
      `${progress(530)}   1 passed (30.0s)`,
    ].join('\n'));
    const weights = measurePerformanceWeights(
      directory,
      { p: { targets: ['search-all-artists', 'artist-family', 'z'] } },
      'test',
      [],
      [],
      { 'search-all-artists': { grep: 'FTC-A' }, 'artist-family': { casePattern: 'FTC-B' } },
    );
    assert.deepEqual(weights.profiles.p, {
      prepareSeconds: 400,
      slowestPrepareSeconds: 400,
      restoreSeconds: 0,
      targetSeconds: { 'search-all-artists': 40, 'artist-family': 40, z: 50 },
    });
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
});
