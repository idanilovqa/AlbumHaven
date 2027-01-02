import { expect, test } from '../support/baseFixtures.js';
import {
  WRITE_UNDO_SONGS,
  WRITE_UNDO_YEAR,
  createWriteUndoFixture,
  matchWriteUndoFixture,
  readWriteUndoTitles,
  removeWriteUndoFixture,
} from '../helpers/editsQueueWriteUndoFixture.js';

// Two automatic title changes of real files, through the real UI: Write to files writes both and they stay listed as
// Written; Undo write puts one file's old tag back while the app keeps the new title, Undo takes back the other's file
// and title. The app runs with MusicBrainz file writing on (the case's app environment). Write to files writes the
// whole library's changes: the case runs in a job of its own.
const [HELD, UNDONE] = WRITE_UNDO_SONGS;
let fixture = null;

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

test('FTC-MBID-077 a written change stays in the Edits Queue as Written: Undo write puts the old tag back in the file while the app keeps the new title, and Undo takes both back', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
  appBarActions,
  galleryActions,
  librarySettingsActions,
  managedAppLifecycle,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityEditsQueueActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(420_000);
  await managedAppLifecycle.stop();
  try {
    fixture = await createWriteUndoFixture({ caseFolder: 'edits-queue-undo-write', title: 'Harbor Slate' });
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
  await matchWriteUndoFixture(fixture);
  await chooseDataCorrections({ librarySettingsActions, settingsModalAppBarActions }, 'Write in tags');
  await appBarActions.waitForScanAndCoverRefreshIdle();
  const openQueue = async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.expectLoaded();
  };
  const row = (song) => utilityEditsQueueActions.changeRow('case', fixture.album, song.released);

  await stepLogger.step('Write to files writes both titles, and both rows stay, Written, each with Undo write and Undo', async () => {
    await openQueue();
    for (const song of [HELD, UNDONE]) {
      await utilityEditsQueueActions.expectChangeState('case', fixture.album, song.released, 'Applied');
      await expect(row(song)).toContainText('App: new · File: at the next write');
    }
    const toast = await utilityEditsQueueActions.writeToFilesAndWait();
    expect(toast).not.toMatch(/could not be written/u);
    await expect.poll(() => readWriteUndoTitles(fixture), { timeout: 60_000 }).toEqual([HELD.released, UNDONE.released]);
    for (const song of [HELD, UNDONE]) {
      await utilityEditsQueueActions.expectChangeState('case', fixture.album, song.released, 'Written', { timeout: 60_000 });
      await expect(row(song).getByRole('button')).toHaveText(['Undo write', 'Undo']);
      await expect(row(song)).toContainText('App: new · File: new');
    }
  });

  await stepLogger.step('Undo write puts the old tag back in its file alone, and the row waits for approval', async () => {
    await utilityEditsQueueActions.undoWrittenChange('case', fixture.album, HELD.released, 'Undo write', 'Waiting');
    expect(await readWriteUndoTitles(fixture)).toEqual([HELD.tagged, UNDONE.released]);
    await expect(row(HELD).getByRole('button')).toHaveText(['Approve', 'Undo']);
    await expect(row(HELD)).toContainText('App: new · File: old');
    await utilityEditsQueueActions.expectChangeState('case', fixture.album, UNDONE.released, 'Written');
  });

  await stepLogger.step('Undo takes the other song\'s tag back in its file', async () => {
    await utilityEditsQueueActions.undoWrittenChange('case', fixture.album, UNDONE.released, 'Undo', 'Undone');
    expect(await readWriteUndoTitles(fixture)).toEqual([HELD.tagged, UNDONE.tagged]);
    await expect(row(UNDONE)).toContainText('App: old · File: old');
  });

  await stepLogger.step('Each row reads the same right after a press and after the page is loaded again, the song under the name the app shows', async () => {
    const said = () => Promise.all([HELD, UNDONE].map(async (song) => (await row(song).innerText()).split(/\s+/u).join(' ')));
    const readAgain = async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await openQueue();
    };
    const same = async () => {
      const pressed = await said();
      await readAgain();
      await expect.poll(said, { timeout: 30_000 }).toEqual(pressed);
    };
    const track = (song) => utilityEditsQueueActions.utilityEditsQueueTab.rowTrackCell(row(song));
    await expect(track(HELD)).toContainText(HELD.released);
    await expect(track(UNDONE)).toContainText(UNDONE.tagged);
    await same();
    // Letters alone need no approval: approved, the change is applied again, and the next write takes it.
    await utilityEditsQueueActions.approveChange('case', fixture.album, HELD.released);
    await utilityEditsQueueActions.expectChangeState('case', fixture.album, HELD.released, 'Applied');
    await expect(row(HELD)).toContainText('App: new · File: at the next write');
    await same();
    await utilityEditsQueueActions.redoChange('case', fixture.album, UNDONE.released);
    await expect(track(UNDONE)).toContainText(UNDONE.released);
    await expect(row(UNDONE)).toContainText('App: new · File: at the next write');
    await same();
    await utilityEditsQueueActions.undoChange('case', fixture.album, UNDONE.released);
    await expect(track(UNDONE)).toContainText(UNDONE.tagged);
    await expect(row(UNDONE)).toContainText('App: old · File: old');
    await same();
  });

  await stepLogger.step('The album shows the held title as corrected and the undone one as before', async () => {
    await settingsModalAppBarActions.closeSettings();
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(fixture.artist)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({ artist: fixture.artist, album: fixture.album, year: WRITE_UNDO_YEAR });
    // Each song's play button keeps the file's own tag; its row shows the title.
    await trackModalActions.waitForExactAlbumDetails({ title: `${fixture.artist} • ${fixture.album} • ${WRITE_UNDO_YEAR}`,
      trackTitles: [HELD.tagged, UNDONE.tagged] });
    await expect.poll(() => Promise.all([0, 1].map(async (index) => (await trackModalActions.readTrackCreditAt(index)).title)),
      { timeout: 30_000 }).toEqual([HELD.released, UNDONE.tagged]);
  });
});
