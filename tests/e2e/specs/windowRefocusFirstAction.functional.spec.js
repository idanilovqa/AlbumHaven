import { expect, test } from '../support/baseFixtures.js';
import { AnchoredDropdownActions } from '../actions/anchoredDropdownActions.js';
import { AnchoredDropdowns } from '../poms/anchoredDropdowns.js';
import { GalleryRegressions } from '../poms/galleryRegressions.js';
import { createWindowFocusSwitcher } from '../helpers/windowFocusReturn.js';
import { COVER_LOOKUP_TEST_TARGETS } from '../helpers/coverLookupFixtureData.js';
import { resolveBrowserProjectUse } from '../../../scripts/playwright-runtime-flags.cjs';

// Owner (2026-12-09, Windows desktop, "Guard the focusing click"): a click that itself brings the browser
// window back from another app only brings it back. Once the window is in front without a click (another
// app was minimized), the very next click or key acts at once. The bundled headless shell never moves
// window focus, so a run on it uses Chromium's new headless mode (CI runs Chrome).
const projectUse = resolveBrowserProjectUse(process.env.PLAYWRIGHT_BROWSER || 'chromium');
if (!projectUse.channel && !projectUse.launchOptions?.executablePath) test.use({ channel: 'chromium' });

const ARTIST = 'Neal Morse';
// An album of that artist whose tracks have media, so its Play button really plays.
const PLAYABLE_ALBUM = 'Joseph: Part One - The Dreamer';
const SEARCH = 'Neal';
const COVER_TARGET = COVER_LOOKUP_TEST_TARGETS.canonicalPersistence;
const COVER_TARGET_URL = `/albums?q=${encodeURIComponent(COVER_TARGET.artist.toLowerCase())}&artist=${encodeURIComponent(COVER_TARGET.artist)}&gallery_scope=all&category=main_library&category=hoard&category=new_arrivals`;

test('FTC-REFOCUS-001 the click that brings the window back does nothing, and once the window is back the first click or key acts at once', {
  tag: '@area:gallery-search',
}, async ({
  page, coverLookupActions, galleryActions, globalPlayerActions, navigationPanelActions, playbackEvidence, searchToolbarActions,
  stepLogger, trackModalActions,
}) => {
  test.setTimeout(300000);
  const ui = new GalleryRegressions(page);
  const albumTypes = new AnchoredDropdownActions(new AnchoredDropdowns(page)).galleryDropdowns()[0];
  const playableCard = galleryActions.galleryPage.albumCard.detailsButtonByAlbumName(PLAYABLE_ALBUM).first();
  const focus = await createWindowFocusSwitcher(page);
  try {
    await stepLogger.step('Open the library with the Artists tree', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await navigationPanelActions.openArtistTree();
    });
    await stepLogger.step('After the window is back, the first click on an artist in the tree opens their gallery', async () => {
      await focus.leaveAndReturn();
      await navigationPanelActions.clickVisibleSidebarArtistByName(ARTIST);
      await navigationPanelActions.waitForSidebarSelection(ARTIST, { timeout: 10000 });
      await galleryActions.waitForSelectedArtistGallery(ARTIST, { timeout: 10000 });
    });
    await stepLogger.step('After the window is back, the first click opens Album Types and the first click outside closes it', async () => {
      await focus.leaveAndReturn();
      await albumTypes.trigger.click();
      await expect(albumTypes.surface).toBeVisible({ timeout: 2000 });
      await focus.leaveAndReturn();
      await ui.summary.click();
      await expect(albumTypes.surface).toBeHidden({ timeout: 2000 });
    });
    await stepLogger.step('After the window is back, the first click on an album card opens Album Details', async () => {
      await galleryActions.revealInGalleryByWheel(playableCard);
      await focus.leaveAndReturn();
      await playableCard.click();
      await trackModalActions.waitForInteractiveSummary({ timeout: 10000 });
    });
    await stepLogger.step('After the window is back, the first click on a track\'s Play button plays it', async () => {
      await focus.leaveAndReturn();
      const playbackMark = await playbackEvidence.playbackMark();
      const track = await trackModalActions.playTrackAt(0);
      await globalPlayerActions.waitForCurrentTrack({ path: track.path, trackTitle: track.title }, { timeout: 10000 });
      await globalPlayerActions.waitForPlaybackState({ paused: false }, { timeout: 10000 });
      const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: playbackMark, path: track.path });
      expect(evidence.nonZeroSamples).toBeGreaterThan(0);
      expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
    });
    await stepLogger.step('After the window is back, the first click on the backdrop closes Album Details', async () => {
      await focus.leaveAndReturn();
      await trackModalActions.trackModal.clickBackdropOnce();
      await trackModalActions.waitForClosed({ timeout: 2000 });
    });
    await stepLogger.step('After the window is back, the first click on the player\'s Pause button pauses', async () => {
      await focus.leaveAndReturn();
      await globalPlayerActions.globalPlayer.playButton.click();
      await globalPlayerActions.waitForPlaybackState({ paused: true }, { timeout: 5000 });
      await expect(globalPlayerActions.globalPlayer.playButton).toHaveAttribute('aria-label', 'Play');
    });
    await stepLogger.step('After the window is back, the first click into Search takes the typed query', async () => {
      await focus.leaveAndReturn();
      await searchToolbarActions.clickTypeAndSubmit(SEARCH);
      await expect(ui.search).toHaveValue(SEARCH);
      await searchToolbarActions.waitForQuery(SEARCH, { timeout: 10000 });
    });
    await stepLogger.step('The click that brings the window back on an album card opens nothing; the next click opens Album Details', async () => {
      await navigationPanelActions.clickVisibleSidebarArtistByName(ARTIST);
      await galleryActions.waitForSelectedArtistGallery(ARTIST, { timeout: 10000 });
      await galleryActions.revealInGalleryByWheel(playableCard);
      await focus.leave();
      await playableCard.click();
      await expect(trackModalActions.trackModal.dialog).toBeHidden();
      await expect(playableCard).toBeVisible();
      await playableCard.click();
      await trackModalActions.waitForInteractiveSummary({ timeout: 10000 });
    });
    await stepLogger.step('The click that brings the window back on the backdrop keeps Album Details open; the next click closes it', async () => {
      await focus.leave();
      await trackModalActions.trackModal.clickBackdropOnce();
      await expect(trackModalActions.trackModal.dialog).toBeVisible();
      await trackModalActions.trackModal.clickBackdropOnce();
      await trackModalActions.waitForClosed({ timeout: 2000 });
    });
    await stepLogger.step('Open Cover Look Up for an album with local art', async () => {
      await galleryActions.goto(COVER_TARGET_URL);
      await galleryActions.waitForGalleryReady();
      expect(await galleryActions.selectAlbumDetailsByIdentity(COVER_TARGET)).toEqual(COVER_TARGET);
      await trackModalActions.waitForLoadedSummary();
      await trackModalActions.openCoverLookup();
      await coverLookupActions.waitForModalReady();
    });
    await stepLogger.step('After the window is back, the first click on a local cover in Cover Look Up selects it', async () => {
      const candidate = (await coverLookupActions.readLocalCoverCandidates()).find((item) => !item.isActive);
      expect(candidate, 'an inactive local cover to choose').toBeTruthy();
      await focus.leaveAndReturn();
      const selected = await coverLookupActions.selectLocalCoverBySourcePath(candidate.sourcePath, { timeout: 2000 });
      expect(selected.sourcePath).toBe(candidate.sourcePath);
    });
    await coverLookupActions.closeModal();
  } finally {
    await focus.dispose();
  }
});
