import { expect, test } from '../support/baseFixtures.js';
import {
  WRITE_UNDO_SONGS,
  createWriteUndoFixture,
  matchWriteUndoFixture,
  removeWriteUndoFixture,
} from '../helpers/editsQueueWriteUndoFixture.js';

// The Edits Queue's search box, through the real UI: two albums with automatic title changes, one titled in Cyrillic.
// A part of the Cyrillic title, typed in capitals the title does not have, lists that album's applied changes and
// nothing else; the other album is found by its own title; clearing the box lists the whole queue again. A third album,
// whose release credits its artist otherwise for it and both its songs, has one row for that change: found by the new name, in
// Grouped and in Flat, and undone and redone as one. A fourth album, whose two titles stand on each other's songs, has one
// waiting track order change that names both and is approved as one.
const CASE_FOLDER = 'edits-queue-search';
const CYRILLIC_TITLE = 'Синие фонари и ветер';
// A part of the second word, in the other case.
const CYRILLIC_PART = 'ФОНАР';
const LATIN_TITLE = 'Harbour Lanterns';
const RENAMED_TITLE = 'Copper Bay';
const CROSSED_TITLE = 'Tin Harbour';
const FOUND_ONE_ALBUM = /\b1 album, 2 changes\b/u;
let fixtures = [];

test.afterEach(async ({ appBarActions, galleryActions, managedAppLifecycle }) => {
  if (!fixtures.length) return;
  try {
    await managedAppLifecycle.stop();
    // The albums stand in this case's one folder.
    await removeWriteUndoFixture(fixtures[0]);
  } finally {
    fixtures = [];
    await managedAppLifecycle.restart();
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await appBarActions.triggerFullRescanAndWait();
    await appBarActions.waitForScanAndCoverRefreshIdle();
  }
});

test('FTC-MBID-036 the Edits Queue search finds an applied change by a part of its album\'s Cyrillic title, whatever the case typed, and lists nothing else', { tag: '@area:problematic-files' }, async ({
  appBarActions,
  galleryActions,
  managedAppLifecycle,
  page,
  settingsModalAppBarActions,
  stepLogger,
  utilityEditsQueueActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(420_000);
  await managedAppLifecycle.stop();
  try {
    fixtures.push(await createWriteUndoFixture({ caseFolder: CASE_FOLDER, title: CYRILLIC_TITLE }));
    fixtures.push(await createWriteUndoFixture({ caseFolder: CASE_FOLDER, title: LATIN_TITLE }));
    fixtures.push(await createWriteUndoFixture({ caseFolder: CASE_FOLDER, title: RENAMED_TITLE }));
    fixtures.push(await createWriteUndoFixture({ caseFolder: CASE_FOLDER, title: CROSSED_TITLE }));
  } finally {
    await managedAppLifecycle.restart();
  }
  const [cyrillic, latin, renamed, crossed] = fixtures;
  // The same words in another order: the same artist, so the change applies by itself.
  const releasedArtist = renamed.artist.split(' ').reverse().join(' ');
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
  await matchWriteUndoFixture(cyrillic);
  await matchWriteUndoFixture(latin);
  await matchWriteUndoFixture(renamed, { releasedArtist });
  await matchWriteUndoFixture(crossed, { crossed: true });
  const released = WRITE_UNDO_SONGS.map((song) => song.released);
  const rowsOf = (rows, album) => rows.filter((text) => text.includes(album));

  await settingsModalAppBarActions.openSettings();
  await utilityTabBarActions.openTab('edits-queue');
  await utilityEditsQueueActions.expectLoaded();

  await stepLogger.step('A part of the Cyrillic title in capitals lists that album\'s two applied changes and no other row', async () => {
    await utilityEditsQueueActions.search(CYRILLIC_PART);
    const rows = await utilityEditsQueueActions.readKindRows('case', { timeout: 120000 });
    expect(rowsOf(rows, cyrillic.album), 'the album is named by its whole title').toHaveLength(2);
    for (const title of released) {
      await utilityEditsQueueActions.expectChangeState('case', cyrillic.album, title, 'Applied');
    }
    expect(await utilityEditsQueueActions.readListedRows(), 'nothing else is listed').toHaveLength(2);
    expect(await utilityEditsQueueActions.readKindSummary('case')).toMatch(FOUND_ONE_ALBUM);
  });

  await stepLogger.step('The other album is found by its own title, and the Cyrillic one is no longer listed', async () => {
    await utilityEditsQueueActions.search(latin.album.toLowerCase());
    const rows = await utilityEditsQueueActions.readKindRows('case', { timeout: 120000 });
    expect(rowsOf(rows, latin.album)).toHaveLength(2);
    expect(await utilityEditsQueueActions.readListedRows()).toHaveLength(2);
    expect(rowsOf(await utilityEditsQueueActions.readListedRows(), cyrillic.album)).toHaveLength(0);
  });

  await stepLogger.step('Clearing the box lists the whole queue again', async () => {
    await utilityEditsQueueActions.clearSearch();
    // Both albums' changes are in the kind again: its heading no longer counts one found album.
    await expect.poll(() => utilityEditsQueueActions.readKindSummary('case'), { timeout: 30000 }).not.toMatch(FOUND_ONE_ALBUM);
    await utilityEditsQueueActions.search(cyrillic.token);
    expect(rowsOf(await utilityEditsQueueActions.readKindRows('case', { timeout: 120000 }), cyrillic.album)).toHaveLength(2);
  });

  await stepLogger.step('An artist and album artist changing alike are one row, found by the new name, in Grouped and Flat; Undo and Redo act on it as one', async () => {
    const kind = 'album_artist_renamed';
    await utilityEditsQueueActions.search(releasedArtist);
    await utilityEditsQueueActions.expectOneArtistRow(renamed.album, { from: renamed.artist, to: releasedArtist });
    await utilityEditsQueueActions.expectChangeState(kind, renamed.album, releasedArtist, 'Applied');
    await utilityEditsQueueActions.undoChange(kind, renamed.album, releasedArtist);
    await utilityEditsQueueActions.expectOneArtistRow(renamed.album, { from: renamed.artist, to: releasedArtist });
    await utilityEditsQueueActions.redoChange(kind, renamed.album, releasedArtist);
    await utilityEditsQueueActions.switchView('Flat');
    await utilityEditsQueueActions.expectOneArtistRow(renamed.album, { from: renamed.artist, to: releasedArtist });
    await utilityEditsQueueActions.switchView('Grouped');
  });

  await stepLogger.step('Titles on each other\'s songs are one waiting track order change, with no rename of their own, approved as one', async () => {
    await utilityEditsQueueActions.search(crossed.token);
    await utilityEditsQueueActions.waitForUsable('track_order', { timeout: 120000 });
    expect(await utilityEditsQueueActions.readListedRows(), 'one row for both titles').toHaveLength(1);
    await utilityEditsQueueActions.openTrackOrder(crossed.album, [['amber field', 'Quiet Water'], ['quiet water', 'Amber Field']]);
    // Pictures of the row, this branch only.
    const size = page.viewportSize();
    for (const [width, height] of [[1440, 900], [390, 844]]) {
      await page.setViewportSize({ width, height });
      await page.waitForTimeout(1500);
      await page.screenshot({ path: test.info().outputPath(`crossed-titles-${width}.png`) });
    }
    await page.setViewportSize(size);
    await page.waitForTimeout(1500);
    await utilityEditsQueueActions.expectApprovalOffered('track_order', crossed.album);
    await utilityEditsQueueActions.approveChange('track_order', crossed.album, '');
    await utilityEditsQueueActions.expectApproved('track_order', crossed.album);
  });
});
