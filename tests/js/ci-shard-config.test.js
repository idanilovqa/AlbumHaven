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
  // The full-size library runs as two jobs, each preparing the profile and keeping its target order.
  assert.deepEqual(resolvePerformanceShard('synthetic-production-library-1').targets, [
    'selected-artist', 'edit-tags-post-edit', 'search-browse', 'notification-history', 'edit-tags-split-merge',
    'cold-start',
  ]);
  assert.deepEqual(resolvePerformanceShard('synthetic-production-library-2').targets, [
    'cover-lookup', 'search-all-artists', 'artist-family', 'artist-tree-scroll-navigation',
    'edit-tags-api-consecutive', 'loose-tracks-open', 'search-during-scan',
  ]);
  assert.throws(() => resolvePerformanceShard('synthetic-production-library-3'), /Unknown performance shard/);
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

test('performance jobs are the measured plan: a profile splits only to fit the longest functional shard', () => {
  const { PERFORMANCE_PROFILES, PERFORMANCE_SHARDS } = require(resolverPath);
  const { planPerformanceShards } = require('../../scripts/ci/pack-performance-shards.cjs');
  const weights = require('../ci/performance-shard-weights.json');
  const functional = require('../ci/functional-shards.json');
  const limit = Math.max(...functional.shards.map((shard) => shard.predictedSeconds));
  // Regenerate with: node scripts/ci/pack-performance-shards.cjs plan
  const plan = planPerformanceShards(PERFORMANCE_PROFILES, weights, limit);
  assert.deepEqual(
    Object.entries(PERFORMANCE_SHARDS).map(([shard, config]) => [shard, config.targets]),
    plan.map(({ shard, config }) => [shard, config.targets]),
  );
  assert.ok(plan.every(({ seconds }) => seconds <= limit), 'no performance job outlasts the functional critical path');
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

test('a shared-app batch is one unit the performance planner never splits across jobs', () => {
  const { splitProfile } = require('../../scripts/ci/pack-performance-shards.cjs');
  const batch = ['search-all-artists', 'artist-family', 'artist-tree-scroll-navigation'];
  // Splitting the batch after artist-family would give the shortest jobs (120 and 100 s), but its
  // members share one app start, so the batch (one start, counted once in its measured weights)
  // goes whole into one job: [a] and the batch, 100 and 120 s.
  const profile = {
    prepareSeconds: 0,
    restoreSeconds: 0,
    targetSeconds: { a: 100, 'search-all-artists': 10, 'artist-family': 10, 'artist-tree-scroll-navigation': 100, z: 5 },
  };
  const split = splitProfile(['a', ...batch, 'z'], profile, 0, [], 125);
  assert.deepEqual(split.parts.map((part) => part.filter((target) => batch.includes(target)).length).filter(Boolean), [3]);
  assert.deepEqual(split.parts, [['a', 'z'], batch]);
  assert.deepEqual(split.seconds, [105, 120]);
  // A part that would need the batch split is not an option, even when nothing else fits.
  const tight = splitProfile(['a', ...batch], profile, 0, [], 100);
  assert.ok(tight.parts.every((part) => part.filter((target) => batch.includes(target)).length % 3 === 0));
});
