// FTC-MBID-087: an album kept in two folders shows, on each copy's tab in Album Details, what the album shows for
// the same song: the band a covered song is from, a guest, and a corrected title. Through the real UI, at a PC's
// width and a phone's.
import { randomUUID } from 'node:crypto';
import { expect, test } from '../support/baseFixtures.js';
import { CopyShownSongs } from '../poms/copyShownSongs.js';
import {
  COPY_ALBUM, COPY_FOLDERS, SHOWN_SONGS, createCopyShownSongsFiles, removeCopyShownSongsFiles,
  removeCopyShownSongsRows, seedCopyShownSongsRows,
} from '../helpers/copyShownSongsFixture.js';
import { rescanForNextCase, restartForNextCase } from '../helpers/libraryForNextCase.js';

const tag = { tag: '@area:album-details' };
const PHONE = { width: 390, height: 844 };
const PC = { width: 1440, height: 960 };
// The app stores the corrected title after its start: the album is opened again until it shows.
const SHOWN_WITHIN = { timeout: 180000, intervals: [2000, 5000] };
const EXPECTED = SHOWN_SONGS.map(({ title, cover, guest }) => ({ title, cover, guest }));

let fixture;

// The files are written while the app is stopped and found by the normal full scan; the MusicBrainz rows are seeded
// once the scan has made the album, with the app stopped again so that its start compares the album.
test.use({ viewport: PC });

test.beforeEach(async ({ appBarActions, galleryActions, managedAppLifecycle }) => {
  test.setTimeout(600000);
  await managedAppLifecycle.stop();
  try {
    fixture = await createCopyShownSongsFiles(`E2E Copy Shown Songs ${randomUUID().replaceAll('-', '')}`);
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
  await managedAppLifecycle.stop();
  try {
    await seedCopyShownSongsRows(fixture);
  } finally {
    await managedAppLifecycle.restart();
  }
});

test.afterEach(async ({ appBarActions, galleryActions, managedAppLifecycle }) => {
  await managedAppLifecycle.stop();
  try {
    await removeCopyShownSongsRows();
    if (fixture) await removeCopyShownSongsFiles(fixture);
  } finally {
    fixture = null;
    await restartForNextCase(managedAppLifecycle);
  }
  await rescanForNextCase({ galleryActions, appBarActions });
});

// Pictures are taken in Solid Black, chosen in Settings as a user does (at a PC's width, where Settings opens).
async function chooseSolidBlack({ galleryActions, page, settingsModalAppBarActions, utilityAppearanceActions, utilityTabBarActions }) {
  await page.setViewportSize(PC);
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await settingsModalAppBarActions.openSettings();
  await utilityTabBarActions.openTab('appearance');
  await utilityAppearanceActions.waitForReady();
  await utilityAppearanceActions.openSection('backgrounds');
  await utilityAppearanceActions.choosePalette('black');
  await utilityAppearanceActions.save();
  await settingsModalAppBarActions.closeSettings();
}

async function expectBothCopiesShowTheAlbumsSongs(fixtures, testInfo, { viewport, name }) {
  const { galleryActions, page, stepLogger, trackModalActions } = fixtures;
  const copies = new CopyShownSongs(page);
  const url = `/?surface=albums&artist=${encodeURIComponent(fixture.artist)}${viewport === PHONE ? '&gallery_display=cards' : ''}`;

  await stepLogger.step(`At ${viewport.width} px the album has two copies, and the first shows the cover, the guest and the corrected title`, async () => {
    await page.setViewportSize(viewport);
    await expect(async () => {
      await galleryActions.goto(url);
      await galleryActions.waitForAlbumVisible(COPY_ALBUM, { timeout: 60000 });
      await expect(copies.startUp, 'the loading screen is gone before the album is opened').toBeHidden({ timeout: 60000 });
      await galleryActions.clickAlbumDetailsByAlbumName(COPY_ALBUM);
      await trackModalActions.waitForLoadedSummary();
      await expect(copies.tabs).toHaveCount(COPY_FOLDERS.length);
      expect((await copies.readSongs()).map(({ title }) => title)).toEqual(EXPECTED.map(({ title }) => title));
    }).toPass(SHOWN_WITHIN);
  });

  const folders = [];
  const files = [];
  for (let index = 0; index < COPY_FOLDERS.length; index += 1) {
    await stepLogger.step(`At ${viewport.width} px Copy ${index + 1}'s tab shows each song as the album does`, async () => {
      await copies.tab(index).click();
      await expect(copies.tab(index)).toHaveClass(/\bis-active\b/u);
      await expect(copies.tab(index)).toContainText(`Copy ${index + 1}`);
      await trackModalActions.waitForLoadedSummary();
      await expect(copies.rows).toHaveCount(SHOWN_SONGS.length);
      await expect(copies.coverTexts, 'one covered song').toHaveCount(1);
      await expect(copies.coverTexts).toBeVisible();
      await expect(copies.guestLines, 'one song with a guest').toHaveCount(1);
      await expect(copies.guestLines).toBeVisible();

      const songs = await copies.readSongs();
      expect(songs.map(({ title, cover, guest }) => ({ title, cover, guest })),
        'the cover text, the guest line and the corrected title, each on its own song and on no other').toEqual(EXPECTED);
      // The tab names its copy's folder, one of the two, and lists that copy's own files.
      const folder = await copies.folderOf(index);
      const shownFolders = COPY_FOLDERS.filter((name) => folder.includes(name));
      expect(shownFolders, `the tab names one of the two folders: ${folder}`).toHaveLength(1);
      folders.push(shownFolders[0]);
      expect(songs.every((song) => song.path), 'every listed song names its file').toBe(true);
      files.push(songs.map((song) => song.path));

      await expect(copies.startUp, 'nothing covers the tab').toBeHidden();
      await testInfo.attach(`copy-shown-songs-${name}-copy-${index + 1}.png`, {
        body: await page.screenshot(), contentType: 'image/png',
      });
    });
  }
  expect([...folders].sort(), 'the two tabs list the two folders').toEqual([...COPY_FOLDERS].sort());
  expect(new Set(files.flat()).size, 'each tab lists files of its own, none the other tab lists')
    .toBe(COPY_FOLDERS.length * SHOWN_SONGS.length);
}

test('FTC-MBID-087 each copy\'s tab of an album in two folders shows the covered song\'s band, the guest and the corrected title as the album does, on a PC and at a phone\'s width', tag,
  async ({ galleryActions, page, settingsModalAppBarActions, stepLogger, trackModalActions, utilityAppearanceActions,
    utilityTabBarActions }, testInfo) => {
    test.setTimeout(600000);
    const fixtures = { galleryActions, page, settingsModalAppBarActions, stepLogger, trackModalActions,
      utilityAppearanceActions, utilityTabBarActions };
    await stepLogger.step('Choose Solid Black for the pictures', () => chooseSolidBlack(fixtures));
    await expectBothCopiesShowTheAlbumsSongs(fixtures, testInfo, { viewport: PC, name: 'pc' });
    await expectBothCopiesShowTheAlbumsSongs(fixtures, testInfo, { viewport: PHONE, name: 'phone' });
  });
