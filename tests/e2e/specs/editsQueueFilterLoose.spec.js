import { expect, test } from '../support/baseFixtures.js';
import { seedMusicBrainzCorrections } from '../helpers/musicbrainzCorrectionsFixture.js';
import {
  LOOSE_SONGS,
  createLooseTrackChangesFixture,
  removeLooseTrackChangesFixture,
  storeLooseTrackChanges,
} from '../helpers/looseTrackChangesFixture.js';

// The Edits Queue's filter on loose tracks and under a search, through the real UI: songs of real files outside any
// album, beside a stored queue of 560 albums. In a queue of that size, albums 436 to 450 each have an
// edition that waits, and those before them one applied by itself (musicbrainzCorrectionsFixture.js: applied_end, held_end).
const ALBUMS = 560;
const LOOSE = { kind: 'loose_track', name: 'Loose Tracks' };
const EDITION = { kind: 'edition_suffix', name: 'Edition or version suffix' };
const WAITING_ALBUMS = Array.from({ length: 15 }, (_, index) => `Correction Fixture Album 00${436 + index}`);
// In the names of albums 400 to 499 and a few more: several hundred changes, of which only those albums' edition waits.
const SEARCH = 'Album 004';
let fixture = null;

test.afterEach(async ({ appBarActions, galleryActions, managedAppLifecycle }) => {
  if (!fixture) return;
  try {
    await managedAppLifecycle.stop();
    await removeLooseTrackChangesFixture(fixture);
  } finally {
    fixture = null;
    await managedAppLifecycle.restart();
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await appBarActions.triggerFullRescanAndWait();
    await appBarActions.waitForScanAndCoverRefreshIdle();
  }
});

test('FTC-MBID-072 the Edits Queue filter lists loose tracks\' changes by their state in Grouped and Flat; To be written lists exactly the approved ones with the number Write to files shows; a search under a filter lists every change that qualifies, without the notice of a partial list', { tag: '@area:tag-edit' }, async ({
  appBarActions,
  galleryActions,
  managedAppLifecycle,
  settingsModalAppBarActions,
  stepLogger,
  utilityEditsQueueActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(420_000);
  await managedAppLifecycle.stop();
  try {
    fixture = await createLooseTrackChangesFixture();
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
  // Stored after the scan and while the app is stopped, so neither a scan nor the matcher works on them meanwhile.
  await managedAppLifecycle.stop();
  try {
    await seedMusicBrainzCorrections({ listedAlbums: 0, syntheticAlbums: ALBUMS });
    await storeLooseTrackChanges(fixture);
  } finally {
    await managedAppLifecycle.restart();
  }

  const tab = utilityEditsQueueActions.utilityEditsQueueTab;
  const [approved, ...waiting] = LOOSE_SONGS;
  const expectSongs = async (songs) => {
    await expect(tab.rows).toHaveCount(songs.length, { timeout: 30000 });
    for (const song of songs) {
      const row = tab.rows.filter({ hasText: song.tagged });
      await expect(row).toHaveCount(1);
      await expect(row).toContainText(song.released);
      await expect(row).toContainText(fixture.artist);
    }
  };
  // The open menu shows its last numbers until they are read again.
  const expectNumber = (name, number, message) => expect
    .poll(() => utilityEditsQueueActions.readFilterNumber(name), { message, timeout: 30000 }).toBe(number);
  const pick = async (...names) => {
    await utilityEditsQueueActions.openFilter();
    for (const name of names) await utilityEditsQueueActions.pickFilter(name);
    await utilityEditsQueueActions.closeFilter();
  };

  await stepLogger.step('Approval needed with Loose Tracks lists the songs, as many as the menu says', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.waitForFirstChanges();
    await utilityEditsQueueActions.openFilter();
    await expectNumber(LOOSE.name, LOOSE_SONGS.length, 'the songs that wait');
    await expectNumber('To be written', 0, 'nothing is approved yet');
    await utilityEditsQueueActions.pickFilter('Approval needed');
    await utilityEditsQueueActions.pickFilter(LOOSE.name);
    await expectNumber('Approval needed', LOOSE_SONGS.length, 'the waiting changes within the section');
    await utilityEditsQueueActions.closeFilter();
    await expectSongs(LOOSE_SONGS);
    await expect(tab.kindRows(LOOSE.kind)).toHaveCount(LOOSE_SONGS.length);
  });

  await stepLogger.step('Flat lists the same songs', async () => {
    await utilityEditsQueueActions.switchView('Flat');
    await expectSongs(LOOSE_SONGS);
    await utilityEditsQueueActions.switchView('Grouped');
    await expect(tab.kindRows(LOOSE.kind)).toHaveCount(LOOSE_SONGS.length, { timeout: 30000 });
  });

  await stepLogger.step('An approved song is found under To be written, alone, with the number of Write to files', async () => {
    await utilityEditsQueueActions.approveChange(LOOSE.kind, fixture.artist, approved.released);
    await expect(tab.writeButton).toHaveText('Write to files (1)', { timeout: 30000 });
    // The filter ends in its menu: its two options, picked again.
    await pick('Approval needed', LOOSE.name);
    await expect(tab.filterButton).toHaveAttribute('data-indicator', 'none');
    await utilityEditsQueueActions.openFilter();
    await expectNumber('To be written', 1, 'the approved song');
    await utilityEditsQueueActions.pickFilter('To be written');
    await utilityEditsQueueActions.closeFilter();
    await expectSongs([approved]);
    await expect(tab.filterButton, 'the dot says a filter is on').toHaveAttribute('data-indicator', 'dot');
    await expect(tab.filteredLine, 'no line over the list repeats the filter').toHaveCount(0);
    await expect(tab.filterClearButton).toHaveCount(0);
    await utilityEditsQueueActions.switchView('Flat');
    await expectSongs([approved]);
    await utilityEditsQueueActions.switchView('Grouped');
  });

  await stepLogger.step('The others still wait: Approval needed lists them without the approved one', async () => {
    await pick('To be written', 'Approval needed', LOOSE.name);
    await expectSongs(waiting);
    await pick('Approval needed', LOOSE.name);
    await expect(tab.filterButton).toHaveAttribute('data-indicator', 'none');
  });

  await stepLogger.step('A search that finds more than it lists says so', async () => {
    await utilityEditsQueueActions.search(SEARCH);
    await expect(tab.searchPartialNotice).toBeVisible({ timeout: 30000 });
  });

  await stepLogger.step('Under a filter the same search lists all fifteen albums that qualify, and says nothing of a part', async () => {
    await pick('Approval needed', EDITION.name);
    await expect(tab.kindRows(EDITION.kind)).toHaveCount(WAITING_ALBUMS.length, { timeout: 30000 });
    await expect(tab.rows).toHaveCount(WAITING_ALBUMS.length);
    const listed = (await utilityEditsQueueActions.readListedRows())
      .map((text) => text.match(/Correction Fixture Album \d{5}/u)?.[0]);
    expect(listed.toSorted()).toEqual(WAITING_ALBUMS);
    await expect(tab.searchPartialNotice).toHaveCount(0);
  });
});
