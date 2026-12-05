import { expect, test } from '../support/baseFixtures.js';
import { readGeneratedMp3TagSnapshots } from '../helpers/physicalTagHelpers.js';
import { removeRelationCompatibilityEvidence } from '../helpers/postgresProjectionFixture.js';

// FTC-TAGS-050: an edit made while the relation index waits for reconciliation is saved at once with the normal
// message and shows in the editor, the files and the gallery under its new artist. After a restart the
// reconciliation owner parks the index, and the start-up owner rebuilds it in the background from the inventory
// (U6.3a, owner 2026-12-04: never "wait for Full Rescan"); saves keep working throughout.
// The case owns its database and media copy, so the parked index stays with it.
const FIXTURE_ARTIST = 'E2E Rarity Artist';
const FIXTURE_ALBUM = 'Two Track Rarity Fixture';
const FIXTURE_YEAR = '2026';
const RECONCILED_ARTIST = 'E2E Reconciled Artist';
const PARKED_EDIT_ARTIST = 'E2E Parked Edit Artist';
const FIXTURE_TRACK_COUNT = 2;
const ROOT_GALLERY_URL = '/?surface=albums';
// Start-up readiness waits 5 s before its relation work; the reconciliation replay of one album then takes well
// under a second at production calibration. 20 s leaves room for a hosted runner.
const RECONCILED_GROUPING_BOUND_MS = 20_000;
// Parking starts the start-up retry, which waits 10 s and then rebuilds the functional library's relations.
const PARKED_REBUILD_BOUND_MS = 60_000;
const PARKED_INDEX_REBUILT = { ready: true, startupRebuilt: true, rebuildReason: 'missing_projection' };

async function creditFrames() {
  const snapshots = await readGeneratedMp3TagSnapshots({ artist: FIXTURE_ARTIST, album: FIXTURE_ALBUM });
  expect(snapshots).toHaveLength(FIXTURE_TRACK_COUNT);
  return snapshots.map(({ frames }) => [frames?.TPE1, frames?.TPE2]);
}

// Both credits: a track artist left behind keeps the album in that artist's view as a featured credit.
async function editCredits({ galleryActions, trackModalActions, tagEditorActions }, fromArtist, toArtist) {
  await galleryActions.selectAlbumDetailsByIdentity({ artist: fromArtist, album: FIXTURE_ALBUM, year: FIXTURE_YEAR });
  await trackModalActions.waitForInteractiveSummary();
  await trackModalActions.openTagEditor();
  await tagEditorActions.waitForOpen({ expectedTrackCount: FIXTURE_TRACK_COUNT });
  await tagEditorActions.selectAllTracks();
  await tagEditorActions.setArtist(toArtist);
  await tagEditorActions.setAlbumArtist(toArtist);
  // INT-018 / SMALL-EDITTAGS-ERROR / EDIT-TAGS-STUCK (owner): no notice of the save, even briefly, says the library
  // is still being reconciled or that the save had warnings.
  const notices = await tagEditorActions.tagEditor.startRepairAlertLifecycleObservation();
  expect((await tagEditorActions.applyAndWaitForSavedFiles()).save_task_status).toBe('completed');
  expect((await notices.finish()).filter(({ text, error }) => error || /reconcil|warning|retry/iu.test(text))
    .map(({ text }) => text), 'A notice of the save refused or qualified it.').toEqual([]);
}

test('FTC-TAGS-050 saves edits while relations await reconciliation and rebuilds a parked index in the background', { tag: '@area:tag-edit' }, async ({
  freshBrowserSession,
  galleryActions,
  managedAppLifecycle,
  page,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(240_000);

  await stepLogger.step('Open the gallery of a library whose relation index awaits reconciliation', async () => {
    await removeRelationCompatibilityEvidence();
    await galleryActions.goto(ROOT_GALLERY_URL);
    await galleryActions.waitForGalleryReady();
    await galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, FIXTURE_ALBUM);
  });

  await stepLogger.step('Save a new album artist: it shows at once in the reopened editor and in the files', async () => {
    await editCredits({ galleryActions, trackModalActions, tagEditorActions }, FIXTURE_ARTIST, RECONCILED_ARTIST);
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: FIXTURE_TRACK_COUNT });
    await tagEditorActions.selectAllTracks();
    expect(await tagEditorActions.readEditableValues(['artist', 'album_artist']))
      .toEqual({ artist: RECONCILED_ARTIST, album_artist: RECONCILED_ARTIST });
    await tagEditorActions.close();
    await trackModalActions.close();
    expect(await creditFrames()).toEqual(Array(FIXTURE_TRACK_COUNT).fill([[RECONCILED_ARTIST], [RECONCILED_ARTIST]]));
  });

  await stepLogger.step('Right after the save the album is under its new artist only, in place', async () => {
    // The save publishes its own albums' gallery membership even while the relation publication waits for the
    // reconciliation replay; family and alias grouping settle after the replay.
    const scrollBefore = await galleryActions.readGalleryScrollState();
    await galleryActions.waitForGalleryReady();
    await galleryActions.waitForAlbumVisibleUnderHeading(RECONCILED_ARTIST, FIXTURE_ALBUM);
    expect(await galleryActions.readAlbumIdentityCardCount({
      artist: RECONCILED_ARTIST, album: FIXTURE_ALBUM, year: FIXTURE_YEAR,
    })).toBe(1);
    expect(await galleryActions.readAlbumIdentityCardCount({
      artist: FIXTURE_ARTIST, album: FIXTURE_ALBUM, year: FIXTURE_YEAR,
    })).toBe(0);
    const scrollAfter = await galleryActions.readGalleryScrollState();
    expect(Math.abs(scrollAfter.scrollTop - scrollBefore.scrollTop)).toBeLessThanOrEqual(2);
  });

  let restarted = null;
  await stepLogger.step('After a restart the parked index is rebuilt in the background', async () => {
    await page.goto('about:blank');
    await managedAppLifecycle.restart();
    restarted = await freshBrowserSession.create();
    await restarted.galleryActions.goto(ROOT_GALLERY_URL);
    await restarted.galleryActions.waitForGalleryReady();
    await restarted.galleryActions.waitForAlbumVisibleUnderHeading(RECONCILED_ARTIST, FIXTURE_ALBUM);
    const scrollBefore = await restarted.galleryActions.readGalleryScrollState();
    // The pending edit changed the sources since the legacy publication: no replay can prove the relation
    // compatibility, so the owner parked it, and the start-up owner rebuilds it from the inventory in the background.
    // A rebuild reports why it ran: without compatibility evidence no stored relation rows serve (missing_projection).
    await expect.poll(async () => {
      const { ready, startupRebuilt, rebuildReason } = await restarted.galleryActions.readRelationProjectionReadiness();
      return { ready, startupRebuilt, rebuildReason };
    }, { timeout: PARKED_REBUILD_BOUND_MS }).toEqual(PARKED_INDEX_REBUILT);
    // Browsing is unaffected: through the parking and the rebuild the same page keeps the album once under its
    // new artist, in place.
    expect(await restarted.galleryActions.readAlbumIdentityCardCount({
      artist: RECONCILED_ARTIST, album: FIXTURE_ALBUM, year: FIXTURE_YEAR,
    })).toBe(1);
    expect(await restarted.galleryActions.readAlbumIdentityCardCount({
      artist: FIXTURE_ARTIST, album: FIXTURE_ALBUM, year: FIXTURE_YEAR,
    })).toBe(0);
    const scrollAfter = await restarted.galleryActions.readGalleryScrollState();
    expect(Math.abs(scrollAfter.scrollTop - scrollBefore.scrollTop)).toBeLessThanOrEqual(2);
  });

  await stepLogger.step('A second save after the rebuild persists and shows once under its new artist', async () => {
    await editCredits(restarted, RECONCILED_ARTIST, PARKED_EDIT_ARTIST);
    await restarted.trackModalActions.openTagEditor();
    await restarted.tagEditorActions.waitForOpen({ expectedTrackCount: FIXTURE_TRACK_COUNT });
    await restarted.tagEditorActions.selectAllTracks();
    expect(await restarted.tagEditorActions.readEditableValues(['artist', 'album_artist']))
      .toEqual({ artist: PARKED_EDIT_ARTIST, album_artist: PARKED_EDIT_ARTIST });
    await restarted.tagEditorActions.close();
    await restarted.trackModalActions.close();
    expect(await creditFrames()).toEqual(Array(FIXTURE_TRACK_COUNT).fill([[PARKED_EDIT_ARTIST], [PARKED_EDIT_ARTIST]]));
    await restarted.galleryActions.waitForAlbumVisibleUnderHeading(PARKED_EDIT_ARTIST, FIXTURE_ALBUM);
    for (const [artist, count] of [[PARKED_EDIT_ARTIST, 1], [RECONCILED_ARTIST, 0], [FIXTURE_ARTIST, 0]]) {
      expect(await restarted.galleryActions.readAlbumIdentityCardCount({
        artist, album: FIXTURE_ALBUM, year: FIXTURE_YEAR,
      })).toBe(count);
    }
    const { ready, startupRebuilt, rebuildReason } = await restarted.galleryActions.readRelationProjectionReadiness();
    expect({ ready, startupRebuilt, rebuildReason }).toEqual(PARKED_INDEX_REBUILT);
  });
});
