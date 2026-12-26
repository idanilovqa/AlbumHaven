import { expect, test } from '../support/baseFixtures.js';
import {
  ONE_FILE_SONGS,
  createOneFileSplitFixture,
  listOneFileSplitFolder,
  matchOneFileSplitFixture,
  readOneFileAudio,
  readTrashedOneFileOriginal,
  removeOneFileSplitFixture,
} from '../helpers/oneFileSplitFixture.js';

// An album held as one MP3 of its whole release, split from Settings → Edits Queue through the real UI: approved in
// its Split dialog, written by Write to files (its CUE sheet first, then the cut at that sheet's songs), its songs
// then playing files of their own. The app runs with MusicBrainz file writing on (the case's app environment).
const YEAR = '2011';
let fixture = null;

async function setUp({ appBarActions, galleryActions, managedAppLifecycle }, options) {
  await managedAppLifecycle.stop();
  try {
    fixture = await createOneFileSplitFixture(options);
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
  fixture.albumKey = await matchOneFileSplitFixture(fixture);
}

test.afterEach(async ({ appBarActions, galleryActions, managedAppLifecycle }) => {
  if (!fixture) return;
  try {
    await managedAppLifecycle.stop();
    await removeOneFileSplitFixture(fixture);
  } finally {
    fixture = null;
    await managedAppLifecycle.restart();
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await appBarActions.triggerFullRescanAndWait();
    await appBarActions.waitForScanAndCoverRefreshIdle();
  }
});

async function openArtist(galleryActions) {
  await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(fixture.artist)}`);
  await galleryActions.waitForGalleryReady();
}

async function approveAndWrite({ settingsModalAppBarActions, utilityEditsQueueActions, utilityTabBarActions }) {
  await settingsModalAppBarActions.openSettings();
  await utilityTabBarActions.openTab('edits-queue');
  await utilityEditsQueueActions.expectLoaded();
  const files = await utilityEditsQueueActions.approveSplit(fixture.album);
  expect(files, 'the dialog lists each new file by its song').toEqual(
    ONE_FILE_SONGS.map((song, index) => `0${index + 1} - ${song}.mp3`));
  return utilityEditsQueueActions.writeToFilesAndWait();
}

async function readHistoryEntry({ utilityLogHistoryActions, utilityTabBarActions }, action) {
  await utilityTabBarActions.openTab('log-history');
  await utilityLogHistoryActions.waitForReady();
  await utilityLogHistoryActions.selectEntryByAction(action, { timeout: 30000 });
  return utilityLogHistoryActions.readVisibleHistoryText();
}

test('FTC-MB-SPLIT-001 an album in one file approved in its Split dialog is split by Write to files, and its songs play their new files with the album\'s rating kept', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
  appBarActions,
  galleryActions,
  globalPlayerActions,
  managedAppLifecycle,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityEditsQueueActions,
  utilityLogHistoryActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(420_000);
  await setUp({ appBarActions, galleryActions, managedAppLifecycle });
  const original = await readOneFileAudio(fixture);
  let rating;

  await stepLogger.step('The album is one file, and a listener rates it on its card', async () => {
    await openArtist(galleryActions);
    await galleryActions.selectAlbumDetailsByIdentity({ artist: fixture.artist, album: fixture.album, year: YEAR });
    await trackModalActions.waitForExactAlbumDetails({ title: fixture.album, trackTitles: [fixture.album] });
    await trackModalActions.close();
    rating = await galleryActions.rateAlbumOnCard(fixture.artist, fixture.album, 4);
  });

  await stepLogger.step('Approved in its Split dialog, Write to files writes it with no album left unwritten', async () => {
    const toast = await approveAndWrite({ settingsModalAppBarActions, utilityEditsQueueActions, utilityTabBarActions });
    expect(toast).not.toMatch(/could not be written/u);
    expect(await listOneFileSplitFolder(fixture), 'the new files alone: the original and the sheet it had are gone')
      .toEqual(fixture.parts.map((part) => part.split(/[\\/]/u).at(-1)).sort());
    const kept = await readTrashedOneFileOriginal(fixture);
    expect(kept?.equals(original), 'the original is kept whole in the library\'s trash folder, never deleted').toBe(true);
  });

  await stepLogger.step('Log History shows the CUE sheet written first, then the split', async () => {
    expect(await readHistoryEntry({ utilityLogHistoryActions, utilityTabBarActions }, 'MusicBrainz CUE sheet written'))
      .toContain(`${fixture.album}.mp3 → 3 tracks`);
    expect(await readHistoryEntry({ utilityLogHistoryActions, utilityTabBarActions }, 'MusicBrainz file split'))
      .toContain(`${fixture.album}.mp3 → 3 files`);
    await settingsModalAppBarActions.closeSettings();
  });

  await stepLogger.step('Album details list the songs on their new files, the first plays, and the rating is kept', async () => {
    await openArtist(galleryActions);
    expect((await galleryActions.readAlbumRatingSurface(fixture.artist, fixture.album)).text).toBe(rating.text);
    await galleryActions.selectAlbumDetailsByIdentity({ artist: fixture.artist, album: fixture.album, year: YEAR });
    await trackModalActions.waitForExactAlbumDetails({ title: fixture.album, trackTitles: ONE_FILE_SONGS });
    for (const [index, song] of ONE_FILE_SONGS.entries()) {
      expect(await trackModalActions.readTrackPathByTitle(song)).toBe(fixture.parts[index]);
    }
    await trackModalActions.playTrackByTitle(ONE_FILE_SONGS[0]);
    await globalPlayerActions.waitForCurrentTrack({ path: fixture.parts[0], trackTitle: ONE_FILE_SONGS[0] });
    await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 0.5 });
  });
});

test('FTC-MB-SPLIT-002 a split Write to files cannot make says why in Log History and leaves the original file untouched', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
  appBarActions,
  galleryActions,
  managedAppLifecycle,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityEditsQueueActions,
  utilityLogHistoryActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(420_000);
  await setUp({ appBarActions, galleryActions, managedAppLifecycle }, { clash: true });
  const original = await readOneFileAudio(fixture);
  const clash = `01 - ${ONE_FILE_SONGS[0]}.mp3`;

  await stepLogger.step('Approved in its Split dialog, Write to files says the album could not be written', async () => {
    const toast = await approveAndWrite({ settingsModalAppBarActions, utilityEditsQueueActions, utilityTabBarActions });
    expect(toast).toMatch(/1 album could not be written/u);
  });

  await stepLogger.step('Log History says why, naming the file in the way', async () => {
    expect(await readHistoryEntry({ utilityLogHistoryActions, utilityTabBarActions }, 'MusicBrainz write failed'))
      .toContain(`${clash} already exists, so ${fixture.album}.mp3 was not split.`);
    await settingsModalAppBarActions.closeSettings();
  });

  await stepLogger.step('The original is untouched and no new file was made; its sheet plays it as the songs', async () => {
    expect((await readOneFileAudio(fixture)).equals(original), 'the original keeps every byte').toBe(true);
    expect(await listOneFileSplitFolder(fixture)).toEqual([clash, `${fixture.album}.cue`, `${fixture.album}.mp3`].sort());
    await openArtist(galleryActions);
    await galleryActions.selectAlbumDetailsByIdentity({ artist: fixture.artist, album: fixture.album, year: YEAR });
    await trackModalActions.waitForExactAlbumDetails({ title: fixture.album, trackTitles: ONE_FILE_SONGS });
  });
});
