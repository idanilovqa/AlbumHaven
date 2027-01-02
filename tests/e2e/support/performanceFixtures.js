import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { expect } from '../helpers/clockExpect.js';
import { takeEndedClocks } from '../helpers/clockScope.js';
import { test as base } from './baseFixtures.js';
import { trackReferencesForPaths } from '../helpers/trackReferences.js';
import { loadSyntheticSearchInventory } from '../helpers/syntheticSearchInventory.js';
import {
  evaluateTimingBudget, expectTimingBudget, performanceTimingBudget, selectedPerformanceContractName,
} from '../helpers/timingBudget.js';
import { buildPerformanceAttemptTerminalEvidence } from '../helpers/performanceAttemptTerminalEvidence.js';
import { drainClockDisturbances, noteTimingCheckpoint, resetClockDisturbances } from '../helpers/interactionDisturbance.js';

import {
  createPerformanceCheckpointRecorder,
  createScanStatusSampler,
  formatMegabytes,
  sampleMemoryPoint,
  samplePeakMemory,
  summarizePeakMemory,
} from '../helpers/index.js';

const require = createRequire(import.meta.url);
const { describeQuarantine, listQuarantinedCases } = require('../../../scripts/ci/performance-quarantine.cjs');

const REPOSITORY_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..');
const QUARANTINED_CASES = listQuarantinedCases();

function findQuarantinedCase(testInfo) {
  const testPath = path.relative(REPOSITORY_ROOT, testInfo.file).split(path.sep).join('/');
  const caseTitle = testInfo.titlePath.slice(1).join(' › ');
  return QUARANTINED_CASES.find((entry) => entry.test === testPath && entry.case === caseTitle) || null;
}

function buildIdleMemoryBudgetSummary({
  fixture,
  scrolledIdleSamples,
  detailRuns,
}) {
  const allSamples = [
    ...scrolledIdleSamples.map((sample) => ({ phase: 'scrolled-gallery-idle', ...sample })),
    ...detailRuns.flatMap((run, runIndex) => run.samples.map((sample) => ({
      phase: `after-album-detail-${runIndex + 1}`,
      visibleAlbumButtonIndex: run.visibleAlbumButtonIndex,
      ...sample,
    }))),
  ];

  const peakBytes = Math.max(...allSamples.map((sample) => Number(sample.bytes || 0)));
  const driftBytes = Number(allSamples.at(-1)?.bytes || 0) - Number(scrolledIdleSamples[0]?.bytes || 0);
  const sourceSet = [...new Set(allSamples.map((sample) => sample.source))].join(', ');
  const expectedPeakBytes = fixture.maxIdleMemoryMb * 1024 * 1024;
  const expectedDriftBytes = fixture.maxIdleDriftMb * 1024 * 1024;

  console.log(
    `[idle-memory] peak expected <= ${fixture.maxIdleMemoryMb} MB, actual ${formatMegabytes(peakBytes)} (${peakBytes} bytes), source=${sourceSet}`,
  );
  console.log(
    `[idle-memory] drift expected <= ${fixture.maxIdleDriftMb} MB, actual ${formatMegabytes(driftBytes)} (${driftBytes} bytes)`,
  );

  return {
    allSamples,
    peakBytes,
    driftBytes,
    sourceSet,
    expectedPeakBytes,
    expectedDriftBytes,
  };
}

function buildIdleMemoryObservedSummary({
  scrolledIdleSamples,
  detailRuns,
}) {
  const allSamples = [
    ...scrolledIdleSamples.map((sample) => ({ phase: 'scrolled-gallery-idle', ...sample })),
    ...detailRuns.flatMap((run, runIndex) => run.samples.map((sample) => ({
      phase: `after-album-detail-${runIndex + 1}`,
      visibleAlbumButtonIndex: run.visibleAlbumButtonIndex,
      ...sample,
    }))),
  ];

  return {
    allSamples,
    peakBytes: Math.max(0, ...allSamples.map((sample) => Number(sample.bytes || 0))),
    driftBytes: Number(allSamples.at(-1)?.bytes || 0) - Number(scrolledIdleSamples[0]?.bytes || 0),
    sourceSet: [...new Set(allSamples.map((sample) => sample.source))].join(', '),
    expectedPeakBytes: null,
    expectedDriftBytes: null,
  };
}

function createCheckpoint({
  key,
  label,
  timingMs = null,
  memoryBytes = null,
  memorySource = null,
  valueText = '',
  details = null,
  recordedAt = null,
}) {
  return {
    key,
    label,
    timingMs: timingMs === null ? null : Number(timingMs),
    memoryBytes: memoryBytes === null ? null : Number(memoryBytes),
    memorySource: memorySource || null,
    valueText: valueText || '',
    details: details || null,
    recordedAt: recordedAt || new Date().toISOString(),
  };
}

function buildIdleMemoryCheckpoints(scrolledIdleSamples, detailRuns) {
  const checkpoints = [];

  for (const [sampleIndex, sample] of scrolledIdleSamples.entries()) {
    checkpoints.push(createCheckpoint({
      key: `scrolled-gallery-idle-${sampleIndex + 1}`,
      label: `Scrolled gallery idle sample ${sampleIndex + 1}`,
      memoryBytes: sample.bytes,
      memorySource: sample.source,
      recordedAt: sample.recordedAt,
    }));
  }

  for (const [runIndex, detailRun] of detailRuns.entries()) {
    for (const [sampleIndex, sample] of detailRun.samples.entries()) {
      checkpoints.push(createCheckpoint({
        key: `detail-run-${runIndex + 1}-sample-${sampleIndex + 1}`,
        label: `Album detail ${runIndex + 1} idle sample ${sampleIndex + 1}`,
        memoryBytes: sample.bytes,
        memorySource: sample.source,
        recordedAt: sample.recordedAt,
        details: {
          visibleAlbumButtonIndex: detailRun.visibleAlbumButtonIndex,
        },
      }));
    }
  }

  return checkpoints;
}

function buildIdleMemorySummaryCards({ fixture, summary }) {
  const peakBudgetNote = fixture
    ? `Budget <= ${fixture.maxIdleMemoryMb.toFixed(1)} MB`
    : 'Budget unavailable';
  const driftBudgetNote = fixture
    ? `Budget <= ${fixture.maxIdleDriftMb.toFixed(1)} MB`
    : 'Budget unavailable';

  return [
    {
      label: 'Peak Idle Memory',
      value: formatMegabytes(summary.peakBytes),
      note: peakBudgetNote,
    },
    {
      label: 'Idle Drift',
      value: formatMegabytes(summary.driftBytes),
      note: driftBudgetNote,
    },
    {
      label: 'Memory Samples',
      value: String(summary.allSamples.length),
      note: summary.sourceSet || 'No source',
    },
  ];
}

function buildSyntheticPerformanceSummaryCards(checkpoints, metricsPayload) {
  const peakMemoryBytes = checkpoints.reduce(
    (maxValue, checkpoint) => Math.max(maxValue, Number(checkpoint.memoryBytes || 0)),
    0,
  );
  const startupMs = Number(
    metricsPayload?.startupSidebarHydration?.coversMs
    ?? metricsPayload?.startupVisibleCoversMs
    ?? 0,
  );
  const returnMs = Number(
    metricsPayload?.allArtistsCoversMs
    ?? metricsPayload?.allArtistsReturn?.coversMs
    ?? 0,
  );
  const modalOpenMs = Number(
    metricsPayload?.albumDetailsOpenMs
    ?? metricsPayload?.albumDetails?.openMs
    ?? 0,
  );

  return [
    {
      label: 'Startup Covers Ready',
      value: `${Math.round(startupMs)} ms`,
      note: 'Initial All Artists visible covers',
    },
    {
      label: 'Return Covers Ready',
      value: `${Math.round(returnMs)} ms`,
      note: 'After the artist round-trip',
    },
    {
      label: 'Peak Idle Memory',
      value: formatMegabytes(peakMemoryBytes),
      note: `${checkpoints.filter((checkpoint) => checkpoint.memoryBytes !== null).length} memory checkpoints`,
    },
    {
      label: 'Album Details Open',
      value: `${Math.round(modalOpenMs)} ms`,
      note: 'Visible album modal open latency',
    },
  ];
}

function buildArtistFamilyLocalSummaryCards(checkpoints, metricsPayload) {
  const peakMemoryBytes = checkpoints.reduce(
    (maxValue, checkpoint) => Math.max(maxValue, Number(checkpoint.memoryBytes || 0)),
    0,
  );
  return [
    {
      label: 'Search Gallery Ready',
      value: `${Math.round(Number(metricsPayload?.searchGalleryReadyMs || 0))} ms`,
      note: 'Neal Morse auto-selection family view',
    },
    {
      label: 'Cosmic Tree Ready',
      value: `${Math.round(Number(metricsPayload?.treeCosmicGalleryReadyMs || 0))} ms`,
      note: 'Filtered-tree switch to Cosmic Cathedral',
    },
    {
      label: 'Clear Search Ready',
      value: `${Math.round(Number(metricsPayload?.clearSearchReadyMs || 0))} ms`,
      note: 'Full tree restored with Neal Morse still selected',
    },
    {
      label: 'Peak Idle Memory',
      value: formatMegabytes(peakMemoryBytes),
      note: `${checkpoints.filter((checkpoint) => checkpoint.memoryBytes !== null).length} memory checkpoints`,
    },
  ];
}

function buildSearchAllArtistsLocalSummaryCards(checkpoints, metricsPayload) {
  const peakMemoryBytes = checkpoints.reduce(
    (maxValue, checkpoint) => Math.max(maxValue, Number(checkpoint.memoryBytes || 0)),
    0,
  );
  return [
    {
      label: 'Search Auto-Select',
      value: `${Math.round(Number(metricsPayload?.searchAutoSelectionMs || 0))} ms`,
      note: 'Filtered tree selected Ария',
    },
    {
      label: 'All Artists Ready',
      value: `${Math.round(Number(metricsPayload?.allArtistsGalleryReadyMs || 0))} ms`,
      note: 'Search-scoped broad gallery ready',
    },
    {
      label: 'БИ-2 Gallery Ready',
      value: `${Math.round(Number(metricsPayload?.bi2GalleryReadyMs || 0))} ms`,
      note: 'Filtered tree follow-up selection',
    },
    {
      label: 'Peak Idle Memory',
      value: formatMegabytes(peakMemoryBytes),
      note: `${checkpoints.filter((checkpoint) => checkpoint.memoryBytes !== null).length} memory checkpoints`,
    },
  ];
}

function buildUtilityProblematicFilesLocalSummaryCards(checkpoints, metricsPayload) {
  const peakMemoryBytes = checkpoints.reduce(
    (maxValue, checkpoint) => Math.max(maxValue, Number(checkpoint.memoryBytes || 0)),
    0,
  );
  return [
    {
      label: 'Problematic Files Ready',
      value: `${Math.round(Number(metricsPayload?.problematicReadyMs || 0))} ms`,
      note: Number(metricsPayload?.problematicReadyMs || 0) > 1000
        ? 'Grace used: above 1000 ms target; 1200 ms hard ceiling'
        : 'Target met: at or below 1000 ms; 1200 ms hard ceiling',
    },
    {
      label: 'Search Ready',
      value: `${Math.round(Number(metricsPayload?.searchReadyMs || 0))} ms`,
      note: `Representative token: ${metricsPayload?.searchToken || 'n/a'}`,
    },
    {
      label: 'Slowest Problem Filter',
      value: `${Math.round(Number(metricsPayload?.longestProblemFilterMs || 0))} ms`,
      note: `${Number(metricsPayload?.problemFilterCount || 0)} problem types checked`,
    },
    {
      label: 'Peak Idle Memory',
      value: formatMegabytes(peakMemoryBytes),
      note: `${checkpoints.filter((checkpoint) => checkpoint.memoryBytes !== null).length} memory checkpoints`,
    },
  ];
}

function buildUtilityRulesLocalSummaryCards(checkpoints, metricsPayload) {
  const peakMemoryBytes = checkpoints.reduce(
    (maxValue, checkpoint) => Math.max(maxValue, Number(checkpoint.memoryBytes || 0)),
    0,
  );
  const secondaryTabTimings = [
    Number(metricsPayload?.loopsReadyMs || 0),
    Number(metricsPayload?.logHistoryReadyMs || 0),
    Number(metricsPayload?.integrationsReadyMs || 0),
    Number(metricsPayload?.appearanceReadyMs || 0),
  ].filter((value) => value > 0);
  return [
    {
      label: 'Rules Ready',
      value: `${Math.round(Number(metricsPayload?.rulesReadyMs || 0))} ms`,
      note: 'Settings open through Rules detail-ready state',
    },
    {
      label: 'Slowest Secondary Tab',
      value: `${Math.round(Math.max(0, ...secondaryTabTimings))} ms`,
      note: `${Number(metricsPayload?.validatedTabCount || 0)} utility tabs checked`,
    },
    {
      label: 'Peak Idle Memory',
      value: formatMegabytes(peakMemoryBytes),
      note: `${checkpoints.filter((checkpoint) => checkpoint.memoryBytes !== null).length} memory checkpoints`,
    },
    {
      label: 'Rules Count',
      value: String(Number(metricsPayload?.rulesCount || 0)),
      note: 'Rule rows visible in the sidebar',
    },
  ];
}

function buildSelectedArtistFocusedLocalSummaryCards(_checkpoints, metricsPayload) {
  return [
    {
      label: 'Artist UI Ready',
      value: `${Math.round(Number(metricsPayload?.selectedArtistApiMs || 0))} ms`,
      note: 'Visible sidebar selection into artist gallery',
    },
    {
      label: 'Selected Artist',
      value: String(metricsPayload?.selectedArtist || 'unknown'),
      note: 'library_browse rows',
    },
    {
      label: 'Albums',
      value: String(Number(metricsPayload?.albumCount || 0)),
      note: `${Number(metricsPayload?.trackPathCount || 0)} playable track paths`,
    },
    {
      label: 'Source',
      value: String(metricsPayload?.viewDataSource || 'unknown'),
      note: String(metricsPayload?.persistenceBackend || 'unknown'),
    },
  ];
}

function buildCoverLookupLocalSummaryCards(_checkpoints, metricsPayload) {
  return [
    {
      label: 'Modal Visible',
      value: `${Math.round(Number(metricsPayload?.modalVisibleMs || 0))} ms`,
      note: 'Album Details action to interactive Cover Lookup modal',
    },
    {
      label: 'Candidate Ready',
      value: `${Math.round(Number(metricsPayload?.candidateReadyMs || 0))} ms`,
      note: 'Cover Lookup action to decoded provider candidate',
    },
    {
      label: 'Selection Feedback',
      value: `${Math.round(Number(metricsPayload?.candidateSelectionMs || 0))} ms`,
      note: String(metricsPayload?.selectedCandidateSource || 'unknown source'),
    },
    {
      label: 'Save Accepted',
      value: `${Math.round(Number(metricsPayload?.saveAcceptedMs || 0))} ms`,
      note: 'Save action to accepted response and closed modal',
    },
    {
      label: 'Reopen After Save',
      value: `${Math.round(Number(metricsPayload?.reopenAfterSaveMs || 0))} ms`,
      note: 'Cover Lookup action after a save to its loaded gallery',
    },
    {
      label: 'Local Cards Shown',
      value: `${Math.round(Number(metricsPayload?.localCardsShownMs || 0))} ms`,
      note: 'Cover Lookup action to every LOCAL card, or the empty state',
    },
    {
      label: 'Projection Pending Windows',
      value: (metricsPayload?.projectionPendingWindows || [])
        .map(({ durationMs }) => `${Math.round(Number(durationMs))} ms`).join(', ') || 'none',
      note: `First post-ready pending to success per scope; ${
        Number(metricsPayload?.projectionPendingPreReadyCount || 0)} pending before readiness`,
    },
    {
      label: 'Reopen Cards Shown',
      value: `${Math.round(Number(metricsPayload?.reopenAllCardsShownMs || 0))} ms`,
      note: 'Reopening after Save to every LOCAL and REMOTE card',
    },
  ];
}

// A case that publishes only the timings it judges: one card a judged timing, as the case labelled it.
function buildJudgedTimingSummaryCards(checkpoints) {
  return checkpoints.map((checkpoint) => ({
    label: checkpoint.label,
    value: Number.isFinite(checkpoint.timingMs) ? `${Math.round(checkpoint.timingMs)} ms` : 'Not recorded',
    note: '',
  }));
}

function buildNotificationHistoryLocalSummaryCards(_checkpoints, metricsPayload) {
  return [
    ['Drawer Open', metricsPayload?.drawerOpenMs, 'First 50-row page'],
    ['Slowest Page', metricsPayload?.paginationMaximumMs, 'Cursor pagination maximum'],
    ['Post-History Search', metricsPayload?.searchGalleryReadyMs, 'Search and decoded gallery'],
    ['Post-History Tree', metricsPayload?.treeGalleryReadyMs, 'Direct Artist Tree selection'],
    ['Notification Cover Lookup', metricsPayload?.coverLookupModalReadyMs, 'Correct task modal'],
    ['Gallery Cover Lookup', metricsPayload?.galleryCoverLookupModalReadyMs, 'Album Details after the history'],
    ['Post-History Gallery Scroll', metricsPayload?.galleryScrollMs, 'Native wheel response'],
  ].map(([label, timingMs, note]) => ({
    label,
    value: Number.isFinite(timingMs) ? `${Math.round(timingMs)} ms` : 'Not recorded',
    note,
  }));
}

function buildEditTagsPostEditSummaryCards(_checkpoints, metricsPayload) {
  return [
    ['Slowest Editor Open', metricsPayload?.tagEditorOpenMs, 'Maximum across four Edit Tags opens'],
    ['Search Gallery', metricsPayload?.searchGalleryReadyMs, 'Post-edit exact-artist search'],
    ['Tree Highlight', metricsPayload?.treeHighlightMs, 'Post-edit Artist Tree selection'],
    ['Tree Gallery', metricsPayload?.treeGalleryReadyMs, 'Selected-artist visible gallery'],
    ['Album Details', metricsPayload?.albumDetailsOpenMs, 'Selected album track table'],
    ['Artist Jump', metricsPayload?.artistJumpAlignedMs, 'Root gallery direct jump'],
    ['Root Pagination', metricsPayload?.rootContinuationCommittedMs, 'Next page committed'],
  ].map(([label, timingMs, note]) => ({
    label,
    value: Number.isFinite(timingMs) ? `${Math.round(timingMs)} ms` : 'Not recorded',
    note,
  }));
}

function buildTimingSummaryCards(metricsPayload, cards) {
  return cards.map(([label, key, note]) => ({
    label,
    value: Number.isFinite(metricsPayload?.[key]) ? `${Math.round(metricsPayload[key])} ms` : 'Not recorded',
    note,
  }));
}

function buildEditTagsSplitMergeSummaryCards(_checkpoints, metricsPayload) {
  return buildTimingSummaryCards(metricsPayload, [
    ['Slowest Split Save', 'splitSaveMs', 'Click to terminal success, five cycles'],
    ['Slowest Merge Save', 'mergeSaveMs', 'Click to terminal success, five cycles'],
    ['Slowest Cards Ready', 'cardsReadyMs', 'Click to both album cards with exact track counts'],
    ['Slowest Album Details', 'albumDetailsOpenMs', 'Card to loaded track table'],
    ['Slowest Editor Open', 'tagEditorOpenMs', 'Edit Tags opened with every track'],
    ['Unrelated Search', 'unrelatedSearchGalleryReadyMs', 'Exact artist search between saves'],
    ['Album Search', 'albumSearchVisibleMs', 'Album search to the restored ten-track card'],
  ]);
}

function buildEditTagsApiConsecutiveSummaryCards(_checkpoints, metricsPayload) {
  return buildTimingSummaryCards(metricsPayload, [
    ['Slowest HTTP 200', 'acceptedMs', 'POST /utilities/edit-tags answered'],
    ['Slowest Completed Save', 'completedMs', 'POST to completed save task'],
    ['Slowest Browse Consistency', 'browseConsistentMs', 'POST to edit visible in browse payloads'],
    ['Slowest /status', 'statusProbeMs', 'Between and after saves'],
    ['Slowest Concurrent /status', 'concurrentStatusProbeMs', 'While a save was in flight'],
  ]);
}

function buildColdStartSummaryCards(_checkpoints, metricsPayload) {
  return buildTimingSummaryCards(metricsPayload, [
    ['First Page Ready', 'firstPageReadyMs', 'Navigation to the first artist open, on the first start after a deploy'],
    ['Gallery Populated', 'galleryPopulatedMs', 'Navigation to All Artists sections with a decoded cover'],
    ['First Artist Open', 'firstArtistOpenMs', 'First tree artist click to its gallery'],
    ['HTML Response', 'htmlResponseMs', 'Document response end'],
  ]);
}

function buildLooseTracksOpenSummaryCards(_checkpoints, metricsPayload) {
  return buildTimingSummaryCards(metricsPayload, [
    ['Library-wide Open', 'libraryWideOpenMs', 'Click to the track count and first rows'],
    ['Library-wide Reopen', 'libraryWideReopenMs', 'Second open after leaving the page'],
    ['Artist Open', 'artistOpenMs', 'Non-album tracks to every row, desktop'],
    ['Artist Open On A Phone', 'artistPhoneOpenMs', 'Non-album tracks to every row, 390 px phone'],
  ]);
}

function buildSeriesTreeNavigationSummaryCards(_checkpoints, metricsPayload) {
  return buildTimingSummaryCards(metricsPayload, [
    ['Series Tree Open', 'treeOpenMs', 'View rail click to every tree row, the slower of cold and warm'],
    ['Series Gallery', 'seriesGalleryMs', 'Tree row click to the series name and its first card, the slowest of three opens'],
  ]);
}

function buildEditsQueueLongAlbumsSummaryCards(_checkpoints, metricsPayload) {
  return buildTimingSummaryCards(metricsPayload, [
    ['Edits Queue Usable', 'editsQueueUsableMs', 'Tab click to the first changes on screen, the slower of cold and warm'],
    ['Redo', 'editsQueueRedoMs', 'Redo click to the row in its new state, the slower of an applied and an approved change'],
    ['Settings Again', 'settingsReopenMs', 'Settings closed after a Redo and opened again until the changes are on screen'],
  ]);
}

function buildSearchDuringScanSummaryCards(_checkpoints, metricsPayload) {
  return buildTimingSummaryCards(metricsPayload, [
    ['Search Without A Scan', 'idleSearchMs', 'Enter to the first expected album'],
    ['Search During A Full Rescan', 'scanSearchMs', 'Enter to the first expected album'],
    ['Exact Artist Search During A Full Rescan', 'scanArtistSearchMs', 'Enter to the artist’s first album'],
    ['Trivial Read While The Library Loads, 95th Percentile', 'loadPressP95Ms', 'One signed-in read, from sending it to its complete answer'],
    ['Trivial Read While Albums Are Grouped, 95th Percentile', 'groupingPressP95Ms', 'One signed-in read, from sending it to its complete answer'],
    ['Trivial Read While The Scan Publishes, 95th Percentile', 'publicationPressP95Ms', 'One signed-in read, from sending it to its complete answer'],
  ]);
}

function buildPressesDuringScanWorkerSummaryCards(_checkpoints, metricsPayload) {
  return buildTimingSummaryCards(metricsPayload, [
    ['Trivial Read, 95th Percentile', 'pressP95Ms', 'One signed-in read during the scan, from sending it to its complete answer'],
    ['Trivial Read, Slowest', 'pressMaxMs', 'One signed-in read during the scan, from sending it to its complete answer'],
    ['Search During A Full Rescan', 'scanSearchMs', 'Enter to the first expected album'],
    ['Exact Artist Search During A Full Rescan', 'scanArtistSearchMs', 'Enter to the artist’s first album'],
  ]);
}

function buildAlbumTitleSearchSummaryCards(_checkpoints, metricsPayload) {
  return [{
    label: 'Album Visible',
    value: Number.isFinite(metricsPayload?.albumVisibleMs)
      ? `${Math.round(metricsPayload.albumVisibleMs)} ms`
      : 'Not recorded',
    note: String(metricsPayload?.album || 'Exact album-title search'),
  }];
}

function buildTrackTitleSearchSummaryCards(_checkpoints, metricsPayload) {
  return [
    ['Album Visible', metricsPayload?.albumVisibleMs, metricsPayload?.album],
    ['Matching Track', metricsPayload?.matchingTrackVisibleMs, metricsPayload?.track],
  ].map(([label, timingMs, note]) => ({
    label,
    value: Number.isFinite(timingMs) ? `${Math.round(timingMs)} ms` : 'Not recorded',
    note: String(note || ''),
  }));
}

function buildSearchBrowseFocusedLocalSummaryCards(_checkpoints, metricsPayload) {
  return [
    {
      label: 'Populated Search Ready',
      value: Number.isFinite(metricsPayload?.searchPopulatedReadyMs)
        ? `${Math.round(metricsPayload.searchPopulatedReadyMs)} ms`
        : 'Not recorded',
      note: 'Matching album and decoded visible covers',
    },
    {
      label: 'Search UI Ready',
      value: Number.isFinite(metricsPayload?.searchReadyMs)
        ? `${Math.round(metricsPayload.searchReadyMs)} ms`
        : 'Not recorded',
      note: 'Query commitment; populated readiness measured separately',
    },
    {
      label: 'Query',
      value: String(metricsPayload?.query || 'unknown'),
      note: 'Chosen from the sidebar',
    },
    {
      label: 'Direct Matches',
      value: String(Number(metricsPayload?.directMatchCount || 0)),
      note: `${Number(metricsPayload?.albumCount || 0)} albums returned`,
    },
    {
      label: 'Source',
      value: String(metricsPayload?.viewDataSource || 'unknown'),
      note: String(metricsPayload?.persistenceBackend || 'unknown'),
    },
  ];
}

function buildGallerySourceSwitchSummaryCards(_checkpoints, metricsPayload) {
  return [
    {
      label: 'Slowest Switch',
      value: `${Math.round(Number(metricsPayload?.maximumSelectionReadyMs || 0))} ms`,
      note: `${Number(metricsPayload?.sampleCount || 0)} switches from click to a ready gallery`,
    },
  ];
}

function buildRootAlbumBrowseFocusedLocalSummaryCards(_checkpoints, metricsPayload) {
  return [
    {
      label: 'Root Albums UI Ready',
      value: `${Math.round(Number(metricsPayload?.rootAlbumBrowseApiMs || 0))} ms`,
      note: 'Root open through All Artists sections and covers',
    },
    {
      label: 'Artist Groups',
      value: String(Number(metricsPayload?.artistGroupCount || 0)),
      note: `${Number(metricsPayload?.sidebarArtistCount || 0)} sidebar artists`,
    },
    {
      label: 'Albums',
      value: String(Number(metricsPayload?.albumCount || 0)),
      note: `${Number(metricsPayload?.flattenedAlbumCount || 0)} flattened albums`,
    },
    {
      label: 'Source',
      value: String(metricsPayload?.viewDataSource || 'unknown'),
      note: String(metricsPayload?.persistenceBackend || 'unknown'),
    },
  ];
}

function buildAppOpenAllArtistsFocusedLocalSummaryCards(_checkpoints, metricsPayload) {
  return [
    {
      label: 'Startup Root Hydration',
      value: String(Number(metricsPayload?.startupHydrationPayloadCount || 0)),
      note: 'Production empty-shell, fresh-preview, or full-view root payloads captured during app open',
    },
    {
      label: 'Visible UI Ready',
      value: `${Math.round(Number(metricsPayload?.visibleUiReadyMs || 0))} ms`,
      note: 'Sidebar, counts, sections, refresh, and covers',
    },
    {
      label: 'Artists',
      value: String(Number(metricsPayload?.artistCount || 0)),
      note: `${Number(metricsPayload?.sidebarArtistCount || 0)} sidebar artists`,
    },
    {
      label: 'Source',
      value: String(metricsPayload?.viewDataSource || 'unknown'),
      note: String(metricsPayload?.persistenceBackend || 'unknown'),
    },
  ];
}

function buildProblematicFilesFocusedLocalSummaryCards(_checkpoints, metricsPayload) {
  const measuredMs = metricsPayload?.problematicFilesApiMs;
  const recorded = typeof measuredMs === 'number' && Number.isFinite(measuredMs) && measuredMs >= 0;
  const readinessNotes = {
    'target-met': 'TARGET MET — at or below 1000 ms; 1200 ms hard ceiling',
    'grace-used': 'GRACE USED — above 1000 ms target; within 1200 ms hard ceiling',
    'hard-fail': 'HARD FAIL — exceeds 1200 ms hard ceiling or has invalid timing evidence',
  };
  return [
    {
      label: 'Problematic Files UI Ready',
      value: recorded ? `${Math.round(measuredMs)} ms` : 'Not recorded',
      note: recorded
        ? readinessNotes[metricsPayload?.readinessPerformanceStatus] || 'Timing classification not recorded'
        : 'Timing evidence not recorded',
    },
    {
      label: 'Problematic Items',
      value: String(Number(metricsPayload?.problematicItemCount || 0)),
      note: 'Utility projection rows',
    },
    {
      label: 'Detail Loaded Rows',
      value: String(Number(metricsPayload?.detailLoadedCount || 0)),
      note: 'List rows with detail state',
    },
    {
      label: 'Source',
      value: String(metricsPayload?.viewDataSource || 'unknown'),
      note: String(metricsPayload?.persistenceBackend || 'unknown'),
    },
  ];
}

function buildProblematicFilesSearchLocalSummaryCards(_checkpoints, metricsPayload) {
  const card = (label, valueMs, note) => ({
    label, note, value: Number.isFinite(valueMs) ? `${Math.round(valueMs)} ms` : 'Not recorded',
  });
  return [
    card('Slowest Search', metricsPayload?.slowestSearchMs, 'Of the searches the case ran'),
    card('Slowest Return From Rules', metricsPayload?.slowestReenterMs, 'Of its rounds from Rules to Problematic Files'),
  ];
}

function buildScanColdSummaryCards(checkpoints, metricsPayload) {
  const peakMemoryBytes = checkpoints.reduce(
    (maxValue, checkpoint) => Math.max(maxValue, Number(checkpoint.memoryBytes || 0)),
    0,
  );
  return [
    {
      label: 'Scan Start',
      value: `${Math.round(Number(metricsPayload?.sampleMetrics?.scanStartMs || 0))} ms`,
      note: 'First active scan state after cold open',
    },
    {
      label: '500 Folders',
      value: `${Math.round(Number(metricsPayload?.sampleMetrics?.folders500Ms || 0))} ms`,
      note: 'First server sample at or above 500 album folders',
    },
    {
      label: 'Scan Complete',
      value: `${Math.round(Number(metricsPayload?.sampleMetrics?.scanCompletedMs || 0))} ms`,
      note: 'Cold scan completion threshold',
    },
    {
      label: 'Browse Peak Memory',
      value: formatMegabytes(peakMemoryBytes),
      note: `${checkpoints.filter((checkpoint) => checkpoint.memoryBytes !== null).length} memory checkpoints`,
    },
  ];
}

function buildScanCachedSummaryCards(checkpoints, metricsPayload) {
  const peakMemoryBytes = checkpoints.reduce(
    (maxValue, checkpoint) => Math.max(maxValue, Number(checkpoint.memoryBytes || 0)),
    0,
  );
  return [
    {
      label: 'Startup Ready',
      value: `${Math.round(Number(metricsPayload?.startupReadyMs || 0))} ms`,
      note: 'Cached isolated startup to browse-ready state',
    },
    {
      label: 'Visible Scan',
      value: metricsPayload?.visibleScanTriggered ? 'Yes' : 'No',
      note: 'Unchanged cache should stay idle or near-idle',
    },
    {
      label: 'Peak Idle Memory',
      value: formatMegabytes(peakMemoryBytes),
      note: `${checkpoints.filter((checkpoint) => checkpoint.memoryBytes !== null).length} memory checkpoints`,
    },
  ];
}

function buildScanIncrementalSummaryCards(checkpoints, metricsPayload, label) {
  const peakMemoryBytes = checkpoints.reduce(
    (maxValue, checkpoint) => Math.max(maxValue, Number(checkpoint.memoryBytes || 0)),
    0,
  );
  return [
    {
      label: 'Scan Start',
      value: `${Math.round(Number(metricsPayload?.sampleMetrics?.scanStartMs || 0))} ms`,
      note: `${label} incremental scan start`,
    },
    {
      label: 'UI Updated',
      value: `${Math.round(Number(metricsPayload?.uiUpdatedMs || 0))} ms`,
      note: `${label} visible on the UI`,
    },
    {
      label: 'Scan Complete',
      value: `${Math.round(Number(metricsPayload?.sampleMetrics?.scanCompletedMs || 0))} ms`,
      note: `${label} incremental scan completion`,
    },
    {
      label: 'Peak Idle Memory',
      value: formatMegabytes(peakMemoryBytes),
      note: `${checkpoints.filter((checkpoint) => checkpoint.memoryBytes !== null).length} memory checkpoints`,
    },
  ];
}

// config.reportedTimings: [metricId, source, label] of each time the case reports anyway and judges nowhere else. The
// source is its key in the metrics payload or its checkpoint's; as the case completes, the slowest value under it is
// judged softly by the metric's budget and becomes a row. A value that is missing then fails.
async function useSyntheticPerformanceReportFixture({ page, performanceReport }, use, config) {
  const recorder = createPerformanceCheckpointRecorder(config.runLabel);
  let metricsPayload = null;
  const terminalTimingOutcomes = [];
  const reportedTimings = config.reportedTimings || [];
  // What a case notes the moment it measures, before a hard judgement that may end it: one row a measure.
  const measuredTimings = new Map();
  let contractComplete = false;
  const timingRow = ({ metricId, key, outcome }) => ({
    key, metricId, contractName: outcome.contractName,
    units: 'ms', actual: outcome.actualMs, targetMaximum: outcome.targetMaximum,
    graceMs: outcome.graceMs, hardCeiling: outcome.hardCeiling,
  });

  await use({
    get checkpoints() {
      return recorder.checkpoints;
    },
    async recordTimingCheckpoint({ key, label, timingMs, details = null }) {
      noteTimingCheckpoint(key, timingMs);
      const memorySample = await sampleMemoryPoint(page);
      return recorder.recordTimingCheckpoint({
        key,
        label,
        timingMs,
        memorySample,
        details,
      });
    },
    async recordPeakMemoryCheckpoint({
      key,
      label,
      details = null,
      sampleCount = 3,
      delayMs = 250,
    }) {
      const memorySummary = await samplePeakMemory(page, { sampleCount, delayMs });
      const peakSummary = summarizePeakMemory(memorySummary);
      recorder.recordMemoryCheckpoint({
        key,
        label,
        memoryBytes: peakSummary.bytes,
        memorySource: peakSummary.source,
        memorySamples: peakSummary.samples,
        details,
      });
      return memorySummary;
    },
    recordMemoryCheckpoint({ key, label, memorySummary, details = null }) {
      const peakSummary = summarizePeakMemory(memorySummary);
      return recorder.recordMemoryCheckpoint({
        key,
        label,
        memoryBytes: peakSummary.bytes,
        memorySource: peakSummary.source,
        memorySamples: peakSummary.samples,
        details,
      });
    },
    recordTextCheckpoint({ key, label, valueText, details = null }) {
      return recorder.recordTextCheckpoint({
        key,
        label,
        valueText,
        details,
      });
    },
    setMetricsPayload(payload) {
      metricsPayload = payload;
    },
    recordTerminalTimingOutcome(metricId, key, outcome) {
      terminalTimingOutcomes.push({ metricId, key, outcome });
    },
    // In memory only and nothing in the page, so it can sit between two measured steps. A later note of the same
    // measure (a running maximum) replaces the earlier one.
    recordMeasuredTiming(budget, key, timingMs) {
      const outcome = evaluateTimingBudget(timingMs, budget);
      measuredTimings.set(budget.metricId, { metricId: budget.metricId, key, outcome });
      return outcome;
    },
    recordContractCompletion() {
      contractComplete = true;
      for (const [metricId, source, label] of reportedTimings) {
        const taken = [metricsPayload?.[source], ...recorder.checkpoints.filter(({ key }) => key === source).map(({ timingMs }) => timingMs)]
          .filter(Number.isFinite);
        const outcome = expectTimingBudget(
          expect.soft, taken.length ? Math.max(...taken) : null, performanceTimingBudget(metricId), label,
        );
        terminalTimingOutcomes.push({ metricId, key: metricId.split('.').at(-1), outcome });
      }
    },
  });

  if (contractComplete && terminalTimingOutcomes.length > 0) {
    const expectedMetricIds = [...(config.expectedTimingMetricIds || []), ...reportedTimings.map(([metricId]) => metricId)];
    if (expectedMetricIds.length !== terminalTimingOutcomes.length) {
      throw new Error(`${config.reportId} did not record every declared terminal timing metric.`);
    }
    metricsPayload = {
      ...(metricsPayload || {}),
      benchmarkValidation: {
        selectedContract: terminalTimingOutcomes[0].outcome.contractName,
        functionalChecksComplete: true,
        nonTimingChecksComplete: true,
        expectedMetricIds,
        results: terminalTimingOutcomes.map((timing) => ({
          ...timingRow(timing),
          allowedMaximum: timing.outcome.hardCeiling, performanceStatus: timing.outcome.status,
          passed: timing.outcome.passed,
        })),
      },
    };
  } else if (measuredTimings.size > 0) {
    // The case ended before its contract was complete (a hard judgement threw). This teardown still runs and still
    // publishes the run, so what was measured up to the failure is in the report: under a name of its own, never as
    // benchmarkValidation, whose rows are a complete case's and the only ones a recorded maximum is taken from.
    metricsPayload = {
      ...(metricsPayload || {}),
      timingsBeforeFailure: [...measuredTimings.values()].map((timing) => ({
        ...timingRow(timing), performanceStatus: timing.outcome.status, passed: timing.outcome.passed,
      })),
    };
  }

  performanceReport.publishRun({
    reportId: config.reportId,
    caseId: config.caseId,
    title: config.title,
    intro: config.intro,
    checkpoints: recorder.checkpoints,
    summaryCards: config.buildSummaryCards(recorder.checkpoints, metricsPayload),
    rawMetrics: {
      ...(metricsPayload || {}),
      checkpoints: recorder.checkpoints,
    },
  });
}

export const test = base.extend({
  performanceQuarantine: [async ({}, use, testInfo) => {
    const quarantined = findQuarantinedCase(testInfo);
    testInfo.skip(Boolean(quarantined), quarantined ? describeQuarantine(quarantined) : '');
    await use(quarantined);
  }, { auto: true }],
  // Per measured time: how late its end can be at most (`latestMs`), each wait it held and how many looks that took. The
  // time read is the page's own time plus no more than `latestMs`.
  clockEnds: [async ({}, use, testInfo) => {
    takeEndedClocks();
    await use();
    const clocks = takeEndedClocks();
    if (clocks.length) {
      await testInfo.attach('clock-ends', { body: JSON.stringify(clocks, null, 1), contentType: 'application/json' });
      // A passing run keeps no attachment, only its log.
      console.log(`[clock-ends] at most this late, ms (-: no look failed): ${clocks
        .map(({ at, latestMs }) => `${at} ${latestMs === null ? '-' : Math.ceil(latestMs)}`).join(', ')}`);
    }
  }, { auto: true }],
  syntheticSearchInventory: [async ({}, use) => {
    await use(await loadSyntheticSearchInventory());
  }, { scope: 'worker' }],
  startupRelationProjectionReadiness: [
    async ({}, use) => use(null),
    { scope: 'worker', auto: true },
  ],
  // No long-task observer in a measured page: it would be a changed measurement.
  longTaskEvidence: [false, { option: true }],

  gaplessPlaybackFixture: async ({}, use) => {
    const tempRoot = String(process.env.ALBUM_HAVEN_E2E_TEMP_ROOT || '').trim();
    if (!tempRoot) {
      throw new Error('ALBUM_HAVEN_E2E_TEMP_ROOT is required for gapless fixture metadata.');
    }
    const manifestPath = path.join(tempRoot, 'app-data', 'gapless-playback-fixture.json');
    const fixture = JSON.parse(await readFile(manifestPath, 'utf8'));
    if (!fixture?.artist || !fixture?.album || !Array.isArray(fixture?.tracks)
        || fixture.tracks.length !== 12) {
      throw new Error(`Invalid gapless playback fixture manifest: ${manifestPath}`);
    }
    // Pages, the player and its socket name each song by the opaque reference the server gave
    // its file; the fixture names its songs the same way (`path`) and keeps the file (`filePath`).
    // The library may still be scanning them: wait, bounded, until every file is in its inventory.
    const filePaths = fixture.tracks.map((track) => track.path);
    let references = await trackReferencesForPaths(filePaths);
    for (const deadline = Date.now() + 60000; references.size < filePaths.length && Date.now() < deadline;) {
      await new Promise((resolve) => setTimeout(resolve, 500));
      references = await trackReferencesForPaths(filePaths);
    }
    const tracks = fixture.tracks.map((track) => {
      const reference = references.get(track.path);
      if (!reference) throw new Error(`Gapless fixture track is not in the library: ${track.title}`);
      return Object.freeze({ ...track, path: reference, filePath: track.path });
    });
    await use(Object.freeze({ ...fixture, manifestPath, tracks: Object.freeze(tracks) }));
  },

  scanStatusSampler: async ({}, use) => {
    const sampler = createScanStatusSampler();
    try {
      await use(sampler);
    } finally {
      await sampler.stop();
    }
  },

  performanceReport: async ({ stepLogger, testArtifacts }, use) => {
    let payload = null;
    resetClockDisturbances();

    await use({
      publishRun(nextPayload) {
        payload = nextPayload;
      },
    });

    if (!payload) {
      return;
    }
    // A diagnosis beside the rows: the forced collections of this test against the clocks timed around them.
    payload = { ...payload, rawMetrics: { ...payload.rawMetrics, clockDisturbances: drainClockDisturbances() } };

    const declaredValidation = payload.rawMetrics?.benchmarkValidation;
    const terminalValidation = declaredValidation
      ? buildPerformanceAttemptTerminalEvidence({
        ...declaredValidation,
        reporterFinalized: true,
        expectedMetricIds: declaredValidation.expectedMetricIds,
      })
      : null;
    if (declaredValidation) {
      payload = {
        ...payload,
        rawMetrics: { ...payload.rawMetrics, benchmarkValidation: terminalValidation },
      };
    }

    testArtifacts.queueJsonAttachment('performance-report-metrics', {
      schemaVersion: 1,
      generatedAt: new Date().toISOString(),
      ...payload,
      stepEvents: stepLogger.events,
      stepTranscript: stepLogger.transcript,
    });
  },

  playbackStartReport: async ({ performanceReport }, use) => {
    const attempts = [];
    let summary = null;
    let budget = null;
    let contractComplete = false;

    await use({
      recordAttempt(attempt) {
        attempts.push(attempt);
      },
      recordSummary(nextSummary) {
        summary = nextSummary;
      },
      recordBudget(nextBudget) {
        budget = nextBudget;
      },
      recordContractCompletion() {
        contractComplete = true;
      },
    });

    if (!attempts.length) return;
    const finalSummary = summary || {};
    const maximumBudget = budget?.maximumStart || {};
    const degradationBudget = budget?.degradation || {};
    performanceReport.publishRun({
      reportId: 'playbackStart',
      caseId: 'FTC-PLAYER-013',
      title: 'Album-Detail Playback Start Benchmark',
      intro: 'Generated-media playback-start timing through the production album popup, player, FastAPI media route, and isolated Postgres authority.',
      checkpoints: attempts.map((attempt, index) => ({
        key: `playback-start-${index + 1}`,
        label: attempt.label,
        timingMs: Number(attempt.elapsedMs || 0),
        memoryBytes: null,
        memorySource: null,
        valueText: `${Math.round(Number(attempt.elapsedMs || 0))} ms`,
        details: {
          rowIndex: attempt.rowIndex,
          track: attempt.track,
          diagnostics: attempt.diagnostics,
          trackTraffic: attempt.trackTraffic,
        },
        recordedAt: new Date().toISOString(),
      })),
      summaryCards: [
        {
          label: 'Maximum Start',
          value: `${Math.round(Number(finalSummary.maximumMs || 0))} ms`,
          note: `Target ${maximumBudget.targetMaximum} ms | hard ceiling ${maximumBudget.hardCeiling} ms | ${maximumBudget.status}`,
        },
        {
          label: 'Early / Late Median',
          value: `${Math.round(Number(finalSummary.earlyMedianMs || 0))} / ${Math.round(Number(finalSummary.lateMedianMs || 0))} ms`,
          note: `Delta ${Math.round(Number(finalSummary.degradationMs || 0))} ms | limit ${degradationBudget.maximumAllowedMs} ms | ${degradationBudget.status}`,
        },
        {
          label: 'Decoded Cache',
          value: String(Number(finalSummary.finalDecodedTrackCacheSize || 0)),
          note: 'Production decoded AudioBuffer entries after final start',
        },
      ],
      rawMetrics: {
        attempts,
        summary: finalSummary,
        budget,
        budgetStatus: budget?.overallStatus || 'hard-fail',
        benchmarkValidation: contractComplete ? {
          selectedContract: selectedPerformanceContractName(),
          functionalChecksComplete: true,
          nonTimingChecksComplete: true,
          expectedMetricIds: ['playback-start.maximumStartMs'],
          results: [{
            key: 'maximumStartMs',
            metricId: 'playback-start.maximumStartMs',
            contractName: selectedPerformanceContractName(),
            units: 'ms',
            actual: Number(finalSummary.maximumMs),
            targetMaximum: Number(maximumBudget.targetMaximum),
            graceMs: Number(maximumBudget.graceMs),
            hardCeiling: Number(maximumBudget.hardCeiling),
            allowedMaximum: Number(maximumBudget.hardCeiling),
            passed: maximumBudget.status !== 'hard-fail',
            performanceStatus: maximumBudget.status,
          }],
        } : null,
      },
    });
  },

  gaplessPlaybackReport: async ({ performanceReport }, use) => {
    let boundary = null;
    let timingOutcome = null;
    let contractComplete = false;
    await use({
      recordBoundary(value) {
        boundary = value;
      },
      recordTimingOutcome(value) {
        timingOutcome = value;
      },
      recordContractCompletion() {
        contractComplete = true;
      },
    });
    if (!boundary) return;
    performanceReport.publishRun({
      reportId: 'gaplessPlayback',
      caseId: 'FTC-PLAYER-016',
      title: 'Streaming Gapless Playback Boundary',
      intro: 'Generated lossless sample-boundary coverage through production PCM streaming and AudioWorklet diagnostics.',
      checkpoints: [{
        key: 'gapless-boundary',
        label: 'Sample-exact boundary',
        timingMs: null,
        memoryBytes: null,
        memorySource: null,
        valueText: `${Number(boundary.diagnostics?.boundaryCapture?.outgoing?.frames || 0)} frames`,
        details: boundary,
        recordedAt: new Date().toISOString(),
      }],
      summaryCards: [{
        label: 'Ordinary Underruns',
        value: String(Number(boundary.diagnostics?.underruns || 0)),
        note: 'Expected zero across the measured boundary.',
      }],
      rawMetrics: {
        ...boundary,
        benchmarkValidation: contractComplete && timingOutcome ? {
          selectedContract: timingOutcome.contractName,
          functionalChecksComplete: true,
          nonTimingChecksComplete: true,
          expectedMetricIds: ['gapless-playback.playbackBoundaryMs'],
          results: [{
            key: 'playbackBoundaryMs',
            metricId: 'gapless-playback.playbackBoundaryMs',
            contractName: timingOutcome.contractName,
            units: 'ms',
            actual: timingOutcome.actualMs,
            targetMaximum: timingOutcome.targetMaximum,
            graceMs: timingOutcome.graceMs,
            hardCeiling: timingOutcome.hardCeiling,
            allowedMaximum: timingOutcome.hardCeiling,
            performanceStatus: timingOutcome.status,
            passed: timingOutcome.passed,
          }],
        } : null,
      },
    });
  },

  idleMemoryReport: async ({ performanceReport }, use) => {
    const state = {
      scrolledIdleSamples: [],
      detailRuns: [],
      budgetSummary: null,
      fixture: null,
    };

    await use({
      recordScrolledGallerySamples(samples) {
        state.scrolledIdleSamples = samples;
      },
      recordDetailRuns(detailRuns) {
        state.detailRuns = detailRuns;
      },
      summarizeBudget(input) {
        state.fixture = input.fixture;
        state.budgetSummary = buildIdleMemoryBudgetSummary(input);
        return state.budgetSummary;
      },
    });

    if (!state.scrolledIdleSamples.length && !state.detailRuns.length) {
      return;
    }

    const summary = state.budgetSummary
      || (state.fixture
        ? buildIdleMemoryBudgetSummary({
          fixture: state.fixture,
          scrolledIdleSamples: state.scrolledIdleSamples,
          detailRuns: state.detailRuns,
        })
        : buildIdleMemoryObservedSummary({
          scrolledIdleSamples: state.scrolledIdleSamples,
          detailRuns: state.detailRuns,
        }));
    performanceReport.publishRun({
      reportId: 'idleMemory',
      caseId: 'FTC-GALLERY-STARTUP-005',
      title: 'Idle Gallery Memory Benchmark',
      intro: 'This performance report focuses on idle-memory retention after All Artists startup settles, with chart-first views for step timings and memory samples.',
      checkpoints: buildIdleMemoryCheckpoints(state.scrolledIdleSamples, state.detailRuns),
      summaryCards: buildIdleMemorySummaryCards({
        fixture: state.fixture,
        summary,
      }),
      rawMetrics: {
        fixture: state.fixture,
        scrolledIdleSamples: state.scrolledIdleSamples,
        detailRuns: state.detailRuns,
        budgetSummary: summary,
        benchmarkValidation: state.fixture ? {
          selectedContract: selectedPerformanceContractName(),
          functionalChecksComplete: true,
          nonTimingChecksComplete: true,
          expectedMetricIds: [],
          results: [
            {
              key: 'peakBytes', units: 'bytes', actual: summary.peakBytes,
              hardCeiling: summary.expectedPeakBytes, allowedMaximum: summary.expectedPeakBytes,
              passed: summary.peakBytes <= summary.expectedPeakBytes,
            },
            {
              key: 'driftBytes', units: 'bytes', actual: summary.driftBytes,
              hardCeiling: summary.expectedDriftBytes, allowedMaximum: summary.expectedDriftBytes,
              passed: summary.driftBytes <= summary.expectedDriftBytes,
            },
          ],
        } : null,
      },
    });
  },

  allArtistsLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'all-artists-local',
      reportId: 'allArtistsLocal',
      caseId: 'FTC-GALLERY-STARTUP-005A',
      title: 'All Artists Synthetic-Dataset Responsiveness Benchmark',
      intro: 'This synthetic performance report captures startup, sidebar, gallery, modal, and idle-memory checkpoints with historical trend charts across repeated runs.',
      buildSummaryCards: buildSyntheticPerformanceSummaryCards,
    });
  },

  artistFamilyLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'artist-family-local',
      reportId: 'artistFamilyLocal',
      caseId: 'FTC-SEARCH-NAV-005A',
      title: 'Neal Morse Artist Family Synthetic-Dataset Responsiveness Benchmark',
      intro: 'This synthetic performance report captures Neal Morse search, filtered-tree clicks, family-chip filtering, album-details modal timing, settings toggles, clear-search recovery, and idle-memory checkpoints with retained report history.',
      buildSummaryCards: buildArtistFamilyLocalSummaryCards,
    });
  },

  searchAllArtistsLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'search-all-artists-local',
      reportId: 'searchAllArtistsLocal',
      caseId: 'FTC-SEARCH-NAV-003A',
      title: 'Multi-Family Search All Artists Synthetic-Dataset Responsiveness Benchmark',
      intro: 'This synthetic performance report captures multi-family search auto-selection, search-scoped All artists browsing, deep-scroll cover recovery, follow-up tree selection, and idle-memory checkpoints with retained report history.',
      buildSummaryCards: buildSearchAllArtistsLocalSummaryCards,
    });
  },

  // The Artist Tree target's judging cases. Each publishes only the timings it judges; the target itself has no
  // report (scripts/run-performance-playwright.cjs extraReportIds).
  artistTreeJumpsLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'artist-tree-jumps-local',
      reportId: 'artistTreeJumpsLocal',
      caseId: 'FTC-GALLERY-NAV-032',
      title: 'Artist Tree Jumps And Root HTML',
      intro: 'The root HTML response at first load and after browsing, and the slowest artist jump of the case, on the synthetic large library.',
      buildSummaryCards: buildJudgedTimingSummaryCards,
      expectedTimingMetricIds: [
        'artist-tree-scroll-navigation.rootHtmlResponseMs',
        'artist-tree-scroll-navigation.rootHtmlAfterBrowsingMs',
        'artist-tree-scroll-navigation.jumpAlignedMs',
      ],
    });
  },

  artistTreeContinuationLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'artist-tree-continuation-local',
      reportId: 'artistTreeContinuationLocal',
      caseId: 'FTC-GALLERY-NAV-032',
      title: 'Root Gallery Continuation And Root HTML',
      intro: 'The root HTML response at first load and the root gallery continuation commit, on the synthetic large library.',
      buildSummaryCards: buildJudgedTimingSummaryCards,
      expectedTimingMetricIds: [
        'artist-tree-scroll-navigation.rootHtmlResponseMs',
        'artist-tree-scroll-navigation.continuationCommittedMs',
      ],
    });
  },

  artistTreeWindowsLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'artist-tree-windows-local',
      reportId: 'artistTreeWindowsLocal',
      caseId: 'FTC-GALLERY-NAV-052',
      title: 'Artist Tree Windows Root HTML',
      intro: 'The root HTML response at first load of the windowed Artist Tree case, on the synthetic large library.',
      buildSummaryCards: buildJudgedTimingSummaryCards,
      expectedTimingMetricIds: ['artist-tree-scroll-navigation.rootHtmlResponseMs'],
    });
  },

  utilityProblematicFilesLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'utility-problematic-files-local',
      reportId: 'utilityProblematicFilesLocal',
      caseId: 'FTC-UTIL-PROBLEMS-009',
      title: 'Utilities Problematic Files Isolated-Data Responsiveness Benchmark',
      intro: 'This local-only performance report uses isolated Postgres and generated media to capture the immediate root-to-Settings Problematic Files open path, search responsiveness, per-problem filter review, and idle-memory checkpoints without reading the owner library.',
      buildSummaryCards: buildUtilityProblematicFilesLocalSummaryCards,
    });
  },

  utilityRulesLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'utility-rules-local',
      reportId: 'utilityRulesLocal',
      caseId: 'FTC-UTIL-RULES-002',
      title: 'Utilities Rules And Tab Readiness Real-Data Responsiveness Benchmark',
      intro: 'This local-only performance report captures the warmed Settings > Rules open path plus Loops, Log History, Integrations, and Appearance readiness timings and idle-memory checkpoints with retained report history.',
      buildSummaryCards: buildUtilityRulesLocalSummaryCards,
    });
  },

  selectedArtistFocusedLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'selected-artist-focused-local',
      reportId: 'selectedArtistFocusedLocal',
      caseId: 'FTC-GALLERY-STARTUP-005Q',
      title: 'Selected Artist Browse Benchmark',
      intro: 'This synthetic performance report captures the visible selected-artist UI flow through the selected library_browse repository after choosing a concrete artist from the root sidebar. It is a focused seam checkpoint inside the broader synthetic performance suite.',
      buildSummaryCards: buildSelectedArtistFocusedLocalSummaryCards,
      expectedTimingMetricIds: [
        'selected-artist.albumDetailsShellMs',
        'selected-artist.albumDetailsCoverMs',
        'selected-artist.selectedArtistApiMs',
        'selected-artist.tagEditorFocusMs',
        'selected-artist.tagEditorTypingMs',
        'selected-artist.tagEditorCancelMs',
        'selected-artist.notificationDrawerOpenMs',
        'selected-artist.notificationDrawerCloseMs',
        'selected-artist.galleryReturnMs',
        'selected-artist.albumDetailsOpenMs',
        'selected-artist.albumDetailsCloseMs',
        'selected-artist.tagEditorFocusLongTaskMs',
        'selected-artist.tagEditorTypingLongTaskMs',
        'selected-artist.tagEditorCancelLongTaskMs',
        'selected-artist.notificationDrawerOpenLongTaskMs',
        'selected-artist.notificationDrawerCloseLongTaskMs',
        'selected-artist.galleryReturnLongTaskMs',
        'selected-artist.albumDetailsCloseLongTaskMs',
      ],
    });
  },

  // The gallery artwork diagnostic's two hard-judged timings; the target itself has no report.
  galleryArtworkDiversityLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'gallery-artwork-diversity-local',
      reportId: 'galleryArtworkDiversityLocal',
      caseId: 'FTC-GALLERY-NAV-036',
      title: 'Gallery Artwork First Cover And Window Recovery',
      intro: 'The first visible decoded gallery cover and the slowest decoded window of a sustained traversal, on the synthetic large library.',
      buildSummaryCards: buildJudgedTimingSummaryCards,
      expectedTimingMetricIds: ['gallery-artwork-diversity.firstVisibleDecodedMs', 'gallery-artwork-diversity.windowRecoveryMs'],
    });
  },

  // The target's stale-projection case: its two hard-judged timings, beside the target's own report.
  selectedArtistColdLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'selected-artist-cold-local',
      reportId: 'selectedArtistColdLocal',
      caseId: 'FTC-GALLERY-STARTUP-005Q',
      title: 'Selected Artist Cold Start With A Stale Projection',
      intro: 'The selected-artist gallery of an app restarted with a stale relation projection, and the Home that supersedes its startup, on the synthetic large library.',
      buildSummaryCards: buildJudgedTimingSummaryCards,
      expectedTimingMetricIds: ['selected-artist.coldSelectedGalleryMs', 'selected-artist.coldHomeMs'],
    });
  },

  coverLookupLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'cover-lookup-local',
      reportId: 'coverLookupLocal',
      caseId: 'FTC-COVERS-019P',
      title: 'Cover Lookup Interaction Benchmark',
      intro: 'This synthetic performance report measures modal visibility, decoded candidate readiness, selection feedback, and Save acceptance through the production Cover Lookup path.',
      buildSummaryCards: buildCoverLookupLocalSummaryCards,
      expectedTimingMetricIds: [
        'cover-lookup.modalVisibleMs',
        'cover-lookup.candidateReadyMs',
        'cover-lookup.candidateSelectionMs',
        'cover-lookup.saveAcceptedMs',
        'cover-lookup.reopenAfterSaveMs',
        'cover-lookup.localCardsShownMs',
        'cover-lookup.reopenAllCardsShownMs',
        'cover-lookup.modalVisibleLongTaskMs',
        'cover-lookup.candidateSelectionLongTaskMs',
        'cover-lookup.saveAcceptedLongTaskMs',
        'cover-lookup.reopenAfterSaveLongTaskMs',
      ],
    });
  },

  notificationHistoryLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'notification-history-local',
      reportId: 'notificationHistoryLocal',
      caseId: 'FTC-NOTIFICATIONS-001P',
      title: 'Notification History Performance Benchmark',
      intro: 'This synthetic performance report measures a 528-row PostgreSQL notification history, bounded virtualization, retained memory and DOM, and same-session interaction responsiveness.',
      buildSummaryCards: buildNotificationHistoryLocalSummaryCards,
      expectedTimingMetricIds: [
        'notification-history.drawerOpenMs',
        'notification-history.paginationMs',
        'notification-history.searchGalleryReadyMs',
        'notification-history.treeGalleryReadyMs',
        'notification-history.coverLookupModalReadyMs',
        'notification-history.galleryCoverLookupModalReadyMs',
        'notification-history.galleryScrollMs',
        'notification-history.coverLookupShellMs',
        'notification-history.coverLookupContentMs',
        'notification-history.coverLookupDecodedArtMs',
        'notification-history.drawerOpenLongTaskMs',
        'notification-history.historyScrollLongTaskMs',
        'notification-history.searchLongTaskMs',
        'notification-history.treeSelectionLongTaskMs',
        'notification-history.coverLookupLongTaskMs',
        'notification-history.galleryCoverLookupLongTaskMs',
        'notification-history.galleryScrollLongTaskMs',
      ],
    });
  },

  editTagsPostEditLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'edit-tags-post-edit-local',
      reportId: 'editTagsPostEditLocal',
      caseId: 'FTC-TAGS-026P',
      title: 'Repeated Edit Tags And Post-Edit Navigation Benchmark',
      intro: 'This synthetic performance report records four Edit Tags opens, three terminal tag saves, retained renderer state, clean notification dismissal, and same-session navigation against the complete library fixture.',
      buildSummaryCards: buildEditTagsPostEditSummaryCards,
      reportedTimings: [
        ['edit-tags-post-edit.searchResponseMs', 'post-edit-search-response', 'Post-edit search response'],
        ['edit-tags-post-edit.searchCoverReadyMs', 'post-edit-search-cover-ready', 'Post-edit search visible covers'],
        ['edit-tags-post-edit.treeCoverReadyMs', 'post-edit-tree-cover-ready', 'Post-edit tree visible covers'],
      ],
      expectedTimingMetricIds: [
        'edit-tags-post-edit.tagEditorOpenMs',
        'edit-tags-post-edit.searchGalleryReadyMs',
        'edit-tags-post-edit.treeHighlightMs',
        'edit-tags-post-edit.treeGalleryReadyMs',
        'edit-tags-post-edit.albumDetailsOpenMs',
        'edit-tags-post-edit.albumDetailsShellMs',
        'edit-tags-post-edit.albumDetailsCoverMs',
        'edit-tags-post-edit.artistJumpAlignedMs',
        'edit-tags-post-edit.rootContinuationCommittedMs',
        'edit-tags-post-edit.concurrentProbeMaximumMs',
        'edit-tags-post-edit.saveCommitMs',
        'edit-tags-post-edit.saveGalleryPatchMs',
        'edit-tags-post-edit.typoSaveResponseToSavedMs',
        'edit-tags-post-edit.saveResponseToSavedMaximumMs',
      ],
    });
  },

  editTagsSplitMergeLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'edit-tags-split-merge-local',
      reportId: 'editTagsSplitMergeLocal',
      caseId: 'FTC-TAGS-031P',
      title: 'Repeated Edit Tags Split And Merge Benchmark',
      intro: 'This synthetic performance report records five Edit Tags cycles that move five «Ремиксы» tracks to «Ремиксы2» and merge them back, each save from click to terminal success with its server phase timings, plus album search and unrelated search between and after the saves.',
      buildSummaryCards: buildEditTagsSplitMergeSummaryCards,
      expectedTimingMetricIds: [
        'edit-tags-split-merge.optimisticCardsMs',
        'edit-tags-split-merge.confirmedSaveMs',
        'edit-tags-split-merge.splitSaveMs',
        'edit-tags-split-merge.mergeSaveMs',
        'edit-tags-split-merge.cardsReadyMs',
        'edit-tags-split-merge.albumDetailsOpenMs',
        'edit-tags-split-merge.tagEditorOpenMs',
        'edit-tags-split-merge.unrelatedSearchGalleryReadyMs',
        'edit-tags-split-merge.albumSearchVisibleMs',
      ],
    });
  },

  editTagsApiConsecutiveLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'edit-tags-api-consecutive-local',
      reportId: 'editTagsApiConsecutiveLocal',
      caseId: 'FTC-TAGS-032P',
      title: 'Consecutive Edit Tags API Saves Benchmark',
      intro: 'This synthetic performance report records eight consecutive authenticated Edit Tags saves on «Ремиксы» (three split and merge cycles plus a title edit and its restore): time to HTTP 200, to the completed save task and to browse consistency, with /status probes during, between and after the saves.',
      buildSummaryCards: buildEditTagsApiConsecutiveSummaryCards,
      expectedTimingMetricIds: [
        'edit-tags-api-consecutive.acceptedMs',
        'edit-tags-api-consecutive.completedMs',
        'edit-tags-api-consecutive.browseConsistentMs',
        'edit-tags-api-consecutive.statusProbeMs',
        'edit-tags-api-consecutive.concurrentStatusProbeMs',
      ],
    });
  },

  coldStartLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'cold-start-local',
      reportId: 'coldStartLocal',
      caseId: 'FTC-GALLERY-STARTUP-008P',
      title: 'Cold First Start After A Deploy Benchmark',
      intro: 'This synthetic performance report records the first start after a deploy (migrations and the deploy step only): the first page, its populated gallery and the first artist open through the real UI while the start-up builds relationships and gallery scopes once.',
      buildSummaryCards: buildColdStartSummaryCards,
      reportedTimings: [
        ['cold-start.htmlResponseMs', 'htmlResponseMs', 'Cold start root HTML response'],
        ['cold-start.galleryPopulatedMs', 'galleryPopulatedMs', 'Cold start populated gallery'],
        ['cold-start.firstArtistOpenMs', 'firstArtistOpenMs', 'Cold start first artist open'],
        ['cold-start.relationBuildObservedMs', 'relationBuildObservedMs', 'Cold start relationship build'],
        ['cold-start.relationsReadyAtMs', 'relationsReadyAtMs', 'Cold start relationships ready'],
      ],
      expectedTimingMetricIds: ['cold-start.firstPageReadyMs'],
    });
  },

  looseTracksOpenLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'loose-tracks-open-local',
      reportId: 'looseTracksOpenLocal',
      caseId: 'FTC-LOOSE-PERF-001P',
      title: 'Loose Tracks Open Benchmark',
      intro: 'This synthetic performance report records opening library-wide Loose Tracks (first open and reopen) and the Loose Tracks of one artist on desktop and a phone, over 924 loose tracks seeded before start, with the longest browser main-thread task of each open.',
      buildSummaryCards: buildLooseTracksOpenSummaryCards,
      expectedTimingMetricIds: [
        'loose-tracks-open.libraryWideOpenMs',
        'loose-tracks-open.libraryWideReopenMs',
        'loose-tracks-open.artistOpenMs',
        'loose-tracks-open.artistPhoneOpenMs',
        'loose-tracks-open.libraryWideOpenLongTaskMs',
        'loose-tracks-open.libraryWideReopenLongTaskMs',
        'loose-tracks-open.artistOpenLongTaskMs',
        'loose-tracks-open.artistPhoneOpenLongTaskMs',
      ],
    });
  },

  seriesTreeNavigationLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'series-tree-navigation-local',
      reportId: 'seriesTreeNavigationLocal',
      caseId: 'FTC-SERIES-NAV-001P',
      title: 'Series Tree Navigation Benchmark',
      intro: 'This synthetic performance report records opening the Series tree (cold and warm) and a series gallery from it (a list of 100 albums cold and warm, a series of five warm), over 3,000 decided albums in 410 series and lists.',
      buildSummaryCards: buildSeriesTreeNavigationSummaryCards,
      expectedTimingMetricIds: [
        'series-tree-navigation.treeOpenMs',
        'series-tree-navigation.seriesGalleryMs',
      ],
    });
  },

  searchDuringScanLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'search-during-scan-local',
      reportId: 'searchDuringScanLocal',
      caseId: 'FTC-SEARCH-SCAN-001P',
      title: 'Search During Full Rescan Benchmark',
      intro: 'This synthetic performance report records the same album search with no scan running and during a full rescan, each from Enter to the first expected album, with the longest browser main-thread task of each search, and a trivial signed-in read sampled at a fixed interval during the scan.',
      buildSummaryCards: buildSearchDuringScanSummaryCards,
      expectedTimingMetricIds: [
        'search-during-scan.idleSearchMs',
        'search-during-scan.scanSearchMs',
        'search-during-scan.scanArtistSearchMs',
        'search-during-scan.idleSearchLongTaskMs',
        'search-during-scan.scanSearchLongTaskMs',
        'search-during-scan.scanArtistSearchLongTaskMs',
        'search-during-scan.loadPressP50Ms',
        'search-during-scan.loadPressP95Ms',
        'search-during-scan.loadPressMaxMs',
        'search-during-scan.groupingPressP50Ms',
        'search-during-scan.groupingPressP95Ms',
        'search-during-scan.groupingPressMaxMs',
        'search-during-scan.publicationPressP50Ms',
        'search-during-scan.publicationPressP95Ms',
        'search-during-scan.publicationPressMaxMs',
      ],
    });
  },

  pressesDuringScanWorkerLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'presses-during-scan-worker-local',
      reportId: 'pressesDuringScanWorkerLocal',
      caseId: 'FTC-SCAN-PRESSES-001P',
      title: 'Presses During A Full Rescan In The Worker Process Benchmark',
      intro: 'This synthetic performance report records a trivial signed-in read sampled at a fixed interval, and the same album and exact-artist searches, while the worker process runs a full rescan.',
      buildSummaryCards: buildPressesDuringScanWorkerSummaryCards,
      expectedTimingMetricIds: [
        'presses-during-scan-worker.scanSearchMs',
        'presses-during-scan-worker.scanArtistSearchMs',
        'presses-during-scan-worker.pressP50Ms',
        'presses-during-scan-worker.pressP95Ms',
        'presses-during-scan-worker.pressMaxMs',
      ],
    });
  },

  albumTitleSearchLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'album-title-search-local',
      reportId: 'albumTitleSearchLocal',
      caseId: 'FTC-SEARCH-NAV-029P',
      title: 'Album Title Search Benchmark',
      intro: 'This synthetic performance report measures search submission to the correct visible album card against the complete library fixture.',
      buildSummaryCards: buildAlbumTitleSearchSummaryCards,
      expectedTimingMetricIds: ['album-title-search.albumVisibleMs'],
    });
  },

  trackTitleSearchLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'track-title-search-local',
      reportId: 'trackTitleSearchLocal',
      caseId: 'FTC-SEARCH-NAV-030P',
      title: 'Track Title Search And Highlight Benchmark',
      intro: 'This synthetic performance report measures track search to the correct visible album, then Album Details activation to the visible highlighted matching track row.',
      buildSummaryCards: buildTrackTitleSearchSummaryCards,
      expectedTimingMetricIds: [
        'track-title-search.albumVisibleMs',
        'track-title-search.albumDetailsShellMs',
        'track-title-search.albumDetailsCoverMs',
        'track-title-search.matchingTrackVisibleMs',
      ],
    });
  },

  searchBrowseFocusedLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'search-browse-focused-local',
      reportId: 'searchBrowseFocusedLocal',
      caseId: 'FTC-GALLERY-STARTUP-005R',
      title: 'Visible Search Browse Benchmark',
      intro: 'This synthetic performance report captures the visible search UI flow through the selected library_browse repository after choosing a query from the root sidebar. It is a focused seam checkpoint inside the broader synthetic performance suite.',
      buildSummaryCards: buildSearchBrowseFocusedLocalSummaryCards,
      reportedTimings: [
        ['search-browse.repeatedSearchCoversMs', 'warm-search-visible-covers', 'Repeated search visible covers'],
      ],
      expectedTimingMetricIds: [
        'search-browse.searchBrowseReadyMs',
        'search-browse.searchPopulatedReadyMs',
        'search-browse.firstUseSearchAutoSelectionMs',
        'search-browse.firstUseSearchGalleryReadyMs',
        'search-browse.repeatedSearchAutoSelectionMs',
        'search-browse.repeatedSearchGalleryReadyMs',
      ],
    });
  },

  rootAlbumBrowseFocusedLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'root-album-browse-focused-local',
      reportId: 'rootAlbumBrowseFocusedLocal',
      caseId: 'FTC-GALLERY-STARTUP-005S',
      title: 'Root Album Browse UI Benchmark',
      intro: 'This synthetic performance report captures the visible root All Artists gallery flow through the selected library_browse repository. It is a focused seam checkpoint inside the broader synthetic performance suite.',
      buildSummaryCards: buildRootAlbumBrowseFocusedLocalSummaryCards,
      expectedTimingMetricIds: ['root-album-browse.rootAlbumBrowseApiMs'],
    });
  },

  gallerySourceSwitchReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'gallery-source-switch',
      reportId: 'gallerySourceSwitch',
      caseId: 'FTC-GALLERY-SOURCES-004',
      title: 'Gallery Sources Switch Benchmark',
      intro: 'This synthetic performance report times each Sources switch on the large library, from the click to a settled gallery showing the selected sources.',
      buildSummaryCards: buildGallerySourceSwitchSummaryCards,
      reportedTimings: [
        ['gallery-source-switch.firstAddedAlbumMs', 'firstAddedAlbumMs', 'First album of an added root shown'],
        ['gallery-source-switch.lastAddedAlbumMs', 'lastAddedAlbumMs', 'Last album of the added roots shown'],
        ['gallery-source-switch.removedRootGoneMs', 'removedRootGoneMs', 'Album of a removed root gone'],
        ['gallery-source-switch.firstAlbumServedMs', 'firstAlbumServedMs', 'First album of an added root served'],
        ['gallery-source-switch.lastAlbumServedMs', 'lastAlbumServedMs', 'Last album of the added roots served'],
      ],
      expectedTimingMetricIds: ['gallery-source-switch.selectionReadyMs'],
    });
  },

  appOpenAllArtistsFocusedLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'app-open-all-artists-focused-local',
      reportId: 'appOpenAllArtistsFocusedLocal',
      caseId: 'FTC-GALLERY-STARTUP-005T',
      title: 'App-Open All Artists UI Benchmark',
      intro: 'This local-only performance report captures app-open visible All Artists UI readiness through the normal root route, then separately records the explicit full root browse proof through the selected library_browse repository. The retained target name covers both phases without pretending they are the same checkpoint.',
      buildSummaryCards: buildAppOpenAllArtistsFocusedLocalSummaryCards,
    });
  },

  problematicFilesFocusedLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'problematic-files-focused-local',
      reportId: 'problematicFilesFocusedLocal',
      caseId: 'FTC-UTIL-PROBLEMS-010',
      title: 'Problematic Files UI Benchmark',
      intro: 'This local-only performance report captures the visible Settings > Problematic Files UI load path through isolated normal Postgres product tables so the benchmark stays non-empty and repeatable.',
      buildSummaryCards: buildProblematicFilesFocusedLocalSummaryCards,
    });
  },

  editsQueueLongAlbumsLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'edits-queue-long-albums-local',
      reportId: 'editsQueueLongAlbumsLocal',
      caseId: 'FTC-MBID-044',
      title: 'Edits Queue Of Long Albums Benchmark',
      intro: 'This synthetic performance report records opening the Edits Queue, cold and warm, a Redo in it, and Settings opened again after it, with 70,000 applied and 15,000 waiting changes in albums of 10 to 20 songs.',
      buildSummaryCards: buildEditsQueueLongAlbumsSummaryCards,
      expectedTimingMetricIds: [
        'edits-queue-long-albums.editsQueueUsableMs',
        'edits-queue-long-albums.editsQueueRedoMs',
        'edits-queue-long-albums.editsQueueRedoLongTaskMs',
        'edits-queue-long-albums.settingsReopenMs',
        'edits-queue-long-albums.settingsReopenLongTaskMs',
      ],
    });
  },

  problematicFilesSearchLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'problematic-files-search-local',
      reportId: 'problematicFilesSearchLocal',
      caseId: 'FTC-UTIL-PROBLEMS-016',
      title: 'Problematic Files Search And Re-entry Benchmark',
      intro: 'This synthetic performance report holds the slowest search and the slowest return from Rules that the Problematic Files search case measured against isolated normal Postgres product tables.',
      buildSummaryCards: buildProblematicFilesSearchLocalSummaryCards,
      expectedTimingMetricIds: ['problematic-files-focused.searchReadyMs', 'problematic-files-focused.cachedReenterMs'],
    });
  },

  scanColdLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'scan-cold-local',
      reportId: 'scanColdLocal',
      caseId: 'FTC-OPS-014',
      title: 'Cold Scanner/Index/Cache Isolated Benchmark',
      intro: 'This isolated scanner/index/cache benchmark captures scanner startup, discovery, indexing, 100/300/500-folder thresholds, browse-during-scan responsiveness, and browse memory checkpoints against generated temporary media fixtures. Phase 6 requires this suite to use isolated Postgres-backed scan/cache/index state; it remains separate from real-app Postgres browse/load benchmarks because it measures scanner behavior.',
      buildSummaryCards: buildScanColdSummaryCards,
      reportedTimings: [
        ['scan-cold.loaderVisibleMs', 'loader-visible', 'Scan loader visible'],
        ['scan-cold.discoveryVisibleMs', 'discovery-visible', 'Scan discovery visible'],
        ['scan-cold.indexingVisibleMs', 'indexing-visible', 'Scan indexing visible'],
        ['scan-cold.elapsedTimerStartedMs', 'elapsed-timer-started', 'Scan elapsed timer started'],
        ['scan-cold.browseReadyMs', 'browse-button-visible', 'Browse button visible during the scan'],
        ['scan-cold.browseLoadMs', 'browseLoadMs', 'Browse during the scan loaded'],
        ['scan-cold.scanPageReturnMs', 'scan-page-return-visible', 'Return to the scan page'],
        ['scan-cold.selectedArtistReadyMs', 'selected-artist-gallery-ready', 'Artist opened during the scan'],
        ['scan-cold.allArtistsReturnMs', 'all-artists-return-ready', 'Return to All artists during the scan'],
        ['scan-cold.scanCompleteMs', 'scan-complete', 'Cold scan complete'],
      ],
      expectedTimingMetricIds: [
        'scan-cold.activeBackStableMs', 'scan-cold.activeBackReadyMs',
        'scan-cold.resumeBrowseStableMs', 'scan-cold.resumeBrowseReadyMs',
      ],
    });
  },

  scanCachedLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'scan-cached-local',
      reportId: 'scanCachedLocal',
      caseId: 'FTC-OPS-015',
      title: 'Cached Scanner/Index/Cache Isolated Benchmark',
      intro: 'This isolated scanner/index/cache benchmark captures unchanged-cache cold-runtime startup to confirm the scan stays absent or trivially brief when the generated fixture library did not change. Phase 6 requires this suite to use isolated Postgres-backed scan/cache/index state; it remains separate from real-app Postgres browse/load benchmarks because it measures scanner cache reuse.',
      buildSummaryCards: buildScanCachedSummaryCards,
      expectedTimingMetricIds: ['scan-cached.startupReadyMs'],
    });
  },

  scanAddAlbumLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'scan-add-album-local',
      reportId: 'scanAddAlbumLocal',
      caseId: 'FTC-OPS-016',
      title: 'Incremental New Album Scanner/Index/Cache Isolated Benchmark',
      intro: 'This isolated scanner/index/cache benchmark captures incremental scan timing from one new temporary album addition through visible UI appearance and settled idle memory. Phase 6 requires this suite to use isolated Postgres-backed scan/cache/index state; it remains separate from real-app Postgres browse/load benchmarks because it measures incremental scanner behavior.',
      buildSummaryCards: (checkpoints, metricsPayload) => buildScanIncrementalSummaryCards(checkpoints, metricsPayload, 'New album'),
      reportedTimings: [
        ['scan-add-album.scanStartedMs', 'incremental-scan-started', 'Quick scan for a new album started'],
      ],
      expectedTimingMetricIds: ['scan-add-album.uiUpdatedMs'],
    });
  },

  scanMetadataLocalReport: async ({ page, performanceReport }, use) => {
    await useSyntheticPerformanceReportFixture({ page, performanceReport }, use, {
      runLabel: 'scan-metadata-local',
      reportId: 'scanMetadataLocal',
      caseId: 'FTC-OPS-017',
      title: 'Incremental Metadata Scanner/Index/Cache Isolated Benchmark',
      intro: 'This isolated scanner/index/cache benchmark captures incremental scan timing from one temporary metadata change through visible UI update and settled idle memory. Phase 6 requires this suite to use isolated Postgres-backed scan/cache/index state; it remains separate from real-app Postgres browse/load benchmarks because it measures incremental scanner behavior.',
      buildSummaryCards: (checkpoints, metricsPayload) => buildScanIncrementalSummaryCards(checkpoints, metricsPayload, 'Metadata change'),
      reportedTimings: [
        ['scan-metadata.scanStartedMs', 'metadata-scan-started', 'Quick scan for changed tags started'],
        ['scan-metadata.uiUpdatedMs', 'metadata-visible', 'Changed album title visible'],
      ],
      expectedTimingMetricIds: [
        'scan-metadata.cachedBrowseReadyMs', 'scan-metadata.cachedBrowseStableMs',
        'scan-metadata.searchReadyMs',
      ],
    });
  },
});

export { expect };
