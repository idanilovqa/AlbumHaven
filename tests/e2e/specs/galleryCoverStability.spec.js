import { expect, test } from '../support/baseFixtures.js';
import {
  expectAlbumCardCoverPresentationReady,
  expectDecodedCheckpoint,
  expectJosephCoverRouteResponse,
  expectJosephFixtureCheckpoint,
  expectZoomedJosephDetailScreenshot,
  josephCoverReference,
  observeExactCoverTraffic,
  readDecodedImageCheckpoint,
  readPagePerformanceNow,
  temporarilyMakeJosephCoverUnavailable,
} from '../helpers/galleryCoverStabilityHelpers.js';
import { authenticatedPageGet } from '../helpers/authenticatedPageRequest.js';
import { readImageSize } from '../helpers/imageHeaderSize.js';
import {
  expectTimingBudget,
  formatTimingBudgetOutcome,
} from '../helpers/timingBudget.js';
import { TIMED_FUNCTIONAL_FAILURE_TRACE } from '../../../scripts/playwright-trace-options.cjs';

test.use({ trace: TIMED_FUNCTIONAL_FAILURE_TRACE });

const ARTIST = 'Neal Morse';
const ALBUM = 'Joseph: Part One - The Dreamer';
const YEAR = '2023';
const VISIBLE_COVER_BUDGET = Object.freeze({ targetMaximum: 1000, graceMs: 200 });

test('FTC-COVERS-014 keeps a decoded gallery cover stable across real gallery interactions', { tag: ['@area:cover-providers', '@runner-exclusive'] }, async ({
  artistFamilyActions,
  galleryActions,
  navigationPanelActions,
  page,
  searchToolbarActions,
  stepLogger,
  trackModalActions,
}) => {
  const josephReference = await josephCoverReference();
  const coverTraffic = observeExactCoverTraffic(page, { josephReference });
  let baseline;
  let baselineAlbumKey = '';
  let baselineCardHandle;
  let visibleCoverStartedAt = 0;
  let visibleCoverElapsedMs = 0;

  await stepLogger.step('Find Neal Morse through normal search and record Joseph\'s stable cover identity', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search('Joseph', {
      submitWithEnter: true,
      async recordSubmissionBoundary() {
        visibleCoverStartedAt = await readPagePerformanceNow(page);
      },
    });
    await searchToolbarActions.waitForQuery('Joseph');
    expect((await galleryActions.waitForGalleryScrollAtStart()).scrollTop).toBeLessThanOrEqual(2);
    await galleryActions.waitForAlbumVisibleUnderHeading(ARTIST, ALBUM);
    baseline = await readDecodedImageCheckpoint(galleryActions.albumCoverByName(ALBUM), {
      startedAtMs: visibleCoverStartedAt,
    });
    visibleCoverElapsedMs = baseline.decodedElapsedMs;
    baselineAlbumKey = await galleryActions.readAlbumKeyByName(ALBUM);
    baselineCardHandle = await galleryActions.captureAlbumCardHandleByName(ALBUM);
    expectDecodedCheckpoint(expect, baseline);
    expectAlbumCardCoverPresentationReady(expect, baseline);
    expectJosephFixtureCheckpoint(expect, baseline, { josephReference });
    const baselineResponse = await coverTraffic.waitForResponse(baseline.productionSrc);
    expectJosephCoverRouteResponse(expect, baselineResponse, { josephReference });
    expect(baselineAlbumKey).not.toEqual('');
    const timingOutcome = expectTimingBudget(
      expect,
      visibleCoverElapsedMs,
      VISIBLE_COVER_BUDGET,
      'Visible Joseph cover',
    );
    stepLogger.note(formatTimingBudgetOutcome('Visible Joseph cover', timingOutcome), 2);
  });

  await stepLogger.step('Traverse more than 48 decoded production cards so Joseph leaves the bounded DOM-node cache', async () => {
    await searchToolbarActions.clearSearch({ submitWithEnter: true });
    await searchToolbarActions.waitForQuery('');
    await navigationPanelActions.clickAllArtists({ expectArtistQueryCleared: true });
    await galleryActions.waitForInitialAllArtistsSections({ minimumHeadingCount: 4 });
    const traversed = await galleryActions.traverseDistinctDecodedGalleryCards(48, {
      excludeKeys: [baselineAlbumKey],
      untilCoverEvicted: baseline.productionSrc,
    });
    expect(traversed.length).toBe(48);
    expect(new Set(traversed.map((entry) => entry.productionSrc)).size).toBe(48);
    const cacheState = await galleryActions.readCoverCacheState(baseline.productionSrc);
    expect(cacheState.active).toBe(false);
    expect(cacheState.activeCount).toBe(48);
    expect(cacheState.cached).toBe(true);
    expect(cacheState.cachedStatus).toBe(200);
    expect(cacheState.cachedType).toMatch(/^image\//);
  });

  await stepLogger.step('Return to the evicted Joseph card without a second production cover request', async () => {
    await searchToolbarActions.search('Joseph', { submitWithEnter: true });
    await searchToolbarActions.waitForQuery('Joseph');
    expect((await galleryActions.waitForGalleryScrollAtStart()).scrollTop).toBeLessThanOrEqual(2);
    await galleryActions.waitForAlbumVisibleUnderHeading(ARTIST, ALBUM);
    const checkpoint = await readDecodedImageCheckpoint(galleryActions.albumCoverByName(ALBUM));
    expectDecodedCheckpoint(expect, checkpoint);
    expectAlbumCardCoverPresentationReady(expect, checkpoint);
    expect(checkpoint.productionSrc).toBe(baseline.productionSrc);
    expect(checkpoint.pixelHash).toBe(baseline.pixelHash);
    expect(await galleryActions.readAlbumKeyByName(ALBUM)).toBe(baselineAlbumKey);
    expect(await galleryActions.isSameAlbumCardHandle(baselineCardHandle, ALBUM)).toBe(false);
    expect(coverTraffic.requestCount(baseline.productionSrc)).toBe(1);
    expect(coverTraffic.responseCount(baseline.productionSrc)).toBe(1);
  });

  await stepLogger.step('Finish selected-family background caching before down/back and family filtering', async () => {
    await navigationPanelActions.selectSidebarArtistByName(ARTIST);
    await navigationPanelActions.waitForSidebarSelection(ARTIST);
    await searchToolbarActions.clearSearch({ submitWithEnter: true });
    await searchToolbarActions.waitForQuery('');
    await galleryActions.waitForSelectedArtistGallery(ARTIST);
    await galleryActions.waitForCoverSchedulerIdle({ timeout: 30000 });
    await galleryActions.scrollToAlbumUnderHeading(ARTIST, ALBUM);
    const awayState = await galleryActions.scrollAlbumAwayFromViewport(ARTIST, ALBUM);
    await galleryActions.returnToAlbumAfterScrollAway(ARTIST, ALBUM, awayState);
    await artistFamilyActions.waitForVisible();
    await artistFamilyActions.expand();
    await artistFamilyActions.clickChipByName('The Neal Morse Band');
    await artistFamilyActions.waitForChipActive('The Neal Morse Band', false);
    await artistFamilyActions.clickChipByName('The Neal Morse Band');
    await artistFamilyActions.waitForChipActive('The Neal Morse Band');
    await galleryActions.waitForAlbumVisibleUnderHeading(ARTIST, ALBUM);
    await galleryActions.waitForCoverSchedulerIdle({ timeout: 30000 });
    const checkpoint = await readDecodedImageCheckpoint(galleryActions.albumCoverByName(ALBUM));
    expectDecodedCheckpoint(expect, checkpoint);
    expectAlbumCardCoverPresentationReady(expect, checkpoint);
    expect(checkpoint.productionSrc).toBe(baseline.productionSrc);
    expect(checkpoint.pixelHash).toBe(baseline.pixelHash);
    expect(await galleryActions.readAlbumKeyByName(ALBUM)).toBe(baselineAlbumKey);
    expect(coverTraffic.requestCount(baseline.productionSrc)).toBe(1);
  });

  await stepLogger.step('Open and close album details without re-requesting or blanking the gallery cover', async () => {
    await galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.waitForTitle(`${ARTIST} • ${ALBUM} • ${YEAR}`);
    await trackModalActions.close();
    await galleryActions.waitForCoverSchedulerIdle({ timeout: 30000 });
    const checkpoint = await readDecodedImageCheckpoint(galleryActions.albumCoverByName(ALBUM));
    expectDecodedCheckpoint(expect, checkpoint);
    expectAlbumCardCoverPresentationReady(expect, checkpoint);
    expect(checkpoint.productionSrc).toBe(baseline.productionSrc);
    expect(checkpoint.pixelHash).toBe(baseline.pixelHash);
    expect(await galleryActions.readAlbumKeyByName(ALBUM)).toBe(baselineAlbumKey);
    expect(coverTraffic.requestCount(baseline.productionSrc)).toBe(1);
    expect(coverTraffic.responseCount(baseline.productionSrc)).toBe(1);
    coverTraffic.stop();
  });
});

test('FTC-COVERS-015 shows the exact Joseph 2023 cover decoded in the card, modal, and fullscreen lightbox', { tag: '@area:cover-providers' }, async ({
  galleryActions,
  page,
  searchToolbarActions,
  stepLogger,
  trackModalActions,
}) => {
  const josephReference = await josephCoverReference();
  const coverTraffic = observeExactCoverTraffic(page, { josephReference });
  let lightboxSources;
  let unavailableCover;
  let fullCoverUrl;
  await stepLogger.step('Find the exact Neal Morse Joseph album through normal search', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search('Joseph', { submitWithEnter: true });
    await searchToolbarActions.waitForQuery('Joseph');
    await galleryActions.waitForAlbumVisibleUnderHeading(ARTIST, ALBUM);
    const checkpoint = await readDecodedImageCheckpoint(galleryActions.albumCoverByName(ALBUM));
    expectJosephFixtureCheckpoint(expect, checkpoint, { josephReference });
    expectAlbumCardCoverPresentationReady(expect, checkpoint);
    fullCoverUrl = new URL(checkpoint.productionSrc || checkpoint.src, page.url());
    fullCoverUrl.searchParams.delete('size');
  });

  // Make the original unavailable before opening the modal starts its full-art preload.
  unavailableCover = await temporarilyMakeJosephCoverUnavailable(fullCoverUrl.href, page.url());
  try {
    await stepLogger.step('Open its normal album modal and verify the decoded non-placeholder cover', async () => {
      await galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
      const summary = await trackModalActions.waitForLoadedSummary();
      expect(summary.title).toContain(`${ARTIST} • ${ALBUM}`);
      expect(summary.title).toContain(YEAR);
      expect(summary.coverLoaded).toBe(true);
      expect(summary.coverPlaceholderVisible).toBe(false);
      lightboxSources = await trackModalActions.readCoverLightboxSources();
      const previewUrl = new URL(lightboxSources.preview, page.url()).href;
      expect(new URL(previewUrl).searchParams.get('size')).toBe('480');
      expect(new URL(lightboxSources.full, page.url()).searchParams.get('size')).toBeNull();
      const modalCover = await trackModalActions.waitForDetailedCoverImageCheckpoint();
      expect(modalCover.complete).toBe(true);
      expect(modalCover.naturalWidth).toBe(480);
      expect(modalCover.naturalHeight).toBe(480);
      expect(modalCover.currentSrc.startsWith('blob:')).toBe(true);
      expect(modalCover.currentSrc).not.toBe(previewUrl);
      expect(new URL(modalCover.productionSrc, page.url()).href).toBe(previewUrl);
      const previewResponse = await coverTraffic.waitForResponse(previewUrl);
      expectJosephCoverRouteResponse(expect, previewResponse, { josephReference });
    });

    await stepLogger.step('Fall back to the real 480 preview when the test-owned full source is unavailable', async () => {
      await trackModalActions.openCoverLightbox();
      const failedFullResponse = await coverTraffic.waitForResponse(
        new URL(lightboxSources.full, page.url()).href,
        { status: 404, requireBodyHash: false },
      );
      expect(failedFullResponse.status).toBe(404);
      const fallbackCheckpoint = await readDecodedImageCheckpoint(trackModalActions.trackModal.lightboxImage);
      expectJosephFixtureCheckpoint(expect, fallbackCheckpoint, { josephReference });
      // The viewer may show the decoded page picture of the preview (a blob:) at once; it names its real address.
      expect(new URL(fallbackCheckpoint.productionSrc || fallbackCheckpoint.src, page.url()).href).toBe(
        new URL(lightboxSources.preview, page.url()).href,
      );
    });
  } finally {
    unavailableCover.restore();
  }

  await stepLogger.step('Reopen through real controls and decode the restored 1200 source with exact zoom detail', async () => {
    await trackModalActions.closeCoverLightbox();
    await trackModalActions.openCoverLightbox();
    const fullUrl = new URL(lightboxSources.full, page.url()).href;
    const fullResponse = await coverTraffic.waitForResponse(fullUrl);
    expectJosephCoverRouteResponse(expect, fullResponse, { fullscreen: true, josephReference });
    const checkpoint = await readDecodedImageCheckpoint(trackModalActions.trackModal.lightboxImage);
    expectJosephFixtureCheckpoint(expect, checkpoint, { fullscreen: true, josephReference });
    expect(new URL(checkpoint.src, page.url()).href).toBe(fullUrl);
    expect(new URL(checkpoint.src, page.url()).searchParams.get('size')).toBeNull();
    expect(checkpoint.src.startsWith('blob:')).toBe(false);
    await trackModalActions.zoomCoverLightbox();
    await expectZoomedJosephDetailScreenshot(expect, page, trackModalActions.trackModal.lightbox);
    await trackModalActions.closeCoverLightbox();
    await trackModalActions.close();
    coverTraffic.stop();
  });
});

test('FTC-COVERS-030 keeps a usable preview and exposes Retry when local full-size art is unavailable', { tag: '@area:cover-providers' }, async ({
  galleryActions,
  page,
  searchToolbarActions,
  stepLogger,
  trackModalActions,
}) => {
  const josephReference = await josephCoverReference();
  const coverTraffic = observeExactCoverTraffic(page, { josephReference });
  let fullCoverUrl;
  let unavailableCover;

  await stepLogger.step('Find the exact Joseph release and capture its production full-cover URL', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search('Joseph', { submitWithEnter: true });
    await searchToolbarActions.waitForQuery('Joseph');
    await galleryActions.waitForAlbumVisibleUnderHeading(ARTIST, ALBUM);
    const checkpoint = await readDecodedImageCheckpoint(galleryActions.albumCoverByName(ALBUM));
    expectJosephFixtureCheckpoint(expect, checkpoint, { josephReference });
    expectAlbumCardCoverPresentationReady(expect, checkpoint);
    fullCoverUrl = new URL(checkpoint.productionSrc || checkpoint.src, page.url());
    fullCoverUrl.searchParams.delete('size');
    expect(fullCoverUrl.pathname).toBe(`/cover/${josephReference}`);
  });

  unavailableCover = await temporarilyMakeJosephCoverUnavailable(fullCoverUrl.href, page.url());
  try {
    await stepLogger.step('Keep the real preview visible and expose Retry after full-size attempts fail', async () => {
      await galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
      const summary = await trackModalActions.waitForLoadedSummary();
      expect(summary.title).toContain(`${ARTIST} • ${ALBUM}`);
      expect(summary.title).toContain(YEAR);
      const lightboxSources = await trackModalActions.readCoverLightboxSources();
      const previewUrl = new URL(lightboxSources.preview, page.url());
      const expectedFullUrl = new URL(lightboxSources.full, page.url());
      expect(previewUrl.pathname).toBe(`/cover/${josephReference}`);
      expect(previewUrl.searchParams.get('size')).toBe('480');
      expect(expectedFullUrl.origin).toBe(fullCoverUrl.origin);
      expect(expectedFullUrl.pathname).toBe(fullCoverUrl.pathname);
      expect([...expectedFullUrl.searchParams]).toEqual([...fullCoverUrl.searchParams]);

      await trackModalActions.openCoverLightbox();
      const canonicalFailure = await coverTraffic.waitForResponse(expectedFullUrl.href, {
        status: 404,
        requireBodyHash: false,
      });
      expect(canonicalFailure.status).toBe(404);

      const fullSizeRetryUrls = () => coverTraffic.requestUrls().filter((requestUrl) => {
        const url = new URL(requestUrl);
        return url.pathname === expectedFullUrl.pathname
          && url.searchParams.get('size') === null
          && url.searchParams.has('_album_haven_retry');
      });
      await expect.poll(() => fullSizeRetryUrls().length).toBe(1);
      const automaticRetryUrl = fullSizeRetryUrls()[0];
      const automaticFailure = await coverTraffic.waitForResponse(automaticRetryUrl, {
        status: 404,
        requireBodyHash: false,
      });
      expect(automaticFailure.status).toBe(404);

      const fallbackCheckpoint = await readDecodedImageCheckpoint(trackModalActions.trackModal.lightboxImage);
      expect(new URL(fallbackCheckpoint.src, page.url()).href).toBe(previewUrl.href);
      await trackModalActions.expectCoverLightboxRetryAvailable();

      unavailableCover.restore();
      await trackModalActions.retryCoverLightbox();
      await expect.poll(() => fullSizeRetryUrls().length).toBe(2);
      const manualRetryUrl = fullSizeRetryUrls().at(-1);
      await coverTraffic.waitForResponse(manualRetryUrl);
      await trackModalActions.waitForCoverLightboxSource(manualRetryUrl);
      const recoveredCheckpoint = await readDecodedImageCheckpoint(trackModalActions.trackModal.lightboxImage);
      const recoveredUrl = new URL(recoveredCheckpoint.src, page.url());
      expect(recoveredUrl.pathname).toBe(expectedFullUrl.pathname);
      expect(recoveredUrl.searchParams.get('size')).toBeNull();
      expect(recoveredUrl.searchParams.has('_album_haven_retry')).toBe(true);
      await trackModalActions.expectCoverLightboxRetryHidden();
      await trackModalActions.closeCoverLightbox();
      await trackModalActions.close();
    });
  } finally {
    unavailableCover?.restore();
    coverTraffic.stop();
  }
});

test('FTC-PLAYER-010 keeps player artwork decoded and limits its full-art view to the active album', { tag: '@area:playback' }, async ({
  galleryActions,
  globalPlayerActions,
  navigationPanelActions,
  page,
  playbackEvidence,
  searchToolbarActions,
  stepLogger,
  trackModalActions,
}) => {
  const josephReference = await josephCoverReference();
  let expectedCoverPathname = '';
  let track;

  await stepLogger.step('Open the known Joseph release and start playback through its real track control', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search('Joseph', { submitWithEnter: true });
    await searchToolbarActions.waitForQuery('Joseph');
    await galleryActions.waitForAlbumVisibleUnderHeading(ARTIST, ALBUM);
    await galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
    const summary = await trackModalActions.waitForLoadedSummary();
    expect(summary.title).toContain(`${ARTIST} • ${ALBUM}`);
    const modalCover = await trackModalActions.waitForDetailedCoverImageCheckpoint();
    expectedCoverPathname = new URL(modalCover.productionSrc, page.url()).pathname;
    expect(expectedCoverPathname).toBe(`/cover/${josephReference}`);
    const playbackMark = await playbackEvidence.playbackMark();
    track = await trackModalActions.playTrackAt(0);
    await globalPlayerActions.waitForCurrentTrack({ path: track.path, trackTitle: track.title });
    await globalPlayerActions.waitForPlaybackState({ paused: false });
    const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({
      after: playbackMark,
      path: track.path,
    });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
  });

  await stepLogger.step('Verify the player cover shows the same production album artwork as an image', async () => {
    // The page: the app shows this address on a rendered button and its own load of it has a body.
    const playerCover = await globalPlayerActions.waitForLoadedCover();
    expect(playerCover.hidden).toBe(false);
    expect(playerCover.width).toBeGreaterThan(0);
    expect(playerCover.height).toBeGreaterThan(0);
    expect(playerCover.loadedBodyBytes).toBeGreaterThan(0);
    const playerCoverUrl = new URL(playerCover.sourceUrl);
    expect(playerCoverUrl.pathname).toBe(expectedCoverPathname);
    // Outside the page, and only after the page was read: the bytes at that address are an image of positive size.
    const coverResponse = await authenticatedPageGet(page, playerCover.sourceUrl);
    expect(coverResponse.status(), 'The player cover address must answer the signed-in test request.').toBe(200);
    const coverImage = readImageSize(await coverResponse.body());
    expect(coverImage.width).toBeGreaterThan(0);
    expect(coverImage.height).toBeGreaterThan(0);
  });

  await stepLogger.step('Restore the multi-album artist gallery before opening the player artwork', async () => {
    await trackModalActions.close();
    await searchToolbarActions.clearSearch({ submitWithEnter: true });
    await searchToolbarActions.waitForQuery('');
    await navigationPanelActions.selectSidebarArtistByName(ARTIST);
    await navigationPanelActions.waitForSidebarSelection(ARTIST);
    await galleryActions.waitForGalleryReady({ minimumCards: 2 });
    await galleryActions.waitForSelectedArtistGallery(ARTIST);
    await galleryActions.waitForMinimumAlbumCountByHeading(ARTIST, 2);
    const albumNames = await galleryActions.readAlbumNamesByHeading(ARTIST);
    expect(albumNames.length).toBeGreaterThan(1);
  });

  await stepLogger.step('Keep full-gallery navigation when the album is opened through the ordinary gallery', async () => {
    await galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
    const galleryModal = await trackModalActions.waitForLoadedSummary();
    expect(galleryModal.title).toContain(`${ARTIST} • ${ALBUM}`);
    await trackModalActions.openCoverLightbox();
    await trackModalActions.expectCoverLightboxNavigationAvailable();
    await trackModalActions.expectCoverLightboxKeyboardFocusPresentation();
    await trackModalActions.closeCoverLightbox();
    await trackModalActions.close();
  });

  await stepLogger.step('Open the player album and show only its cover in the full-art view', async () => {
    await globalPlayerActions.openCurrentAlbumFromCover();
    const reopened = await trackModalActions.waitForLoadedSummary();
    expect(reopened.title).toContain(`${ARTIST} • ${ALBUM}`);
    expect(reopened.title).toContain(YEAR);
    await trackModalActions.openCoverLightbox();
    const fullscreenCover = await readDecodedImageCheckpoint(trackModalActions.trackModal.lightboxImage);
    expectJosephFixtureCheckpoint(expect, fullscreenCover, { fullscreen: true, josephReference });
    expect(new URL(fullscreenCover.src, page.url()).pathname).toBe(expectedCoverPathname);
    await trackModalActions.expectCoverLightboxNavigationUnavailable();
    await trackModalActions.closeCoverLightbox();
    await trackModalActions.close();
  });
});
