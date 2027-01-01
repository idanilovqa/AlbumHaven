// FTC-MBID-067: albums whose files are all gone from the disk are listed as "Files missing" with one button, through
// the real UI. "Remove from library" takes one out of the library after a confirmation; the other stays listed, also
// after a reload, until that is done. Album Details offers the same, with Re-scan beside it. No file is touched.
import fs from 'node:fs';
import path from 'node:path';

import { expect, test } from '../support/baseFixtures.js';
import { createWatchedAlbumFixture } from '../helpers/libraryFilesystemWatcherFixture.js';

const TAG = 'Files missing';
const ARTIST = 'Files Missing Artist';
const LISTED = 'Files Missing Listed Album';
const REMOVED = 'Files Missing Removed Album';

test('FTC-MBID-067 albums whose files are gone are listed as Files missing with Remove from library alone: one is removed after a confirmation, the other stays listed', { tag: '@area:problematic-files' }, async ({
  context,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  page,
  searchToolbarActions,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(300000);
  const tab = utilityProblematicFilesActions.utilityProblematicFilesTab;
  const { albumCard } = galleryActions.galleryPage;
  // A fresh page each time, so what is listed is the server's answer and not the page's memory.
  const listed = async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady();
    await utilityProblematicFilesActions.search(ARTIST);
    await utilityProblematicFilesActions.waitForServerQueryAnswered();
    return (await utilityProblematicFilesActions.readVisibleListItems()).map((item) => item.title).sort();
  };
  const expectListed = (titles) => expect(async () => {
    expect(await listed()).toEqual([...titles].sort());
  }).toPass({ timeout: 120000 });
  const openArtist = async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(ARTIST, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(ARTIST);
  };

  let fixture;
  let aside;
  let originalFailure;
  try {
    let revision;
    const settle = async () => {
      ({ inventory_mutation_revision: revision } = await libraryFilesystemWatcherActions.waitForRevisionAfter(revision));
    };
    await stepLogger.step('Two albums are in the library, then their folders are gone from the disk', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      ({ inventory_mutation_revision: revision } = await libraryFilesystemWatcherActions.readStatus());
      fixture = await createWatchedAlbumFixture({
        artist: ARTIST, album: LISTED, year: 2012, ownedDirectoryName: 'files-missing', context, managedAppLifecycle,
      });
      await settle();
      const removed = await fixture.createSiblingAlbum({ album: REMOVED, year: 2013, trackTitles: ['Files Missing Song'] });
      await settle();
      aside = path.join(path.dirname(fixture.mediaRoot), `.files-missing-aside-${process.pid}`);
      fs.renameSync(fixture.albumDirectory, aside);
      await settle();
      fs.rmSync(removed.albumDirectory, { recursive: true });
      await settle();
    });

    await stepLogger.step('Both are listed as Files missing, with Remove from library alone under the label box', async () => {
      await expectListed([LISTED, REMOVED]);
      for (const album of [REMOVED, LISTED]) {
        await utilityProblematicFilesActions.selectAlbumByTitle(album);
        await expect(tab.detailTitle).toHaveText(album, { timeout: 60000 });
        await expect(tab.detailAlbumLabels).toHaveText([TAG], { timeout: 60000 });
        await expect.poll(async () => (await utilityProblematicFilesActions.readMissingAlbumActions())
          .map((action) => action.label)).toEqual(['Remove from library']);
        // The alert keeps clear of the box that holds the label.
        const box = await page.locator('#utility-problematic-detail .utility-album-problem-list').boundingBox();
        const alert = await page.locator('#utility-problematic-detail .on-page-alert').boundingBox();
        expect(alert.y - (box.y + box.height), 'the box and the alert do not touch').toBeGreaterThanOrEqual(8);
      }
    });

    await stepLogger.step('Remove from library asks first, then takes that album out of the list and the gallery', async () => {
      await utilityProblematicFilesActions.selectAlbumByTitle(REMOVED);
      await tab.missingAlbumAction('Remove from library').click();
      const { appConfirmDialog } = trackModalActions.trackModal;
      await expect(appConfirmDialog.overlay).toBeVisible();
      await expect(tab.listItems.filter({ hasText: REMOVED })).toHaveCount(1);
      const removal = page.waitForResponse((response) => response.request().method() === 'POST'
        && new URL(response.url()).pathname.endsWith('/confirm-removal'));
      await appConfirmDialog.acceptButton.click();
      expect((await removal).status()).toBe(200);
      await expect(tab.listItems.filter({ hasText: REMOVED })).toHaveCount(0, { timeout: 60000 });
      await expect(tab.listItems.filter({ hasText: LISTED })).toHaveCount(1);
    });

    await stepLogger.step('The other album stays listed after a reload, and its card stays in the gallery', async () => {
      await expectListed([LISTED]);
      await utilityProblematicFilesActions.selectAlbumByTitle(LISTED);
      await expect(tab.detailAlbumLabels).toHaveText([TAG], { timeout: 60000 });
      await openArtist();
      await expect(albumCard.artboxByAlbumName(LISTED)).toHaveAttribute('data-album-artbox-state', 'missing', { timeout: 60000 });
      await expect(albumCard.cardByAlbumName(REMOVED)).toHaveCount(0);
    });

    await stepLogger.step('Album Details of the missing album offers Re-scan and Remove from library, and no Keep', async () => {
      await galleryActions.clickAlbumDetailsByAlbumName(LISTED);
      const { missingAlert } = trackModalActions.trackModal;
      await expect(missingAlert).toContainText('Album details unavailable', { timeout: 60000 });
      await expect(missingAlert.locator('.on-page-alert__actions button')).toHaveText(['Re-scan', 'Remove from library']);
    });

    await stepLogger.step('With its files back the album is no longer missing, and it is listed again once they are gone again', async () => {
      ({ inventory_mutation_revision: revision } = await libraryFilesystemWatcherActions.readStatus());
      fs.renameSync(aside, fixture.albumDirectory);
      await settle();
      await openArtist();
      await expect(albumCard.artboxByAlbumName(LISTED)).not.toHaveAttribute('data-album-artbox-state', 'missing', { timeout: 60000 });
      fs.renameSync(fixture.albumDirectory, aside);
      await settle();
      await expectListed([LISTED]);
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (aside && fs.existsSync(aside)) fs.rmSync(aside, { recursive: true });
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});
