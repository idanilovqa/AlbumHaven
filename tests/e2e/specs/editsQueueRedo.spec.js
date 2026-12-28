import { expect, test } from '../support/baseFixtures.js';
import {
  WRITE_UNDO_SONGS,
  WRITE_UNDO_YEAR,
  createWriteUndoFixture,
  matchWriteUndoFixture,
  readWriteUndoTitles,
  removeWriteUndoFixture,
} from '../helpers/editsQueueWriteUndoFixture.js';

// Redo, through the real UI: a library that only shows its data corrections. An automatic title change is undone and
// redone in the Edits Queue; then both are undone and cleared from it, and redone from Problematic Files. Clear applied
// takes every applied and undone change of the library off the list: the case runs in a job of its own.
const [FIRST, SECOND] = WRITE_UNDO_SONGS;
const NEEDED = 'Data Correction Needed';
let fixture = null;

test.afterEach(async ({ appBarActions, galleryActions, managedAppLifecycle }) => {
  if (!fixture) return;
  try {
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

test('FTC-MBID-051 an undone change is redone from the Edits Queue and, once cleared from there, from Problematic Files: the album shows its corrected titles again, Problematic Files loses the entry, and a rescan keeps them', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
  appBarActions,
  galleryActions,
  managedAppLifecycle,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityEditsQueueActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(420_000);
  await managedAppLifecycle.stop();
  try {
    fixture = await createWriteUndoFixture({ caseFolder: 'edits-queue-redo', title: 'Copper Jetty' });
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
  await matchWriteUndoFixture(fixture);
  const tagged = WRITE_UNDO_SONGS.map((song) => song.tagged);
  const openTab = async (tab) => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab(tab);
  };
  // Album Details shows these titles on screen; each song's play button keeps the file's own tag.
  const expectShown = async (trackTitles) => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(fixture.artist)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({ artist: fixture.artist, album: fixture.album, year: WRITE_UNDO_YEAR });
    await trackModalActions.waitForExactAlbumDetails({ title: `${fixture.artist} • ${fixture.album} • ${WRITE_UNDO_YEAR}`, trackTitles: tagged });
    await expect.poll(() => Promise.all(trackTitles.map(async (_title, index) =>
      (await trackModalActions.readTrackCreditAt(index)).title)), { timeout: 30_000 }).toEqual(trackTitles);
    await trackModalActions.close();
  };

  await stepLogger.step('In the Edits Queue one change is undone, then redone: it reads Applied with its Undo', async () => {
    await openTab('edits-queue');
    await utilityEditsQueueActions.expectLoaded();
    await utilityEditsQueueActions.readKindRows('case', { timeout: 120000 });
    await utilityEditsQueueActions.undoChange('case', fixture.album, FIRST.released);
    await utilityEditsQueueActions.redoChange('case', fixture.album, FIRST.released);
    await settingsModalAppBarActions.closeSettings();
    await expectShown([FIRST.released, SECOND.released]);
  });

  await stepLogger.step('Both changes undone and cleared from the queue: the album shows its own titles', async () => {
    await openTab('edits-queue');
    await utilityEditsQueueActions.expectLoaded();
    await utilityEditsQueueActions.undoChange('case', fixture.album, FIRST.released);
    await utilityEditsQueueActions.undoChange('case', fixture.album, SECOND.released);
    await utilityEditsQueueActions.clearApplied();
    await utilityEditsQueueActions.expectNoChangesOf(fixture.album);
    await settingsModalAppBarActions.closeSettings();
    await expectShown(tagged);
  });

  await stepLogger.step('Problematic Files lists the album for its undone changes; Redo there takes it off the list', async () => {
    await openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady();
    await utilityProblematicFilesActions.applySingleProblemFilter(NEEDED);
    await utilityProblematicFilesActions.selectAlbumByTitle(fixture.album);
    await utilityProblematicFilesActions.redoCorrections(fixture.album);
  });

  await stepLogger.step('The Edits Queue lists both again as Applied, and the album shows its corrected titles', async () => {
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.expectLoaded();
    await utilityEditsQueueActions.expectChangeState('case', fixture.album, FIRST.released, 'Applied');
    await utilityEditsQueueActions.expectChangeState('case', fixture.album, SECOND.released, 'Applied');
    await settingsModalAppBarActions.closeSettings();
    await expectShown([FIRST.released, SECOND.released]);
  });

  await stepLogger.step('A full rescan keeps the redone changes, and the files keep their own tags', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await appBarActions.triggerFullRescanAndWait();
    await appBarActions.waitForScanAndCoverRefreshIdle();
    await expectShown([FIRST.released, SECOND.released]);
    expect(await readWriteUndoTitles(fixture)).toEqual(tagged);
  });
});
