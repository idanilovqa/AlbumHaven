import { randomUUID } from 'node:crypto';
import fs from 'node:fs/promises';
import path from 'node:path';
import { expect, test } from '../support/baseFixtures.js';
import { recordAppRequests } from '../helpers/appRequestRecorder.js';
import {
  BAND_ALBUM, RELATED_COPY_TITLES, SOLO_ALBUM, createRelatedArtistCopyFixture, linkRelatedArtistCopyArtists,
  removeRelatedArtistCopyFixture,
} from '../helpers/relatedArtistCopyFixture.js';
import {
  evaluateTimingBudget, expectTimingBudget, formatTimingBudgetOutcome, performanceTimingBudget,
} from '../helpers/timingBudget.js';
import { rescanForNextCase, restartForNextCase } from '../helpers/libraryForNextCase.js';

// Owner, 2026-12-07: one release copied under a band and under a related artist (a member's solo name, linked
// to the band in Artist Family by hand) is one album copied twice, and "Delete this copy" removes
// the band's copy although its album artist differs from the surviving copy's.
const ALBUM_TRACK_ARTIST_REASON = 'Album artist does not match track artist';
const ALBUM_OPEN_BUDGET = performanceTimingBudget('selected-artist.albumDetailsOpenMs');

let ownedFixture;

test.beforeEach(async ({ managedAppLifecycle, galleryActions, appBarActions }) => {
  await managedAppLifecycle.stop();
  try {
    ownedFixture = await createRelatedArtistCopyFixture(`E2E Related Artist Copy ${randomUUID().replaceAll('-', '')}`);
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
  await linkRelatedArtistCopyArtists(ownedFixture);
  // The link marks both artists' albums; the next scan reads them into Problematic Files.
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
});

test.afterEach(async ({ managedAppLifecycle, galleryActions, appBarActions }) => {
  await managedAppLifecycle.stop();
  try {
    if (ownedFixture) await removeRelatedArtistCopyFixture(ownedFixture);
  } finally {
    ownedFixture = null;
    await restartForNextCase(managedAppLifecycle);
  }
  await rescanForNextCase({ galleryActions, appBarActions });
});

test('FTC-DUPES-005 one release copied under a band and under a member\'s solo name, the two linked in Artist Family, shows the Duplicate files marker on both albums, lists Album artist does not match track artist only for the band album whose tracks name the member, and Delete this copy removes the band copy', { tag: '@area:problematic-files' }, async ({
  page, galleryActions, utilityTabBarActions, utilityProblematicFilesActions, settingsModalAppBarActions, stepLogger,
}) => {
  test.setTimeout(300000);
  const albumCard = galleryActions.galleryPage.albumCard;
  const openArtist = async (artist) => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(artist)}`);
    await galleryActions.waitForGalleryReady();
  };
  const openProblematicFiles = async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady();
    await utilityProblematicFilesActions.search(ownedFixture.suffix);
    await utilityProblematicFilesActions.waitForSearchResults(ownedFixture.suffix);
  };

  await stepLogger.step('Both albums carry the Duplicate files marker in their artists\' galleries', async () => {
    for (const [artist, album] of [[ownedFixture.band, BAND_ALBUM], [ownedFixture.solo, SOLO_ALBUM]]) {
      await openArtist(artist);
      await expect(albumCard.cardByAlbumName(album).first()).toBeVisible();
      await expect(albumCard.duplicateMarkerByAlbumName(album).first()).toBeVisible();
    }
  });

  await stepLogger.step('Only the band album lists Album artist does not match track artist', async () => {
    await openProblematicFiles();
    const solo = await utilityProblematicFilesActions.selectAlbumByTitle(SOLO_ALBUM);
    expect(solo.artist).toBe(ownedFixture.solo);
    expect(solo.problemReasons).toContain('Duplicate files');
    expect(solo.problemReasons).not.toContain(ALBUM_TRACK_ARTIST_REASON);
    const band = await utilityProblematicFilesActions.selectAlbumByTitle(BAND_ALBUM);
    expect(band.artist).toBe(ownedFixture.band);
    expect(band.problemReasons).toContain('Duplicate files');
    expect(band.problemReasons).toContain(ALBUM_TRACK_ARTIST_REASON);
  });

  await stepLogger.step('Delete this copy removes the band copy and keeps the solo copy', async () => {
    const tab = utilityProblematicFilesActions.utilityProblematicFilesTab;
    await expect(tab.duplicateCopies).toHaveCount(2);
    // The band copy's folder is named as its album (capital С); the solo copy's is not.
    const bandCopy = tab.duplicateCopyByText(new RegExp(BAND_ALBUM, 'u'));
    await expect(bandCopy).toHaveCount(1);
    await tab.deleteDuplicateCopyButton(bandCopy).click();
    await expect(tab.deleteDuplicateCopyDialog).toBeVisible();
    await tab.deleteDuplicateCopyConfirmButton.click();
    await expect(tab.duplicateCopyDeletedToast).toBeVisible({ timeout: 60000 });
    await expect(tab.errorToasts).toHaveCount(0);
    await expect.poll(() => fs.access(ownedFixture.band_folder).then(() => true, () => false)).toBe(false);
    await expect(fs.access(ownedFixture.solo_folder)).resolves.toBeUndefined();
    // DELETE-COPY-ACROSS-01 (owner, 2026-12-07, "Both"): "The copy is deleted, the other copy stays, and the
    // duplicate leaves the list" -- in the open list, without leaving Problematic Files.
    await expect(tab.listItemByTitle(BAND_ALBUM), 'the deleted band copy leaves the list').toHaveCount(0, { timeout: 30000 });
    await expect.poll(async () => (await utilityProblematicFilesActions.readVisibleListItems())
      .filter(item => item.title.startsWith(SOLO_ALBUM) && /Duplicate files/u.test(item.issues))
      .map(item => item.title), { message: 'the surviving copy is no longer listed as a duplicate', timeout: 30000 }).toEqual([]);
  });

  await stepLogger.step('The surviving solo album loses the Duplicate files marker', async () => {
    await page.keyboard.press('Escape');
    await openArtist(ownedFixture.solo);
    await expect(albumCard.cardByAlbumName(SOLO_ALBUM).first()).toBeVisible();
    await expect(albumCard.duplicateMarkerByAlbumName(SOLO_ALBUM)).toHaveCount(0);
  });
});

test('FTC-DUPES-006 a duplicate-copy delete the server refuses keeps the entry selected with its loaded detail, shows the error and reloads neither the list nor the detail', { tag: '@area:problematic-files' }, async ({
  page, utilityTabBarActions, utilityProblematicFilesActions, settingsModalAppBarActions, stepLogger,
}) => {
  // DUP-COPY-DELETE-01 (owner, 2026-12-09): a failed delete reloaded Problematic Files, dropped the selection and
  // left the detail Loading for seconds, only to show again what was open before. A file held open in the copy's
  // folder makes the server's real delete fail: Windows refuses to move a folder that holds an open file.
  test.setTimeout(300000);
  const tab = utilityProblematicFilesActions.utilityProblematicFilesTab;
  let selectedKey = '';

  await stepLogger.step('The band album is open with both copies', async () => {
    // The rescan's index fill refreshes an open list when the page sees it settle (heavy-gate run 48293711616:
    // that refresh landed in the reload window); it settles before the list opens.
    await utilityProblematicFilesActions.waitForPageObservedIndexReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady();
    await utilityProblematicFilesActions.search(ownedFixture.suffix);
    await utilityProblematicFilesActions.waitForSearchResults(ownedFixture.suffix);
    const band = await utilityProblematicFilesActions.selectAlbumByTitle(BAND_ALBUM);
    expect(band.artist).toBe(ownedFixture.band);
    selectedKey = String(await tab.activeListItem.first().getAttribute('data-problematic-album-key') || '');
    expect(selectedKey).not.toBe('');
    await expect(tab.duplicateCopies).toHaveCount(2);
    // The list's own later pages are no reload: they end before the requests are recorded (run 51163929914).
    await tab.waitForRemainingPagesLoaded();
  });

  await stepLogger.step('Deleting the band copy while its folder is in use fails without a reload', async () => {
    const reloads = recordAppRequests(page, ['/utilities/problematic-files', '/utilities/problematic-files/detail']);
    const heldFile = await fs.open(path.join(ownedFixture.band_folder, '01.mp3'), 'r');
    try {
      const bandCopy = tab.duplicateCopyByText(new RegExp(BAND_ALBUM, 'u'));
      await expect(bandCopy).toHaveCount(1);
      await tab.deleteDuplicateCopyButton(bandCopy).click();
      await expect(tab.deleteDuplicateCopyDialog).toBeVisible();
      await tab.deleteDuplicateCopyConfirmButton.click();
      await expect(tab.errorToasts).toHaveCount(1, { timeout: 60000 });
      await expect(tab.errorToasts.first()).not.toHaveText(/^\s*$/u);
      await expect(tab.duplicateCopyDeletedToast).toHaveCount(0);
      // The same entry, selected, with the detail it showed before: never a Loading state.
      await expect(tab.activeListItem).toHaveCount(1);
      await expect(tab.activeListItem).toHaveAttribute('data-problematic-album-key', selectedKey);
      await expect(tab.detailTitle).toHaveText(albumTitlePattern(BAND_ALBUM));
      await expect(tab.duplicateCopies).toHaveCount(2);
      await expect(tab.detailEmptyState).toHaveCount(0);
      await expect(tab.duplicateCopyRemovalPending).toHaveCount(0);
      // Settled: nothing asks for the list or the detail again.
      await page.waitForTimeout(2000);
      await expect(tab.detailEmptyState).toHaveCount(0);
      await expect(tab.activeListItem).toHaveAttribute('data-problematic-album-key', selectedKey);
      expect(reloads.stop()).toEqual([]);
    } finally {
      await heldFile.close();
    }
    await expect(fs.access(ownedFixture.band_folder)).resolves.toBeUndefined();
    await expect(fs.access(ownedFixture.solo_folder)).resolves.toBeUndefined();
  });
});

test('FTC-DUPES-007 Album Details of a release copied under a band and under a member\'s solo name opens from either card on that card\'s copy, drawing its tracks and both copy tabs once within the Album Details opening budget', { tag: ['@area:album-details', '@runner-exclusive'] }, async ({
  page, galleryActions, trackModalActions, stepLogger,
}) => {
  // DDT-DUPES-01 (owner, 2026-12-07): "Прекрасная Любовь, especially opened from Юрий Шевчук card opens extremely
  // slow - album details feel staggered." Opening it from either card shows that card's copy, its tracks and both
  // copy tabs in one draw, and nothing draws the track list again.
  test.setTimeout(300000);
  const albumCard = galleryActions.galleryPage.albumCard;
  const trackModal = trackModalActions.trackModal;
  const cards = [
    { artist: ownedFixture.band, album: BAND_ALBUM, folder: ownedFixture.band_folder },
    { artist: ownedFixture.solo, album: SOLO_ALBUM, folder: ownedFixture.solo_folder },
  ];
  for (const card of cards) {
    await stepLogger.step(`Album Details opened from the ${card.album} card under ${card.artist}`, async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(card.artist)}`);
      await galleryActions.waitForGalleryReady();
      const detailsButton = albumCard.detailsButtonByAlbumName(card.album);
      await expect(detailsButton).toBeVisible();
      const observation = await trackModal.startTrackListDrawObservation();
      let draws;
      try {
        await detailsButton.click();
        await trackModalActions.waitForInteractiveSummary();
        await expect(trackModal.duplicateSourceTabs).toHaveCount(2);
        // Settled: a late answer or refresh drawing the list again would land here.
        await page.waitForTimeout(1500);
      } finally {
        draws = await trackModal.finishTrackListDrawObservation(observation);
      }
      const label = `Album Details from the ${card.album} card`;
      stepLogger.note(`${label}: ${draws.length} track-list draw(s): ${JSON.stringify(draws)}`, 2);
      if (draws.length) stepLogger.note(formatTimingBudgetOutcome(label, evaluateTimingBudget(draws[0].atMs, ALBUM_OPEN_BUDGET)), 2);
      expect(draws.length, `the track list was drawn ${draws.length} times: ${JSON.stringify(draws)}`).toBe(1);
      const [draw] = draws;
      expect(draw.tabCount, 'the copy tabs were not drawn with the tracks').toBe(2);
      expect(draw.rowCount).toBe(RELATED_COPY_TITLES.length);
      // The card's own copy is the active tab, whose tooltip names the card's folder.
      expect(draw.activeTab, 'no copy tab was active when the tracks were drawn').toBeGreaterThanOrEqual(0);
      expect(path.resolve(draw.activeFolder), `the tracks drawn were not the ${card.album} card's copy`)
        .toBe(path.resolve(card.folder));
      await expect(trackModal.duplicateSourceTabs.nth(draw.activeTab)).toHaveClass(/\bis-active\b/u);
      expectTimingBudget(expect, draw.atMs, ALBUM_OPEN_BUDGET, label);
      await trackModalActions.close();
    });
  }
});

function albumTitlePattern(title) {
  const escaped = title.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return new RegExp(`^\\s*${escaped}(?:\\s+\\/\\s+.+)?\\s*$`, 'u');
}
