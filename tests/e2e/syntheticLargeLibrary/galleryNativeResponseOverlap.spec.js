import { expect, test } from '../support/performanceFixtures.js';
import {
  analyzeNativeScrollGesture,
  GalleryRegressions,
  keepWheelActiveUntilResponseBoundary as startWheelInputUntilResponseBoundary,
  normalizeCdpResponseEpoch,
  nativeScrollDisplacementMatchesCommand,
  nativeScrollStepsMatchCommand,
} from '../poms/galleryRegressions.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import {
  failureIncludes,
  finalizeResponseOverlapCleanup,
} from '../helpers/failureSafeCleanup.js';
import { waitForLibraryStartupEntryVisible } from '../helpers/realAppBenchmarkHelpers.js';
import { createWatchedAlbumFixture, waitForReplayedLibraryChanges } from '../helpers/libraryFilesystemWatcherFixture.js';
import { observeGalleryTraffic, readGalleryRuntimeState } from '../helpers/passiveGalleryDiagnostics.js';
import { isSearchLooseTracksPrefetchUrl } from '../helpers/productionViewObserver.js';
import { planHeldDragForObservedHeights, prepositionSwipeDistance, waitForOpenRootPages } from '../helpers/heldTouchDragPlan.js';

const PREFETCH_VIEWPORTS = 8;
// Root pages the mobile preposition may load to find an artist section that holds the held drag.
const HELD_DRAG_ROOT_PAGES = 4;
const FULL_REFRESH_SEARCH_QUERY = 'Neal Morse';
const TOUCH_ACTIVATION_DISTANCE = 15;
const STATIONARY_TOUCH_FRAMES = 12;
const RESPONSE_BOUNDARY_TIMEOUT_MS = 15_000;

function isRootContinuationUrl(candidateUrl) {
  const url = new URL(candidateUrl);
  return url.pathname.endsWith('/view-data') && url.searchParams.has('gallery_cursor');
}

function isRootContinuation(response) {
  return isRootContinuationUrl(response.url());
}

function isFullSearchRefreshUrl(candidateUrl, query) {
  const url = new URL(candidateUrl);
  // The search's Loose Tracks prefetch shares the URL's query but never answers for the gallery.
  return url.pathname.endsWith('/view-data')
    && !url.searchParams.has('gallery_cursor')
    && !isSearchLooseTracksPrefetchUrl(url)
    && String(url.searchParams.get('q') || '').trim() === query;
}

function isFullSearchRefresh(response, query) {
  return isFullSearchRefreshUrl(response.url(), query);
}

async function observeResponseBoundary(cdp, matchesUrl) {
  await cdp.send('Network.enable');
  let onResponse;
  const responseAt = new Promise((resolve, reject) => {
    onResponse = (event) => {
      if (!matchesUrl(String(event.response?.url || ''))) return;
      const epoch = normalizeCdpResponseEpoch(event.response.responseTime);
      if (epoch === null) {
        reject(new Error('Browser response boundary requires a valid responseTime.'));
        return;
      }
      resolve(epoch);
    };
    cdp.on('Network.responseReceived', onResponse);
  });
  return {
    responseAt,
    dispose() {
      cdp.off('Network.responseReceived', onResponse);
    },
  };
}

// Failure-only evidence: what the page asked for and why it did or did not refresh or page.
async function attachFailureDiagnostics(testInfo, page, traffic, name) {
  let runtimeState = null;
  try {
    runtimeState = await readGalleryRuntimeState(page);
  } catch (error) {
    runtimeState = { readError: String(error?.message || error) };
  }
  await testInfo.attach(name, {
    body: JSON.stringify({ runtimeState, traffic: await traffic.finish() }),
    contentType: 'application/json',
  });
}

async function openRootGallery(page, galleryActions, navigationPanelActions, view) {
  const ui = new GalleryRegressions(page);
  await galleryActions.goto('/?surface=albums&all_artists=1');
  await waitForLibraryStartupEntryVisible(page, galleryActions, navigationPanelActions, {
    timeout: 120000,
  });
  await navigationPanelActions.waitForSidebarFullyHydrated({ timeout: 120000 });
  await galleryActions.waitForInitialRefreshCompleted({ timeout: 120000 });
  await new MobileLayoutPage(page).selectView(view);
  return ui;
}

async function readLoadedAlbumCount(page) {
  // parity-check: allow-read-only-measurement-evaluate -- prove production continuation merges after native input settles
  return page.evaluate(() => flattenVisibleAlbums().length);
}

// The bounded event list can turn over between reads while the wheel keeps the grid busy, so the
// deferral is read from the grid's latest event of that type.
async function readDeferredGroupUpdate(galleryActions, afterSequence) {
  const diagnostics = await galleryActions.readVirtualGridDiagnostics();
  const event = diagnostics?.lastByType?.['group-update-deferred'];
  return event && Number(event.sequence || 0) > Number(afterSequence || 0) ? event : null;
}

async function readLatestDiagnosticSequence(galleryActions) {
  const diagnostics = await galleryActions.readVirtualGridDiagnostics();
  const events = Array.isArray(diagnostics?.events) ? diagnostics.events : [];
  return events.reduce(
    (latest, event) => Math.max(latest, Number(event.sequence || 0)),
    0,
  );
}

// Response headers are not the commit: the body, parse and merge can land after
// the 96 ms settle window, when merging immediately is correct. A gesture that
// must overlap the merge stays alive until production has deferred the update.
// The boundary hands on the event it saw.
function deferredUpdateBoundary(galleryActions, afterSequence, responseAt) {
  return responseAt.then(async (epoch) => {
    const deadline = Date.now() + RESPONSE_BOUNDARY_TIMEOUT_MS;
    let deferredEvent = null;
    while (Date.now() < deadline) {
      deferredEvent = await readDeferredGroupUpdate(galleryActions, afterSequence);
      if (deferredEvent) break;
      await new Promise(resolve => setTimeout(resolve, 8));
    }
    return { responseAt: epoch, deferredEvent };
  });
}

async function waitForDeferredGroupUpdate(galleryActions, afterSequence) {
  let deferredEvent = null;
  await expect.poll(async () => {
    deferredEvent = await readDeferredGroupUpdate(galleryActions, afterSequence);
    return Boolean(deferredEvent);
  }, {
    intervals: [0, 8, 16, 32],
    timeout: 2000,
  }).toBe(true);
  return deferredEvent;
}

async function waitForDeferredReplay(galleryActions, deferredEvent) {
  await expect.poll(async () => {
    const diagnostics = await galleryActions.readVirtualGridDiagnostics();
    return Number(diagnostics?.latestRender?.renderGeneration || 0);
  }, {
    intervals: [16, 32, 64],
    timeout: 5000,
  }).toBeGreaterThan(Number(deferredEvent?.renderGeneration || 0));
}

function keepWheelActiveUntilResponseBoundary(ui, page, responseAt, onWheel) {
  return startWheelInputUntilResponseBoundary(
    ui,
    page,
    responseAt,
    onWheel,
    { timeoutMs: RESPONSE_BOUNDARY_TIMEOUT_MS },
  );
}

function expectStableOverlap(samples, commandedDistance, maximumForwardStep) {
  expect(samples.length).toBeGreaterThan(5);
  expect(samples.filter(sample => !sample.connected)).toEqual([]);
  const evidence = analyzeNativeScrollGesture(samples, 1);
  expect(evidence.anchorReplacementIndexes, JSON.stringify(samples)).toEqual([]);
  expect(evidence.maxReverseVisibleDrift, JSON.stringify(samples)).toBe(0);
  expect(evidence.firstMovementIndex, JSON.stringify({ evidence, samples })).toBeGreaterThan(0);
  expect(
    nativeScrollDisplacementMatchesCommand(evidence.signedTotalDisplacement, commandedDistance),
    JSON.stringify({ commandedDistance, evidence, samples }),
  ).toBe(true);
  expect(
    nativeScrollStepsMatchCommand(evidence.signedStepDeltas, maximumForwardStep),
    JSON.stringify({ maximumForwardStep, evidence, samples }),
  ).toBe(true);
}

async function positionWithWheelBeforeContinuation(ui, page) {
  const box = await ui.galleryScroll.boundingBox();
  if (!box) throw new Error('Gallery scroll surface is not visible.');
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  for (let step = 0; step < 100; step += 1) {
    // Measure only between pages: a page landing during this step extends the gallery under it.
    await expect.poll(
      async () => (await ui.readContinuationGeometry()).pageRequestInFlight,
      { intervals: [16, 32, 64], timeout: RESPONSE_BOUNDARY_TIMEOUT_MS },
    ).toBe(false);
    const geometry = await ui.readContinuationGeometry();
    const lower = geometry.viewport * (PREFETCH_VIEWPORTS + 0.15);
    const upper = geometry.viewport * (PREFETCH_VIEWPORTS + 0.35);
    if (geometry.remaining >= lower && geometry.remaining <= upper) return;
    if (geometry.remaining < lower) {
      const loadedBefore = await readLoadedAlbumCount(page);
      let retryDelta = 1;
      await expect.poll(
        async () => {
          await page.mouse.wheel(0, retryDelta);
          retryDelta *= -1;
          return readLoadedAlbumCount(page);
        },
        { intervals: [64, 128, 250], timeout: RESPONSE_BOUNDARY_TIMEOUT_MS },
      ).toBeGreaterThan(loadedBefore);
      continue;
    }
    await page.mouse.wheel(0, Math.min(480, Math.max(32, geometry.remaining - upper)));
    // The wheel moves the gallery down; a page that lands meanwhile only lengthens what remains.
    await expect.poll(
      async () => (await ui.readContinuationGeometry()).scrollTop,
      { intervals: [0, 8, 16, 32], timeout: 2000 },
    ).toBeGreaterThan(geometry.scrollTop);
  }
  throw new Error('Desktop preposition did not reach the continuation boundary.');
}

async function dispatchTouchSwipe(ui, cdp, point, startY, endY) {
  await cdp.send('Input.dispatchTouchEvent', {
    type: 'touchStart',
    touchPoints: [point(startY)],
  });
  for (let step = 1; step <= 12; step += 1) {
    const y = Math.round(startY + ((endY - startY) * step) / 12);
    await cdp.send('Input.dispatchTouchEvent', {
      type: 'touchMove',
      touchPoints: [point(y)],
    });
    await ui.waitForAnimationFrame();
  }
  for (let frame = 0; frame < STATIONARY_TOUCH_FRAMES; frame += 1) {
    await cdp.send('Input.dispatchTouchEvent', {
      type: 'touchMove',
      touchPoints: [point(endY)],
    });
    await ui.waitForAnimationFrame();
  }
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
}

// The held drag must cross the continuation threshold while one artist stays at the gallery top:
// the bar's height follows that artist's name (owner: keep today's bar), so a drag that reaches the
// next artist resizes the gallery and moves the app's own threshold under the gesture. A plan is made
// for each gallery height seen so far and holds only if the bar settled at its start gives that height.
// When no plan holds at this threshold, the next root page moves the threshold into later artist sections.
async function positionForSingleArtistHeldDrag(ui, cdp, point, lowerY, upperY, page) {
  const observedHeights = [];
  const sections = [];
  let wheelTravels = true;
  await waitForOpenRootPages({
    readGeometry: () => ui.readContinuationGeometry(),
    readLoaded: () => readLoadedAlbumCount(page),
    waitForFrame: () => ui.waitForAnimationFrame(),
    waitUntil: (landed) => expect.poll(landed, { intervals: [64, 128, 250], timeout: RESPONSE_BOUNDARY_TIMEOUT_MS }).toBe(true),
  }, PREFETCH_VIEWPORTS);
  for (let rootPage = 0; rootPage < HELD_DRAG_ROOT_PAGES; rootPage += 1) {
    if (rootPage > 0) await swipeIntoNextRootPage(ui, cdp, point, lowerY, page);
    const rejected = [];
    let candidates = [];
    let geometry;
    let previousGap = Infinity;
    let stalledSwipes = 0;
    for (let swipes = 0; ;) {
      const bar = await ui.waitForGalleryBarSettled();
      geometry = await ui.readGalleryContextGeometry();
      observedHeights.push(geometry.clientHeight);
      const remaining = geometry.scrollHeight - geometry.scrollTop - geometry.clientHeight;
      if (remaining <= geometry.clientHeight * PREFETCH_VIEWPORTS) {
        throw new Error(`Mobile preposition crossed the continuation boundary: ${JSON.stringify({ geometry, bar, rejected, sections })}`);
      }
      candidates = planHeldDragForObservedHeights(
        geometry,
        observedHeights,
        rejected.map(entry => entry.clientHeight),
        { prefetchViewports: PREFETCH_VIEWPORTS, maximumDragRatio: 0.38 },
      );
      const current = candidates.find(candidate => candidate.clientHeight === geometry.clientHeight);
      if (current?.plan.feasible && current.plan.inStartBand && bar.kind === 'artist') {
        return { bar, plan: current.plan };
      }
      const next = candidates.find(candidate => candidate.plan.feasible);
      if (!next) break;
      if (next.plan.inStartBand) {
        // At this start the settled bar gives another gallery height, so this plan's threshold is wrong.
        rejected.push({ clientHeight: next.clientHeight, settledClientHeight: geometry.clientHeight, bar, plan: next.plan });
        continue;
      }
      // A loaded root page can put the start tens of thousands of pixels ahead, so the limit is on
      // swipes that stop closing the gap, not on how many 280 px swipes the travel needs.
      const gap = Math.abs(next.plan.target - geometry.scrollTop);
      stalledSwipes = gap < previousGap - 1 ? 0 : stalledSwipes + 1;
      previousGap = gap;
      if (stalledSwipes >= 8 || swipes >= 400) {
        throw new Error(`Mobile preposition did not reach a single-artist drag start: ${JSON.stringify({
          swipes, stalledSwipes, candidates, rejected, sections,
        })}`);
      }
      // A root page puts the next start tens of thousands of pixels ahead: 280 px swipes took over a
      // minute per page, so the far travel is one native wheel scroll that stops a viewport short of
      // the start, and the swipes below only fine-tune. The held drag itself is always a touch.
      const travel = next.plan.target - geometry.scrollTop;
      if (wheelTravels && Math.abs(travel) > geometry.clientHeight * 2) {
        await page.mouse.move(point(lowerY).x, lowerY);
        await page.mouse.wheel(0, travel - Math.sign(travel) * geometry.clientHeight);
        await ui.waitForNativeScrollSettled({ maximumFrames: 240 });
        const travelled = (await ui.readGalleryContextGeometry()).scrollTop - geometry.scrollTop;
        if (Math.abs(travelled) < 1) wheelTravels = false;
        swipes += 1;
        continue;
      }
      const distance = prepositionSwipeDistance(next.plan, geometry.scrollTop);
      if (distance > 0) {
        await dispatchTouchSwipe(ui, cdp, point, lowerY, lowerY - distance - TOUCH_ACTIVATION_DISTANCE);
      } else {
        await dispatchTouchSwipe(ui, cdp, point, upperY, upperY - distance + TOUCH_ACTIVATION_DISTANCE);
      }
      await ui.waitForNativeScrollSettled();
      swipes += 1;
    }
    sections.push({ scrollTop: geometry.scrollTop, scrollHeight: geometry.scrollHeight, candidates, rejected });
  }
  throw new Error(`No artist section in ${HELD_DRAG_ROOT_PAGES} root pages holds a held drag across the continuation threshold: ${
    JSON.stringify({ observedHeights: [...new Set(observedHeights)], sections })}`);
}

// Swipes just past the continuation threshold and waits until the next root page has merged and the
// gallery again ends more than the prefetch distance below the viewport.
async function swipeIntoNextRootPage(ui, cdp, point, lowerY, page) {
  const loadedBefore = await readLoadedAlbumCount(page);
  await expect.poll(async () => {
    const geometry = await ui.readContinuationGeometry();
    const beyondThreshold = geometry.remaining - geometry.viewport * PREFETCH_VIEWPORTS;
    if (await readLoadedAlbumCount(page) > loadedBefore) {
      return !geometry.pageRequestInFlight && beyondThreshold > 0;
    }
    if (!geometry.pageRequestInFlight && beyondThreshold > -32) {
      const distance = Math.round(Math.min(280, Math.max(32, beyondThreshold + 32)));
      await dispatchTouchSwipe(ui, cdp, point, lowerY, lowerY - distance - TOUCH_ACTIVATION_DISTANCE);
      await ui.waitForNativeScrollSettled();
    }
    return false;
  }, { intervals: [64, 128, 250], timeout: RESPONSE_BOUNDARY_TIMEOUT_MS }).toBe(true);
}

test.describe('FTC-GALLERY-NAV-035 synthetic-large native response overlap', () => {
  test.describe('mobile Cards', () => {
    test.use({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });

    test('real continuation response during held touch keeps gallery coordinates stable', async ({
      galleryActions, navigationPanelActions, page,
    }, testInfo) => {
      const ui = await openRootGallery(page, galleryActions, navigationPanelActions, 'cards');
      const traffic = observeGalleryTraffic(page);
      const initialBox = await ui.galleryScroll.boundingBox();
      if (!initialBox) throw new Error('Gallery scroll surface is not visible.');
      const cdp = await page.context().newCDPSession(page);
      const x = Math.round(initialBox.x + initialBox.width / 2);
      const point = y => ({ x, y, radiusX: 1, radiusY: 1, force: 1, id: 1 });
      // Drag points come from the gallery as the drag will see it, after the bar settles.
      let lowerY = Math.round(initialBox.y + initialBox.height * 0.72);
      let upperY = Math.round(initialBox.y + initialBox.height * 0.34);
      let activatedY;
      let touchEndY;
      let barDuringDrag = null;
      let dragPlan = null;
    let responseBoundary;
      let touchActive = false;
      let observation;
    let originalFailure = null;
      let samples;
      try {
        ({ bar: barDuringDrag, plan: dragPlan } = await positionForSingleArtistHeldDrag(
          ui, cdp, point, lowerY, upperY, page,
        ));
        const box = await ui.galleryScroll.boundingBox();
        if (!box) throw new Error('Gallery scroll surface is not visible.');
        lowerY = Math.round(box.y + box.height * 0.72);
        upperY = lowerY - dragPlan.drag;
        activatedY = lowerY - TOUCH_ACTIVATION_DISTANCE;
        touchEndY = upperY - TOUCH_ACTIVATION_DISTANCE;
        const loadedBefore = await readLoadedAlbumCount(page);
      await cdp.send('Input.dispatchTouchEvent', {
        type: 'touchStart', touchPoints: [point(lowerY)],
      });
      touchActive = true;
      await cdp.send('Input.dispatchTouchEvent', {
        type: 'touchMove', touchPoints: [point(activatedY)],
      });
      await ui.waitForAnimationFrame();
      await ui.waitForNativeScrollSettled();
      const dragStartTop = (await ui.readGalleryContextGeometry()).scrollTop;
      expect(
        dragStartTop >= dragPlan.startLow && dragStartTop <= dragPlan.startHigh,
        `held drag starts inside its planned single-artist band: ${JSON.stringify({ dragStartTop, dragPlan })}`,
      ).toBe(true);
      responseBoundary = await observeResponseBoundary(cdp, isRootContinuationUrl);
        const diagnosticSequenceBeforeInput = await readLatestDiagnosticSequence(galleryActions);
        const anchor = await ui.captureMiddleVisibleCard();
        observation = await ui.startNativeScrollFrameObservation(anchor);
        const responsePromise = page.waitForResponse(isRootContinuation, {
          timeout: RESPONSE_BOUNDARY_TIMEOUT_MS,
        });
        const inputStartedAt = await ui.readBrowserEpoch();
        for (let step = 1; step <= 24; step += 1) {
        const y = Math.round(activatedY + ((touchEndY - activatedY) * step) / 24);
          await cdp.send('Input.dispatchTouchEvent', {
            type: 'touchMove', touchPoints: [point(y)],
          });
          await ui.waitForAnimationFrame();
          await ui.waitForAnimationFrame();
        }
      const [response, responseAt] = await Promise.all([
        responsePromise,
        responseBoundary.responseAt,
      ]);
        expect(response.ok(), `${response.status()} ${response.url()}`).toBe(true);
        const deferredEvent = await waitForDeferredGroupUpdate(
          galleryActions,
          diagnosticSequenceBeforeInput,
        );
      expect(deferredEvent.touchGestureActive).toBe(true);
      for (let frame = 0; frame < STATIONARY_TOUCH_FRAMES; frame += 1) {
        await cdp.send('Input.dispatchTouchEvent', {
          type: 'touchMove',
          touchPoints: [point(touchEndY)],
        });
        await ui.waitForAnimationFrame();
      }
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
        touchActive = false;
        const inputEndedAt = await ui.readBrowserEpoch();
        // The drag was sized for this bar; a bar that changed height under the drag moved the gallery.
        expect(await ui.waitForGalleryBarSettled()).toEqual(barDuringDrag);
        expect(responseAt).toBeGreaterThanOrEqual(inputStartedAt);
        expect(responseAt).toBeLessThanOrEqual(inputEndedAt);
      expect(Number(deferredEvent.epoch)).toBeGreaterThanOrEqual(responseAt);
      expect(Number(deferredEvent.epoch)).toBeLessThanOrEqual(inputEndedAt);
        await waitForDeferredReplay(galleryActions, deferredEvent);
        await expect.poll(() => readLoadedAlbumCount(page)).toBeGreaterThan(loadedBefore);
      await page.waitForTimeout(300);
    } catch (error) {
      originalFailure = error;
      } finally {
      await finalizeResponseOverlapCleanup(originalFailure, [
        async () => {
          if (originalFailure) {
            await attachFailureDiagnostics(testInfo, page, traffic, 'mobile-continuation-failure-diagnostics');
          } else {
            await traffic.finish();
          }
        },
        async () => {
          if (touchActive) {
            await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
          }
        },
        async () => {
          if (observation) samples = await observation.finish();
        },
        async () => responseBoundary?.dispose(),
        async () => cdp.detach(),
        async () => {
          if (samples) {
            await testInfo.attach('mobile-real-continuation-overlap', {
              body: JSON.stringify({ samples }), contentType: 'application/json',
            });
          }
        },
      ], 'Mobile continuation overlap scenario and cleanup failed.');
      }
      const commandedDistance = lowerY - upperY;
    const maximumForwardStep = Math.ceil(commandedDistance / 24);
    expectStableOverlap(samples, commandedDistance, maximumForwardStep);
    });
  });

  test.describe('desktop Cards', () => {
    test.use({ viewport: { width: 1280, height: 844 }, isMobile: false, hasTouch: false });

    test('full preserve-scroll response during wheel sequence keeps gallery coordinates stable', async ({
      context, galleryActions, managedAppLifecycle, navigationPanelActions, page,
      searchToolbarActions,
    }, testInfo) => {
      const ui = await openRootGallery(page, galleryActions, navigationPanelActions, 'cards');
      const traffic = observeGalleryTraffic(page);
      const initialResponsePromise = page.waitForResponse(
        response => isFullSearchRefresh(response, FULL_REFRESH_SEARCH_QUERY),
      );
      await searchToolbarActions.search(FULL_REFRESH_SEARCH_QUERY);
      const initialResponse = await initialResponsePromise;
      expect(initialResponse.ok()).toBe(true);
      await searchToolbarActions.waitForQuery(FULL_REFRESH_SEARCH_QUERY);
      const loadedBefore = await readLoadedAlbumCount(page);
      expect(loadedBefore).toBeGreaterThan(1);

      const searchInput = searchToolbarActions.searchToolbar.input;
      await searchInput.focus();
      const box = await ui.galleryScroll.boundingBox();
      if (!box) throw new Error('Gallery scroll surface is not visible.');
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    const cdp = await page.context().newCDPSession(page);
    let responseBoundary = null;
    let diagnosticSequenceBeforeInput = 0;
    let anchor = null;
      let watcherFixture = null;
      const watchedAlbum = `Gallery Refresh ${Date.now()}`;
      let originalFailure = null;
      let observation = null;
      let samples;
      let response = null;
    let responseSummary = null;
    let stateAfterReplay = null;
      let responseAt = null;
      let deferredEvent = null;
    let commandedDistance = 0;
      let inputStartedAt;
      let inputEndedAt;
    let activeInput;
      try {
      watcherFixture = await createWatchedAlbumFixture({
        ownedDirectoryName: 'gallery-native-response-overlap',
        artist: FULL_REFRESH_SEARCH_QUERY,
        album: watchedAlbum,
        year: 2026,
        createLocalArt: true,
        context,
        managedAppLifecycle,
      });
      await expect.poll(
        () => readLoadedAlbumCount(page),
        { intervals: [100, 250, 500], timeout: 60_000 },
      ).toBe(loadedBefore + 1);
      // The rendered album does not mean the watcher's refreshes are done: a
      // later one could be taken for the response under test (it then predates
      // the input). Wait for the app's own settled-query signal first.
      await searchToolbarActions.waitForQuery(FULL_REFRESH_SEARCH_QUERY);
      responseBoundary = await observeResponseBoundary(
        cdp,
        candidateUrl => isFullSearchRefreshUrl(candidateUrl, FULL_REFRESH_SEARCH_QUERY),
      );
      diagnosticSequenceBeforeInput = await readLatestDiagnosticSequence(galleryActions);
      anchor = await ui.captureMiddleVisibleCard();
        observation = await ui.startNativeScrollFrameObservation(anchor);
        inputStartedAt = await ui.readBrowserEpoch();
      const responseOverlap = page.waitForResponse(
        candidate => isFullSearchRefresh(candidate, FULL_REFRESH_SEARCH_QUERY),
        { timeout: RESPONSE_BOUNDARY_TIMEOUT_MS },
      );
      // The watched album's card must change: a refresh that only renames a track leaves every
      // card as it was, so the gallery rightly keeps its mounted cards and has nothing to defer.
      const fixtureMutation = Promise.resolve().then(() => watcherFixture.deleteTrack(1));
      activeInput = keepWheelActiveUntilResponseBoundary(
        ui, page,
        deferredUpdateBoundary(galleryActions, diagnosticSequenceBeforeInput, responseBoundary.responseAt),
        distance => { commandedDistance += distance; },
      );
      const [responseResult, fixtureResult, boundaryResult] = await Promise.allSettled([
        responseOverlap,
        fixtureMutation,
        activeInput.completion,
      ]);
      const overlapFailures = [responseResult, fixtureResult, boundaryResult]
        .filter(result => result.status === 'rejected')
        .map(result => result.reason);
      if (overlapFailures.length > 1) {
        throw new AggregateError(overlapFailures, 'Full-refresh response and fixture mutation failed.');
      }
      if (overlapFailures.length) throw overlapFailures[0];
      response = responseResult.value;
      ({ responseAt, deferredEvent } = boundaryResult.value);
      const responsePayload = await response.json();
      responseSummary = {
        viewDataSource: responsePayload?.view_data_source || null,
        query: responsePayload?.query || null,
        albumCount: responsePayload?.album_count ?? null,
        groupAlbumCount: (responsePayload?.artist_groups || [])
          .reduce((count, group) => count + (group.albums || []).length, 0),
      };
      inputEndedAt = await ui.readBrowserEpoch();
        expect(response, 'native wheel sequence must overlap a full search refresh response').not.toBeNull();
        expect(deferredEvent, 'full refresh must reach the production deferred group-update path').not.toBeNull();
        expect(deferredEvent.touchGestureActive).toBe(false);
        expect(response.ok(), `${response.status()} ${response.url()}`).toBe(true);
        const responseUrl = new URL(response.url());
        expect(responseUrl.searchParams.has('gallery_cursor')).toBe(false);
        expect(responseAt).toBeGreaterThanOrEqual(inputStartedAt);
        expect(responseAt).toBeLessThanOrEqual(inputEndedAt);
        expect(Number(deferredEvent.epoch)).toBeGreaterThanOrEqual(responseAt);
        expect(Number(deferredEvent.epoch)).toBeLessThanOrEqual(inputEndedAt);
        await waitForDeferredReplay(galleryActions, deferredEvent);
      // parity-check: allow-read-only-measurement-evaluate -- diagnose authoritative post-scan view ownership
      stateAfterReplay = await page.evaluate(album => ({
        watchedAlbumTrackCounts: (state.view?.artist_groups || [])
          .flatMap(group => group.albums || [])
          .filter(candidate => candidate.name === album)
          .map(candidate => getAlbumCardSummary(candidate).trackCount),
        query: state.view?.query || '',
        albumCount: state.view?.album_count ?? null,
        groupAlbumCount: (state.view?.artist_groups || [])
          .reduce((count, group) => count + (group.albums || []).length, 0),
        pendingScanCompletionViewRefresh: Boolean(state.ui?.pendingScanCompletionViewRefresh),
      }), watchedAlbum);
      expect(stateAfterReplay.watchedAlbumTrackCounts).toEqual([1]);
      await expect.poll(() => readLoadedAlbumCount(page)).toBe(loadedBefore + 1);
        await page.waitForTimeout(300);
      } catch (error) {
        originalFailure = error;
      } finally {
      let activeInputFailure = null;
      try {
        activeInput?.stop();
        await activeInput?.completion;
      } catch (error) {
        if (!failureIncludes(originalFailure, error)) activeInputFailure = error;
      }
        let reportingFailure = null;
        try {
          if (originalFailure) {
            await attachFailureDiagnostics(testInfo, page, traffic, 'desktop-full-refresh-failure-diagnostics');
          } else {
            await traffic.finish();
          }
          if (observation) {
            samples = await observation.finish();
            await testInfo.attach('desktop-full-refresh-overlap', {
              body: JSON.stringify({ responseSummary, stateAfterReplay, samples }),
              contentType: 'application/json',
            });
          }
        } catch (error) {
          reportingFailure = error;
        } finally {
        let boundaryFailure = null;
        try {
          responseBoundary?.dispose();
          await cdp.detach();
        } catch (error) {
          boundaryFailure = error;
        }
        const failures = [
          originalFailure,
          activeInputFailure,
          reportingFailure,
          boundaryFailure,
        ].filter(Boolean);
          const failureBeforeCleanup = failures.length > 1
            ? new AggregateError(failures, 'Full-refresh overlap scenario and reporting failed.')
            : failures[0] || null;
          if (watcherFixture) {
            await watcherFixture.cleanup({
              context,
              managedAppLifecycle,
              originalFailure: failureBeforeCleanup,
            });
          } else if (failureBeforeCleanup) {
            throw failureBeforeCleanup;
          }
        }
      }
    expectStableOverlap(samples, commandedDistance, 1);
    });

    test('real continuation response during wheel sequence keeps gallery coordinates stable', async ({
      galleryActions, navigationPanelActions, page,
    }, testInfo) => {
      // The case before removed its watched album: a gallery opened before the replay would start over mid-wheel.
      await waitForReplayedLibraryChanges();
      const ui = await openRootGallery(page, galleryActions, navigationPanelActions, 'cards');
      await positionWithWheelBeforeContinuation(ui, page);
      const loadedBefore = await readLoadedAlbumCount(page);
      const diagnosticSequenceBeforeInput = await readLatestDiagnosticSequence(galleryActions);
      const anchor = await ui.captureMiddleVisibleCard();
      const observation = await ui.startNativeScrollFrameObservation(anchor);
    const cdp = await page.context().newCDPSession(page);
    const responseBoundary = await observeResponseBoundary(cdp, isRootContinuationUrl);
      let samples;
      let response = null;
      let responseAt = null;
      let deferredEvent = null;
      let commandedDistance = 0;
    let originalFailure = null;
      const inputStartedAt = await ui.readBrowserEpoch();
      let inputEndedAt;
    let activeInput;
      try {
      // A preceding watcher mutation can republish the gallery projection mid-test:
      // the client recovers from a 503 "being prepared" or a 409 stale cursor and
      // the merge under test comes from the first successful continuation.
      const responseOverlap = page.waitForResponse(
        candidate => isRootContinuation(candidate) && candidate.ok(),
        { timeout: RESPONSE_BOUNDARY_TIMEOUT_MS },
      );
        const geometry = await ui.readContinuationGeometry();
        let distanceToThreshold = Math.max(
          1,
          Math.floor(geometry.remaining - geometry.viewport * PREFETCH_VIEWPORTS) + 1,
        );
        while (distanceToThreshold > 0) {
          const wheelDelta = Math.min(32, distanceToThreshold);
          commandedDistance += wheelDelta;
          await page.mouse.wheel(0, wheelDelta);
          distanceToThreshold -= wheelDelta;
        }
      activeInput = keepWheelActiveUntilResponseBoundary(
        ui, page,
        deferredUpdateBoundary(galleryActions, diagnosticSequenceBeforeInput, responseBoundary.responseAt),
        distance => { commandedDistance += distance; },
      );
      [response, { responseAt, deferredEvent }] = await Promise.all([
        responseOverlap,
        activeInput.completion,
      ]);
        inputEndedAt = await ui.readBrowserEpoch();
        expect(response, 'native wheel sequence must overlap a real continuation response').not.toBeNull();
        expect(deferredEvent, 'real continuation must reach the production deferred group-update path').not.toBeNull();
        expect(deferredEvent.touchGestureActive).toBe(false);
        expect(response.ok(), `${response.status()} ${response.url()}`).toBe(true);
        expect(responseAt).toBeGreaterThanOrEqual(inputStartedAt);
        expect(responseAt).toBeLessThanOrEqual(inputEndedAt);
        expect(Number(deferredEvent.epoch)).toBeGreaterThanOrEqual(responseAt);
        expect(Number(deferredEvent.epoch)).toBeLessThanOrEqual(inputEndedAt);
        await waitForDeferredReplay(galleryActions, deferredEvent);
        await expect.poll(() => readLoadedAlbumCount(page)).toBeGreaterThan(loadedBefore);
      await page.waitForTimeout(300);
    } catch (error) {
      originalFailure = error;
      } finally {
      await finalizeResponseOverlapCleanup(originalFailure, [
        async () => {
          activeInput?.stop();
          await activeInput?.completion;
        },
        async () => {
          samples = await observation.finish();
        },
        async () => responseBoundary.dispose(),
        async () => cdp.detach(),
        async () => {
          if (samples) {
            await testInfo.attach('desktop-real-continuation-overlap', {
              body: JSON.stringify({ samples }), contentType: 'application/json',
            });
          }
        },
      ], 'Desktop continuation overlap scenario and cleanup failed.');
      }
      expectStableOverlap(samples, commandedDistance, commandedDistance);
    });
  });
});
