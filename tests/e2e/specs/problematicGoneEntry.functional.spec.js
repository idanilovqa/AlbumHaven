// FTC-MBID-081: a Loose Tracks entry whose file was deleted while its list was open still opens, through the real UI.
// Its details show the entry's name as plain text, the folder it was in, the problems it was listed for and that
// it no longer exists; no error toast appears and its details are asked for once. The same details held still,
// and a second selection asking nothing more, are tests/components/problematicGoneEntry.spec.js's.
import fs from 'node:fs';

import { expect, test } from '../support/baseFixtures.js';
import { authenticatedPageGet } from '../helpers/authenticatedPageRequest.js';
import { createWatchedAlbumFixture } from '../helpers/libraryFilesystemWatcherFixture.js';

const TITLE = 'Gone Loose Entry Song';
const DETAIL_PATH = '/utilities/problematic-files/detail';
const slashPath = (value) => String(value || '').replace(/\\/g, '/').toLocaleLowerCase();

test('FTC-MBID-081 a Loose Tracks entry whose file was deleted opens its details: name, old folder, labels and that it is gone', { tag: '@area:problematic-files' }, async ({
  context,
  galleryActions,
  managedAppLifecycle,
  page,
  settingsModalAppBarActions,
  stepLogger,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(300000);
  const tab = utilityProblematicFilesActions.utilityProblematicFilesTab;
  let fixture;
  let originalFailure;
  try {
    let entry;
    let card;
    await stepLogger.step('A file without artist or album tags is listed as a Loose Tracks entry', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      fixture = await createWatchedAlbumFixture({
        artist: '', trackArtist: '', albumArtist: '', album: '', albumFolderName: 'Gone Loose Entry', year: '',
        trackTitles: [TITLE], ownedDirectoryName: 'problematic-gone-entry', context, managedAppLifecycle,
      });
      [entry] = await utilityProblematicFilesActions.waitForServerListing(TITLE, (items) => items.length === 1);
      expect(entry.problem_reasons.length, 'the entry is listed for at least one problem').toBeGreaterThan(0);
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('problematic-files');
      await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
      await utilityProblematicFilesActions.search(TITLE);
      await utilityProblematicFilesActions.waitForSearchResults(TITLE);
      [card] = await utilityProblematicFilesActions.readVisibleListItems();
      expect(card.title).toBe('Loose Tracks');
      expect(slashPath(card.meta)).toBe(slashPath(fixture.albumDirectory));
    });

    // The page reads its list again on its next status poll after the library drops the entry (every 3 s, every
    // 1 s while a pass runs), and the entry then leaves the list. So the click follows the library's first 404
    // at once, and what the details show is read in one look.
    const detailRequests = [];
    let shown;
    await stepLogger.step('Its file is deleted, and the entry is clicked as soon as the library has dropped it', async () => {
      const row = tab.listItemByKey(card.key);
      page.on('request', (request) => {
        const url = new URL(request.url());
        if (url.pathname === DETAIL_PATH) detailRequests.push(url.searchParams.get('album_key'));
      });
      fs.rmSync(fixture.albumDirectory, { recursive: true });
      await expect.poll(async () => (await authenticatedPageGet(
        page, `${DETAIL_PATH}?album_key=${encodeURIComponent(card.key)}`,
      )).status(), { message: 'the library no longer has the entry', timeout: 120000, intervals: [100] }).toBe(404);
      await row.click({ timeout: 5000 });
      await expect(tab.detailAlert, 'the entry was still listed when it was clicked, and its details say it is gone').toBeVisible({ timeout: 10000 });
      // parity-check: allow-read-only-measurement-evaluate -- read the shown details at one moment, before the list is read again
      shown = await tab.detailScroller.evaluate((node, parts) => {
        const text = (selector) => [...node.querySelectorAll(selector)].map((element) => element.textContent.trim());
        const box = (selector) => node.querySelector(selector)?.getBoundingClientRect();
        const labels = box(parts.labelRow);
        const alertBox = box(parts.alert);
        return {
          alert: text(parts.alert).join(' '), title: text(parts.title), folders: text(parts.folder),
          labels: text(parts.label), buttons: text(parts.button).length,
          words: node.textContent, gap: labels && alertBox ? alertBox.top - labels.bottom : null,
          errorToasts: document.querySelectorAll(parts.errorToast).length,
        };
      }, tab.detailPartSelectors);
    });

    await stepLogger.step('Its details show its name, old folder and labels, that it no longer exists, and no error', async () => {
      expect(shown.alert).toContain('Entry no longer exists');
      expect(shown.alert).toContain('Its files were deleted from disk.');
      expect(shown.title).toEqual(['Loose Tracks']);
      expect(shown.folders.map(slashPath)).toEqual([slashPath(fixture.albumDirectory)]);
      expect(shown.labels).toEqual(entry.problem_reasons);
      expect(shown.buttons, 'nothing to press, and the name opens nothing').toBe(0);
      expect(shown.words).not.toContain('Unable to load');
      expect(shown.gap, 'the alert does not touch the labels').toBeGreaterThanOrEqual(8);
      expect(shown.errorToasts, 'no error toast').toBe(0);
      expect(detailRequests, 'its details were asked for once').toEqual([card.key]);
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});
