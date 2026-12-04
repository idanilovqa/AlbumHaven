const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const resolverPath = path.resolve(__dirname, '..', '..', 'scripts', 'ci', 'resolve-ci-shard.cjs');

test('functional shard resolver preserves the existing port and artifact mapping', () => {
  const { resolveFunctionalShard } = require(resolverPath);
  assert.deepEqual(resolveFunctionalShard('gallery-search-visual-1'), {
    shard: 'gallery-search-visual-1',
    displayName: 'Gallery, Search & Visual 1',
    portBase: 5200,
    outputDir: 'functional-output-gallery-search-visual-1',
    blobName: 'functional-blob-gallery-search-visual-1',
  });
  assert.equal(resolveFunctionalShard('gallery-search-visual-3').portBase, 5450);
  assert.equal(resolveFunctionalShard('cover-providers-2').portBase, 5350);
  assert.equal(resolveFunctionalShard('playback-utilities-3').portBase, 5600);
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
  assert.equal(resolvePerformanceShard('synthetic-large-library').targets.length, 10);
  assert.deepEqual(resolvePerformanceShard('synthetic-production-library').targets, [
    'artist-family', 'search-all-artists', 'selected-artist', 'edit-tags-post-edit',
    'cover-lookup', 'search-browse', 'artist-tree-scroll-navigation', 'notification-history',
    'edit-tags-split-merge', 'edit-tags-api-consecutive', 'cold-start', 'loose-tracks-open', 'search-during-scan',
  ]);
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
