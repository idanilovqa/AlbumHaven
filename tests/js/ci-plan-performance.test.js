const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const times = require('../../scripts/ci/ci-times.cjs');
const { planPerformance, PERFORMANCE_LIMITS } = require('../../scripts/ci/pack-performance-shards.cjs');
const { PERFORMANCE_TARGETS } = require('../../scripts/run-performance-playwright.cjs');
const { listRegisteredCases } = require('../../scripts/ci/performance-quarantine.cjs');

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
  for (const [group, seconds] of Object.entries(GROUP_SECONDS)) units[`performance:${ARTIST_TREE}@${group}`] = [seconds];
  units[`performance:${ARTIST_TREE}@start`] = [30];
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

// A target that declares a fixtureState (cold-start: 'deploy') makes its shard restore that variant of the library
// image beside 'ready'. That restore is a cost of the shard, counted once for each declared state, and only in an
// image case where it is measured on its own (performance:<profile>:state:<state>:<case>).
test('a shard pays once for each fixture state its targets declare, as measured for that image case', () => {
  const predicted = (targets, setups = {}, definitions = PERFORMANCE_TARGETS) => {
    const store = measuredStore();
    Object.assign(store.setups, setups);
    const jobs = productionJobs(planPerformance({ profiles: profiles(targets), store, definitions }));
    assert.equal(jobs.length, 1);
    return jobs[0].predicted;
  };
  const deploy = { [`performance:${PROFILE}:state:deploy:prepared`]: [90] };
  assert.equal(PERFORMANCE_TARGETS['cold-start'].fixtureState, 'deploy');

  const without = predicted(['cold-start', 'search-browse']);
  const withState = predicted(['cold-start', 'search-browse'], deploy);
  assert.deepEqual(withState, { ...without, prepared: without.prepared + 90 }, 'raw and built have no measured state cost');

  // Two targets of one state in one shard restore it once.
  const both = { ...PERFORMANCE_TARGETS, 'search-browse': { ...PERFORMANCE_TARGETS['search-browse'], fixtureState: 'deploy' } };
  assert.equal(predicted(['cold-start', 'search-browse'], deploy, both).prepared, without.prepared + 90);

  // Measured for the built case too, the cost reaches the worst case the packer fits, and only that case.
  const built = predicted(['cold-start', 'search-browse'], { ...deploy, [`performance:${PROFILE}:state:deploy:built`]: [50] });
  assert.deepEqual(built, { ...withState, built: withState.built + 50 });

  // A shard without such a target pays nothing.
  assert.deepEqual(predicted(['cover-lookup', 'search-browse'], deploy), predicted(['cover-lookup', 'search-browse']));
});

test('artist-tree-scroll-navigation declares its split groups, and each registered case joins its spec file\'s group', () => {
  const target = PERFORMANCE_TARGETS[ARTIST_TREE];
  assert.deepEqual(target.split.groups.map((group) => group.name), Object.keys(GROUP_SECONDS));
  assert.deepEqual(target.split.groups[0].specs, [
    'artistTreeDesktopBack.spec.js', 'artistTreeMobileBack.spec.js', 'artistTreeScrollNavigation.spec.js',
  ]);
  assert.match(target.split.reason, /first-load/);
  assert.deepEqual(target.split.groups.filter((group) => group.cutBefore).map((group) => group.name), ['native-response-overlap']);
  // The groups and the target's cases come from the registry (tests/ci/performance-targets.json), in its order: a
  // case joins the group whose specs hold its file, and together the groups hold every registered case once.
  const registered = listRegisteredCases().filter((entry) => entry.target === ARTIST_TREE);
  for (const group of target.split.groups) {
    assert.deepEqual(group.cases, registered.filter((entry) => group.specs.includes(path.posix.basename(entry.test))).map((entry) => entry.case));
  }
  assert.deepEqual(target.casePatterns, registered.map((entry) => entry.case));
  assert.deepEqual(target.split.groups.flatMap((group) => group.cases).sort(), [...target.casePatterns].sort());
  assert.ok(target.split.groups[0].cases.some((entry) => entry.startsWith('FTC-GALLERY-NAV-052 ')), 'main\'s new case placed itself');
});

test('a new case in a split target joins its spec file\'s group; a file no group or two groups list is an error naming it', () => {
  const { splitGroupCases } = require('../../scripts/run-performance-playwright.cjs')._private;
  const target = PERFORMANCE_TARGETS[ARTIST_TREE];
  const registered = listRegisteredCases();
  const seeded = (test, title) => [...registered, { target: ARTIST_TREE, test, case: title, quarantine: null }];
  const fresh = 'FTC-GALLERY-NAV-099 synthetic-large Artist Tree windows › a seeded case';

  const placed = splitGroupCases(ARTIST_TREE, target, seeded('tests/e2e/syntheticLargeLibrary/artistTreeScrollNavigation.spec.js', fresh));
  assert.equal(placed.groups[0].cases.at(-1), fresh);
  assert.equal(placed.casePatterns.at(-1), fresh);
  assert.ok(placed.groups.slice(1).every((group) => !group.cases.includes(fresh)));

  assert.throws(() => splitGroupCases(ARTIST_TREE, target, seeded('tests/e2e/syntheticLargeLibrary/artistTreeNew.spec.js', fresh)),
    new Error(`performance case "${fresh}" of ${ARTIST_TREE} is in tests/e2e/syntheticLargeLibrary/artistTreeNew.spec.js, `
      + 'which no split group lists: add the file to a group (which one, and whether a cut may come before it, is a decision)'));
  const twice = { ...target, split: { ...target.split, groups: target.split.groups.map((group, index) => (index === 1
    ? { ...group, specs: [...group.specs, 'artistTreeScrollNavigation.spec.js'] } : group)) } };
  assert.throws(() => splitGroupCases(ARTIST_TREE, twice, registered),
    new Error(`artistTreeScrollNavigation.spec.js is in the split groups back-and-scroll and native-response-overlap of ${ARTIST_TREE}: `
      + 'a spec file belongs to one group'));
});

test('a piece of a cut target starts from the layout rows its first group finds uncut', () => {
  const { pieceStartingLayout } = require('../../scripts/run-performance-playwright.cjs');
  const groups = PERFORMANCE_TARGETS[ARTIST_TREE].split.groups;
  // Every group a cut may start at declares its starting rows; the first group starts from what the job finds.
  for (const group of groups.filter((candidate) => candidate.cutBefore)) assert.ok(group.startsFrom?.layout, group.name);
  assert.equal(pieceStartingLayout(ARTIST_TREE), null);
  assert.equal(pieceStartingLayout(`${ARTIST_TREE}#back-and-scroll`), null);
  const later = `${ARTIST_TREE}#${groups.slice(1).map((group) => group.name).join('+')}`;
  // Back-and-scroll's desktop Covers and mobile Rows cases leave these (heavy-gates run 51244663043).
  assert.deepEqual(pieceStartingLayout(later), {
    web_desktop: {
      shellLayoutPreferences: { artistTreeFolded: false, infoDrawerWidthPx: 360, contextualPaneWidthPx: 320 },
      galleryDisplayPreferences: { defaultGalleryDisplayMode: 'covers', defaultGalleryScalePercent: 100 },
    },
    mobile: { galleryDisplayPreferences: { defaultGalleryDisplayMode: 'list', defaultGalleryScalePercent: 100 } },
  });
  assert.equal(pieceStartingLayout('search-during-scan'), null);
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

test('a piece plans from its own samples once it has run, else from its groups scaled to the measured whole', () => {
  const NAME = 'artist-tree-scroll-navigation';
  const definitions = require('../../scripts/run-performance-playwright.cjs').PERFORMANCE_TARGETS;
  const { pieceSeconds } = require('../../scripts/ci/pack-performance-shards.cjs');
  const store = measuredStore({ [`performance:${NAME}`]: [419 * 2 + 30] });
  const first = { target: NAME, groups: ['back-and-scroll'] };
  // The whole now takes twice its groups' sum: each piece's groups scale with it, and each piece adds its start.
  assert.equal(pieceSeconds(store, first, definitions, [], new Map()), 260 * 2 + 30);
  store.units[`performance:${NAME}#back-and-scroll`] = [300];
  assert.equal(pieceSeconds(store, first, definitions, [], new Map()), 300);
});

test('a previous plan that runs a split target only in part is not kept', () => {
  const store = measuredStore();
  const first = planPerformance({ profiles: profiles(), store });
  // Drop the second piece from the previous plan: keeping it would run artist-tree-scroll-navigation in part.
  const half = { jobs: first.jobs.map((job) => {
    const keep = job.targets.filter((target) => !(target.name === ARTIST_TREE && target.groups?.[0] === 'native-response-overlap'));
    return { ...job, targets: keep, units: job.units.filter((unit) => !unit.includes('#native-response-overlap')) };
  }) };
  const next = planPerformance({ profiles: profiles(), store, previousPlan: half });
  const pieces = unitsOf(next.jobs).filter((unit) => unit.startsWith(`performance:${ARTIST_TREE}`));
  assert.deepEqual(pieces.sort(), unitsOf(first.jobs).filter((unit) => unit.startsWith(`performance:${ARTIST_TREE}`)).sort());
});

test('a plan names as estimated only units it runs', () => {
  const store = measuredStore();
  for (const key of Object.keys(store.units)) if (key.startsWith(`performance:${ARTIST_TREE}@`)) delete store.units[key];
  const plan = planPerformance({ profiles: profiles(), store });
  // Without group times artist-tree runs whole, and the pieces it might have run are not named.
  assert.deepEqual(plan.estimated, [{ unit: `performance:${ARTIST_TREE}`, source: 'suite estimate' }]);
});

test('every suite plans against one set of job limits: 15 min usual, 16 min worst case, a warning above 18', () => {
  assert.deepEqual(times.JOB_LIMITS, { targetSeconds: 15 * 60, worstCaseSeconds: 16 * 60, warnSeconds: 18 * 60 });
  assert.equal(PERFORMANCE_LIMITS, times.JOB_LIMITS);
  // On the measured fallback times, 16 min gives the production library four jobs (owner limit 2026-12-22).
  const { PERFORMANCE_PROFILES } = require('../../scripts/ci/resolve-ci-shard.cjs');
  const fallback = planPerformance({
    profiles: { [PROFILE]: { libraryImage: true, targets: PERFORMANCE_PROFILES[PROFILE].targets } },
    store: times.readStore(null).store,
  });
  assert.equal(productionJobs(fallback).length, 4);
});

test('a suite that cannot fit even with its most jobs takes its best plan and warns instead of failing', () => {
  const store = measuredStore({ 'performance:cold-start': [1500] });
  const plan = planPerformance({ profiles: profiles(), store });
  assert.ok(productionJobs(plan).length >= 1);
  assert.deepEqual(unitsOf(productionJobs(plan)).filter((unit) => unit === 'performance:cold-start'), ['performance:cold-start']);
  assert.ok(plan.warnings.some((warning) => /synthetic-production-library cannot keep every job within 16 min/.test(warning)
    && /cold-start/.test(warning)), plan.warnings.join('\n'));
});
