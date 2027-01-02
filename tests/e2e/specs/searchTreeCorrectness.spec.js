import { expect, test } from '../support/baseFixtures.js';
import {
  WHITESPACE_DISPLAY_ARTIST,
  WHITESPACE_SEARCH_ARTIST,
} from '../helpers/artistAliasParityHelpers.js';
import {
  waitForPositiveLogicalAlbumTrackCounts,
} from '../helpers/rendererReconciliationHelpers.js';

const ONE_FAMILY_QUERY = 'The Neal Morse Band';
const DIRECT_LOADED_URL = `/?surface=albums&q=${encodeURIComponent(WHITESPACE_SEARCH_ARTIST)}&artist=${encodeURIComponent(WHITESPACE_DISPLAY_ARTIST)}&category=main_library`;
const FAMILY_ARTIST = 'Neal Morse';
const DEEP_LINK_QUERY = 'neal morse';
const DEEP_LINK_SCOPE_URL = '/?surface=albums&gallery_scope=all&category=main_library&category=hoard&category=new_arrivals';
const DEEP_LINK_SELECTED_URL = `/?surface=albums&artist=${encodeURIComponent(FAMILY_ARTIST)}&gallery_scope=all&category=main_library&category=hoard&category=new_arrivals`;
const DEEP_LINK_URL = `/?surface=albums&q=${encodeURIComponent(DEEP_LINK_QUERY)}&artist=${encodeURIComponent(FAMILY_ARTIST)}&gallery_scope=all&category=main_library&category=hoard&category=new_arrivals`;
const RESONANCE_ARTIST = 'Neal Morse & The Resonance';
const TRANSATLANTIC_QUERY = 'transatlantic';
const TRANSATLANTIC_ARTIST = 'Transatlantic';
const TRANSATLANTIC_NEAL_ALBUM = 'The Transatlantic Demos';
const NEAL_SCOPE_TRACK_QUERY = 'family scope beacon';
const EXPECTED_NEAL_FAMILY_ARTISTS = [
  FAMILY_ARTIST,
  TRANSATLANTIC_ARTIST,
  'The Neal Morse Band',
  RESONANCE_ARTIST,
];
const EXPECTED_COMPLETE_NEAL_GALLERY = [
  FAMILY_ARTIST,
  TRANSATLANTIC_ARTIST,
  RESONANCE_ARTIST,
  'Morse Portnoy George',
  'The Neal Morse Band',
];
const FLOWER_KINGS_QUERY = 'flower kings';
const FLOWER_KINGS_ARTIST = 'The Flower Kings';
// The search tree keeps the library's alphabetical order; the best match is
// selected, not moved to the top.
const EXPECTED_FLOWER_KINGS_SIDEBAR_ARTISTS = [
  'Agents Of Mercy',
  'Roine Stolt',
  FLOWER_KINGS_ARTIST,
];
const UNRELATED_ARTIST = 'Album Haven Last.fm Fixture';
const RECENT_SEARCH_QUERY = 'Joseph';
const NO_MATCH_QUERY = 'Album Haven deterministic no-match 7f4c29';
const DIRECT_COUNT_ARTIST = 'ДДТ';
const DIRECT_COUNT_ALBUM = 'Студийные записи';
const DIRECT_COUNT_YEAR = '1999';
const DIRECT_COUNT_TRACKS = 16;
const DIRECT_COUNT_ALBUMS = 60;
const DIRECT_COUNT_SELECTED_URL = `/?surface=albums&artist=${encodeURIComponent(DIRECT_COUNT_ARTIST)}`;
const DIRECT_COUNT_SEARCH_URL = `/?surface=albums&q=${encodeURIComponent(DIRECT_COUNT_ARTIST)}&artist=${encodeURIComponent(DIRECT_COUNT_ARTIST)}`;
// Owner (11-24): every search's Artist Tree is alphabetical, typed or direct-linked.
const alphabetically = (names) => [...names].sort((left, right) => left.localeCompare(right, 'en', {
  numeric: true,
  sensitivity: 'base',
}));
// The albums gallery's canonical address (700ccdd9b); /?surface=albums redirects here.
const GALLERY_PATHNAME = '/albums';

test('FTC-SEARCH-NAV-027 keeps canonical positive card counts on direct load and reload', { tag: '@area:gallery-search' }, async ({
  freshBrowserSession,
  galleryActions,
  page,
  searchToolbarActions,
  stepLogger,
  testArtifacts,
  trackModalActions,
}) => {
  const observations = [];
  const surfaces = [
    ['selected-artist', DIRECT_COUNT_SELECTED_URL, '', {
      galleryActions,
      page,
      searchToolbarActions,
      trackModalActions,
    }],
    ['search-results', DIRECT_COUNT_SEARCH_URL, DIRECT_COUNT_ARTIST, null],
  ];
  for (const [surface, url, queryValue, existingSession] of surfaces) {
    await stepLogger.step(`Direct-load and reload the ${surface} gallery in a fresh browser`, async () => {
      const session = existingSession || await freshBrowserSession.create();
      await session.galleryActions.goto(url);
      await session.galleryActions.waitForGalleryReady();
      await session.galleryActions.waitForSelectedArtistGallery(DIRECT_COUNT_ARTIST, {
        queryValue,
      });
      observations.push({
        phase: `${surface}-direct`,
        inventory: await waitForPositiveLogicalAlbumTrackCounts({
          artist: DIRECT_COUNT_ARTIST,
          expectedAlbum: {
            artist: DIRECT_COUNT_ARTIST,
            album: DIRECT_COUNT_ALBUM,
            year: DIRECT_COUNT_YEAR,
            trackCount: DIRECT_COUNT_TRACKS,
          },
          expectedLogicalCount: DIRECT_COUNT_ALBUMS,
          galleryActions: session.galleryActions,
          page: session.page,
        }),
      });

      await session.searchToolbarActions.reloadCurrentView();
      await session.galleryActions.waitForGalleryReady();
      await session.galleryActions.waitForSelectedArtistGallery(DIRECT_COUNT_ARTIST, {
        queryValue,
      });
      observations.push({
        phase: `${surface}-reload`,
        inventory: await waitForPositiveLogicalAlbumTrackCounts({
          artist: DIRECT_COUNT_ARTIST,
          expectedAlbum: {
            artist: DIRECT_COUNT_ARTIST,
            album: DIRECT_COUNT_ALBUM,
            year: DIRECT_COUNT_YEAR,
            trackCount: DIRECT_COUNT_TRACKS,
          },
          expectedLogicalCount: DIRECT_COUNT_ALBUMS,
          galleryActions: session.galleryActions,
          page: session.page,
        }),
      });

      await session.galleryActions.selectAlbumDetailsByIdentity({
        artist: DIRECT_COUNT_ARTIST,
        album: DIRECT_COUNT_ALBUM,
        year: DIRECT_COUNT_YEAR,
      });
      expect(
        (await session.trackModalActions.waitForInteractiveSummary()).trackRows,
      ).toBe(DIRECT_COUNT_TRACKS);
    });
  }
  testArtifacts.queueJsonAttachment('ftc-search-nav-027-card-counts', observations);
});

test('FTC-SEARCH-NAV-002 keeps every projected family artist in the tree for a non-exact best match', { tag: '@area:gallery-search' }, async ({
  artistFamilyActions,
  galleryActions,
  navigationPanelActions,
  searchToolbarActions,
  stepLogger,
}) => {
  await stepLogger.step('Search without the leading article and auto-select The Flower Kings', async () => {
    await galleryActions.goto('/');
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.moveSidebarArtistOutsideViewport(FLOWER_KINGS_ARTIST);
    await searchToolbarActions.search(FLOWER_KINGS_QUERY, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(FLOWER_KINGS_QUERY);
    await navigationPanelActions.waitForSidebarSelection(FLOWER_KINGS_ARTIST);
    await navigationPanelActions.waitForActiveSelectionInViewport();
    await galleryActions.waitForSelectedArtistGallery(FLOWER_KINGS_ARTIST, {
      queryValue: FLOWER_KINGS_QUERY,
    });
  });

  await stepLogger.step('Render the complete projected family tree in stable order', async () => {
    await navigationPanelActions.waitForAllArtistsVisibility(false);
    await navigationPanelActions.waitForSidebarArtistNames(
      EXPECTED_FLOWER_KINGS_SIDEBAR_ARTISTS,
    );
    expect(await navigationPanelActions.readSidebarArtistNames()).toEqual(
      EXPECTED_FLOWER_KINGS_SIDEBAR_ARTISTS,
    );
    expect(await navigationPanelActions.readSidebarArtistCount()).toBe(
      EXPECTED_FLOWER_KINGS_SIDEBAR_ARTISTS.length,
    );
    expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe(
      FLOWER_KINGS_ARTIST,
    );
  });

  await stepLogger.step('Keep the selected gallery and Artist Family context aligned with the complete tree', async () => {
    await artistFamilyActions.waitForViewReady(FLOWER_KINGS_ARTIST, {
      queryValue: FLOWER_KINGS_QUERY,
    });
    await artistFamilyActions.expand();
    await artistFamilyActions.waitForPrimaryChipActive(FLOWER_KINGS_ARTIST);
    expect(
      (await artistFamilyActions.readChipTexts())
        .map((name) => String(name || '').trim())
        .filter(Boolean)
        .sort((left, right) => left.localeCompare(right, 'en', {
          numeric: true,
          sensitivity: 'base',
        })),
    ).toEqual([...EXPECTED_FLOWER_KINGS_SIDEBAR_ARTISTS].sort((left, right) => left.localeCompare(right, 'en', {
      numeric: true,
      sensitivity: 'base',
    })));
    // Same artists as the gallery; the tree lists them alphabetically while the
    // gallery leads with the selected best match.
    const treeNames = await navigationPanelActions.readSidebarArtistNames();
    expect([...treeNames].sort()).toEqual([...(await galleryActions.readArtistHeadings())].sort());
    expect(treeNames).toEqual(EXPECTED_FLOWER_KINGS_SIDEBAR_ARTISTS);
    expect(await galleryActions.readAlbumNamesByHeading(FLOWER_KINGS_ARTIST))
      .not.toHaveLength(0);
  });
});

test('FTC-SEARCH-NAV-028 limits a content-matched family artist while keeping an artist-name match complete', { tag: '@area:gallery-search' }, async ({
  galleryActions,
  navigationPanelActions,
  searchToolbarActions,
  stepLogger,
}) => {
  const completeTransatlanticView = await stepLogger.step(
    'Capture the complete Transatlantic artist-name gallery',
    async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(TRANSATLANTIC_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      await galleryActions.waitForSelectedArtistGallery(TRANSATLANTIC_ARTIST);
      const albums = await galleryActions.readAppliedPrimaryArtistAlbumNames(TRANSATLANTIC_ARTIST);
      expect(albums.length).toBeGreaterThan(1);
      return {
        albums,
        headings: (await galleryActions.readArtistHeadingOccurrencesAcrossGallery())
          .map(({ artist }) => artist),
      };
    },
  );

  let completeNealView;
  await stepLogger.step('Search for Transatlantic from Neal Morse', async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(FAMILY_ARTIST)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.waitForSelectedArtistGallery(FAMILY_ARTIST);
    completeNealView = {
      albums: await galleryActions.readAlbumNamesByHeading(FAMILY_ARTIST),
      headings: (await galleryActions.readArtistHeadingOccurrencesAcrossGallery({
        expectedArtists: EXPECTED_COMPLETE_NEAL_GALLERY,
      })).map(({ artist }) => artist),
    };
    expect(new Set(completeNealView.headings).size).toBe(completeNealView.headings.length);
    expect(completeNealView.albums.length).toBeGreaterThan(1);
    await searchToolbarActions.search(TRANSATLANTIC_QUERY, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(TRANSATLANTIC_QUERY);
    await galleryActions.waitForSelectedArtistGallery(TRANSATLANTIC_ARTIST, {
      queryValue: TRANSATLANTIC_QUERY,
    });
  });

  await stepLogger.step('Selecting a different primary artist preserves the query until explicit Clear restores its complete gallery', async () => {
    await navigationPanelActions.selectSidebarArtistByName(FAMILY_ARTIST);
    await searchToolbarActions.waitForQuery(TRANSATLANTIC_QUERY);
    await galleryActions.waitForSelectedArtistGallery(FAMILY_ARTIST, { queryValue: TRANSATLANTIC_QUERY });
    expect(await galleryActions.readAlbumNamesByHeading(FAMILY_ARTIST)).toEqual([TRANSATLANTIC_NEAL_ALBUM]);
    expect(await galleryActions.readArtistHeadings()).toEqual([FAMILY_ARTIST]);
    await searchToolbarActions.clearSearch({ submitWithEnter: true });
    await searchToolbarActions.waitForQuery('');
    await galleryActions.waitForSelectedArtistGallery(FAMILY_ARTIST, { queryValue: '' });
    expect(await galleryActions.readAlbumNamesByHeading(FAMILY_ARTIST)).toEqual(completeNealView.albums);
    const restoredHeadings = (await galleryActions.readArtistHeadingOccurrencesAcrossGallery({
      expectedArtists: EXPECTED_COMPLETE_NEAL_GALLERY,
    })).map(({ artist }) => artist);
    expect(restoredHeadings).toEqual(completeNealView.headings);
    expect(new Set(restoredHeadings).size).toBe(restoredHeadings.length);
  });

  await stepLogger.step('Explicit Neal Morse album-title search remains narrow through same-primary selection', async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(FAMILY_ARTIST)}&q=${encodeURIComponent(TRANSATLANTIC_QUERY)}`);
    await searchToolbarActions.waitForQuery(TRANSATLANTIC_QUERY);
    await galleryActions.waitForSelectedArtistGallery(FAMILY_ARTIST, {
      queryValue: TRANSATLANTIC_QUERY,
    });
    await expect.poll(
      async () => ({
        headings: await galleryActions.readArtistHeadings(),
        nealAlbums: await galleryActions.readAlbumNamesByHeading(FAMILY_ARTIST),
      }),
      { message: 'Neal Morse should settle on only its directly matching album and no family gallery groups' },
    ).toEqual({
      headings: [FAMILY_ARTIST],
      nealAlbums: [TRANSATLANTIC_NEAL_ALBUM],
    });
    await navigationPanelActions.selectSidebarArtistByName(FAMILY_ARTIST);
    await searchToolbarActions.waitForQuery(TRANSATLANTIC_QUERY);
    await galleryActions.waitForSelectedArtistGallery(FAMILY_ARTIST, { queryValue: TRANSATLANTIC_QUERY });
    expect(await galleryActions.readArtistHeadings()).toEqual([FAMILY_ARTIST]);
    expect(await galleryActions.readAlbumNamesByHeading(FAMILY_ARTIST)).toEqual([TRANSATLANTIC_NEAL_ALBUM]);
  });

  await stepLogger.step('Explicit Transatlantic search keeps its full artist-name match', async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(TRANSATLANTIC_ARTIST)}&q=${encodeURIComponent(TRANSATLANTIC_QUERY)}`);
    await searchToolbarActions.waitForQuery(TRANSATLANTIC_QUERY);
    await galleryActions.waitForSelectedArtistGallery(TRANSATLANTIC_ARTIST, {
      queryValue: TRANSATLANTIC_QUERY,
    });
    await navigationPanelActions.selectSidebarArtistByName(TRANSATLANTIC_ARTIST);
    await searchToolbarActions.waitForQuery(TRANSATLANTIC_QUERY);
    await galleryActions.waitForSelectedArtistGallery(TRANSATLANTIC_ARTIST, { queryValue: TRANSATLANTIC_QUERY });
    const occurrences = await galleryActions.readArtistHeadingOccurrencesAcrossGallery({
      expectedArtists: completeTransatlanticView.headings,
    });
    expect(occurrences.find(({ artist }) => artist === TRANSATLANTIC_ARTIST)?.albumNames)
      .toEqual(completeTransatlanticView.albums);
  });

  // Owner 2026-11-22 (SEARCH-URL-SAME-01, cbc68470a): "opened by url search results should be the same as if I did
  // the search myself". Typing this track title selects Neal Morse, the only artist it finds, with that one record and
  // Neal Morse's family; the URL naming Neal Morse with the same search, and choosing Neal Morse again, show the same.
  await stepLogger.step('Search by a Neal Morse track title: its URL shows what typing it shows', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(NEAL_SCOPE_TRACK_QUERY, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(NEAL_SCOPE_TRACK_QUERY);
    await galleryActions.waitForSelectedArtistGallery(FAMILY_ARTIST, { queryValue: NEAL_SCOPE_TRACK_QUERY });
    const readView = async expectedArtists => (await galleryActions.readArtistHeadingOccurrencesAcrossGallery({
      expectedArtists,
    })).map(({ artist, albumNames }) => ({ artist, albumNames }));
    const typedView = await readView(EXPECTED_COMPLETE_NEAL_GALLERY);
    expect(typedView.find(({ artist }) => artist === FAMILY_ARTIST)?.albumNames).toEqual([TRANSATLANTIC_NEAL_ALBUM]);
    const readUrlView = () => readView(EXPECTED_COMPLETE_NEAL_GALLERY);

    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(FAMILY_ARTIST)}&q=${encodeURIComponent(NEAL_SCOPE_TRACK_QUERY)}`);
    await searchToolbarActions.waitForQuery(NEAL_SCOPE_TRACK_QUERY);
    await galleryActions.waitForSelectedArtistGallery(FAMILY_ARTIST, {
      queryValue: NEAL_SCOPE_TRACK_QUERY,
    });
    expect(await readUrlView(), 'the search opened by its URL shows what typing it shows').toEqual(typedView);
    await navigationPanelActions.selectSidebarArtistByName(FAMILY_ARTIST);
    await searchToolbarActions.waitForQuery(NEAL_SCOPE_TRACK_QUERY);
    await galleryActions.waitForSelectedArtistGallery(FAMILY_ARTIST, { queryValue: NEAL_SCOPE_TRACK_QUERY });
    expect(await readUrlView(), 'choosing Neal Morse again keeps the same view').toEqual(typedView);
  });
});

test('FTC-SEARCH-NAV-026 clears Neal Morse search without remounting the selected gallery or family filters and restores the full tree', { tag: '@area:gallery-search' }, async ({
  artistFamilyActions,
  galleryActions,
  navigationPanelActions,
  searchToolbarActions,
  stepLogger,
}) => {
  const rootArtistNames = await stepLogger.step('Capture the complete pre-search artist tree', async () => {
    await galleryActions.goto('/');
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.waitForAllArtistsVisibility(true);
    const names = await navigationPanelActions.readSidebarArtistNames();
    expect(names.length).toBeGreaterThan(EXPECTED_NEAL_FAMILY_ARTISTS.length);
    return names;
  });

  await stepLogger.step('Search for Neal Morse and retain its automatic strongest-match selection', async () => {
    await searchToolbarActions.search(FAMILY_ARTIST, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(FAMILY_ARTIST);
    await navigationPanelActions.waitForAllArtistsVisibility(false);
    await navigationPanelActions.waitForSidebarSelection(FAMILY_ARTIST);
    await galleryActions.waitForSelectedArtistGallery(FAMILY_ARTIST, {
      queryValue: FAMILY_ARTIST,
    });
    await artistFamilyActions.waitForViewReady(FAMILY_ARTIST, {
      queryValue: FAMILY_ARTIST,
    });
    await artistFamilyActions.waitForVisible();
    const searchedArtistNames = await navigationPanelActions.readSidebarArtistNames();
    expect(searchedArtistNames).toEqual(expect.arrayContaining(EXPECTED_NEAL_FAMILY_ARTISTS));
    expect(searchedArtistNames).not.toEqual(rootArtistNames);
  });

  await stepLogger.step('Clear with the search control while preserving the mounted gallery and family filters', async () => {
    const mountedAlbumNames = await galleryActions.readAlbumNamesByHeading(FAMILY_ARTIST);
    expect(mountedAlbumNames.length).toBeGreaterThan(0);
    await galleryActions.prepareMountedGalleryContinuityCheckpoint({
      minimumDecodedCovers: 1,
    });
    const transition = await searchToolbarActions.clearSearchAndObserveStableGallery({
      submitWithEnter: true,
      expectedViewDataRequestCount: 1,
      minimumViewDataRequestCount: 0,
    });
    expect(transition).toEqual(expect.objectContaining({
      cardContentChanged: false,
      cardNodesChanged: false,
      familyChipContentChanged: false,
      familyChipNodesChanged: false,
      familyControlsHidden: false,
      familyListReplaced: false,
      familyMutationCount: 0,
      familyPanelContentChanged: false,
      familyPanelReplaced: false,
      familyScrollChanged: false,
      familySelectionChanged: false,
      familyToggleReplaced: false,
      familyViewDataRequests: [],
      galleryContentChanged: false,
      galleryReplaced: false,
      galleryScrollChanged: false,
      loaderActivated: false,
      spinnerActivated: false,
      viewDataRequests: expect.any(Array),
    }));
    expect(transition.viewDataRequests.length).toBeLessThanOrEqual(1);
    if (transition.viewDataRequests.length === 1) {
      const canonicalRequestUrl = new URL(transition.viewDataRequests[0]);
      expect(canonicalRequestUrl.pathname).toBe('/view-data');
      expect(canonicalRequestUrl.searchParams.has('q')).toBe(false);
      expect(canonicalRequestUrl.searchParams.get('artist')).toBe(FAMILY_ARTIST);
      expect(canonicalRequestUrl.searchParams.get('omit_sidebar')).toBe('1');
    }
    await navigationPanelActions.waitForAllArtistsVisibility(true);
    await navigationPanelActions.waitForSidebarArtistNames(rootArtistNames);
    await navigationPanelActions.waitForSidebarSelection(FAMILY_ARTIST);
    await navigationPanelActions.waitForActiveSelectionInViewport();
    await artistFamilyActions.waitForViewReady(FAMILY_ARTIST);
    await artistFamilyActions.waitForVisible();
  });
});

test('FTC-SEARCH-NAV-002, FTC-SEARCH-NAV-003, and FTC-SEARCH-NAV-026 keep one-family search narrow, alphabetical, and selected through full-tree restoration', { tag: '@area:gallery-search' }, async ({
  artistFamilyActions,
  galleryActions,
  navigationPanelActions,
  searchToolbarActions,
  stepLogger,
}) => {
  const rootSnapshot = await stepLogger.step('Open the canonical root and capture its complete artist context', async () => {
    await galleryActions.goto('/');
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.waitForAllArtistsVisibility(true);
    const names = await navigationPanelActions.readSidebarArtistNames();
    const count = await navigationPanelActions.readAllArtistsVisibleCount();
    expect(names.length).toBeGreaterThan(1);
    expect(count).toBe(names.length);
    return { names, count };
  });

  await stepLogger.step('Search for one exact artist inside one family', async () => {
    await searchToolbarActions.search(ONE_FAMILY_QUERY, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(ONE_FAMILY_QUERY);
    await navigationPanelActions.waitForSidebarSelection(ONE_FAMILY_QUERY);
  });

  await stepLogger.step('Keep the best match and its gallery selected without showing a misleading All artists row', async () => {
    await navigationPanelActions.waitForAllArtistsVisibility(false);
    expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe(ONE_FAMILY_QUERY);
    await galleryActions.waitForSelectedArtistGallery(ONE_FAMILY_QUERY, {
      queryValue: ONE_FAMILY_QUERY,
    });
    const headings = (await galleryActions.readArtistHeadings())
      .map((heading) => String(heading || '').trim())
      .filter(Boolean);
    const albums = await galleryActions.readAlbumNamesByHeading(ONE_FAMILY_QUERY);
    expect(headings).toContain(ONE_FAMILY_QUERY);
    expect(albums.length).toBeGreaterThan(0);
  });

  await stepLogger.step('Display the one-family search tree in alphabetical order', async () => {
    await artistFamilyActions.waitForViewReady(ONE_FAMILY_QUERY, { queryValue: ONE_FAMILY_QUERY });
    await artistFamilyActions.expand();
    const displayedNames = await navigationPanelActions.readSidebarArtistNames();
    expect(displayedNames.length).toBeGreaterThan(1);
    expect(displayedNames).toEqual(alphabetically(displayedNames));
    // The gallery leads with the best match; it shows exactly the tree's artists.
    const occurrences = await galleryActions.readArtistHeadingOccurrencesAcrossGallery();
    expect(alphabetically(occurrences.map(({ artist }) => artist))).toEqual(displayedNames);
    const scroll = await galleryActions.readGalleryScrollState();
    await galleryActions.scrollGalleryBy(-scroll.scrollTop);
    await galleryActions.waitForGalleryScrollAtStart();
  });

  await stepLogger.step('Clear the query while retaining the best-match selection and gallery in the restored full tree', async () => {
    await artistFamilyActions.waitForViewReady(ONE_FAMILY_QUERY, {
      queryValue: ONE_FAMILY_QUERY,
    });
    await artistFamilyActions.waitForVisible();
    await galleryActions.prepareMountedGalleryContinuityCheckpoint({
      minimumDecodedCovers: 1,
    });
    const mountedAlbumNames = await galleryActions.readAlbumNamesByHeading(
      ONE_FAMILY_QUERY,
    );
    expect(mountedAlbumNames.length).toBeGreaterThan(0);
    const transition = await searchToolbarActions.clearSearchAndObserveStableGallery({
      submitWithEnter: true,
      expectedViewDataRequestCount: 1,
      minimumViewDataRequestCount: 0,
    });
    expect(transition).toEqual(expect.objectContaining({
      galleryContentChanged: false,
      galleryReplaced: false,
      familyChipContentChanged: false,
      familyChipNodesChanged: false,
      familyControlsHidden: false,
      familyListReplaced: false,
      familyMutationCount: 0,
      familyPanelContentChanged: false,
      familyPanelReplaced: false,
      familyScrollChanged: false,
      familySelectionChanged: false,
      familyToggleReplaced: false,
      familyViewDataRequests: [],
      loaderActivated: false,
      spinnerActivated: false,
      viewDataRequests: expect.any(Array),
    }));
    expect(transition.viewDataRequests.length).toBeLessThanOrEqual(1);
    if (transition.viewDataRequests.length === 1) {
      const canonicalRequestUrl = new URL(transition.viewDataRequests[0]);
      expect(canonicalRequestUrl.pathname).toBe('/view-data');
      expect(canonicalRequestUrl.searchParams.has('q')).toBe(false);
      expect(canonicalRequestUrl.searchParams.get('artist')).toBe(ONE_FAMILY_QUERY);
      expect(canonicalRequestUrl.searchParams.get('omit_sidebar')).toBe('1');
    }
    await navigationPanelActions.waitForAllArtistsVisibility(true);
    await navigationPanelActions.waitForSidebarArtistNames(rootSnapshot.names);
    await navigationPanelActions.waitForSidebarSelection(ONE_FAMILY_QUERY);
    await navigationPanelActions.waitForActiveSelectionInViewport();
    await galleryActions.waitForSelectedArtistGallery(ONE_FAMILY_QUERY);
    expect(
      (await galleryActions.readArtistHeadings())
        .map((heading) => String(heading || '').trim())
        .filter(Boolean),
    ).toContain(ONE_FAMILY_QUERY);
    expect(await galleryActions.readAlbumNamesByHeading(ONE_FAMILY_QUERY)).toEqual(
      mountedAlbumNames,
    );
    expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe(ONE_FAMILY_QUERY);
    expect(await navigationPanelActions.readAllArtistsVisibleCount()).toBe(rootSnapshot.count);
    expect(searchToolbarActions.readLocation().pathname).toBe(GALLERY_PATHNAME);
  });

  await stepLogger.step('Repeat the search and explicitly select a different artist from the filtered tree', async () => {
    await searchToolbarActions.search(ONE_FAMILY_QUERY, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(ONE_FAMILY_QUERY);
    await navigationPanelActions.waitForSidebarSelection(ONE_FAMILY_QUERY);
    await navigationPanelActions.selectSidebarArtistByName(FAMILY_ARTIST);
    await navigationPanelActions.waitForSidebarSelection(FAMILY_ARTIST);
    await galleryActions.waitForSelectedArtistGallery(FAMILY_ARTIST, {
      queryValue: ONE_FAMILY_QUERY,
    });
    const headings = (await galleryActions.readArtistHeadings())
      .map((heading) => String(heading || '').trim())
      .filter(Boolean);
    const albums = await galleryActions.readAlbumNamesByHeading(FAMILY_ARTIST);
    expect(headings).toContain(FAMILY_ARTIST);
    expect(albums.length).toBeGreaterThan(0);
  });

  await stepLogger.step('Reapply the same committed query with Enter and reselect its best match', async () => {
    await searchToolbarActions.search(ONE_FAMILY_QUERY, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(ONE_FAMILY_QUERY);
    await navigationPanelActions.waitForSidebarSelection(ONE_FAMILY_QUERY);
    await galleryActions.waitForSelectedArtistGallery(ONE_FAMILY_QUERY, {
      queryValue: ONE_FAMILY_QUERY,
    });
    expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe(ONE_FAMILY_QUERY);
  });

  await stepLogger.step('Reapply the same committed query with Apply and reselect its best match', async () => {
    await navigationPanelActions.selectSidebarArtistByName(FAMILY_ARTIST);
    await navigationPanelActions.waitForSidebarSelection(FAMILY_ARTIST);
    await galleryActions.waitForSelectedArtistGallery(FAMILY_ARTIST, {
      queryValue: ONE_FAMILY_QUERY,
    });
    await searchToolbarActions.search(ONE_FAMILY_QUERY, { clickApply: true });
    await searchToolbarActions.waitForQuery(ONE_FAMILY_QUERY);
    await navigationPanelActions.waitForSidebarSelection(ONE_FAMILY_QUERY);
    await galleryActions.waitForSelectedArtistGallery(ONE_FAMILY_QUERY, {
      queryValue: ONE_FAMILY_QUERY,
    });
    expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe(ONE_FAMILY_QUERY);
  });

  await stepLogger.step('Restore the manual family selection before validating clear-search retention', async () => {
    await searchToolbarActions.selectArtistAndKeepRememberedGallery(
      () => navigationPanelActions.selectSidebarArtistByName(FAMILY_ARTIST),
      ONE_FAMILY_QUERY,
    );
    await navigationPanelActions.waitForSidebarSelection(FAMILY_ARTIST);
    await galleryActions.waitForSelectedArtistGallery(FAMILY_ARTIST, {
      queryValue: ONE_FAMILY_QUERY,
    });
  });

  await stepLogger.step('Clear the query while retaining the manually selected artist and gallery in the restored full tree', async () => {
    await artistFamilyActions.waitForViewReady(FAMILY_ARTIST, {
      queryValue: ONE_FAMILY_QUERY,
    });
    await artistFamilyActions.waitForVisible();
    const continuityCheckpoint = await galleryActions
      .prepareMountedGalleryContinuityCheckpoint({ minimumDecodedCovers: 1 });
    expect(continuityCheckpoint.decodedCoverCount).toBeGreaterThanOrEqual(1);
    expect(continuityCheckpoint.maxScrollTop).toBeGreaterThan(0);
    expect(continuityCheckpoint.scrollTop).toBeGreaterThan(0);
    const mountedAlbumNames = await galleryActions.readAlbumNamesByHeading(
      FAMILY_ARTIST,
    );
    expect(mountedAlbumNames.length).toBeGreaterThan(0);
    await searchToolbarActions.openRecentSearches();
    const transition = await searchToolbarActions.clearSearchAndObserveStableGallery({
      submitWithEnter: true,
    });
    expect(transition).toEqual(expect.objectContaining({
      cardContentChanged: false,
      cardNodesChanged: false,
      coverNodesChanged: false,
      coverStateChanged: false,
      decodedCoverCount: expect.any(Number),
      familyChipContentChanged: false,
      familyChipNodesChanged: false,
      familyControlsHidden: false,
      familyListReplaced: false,
      familyMutationCount: 0,
      familyPanelContentChanged: false,
      familyPanelReplaced: false,
      familyScrollChanged: false,
      familySelectionChanged: false,
      familyToggleReplaced: false,
      familyViewDataRequests: [],
      galleryReplaced: false,
      galleryReplacementMutationCount: 0,
      galleryScrollChanged: false,
      libraryLoaderMutationCount: 0,
      loaderActivated: false,
      recentSearchPopoverVisible: false,
      searchAriaExpanded: 'false',
      spinnerMutationCount: 0,
      spinnerActivated: false,
      viewDataRequests: [],
    }));
    expect(transition.decodedCoverCount).toBeGreaterThanOrEqual(1);
    expect(transition.galleryScrollTop).toBe(continuityCheckpoint.scrollTop);
    await searchToolbarActions.expectRecentSearchesDismissed();
    await navigationPanelActions.waitForAllArtistsVisibility(true);
    await navigationPanelActions.waitForSidebarArtistNames(rootSnapshot.names);
    await navigationPanelActions.waitForSidebarSelection(FAMILY_ARTIST);
    await navigationPanelActions.waitForActiveSelectionInViewport();
    await galleryActions.waitForSelectedArtistGallery(FAMILY_ARTIST);
    expect(
      (await galleryActions.readArtistHeadings())
        .map((heading) => String(heading || '').trim())
        .filter(Boolean),
    ).toContain(FAMILY_ARTIST);
    expect(await galleryActions.readAlbumNamesByHeading(FAMILY_ARTIST)).toEqual(
      mountedAlbumNames,
    );
    expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe(FAMILY_ARTIST);
    expect(await navigationPanelActions.readAllArtistsVisibleCount()).toBe(rootSnapshot.count);
  });

  await stepLogger.step('Settle a no-match search with no artist selection', async () => {
    await searchToolbarActions.search(NO_MATCH_QUERY, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(NO_MATCH_QUERY);
    expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe('');
  });

  await stepLogger.step('Clear the no-selection search naturally and restore the nonempty canonical root at its top', async () => {
    await searchToolbarActions.openRecentSearches();
    await searchToolbarActions.clearSearchWithEnter();
    await searchToolbarActions.waitForDefaultRootUrl();
    await navigationPanelActions.waitForAllArtistsVisibility(true);
    await navigationPanelActions.waitForSidebarArtistNames(rootSnapshot.names);
    await galleryActions.waitForGalleryReady();
    await galleryActions.waitForGalleryScrollAtStart();
    expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe('');
    expect(await navigationPanelActions.readAllArtistsVisibleCount()).toBe(rootSnapshot.count);
    expect(searchToolbarActions.readLocation()).toEqual({ pathname: '/', search: '' });
  });
});

test('FTC-SEARCH-NAV-026 keeps a cold direct-loaded selected gallery mounted through natural search clear', { tag: '@area:gallery-search' }, async ({
  artistFamilyActions,
  galleryActions,
  navigationPanelActions,
  searchToolbarActions,
  stepLogger,
}) => {
  await stepLogger.step('Direct-load the selected family without first warming the root browse cache', async () => {
    await galleryActions.goto(DIRECT_LOADED_URL);
    await galleryActions.waitForGalleryReady({ minimumCards: 2 });
    await searchToolbarActions.waitForQuery(WHITESPACE_SEARCH_ARTIST);
    await navigationPanelActions.waitForSidebarSelection(WHITESPACE_DISPLAY_ARTIST);
    await galleryActions.waitForSelectedArtistGallery(WHITESPACE_DISPLAY_ARTIST, {
      queryValue: WHITESPACE_SEARCH_ARTIST,
    });
    await artistFamilyActions.waitForViewReady(WHITESPACE_DISPLAY_ARTIST, {
      queryValue: WHITESPACE_SEARCH_ARTIST,
    });
    await artistFamilyActions.waitForVisible();
  });

  await stepLogger.step('Clear naturally while one root-sidebar request preserves the mounted gallery', async () => {
    const continuityCheckpoint = await galleryActions
      .prepareMountedGalleryContinuityCheckpoint({ minimumDecodedCovers: 1 });
    expect(continuityCheckpoint.scrollTop).toBeGreaterThan(0);
    const mountedAlbumNames = await galleryActions.readAlbumNamesByHeading(
      WHITESPACE_DISPLAY_ARTIST,
    );
    const transition = await searchToolbarActions.clearSearchAndObserveStableGallery({
      submitWithEnter: true,
      expectedViewDataRequestCount: 1,
    });
    expect(transition).toEqual(expect.objectContaining({
      cardContentChanged: false,
      cardNodesChanged: false,
      coverNodesChanged: false,
      coverStateChanged: false,
      familyChipContentChanged: false,
      familyChipNodesChanged: false,
      familyControlsHidden: false,
      familyControlsVisibleDuringActiveRequest: false,
      familyListReplaced: false,
      familyMutationCount: 0,
      familyPanelContentChanged: false,
      familyPanelReplaced: false,
      familyScrollChanged: false,
      familySelectionChanged: false,
      familyToggleReplaced: false,
      familyViewDataRequests: [],
      galleryReplaced: false,
      galleryScrollChanged: false,
      loaderActivated: false,
      spinnerActivated: false,
      viewDataRequests: [expect.any(String)],
    }));
    expect(transition.galleryScrollTop).toBe(continuityCheckpoint.scrollTop);
    const requestUrl = new URL(transition.viewDataRequests[0]);
    expect(requestUrl.pathname).toBe('/view-data');
    expect(requestUrl.searchParams.has('q')).toBe(false);
    expect(requestUrl.searchParams.get('payload_tier')).toBe('sidebar');
    expect(requestUrl.searchParams.has('artist')).toBe(false);
    await navigationPanelActions.waitForAllArtistsVisibility(true);
    await navigationPanelActions.waitForSidebarSelection(WHITESPACE_DISPLAY_ARTIST);
    await galleryActions.waitForSelectedArtistGallery(WHITESPACE_DISPLAY_ARTIST);
    expect(await galleryActions.readAlbumNamesByHeading(WHITESPACE_DISPLAY_ARTIST)).toEqual(
      mountedAlbumNames,
    );
    await artistFamilyActions.waitForViewReady(WHITESPACE_DISPLAY_ARTIST);
    await artistFamilyActions.waitForVisible();
  });
});

test('FTC-SEARCH-NAV-003 direct query links hydrate the same one-family tree as visible search', { tag: '@area:gallery-search' }, async ({
  galleryActions,
  navigationPanelActions,
  searchToolbarActions,
  stepLogger,
}) => {
  const directUrlTrees = await stepLogger.step('Capture the full root tree and the filtered Neal Morse tree produced by visible search', async () => {
    await galleryActions.goto(DEEP_LINK_SCOPE_URL);
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.waitForAllArtistsVisibility(true);
    const rootNames = await navigationPanelActions.readSidebarArtistNames();
    expect(rootNames.length).toBeGreaterThan(EXPECTED_NEAL_FAMILY_ARTISTS.length);
    await searchToolbarActions.search(DEEP_LINK_QUERY, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(DEEP_LINK_QUERY);
    await navigationPanelActions.waitForSidebarSelection(FAMILY_ARTIST);
    await navigationPanelActions.waitForAllArtistsVisibility(false);
    await galleryActions.waitForSelectedArtistGallery(FAMILY_ARTIST, {
      queryValue: DEEP_LINK_QUERY,
    });

    const filteredNames = await navigationPanelActions.readSidebarArtistNames();
    expect(filteredNames.length).toBeGreaterThan(1);
    expect(filteredNames).toEqual(expect.arrayContaining(EXPECTED_NEAL_FAMILY_ARTISTS));
    expect(filteredNames).toEqual(alphabetically(filteredNames));
    expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe(FAMILY_ARTIST);
    return { filteredNames, rootNames };
  });

  await stepLogger.step('Open the selected-artist link without q and retain the full root tree', async () => {
    await galleryActions.goto(DEEP_LINK_SELECTED_URL);
    await searchToolbarActions.waitForQuery('');
    await navigationPanelActions.waitForAllArtistsVisibility(true);
    await navigationPanelActions.waitForSidebarArtistNames(directUrlTrees.rootNames);
    await navigationPanelActions.waitForSidebarSelection(FAMILY_ARTIST);
    await galleryActions.waitForSelectedArtistGallery(FAMILY_ARTIST);
    expect(await searchToolbarActions.readCanonicalSearchState()).toEqual(
      expect.objectContaining({
        query: '',
        searchContext: null,
        selectedArtist: FAMILY_ARTIST,
        sidebarArtists: directUrlTrees.rootNames,
      }),
    );
  });

  await stepLogger.step('Open the equivalent query link as a new document', async () => {
    await galleryActions.goto(DEEP_LINK_URL);
    await searchToolbarActions.waitForQuery(DEEP_LINK_QUERY);
    await navigationPanelActions.waitForSidebarSelection(FAMILY_ARTIST);
    await galleryActions.waitForSelectedArtistGallery(FAMILY_ARTIST, {
      queryValue: DEEP_LINK_QUERY,
    });
    const canonicalState = await searchToolbarActions.readCanonicalSearchState();
    expect(canonicalState.query).toBe(DEEP_LINK_QUERY);
    expect(canonicalState.selectedArtist).toBe(FAMILY_ARTIST);
    expect(canonicalState.searchContext).toEqual(expect.objectContaining({
      committed_query: DEEP_LINK_QUERY,
      selected_artist: FAMILY_ARTIST,
    }));
  });

  await stepLogger.step('Hydrate the exact manual-search family tree without a misleading All artists row', async () => {
    await navigationPanelActions.waitForSidebarArtistNames(directUrlTrees.filteredNames);
    await navigationPanelActions.waitForAllArtistsVisibility(false);
    expect(await navigationPanelActions.readSidebarArtistNames()).toEqual(
      directUrlTrees.filteredNames,
    );
    expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe(FAMILY_ARTIST);
  });
});

test('FTC-SEARCH-NAV-003 finds accented artist names through visible search and direct links', { tag: '@area:gallery-search' }, async ({
  galleryActions,
  navigationPanelActions,
  searchToolbarActions,
  stepLogger,
}) => {
  const artist = 'Onségen Ensemble';
  await galleryActions.goto('/');
  await galleryActions.waitForGalleryReady();
  for (const query of ['Onsegen', 'Onségen', 'Onse\u0301gen']) {
    await stepLogger.step(`Search ${query} and retain the accented artist display name`, async () => {
      await searchToolbarActions.search(query, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(query);
      await navigationPanelActions.waitForSidebarArtistNames([artist]);
      await navigationPanelActions.waitForSidebarSelection(artist);
      await galleryActions.waitForSelectedArtistGallery(artist, { queryValue: query });
      expect(await galleryActions.readAlbumNamesByHeading(artist)).toEqual(['Awalaï']);
    });
    await stepLogger.step(`Reload ${query} directly with the same artist and album`, async () => {
      await galleryActions.goto(`/?surface=albums&q=${encodeURIComponent(query)}`);
      await navigationPanelActions.waitForSidebarArtistNames([artist]);
      await galleryActions.waitForSelectedArtistGallery(artist, { queryValue: query });
      expect(await galleryActions.readAlbumNamesByHeading(artist)).toEqual(['Awalaï']);
    });
  }
});

test('FTC-SEARCH-NAV-004A keeps a clicked related-family artist selected as the primary artist', { tag: '@area:gallery-search' }, async ({
  artistFamilyActions,
  galleryActions,
  navigationPanelActions,
  searchToolbarActions,
  stepLogger,
}) => {
  await stepLogger.step('Open the Neal Morse family search with Neal Morse as the initial primary artist', async () => {
    await galleryActions.goto(DEEP_LINK_SCOPE_URL);
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(DEEP_LINK_QUERY, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(DEEP_LINK_QUERY);
    await navigationPanelActions.waitForSidebarSelection(FAMILY_ARTIST);
    await navigationPanelActions.waitForAllArtistsVisibility(false);
    await artistFamilyActions.waitForViewReady(FAMILY_ARTIST, {
      queryValue: DEEP_LINK_QUERY,
    });
    await artistFamilyActions.expand();
    await artistFamilyActions.waitForPrimaryChipActive(FAMILY_ARTIST);
    expect(await navigationPanelActions.readSidebarArtistNameCount(RESONANCE_ARTIST)).toBe(1);
  });

  let resonanceAlbumNames;
  await stepLogger.step('Make the clicked Resonance row the selected primary artist instead of reverting to Neal Morse', async () => {
    await navigationPanelActions.selectSidebarArtistByName(RESONANCE_ARTIST);
    await navigationPanelActions.waitForSidebarSelection(RESONANCE_ARTIST);
    await artistFamilyActions.waitForViewReady(RESONANCE_ARTIST, {
      queryValue: DEEP_LINK_QUERY,
    });
    await artistFamilyActions.expand();
    await artistFamilyActions.waitForPrimaryChipActive(RESONANCE_ARTIST);
    await galleryActions.waitForSelectedArtistGallery(RESONANCE_ARTIST, {
      queryValue: DEEP_LINK_QUERY,
    });
    resonanceAlbumNames = await galleryActions.readAlbumNamesByHeading(RESONANCE_ARTIST);
    expect(resonanceAlbumNames.length).toBeGreaterThan(0);
    expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe(RESONANCE_ARTIST);
    expect(new URLSearchParams(searchToolbarActions.readLocation().search).get('artist')).toBe(
      RESONANCE_ARTIST,
    );
  });

  await stepLogger.step('Keep Resonance primary after server-authoritative reload hydration', async () => {
    await searchToolbarActions.reloadCurrentView();
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.waitForQuery(DEEP_LINK_QUERY);
    await navigationPanelActions.waitForSidebarSelection(RESONANCE_ARTIST);
    await artistFamilyActions.waitForViewReady(RESONANCE_ARTIST, {
      queryValue: DEEP_LINK_QUERY,
    });
    await artistFamilyActions.expand();
    await artistFamilyActions.waitForPrimaryChipActive(RESONANCE_ARTIST);
    await galleryActions.waitForSelectedArtistGallery(RESONANCE_ARTIST, {
      queryValue: DEEP_LINK_QUERY,
    });
    expect(await galleryActions.readAlbumNamesByHeading(RESONANCE_ARTIST)).toEqual(
      resonanceAlbumNames,
    );
    expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe(RESONANCE_ARTIST);
    const hydratedSearchParams = new URLSearchParams(searchToolbarActions.readLocation().search);
    expect(hydratedSearchParams.get('q')).toBe(DEEP_LINK_QUERY);
    expect(hydratedSearchParams.get('artist')).toBe(RESONANCE_ARTIST);
  });
});

test('FTC-SEARCH-NAV-004A and FTC-SEARCH-NAV-007A (BUG-06) hide stale Artist Family content while an unrelated artist selection loads', { tag: '@area:gallery-search' }, async ({
  artistFamilyActions,
  galleryActions,
  navigationPanelActions,
  searchToolbarActions,
  stepLogger,
}) => {
  await stepLogger.step('Open a Neal-family artist through the production sidebar', async () => {
    await galleryActions.goto('/');
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.selectSidebarArtistByName(FAMILY_ARTIST);
    await navigationPanelActions.waitForSidebarSelection(FAMILY_ARTIST);
    await artistFamilyActions.waitForViewReady(FAMILY_ARTIST);
    await artistFamilyActions.waitForVisible();
  });

  await stepLogger.step('Hide the mounted Neal-family panel immediately when a different search commits', async () => {
    await searchToolbarActions.search(UNRELATED_ARTIST, { submitWithEnter: true });
    const panelState = await artistFamilyActions.readPanelState();
    expect(panelState.visible).toBe(false);
    expect(panelState.chipTexts.every(text => text === UNRELATED_ARTIST)).toBe(true);
    await searchToolbarActions.waitForQuery(UNRELATED_ARTIST);
    await galleryActions.waitForSelectedArtistGallery(UNRELATED_ARTIST, {
      queryValue: UNRELATED_ARTIST,
    });
  });

  await stepLogger.step('Restore the Neal-family starting point for the sidebar-navigation contract', async () => {
    await galleryActions.goto('/');
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.selectSidebarArtistByName(FAMILY_ARTIST);
    await navigationPanelActions.waitForSidebarSelection(FAMILY_ARTIST);
    await artistFamilyActions.waitForViewReady(FAMILY_ARTIST);
    await artistFamilyActions.waitForVisible();
  });

  // The panel-state recorder starts in the first of these two steps and is read in the second.
  try {
    await stepLogger.step('Hide the Neal-family panel immediately when an unrelated artist starts loading', async () => {
      await navigationPanelActions.openArtistTree();
      await artistFamilyActions.startPanelStateObservation();
      await navigationPanelActions.clickVisibleSidebarArtistByName(UNRELATED_ARTIST);
      await artistFamilyActions.recordPanelState();
      // The unrelated artist may finish loading before this read, so its own chip may already be there.
      const panelState = await artistFamilyActions.readPanelState();
      expect(panelState.visible).toBe(false);
      expect(panelState.chipTexts.every(text => text === UNRELATED_ARTIST)).toBe(true);
    });

    await stepLogger.step('Settle on the unrelated artist without restoring the stale family panel', async () => {
      await navigationPanelActions.waitForSidebarSelection(UNRELATED_ARTIST);
      await galleryActions.waitForOnlyArtistHeadings([UNRELATED_ARTIST]);
      await artistFamilyActions.waitForHidden();
      // From the press to here the panel never showed. Just after the press the hidden panel may still
      // hold the Neal chips until it re-renders; hidden, they are not on screen, and the read after the
      // click (previous step) proves they are gone by then.
      const states = await artistFamilyActions.finishPanelStateObservation();
      expect(states.length).toBeGreaterThan(0);
      expect(states.filter(state => state.visible)).toEqual([]);
      expect(await artistFamilyActions.readPanelState()).toEqual({
        visible: false,
        chipTexts: [UNRELATED_ARTIST],
      });
    });
  } finally {
    await artistFamilyActions.stopPanelStateObservation();
  }
});

test('FTC-SEARCH-NAV-003 accepts a new search from direct-loaded state and clearing restores the full tree while retaining selection', { tag: '@area:gallery-search' }, async ({
  galleryActions,
  navigationPanelActions,
  searchToolbarActions,
  stepLogger,
}) => {
  const rootSnapshot = await stepLogger.step('Capture the unfiltered main-library tree and All artists count', async () => {
    await galleryActions.goto('/?surface=albums&category=main_library');
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.waitForAllArtistsVisibility(true);
    const names = await navigationPanelActions.readSidebarArtistNames();
    const count = await navigationPanelActions.readAllArtistsVisibleCount();
    expect(names.length).toBeGreaterThan(1);
    expect(count).toBe(names.length);
    return { names, count };
  });

  const directLoadedGallerySnapshot = await stepLogger.step('Direct-load query, artist, and category state and capture its selected gallery', async () => {
    await galleryActions.goto(DIRECT_LOADED_URL);
    await galleryActions.waitForGalleryReady({ minimumCards: 2 });
    await searchToolbarActions.waitForQuery(WHITESPACE_SEARCH_ARTIST);
    await navigationPanelActions.waitForSidebarSelection(WHITESPACE_DISPLAY_ARTIST);
    await navigationPanelActions.waitForActiveSelectionInViewport();
    await galleryActions.waitForSelectedArtistGallery(WHITESPACE_DISPLAY_ARTIST, {
      queryValue: WHITESPACE_SEARCH_ARTIST,
    });
    const headings = (await galleryActions.readArtistHeadings())
      .map((heading) => String(heading || '').trim())
      .filter(Boolean);
    const albums = await galleryActions.readAlbumNamesByHeading(WHITESPACE_DISPLAY_ARTIST);
    expect(headings).toContain(WHITESPACE_DISPLAY_ARTIST);
    expect(albums.length).toBeGreaterThan(0);
    return { headings, albums };
  });

  await stepLogger.step('Clear the direct-loaded query while retaining its artist and gallery in the restored full tree', async () => {
    await searchToolbarActions.clearSearch({ submitWithEnter: true });
    await searchToolbarActions.waitForQuery('');
    await searchToolbarActions.waitForUrlWithoutQueryParameter('q');
    await navigationPanelActions.waitForAllArtistsVisibility(true);
    await navigationPanelActions.waitForSidebarArtistNames(rootSnapshot.names);
    await navigationPanelActions.waitForSidebarSelection(WHITESPACE_DISPLAY_ARTIST);
    await navigationPanelActions.waitForActiveSelectionInViewport();
    await galleryActions.waitForSelectedArtistGallery(WHITESPACE_DISPLAY_ARTIST);
    expect(
      (await galleryActions.readArtistHeadings())
        .map((heading) => String(heading || '').trim())
        .filter(Boolean),
    ).toContain(WHITESPACE_DISPLAY_ARTIST);
    expect(await galleryActions.readAlbumNamesByHeading(WHITESPACE_DISPLAY_ARTIST)).toEqual(
      expect.arrayContaining(directLoadedGallerySnapshot.albums),
    );
    expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe(
      WHITESPACE_DISPLAY_ARTIST,
    );
    expect(await navigationPanelActions.readAllArtistsVisibleCount()).toBe(rootSnapshot.count);
    expect(searchToolbarActions.readLocation().pathname).toBe(GALLERY_PATHNAME);
  });

  const selectedGallerySnapshot = await stepLogger.step('Commit a different search after clearing the direct-loaded state and capture its selected gallery', async () => {
    await searchToolbarActions.search(ONE_FAMILY_QUERY, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(ONE_FAMILY_QUERY);
    await navigationPanelActions.waitForSidebarSelection(ONE_FAMILY_QUERY);
    await galleryActions.waitForSelectedArtistGallery(ONE_FAMILY_QUERY, {
      queryValue: ONE_FAMILY_QUERY,
    });
    const headings = (await galleryActions.readArtistHeadings())
      .map((heading) => String(heading || '').trim())
      .filter(Boolean);
    const albums = await galleryActions.readAlbumNamesByHeading(ONE_FAMILY_QUERY);
    expect(headings).toContain(ONE_FAMILY_QUERY);
    expect(albums.length).toBeGreaterThan(0);
    return { headings, albums };
  });

  await stepLogger.step('Clear search and restore the full tree and count while retaining the current artist gallery', async () => {
    await searchToolbarActions.clearSearch({ submitWithEnter: true });
    await searchToolbarActions.waitForQuery('');
    await searchToolbarActions.waitForUrlWithoutQueryParameter('q');
    await navigationPanelActions.waitForAllArtistsVisibility(true);
    await navigationPanelActions.waitForSidebarArtistNames(rootSnapshot.names);
    await navigationPanelActions.waitForSidebarSelection(ONE_FAMILY_QUERY);
    await navigationPanelActions.waitForActiveSelectionInViewport();
    await galleryActions.waitForSelectedArtistGallery(ONE_FAMILY_QUERY);
    expect(
      (await galleryActions.readArtistHeadings())
        .map((heading) => String(heading || '').trim())
        .filter(Boolean),
    ).toContain(ONE_FAMILY_QUERY);
    expect(await galleryActions.readAlbumNamesByHeading(ONE_FAMILY_QUERY)).toEqual(
      expect.arrayContaining(selectedGallerySnapshot.albums),
    );
    expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe(ONE_FAMILY_QUERY);
    expect(await navigationPanelActions.readAllArtistsVisibleCount()).toBe(rootSnapshot.count);
    expect(searchToolbarActions.readLocation().pathname).toBe(GALLERY_PATHNAME);
  });
});

test('FTC-MBID-060 the open search suggestions stay at the search box while the side bar folds and unfolds', { tag: '@area:gallery-search' }, async ({
  galleryActions,
  navigationPanelActions,
  page,
  searchToolbarActions,
  stepLogger,
}) => {
  const { navigationPanel: sideBar } = navigationPanelActions;
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await stepLogger.step('Search once and open the suggestions beside the open side bar', async () => {
    await page.setViewportSize({ width: 1400, height: 760 });
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.setArtistTreeFolded(false);
    await searchToolbarActions.search(ONE_FAMILY_QUERY, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(ONE_FAMILY_QUERY);
    await galleryActions.waitForGalleryReady();
    // The pointer in the side bar starts its 30 s again.
    await sideBar.sidebarList.hover();
    await searchToolbarActions.openRecentSearches();
    expect(await searchToolbarActions.readRecentSearchQueries()).toEqual([ONE_FAMILY_QUERY]);
  });

  // A click on the fold button closes the suggestions, like any click beside them. The side bar moves the page under
  // open ones when its view buttons hide after 30 s without use and when the pointer at the screen's edge brings them
  // back. The wait is real: the page clock would replace the animation frames this case is about.
  for (const [name, movement] of [
    ['Unused, the side bar narrows', () => expect(sideBar.libraryViewsBar).toBeHidden({ timeout: 45_000 })],
    ['Pointed at its edge, the side bar widens', async () => {
      await page.mouse.move(1, 300);
      await expect(sideBar.libraryViewsBar).toBeVisible();
    }],
  ]) {
    await stepLogger.step(`${name}: the suggestions move with the search box in every frame`, async () => {
      const { moving, travel } = await searchToolbarActions.expectRecentSearchesStayAtTheBox(movement);
      expect(travel, 'the search box moved').toBeGreaterThan(50);
      expect(moving, 'the move was watched frame by frame').toBeGreaterThan(2);
    });
  }

  await stepLogger.step('A suggestion still answers a click where it is shown now', async () => {
    await searchToolbarActions.selectRecentSearchWithMouse(ONE_FAMILY_QUERY);
    await searchToolbarActions.waitForQuery(ONE_FAMILY_QUERY);
    expect(errors).toEqual([]);
  });
});

test('FTC-MBID-069 the open artist panel stays open at its "i", unscrolled and uncovered, while the side bar folds, the window shrinks and the layout becomes the phone layout and back', { tag: '@area:gallery-search' }, async ({
  galleryActions,
  navigationPanelActions,
  page,
  stepLogger,
}) => {
  const { navigationPanel: sideBar } = navigationPanelActions;
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  // The panel hangs from its "i": its top at the bottom of the "i", its left edge at the gallery's.
  const hangs = ({ panel, trigger, bar }) => Boolean(panel && trigger && bar)
    && Math.abs(panel.top - (trigger.bottom - 1)) <= 1.5 && Math.abs(panel.left - Math.max(12, Math.round(bar.left))) <= 1.5;
  let heading = '';
  let opened = null;
  // Open, whole and where it was read: nothing is painted over it, it is inside the window, and neither it nor the
  // gallery was scrolled. A panel with less left to scroll than before shows its end.
  const expectUntouched = (place, where, { sameGallery = true } = {}) => {
    expect(place.covered, `${where}: points of the panel painted over by something else`).toBe(0);
    expect({ left: place.panel.left >= 0, right: place.panel.right <= place.window.width, top: place.panel.top >= 0,
      bottom: place.panel.bottom <= place.window.height }, `${where}: the panel is inside the window`)
      .toEqual({ left: true, right: true, top: true, bottom: true });
    expect(place.read, `${where}: the panel shows what it showed`).toBe(Math.min(opened.read, place.readable));
    // The phone layout draws its own gallery from its start, with or without a panel open: only within one layout is
    // the gallery's place the same place.
    if (sameGallery) expect(place.gallery, `${where}: the gallery was not scrolled`).toBe(opened.gallery);
  };

  await stepLogger.step('Open the first artist\'s information beside the open side bar and read into it', async () => {
    await page.setViewportSize({ width: 1400, height: 760 });
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.setArtistTreeFolded(false);
    // The pointer in the side bar starts its 30 s again.
    await sideBar.sidebarList.hover();
    heading = await galleryActions.openFirstArtistHeadingInfoPanel();
    expect(heading).not.toBe('');
    // Read into the text only as far as it scrolls: a wheel turned past its end would move the gallery behind it.
    const { readable } = await galleryActions.readArtistInfoPlace();
    if (readable > 0) await galleryActions.wheelArtistInfoText(Math.min(60, readable));
    ({ place: opened } = await galleryActions.watchArtistInfoWhile(async () => {}, heading));
    expect(opened.read, 'the text is read as far as the wheel was turned').toBe(Math.min(60, readable));
    expect(opened.gallery, 'the gallery is at its start').toBe(0);
    expect(hangs(opened), 'the panel opens at its "i"').toBe(true);
    expectUntouched(opened, 'opened');
  });

  await stepLogger.step('The wheel over the panel stops at the ends of its text; the gallery scrolls only with the pointer over the gallery', async () => {
    const place = () => galleryActions.readArtistInfoPlace();
    await galleryActions.wheelArtistInfoTextPastItsEnd(4000);
    expect((await place()).gallery, 'the wheel turned past the end of the text scrolled the gallery behind the panel').toBe(0);
    await expect.poll(async () => (await place()).read, 'the text is at its end').toBe(opened.readable);
    await galleryActions.wheelArtistInfoTextPastItsEnd(400);
    expect((await place()).gallery, 'the wheel at the end of the text scrolled the gallery behind the panel').toBe(0);
    await galleryActions.wheelArtistInfoText(-4000);
    await expect.poll(async () => (await place()).read, 'the text is at its start').toBe(0);
    await galleryActions.wheelArtistInfoTextPastItsEnd(-400);
    await galleryActions.wheelOverArtistInfoHeading(400);
    await galleryActions.wheelArtistInfoTextPastItsEnd(0);
    expect((await place()).gallery, 'the wheel over the panel\'s heading scrolled the gallery behind the panel').toBe(0);
    if (opened.read > 0) await galleryActions.wheelArtistInfoText(opened.read);
    await expect.poll(async () => (await place()).read, 'the text is where it was read').toBe(opened.read);
    expect((await place()).gallery, 'the gallery behind the panel has not moved').toBe(0);
    await galleryActions.wheelOverGalleryBesideArtistInfo(240);
    await expect.poll(async () => (await place()).gallery, 'over the gallery, the wheel scrolls the gallery').toBeGreaterThan(0);
    await galleryActions.wheelOverGalleryBesideArtistInfo(-4000);
    await expect.poll(async () => (await place()).gallery, 'and back to its start').toBe(0);
    expectUntouched((await galleryActions.watchArtistInfoWhile(async () => {}, heading)).place, 'after the wheel');
  });

  // The side bar moves the page under the open panel when its view buttons hide after 30 s without use and when the
  // pointer at the screen's edge brings them back; a click on its fold button would close the panel like any click
  // beside it. The wait is real: the page clock would replace the animation frames this case is about.
  for (const [name, movement] of [
    ['Unused, the side bar narrows', () => expect(sideBar.libraryViewsBar).toBeHidden({ timeout: 45_000 })],
    ['Pointed at its edge, the side bar widens', async () => {
      await page.mouse.move(1, 300);
      await expect(sideBar.libraryViewsBar).toBeVisible();
    }],
  ]) {
    await stepLogger.step(`${name}: the panel moves with its "i" in every frame`, async () => {
      const { frames, place } = await galleryActions.watchArtistInfoWhile(movement, heading);
      const from = frames[0].bar.left;
      expect(Math.abs(place.bar.left - from), 'the gallery moved').toBeGreaterThan(50);
      expect(frames.filter(({ bar }) => Math.abs(bar.left - from) > 1 && Math.abs(bar.left - place.bar.left) > 1).length,
        'the move was watched frame by frame').toBeGreaterThan(2);
      expect(frames.filter(frame => !hangs(frame)).length, `frames of ${frames.length} in which the panel was away from its "i"`).toBe(0);
      expect(hangs(place), 'the panel is at its "i"').toBe(true);
      expectUntouched(place, name);
    });
  }

  await stepLogger.step('A smaller window: the panel is at its "i", and nothing was scrolled for it', async () => {
    const { place } = await galleryActions.watchArtistInfoWhile(() => page.setViewportSize({ width: 1100, height: 600 }), heading);
    expect(hangs(place), 'the panel is at its "i"').toBe(true);
    expectUntouched(place, 'smaller window');
  });

  await stepLogger.step('A window as narrow as a phone: the panel stays open as the sheet at the bottom', async () => {
    const { place } = await galleryActions.watchArtistInfoWhile(() => page.setViewportSize({ width: 800, height: 600 }), heading);
    expect({ left: Math.round(place.panel.left), right: Math.round(place.panel.right), bottom: Math.round(place.panel.bottom) },
      'the sheet spans the window at its bottom').toEqual({ left: 0, right: 800, bottom: 600 });
    expectUntouched(place, 'phone layout', { sameGallery: false });
  });

  await stepLogger.step('Wide again: the panel hangs from its "i" again and still closes', async () => {
    const { place } = await galleryActions.watchArtistInfoWhile(() => page.setViewportSize({ width: 1400, height: 760 }), heading);
    expect(hangs(place), 'the panel is at its "i"').toBe(true);
    expectUntouched(place, 'wide again', { sameGallery: false });
    await galleryActions.closeArtistInfoPanel();
    expect(errors).toEqual([]);
  });
});

// The fault this case is for is its second step: a menu left hanging over another album after its own album moved
// away. The first step guards what was right before: a menu whose album is still under it does not move or close.
// Album cards only. A track's right-click menu opens inside the album window or the loose-songs window; while one of
// those is open the side bar neither hides its view buttons nor can be folded, so the page does not move under such a
// menu. That is read from the code and has no case of its own.
test('FTC-MBID-073 an album\'s right-click menu stays where it is while its album is still under it after the side bar moves the page, and closes when it is not', { tag: '@area:gallery-search' }, async ({
  galleryActions,
  navigationPanelActions,
  page,
  stepLogger,
}) => {
  const { navigationPanel: sideBar } = navigationPanelActions;
  const { contextMenu } = galleryActions.galleryPage.albumCard;
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));

  await stepLogger.step('The side bar narrows under a menu opened near its album\'s left edge: the album is still under it, the menu has not moved', async () => {
    await page.setViewportSize({ width: 1400, height: 760 });
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.setArtistTreeFolded(false);
    // The pointer in the side bar starts its 30 s again.
    await sideBar.sidebarList.hover();
    const { point, key, menu } = await galleryActions.openFirstAlbumContextMenuAt(16);
    const items = await contextMenu.getByRole('button').allTextContents();
    expect(items.length).toBeGreaterThan(0);
    // The wait is real, as in FTC-MBID-069.
    await expect(sideBar.libraryViewsBar).toBeHidden({ timeout: 45_000 });
    expect(await galleryActions.albumIsUnderPoint(key, point), 'the album moved left and is still under the point').toBe(true);
    await expect(contextMenu).toBeVisible();
    expect(await contextMenu.boundingBox(), 'the menu is exactly where it opened').toEqual(menu);
    expect(await contextMenu.getByRole('button').allTextContents()).toEqual(items);
    await page.keyboard.press('Escape');
    await expect(contextMenu).toBeHidden();
  });

  await stepLogger.step('The side bar widens under a menu opened near its album\'s left edge: the album has left the point, the menu closes', async () => {
    const { point, key } = await galleryActions.openFirstAlbumContextMenuAt(16);
    await page.mouse.move(1, 300);
    await expect(sideBar.libraryViewsBar).toBeVisible();
    expect(await galleryActions.albumIsUnderPoint(key, point), 'the album moved right, away from the point').toBe(false);
    await expect(contextMenu).toBeHidden();
  });

  expect(errors).toEqual([]);
});

test('FTC-MBID-074 the gallery stands at the same album after the window has been as narrow as a phone and is wide again', { tag: '@area:gallery-search' }, async ({
  galleryActions,
  page,
  stepLogger,
}) => {
  const { phoneHome } = galleryActions.galleryPage;
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  let before = null;

  await stepLogger.step('Scroll the library\'s gallery down on a wide window and note the album at its top', async () => {
    await page.setViewportSize({ width: 1400, height: 760 });
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await galleryActions.scrollGalleryBy(1500);
    await expect.poll(async () => (await galleryActions.readSettledGalleryTopAlbum()).scrollTop).toBeGreaterThan(700);
    before = await galleryActions.readSettledGalleryTopAlbum();
    expect(before.key, 'an album is at the top').not.toBe('');
  });

  await stepLogger.step('As narrow as a phone, the library\'s start is the phone\'s home page', async () => {
    await page.setViewportSize({ width: 800, height: 760 });
    await expect(phoneHome).toBeVisible();
  });

  await stepLogger.step('Wide again: the same album is at the gallery\'s top, where it was', async () => {
    await page.setViewportSize({ width: 1400, height: 760 });
    await expect(phoneHome).toBeHidden();
    const after = await galleryActions.readSettledGalleryTopAlbum();
    expect({ shown: after.shown, key: after.key }, 'the album at the top').toEqual({ shown: true, key: before.key });
    expect(Math.abs(after.offset - before.offset), `its top, ${after.offset} px from the gallery's against ${before.offset} px before`).toBeLessThanOrEqual(2);
  });

  // All artists is a view the phone layout shows as the gallery too; the rows hold fewer albums there, so the noted
  // album is looked for in the top row, not as the row's first.
  await stepLogger.step('All artists, scrolled down: as narrow as a phone the gallery is shown with the same album in its top row', async () => {
    await galleryActions.goto('/?surface=albums&all_artists=1');
    await galleryActions.waitForGalleryReady();
    await galleryActions.scrollGalleryBy(1500);
    await expect.poll(async () => (await galleryActions.readSettledGalleryTopAlbum()).scrollTop).toBeGreaterThan(700);
    before = await galleryActions.readSettledGalleryTopAlbum();
    expect(before.key, 'an album is at the top').not.toBe('');
    await page.setViewportSize({ width: 800, height: 760 });
    await expect(phoneHome).toBeHidden();
    await galleryActions.readSettledGalleryTopAlbum();
    expect(await galleryActions.galleryPage.readGalleryAlbumRow(before.key), 'the noted album, in the phone layout').toEqual({ drawn: true, inTopRow: true });
  });

  await stepLogger.step('Wide again from the phone layout\'s gallery: the same album is at the top, where it was', async () => {
    await page.setViewportSize({ width: 1400, height: 760 });
    const after = await galleryActions.readSettledGalleryTopAlbum();
    expect({ shown: after.shown, key: after.key }, 'the album at the top').toEqual({ shown: true, key: before.key });
    expect(Math.abs(after.offset - before.offset), `its top, ${after.offset} px from the gallery's against ${before.offset} px before`).toBeLessThanOrEqual(2);
  });

  await stepLogger.step('In the phone layout, an album\'s page opened and closed: the gallery is back with the same album in its top row', async () => {
    const { phoneAlbumPage, phoneBack } = galleryActions.galleryPage;
    await page.setViewportSize({ width: 800, height: 760 });
    await galleryActions.readSettledGalleryTopAlbum();
    await galleryActions.clickFirstAlbumDetailsInView();
    await expect(phoneAlbumPage).toBeVisible();
    await phoneBack.click();
    await expect(phoneAlbumPage).toBeHidden();
    expect((await galleryActions.readSettledGalleryTopAlbum()).shown, 'the gallery is shown again').toBe(true);
    expect(await galleryActions.galleryPage.readGalleryAlbumRow(before.key), 'the noted album, after the return').toEqual({ drawn: true, inTopRow: true });
  });

  await stepLogger.step('Wide after that return: the same album is at the top, where it was', async () => {
    await page.setViewportSize({ width: 1400, height: 760 });
    const after = await galleryActions.readSettledGalleryTopAlbum();
    expect({ shown: after.shown, key: after.key }, 'the album at the top').toEqual({ shown: true, key: before.key });
    expect(Math.abs(after.offset - before.offset), `its top, ${after.offset} px from the gallery's against ${before.offset} px before`).toBeLessThanOrEqual(2);
  });

  expect(errors).toEqual([]);
});

test('FTC-SEARCH-NAV-025 keeps committed searches in an app-owned keyboard and mouse popover', { tag: '@area:gallery-search' }, async ({
  galleryActions,
  searchToolbarActions,
  stepLogger,
}) => {
  await stepLogger.step('Commit two searches without browser-native autocomplete', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.expectBrowserAutocompleteDisabled();
    await searchToolbarActions.search(ONE_FAMILY_QUERY, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(ONE_FAMILY_QUERY);
    await searchToolbarActions.search(RECENT_SEARCH_QUERY, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(RECENT_SEARCH_QUERY);
  });

  await stepLogger.step('Reload the same tab and restore both session-scoped searches', async () => {
    await searchToolbarActions.reloadCurrentView();
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.openRecentSearches();
    expect(await searchToolbarActions.readRecentSearchQueries()).toEqual([
      RECENT_SEARCH_QUERY,
      ONE_FAMILY_QUERY,
    ]);
    await searchToolbarActions.dismissRecentSearchesWithEscape();
  });

  await stepLogger.step('Show committed searches newest first and select the older query with the mouse', async () => {
    await searchToolbarActions.openRecentSearches();
    expect(await searchToolbarActions.readRecentSearchQueries()).toEqual([
      RECENT_SEARCH_QUERY,
      ONE_FAMILY_QUERY,
    ]);
    await searchToolbarActions.selectRecentSearchWithMouse(ONE_FAMILY_QUERY);
    await searchToolbarActions.waitForQuery(ONE_FAMILY_QUERY);
  });

  await stepLogger.step('Select Joseph with two ArrowDown presses and Enter', async () => {
    await searchToolbarActions.openRecentSearches();
    expect(await searchToolbarActions.readRecentSearchQueries()).toEqual([
      ONE_FAMILY_QUERY,
      RECENT_SEARCH_QUERY,
    ]);
    await searchToolbarActions.selectRecentSearchWithKeyboard([
      ONE_FAMILY_QUERY,
      RECENT_SEARCH_QUERY,
    ]);
    await searchToolbarActions.waitForQuery(RECENT_SEARCH_QUERY);
  });

  await stepLogger.step('Dismiss the popover with Enter, Tab, focus loss, and an outside click', async () => {
    await searchToolbarActions.openRecentSearches();
    await searchToolbarActions.dismissRecentSearchesWithEnter();
    await searchToolbarActions.openRecentSearches();
    await searchToolbarActions.dismissRecentSearchesWithTab();
    await searchToolbarActions.openRecentSearches();
    await searchToolbarActions.dismissRecentSearchesWithFocusLoss();
    await searchToolbarActions.openRecentSearches();
    await searchToolbarActions.dismissRecentSearchesWithOutsideClick();
  });
});

test('FTC-SEARCH-NAV-025 persists only an explicitly submitted completed query after debounced prefixes', { tag: '@area:gallery-search' }, async ({
  galleryActions,
  searchToolbarActions,
  stepLogger,
}) => {
  await stepLogger.step('Settle slow typed prefixes before explicitly submitting the completed query', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.expectNoRecentSearches();
    await searchToolbarActions.settleDebouncedPrefixesThenSubmit(
      RECENT_SEARCH_QUERY,
      ['J', 'Jo', 'Jos', 'Jose', RECENT_SEARCH_QUERY],
    );
  });

  await stepLogger.step('Keep only the explicit completed query in recent searches', async () => {
    await searchToolbarActions.openRecentSearches();
    expect(await searchToolbarActions.readRecentSearchQueries()).toEqual([
      RECENT_SEARCH_QUERY,
    ]);
  });
});

test('FTC-SEARCH-NAV-025 aligns the desktop recent-search popover below the search input', { tag: '@area:gallery-search' }, async ({
  galleryActions,
  page,
  searchToolbarActions,
  stepLogger,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await stepLogger.step('Start with no recent searches in the fresh browser context', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.expectNoRecentSearches();
  });

  await stepLogger.step('Open one committed recent search at desktop width', async () => {
    await searchToolbarActions.search(ONE_FAMILY_QUERY, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(ONE_FAMILY_QUERY);
    await searchToolbarActions.openRecentSearches();
  });

  await stepLogger.step('Keep the popover aligned, unclipped, and visually stable', async () => {
    const { control, popover } = await searchToolbarActions.readRecentSearchGeometry();
    expect(Math.abs(popover.x - control.x)).toBeLessThanOrEqual(1);
    expect(popover.width).toBe(control.width);
    expect(popover.y).toBeCloseTo(control.y + control.height - 1, 0);
    expect(popover.x + popover.width).toBeLessThanOrEqual(1440);
    expect(popover.y + popover.height).toBeLessThanOrEqual(900);
  });
});
