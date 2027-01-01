import { expect, test } from '../support/baseFixtures.js';
import { CORRECTED_ALBUMS } from '../helpers/correctedAlbumsFixture.js';
import { createTaggedAlbums, readAlbumFileTags, removeTaggedAlbums } from '../helpers/taggedAlbumsFixture.js';

// What certain matches correct on their albums, through the real UI. The app's own matcher finds the three albums with
// the fixture MusicBrainz's answers: the artist by its name, then each release by its songs. The library only shows its
// data corrections, so no file changes. The albums share the one app start and scan.
const { artist, together, remix, rerecorded } = CORRECTED_ALBUMS;
const ALBUMS = [together, remix, rerecorded];
const MATCHED_WITHIN = 180000;
// The album's own changes: kind, tag, release.
const TOGETHER = [
  ['album_title', together.album, together.released],
  ['album_artist_renamed', artist.tagged, artist.released],
  ['original_year', together.year, together.original],
];
const remixYear = `${remix.original} (${remix.year})`;
let fixture = null;

test.afterEach(async ({ appBarActions, galleryActions, managedAppLifecycle }) => {
  if (!fixture) return;
  try {
    await managedAppLifecycle.stop();
    await removeTaggedAlbums(fixture);
  } finally {
    fixture = null;
    await managedAppLifecycle.restart();
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await appBarActions.triggerFullRescanAndWait();
    await appBarActions.waitForScanAndCoverRefreshIdle();
  }
});

test('FTC-MBID-010 a certain match corrects an album\'s title, artist and year together, and Undo takes one of them back alone, for good; search finds an album by its corrected and by its tag title; a remix shows its own year after the original one, and a re-recording its own alone', { tag: '@area:album-details' }, async ({
  appBarActions,
  galleryActions,
  managedAppLifecycle,
  searchToolbarActions,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityEditsQueueActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(480_000);
  await managedAppLifecycle.stop();
  try {
    fixture = await createTaggedAlbums('albums-corrected', ALBUMS);
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();

  // The Edits Queue, searched for the artist: only these albums' changes are listed.
  const openQueue = async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.expectLoaded();
    await utilityEditsQueueActions.search(artist.released);
  };
  // A fresh page, searched for ``query``: one artist is left, headed by the name its album shows, not by its tag.
  const search = async (query, name) => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(query, { submitWithEnter: true });
    await galleryActions.waitForOnlyArtistHeadings([name]);
  };
  // The one card a search for ``query`` finds the album by, and its Album Details.
  const expectShown = async (query, { songs }, { name, title, year }) => {
    await search(query, name);
    await galleryActions.waitForAlbumVisible(title);
    expect(await galleryActions.readAlbumYearByName(title)).toBe(year);
    await galleryActions.clickAlbumDetailsByAlbumName(title);
    await trackModalActions.waitForExactAlbumDetails({ title: `${name} • ${title} • ${year}`, trackTitles: songs.map(([song]) => song) });
    await trackModalActions.close();
  };
  const expectTogether = async (states) => {
    for (const [index, [kind, from, to]] of TOGETHER.entries()) {
      // The album's rows name it as the app shows it: by its corrected title.
      const row = utilityEditsQueueActions.changeRow(kind, together.released, to);
      await expect(row).toContainText(from);
      await utilityEditsQueueActions.expectChangeState(kind, together.released, to, states[index]);
    }
  };

  await stepLogger.step('The Edits Queue lists the title, artist and year of the certain match, each applied without approval', async () => {
    // Opened again until the matcher has found the albums and they were compared.
    await expect(async () => {
      await openQueue();
      for (const [kind, , to] of TOGETHER) {
        await expect(utilityEditsQueueActions.changeRow(kind, together.released, to)).toHaveCount(1, { timeout: 5000 });
      }
      await expect(utilityEditsQueueActions.changeRow('small_edit', remix.album, remix.released)).toHaveCount(1, { timeout: 5000 });
      await expect(utilityEditsQueueActions.changeRow('album_artist_renamed', rerecorded.album, artist.released)).toHaveCount(1, { timeout: 5000 });
    }).toPass({ timeout: MATCHED_WITHIN, intervals: [3000] });
    await expectTogether(['Applied', 'Applied', 'Applied']);
    await utilityEditsQueueActions.expectChangeState('small_edit', remix.album, remix.released, 'Applied');
  });

  await stepLogger.step('Its card and Album Details show all three, and no card keeps the tag\'s title', async () => {
    await expectShown(together.released, together, { name: artist.released, title: together.released, year: together.original });
    expect(await galleryActions.hasVisibleAlbum(together.album)).toBe(false);
  });

  await stepLogger.step('The remix shows the original year, then its own, whether the corrected or the tag\'s spelling is searched', async () => {
    for (const query of [remix.released, remix.album]) {
      await expectShown(query, remix, { name: artist.released, title: remix.released, year: remixYear });
      expect(await galleryActions.hasVisibleAlbum(remix.album), 'no card shows the tag title').toBe(false);
    }
  });

  await stepLogger.step('The re-recording keeps the year it was released itself', async () => {
    await expectShown(rerecorded.album, rerecorded, { name: artist.released, title: rerecorded.released, year: rerecorded.year });
  });

  await stepLogger.step('Undo of the year takes the year back alone: the title and the artist stay applied, and so do other albums\' changes', async () => {
    await openQueue();
    await utilityEditsQueueActions.waitForUsable('original_year');
    await utilityEditsQueueActions.undoChange('original_year', together.released, together.original);
    await expectTogether(['Applied', 'Applied', 'Undone']);
    await utilityEditsQueueActions.expectChangeState('small_edit', remix.album, remix.released, 'Applied');
  });

  await stepLogger.step('The album shows its tag\'s year under its corrected title and artist, also after the page is loaded anew, and its files were never changed', async () => {
    const undone = { name: artist.released, title: together.released, year: together.year };
    await expect(() => expectShown(together.album, together, undone)).toPass({ timeout: 60000, intervals: [2000] });
    await openQueue();
    await utilityEditsQueueActions.waitForUsable('original_year');
    await expectTogether(['Applied', 'Applied', 'Undone']);
    await expectShown(together.album, together, undone);
    await expectShown(remix.released, remix, { name: artist.released, title: remix.released, year: remixYear });
    expect(await readAlbumFileTags(fixture)).toEqual(ALBUMS.flatMap(({ album, songs, year }) => (
      songs.map(([title]) => ({ artist: artist.tagged, albumArtist: artist.tagged, album, title, year })))));
  });
});
