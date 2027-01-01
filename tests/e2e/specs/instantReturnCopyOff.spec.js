// Instant return switched off by the server (IAR-W28): with ALBUM_HAVEN_APP_COPY=off the next visit
// removes the copy kept on the device and its worker, so offline nothing of the library is shown.
// The case restarts its own app process with the variable, through the real UI and the real server.
import { expect, test } from '../support/baseFixtures.js';
import { GalleryActions } from '../actions/index.js';
import { GalleryPage } from '../poms/index.js';
import { keptPages, primeCopy, registeredWorkers, visibleAlbumNames, LIBRARY_PATH } from '../helpers/instantReturnHelpers.js';
import { restartForNextCase } from '../helpers/libraryForNextCase.js';

test.use({ serviceWorkers: 'allow' });

test('FTC-IAR-W28 with ALBUM_HAVEN_APP_COPY=off the next visit still loads the library, deletes the copy on the device and its worker, and a new tab offline shows the browser\'s connection error, never the library', {
  tag: '@area:gallery-search',
}, async ({ page, context, galleryActions, managedAppLifecycle }, testInfo) => {
  test.setTimeout(5 * 60 * 1000);
  const { galleryPage } = galleryActions;
  await primeCopy(page, galleryActions);
  try {
    await managedAppLifecycle.restart({ appCopy: 'off' });

    // The next visit loads the library from the server as before ...
    await galleryActions.goto(LIBRARY_PATH);
    await galleryActions.waitForGalleryReady();
    await expect(galleryPage.appCopyOfflineNotice).toBeHidden();
    expect((await visibleAlbumNames(galleryPage)).length).toBeGreaterThan(0);
    // ... and the worker it found replaces itself with one that deletes the copy and unregisters.
    await expect.poll(async () => (await registeredWorkers(page)).scripts, { timeout: 30_000 }).toEqual([]);
    await expect.poll(() => keptPages(page)).toEqual([]);

    // A visit after that is the library from the server, with no worker in between.
    await galleryActions.goto(LIBRARY_PATH);
    await galleryActions.waitForGalleryReady();
    expect((await visibleAlbumNames(galleryPage)).length).toBeGreaterThan(0);
    expect(await registeredWorkers(page)).toEqual({ scripts: [], controlled: false });

    // Offline, a new tab has nothing to show: the browser's own error, not the library.
    await context.setOffline(true);
    const tab = await page.context().newPage();
    const library = new GalleryActions(new GalleryPage(tab, testInfo));
    await expect(tab.goto(LIBRARY_PATH)).rejects.toThrow(/ERR_INTERNET_DISCONNECTED|net::/);
    await expect(library.galleryPage.albumCard.visibleTitles).toHaveCount(0);
    await expect(library.galleryPage.appCopyOfflineNotice).toHaveCount(0);
  } finally {
    await context.setOffline(false);
    await restartForNextCase(managedAppLifecycle);
  }
});
