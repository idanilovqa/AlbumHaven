const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const repoRoot = path.resolve(__dirname, '..', '..');
const authorityPath = path.join(repoRoot, 'scripts', 'performance-times-contract.cjs');

function loadAuthority() {
  assert.equal(
    fs.existsSync(authorityPath),
    true,
    'missing central performance-times contract loader',
  );
  return require(authorityPath);
}

function writeContract(t, payload) {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-performance-times-'));
  const contractPath = path.join(tempRoot, 'performance-times.json');
  fs.writeFileSync(contractPath, JSON.stringify(payload), 'utf8');
  t.after(() => fs.rmSync(tempRoot, { recursive: true, force: true }));
  return contractPath;
}

function validMetric(overrides = {}) {
  return {
    local: { targetMs: 900, graceMs: 200, hardCeilingMs: 1100 },
    ci: { targetMs: 1800, graceMs: 200, hardCeilingMs: 2000 },
    ...overrides,
  };
}

test('performance timing contract defaults to local and requires trusted explicit CI selection', () => {
  const { resolvePerformanceContractName } = loadAuthority();

  assert.equal(resolvePerformanceContractName(), 'local');
  assert.equal(resolvePerformanceContractName({ requestedContract: 'local' }), 'local');
  assert.equal(resolvePerformanceContractName({ requestedContract: 'ci', trustedCi: true }), 'ci');
  assert.throws(
    () => resolvePerformanceContractName({ requestedContract: 'ci', trustedCi: false }),
    /trusted|CI/i,
  );
  assert.throws(
    () => resolvePerformanceContractName({ requestedContract: 'staging', trustedCi: true }),
    /unknown|local|ci/i,
  );
});
test('performance timing contract fails closed for missing metrics and invalid triplets', (t) => {
  const { loadPerformanceTimesContract, resolveTimingBudget } = loadAuthority();
  const missingMetricPath = writeContract(t, {
    'example.ready': validMetric(),
  });
  const missingMetricContract = loadPerformanceTimesContract({ contractPath: missingMetricPath });
  assert.throws(
    () => resolveTimingBudget('missing.metric', 'local', missingMetricContract),
    /missing\.metric|missing/i,
  );

  for (const [label, replacement, expected] of [
    ['non-finite target', { targetMs: 'not-a-number', graceMs: 200, hardCeilingMs: 1100 }, /finite|number/i],
    ['negative target', { targetMs: -1, graceMs: 200, hardCeilingMs: 199 }, /non-negative|negative/i],
    ['too-small grace', { targetMs: 900, graceMs: 199, hardCeilingMs: 1099 }, /grace|200|400/i],
    ['too-large grace', { targetMs: 900, graceMs: 401, hardCeilingMs: 1301 }, /grace|200|400/i],
    ['inconsistent ceiling', { targetMs: 900, graceMs: 200, hardCeilingMs: 1101 }, /ceiling|target.*grace/i],
  ]) {
    const contractPath = writeContract(t, {
      'example.ready': validMetric({ local: replacement }),
    });
    assert.throws(
      () => loadPerformanceTimesContract({ contractPath }),
      expected,
      label,
    );
  }

  // The "ci" contract's ceiling follows the recorded maximum, so its grace is whatever lies between target and
  // ceiling: under 200 ms or over 400 ms loads, but it has to exist and the ceiling has to add up.
  for (const ci of [{ targetMs: 15, graceMs: 46, hardCeilingMs: 61 }, { targetMs: 6150, graceMs: 3056, hardCeilingMs: 9206 }]) {
    assert.doesNotThrow(() => loadPerformanceTimesContract({ contractPath: writeContract(t, { 'example.ready': validMetric({ ci }) }) }));
  }
  for (const ci of [{ targetMs: 61, graceMs: 0, hardCeilingMs: 61 }, { targetMs: 15, graceMs: 46, hardCeilingMs: 62 }]) {
    assert.throws(
      () => loadPerformanceTimesContract({ contractPath: writeContract(t, { 'example.ready': validMetric({ ci }) }) }),
      /grace|ceiling/i,
    );
  }
});

test('checked-in timing authority contains the approved local and CI triplets', () => {
  const {
    loadPerformanceTimesContract,
    resolveTimingBudget,
  } = loadAuthority();
  const contract = loadPerformanceTimesContract();
  const approved = {
    // Owner-approved (2026-12-16): once no request hashed the asset tree, the root HTML measured
    // 54-142 ms on hosted html-reload gates, depending on the runner; 150 ms target, 50 ms grace.
    'artist-tree-scroll-navigation.rootHtmlResponseMs': {
      local: [150, 50, 200],
      ci: [150, 50, 200],
    },
    'artist-tree-scroll-navigation.rootHtmlAfterBrowsingMs': {
      local: [150, 50, 200],
      ci: [150, 50, 200],
    },
    'artist-tree-scroll-navigation.jumpAlignedMs': {
      local: [800, 400, 1200],
      ci: [800, 400, 1200],
    },
    'artist-tree-scroll-navigation.continuationCommittedMs': {
      local: [800, 400, 1200],
      ci: [800, 400, 1200],
    },
    // Owner-approved (2026-12-01, "slightly increase"): cold first artwork measured 673-1168 ms on
    // hosted focused runs of ff234082f; 1000 ms target, 400 ms grace, 1400 ms ceiling.
    'gallery-artwork-diversity.firstVisibleDecodedMs': {
      local: [1000, 400, 1400],
      ci: [1000, 400, 1400],
    },
    'gallery-artwork-diversity.windowRecoveryMs': {
      local: [800, 400, 1200],
      ci: [800, 400, 1200],
    },
    'utility-problematic-files-isolated-postgres.firstOpenProblematicApiMs': {
      local: [1000, 200, 1200],
      ci: [170, 79, 249],
    },
    'utility-problematic-files-isolated-postgres.problematicReadyMs': {
      local: [500, 200, 700],
      ci: [450, 222, 672],
    },
    'utility-problematic-files-isolated-postgres.problematicCachedEnterMs': {
      local: [175, 200, 375],
      ci: [80, 47, 127],
    },
    'utility-problematic-files-isolated-postgres.problematicCachedExitMs': {
      local: [1000, 200, 1200],
      ci: [100, 47, 147],
    },
    'utility-problematic-files-isolated-postgres.problematicCachedReenterMs': {
      local: [1000, 200, 1200],
      ci: [130, 53, 183],
    },
    'playback-start.maximumStartMs': {
      local: [900, 200, 1100],
      ci: [780, 382, 1162],
    },
    'app-open-all-artists.visibleUiReadyMs': {
      local: [2100, 400, 2500],
      ci: [950, 468, 1418],
    },
    'search-browse.searchBrowseReadyMs': {
      local: [800, 400, 1200],
      ci: [480, 230, 710],
    },
    'artist-family.treeNealSelectionMs': {
      local: [100, 200, 300],
      ci: [100, 56, 156],
    },
    'all-artists-local-managed-chrome.selectedArtistSelectionMs': {
      local: [100, 200, 300],
      ci: [100, 59, 159],
    },
    'all-artists.startupPreviewSidebarMs': {
      local: [800, 400, 1200],
      ci: [680, 327, 1007],
    },
    'all-artists-local-managed-chrome.startupFullSidebarMs': {
      local: [800, 400, 1200],
      ci: [110, 45, 155],
    },
    'all-artists-local-managed-chrome.startupFullAllArtistsCountMs': {
      local: [800, 400, 1200],
      ci: [110, 46, 156],
    },
    'selected-artist.selectedArtistApiMs': {
      local: [800, 400, 1200],
      ci: [430, 209, 639],
    },
    'selected-artist.coldSelectedGalleryMs': {
      local: [1100, 400, 1500],
      ci: [1100, 400, 1500],
    },
    'selected-artist.albumDetailsOpenMs': {
      local: [800, 400, 1200],
      ci: [710, 345, 1055],
    },
    'selected-artist.tagEditorFocusMs': {
      local: [600, 300, 900],
      ci: [160, 77, 237],
    },
    'selected-artist.tagEditorTypingMs': {
      local: [600, 300, 900],
      ci: [380, 187, 567],
    },
    'selected-artist.tagEditorCancelMs': {
      local: [600, 300, 900],
      ci: [95, 48, 143],
    },
    'selected-artist.notificationDrawerOpenMs': {
      local: [500, 300, 800],
      ci: [170, 73, 243],
    },
    'selected-artist.notificationDrawerCloseMs': {
      local: [500, 300, 800],
      ci: [310, 147, 457],
    },
    'selected-artist.galleryReturnMs': {
      local: [800, 400, 1200],
      ci: [480, 230, 710],
    },
    // P9-PERFTEST-004: selected-artist's own ids, thresholds identical to the all-artists ids it borrowed.
    'selected-artist.coldHomeMs': {
      local: [800, 400, 1200],
      ci: [800, 400, 1200],
    },
    'selected-artist.albumDetailsCloseMs': {
      local: [100, 200, 300],
      ci: [100, 200, 300],
    },
    'notification-history.drawerOpenMs': {
      local: [500, 200, 700],
      ci: [500, 200, 700],
    },
    'notification-history.paginationMs': {
      local: [500, 200, 700],
      ci: [320, 154, 474],
    },
    'notification-history.searchGalleryReadyMs': {
      local: [800, 400, 1200],
      ci: [400, 187, 587],
    },
    'notification-history.treeGalleryReadyMs': {
      local: [800, 400, 1200],
      ci: [240, 108, 348],
    },
    'notification-history.coverLookupModalReadyMs': {
      local: [1000, 400, 1400],
      ci: [1000, 400, 1400],
    },
    'notification-history.galleryCoverLookupModalReadyMs': {
      local: [1000, 400, 1400],
      ci: [1000, 400, 1400],
    },
    'notification-history.galleryScrollMs': {
      local: [800, 400, 1200],
      ci: [220, 110, 330],
    },
    'loose-tracks-open.libraryWideOpenMs': {
      local: [1600, 400, 2000],
      ci: [510, 246, 756],
    },
    'loose-tracks-open.libraryWideReopenMs': {
      local: [450, 200, 650],
      ci: [360, 170, 530],
    },
    'loose-tracks-open.artistOpenMs': {
      local: [350, 200, 550],
      ci: [260, 120, 380],
    },
    'loose-tracks-open.artistPhoneOpenMs': {
      local: [300, 200, 500],
      ci: [230, 109, 339],
    },
    'search-during-scan.idleSearchMs': {
      local: [550, 200, 750],
      ci: [500, 247, 747],
    },
    'search-during-scan.scanSearchMs': {
      local: [550, 200, 750],
      ci: [550, 200, 750],
    },
    // The owner's during-scan search budget (12-01): an exact artist search during a full rescan.
    'search-during-scan.scanArtistSearchMs': {
      local: [1000, 400, 1400],
      ci: [920, 459, 1379],
    },
    // A trivial read during each step of a scan in the server's own process: 1.5 times the largest of six runs with
    // the cure, and at least 50 ms above it for the slowest read. The middle and the 95th percentile get no such
    // room: one slow read moves neither. The publication is sampled in its first 20 s. Its median rests on both runner
    // models measured, AMD EPYC 9V45 and 7763: 1.5 times 26 ms, from the slower 7763. Its 282 and 958 come from three
    // runs on the 9V45 and held on the 7763. They hold two known waits: one of 580 to 640 ms a scan, 6 to 7 s after
    // the grouping, and those of 200 to 320 ms while a gallery is published again. When these are cured, both come
    // down.
    'search-during-scan.loadPressP50Ms': {
      local: [50, 200, 250],
      ci: [20, 9, 29],
    },
    'search-during-scan.loadPressP95Ms': {
      local: [80, 200, 280],
      ci: [50, 22, 72],
    },
    'search-during-scan.loadPressMaxMs': {
      local: [250, 200, 450],
      ci: [75, 36, 111],
    },
    'search-during-scan.groupingPressP50Ms': {
      local: [60, 200, 260],
      ci: [40, 16, 56],
    },
    'search-during-scan.groupingPressP95Ms': {
      local: [80, 200, 280],
      ci: [55, 23, 78],
    },
    'search-during-scan.groupingPressMaxMs': {
      local: [350, 200, 550],
      ci: [320, 159, 479],
    },
    'search-during-scan.publicationPressP50Ms': {
      local: [50, 200, 250],
      ci: [26, 13, 39],
    },
    'search-during-scan.publicationPressP95Ms': {
      local: [200, 200, 400],
      ci: [190, 92, 282],
    },
    'search-during-scan.publicationPressMaxMs': {
      local: [760, 200, 960],
      ci: [640, 318, 958],
    },
    'presses-during-scan-worker.pressP50Ms': {
      local: [50, 200, 250],
      ci: [16, 8, 24],
    },
    'root-album-browse.rootAlbumBrowseApiMs': {
      local: [6000, 400, 6400],
      ci: [1000, 494, 1494],
    },
    'scan-cached.startupReadyMs': {
      local: [3500, 400, 3900],
      ci: [2200, 1088, 3288],
    },
    'scan-add-album.uiUpdatedMs': {
      local: [40000, 400, 40400],
      ci: [6150, 3056, 9206],
    },
    // Owner-approved 2026-11-29: the cold first start after a deploy (FTC-GALLERY-STARTUP-008P).
    'cold-start.firstPageReadyMs': {
      local: [3000, 400, 3400],
      ci: [3000, 400, 3400],
    },
  };

  for (const [metricId, contracts] of Object.entries(approved)) {
    for (const [contractName, [targetMaximum, graceMs, hardCeiling]] of Object.entries(contracts)) {
      assert.deepEqual(resolveTimingBudget(metricId, contractName, contract), {
        contractName,
        metricId,
        targetMaximum,
        graceMs,
        hardCeiling,
      });
    }
  }

  assert.deepEqual(
    resolveTimingBudget('search-all-artists.allArtistsSelectionMs', 'local', contract),
    {
      contractName: 'local',
      metricId: 'search-all-artists.allArtistsSelectionMs',
      targetMaximum: 100,
      graceMs: 200,
      hardCeiling: 300,
    },
  );
  assert.deepEqual(
    resolveTimingBudget('search-all-artists.allArtistsSelectionMs', 'ci', contract),
    {
      contractName: 'ci',
      metricId: 'search-all-artists.allArtistsSelectionMs',
      targetMaximum: 100,
      graceMs: 88,
      hardCeiling: 188,
    },
  );
});

test('every checked-in timing metric declares explicit local and CI contracts', () => {
  const {
    listRequiredPerformanceTimingMetricIds,
    loadPerformanceTimesContract,
    resolveTimingBudget,
  } = loadAuthority();
  const contract = loadPerformanceTimesContract();
  const requiredMetricIds = listRequiredPerformanceTimingMetricIds();

  assert.ok(Object.keys(contract).length > 6, 'the authority must cover all timing metrics, not only overrides');
  assert.ok(requiredMetricIds.length > 19, 'the required inventory must cover timing metrics across the 21 targets');
  assert.equal(new Set(requiredMetricIds).size, requiredMetricIds.length, 'required timing metric ids must be unique');
  assert.deepEqual(
    Object.keys(contract).sort(),
    [...requiredMetricIds].sort(),
    'the central registry must contain every and only the timing metrics used by performance targets',
  );
  for (const [metricId, entry] of Object.entries(contract)) {
    assert.ok(entry.local, `${metricId} is missing local timing values`);
    assert.ok(entry.ci, `${metricId} is missing CI timing values`);
    assert.doesNotThrow(() => resolveTimingBudget(metricId, 'local', contract), metricId);
    assert.doesNotThrow(() => resolveTimingBudget(metricId, 'ci', contract), metricId);
  }
});

// The "ci" budgets follow the recorded maxima (tests/js/performance-recorded-maxima.test.js), so they sit at or
// under the "local" ones. Only an owner-approved environment-specific metric may allow CI more than local.
test('CI allows more than local only for owner-approved environment-specific metrics', () => {
  const { loadPerformanceTimesContract } = loadAuthority();
  const contract = loadPerformanceTimesContract();
  const looserMetricIds = Object.entries(contract)
    .filter(([_metricId, entry]) => entry.ci.targetMs > entry.local.targetMs
      || entry.ci.hardCeilingMs > entry.local.hardCeilingMs)
    .map(([metricId]) => metricId)
    .sort();

  assert.deepEqual(looserMetricIds, ['playback-start.maximumStartMs']);
});

// Rule 69: a target below 1000 ms gets 200 ms grace, so its hard ceiling is the target plus 200 ms. The "ci"
// budget of a measure is at most that, lowered to its recorded maximum.
test('sub-second Edit Tags and search jump-scroll budgets use the 200 ms grace band, and CI never more', () => {
  const contract = JSON.parse(fs.readFileSync(path.join(repoRoot, 'tests', 'ci', 'performance-times.json'), 'utf8'));
  for (const [metricId, targetMs] of [
    ['edit-tags-split-merge.tagEditorOpenMs', 640],
    ['edit-tags-split-merge.albumSearchVisibleMs', 360],
    ['edit-tags-api-consecutive.statusProbeMs', 280],
    ['search-all-artists-local-managed-chrome.jumpScrollSettledMs', 550],
  ]) {
    assert.deepEqual(contract[metricId].local, { targetMs, graceMs: 200, hardCeilingMs: targetMs + 200 }, metricId);
    assert.ok(contract[metricId].ci.targetMs <= targetMs, `${metricId}.ci target`);
    assert.ok(contract[metricId].ci.hardCeilingMs <= targetMs + 200, `${metricId}.ci ceiling`);
  }
});
