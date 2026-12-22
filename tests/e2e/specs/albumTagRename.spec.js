import { expect, test } from '../support/baseFixtures.js';
import { GalleryPage } from '../poms/galleryPage.js';
import {
  changedId3Frames,
  readGeneratedMp3AlbumTags,
  readGeneratedMp3TagSnapshots,
  temporarilyMakeGeneratedMp3Unavailable,
} from '../helpers/physicalTagHelpers.js';
import { holdStructuralSavePersistence } from '../helpers/structuralSavePollWindowHelpers.js';
import {
  defineTimingBudget,
  expectTimingBudget,
  performanceTimingBudget,
} from '../helpers/timingBudget.js';
import { TIMED_FUNCTIONAL_FAILURE_TRACE } from '../../../scripts/playwright-trace-options.cjs';

test.use({ trace: TIMED_FUNCTIONAL_FAILURE_TRACE });

const FIXTURE_ARTIST = 'E2E Rarity Artist';
const ORIGINAL_ALBUM = 'Queued Album Rename Fixture';
const RENAMED_ALBUM = 'Durable Album Rename Fixture';
const NOTIFICATION_RENAMED_ALBUM = 'Cover Notification Rename Fixture';
const POLL_WINDOW_ALBUM = 'Poll Window Album Rename Fixture';
const FIXTURE_YEAR = '2026';
const RENAMED_YEAR = '2027';
const FAILURE_FIXTURE_ALBUM = 'Two Track Rarity Fixture';
const FAILURE_FIXTURE_TRACK = '01 - Apply Rarity Here.mp3';
const FAILURE_FIXTURE_SECOND_TRACK = '02 - Remain Editable.mp3';
const LINEAGE_SPLIT_ALBUM_A = 'Current Release A';
const LINEAGE_SPLIT_ALBUM_B = 'Current Release B';
const FIXTURE_TRACK_COUNT = 18;
const EXPECTED_FIXTURE_FILENAMES = Array.from(
  { length: FIXTURE_TRACK_COUNT },
  (_, index) => `${String(index + 1).padStart(2, '0')} - Rename Track ${index + 1}.mp3`,
);
const ARTIST_VIEW_URL = `/?surface=albums&artist=${encodeURIComponent(FIXTURE_ARTIST)}`;
const albumDetailsTitle = (albumName, year = FIXTURE_YEAR) => (
  `${FIXTURE_ARTIST} • ${albumName} • ${year}`
);
// A card may name its cover by a relative address (/cover/...) or an absolute one; both are the page's own origin.
const coverResourceIdentity = (source) => {
  const url = new URL(String(source || ''), 'http://album-haven.page/');
  url.searchParams.delete('v');
  return `${url.pathname}${url.search}`;
};
const SPLIT_ORIGINAL_ALBUM = 'Selected Track Split Fixture';
const SPLIT_RENAMED_ALBUM = 'Selected Track Split Fixture 2';
const SPLIT_SECOND_RENAMED_ALBUM = 'Selected Track Split Result B';
const SPLIT_SELECTED_FILENAME = '01 - Split Track 1.mp3';
const SPLIT_SECOND_SELECTED_FILENAME = '02 - Split Track 2.mp3';
const NAVIGATION_FIXTURE_ARTIST = 'Neal Morse';
const NAVIGATION_FIXTURE_ALBUM = 'Neal Morse Plays Pink Floyd';
const NAVIGATION_FIXTURE_TRACK = 'Comfortably Numb';
const EXPECTED_SPLIT_TRACK_TITLES = Array.from(
  { length: FIXTURE_TRACK_COUNT },
  (_, index) => `Split Track ${index + 1}`,
);
const POST_EDIT_SEARCH_BUDGET = performanceTimingBudget(
  'search-browse.searchBrowseReadyMs',
);
const POST_EDIT_TREE_SELECTION_BUDGET = performanceTimingBudget(
  'artist-family.treeNealSelectionMs',
);
const POST_EDIT_TREE_GALLERY_BUDGET = performanceTimingBudget(
  'artist-family-local-managed-chrome.treeNealGalleryReadyMs',
);
const POST_EDIT_DEGRADATION_GRACE_MS = 400;
const POST_EDIT_DEGRADATION_BUDGET = defineTimingBudget({
  targetMaximum: 0,
  graceMs: POST_EDIT_DEGRADATION_GRACE_MS,
});

test("FTC-ALBUM-DETAILS-029 an open Album Details whose album is regrouped into several albums elsewhere asks which one to open and opens it; one merged back follows its album; a stale card opened afterwards just shows the refreshed gallery; a gallery open never shows the chooser", { tag: '@area:tag-edit' }, async ({
  freshBrowserSession,
  galleryActions,
  page,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(180_000);

  const staleSplitSession = await freshBrowserSession.create();
  await stepLogger.step('Keep the original album card open in a second client', async () => {
    await staleSplitSession.galleryActions.goto(ARTIST_VIEW_URL);
    await staleSplitSession.galleryActions.waitForGalleryReady();
    await staleSplitSession.galleryActions.waitForAlbumVisibleUnderHeading(
      FIXTURE_ARTIST,
      FAILURE_FIXTURE_ALBUM,
    );
    await staleSplitSession.galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: FAILURE_FIXTURE_ALBUM,
      year: FIXTURE_YEAR,
    });
    await staleSplitSession.trackModalActions.waitForInteractiveSummary();
  });

  const staleCardSession = await freshBrowserSession.create();
  await stepLogger.step('Keep the original album card rendered in a third client', async () => {
    await staleCardSession.galleryActions.goto(ARTIST_VIEW_URL);
    await staleCardSession.galleryActions.waitForGalleryReady();
    await staleCardSession.galleryActions.waitForAlbumVisibleUnderHeading(
      FIXTURE_ARTIST,
      FAILURE_FIXTURE_ALBUM,
    );
    // Status polling would otherwise replace the card as soon as the split lands.
    await staleCardSession.context.setOffline(true);
  });

  const liveSession = await freshBrowserSession.create();
  const liveGallery = liveSession.galleryActions.galleryPage;
  const liveNavigations = [];
  const recordLiveNavigation = (frame) => {
    if (frame === liveSession.page.mainFrame()) liveNavigations.push(frame.url());
  };
  let liveBefore = null;
  await stepLogger.step('Keep the source card on screen in a client that never clicks', async () => {
    await liveSession.galleryActions.goto(ARTIST_VIEW_URL);
    await liveSession.galleryActions.waitForGalleryReady();
    await liveSession.galleryActions.waitForAlbumVisibleUnderHeading(
      FIXTURE_ARTIST,
      FAILURE_FIXTURE_ALBUM,
    );
    liveBefore = {
      url: liveSession.page.url(),
      scrollTop: await liveGallery.readScrollTop(),
      heading: await liveGallery.headingByArtistName(FIXTURE_ARTIST).boundingBox(),
    };
    expect(liveBefore.heading).not.toBeNull();
    liveSession.page.on('framenavigated', recordLiveNavigation);
  });

  let splitSavedAt = 0;
  await stepLogger.step('Split both tracks into distinct current releases', async () => {
    await galleryActions.goto(ARTIST_VIEW_URL);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: FAILURE_FIXTURE_ALBUM,
      year: FIXTURE_YEAR,
    });
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
    await tagEditorActions.selectTrackByFilename(FAILURE_FIXTURE_TRACK);
    await tagEditorActions.setAlbumName(LINEAGE_SPLIT_ALBUM_A);
    expect((await tagEditorActions.applyAndWaitForSavedFiles()).save_task_status).toBe('completed');
    await trackModalActions.closeIfOpen();

    await galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, FAILURE_FIXTURE_ALBUM);
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: FAILURE_FIXTURE_ALBUM,
      year: FIXTURE_YEAR,
    });
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
    await tagEditorActions.selectTrackByFilename(FAILURE_FIXTURE_SECOND_TRACK);
    await tagEditorActions.setAlbumName(LINEAGE_SPLIT_ALBUM_B);
    expect((await tagEditorActions.applyAndWaitForSavedFiles()).save_task_status).toBe('completed');
    splitSavedAt = Date.now();
    await trackModalActions.closeIfOpen();
    await galleryActions.waitForAlbumHidden(FAILURE_FIXTURE_ALBUM);
  });

  await stepLogger.step('Show both split cards in the untouched client without a click or reload', async () => {
    try {
      await liveSession.galleryActions.waitForAlbumHidden(FAILURE_FIXTURE_ALBUM);
      for (const album of [LINEAGE_SPLIT_ALBUM_A, LINEAGE_SPLIT_ALBUM_B]) {
        await liveSession.galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, album);
      }
      const liveUpdateMs = Date.now() - splitSavedAt;
      test.info().annotations.push({ type: 'live-split-update-ms', description: String(liveUpdateMs) });
      expect(liveSession.page.url()).toBe(liveBefore.url);
      expect(liveNavigations).toEqual([]);
      await expect.poll(() => liveGallery.readScrollTop()).toBe(liveBefore.scrollTop);
      const headingAfter = await liveGallery.headingByArtistName(FIXTURE_ARTIST).boundingBox();
      expect(headingAfter).not.toBeNull();
      expect(Math.abs(headingAfter.y - liveBefore.heading.y)).toBeLessThanOrEqual(1);
      await expect(liveSession.trackModalActions.trackModal.dialog).toBeHidden();
    } finally {
      liveSession.page.off('framenavigated', recordLiveNavigation);
    }
  });

  // A gallery-opened album never offers the chooser, because the gallery shows every album the split
  // produced. Only Album Details already open on the old album asks which of them to open; a stale card
  // clicked afterwards just gives way to the refreshed gallery.
  for (const [label, session, comeOnline] of [
    ['open source album', staleSplitSession, false],
    ['rendered stale card', staleCardSession, true],
  ]) {
    await stepLogger.step(`Send the ${label} back to the refreshed gallery`, async () => {
      if (comeOnline) {
        // Reconnected at a random point, the next status poll could replace the stale card before
        // the click. Bring the card into view, then reconnect just after a poll failed.
        await session.galleryActions.scrollToAlbumUnderHeading(FIXTURE_ARTIST, FAILURE_FIXTURE_ALBUM, {
          year: FIXTURE_YEAR,
          detailsAction: true,
        });
        await session.galleryActions.waitForFailedStatusPoll();
        await session.context.setOffline(false);
        await session.galleryActions.selectAlbumDetailsByIdentity({
          artist: FIXTURE_ARTIST,
          album: FAILURE_FIXTURE_ALBUM,
          year: FIXTURE_YEAR,
        });
        await session.trackModalActions.waitForClosed();
        await expect(session.trackModalActions.trackModal.changedAlbumNotice).toHaveCount(0);
        await expect(session.trackModalActions.trackModal.splitChooser).toHaveCount(0);
      } else {
        await session.trackModalActions.chooseRegroupedAlbum({ count: 2, album: LINEAGE_SPLIT_ALBUM_B });
        const chosen = await session.trackModalActions.waitForInteractiveSummary();
        expect(chosen.title).toBe(albumDetailsTitle(LINEAGE_SPLIT_ALBUM_B));
        expect(chosen.trackRows).toBe(1);
        await expect(session.trackModalActions.trackModal.changedAlbumNotice).toHaveCount(0);
        await session.trackModalActions.close();
      }
      await session.galleryActions.waitForAlbumHidden(FAILURE_FIXTURE_ALBUM);
      for (const album of [LINEAGE_SPLIT_ALBUM_A, LINEAGE_SPLIT_ALBUM_B]) {
        await session.galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, album);
      }
      await session.galleryActions.selectAlbumDetailsByIdentity({
        artist: FIXTURE_ARTIST,
        album: LINEAGE_SPLIT_ALBUM_A,
        year: FIXTURE_YEAR,
      });
      const summary = await session.trackModalActions.waitForInteractiveSummary();
      expect(summary.title).toBe(albumDetailsTitle(LINEAGE_SPLIT_ALBUM_A));
      expect(summary.trackRows).toBe(1);
      expect(await session.trackModalActions.readTrackTitles()).toHaveLength(1);
      await expect(session.trackModalActions.trackModal.splitChooser).toHaveCount(0);
      await session.trackModalActions.close();
    });
  }

  const staleMergeSession = await freshBrowserSession.create();
  await stepLogger.step('Keep one split-release card stale before it merges', async () => {
    await staleMergeSession.galleryActions.goto(ARTIST_VIEW_URL);
    await staleMergeSession.galleryActions.waitForGalleryReady();
    await staleMergeSession.galleryActions.waitForAlbumVisibleUnderHeading(
      FIXTURE_ARTIST,
      LINEAGE_SPLIT_ALBUM_A,
    );
    await staleMergeSession.galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: LINEAGE_SPLIT_ALBUM_A,
      year: FIXTURE_YEAR,
    });
    await staleMergeSession.trackModalActions.waitForInteractiveSummary();
  });

  await stepLogger.step('Merge both descendants back and follow the stale child card', async () => {
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: LINEAGE_SPLIT_ALBUM_A,
      year: FIXTURE_YEAR,
    });
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
    await tagEditorActions.selectAllTracks();
    await tagEditorActions.setAlbumName(FAILURE_FIXTURE_ALBUM);
    expect((await tagEditorActions.applyAndWaitForSavedFiles()).save_task_status).toBe('completed');
    await trackModalActions.closeIfOpen();

    await staleMergeSession.trackModalActions.waitForTitle(
      albumDetailsTitle(FAILURE_FIXTURE_ALBUM),
    );
    const mergedSummary = await staleMergeSession.trackModalActions.waitForInteractiveSummary();
    expect(mergedSummary.title).toBe(albumDetailsTitle(FAILURE_FIXTURE_ALBUM));
    expect(mergedSummary.trackRows).toBe(1);
    await staleMergeSession.trackModalActions.close();

    // Owner 2026-11-22: "In one tab I opened Ремиксы, merged two albums. In another tab I checked - still two album
    // cards were shown." A second tab of the same browser profile shows both albums in a searched artist, as theirs did.
    const otherTab = await page.context().newPage();
    const otherGallery = new GalleryPage(otherTab, test.info());
    const otherCards = (album) => otherGallery.albumCard.cardByAlbumName(album);
    await otherTab.goto(`${ARTIST_VIEW_URL}&q=${encodeURIComponent(FIXTURE_ARTIST)}`);
    for (const album of [FAILURE_FIXTURE_ALBUM, LINEAGE_SPLIT_ALBUM_B]) {
      await expect(otherCards(album)).toHaveCount(1, { timeout: 30000 });
    }
    const otherNavigations = [];
    otherTab.on('framenavigated', (frame) => {
      if (frame === otherTab.mainFrame()) otherNavigations.push(frame.url());
    });
    await page.bringToFront();

    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: LINEAGE_SPLIT_ALBUM_B,
      year: FIXTURE_YEAR,
    });
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
    await tagEditorActions.selectAllTracks();
    await tagEditorActions.setAlbumName(FAILURE_FIXTURE_ALBUM);
    expect((await tagEditorActions.applyAndWaitForSavedFiles()).save_task_status).toBe('completed');
    await trackModalActions.closeIfOpen();

    await galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, FAILURE_FIXTURE_ALBUM);
    await galleryActions.waitForAlbumHidden(LINEAGE_SPLIT_ALBUM_A);
    await galleryActions.waitForAlbumHidden(LINEAGE_SPLIT_ALBUM_B);

    await otherTab.bringToFront();
    await expect(otherCards(LINEAGE_SPLIT_ALBUM_B), 'the second tab still shows two cards for the merged album')
      .toHaveCount(0, { timeout: 15000 });
    await expect(otherCards(FAILURE_FIXTURE_ALBUM)).toHaveCount(1);
    await expect(otherCards(FAILURE_FIXTURE_ALBUM)).toBeVisible();
    await expect(otherCards(FAILURE_FIXTURE_ALBUM), 'the one card holds both albums').toContainText('2 tracks');
    expect(otherNavigations, 'the second tab never reloaded').toEqual([]);
    await otherTab.close();
    await page.bringToFront();
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: FAILURE_FIXTURE_ALBUM,
      year: FIXTURE_YEAR,
    });
    expect((await trackModalActions.waitForInteractiveSummary()).trackRows).toBe(2);
  });

  const firstPaintSession = await freshBrowserSession.create();
  await stepLogger.step('Open the exact card from first paint after the save', async () => {
    // CI saw /view-data answer 503 right after a save, leaving first-paint cards in charge;
    // they must open their own release by id, never by a key shared by several releases.
    const requests = firstPaintSession.galleryActions.recordAlbumDetailsRequests();
    try {
      // No gallery-ready wait: the click may land before the first /view-data reply.
      await firstPaintSession.galleryActions.goto(ARTIST_VIEW_URL);
      await firstPaintSession.galleryActions.waitForAlbumVisibleUnderHeading(
        FIXTURE_ARTIST,
        FAILURE_FIXTURE_ALBUM,
      );
      await firstPaintSession.galleryActions.selectAlbumDetailsByIdentity({
        artist: FIXTURE_ARTIST,
        album: FAILURE_FIXTURE_ALBUM,
        year: FIXTURE_YEAR,
      });
      const summary = await firstPaintSession.trackModalActions.waitForInteractiveSummary();
      expect(summary.title).toBe(albumDetailsTitle(FAILURE_FIXTURE_ALBUM));
      expect(summary.trackRows).toBe(2);
      expect(await firstPaintSession.trackModalActions.readTrackTitles()).toHaveLength(2);
      await expect(firstPaintSession.trackModalActions.trackModal.splitChooser).toHaveCount(0);
      requests.expectExactCardOpens();
    } finally {
      requests.stop();
    }
  });
});

const median = (values) => {
  const sorted = [...values].sort((left, right) => left - right);
  const midpoint = Math.floor(sorted.length / 2);
  return sorted.length % 2
    ? sorted[midpoint]
    : (sorted[midpoint - 1] + sorted[midpoint]) / 2;
};

test('FTC-TAGS-008 completes an album rename before reporting the save task complete', { tag: '@area:tag-edit' }, async ({
  freshBrowserSession,
  galleryActions,
  page,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  let freshSession = null;
  await stepLogger.step('Open the generated MP3 album from its selected-artist gallery', async () => {
    await galleryActions.goto(ARTIST_VIEW_URL);
    await galleryActions.waitForGalleryReady();
    await galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, ORIGINAL_ALBUM);
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    });
    const summary = await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.waitForTitle(albumDetailsTitle(ORIGINAL_ALBUM));
    expect(summary.trackRows).toBe(FIXTURE_TRACK_COUNT);
  });

  await stepLogger.step('Rename and re-year every file through one task notification lifecycle', async () => {
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: FIXTURE_TRACK_COUNT });
    await tagEditorActions.selectAllTracks();
    await tagEditorActions.setAlbumName(RENAMED_ALBUM);
    await tagEditorActions.setYear(RENAMED_YEAR);
    const { result } = await tagEditorActions.observeTaskNotificationLifecycleDuring(
      () => tagEditorActions.applyAndWaitForSavedFiles(),
    );
    expect(String(result.save_task_id || '').trim()).not.toBe('');
    expect(result.save_task_status).toBe('completed');
    const physicalTags = await readGeneratedMp3AlbumTags({
      artist: FIXTURE_ARTIST,
      album: ORIGINAL_ALBUM,
    });
    const sortedPhysicalTags = [...physicalTags].sort((left, right) => (
      left.filename.localeCompare(right.filename)
    ));
    expect(sortedPhysicalTags.map((track) => track.filename)).toEqual(EXPECTED_FIXTURE_FILENAMES);
    for (const track of sortedPhysicalTags) {
      expect(track.albumValues).toEqual([RENAMED_ALBUM]);
    }
    const physicalSnapshots = await readGeneratedMp3TagSnapshots({
      artist: FIXTURE_ARTIST,
      album: ORIGINAL_ALBUM,
    });
    for (const snapshot of physicalSnapshots) {
      expect(snapshot.frames.TDRC).toEqual([RENAMED_YEAR]);
    }
    const summary = await trackModalActions.waitForTitle(
      albumDetailsTitle(RENAMED_ALBUM, RENAMED_YEAR),
    );
    expect(summary.trackRows).toBe(FIXTURE_TRACK_COUNT);
  });

  await stepLogger.step('Show the renamed album in the current gallery and Album Details', async () => {
    await trackModalActions.close();
    await galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, RENAMED_ALBUM);
    await galleryActions.waitForAlbumHidden(ORIGINAL_ALBUM);
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: RENAMED_ALBUM,
      year: RENAMED_YEAR,
    });
    const summary = await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.waitForTitle(albumDetailsTitle(RENAMED_ALBUM, RENAMED_YEAR));
    expect(summary.trackRows).toBe(FIXTURE_TRACK_COUNT);
    await trackModalActions.close();
    expect(await galleryActions.readAlbumIdentityCardCount({
      artist: FIXTURE_ARTIST,
      album: ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    })).toBe(0);
    expect(await galleryActions.readAlbumIdentityCardCount({
      artist: FIXTURE_ARTIST,
      album: RENAMED_ALBUM,
      year: RENAMED_YEAR,
    })).toBe(1);
  });

  await stepLogger.step('Reload and open a fresh browser on the renamed Postgres state', async () => {
    await page.reload({ waitUntil: 'domcontentloaded' });
    await galleryActions.waitForGalleryReady();
    await galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, RENAMED_ALBUM);
    await galleryActions.waitForAlbumHidden(ORIGINAL_ALBUM);
    freshSession = await freshBrowserSession.create();
    await freshSession.galleryActions.goto(ARTIST_VIEW_URL);
    await freshSession.galleryActions.waitForGalleryReady();
    await freshSession.galleryActions.waitForAlbumVisibleUnderHeading(
      FIXTURE_ARTIST,
      RENAMED_ALBUM,
    );
    await freshSession.galleryActions.waitForAlbumHidden(ORIGINAL_ALBUM);
    await freshSession.galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: RENAMED_ALBUM,
      year: RENAMED_YEAR,
    });
    const summary = await freshSession.trackModalActions.waitForInteractiveSummary();
    await freshSession.trackModalActions.waitForTitle(albumDetailsTitle(RENAMED_ALBUM, RENAMED_YEAR));
    expect(summary.trackRows).toBe(FIXTURE_TRACK_COUNT);
  });

  await stepLogger.step('Reverse the album name and year through a second task lifecycle', async () => {
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: RENAMED_ALBUM,
      year: RENAMED_YEAR,
    });
    await trackModalActions.waitForExactAlbumDetails({
      title: albumDetailsTitle(RENAMED_ALBUM, RENAMED_YEAR),
      trackTitles: Array.from(
        { length: FIXTURE_TRACK_COUNT },
        (_, index) => `Rename Track ${index + 1}`,
      ),
    });
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: FIXTURE_TRACK_COUNT });
    await tagEditorActions.selectAllTracks();
    await tagEditorActions.setAlbumName(ORIGINAL_ALBUM);
    await tagEditorActions.setYear(FIXTURE_YEAR);
    const { result } = await tagEditorActions.observeTaskNotificationLifecycleDuring(
      () => tagEditorActions.applyAndWaitForSavedFiles(),
    );
    expect(String(result.save_task_id || '').trim()).not.toBe('');
    expect(result.save_task_status).toBe('completed');
    const physicalTags = await readGeneratedMp3AlbumTags({
      artist: FIXTURE_ARTIST,
      album: ORIGINAL_ALBUM,
    });
    expect(physicalTags.map((track) => track.filename)).toEqual(EXPECTED_FIXTURE_FILENAMES);
    for (const track of physicalTags) expect(track.albumValues).toEqual([ORIGINAL_ALBUM]);
    const physicalSnapshots = await readGeneratedMp3TagSnapshots({
      artist: FIXTURE_ARTIST,
      album: ORIGINAL_ALBUM,
    });
    for (const snapshot of physicalSnapshots) {
      expect(snapshot.frames.TDRC).toEqual([FIXTURE_YEAR]);
    }
    const summary = await trackModalActions.waitForTitle(albumDetailsTitle(ORIGINAL_ALBUM));
    expect(summary.trackRows).toBe(FIXTURE_TRACK_COUNT);
  });

  await stepLogger.step('Reject the forward alias after reverse in current, reload, and fresh views', async () => {
    await trackModalActions.close();
    await galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, ORIGINAL_ALBUM);
    await galleryActions.waitForAlbumHidden(RENAMED_ALBUM);
    expect(await galleryActions.readAlbumIdentityCardCount({
      artist: FIXTURE_ARTIST,
      album: ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    })).toBe(1);
    expect(await galleryActions.readAlbumIdentityCardCount({
      artist: FIXTURE_ARTIST,
      album: RENAMED_ALBUM,
      year: RENAMED_YEAR,
    })).toBe(0);
    await page.reload({ waitUntil: 'domcontentloaded' });
    await galleryActions.waitForGalleryReady();
    await galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, ORIGINAL_ALBUM);
    await galleryActions.waitForAlbumHidden(RENAMED_ALBUM);
    expect(freshSession).not.toBeNull();
    await freshSession.galleryActions.goto(ARTIST_VIEW_URL);
    await freshSession.galleryActions.waitForGalleryReady();
    await freshSession.galleryActions.waitForAlbumHidden(RENAMED_ALBUM);
    await freshSession.galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    });
    await freshSession.trackModalActions.waitForExactAlbumDetails({
      title: albumDetailsTitle(ORIGINAL_ALBUM),
      trackTitles: Array.from(
        { length: FIXTURE_TRACK_COUNT },
        (_, index) => `Rename Track ${index + 1}`,
      ),
    });
  });
});

test('FTC-COVERS-038 persisted lookup survives an album identity rename and app restart', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  freshBrowserSession,
  galleryActions,
  managedAppLifecycle,
  page,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(180_000);
  let candidateId = '';
  let taskId = '';

  await stepLogger.step('Persist a completed lookup for the original album identity', async () => {
    await coverLookupActions.setProviderFixtureMode('selection-concurrency-a');
    await galleryActions.goto(ARTIST_VIEW_URL);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    });
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    const started = await coverLookupActions.startSearch();
    taskId = String(started.task?.id || '').trim();
    expect(taskId).not.toBe('');
    await coverLookupActions.waitForModalSearchCompleted();
    candidateId = String((await coverLookupActions.readRemoteCandidateSummaries())[0]?.id || '').trim();
    expect(candidateId).not.toBe('');
    await coverLookupActions.closeModal();
  });

  await stepLogger.step('Rename every track while keeping the lookup notification', async () => {
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: FIXTURE_TRACK_COUNT });
    await tagEditorActions.selectAllTracks();
    await tagEditorActions.setAlbumName(NOTIFICATION_RENAMED_ALBUM);
    const result = await tagEditorActions.applyAndWaitForSavedFiles();
    expect(result.save_task_status).toBe('completed');
    await trackModalActions.waitForTitle(albumDetailsTitle(NOTIFICATION_RENAMED_ALBUM));
    await trackModalActions.close();
  });

  await stepLogger.step('Restart and reopen the same persisted notification against the current album', async () => {
    await page.goto('about:blank');
    await managedAppLifecycle.restart();
    const restarted = await freshBrowserSession.create();
    await restarted.galleryActions.goto(ARTIST_VIEW_URL);
    await restarted.coverLookupActions.openDrawer();
    await restarted.coverLookupActions.waitForTaskStatusById(taskId, /^[1-9]\d* covers? found$/);
    const card = await restarted.coverLookupActions.readTaskCardEvidenceById(taskId);
    expect(card.taskId).toBe(taskId);
    await restarted.coverLookupActions.openTaskById(taskId);
    await restarted.coverLookupActions.waitForModalReady();
    await expect(restarted.coverLookupActions.coverLookup.modalStatus).not.toContainText(
      'Album root could not be resolved',
    );
    await restarted.coverLookupActions.waitForRemoteCandidateId(candidateId);
    await expect(
      restarted.coverLookupActions.coverLookup.remoteCoverCardById(candidateId),
    ).toBeVisible();
    await restarted.coverLookupActions.selectRemoteCandidateById(candidateId);
    const saved = await restarted.coverLookupActions.saveSelectedRemoteCandidate();
    expect(saved.candidateId).toBe(candidateId);
    await restarted.coverLookupActions.waitForTaskStatusById(taskId, 'Art chosen');
    // Every cover card is titled "Cover lookups"; its second line names the album.
    await restarted.coverLookupActions.clearTaskAndExpectImmediateRemoval(card.byline);
    await restarted.coverLookupActions.closeDrawer();

    await restarted.galleryActions.waitForGalleryReady();
    await restarted.galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: NOTIFICATION_RENAMED_ALBUM,
      year: FIXTURE_YEAR,
    });
    await restarted.trackModalActions.waitForInteractiveSummary();
    await restarted.trackModalActions.openTagEditor();
    await restarted.tagEditorActions.waitForOpen({ expectedTrackCount: FIXTURE_TRACK_COUNT });
    await restarted.tagEditorActions.selectAllTracks();
    await restarted.tagEditorActions.setAlbumName(ORIGINAL_ALBUM);
    const restored = await restarted.tagEditorActions.applyAndWaitForSavedFiles();
    expect(restored.save_task_status).toBe('completed');
    await restarted.trackModalActions.waitForTitle(albumDetailsTitle(ORIGINAL_ALBUM));
  });
});

test('FTC-TAGS-008 returns one terminal saved response after optimistic rename persistence', { tag: '@area:tag-edit' }, async ({
  galleryActions,
  page,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  let acceptedSaveTaskId = '';
  let persistenceGate = null;
  try {
    await stepLogger.step('Open the generated album and hold only structural persistence', async () => {
      await galleryActions.goto(ARTIST_VIEW_URL);
      await galleryActions.waitForGalleryReady();
      await galleryActions.selectAlbumDetailsByIdentity({
        artist: FIXTURE_ARTIST,
        album: ORIGINAL_ALBUM,
        year: FIXTURE_YEAR,
      });
      await trackModalActions.waitForExactAlbumDetails({
        title: albumDetailsTitle(ORIGINAL_ALBUM),
        trackTitles: Array.from(
          { length: FIXTURE_TRACK_COUNT },
          (_, index) => `Rename Track ${index + 1}`,
        ),
      });
      persistenceGate = await holdStructuralSavePersistence();
    });

    await stepLogger.step('Keep the optimistic rename visible while the authoritative POST remains pending', async () => {
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: FIXTURE_TRACK_COUNT });
      await tagEditorActions.selectAllTracks();
      await tagEditorActions.setAlbumName(POLL_WINDOW_ALBUM);
      const result = await tagEditorActions.applyAndWaitForTerminalSavedResponse({
        whilePostInFlight: async ({ isPostSettled }) => {
          expect(isPostSettled()).toBe(false);
          expect(await galleryActions.readAlbumIdentityCardCount({
            artist: FIXTURE_ARTIST,
            album: ORIGINAL_ALBUM,
            year: FIXTURE_YEAR,
          })).toBe(0);
          expect(await galleryActions.readAlbumIdentityCardCount({
            artist: FIXTURE_ARTIST,
            album: POLL_WINDOW_ALBUM,
            year: FIXTURE_YEAR,
          })).toBe(1);
          const summary = await trackModalActions.waitForTitle(
            albumDetailsTitle(POLL_WINDOW_ALBUM),
          );
          expect(summary.trackRows).toBe(FIXTURE_TRACK_COUNT);
          expect(isPostSettled()).toBe(false);
          await persistenceGate.release();
          persistenceGate = null;
        },
      });
      acceptedSaveTaskId = result.saveTaskId;
      expect(acceptedSaveTaskId).not.toBe('');
    });

    await stepLogger.step('Reload onto the authoritative renamed topology', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await galleryActions.waitForGalleryReady();
      await galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, POLL_WINDOW_ALBUM);
      await galleryActions.waitForAlbumHidden(ORIGINAL_ALBUM);
      await galleryActions.selectAlbumDetailsByIdentity({
        artist: FIXTURE_ARTIST,
        album: POLL_WINDOW_ALBUM,
        year: FIXTURE_YEAR,
      });
      const summary = await trackModalActions.waitForInteractiveSummary();
      await trackModalActions.waitForTitle(albumDetailsTitle(POLL_WINDOW_ALBUM));
      expect(summary.trackRows).toBe(FIXTURE_TRACK_COUNT);
    });
  } finally {
    if (persistenceGate) {
      await persistenceGate.release();
      persistenceGate = null;
    }
    if (acceptedSaveTaskId) {
      await stepLogger.step('Reverse the terminal-response rename through the normal Edit Tags UI', async () => {
        await galleryActions.goto(ARTIST_VIEW_URL);
        await galleryActions.waitForGalleryReady();
        await galleryActions.waitForAlbumVisibleUnderHeading(
          FIXTURE_ARTIST,
          POLL_WINDOW_ALBUM,
        );
        await galleryActions.selectAlbumDetailsByIdentity({
          artist: FIXTURE_ARTIST,
          album: POLL_WINDOW_ALBUM,
          year: FIXTURE_YEAR,
        });
        await trackModalActions.waitForInteractiveSummary();
        await trackModalActions.openTagEditor();
        await tagEditorActions.waitForOpen({ expectedTrackCount: FIXTURE_TRACK_COUNT });
        await tagEditorActions.selectAllTracks();
        await tagEditorActions.setAlbumName(ORIGINAL_ALBUM);
        const result = await tagEditorActions.applyAndWaitForSavedFiles();
        expect(String(result.save_task_id || '').trim()).not.toBe('');
        await trackModalActions.closeIfOpen();
        await page.reload({ waitUntil: 'domcontentloaded' });
        await galleryActions.waitForGalleryReady();
        await galleryActions.waitForAlbumVisibleUnderHeading(FIXTURE_ARTIST, ORIGINAL_ALBUM);
        await galleryActions.waitForAlbumHidden(POLL_WINDOW_ALBUM);
      });
    }
  }
});

test('FTC-TAGS-008 keeps a failed file write readable without false success and leaves both files unchanged', { tag: '@area:tag-edit' }, async ({
  galleryActions,
  page,
  settingsModalAppBarActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
  utilityLogHistoryActions,
}) => {
  await stepLogger.step('Open the generated two-track failure-control album', async () => {
    await galleryActions.goto(ARTIST_VIEW_URL);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: FAILURE_FIXTURE_ALBUM,
      year: FIXTURE_YEAR,
    });
    await trackModalActions.waitForExactAlbumDetails({
      title: albumDetailsTitle(FAILURE_FIXTURE_ALBUM),
      trackTitles: ['Apply Rarity Here', 'Remain Editable'],
    });
  });

  await stepLogger.step('A failed file write stays readable, with its details in log history and both files unchanged', async () => {
    // Edits always save once their files are written, so a save can no longer fail after it is accepted; a file
    // that cannot be written fails it at the media_write stage, before anything is kept.
    const filesBefore = await readGeneratedMp3TagSnapshots({ artist: FIXTURE_ARTIST, album: FAILURE_FIXTURE_ALBUM });
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
    await tagEditorActions.selectTrackByFilename(FAILURE_FIXTURE_TRACK);
    await tagEditorActions.setAlbumName('Rejected Album Rename Fixture');
    const unwritableTrack = temporarilyMakeGeneratedMp3Unavailable({
      artist: FIXTURE_ARTIST, album: FAILURE_FIXTURE_ALBUM, filename: FAILURE_FIXTURE_TRACK,
    });
    let failure;
    try {
      // The page names the stage in the owner's words; the path and raw error stay in log history.
      failure = await tagEditorActions.applyAndWaitForFailure({ expectedErrorPattern: /^Save failed: Read-only files$/u });
    } finally {
      unwritableTrack.restore();
    }
    expect(failure.status).toBe(500);
    expect(failure.payload.failure_stage).toBe('media_write');
    const failureError = String(failure.payload.error || '').trim();
    expect(failureError).toContain(FAILURE_FIXTURE_TRACK);
    expect(failure.alertText).not.toContain(FAILURE_FIXTURE_TRACK);
    await tagEditorActions.openLogHistoryFromFailure();
    await utilityLogHistoryActions.waitForReady();
    // Log History never shows a path (owner privacy rule): the raw error appears with each path as "[path]".
    const escapedTrack = FAILURE_FIXTURE_TRACK.replace(/[.*+?^${}()|[\]\\]/gu, '\\$&');
    const redactedFailureError = failureError
      .replace(new RegExp(`(["'])[^"']*${escapedTrack}\\1`, 'gu'), '[path]')
      .replace(new RegExp(`(?:[A-Za-z]:[\\\\/]|/)[^"']*?${escapedTrack}`, 'gu'), '[path]');
    expect(redactedFailureError).toContain('[path]');
    const historyText = await utilityLogHistoryActions.readVisibleHistoryText();
    expect(historyText).toContain(redactedFailureError);
    for (const realPath of [
      unwritableTrack.sourcePath,
      `${FAILURE_FIXTURE_ALBUM}/${FAILURE_FIXTURE_TRACK}`,
      `${FAILURE_FIXTURE_ALBUM}\\${FAILURE_FIXTURE_TRACK}`,
    ]) {
      expect(historyText).not.toContain(realPath);
    }
    await settingsModalAppBarActions.closeSettings();
    await trackModalActions.waitForExactAlbumDetails({
      title: albumDetailsTitle(FAILURE_FIXTURE_ALBUM),
      trackTitles: ['Apply Rarity Here', 'Remain Editable'],
    });
    const filesAfter = await readGeneratedMp3TagSnapshots({ artist: FIXTURE_ARTIST, album: FAILURE_FIXTURE_ALBUM });
    expect(changedId3Frames(filesBefore, filesAfter)).toEqual(
      [FAILURE_FIXTURE_TRACK, FAILURE_FIXTURE_SECOND_TRACK].sort((left, right) => left.localeCompare(right))
        .map((filename) => ({ filename, changedFrames: [] })),
    );
  });

  await stepLogger.step('Reload the unchanged rarity fixture as one exact two-track album', async () => {
    await trackModalActions.closeIfOpen();
    await page.reload({ waitUntil: 'domcontentloaded' });
    await galleryActions.waitForGalleryReady();
    await galleryActions.waitForAlbumVisibleUnderHeading(
      FIXTURE_ARTIST,
      FAILURE_FIXTURE_ALBUM,
    );
    expect(await galleryActions.readAlbumIdentityCardCount({
      artist: FIXTURE_ARTIST,
      album: FAILURE_FIXTURE_ALBUM,
      year: FIXTURE_YEAR,
    })).toBe(1);
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: FAILURE_FIXTURE_ALBUM,
      year: FIXTURE_YEAR,
    });
    await trackModalActions.waitForExactAlbumDetails({
      title: albumDetailsTitle(FAILURE_FIXTURE_ALBUM),
      trackTitles: ['Apply Rarity Here', 'Remain Editable'],
    });
    await trackModalActions.close();
  });
});

test('FTC-TAGS-009 restores tracks from distinct temporary albums without duplicate cards', { tag: '@area:tag-edit' }, async ({
  freshBrowserSession,
  galleryActions,
  page,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}, testInfo) => {
  let originalCoverSrc = '';
  let destinationCoverSrc = '';
  let secondDestinationCoverSrc = '';
  let visibleAlbumCountBeforeSplit = null;
  await stepLogger.step('Open the generated split fixture and retain its local cover', async () => {
    await galleryActions.goto(ARTIST_VIEW_URL);
    await galleryActions.waitForGalleryReady();
    visibleAlbumCountBeforeSplit = (
      await galleryActions.readCurrentProductionVisibleAlbumObservation(
        FIXTURE_ARTIST,
        [{
          album: SPLIT_ORIGINAL_ALBUM,
          year: FIXTURE_YEAR,
        }],
      )
    ).albumCount;
    originalCoverSrc = (
      await galleryActions.waitForAlbumCoverReadyUnderHeading(
        FIXTURE_ARTIST,
        SPLIT_ORIGINAL_ALBUM,
      )
    ).productionSrc;
    expect(originalCoverSrc).not.toBe('');
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    });
    const summary = await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.waitForTitle(albumDetailsTitle(SPLIT_ORIGINAL_ALBUM));
    expect(summary.trackRows).toBe(FIXTURE_TRACK_COUNT);
  });

  await stepLogger.step('Rename only the selected generated MP3 and wait for durable save completion', async () => {
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: FIXTURE_TRACK_COUNT });
    await tagEditorActions.selectTrackByFilename(SPLIT_SELECTED_FILENAME);
    await tagEditorActions.setAlbumName(SPLIT_RENAMED_ALBUM);
    const result = await tagEditorActions.applyAndObserveOptimisticState({
      expectedField: 'album',
      expectedValue: SPLIT_RENAMED_ALBUM,
      expectedFilename: SPLIT_SELECTED_FILENAME,
      readOptimisticState: async (stage) => ({
        stage,
        ...await galleryActions.readCurrentProductionVisibleAlbumObservation(
          FIXTURE_ARTIST,
          [
            {
              album: SPLIT_ORIGINAL_ALBUM,
              year: FIXTURE_YEAR,
            },
            {
              album: SPLIT_RENAMED_ALBUM,
              year: FIXTURE_YEAR,
            },
          ],
          { expectedAlbumCount: visibleAlbumCountBeforeSplit + 1 },
        ),
      }),
      readCompletedState: (stage) => (
        galleryActions.inspectExactAlbumDetailsAfterClosingCurrentModal(
          trackModalActions,
          {
            artist: FIXTURE_ARTIST,
            album: SPLIT_ORIGINAL_ALBUM,
            year: FIXTURE_YEAR,
            title: albumDetailsTitle(SPLIT_ORIGINAL_ALBUM),
            trackTitles: EXPECTED_SPLIT_TRACK_TITLES.slice(1),
          },
        ).then((summary) => ({ stage, summary }))
      ),
    });
    expect(String(result.payload?.save_task_id || '').trim()).not.toBe('');
    expect(result.completedState).toEqual({
      stage: 'after-save-completion',
      summary: expect.objectContaining({
        title: albumDetailsTitle(SPLIT_ORIGINAL_ALBUM),
        trackRows: FIXTURE_TRACK_COUNT - 1,
      }),
    });
    const physicalTags = await readGeneratedMp3AlbumTags({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
    });
    expect(physicalTags).toHaveLength(FIXTURE_TRACK_COUNT);
    const selectedTrack = physicalTags.find((track) => (
      track.filename === SPLIT_SELECTED_FILENAME
    ));
    expect(selectedTrack?.albumValues).toEqual([SPLIT_RENAMED_ALBUM]);
    for (const sibling of physicalTags.filter((track) => (
      track.filename !== SPLIT_SELECTED_FILENAME
    ))) {
      expect(sibling.albumValues).toEqual([SPLIT_ORIGINAL_ALBUM]);
    }

  });

  await stepLogger.step('Verify both covered albums and exact track counts in the current gallery', async () => {
    const sourceCover = await galleryActions.waitForAlbumCoverReadyUnderHeading(
      FIXTURE_ARTIST,
      SPLIT_ORIGINAL_ALBUM,
    );
    const destinationCover = await galleryActions.waitForAlbumCoverReadyUnderHeading(
      FIXTURE_ARTIST,
      SPLIT_RENAMED_ALBUM,
    );
    expect(coverResourceIdentity(sourceCover.productionSrc)).toBe(coverResourceIdentity(originalCoverSrc));
    destinationCoverSrc = destinationCover.productionSrc;
    expect(coverResourceIdentity(destinationCoverSrc)).toBe(coverResourceIdentity(originalCoverSrc));

    await galleryActions.openAlbumTagEditorFromContextMenu(SPLIT_RENAMED_ALBUM);
    await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
    expect((await tagEditorActions.readSummary()).trackFilenames).toEqual(
      [SPLIT_SELECTED_FILENAME],
    );
    await tagEditorActions.close();

    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_RENAMED_ALBUM,
      year: FIXTURE_YEAR,
    });
    await trackModalActions.waitForExactAlbumDetails({
      title: albumDetailsTitle(SPLIT_RENAMED_ALBUM),
      trackTitles: [EXPECTED_SPLIT_TRACK_TITLES[0]],
      displayedTrackNumbers: [1],
    });
    await page.screenshot({
      path: testInfo.outputPath('ftc-tags-009-first-move-destination-details.png'),
      fullPage: true,
    });
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
    expect((await tagEditorActions.readSummary()).trackFilenames).toEqual(
      [SPLIT_SELECTED_FILENAME],
    );
    await page.screenshot({
      path: testInfo.outputPath('ftc-tags-009-first-move-destination-editor.png'),
      fullPage: true,
    });
    await tagEditorActions.close();
    await trackModalActions.close();
  });

  await stepLogger.step('Move a second source track into a distinct destination album', async () => {
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    });
    expect((await trackModalActions.waitForInteractiveSummary()).trackRows).toBe(
      FIXTURE_TRACK_COUNT - 1,
    );
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: FIXTURE_TRACK_COUNT - 1 });
    await tagEditorActions.selectTrackByFilename(SPLIT_SECOND_SELECTED_FILENAME);
    await tagEditorActions.setAlbumName(SPLIT_SECOND_RENAMED_ALBUM);
    const result = await tagEditorActions.applyAndObserveOptimisticState({
      expectedField: 'album',
      expectedValue: SPLIT_SECOND_RENAMED_ALBUM,
      expectedFilename: SPLIT_SECOND_SELECTED_FILENAME,
      readOptimisticState: async (stage) => {
        const visibleState = await galleryActions.readCurrentProductionVisibleAlbumObservation(
          FIXTURE_ARTIST,
          [
            {
              album: SPLIT_ORIGINAL_ALBUM,
              year: FIXTURE_YEAR,
            },
            {
              album: SPLIT_RENAMED_ALBUM,
              year: FIXTURE_YEAR,
            },
            {
              album: SPLIT_SECOND_RENAMED_ALBUM,
              year: FIXTURE_YEAR,
            },
          ],
          { expectedAlbumCount: visibleAlbumCountBeforeSplit + 2 },
        );
        const originalSummary = stage === 'before-edit-response'
          ? await galleryActions.inspectExactAlbumDetailsAfterClosingCurrentModal(
            trackModalActions,
            {
              artist: FIXTURE_ARTIST,
              album: SPLIT_ORIGINAL_ALBUM,
              year: FIXTURE_YEAR,
              title: albumDetailsTitle(SPLIT_ORIGINAL_ALBUM),
              trackTitles: EXPECTED_SPLIT_TRACK_TITLES.slice(2),
            },
          )
          : null;
        return {
          stage,
          ...visibleState,
          originalSummary,
        };
      },
      readCompletedState: (stage) => (
        galleryActions.inspectExactAlbumDetailsAfterClosingCurrentModal(
          trackModalActions,
          {
            artist: FIXTURE_ARTIST,
            album: SPLIT_ORIGINAL_ALBUM,
            year: FIXTURE_YEAR,
            title: albumDetailsTitle(SPLIT_ORIGINAL_ALBUM),
            trackTitles: EXPECTED_SPLIT_TRACK_TITLES.slice(2),
          },
        ).then((summary) => ({ stage, summary }))
      ),
    });
    expect(String(result.payload?.save_task_id || '').trim()).not.toBe('');
    expect(result.completedState).toEqual({
      stage: 'after-save-completion',
      summary: expect.objectContaining({
        title: albumDetailsTitle(SPLIT_ORIGINAL_ALBUM),
        trackRows: FIXTURE_TRACK_COUNT - 2,
      }),
    });
    expect(result.optimisticState.originalSummary).toEqual(expect.objectContaining({
      title: albumDetailsTitle(SPLIT_ORIGINAL_ALBUM),
      trackRows: FIXTURE_TRACK_COUNT - 2,
    }));

    const physicalTags = await readGeneratedMp3AlbumTags({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
    });
    expect(physicalTags).toHaveLength(FIXTURE_TRACK_COUNT);
    expect(
      physicalTags.find((track) => track.filename === SPLIT_SELECTED_FILENAME)?.albumValues,
    ).toEqual([SPLIT_RENAMED_ALBUM]);
    expect(
      physicalTags.find(
        (track) => track.filename === SPLIT_SECOND_SELECTED_FILENAME,
      )?.albumValues,
    ).toEqual([SPLIT_SECOND_RENAMED_ALBUM]);
    for (const sibling of physicalTags.filter((track) => ![
      SPLIT_SELECTED_FILENAME,
      SPLIT_SECOND_SELECTED_FILENAME,
    ].includes(track.filename))) {
      expect(sibling.albumValues).toEqual([SPLIT_ORIGINAL_ALBUM]);
    }

  });

  await stepLogger.step('Verify both one-track destination albums and their cover authority', async () => {
    const sourceCover = await galleryActions.waitForAlbumCoverReadyUnderHeading(
      FIXTURE_ARTIST,
      SPLIT_ORIGINAL_ALBUM,
    );
    const destinationCover = await galleryActions.waitForAlbumCoverReadyUnderHeading(
      FIXTURE_ARTIST,
      SPLIT_RENAMED_ALBUM,
    );
    const secondDestinationCover = await galleryActions.waitForAlbumCoverReadyUnderHeading(
      FIXTURE_ARTIST,
      SPLIT_SECOND_RENAMED_ALBUM,
    );
    expect(coverResourceIdentity(sourceCover.productionSrc)).toBe(coverResourceIdentity(originalCoverSrc));
    expect(coverResourceIdentity(destinationCover.productionSrc)).toBe(coverResourceIdentity(destinationCoverSrc));
    secondDestinationCoverSrc = secondDestinationCover.productionSrc;
    expect(coverResourceIdentity(secondDestinationCoverSrc)).toBe(coverResourceIdentity(originalCoverSrc));

    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_RENAMED_ALBUM,
      year: FIXTURE_YEAR,
    });
    expect((await trackModalActions.waitForInteractiveSummary()).trackRows).toBe(1);
    await trackModalActions.close();
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_SECOND_RENAMED_ALBUM,
      year: FIXTURE_YEAR,
    });
    expect((await trackModalActions.waitForInteractiveSummary()).trackRows).toBe(1);
    await trackModalActions.close();
  });

  await stepLogger.step('Restore the first moved track without duplicating the original album', async () => {
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_RENAMED_ALBUM,
      year: FIXTURE_YEAR,
    });
    expect((await trackModalActions.waitForInteractiveSummary()).trackRows).toBe(1);
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
    await tagEditorActions.selectAllTracks();
    await tagEditorActions.setAlbumName(SPLIT_ORIGINAL_ALBUM);
    const {
      actionResult: result,
      observation: mergeBackMultiplicity,
    } = await galleryActions.observeAlbumCardMultiplicityDuring({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    }, (checkpoint) => tagEditorActions.applyAndObserveOptimisticState({
      expectedField: 'album',
      expectedValue: SPLIT_ORIGINAL_ALBUM,
      expectedFilename: SPLIT_SELECTED_FILENAME,
      readOptimisticState: checkpoint,
      readCompletedState: checkpoint,
    }));
    expect(String(result.payload?.save_task_id || '').trim()).not.toBe('');
    expect(mergeBackMultiplicity.mutationRecordCount).toBeGreaterThan(0);
    expect(mergeBackMultiplicity.maxCount).toBeLessThanOrEqual(1);

    const summary = await trackModalActions.waitForTitle(
      albumDetailsTitle(SPLIT_ORIGINAL_ALBUM),
    );
    expect(summary.trackRows).toBe(FIXTURE_TRACK_COUNT - 1);
    await trackModalActions.close();
    expect(await galleryActions.readAlbumIdentityCardCount({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    })).toBe(1);
    expect(await galleryActions.readAlbumIdentityCardCount({
      artist: FIXTURE_ARTIST,
      album: SPLIT_RENAMED_ALBUM,
      year: FIXTURE_YEAR,
    })).toBe(0);
    expect(await galleryActions.readAlbumIdentityCardCount({
      artist: FIXTURE_ARTIST,
      album: SPLIT_SECOND_RENAMED_ALBUM,
      year: FIXTURE_YEAR,
    })).toBe(1);
    expect(mergeBackMultiplicity.finalCount).toBe(1);
    expect(coverResourceIdentity((
      await galleryActions.waitForAlbumCoverReadyUnderHeading(
        FIXTURE_ARTIST,
        SPLIT_ORIGINAL_ALBUM,
      )
    ).productionSrc)).toBe(coverResourceIdentity(originalCoverSrc));
    await galleryActions.waitForAlbumHidden(SPLIT_RENAMED_ALBUM);

    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    });
    await trackModalActions.waitForExactAlbumDetails({
      title: albumDetailsTitle(SPLIT_ORIGINAL_ALBUM),
      trackTitles: [EXPECTED_SPLIT_TRACK_TITLES[0], ...EXPECTED_SPLIT_TRACK_TITLES.slice(2)],
    });
    await trackModalActions.close();
  });

  await stepLogger.step('Restore the second moved track without duplicating the original album', async () => {
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_SECOND_RENAMED_ALBUM,
      year: FIXTURE_YEAR,
    });
    expect((await trackModalActions.waitForInteractiveSummary()).trackRows).toBe(1);
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
    await tagEditorActions.selectAllTracks();
    await tagEditorActions.setAlbumName(SPLIT_ORIGINAL_ALBUM);
    const {
      actionResult: result,
      observation: mergeBackMultiplicity,
    } = await galleryActions.observeAlbumCardMultiplicityDuring({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    }, (checkpoint) => tagEditorActions.applyAndObserveOptimisticState({
      expectedField: 'album',
      expectedValue: SPLIT_ORIGINAL_ALBUM,
      expectedFilename: SPLIT_SECOND_SELECTED_FILENAME,
      readOptimisticState: checkpoint,
      readCompletedState: checkpoint,
    }));
    expect(String(result.payload?.save_task_id || '').trim()).not.toBe('');
    expect(mergeBackMultiplicity.mutationRecordCount).toBeGreaterThan(0);
    expect(mergeBackMultiplicity.maxCount).toBeLessThanOrEqual(1);

    const summary = await trackModalActions.waitForTitle(
      albumDetailsTitle(SPLIT_ORIGINAL_ALBUM),
    );
    expect(summary.trackRows).toBe(FIXTURE_TRACK_COUNT);
    await trackModalActions.close();
    expect(await galleryActions.readAlbumIdentityCardCount({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    })).toBe(1);
    expect(await galleryActions.readAlbumIdentityCardCount({
      artist: FIXTURE_ARTIST,
      album: SPLIT_SECOND_RENAMED_ALBUM,
      year: FIXTURE_YEAR,
    })).toBe(0);
    expect(mergeBackMultiplicity.finalCount).toBe(1);
    expect(coverResourceIdentity((
      await galleryActions.waitForAlbumCoverReadyUnderHeading(
        FIXTURE_ARTIST,
        SPLIT_ORIGINAL_ALBUM,
      )
    ).productionSrc)).toBe(coverResourceIdentity(originalCoverSrc));
    await galleryActions.waitForAlbumHidden(SPLIT_SECOND_RENAMED_ALBUM);

    const physicalTags = await readGeneratedMp3AlbumTags({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
    });
    expect(physicalTags).toHaveLength(FIXTURE_TRACK_COUNT);
    for (const track of physicalTags) {
      expect(track.albumValues).toEqual([SPLIT_ORIGINAL_ALBUM]);
    }
    await page.screenshot({
      path: testInfo.outputPath('restored-single-album-card.png'),
      fullPage: true,
    });
  });

  await stepLogger.step('Verify both independent merges from a fresh browser context', async () => {
    const freshSession = await freshBrowserSession.create();
    await freshSession.galleryActions.goto(ARTIST_VIEW_URL);
    await freshSession.galleryActions.waitForGalleryReady();
    const freshSourceCover = await freshSession.galleryActions.waitForAlbumCoverReadyUnderHeading(
      FIXTURE_ARTIST,
      SPLIT_ORIGINAL_ALBUM,
    );
    expect(coverResourceIdentity(freshSourceCover.productionSrc)).toBe(coverResourceIdentity(originalCoverSrc));
    await freshSession.galleryActions.waitForAlbumHidden(SPLIT_RENAMED_ALBUM);
    await freshSession.galleryActions.waitForAlbumHidden(SPLIT_SECOND_RENAMED_ALBUM);
    await freshSession.galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    });
    expect(
      (await freshSession.trackModalActions.waitForInteractiveSummary()).trackRows,
    ).toBe(FIXTURE_TRACK_COUNT);
    await freshSession.page.screenshot({
      path: testInfo.outputPath('restored-album-details.png'),
      fullPage: true,
    });
  });
});

// A save from an editor opened before a track moved writes the files still
// in the album and leaves the moved file untouched; when every edited file moved, nothing is written.
test('FTC-TAGS-071 Edit Tags writes only the files still in the album', { tag: '@area:tag-edit' }, async ({
  freshBrowserSession,
  galleryActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(240_000);
  const savedGenre = 'Saved Only In Album';
  const refusedGenre = 'Never Written';
  // The split fixture's files, "01 - Split Track 1.mp3" … "18 - Split Track 18.mp3"; 01 moves.
  const keptFilenames = Array.from({ length: FIXTURE_TRACK_COUNT - 1 }, (_value, index) => (
    `${String(index + 2).padStart(2, '0')} - Split Track ${index + 2}.mp3`));
  const snapshotsByFilename = async () => new Map((await readGeneratedMp3TagSnapshots({
    artist: FIXTURE_ARTIST,
    album: SPLIT_ORIGINAL_ALBUM,
  })).map((snapshot) => [snapshot.filename, snapshot.frames]));
  const openSourceEditorOffline = async (session) => {
    await session.galleryActions.goto(ARTIST_VIEW_URL);
    await session.galleryActions.waitForGalleryReady();
    await session.galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST, album: SPLIT_ORIGINAL_ALBUM, year: FIXTURE_YEAR,
    });
    expect((await session.trackModalActions.waitForInteractiveSummary()).trackRows).toBe(FIXTURE_TRACK_COUNT);
    await session.trackModalActions.openTagEditor();
    await session.tagEditorActions.waitForOpen({ expectedTrackCount: FIXTURE_TRACK_COUNT });
    // Status polling would otherwise refresh this client once the move lands.
    await session.context.setOffline(true);
  };

  const partialSession = await freshBrowserSession.create();
  const allMovedSession = await freshBrowserSession.create();
  await stepLogger.step('Open Edit Tags on all 18 tracks in two clients before any move', async () => {
    await openSourceEditorOffline(partialSession);
    await openSourceEditorOffline(allMovedSession);
  });

  let beforeSave = null;
  await stepLogger.step('Move one track to another album from a third client and wait for Saved', async () => {
    await galleryActions.goto(ARTIST_VIEW_URL);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST, album: SPLIT_ORIGINAL_ALBUM, year: FIXTURE_YEAR,
    });
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: FIXTURE_TRACK_COUNT });
    await tagEditorActions.selectTrackByFilename(SPLIT_SELECTED_FILENAME);
    await tagEditorActions.setAlbumName(SPLIT_RENAMED_ALBUM);
    await tagEditorActions.applyAndWaitForSavedFiles();
    beforeSave = await snapshotsByFilename();
    expect(beforeSave.get(SPLIT_SELECTED_FILENAME).TALB).toEqual([SPLIT_RENAMED_ALBUM]);
  });

  await stepLogger.step('Save Genre on all 18 from the editor opened before the move', async () => {
    await partialSession.tagEditorActions.selectAllTracks();
    await partialSession.tagEditorActions.setGenre(savedGenre);
    const { payload } = await partialSession.tagEditorActions.applyAndWaitForEditAlert({
      severity: 'warning',
      message: `Saved 17 files. These files are no longer in this album and were not changed: ${SPLIT_SELECTED_FILENAME}. Reopen the album to edit them.`,
      beforeConfirm: () => partialSession.context.setOffline(false),
    });
    expect(payload.ok).toBe(true);
  });

  await stepLogger.step('The 17 tracks still in the album carry the new Genre', async () => {
    const after = await snapshotsByFilename();
    for (const filename of keptFilenames) expect(after.get(filename).TCON).toEqual([savedGenre]);
    await galleryActions.goto(ARTIST_VIEW_URL);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST, album: SPLIT_ORIGINAL_ALBUM, year: FIXTURE_YEAR,
    });
    expect((await trackModalActions.waitForInteractiveSummary()).trackRows).toBe(FIXTURE_TRACK_COUNT - 1);
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: FIXTURE_TRACK_COUNT - 1 });
    await tagEditorActions.selectAllTracks();
    expect((await tagEditorActions.readEditableValues(['genre'])).genre).toBe(savedGenre);
    await tagEditorActions.close();
  });

  await stepLogger.step('The moved track is unchanged, in its new album', async () => {
    expect((await snapshotsByFilename()).get(SPLIT_SELECTED_FILENAME)).toEqual(beforeSave.get(SPLIT_SELECTED_FILENAME));
    await galleryActions.goto(ARTIST_VIEW_URL);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST, album: SPLIT_RENAMED_ALBUM, year: FIXTURE_YEAR,
    });
    expect((await trackModalActions.waitForInteractiveSummary()).trackRows).toBe(1);
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
    const moved = await tagEditorActions.readEditableValues(['album', 'genre']);
    expect(moved.album).toBe(SPLIT_RENAMED_ALBUM);
    expect(moved.genre).not.toBe(savedGenre);
    await tagEditorActions.close();
  });

  await stepLogger.step('A save of only the moved track writes nothing and says so in red', async () => {
    await allMovedSession.tagEditorActions.selectTrackByFilename(SPLIT_SELECTED_FILENAME);
    await allMovedSession.tagEditorActions.setGenre(refusedGenre);
    const { payload, status } = await allMovedSession.tagEditorActions.applyAndWaitForEditAlert({
      severity: 'error',
      message: `These files are no longer in this album, so nothing was changed: ${SPLIT_SELECTED_FILENAME}. Reopen the album to edit them.`,
      beforeConfirm: () => allMovedSession.context.setOffline(false),
    });
    expect(status).toBe(409);
    expect(payload.ok).toBe(false);
    expect((await snapshotsByFilename()).get(SPLIT_SELECTED_FILENAME)).toEqual(beforeSave.get(SPLIT_SELECTED_FILENAME));
  });
});

test('FTC-TAGS-015 / FTC-UTIL-PROBLEMS-012 keeps one stable destination through five selected-track moves and restores', { tag: ['@area:problematic-files', '@runner-exclusive'] }, async ({
  freshBrowserSession,
  galleryActions,
  navigationPanelActions,
  page,
  searchToolbarActions,
  settingsModalAppBarActions,
  stepLogger,
  tagEditorActions,
  testArtifacts,
  trackModalActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}, testInfo) => {
  await page.setViewportSize({ width: 1280, height: 720 });
  const repeatedMoveCount = 5;
  const sourceTrackTitlesAfterFirstMove = EXPECTED_SPLIT_TRACK_TITLES.slice(1);
  const sourceTrackTitlesAfterSecondMove = EXPECTED_SPLIT_TRACK_TITLES.slice(2);
  const destinationTrackTitlesAfterSecondMove = EXPECTED_SPLIT_TRACK_TITLES.slice(0, 2);
  const sourceTrackTitlesAfterRepeatedMoves = EXPECTED_SPLIT_TRACK_TITLES.slice(
    repeatedMoveCount,
  );
  const sourceTrackTitlesAfterFirstRestore = [
    EXPECTED_SPLIT_TRACK_TITLES[0],
    ...EXPECTED_SPLIT_TRACK_TITLES.slice(repeatedMoveCount),
  ];
  const sourceFilenamesAfterFirstMove = Array.from(
    { length: FIXTURE_TRACK_COUNT - 1 },
    (_, index) => `${String(index + 2).padStart(2, '0')} - Split Track ${index + 2}.mp3`,
  );
  const sourceFilenamesAfterRepeatedMoves = sourceFilenamesAfterFirstMove.slice(
    repeatedMoveCount - 1,
  );
  const sourceFilenamesAfterSecondMove = sourceFilenamesAfterFirstMove.slice(1);
  const destinationFilenamesAfterSecondMove = EXPECTED_SPLIT_TRACK_TITLES
    .slice(0, 2)
    .map(
      (title, index) => `${String(index + 1).padStart(2, '0')} - ${title}.mp3`,
    );
  const destinationFilenamesAfterRepeatedMoves = EXPECTED_SPLIT_TRACK_TITLES
    .slice(0, repeatedMoveCount)
    .map(
      (title, index) => `${String(index + 1).padStart(2, '0')} - ${title}.mp3`,
    );
  const sourceFilenamesAfterFirstRestore = [
    destinationFilenamesAfterRepeatedMoves[0],
    ...sourceFilenamesAfterRepeatedMoves,
  ];
  let firstMoveCompletionPromise = null;
  let firstMoveCompletionSettled = false;
  let firstMovePersistenceGate = null;
  const topologyObservations = [];
  const postEditTimings = [];

  const verifyPostEditBrowseAndArtistTree = async (editNumber) => {
    await expect(tagEditorActions.tagEditor.repairAlert).toBeHidden({ timeout: 3500 });
    await trackModalActions.closeIfOpen();

    let searchSubmittedAt = 0;
    await searchToolbarActions.search(NAVIGATION_FIXTURE_ALBUM, {
      submitWithEnter: true,
      recordSubmissionBoundary() {
        searchSubmittedAt = performance.now();
      },
    });
    await searchToolbarActions.waitForQuery(NAVIGATION_FIXTURE_ALBUM);
    const searchReadyMs = performance.now() - searchSubmittedAt;
    expectTimingBudget(
      expect,
      searchReadyMs,
      POST_EDIT_SEARCH_BUDGET,
      `Post-edit ${editNumber} search browse`,
    );
    await galleryActions.waitForSelectedArtistGallery(NAVIGATION_FIXTURE_ARTIST, {
      queryValue: NAVIGATION_FIXTURE_ALBUM,
    });
    await galleryActions.waitForAlbumVisible(NAVIGATION_FIXTURE_ALBUM);
    await galleryActions.clickAlbumDetailsByAlbumName(NAVIGATION_FIXTURE_ALBUM);
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.close();

    await searchToolbarActions.clearSearchWithEnter();
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.clickAllArtists({ expectArtistQueryCleared: true });
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.selectSidebarArtistByName(FIXTURE_ARTIST);
    await navigationPanelActions.waitForSidebarSelection(FIXTURE_ARTIST);
    await galleryActions.waitForAlbumVisibleUnderHeading(
      FIXTURE_ARTIST,
      SPLIT_ORIGINAL_ALBUM,
    );

    const treeGalleryTiming = await galleryActions.startAlbumCardShownTiming(
      NAVIGATION_FIXTURE_ARTIST,
      NAVIGATION_FIXTURE_ALBUM,
    );
    const treeSelectionStartedAt = performance.now();
    await navigationPanelActions.clickVisibleSidebarArtistByName(
      NAVIGATION_FIXTURE_ARTIST,
    );
    await navigationPanelActions.waitForSidebarSelection(NAVIGATION_FIXTURE_ARTIST);
    const treeSelectionMs = performance.now() - treeSelectionStartedAt;
    expectTimingBudget(
      expect,
      treeSelectionMs,
      POST_EDIT_TREE_SELECTION_BUDGET,
      `Post-edit ${editNumber} artist-tree selection`,
    );

    await galleryActions.waitForAlbumVisibleUnderHeading(
      NAVIGATION_FIXTURE_ARTIST,
      NAVIGATION_FIXTURE_ALBUM,
    );
    // From the click to the first frame that shows the card, on the page's clock (owner option 2).
    const treeGalleryReadyMs = await treeGalleryTiming.finish();
    expectTimingBudget(
      expect,
      treeGalleryReadyMs,
      POST_EDIT_TREE_GALLERY_BUDGET,
      `Post-edit ${editNumber} artist-tree gallery`,
    );

    await navigationPanelActions.selectSidebarArtistByName(FIXTURE_ARTIST);
    await navigationPanelActions.waitForSidebarSelection(FIXTURE_ARTIST);
    await galleryActions.waitForAlbumVisibleUnderHeading(
      FIXTURE_ARTIST,
      SPLIT_ORIGINAL_ALBUM,
    );
    postEditTimings.push({ searchReadyMs, treeGalleryReadyMs, treeSelectionMs });
  };

  await stepLogger.step('Open the source album and verify its exact track order', async () => {
    await galleryActions.goto(ARTIST_VIEW_URL);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    });
    await trackModalActions.waitForExactAlbumDetails({
      title: albumDetailsTitle(SPLIT_ORIGINAL_ALBUM),
      trackTitles: EXPECTED_SPLIT_TRACK_TITLES,
      displayedTrackNumbers: Array.from(
        { length: FIXTURE_TRACK_COUNT },
        (_, index) => index + 1,
      ),
    });
    await page.screenshot({
      path: testInfo.outputPath('ftc-tags-015-source-details-initial.png'),
      fullPage: true,
    });
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: FIXTURE_TRACK_COUNT });
    expect((await tagEditorActions.readSummary()).trackFilenames).toEqual(
      EXPECTED_SPLIT_TRACK_TITLES.map(
        (title, index) => `${String(index + 1).padStart(2, '0')} - ${title}.mp3`,
      ),
    );
    await page.screenshot({
      path: testInfo.outputPath('ftc-tags-015-source-editor-initial.png'),
      fullPage: true,
    });
    await tagEditorActions.close();
    await trackModalActions.closeIfOpen();
    await galleryActions.scrollToAlbumUnderHeading(
      FIXTURE_ARTIST,
      SPLIT_ORIGINAL_ALBUM,
      { year: FIXTURE_YEAR },
    );
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    });
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: FIXTURE_TRACK_COUNT });
  });

  try {
    await stepLogger.step('Move the first track into the destination album', async () => {
      firstMovePersistenceGate = await holdStructuralSavePersistence();
      await tagEditorActions.selectTrackByFilename(SPLIT_SELECTED_FILENAME);
      await tagEditorActions.setAlbumName(SPLIT_RENAMED_ALBUM);
      const { observation: firstMoveObservation } =
        await galleryActions.expectStableAlbumTopologyTransitionDuring({
          artist: FIXTURE_ARTIST,
          identities: [
            {
              album: SPLIT_ORIGINAL_ALBUM,
              trackCount: '17 tracks',
              year: FIXTURE_YEAR,
            },
            {
              album: SPLIT_RENAMED_ALBUM,
              trackCount: '1 track',
              year: FIXTURE_YEAR,
            },
          ],
        }, async (checkpoint) => {
          let releaseFirstMoveStartCheckpoint;
          let rejectFirstMoveStartCheckpoint;
          const firstMoveStartCheckpoint = new Promise((resolve, reject) => {
            releaseFirstMoveStartCheckpoint = resolve;
            rejectFirstMoveStartCheckpoint = reject;
          });
          let firstMoveStartState = null;
          firstMoveCompletionPromise = tagEditorActions.applyAndObserveOptimisticState({
            expectedField: 'album',
            expectedValue: SPLIT_RENAMED_ALBUM,
            expectedFilename: SPLIT_SELECTED_FILENAME,
            readOptimisticState: async (stage) => {
              if (stage === 'before-edit-response') {
                firstMoveStartState = await checkpoint(stage, { arm: true });
                releaseFirstMoveStartCheckpoint(firstMoveStartState);
                return firstMoveStartState;
              }
              if (!firstMoveStartState) {
                throw new Error('Expected edit 1 to retain its before-response topology snapshot.');
              }
              return firstMoveStartState;
            },
          });
          void firstMoveCompletionPromise.then(
            () => {
              firstMoveCompletionSettled = true;
            },
            (error) => {
              firstMoveCompletionSettled = true;
              rejectFirstMoveStartCheckpoint(error);
            },
          );
          return firstMoveStartCheckpoint;
        });
      topologyObservations.push({
        transition: 'move-1',
        ...firstMoveObservation,
      });
      await trackModalActions.closeIfOpen();
      expect(await galleryActions.readAlbumIdentityCardCount({
        artist: FIXTURE_ARTIST,
        album: SPLIT_ORIGINAL_ALBUM,
        year: FIXTURE_YEAR,
      })).toBe(1);
      expect(await galleryActions.readAlbumIdentityCardCount({
        artist: FIXTURE_ARTIST,
        album: SPLIT_RENAMED_ALBUM,
        year: FIXTURE_YEAR,
      })).toBe(1);
    });

    await stepLogger.step('Move the second track into the same destination album', async () => {
      await galleryActions.selectAlbumDetailsByIdentity({
        artist: FIXTURE_ARTIST,
        album: SPLIT_ORIGINAL_ALBUM,
        year: FIXTURE_YEAR,
      });
      await trackModalActions.waitForExactAlbumDetails({
        title: albumDetailsTitle(SPLIT_ORIGINAL_ALBUM),
        trackTitles: sourceTrackTitlesAfterFirstMove,
        displayedTrackNumbers: Array.from(
          { length: FIXTURE_TRACK_COUNT - 1 },
          (_, index) => index + 2,
        ),
      });
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: FIXTURE_TRACK_COUNT - 1 });
      expect((await tagEditorActions.readSummary()).trackFilenames).toEqual(
        sourceFilenamesAfterFirstMove,
      );
      await tagEditorActions.selectTrackByFilename(SPLIT_SECOND_SELECTED_FILENAME);
      await tagEditorActions.setAlbumName(SPLIT_RENAMED_ALBUM);
      let firstMoveCompletionSettledBeforeSecondEditResponse = null;
      const { actionResult, observation: secondMoveObservation } =
        await galleryActions.expectStableAlbumTopologyTransitionDuring({
          artist: FIXTURE_ARTIST,
          identities: [
            {
              album: SPLIT_ORIGINAL_ALBUM,
              trackCount: '16 tracks',
              year: FIXTURE_YEAR,
            },
            {
              album: SPLIT_RENAMED_ALBUM,
              trackCount: '2 tracks',
              year: FIXTURE_YEAR,
            },
          ],
        }, async (checkpoint) => {
          const secondMoveResult = await tagEditorActions.applyAndObserveOptimisticState({
            expectedField: 'album',
            expectedValue: SPLIT_RENAMED_ALBUM,
            expectedFilename: SPLIT_SECOND_SELECTED_FILENAME,
            readOptimisticState: async (stage) => {
              const optimisticState = await checkpoint(stage, { arm: true });
              if (stage === 'before-edit-response') {
                firstMoveCompletionSettledBeforeSecondEditResponse = firstMoveCompletionSettled;
                if (!firstMovePersistenceGate) {
                  throw new Error('Expected edit 1 persistence to remain gated before edit 2 settled.');
                }
                await firstMovePersistenceGate.release();
                firstMovePersistenceGate = null;
              }
              return optimisticState;
            },
            readCompletedState: (stage) => checkpoint(stage),
          });
          const firstMoveResult = await firstMoveCompletionPromise;
          return {
            firstMoveResult,
            secondMoveResult,
          };
        });
      expect(
        firstMoveCompletionSettledBeforeSecondEditResponse,
        'Expected edit 2 to claim and render before edit 1 reconciled.',
      ).toBe(false);
      const { firstMoveResult, secondMoveResult: result } = actionResult;
      expect(String(firstMoveResult.payload?.save_task_id || '').trim()).not.toBe('');
      expect(String(result.payload?.save_task_id || '').trim()).not.toBe('');
      topologyObservations.push({
        transition: 'move-2-overlapping-saves',
        ...secondMoveObservation,
      });
      await trackModalActions.closeIfOpen();
      expect(await galleryActions.readAlbumCardSummaryByIdentity({
        artist: FIXTURE_ARTIST,
        album: SPLIT_ORIGINAL_ALBUM,
        year: FIXTURE_YEAR,
      })).toEqual({
        subtitle: FIXTURE_ARTIST,
        trackCount: '16 tracks',
      });
      expect(await galleryActions.readAlbumCardSummaryByIdentity({
        artist: FIXTURE_ARTIST,
        album: SPLIT_RENAMED_ALBUM,
        year: FIXTURE_YEAR,
      })).toEqual({
        subtitle: FIXTURE_ARTIST,
        trackCount: '2 tracks',
      });
      expect(await galleryActions.readAlbumIdentityCardCount({
        artist: FIXTURE_ARTIST,
        album: SPLIT_ORIGINAL_ALBUM,
        year: FIXTURE_YEAR,
      })).toBe(1);
      expect(await galleryActions.readAlbumIdentityCardCount({
        artist: FIXTURE_ARTIST,
        album: SPLIT_RENAMED_ALBUM,
        year: FIXTURE_YEAR,
      })).toBe(1);
    });
  } finally {
    if (firstMovePersistenceGate) {
      await firstMovePersistenceGate.dispose();
      firstMovePersistenceGate = null;
    }
  }

  await stepLogger.step('Prove exact source and destination contents after the overlapping second move', async () => {
    await page.screenshot({
      path: testInfo.outputPath('ftc-tags-015-after-second-move-gallery.png'),
      fullPage: true,
    });
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    });
    await trackModalActions.waitForExactAlbumDetails({
      title: albumDetailsTitle(SPLIT_ORIGINAL_ALBUM),
      trackTitles: sourceTrackTitlesAfterSecondMove,
      displayedTrackNumbers: Array.from(
        { length: FIXTURE_TRACK_COUNT - 2 },
        (_, index) => index + 3,
      ),
    });
    await page.screenshot({
      path: testInfo.outputPath('ftc-tags-015-after-second-move-source-details.png'),
      fullPage: true,
    });
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: FIXTURE_TRACK_COUNT - 2 });
    expect((await tagEditorActions.readSummary()).trackFilenames).toEqual(
      sourceFilenamesAfterSecondMove,
    );
    await page.screenshot({
      path: testInfo.outputPath('ftc-tags-015-after-second-move-source-editor.png'),
      fullPage: true,
    });
    await tagEditorActions.close();
    await trackModalActions.close();

    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_RENAMED_ALBUM,
      year: FIXTURE_YEAR,
    });
    await trackModalActions.waitForExactAlbumDetails({
      title: albumDetailsTitle(SPLIT_RENAMED_ALBUM),
      trackTitles: destinationTrackTitlesAfterSecondMove,
      displayedTrackNumbers: [1, 2],
    });
    await page.screenshot({
      path: testInfo.outputPath('ftc-tags-015-after-second-move-destination-details.png'),
      fullPage: true,
    });
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
    expect((await tagEditorActions.readSummary()).trackFilenames).toEqual(
      destinationFilenamesAfterSecondMove,
    );
    await page.screenshot({
      path: testInfo.outputPath('ftc-tags-015-after-second-move-destination-editor.png'),
      fullPage: true,
    });
    await tagEditorActions.close();
    await trackModalActions.close();
  });

  await stepLogger.step('Browse and open artists after the overlapping edits settle', async () => {
    await verifyPostEditBrowseAndArtistTree(2);
  });

  await stepLogger.step('Verify effective source numbering and the incomplete-order diagnosis', async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
    await utilityProblematicFilesActions.search(SPLIT_ORIGINAL_ALBUM);
    // The list re-renders for the query; selecting before it settles walks the old, scrolled list.
    await utilityProblematicFilesActions.waitForSearchResults(SPLIT_ORIGINAL_ALBUM);
    await utilityProblematicFilesActions.selectAlbumByTitle(SPLIT_ORIGINAL_ALBUM);
    const detail = await utilityProblematicFilesActions.readSelectedDetailSummary();
    expect(detail.title).toBe(SPLIT_ORIGINAL_ALBUM);
    expect([...new Set(detail.problemReasons)]).toEqual([
      'Incomplete track order: Disc 1 missing 1, 2',
    ]);
    await settingsModalAppBarActions.closeSettings();
    await galleryActions.goto(ARTIST_VIEW_URL);
    await galleryActions.waitForGalleryReady();
    await galleryActions.scrollToAlbumUnderHeading(
      FIXTURE_ARTIST,
      SPLIT_ORIGINAL_ALBUM,
      { year: FIXTURE_YEAR },
    );
    await galleryActions.scrollToAlbumUnderHeading(
      FIXTURE_ARTIST,
      SPLIT_RENAMED_ALBUM,
      { year: FIXTURE_YEAR },
    );
  });

  await stepLogger.step('Repeat the same destination move through the owner-reported fifth edit', async () => {
    for (let movedTrackCount = 3; movedTrackCount <= repeatedMoveCount; movedTrackCount += 1) {
      const selectedFilename = destinationFilenamesAfterRepeatedMoves[movedTrackCount - 1];
      const expectedSourceTitles = EXPECTED_SPLIT_TRACK_TITLES.slice(movedTrackCount);
      const expectedSourceFilenames = destinationFilenamesAfterRepeatedMoves
        .slice(movedTrackCount)
        .concat(sourceFilenamesAfterRepeatedMoves);
      const expectedDestinationTitles = EXPECTED_SPLIT_TRACK_TITLES.slice(
        0,
        movedTrackCount,
      );
      const expectedDestinationFilenames = destinationFilenamesAfterRepeatedMoves.slice(
        0,
        movedTrackCount,
      );

      await galleryActions.selectAlbumDetailsByIdentity({
        artist: FIXTURE_ARTIST,
        album: SPLIT_ORIGINAL_ALBUM,
        year: FIXTURE_YEAR,
      });
      await trackModalActions.waitForExactAlbumDetails({
        title: albumDetailsTitle(SPLIT_ORIGINAL_ALBUM),
        trackTitles: EXPECTED_SPLIT_TRACK_TITLES.slice(movedTrackCount - 1),
        displayedTrackNumbers: Array.from(
          { length: FIXTURE_TRACK_COUNT - movedTrackCount + 1 },
          (_, index) => index + movedTrackCount,
        ),
      });
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen({
        expectedTrackCount: FIXTURE_TRACK_COUNT - movedTrackCount + 1,
      });
      await tagEditorActions.selectTrackByFilename(selectedFilename);
      await tagEditorActions.setAlbumName(SPLIT_RENAMED_ALBUM);
      const { result } = await tagEditorActions.observeTaskNotificationLifecycleDuring(
        () => tagEditorActions.applyAndWaitForSavedFiles(),
      );
      expect(String(result.save_task_id || '').trim()).not.toBe('');
      await trackModalActions.closeIfOpen();
      await galleryActions.scrollToAlbumUnderHeading(
        FIXTURE_ARTIST,
        SPLIT_ORIGINAL_ALBUM,
        { year: FIXTURE_YEAR },
      );
      const sourceCardSummary = await galleryActions.readAlbumCardSummaryByIdentity({
        artist: FIXTURE_ARTIST,
        album: SPLIT_ORIGINAL_ALBUM,
        year: FIXTURE_YEAR,
      });
      await galleryActions.scrollToAlbumUnderHeading(
        FIXTURE_ARTIST,
        SPLIT_RENAMED_ALBUM,
        { year: FIXTURE_YEAR },
      );
      const destinationCardSummary = await galleryActions.readAlbumCardSummaryByIdentity({
        artist: FIXTURE_ARTIST,
        album: SPLIT_RENAMED_ALBUM,
        year: FIXTURE_YEAR,
      });
      expect(sourceCardSummary).toEqual({
        subtitle: FIXTURE_ARTIST,
        trackCount: `${FIXTURE_TRACK_COUNT - movedTrackCount} tracks`,
      });
      expect(destinationCardSummary).toEqual({
        subtitle: FIXTURE_ARTIST,
        trackCount: `${movedTrackCount} tracks`,
      });

      await galleryActions.selectAlbumDetailsByIdentity({
        artist: FIXTURE_ARTIST,
        album: SPLIT_ORIGINAL_ALBUM,
        year: FIXTURE_YEAR,
      });
      await trackModalActions.waitForExactAlbumDetails({
        title: albumDetailsTitle(SPLIT_ORIGINAL_ALBUM),
        trackTitles: expectedSourceTitles,
        displayedTrackNumbers: Array.from(
          { length: FIXTURE_TRACK_COUNT - movedTrackCount },
          (_, index) => index + movedTrackCount + 1,
        ),
      });
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen({
        expectedTrackCount: FIXTURE_TRACK_COUNT - movedTrackCount,
      });
      expect((await tagEditorActions.readSummary()).trackFilenames).toEqual(
        expectedSourceFilenames,
      );
      await tagEditorActions.close();
      await trackModalActions.close();

      await galleryActions.selectAlbumDetailsByIdentity({
        artist: FIXTURE_ARTIST,
        album: SPLIT_RENAMED_ALBUM,
        year: FIXTURE_YEAR,
      });
      await trackModalActions.waitForExactAlbumDetails({
        title: albumDetailsTitle(SPLIT_RENAMED_ALBUM),
        trackTitles: expectedDestinationTitles,
      });
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: movedTrackCount });
      expect((await tagEditorActions.readSummary()).trackFilenames).toEqual(
        expectedDestinationFilenames,
      );
      await tagEditorActions.close();
      await trackModalActions.close();

      await verifyPostEditBrowseAndArtistTree(movedTrackCount);
    }
  });

  await stepLogger.step('Reject progressive post-edit search or artist-tree slowdown', async () => {
    expect(postEditTimings).toHaveLength(4);
    for (const metric of ['searchReadyMs', 'treeSelectionMs', 'treeGalleryReadyMs']) {
      const earlyMedianMs = median(postEditTimings.slice(0, 2).map((sample) => sample[metric]));
      const lateMedianMs = median(postEditTimings.slice(-2).map((sample) => sample[metric]));
      expectTimingBudget(
        expect,
        Math.max(0, lateMedianMs - earlyMedianMs),
        POST_EDIT_DEGRADATION_BUDGET,
        `${metric} repeated Edit Tags degradation from ${Math.round(earlyMedianMs)} ms to ${Math.round(lateMedianMs)} ms`,
      );
    }
  });

  await stepLogger.step('Verify exact five-edit source and destination contents', async () => {
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    });
    await trackModalActions.waitForExactAlbumDetails({
      title: albumDetailsTitle(SPLIT_ORIGINAL_ALBUM),
      trackTitles: sourceTrackTitlesAfterRepeatedMoves,
      displayedTrackNumbers: Array.from(
        { length: FIXTURE_TRACK_COUNT - repeatedMoveCount },
        (_, index) => index + repeatedMoveCount + 1,
      ),
    });
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({
      expectedTrackCount: FIXTURE_TRACK_COUNT - repeatedMoveCount,
    });
    expect((await tagEditorActions.readSummary()).trackFilenames).toEqual(
      sourceFilenamesAfterRepeatedMoves,
    );
    await tagEditorActions.close();
    await trackModalActions.close();

    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_RENAMED_ALBUM,
      year: FIXTURE_YEAR,
    });
    await trackModalActions.waitForExactAlbumDetails({
      title: albumDetailsTitle(SPLIT_RENAMED_ALBUM),
      trackTitles: EXPECTED_SPLIT_TRACK_TITLES.slice(0, repeatedMoveCount),
    });
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: repeatedMoveCount });
    expect((await tagEditorActions.readSummary()).trackFilenames).toEqual(
      destinationFilenamesAfterRepeatedMoves,
    );
    await tagEditorActions.close();
    await trackModalActions.close();
  });

  await stepLogger.step('Open a real problematic track after the five structural edits without repeated errors', async () => {
    await page.setViewportSize({ width: 1440, height: 960 });
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(NAVIGATION_FIXTURE_ALBUM, {
      submitWithEnter: true,
    });
    await searchToolbarActions.waitForQuery(NAVIGATION_FIXTURE_ALBUM);
    await galleryActions.waitForAlbumVisibleUnderHeading(
      NAVIGATION_FIXTURE_ARTIST,
      NAVIGATION_FIXTURE_ALBUM,
    );
    await galleryActions.clickAlbumDetailsByAlbumName(NAVIGATION_FIXTURE_ALBUM);
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.expectProblemLinkVisibleForTrack(NAVIGATION_FIXTURE_TRACK);
    const problematicTrackPath = await trackModalActions.readTrackPathByTitle(
      NAVIGATION_FIXTURE_TRACK,
    );
    await trackModalActions.openProblematicFilesForTrack(NAVIGATION_FIXTURE_TRACK);
    await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
    await utilityProblematicFilesActions.waitForSelectedDetailSelection({
      expectedTitle: NAVIGATION_FIXTURE_ALBUM,
    });
    expect(
      await utilityProblematicFilesActions.waitForProblematicTrackInDetailViewport(
        problematicTrackPath,
      ),
    ).toBe(problematicTrackPath);
    expect(await utilityProblematicFilesActions.readErrorToastCount()).toBe(0);

    const detail = await utilityProblematicFilesActions.selectAlbumByTitle(
      NAVIGATION_FIXTURE_ALBUM,
    );
    expect(detail.title).toBe(NAVIGATION_FIXTURE_ALBUM);
    expect(await utilityProblematicFilesActions.readErrorToastCount()).toBe(0);
    await settingsModalAppBarActions.closeSettings();
    await galleryActions.goto(ARTIST_VIEW_URL);
    await galleryActions.waitForGalleryReady();
    await galleryActions.waitForAlbumVisibleUnderHeading(
      FIXTURE_ARTIST,
      SPLIT_ORIGINAL_ALBUM,
    );
    await galleryActions.waitForAlbumVisibleUnderHeading(
      FIXTURE_ARTIST,
      SPLIT_RENAMED_ALBUM,
    );
    await page.setViewportSize({ width: 1280, height: 720 });
  });

  await stepLogger.step('Capture the verified stable gallery, details, and editors', async () => {
    await page.setViewportSize({ width: 1280, height: 960 });
    await galleryActions.scrollToAlbumUnderHeading(
      FIXTURE_ARTIST,
      SPLIT_ORIGINAL_ALBUM,
      { year: FIXTURE_YEAR },
    );
    await galleryActions.scrollToAlbumUnderHeading(
      FIXTURE_ARTIST,
      SPLIT_RENAMED_ALBUM,
      { year: FIXTURE_YEAR },
    );
    await page.screenshot({
      path: testInfo.outputPath('ftc-tags-015-stable-gallery.png'),
      fullPage: true,
    });
    await page.setViewportSize({ width: 1280, height: 720 });
    await galleryActions.scrollToAlbumUnderHeading(
      FIXTURE_ARTIST,
      SPLIT_RENAMED_ALBUM,
      { year: FIXTURE_YEAR },
    );
    expect(await galleryActions.readAlbumIdentityCardCount({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    })).toBe(1);
    expect(await galleryActions.readAlbumIdentityCardCount({
      artist: FIXTURE_ARTIST,
      album: SPLIT_RENAMED_ALBUM,
      year: FIXTURE_YEAR,
    })).toBe(1);
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    });
    await page.screenshot({
      path: testInfo.outputPath('ftc-tags-015-source-details.png'),
      fullPage: true,
    });
    await trackModalActions.openTagEditor();
    await page.screenshot({
      path: testInfo.outputPath('ftc-tags-015-source-editor.png'),
      fullPage: true,
    });
    await tagEditorActions.close();
    await trackModalActions.close();
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_RENAMED_ALBUM,
      year: FIXTURE_YEAR,
    });
    await page.screenshot({
      path: testInfo.outputPath('ftc-tags-015-destination-details.png'),
      fullPage: true,
    });
    await trackModalActions.openTagEditor();
    await page.screenshot({
      path: testInfo.outputPath('ftc-tags-015-destination-editor.png'),
      fullPage: true,
    });
  });

  await stepLogger.step('Restore one track and then merge every remaining track into one source card', async () => {
    await tagEditorActions.selectTrackByFilename(SPLIT_SELECTED_FILENAME);
    await tagEditorActions.setAlbumName(SPLIT_ORIGINAL_ALBUM);
    const { observation: firstRestoreObservation } =
      await galleryActions.expectStableAlbumTopologyTransitionDuring({
      artist: FIXTURE_ARTIST,
      identities: [
        {
          album: SPLIT_ORIGINAL_ALBUM,
          trackCount: '14 tracks',
          year: FIXTURE_YEAR,
        },
        {
          album: SPLIT_RENAMED_ALBUM,
          trackCount: '4 tracks',
          year: FIXTURE_YEAR,
        },
      ],
    }, (checkpoint) => tagEditorActions.applyAndObserveOptimisticState({
      expectedField: 'album',
      expectedValue: SPLIT_ORIGINAL_ALBUM,
      expectedFilename: SPLIT_SELECTED_FILENAME,
      readOptimisticState: (stage) => checkpoint(stage, { arm: true }),
      readCompletedState: (stage) => checkpoint(stage),
    }));
    topologyObservations.push({
      transition: 'restore-1',
      ...firstRestoreObservation,
    });
    await trackModalActions.closeIfOpen();
    await page.screenshot({
      path: testInfo.outputPath('ftc-tags-015-after-first-restore-gallery.png'),
      fullPage: true,
    });
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    });
    await trackModalActions.waitForExactAlbumDetails({
      title: albumDetailsTitle(SPLIT_ORIGINAL_ALBUM),
      trackTitles: sourceTrackTitlesAfterFirstRestore,
      displayedTrackNumbers: [
        1,
        ...Array.from(
          { length: FIXTURE_TRACK_COUNT - repeatedMoveCount },
          (_, index) => index + repeatedMoveCount + 1,
        ),
      ],
    });
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({
      expectedTrackCount: FIXTURE_TRACK_COUNT - repeatedMoveCount + 1,
    });
    expect((await tagEditorActions.readSummary()).trackFilenames).toEqual(
      sourceFilenamesAfterFirstRestore,
    );
    await tagEditorActions.close();
    await trackModalActions.close();
    expect(await galleryActions.readAlbumIdentityCardCount({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    })).toBe(1);
    expect(await galleryActions.readAlbumIdentityCardCount({
      artist: FIXTURE_ARTIST,
      album: SPLIT_RENAMED_ALBUM,
      year: FIXTURE_YEAR,
    })).toBe(1);
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_RENAMED_ALBUM,
      year: FIXTURE_YEAR,
    });
    await trackModalActions.waitForExactAlbumDetails({
      title: albumDetailsTitle(SPLIT_RENAMED_ALBUM),
      trackTitles: EXPECTED_SPLIT_TRACK_TITLES.slice(1, repeatedMoveCount),
    });
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: repeatedMoveCount - 1 });
    expect((await tagEditorActions.readSummary()).trackFilenames).toEqual(
      destinationFilenamesAfterRepeatedMoves.slice(1),
    );
    await tagEditorActions.selectAllTracks();
    await tagEditorActions.setAlbumName(SPLIT_ORIGINAL_ALBUM);
    const { observation: finalRestoreObservation } =
      await galleryActions.expectStableAlbumTopologyTransitionDuring({
      artist: FIXTURE_ARTIST,
      identities: [{
        album: SPLIT_ORIGINAL_ALBUM,
        trackCount: '18 tracks',
        year: FIXTURE_YEAR,
      }],
      absentIdentities: [{
        album: SPLIT_RENAMED_ALBUM,
        year: FIXTURE_YEAR,
      }],
    }, (checkpoint) => tagEditorActions.applyAndObserveOptimisticState({
      expectedField: 'album',
      expectedValue: SPLIT_ORIGINAL_ALBUM,
      expectedFilenames: destinationFilenamesAfterRepeatedMoves.slice(1),
      readOptimisticState: (stage) => checkpoint(stage, { arm: true }),
      readCompletedState: (stage) => checkpoint(stage),
    }));
    topologyObservations.push({
      transition: 'restore-final-merge',
      ...finalRestoreObservation,
    });
    testArtifacts.queueJsonAttachment(
      'ftc-tags-015-topology-observations',
      topologyObservations,
    );
    await trackModalActions.waitForExactAlbumDetails({
      title: albumDetailsTitle(SPLIT_ORIGINAL_ALBUM),
      trackTitles: EXPECTED_SPLIT_TRACK_TITLES,
      displayedTrackNumbers: Array.from(
        { length: FIXTURE_TRACK_COUNT },
        (_, index) => index + 1,
      ),
    });
    await trackModalActions.close();
    await galleryActions.waitForAlbumHidden(SPLIT_RENAMED_ALBUM);
    expect(await galleryActions.readAlbumIdentityCardCount({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    })).toBe(1);
    await settingsModalAppBarActions.openSettings();
    await utilityProblematicFilesActions.waitForReady();
    await utilityProblematicFilesActions.search(SPLIT_RENAMED_ALBUM);
    await utilityProblematicFilesActions.waitForNoSearchResults(SPLIT_RENAMED_ALBUM);
    expect(await utilityProblematicFilesActions.readErrorToastCount()).toBe(0);
    await utilityProblematicFilesActions.search(SPLIT_ORIGINAL_ALBUM);
    await utilityProblematicFilesActions.waitForNoSearchResults(SPLIT_ORIGINAL_ALBUM);
    expect(await utilityProblematicFilesActions.readErrorToastCount()).toBe(0);
    await settingsModalAppBarActions.closeSettings();
    await page.screenshot({
      path: testInfo.outputPath('ftc-tags-015-final-restored-gallery.png'),
      fullPage: true,
    });
  });

  await stepLogger.step('Verify physical tags and fresh-browser restored state', async () => {
    const physicalTags = await readGeneratedMp3AlbumTags({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
    });
    expect(physicalTags).toHaveLength(FIXTURE_TRACK_COUNT);
    for (const track of physicalTags) {
      expect(track.albumValues).toEqual([SPLIT_ORIGINAL_ALBUM]);
    }
    const freshSession = await freshBrowserSession.create();
    await freshSession.galleryActions.goto(ARTIST_VIEW_URL);
    await freshSession.galleryActions.waitForGalleryReady();
    await freshSession.galleryActions.waitForAlbumHidden(SPLIT_RENAMED_ALBUM);
    await freshSession.galleryActions.selectAlbumDetailsByIdentity({
      artist: FIXTURE_ARTIST,
      album: SPLIT_ORIGINAL_ALBUM,
      year: FIXTURE_YEAR,
    });
    await freshSession.trackModalActions.waitForExactAlbumDetails({
      title: albumDetailsTitle(SPLIT_ORIGINAL_ALBUM),
      trackTitles: EXPECTED_SPLIT_TRACK_TITLES,
      displayedTrackNumbers: Array.from(
        { length: FIXTURE_TRACK_COUNT },
        (_, index) => index + 1,
      ),
    });
    await freshSession.page.screenshot({
      path: testInfo.outputPath('ftc-tags-015-final-restored-details.png'),
      fullPage: true,
    });
  });
});

// Owner 2026-12-06: a merge or split "did appear, but later than 2 s". Another open browser on the same artist shows
// a split, then the merge back, within 2 s of the save's answer, with no reload.
const LIVE_UPDATE_BUDGET_MS = 2000;

test('FTC-LIVE-UPDATES-001 a split and a merge saved in one browser show in another open browser on the same artist within 2 s, without a reload', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
  freshBrowserSession,
  galleryActions,
  page,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(150_000);
  const other = await freshBrowserSession.create();
  const otherTab = other.page;
  const otherCards = (album) => other.galleryActions.galleryPage.albumCard.cardByAlbumName(album);
  const otherNavigations = [];
  // Records, in the other browser, when every named card is on screen and every unnamed one is gone.
  const watchOtherTab = (shown, hidden) => other.galleryActions.galleryPage
    .startGalleryCardsSettledTiming({ shown, hidden });
  // The save's answer: the moment the editing browser learns the edit is saved.
  let savedAt = 0;
  page.on('response', (response) => {
    if (response.request().method() === 'POST' && new URL(response.url()).pathname === '/utilities/edit-tags') {
      savedAt = Date.now();
    }
  });
  const saveAlbumName = async (otherTabWatch, albumName, trackFilename, newAlbumName, expectedTrackCount, label) => {
    await galleryActions.selectAlbumDetailsByIdentity({ artist: FIXTURE_ARTIST, album: albumName, year: FIXTURE_YEAR });
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount });
    if (trackFilename) await tagEditorActions.selectTrackByFilename(trackFilename);
    else await tagEditorActions.selectAllTracks();
    await tagEditorActions.setAlbumName(newAlbumName);
    expect((await tagEditorActions.applyAndWaitForSavedFiles()).save_task_status).toBe('completed');
    await expect.poll(() => otherTabWatch.settledAt(), { timeout: 30000 }).toBeGreaterThan(0);
    const elapsed = await otherTabWatch.stop() - savedAt;
    test.info().annotations.push({ type: `live-${label}-update-ms`, description: String(elapsed) });
    await stepLogger.step(`The other browser showed the ${label} ${elapsed} ms after the save answered`, async () => {});
    expect(elapsed, `the other browser showed the ${label} ${elapsed} ms after the save answered`)
      .toBeLessThanOrEqual(LIVE_UPDATE_BUDGET_MS);
    await trackModalActions.closeIfOpen();
  };

  await stepLogger.step('Open the same artist in another browser', async () => {
    await other.galleryActions.goto(ARTIST_VIEW_URL);
    await other.galleryActions.waitForGalleryReady();
    await expect(otherCards(FAILURE_FIXTURE_ALBUM)).toHaveCount(1, { timeout: 30000 });
    otherTab.on('framenavigated', (frame) => {
      if (frame === otherTab.mainFrame()) otherNavigations.push(frame.url());
    });
    await galleryActions.goto(ARTIST_VIEW_URL);
    await galleryActions.waitForGalleryReady();
  });

  await stepLogger.step('Split one track off: the other browser shows both albums within 2 s', async () => {
    const otherTabWatch = await watchOtherTab([FAILURE_FIXTURE_ALBUM, LINEAGE_SPLIT_ALBUM_A], []);
    await saveAlbumName(otherTabWatch, FAILURE_FIXTURE_ALBUM, FAILURE_FIXTURE_TRACK, LINEAGE_SPLIT_ALBUM_A, 2, 'split');
    await expect(otherCards(LINEAGE_SPLIT_ALBUM_A)).toBeVisible();
  });

  await stepLogger.step('Merge it back: the other browser shows one album within 2 s', async () => {
    const otherTabWatch = await watchOtherTab([FAILURE_FIXTURE_ALBUM], [LINEAGE_SPLIT_ALBUM_A]);
    await saveAlbumName(otherTabWatch, LINEAGE_SPLIT_ALBUM_A, null, FAILURE_FIXTURE_ALBUM, 1, 'merge');
    await expect(otherCards(FAILURE_FIXTURE_ALBUM)).toContainText('2 tracks');
    expect(otherNavigations, 'the other browser never reloaded').toEqual([]);
  });
});
