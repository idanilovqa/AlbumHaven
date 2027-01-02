import fs from 'node:fs';
import { writeFile } from 'node:fs/promises';
import path from 'node:path';

import { expect, test } from '../support/performanceFixtures.js';
import { requirePostgresRuntimeEnv, waitForPostgresBrowseWarmRoot } from '../helpers/realAppBenchmarkHelpers.js';
import { collectGarbage } from '../helpers/performanceHelpers.js';
import { summarizeChromeTrace } from '../helpers/chromeTraceSummary.js';
import {
  evaluateTimingBudget,
  expectTimingBudgetOutcome,
  formatTimingBudgetOutcome,
  performanceTimingBudget,
  publishJudgedTimings,
} from '../helpers/timingBudget.js';
import { performanceTestTimeout } from '../helpers/performanceTestTimeout.js';

// Owner-approved (2026-12-01, "slightly increase"): 1000 ms target, 400 ms grace, 1400 ms ceiling.
const FIRST_VISIBLE_DECODED_BUDGET = performanceTimingBudget(
  'gallery-artwork-diversity.firstVisibleDecodedMs',
);
// How long the test waits for that frame at all; the budget judges the frame's own time.
const FIRST_VISIBLE_DECODED_WAIT_MS = 30000;
const WINDOW_RECOVERY_BUDGET = performanceTimingBudget(
  'gallery-artwork-diversity.windowRecoveryMs',
);
const SOAK_MODE = process.env.ALBUM_HAVEN_GALLERY_ARTWORK_SOAK === '1';
const TRAVERSAL_STEPS = SOAK_MODE ? 400 : 160;
const TRAVERSAL_CYCLES = SOAK_MODE ? 2 : 1;
const MAX_RETAINED_HEAP_GROWTH_BYTES = 32 * 1024 * 1024;
const MAX_RETAINED_DOM_NODE_GROWTH = 1_500;
const MAX_ACTIVE_COVER_OBJECTS = 48;
const MAX_MOUNTED_GALLERY_CARDS = 48;

// Diagnostic only (6.5, 2026-12-06): the first visible decoded artwork is sometimes ~850 ms slower in the PR
// performance job, in main-thread time no page script accounts for, and never reproduced elsewhere. A fresh
// context repeats the first load once, unmeasured, under a Chrome trace. What the trace says (event names, counts
// and durations) is saved beside this target's results; the raw trace, with every event's arguments, is not kept.
const FIRST_LOAD_TRACE_DIR = path.resolve('test-results/playwright-performance-targets/gallery-artwork-diversity');
const FIRST_LOAD_TRACE_CATEGORIES = [
  'devtools.timeline', 'disabled-by-default-devtools.timeline', 'v8', 'v8.execute',
  'disabled-by-default-v8.compile', 'disabled-by-default-v8.cpu_profiler', 'disabled-by-default-v8.gc',
  'loading', 'blink', 'blink.user_timing',
];

async function traceUnmeasuredFirstLoad({ browser, freshBrowserSession }) {
  const session = await freshBrowserSession.create();
  await browser.startTracing(undefined, { categories: FIRST_LOAD_TRACE_CATEGORIES });
  const startedAt = performance.now();
  let error = null;
  try {
    await session.galleryActions.goto('/?surface=albums');
    await session.galleryActions.galleryPage.waitForFirstDecodedVisibleCover({ timeout: 30000 });
  } catch (caught) {
    error = String(caught?.message || caught).slice(0, 400);
  }
  const firstCoverMs = Math.round(performance.now() - startedAt);
  const summary = summarizeChromeTrace(await browser.stopTracing());
  fs.mkdirSync(FIRST_LOAD_TRACE_DIR, { recursive: true });
  fs.writeFileSync(path.join(FIRST_LOAD_TRACE_DIR, 'unmeasured-first-load-trace-summary.json'), JSON.stringify(summary));
  fs.writeFileSync(path.join(FIRST_LOAD_TRACE_DIR, 'unmeasured-first-load.json'), JSON.stringify({ firstCoverMs, error }));
  console.log(`Unmeasured traced first load: ${firstCoverMs} ms${error ? ` (${error})` : ''}`);
  await session.context.close();
}

// A measured page carries no long-task observer.
test.use({ longTaskEvidence: false, readsCoverBytes: false });

// Opt-in 400x2 diagnostic: set ALBUM_HAVEN_GALLERY_ARTWORK_SOAK=1 for a local/release run.

// PR mode gates memory bounds; the opt-in soak also gates decoded-cover timings.
test('FTC-GALLERY-NAV-036 diagnostic: sustained gallery traversal retains bounded cover objects', async ({
  browser, freshBrowserSession, galleryActions, galleryArtworkDiversityLocalReport, navigationPanelActions, page, stepLogger,
}, testInfo) => {
  test.setTimeout(performanceTestTimeout(600000));
  requirePostgresRuntimeEnv('the sustained gallery memory diagnostic');
  const samples = [];
  const coverRecoveryTimings = [];
  const decodedSources = new Set();
  const encounteredCardKeys = new Set();
  const encounteredAlbumKeys = new Set();
  const pending = new WeakSet();
  const completedPageCursors = new Set();
  const traffic = { pending: 0, started: 0, finished: 0, failed: 0, galleryPages: 0 };
  let firstVisibleDecodedTiming = null;
  let firstVisibleDecodedError = null;
  let firstVisibleDecodedPhases = null;
  let slowestWindowRecoveryTiming = null;
  let origin = null;
  const onRequest = request => {
    if (!origin) return;
    const url = new URL(request.url());
    if (url.origin !== origin) return;
    pending.add(request);
    traffic.pending += 1;
    traffic.started += 1;
    if (url.pathname === '/view-data' && url.searchParams.has('gallery_cursor')) traffic.galleryPages += 1;
  };
  const finish = (request, outcome) => {
    if (!pending.delete(request)) return;
    traffic.pending -= 1;
    traffic[outcome] += 1;
  };
  const onResponse = response => {
    if (response.status() !== 200 || !pending.has(response.request())) return;
    const url = new URL(response.url());
    if (url.pathname === '/view-data' && url.searchParams.has('gallery_cursor')) {
      completedPageCursors.add(url.searchParams.get('gallery_cursor'));
    }
  };
  const onFinished = request => finish(request, 'finished');
  const onFailed = request => finish(request, 'failed');
  const cdp = await page.context().newCDPSession(page);
  page.on('request', onRequest);
  page.on('response', onResponse);
  page.on('requestfinished', onFinished);
  page.on('requestfailed', onFailed);
  const sample = async (phase, step = 0) => {
    // The retained-growth limits compare baseline and idle samples; DOM counters also count detached
    // nodes not yet collected, so those samples follow a collection.
    if (/^(?:baseline|idle-)/u.test(phase)) await collectGarbage(cdp);
    const [heap, domCounters, gallery] = await Promise.all([
      cdp.send('Runtime.getHeapUsage'),
      cdp.send('Memory.getDOMCounters'),
      // parity-check: allow-read-only-measurement-evaluate -- count existing gallery state and DOM without retaining nodes or mutating the app
      page.evaluate(({ cardSelector, scrollSelector }) => {
        const groups = Array.isArray(state.view?.artist_groups) ? state.view.artist_groups : [];
        const cards = document.querySelectorAll(cardSelector);
        const images = [...cards].flatMap(card => [...card.getElementsByTagName('img')]);
        const scroll = document.querySelector(scrollSelector);
        const cover = globalThis.__ALBUM_HAVEN_GALLERY_COVER_CACHE__;
        const scheduler = globalThis.__ALBUM_HAVEN_GALLERY_COVER_SCHEDULER__;
        const previewCache = typeof galleryCoverPreviewCache === 'undefined' ? null : galleryCoverPreviewCache;
        const cardCache = typeof virtualGrid === 'undefined' ? null : virtualGrid.albumCardNodeCache;
        let retainedCardAncestry = null;
        if (cardCache) {
          const cached = [...cardCache.values()];
          const detached = cached.filter(card => !card.isConnected);
          const roots = new Set(detached.map(card => card.getRootNode()));
          let nodes = 0, retainedCards = 0, retainedImages = 0, decodedImages = 0, decodedPixels = 0;
          for (const root of roots) {
            nodes += 1 + root.getElementsByTagName('*').length;
            retainedCards += Number(root.classList?.contains('album-card') || false)
              + root.getElementsByClassName('album-card').length;
            const images = [...root.getElementsByTagName('img')];
            if (root instanceof HTMLImageElement) images.push(root);
            retainedImages += images.length;
            for (const image of images) {
              if (image.complete && image.naturalWidth > 0) {
                decodedImages += 1;
                decodedPixels += image.naturalWidth * image.naturalHeight;
              }
            }
          }
          retainedCardAncestry = {
            cacheEntries: cached.length, connectedCacheEntries: cached.length - detached.length,
            detachedCacheEntries: detached.length,
            detachedEntriesWithParent: detached.filter(card => card.parentNode).length,
            detachedRoots: roots.size, reachableNodes: nodes, reachableCards: retainedCards,
            reachableImages: retainedImages, decodedImages, decodedPixels,
          };
        }
        return {
          documentNodes: document.getElementsByTagName('*').length,
          mountedCards: cards.length, mountedImages: images.length,
          decodedMountedImages: images.filter(image => image.complete && image.naturalWidth > 0).length,
          decodedMountedImageDimensions: images.filter(image => image.complete && image.naturalWidth > 0)
            .map(image => ({ width: image.naturalWidth, height: image.naturalHeight })),
          loadedGroups: groups.length,
          loadedAlbumOccurrences: groups.reduce((count, group) => count + (group.albums?.length || 0), 0),
          scrollTop: scroll?.scrollTop, scrollHeight: scroll?.scrollHeight,
          hasMore: Boolean(state.view?.gallery_page?.has_more),
          activeCoverObjects: cover?.activeCount ?? null,
          coverFallbacks: cover?.fallbackCount ?? null,
          retainedCardAncestry,
          cachePersistence: {
            pendingWriteChainKeys: previewCache?.writeChains?.size ?? null,
            inFlightEntries: previewCache?.inFlight?.size ?? null,
            liveFetches: previewCache?.liveFetches?.size ?? null,
            trackedProductionUrlKeys: previewCache?.latestRequestedProductionUrls?.size ?? null,
            retainedObjectUrlConsumers: previewCache?.objectUrlConsumerCounts?.size ?? null,
            retiredObjectUrls: previewCache?.retiredObjectUrls?.size ?? null,
          },
          scheduler: scheduler ? {
            active: scheduler.active, queuedVisible: scheduler.queuedVisible,
            queuedNear: scheduler.queuedNear, queuedBackground: scheduler.queuedBackground,
          } : null,
        };
      }, { cardSelector: galleryActions.galleryPage.albumCard.cardSelector,
        scrollSelector: galleryActions.galleryPage.galleryScrollSelector }),
    ]);
    const result = { phase, step, at: Date.now(), heap, domCounters, gallery,
      traffic: { ...traffic, distinctSuccessfulGalleryPages: completedPageCursors.size },
      distinctDecodedCoverSources: decodedSources.size,
      distinctEncounteredCardOccurrences: encounteredCardKeys.size,
      distinctEncounteredAlbums: encounteredAlbumKeys.size };
    samples.push(result);
    return result;
  };
  const recordWindowEvidence = window => {
    for (const key of window.visibleCardOccurrenceKeys) encounteredCardKeys.add(key);
    for (const key of window.visibleCardKeys) encounteredAlbumKeys.add(key);
    for (const card of window.decodedCards) decodedSources.add(card.productionSrc);
  };
  const waitForDecodedWindow = async (
    phase,
    step = 0,
    coverStartedAt = null,
  ) => {
    const window = await galleryActions.galleryPage.waitForDecodedProductionCardWindow({
      allowIntentionalNoCoverWindow: true,
      requireEveryExpectedCoverDecoded: true,
    });
    const coverRecoveryMs = Number.isFinite(coverStartedAt)
      ? performance.now() - coverStartedAt
      : null;
    if (coverRecoveryMs !== null && window.candidateCount > 0) {
      coverRecoveryTimings.push({
        phase,
        step,
        timingMs: coverRecoveryMs,
        candidateCount: window.candidateCount,
        decodedCount: window.decodedCards.length,
      });
    }
    recordWindowEvidence(window);
    return window;
  };
  const checkpoint = async (phase, step = 0, decodedWindow = null) => {
    const window = decodedWindow || await waitForDecodedWindow(phase, step);
    const result = await sample(phase, step);
    stepLogger.note(`${phase} step ${step}: heap ${result.heap.usedSize} bytes, ${result.gallery.mountedCards} mounted cards, ${result.gallery.loadedAlbumOccurrences} loaded album occurrences`, 2);
    // Existing application cache contract, also exercised by FTC-COVERS-014.
    expect(result.gallery.activeCoverObjects).not.toBeNull();
    expect(result.gallery.activeCoverObjects).toBeLessThanOrEqual(MAX_ACTIVE_COVER_OBJECTS);
    expect(result.gallery.mountedCards).toBeLessThanOrEqual(MAX_MOUNTED_GALLERY_CARDS);
    expect(result.gallery.cachePersistence.retiredObjectUrls).not.toBeNull();
    expect(result.gallery.cachePersistence.retiredObjectUrls).toBeLessThanOrEqual(
      result.gallery.mountedImages + Number(result.gallery.retainedCardAncestry?.reachableImages || 0),
    );
    return { window };
  };
  const traverse = async (phase, direction) => {
    await stepLogger.step(phase, async () => {
      for (let step = 1; step <= TRAVERSAL_STEPS; step += 1) {
        let before = await galleryActions.readGalleryScrollState();
        if (direction < 0 && before.scrollTop <= 2) break;
        if (direction > 0 && before.scrollTop >= before.maxScrollTop - 2) {
          if (!before.hasMore) break;
          await galleryActions.galleryPage.waitForRootGalleryBoundaryProgress(before);
          before = await galleryActions.readGalleryScrollState();
        }
        const deadline = Date.now() + 5000;
        const coverStartedAt = performance.now();
        const wheel = () => galleryActions.scrollGalleryBy(
          direction * Math.max(240, Math.round(before.clientHeight * 0.75)),
          { timeout: Math.max(1, deadline - Date.now()) },
        );
        await wheel();
        await galleryActions.galleryPage.waitForGalleryScrollMovement(before.scrollTop, direction, {
          deadline, previousMaxScrollTop: before.maxScrollTop, onExtentExpanded: wheel,
        });
        const windowState = await waitForDecodedWindow(
          phase,
          step,
          coverStartedAt,
        );
        if (step % 8 === 0) await checkpoint(phase, step, windowState);
      }
      await checkpoint(`${phase}-end`);
    });
  };
  // Diagnostic only: a CPU profile and a Chrome performance trace of the load up to the first decoded
  // artwork, so a long startup frame that its few attributed scripts do not explain shows where the time
  // went (script, parse, GC, image decode or raster). The profile is kept; of the trace, its summary.
  const traceBrowser = page.context().browser();
  const traceSummaryPath = testInfo.outputPath('first-visible-decoded.trace-summary.json');
  let firstVisibleCpuProfile = { captured: false };
  let firstVisibleTrace = { captured: false };
  const failed = error => ({ captured: false, error: String(error?.message || error) });
  const stopFirstVisibleDiagnostics = async () => {
    if (firstVisibleTrace.started) {
      firstVisibleTrace.started = false;
      try {
        await writeFile(traceSummaryPath, JSON.stringify(summarizeChromeTrace(await traceBrowser.stopTracing())));
        await testInfo.attach('first-visible-decoded-trace-summary', { path: traceSummaryPath, contentType: 'application/json' });
        firstVisibleTrace = { captured: true };
      } catch (error) {
        firstVisibleTrace = failed(error);
      }
    }
    if (!firstVisibleCpuProfile.started) return;
    firstVisibleCpuProfile.started = false;
    try {
      const { profile } = await cdp.send('Profiler.stop');
      const path = testInfo.outputPath('first-visible-decoded.cpuprofile');
      await writeFile(path, JSON.stringify(profile));
      await testInfo.attach('first-visible-decoded-cpuprofile', { path, contentType: 'application/json' });
      firstVisibleCpuProfile = { captured: true, samples: profile.samples?.length ?? 0 };
    } catch (error) {
      firstVisibleCpuProfile = failed(error);
    }
  };
  try {
    try {
      if (!traceBrowser) throw new Error('no Browser for this context');
      await traceBrowser.startTracing(page, {
        screenshots: false,
        categories: ['devtools.timeline', 'disabled-by-default-devtools.timeline', 'blink', 'loading', 'v8', 'toplevel'],
      });
      firstVisibleTrace = { captured: false, started: true };
    } catch (error) {
      firstVisibleTrace = failed(error);
    }
    try {
      await cdp.send('Profiler.enable');
      await cdp.send('Profiler.start');
      firstVisibleCpuProfile = { captured: false, started: true };
    } catch (error) {
      firstVisibleCpuProfile = failed(error);
    }
    const firstVisibleDecodedStartedAt = performance.now();
    await galleryActions.goto('/?surface=albums');
    origin = new URL(page.url()).origin;
    try {
      await galleryActions.galleryPage.waitForFirstDecodedVisibleCover({ timeout: FIRST_VISIBLE_DECODED_WAIT_MS });
    } catch (error) {
      firstVisibleDecodedError = error;
    }
    const firstVisibleDecodedNoticedMs = performance.now() - firstVisibleDecodedStartedAt;
    // Read before the phases below, so its page time stays as close as possible to the measured first decode.
    const decodedVisibleCovers = await galleryActions.galleryPage.readDecodedVisibleCovers();
    // The time judged is the browser's own: when it painted the first of those covers, in ms after navigation start.
    // The wait above only says that one is shown; on a busy runner it noticed the cover hundreds of milliseconds
    // after the paint (run 49831260117: painted at 912 ms, noticed at 1629 ms).
    const firstVisibleCoverPaint = firstVisibleDecodedError
      ? null
      : await galleryActions.galleryPage.readFirstGalleryCoverPaint(decodedVisibleCovers.sources);
    if (!firstVisibleDecodedError && !firstVisibleCoverPaint) {
      firstVisibleDecodedError = new Error('The browser recorded no paint of a visible decoded gallery cover.');
    }
    firstVisibleDecodedTiming = evaluateTimingBudget(
      firstVisibleCoverPaint?.renderTime ?? firstVisibleDecodedNoticedMs,
      FIRST_VISIBLE_DECODED_BUDGET,
    );
    galleryArtworkDiversityLocalReport.recordMeasuredTiming(
      FIRST_VISIBLE_DECODED_BUDGET, 'firstVisibleDecodedMs', firstVisibleDecodedTiming.actualMs);
    console.log(`First visible decoded artwork: painted ${JSON.stringify(firstVisibleCoverPaint)}, noticed at ${
      Math.round(firstVisibleDecodedNoticedMs)} ms`);
    await stopFirstVisibleDiagnostics();
    // parity-check: allow-read-only-measurement-evaluate -- reads the browser's own navigation and resource timings
    firstVisibleDecodedPhases = await page.evaluate(async ({ readAt, sources }) => {
      const nav = performance.getEntriesByType('navigation')[0];
      const bufferedEntries = (type) => new Promise((resolve) => {
        if (!PerformanceObserver.supportedEntryTypes?.includes(type)) {
          resolve(null);
          return;
        }
        const entries = [];
        const observer = new PerformanceObserver((list) => entries.push(...list.getEntries()));
        observer.observe({ type, buffered: true });
        setTimeout(() => {
          entries.push(...observer.takeRecords());
          observer.disconnect();
          resolve(entries);
        }, 50);
      });
      const [longFrames, contentfulPaints] = await Promise.all([
        // The page's long frames since navigation: what held its main thread, script or style and layout.
        bufferedEntries('long-animation-frame'),
        // A cover that was the page's largest paint carries its own load and render (decoded and painted) times.
        bufferedEntries('largest-contentful-paint'),
      ]);
      const at = (value) => Math.round(Number(value) || 0);
      const resources = performance.getEntriesByType('resource');
      const lastEnd = (filter) => at(Math.max(0, ...resources.filter(filter).map((entry) => entry.responseEnd)));
      const bundle = resources.find((entry) => entry.name.includes('/static/js/runtime-bundle.js'));
      const covers = resources.filter((entry) => new URL(entry.name).pathname.startsWith('/cover/'));
      // Of the visible decoded covers, the one whose response ended first: the likeliest first decode.
      const [firstDecodedCover] = sources
        .map((source) => ({ source, entry: performance.getEntriesByName(source, 'resource')[0] }))
        .sort((left, right) => (left.entry?.responseEnd ?? Infinity) - (right.entry?.responseEnd ?? Infinity));
      const coverPaint = contentfulPaints?.filter((entry) => sources.includes(entry.url)).at(-1);
      return {
        responseStart: at(nav?.responseStart), responseEnd: at(nav?.responseEnd),
        domInteractive: at(nav?.domInteractive), domContentLoaded: at(nav?.domContentLoadedEventEnd),
        staticRequests: resources.filter((entry) => new URL(entry.name).pathname.startsWith('/static/')).length,
        lastStylesheetEnd: lastEnd((entry) => entry.initiatorType === 'link' && entry.name.includes('.css')),
        // The parser-blocking scripts: a late end here is the server, a late domInteractive without one the browser.
        blockingScriptsEnd: lastEnd((entry) => /\/static\/js\/(return-place|client-layout-bootstrap)\.js/.test(entry.name)),
        bundleEnd: at(bundle?.responseEnd),
        firstCoverRequest: at(Math.min(...covers.map((entry) => entry.startTime))),
        now: at(performance.now()),
        // Decoded visible covers when the wait returned; the first decode came no later than decodedCoversReadAt.
        decodedVisibleCovers: sources.length,
        decodedCoversReadAt: at(readAt),
        firstDecodedCover: firstDecodedCover && {
          path: new URL(firstDecodedCover.source).pathname,
          requestStart: firstDecodedCover.entry ? at(firstDecodedCover.entry.requestStart) : null,
          responseStart: firstDecodedCover.entry ? at(firstDecodedCover.entry.responseStart) : null,
          responseEnd: firstDecodedCover.entry ? at(firstDecodedCover.entry.responseEnd) : null,
        },
        coverPaint: coverPaint && {
          path: new URL(coverPaint.url).pathname,
          loadTime: at(coverPaint.loadTime),
          renderTime: at(coverPaint.renderTime),
        },
        longFrames: longFrames && longFrames.slice(0, 12).map((frame) => ({
          start: at(frame.startTime), duration: at(frame.duration), blocking: at(frame.blockingDuration),
          styleAndLayout: frame.styleAndLayoutStart ? at(frame.startTime + frame.duration - frame.styleAndLayoutStart) : 0,
          scripts: frame.scripts.slice(0, 4).map((script) => ({
            source: `${script.invokerType}:${String(script.sourceURL || script.invoker || '').replace(/^.*\/static\//, '')}`,
            duration: at(script.duration), forcedLayout: at(script.forcedStyleAndLayoutDuration),
          })),
        })),
      };
    }, decodedVisibleCovers);
    console.log(`First visible decoded artwork phases: ${JSON.stringify(firstVisibleDecodedPhases)}`);
    await traceUnmeasuredFirstLoad({ browser, freshBrowserSession });
    if (firstVisibleDecodedError) {
      expectTimingBudgetOutcome(
        expect,
        firstVisibleDecodedTiming,
        'First visible decoded gallery artwork',
      );
      throw firstVisibleDecodedError;
    }
    await navigationPanelActions.waitForSidebarFullyHydrated({ timeout: 120000 });
    await galleryActions.waitForInitialAllArtistsSections({ timeout: 120000 });
    const baselineWindow = await galleryActions.galleryPage.waitForDecodedProductionCardWindow({
      allowIntentionalNoCoverWindow: true,
      requireEveryExpectedCoverDecoded: true,
    });
    recordWindowEvidence(baselineWindow);
    const baseline = await checkpoint('baseline', 0, baselineWindow);
    await waitForPostgresBrowseWarmRoot(page, galleryActions, navigationPanelActions);
    // Owner 2026-12-13: the Artist Tree is folded before the long scroll. A folded tree keeps the side bar's view rail
    // from auto-hiding, so its timed refit never lands mid-traversal and moves the anchored scroll position against
    // a step.
    await stepLogger.step('Fold the Artist Tree before the traversal', async () => {
      await navigationPanelActions.foldArtistTreeAndSettle();
      await galleryActions.galleryPage.waitForVirtualGalleryMeasurementSettled();
    });
    for (let cycle = 1; cycle <= TRAVERSAL_CYCLES; cycle += 1) {
      await traverse(`forward-${cycle}`, 1);
      await traverse(`reverse-${cycle}`, -1);
      await galleryActions.waitForCoverSchedulerIdle();
      await sample(`idle-${cycle}-start`);
      // Explicit idle observation window, not a readiness substitute or timing exclusion.
      await page.waitForTimeout(15000);
      await checkpoint(`idle-${cycle}-end`);
    }
    expect(completedPageCursors.size, 'Traversal must receive multiple distinct continuation pages.').toBeGreaterThanOrEqual(2);
    expect(decodedSources.size, 'Traversal must exceed the existing 48-object cover cache.').toBeGreaterThan(48);
    expect(encounteredCardKeys.size,
      `Traversal must encounter over ${SOAK_MODE ? 1000 : 300} distinct visible card occurrences, including no-art cards.`)
      .toBeGreaterThan(SOAK_MODE ? 1000 : 300);
    expect(coverRecoveryTimings.length, 'Traversal must time many decoded cover windows.').toBeGreaterThan(20);
    const baselineSample = samples.find(sample => sample.phase === 'baseline');
    const idleSamples = samples.filter(sample => /^idle-\d+-end$/u.test(sample.phase));
    const retainedSample = idleSamples.at(-1);
    expect(retainedSample.heap.usedSize - baselineSample.heap.usedSize)
      .toBeLessThanOrEqual(MAX_RETAINED_HEAP_GROWTH_BYTES);
    expect(retainedSample.domCounters.nodes - baselineSample.domCounters.nodes)
      .toBeLessThanOrEqual(MAX_RETAINED_DOM_NODE_GROWTH);
    if (SOAK_MODE) {
      expect(idleSamples).toHaveLength(2);
      expect(idleSamples[1].heap.usedSize - idleSamples[0].heap.usedSize)
        .toBeLessThanOrEqual(MAX_RETAINED_HEAP_GROWTH_BYTES);
      expect(idleSamples[1].domCounters.nodes - idleSamples[0].domCounters.nodes)
        .toBeLessThanOrEqual(MAX_RETAINED_DOM_NODE_GROWTH);
    }
    const slowestWindowRecovery = coverRecoveryTimings.reduce(
      (slowest, timing) => timing.timingMs > slowest.timingMs ? timing : slowest,
    );
    slowestWindowRecoveryTiming = evaluateTimingBudget(
      slowestWindowRecovery.timingMs,
      WINDOW_RECOVERY_BUDGET,
    );
    galleryArtworkDiversityLocalReport.recordMeasuredTiming(
      WINDOW_RECOVERY_BUDGET, 'windowRecoveryMaximumMs', slowestWindowRecoveryTiming.actualMs);
    console.log(formatTimingBudgetOutcome(
      'First visible decoded gallery artwork',
      firstVisibleDecodedTiming,
    ));
    console.log(formatTimingBudgetOutcome(
      `Slowest decoded gallery window (${slowestWindowRecovery.phase} ${slowestWindowRecovery.step})`,
      slowestWindowRecoveryTiming,
    ));
    expect(baseline.window.decodedCards.length).toBeGreaterThan(0);
    // Owner-approved (2026-11-29): every performance target blocks on a hard-fail, in PR mode as in soak mode.
    expectTimingBudgetOutcome(expect, firstVisibleDecodedTiming, 'First visible decoded gallery artwork');
    expectTimingBudgetOutcome(expect, slowestWindowRecoveryTiming, 'Slowest decoded gallery window');
  } finally {
    page.off('request', onRequest);
    page.off('response', onResponse);
    page.off('requestfinished', onFinished);
    page.off('requestfailed', onFailed);
    await stopFirstVisibleDiagnostics();
    try {
      if (!page.isClosed()) await sample('final');
    } catch {
      samples.push({ phase: 'final', unavailable: true });
    }
    // The fold is an account preference: restore it so later tests for this account start expanded.
    try {
      if (!page.isClosed()) await navigationPanelActions.setArtistTreeFolded(false);
    } catch (error) {
      console.log(`Artist Tree fold not restored: ${String(error?.message || error).slice(0, 200)}`);
    }
    try {
      await testInfo.attach('gallery-memory-diagnostic', {
        body: Buffer.from(JSON.stringify({
          firstVisibleCoverReadinessGated: true, windowRecoveryBudgetGated: true,
          memoryBoundsGated: true, forcedGarbageCollection: false,
          soakMode: SOAK_MODE, traversalSteps: TRAVERSAL_STEPS, traversalCycles: TRAVERSAL_CYCLES,
          firstVisibleDecodedTiming, firstVisibleDecodedPhases, firstVisibleCpuProfile, firstVisibleTrace,
          slowestWindowRecoveryTiming, coverRecoveryTimings,
          unavailableMetrics: ['renderer-private-bytes: no reliable page PID mapping',
            'decoded-image-bytes', 'detached-DOM-node-count', 'observer-count'],
          cardCoverageScope: 'cumulative visible section-key plus card-key occurrences, including no-art; repeat visits count once; distinct album keys and retained occurrences are separate telemetry',
          domCountersScope: 'CDP document/node/listener totals; not a detached-node count',
          cachePersistenceScope: 'writeChains counts pending keys, not queued jobs; scheduler idle is separate',
          retainedCardAncestryScope: 'DOM reachable from detached cached cards; natural pixels are not measured image memory; temporary references discarded after snapshot',
          imageDimensionsScope: 'natural dimensions of currently decoded mounted images, not source art or retained image memory',
          samples,
        }, null, 2)), contentType: 'application/json',
      });
    } finally {
      try { await cdp.detach(); } catch (error) { if (!page.isClosed()) throw error; }
    }
  }
  // After the diagnostic's own final sample and attachment: the rows add nothing to what it measures.
  await publishJudgedTimings(galleryArtworkDiversityLocalReport, [
    ['firstVisibleDecodedMs', 'First visible decoded gallery artwork', FIRST_VISIBLE_DECODED_BUDGET, firstVisibleDecodedTiming.actualMs],
    ['windowRecoveryMaximumMs', 'Slowest decoded gallery window (maximum of the traversal)', WINDOW_RECOVERY_BUDGET, slowestWindowRecoveryTiming.actualMs],
  ]);
});
