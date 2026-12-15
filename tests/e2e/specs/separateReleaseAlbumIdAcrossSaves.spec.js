import { expect, test } from '../support/baseFixtures.js';
import {
  queryPersistedAlbumIdentity,
  seedSeparateReleaseWithEmptyBareKeyRow,
} from '../helpers/postgresAlbumIdentityHelpers.js';

// Owner, 2026-12-09 (sandbox1, ДДТ "Ремиксы"): the album id changed on every tag save. The release is kept
// separate, so its album lives under "<release>::year::<year>" while an older, empty row keeps the bare
// release key. Moving two tracks out (Album and Year) and back merged the album into that empty row.
// Through both saves the album keeps its id, its one card, all its tracks and a working Cover Look Up.
const ARTIST = 'ДДТ';
const ALBUM = 'Ремиксы';
const SPLIT_ALBUM = 'Ремиксы2';
const YEAR = '2000';
const SPLIT_YEAR = '2005';
const ARTIST_VIEW_URL = `/?surface=albums&artist=${encodeURIComponent(ARTIST)}`;
const TRACK_COUNT = 10;
const MOVED_FILENAMES = ['09. Мальчик слепой.mp3', '10. Это все.mp3'];

let seededAlbumIds = [];

test.beforeEach(async ({ managedAppLifecycle }) => {
  // A year save marks the release separate; the next publication moves the album to its year key and
  // leaves the old bare-key row empty, held only by the release's key, as on sandbox1.
  await managedAppLifecycle.stop();
  try {
    seededAlbumIds = await seedSeparateReleaseWithEmptyBareKeyRow({ artist: ARTIST, album: ALBUM });
  } finally {
    await managedAppLifecycle.restart();
  }
});

test('FTC-TAGS-064 a separate release keeps its album id, one card, every track and Cover Look Up when two tracks move out by Album and Year and back', { tag: '@area:tag-edit' }, async ({
  coverLookupActions,
  galleryActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  let albumId = 0;

  const save = async (album, trackCount, { filenames, albumName, year }) => {
    await galleryActions.openAlbumTagEditorFromContextMenu(album);
    await tagEditorActions.waitForOpen({ expectedTrackCount: trackCount });
    if (filenames) await tagEditorActions.selectTracksByFilenames(filenames);
    else await tagEditorActions.selectAllTracks();
    await tagEditorActions.setAlbumName(albumName);
    await tagEditorActions.setYear(year);
    const accepted = await tagEditorActions.applyAndReturnAcceptedEdit({ timeout: 90000 });
    await accepted.waitForCompletion({ timeout: 90000 });
  };

  // One card for the album; its Album Details name the same album id and list every track; Cover Look Up
  // opens on it without "This album changed".
  const expectAlbum = async (trackCount) => {
    await galleryActions.waitForPositiveRenderedAlbumCardTrackCounts({
      artist: ARTIST, album: ALBUM, year: YEAR, trackCount,
    });
    await expect(galleryActions.galleryPage.albumCard.cardsByArtistAndAlbum(ARTIST, ALBUM)).toHaveCount(1);
    const opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload({
      artist: ARTIST, album: ALBUM, year: YEAR,
    });
    const openedId = Number(opened.album.album_id);
    expect(openedId).toBeGreaterThan(0);
    if (!albumId) albumId = openedId;
    expect(openedId).toBe(albumId);
    expect(await trackModalActions.readTrackTitles()).toHaveLength(trackCount);
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    await expect(trackModalActions.trackModal.changedAlbumNotice).toHaveCount(0);
    await coverLookupActions.closeModal();
    await trackModalActions.close();
    await expect(trackModalActions.trackModal.changedAlbumNotice).toHaveCount(0);
  };

  await stepLogger.step('The year album holds every track; the older bare-key row is empty', async () => {
    const persisted = await queryPersistedAlbumIdentity({ artist: ARTIST, album: ALBUM, year: YEAR });
    expect(persisted.album_ids).toEqual(seededAlbumIds);
    expect(persisted.album_keys).toEqual(['ддт::ремиксы', `ддт::ремиксы::year::${YEAR}`]);
    expect(persisted.track_counts).toEqual([0, TRACK_COUNT]);
    await galleryActions.goto(ARTIST_VIEW_URL);
    await galleryActions.waitForGalleryReady();
    await expectAlbum(TRACK_COUNT);
    expect(albumId).toBe(seededAlbumIds[1]);
  });

  await stepLogger.step('Save 1: tracks 09 and 10 become Ремиксы2 of 2005', async () => {
    await save(ALBUM, TRACK_COUNT, { filenames: MOVED_FILENAMES, albumName: SPLIT_ALBUM, year: SPLIT_YEAR });
    await galleryActions.waitForPositiveRenderedAlbumCardTrackCounts({
      artist: ARTIST, album: SPLIT_ALBUM, year: SPLIT_YEAR, trackCount: MOVED_FILENAMES.length,
    });
    await expectAlbum(TRACK_COUNT - MOVED_FILENAMES.length);
  });

  await stepLogger.step('Save 2: the same tracks return to Ремиксы of 2000', async () => {
    await save(SPLIT_ALBUM, MOVED_FILENAMES.length, { albumName: ALBUM, year: YEAR });
    await galleryActions.waitForAlbumHidden(SPLIT_ALBUM);
    await expectAlbum(TRACK_COUNT);
  });
});
