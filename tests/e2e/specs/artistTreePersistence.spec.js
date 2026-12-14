import { expect, test } from '../support/baseFixtures.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import { LIBRARY_WIDE_LOOSE_TRACKS, RARITY_ARTIST } from '../helpers/looseTracksScenario.js';

test('FTC-ARTIST-TREE-002 preserves collapsed and expanded preferences after reload', {
  tag: '@area:gallery-search',
}, async ({ galleryActions, navigationPanelActions, page, stepLogger }) => {
  const navigation = navigationPanelActions.navigationPanel;
  await stepLogger.step('Expand the account preference through the normal control', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.setArtistTreeFolded(false);
    await expect(navigation.layoutPreferenceSync).toHaveAttribute('data-preferences-sync', 'saved');
    await expect(navigation.artistTreeFoldButton).toBeVisible();
    expect(await navigation.readArtistTreeFoldState()).toMatchObject({ folded: false, transitioning: false });
  });
  await stepLogger.step('Collapse through the control and retain it after reload', async () => {
    await navigationPanelActions.setArtistTreeFolded(true);
    await expect(navigation.layoutPreferenceSync).toHaveAttribute('data-preferences-sync', 'saved');
    await page.reload();
    await galleryActions.waitForGalleryReady();
    await expect(navigation.artistTreeNavigationButton).toBeVisible();
    await expect(navigation.artistTreeFoldButton).toBeHidden();
    expect(await navigation.readArtistTreeFoldState()).toMatchObject({ folded: true, transitioning: false });
  });
  await stepLogger.step('Expand through the control and retain it after reload', async () => {
    await navigationPanelActions.setArtistTreeFolded(false);
    await expect(navigation.layoutPreferenceSync).toHaveAttribute('data-preferences-sync', 'saved');
    await page.reload();
    await galleryActions.waitForGalleryReady();
    await expect(navigation.artistTreeFoldButton).toBeVisible();
    await expect(navigation.artistTreeNavigationButton).toBeHidden();
    expect(await navigation.readArtistTreeFoldState()).toMatchObject({ folded: false, transitioning: false });
  });
});

test('FTC-ARTIST-TREE-003 keeps the web navigation-tree header free of buttons and Loose Tracks as one side-bar button', {
  tag: '@area:gallery-search',
}, async ({ artistPageSettingsActions, freshBrowserSession, galleryActions, navigationPanelActions, page, searchToolbarActions, stepLogger }) => {
  // Owner rule (11-08): no buttons in the web navigation-tree header; a new side-bar entry goes vertically under
  // the existing side-bar buttons; one control in one place; never an empty or icon-less button.
  // The #159 merge kept the follow-on's side panel (owner 2026-12-06, 43c09cd6c, 6de0470d4): Loose Tracks is the
  // All Loose Tracks row of the Custom Collections tree, reached from the Custom Collections view button.
  const navigation = navigationPanelActions.navigationPanel;
  await stepLogger.step('Full Gallery omits the artist-only Non-album tracks action', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await artistPageSettingsActions.open();
    await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTracksButton).toBeHidden();
    await page.keyboard.press('Escape');
    await expect(artistPageSettingsActions.artistPageSettings.menu).toBeHidden();
  });
  await stepLogger.step('Expanded panel: only the fold control in the header, and Loose Tracks only on the view rail', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.setArtistTreeFolded(false);
    await expect(navigation.navigationTreeHeaderButtons).toHaveCount(1);
    await expect(navigation.navigationTreeHeaderButtons.first()).toHaveAccessibleName('Collapse Artist Tree');
    await expect(navigation.headerLooseTracksEntryPoints).toHaveCount(0);
    await expect(navigation.looseTracksEntryPoints).toHaveCount(1);
    await expect(navigation.viewRailLooseTracksEntryPoint).toBeVisible();
    await expect(navigation.sidebarCollections).toBeHidden();
  });
  await stepLogger.step('Folded panel: Loose Tracks is one drawn button directly under Artist Tree', async () => {
    await navigationPanelActions.setArtistTreeFolded(true);
    await expect(navigation.looseTracksEntryPoints).toHaveCount(1);
    await expect(navigation.looseTracksSideBarButton).toBeVisible();
    const geometry = await navigation.readLooseTracksSideBarButtonGeometry();
    expect(geometry).toMatchObject({ below: true, aligned: true, visible: true });
    expect(geometry.iconWidth).toBeGreaterThan(12);
    expect(geometry.iconHeight).toBeGreaterThan(12);
    expect(geometry.shapes).toBeGreaterThan(0);
    expect(geometry.stroke).not.toBe('none');
  });
  await stepLogger.step('The side-bar button opens library-wide Loose Tracks', async () => {
    await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
    await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTracksModal).toBeVisible();
    // The looseTracks scenario seeds real loose tracks: the page counts and lists exactly them.
    await artistPageSettingsActions.expectLooseTracksPage(LIBRARY_WIDE_LOOSE_TRACKS);
  });
  await stepLogger.step('NEW-005: a new search from Loose Tracks never flashes the previous search tree entry', async () => {
    // Owner (11-08 evening): after a Folkstone search, Loose Tracks, then a Devin search, Folkstone blinked as the
    // selected tree entry before Devin's results. While a search runs the Loading page shows and the tree waits.
    // The first search matches a loose track: All Loose Tracks cannot be opened for a search's 0 (owner 2026-11-21).
    await searchToolbarActions.search(RARITY_ARTIST, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(RARITY_ARTIST);
    await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
    await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTracksModal).toBeVisible();
    // Showing the Artist Tree is an explicit navigation action: it leaves Loose Tracks selected as the
    // open main surface, but the navigation panel itself must switch back to the Artists tree.
    await navigationPanelActions.showArtistsTree();
    await expect(navigation.sidebarList).toBeVisible();
    await expect(navigation.sidebarCollections).toBeHidden();
    await expect(navigation.artistTreeModeButton).toHaveAttribute('aria-pressed', 'true');
    await expect(navigation.libraryWideLooseTracksSideBarButton)
      .toHaveAttribute('aria-pressed', 'false');
    // The tree still shows the current (first search's) results until the new search is submitted; the check starts on
    // the first frame after Enter, so it covers exactly the time the new search runs.
    const recording = await navigation.startSearchTreeFrameRecording({ metallica: RARITY_ARTIST, mastodon: 'Mastodon' });
    await searchToolbarActions.search('Mastodon', { submitWithEnter: true });
    await searchToolbarActions.waitForQuery('Mastodon');
    await expect(navigation.sidebarArtistNamed('Mastodon').first()).toBeVisible();
    await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTracksModal).toBeHidden();
    const frames = await navigation.finishFrameRecording(recording);
    const submitted = frames.findIndex((frame) => frame.submitted);
    expect(submitted, 'the new search was submitted while frames were recorded').toBeGreaterThanOrEqual(0);
    const firstMastodon = frames.findIndex((frame) => frame.mastodon);
    expect(firstMastodon, 'the new results render in the tree').toBeGreaterThanOrEqual(submitted);
    const whileSearching = frames.slice(submitted, firstMastodon);
    expect(whileSearching.filter((frame) => frame.metallica), JSON.stringify(frames.slice(0, firstMastodon + 1))).toEqual([]);
    // NEW-005 (owner): while the search runs the library shows Loading instead of the previous results.
    expect(whileSearching.some((frame) => frame.loading), JSON.stringify(frames.slice(0, firstMastodon + 1))).toBe(true);
    expect(frames.slice(firstMastodon).some((frame) => frame.metallica)).toBe(false);
  });
  await stepLogger.step('INT-033: on a phone the Loose Tracks page header shows "Loose Tracks / N tracks"', async () => {
    const phoneSession = await freshBrowserSession.create({ phone: true });
    const phone = new MobileLayoutPage(phoneSession.page);
    await phone.page.goto('/');
    await phone.libraryButton.click();
    // The mode button only shows the Custom Collections tree; its Loose Tracks item opens the page.
    await phone.collectionsModeButton.tap();
    await phone.collectionsLibraryWideLooseTracksButton.tap();
    const title = phone.pageTitle;
    const summary = phone.pageSummary;
    await expect(title).toBeVisible();
    await expect(title).toHaveText('Loose Tracks');
    await expect(summary).toBeVisible();
    await expect(summary).toHaveText(`${LIBRARY_WIDE_LOOSE_TRACKS.titles.length} tracks`);
    const header = await phone.readPageHeaderSummaryGeometry();
    expect(header).toMatchObject({ below: true, inView: true });
    expect(header.height).toBeGreaterThan(8);
    await phoneSession.artistPageSettingsActions.expectLooseTracksPage(LIBRARY_WIDE_LOOSE_TRACKS);
  });
});

for (const hydrationCase of [
  {
    name: 'FTC-ARTIST-TREE-004 keeps Loose Tracks selected after cold hydration without another navigation action',
    expandArtistTree: false,
  },
  {
    name: 'FTC-ARTIST-TREE-005 keeps Artist Tree selected when expanded during cold Loose Tracks hydration',
    expandArtistTree: true,
  },
]) {
  test(hydrationCase.name, { tag: '@area:gallery-search' }, async ({
    artistPageSettingsActions,
    galleryActions,
    navigationPanelActions,
    page,
  }) => {
    const navigation = navigationPanelActions.navigationPanel;
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.setArtistTreeFolded(true);
    const isLibraryWideLooseTracks = (url) => {
      const parsed = new URL(url);
      return parsed.pathname === '/library/loose-tracks' && !parsed.searchParams.has('artist');
    };
    const cdp = await page.context().newCDPSession(page);
    await cdp.send('Network.enable');
    await cdp.send('Network.emulateNetworkConditionsByRule', {
      matchedNetworkConditions: [{
        urlPattern: `${new URL(page.url()).origin}/library/loose-tracks*`,
        latency: 5000,
        downloadThroughput: -1,
        uploadThroughput: -1,
      }],
    });

    try {
      const hydrationRequested = page.waitForRequest((request) => isLibraryWideLooseTracks(request.url()));
      const hydrationResponse = page.waitForResponse((response) => isLibraryWideLooseTracks(response.url()));
      const openingLooseTracks = artistPageSettingsActions.openLibraryWideNonAlbumTracks();
      await hydrationRequested;
      await openingLooseTracks;
      // Cold hydration: the rows still load; the tree's known total stands in for the count (audit 2026-11-18).
      await expect(navigation.nonAlbumModalSubtitle).toHaveText(`${LIBRARY_WIDE_LOOSE_TRACKS.titles.length} tracks`);
      await expect(artistPageSettingsActions.artistPageSettings.nonAlbumLoadingRows.first()).toBeVisible();

      if (hydrationCase.expandArtistTree) {
        await navigationPanelActions.showArtistsTree();
        await expect(navigation.artistTreeModeButton).toHaveAttribute('aria-pressed', 'true');
        await expect(navigation.libraryWideLooseTracksSideBarButton)
          .toHaveAttribute('aria-pressed', 'false');
      }

      await hydrationResponse;
      await artistPageSettingsActions.expectLooseTracksPage(LIBRARY_WIDE_LOOSE_TRACKS);
      await expect(navigation.artistTreeModeButton)
        .toHaveAttribute('aria-pressed', hydrationCase.expandArtistTree ? 'true' : 'false');
      await expect(navigation.libraryWideLooseTracksSideBarButton)
        .toHaveAttribute('aria-pressed', hydrationCase.expandArtistTree ? 'false' : 'true');

      if (hydrationCase.expandArtistTree) {
        await expect(navigation.sidebarList).toBeVisible();
        await expect(navigation.sidebarCollections).toBeHidden();
      }
    } finally {
      await cdp.send('Network.emulateNetworkConditionsByRule', { matchedNetworkConditions: [] });
      await cdp.detach();
    }
  });
}
