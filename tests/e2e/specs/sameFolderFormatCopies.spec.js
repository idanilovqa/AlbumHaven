import { randomUUID } from 'node:crypto';
import path from 'node:path';
import { expect, test } from '../support/baseFixtures.js';
import {
  SAME_FOLDER_COPIES_ALBUM, SAME_FOLDER_COPIES_TITLES,
  createSameFolderCopiesFixture, removeSameFolderCopiesFixture,
} from '../helpers/sameFolderCopiesFixture.js';
import { withTrackPaths } from '../helpers/trackReferences.js';

// Owner, 2026-12-01 (FEAT-DUP-004 option A): FLAC and MP3 copies of one album in one folder are duplicate
// copies, each its own "Files N · FORMAT" tab with one row per track and its own total.
const COPIES = [
  { label: 'Files 1 · FLAC', extension: '.flac' },
  { label: 'Files 2 · MP3', extension: '.mp3' },
];

let ownedFixture;

test.beforeEach(async ({ managedAppLifecycle, galleryActions, appBarActions }) => {
  await managedAppLifecycle.stop();
  try {
    ownedFixture = await createSameFolderCopiesFixture(`E2E Format Copies ${randomUUID().replaceAll('-', '')}`);
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
});

test.afterEach(async ({ managedAppLifecycle, galleryActions, appBarActions }) => {
  await managedAppLifecycle.stop();
  try {
    if (ownedFixture) await removeSameFolderCopiesFixture(ownedFixture);
  } finally {
    ownedFixture = null;
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
});

test('FTC-DUPES-004 an album folder holding FLAC and MP3 copies of its tracks shows one card with the Duplicate files marker, Files 1 · FLAC and Files 2 · MP3 tabs of one row per track each totalled once, and a Problematic Files entry', { tag: '@area:album-details' }, async ({
  galleryActions, trackModalActions, utilityTabBarActions, utilityProblematicFilesActions,
  settingsModalAppBarActions, stepLogger,
}) => {
  test.setTimeout(240000);
  const { trackModal } = trackModalActions;
  const albumCard = galleryActions.galleryPage.albumCard;
  const trackCount = SAME_FOLDER_COPIES_TITLES.length;
  const oneCopySeconds = trackCount * ownedFixture.seconds;

  await stepLogger.step('Show the album as one card carrying the Duplicate files marker', async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(ownedFixture.artist)}`);
    await galleryActions.waitForGalleryReady();
    await expect(albumCard.cards).toHaveCount(1);
    await expect(albumCard.cardByAlbumName(SAME_FOLDER_COPIES_ALBUM)).toHaveCount(1);
    await expect(albumCard.duplicateMarkerByAlbumName(SAME_FOLDER_COPIES_ALBUM)).toHaveCount(1);
  });

  await stepLogger.step('Open Album Details on the duplicate files alert with one folder button and two copy tabs', async () => {
    await galleryActions.clickAlbumDetailsByAlbumName(SAME_FOLDER_COPIES_ALBUM);
    await trackModalActions.waitForLoadedSummary();
    await expect(trackModal.duplicateWarning).toBeVisible();
    await expect(trackModal.duplicateWarning).toContainText('Duplicate album files');
    await expect(trackModal.duplicateFolderButtons).toHaveCount(1);
    await expect(trackModal.duplicateSourceTabs).toHaveText(COPIES.map(copy => copy.label));
  });

  for (const [index, copy] of COPIES.entries()) {
    await stepLogger.step(`${copy.label} lists one row per track from its own files, totalled once`, async () => {
      await trackModal.duplicateSourceTabs.nth(index).click();
      await expect(trackModal.duplicateSourceTabs.nth(index)).toHaveClass(/\bis-active\b/u);
      await expect(trackModal.trackRows).toHaveCount(trackCount);
      // Rows name their files by reference; each is compared as the fixture file it names.
      const tracks = await withTrackPaths(
        await Promise.all(SAME_FOLDER_COPIES_TITLES.map((_title, row) => trackModalActions.readTrackAt(row))),
      );
      expect(tracks.map(track => track.title)).toEqual(SAME_FOLDER_COPIES_TITLES);
      expect(tracks.map(track => path.extname(track.path))).toEqual(Array(trackCount).fill(copy.extension));
      expect(new Set(tracks.map(track => track.path)).size).toBe(trackCount);
      const totalSeconds = await trackModalActions.readTotalLengthSeconds();
      expect(Math.abs(totalSeconds - oneCopySeconds), `${copy.label} totals one copy`).toBeLessThanOrEqual(trackCount);
    });
  }

  await stepLogger.step('List the album in Problematic Files with Duplicate files', async () => {
    await trackModal.closeButton.click();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady();
    await utilityProblematicFilesActions.search(ownedFixture.artist);
    await utilityProblematicFilesActions.waitForSearchResults(ownedFixture.artist);
    const summary = await utilityProblematicFilesActions.selectAlbumByTitle(SAME_FOLDER_COPIES_ALBUM);
    expect(summary.artist).toBe(ownedFixture.artist);
    expect(summary.problemReasons).toContain('Duplicate files');
  });
});
