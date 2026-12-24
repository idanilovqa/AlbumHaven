const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const resolverPath = path.resolve(__dirname, '..', '..', 'scripts', 'ci', 'resolve-ci-shard.cjs');

test('functional shard resolver gives each planned lane its own port block and artifacts', () => {
  const { resolveFunctionalShard, functionalPortBases } = require(resolverPath);
  // Every lane a plan can name resolves to its own port block.
  const lanes = Array.from({ length: 90 }, (_, index) => resolveFunctionalShard(`functional-${index + 1}`));
  assert.equal(new Set(lanes.map((lane) => lane.portBase)).size, 90);
  assert.deepEqual(lanes.map((lane) => lane.portBase), functionalPortBases(90));
  assert.throws(() => resolveFunctionalShard('functional-91'), /outside the 90 lanes/);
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

test('main\'s older gate script still lists a focused run\'s seed profiles from PERFORMANCE_SHARDS', () => {
  // main's scripts/run-regression-gate.ps1 line 102, exactly as heavy-gates runs it from .trusted-ci.
  const mainExpression = 'const s=require(process.argv[1]).PERFORMANCE_SHARDS;const o={};for(const c of Object.values(s))'
    + 'for(const t of c.targets)o[t]=c.fixtureDownloadProfile||c.fixtureProfile;process.stdout.write(JSON.stringify(o))';
  const result = require('node:child_process').spawnSync(process.execPath, ['-e', mainExpression, resolverPath], { encoding: 'utf8' });
  assert.equal(result.status, 0, result.stderr);
  const { PERFORMANCE_PROFILES } = require(resolverPath);
  const expected = Object.fromEntries(Object.values(PERFORMANCE_PROFILES)
    .flatMap((profile) => profile.targets.map((target) => [target, profile.fixtureDownloadProfile || profile.fixtureProfile])));
  // Every target, its seed profile, and the run order main sorts focused targets by.
  assert.deepEqual(JSON.parse(result.stdout), expected);
  assert.deepEqual(Object.keys(JSON.parse(result.stdout)), Object.keys(expected));
});

test('a performance job takes its profile and targets from the run\'s plan', () => {
  const { resolvePerformanceShard } = require(resolverPath);
  const plan = {
    'playback-media': { profile: 'playback-media', targets: ['playback-start', 'gapless-playback'] },
    'synthetic-production-library-2': { profile: 'synthetic-production-library', targets: ['cover-lookup', 'artist-tree-scroll-navigation#back-and-scroll'] },
    'gallery-artwork-diversity': { profile: 'gallery-artwork-diversity', targets: ['gallery-artwork-diversity'] },
    'scan-library': { profile: 'scan-library', targets: ['playback-start'] },
  };
  assert.deepEqual(resolvePerformanceShard('playback-media', plan), {
    shard: 'playback-media',
    profile: 'playback-media',
    fixtureProfile: 'playback-media',
    fixtureDownloadProfile: 'synthetic-large-library',
    fixtureMode: 'generated-isolated',
    harness: 'managed-app',
    basePort: 4213,
    targets: ['playback-start', 'gapless-playback'],
  });
  // A planned piece of a split target belongs to its target's profile.
  const production = resolvePerformanceShard('synthetic-production-library-2', plan);
  assert.equal(production.libraryImage, true);
  assert.deepEqual(production.targets, ['cover-lookup', 'artist-tree-scroll-navigation#back-and-scroll']);
  assert.deepEqual(resolvePerformanceShard('gallery-artwork-diversity', plan), {
    shard: 'gallery-artwork-diversity',
    profile: 'gallery-artwork-diversity',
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
  assert.throws(() => resolvePerformanceShard('unknown', plan), /plan has no performance job unknown/);
  assert.throws(() => resolvePerformanceShard('playback-media', null), /plan has no performance job/);
  assert.throws(() => resolvePerformanceShard('scan-library', plan), /does not own/);
});

test('CLI writes scalar and nineteen-slot target outputs for GitHub Actions from the plan', () => {
  const { runCli } = require(resolverPath);
  const writes = [];
  const saved = { output: process.env.GITHUB_OUTPUT, plan: process.env.PERFORMANCE_PLAN_JSON };
  delete process.env.GITHUB_OUTPUT;
  process.env.PERFORMANCE_PLAN_JSON = JSON.stringify({
    'utility-problematic-files': { profile: 'utility-problematic-files', targets: ['utility-problematic-files', 'problematic-files-focused'] },
  });
  let result;
  try {
    result = runCli(['performance', 'utility-problematic-files'], (text) => writes.push(text));
  } finally {
    for (const [key, value] of [['GITHUB_OUTPUT', saved.output], ['PERFORMANCE_PLAN_JSON', saved.plan]]) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
  }
  assert.equal(result.targets.length, 2);
  const output = writes.join('');
  assert.match(output, /profile=utility-problematic-files/);
  assert.match(output, /fixture_profile=utility-problematic-files/);
  assert.match(output, /target1=utility-problematic-files/);
  assert.match(output, /target2=problematic-files-focused/);
  assert.match(output, /target3=none/);
  assert.match(output, /target19=none/);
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
  // A profile's declared fixture states add their cost to the part that holds their targets (pack-performance-shards).
  assert.equal(jobSeconds(['a', 'b'], { ...profile, statesSeconds: (part) => (part.includes('a') ? 60 : 0) }, 100, ['b']),
    100 + 400 + 350 + 60);
  const unsplit = splitProfile(['a', 'b', 'c', 'd'], profile, 100, ['b'], 5000);
  assert.deepEqual(unsplit.parts, [['a', 'b', 'c', 'd']], 'a profile that fits stays in one job');
  const split = splitProfile(['a', 'b', 'c', 'd'], profile, 100, ['b'], 900);
  assert.equal(split.parts.length, 2);
  assert.equal(split.parts[0][0], 'a', 'the first part keeps the first target of the profile');
  assert.ok(split.longest <= 900);
});

test('performance splitting reaches four or more parts and keeps each part in profile order', () => {
  const { splitProfile } = require('../../scripts/ci/pack-performance-shards.cjs');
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
