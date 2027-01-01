import { expect, test } from '../support/baseFixtures.js';
import {
  ONE_FILE_SONGS,
  createOneFileSplitFixture,
  listOneFileSplitFolder,
  matchOneFileSplitFixture,
  readOneFileAudio,
  readOneFileSheet,
  readOneFileSplitSongFiles,
  removeOneFileSplitFixture,
} from '../helpers/oneFileSplitFixture.js';

// An album held as one MP3 of its whole release, split from Settings → Edits Queue through the real UI: approved in
// its Split dialog, written by Write to files (its CUE sheet first, then the cut at that sheet's songs), its songs
// then playing files of their own. The app runs with MusicBrainz file writing on (the case's app environment).
const YEAR = '2011';
let fixture = null;

// Album Details names the album as its header does: artist, album and year.
const detailsTitle = (fixture) => `${fixture.artist} • ${fixture.album} • ${YEAR}`;

const SHEET_WAIT_MS = 150_000;

// The state the product settles in for an album in one file while file writing is on: its CUE sheet written by the
// app itself: by the running app when a pass of its own compares the album, else by the next start, whose catch-up
// writes the sheets missed. Waited for by the sheet's file and its Log History entry, so no case's first look depends
// on when the writer happens to run.
async function waitForAutomaticSheet({ galleryActions, settingsModalAppBarActions, utilityLogHistoryActions, utilityTabBarActions }) {
  const sheet = `${fixture.album}.cue`;
  const started = Date.now();
  let folder = [];
  while (!(folder = await listOneFileSplitFolder(fixture)).includes(sheet)) {
    if (Date.now() - started > SHEET_WAIT_MS) {
      throw new Error(`The app wrote no CUE sheet for the album in ${SHEET_WAIT_MS / 1000} s: "${sheet}" is missing; `
        + `its folder holds ${folder.join(', ')}.`);
    }
    await new Promise((resolve) => { setTimeout(resolve, 1000); });
  }
  console.log(`[one-file-sheet-wait] {"ms": ${Date.now() - started}}`);
  // The entry is stored with the sheet's record, just after the file, and Log History lists what there was when it
  // opened: opened anew until it has the entry.
  try {
    await expect(async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('log-history');
      await utilityLogHistoryActions.waitForReady();
      await utilityLogHistoryActions.selectEntryByAction('MusicBrainz CUE sheet written', { timeout: 5_000 });
    }).toPass({ timeout: 60_000, intervals: [1_000] });
  } catch (error) {
    throw new Error(`The CUE sheet "${sheet}" is in the album's folder, but Log History has no "MusicBrainz CUE `
      + `sheet written" entry for it: ${String(error?.message || error).split('\n')[0]}`);
  }
  await settingsModalAppBarActions.closeSettings();
}

async function setUp({ appBarActions, galleryActions, managedAppLifecycle, ...history }, options) {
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
  await managedAppLifecycle.stop();
  await managedAppLifecycle.restart();
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await waitForAutomaticSheet({ galleryActions, ...history });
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
  playbackEvidence,
  settingsModalAppBarActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
  utilityEditsQueueActions,
  utilityLogHistoryActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(420_000);
  await setUp({ appBarActions, galleryActions, managedAppLifecycle, settingsModalAppBarActions, utilityLogHistoryActions,
    utilityTabBarActions });
  const original = await readOneFileAudio(fixture);
  let rating;

  await stepLogger.step('The album is one file that its sheet plays as its songs, and a listener rates it in Edit Tags', async () => {
    expect(await listOneFileSplitFolder(fixture), 'one file of audio, and the sheet the app wrote for it')
      .toEqual([`${fixture.album}.cue`, `${fixture.album}.mp3`]);
    await openArtist(galleryActions);
    await galleryActions.selectAlbumDetailsByIdentity({ artist: fixture.artist, album: fixture.album, year: YEAR });
    await trackModalActions.waitForExactAlbumDetails({ title: detailsTitle(fixture), trackTitles: ONE_FILE_SONGS });
    await trackModalActions.close();
    const sheet = await readOneFileSheet(fixture);
    const openEditor = () => tagEditorActions.openForAlbum({ artist: fixture.artist, album: fixture.album, year: YEAR,
      expectedTrackCount: ONE_FILE_SONGS.length, galleryActions, trackModalActions });
    const cardShowsTheRating = (when) => expect.poll(
      // The stars an owner can click are a slider named "Album rating": the number stands beside them.
      async () => (rating = await galleryActions.readAlbumRatingSurface(fixture.artist, fixture.album)).text,
      { message: `the card shows the rating ${when}`, timeout: 15000 }).toBe('4/10');
    await openEditor();
    await tagEditorActions.setAlbumRating(4);
    await tagEditorActions.applyCueTagsAndWaitForSave();
    await tagEditorActions.close();
    await cardShowsTheRating('at once');
    expect((await readOneFileAudio(fixture)).equals(original), 'the rating is the listener\'s own, never a file tag').toBe(true);
    expect((await readOneFileSheet(fixture)).equals(sheet), 'nor is it written into the sheet').toBe(true);
    await openArtist(galleryActions);
    await cardShowsTheRating('after a reload');
    await openEditor();
    await expect(tagEditorActions.tagEditor.albumRatingInput, 'Edit Tags reads it back').toHaveValue('4');
    await tagEditorActions.close();
    await trackModalActions.close();
  });

  await stepLogger.step('Approved in its Split dialog, Write to files writes it with no album left unwritten', async () => {
    const toast = await approveAndWrite({ settingsModalAppBarActions, utilityEditsQueueActions, utilityTabBarActions });
    expect(toast).not.toMatch(/could not be written/u);
    // The Recycle Bin is switched off for these cases, so the original stays where it was: no test file reaches a real bin.
    expect(await listOneFileSplitFolder(fixture), 'the new files beside the original; the sheet it had is gone')
      .toEqual([...fixture.parts.map((part) => part.split(/[\\/]/u).at(-1)), `${fixture.album}.mp3`].sort());
    expect((await readOneFileAudio(fixture)).equals(original), 'the original keeps every byte, never deleted').toBe(true);
  });

  await stepLogger.step('Log History shows the CUE sheet written first, then the split', async () => {
    expect(await readHistoryEntry({ utilityLogHistoryActions, utilityTabBarActions }, 'MusicBrainz CUE sheet written'))
      .toContain(`${fixture.album}.mp3 → 3 tracks`);
    const split = await readHistoryEntry({ utilityLogHistoryActions, utilityTabBarActions }, 'MusicBrainz file split');
    expect(split).toContain(`${fixture.album}.mp3 → 3 files`);
    expect(split, 'and says what became of the old file').toContain(`“${fixture.album}.mp3” could not be moved to the `
      + 'Recycle Bin: it is switched off for this drive. The old file stays in its folder.');
    await settingsModalAppBarActions.closeSettings();
  });

  await stepLogger.step('Album details list the songs on their new files, the first plays, and the rating is kept', async () => {
    await openArtist(galleryActions);
    expect((await galleryActions.readAlbumRatingSurface(fixture.artist, fixture.album)).text).toBe(rating.text);
    await galleryActions.selectAlbumDetailsByIdentity({ artist: fixture.artist, album: fixture.album, year: YEAR });
    await trackModalActions.waitForExactAlbumDetails({ title: detailsTitle(fixture), trackTitles: ONE_FILE_SONGS });
    expect(await readOneFileSplitSongFiles(fixture), 'each song is on its own new file').toEqual(
      Object.fromEntries(ONE_FILE_SONGS.map((song, index) => [song, fixture.parts[index]])));
    // The page names each song's file by a mark of its own, never by its path.
    const marks = [];
    for (const song of ONE_FILE_SONGS) marks.push(await trackModalActions.readTrackPathByTitle(song));
    expect(marks.every(Boolean)).toBe(true);
    expect(new Set(marks).size, 'one file per song').toBe(ONE_FILE_SONGS.length);
    const mark = await playbackEvidence.playbackMark();
    await trackModalActions.playTrackByTitle(ONE_FILE_SONGS[0]);
    await globalPlayerActions.waitForCurrentTrack({ path: marks[0], trackTitle: ONE_FILE_SONGS[0] });
    const audio = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: marks[0] });
    expect(audio.nonZeroSamples, 'the new file plays its own sound').toBeGreaterThan(0);
    expect(audio.renderedFrameDelta, 'and the player renders it').toBeGreaterThan(0);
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
  await setUp({ appBarActions, galleryActions, managedAppLifecycle, settingsModalAppBarActions, utilityLogHistoryActions,
    utilityTabBarActions }, { clash: true });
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
    await trackModalActions.waitForExactAlbumDetails({ title: detailsTitle(fixture), trackTitles: ONE_FILE_SONGS });
  });
});
