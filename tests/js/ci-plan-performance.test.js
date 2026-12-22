const test = require('node:test');
const assert = require('node:assert/strict');

const times = require('../../scripts/ci/ci-times.cjs');
const { planPerformance, PERFORMANCE_LIMITS } = require('../../scripts/ci/pack-performance-shards.cjs');
const { PERFORMANCE_TARGETS } = require('../../scripts/run-performance-playwright.cjs');

const PROFILE = 'synthetic-production-library';
const ARTIST_TREE = 'artist-tree-scroll-navigation';
const TARGETS = [
  'selected-artist', 'edit-tags-post-edit', 'cover-lookup', 'search-browse', 'search-all-artists', 'artist-family',
  ARTIST_TREE, 'notification-history', 'edit-tags-split-merge', 'edit-tags-api-consecutive', 'cold-start',
  'loose-tracks-open', 'search-during-scan',
];
// Seconds measured on 2026-12-22 (runs 51135583709 and 51138201776), rounded.
const TARGET_SECONDS = {
  'selected-artist': 100, 'edit-tags-post-edit': 110, 'cover-lookup': 45, 'search-browse': 40, 'search-all-artists': 60,
  'artist-family': 40, 'notification-history': 55, 'edit-tags-split-merge': 60, 'edit-tags-api-consecutive': 85,
  'cold-start': 200, 'loose-tracks-open': 55, 'search-during-scan': 40,
};
const GROUP_SECONDS = {
  'back-and-scroll': 260, 'native-response-overlap': 29, 'native-scroll-stability': 38, 'presentation-anchor': 36,
  'search-home-anchor': 13, 'mobile-pinch': 43,
};

function measuredStore(extra = {}) {
  const units = {};
  for (const [target, seconds] of Object.entries(TARGET_SECONDS)) units[`performance:${target}`] = [seconds];
  for (const [group, seconds] of Object.entries(GROUP_SECONDS)) units[`performance:${ARTIST_TREE}#${group}`] = [seconds];
  units[`performance:${ARTIST_TREE}#start`] = [30];
  return {
    ...times.emptyStore(),
    units: { ...units, ...extra },
    setups: {
      'performance:job': [96],
      [`performance:${PROFILE}:prepare:prepared`]: [160],
      [`performance:${PROFILE}:prepare:raw`]: [278],
      [`performance:${PROFILE}:prepare:built`]: [513],
      [`performance:${PROFILE}:restore`]: [20],
    },
  };
}

function profiles(targets = TARGETS) {
  return { [PROFILE]: { libraryImage: true, targets } };
}

function productionJobs(plan) {
  return plan.jobs.filter((job) => job.profile === PROFILE);
}

function unitsOf(jobs) {
  return jobs.flatMap((job) => job.units);
}

test('artist-tree-scroll-navigation declares its split groups, and they partition its cases', () => {
  const target = PERFORMANCE_TARGETS[ARTIST_TREE];
  assert.deepEqual(target.split.groups.map((group) => group.name), Object.keys(GROUP_SECONDS));
  assert.deepEqual(target.split.groups[0].specs, [
    'artistTreeDesktopBack.spec.js', 'artistTreeMobileBack.spec.js', 'artistTreeScrollNavigation.spec.js',
  ]);
  assert.match(target.split.reason, /first-load/);
  assert.deepEqual(target.split.groups.filter((group) => group.cutBefore).map((group) => group.name), ['native-response-overlap']);
  assert.deepEqual(
    target.split.groups.flatMap((group) => group.cases).sort(),
    [...target.casePatterns].sort(),
  );
});

test('every planned job fits the raw-hit target and the built worst case, and each target runs exactly once', () => {
  const plan = planPerformance({ profiles: profiles(), store: measuredStore() });
  const jobs = productionJobs(plan);
  for (const job of jobs) {
    assert.ok(job.predicted.raw <= PERFORMANCE_LIMITS.targetSeconds, `${job.shard} raw ${job.predicted.raw}`);
    assert.ok(job.predicted.built <= PERFORMANCE_LIMITS.worstCaseSeconds, `${job.shard} built ${job.predicted.built}`);
  }
  const ran = unitsOf(jobs).flatMap((unit) => {
    const [target, groups] = unit.slice('performance:'.length).split('#');
    return groups ? groups.split('+').map((group) => `${target}#${group}`) : [target];
  });
  const expected = [...TARGETS.filter((target) => target !== ARTIST_TREE),
    ...Object.keys(GROUP_SECONDS).map((group) => `${ARTIST_TREE}#${group}`)];
  assert.deepEqual([...ran].sort(), [...expected].sort());
  assert.equal(new Set(ran).size, ran.length);
});

test('the planner splits artist-tree-scroll-navigation only between its declared groups, in their order', () => {
  const jobs = productionJobs(planPerformance({ profiles: profiles(), store: measuredStore() }));
  const pieces = unitsOf(jobs).filter((unit) => unit.startsWith(`performance:${ARTIST_TREE}`));
  assert.ok(pieces.length >= 2, 'today\'s times split the target');
  const first = pieces.find((unit) => unit.includes('#back-and-scroll'));
  assert.ok(first, 'the back-and-scroll group runs');
  // The only declared cut is before native-response-overlap: the pieces are the two sides of it, in order.
  assert.deepEqual(pieces.map((piece) => piece.split('#')[1]).sort(), [
    'back-and-scroll',
    'native-response-overlap+native-scroll-stability+presentation-anchor+search-home-anchor+mobile-pinch',
  ]);
});

test('a job keeps the profile order of its targets', () => {
  const jobs = productionJobs(planPerformance({ profiles: profiles(), store: measuredStore() }));
  for (const job of jobs) {
    const positions = job.targets.map(({ name }) => TARGETS.indexOf(name));
    assert.deepEqual(positions, [...positions].sort((left, right) => left - right), job.shard);
  }
});

test('the plan is the same for the same times, and keeps the previous plan when a move would gain little', () => {
  const first = planPerformance({ profiles: profiles(), store: measuredStore() });
  assert.deepEqual(planPerformance({ profiles: profiles(), store: measuredStore() }), first);
  // A few seconds more on one target do not move anything.
  const nudged = measuredStore({ 'performance:search-browse': [52] });
  const kept = planPerformance({ profiles: profiles(), store: nudged, previousPlan: first });
  assert.deepEqual(productionJobs(kept).map((job) => job.units), productionJobs(first).map((job) => job.units));
  assert.deepEqual(kept.moves, []);
});

test('a move that removes a job over the limit is made and logged', () => {
  const first = planPerformance({ profiles: profiles(), store: measuredStore() });
  // Alone it still fits (96 + 513 + 350 = 959 s), beside any other target it does not.
  const grown = measuredStore({ 'performance:cold-start': [350] });
  const next = planPerformance({ profiles: profiles(), store: grown, previousPlan: first });
  for (const job of productionJobs(next)) assert.ok(job.predicted.built <= PERFORMANCE_LIMITS.worstCaseSeconds, job.shard);
  assert.ok(next.moves.length > 0);
  assert.ok(next.moves.every((move) => move.unit && move.from !== move.to && move.reason));
});

test('a new target without a time is placed by itself and named as estimated', () => {
  const withNew = [...TARGETS.slice(0, 7), 'series-tree-navigation', ...TARGETS.slice(7)];
  const plan = planPerformance({ profiles: profiles(withNew), store: measuredStore() });
  const placed = productionJobs(plan).filter((job) => job.units.includes('performance:series-tree-navigation'));
  assert.equal(placed.length, 1);
  assert.deepEqual(plan.estimated.map(({ unit, source }) => [unit, source]), [['performance:series-tree-navigation', 'suite estimate']]);
});

test('a job predicted over 18 minutes warns and names what causes it', () => {
  const slow = measuredStore({ 'performance:cold-start': [1200] });
  const plan = planPerformance({ profiles: profiles(), store: slow });
  assert.ok(plan.warnings.some((warning) => /cold-start/.test(warning) && /18/.test(warning)), plan.warnings.join('\n'));
});
