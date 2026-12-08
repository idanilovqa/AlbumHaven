import { expect, test } from '../support/baseFixtures.js';
import { readGeneratedMp3TagSnapshots } from '../helpers/physicalTagHelpers.js';
import { withTrackPaths } from '../helpers/trackReferences.js';
import { authenticatedPagePost } from '../helpers/authenticatedPageRequest.js';

// Owner, 2026-12-06 (sandbox1): on the four-track Ремиксы2 a Year save completed, and the next save made seconds
// later (Album Name and Year together) failed as "Save failed: Read-only files", its year journaled as the
// track title and its intent left "prepared". The owner's sequence, three saves in a row on the same files:
// every save completes, each field lands in its own tag, titles never change, the cards follow, and no save
// is left unfinished on the server.
const ARTIST = 'ДДТ';
const SOURCE_ALBUM = 'Ремиксы';
const SPLIT_ALBUM = 'Ремиксы2';
const YEAR = '2000';
const EDITED_YEAR = '2005';
const ARTIST_VIEW_URL = `/?surface=albums&artist=${encodeURIComponent(ARTIST)}`;
const FILENAMES = [
  '01. Фонограммщик.mp3',
  '02. Террорист.mp3',
  '03. Конвейер.mp3',
  '04. Храм.mp3',
  '05. Российское танго.mp3',
  '06. В последнюю осень.mp3',
  '07. Милиционер в рок-клубе.mp3',
  '08. Революция.mp3',
  '09. Мальчик слепой.mp3',
  '10. Это все.mp3',
];
const EDITED_FILENAMES = FILENAMES.slice(2, 6);

test('FTC-TAGS-063 three Edit Tags saves in a row on the same Ремиксы tracks write year to Year, keep every title and leave no save unfinished', { tag: '@area:tag-edit' }, async ({
  galleryActions,
  page,
  stepLogger,
  tagEditorActions,
}) => {
  const original = new Map();
  const saveIds = [];

  // Each save's page-made id, so the server's journal for that save can be read once it completes.
  const save = async () => {
    const requestPromise = page.waitForRequest((request) => (
      request.method() === 'POST' && new URL(request.url()).pathname === '/utilities/edit-tags'
    ));
    const accepted = await tagEditorActions.applyAndReturnAcceptedEdit({ timeout: 90000 });
    const sent = (await requestPromise).postDataJSON();
    await accepted.waitForCompletion({ timeout: 90000 });
    await expect(tagEditorActions.tagEditor.repairAlertMessage).not.toHaveText(/Read-only/u);
    saveIds.push(String(sent.client_request_id || ''));
    return sent;
  };

  const editAlbum = async (album, trackCount, { filenames, albumName, year }) => {
    await galleryActions.openAlbumTagEditorFromContextMenu(album);
    await tagEditorActions.waitForOpen({ expectedTrackCount: trackCount });
    if (filenames) await tagEditorActions.selectTracksByFilenames(filenames);
    else await tagEditorActions.selectAllTracks();
    if (albumName) await tagEditorActions.setAlbumName(albumName);
    if (year) await tagEditorActions.setYear(year);
    const sent = await save();
    // The page sends exactly the changed fields, each under its own name, for each edited track.
    const expectedFields = { ...(albumName ? { album: albumName } : {}), ...(year ? { year } : {}) };
    // The page names each track by its reference; resolve them to the files they stand for.
    const updates = Object.entries(await withTrackPaths(sent.updates));
    expect(updates).toHaveLength(EDITED_FILENAMES.length);
    for (const filename of EDITED_FILENAMES) {
      const [, fields] = updates.find(([path]) => path.replaceAll('\\', '/').endsWith(`/${filename}`)) || [];
      expect(fields, filename).toEqual(expectedFields);
    }
  };

  // Every file of the folder: the edited four hold the expected album and year; every title stays its own.
  const expectFiles = async ({ album, year }) => {
    const snapshots = await readGeneratedMp3TagSnapshots({ artist: ARTIST, album: SOURCE_ALBUM });
    expect(snapshots.map((snapshot) => snapshot.filename)).toEqual(FILENAMES);
    for (const { filename, frames } of snapshots) {
      const edited = EDITED_FILENAMES.includes(filename);
      const before = original.get(filename);
      expect(frames.TIT2, filename).toEqual(before.TIT2);
      expect(frames.TALB, filename).toEqual(edited ? [album] : before.TALB);
      expect(frames.TDRC, filename).toEqual(edited ? [year] : before.TDRC);
    }
  };

  const expectCard = (album, year, trackCount) => galleryActions.waitForPositiveRenderedAlbumCardTrackCounts({
    artist: ARTIST, album, year, trackCount,
  });

  await stepLogger.step('Split tracks 3-6 of Ремиксы into Ремиксы2, as the owner had them', async () => {
    for (const { filename, frames } of await readGeneratedMp3TagSnapshots({ artist: ARTIST, album: SOURCE_ALBUM })) {
      original.set(filename, frames);
      expect(frames.TDRC, filename).toEqual([YEAR]);
    }
    await galleryActions.goto(ARTIST_VIEW_URL);
    await galleryActions.waitForGalleryReady();
    await editAlbum(SOURCE_ALBUM, FILENAMES.length, { filenames: EDITED_FILENAMES, albumName: SPLIT_ALBUM });
    await expectCard(SPLIT_ALBUM, YEAR, EDITED_FILENAMES.length);
    await expectFiles({ album: SPLIT_ALBUM, year: YEAR });
  });

  await stepLogger.step('Save 1: Year 2005 on all four tracks of Ремиксы2', async () => {
    await editAlbum(SPLIT_ALBUM, EDITED_FILENAMES.length, { year: EDITED_YEAR });
    await expectCard(SPLIT_ALBUM, EDITED_YEAR, EDITED_FILENAMES.length);
    await expectFiles({ album: SPLIT_ALBUM, year: EDITED_YEAR });
  });

  await stepLogger.step('Save 2, seconds later: Album Name Ремиксы and Year 2000 together join Ремиксы again', async () => {
    await editAlbum(SPLIT_ALBUM, EDITED_FILENAMES.length, { albumName: SOURCE_ALBUM, year: YEAR });
    await galleryActions.waitForAlbumHidden(SPLIT_ALBUM);
    await expectCard(SOURCE_ALBUM, YEAR, FILENAMES.length);
    await expectFiles({ album: SOURCE_ALBUM, year: YEAR });
  });

  await stepLogger.step('Save 3: the same tracks become Ремиксы2 of 2005 in one save', async () => {
    await editAlbum(SOURCE_ALBUM, FILENAMES.length, {
      filenames: EDITED_FILENAMES, albumName: SPLIT_ALBUM, year: EDITED_YEAR,
    });
    await expectCard(SPLIT_ALBUM, EDITED_YEAR, EDITED_FILENAMES.length);
    await expectCard(SOURCE_ALBUM, YEAR, FILENAMES.length - EDITED_FILENAMES.length);
    await expectFiles({ album: SPLIT_ALBUM, year: EDITED_YEAR });
  });

  await stepLogger.step('Every save is completed in the server journal; none is left prepared', async () => {
    expect(saveIds).toHaveLength(4);
    expect(saveIds.every(Boolean)).toBe(true);
    // A POST like the page's own: the session's CSRF token and Origin, which production requires.
    const response = await authenticatedPagePost(page, '/utilities/edit-tags/requests/status', {
      headers: { Accept: 'application/json' },
      data: { ids: saveIds },
    });
    expect(response.ok()).toBe(true);
    const answer = await response.json();
    expect(answer.ok).toBe(true);
    for (const id of saveIds) expect(answer.requests[id], id).toEqual({ found: true, status: 'completed' });
  });
});
