import { expect, test } from '../support/baseFixtures.js';
import { resetLooseTrackStoreToPre0300 } from '../helpers/postgresProjectionFixture.js';

// FTC-LOOSE-SEARCH-001 (owner report, 11-29): an artist whose only music is loose tracks. A search for one of its
// tracks finds it in Loose Tracks and opens it there with its row visible, and the artist's page lists its loose
// tracks, both with the store as built and after a deploy's migration 0300 rebuild of an existing store. The case
// owns its database and media copy.
const ARTIST = 'E2E Rarity Artist';
const ALBUM = 'Two Track Rarity Fixture';
const YEAR = '2026';
const TRACKS = ['Apply Rarity Here', 'Remain Editable'];
const ARTIST_URL = `/?surface=albums&artist=${encodeURIComponent(ARTIST)}`;

async function expectSearchOpensTheLooseTrack(session) {
  const { artistPageSettingsActions, galleryActions, searchToolbarActions } = session;
  await galleryActions.goto('/?surface=albums');
  await galleryActions.waitForGalleryReady();
  await searchToolbarActions.search(TRACKS[0], { submitWithEnter: true });
  await searchToolbarActions.waitForQuery(TRACKS[0]);
  // TEMPORARY DIAGNOSTIC: who closes Loose Tracks after it opens.
  await galleryActions.galleryPage.page.evaluate(() => {
    window.__looseCloses = [];
    const original = window.closeNonAlbumModal;
    window.closeNonAlbumModal = (...args) => {
      window.__looseCloses.push({ at: performance.now(), query: String(window.state?.view?.query || ''), stack: new Error().stack });
      return original(...args);
    };
  });
  // Library-wide Loose Tracks sits under the folded Artist Tree; opening it folds the tree when needed.
  try {
    await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
  } catch (error) {
    const closes = await galleryActions.galleryPage.page.evaluate(() => window.__looseCloses);
    throw new Error(`${error.message}
LOOSE CLOSES: ${JSON.stringify(closes, null, 1)}`);
  }
  const row = artistPageSettingsActions.artistPageSettings.nonAlbumTrackRowByTitle(TRACKS[0]);
  await expect(row).toBeVisible();
  await expect(row).toHaveAttribute('data-track-search-match', 'true');
  await artistPageSettingsActions.closeNonAlbumTracks();
  await expect(artistPageSettingsActions.artistPageSettings.libraryWideNonAlbumTracksButton)
    .toHaveAttribute('data-search-match', 'true');
  await searchToolbarActions.clearSearch({ submitWithEnter: true });
  await searchToolbarActions.waitForQuery('');
}

async function expectTheArtistPageListsItsLooseTracks(session) {
  const { artistPageSettingsActions, galleryActions } = session;
  await galleryActions.goto(ARTIST_URL);
  await galleryActions.waitForGalleryReady();
  await artistPageSettingsActions.openNonAlbumTracks(TRACKS.length);
  for (const title of TRACKS) {
    await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTrackRowByTitle(title)).toBeVisible();
  }
  await artistPageSettingsActions.closeNonAlbumTracks();
}

test('FTC-LOOSE-SEARCH-001 a loose-only artist\'s track opens from search and its page lists its loose tracks, before and after a 0300 store rebuild', { tag: '@area:gallery-search' }, async ({
  artistPageSettingsActions,
  freshBrowserSession,
  galleryActions,
  managedAppLifecycle,
  page,
  searchToolbarActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(240_000);
  const session = { artistPageSettingsActions, galleryActions, searchToolbarActions };

  await stepLogger.step('Make every track of the artist a loose track', async () => {
    await galleryActions.goto(ARTIST_URL);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({ artist: ARTIST, album: ALBUM, year: YEAR });
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: TRACKS.length });
    await tagEditorActions.selectAllTracks();
    await tagEditorActions.setException('Non-album rarity');
    await tagEditorActions.applyAndWaitForSavedFiles({
      savedNotificationDelivery: 'status-page',
      beforeSavedNotification: () => trackModalActions.close(),
      expectNonAlbumRarityWarning: true,
    });
    await galleryActions.expectAlbumAbsentFromSettledGallery({ artist: ARTIST, album: ALBUM, query: '' });
  });

  await stepLogger.step('Search opens the loose track in Loose Tracks with its row visible', async () => {
    await expectSearchOpensTheLooseTrack(session);
  });

  await stepLogger.step('The artist page lists the artist\'s loose tracks', async () => {
    await expectTheArtistPageListsItsLooseTracks(session);
  });

  await stepLogger.step('After a deploy rebuilds the store through migration 0300, both still hold', async () => {
    await page.goto('about:blank');
    await resetLooseTrackStoreToPre0300();
    await managedAppLifecycle.restart();
    const restarted = await freshBrowserSession.create();
    await expectSearchOpensTheLooseTrack(restarted);
    await expectTheArtistPageListsItsLooseTracks(restarted);
  });
});
