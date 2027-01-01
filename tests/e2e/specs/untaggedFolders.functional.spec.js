import { expect, test } from '../support/baseFixtures.js';
import {
  KEPT,
  NAMED,
  OWN,
  PART,
  WHOLE,
  WORKS,
  YEAR,
  createUntaggedFoldersFixture,
  removeUntaggedFoldersFixture,
} from '../helpers/untaggedFoldersFixture.js';

// Folders of songs without artist and album tags, through the real UI. A whole one is the album its folders and files
// name, and a release found for it corrects the name shown. The others are matched from the files' names and lengths: a folder that is a release as a whole is its album, one that is a release in part waits for approval as loose
// tracks, and one that is no release stays as it is.
const MATCHED_WITHIN = 180000;
let fixture = null;

test.afterEach(async ({ appBarActions, galleryActions, managedAppLifecycle }) => {
  if (!fixture) return;
  try {
    await managedAppLifecycle.stop();
    await removeUntaggedFoldersFixture(fixture);
  } finally {
    fixture = null;
    await managedAppLifecycle.restart();
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await appBarActions.triggerFullRescanAndWait();
    await appBarActions.waitForScanAndCoverRefreshIdle();
  }
});

test('FTC-MBID-055 a whole folder of untagged songs is an album by the names of its folders and files, also each work of a cycle, which a release corrects and Undo brings back, a folder in doubt is an album once it is a certain or approved release, and one that is no release stays loose', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
  appBarActions,
  artistPageSettingsActions,
  galleryActions,
  managedAppLifecycle,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityEditsQueueActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(600_000);
  await managedAppLifecycle.stop();
  try {
    fixture = await createUntaggedFoldersFixture();
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();

  const looseRow = (title) => artistPageSettingsActions.artistPageSettings.nonAlbumTrackRowByTitle(title);
  const openLooseTracks = async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
  };
  // The list is opened again until it shows what the matcher has done by then.
  const expectLoose = (titles, count, message) => expect(async () => {
    await openLooseTracks();
    for (const title of titles) await expect(looseRow(title), message).toHaveCount(count, { timeout: 5000 });
  }).toPass({ timeout: MATCHED_WITHIN, intervals: [3000] });
  const titles = ({ songs }) => songs.map(([title]) => title);
  const expectAlbum = async ({ artist, album, songs }) => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(artist)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({ artist, album, year: YEAR });
    await trackModalActions.waitForExactAlbumDetails({
      title: `${artist} • ${album} • ${YEAR}`, trackTitles: songs.map(([title]) => title) });
    await trackModalActions.close();
  };
  const openQueue = async (kind = 'loose_track') => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.expectLoaded();
    await utilityEditsQueueActions.waitForUsable(kind, { timeout: 120000 });
  };
  const artistRow = ({ artist, songs }) => ['loose_track', songs[0][0], artist];

  await stepLogger.step('A folder that names an artist and an album is that album, its songs named by their files', async () => {
    await expectAlbum(KEPT);
    await openLooseTracks();
    // The list is there before a song is said not to be in it.
    for (const title of titles(OWN)) await expect(looseRow(title)).toHaveCount(1);
    for (const folder of [KEPT, NAMED]) {
      for (const [place, title] of titles(folder).entries()) {
        await expect(looseRow(folder.file(title, place))).toHaveCount(0);
        await expect(looseRow(title)).toHaveCount(0);
      }
    }
  });

  await stepLogger.step('Each work of a cycle is an album of its composer, its disc folders its discs', async () => {
    for (const work of WORKS) await expectAlbum(work);
  });

  await stepLogger.step('The release found for such an album corrects its misspelled name, and Undo shows the folder\'s again', async () => {
    await expect(() => expectAlbum(NAMED)).toPass({ timeout: MATCHED_WITHIN, intervals: [3000] });
    await openQueue('placeholder');
    await utilityEditsQueueActions.undoChange('placeholder', 'Album title', NAMED.album);
    await settingsModalAppBarActions.closeSettings();
    await expect(() => expectAlbum({ ...NAMED, album: NAMED.shown })).toPass({ timeout: 60000, intervals: [2000] });
    await expectAlbum(KEPT);
  });

  await stepLogger.step('The folder that is a whole release is its album, its songs under their own titles', async () => {
    await expectLoose(titles(WHOLE), 0, 'a song of the whole release left Loose Tracks');
    await expectAlbum(WHOLE);
  });

  await stepLogger.step('The folder that is a release in part and the one that is none are still loose tracks', async () => {
    await openLooseTracks();
    for (const title of [...titles(PART), ...titles(OWN)]) await expect(looseRow(title)).toHaveCount(1);
  });

  await stepLogger.step('Approving the artist of one song of the release in part makes its folder the album', async () => {
    await openQueue();
    await utilityEditsQueueActions.approveChange(...artistRow(PART));
    await settingsModalAppBarActions.closeSettings();
    await expectLoose(titles(PART), 0, 'a song of the approved folder left Loose Tracks');
    await expectAlbum(PART);
  });

  await stepLogger.step('Undo of the artist of one song of the whole release makes all its songs loose tracks again', async () => {
    await openQueue();
    await utilityEditsQueueActions.expectChangeState(...artistRow(WHOLE), 'Applied');
    await utilityEditsQueueActions.undoChange(...artistRow(WHOLE));
    await settingsModalAppBarActions.closeSettings();
    await expectLoose(titles(WHOLE), 1, 'every song of the undone folder is a loose track again');
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await galleryActions.expectAlbumAbsentFromSettledGallery({ artist: WHOLE.artist, album: WHOLE.album, year: YEAR });
    await expectAlbum(PART);
  });

  await stepLogger.step('The folder that is no release never became an album', async () => {
    await openLooseTracks();
    for (const title of titles(OWN)) await expect(looseRow(title)).toHaveCount(1);
  });
});
