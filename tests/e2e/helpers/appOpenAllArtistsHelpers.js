import { measureActionTime } from './performanceHelpers.js';
import { waitForLibraryStartupEntryVisible } from './realAppBenchmarkHelpers.js';

/**
 * What a selected start-up shows first, recorded by the page in the frame its gallery first shows: the names its tree
 * holds and whether the relation projection was ready in the payload the view was built from. Started before the
 * navigation, so nothing the page does later can enter it. A windowed root tree is never a selected start-up: null.
 * The look runs at the frame's start, before the page's own frame callbacks, one of which draws the tree. So the tree is
 * read in the task right after that frame: what showed together with the gallery. Only a look that found the gallery
 * gives a promise, because Playwright ends its wait at any promise.
 */
export async function recordSelectedStartup(page, artistName, selectors) {
  const recorded = await page.waitForFunction((expected) => {
    const headings = [...document.querySelectorAll(expected.headingSelector)].map((node) => (node.textContent || '').trim());
    if (!headings.includes(expected.artistName) || !document.querySelector(expected.albumCardSelector)) return null;
    const { startupTiming, marks } = window.__ALBUM_HAVEN_STARTUP_METRICS__ || {};
    if (!marks?.runtime_boot_complete || !startupTiming?.relationProjection) return null;
    const projectionReady = startupTiming.relationProjection.ready;
    const atMs = Math.round(performance.now());
    const readTree = () => {
      const list = document.querySelector(expected.sidebarListSelector);
      const virtualRows = list?.getAttribute('data-sidebar-virtualized') === 'true' ? list.albumHavenSidebarArtistsSource : null;
      const names = Array.isArray(virtualRows)
        ? virtualRows.map((row) => row?.artist)
        : [...document.querySelectorAll(expected.sidebarArtistSelector)].map((node) => node.getAttribute('data-sidebar-artist'));
      return list?.albumHavenSidebarArtistList?.windowed
        ? null : names.map((name) => String(name || '').trim()).filter(Boolean);
    };
    return new Promise((resolve) => {
      setTimeout(() => resolve({ atMs, projectionReady, treeArtists: readTree() }), 0);
    });
  }, { ...selectors, artistName }, { timeout: 120000 });
  return recorded.jsonValue();
}

export async function readStartupDiagnostics(page, selectors) {
  const diagnosticsHandle = await page.waitForFunction((selectors) => {
    const metrics = window.__ALBUM_HAVEN_STARTUP_METRICS__ || {};
    // A completed visible refresh records its mark at its paint, two frames later (startupMetrics.schedulePaintMark);
    // the snapshot waits for that paint instead of reading the frame before it. The mark's time is unchanged.
    if (metrics.initialVisibleRefreshCompleted && !metrics.marks?.initial_visible_refresh_complete) return null;
    const navigationEntry = performance.getEntriesByType('navigation')[0];
    const paintEntries = performance.getEntriesByType('paint');
    const resourceEntries = performance.getEntriesByType('resource');
    const firstContentfulPaint = paintEntries.find((entry) => entry.name === 'first-contentful-paint');
    const rootResources = resourceEntries.filter((entry) => {
      const url = new URL(entry.name, window.location.href);
      return url.origin === window.location.origin
        && ['/bootstrap-data', '/view-data'].includes(url.pathname)
        && !url.searchParams.has('artist')
        && !url.searchParams.has('q');
    });
    const slowSameOriginResources = resourceEntries
      .filter((entry) => new URL(entry.name, window.location.href).origin === window.location.origin)
      .sort((left, right) => right.duration - left.duration)
      .slice(0, 12)
      .map((entry) => ({
        pathname: new URL(entry.name, window.location.href).pathname,
        initiatorType: entry.initiatorType,
        startTime: Math.round(entry.startTime),
        requestStart: Math.round(entry.requestStart),
        responseStart: Math.round(entry.responseStart),
        responseEnd: Math.round(entry.responseEnd),
        duration: Math.round(entry.duration),
        transferSize: entry.transferSize,
      }));
    const decodedArtworkTimes = [...document.querySelectorAll(selectors.coverImageSelector)]
      .filter((element) => element.hasAttribute('data-cover-decoded-at-ms'))
      .map((element) => Number(element.getAttribute('data-cover-decoded-at-ms')))
      .filter((value) => Number.isFinite(value) && value >= 0);
    const rootPayloadReadyMs = Number(
      metrics.marks?.bootstrap_payload_ready?.atMs
      ?? rootResources[0]?.responseEnd
      ?? navigationEntry?.responseEnd,
    );
    return {
      metrics,
      resourceCount: resourceEntries.length,
      navigation: navigationEntry
        ? {
            domContentLoadedEventEnd: Math.round(navigationEntry.domContentLoadedEventEnd),
            requestStart: Math.round(navigationEntry.requestStart),
            responseStart: Math.round(navigationEntry.responseStart),
            loadEventEnd: Math.round(navigationEntry.loadEventEnd),
            responseEnd: Math.round(navigationEntry.responseEnd),
            firstContentfulPaint: firstContentfulPaint
              ? Math.round(firstContentfulPaint.startTime)
              : null,
          }
        : null,
      rootResources: rootResources.map((entry) => ({
        pathname: new URL(entry.name, window.location.href).pathname,
        requestStart: Math.round(entry.startTime),
        responseStart: Math.round(entry.responseStart),
        responseEnd: Math.round(entry.responseEnd),
      })),
      slowSameOriginResources,
      phases: {
        navigationRequestStartMs: Number.isFinite(navigationEntry?.requestStart)
          ? Math.round(navigationEntry.requestStart)
          : null,
        serverResponseMs: Number.isFinite(navigationEntry?.responseEnd)
          ? Math.round(navigationEntry.responseEnd)
          : null,
        appShellRenderMs: Number.isFinite(firstContentfulPaint?.startTime)
          ? Math.round(firstContentfulPaint.startTime)
          : null,
        initialUiFeedbackMs: Number.isFinite(Number(metrics.marks?.startup_ui_feedback_visible?.atMs))
          ? Math.round(Number(metrics.marks.startup_ui_feedback_visible.atMs))
          : null,
        rootPayloadReadyMs: Number.isFinite(rootPayloadReadyMs)
          ? Math.round(rootPayloadReadyMs)
          : null,
        treeReadyMs: null,
        galleryReadyMs: Number.isFinite(Number(metrics.marks?.initial_visible_refresh_complete?.atMs))
          ? Math.round(Number(metrics.marks.initial_visible_refresh_complete.atMs))
          : null,
        firstDecodedArtworkMs: decodedArtworkTimes.length
          ? Math.round(Math.min(...decodedArtworkTimes))
          : null,
      },
    };
  }, selectors);
  return diagnosticsHandle.jsonValue();
}

function startAllArtistsAppOpenFullSidebarProof(galleryActions, navigationPanelActions) {
  const timeout = 120000;
  let treeReadyAtMs = null;
  const fullSidebarMsPromise = measureActionTime(
    async () => {},
    async () => {
      await navigationPanelActions.waitForSidebarFullyHydrated({ timeout });
      // parity-check: allow-read-only-measurement-evaluate -- retain the browser-monotonic full-tree boundary
      treeReadyAtMs = await galleryActions.galleryPage.page.evaluate(() => performance.now());
    },
  );
  const countSynchronizedMsPromise = measureActionTime(
    async () => {},
    async () => navigationPanelActions.waitForSidebarAndAllArtistsCountSynchronized({ timeout }),
  );
  const initialRefreshMsPromise = measureActionTime(
    async () => {},
    async () => galleryActions.waitForInitialRefreshCompleted({ timeout }),
  );

  return async () => {
    const [fullSidebarMs, countSynchronizedMs, initialRefreshMs] = await Promise.all([
      fullSidebarMsPromise,
      countSynchronizedMsPromise,
      initialRefreshMsPromise,
    ]);
    return { fullSidebarMs, countSynchronizedMs, initialRefreshMs, treeReadyAtMs };
  };
}

export async function measureAllArtistsAppOpenVisibleReadiness(galleryActions, navigationPanelActions) {
  const timeout = 120000;
  const startedAt = Date.now();
  let startupEntryState = null;
  let gotoMs = 0;
  let startupSignalMs = 0;
  const navigationMs = await measureActionTime(
    async () => {
      const gotoStartedAt = Date.now();
      await galleryActions.goto('/');
      await galleryActions.switchToAllArtistsFromHome();
      gotoMs = Date.now() - gotoStartedAt;
    },
    async () => {
      const startupSignalStartedAt = Date.now();
      startupEntryState = await waitForLibraryStartupEntryVisible(
        galleryActions.galleryPage.page,
        galleryActions,
        navigationPanelActions,
        { timeout },
      );
      startupSignalMs = Date.now() - startupSignalStartedAt;
    },
  );
  const awaitFullSidebarProof = startAllArtistsAppOpenFullSidebarProof(
    galleryActions,
    navigationPanelActions,
  );
  const visibleRefreshMs = await measureActionTime(
    async () => {},
    async () => galleryActions.waitForInitialVisibleRefreshCompleted({ timeout }),
  );
  const firstSectionsMs = await measureActionTime(
    async () => {},
    async () => galleryActions.waitForInitialAllArtistsSections({
      timeout,
      minimumHeadingCount: 1,
      requireScrollable: false,
    }),
  );
  const coversMs = await measureActionTime(
    async () => {},
    async () => galleryActions.waitForVisibleGalleryCoversLoaded({
      minimumCount: 2,
      timeout,
    }),
  );
  return {
    appOpenTimings: {
      startupEntryVisibleMs: navigationMs,
      visibleUiReadyMs: Date.now() - startedAt,
      navigationMs,
      gotoMs,
      startupSignalMs,
      visibleRefreshMs,
      firstSectionsMs,
      coversMs,
    },
    startupEntryState,
    awaitFullSidebarProof,
  };
}
