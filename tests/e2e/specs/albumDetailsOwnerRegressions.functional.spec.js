import { expect, test } from '../support/baseFixtures.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';

// The functional-core album with one main disc and an explicitly labelled bonus disc (FTC-ALBUM-DETAILS-005).
const MAIN_AND_BONUS_ALBUM = 'Explicit Disc Label Control';
const summaryKey = (item) => (item.kind === 'row' ? 'row' : `${item.kind}:${item.text}`);

test.describe('phone Album Details totals', () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 } });

  test('FTC-ALBUM-DETAILS-042 on a phone the main-album total follows the last main disc and every length keeps its label and number on one line', { tag: '@area:album-details' }, async ({
    galleryActions,
    page,
    searchToolbarActions,
    stepLogger,
    trackModalActions,
  }) => {
    const mobileLayout = new MobileLayoutPage(page);
    const table = trackModalActions.trackModal.albumTrackTable;

    await stepLogger.step('Open the main-plus-bonus album on a phone', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await mobileLayout.search(MAIN_AND_BONUS_ALBUM);
      await searchToolbarActions.waitForQuery(MAIN_AND_BONUS_ALBUM);
      await galleryActions.waitForAlbumVisible(MAIN_AND_BONUS_ALBUM);
      await galleryActions.clickAlbumDetailsByAlbumName(MAIN_AND_BONUS_ALBUM);
      await trackModalActions.waitForLoadedSummary();
      await expect(mobileLayout.albumPage).toBeVisible();
    });

    await stepLogger.step('UI-13: Total Main Album Length closes the main disc; the bonus disc ends with its length, then Total Length', async () => {
      const sequence = await table.readSequence();
      expect(sequence.map(summaryKey).filter((key) => key !== 'row')).toEqual([
        'heading:CD 1',
        'total:Total Main Album Length: 3:00',
        'heading:Bonus Disc',
        'total:Bonus Disc Length: 22:30',
        'total:Total Length: 25m 30s',
      ]);
      const mainTotal = sequence.findIndex((item) => item.text === 'Total Main Album Length: 3:00');
      expect(sequence[mainTotal - 1].kind, 'the main total directly follows the main disc rows').toBe('row');
      expect(sequence[mainTotal + 1], 'the bonus disc starts right after the main total').toEqual({ kind: 'heading', text: 'Bonus Disc' });
    });

    await stepLogger.step('UI-13: each length line keeps its label and number on one line on the phone', async () => {
      const lines = await table.readSummaryLineBoxes();
      expect(lines.map((line) => line.text)).toEqual([
        'Total Main Album Length: 3:00', 'Bonus Disc Length: 22:30', 'Total Length: 25m 30s',
      ]);
      for (const line of lines) expect(line, line.text).toMatchObject({ lineBoxes: 1, overflows: false });
    });
  });
});

test('FTC-ALBUM-DETAILS-043 after switching browser tabs one backdrop click closes Album Details', { tag: '@area:album-details' }, async ({
  galleryActions,
  page,
  searchToolbarActions,
  stepLogger,
  trackModalActions,
}) => {
  await stepLogger.step('Open Album Details', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(MAIN_AND_BONUS_ALBUM, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(MAIN_AND_BONUS_ALBUM);
    await galleryActions.waitForAlbumVisible(MAIN_AND_BONUS_ALBUM);
    await galleryActions.clickAlbumDetailsByAlbumName(MAIN_AND_BONUS_ALBUM);
    await trackModalActions.waitForLoadedSummary();
  });

  await stepLogger.step('SMALL-7: switch to another browser tab and back, then one backdrop click closes the dialog', async () => {
    const otherTab = await page.context().newPage();
    try {
      await otherTab.bringToFront();
      await page.bringToFront();
      // A person reaches for the backdrop after the tab switch; the click is the first one in this tab.
      await page.waitForTimeout(1000);
      await trackModalActions.trackModal.clickBackdropOnce();
      await expect(trackModalActions.trackModal.dialog).toBeHidden({ timeout: 2000 });
    } finally {
      await otherTab.close();
    }
  });
});
