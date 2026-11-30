import { expect, test } from '../support/baseFixtures.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';

// The functional-core album with one main disc and an explicitly labelled bonus disc (FTC-ALBUM-DETAILS-005).
const MAIN_AND_BONUS_ALBUM = 'Explicit Disc Label Control';
// The functional-core album the playback cases play (FTC-ALBUM-DETAILS components).
const PLAYBACK_ALBUM = 'Featured Signal Collection';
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
      await galleryActions.goto('/');
      await expect(mobileLayout.home).toBeVisible();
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

test.describe('phone played track row', () => {
  // A real touch phone: no hover, so a tap leaves :hover and focus on the row that a touch screen never clears.
  test.use({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } });

  test('FTC-ALBUM-DETAILS-044 on a phone the tapped track looks exactly like an idle track once playback moves on', { tag: '@area:album-details' }, async ({
    galleryActions,
    globalPlayerActions,
    page,
    playbackEvidence,
    searchToolbarActions,
    stepLogger,
    trackModalActions,
  }) => {
    const mobileLayout = new MobileLayoutPage(page);
    const table = trackModalActions.trackModal.albumTrackTable;
    let idle;
    let second;

    await stepLogger.step('Open a several-track album on a phone', async () => {
      await galleryActions.goto('/');
      await expect(mobileLayout.home).toBeVisible();
      await mobileLayout.search(PLAYBACK_ALBUM);
      await searchToolbarActions.waitForQuery(PLAYBACK_ALBUM);
      await galleryActions.waitForAlbumVisible(PLAYBACK_ALBUM);
      await galleryActions.clickAlbumDetailsByAlbumName(PLAYBACK_ALBUM);
      await trackModalActions.waitForLoadedSummary();
      await expect(mobileLayout.albumPage).toBeVisible();
      expect(await table.rows.count(), 'a tapped, a next and an untouched track').toBeGreaterThanOrEqual(3);
      idle = await table.readRowLook(2);
      expect(idle).toMatchObject({ number: 'visible', play: '0' });
    });

    await stepLogger.step('Tap the first track; it plays', async () => {
      const first = await trackModalActions.readTrackAt(0);
      const playbackMark = await playbackEvidence.playbackMark();
      await table.playButtons.nth(0).tap();
      await globalPlayerActions.waitForCurrentTrack({ path: first.path, trackTitle: first.title });
      const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: playbackMark, path: first.path });
      expect(evidence.nonZeroSamples, 'the tapped track really sounds').toBeGreaterThan(0);
      expect(evidence.renderedFrameDelta, 'the tapped track really renders').toBeGreaterThan(0);
      await expect(table.rows.nth(0)).toHaveClass(/album-track-table__row--playing/u);
      second = await trackModalActions.readTrackAt(1);
    });

    await stepLogger.step('PHONE-PLAYED-ROW-TINT: after the tapped track ends and the next plays, the tapped row is left untinted', async () => {
      // The phone player has no Next control: play the tapped track to its end, as the owner reported.
      const { duration } = await globalPlayerActions.waitForFullTrackTiming();
      await globalPlayerActions.seekToSeconds(Math.max(0, duration - 1));
      await globalPlayerActions.waitForCurrentTrack({ path: second.path, trackTitle: second.title });
      await expect(table.rows.nth(1)).toHaveClass(/album-track-table__row--playing/u);
      await expect(table.rows.nth(0)).not.toHaveClass(/album-track-table__row--(current|playing)/u);
      await expect(table.rowNumbers.nth(0)).toBeVisible();
      await expect.poll(() => table.readRowLook(0), 'the tapped row looks like an untouched one').toEqual(idle);
      await expect(table.playingRows).toHaveCount(1);
      await globalPlayerActions.pauseIfPlaying();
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
