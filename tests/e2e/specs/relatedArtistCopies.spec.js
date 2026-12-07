import { randomUUID } from 'node:crypto';
import fs from 'node:fs/promises';
import { expect, test } from '../support/baseFixtures.js';
import {
  BAND_ALBUM, SOLO_ALBUM, createRelatedArtistCopyFixture, removeRelatedArtistCopyFixture,
} from '../helpers/relatedArtistCopyFixture.js';

// Owner, 2026-12-07: one release copied under a band and under a related artist (a member's solo name, linked
// to the band in the Artist Family the scan derives) is one album copied twice, and "Delete this copy" removes
// the band's copy although its album artist differs from the surviving copy's.
const ALBUM_TRACK_ARTIST_REASON = 'Album artist does not match track artist';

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
});

test.afterEach(async ({ managedAppLifecycle, galleryActions, appBarActions }) => {
  await managedAppLifecycle.stop();
  try {
    if (ownedFixture) await removeRelatedArtistCopyFixture(ownedFixture);
  } finally {
    ownedFixture = null;
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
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
    const copies = page.locator('.duplicate-copy-review__copy');
    await expect(copies).toHaveCount(2);
    // The band copy's folder is named as its album (capital С); the solo copy's is not.
    const bandCopy = copies.filter({ hasText: new RegExp(BAND_ALBUM, 'u') });
    await expect(bandCopy).toHaveCount(1);
    await bandCopy.locator('[data-delete-duplicate-copy]').click();
    const dialog = page.getByRole('dialog', { name: 'Delete duplicate copy?' });
    await expect(dialog).toBeVisible();
    await dialog.getByRole('button', { name: 'Delete copy' }).click();
    await expect(page.locator('#toast-layer .toast').filter({ hasText: 'Duplicate copy deleted.' })).toBeVisible({ timeout: 60000 });
    await expect(page.locator('#toast-layer .toast.is-error')).toHaveCount(0);
    await expect.poll(() => fs.access(ownedFixture.band_folder).then(() => true, () => false)).toBe(false);
    await expect(fs.access(ownedFixture.solo_folder)).resolves.toBeUndefined();
  });

  await stepLogger.step('The surviving solo album loses the Duplicate files marker', async () => {
    await page.keyboard.press('Escape');
    await openArtist(ownedFixture.solo);
    await expect(albumCard.cardByAlbumName(SOLO_ALBUM).first()).toBeVisible();
    await expect(albumCard.duplicateMarkerByAlbumName(SOLO_ALBUM)).toHaveCount(0);
  });
});
