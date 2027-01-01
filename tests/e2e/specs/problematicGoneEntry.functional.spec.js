// FTC-MBID-081: a Loose Tracks entry whose file was deleted while its list was open still opens, through the real UI.
// Its details show the entry's name as plain text, the folder it was in, the problems it was listed for and that
// it no longer exists; no error toast appears and its details are asked for once.
import fs from 'node:fs';

import { expect, test } from '../support/baseFixtures.js';
import { chooseSolidBlack, pictureBothSizes } from '../helpers/runOnlyPictures.js';
import { authenticatedPageGet } from '../helpers/authenticatedPageRequest.js';
import { createWatchedAlbumFixture } from '../helpers/libraryFilesystemWatcherFixture.js';

const TITLE = 'Gone Loose Entry Song';
const LIST_PATH = '/utilities/problematic-files';
const DETAIL_PATH = '/utilities/problematic-files/detail';
const slashPath = (value) => String(value || '').replace(/\\/g, '/').toLocaleLowerCase();

test('FTC-MBID-081 a Loose Tracks entry whose file was deleted opens its details: name, old folder, labels and that it is gone', { tag: '@area:problematic-files' }, async ({
  context,
  galleryActions,
  managedAppLifecycle,
  page,
  settingsModalAppBarActions,
  stepLogger,
  testArtifacts,
  utilityAppearanceActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(300000);
  const tab = utilityProblematicFilesActions.utilityProblematicFilesTab;
  const detail = page.locator('#utility-problematic-detail');
  let fixture;
  let originalFailure;
  try {
    let entry;
    let card;
    await stepLogger.step('A file without artist or album tags is listed as a Loose Tracks entry', async () => {
      fixture = await createWatchedAlbumFixture({
        artist: '', trackArtist: '', albumArtist: '', album: '', albumFolderName: 'Gone Loose Entry', year: '',
        trackTitles: [TITLE], ownedDirectoryName: 'problematic-gone-entry', context, managedAppLifecycle,
      });
      [entry] = await utilityProblematicFilesActions.waitForServerListing(TITLE, (items) => items.length === 1);
      expect(entry.problem_reasons.length, 'the entry is listed for at least one problem').toBeGreaterThan(0);
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await settingsModalAppBarActions.openSettings();
      await chooseSolidBlack({ page, testArtifacts, utilityTabBarActions, utilityAppearanceActions });
      await utilityTabBarActions.openTab('problematic-files');
      await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
      await utilityProblematicFilesActions.search(TITLE);
      await utilityProblematicFilesActions.waitForSearchResults(TITLE);
      [card] = await utilityProblematicFilesActions.readVisibleListItems();
      expect(card.title).toBe('Loose Tracks');
      expect(slashPath(card.meta)).toBe(slashPath(fixture.albumDirectory));
    });

    const detailRequests = [];
    await stepLogger.step('Its file is deleted while the list stays as it was read', async () => {
      // The open list keeps its rows: every later list answer repeats the one read before the file went.
      const listed = new Map();
      await page.route((url) => url.pathname === LIST_PATH, async (route) => {
        const key = new URL(route.request().url()).search;
        if (!listed.has(key)) {
          const response = await route.fetch();
          listed.set(key, { status: response.status(), headers: response.headers(), body: await response.body() });
        }
        await route.fulfill(listed.get(key));
      });
      await utilityProblematicFilesActions.search('');
      await utilityProblematicFilesActions.search(TITLE);
      await utilityProblematicFilesActions.waitForSearchResults(TITLE);
      fs.rmSync(fixture.albumDirectory, { recursive: true });
      await expect.poll(async () => (await authenticatedPageGet(
        page, `${DETAIL_PATH}?album_key=${encodeURIComponent(card.key)}`,
      )).status(), { message: 'the library no longer has the entry', timeout: 120000, intervals: [500, 1000, 2000] }).toBe(404);
      await expect(tab.listItemByKey(card.key), 'the open list still shows the entry').toHaveCount(1);
      page.on('request', (request) => {
        const url = new URL(request.url());
        if (url.pathname === DETAIL_PATH) detailRequests.push(url.searchParams.get('album_key'));
      });
    });

    await stepLogger.step('Clicking it opens its details: name, old folder, labels, and that it no longer exists', async () => {
      await tab.listItemByKey(card.key).click();
      const alert = detail.locator('.on-page-alert');
      await expect(alert).toBeVisible({ timeout: 60000 });
      await expect(alert).toContainText('Entry no longer exists');
      await expect(alert).toContainText('Its files were deleted from disk.');
      await expect(tab.detailTitle).toHaveText('Loose Tracks');
      await expect(detail.locator('.utility-detail-title button'), 'the name opens nothing').toHaveCount(0);
      const folders = detail.locator('[data-problematic-detail-folder]');
      await expect(folders).toHaveCount(1);
      expect(slashPath(await folders.textContent())).toBe(slashPath(fixture.albumDirectory));
      await expect(tab.detailAlbumLabels).toHaveText(entry.problem_reasons);
      await expect(detail.locator('button'), 'nothing to press').toHaveCount(0);
      await expect(detail).not.toContainText('Unable to load');
      // The labels stand above the alert, which keeps clear of them.
      const labels = await detail.locator('.utility-album-problem-labels').boundingBox();
      const box = await alert.boundingBox();
      expect(box.y - (labels.y + labels.height), 'the alert does not touch the labels').toBeGreaterThanOrEqual(8);
      await pictureBothSizes(page, testArtifacts, 'gone-entry');
    });

    await stepLogger.step('No error toast appeared, and selecting it again asks the server nothing more', async () => {
      await expect(page.locator('#toast-layer .toast.is-error')).toHaveCount(0);
      await tab.listItemByKey(card.key).click();
      await expect(detail.locator('.on-page-alert')).toContainText('Entry no longer exists');
      expect(detailRequests).toEqual([card.key]);
      await expect(page.locator('#toast-layer .toast.is-error')).toHaveCount(0);
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    await page.unrouteAll({ behavior: 'ignoreErrors' }).catch(() => {});
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});
