import { expect, test } from '../support/baseFixtures.js';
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
      // The gallery is the chosen artist's, not the one Loose Tracks was opened over (FTC-LOOSE-OWNER-002).
      await galleryActions.waitForSelectedArtistGallery(NO_LOOSE_ARTIST, { requireArtistQuery: true });
      // The artist is a page of its own: Back returns to Loose Tracks and Forward to the artist.
      await page.goBack();
      await artistPageSettingsActions.expectLibraryWideLooseTracksRoute(LIBRARY_WIDE);
      await navigationPanelActions.expectLooseTracksRailSelected();
      await page.goForward();
      await expect(artistPageSettings.nonAlbumTracksModal).toBeHidden();
      await galleryActions.waitForSelectedArtistGallery(NO_LOOSE_ARTIST, { requireArtistQuery: true });
      await navigationPanelActions.waitForSidebarSelection(NO_LOOSE_ARTIST);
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
    // Owner 2026-12-11: the Artists tree buttons (the view rail's and the folded panel's) carry the search dot while
    // the search's artist tree has results.
    const { artistsViewButton, artistTreeModeButton } = navigationPanelActions.navigationPanel;
    const expectArtistTreeSearchDot = async (shown) => {
      for (const button of [artistsViewButton, artistTreeModeButton]) {
        if (shown) await expect(button).toHaveAttribute('data-search-match', 'true');
        else await expect(button).not.toHaveAttribute('data-search-match', 'true');
      }
    };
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
      // ARTIST-TREE-SEARCH-DOT: a search no artist matches leaves the Artists tree buttons without the dot.
      await expectArtistTreeSearchDot(false);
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
      // ARTIST-TREE-SEARCH-DOT: the album's artist is in the search's tree, so the Artists tree buttons show the dot.
      await expectArtistTreeSearchDot(true);
    });

    await stepLogger.step('INT-009 / P2-SEARCH-7: leaving an emptied field clears both search dots', async () => {
      await searchToolbarActions.search('Rarity', { submitWithEnter: true });
      await searchToolbarActions.waitForQuery('Rarity');
      await navigationPanelActions.selectSidebarArtistByName(RARITY_ARTIST);
      await navigationPanelActions.waitForSidebarSelection(RARITY_ARTIST);
      // The library-wide dot rides the Custom Collections view button, whose tree holds Loose Tracks (kept view rail).
      await artistPageSettingsActions.revealLibraryWideNonAlbumTracksButton();
      await expect(artistPageSettings.looseTracksSearchDotButton).toHaveAttribute('data-search-match', 'true');
      // Shown on the Custom Collections tree, the Artists tree buttons keep the dot for the search's artists.
      await expectArtistTreeSearchDot(true);
      await artistPageSettingsActions.open();
      await artistPageSettings.waitForArtistNonAlbumAvailabilityHydrated();
      // NON-ALBUM-DDT-STATE: an artist-scoped option never carries the dot.
      await expect(artistPageSettings.nonAlbumTracksButton).toHaveAttribute('data-search-match', 'false');
      await searchToolbarActions.clearSearchByBlur();
      await expect(artistPageSettings.looseTracksSearchDotButton).toHaveAttribute('data-search-match', 'false');
      await expectArtistTreeSearchDot(false);
      await artistPageSettingsActions.open();
      await expect(artistPageSettings.nonAlbumTracksButton).toHaveAttribute('data-search-match', 'false');
    });
  });

  test('FTC-LOOSE-OWNER-008 the auto-hidden view rail stays hidden while the gallery changes and opens once for a search that also matches Loose Tracks', { tag: '@area:gallery-search' }, async ({
    appBarActions,
    artistPageSettingsActions,
    galleryActions,
    navigationPanelActions,
    page,
    searchToolbarActions,
    stepLogger,
  }) => {
    const { artistPageSettings } = artistPageSettingsActions;
    const navigation = navigationPanelActions.navigationPanel;
    const viewBar = navigation.libraryViewsBar;
    const expectViewRailHidden = async (label) => {
      await expect(viewBar, label).toBeHidden();
      await expect(navigation.artistRail, label).toHaveClass(/is-library-mode-rail-hidden/u);
    };
    // The view rail hides after 30 s without use (FTC-GALLERY-NAV-032); the page clock skips the wait.
    const letViewRailHide = async () => {
      await page.mouse.move(700, 300);
      await page.clock.fastForward(30_001);
      await expectViewRailHidden('the view rail hid after 30 s without use');
    };
    await page.clock.install({ time: Date.now() });

    await stepLogger.step('Let the expanded side bar\'s view rail hide', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await navigationPanelActions.setArtistTreeFolded(false);
      await expect(viewBar).toBeVisible();
      await letViewRailHide();
    });

    // SIDEBAR-RETRIGGER-01 (owner, 2026-12-06): "Don't retrigger side bar to show ... every time there's a change in
    // the gallery. after it disappears it shows only if user moves the cursor to the left edge".
    await stepLogger.step('SIDEBAR-RETRIGGER-01: an artist from the tree and a search only the gallery matches leave it hidden', async () => {
      await navigationPanelActions.selectSidebarArtistByName(NO_LOOSE_ARTIST);
      await navigationPanelActions.waitForSidebarSelection(NO_LOOSE_ARTIST);
      await galleryActions.waitForSelectedArtistGallery(NO_LOOSE_ARTIST, { requireArtistQuery: true });
      await expectViewRailHidden('opening an artist from the tree');
      await searchToolbarActions.search(NO_LOOSE_ARTIST, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(NO_LOOSE_ARTIST);
      await expect(navigation.artistsViewButton).toHaveAttribute('data-search-match', 'true');
      await expect(artistPageSettings.looseTracksSearchDotButton).toHaveAttribute('data-search-match', 'false');
      await expectViewRailHidden('a search no loose track matches');
    });

    await stepLogger.step('SIDEBAR-RETRIGGER-01: the logo back to the whole library leaves it hidden', async () => {
      await appBarActions.openLibraryHome();
      await galleryActions.switchToAllArtistsFromHome();
      await galleryActions.waitForGalleryReady();
      await expect.poll(() => new URL(page.url()).searchParams.get('artist')).toBeNull();
      await expectViewRailHidden('the logo back to the whole library');
    });

    // SEARCH-SIDEBAR-01 (owner, 2026-12-06): "after side bar hide, if search finds matches in loose tracks in addition
    // to artist page/current gallery page - it should open side bar to show user that there are matches there".
    await stepLogger.step('SEARCH-SIDEBAR-01: a search that also matches loose tracks opens it, with the dot', async () => {
      await searchToolbarActions.search('Rarity', { submitWithEnter: true });
      await searchToolbarActions.waitForQuery('Rarity');
      await expect(artistPageSettings.looseTracksSearchDotButton).toHaveAttribute('data-search-match', 'true');
      await expect(viewBar).toBeVisible();
      await expect(navigation.artistRail).not.toHaveClass(/is-library-mode-rail-hidden/u);
      await expect(artistPageSettings.looseTracksSearchDotButton).toBeVisible();
    });

    await stepLogger.step('Once: hidden again, the same search\'s next gallery change leaves it hidden', async () => {
      await letViewRailHide();
      await navigationPanelActions.selectSidebarArtistByName(RARITY_ARTIST);
      await navigationPanelActions.waitForSidebarSelection(RARITY_ARTIST);
      await galleryActions.waitForAlbumVisible(RARITY_ALBUM);
      await searchToolbarActions.waitForQuery('Rarity');
      await expect(artistPageSettings.looseTracksSearchDotButton).toHaveAttribute('data-search-match', 'true');
      await expectViewRailHidden('a redraw for the same search');
    });

    await stepLogger.step('The left edge still brings it back', async () => {
      await page.mouse.move(1, 300);
      await expect(viewBar).toBeVisible();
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

  // Owner-reported (2026-11-21, again 2026-12-05): clearing a search on Loose Tracks keeps its selection, and the
  // full list shows the first track the search found, whole and in view, with a highlight that fades; a search
  // cleared at once still ends on every row, never the loading rows.
  test('COLL-SEARCH-CLEAR-01 a cleared search keeps its selection and shows its found track whole in the full Loose Tracks list with a fading highlight, and a search cleared at once still loads every row', { tag: '@area:gallery-search' }, async ({
    artistPageSettingsActions,
    galleryActions,
    page,
    searchToolbarActions,
    stepLogger,
  }) => {
    const { artistPageSettings } = artistPageSettingsActions;
    // Track 17 of the Interviews sits near the end of the list; the short window puts it below the fold.
    const FOUND = INTERVIEW_TRACKS[16];
    const pageTitle = page.getByRole('heading', { name: 'Loose Tracks', exact: true });
    const expectWholeInView = async (title) => {
      const row = artistPageSettings.nonAlbumTrackRowByTitle(title);
      await expect(artistPageSettings.nonAlbumTrackTitleByTitle(title)).toBeInViewport({ ratio: 1 });
      const exposure = await artistPageSettings.readNonAlbumTrackRowExposure(title);
      expect(exposure.top, 'the row starts below the page header and the track area top')
        .toBeGreaterThanOrEqual(Math.max(exposure.scrollerTop, exposure.headerBottom));
      expect(exposure.bottom, 'the row ends inside the track area').toBeLessThanOrEqual(exposure.scrollerBottom);
      expect(exposure.topEdgeShows, 'nothing covers or clips the row top').toBe(true);
      expect(exposure.bottomEdgeShows, 'nothing covers or clips the row bottom').toBe(true);
      return row;
    };
    await page.setViewportSize({ width: 1440, height: 620 });

    await stepLogger.step('The search lists its found track on Loose Tracks, and the user selects it', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await searchToolbarActions.search(FOUND, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(FOUND);
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
      await expect(artistPageSettings.nonAlbumTrackRows).toHaveCount(1);
      await artistPageSettings.nonAlbumTrackTitleByTitle(FOUND).click({ modifiers: ['ControlOrMeta'] });
      await expect(artistPageSettings.nonAlbumTrackRowByTitle(FOUND)).toHaveClass(/album-track-table__row--selected/u);
      await expect(artistPageSettings.nonAlbumSelectionCount).toHaveText('1 selected');
    });

    await stepLogger.step('Clearing it reloads the full list on the found track, whole, selected, highlighted and then not', async () => {
      const row = artistPageSettings.nonAlbumTrackRowByTitle(FOUND);
      const readBlinks = await artistPageSettingsActions.startFoundRowBlinkCount();
      try {
        await searchToolbarActions.clearSearchWithEnter();
        await expect(pageTitle).toBeVisible();
        await artistPageSettingsActions.expectLooseTracksPage(LIBRARY_WIDE);
        await expect(row).toHaveClass(/album-track-table__row--found/u);
        await expectWholeInView(FOUND);
        // The list moved to it: the first loose track is out of view above.
        await expect(artistPageSettings.nonAlbumTrackRowByTitle(RARITY_TRACK)).not.toBeInViewport();
        await expect(row).toHaveClass(/album-track-table__row--selected/u);
        await expect(artistPageSettings.nonAlbumSelectionCount).toHaveText('1 selected');
        // LOOSE-SEARCH-CLEAR-01: two 1.6 s blinks, then no highlight at all.
        await expect(row).not.toHaveClass(/album-track-table__row--found/u, { timeout: 6000 });
        expect(await readBlinks(), 'exactly two blinks: one repeat and one end').toEqual({ iterations: 1, ends: 1 });
      } finally {
        await readBlinks.stop();
      }
      await expect(row).toHaveCSS('animation-name', 'none');
      // Settled: the found track stays whole in view and selected after the highlight fades.
      await expectWholeInView(FOUND);
      await expect(row).toHaveClass(/album-track-table__row--selected/u);
    });

    await stepLogger.step('A search cleared as soon as its page shows still ends on every row, never the loading rows', async () => {
      await searchToolbarActions.search(RARITY_TRACK, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(RARITY_TRACK);
      await expect(artistPageSettings.nonAlbumTrackRows).toHaveCount(1);
      await expect(artistPageSettings.nonAlbumTrackRowByTitle(RARITY_TRACK)).toBeVisible();
      await searchToolbarActions.clearSearchWithEnter();
      await expect(pageTitle).toBeVisible();
      await expect(artistPageSettings.nonAlbumTrackRows).toHaveCount(LIBRARY_WIDE.titles.length, { timeout: 5000 });
      await expect(artistPageSettings.nonAlbumLoadingRows).toHaveCount(0, { timeout: 5000 });
      await artistPageSettingsActions.expectLooseTracksPage(LIBRARY_WIDE);
      await expect(artistPageSettings.nonAlbumTrackRowByTitle(RARITY_TRACK)).toHaveClass(/album-track-table__row--found/u);
      await expectWholeInView(RARITY_TRACK);
      await expect(artistPageSettings.nonAlbumTrackRowByTitle(RARITY_TRACK))
        .not.toHaveClass(/album-track-table__row--found/u, { timeout: 6000 });
      await expect(artistPageSettings.nonAlbumLoadingRows).toHaveCount(0);
    });
  });

  // Owner (2026-12-11, Sandbox1): "When I search for Hans Zimmer, and then just reload the page app loads Loose
  // Tracks page." A reload of a search's URL restores that search; it never opens Loose Tracks or any other page.
  test('FTC-LOOSE-OWNER-007 reloading a search that matches albums and loose tracks restores that search and never opens Loose Tracks', { tag: '@area:gallery-search' }, async ({
    artistPageSettingsActions,
    galleryActions,
    navigationPanelActions,
    page,
    searchToolbarActions,
    stepLogger,
  }) => {
    const { artistPageSettings } = artistPageSettingsActions;
    const navigation = navigationPanelActions.navigationPanel;
    // Matches the rarity artist's albums and the loose rarity and Interviews.
    const QUERY = 'Rarity';
    const isLooseTracksRead = (url) => new URL(url).pathname === '/library/loose-tracks';
    const expectSearchShown = async (albumNames) => {
      await searchToolbarActions.waitForQuery(QUERY);
      await galleryActions.waitForSelectedArtistGallery(RARITY_ARTIST, { queryValue: QUERY });
      expect(await galleryActions.readAlbumNamesByHeading(RARITY_ARTIST)).toEqual(albumNames);
      await expect(artistPageSettings.nonAlbumTracksModal).toBeHidden();
      await expect(navigation.sidebarList).toHaveAttribute('data-navigation-tree', 'artists');
      await expect(navigation.libraryWideLooseTracksSideBarButton).not.toHaveAttribute('aria-pressed', 'true');
      await expect(page).toHaveTitle(`Search: ${QUERY} — Album Haven`);
      // The search's loose matches show as the dot on the Custom Collections button, not as an opened page.
      await expect(artistPageSettings.looseTracksSearchDotButton).toHaveAttribute('data-search-match', 'true');
    };
    let searchUrl = '';
    let albumNames = [];
    await stepLogger.step('Search for a query whose matches are albums and loose tracks', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await searchToolbarActions.search(QUERY, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(QUERY);
      await galleryActions.waitForSelectedArtistGallery(RARITY_ARTIST, { queryValue: QUERY });
      albumNames = await galleryActions.readAlbumNamesByHeading(RARITY_ARTIST);
      expect(albumNames).toContain(RARITY_ALBUM);
      await expectSearchShown(albumNames);
      searchUrl = page.url();
      expect(new URL(searchUrl).pathname).toBe('/albums');
      expect(new URL(searchUrl).searchParams.get('q')).toBe(QUERY);
    });

    await stepLogger.step('Reload: the same search shows, at the same address, and Loose Tracks never opens', async () => {
      // The reload's Loose Tracks read for the search's dot is the answer that opened the page.
      const looseTracksRead = page.waitForResponse((response) => isLooseTracksRead(response.url()));
      await page.reload();
      await galleryActions.waitForGalleryReady();
      await looseTracksRead;
      await expectSearchShown(albumNames);
      expect(page.url()).toBe(searchUrl);
    });
  });
});
