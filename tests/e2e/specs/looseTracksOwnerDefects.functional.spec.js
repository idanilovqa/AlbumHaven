import path from 'node:path';

import { expect, test } from '../support/baseFixtures.js';
import { createLibraryRootsFixture } from '../helpers/libraryRootsFixture.js';
import { readMp3AlbumTag, writeMp3AlbumTagOutsideApp } from '../helpers/physicalTagHelpers.js';
import { AppBarActions } from '../actions/index.js';
import { AppBar } from '../poms/index.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import {
  DELETED_INTERVIEW,
  INTERVIEW_ALBUM,
  INTERVIEW_TRACKS,
  LIBRARY_WIDE_LOOSE_TRACKS as LIBRARY_WIDE,
  RARITY_ALBUM,
  RARITY_ARTIST,
  RARITY_TRACK,
  RARITY_YEAR,
  deleteSeededLooseTrackFile,
} from '../helpers/looseTracksScenario.js';

// Owner-reported Loose Tracks defects (S6, 2026-11-29) on real loose tracks: the looseTracks fixture scenario
// (tests/ci/fixture-scenarios.json) marks them before the app starts, as Edit Tags would have. The rarity's
// sibling stays in its album, so Problematic Files lists the rarity; the Interviews are a whole album.
const INTERVIEW_TO_PLAY = INTERVIEW_TRACKS[1];
// An artist with albums and no loose tracks (the owner's Начало Века).
const NO_LOOSE_ARTIST = 'Mastodon';
const PROBLEM_TITLE = /^(.+)\. Open this track in Problematic Files$/u;

test.describe('Loose Tracks owner defects on the web', () => {
  test.use({ viewport: { width: 1440, height: 960 } });

  test('FTC-LOOSE-OWNER-001 Non-album tracks is disabled in every frame without loose tracks and enabled with no dot with them', { tag: '@area:gallery-search' }, async ({
    artistPageSettingsActions,
    galleryActions,
    navigationPanelActions,
    stepLogger,
  }) => {
    const { artistPageSettings } = artistPageSettingsActions;
    await stepLogger.step('Fold the Artist Tree so the library-wide Loose Tracks button shows on every page', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await navigationPanelActions.setArtistTreeFolded(true);
      await expect(navigationPanelActions.navigationPanel.layoutPreferenceSync).toHaveAttribute('data-preferences-sync', 'saved');
    });

    await stepLogger.step('SMALL-6: without loose tracks the option is disabled from the first frame it shows', async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(NO_LOOSE_ARTIST)}`);
      const frames = await artistPageSettingsActions.recordLooseTracksFrames(
        () => artistPageSettingsActions.open(),
        async () => {
          await artistPageSettings.waitForArtistNonAlbumAvailabilityHydrated();
          await expect(artistPageSettings.nonAlbumTracksButton).toHaveAttribute('aria-disabled', 'true');
        },
      );
      const shown = frames.filter((frame) => frame.item);
      expect(shown.length, 'the option was recorded while the menu was open').toBeGreaterThan(0);
      expect(shown.filter((frame) => !frame.item.disabled || frame.item.ariaDisabled !== 'true'), JSON.stringify(shown))
        .toEqual([]);
      expect(frames.some((frame) => frame.libraryWide.length), 'the library-wide button was recorded').toBe(true);
      expect(frames.flatMap((frame) => frame.libraryWide).filter((button) => button.disabled), 'SMALL-8').toEqual([]);
      await expect(artistPageSettings.nonAlbumTracksButton).toHaveCSS('cursor', 'not-allowed');
      await expect(artistPageSettings.nonAlbumTracksButton).toHaveCSS('opacity', '0.55');
      await artistPageSettingsActions.expectClickOnDisabledNonAlbumOptionOpensNothing();
    });

    await stepLogger.step('NON-ALBUM-DDT-STATE: with loose tracks the option is enabled in every frame, with no dot', async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      const frames = await artistPageSettingsActions.recordLooseTracksFrames(
        () => artistPageSettingsActions.open(),
        () => artistPageSettings.waitForArtistNonAlbumAvailabilityHydrated(),
      );
      const shown = frames.filter((frame) => frame.item);
      expect(shown.length, 'the option was recorded while the menu was open').toBeGreaterThan(0);
      expect(shown.filter((frame) => frame.item.disabled || frame.item.ariaDisabled !== 'false' || frame.item.dot),
        JSON.stringify(shown)).toEqual([]);
      expect(frames.some((frame) => frame.libraryWide.length), 'the library-wide button was recorded').toBe(true);
      expect(frames.flatMap((frame) => frame.libraryWide).filter((button) => button.disabled), 'SMALL-8').toEqual([]);
    });

    await stepLogger.step('The option opens exactly the artist\'s loose track', async () => {
      await artistPageSettingsActions.openNonAlbumTracksFromOpenMenu(1);
      expect(await artistPageSettingsActions.readNonAlbumTrackTitles()).toEqual([RARITY_TRACK]);
      await expect(artistPageSettings.nonAlbumSubtitle).toHaveText(`1 track · ${RARITY_ARTIST} and family`);
    });
  });

  test('FTC-LOOSE-OWNER-002 library-wide Loose Tracks stays a page on its route with its rows and selected rail button through reload and Back and Forward and an artist round trip', { tag: '@area:gallery-search' }, async ({
    appBarActions,
    artistPageSettingsActions,
    galleryActions,
    navigationPanelActions,
    page,
    stepLogger,
    trackModalActions,
  }) => {
    const { artistPageSettings } = artistPageSettingsActions;
    const navigation = navigationPanelActions.navigationPanel;
    let albumRowHeight = 0;
    let galleryUrl = '';
    await stepLogger.step('Measure an Album Details row of the loose track\'s own album', async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      await galleryActions.selectAlbumDetailsByIdentity({ artist: RARITY_ARTIST, album: RARITY_ALBUM, year: RARITY_YEAR });
      const summary = await trackModalActions.waitForInteractiveSummary();
      expect(summary.trackRows).toBe(1);
      albumRowHeight = (await trackModalActions.readTrackRowGeometryAt(0)).rowHeight;
      await trackModalActions.close();
      galleryUrl = page.url();
    });

    await stepLogger.step('Open Loose Tracks from the side bar: a page with every loose track and no section length', async () => {
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
      await artistPageSettingsActions.expectLibraryWideLooseTracksRoute(LIBRARY_WIDE);
      await navigationPanelActions.expectLooseTracksRailSelected();
    });

    await stepLogger.step('LOOSE-TRACKS-RELOAD: a reload on /loose-tracks shows the rows, not loading rows', async () => {
      await page.reload();
      await artistPageSettingsActions.expectLibraryWideLooseTracksRoute(LIBRARY_WIDE);
      await navigationPanelActions.expectLooseTracksRailSelected();
    });

    await stepLogger.step('NEW-LOOSE-RETURN-01: after an artist from the tree, Loose Tracks shows its rows again', async () => {
      await navigationPanelActions.selectSidebarArtistByName(NO_LOOSE_ARTIST);
      await navigationPanelActions.waitForSidebarSelection(NO_LOOSE_ARTIST);
      await expect(artistPageSettings.nonAlbumTracksModal).toBeHidden();
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
      await artistPageSettingsActions.expectLibraryWideLooseTracksRoute(LIBRARY_WIDE);
      await navigationPanelActions.expectLooseTracksRailSelected();
    });

    await stepLogger.step('NEW-LOGO-01: the desktop logo closes Loose Tracks and leaves no artist or query in the URL', async () => {
      await appBarActions.openLibraryHome();
      await expect(artistPageSettings.nonAlbumTracksModal).toBeHidden();
      await expect.poll(() => {
        const url = new URL(page.url());
        return { looseTracks: url.pathname === '/loose-tracks', artist: url.searchParams.get('artist'), q: url.searchParams.get('q') };
      }).toEqual({ looseTracks: false, artist: null, q: null });
      await expect(navigation.libraryWideLooseTracksSideBarButton).toHaveAttribute('aria-pressed', 'false');
    });

    await stepLogger.step('PERF-LOOSE-URL: Back returns to the gallery it left, Forward to the same Loose Tracks', async () => {
      await galleryActions.goto(galleryUrl);
      await galleryActions.waitForGalleryReady();
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
      await artistPageSettingsActions.expectLibraryWideLooseTracksRoute(LIBRARY_WIDE);
      await page.goBack();
      await expect(artistPageSettings.nonAlbumTracksModal).toBeHidden();
      expect(page.url()).toBe(galleryUrl);
      await expect(navigation.libraryWideLooseTracksSideBarButton).toHaveAttribute('aria-pressed', 'false');
      await page.goForward();
      await artistPageSettingsActions.expectLibraryWideLooseTracksRoute(LIBRARY_WIDE);
      await navigationPanelActions.expectLooseTracksRailSelected();
    });

    await stepLogger.step('UI-038: collapsing a section hides the total length and expanding it shows it again', async () => {
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
      await artistPageSettingsActions.expectLooseTracksPage(LIBRARY_WIDE);
      await expect(artistPageSettings.nonAlbumTrackTotal).toBeVisible();
      await artistPageSettingsActions.toggleNonAlbumSection('Interviews');
      await expect(artistPageSettings.nonAlbumSectionSummaryByTitle('Interviews')).toHaveAttribute('aria-expanded', 'false');
      await expect(artistPageSettings.nonAlbumTrackTotal).toBeHidden();
      await artistPageSettingsActions.toggleNonAlbumSection('Interviews');
      await expect(artistPageSettings.nonAlbumSectionSummaryByTitle('Interviews')).toHaveAttribute('aria-expanded', 'true');
      await expect(artistPageSettings.nonAlbumTrackTotal).toBeVisible();
    });

    await stepLogger.step('BUGFIX-09: with Back, the artist\'s Loose Tracks header keeps the Gallery header lines', async () => {
      await artistPageSettingsActions.closeNonAlbumTracks();
      // The Gallery header with title and summary only (an artist's adds its info button to the title line).
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const gallery = await artistPageSettingsActions.readHeaderGeometry(artistPageSettings.galleryHeader);
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      await artistPageSettingsActions.openNonAlbumTracks(1);
      const loose = await artistPageSettingsActions.readHeaderGeometry(artistPageSettings.nonAlbumPageHeader);
      const label = JSON.stringify({ gallery, loose });
      expect(Math.abs(loose.titleTop - gallery.titleTop), label).toBeLessThanOrEqual(1);
      expect(Math.abs(loose.summaryTop - gallery.summaryTop), label).toBeLessThanOrEqual(1);
      expect(Math.abs(loose.bottomSpace - gallery.bottomSpace), label).toBeLessThanOrEqual(1);
      // Only the leading Back moves the text, and only sideways.
      expect(loose.leadingRight, label).not.toBeNull();
      expect(loose.titleLeft, label).toBeGreaterThanOrEqual(loose.leadingRight);
      await artistPageSettingsActions.closeNonAlbumTracks();
    });

    await stepLogger.step('BUGFIX-08 / LT-ROW-DENSITY: title then "artist • year", rows between Album Details and 50px', async () => {
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
      await artistPageSettingsActions.expectLooseTracksPage(LIBRARY_WIDE);
      await expect(artistPageSettings.nonAlbumTrackSecondaryByTitle(RARITY_TRACK))
        .toHaveText(`${RARITY_ARTIST} • ${RARITY_YEAR}`);
      const loose = await artistPageSettingsActions.readNonAlbumRowGeometry(RARITY_TRACK);
      expect(loose.rowHeight, JSON.stringify({ loose, albumRowHeight })).toBeGreaterThan(albumRowHeight);
      expect(loose.rowHeight, JSON.stringify(loose)).toBeLessThanOrEqual(50);
      expect(loose.gap, JSON.stringify(loose)).toBeGreaterThanOrEqual(1);
      expect(loose.gap, JSON.stringify(loose)).toBeLessThanOrEqual(3);
    });
  });

  test('FTC-LOOSE-OWNER-003 a loose-only search opens Loose Tracks on its highlighted row during a scan and never shows Nothing found', { tag: '@area:gallery-search' }, async ({
    artistPageSettingsActions,
    freshBrowserSession,
    galleryActions,
    navigationPanelActions,
    searchToolbarActions,
    stepLogger,
  }) => {
    test.setTimeout(420000);
    const { artistPageSettings } = artistPageSettingsActions;
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.setArtistTreeFolded(true);
    // Scans start from a second tab, as a background scan would, so this page stays where it is.
    const other = await freshBrowserSession.create();
    await other.page.goto('/?surface=albums');
    const otherAppBar = new AppBarActions(new AppBar(other.page, test.info()));

    await stepLogger.step('SEARCH-DURING-SCAN: the loose track opens highlighted in view, with no Nothing found frame', async () => {
      await otherAppBar.triggerFullRescanAndWaitForBusy();
      const frames = await artistPageSettingsActions.recordLooseTracksFrames(
        () => searchToolbarActions.search(RARITY_TRACK, { submitWithEnter: true }),
        async () => {
          await searchToolbarActions.waitForQuery(RARITY_TRACK);
          await expect(artistPageSettings.nonAlbumTracksModal).toBeVisible();
          await expect(artistPageSettings.nonAlbumTrackRowByTitle(RARITY_TRACK)).toBeInViewport({ ratio: 1 });
        },
      );
      expect(frames.filter((frame) => frame.nothingFound), 'no frame shows Nothing found').toEqual([]);
      const row = artistPageSettings.nonAlbumTrackRowByTitle(RARITY_TRACK);
      await expect(row).toHaveAttribute('data-track-search-match', 'true');
      await expect(row).toHaveClass(/album-track-table__row--search-match/u);
      // UI-LT-RAIL-ACTIVE: opened by a search, the side-bar button is selected too.
      await navigationPanelActions.expectLooseTracksRailSelected();
      await otherAppBar.waitForIncrementalScanComplete({ timeout: 300000 });
    });

    await stepLogger.step('An album search opens no Loose Tracks in any frame', async () => {
      // From the open loose-only search's page: a new search leaves it, and an album match opens nothing again.
      const frames = await artistPageSettingsActions.recordLooseTracksFrames(
        () => searchToolbarActions.search(RARITY_ALBUM, { submitWithEnter: true }),
        async () => {
          await searchToolbarActions.waitForQuery(RARITY_ALBUM);
          await galleryActions.waitForAlbumVisible(RARITY_ALBUM);
        },
      );
      const left = frames.findIndex((frame) => !frame.looseTracksOpen);
      expect(left, 'the new search left Loose Tracks').toBeGreaterThanOrEqual(0);
      expect(frames.slice(left).filter((frame) => frame.looseTracksOpen || frame.nothingFound)).toEqual([]);
    });

    await stepLogger.step('INT-009 / P2-SEARCH-7: leaving an emptied field clears both search dots', async () => {
      await searchToolbarActions.search('Rarity', { submitWithEnter: true });
      await searchToolbarActions.waitForQuery('Rarity');
      await navigationPanelActions.selectSidebarArtistByName(RARITY_ARTIST);
      await navigationPanelActions.waitForSidebarSelection(RARITY_ARTIST);
      await artistPageSettingsActions.revealLibraryWideNonAlbumTracksButton();
      await expect(artistPageSettings.libraryWideNonAlbumTracksButton).toHaveAttribute('data-search-match', 'true');
      await artistPageSettingsActions.open();
      await artistPageSettings.waitForArtistNonAlbumAvailabilityHydrated();
      // NON-ALBUM-DDT-STATE: an artist-scoped option never carries the dot.
      await expect(artistPageSettings.nonAlbumTracksButton).toHaveAttribute('data-search-match', 'false');
      await searchToolbarActions.clearSearchByBlur();
      await expect(artistPageSettings.libraryWideNonAlbumTracksButton).toHaveAttribute('data-search-match', 'false');
      await artistPageSettingsActions.open();
      await expect(artistPageSettings.nonAlbumTracksButton).toHaveAttribute('data-search-match', 'false');
    });
  });

  test('FTC-LOOSE-OWNER-004 only a loose track with a real problem shows the problem mark whose hover names the reason and which opens that entry', { tag: '@area:gallery-search' }, async ({
    artistPageSettingsActions,
    galleryActions,
    stepLogger,
    utilityProblematicFilesActions,
  }) => {
    const { artistPageSettings } = artistPageSettingsActions;
    let reasons = '';
    await stepLogger.step('Only the rarity carries the problem mark, which names its reasons; the Interviews carry none', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
      await artistPageSettingsActions.expectLooseTracksPage(LIBRARY_WIDE);
      // Owner (2026-11-30): exceptions are intended; only the rarity, whose album has a real stated problem, is listed.
      await expect(artistPageSettings.nonAlbumProblemButtons).toHaveCount(1);
      const problem = artistPageSettings.problemButtonForNonAlbumTrack(RARITY_TRACK);
      await problem.hover();
      await expect(problem).toHaveAttribute('title', PROBLEM_TITLE);
      reasons = (await problem.getAttribute('title')).match(PROBLEM_TITLE)[1];
    });

    await stepLogger.step('The mark opens the own Problematic Files entry of the track with the same reasons', async () => {
      await artistPageSettingsActions.openProblematicFilesForNonAlbumTrack(RARITY_TRACK);
      await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
      await utilityProblematicFilesActions.expectTrackVisibleInDetail(RARITY_TRACK);
      const detail = await utilityProblematicFilesActions.readSelectedDetailSummary();
      expect(detail.title).toBe(RARITY_ALBUM);
      expect([...new Set(detail.problemReasons.map((text) => text.trim()))].join(', '), JSON.stringify(detail))
        .toBe(reasons);
      // The Interviews' album has no real problem, so Problematic Files has no entry for it.
      const listed = (await utilityProblematicFilesActions.readCompleteListItems()).map((item) => item.title);
      expect(listed).toContain(RARITY_ALBUM);
      expect(listed).not.toContain(INTERVIEW_ALBUM);
    });
  });

  test('FTC-LOOSE-OWNER-005 Loose Tracks redraws as a page through phone and desktop widths while a loose track plays', { tag: '@area:gallery-search' }, async ({
    artistPageSettingsActions,
    galleryActions,
    globalPlayerActions,
    page,
    playbackEvidence,
    stepLogger,
  }) => {
    const { artistPageSettings } = artistPageSettingsActions;
    const mobileLayout = new MobileLayoutPage(page);
    let playedTo = 0;
    await stepLogger.step('Play a loose track from library-wide Loose Tracks', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
      await artistPageSettingsActions.expectLooseTracksPage(LIBRARY_WIDE);
      const playMark = await playbackEvidence.playbackMark();
      const playedPath = await artistPageSettingsActions.playNonAlbumTrack(INTERVIEW_TO_PLAY);
      await globalPlayerActions.waitForPlaybackState({ paused: false });
      const audio = await playbackEvidence.waitForTrackPlaybackEvidence({ after: playMark, path: playedPath });
      expect(audio.nonZeroSamples).toBeGreaterThan(0);
      expect(audio.renderedFrameDelta).toBeGreaterThan(0);
      playedTo = await globalPlayerActions.waitForDisplayedPlaybackAdvance(0);
    });

    await stepLogger.step('CHAT-11 / COL-08: at phone width the page redraws with its rows, never a dialog', async () => {
      await page.setViewportSize({ width: 390, height: 844 });
      await expect(mobileLayout.pageTitle).toHaveText('Loose Tracks');
      await expect(mobileLayout.pageSummary).toHaveText(`${LIBRARY_WIDE.titles.length} tracks`);
      await artistPageSettingsActions.expectLooseTracksPage(LIBRARY_WIDE);
      await expect(artistPageSettings.nonAlbumTrackRowByTitle(RARITY_TRACK)).toBeInViewport();
      await expect(artistPageSettings.nonAlbumDialog).not.toHaveAttribute('aria-modal', 'true');
      await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: playedTo + 1 });
    });

    await stepLogger.step('UI-12 / BUGFIX-10: #, Track and Length stay whole, File path only in landscape; the count is line two', async () => {
      await artistPageSettingsActions.expectPhoneLooseTrackColumns({ pathShown: false });
      const header = await artistPageSettingsActions.readHeaderGeometry(artistPageSettings.mobilePageHeader);
      expect(header.summaryBelowTitle, JSON.stringify(header)).toBe(true);
      await page.setViewportSize({ width: 844, height: 390 });
      await artistPageSettingsActions.expectLooseTracksPage(LIBRARY_WIDE);
      await artistPageSettingsActions.expectPhoneLooseTrackColumns({ pathShown: true });
      await page.setViewportSize({ width: 390, height: 844 });
      await artistPageSettingsActions.expectPhoneLooseTrackColumns({ pathShown: false });
    });

    await stepLogger.step('FIX-RESPONSIVE-01: back at desktop width it is the page again, still playing', async () => {
      await page.setViewportSize({ width: 1440, height: 960 });
      await artistPageSettingsActions.expectLooseTracksPage(LIBRARY_WIDE);
      await artistPageSettingsActions.expectLooseTracksIsAPageNotADialog();
      await expect(artistPageSettings.nonAlbumTrackRowByTitle(RARITY_TRACK)).toBeInViewport();
      await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: playedTo + 2 });
    });

    await stepLogger.step('SMALL-18: the player art of a loose track opens Loose Tracks again', async () => {
      await artistPageSettingsActions.closeNonAlbumTracks();
      await globalPlayerActions.openCurrentTrackSourceFromArt();
      await artistPageSettingsActions.expectLibraryWideLooseTracksRoute(LIBRARY_WIDE);
      await globalPlayerActions.pauseToReleasePlaybackClaim();
    });
  });

  test('FTC-LOOSE-OWNER-006 a loose track deleted on disk leaves the open Loose Tracks page and its count without a reload', { tag: '@area:gallery-search' }, async ({
    artistPageSettingsActions,
    galleryActions,
    libraryFilesystemWatcherActions,
    page,
    stepLogger,
  }) => {
    test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
    const remaining = {
      titles: LIBRARY_WIDE.titles.filter((title) => title !== DELETED_INTERVIEW.title),
      sections: [LIBRARY_WIDE.sections[0], { ...LIBRARY_WIDE.sections[1], count: LIBRARY_WIDE.sections[1].count - 1 }],
    };
    let revision = 0;
    let documentTimeOrigin = 0;
    await stepLogger.step('Open library-wide Loose Tracks with every seeded loose track', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
      await artistPageSettingsActions.expectLooseTracksPage(LIBRARY_WIDE);
      const status = await libraryFilesystemWatcherActions.readStatus();
      expect(status.scan_in_progress).toBe(false);
      revision = status.inventory_mutation_revision;
      // parity-check: allow-read-only-measurement-evaluate -- a reload would give the page a new time origin
      documentTimeOrigin = await page.evaluate(() => performance.timeOrigin);
    });

    await stepLogger.step('LIB-011: after the watcher sees the deletion the row and its count go, on the same page', async () => {
      deleteSeededLooseTrackFile(DELETED_INTERVIEW);
      await libraryFilesystemWatcherActions.waitForRevisionAfter(revision);
      await artistPageSettingsActions.expectLooseTracksPage(remaining, { timeout: 60000 });
      // parity-check: allow-read-only-measurement-evaluate -- the page was never reloaded
      expect(await page.evaluate(() => performance.timeOrigin)).toBe(documentTimeOrigin);
    });
  });
});

const OWNED_LOOSE_ARTIST = 'Roots Loose Artist';
const OWNED_ALBUM = { album: 'Roots Loose Album', titles: ['Loose Album One', 'Loose Album Two', 'Loose Album Three', 'Loose Album Four'] };
const OWNED_SINGLES = { folder: 'Roots Loose Singles', titles: ['Loose Single One', 'Loose Single Two'] };
const OWNED_COLLECTION = { album: 'Roots Loose Collection Source', titles: ['Collection Song One', 'Collection Song Two'] };
const REPAIRED_ALBUM = 'Roots Loose Repaired Album';
const COLLECTION_NAME = 'Roots Loose Mix';
const ownedFile = (titles, index) => `${String(index + 1).padStart(2, '0')} - ${titles[index]}.mp3`;

// Owner journey area 6 (E2E backfill, 2026-12-05), on owned files.
// INT-039 (owner Q10, a lasting runtime contract): a track with a blank Album tag inside a clearly tagged album
// folder joins that album, not Loose Tracks, and its file is left as it was; tracks with no album evidence stay
// loose. INT-013: a loose track whose Album tag is repaired outside the app leaves Loose Tracks once the watcher
// sees it, while the genuinely loose track stays. INT-042: a Custom Collection song that matches a search shows
// the search dot and its highlighted row; after the search is cleared, reopening shows no stale highlight.
test.describe('Loose Tracks on owned files', () => {
  test.use({ viewport: { width: 1440, height: 960 } });

  test('FTC-LOOSE-OWNER-007 a blank-album track joins its album folder, a track repaired outside the app leaves Loose Tracks, and a Custom Collection match highlights only while searched', { tag: '@area:gallery-search' }, async ({
    artistPageSettingsActions, galleryActions, libraryFilesystemWatcherActions, libraryRootsActions, navigationPanelActions,
    page, searchToolbarActions, stepLogger, tagEditorActions, trackModalActions,
  }) => {
    test.setTimeout(480000);
    const { artistPageSettings } = artistPageSettingsActions;
    let before;
    let fixture;
    let hoard;
    const openArtist = async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(OWNED_LOOSE_ARTIST)}`);
      await galleryActions.waitForSelectedArtistGallery(OWNED_LOOSE_ARTIST);
    };
    const expectArtistLooseTitles = async (titles) => {
      await artistPageSettingsActions.open();
      await artistPageSettings.waitForArtistNonAlbumAvailabilityHydrated();
      await artistPageSettingsActions.clickArtistNonAlbumTracks();
      await expect(artistPageSettings.nonAlbumTracksModal).toBeVisible({ timeout: 30000 });
      await expect.poll(async () => (await artistPageSettingsActions.readNonAlbumTrackTitles()).sort(), { timeout: 60000 })
        .toEqual([...titles].sort());
      await expect(artistPageSettings.nonAlbumTrackRows).toHaveCount(titles.length);
      await artistPageSettingsActions.closeNonAlbumTracks();
    };
    try {
      await stepLogger.step('Save a Hoard root with an album holding one blank-album track, two loose singles and a collection source', async () => {
        await galleryActions.goto();
        await galleryActions.waitForGalleryReady();
        await libraryRootsActions.open();
        before = await libraryRootsActions.readSettings();
        fixture = createLibraryRootsFixture(await libraryRootsActions.readPickerBase());
        hoard = fixture.root('Roots E2E Loose Hoard');
        const albumFolder = path.join(hoard, OWNED_ALBUM.album);
        await fixture.album({ directory: albumFolder, artist: OWNED_LOOSE_ARTIST, album: OWNED_ALBUM.album, year: 2019, titles: OWNED_ALBUM.titles });
        expect(await writeMp3AlbumTagOutsideApp(path.join(albumFolder, ownedFile(OWNED_ALBUM.titles, 1)), '')).toEqual([]);
        await fixture.album({ directory: path.join(hoard, OWNED_SINGLES.folder), artist: OWNED_LOOSE_ARTIST, album: '', year: 2020, titles: OWNED_SINGLES.titles });
        await fixture.album({ directory: path.join(hoard, OWNED_COLLECTION.album), artist: OWNED_LOOSE_ARTIST, album: OWNED_COLLECTION.album, year: 2021, titles: OWNED_COLLECTION.titles });
        await libraryRootsActions.chooseRoot('Hoard', path.basename(hoard));
        await libraryRootsActions.saveAndIndex();
        await openArtist();
        await galleryActions.waitForAlbumVisible(OWNED_ALBUM.album, { timeout: 60000 });
      });

      await stepLogger.step('INT-039: the blank-album track is in its album, the singles are loose, and its file is untouched', async () => {
        await galleryActions.selectAlbumDetailsByIdentity({ artist: OWNED_LOOSE_ARTIST, album: OWNED_ALBUM.album, year: '2019' });
        await expect.poll(() => trackModalActions.readTrackTitles(), { timeout: 60000 }).toEqual(OWNED_ALBUM.titles);
        await trackModalActions.close();
        await expectArtistLooseTitles(OWNED_SINGLES.titles);
        expect(await readMp3AlbumTag(path.join(hoard, OWNED_ALBUM.album, ownedFile(OWNED_ALBUM.titles, 1)))).toEqual([]);
      });

      await stepLogger.step('INT-013: a single repaired outside the app leaves Loose Tracks; the other stays', async () => {
        const { inventory_mutation_revision: revision } = await libraryFilesystemWatcherActions.readStatus();
        await writeMp3AlbumTagOutsideApp(path.join(hoard, OWNED_SINGLES.folder, ownedFile(OWNED_SINGLES.titles, 1)), REPAIRED_ALBUM);
        await libraryFilesystemWatcherActions.waitForRevisionAfter(revision);
        await openArtist();
        await galleryActions.waitForAlbumVisible(REPAIRED_ALBUM, { timeout: 60000 });
        await expectArtistLooseTitles([OWNED_SINGLES.titles[0]]);
      });

      await stepLogger.step('Make the collection source a Custom Collection through Edit Tags', async () => {
        await galleryActions.selectAlbumDetailsByIdentity({ artist: OWNED_LOOSE_ARTIST, album: OWNED_COLLECTION.album, year: '2021' });
        await trackModalActions.waitForInteractiveSummary();
        await trackModalActions.openTagEditor();
        await tagEditorActions.waitForOpen({ expectedTrackCount: OWNED_COLLECTION.titles.length });
        await tagEditorActions.selectAllTracks();
        await tagEditorActions.setException('Custom Collection', { albumRule: 'confirm' });
        await tagEditorActions.setCustomCollectionName(COLLECTION_NAME);
        expect((await tagEditorActions.applyAndWaitForSavedFiles()).save_task_status).toBe('completed');
        await tagEditorActions.closeIfOpen();
        await trackModalActions.closeIfOpen();
      });

      await stepLogger.step('INT-042: a Custom Collection match shows the dot and its highlighted row, and nothing stale once cleared', async () => {
        const row = artistPageSettings.nonAlbumTrackRowByTitle(OWNED_COLLECTION.titles[0]);
        await galleryActions.goto('/?surface=albums');
        await galleryActions.waitForGalleryReady();
        await navigationPanelActions.setArtistTreeFolded(true);
        await searchToolbarActions.search(OWNED_COLLECTION.titles[0], { submitWithEnter: true });
        await searchToolbarActions.waitForQuery(OWNED_COLLECTION.titles[0]);
        await artistPageSettingsActions.revealLibraryWideNonAlbumTracksButton();
        await expect(artistPageSettings.libraryWideNonAlbumTracksButton).toHaveAttribute('data-search-match', 'true', { timeout: 60000 });
        await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
        await expect(row).toHaveAttribute('data-track-search-match', 'true', { timeout: 60000 });
        await expect(row).toHaveClass(/album-track-table__row--search-match/u);
        const sibling = artistPageSettings.nonAlbumTrackRowByTitle(OWNED_COLLECTION.titles[1]);
        // Diagnostic context for a sibling highlight: the query the page holds and every listed row's match state.
        const searchContext = async () => JSON.stringify({
          url: page.url(),
          input: await searchToolbarActions.searchToolbar.input.inputValue(),
          rows: await artistPageSettings.readNonAlbumRowMatchStates(),
        });
        await expect(sibling, await searchContext()).not.toHaveClass(/album-track-table__row--search-match/u);
        await artistPageSettingsActions.closeNonAlbumTracks();
        await searchToolbarActions.clearSearchByBlur();
        await expect(artistPageSettings.libraryWideNonAlbumTracksButton).toHaveAttribute('data-search-match', 'false');
        await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
        await expect(row).toHaveCount(1, { timeout: 60000 });
        await expect(row).not.toHaveAttribute('data-track-search-match', 'true');
        await expect(row).not.toHaveClass(/album-track-table__row--search-match/u);
      });
    } finally {
      if (before) await libraryRootsActions.restore(before);
      fixture?.cleanup();
    }
  });
});
