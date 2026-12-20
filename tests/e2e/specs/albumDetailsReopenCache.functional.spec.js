import { expect, test } from '../support/baseFixtures.js';
import { observeAlbumDetailsRequests } from '../helpers/albumDetailsRequestTrace.js';

// Owner 2026-12-11: "When I open the same album's album details in a row ... album details should not be loaded
// every time ... they can update info in the background, after cached page opened immediately."
const ARTIST = 'E2E Rarity Artist';
const ALBUM = { artist: ARTIST, album: 'Sparse Title Edit Fixture', year: '2002' };
const OTHER_ALBUM = { artist: ARTIST, album: 'Sparse Genre Edit Fixture', year: '2003' };
const TITLE = `${ARTIST} • ${ALBUM.album} • ${ALBUM.year}`;
const TRACK_COUNT = 18;
const ORIGINAL_TITLES = Array.from({ length: TRACK_COUNT }, (_, index) => `Sparse Title Track ${index + 1}`);
const EDITED_TITLE = 'Sparse Title Reopened';

test('FTC-ALBUM-DETAILS-045 an album opened again shows at once from memory, asks only whether it changed, and shows a saved edit', { tag: ['@area:album-details', '@area:tag-edit'] }, async ({
  galleryActions,
  page,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  const network = await observeAlbumDetailsRequests(page, { keepBrowserCache: true });
  const evidence = { fixture: 'functional-core', opens: [] };
  let albumKey = '';
  const albumRequests = () => network.records.filter(record => record.kind === 'details' && record.albumKey === albumKey);

  // Opens the album from its card and returns every frame Album Details showed until it was complete.
  const open = async (kind, expectedTitles) => {
    const observation = await trackModalActions.trackModal.startVisibleContentObservation();
    const issuedAt = Date.now();
    await galleryActions.selectAlbumDetailsByIdentity(ALBUM);
    const summary = await trackModalActions.waitForInteractiveSummary({ expectedTitle: TITLE });
    expect(summary.trackRows).toBe(TRACK_COUNT);
    expect(await trackModalActions.readTrackTitles()).toEqual(expectedTitles);
    const samples = await observation.finish();
    const firstComplete = samples.find(sample => !sample.loading && sample.tracks.length === TRACK_COUNT);
    expect(firstComplete).toBeDefined();
    const record = { kind, issuedAt, firstCompleteMs: firstComplete.observedAt - issuedAt, samples };
    evidence.opens.push(record);
    return record;
  };

  const saveEdit = async (identity, filename, apply) => {
    await galleryActions.selectAlbumDetailsByIdentity(identity);
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: TRACK_COUNT });
    await tagEditorActions.selectTrackByFilename(filename);
    await apply();
    let savedRevision = null;
    const saved = await tagEditorActions.applyAndWaitForSavedFiles({
      onSaveTaskCompleted: ({ task }) => { savedRevision = Number(task?.inventory_mutation_revision); },
    });
    expect(saved.save_task_status).toBe('completed');
    await trackModalActions.closeIfOpen();
    // The save's gallery refresh lands after the save ends; a check started before it asks again by design
    // (checkOpenedAlbumDetails), so the next open waits until the gallery has applied the save's revision.
    expect(Number.isSafeInteger(savedRevision) && savedRevision > 0).toBe(true);
    await galleryActions.galleryPage.waitForAppliedInventoryRevision(savedRevision);
  };

  try {
    let first;
    await stepLogger.step('Open the album once and close it', async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      await galleryActions.waitForAlbumVisible(ALBUM.album);
      albumKey = await galleryActions.readAlbumKeyByName(ALBUM.album);
      expect(albumKey).not.toBe('');
      first = await open('first-open', ORIGINAL_TITLES);
      await expect.poll(() => albumRequests().filter(request => request.status === 200).length).toBe(1);
      await trackModalActions.close();
    });

    await stepLogger.step('Change another album, so the library moves on', async () => {
      await saveEdit(OTHER_ALBUM, '01 - Sparse Genre Track 1.mp3', () => tagEditorActions.setGenre('Fixture Reopen Genre'));
    });

    await stepLogger.step('Open the album again: complete from the first frame, one bodiless check', async () => {
      const before = albumRequests().length;
      const reopen = await open('reopen-from-memory', ORIGINAL_TITLES);
      for (const sample of reopen.samples) {
        expect(sample.title).toContain(ALBUM.album);
        expect(sample.loading).toBe(false);
        expect(sample.tracks).toEqual(ORIGINAL_TITLES);
      }
      // The cover the album showed is there at once, decoded as it was.
      expect(reopen.samples[0].cover).toEqual(first.samples.at(-1).cover);
      await expect.poll(() => albumRequests().slice(before).every(request => request.finished)).toBe(true);
      const sent = albumRequests().slice(before);
      expect(sent.map(request => request.status)).toEqual([304]);
      evidence.measurements = { firstOpenMs: first.firstCompleteMs, reopenMs: reopen.firstCompleteMs };
      await trackModalActions.close();
    });

    await stepLogger.step('Edit a track title of the album, then open it again: the saved title shows', async () => {
      await saveEdit(ALBUM, '01 - Sparse Title Track 1.mp3', () => tagEditorActions.setTrackName(EDITED_TITLE));
      const savedTitles = [EDITED_TITLE, ...ORIGINAL_TITLES.slice(1)];
      const afterSave = await open('reopen-after-own-save', savedTitles);
      for (const sample of afterSave.samples.filter(item => item.tracks.length)) {
        expect(sample.tracks).toEqual(savedTitles);
      }
      await trackModalActions.close();
    });
  } finally {
    evidence.requests = network.records;
    await test.info().attach('album-details-reopen-cache.json', {
      body: JSON.stringify(evidence, null, 2), contentType: 'application/json',
    });
    await network.dispose();
    await trackModalActions.closeIfOpen();
  }
});
