const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const batch = require('../../scripts/performance-shared-app-batch.cjs');
const { PERFORMANCE_TARGETS } = require('../../scripts/run-performance-playwright.cjs');
const runnerModule = require('../../scripts/run-performance-playwright.cjs');
const { planPerformance } = require('../../scripts/ci/pack-performance-shards.cjs');
const ciTimes = require('../../scripts/ci/ci-times.cjs');
const { validateSharedAppBatchSelections } = require('../../scripts/ci/validate-performance-matrix.cjs');

const targetsOf = (names) => names.map((name) => PERFORMANCE_TARGETS[name]);

// The planner (pack-performance-shards.cjs planPerformance) may put a batch's members in different jobs;
// the members one job holds stay consecutive and in batch order, so they still share one app start.
test('every shared-app batch member is a stateless target and each shard keeps its members consecutive', () => {
  const shardTargets = planPerformance({ store: ciTimes.readStore(null).store }).jobs
    .map((job) => job.targets.map((target) => (target.groups ? `${target.name}#${target.groups.join('+')}` : target.name)));
  for (const [name, members] of Object.entries(batch.SHARED_APP_BATCHES)) {
    assert.equal(batch.assertSharedAppBatch(targetsOf(members)), name);
    for (const shard of shardTargets) {
      const held = members.filter((member) => shard.includes(member));
      if (held.length < 2) continue;
      const start = shard.indexOf(held[0]);
      assert.deepEqual(shard.slice(start, start + held.length), held, `${name} members of one job run as one unit`);
      assert.deepEqual(batch.planSharedAppUnits(shard).filter((unit) => unit.includes(held[0])), [held]);
    }
  }
  // From the checked-in times the plan runs large-library-browse and playback-media whole in one job each. With
  // 14 production-library targets it puts search-all-artists and artist-family in different jobs, so each
  // starts its own app.
  assert.deepEqual(
    shardTargets.flatMap((shard) => batch.planSharedAppUnits(shard).filter((unit) => unit.length > 1)).sort(),
    [
      [...batch.SHARED_APP_BATCHES['large-library-browse']],
      [...batch.SHARED_APP_BATCHES['playback-media']],
    ].sort(),
  );
});

test('planSharedAppUnits groups consecutive members in batch order and runs every other target alone', () => {
  assert.deepEqual(batch.planSharedAppUnits([
    'idle-memory', 'all-artists', 'root-album-browse', 'utility-rules', 'album-title-search',
  ]), [['idle-memory'], ['all-artists', 'root-album-browse', 'utility-rules'], ['album-title-search']]);
  assert.deepEqual(
    batch.planSharedAppUnits(['artist-family', 'search-all-artists', 'search-browse']),
    [['artist-family'], ['search-all-artists'], ['search-browse']],
  );
  assert.deepEqual(
    batch.planSharedAppUnits(['all-artists', 'search-all-artists', 'artist-family']),
    [['all-artists'], ['search-all-artists', 'artist-family']],
  );
});

test('assertSharedAppBatch refuses targets out of batch order, across batches, or with fixture state', () => {
  assert.throws(() => batch.assertSharedAppBatch(targetsOf(['artist-family', 'search-all-artists'])), /in its order/);
  assert.throws(() => batch.assertSharedAppBatch(targetsOf(['all-artists', 'artist-family'])), /in its order/);
  assert.throws(() => batch.assertSharedAppBatch(targetsOf(['all-artists'])), /in its order/);
  const [first, second] = targetsOf(['all-artists', 'root-album-browse']);
  assert.throws(
    () => batch.assertSharedAppBatch([first, { ...second, fixtureState: 'cold-start' }]),
    /cannot share an app/,
  );
  assert.throws(
    () => batch.assertSharedAppBatch([first, { ...second, env: { ...second.env, EXTRA: '1' } }]),
    /cannot share an app/,
  );
});

test('sharedAppBatchGrep selects each member by its grep or its escaped case id', () => {
  assert.equal(
    batch.sharedAppBatchGrep(targetsOf(['search-all-artists', 'artist-family'])),
    '(?:FTC-SEARCH-NAV-003A)|(?:FTC-SEARCH-NAV-005A)',
  );
  assert.equal(batch.sharedAppBatchGrep([{ aliasNames: ['x'], casePattern: 'a.b (c)' }]), '(?:a\\.b \\(c\\))');
  assert.throws(() => batch.sharedAppBatchGrep([{ aliasNames: ['x'] }]), /needs a grep or case id/);
  assert.deepEqual(
    batch.sharedAppBatchSpecPaths(targetsOf(['all-artists', 'app-open-all-artists'])),
    [...new Set(targetsOf(['all-artists', 'app-open-all-artists']).map((target) => target.specPath))],
  );
});

test('filterJsonReportForTarget keeps only the member tests and recounts them', () => {
  const spec = (title, status) => ({ title, tests: [{ status }] });
  const report = {
    config: { kept: true },
    errors: [],
    stats: { duration: 9, expected: 2, unexpected: 1, skipped: 0, flaky: 0 },
    suites: [
      { title: 'a.spec.js', specs: [spec('Mine one', 'expected')], suites: [
        { title: 'Group', specs: [spec('Mine two', 'unexpected'), spec('Other', 'expected')] },
      ] },
      { title: 'b.spec.js', specs: [spec('Other two', 'expected')] },
    ],
  };
  const filtered = batch.filterJsonReportForTarget(report, (title) => title.startsWith('Mine') || title === 'Group > Mine two');
  assert.deepEqual(filtered.stats, { duration: 9, expected: 1, unexpected: 1, skipped: 0, flaky: 0 });
  assert.equal(filtered.suites.length, 1);
  assert.deepEqual(filtered.suites[0].specs.map((entry) => entry.title), ['Mine one']);
  assert.deepEqual(filtered.suites[0].suites[0].specs.map((entry) => entry.title), ['Mine two']);
  assert.deepEqual(filtered.config, { kept: true });
});

test('relocateTargetHistory moves only the member history into its own root', (t) => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-shared-app-batch-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const batchHistory = path.join(root, 'batch', 'history');
  fs.mkdirSync(path.join(batchHistory, 'mine'), { recursive: true });
  fs.mkdirSync(path.join(batchHistory, 'other'), { recursive: true });
  fs.writeFileSync(path.join(batchHistory, 'mine', 'index.json'), '{}');
  batch.relocateTargetHistory(batchHistory, path.join(root, 'target'), 'mine');
  batch.relocateTargetHistory(batchHistory, path.join(root, 'target'), 'missing');
  assert.ok(fs.existsSync(path.join(root, 'target', 'history', 'mine', 'index.json')));
  assert.ok(!fs.existsSync(path.join(batchHistory, 'mine')));
  assert.ok(fs.existsSync(path.join(batchHistory, 'other')));
});

test('the matrix list check fails a batch whose selection differs from its members run alone', () => {
  const calls = [];
  const fakeSpawn = (_node, args) => {
    calls.push(args);
    const specs = args.filter((arg) => arg.endsWith('.spec.js'));
    const lines = specs.map((spec, index) => `  [chrome] › ${spec}:1:1 › case ${index}`);
    if (specs.length > 1) lines.pop();
    return { status: 0, stdout: lines.join('\n'), stderr: '' };
  };
  const errors = validateSharedAppBatchSelections(runnerModule, { spawnSyncFn: fakeSpawn });
  assert.deepEqual(errors.map((error) => error.split(' selects')[0]), Object.keys(batch.SHARED_APP_BATCHES)
    .map((name) => `shared-app batch ${name}`));
  // Each batch lists under its own members' config: the synthetic browse batches and the isolated playback pair.
  assert.deepEqual([...new Set(calls.map((args) => args.find((arg) => arg.startsWith('--config='))))].sort(), [
    '--config=playwright.performance.config.cjs',
    '--config=playwright.synthetic-large-library.config.cjs',
  ]);
});

// A target without a report of its own (the Artist Tree target) names the report folders its cases publish.
test('relocateTargetHistory carries every named report folder of a member, and only those', (t) => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-shared-app-batch-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const batchHistory = path.join(root, 'batch', 'history');
  for (const report of ['jumps', 'continuation', 'windows', 'other']) {
    fs.mkdirSync(path.join(batchHistory, report), { recursive: true });
    fs.writeFileSync(path.join(batchHistory, report, 'index.json'), '{}');
  }
  // A part of the target that the planner cut off ran only some of its cases: a folder not written is skipped.
  batch.relocateTargetHistory(batchHistory, path.join(root, 'target'), [undefined, 'jumps', 'continuation', 'windows', 'not-run']);
  for (const report of ['jumps', 'continuation', 'windows']) {
    assert.ok(fs.existsSync(path.join(root, 'target', 'history', report, 'index.json')), report);
  }
  assert.deepEqual(fs.readdirSync(batchHistory), ['other']);
});
