const test = require('node:test');
const assert = require('node:assert/strict');
const batch = require('../../scripts/performance-shared-app-batch.cjs');
const { PERFORMANCE_TARGETS } = require('../../scripts/run-performance-playwright.cjs');

const playbackStart = PERFORMANCE_TARGETS['playback-start'];
const gaplessPlayback = PERFORMANCE_TARGETS['gapless-playback'];
const COLD_START_CASE = 'FTC-PLAYER-013 album-detail playback starts promptly regardless of song length or prior use';
const GAPLESS_CASES = [
  'FTC-PLAYER-016 production playback crosses a sample-exact stable-stream boundary',
  'FTC-PLAYER-013 immediate Album Details replacement stays audible',
];
const ALL_CASES = [COLD_START_CASE, ...GAPLESS_CASES];

// P9-PERFTEST-010: the playback pair shares one app, with playback-start first so its cold plays stay
// the app's first.
test('playback-start and gapless-playback share one app, playback-start first', () => {
  assert.equal(batch.assertSharedAppBatch([playbackStart, gaplessPlayback]), 'playback-media');
  assert.deepEqual(batch.planSharedAppUnits(['playback-start', 'gapless-playback']), [
    ['playback-start', 'gapless-playback'],
  ]);
  assert.deepEqual(batch.planSharedAppUnits(['gapless-playback', 'playback-start']), [
    ['gapless-playback'], ['playback-start'],
  ]);
});

test('a batch member whose spec file sorts before an earlier member is refused', () => {
  const renamedBack = { ...playbackStart, specPath: 'tests/e2e/performance/playbackStart.spec.js' };
  assert.throws(
    () => batch.assertSharedAppBatch([renamedBack, gaplessPlayback]),
    /gapless-playback's spec runs before playback-start's/,
  );
});

// The runner attributes a test to a member by its casePatterns (the batch report and the member's status).
test('the shared run selects all three cases and each member owns only its own', () => {
  const grep = new RegExp(batch.sharedAppBatchGrep([playbackStart, gaplessPlayback]));
  for (const title of ALL_CASES) assert.match(title, grep);
  const owned = (target) => ALL_CASES.filter((title) => target.casePatterns.some((pattern) => title.includes(pattern)));
  assert.deepEqual(owned(playbackStart), [COLD_START_CASE]);
  assert.deepEqual(owned(gaplessPlayback), GAPLESS_CASES);
});
