// FTC-MBID-067: albums whose files are all gone from the disk are listed as "Files missing" with two buttons, through the
// real UI. "Keep" takes one off the list, also after a reload, until its files change; "Remove from library" takes the
// other out of the library after a confirmation. Neither happens by itself, and no file is touched.
import fs from 'node:fs';
import path from 'node:path';

import { expect, test } from '../support/baseFixtures.js';
import { createWatchedAlbumFixture } from '../helpers/libraryFilesystemWatcherFixture.js';

const TAG = 'Files missing';
const ARTIST = 'Files Missing Artist';
const KEPT = 'Files Missing Kept Album';
const REMOVED = 'Files Missing Removed Album';

test('FTC-MBID-067 albums whose files are gone are listed as Files missing: Keep takes one off the list until its files change, Remove takes the other out of the library', { tag: '@area:problematic-files' }, async ({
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
    let keptFolder;
    const settle = async () => {
      ({ inventory_mutation_revision: revision } = await libraryFilesystemWatcherActions.waitForRevisionAfter(revision));
    };
    await stepLogger.step('Two albums are in the library, then their folders are gone from the disk', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      ({ inventory_mutation_revision: revision } = await libraryFilesystemWatcherActions.readStatus());
      fixture = await createWatchedAlbumFixture({
        artist: ARTIST, album: KEPT, year: 2012, ownedDirectoryName: 'files-missing', context, managedAppLifecycle,
      });
      await settle();
      const removed = await fixture.createSiblingAlbum({ album: REMOVED, year: 2013, trackTitles: ['Files Missing Song'] });
      await settle();
      keptFolder = fixture.albumDirectory;
      aside = path.join(path.dirname(fixture.mediaRoot), `.files-missing-aside-${process.pid}`);
      fs.renameSync(keptFolder, aside);
      await settle();
      fs.rmSync(removed.albumDirectory, { recursive: true });
      await settle();
    });

    await stepLogger.step('Both are listed as Files missing, with Keep and Remove from library alone', async () => {
      await expectListed([KEPT, REMOVED]);
      for (const album of [REMOVED, KEPT]) {
        await utilityProblematicFilesActions.selectAlbumByTitle(album);
        await expect(tab.detailTitle).toHaveText(album, { timeout: 60000 });
        await expect.poll(() => utilityProblematicFilesActions.readAlbumProblemReasons(), { timeout: 60000 }).toEqual([TAG]);
        await expect.poll(async () => (await utilityProblematicFilesActions.readMissingAlbumActions())
          .map((action) => action.label)).toEqual(['Keep', 'Remove from library']);
      }
    });

    await stepLogger.step('Keep takes the album off the list at once and after a reload; its card stays in the gallery', async () => {
      await tab.missingAlbumAction('Keep').click();
      await expect(tab.listItems.filter({ hasText: KEPT })).toHaveCount(0, { timeout: 60000 });
      await expect(tab.listItems.filter({ hasText: REMOVED })).toHaveCount(1);
      await expectListed([REMOVED]);
      await openArtist();
      await expect(albumCard.artboxByAlbumName(KEPT)).toHaveAttribute('data-album-artbox-state', 'missing', { timeout: 60000 });
    });

    await stepLogger.step('Remove from library asks first, then takes the other album out of the list and the gallery', async () => {
      await expectListed([REMOVED]);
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
      await openArtist();
      await expect(albumCard.cardByAlbumName(KEPT)).toHaveCount(1, { timeout: 60000 });
      await expect(albumCard.cardByAlbumName(REMOVED)).toHaveCount(0);
    });

    await stepLogger.step('The kept album comes back with its files, and is listed again once they are gone again', async () => {
      ({ inventory_mutation_revision: revision } = await libraryFilesystemWatcherActions.readStatus());
      fs.renameSync(aside, keptFolder);
      await settle();
      await openArtist();
      await expect(albumCard.artboxByAlbumName(KEPT)).not.toHaveAttribute('data-album-artbox-state', 'missing', { timeout: 60000 });
      fs.renameSync(keptFolder, aside);
      await settle();
      await expectListed([KEPT]);
      await utilityProblematicFilesActions.selectAlbumByTitle(KEPT);
      await expect.poll(() => utilityProblematicFilesActions.readAlbumProblemReasons(), { timeout: 60000 }).toEqual([TAG]);
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (aside && fs.existsSync(aside)) fs.rmSync(aside, { recursive: true });
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});
