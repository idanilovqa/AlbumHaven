import { expect, test } from '../support/baseFixtures.js';
import {
  readGeneratedMp3AlbumTags,
  temporarilyMakeGeneratedMp3Unwritable,
  temporarilyMakeGeneratedMp3Unavailable,
} from '../helpers/physicalTagHelpers.js';
import {
  readGeneratedTrackPostgresState,
  readTagEditIntentStatus,
  stageFilesVerifiedAlbumAndExceptionIntent,
} from '../helpers/tagEditIntentHelpers.js';
import { TIMED_FUNCTIONAL_FAILURE_TRACE } from '../../../scripts/playwright-trace-options.cjs';

test.use({ trace: TIMED_FUNCTIONAL_FAILURE_TRACE });

const RARITY_ARTIST = 'E2E Rarity Artist';
const RARITY_ALBUM = 'Two Track Rarity Fixture';
const RARITY_YEAR = '2026';
const RARITY_TRACK_FILENAME = '01 - Apply Rarity Here.mp3';
const RARITY_TRACK_TITLE = 'Apply Rarity Here';
const SIBLING_TRACK_FILENAME = '02 - Remain Editable.mp3';
const SIBLING_TRACK_TITLE = 'Remain Editable';
const PROBLEMATIC_FILES_RENAME_ALBUM = 'Problematic Files Rename Probe';
const RECOVERED_RARITY_ALBUM = 'Recovered Rarity Album';
const INFERRED_ARTIST = RARITY_ARTIST;
const INFERRED_ALBUM = 'Queued Album Rename Fixture';
const INFERRED_YEAR = '2026';
const INFERRED_TRACK_FILENAME = '02 - Rename Track 2.mp3';
const INFERRED_TRACK_TITLE = 'Rename Track 2';
const INFERRED_TRACK_COUNT = 18;

test('FTC-NON-ALBUM-013 keeps a strongly inferred blank-Album track in Other and Album Details', { tag: '@area:album-details' }, async ({
  appBarActions,
  artistPageSettingsActions,
  galleryActions,
  navigationPanelActions,
  page,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  let albumCleared = false;

  const openAlbum = async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(INFERRED_ARTIST)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.waitForAlbumVisibleUnderHeading(INFERRED_ARTIST, INFERRED_ALBUM);
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: INFERRED_ARTIST,
      album: INFERRED_ALBUM,
      year: INFERRED_YEAR,
    });
    const summary = await trackModalActions.waitForInteractiveSummary();
    expect(summary.trackRows).toBe(INFERRED_TRACK_COUNT);
  };

  const expectDualMembership = async () => {
    await trackModalActions.expectProblemLinkVisibleForTrack(INFERRED_TRACK_TITLE);
    await trackModalActions.close();
    if (await navigationPanelActions.readActiveSidebarArtistName() !== INFERRED_ARTIST) {
      await navigationPanelActions.selectSidebarArtistByName(INFERRED_ARTIST);
    }
    await navigationPanelActions.waitForSidebarSelection(INFERRED_ARTIST);
    await artistPageSettingsActions.openNonAlbumTracks(1);
    await artistPageSettingsActions.expectCompactGroupedNonAlbumTable({
      sections: ['Other'],
      tracks: [{
        title: INFERRED_TRACK_TITLE,
        artist: INFERRED_ARTIST,
        pathSuffix: INFERRED_TRACK_FILENAME,
        number: 1,
        // Owner-approved (2026-11-30): the blank-Album track is problematic, so its row has the "!" slot.
        problematic: true,
      }],
    });
    await artistPageSettingsActions.closeNonAlbumTracks();
  };

  try {
    await stepLogger.step('Clear Album on one numbered track without requiring an Exception', async () => {
      await openAlbum();
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: INFERRED_TRACK_COUNT });
      await tagEditorActions.selectTrackByFilename(INFERRED_TRACK_FILENAME);
      await tagEditorActions.clearAlbumName();
      await tagEditorActions.expectBlankAlbumCanApply();
      // This notice is already visible beside Album Details. Acknowledge it
      // before membership work consumes its normal two-second display lifetime.
      await tagEditorActions.applyAndWaitForSavedFiles({
        savedNotificationDelivery: 'current-view',
        onSaveTaskCompleted: () => { albumCleared = true; },
      });
    });

    await stepLogger.step('Show the track immediately in both Other and its inferred album', async () => {
      const summary = await trackModalActions.waitForInteractiveSummary();
      expect(summary.trackRows).toBe(INFERRED_TRACK_COUNT);
      await expectDualMembership();
    });

    await stepLogger.step('Preserve dual membership after page reload', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await galleryActions.waitForGalleryReady();
      await openAlbum();
      await expectDualMembership();
    });

    await stepLogger.step('Preserve dual membership after a full rescan', async () => {
      await appBarActions.triggerFullRescanAndWait({
        onScanBusy: async () => {
          await artistPageSettingsActions.open();
        },
      });
      await artistPageSettingsActions.expectOpen();
      await openAlbum();
      await expectDualMembership();
    });
  } finally {
    if (albumCleared) {
      await tagEditorActions.dismissTopmostOverlayWithEscape();
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(INFERRED_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      if (await navigationPanelActions.readActiveSidebarArtistName() !== INFERRED_ARTIST) {
        await navigationPanelActions.selectSidebarArtistByName(INFERRED_ARTIST);
      }
      await navigationPanelActions.waitForSidebarSelection(INFERRED_ARTIST);
      await artistPageSettingsActions.openNonAlbumTracks(1);
      await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
      await tagEditorActions.selectTrackByFilename(INFERRED_TRACK_FILENAME);
      await tagEditorActions.setAlbumName(INFERRED_ALBUM);
      await tagEditorActions.applyAndWaitForSavedFiles({ savedNotificationDelivery: 'status-page' });
    }
  }
});

test('FTC-TAGS-005 keeps a failed physical tag write visible and records it in Log History', { tag: '@area:tag-edit' }, async ({
  appBarActions,
  galleryActions,
  searchToolbarActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
  utilityLogHistoryActions,
}) => {
  let failure;
  await stepLogger.step('Open the generated rarity track in the production tag editor', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(RARITY_ALBUM, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(RARITY_ALBUM);
    await galleryActions.waitForAlbumVisibleUnderHeading(RARITY_ARTIST, RARITY_ALBUM);
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: RARITY_ARTIST,
      album: RARITY_ALBUM,
      year: RARITY_YEAR,
    });
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
    await tagEditorActions.selectTrackByFilename(RARITY_TRACK_FILENAME);
    await tagEditorActions.setAlbumName('Unwritable Album Probe');
  });

  try {
    await stepLogger.step('Surface a compact top-centered error when the generated MP3 disappears during the write', async () => {
      const unavailableTrack = temporarilyMakeGeneratedMp3Unavailable({
        artist: RARITY_ARTIST,
        album: RARITY_ALBUM,
        filename: RARITY_TRACK_FILENAME,
      });
      try {
        // Owner-approved (2026-11-29): a file that can't be written says "Save failed: Read-only files".
        failure = await tagEditorActions.applyAndWaitForFailure({
          expectedErrorPattern: /^Save failed: Read-only files$/u,
        });
      } finally {
        unavailableTrack.restore();
      }
      expect(failure.status).toBe(500);
      expect(failure.payload.failure_stage).toBe('media_write');
      expect(failure.alertText).toBe('Save failed: Read-only files');
      expect(failure.payload.error).toContain(RARITY_TRACK_FILENAME);
      const presentation = await tagEditorActions.readFailureAlertPresentation();
      expect(presentation.alertCenterOffsetPx).toBeLessThanOrEqual(2);
      expect(presentation.alertTopPx).toBeGreaterThanOrEqual(0);
      expect(presentation.alertTopPx).toBeLessThanOrEqual(24);
      expect(presentation.linkText).toBe('View details');
      expect(presentation.alertText).not.toContain(failure.payload.error);
      expect(presentation.whiteSpace).toBe('nowrap');
    });

  await stepLogger.step('Open the exact durable Log History entry and retain its sanitized failure diagnostic', async () => {
    await tagEditorActions.openLogHistoryFromFailure();
    await utilityLogHistoryActions.waitForReady();
    const entryId = await utilityLogHistoryActions.readSelectedEntryId();
    expect(entryId).not.toBe('');
    const stored = await utilityLogHistoryActions.readPersistedEntry(entryId);
    expect(stored.entry).toMatchObject({
      id: entryId,
      action: 'Tag edit failed',
      file_count: 1,
    });
    expect(stored.entry.error).toBeTruthy();
    expect(await utilityLogHistoryActions.readVisibleHistoryText()).toContain(stored.entry.error);
    expect(stored.entry.error).not.toMatch(/[A-Za-z]:[\\/]|\\\\[^\\\s]+\\|\/Users\/|\/home\//u);
    expect(stored.entry).not.toHaveProperty('files');
    expect(stored.entry).not.toHaveProperty('path');
    expect(stored.snapshot).toBeTruthy();
  });
  } finally {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await appBarActions.triggerFullRescanAndWait();
  }
});

test('FTC-TAGS-023 failed tag saves preserve the source modal for a successful retry', { tag: '@area:tag-edit' }, async ({
  galleryActions,
  searchToolbarActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  const destinationAlbum = 'Permission Failure Destination';
  let initialIdentity = '';
  let initialSummary = null;
  let initialTitles = [];

  await stepLogger.step('Open the generated two-track source album', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(RARITY_ALBUM, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(RARITY_ALBUM);
    await galleryActions.waitForAlbumVisibleUnderHeading(RARITY_ARTIST, RARITY_ALBUM);
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: RARITY_ARTIST,
      album: RARITY_ALBUM,
      year: RARITY_YEAR,
    });
    initialSummary = await trackModalActions.waitForInteractiveSummary();
    initialIdentity = await trackModalActions.readAlbumIdentity();
    initialTitles = await trackModalActions.readTrackTitles();
    expect(initialSummary.trackRows).toBe(2);
    expect(initialIdentity).not.toBe('');
    expect(initialTitles).toEqual([RARITY_TRACK_TITLE, SIBLING_TRACK_TITLE]);
  });

  await stepLogger.step('Preserve the hydrated source modal after a failed file write', async () => {
    // Owner-approved (2026-11-29): edits always save once their files are written, so the save fails at its
    // file write (an MP3 the file system refuses to write, which stays in the library for the retry), before
    // anything is kept.
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
    await tagEditorActions.selectTrackByFilename(RARITY_TRACK_FILENAME);
    await tagEditorActions.setAlbumName(destinationAlbum);
    const unwritableTrack = temporarilyMakeGeneratedMp3Unwritable({
      artist: RARITY_ARTIST,
      album: RARITY_ALBUM,
      filename: RARITY_TRACK_FILENAME,
    });
    let failure;
    try {
      failure = await tagEditorActions.applyAndWaitForFailure({
        expectedErrorPattern: /^Save failed: Read-only files$/u,
      });
    } finally {
      unwritableTrack.restore();
    }
    expect(failure.status).toBe(500);
    expect(failure.payload.failure_stage).toBe('media_write');
    expect(String(failure.payload.error || '')).toContain(RARITY_TRACK_FILENAME);
    expect(failure.alertText).not.toContain(RARITY_TRACK_FILENAME);
    await trackModalActions.waitForExactAlbumDetails({
      title: initialSummary.title,
      trackTitles: initialTitles,
    });
    expect(await trackModalActions.readAlbumIdentity()).toBe(initialIdentity);
  });

  let successfulMoveCompleted = false;
  try {
    await stepLogger.step('Retry the same edit and remove only the moved track from the source modal', async () => {
      // The failed write closed the editor over the preserved source modal; the retry opens it there again.
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
      await tagEditorActions.selectTrackByFilename(RARITY_TRACK_FILENAME);
      await tagEditorActions.setAlbumName(destinationAlbum);
      await tagEditorActions.applyAndWaitForSavedFiles({
        onSaveTaskCompleted: () => {
          successfulMoveCompleted = true;
        },
      });
      await trackModalActions.waitForExactAlbumDetails({
        title: initialSummary.title,
        trackTitles: [SIBLING_TRACK_TITLE],
      });
      expect(await trackModalActions.readAlbumIdentity()).toBe(initialIdentity);
    });
  } finally {
    if (successfulMoveCompleted) {
      await stepLogger.step('Restore and verify the generated fixture for the following rarity scenario', async () => {
        await trackModalActions.closeIfOpen();
        await searchToolbarActions.search(destinationAlbum, { submitWithEnter: true });
        await searchToolbarActions.waitForQuery(destinationAlbum);
        await galleryActions.waitForAlbumVisibleUnderHeading(RARITY_ARTIST, destinationAlbum);
        await galleryActions.selectAlbumDetailsByIdentity({
          artist: RARITY_ARTIST,
          album: destinationAlbum,
          year: RARITY_YEAR,
        });
        await trackModalActions.waitForInteractiveSummary();
        await trackModalActions.openTagEditor();
        await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
        await tagEditorActions.selectTrackByFilename(RARITY_TRACK_FILENAME);
        await tagEditorActions.setAlbumName(RARITY_ALBUM);
        await tagEditorActions.applyAndWaitForSavedFiles();
        await trackModalActions.closeIfOpen();
        await searchToolbarActions.search(RARITY_ALBUM, { submitWithEnter: true });
        await searchToolbarActions.waitForQuery(RARITY_ALBUM);
        await galleryActions.waitForAlbumVisibleUnderHeading(RARITY_ARTIST, RARITY_ALBUM);
        await galleryActions.selectAlbumDetailsByIdentity({
          artist: RARITY_ARTIST,
          album: RARITY_ALBUM,
          year: RARITY_YEAR,
        });
        await trackModalActions.waitForExactAlbumDetails({
          title: initialSummary.title,
          trackTitles: initialTitles,
        });
        expect(await trackModalActions.readAlbumIdentity()).toBe(initialIdentity);
      });
    }
  }
});

test('FTC-NON-ALBUM-012 renders exception groups as the approved compact track table', { tag: '@area:album-details' }, async ({
  artistPageSettingsActions,
  galleryActions,
  navigationPanelActions,
  page,
  searchToolbarActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  let exceptionsApplied = false;
  let fixtureRestored = false;

  try {
    await stepLogger.step('Assign the two supported exception groups to generated tracks', async () => {
      // Owner rule (2026-11-29): the exceptions below clear the tracks' Album tags, so a search for the album
      // name would no longer match them; the album is opened from its artist's page instead.
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      await galleryActions.waitForAlbumVisibleUnderHeading(RARITY_ARTIST, RARITY_ALBUM);
      await galleryActions.selectAlbumDetailsByIdentity({
        artist: RARITY_ARTIST,
        album: RARITY_ALBUM,
        year: RARITY_YEAR,
      });
      await trackModalActions.waitForInteractiveSummary();
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
      await tagEditorActions.selectTrackByFilename(RARITY_TRACK_FILENAME);
      await expect(tagEditorActions.tagEditor.exceptionSelect).toHaveValue('');
      await expect(tagEditorActions.tagEditor.exceptionSelect).toHaveAttribute('placeholder', 'None');
      const openedAt = performance.now();
      await tagEditorActions.tagEditor.exceptionSelect.click();
      await expect(tagEditorActions.tagEditor.exceptionMenu).toBeVisible();
      expect(performance.now() - openedAt).toBeLessThanOrEqual(500);
      const closedAt = performance.now();
      await tagEditorActions.tagEditor.exceptionSelect.click();
      await expect(tagEditorActions.tagEditor.exceptionMenu).toBeHidden();
      expect(performance.now() - closedAt).toBeLessThanOrEqual(500);
      // Owner rule (2026-11-29): an exception and a non-empty Album tag never coexist; each exception asks
      // first and clears the track's Album tag, so the album's tracks become loose.
      await tagEditorActions.setException('Non-album rarity', { albumRule: 'confirm' });
      await tagEditorActions.selectTrackByFilename(SIBLING_TRACK_FILENAME);
      await tagEditorActions.setException('Interview', { albumRule: 'confirm' });
      await tagEditorActions.applyAndWaitForSavedFiles({
        savedNotificationDelivery: 'status-page',
        beforeSavedNotification: () => trackModalActions.close(),
      });
      exceptionsApplied = true;
    });

    await stepLogger.step('Inspect the widened grouped compact table and row content', async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      if (await navigationPanelActions.readActiveSidebarArtistName() !== RARITY_ARTIST) {
        await navigationPanelActions.selectSidebarArtistByName(RARITY_ARTIST);
      }
      await navigationPanelActions.waitForSidebarSelection(RARITY_ARTIST);
      // Owner-approved (2026-11-29): an artist's Loose Tracks load from /library/loose-tracks?artist=… (case 64).
      const looseRequests = [];
      const observeLooseTracks = request => {
        const url = new URL(request.url());
        if (url.pathname === '/library/loose-tracks') {
          looseRequests.push(url);
        }
      };
      page.on('request', observeLooseTracks);
      try {
        await page.reload();
        await galleryActions.waitForGalleryReady();
        await navigationPanelActions.waitForSidebarSelection(RARITY_ARTIST);
        await galleryActions.waitForSelectedArtistGallery(RARITY_ARTIST);
        await expect.poll(() => looseRequests.length).toBe(1);
        expect(looseRequests[0].searchParams.get('artist')).toBe(RARITY_ARTIST);
        // No library-wide Loose Tracks read (that one names no artist).
        expect(looseRequests.every((url) => url.searchParams.get('artist') === RARITY_ARTIST)).toBe(true);
        await artistPageSettingsActions.open();
        const nonAlbumAction = artistPageSettingsActions.artistPageSettings.nonAlbumTracksButton;
        await expect(nonAlbumAction).toBeEnabled({ timeout: 1000 });
        await nonAlbumAction.click();
      } finally {
        page.off('request', observeLooseTracks);
      }
      await galleryActions.expectAlbumAbsentFromSettledGallery({
        artist: RARITY_ARTIST, album: RARITY_ALBUM, query: '',
      });
      await artistPageSettingsActions.expectCompactGroupedNonAlbumTable({
        sections: ['Non-album rarity', 'Interviews'],
        tracks: [
          {
            number: 1,
            title: RARITY_TRACK_TITLE,
            artist: RARITY_ARTIST,
            pathSuffix: RARITY_TRACK_FILENAME,
          },
          {
            number: 2,
            title: SIBLING_TRACK_TITLE,
            artist: RARITY_ARTIST,
            pathSuffix: SIBLING_TRACK_FILENAME,
          },
        ],
      });
    });

    await stepLogger.step('Restore both generated exceptions through the shared editor', async () => {
      await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
      await tagEditorActions.selectTrackByFilename(RARITY_TRACK_FILENAME);
      expect((await tagEditorActions.readSummary()).exceptionType).toBe('Non-album rarity');
      await tagEditorActions.selectTrackByFilename(SIBLING_TRACK_FILENAME);
      expect((await tagEditorActions.readSummary()).exceptionType).toBe('Interview');
      // Restoring the Album asks first and removes both exceptions (owner rule).
      await tagEditorActions.selectAllTracks();
      await tagEditorActions.setAlbumName(RARITY_ALBUM, { exceptionRule: 'confirm' });
      await tagEditorActions.applyAndWaitForSavedFiles({
        savedNotificationDelivery: 'status-page',
        onSaveTaskCompleted: () => { fixtureRestored = true; },
      });
      await trackModalActions.closeIfOpen();
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      expect(await galleryActions.selectAlbumDetailsByIdentity({
        artist: RARITY_ARTIST,
        album: RARITY_ALBUM,
        year: RARITY_YEAR,
      })).toEqual({ artist: RARITY_ARTIST, album: RARITY_ALBUM, year: RARITY_YEAR });
      await trackModalActions.waitForInteractiveSummary();
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
      for (const filename of [RARITY_TRACK_FILENAME, SIBLING_TRACK_FILENAME]) {
        await tagEditorActions.selectTrackByFilename(filename);
        await expect(tagEditorActions.tagEditor.exceptionSelect).toHaveValue('');
        await expect(tagEditorActions.tagEditor.exceptionSelect).toHaveAttribute('placeholder', 'None');
      }
      await tagEditorActions.dismissTopmostOverlayWithEscape();
      await trackModalActions.closeIfOpen();
    });
  } finally {
    if (exceptionsApplied && !fixtureRestored) {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      if (await navigationPanelActions.readActiveSidebarArtistName() !== RARITY_ARTIST) {
        await navigationPanelActions.selectSidebarArtistByName(RARITY_ARTIST);
      }
      await navigationPanelActions.waitForSidebarSelection(RARITY_ARTIST);
      await artistPageSettingsActions.openNonAlbumTracks(2);
      await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
      await tagEditorActions.selectAllTracks();
      await tagEditorActions.setAlbumName(RARITY_ALBUM, { exceptionRule: 'confirm' });
      await tagEditorActions.applyAndWaitForSavedFiles({ savedNotificationDelivery: 'status-page' });
    }
  }
});

test('FTC-NON-ALBUM-016 keeps named Custom Collections out of Gallery and in library-wide Loose Tracks', { tag: '@area:tag-edit' }, async ({
  artistPageSettingsActions,
  galleryActions,
  navigationPanelActions,
  page,
  searchToolbarActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  const collectionName = 'Road trip archive';
  let fixtureMutated = false;
  let fixtureRestored = false;

  const restoreFixture = async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
    await galleryActions.waitForGalleryReady();
    await artistPageSettingsActions.openNonAlbumTracks(2);
    await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
    await tagEditorActions.selectAllTracks();
    // Owner rule (2026-11-29): restoring the Album asks first and removes the collection exception.
    await tagEditorActions.setAlbumName(RARITY_ALBUM, { exceptionRule: 'confirm' });
    await tagEditorActions.applyAndWaitForSavedFiles({ savedNotificationDelivery: 'status-page' });
    fixtureRestored = true;
  };

  try {
    await stepLogger.step('Require a name before assigning the whole folder to a Custom Collection', async () => {
      // Owner rule (2026-11-29): the exceptions below clear the tracks' Album tags, so a search for the album
      // name would no longer match them; the album is opened from its artist's page instead.
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      await galleryActions.waitForAlbumVisibleUnderHeading(RARITY_ARTIST, RARITY_ALBUM);
      await galleryActions.selectAlbumDetailsByIdentity({
        artist: RARITY_ARTIST,
        album: RARITY_ALBUM,
        year: RARITY_YEAR,
      });
      await trackModalActions.waitForInteractiveSummary();
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
      await tagEditorActions.selectTrackByFilename(RARITY_TRACK_FILENAME);
      await tagEditorActions.clearAlbumName();
      await tagEditorActions.selectAllTracks();
      // The sibling still has its Album tag: the collection asks first and clears it (owner rule).
      await tagEditorActions.setException('Custom Collection', { albumRule: 'confirm' });
      await tagEditorActions.expectApplyDisabledForMissingCollectionName();
      await tagEditorActions.setCustomCollectionName(collectionName);
      await tagEditorActions.applyAndWaitForSavedFiles({
        savedNotificationDelivery: 'status-page',
        beforeSavedNotification: () => trackModalActions.close(),
      });
      fixtureMutated = true;
    });

    await stepLogger.step('Hide the source album and expose the collection from another artist through the app bar', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await galleryActions.expectAlbumAbsentFromSettledGallery({
        artist: RARITY_ARTIST,
        album: RARITY_ALBUM,
      });

      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(INFERRED_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      await galleryActions.waitForSelectedArtistGallery(INFERRED_ARTIST);
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
      await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTrackRowByTitle(RARITY_TRACK_TITLE)).toHaveCount(1);
      await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTrackRowByTitle(SIBLING_TRACK_TITLE)).toHaveCount(1);
      await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTrackTable).toHaveCount(1);
      await artistPageSettingsActions.expectCollapsibleNonAlbumSection(
        `Custom Collection — ${collectionName}`,
        [RARITY_TRACK_TITLE, SIBLING_TRACK_TITLE],
      );
      // Owner rule (2026-11-29): the collection's tracks left their album (blank Album tags), so they are not
      // album problems; a loose track's Problematic Files slot exists only when it is problematic.
      await expect(
        artistPageSettingsActions.artistPageSettings.problemButtonForNonAlbumTrack(RARITY_TRACK_TITLE),
      ).toHaveCount(0);
    });

    await stepLogger.step('Preserve the app-owned collection metadata after reload', async () => {
      await artistPageSettingsActions.closeNonAlbumTracks();
      await page.reload({ waitUntil: 'domcontentloaded' });
      await galleryActions.waitForGalleryReady();
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
      await artistPageSettingsActions.expectCollapsibleNonAlbumSection(
        `Custom Collection — ${collectionName}`,
        [RARITY_TRACK_TITLE, SIBLING_TRACK_TITLE],
      );
    });

    await stepLogger.step('Find a collection song through the Loose Tracks search indicator', async () => {
      await artistPageSettingsActions.closeNonAlbumTracks();
      await searchToolbarActions.search(RARITY_TRACK_TITLE, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(RARITY_TRACK_TITLE);
      // All Loose Tracks is the Custom Collections tree's row and its search dot rides that tree's view-rail button
      // (the kept view rail, owner 2026-12-06).
      await artistPageSettingsActions.revealLibraryWideNonAlbumTracksButton();
      const button = artistPageSettingsActions.artistPageSettings.libraryWideNonAlbumTracksButton;
      await expect(button).toBeVisible();
      await expect(button).toBeEnabled();
      await expect(artistPageSettingsActions.artistPageSettings.looseTracksSearchDotButton).toHaveAttribute('data-search-match', 'true');
      await expect.poll(() => artistPageSettingsActions.artistPageSettings.readLibraryWideSearchIndicatorWidth()).toBe('6px');
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
      await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTrackRowByTitle(RARITY_TRACK_TITLE)).toBeVisible();
      const matchingRow = artistPageSettingsActions.artistPageSettings.nonAlbumTrackRowByTitle(RARITY_TRACK_TITLE);
      await expect(matchingRow).toHaveAttribute('data-track-search-match', 'true');
      await expect(matchingRow).toHaveClass(/album-track-table__row--search-match/);
      await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTrackRowByTitle(SIBLING_TRACK_TITLE)).toHaveCount(0);
      await artistPageSettingsActions.closeNonAlbumTracks();
      await searchToolbarActions.clearSearch({ submitWithEnter: true });
      await searchToolbarActions.waitForQuery('');
      // A cleared search reloads the library's Artists tree (5b675c653); the dot rides the view-rail button.
      await expect(artistPageSettingsActions.artistPageSettings.looseTracksSearchDotButton).toHaveAttribute('data-search-match', 'false');
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
      await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTrackRowByTitle(RARITY_TRACK_TITLE)).toBeVisible();
      await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTrackRowByTitle(RARITY_TRACK_TITLE)).not.toHaveClass(/album-track-table__row--search-match/);
      await artistPageSettingsActions.closeNonAlbumTracks();
    });

    await stepLogger.step('Clear the exception and restore normal Gallery membership', async () => {
      await restoreFixture();
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      await galleryActions.waitForAlbumVisibleUnderHeading(RARITY_ARTIST, RARITY_ALBUM);
    });
  } finally {
    if (fixtureMutated && !fixtureRestored) {
      await tagEditorActions.dismissTopmostOverlayWithEscape();
      await restoreFixture();
    }
  }
});

test('FTC-NON-ALBUM-011 permits a nonempty Album rename from post-rarity Problematic Files', { tag: '@area:album-details' }, async ({
  artistPageSettingsActions,
  galleryActions,
  navigationPanelActions,
  searchToolbarActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  let rarityConverted = false;
  let fixtureRestored = false;

  try {
    await stepLogger.step('Convert the generated track into the reported post-rarity state', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await searchToolbarActions.search(RARITY_ALBUM, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(RARITY_ALBUM);
      await galleryActions.waitForAlbumVisibleUnderHeading(RARITY_ARTIST, RARITY_ALBUM);
      await galleryActions.selectAlbumDetailsByIdentity({
        artist: RARITY_ARTIST,
        album: RARITY_ALBUM,
        year: RARITY_YEAR,
      });
      await trackModalActions.waitForInteractiveSummary();
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
      await tagEditorActions.selectTrackByFilename(RARITY_TRACK_FILENAME);
      // Owner rule (2026-11-29): the rarity asks first and clears the track's Album tag: the track is loose.
      await tagEditorActions.setException('Non-album rarity', { albumRule: 'confirm' });
      await tagEditorActions.applyAndWaitForSavedFiles({
        savedNotificationDelivery: 'status-page',
        beforeSavedNotification: () => trackModalActions.close(),
      });
      rarityConverted = true;
    });

    // Owner rule (2026-11-29): the rarity made the track loose (blank Album), so it is no longer part of the
    // album's Problematic Files entry; the closest valid scope is Loose Tracks, where post-rarity tracks live.
    await stepLogger.step('Rename the post-rarity loose track through Loose Tracks', async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      await artistPageSettingsActions.openNonAlbumTracks(1);
      await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
      await tagEditorActions.selectTrackByFilename(RARITY_TRACK_FILENAME);
      await tagEditorActions.expectAlbumName('');
      expect((await tagEditorActions.readSummary()).exceptionType).toBe('Non-album rarity');
      // A non-empty Album makes the track that album's: the rename asks first and removes the exception.
      await tagEditorActions.setAlbumName(PROBLEMATIC_FILES_RENAME_ALBUM, { exceptionRule: 'confirm' });
      // Saved from Loose Tracks, the notice is delivered through Status like this spec's other Loose Tracks
      // saves; that delivery also returns to the same library state.
      await tagEditorActions.applyAndWaitForSavedFiles({ savedNotificationDelivery: 'status-page' });
    });

    // The renamed track belongs to its new album (owner rule), so it is read from that album, not Loose Tracks.
    await stepLogger.step('Read the renamed Album from its own album and restore the fixture', async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      await artistPageSettingsActions.expectNoNonAlbumTracks();
      await tagEditorActions.openForAlbum({
        album: PROBLEMATIC_FILES_RENAME_ALBUM,
        artist: RARITY_ARTIST,
        expectedTrackCount: 1,
        galleryActions,
        trackModalActions,
        year: RARITY_YEAR,
      });
      await tagEditorActions.selectTrackByFilename(RARITY_TRACK_FILENAME);
      await tagEditorActions.expectAlbumName(PROBLEMATIC_FILES_RENAME_ALBUM);
      expect((await tagEditorActions.readSummary()).exceptionType).toBe('');
      await tagEditorActions.setAlbumName(RARITY_ALBUM);
      await tagEditorActions.applyAndWaitForSavedFiles({
        savedNotificationDelivery: 'status-page',
        beforeSavedNotification: () => trackModalActions.close(),
      });

      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await searchToolbarActions.search(RARITY_ALBUM, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(RARITY_ALBUM);
      await galleryActions.selectAlbumDetailsByIdentity({
        artist: RARITY_ARTIST,
        album: RARITY_ALBUM,
        year: RARITY_YEAR,
      });
      expect((await trackModalActions.waitForInteractiveSummary()).trackRows).toBe(2);
      fixtureRestored = true;
    });
  } finally {
    if (rarityConverted && !fixtureRestored) {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      if (await navigationPanelActions.readActiveSidebarArtistName() !== RARITY_ARTIST) {
        await navigationPanelActions.selectSidebarArtistByName(RARITY_ARTIST);
      }
      await navigationPanelActions.waitForSidebarSelection(RARITY_ARTIST);
      await artistPageSettingsActions.openNonAlbumTracks(1);
      await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
      await tagEditorActions.selectTrackByFilename(RARITY_TRACK_FILENAME);
      await tagEditorActions.setAlbumName(RARITY_ALBUM, { exceptionRule: 'confirm' });
      await tagEditorActions.applyAndWaitForSavedFiles({ savedNotificationDelivery: 'status-page' });
    }
  }
});

test('FTC-NON-ALBUM-014 clears Album durably and refreshes Problematic Files', { tag: '@area:album-details' }, async ({
  artistPageSettingsActions,
  galleryActions,
  navigationPanelActions,
  page,
  searchToolbarActions,
  settingsModalAppBarActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
  utilityProblematicFilesActions,
}) => {
  let fixtureMutated = false;
  let fixtureRestored = false;

  try {
    // Owner rule (2026-11-29): an exception and a non-empty Album tag never coexist, so the old starting state
    // (a rarity-tagged track still in its album) no longer exists. The album's own Problematic Files entry (its
    // incomplete track order) is the closest valid state: the clear below makes a listed album track loose.
    await stepLogger.step('Open the album in Problematic Files with both tracks listed', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await searchToolbarActions.search(RARITY_ALBUM, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(RARITY_ALBUM);
      await galleryActions.selectAlbumDetailsByIdentity({
        artist: RARITY_ARTIST,
        album: RARITY_ALBUM,
        year: RARITY_YEAR,
      });
      expect((await trackModalActions.waitForInteractiveSummary()).trackRows).toBe(2);
      await trackModalActions.close();

      await settingsModalAppBarActions.openSettings();
      await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
      await utilityProblematicFilesActions.revealListItemByIdentity({ title: RARITY_ALBUM, meta: `${RARITY_ARTIST} · ${RARITY_YEAR}` });
      const sourceItems = await utilityProblematicFilesActions.readVisibleListItems();
      const sourceIndex = sourceItems.findIndex((item) => (
        item.meta === `${RARITY_ARTIST} · ${RARITY_YEAR}` && item.title === RARITY_ALBUM
      ));
      expect(sourceIndex).toBeGreaterThanOrEqual(0);
      await utilityProblematicFilesActions.selectListItemByIndex(sourceIndex);
      await utilityProblematicFilesActions.expectTrackVisibleInDetail(RARITY_TRACK_TITLE);
    });

    await stepLogger.step('Clear Album through Problematic Files and refresh the retained source album', async () => {
      expect((await utilityProblematicFilesActions.readDetectedTrackRows())
        .map((track) => track.filename).sort()).toEqual([
        RARITY_TRACK_FILENAME,
        SIBLING_TRACK_FILENAME,
      ].sort());
      await utilityProblematicFilesActions.openTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
      await tagEditorActions.selectTrackByFilename(RARITY_TRACK_FILENAME);
      expect((await tagEditorActions.readSummary()).exceptionType).toBe('');
      await tagEditorActions.clearAlbumName();
      fixtureMutated = true;
      await tagEditorActions.expectBlankAlbumCanApply();
      await tagEditorActions.applyAndWaitForSavedFiles({
        savedNotificationDelivery: 'status-page',
        beforeSavedNotification: async () => {
          await expect.poll(async () => ({
            detail: await utilityProblematicFilesActions.readSelectedDetailSummary(),
            filenames: (await utilityProblematicFilesActions.readDetectedTrackRows())
              .map((track) => track.filename),
          }), { timeout: 60000 }).toMatchObject({
            detail: { artist: RARITY_ARTIST, title: RARITY_ALBUM },
            filenames: [SIBLING_TRACK_FILENAME],
          });
          await settingsModalAppBarActions.closeSettings({ timeout: 10000 });
        },
      });
      await settingsModalAppBarActions.openSettings();
      await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
      const sourceItem = await utilityProblematicFilesActions.revealListItemByIdentity({
        title: RARITY_ALBUM,
        meta: `${RARITY_ARTIST} · ${RARITY_YEAR}`,
      });
      const sourceItems = await utilityProblematicFilesActions.readVisibleListItems();
      const sourceIndex = sourceItems.findIndex((item) => item.key === sourceItem.key);
      expect(sourceIndex).toBeGreaterThanOrEqual(0);
      await utilityProblematicFilesActions.selectListItemByIndex(sourceIndex);
      await utilityProblematicFilesActions.openTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
      expect((await tagEditorActions.readSummary()).trackFilenames).toEqual([
        SIBLING_TRACK_FILENAME,
      ]);
      await tagEditorActions.close();
      await settingsModalAppBarActions.closeSettings({ timeout: 10000 });
    });

    await stepLogger.step('Persist a blank physical Album tag and expose that blank when reopened', async () => {
      const physicalTags = await readGeneratedMp3AlbumTags({
        artist: RARITY_ARTIST,
        album: RARITY_ALBUM,
      });
      expect(physicalTags.find((item) => item.filename === RARITY_TRACK_FILENAME)?.albumValues).toEqual([]);

      await searchToolbarActions.clearSearch({ submitWithEnter: true });
      await searchToolbarActions.waitForQuery('');
      if (await navigationPanelActions.readActiveSidebarArtistName() !== RARITY_ARTIST) {
        await navigationPanelActions.selectSidebarArtistByName(RARITY_ARTIST);
      }
      await navigationPanelActions.waitForSidebarSelection(RARITY_ARTIST);
      await artistPageSettingsActions.openNonAlbumTracks(1);
      await artistPageSettingsActions.expectCompactGroupedNonAlbumTable({
        sections: ['Other'],
        tracks: [{
          title: RARITY_TRACK_TITLE,
          artist: RARITY_ARTIST,
          pathSuffix: RARITY_TRACK_FILENAME,
          number: 1,
        }],
      });
      await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
      await tagEditorActions.selectTrackByFilename(RARITY_TRACK_FILENAME);
      await tagEditorActions.expectAlbumName('');
      expect((await tagEditorActions.readSummary()).exceptionType).toBe('');
    });

    await stepLogger.step('Restore the generated fixture through the same editor', async () => {
      await tagEditorActions.setAlbumName(RARITY_ALBUM);
      await tagEditorActions.applyAndWaitForSavedFiles({ savedNotificationDelivery: 'status-page' });
      fixtureRestored = true;
    });
  } finally {
    if (fixtureMutated && !fixtureRestored) {
      await tagEditorActions.dismissTopmostOverlayWithEscape();
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      if (await navigationPanelActions.readActiveSidebarArtistName() !== RARITY_ARTIST) {
        await navigationPanelActions.selectSidebarArtistByName(RARITY_ARTIST);
      }
      await navigationPanelActions.waitForSidebarSelection(RARITY_ARTIST);
      await artistPageSettingsActions.openNonAlbumTracks(1);
      await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
      await tagEditorActions.selectTrackByFilename(RARITY_TRACK_FILENAME);
      await tagEditorActions.setAlbumName(RARITY_ALBUM);
      await tagEditorActions.applyAndWaitForSavedFiles({ savedNotificationDelivery: 'status-page' });
    }
  }
});

test('FTC-TAGS-004 and FTC-NON-ALBUM-014 preserve rapid Album and Exception edits across gallery transitions', { tag: '@area:tag-edit' }, async ({
  artistPageSettingsActions,
  galleryActions,
  navigationPanelActions,
  page,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(180000);
  let fixtureMutated = false;
  let fixtureRestored = false;

  // Owner rule (2026-11-29): an exception and a non-empty Album tag never coexist. A rarity clears the Album tag
  // (after its confirm) and an Album removes the rarity (after its confirm); the rapid edits below follow that.
  try {
    await stepLogger.step('Move both generated tracks out of the gallery as non-album rarities', async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      await tagEditorActions.openForAlbum({
        album: RARITY_ALBUM,
        artist: RARITY_ARTIST,
        expectedTrackCount: 2,
        galleryActions,
        trackModalActions,
        year: RARITY_YEAR,
      });
      await tagEditorActions.selectAllTracks();
      await tagEditorActions.setException('Non-album rarity', { albumRule: 'confirm' });
      await tagEditorActions.applyAndWaitForSavedFiles({
        savedNotificationDelivery: 'status-page',
        beforeSavedNotification: () => trackModalActions.close(),
      });
      fixtureMutated = true;
      const blankTags = await readGeneratedMp3AlbumTags({ artist: RARITY_ARTIST, album: RARITY_ALBUM });
      for (const filename of [RARITY_TRACK_FILENAME, SIBLING_TRACK_FILENAME]) {
        expect(blankTags.find((item) => item.filename === filename)?.albumValues).toEqual([]);
      }
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      expect(await galleryActions.readAlbumIdentityCardCount({
        artist: RARITY_ARTIST,
        album: RARITY_ALBUM,
        year: RARITY_YEAR,
      })).toBe(0);
    });

    await stepLogger.step('Reopen the same loose rarity track with its blank Album', async () => {
      await navigationPanelActions.selectSidebarArtistByName(RARITY_ARTIST);
      await navigationPanelActions.waitForSidebarSelection(RARITY_ARTIST);
      await artistPageSettingsActions.openNonAlbumTracks(2);
      await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
      await tagEditorActions.selectTrackByFilename(RARITY_TRACK_FILENAME);
      await tagEditorActions.expectAlbumName('');
      expect((await tagEditorActions.readSummary()).exceptionType).toBe('Non-album rarity');
    });

    await stepLogger.step('Restore one Album without waiting between edits: its rarity is removed', async () => {
      await tagEditorActions.setAlbumName(RARITY_ALBUM, { exceptionRule: 'confirm' });
      await tagEditorActions.applyAndWaitForSavedFiles({ savedNotificationDelivery: 'status-page' });
      await artistPageSettingsActions.openNonAlbumTracks(1);
      await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
      await tagEditorActions.selectTrackByFilename(SIBLING_TRACK_FILENAME);
      await tagEditorActions.expectAlbumName('');
      expect((await tagEditorActions.readSummary()).exceptionType).toBe('Non-album rarity');
      await tagEditorActions.close();
      expect(
        (await readGeneratedMp3AlbumTags({
          artist: RARITY_ARTIST,
          album: RARITY_ALBUM,
        })).find((item) => item.filename === RARITY_TRACK_FILENAME)?.albumValues,
      ).toEqual([RARITY_ALBUM]);
      await page.reload({ waitUntil: 'domcontentloaded' });
      await galleryActions.waitForGalleryReady();
      await galleryActions.waitForAlbumVisibleUnderHeading(RARITY_ARTIST, RARITY_ALBUM);
      await tagEditorActions.openForAlbum({
        album: RARITY_ALBUM,
        artist: RARITY_ARTIST,
        expectedTrackCount: 1,
        galleryActions,
        trackModalActions,
        year: RARITY_YEAR,
      });
      await tagEditorActions.selectTrackByFilename(RARITY_TRACK_FILENAME);
      expect((await tagEditorActions.readSummary()).exceptionType).toBe('');
      await tagEditorActions.close();
      await trackModalActions.close();
    });

    await stepLogger.step('Return the remaining rarity track to its Album and reopen the canonical album', async () => {
      await navigationPanelActions.waitForSidebarSelection(RARITY_ARTIST);
      await artistPageSettingsActions.openNonAlbumTracks(1);
      await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
      await tagEditorActions.selectTrackByFilename(SIBLING_TRACK_FILENAME);
      await tagEditorActions.setAlbumName(RARITY_ALBUM, { exceptionRule: 'confirm' });
      await tagEditorActions.applyAndWaitForSavedFiles({ savedNotificationDelivery: 'status-page' });
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      await galleryActions.waitForAlbumVisibleUnderHeading(RARITY_ARTIST, RARITY_ALBUM);
      expect(await galleryActions.readAlbumIdentityCardCount({
        artist: RARITY_ARTIST,
        album: RARITY_ALBUM,
        year: RARITY_YEAR,
      })).toBe(1);
      await tagEditorActions.openForAlbum({
        album: RARITY_ALBUM,
        artist: RARITY_ARTIST,
        expectedTrackCount: 2,
        galleryActions,
        trackModalActions,
        year: RARITY_YEAR,
      });
      await tagEditorActions.selectAllTracks();
      expect((await tagEditorActions.readSummary()).exceptionType).toBe('');
      await tagEditorActions.close();
    });

    await stepLogger.step('Apply rarity from Album Details and remove its final gallery card', async () => {
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
      await tagEditorActions.selectAllTracks();
      await tagEditorActions.setException('Non-album rarity', { albumRule: 'confirm' });
      await tagEditorActions.applyAndWaitForSavedFiles({
        savedNotificationDelivery: 'status-page',
        beforeSavedNotification: () => trackModalActions.close(),
      });
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      expect(await galleryActions.readAlbumIdentityCardCount({
        artist: RARITY_ARTIST,
        album: RARITY_ALBUM,
        year: RARITY_YEAR,
      })).toBe(0);
    });

    await stepLogger.step('Restore the shared generated fixture through Loose Tracks', async () => {
      await navigationPanelActions.waitForSidebarSelection(RARITY_ARTIST);
      await artistPageSettingsActions.openNonAlbumTracks(2);
      await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
      await tagEditorActions.selectAllTracks();
      await tagEditorActions.setAlbumName(RARITY_ALBUM, { exceptionRule: 'confirm' });
      await tagEditorActions.applyAndWaitForSavedFiles({ savedNotificationDelivery: 'status-page' });
      fixtureRestored = true;
    });
  } finally {
    if (fixtureMutated && !fixtureRestored) {
      await tagEditorActions.dismissTopmostOverlayWithEscape();
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      if (await navigationPanelActions.readActiveSidebarArtistName() !== RARITY_ARTIST) {
        await navigationPanelActions.selectSidebarArtistByName(RARITY_ARTIST);
      }
      await navigationPanelActions.waitForSidebarSelection(RARITY_ARTIST);
      await artistPageSettingsActions.openNonAlbumTracks(2);
      await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
      await tagEditorActions.selectAllTracks();
      await tagEditorActions.setAlbumName(RARITY_ALBUM, { exceptionRule: 'confirm' });
      await tagEditorActions.applyAndWaitForSavedFiles({ savedNotificationDelivery: 'status-page' });
    }
  }
});

test('FTC-NON-ALBUM-010 / FTC-NON-ALBUM-009 / FTC-NON-ALBUM-008 / FTC-NON-ALBUM-007 / FTC-NON-ALBUM-006 / FTC-TAGS-007 / FTC-NON-ALBUM-005 keeps rarity modal transitions and sibling album state canonical', { tag: '@area:tag-edit' }, async ({
  artistPageSettingsActions,
  galleryActions,
  navigationPanelActions,
  page,
  searchToolbarActions,
  settingsModalAppBarActions,
  stepLogger,
  tagEditorActions,
  thirdPartyRequestEvidence,
  trackModalActions,
  utilityProblematicFilesActions,
}) => {
  await stepLogger.step('Open the isolated two-track rarity fixture through the normal gallery', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(RARITY_ALBUM, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(RARITY_ALBUM);
    await galleryActions.waitForAlbumVisibleUnderHeading(RARITY_ARTIST, RARITY_ALBUM);
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: RARITY_ARTIST,
      album: RARITY_ALBUM,
      year: RARITY_YEAR,
    });
    const summary = await trackModalActions.waitForInteractiveSummary();
    expect(summary.trackRows).toBe(2);
    expect((await trackModalActions.readTrackAt(0)).title).toBe(RARITY_TRACK_TITLE);
    expect((await trackModalActions.readTrackAt(1)).title).toBe(SIBLING_TRACK_TITLE);
  });

  await stepLogger.step('Mark only the first generated MP3 as a non-album rarity', async () => {
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
    expect((await tagEditorActions.readSummary()).trackFilenames).toEqual([
      RARITY_TRACK_FILENAME,
      SIBLING_TRACK_FILENAME,
    ]);
    await tagEditorActions.selectTrackByFilename(RARITY_TRACK_FILENAME);
    // Owner rule (2026-11-29): an exception and a non-empty Album tag never coexist. The rarity asks first:
    // Cancel keeps the track as it was, Yes clears its Album tag; setting the Album back would remove the rarity,
    // and Cancel keeps the rarity with its blank Album.
    await tagEditorActions.setException('Non-album rarity', { albumRule: 'cancel' });
    await tagEditorActions.setException('Non-album rarity', { albumRule: 'confirm' });
    await tagEditorActions.expectBlankAlbumCanApply();
    await tagEditorActions.setAlbumName(RARITY_ALBUM, { exceptionRule: 'cancel' });
    await tagEditorActions.expectBlankAlbumCanApply();
    await tagEditorActions.applyAndWaitForSavedFiles();
    const modal = await trackModalActions.waitForInteractiveSummary();
    expect(modal.trackRows).toBe(1);
    expect((await trackModalActions.readTrackAt(0)).title).toBe(SIBLING_TRACK_TITLE);
    await trackModalActions.expectProblemLinkVisibleForTrack(SIBLING_TRACK_TITLE);
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
    const immediateEditor = await tagEditorActions.readSummary();
    expect(immediateEditor.trackFilenames).toEqual([SIBLING_TRACK_FILENAME]);
    expect(immediateEditor.alertText).not.toContain('No tracks to edit');
    await tagEditorActions.close();
  });

  await stepLogger.step('Keep one canonical album card and remove the phantom album state', async () => {
    await trackModalActions.close();
    // Owner-approved (2026-11-29): a search's auto-picked artist hides its Non-album tracks entry, and a save
    // keeps that search auto-picked, so the artist is chosen in the sidebar first.
    await navigationPanelActions.selectSidebarArtistByName(RARITY_ARTIST);
    await navigationPanelActions.waitForSidebarSelection(RARITY_ARTIST);
    await artistPageSettingsActions.openNonAlbumTracks(1);
    expect(await artistPageSettingsActions.readNonAlbumTrackTitles()).toEqual([
      RARITY_TRACK_TITLE,
    ]);
    await artistPageSettingsActions.closeNonAlbumTracks();
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    // The gallery root selects no artist, so the artist is chosen in the sidebar here too (same approval).
    await navigationPanelActions.selectSidebarArtistByName(RARITY_ARTIST);
    await navigationPanelActions.waitForSidebarSelection(RARITY_ARTIST);
    await artistPageSettingsActions.openNonAlbumTracks(1);
    expect(await artistPageSettingsActions.readNonAlbumTrackTitles()).toEqual([
      RARITY_TRACK_TITLE,
    ]);
    await artistPageSettingsActions.closeNonAlbumTracks();
    await searchToolbarActions.search('Neal Morse', { submitWithEnter: true });
    await searchToolbarActions.waitForQuery('Neal Morse');
    await galleryActions.waitForAlbumVisibleUnderHeading('Neal Morse', 'Neal Morse Plays Pink Floyd');
    await artistPageSettingsActions.expectNoNonAlbumTracks();
    await galleryActions.goto('/?surface=albums&artist=Neal%20Morse');
    await galleryActions.waitForGalleryReady();
    await artistPageSettingsActions.expectNoNonAlbumTracks();
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
    await galleryActions.waitForGalleryReady();
    await artistPageSettingsActions.openNonAlbumTracks(1);
    expect(await artistPageSettingsActions.readNonAlbumTrackTitles()).toEqual([
      RARITY_TRACK_TITLE,
    ]);
    await artistPageSettingsActions.closeNonAlbumTracks();
    await settingsModalAppBarActions.openSettings();
    await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
    await utilityProblematicFilesActions.revealListItemByIdentity({ title: RARITY_ALBUM, meta: `${RARITY_ARTIST} · ${RARITY_YEAR}` });
    const problematicItems = await utilityProblematicFilesActions.readVisibleListItems();
    const looseProblemIndex = problematicItems.findIndex((item) => (
      item.meta === `${RARITY_ARTIST} · ${RARITY_YEAR}` && item.title === RARITY_ALBUM
    ));
    expect(looseProblemIndex).toBeGreaterThanOrEqual(0);
    await utilityProblematicFilesActions.selectListItemByIndex(looseProblemIndex);
    // Owner rule (2026-11-29): the rarity track is loose (blank Album), so the album's entry lists its sibling only.
    await utilityProblematicFilesActions.expectTrackVisibleInDetail(SIBLING_TRACK_TITLE);
    expect((await utilityProblematicFilesActions.readDetectedTrackRows()).map((track) => track.filename))
      .toEqual([SIBLING_TRACK_FILENAME]);
    await settingsModalAppBarActions.closeSettings();
    await searchToolbarActions.clearSearch({ submitWithEnter: true });
    await searchToolbarActions.waitForQuery('');
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.selectSidebarArtistByName(RARITY_ARTIST);
    await navigationPanelActions.waitForSidebarSelection(RARITY_ARTIST);
    const albumNames = await galleryActions.readAlbumNamesByHeading(RARITY_ARTIST);
    expect(albumNames.filter((albumName) => albumName === RARITY_ALBUM)).toEqual([RARITY_ALBUM]);
    expect(new Set(albumNames).size).toBe(albumNames.length);
    await artistPageSettingsActions.openNonAlbumTracks(1);
    expect(await artistPageSettingsActions.readNonAlbumTrackTitles()).toEqual([
      RARITY_TRACK_TITLE,
    ]);
    // Owner rule (2026-11-29): the rarity track left its album (blank Album tag), so it is no album problem and
    // its Loose Tracks row has no Problematic Files slot.
    await expect(
      artistPageSettingsActions.artistPageSettings.problemButtonForNonAlbumTrack(RARITY_TRACK_TITLE),
    ).toHaveCount(0);
    await artistPageSettingsActions.expectNonAlbumTracksOpen(1);
    await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
    const looseTrackEditor = await tagEditorActions.readSummary();
    expect(looseTrackEditor.trackFilenames).toEqual([RARITY_TRACK_FILENAME]);
    expect(looseTrackEditor.exceptionType).toBe('Non-album rarity');
    await tagEditorActions.close();
  });

  await stepLogger.step('Reload through the production app and preserve the one-track album', async () => {
    await searchToolbarActions.reloadCurrentView();
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.waitForQuery('');
    await navigationPanelActions.waitForSidebarSelection(RARITY_ARTIST);
    await galleryActions.waitForAlbumVisibleUnderHeading(RARITY_ARTIST, RARITY_ALBUM);
    const albumNames = await galleryActions.readAlbumNamesByHeading(RARITY_ARTIST);
    expect(albumNames.filter((albumName) => albumName === RARITY_ALBUM)).toEqual([RARITY_ALBUM]);
    expect(new Set(albumNames).size).toBe(albumNames.length);
    await artistPageSettingsActions.openNonAlbumTracks(1);
    expect(await artistPageSettingsActions.readNonAlbumTrackTitles()).toEqual([
      RARITY_TRACK_TITLE,
    ]);
    await artistPageSettingsActions.closeNonAlbumTracks();
  });

  await stepLogger.step('Reopen album editing with the remaining sibling track', async () => {
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: RARITY_ARTIST,
      album: RARITY_ALBUM,
      year: RARITY_YEAR,
    });
    const modal = await trackModalActions.waitForInteractiveSummary();
    expect(modal.trackRows).toBe(1);
    expect((await trackModalActions.readTrackAt(0)).title).toBe(SIBLING_TRACK_TITLE);
    await trackModalActions.expectProblemLinkVisibleForTrack(SIBLING_TRACK_TITLE);
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
    const editor = await tagEditorActions.readSummary();
    expect(editor.trackFilenames).toEqual([SIBLING_TRACK_FILENAME]);
    expect(editor.alertText).not.toContain('No tracks to edit');
    expect(thirdPartyRequestEvidence.snapshot()).toEqual([]);
    await tagEditorActions.close();
  });

  await stepLogger.step('Keep the persisted rarity out of album search results', async () => {
    await trackModalActions.close();
    await searchToolbarActions.search(RARITY_TRACK_TITLE, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(RARITY_TRACK_TITLE);
    await galleryActions.waitForAlbumHidden(RARITY_ALBUM);
  });

  await stepLogger.step('Restore the generated rarity fixture for independent following tests', async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
    await galleryActions.waitForGalleryReady();
    if (await navigationPanelActions.readActiveSidebarArtistName() !== RARITY_ARTIST) {
      await navigationPanelActions.selectSidebarArtistByName(RARITY_ARTIST);
    }
    await navigationPanelActions.waitForSidebarSelection(RARITY_ARTIST);
    await artistPageSettingsActions.openNonAlbumTracks(1);
    await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
    await tagEditorActions.selectTrackByFilename(RARITY_TRACK_FILENAME);
    // The rarity cleared the Album tag (owner rule): restoring it removes the rarity.
    await tagEditorActions.setAlbumName(RARITY_ALBUM, { exceptionRule: 'confirm' });
    await tagEditorActions.applyAndWaitForSavedFiles({ savedNotificationDelivery: 'status-page' });
  });
});

test('FTC-TAGS-024 completes a verified Album and Exception intent during app restart', { tag: '@area:tag-edit' }, async ({
  artistPageSettingsActions,
  galleryActions,
  managedAppLifecycle,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(240000);
  let stagedIntent;
  let fixtureRestored = false;

  await stepLogger.step('Stage the exact crash boundary after file verification and before Postgres publication', async () => {
    stagedIntent = await stageFilesVerifiedAlbumAndExceptionIntent({
      artist: RARITY_ARTIST,
      album: RARITY_ALBUM,
      filename: SIBLING_TRACK_FILENAME,
      requestedAlbum: RECOVERED_RARITY_ALBUM,
    });
    expect(await readTagEditIntentStatus(stagedIntent.intentId)).toEqual({
      status: 'files_verified',
      lastError: null,
    });
  });

  try {
    // Owner rule (2026-11-29): a track whose Album tag is non-empty belongs to that album; an exception and a
    // non-empty Album tag never coexist. The verified file carries the Album, so recovery keeps it and clears
    // the exception the intent also asked for.
    await stepLogger.step('Restart the production app and reconcile the intent to one consistent state', async () => {
      await managedAppLifecycle.restart();
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      expect(await readTagEditIntentStatus(stagedIntent.intentId)).toEqual({
        status: 'completed',
        lastError: null,
      });
      expect(await readGeneratedTrackPostgresState(stagedIntent.trackPath)).toEqual({
        album: RECOVERED_RARITY_ALBUM,
        exceptionType: '',
      });
      expect(
        (await readGeneratedMp3AlbumTags({ artist: RARITY_ARTIST, album: RARITY_ALBUM }))
          .find((item) => item.filename === SIBLING_TRACK_FILENAME)?.albumValues,
      ).toEqual([RECOVERED_RARITY_ALBUM]);
      await galleryActions.waitForAlbumVisibleUnderHeading(RARITY_ARTIST, RECOVERED_RARITY_ALBUM);
      expect(await galleryActions.readAlbumIdentityCardCount({
        artist: RARITY_ARTIST,
        album: RECOVERED_RARITY_ALBUM,
        year: RARITY_YEAR,
      })).toBe(1);
    });

    await stepLogger.step('Choosing an exception for a track with an Album tag asks first; Cancel changes nothing', async () => {
      await tagEditorActions.openForAlbum({
        album: RECOVERED_RARITY_ALBUM,
        artist: RARITY_ARTIST,
        expectedTrackCount: 1,
        galleryActions,
        trackModalActions,
        year: RARITY_YEAR,
      });
      await tagEditorActions.selectTrackByFilename(SIBLING_TRACK_FILENAME);
      await tagEditorActions.expectAlbumName(RECOVERED_RARITY_ALBUM);
      await tagEditorActions.setException('Non-album rarity', { albumRule: 'cancel' });
      expect((await tagEditorActions.readSummary()).exceptionType).toBe('');
      await tagEditorActions.expectAlbumName(RECOVERED_RARITY_ALBUM);
    });

    await stepLogger.step('Yes clears the Album tag and sets the exception: the track becomes loose', async () => {
      // The confirm already cleared the Album, so applying has no album to warn about leaving.
      await tagEditorActions.setException('Non-album rarity', { albumRule: 'confirm' });
      await tagEditorActions.applyAndWaitForSavedFiles({
        savedNotificationDelivery: 'status-page',
        beforeSavedNotification: () => trackModalActions.close(),
      });
      expect(await readGeneratedTrackPostgresState(stagedIntent.trackPath)).toEqual({
        album: '',
        exceptionType: 'Non-album rarity',
      });
      expect(
        (await readGeneratedMp3AlbumTags({ artist: RARITY_ARTIST, album: RARITY_ALBUM }))
          .find((item) => item.filename === SIBLING_TRACK_FILENAME)?.albumValues,
      ).toEqual([]);
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      expect(await galleryActions.readAlbumIdentityCardCount({
        artist: RARITY_ARTIST,
        album: RECOVERED_RARITY_ALBUM,
        year: RARITY_YEAR,
      })).toBe(0);
    });

    await stepLogger.step('Setting an Album on the exception track asks first; Cancel restores its blank Album', async () => {
      await artistPageSettingsActions.openNonAlbumTracks(1);
      await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
      await tagEditorActions.selectTrackByFilename(SIBLING_TRACK_FILENAME);
      expect((await tagEditorActions.readSummary()).exceptionType).toBe('Non-album rarity');
      await tagEditorActions.setAlbumName(RARITY_ALBUM, { exceptionRule: 'cancel' });
      await tagEditorActions.expectAlbumName('');
      expect((await tagEditorActions.readSummary()).exceptionType).toBe('Non-album rarity');
    });

    await stepLogger.step('Yes removes the exception: the track belongs to its album again', async () => {
      await tagEditorActions.setAlbumName(RARITY_ALBUM, { exceptionRule: 'confirm' });
      await tagEditorActions.applyAndWaitForSavedFiles({ savedNotificationDelivery: 'status-page' });
      fixtureRestored = true;
      expect(await readGeneratedTrackPostgresState(stagedIntent.trackPath)).toEqual({
        album: RARITY_ALBUM,
        exceptionType: '',
      });
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      await galleryActions.waitForAlbumVisibleUnderHeading(RARITY_ARTIST, RARITY_ALBUM);
      await galleryActions.selectAlbumDetailsByIdentity({
        artist: RARITY_ARTIST,
        album: RARITY_ALBUM,
        year: RARITY_YEAR,
      });
      expect((await trackModalActions.waitForInteractiveSummary()).trackRows).toBe(2);
    });
  } finally {
    if (stagedIntent && !fixtureRestored) {
      // Return the generated track to its album for the following tests, from whichever state a failure left.
      await tagEditorActions.dismissTopmostOverlayWithEscape();
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      const left = await readGeneratedTrackPostgresState(stagedIntent.trackPath);
      if (left.exceptionType) {
        await artistPageSettingsActions.openNonAlbumTracks(1);
        await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
        await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
        await tagEditorActions.selectTrackByFilename(SIBLING_TRACK_FILENAME);
        await tagEditorActions.setAlbumName(RARITY_ALBUM, { exceptionRule: 'confirm' });
        await tagEditorActions.applyAndWaitForSavedFiles({ savedNotificationDelivery: 'status-page' });
      } else if (left.album && left.album !== RARITY_ALBUM) {
        await tagEditorActions.openForAlbum({
          album: left.album, artist: RARITY_ARTIST, expectedTrackCount: 1,
          galleryActions, trackModalActions, year: RARITY_YEAR,
        });
        await tagEditorActions.selectTrackByFilename(SIBLING_TRACK_FILENAME);
        await tagEditorActions.setAlbumName(RARITY_ALBUM);
        await tagEditorActions.applyAndWaitForSavedFiles({
          savedNotificationDelivery: 'status-page',
          beforeSavedNotification: () => trackModalActions.close(),
        });
      }
    }
  }
});
