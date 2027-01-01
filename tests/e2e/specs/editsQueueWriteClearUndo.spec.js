import { expect, test } from '../support/baseFixtures.js';
import {
  WRITE_UNDO_SONGS,
  WRITE_UNDO_YEAR,
  createWriteUndoFixture,
  matchWriteUndoFixture,
  readWriteUndoTitles,
  removeWriteUndoFixture,
} from '../helpers/editsQueueWriteUndoFixture.js';

// An automatic title change of a real file, through the real UI: written by Settings → Edits Queue's Write to files,
// taken off the list with Clear applied, then undone from its Log History entry, which puts the old tag back in the
// file. The app runs with MusicBrainz file writing on (the case's app environment). Clear applied takes every applied
// and undone change of the library off the list, not only this album's: the case runs in a job of its own.
const [WRITTEN, KEPT] = WRITE_UNDO_SONGS;
let fixture = null;

// Settings → Library → Library data corrections: "Write in tags" makes automatic changes Write to files' to write.
async function chooseDataCorrections({ librarySettingsActions, settingsModalAppBarActions }, mode) {
  await settingsModalAppBarActions.openSettings();
  await librarySettingsActions.open();
  await librarySettingsActions.chooseDataCorrectionsMode(mode);
  await librarySettingsActions.save();
  await settingsModalAppBarActions.closeSettings();
}

test.afterEach(async ({ appBarActions, galleryActions, librarySettingsActions, managedAppLifecycle, settingsModalAppBarActions }) => {
  if (!fixture) return;
  try {
    // The setting is the whole library's: back to its default.
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await chooseDataCorrections({ librarySettingsActions, settingsModalAppBarActions }, 'Display only');
    await appBarActions.waitForScanAndCoverRefreshIdle();
    await managedAppLifecycle.stop();
    await removeWriteUndoFixture(fixture);
  } finally {
    fixture = null;
    await managedAppLifecycle.restart();
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await appBarActions.triggerFullRescanAndWait();
    await appBarActions.waitForScanAndCoverRefreshIdle();
  }
});

// Album Details names the album as its header does: artist, album and year.
const detailsTitle = (fixture) => `${fixture.artist} • ${fixture.album} • ${WRITE_UNDO_YEAR}`;

test('FTC-MBID-031 a change written by Write to files leaves with Clear applied, and Undo from its Log History entry puts the old tag back in the file', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
  appBarActions,
  galleryActions,
  librarySettingsActions,
  managedAppLifecycle,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityEditsQueueActions,
  utilityLogHistoryActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(420_000);
  await managedAppLifecycle.stop();
  try {
    fixture = await createWriteUndoFixture();
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
  await matchWriteUndoFixture(fixture);
  const tagged = WRITE_UNDO_SONGS.map((song) => song.tagged);
  expect(await readWriteUndoTitles(fixture)).toEqual(tagged);
  const openQueue = async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.expectLoaded();
  };

  await stepLogger.step('With Library data corrections on Write in tags, the automatic changes are there to write', async () => {
    await chooseDataCorrections({ librarySettingsActions, settingsModalAppBarActions }, 'Write in tags');
    await appBarActions.waitForScanAndCoverRefreshIdle();
    expect(await readWriteUndoTitles(fixture), 'the setting alone writes no title').toEqual(tagged);
  });

  await stepLogger.step('Both title changes are listed as Applied; one is undone in the queue and stays listed as Undone', async () => {
    await openQueue();
    const rows = (await utilityEditsQueueActions.readKindRows('case', { timeout: 120000 }))
      .filter((text) => text.includes(fixture.album));
    expect(rows).toHaveLength(2);
    await utilityEditsQueueActions.expectChangeState('case', fixture.album, WRITTEN.released, 'Applied');
    await utilityEditsQueueActions.undoChange('case', fixture.album, KEPT.released);
  });

  await stepLogger.step('Write to files writes the applied title into its file and leaves the undone one alone', async () => {
    const toast = await utilityEditsQueueActions.writeToFilesAndWait();
    expect(toast).not.toMatch(/could not be written/u);
    await expect.poll(() => readWriteUndoTitles(fixture), { timeout: 60_000 }).toEqual([WRITTEN.released, KEPT.tagged]);
  });

  await stepLogger.step('Clear applied takes the album\'s changes off the list, and the album keeps the written title', async () => {
    await utilityEditsQueueActions.clearApplied();
    await utilityEditsQueueActions.expectNoChangesOf(fixture.album);
    await settingsModalAppBarActions.closeSettings();
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(fixture.artist)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({ artist: fixture.artist, album: fixture.album, year: WRITE_UNDO_YEAR });
    await trackModalActions.waitForExactAlbumDetails({ title: detailsTitle(fixture), trackTitles: [WRITTEN.released, KEPT.tagged] });
    await trackModalActions.close();
    expect(await readWriteUndoTitles(fixture), 'clearing writes nothing').toEqual([WRITTEN.released, KEPT.tagged]);
  });

  await stepLogger.step('Log History names the write with its old and new title, and its Undo puts the old tag back in the file', async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('log-history');
    await utilityLogHistoryActions.waitForReady();
    await utilityLogHistoryActions.selectEntryByAction('MusicBrainz tags written', { timeout: 30000 });
    const entry = await utilityLogHistoryActions.readVisibleHistoryText();
    expect(entry).toContain(fixture.album);
    expect(entry).toContain(`${WRITTEN.tagged} → ${WRITTEN.released}`);
    await utilityLogHistoryActions.undoSelectedWrite();
    await expect.poll(() => readWriteUndoTitles(fixture), { timeout: 60_000 }).toEqual(tagged);
  });

  await stepLogger.step('The Edits Queue lists the change taken back as Undone, and the album shows its old title', async () => {
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.expectLoaded();
    await utilityEditsQueueActions.expectChangeState('case', fixture.album, WRITTEN.released, 'Undone', { timeout: 60000 });
    await settingsModalAppBarActions.closeSettings();
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(fixture.artist)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({ artist: fixture.artist, album: fixture.album, year: WRITE_UNDO_YEAR });
    await trackModalActions.waitForExactAlbumDetails({ title: detailsTitle(fixture), trackTitles: tagged });
  });
});
