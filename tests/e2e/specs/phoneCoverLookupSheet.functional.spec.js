import { expect, test } from '../support/baseFixtures.js';
import {
  buildFixtureManualUrls,
  COVER_LOOKUP_TEST_TARGETS,
  findFixtureCoverBySubtitle,
} from '../helpers/coverLookupFixtureData.js';
import { startFrameStateRecorder } from '../helpers/frameStateRecorder.js';

const PHONE = { width: 390, height: 844 };
const TARGET = COVER_LOOKUP_TEST_TARGETS.canonicalPersistence;
const TARGET_COVER = 'Synthetic Cover Artist 03 - Portrait Fixture 03 - 2026';

test.use({ hasTouch: true });

test('FTC-COVERS-061 on a phone Cover Look Up opened from a notification slides up as a bottom sheet and slides down on X, a backdrop tap and a drag', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  page,
  stepLogger,
  trackModalActions,
}, testInfo) => {
  testInfo.setTimeout(240000);
  const { coverLookup } = coverLookupActions;
  const shown = ({ state }) => state.sheet.visible && String(state.overlay.class).includes('is-mobile-sheet');
  let taskId = '';

  await stepLogger.step('Start a cover look up so its notification lists covers found', async () => {
    const cover = findFixtureCoverBySubtitle(TARGET_COVER);
    expect(cover).toBeTruthy();
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(TARGET)).toEqual(TARGET);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    await coverLookupActions.setProviderFixtureMode('normal');
    await coverLookupActions.enterManualUrls(buildFixtureManualUrls(cover).slice(1));
    const start = await coverLookupActions.startSearch();
    taskId = String(start.task?.id || '').trim();
    expect(taskId).not.toBe('');
    await coverLookupActions.closeModal();
    await trackModalActions.close();
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForDrawerOpen();
    await coverLookupActions.waitForTaskStatusById(taskId, /^(?:\d+ )?covers found$/u);
    await page.setViewportSize(PHONE);
  });

  const closes = {
    X: () => coverLookup.closeModalButton.tap(),
    backdrop: async () => {
      const sheet = await coverLookup.modalDialog.boundingBox();
      expect(sheet.y, 'the sheet leaves backdrop above it').toBeGreaterThan(40);
      await page.touchscreen.tap(PHONE.width / 2, Math.max(20, sheet.y / 2));
    },
    drag: () => coverLookupActions.swipeNotificationMobileSheetDown(),
  };

  for (const [name, close] of Object.entries(closes)) {
    await stepLogger.step(`P2-MOB-4 / INT-023: the notification's Cover Look Up slides up, then slides down when closed with the ${name}`, async () => {
      const opening = await startFrameStateRecorder(page, coverLookup.mobileSheetProbes);
      await coverLookupActions.openTaskById(taskId);
      await coverLookupActions.waitForModalReady();
      await coverLookupActions.expectNotificationMobileSheet();
      await page.waitForTimeout(500);
      const opened = (await opening.finish()).filter(shown);
      expect(opened.some(({ state }) => state.sheet.animations.includes('bottom-sheet-enter')), 'opening slides up').toBe(true);
      expect(opened.some(({ state }) => state.overlay.animations.includes('bottom-sheet-backdrop-enter')), 'the backdrop fades in').toBe(true);
      const restingTop = opened.at(-1).state.sheet.rect.y;

      const closing = await startFrameStateRecorder(page, coverLookup.mobileSheetProbes);
      await close();
      await coverLookup.waitForHidden(coverLookup.modal, { timeout: 30000 });
      await coverLookupActions.waitForDrawerOpen();
      const closed = await closing.finish();
      const exiting = closed.filter(({ state }) => shown({ state }) && state.sheet.animations.includes('bottom-sheet-exit'));
      expect(exiting.length, `closing with the ${name} slides down`).toBeGreaterThan(0);
      expect(Math.max(...exiting.map(({ state }) => state.sheet.rect.y)), `the sheet moves down while closing with the ${name}`)
        .toBeGreaterThan(restingTop);
      expect(closed.some(({ state }) => state.overlay.animations.includes('bottom-sheet-backdrop-exit')), 'the backdrop fades out').toBe(true);
      // The sheet is removed only after its exit motion started, never dropped at once.
      const firstHidden = closed.findIndex(({ state }) => !state.sheet.visible);
      expect(firstHidden, 'the sheet is removed after the animation').toBeGreaterThan(closed.indexOf(exiting[0]));
      await expect(coverLookup.mobileSheet).toHaveCount(0);
    });
  }
});
