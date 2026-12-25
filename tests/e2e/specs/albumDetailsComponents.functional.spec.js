import { expect, test as base } from '../support/baseFixtures.js';
import { PERFORMANCE_AUTH_USERNAME } from '../support/performanceAuthentication.js';
import { withRestoredAppearanceFixture } from '../helpers/appearanceFixture.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';

const test = base.extend({
  appearanceBaseline: [async ({ context, managedAppLifecycle }, use) => {
    await withRestoredAppearanceFixture({ username: PERFORMANCE_AUTH_USERNAME, context, managedAppLifecycle }, use);
  }, { auto: true }],
});

const MULTI_DISC_ALBUM = 'Ordinary Numeric Disc Control';
const PLAYBACK_ALBUM = 'Featured Signal Collection';
const PLAYBACK_TRACK = 'Clean Signal';
const PROBLEMATIC_ALBUM = 'Neal Morse Plays Pink Floyd';
const PROBLEMATIC_TRACK = 'Comfortably Numb';

/** Album Details for one album found by search, with its full cover open. */
async function openFullCover({ galleryActions, navigationPanelActions, page, searchToolbarActions, trackModalActions }, { touch }) {
  await galleryActions.goto('/?surface=albums');
  await navigationPanelActions.clickAllArtists({ expectArtistQueryCleared: true });
  await galleryActions.waitForGalleryReady();
  if (touch) await new MobileLayoutPage(page).search(MULTI_DISC_ALBUM);
  else await searchToolbarActions.search(MULTI_DISC_ALBUM);
  await searchToolbarActions.waitForQuery(MULTI_DISC_ALBUM);
  await galleryActions.waitForAlbumVisible(MULTI_DISC_ALBUM);
  await galleryActions.clickAlbumDetailsByAlbumName(MULTI_DISC_ALBUM);
  await trackModalActions.waitForReady();
  await trackModalActions.openCoverLightbox({ touch });
  return trackModalActions.readCoverLightboxSettledBox();
}

/** The shown cover's scale against its fitted width, once it has settled there. */
async function expectShownScale(trackModalActions, fit, scale, message) {
  await expect.poll(async () => (await trackModalActions.readCoverLightboxSettledBox()).width / fit.width, { message })
    .toBeCloseTo(scale, 1);
}

/**
 * A pinch the shown cover follows at every move: its scale becomes the one it started at times how far
 * the fingers have spread, between fit and 5x, with no jump, reset or stall; it keeps `endScale` once they lift.
 */
async function expectFollowedPinch(trackModalActions, fit, { from, to, endScale }) {
  const start = (await trackModalActions.readCoverLightboxShownBox()).width / fit.width;
  await trackModalActions.pinchCoverLightbox({
    from,
    to,
    afterMove: async (spread) => {
      // A touch move reaches the page with the next frame, so the cover catches up within a moment.
      const fingers = Math.min(5, Math.max(1, (start * spread) / from));
      await expect.poll(async () => (await trackModalActions.readCoverLightboxShownBox()).width / fit.width, {
        message: `at ${spread.toFixed(0)} px apart the cover shows the ${fingers.toFixed(3)}x the fingers ask`,
        timeout: 2000,
      }).toBeCloseTo(fingers, 1);
    },
  });
  await expectShownScale(trackModalActions, fit, endScale, `the pinch ends at ${endScale}x`);
}

test.describe('touch artwork actions', () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 } });

  test('FTC-ALBUM-DETAILS-022 touch artwork controls open full cover and Cover Lookup without hover', { tag: '@area:album-details' }, async ({
    galleryActions,
    navigationPanelActions,
    globalPlayerActions,
    page,
    playbackEvidence,
    searchToolbarActions,
    trackModalActions,
    coverLookupActions,
    stepLogger,
  }) => {
    await galleryActions.goto('/?surface=albums');
    await navigationPanelActions.clickAllArtists({ expectArtistQueryCleared: true });
    await galleryActions.waitForGalleryReady();
    await new MobileLayoutPage(page).search(MULTI_DISC_ALBUM);
    await searchToolbarActions.waitForQuery(MULTI_DISC_ALBUM);
    await galleryActions.waitForAlbumVisible(MULTI_DISC_ALBUM);
    const parentUrl = page.url();
    await galleryActions.clickAlbumDetailsByAlbumName(MULTI_DISC_ALBUM);
    await trackModalActions.waitForReady();
    const initialMark = await playbackEvidence.playbackMark();
    const selectedTrack = await trackModalActions.playTrackAt(0);
    await globalPlayerActions.waitForCurrentTrack({ path: selectedTrack.path, trackTitle: selectedTrack.title });
    const initialAudio = await playbackEvidence.waitForTrackPlaybackEvidence({ after: initialMark, path: selectedTrack.path });
    expect(initialAudio.nonZeroSamples).toBeGreaterThan(0);
    expect(initialAudio.renderedFrameDelta).toBeGreaterThan(0);

    await stepLogger.step('Tap visible artwork actions without a preceding hover or focus', async () => {
      await expect(trackModalActions.trackModal.mobileArtworkActions).toHaveCSS('opacity', '1');
      await expect(trackModalActions.trackModal.coverLookupButton).toBeVisible();
      await expect(trackModalActions.trackModal.fastCoverFetchButton).toBeVisible();
      await trackModalActions.openCoverLightbox({ touch: true });
      await expect(trackModalActions.trackModal.lightboxImage).toBeVisible();
      await trackModalActions.doubleTapCoverLightboxAt({ xRatio: 0.25, yRatio: 0.25 });
      await expect.poll(() => trackModalActions.readCoverLightboxZoomState()).toMatchObject({
        touchAction: 'none',
        transform: 'translate(0px, 0px) scale(2)',
        zoom: 2,
      });
      const zoomedState = await trackModalActions.readCoverLightboxZoomState();
      expect(zoomedState.originX).toBeCloseTo(25, 0);
      expect(zoomedState.originY).toBeCloseTo(25, 0);
      await trackModalActions.doubleTapCoverLightboxAt({ xRatio: 0.25, yRatio: 0.25 });
      await expect.poll(() => trackModalActions.readCoverLightboxZoomState()).toMatchObject({
        originX: 50,
        originY: 50,
        touchAction: 'none',
        transform: 'translate(0px, 0px) scale(1)',
        zoom: 1,
      });
      await trackModalActions.closeCoverLightbox({ touch: true });
      await expect(trackModalActions.trackModal.dialog).toBeVisible();
      await trackModalActions.openCoverLookup({ touch: true });
      await coverLookupActions.waitForModalReady();
      await expect(coverLookupActions.coverLookup.modalSubtitle).toContainText(MULTI_DISC_ALBUM);
      await coverLookupActions.backFromMobilePage();
      await expect(trackModalActions.trackModal.dialog).toBeVisible();
      await expect(trackModalActions.trackModal.title).toContainText(MULTI_DISC_ALBUM);
    });
    const backMark = await playbackEvidence.playbackMark();
    await trackModalActions.backFromMobilePage();
    await expect(page).toHaveURL(parentUrl);
    await galleryActions.waitForGalleryReady();
    await globalPlayerActions.waitForCurrentTrack({ path: selectedTrack.path, trackTitle: selectedTrack.title });
    const afterBack = await playbackEvidence.waitForTrackPlaybackEvidence({ after: backMark, path: selectedTrack.path });
    expect(afterBack.generation).toBe(initialAudio.generation);
    expect(afterBack.streamId).toBe(initialAudio.streamId);
    expect(afterBack.nonZeroSamples).toBeGreaterThan(0);
    expect(afterBack.renderedFrameDelta).toBeGreaterThan(0);
  });

  test('FTC-ALBUM-DETAILS-030 two fingers pinch the full cover in and out, and below fit it rests at fit', { tag: '@area:album-details' }, async ({ galleryActions, navigationPanelActions, page, searchToolbarActions, trackModalActions }) => {
    const fit = await openFullCover({ galleryActions, navigationPanelActions, page, searchToolbarActions, trackModalActions }, { touch: true });
    await expectFollowedPinch(trackModalActions, fit, { from: 80, to: 200, endScale: 2.5 });
    await expectFollowedPinch(trackModalActions, fit, { from: 200, to: 80, endScale: 1 });
    await expectFollowedPinch(trackModalActions, fit, { from: 120, to: 60, endScale: 1 });
    const rested = await trackModalActions.readCoverLightboxSettledBox();
    expect(rested.x).toBeCloseTo(fit.x, 0);
    expect(rested.y).toBeCloseTo(fit.y, 0);
    expect(await trackModalActions.readCoverLightboxZoomState()).toMatchObject({ touchAction: 'none', zoom: 1 });
  });

  test('FTC-ALBUM-DETAILS-031 a pinch goes on from a double tap zoom, out and in', { tag: '@area:album-details' }, async ({ galleryActions, navigationPanelActions, page, searchToolbarActions, trackModalActions }) => {
    const fit = await openFullCover({ galleryActions, navigationPanelActions, page, searchToolbarActions, trackModalActions }, { touch: true });
    await trackModalActions.doubleTapCoverLightboxAt();
    await expectShownScale(trackModalActions, fit, 2, 'a double tap zooms to 2x');
    await expectFollowedPinch(trackModalActions, fit, { from: 80, to: 160, endScale: 4 });
    await expectFollowedPinch(trackModalActions, fit, { from: 160, to: 100, endScale: 2.5 });
  });

  test('FTC-ALBUM-DETAILS-032 a double tap still zooms out and in after a pinch', { tag: '@area:album-details' }, async ({ galleryActions, navigationPanelActions, page, searchToolbarActions, trackModalActions }) => {
    const fit = await openFullCover({ galleryActions, navigationPanelActions, page, searchToolbarActions, trackModalActions }, { touch: true });
    await expectFollowedPinch(trackModalActions, fit, { from: 80, to: 160, endScale: 2 });
    await trackModalActions.doubleTapCoverLightboxAt();
    await expectShownScale(trackModalActions, fit, 1, 'a double tap after a pinch returns to fit');
    await trackModalActions.doubleTapCoverLightboxAt();
    await expectShownScale(trackModalActions, fit, 2, 'the next double tap zooms in again');
  });

  test('FTC-ALBUM-DETAILS-033 one finger drags the zoomed cover, which stays zoomed where it is left', { tag: '@area:album-details' }, async ({ galleryActions, navigationPanelActions, page, searchToolbarActions, trackModalActions }) => {
    const fit = await openFullCover({ galleryActions, navigationPanelActions, page, searchToolbarActions, trackModalActions }, { touch: true });
    await trackModalActions.doubleTapCoverLightboxAt();
    await expectShownScale(trackModalActions, fit, 2, 'a double tap zooms to 2x');
    const before = await trackModalActions.readCoverLightboxSettledBox();
    await trackModalActions.dragCoverLightboxByTouch({ dx: -60, dy: -40 });
    const after = await trackModalActions.readCoverLightboxSettledBox();
    expect(after.x - before.x, 'the cover follows the finger across').toBeCloseTo(-60, 0);
    expect(after.y - before.y, 'and down the screen').toBeCloseTo(-40, 0);
    expect(after.width).toBeCloseTo(before.width, 0);
    expect(await trackModalActions.readCoverLightboxZoomState()).toMatchObject({ zoom: 2 });
  });

  test('FTC-ALBUM-DETAILS-034 a swipe at fit moves to the next and the previous gallery cover', { tag: '@area:album-details' }, async ({
    galleryActions,
    navigationPanelActions,
    trackModalActions,
  }) => {
    await galleryActions.goto('/?surface=albums');
    await navigationPanelActions.clickAllArtists({ expectArtistQueryCleared: true });
    await galleryActions.waitForGalleryReady({ minimumCards: 2 });
    await galleryActions.clickFirstAlbumDetails();
    await trackModalActions.waitForReady();
    await trackModalActions.openCoverLightbox({ touch: true });
    const first = await trackModalActions.trackModal.lightboxImage.getAttribute('src');
    await trackModalActions.dragCoverLightboxByTouch({ dx: -160, dy: 0, steps: 6 });
    await expect(trackModalActions.trackModal.lightboxImage, 'a swipe left shows the next cover').not.toHaveAttribute('src', first);
    await expect(trackModalActions.trackModal.lightboxImage).toBeVisible();
    expect(await trackModalActions.readCoverLightboxZoomState()).toMatchObject({ zoom: 1 });
    await trackModalActions.dragCoverLightboxByTouch({ dx: 160, dy: 0, steps: 6 });
    await expect(trackModalActions.trackModal.lightboxImage, 'a swipe right goes back').toHaveAttribute('src', first);
  });
});

test('FTC-ALBUM-DETAILS-035 a cover dragged far while zoomed drifts back as the wheel zooms out and is centred at fit', { tag: '@area:album-details' }, async ({ galleryActions, navigationPanelActions, page, searchToolbarActions, trackModalActions }) => {
  const fit = await openFullCover({ galleryActions, navigationPanelActions, page, searchToolbarActions, trackModalActions }, { touch: false });
  const coversFit = (box, when) => {
    expect(box.x, `${when}: the left edge stays outside the fitted frame`).toBeLessThanOrEqual(fit.x + 0.5);
    expect(box.y, `${when}: the top edge stays outside the fitted frame`).toBeLessThanOrEqual(fit.y + 0.5);
    expect(box.x + box.width, `${when}: the right edge stays outside it`).toBeGreaterThanOrEqual(fit.x + fit.width - 0.5);
    expect(box.y + box.height, `${when}: the bottom edge stays outside it`).toBeGreaterThanOrEqual(fit.y + fit.height - 0.5);
  };
  const corner = { x: fit.x + fit.width * 0.85, y: fit.y + fit.height * 0.85 };
  await page.mouse.move(corner.x, corner.y);
  for (let step = 0; step < 10; step += 1) await page.mouse.wheel(0, -120);
  await expect.poll(async () => (await trackModalActions.readCoverLightboxSettledBox()).width / fit.width).toBeGreaterThan(3);

  await page.mouse.down();
  await page.mouse.move(corner.x - 2000, corner.y - 2000, { steps: 10 });
  await page.mouse.up();
  let box = await trackModalActions.readCoverLightboxSettledBox();
  coversFit(box, 'after the drag');
  const centreOffset = shown => Math.hypot(shown.x + shown.width / 2 - (fit.x + fit.width / 2), shown.y + shown.height / 2 - (fit.y + fit.height / 2));
  let offset = centreOffset(box);
  const middle = { x: fit.x + fit.width / 2, y: fit.y + fit.height / 2 };
  for (let step = 0; step < 20 && box.width > fit.width + 0.5; step += 1) {
    await page.mouse.move(middle.x, middle.y);
    await page.mouse.wheel(0, 120);
    box = await trackModalActions.readCoverLightboxSettledBox();
    coversFit(box, `zoomed out to ${(box.width / fit.width).toFixed(2)}x`);
    expect(centreOffset(box), 'the cover drifts back as it zooms out').toBeLessThanOrEqual(offset + 0.5);
    offset = centreOffset(box);
  }
  expect(box.width).toBeCloseTo(fit.width, 0);
  expect(box.x, 'at fit the cover is centred where it opened').toBeCloseTo(fit.x, 0);
  expect(box.y).toBeCloseTo(fit.y, 0);
});

async function openAppearanceAlbumPage({
  settingsModalAppBarActions,
  utilityAppearanceActions,
  utilityTabBarActions,
}) {
  await settingsModalAppBarActions.openSettings();
  await utilityTabBarActions.openTab('appearance');
  await utilityAppearanceActions.waitForReady();
  await utilityAppearanceActions.openSection('album-page');
}

test('FTC-ALBUM-DETAILS-019 keeps all persisted layouts on the shared compact Album Details components', { tag: '@area:album-details' }, async ({
  appearancePreferenceIsolation,
  galleryActions,
  page,
  searchToolbarActions,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityAppearanceActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(240000);
  await galleryActions.goto('/?surface=albums');
  await galleryActions.waitForGalleryReady();
  await appearancePreferenceIsolation.capture();
  const originalLayout = await utilityAppearanceActions.utilityAppearanceTab.documentRoot.getAttribute('data-album-details-layout') || 'classic_bar';
  const originalViewport = page.viewportSize();
  try {
  for (const layout of ['stacked_bar', 'editorial_canvas', 'classic_bar']) {
    await stepLogger.step(`Save and inspect the ${layout} Album Details layout`, async () => {
      await openAppearanceAlbumPage({
        settingsModalAppBarActions,
        utilityAppearanceActions,
        utilityTabBarActions,
      });
      await utilityAppearanceActions.selectAlbumLayout(layout);
      await utilityAppearanceActions.save();
      await expect(utilityAppearanceActions.utilityAppearanceTab.documentRoot)
        .toHaveAttribute('data-album-details-layout', layout);
      await settingsModalAppBarActions.closeSettings();
      // A fresh document has no cached details, so the album opens through its loading state.
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();

      await searchToolbarActions.search(MULTI_DISC_ALBUM, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(MULTI_DISC_ALBUM);
      await galleryActions.waitForAlbumVisible(MULTI_DISC_ALBUM);
      await expect(galleryActions.galleryPage.albumCard.coverImageByAlbumName(MULTI_DISC_ALBUM))
        .toHaveCSS('object-fit', 'fill');
      // INT-040 (owner, 11-09): the album shows the chosen layout from its first frame, including while its
      // details load (a fresh document has none cached), never the previous layout.
      const layoutFrameObservation = await trackModalActions.trackModal.startAlbumDetailsLayoutFrameObservation();
      let layoutFrames;
      try {
        await galleryActions.clickAlbumDetailsByAlbumName(MULTI_DISC_ALBUM);
        await trackModalActions.waitForReady();
        layoutFrames = await layoutFrameObservation.finish();
      } finally {
        await layoutFrameObservation.stop();
      }
      expect(layoutFrames.length, JSON.stringify(layoutFrames)).toBeGreaterThan(0);
      expect(layoutFrames.every((frame) => frame.startsWith(`${layout}|`)), JSON.stringify(layoutFrames)).toBe(true);
      await expect(trackModalActions.trackModal.coverImage).toHaveCSS('object-fit', 'fill');
      await expect(trackModalActions.trackModal.header).toHaveAttribute('data-album-details-layout', layout);
      await expect(trackModalActions.trackModal.headerActions).toHaveCount(3);
      for (const action of await trackModalActions.trackModal.headerActions.all()) {
        const box = await action.boundingBox();
        expect(box).not.toBeNull();
        expect(box.width).toBeCloseTo(34, 0);
        expect(box.height).toBeCloseTo(34, 0);
      }
      const editAction = trackModalActions.trackModal.editTagsButton;
      const restingActionBox = await editAction.boundingBox();
      // parity-check: allow-read-only-measurement-evaluate -- record the actual ActionButton surface before pointer hover
      const restingBackground = await editAction.evaluate(button => getComputedStyle(button).backgroundColor);
      const outlinesOff = await utilityAppearanceActions.utilityAppearanceTab.documentRoot
        .getAttribute('data-action-button-outlines') === 'off';
      await editAction.hover();
      // parity-check: allow-read-only-measurement-evaluate -- inspect pointer feedback without confusing it with the keyboard-only focus outline
      await expect.poll(async () => editAction.evaluate((button, restingBackground) => {
        const style = getComputedStyle(button);
        // An outline is drawn only with a style, a width and a visible color; the color alone defaults to the text.
        const outlineDrawn = style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0
          && style.outlineColor !== 'rgba(0, 0, 0, 0)';
        return {
          outline: outlineDrawn ? `${style.outlineStyle} ${style.outlineWidth} ${style.outlineColor}` : 'none',
          borderVisible: style.borderColor !== 'rgba(0, 0, 0, 0)',
          backgroundChanged: style.backgroundColor !== restingBackground,
        };
      }, restingBackground)).toEqual({
        outline: 'none',
        borderVisible: !outlinesOff,
        backgroundChanged: true,
      });
      expect(await editAction.boundingBox()).toEqual(restingActionBox);
      const artbox = trackModalActions.trackModal.artbox;
      const artboxBounds = await artbox.boundingBox();
      expect(artboxBounds).not.toBeNull();
      expect(Math.abs(artboxBounds.width - artboxBounds.height)).toBeLessThanOrEqual(1);
      await expect(trackModalActions.trackModal.artboxOverlay).toHaveCSS('opacity', '0');
      await artbox.hover();
      await expect(trackModalActions.trackModal.artboxOverlay).toHaveCSS('opacity', '1');
      await expect(trackModalActions.trackModal.coverLookupButton).toBeVisible();
      await expect(trackModalActions.trackModal.fastCoverFetchButton).toBeVisible();
      await trackModalActions.trackModal.coverLookupButton.focus();
      await expect(trackModalActions.trackModal.artboxOverlay).toHaveCSS('opacity', '1');
      await expect(trackModalActions.trackModal.coverLightboxButton).toBeVisible();
      const releasedWidth = await trackModalActions.trackModal.readArtworkReleasedWidth();
      expect(Math.abs(releasedWidth.mainRight - releasedWidth.contentRight)).toBeLessThanOrEqual(1);
      expect(releasedWidth.mainLeft).toBeGreaterThanOrEqual(releasedWidth.coverRight);
      await expect(trackModalActions.trackModal.albumTrackTable.root).toHaveAttribute('data-playing-animation', /^(enabled|disabled)$/);
      await expect(trackModalActions.trackModal.albumTrackTable.discHeadings).toHaveText(['CD 1', 'CD 2']);
      await expect(trackModalActions.trackModal.albumTrackTable.tables).toHaveCount(2);
      await expect(trackModalActions.trackModal.albumTrackTable.secondTableHeaders).toHaveCount(0);
      await expect(trackModalActions.trackModal.albumTrackTable.total).toHaveText(/Total Length:/);
      await expect(trackModalActions.trackModal.albumTrackTable.discHeadingsInsideTables).toHaveCount(0);
      const edgeHandoff = await trackModalActions.trackModal.albumTrackTable.readFinalEdgeHandoff();
      expect(edgeHandoff.edgeWidth).toBe('1px');
      expect(edgeHandoff.edgeRight).toBe('-1px');
      expect(edgeHandoff.edgeBackground).toContain('linear-gradient');
      expect(edgeHandoff.footerBorderRightWidth).toBe('1px');
      expect(edgeHandoff.footerCornerLayer).toBe('none');
      if (layout === 'editorial_canvas') {
        const alignment = await trackModalActions.trackModal.readEditorialTableAlignment();
        expect(alignment.delta).toBeLessThanOrEqual(1);
      }
      await trackModalActions.close();
    });
  }

  await stepLogger.step('Keep Editorial Canvas usable at a narrow web width', async () => {
    await openAppearanceAlbumPage({
      settingsModalAppBarActions,
      utilityAppearanceActions,
      utilityTabBarActions,
    });
    await utilityAppearanceActions.selectAlbumLayout('editorial_canvas');
    await utilityAppearanceActions.save();
    await settingsModalAppBarActions.closeSettings();
    await page.setViewportSize({ width: 390, height: 844 });
    await galleryActions.waitForAlbumVisible(MULTI_DISC_ALBUM);
    // parity-check: allow-read-only-measurement-evaluate -- compare the live Gallery and Album Details surface offsets
    const galleryPaddingTop = await galleryActions.galleryPage.gallerySurface
      .evaluate(surface => getComputedStyle(surface).paddingTop);
    await galleryActions.clickAlbumDetailsByAlbumName(MULTI_DISC_ALBUM);
    await trackModalActions.waitForReady();
    const dialogBounds = await trackModalActions.trackModal.dialog.boundingBox();
    expect(dialogBounds).not.toBeNull();
    expect(dialogBounds.width).toBeLessThanOrEqual(390);
    // parity-check: allow-read-only-measurement-evaluate -- read the production Album Details surface offset
    const albumPaddingTop = await trackModalActions.trackModal.albumSurface
      .evaluate(surface => getComputedStyle(surface).paddingTop);
    // parity-check: allow-read-only-measurement-evaluate -- read the production pinned album identity spacing
    const headerGap = await trackModalActions.trackModal.mobileSummary
      .evaluate(summary => getComputedStyle(summary).marginTop);
    // parity-check: allow-read-only-measurement-evaluate -- read the production in-body album identity spacing
    const bodyGap = await trackModalActions.trackModal.identitySecondary
      .evaluate(summary => getComputedStyle(summary).marginTop);
    expect(albumPaddingTop).toBe(galleryPaddingTop);
    expect(Number.parseFloat(headerGap)).toBeLessThanOrEqual(3);
    expect(Number.parseFloat(bodyGap)).toBeLessThanOrEqual(3);
    await expect(trackModalActions.trackModal.coverImage).toBeVisible();
    // parity-check: allow-read-only-measurement-evaluate -- prove the live Album Details image decoded real pixels
    await expect.poll(async () => trackModalActions.trackModal.coverImage.evaluate(image => image.naturalWidth))
      .toBeGreaterThan(0);
    await expect(trackModalActions.trackModal.albumTrackTable.rows.first()).toBeVisible();
    await expect(trackModalActions.trackModal.mobileArtworkActions).toBeVisible();
    await expect(trackModalActions.trackModal.artboxCoverTools).toHaveCount(0);
    await expect(trackModalActions.trackModal.coverLookupButton).toBeVisible();
    await expect(trackModalActions.trackModal.fastCoverFetchButton).toBeVisible();
    await trackModalActions.backFromMobilePage();
  });

  await stepLogger.step('Keep problematic status in its unlabeled column before Length', async () => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await searchToolbarActions.search(PROBLEMATIC_ALBUM, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(PROBLEMATIC_ALBUM);
    await galleryActions.waitForAlbumVisible(PROBLEMATIC_ALBUM);
    await galleryActions.clickAlbumDetailsByAlbumName(PROBLEMATIC_ALBUM);
    await trackModalActions.waitForReady();

    const problemCell = trackModalActions.trackModal.problemCellByTrackTitle(PROBLEMATIC_TRACK);
    const durationCell = trackModalActions.trackModal.durationCellByTrackTitle(PROBLEMATIC_TRACK);
    await expect(trackModalActions.trackModal.problemButtonByTrackTitle(PROBLEMATIC_TRACK)).toBeVisible();
    await expect(trackModalActions.trackModal.albumTrackTable.problemHeaders).toHaveCount(1);
    await expect(trackModalActions.trackModal.albumTrackTable.tables.first().getByRole('columnheader', { name: 'Problem' })).toHaveCount(0);
    const [problemBounds, durationBounds] = await Promise.all([
      problemCell.boundingBox(),
      durationCell.boundingBox(),
    ]);
    expect(problemBounds).not.toBeNull();
    expect(durationBounds).not.toBeNull();
    expect(problemBounds.x + problemBounds.width).toBeLessThanOrEqual(durationBounds.x);
    await trackModalActions.close();
  });
  } finally {
    if (originalViewport) await page.setViewportSize(originalViewport);
    if (await trackModalActions.trackModal.dialog.isVisible()) await trackModalActions.close();
    await openAppearanceAlbumPage({ settingsModalAppBarActions, utilityAppearanceActions, utilityTabBarActions });
    await utilityAppearanceActions.selectAlbumLayout(originalLayout);
    await utilityAppearanceActions.save();
    await settingsModalAppBarActions.closeSettings();
  }
});

test('FTC-ALBUM-DETAILS-020 preserves search, hover, playback, and reduced-motion states', { tag: '@area:album-details' }, async ({
  appearancePreferenceIsolation,
  galleryActions,
  globalPlayerActions,
  page,
  playbackEvidence,
  searchToolbarActions,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityAppearanceActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(240000);
  await galleryActions.goto('/?surface=albums');
  await galleryActions.waitForGalleryReady();
  await appearancePreferenceIsolation.capture();

  await stepLogger.step('Enable persisted playing-row animation for this owned scenario', async () => {
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    await openAppearanceAlbumPage({ settingsModalAppBarActions, utilityAppearanceActions, utilityTabBarActions });
    if (await utilityAppearanceActions.utilityAppearanceTab.albumPlayingRowAnimationSwitch.getAttribute('aria-pressed') !== 'true') {
      await utilityAppearanceActions.setAlbumPlayingRowAnimation(true);
      await utilityAppearanceActions.save();
    }
    await settingsModalAppBarActions.closeSettings();
  });

  await stepLogger.step('Open a track search match and keep its persistent accent through hover', async () => {
    await searchToolbarActions.search(PLAYBACK_TRACK, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(PLAYBACK_TRACK);
    await galleryActions.waitForAlbumVisible(PLAYBACK_ALBUM);
    await galleryActions.clickAlbumDetailsByAlbumName(PLAYBACK_ALBUM);
    await trackModalActions.waitForReady();
    const passiveRow = trackModalActions.trackModal.albumTrackTable.rows.nth(1);
    await expect(passiveRow).not.toHaveClass(/album-track-table__row--search-match/);
    // parity-check: allow-read-only-measurement-evaluate -- compare the real passive row surface before and during hover
    const passiveBeforeHover = await passiveRow.evaluate((row) => getComputedStyle(row).backgroundColor);
    await passiveRow.hover();
    // parity-check: allow-read-only-measurement-evaluate -- read the passive row's rendered hover surface and lack of accent
    const passiveDuringHover = await passiveRow.evaluate((row) => ({
      backgroundColor: getComputedStyle(row).backgroundColor,
      boxShadow: getComputedStyle(row).boxShadow,
    }));
    expect(passiveDuringHover.backgroundColor).not.toBe(passiveBeforeHover);
    expect(passiveDuringHover.boxShadow).toBe('none');

    const matchingRow = trackModalActions.trackModal.albumTrackTable.rows.first();
    await expect(trackModalActions.trackModal.trackTitleAt(0)).toContainText(PLAYBACK_TRACK);
    await expect(matchingRow).toHaveAttribute('data-track-search-match', 'true');
    // parity-check: allow-read-only-measurement-evaluate -- read the persistent search accent before hover
    const searchBeforeHover = await matchingRow.evaluate((row) => ({
      backgroundColor: getComputedStyle(row).backgroundColor,
      boxShadow: getComputedStyle(row).boxShadow,
    }));
    await matchingRow.hover();
    await expect(matchingRow).toHaveAttribute('data-track-search-match', 'true');
    // parity-check: allow-read-only-measurement-evaluate -- read the persistent search accent during hover
    const searchDuringHover = await matchingRow.evaluate((row) => ({
      backgroundColor: getComputedStyle(row).backgroundColor,
      boxShadow: getComputedStyle(row).boxShadow,
    }));
    expect(searchBeforeHover.boxShadow).not.toBe('none');
    expect(searchDuringHover.boxShadow).toBe(searchBeforeHover.boxShadow);
    expect(searchDuringHover.backgroundColor).not.toBe(searchBeforeHover.backgroundColor);
  });

  await stepLogger.step('Start real playback and keep the themed playing outline and perimeter motion', async () => {
    const playbackMark = await playbackEvidence.playbackMark();
    const selected = await trackModalActions.playTrackAt(0);
    await globalPlayerActions.waitForCurrentTrack({ path: selected.path, trackTitle: selected.title });
    const playingRow = trackModalActions.trackModal.albumTrackTable.rows.nth(0);
    await expect(playingRow).toHaveClass(/album-track-table__row--playing/);
    await expect(playingRow).toHaveClass(/album-track-table__row--animated/);
    await expect(trackModalActions.trackModal.albumTrackTable.playButtons.nth(0)).toHaveAttribute('aria-label', 'Pause track');
    const playback = await playbackEvidence.waitForTrackPlaybackEvidence({ after: playbackMark, path: selected.path });
    expect(playback.nonZeroSamples).toBeGreaterThan(0);
    expect(playback.renderedFrameDelta).toBeGreaterThan(0);
    const visualState = await trackModalActions.trackModal.readPlayingRowVisualState(playingRow);
    expect(visualState.outlineColor).not.toBe('rgb(128, 128, 128)');
    expect(visualState.beforeAnimation).toContain('album-track-perimeter-spectrum');
    expect(visualState.afterAnimation).toContain('album-track-perimeter-spectrum');
    await trackModalActions.trackModal.albumTrackTable.playButtons.nth(0).click();
    await globalPlayerActions.waitForPlaybackState({ paused: true });
    await trackModalActions.trackModal.albumTrackTable.playButtons.nth(0).click();
    await globalPlayerActions.waitForPlaybackState({ paused: false });
    await globalPlayerActions.waitForDisplayedPlaybackAdvance(0);
  });

  await stepLogger.step('Disable motion and honor reduced-motion while retaining the static playing outline', async () => {
    await trackModalActions.close();
    await openAppearanceAlbumPage({
      settingsModalAppBarActions,
      utilityAppearanceActions,
      utilityTabBarActions,
    });
    await utilityAppearanceActions.setAlbumPlayingRowAnimation(false);
    await utilityAppearanceActions.save();
    await settingsModalAppBarActions.closeSettings();
    await galleryActions.waitForAlbumVisible(PLAYBACK_ALBUM);
    await galleryActions.clickAlbumDetailsByAlbumName(PLAYBACK_ALBUM);
    await trackModalActions.waitForReady();
    const playingRow = trackModalActions.trackModal.albumTrackTable.rows.nth(0);
    await expect(trackModalActions.trackModal.albumTrackTable.root).toHaveAttribute('data-playing-animation', 'disabled');
    await expect(playingRow).toHaveClass(/album-track-table__row--playing/);
    await expect(playingRow).not.toHaveClass(/album-track-table__row--animated/);
    await expect(playingRow).toHaveCSS('outline-style', 'solid');
    await expect(playingRow).toHaveCSS('outline-width', '1px');
    // With ordinary OS motion, the saved preference alone must stop both spectra.
    for (const spectrum of await trackModalActions.trackModal.albumTrackTable.readPlayingSpectra()) {
      expect(spectrum.animation).toBe('none');
      expect(spectrum.opacity).toBe('0');
    }
    expect(await trackModalActions.trackModal.albumTrackTable.readRunningAnimationCount()).toBe(0);
    // Retain the original combined disabled-setting and reduced-motion check.
    await page.emulateMedia({ reducedMotion: 'reduce' });
    // Reduced motion removes the moving spectra while the real row stays.
    for (const spectrum of await trackModalActions.trackModal.albumTrackTable.readPlayingSpectra()) {
      expect(spectrum.display).toBe('none');
    }
  });

  await stepLogger.step('Honor OS reduced motion independently while the saved animation setting is enabled', async () => {
    await trackModalActions.close();
    await openAppearanceAlbumPage({ settingsModalAppBarActions, utilityAppearanceActions, utilityTabBarActions });
    await utilityAppearanceActions.setAlbumPlayingRowAnimation(true);
    await utilityAppearanceActions.save();
    await settingsModalAppBarActions.closeSettings();
    await galleryActions.waitForAlbumVisible(PLAYBACK_ALBUM);
    await galleryActions.clickAlbumDetailsByAlbumName(PLAYBACK_ALBUM);
    await trackModalActions.waitForReady();
    const table = trackModalActions.trackModal.albumTrackTable;
    const playingRow = table.rows.nth(0);
    await expect(table.root).toHaveAttribute('data-playing-animation', 'enabled');
    await expect(playingRow).toHaveClass(/album-track-table__row--playing/);
    await expect(playingRow).toHaveClass(/album-track-table__row--animated/);
    await expect(playingRow).toHaveCSS('outline-style', 'solid');
    await expect(playingRow).toHaveCSS('outline-width', '1px');
    for (const spectrum of await table.readPlayingSpectra()) {
      expect(spectrum.display).toBe('none');
    }
    expect(await table.readRunningAnimationCount()).toBe(0);
  });
});

// After an Android update the new app loads the page Update was pressed on from its address alone:
// cookies and local storage remain, but none of the old page's history or session storage.
test('FTC-ALBUM-DETAILS-036 Album Details open at phone width is open again for the same album when its address loads in a new page', { tag: '@area:album-details' }, async ({
  freshBrowserSession,
  galleryActions,
  navigationPanelActions,
  page,
  searchToolbarActions,
  trackModalActions,
}) => {
  // Found by search, as the other cases here do: an earlier case of the shard may leave the gallery
  // on another artist, and only cards near the view are rendered.
  await galleryActions.goto('/?surface=albums');
  await navigationPanelActions.clickAllArtists({ expectArtistQueryCleared: true });
  await galleryActions.waitForGalleryReady();
  await page.setViewportSize({ width: 390, height: 844 });
  await new MobileLayoutPage(page).search(MULTI_DISC_ALBUM);
  await searchToolbarActions.waitForQuery(MULTI_DISC_ALBUM);
  await galleryActions.waitForAlbumVisible(MULTI_DISC_ALBUM);
  await galleryActions.clickAlbumDetailsByAlbumName(MULTI_DISC_ALBUM);
  await trackModalActions.waitForReady();
  const opened = new MobileLayoutPage(page);
  await expect(opened.albumPage).toBeVisible();
  await expect(opened.pageTitle).toHaveText(MULTI_DISC_ALBUM);
  const trackCount = await opened.albumRows.count();
  expect(trackCount).toBeGreaterThan(0);
  const kept = new URL(page.url());
  expect(kept.searchParams.get('mobile_page')).toBe('album');
  const album = kept.searchParams.get('mobile_album');
  expect(album).toBeTruthy();

  // A new tab of the same browser context: its cookies and local storage, none of this tab's history.
  const { page: fresh } = await freshBrowserSession.create({ tabOf: { context: page.context() } });
  await fresh.setViewportSize({ width: 390, height: 844 });
  await fresh.goto(kept.toString());
  const reopened = new MobileLayoutPage(fresh);
  await expect(reopened.albumPage).toBeVisible();
  await expect(reopened.pageTitle).toHaveText(MULTI_DISC_ALBUM);
  await expect(reopened.trackTable).toBeVisible();
  await expect(reopened.albumRows).toHaveCount(trackCount);
  const address = new URL(fresh.url());
  expect(address.searchParams.get('mobile_page')).toBe('album');
  expect(address.searchParams.get('mobile_album')).toBe(album);
});
