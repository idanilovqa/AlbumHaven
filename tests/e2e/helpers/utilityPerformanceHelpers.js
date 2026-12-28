import { measureActionTime } from './performanceHelpers.js';

export async function readCompletedResponseDurationMs(response) {
  const completionError = await response.finished();
  if (completionError) throw completionError;
  const request = response.request();
  const failure = request.failure();
  if (failure) throw new Error(`Network request failed: ${failure.errorText}`);
  const timing = request.timing();
  if (!Number.isFinite(timing?.startTime) || timing.startTime < 0
    || !Number.isFinite(timing?.responseEnd) || timing.responseEnd < 0) {
    throw new Error('Completed response must provide finite, nonnegative network timing.');
  }
  // Playwright responseEnd is already relative to the epoch-valued startTime.
  return timing.responseEnd;
}

export async function waitForUtilitiesBenchmarkWarmRoot(galleryActions, navigationPanelActions) {
  const timeout = 120000;
  await navigationPanelActions.waitForSidebarFullyHydrated({ timeout });
  await galleryActions.waitForInitialAllArtistsSections({ timeout });
  await galleryActions.waitForInitialRefreshCompleted({ timeout });
  await galleryActions.waitForVisibleGalleryCoversLoaded({
    minimumCount: 2,
    timeout,
  });
}

export async function measureProblematicFilesOpen(
  settingsModalAppBarActions,
  utilityTabBarActions,
  utilityProblematicFilesActions,
  options = {},
) {
  const timeout = Number(options.timeout || 120000);
  return measureProblematicFilesReadiness(
    async () => {
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('problematic-files');
    },
    utilityProblematicFilesActions,
    { ...options, timeout },
  );
}

export async function measureProblematicFilesSettingsOpen(
  settingsModalAppBarActions,
  utilityProblematicFilesActions,
  options = {},
) {
  const timeout = Number(options.timeout || 120000);
  await settingsModalAppBarActions.prepareToOpenSettings();
  return measureProblematicFilesReadiness(
    async () => {
      await settingsModalAppBarActions.openSettings();
    },
    utilityProblematicFilesActions,
    { ...options, timeout },
  );
}

async function measureProblematicFilesReadiness(action, actions, options) {
  const readyCheck = () => actions.waitForReady({ timeout: options.timeout, requirePopulated: true });
  if (!options.onFirstVisible) return measureActionTime(action, readyCheck);
  const startedAt = Date.now();
  await action();
  options.onOpenReturned?.({ startedAt, elapsed: Date.now() - startedAt });
  const [visible, ready] = await Promise.allSettled([
    actions.waitForFirstVisible({ timeout: options.timeout, requirePopulated: true })
      .then(() => {
        const elapsed = Date.now() - startedAt;
        options.onFirstVisible(elapsed);
        return elapsed;
      }),
    readyCheck().then(() => Date.now() - startedAt),
  ]);
  if (ready.status === 'rejected') throw ready.reason;
  if (visible.status === 'rejected') throw visible.reason;
  return ready.value;
}

export async function readGalleryCoverPreemptionSnapshot(page) {
  // parity-check: allow-read-only-measurement-evaluate -- intentional cover-preemption diagnostics only
  return page.evaluate(() => {
    const diagnostics = globalThis.__ALBUM_HAVEN_GALLERY_COVER_CACHE__ || {};
    return {
      sequence: Number(diagnostics.preemptionSequence || 0),
      preemptions: Array.isArray(diagnostics.preemptions)
        ? diagnostics.preemptions.map((entry) => ({
          requestId: String(entry?.requestId || ''),
          normalizedUrl: String(entry?.normalizedUrl || ''),
          reason: String(entry?.reason || ''),
          sequence: Number(entry?.sequence || 0),
        }))
        : [],
    };
  });
}

export async function readStartupViewPreemptionSnapshot(page) {
  // parity-check: allow-read-only-measurement-evaluate -- authenticate startup-view deferral around Utilities
  return page.evaluate(() => {
    const ui = typeof state !== 'undefined' ? state.ui : null;
    return {
      sequence: Number(ui?.utilityViewPreemptionSequence || 0),
      preemptions: Array.isArray(ui?.utilityViewPreemptions)
        ? ui.utilityViewPreemptions.map((entry) => ({
          normalizedUrl: String(entry?.normalizedUrl || ''),
          reason: String(entry?.reason || ''),
          sequence: Number(entry?.sequence || 0),
        }))
        : [],
    };
  });
}

// Diagnostics only, read once the clock has stopped: which part of an open the page took and which the test. The test
// begins to look for the entry at openReturnedMs; the page had drawn it by pageFinishedMs. The long frames name the
// scripts that held the page. All from the click boundary.
async function readProblematicFilesOpenTimes(page, { startedAt, elapsed }) {
  // parity-check: allow-read-only-measurement-evaluate -- the page's own load times and long frames, after the timing
  const pageTimes = await page.evaluate(async (clickedAt) => {
    const at = (time) => Math.round(performance.timeOrigin + time - clickedAt);
    const load = (typeof state !== 'undefined' && state.utility?.problematicDiagnostics?.summaryLoad) || null;
    const frames = await new Promise((resolve) => {
      if (!PerformanceObserver.supportedEntryTypes?.includes('long-animation-frame')) {
        resolve([]);
        return;
      }
      const entries = [];
      const observer = new PerformanceObserver((list) => entries.push(...list.getEntries()));
      observer.observe({ type: 'long-animation-frame', buffered: true });
      setTimeout(() => {
        entries.push(...observer.takeRecords());
        observer.disconnect();
        resolve(entries);
      }, 50);
    });
    return {
      pageFinishedMs: load ? Date.parse(load.recordedAt) - clickedAt : null,
      load: load && {
        requestMs: load.requestMs, parseMs: load.parseMs, stateCommitMs: load.stateCommitMs, renderMs: load.renderMs, totalMs: load.totalMs,
      },
      longFrames: frames.filter((frame) => at(frame.startTime + frame.duration) > 0)
        .sort((left, right) => right.duration - left.duration).slice(0, 5)
        .map((frame) => ({
          startMs: at(frame.startTime),
          durationMs: Math.round(frame.duration),
          renderStartMs: frame.renderStart ? at(frame.renderStart) : null,
          scripts: [...(frame.scripts || [])].sort((left, right) => right.duration - left.duration).slice(0, 3)
            .map((script) => `${Math.round(script.duration)} ms ${script.invokerType} ${script.sourceFunctionName || '(anonymous)'}`
              + ` ${String(script.sourceURL || '').split(/[?#]/)[0].split('/').pop()}`
              + ` forced layout ${Math.round(script.forcedStyleAndLayoutDuration || 0)} ms`),
        })),
    };
  }, startedAt);
  return { openReturnedMs: elapsed, ...pageTimes };
}

export async function measureProblematicFilesSettingsOpenWithNetworkEvidence(
  page,
  settingsModalAppBarActions,
  utilityProblematicFilesActions,
  options = {},
) {
  const summaryPathname = String(options.summaryPathname || '/utilities/problematic-files');
  const detailPathname = String(options.detailPathname || '/utilities/problematic-files/detail');
  const detailRequests = [];
  const summaryRequests = [];
  const recordDetailRequest = (request) => {
    const url = new URL(request.url());
    // A list's first page: later pages and Artist pages follow it as the list is scrolled.
    if (url.pathname === summaryPathname && !url.searchParams.has('cursor') && !url.searchParams.has('artists')) {
      summaryRequests.push(request);
    }
    if (new URL(request.url()).pathname === detailPathname) {
      detailRequests.push(request);
    }
  };
  page.on('request', recordDetailRequest);
  try {
    const timeout = Number(options.timeout || 120000);
    const preemptionBefore = await readGalleryCoverPreemptionSnapshot(page);
    const viewPreemptionBefore = await readStartupViewPreemptionSnapshot(page);
    const summaryResponsePromise = page.waitForResponse((response) => {
      const url = new URL(response.url());
      return url.pathname === summaryPathname && url.searchParams.has('limit');
    }, { timeout });
    let firstVisibleMs;
    let openReturned;
    const externalFirstVisible = options.onFirstVisible;
    const timingOptions = {
      ...options,
      timeout,
      onOpenReturned: (returned) => { openReturned = returned; },
      onFirstVisible: (elapsed) => {
        firstVisibleMs = elapsed;
        externalFirstVisible?.(elapsed);
      },
    };
    const readyPromise = options.utilityTabBarActions
      ? measureProblematicFilesOpen(
        settingsModalAppBarActions,
        options.utilityTabBarActions,
        utilityProblematicFilesActions,
        timingOptions,
      )
      : measureProblematicFilesSettingsOpen(
        settingsModalAppBarActions,
        utilityProblematicFilesActions,
        timingOptions,
      );
    const [readyResult, summaryResponseResult] = await Promise.allSettled([readyPromise, summaryResponsePromise]);
    if (readyResult.status === 'rejected') {
      throw readyResult.reason;
    }
    if (summaryResponseResult.status === 'rejected') {
      throw summaryResponseResult.reason;
    }
    const openTimes = await readProblematicFilesOpenTimes(page, openReturned);
    const preemptionAfter = await readGalleryCoverPreemptionSnapshot(page);
    const viewPreemptionAfter = await readStartupViewPreemptionSnapshot(page);
    return {
      readyMs: readyResult.value,
      firstVisibleMs,
      openTimes,
      summaryResponse: summaryResponseResult.value,
      detailRequestCount: detailRequests.length,
      summaryRequestCount: summaryRequests.length,
      coverPreemptionWindow: {
        sequenceBefore: preemptionBefore.sequence,
        sequenceAfter: preemptionAfter.sequence,
        preemptions: preemptionAfter.preemptions,
      },
      viewPreemptionWindow: {
        sequenceBefore: viewPreemptionBefore.sequence,
        sequenceAfter: viewPreemptionAfter.sequence,
        preemptions: viewPreemptionAfter.preemptions,
      },
    };
  } finally {
    page.off('request', recordDetailRequest);
  }
}

function normalizeFailedCoverUrl(value) {
  const rawUrl = String(value || '');
  if (!URL.canParse(rawUrl)) return '';
  const url = new URL(rawUrl);
  return url.pathname.startsWith('/cover/') ? `${url.origin}/cover` : '';
}

const AUTHENTICATED_COVER_PREEMPTION_REASONS = new Set([
  'utility-modal-preemption',
  'foreground-promotion',
  'render-generation-preemption',
]);

export function partitionAuthenticatedCoverPreemptionRuntimeLogs(
  runtimeLogs,
  coverPreemptionWindow,
) {
  const sequenceBefore = Number(coverPreemptionWindow?.sequenceBefore || 0);
  const sequenceAfter = Number(coverPreemptionWindow?.sequenceAfter || 0);
  const candidatesByKey = new Map();
  for (const entry of coverPreemptionWindow?.preemptions || []) {
    const requestId = String(entry?.requestId || '');
    const normalizedUrl = String(entry?.normalizedUrl || '');
    const sequence = Number(entry?.sequence || 0);
    if (
      !requestId
      || !normalizedUrl
      || !AUTHENTICATED_COVER_PREEMPTION_REASONS.has(entry?.reason)
      || sequence <= sequenceBefore
      || sequence > sequenceAfter
    ) continue;
    const key = `${requestId}\n${normalizedUrl}`;
    const candidates = candidatesByKey.get(key) || [];
    candidates.push(entry);
    candidatesByKey.set(key, candidates);
  }

  const usedKeys = new Set();
  const acceptedIntentionalCoverAborts = [];
  const unexpectedRuntimeErrors = [];
  for (const entry of runtimeLogs || []) {
    const isRuntimeError = entry?.kind === 'pageerror'
      || entry?.kind === 'requestfailed'
      || entry?.kind === 'httpresponse'
      || (entry?.kind === 'console' && ['error', 'assert'].includes(entry?.type));
    if (!isRuntimeError) continue;
    const requestId = String(entry?.coverRequestId || '');
    const normalizedUrl = normalizeFailedCoverUrl(entry?.url);
    const key = `${requestId}\n${normalizedUrl}`;
    const candidates = candidatesByKey.get(key) || [];
    const isAuthenticatedIntentionalAbort = entry.kind === 'requestfailed'
      && entry.type === 'net::ERR_ABORTED'
      && entry.method === 'GET'
      && requestId
      && normalizedUrl
      && candidates.length === 1
      && !usedKeys.has(key);
    if (isAuthenticatedIntentionalAbort) {
      usedKeys.add(key);
      acceptedIntentionalCoverAborts.push(entry);
    } else {
      unexpectedRuntimeErrors.push(entry);
    }
  }
  return { acceptedIntentionalCoverAborts, unexpectedRuntimeErrors };
}

function normalizeFailedViewUrl(value) {
  const rawUrl = String(value || '');
  if (!URL.canParse(rawUrl, 'http://album-haven.local')) return '';
  const url = new URL(rawUrl, 'http://album-haven.local');
  return url.pathname === '/view-data' ? `${url.pathname}${url.search}` : '';
}

export function partitionProblematicFilesRuntimeLogs(
  runtimeLogs,
  coverPreemptionWindow,
  viewPreemptionWindow = null,
) {
  const coverPartition = partitionAuthenticatedCoverPreemptionRuntimeLogs(
    runtimeLogs,
    coverPreemptionWindow,
  );
  const sequenceBefore = Number(viewPreemptionWindow?.sequenceBefore || 0);
  const sequenceAfter = Number(viewPreemptionWindow?.sequenceAfter || 0);
  const diagnostics = Array.isArray(viewPreemptionWindow?.preemptions)
    ? viewPreemptionWindow.preemptions.filter((entry) => (
      Number(entry?.sequence || 0) > sequenceBefore
      && Number(entry?.sequence || 0) <= sequenceAfter
      && entry?.reason === 'utility-modal-preemption'
      && normalizeFailedViewUrl(entry?.normalizedUrl)
    ))
    : [];
  const usedDiagnosticSequences = new Set();
  const acceptedIntentionalViewAborts = [];
  const unexpectedRuntimeErrors = [];
  for (const entry of coverPartition.unexpectedRuntimeErrors) {
    const failedUrl = normalizeFailedViewUrl(entry?.url);
    const matches = diagnostics.filter((diagnostic) => (
      !usedDiagnosticSequences.has(Number(diagnostic.sequence))
      && failedUrl === normalizeFailedViewUrl(diagnostic.normalizedUrl)
    ));
    const authenticated = matches.length === 1
      && entry?.kind === 'requestfailed'
      && entry?.type === 'net::ERR_ABORTED'
      && entry?.method === 'GET';
    if (authenticated) {
      usedDiagnosticSequences.add(Number(matches[0].sequence));
      acceptedIntentionalViewAborts.push(entry);
    } else {
      unexpectedRuntimeErrors.push(entry);
    }
  }
  return {
    acceptedIntentionalCoverAborts: coverPartition.acceptedIntentionalCoverAborts,
    acceptedIntentionalViewAborts,
    unexpectedRuntimeErrors,
  };
}

export async function measureRulesOpen(
  settingsModalAppBarActions,
  utilityTabBarActions,
  utilityRulesActions,
  options = {},
) {
  const timeout = Number(options.timeout || 120000);
  await settingsModalAppBarActions.prepareToOpenSettings();
  return measureActionTime(
    async () => {
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('rules');
    },
    async () => {
      await utilityRulesActions.waitForReady({ timeout });
    },
  );
}

export async function measureUtilityTabSwitch(tabKey, utilityTabBarActions, readyAction, options = {}) {
  const timeout = Number(options.timeout || 120000);
  return measureActionTime(
    async () => {
      await utilityTabBarActions.openTab(tabKey);
    },
    async () => {
      await readyAction({ timeout });
    },
  );
}

function formatProblematicTimingSegments(diagnostics) {
  if (!diagnostics || typeof diagnostics !== 'object') {
    return 'missing';
  }
  const segments = [
    `request=${Number(diagnostics.requestMs || 0)}ms`,
    `parse=${Number(diagnostics.parseMs || 0)}ms`,
    `state=${Number(diagnostics.stateCommitMs || 0)}ms`,
    `render=${Number(diagnostics.renderMs || 0)}ms`,
    `total=${Number(diagnostics.totalMs || 0)}ms`,
  ];
  if (diagnostics.itemCount !== undefined) {
    segments.push(`items=${Number(diagnostics.itemCount || 0)}`);
  }
  if (diagnostics.albumKey) {
    segments.push(`album=${String(diagnostics.albumKey)}`);
  }
  if (diagnostics.detailLoaded !== undefined) {
    segments.push(`detailLoaded=${diagnostics.detailLoaded ? 'true' : 'false'}`);
  }
  return segments.join(' | ');
}

export function summarizeProblematicFilesDiagnostics(diagnostics) {
  const summary = diagnostics?.summaryLoad || null;
  const detail = diagnostics?.lastDetailLoad || null;
  return [
    `summary: ${formatProblematicTimingSegments(summary)}`,
    `detail: ${formatProblematicTimingSegments(detail)}`,
  ].join(' || ');
}

export function summarizePeakBytes(memorySummaries) {
  return (memorySummaries || []).reduce((maxValue, summary) => (
    Math.max(maxValue, Number(summary?.peakBytes || 0))
  ), 0);
}
