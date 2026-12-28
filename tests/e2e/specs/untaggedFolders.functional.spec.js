import { expect, test } from '../support/baseFixtures.js';
import {
  OWN,
  PART,
  WHOLE,
  YEAR,
  createUntaggedFoldersFixture,
  fileTitle,
  removeUntaggedFoldersFixture,
} from '../helpers/untaggedFoldersFixture.js';

// Folders of songs without artist and album tags, matched by the app itself from the files' names and lengths, through
// the real UI: a folder that is a release as a whole is its album, one that is a release in part waits for approval as
// loose tracks, and one that is no release stays as it is.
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

test('FTC-MBID-055 a folder of untagged songs that is a whole release becomes its album and Undo takes it apart, one that is a release in part becomes it once approved, and one that is no release stays loose', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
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
  const fileTitles = ({ songs }) => songs.map(([title], place) => fileTitle(place, title));
  const expectAlbum = async ({ artist, album, songs }) => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(artist)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({ artist, album, year: YEAR });
    await trackModalActions.waitForExactAlbumDetails({
      title: `${artist} • ${album} • ${YEAR}`, trackTitles: songs.map(([title]) => title) });
    await trackModalActions.close();
  };
  const openQueue = async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.expectLoaded();
    await utilityEditsQueueActions.waitForUsable('loose_track', { timeout: 120000 });
  };
  const artistRow = ({ artist, songs }) => ['loose_track', fileTitle(0, songs[0][0]), artist];

  await stepLogger.step('The folder that is a whole release is its album, its songs under their own titles', async () => {
    await expectLoose(fileTitles(WHOLE), 0, 'a song of the whole release left Loose Tracks');
    await expectAlbum(WHOLE);
  });

  await stepLogger.step('The folder that is a release in part and the one that is none are still loose tracks', async () => {
    await openLooseTracks();
    for (const title of [...fileTitles(PART), ...fileTitles(OWN)]) await expect(looseRow(title)).toHaveCount(1);
  });

  await stepLogger.step('Approving the artist of one song of the release in part makes its folder the album', async () => {
    await openQueue();
    await utilityEditsQueueActions.approveChange(...artistRow(PART));
    await settingsModalAppBarActions.closeSettings();
    await expectLoose(fileTitles(PART), 0, 'a song of the approved folder left Loose Tracks');
    await expectAlbum(PART);
  });

  await stepLogger.step('Undo of the artist of one song of the whole release makes all its songs loose tracks again', async () => {
    await openQueue();
    await utilityEditsQueueActions.expectChangeState(...artistRow(WHOLE), 'Applied');
    await utilityEditsQueueActions.undoChange(...artistRow(WHOLE));
    await settingsModalAppBarActions.closeSettings();
    await expectLoose(fileTitles(WHOLE), 1, 'every song of the undone folder is a loose track again');
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await galleryActions.expectAlbumAbsentFromSettledGallery({ artist: WHOLE.artist, album: WHOLE.album, year: YEAR });
    await expectAlbum(PART);
  });

  await stepLogger.step('The folder that is no release never became an album', async () => {
    await openLooseTracks();
    for (const title of fileTitles(OWN)) await expect(looseRow(title)).toHaveCount(1);
  });
});
