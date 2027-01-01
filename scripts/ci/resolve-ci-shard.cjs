// Functional lanes (functional-<n>) are planned per run by scripts/ci/plan-ci.cjs (P9-CI-034); each gets its own
// port block so lanes can also run side by side locally. A lane's block of 50 ports never holds one Chrome refuses to
// load: with 40 lanes, 5200 + 50n reaches 6000.
const { isKnownUnsafeBrowserPort } = require('../unsafe-browser-ports.cjs');
const FUNCTIONAL_PORT_BLOCK = 50;
function functionalPortBases(count) {
  const bases = [];
  for (let base = 5200; bases.length < count; base += FUNCTIONAL_PORT_BLOCK) {
    const block = Array.from({ length: FUNCTIONAL_PORT_BLOCK }, (_, offset) => base + offset);
    if (!block.some(isKnownUnsafeBrowserPort)) bases.push(base);
  }
  return bases;
}

// One entry per fixture profile: its preparation and its targets in their reviewed run order.
// Members of one shared-app batch stay consecutive, in its order (scripts/performance-shared-app-batch.cjs).
const PERFORMANCE_PROFILES = Object.freeze({
  'synthetic-large-library': {
    fixtureProfile: 'synthetic-large-library',
    fixtureDownloadProfile: 'synthetic-large-library',
    fixtureMode: 'preloaded-release',
    harness: 'managed-app',
    basePort: 4173,
    targets: [
      'idle-memory', 'all-artists', 'app-open-all-artists', 'root-album-browse', 'paired-search-calibration',
      'utility-rules', 'album-title-search', 'track-title-search', 'gallery-source-switch',
    ],
  },
  // The same profile released at the owner's library size (fixtures-v1.0.30-production-calibration).
  'synthetic-production-library': {
    fixtureProfile: 'synthetic-large-library',
    fixtureDownloadProfile: 'synthetic-large-library',
    fixtureMode: 'preloaded-release',
    harness: 'managed-app',
    basePort: 4373,
    // Its parts restore the run's one prepared library (e2e_performance_library_image, P9-CI-047).
    libraryImage: true,
    targets: [
      'selected-artist', 'edit-tags-post-edit', 'cover-lookup', 'search-browse',
      'search-all-artists', 'artist-family', 'artist-tree-scroll-navigation', 'notification-history', 'series-tree-navigation',
      'edit-tags-split-merge', 'edit-tags-api-consecutive', 'cold-start', 'loose-tracks-open', 'search-during-scan',
      'presses-during-scan-worker',
    ],
  },
  'utility-problematic-files': {
    fixtureProfile: 'utility-problematic-files',
    fixtureDownloadProfile: 'utility-problematic-files',
    fixtureMode: 'preloaded-release',
    harness: 'managed-app',
    basePort: 4253,
    targets: ['utility-problematic-files', 'problematic-files-focused', 'edits-queue-long-albums'],
  },
  'playback-media': {
    fixtureProfile: 'playback-media',
    fixtureDownloadProfile: 'synthetic-large-library',
    fixtureMode: 'generated-isolated',
    harness: 'managed-app',
    basePort: 4213,
    targets: ['playback-start', 'gapless-playback'],
  },
  'scan-library': {
    fixtureProfile: 'scan-library',
    fixtureDownloadProfile: 'synthetic-large-library',
    fixtureMode: 'generated-isolated',
    harness: 'scan',
    basePort: 4293,
    targets: ['scan-cold', 'scan-cached', 'scan-add-album', 'scan-metadata', 'scan-page', 'scan-health', 'scan-error'],
  },
  'gallery-artwork-diversity': {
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
  },
});

/** The profile a planned performance job belongs to: its own name, or <profile>-<n> (scripts/ci/pack-performance-shards.cjs). */
function performanceShardProfile(shard) {
  const name = String(shard || '');
  return PERFORMANCE_PROFILES[name] ? name : (Object.keys(PERFORMANCE_PROFILES).find((profile) => new RegExp(`^${profile}-\\d+$`).test(name)) || null);
}

/** Whether a planned performance job restores the run's shared library image instead of preparing the library. */
function usesPerformanceLibraryImage(shard) {
  return PERFORMANCE_PROFILES[performanceShardProfile(shard)]?.libraryImage === true;
}

// A functional lane is named functional-<n> by the run's plan (plan-functional-suite.cjs); its port block follows
// from n alone, so a lane resolves the same whichever plan it comes from. The functional jobs widen the dynamic
// port range to start at 10000 (pr-gates.yml), so the blocks stop below it.
const MAXIMUM_FUNCTIONAL_LANE = 90;

function resolveFunctionalShard(shard) {
  const key = String(shard || '');
  const lane = /^functional-([1-9]\d*)$/.exec(key);
  if (!lane) throw new Error(`Unknown functional shard: ${key}`);
  const number = Number(lane[1]);
  if (number > MAXIMUM_FUNCTIONAL_LANE) {
    throw new Error(`functional lane ${key} is outside the ${MAXIMUM_FUNCTIONAL_LANE} lanes whose port blocks stay below the dynamic port range`);
  }
  return {
    shard: key,
    displayName: `Functional ${number}`,
    portBase: functionalPortBases(number)[number - 1],
    outputDir: `functional-output-${key}`,
    blobName: `functional-blob-${key}`,
  };
}

// A performance job's configuration comes from the run's plan (scripts/ci/plan-ci.cjs matrixOutputs), which
// names each job's profile and targets; a split target's piece is `<target>#<group>+<group>`.
function resolvePerformanceShard(shard, plan) {
  const key = String(shard || '');
  const planned = plan?.[key];
  if (!planned) throw new Error(`The run's plan has no performance job ${key}`);
  const config = PERFORMANCE_PROFILES[planned.profile];
  if (!config) throw new Error(`Performance job ${key} names unknown profile ${planned.profile}`);
  const foreign = planned.targets.find((target) => !config.targets.includes(target.split('#')[0]));
  if (foreign) throw new Error(`Performance job ${key} names ${foreign}, which profile ${planned.profile} does not own`);
  return { shard: key, ...config, profile: planned.profile, targets: [...planned.targets] };
}

function outputEntries(kind, config) {
  if (kind === 'functional') {
    return [
      ['display_name', config.displayName],
      ['port_base', config.portBase],
      ['output_dir', config.outputDir],
      ['blob_name', config.blobName],
    ];
  }
  const entries = [
    ['profile', config.profile],
    ['fixture_profile', config.fixtureProfile],
    ['fixture_download_profile', config.fixtureDownloadProfile],
    ['fixture_mode', config.fixtureMode],
    ['harness', config.harness],
    ['base_port', config.basePort],
    ['targets', config.targets.join(',')],
  ];
  for (let index = 0; index < 19; index += 1) {
    entries.push([`target${index + 1}`, config.targets[index] || 'none']);
  }
  return entries;
}

function runCli(args = process.argv.slice(2), write = (text) => process.stdout.write(text)) {
  const [kind, shard] = args;
  if (!['functional', 'performance'].includes(kind) || !shard) {
    throw new Error('Usage: resolve-ci-shard.cjs <functional|performance> <shard>');
  }
  let plan = null;
  if (kind === 'performance') {
    try {
      plan = JSON.parse(process.env.PERFORMANCE_PLAN_JSON || 'null');
    } catch (error) {
      throw new Error(`PERFORMANCE_PLAN_JSON must be valid JSON: ${error.message}`);
    }
  }
  const config = kind === 'functional' ? resolveFunctionalShard(shard) : resolvePerformanceShard(shard, plan);
  const outputPath = String(process.env.GITHUB_OUTPUT || '').trim();
  const output = `${outputEntries(kind, config).map(([key, value]) => `${key}=${value}`).join('\n')}\n`;
  if (outputPath) {
    require('node:fs').appendFileSync(outputPath, output, 'utf8');
  } else {
    write(output);
  }
  return config;
}

if (require.main === module) runCli();

// Only for main's older copy of scripts/run-regression-gate.ps1, which heavy-gates runs from main to list a
// focused run's fixture profiles and which reads PERFORMANCE_SHARDS from the tested ref: the old shape, one
// entry per profile with its targets in run order. Remove it in the release after the one that adds this.
const PERFORMANCE_SHARDS = PERFORMANCE_PROFILES;

// The files of this repository that gallery-artwork-diversity's derived fixture depends on, beside the generator's own
// pinned commit: the derive script and the Python packages its job installs. The cache key in pr-gates.yml hashes
// exactly these (validate-performance-matrix.cjs), and a push to main that changes one runs the leg that saves the
// cache (main-reuse.cjs CACHE_OWNERS).
const ARTWORK_DIVERSITY_CACHE_FILES = Object.freeze(['scripts/ci/prepare-artwork-diversity-fixture.ps1', 'requirements-runtime.txt']);

module.exports = {
  ARTWORK_DIVERSITY_CACHE_FILES,
  MAXIMUM_FUNCTIONAL_LANE,
  PERFORMANCE_PROFILES,
  PERFORMANCE_SHARDS,
  functionalPortBases,
  performanceShardProfile,
  resolveFunctionalShard,
  resolvePerformanceShard,
  usesPerformanceLibraryImage,
  runCli,
};
