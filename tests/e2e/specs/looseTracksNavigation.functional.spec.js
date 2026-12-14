import { expect, test } from '../support/baseFixtures.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import { LIBRARY_WIDE_LOOSE_TRACKS, RARITY_ARTIST } from '../helpers/looseTracksScenario.js';

// A band whose search also matches a loose track: All Loose Tracks cannot be opened for a search's 0 (owner 2026-11-21).
const SEARCH_ARTIST = RARITY_ARTIST;

test.describe('Loose Tracks navigation on the web', () => {
  test.use({ viewport: { width: 1440, height: 960 } });

  test('FTC-LOOSE-NAV-001 the navigation-tree header sits on the Gallery title baseline', { tag: '@area:gallery-search' }, async ({
    galleryActions,
    navigationPanelActions,
    page,
    stepLogger,
  }) => {
    await stepLogger.step('Open the Gallery with the Artist Tree expanded', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await navigationPanelActions.setArtistTreeFolded(false);
      await expect(navigationPanelActions.navigationPanel.navigationTreeHeading).toHaveText('Artists');
      await expect(new MobileLayoutPage(page).galleryContextName).toBeVisible();
    });
    await stepLogger.step('"Artists" shares the Gallery title text baseline within 1px', async () => {
      const baselines = await navigationPanelActions.navigationPanel.readTreeHeadingAndGalleryTitleBaselines();
      expect(Math.abs(baselines.heading - baselines.gallery), JSON.stringify(baselines)).toBeLessThanOrEqual(1);
    });
  });

  test('FTC-LOOSE-NAV-002 reopening the Artist Tree over Loose Tracks selects no artist after a search', { tag: '@area:gallery-search' }, async ({
    artistPageSettingsActions,
    galleryActions,
    navigationPanelActions,
    page,
    searchToolbarActions,
    stepLogger,
  }) => {
    await stepLogger.step('Search for one band: the tree selects it', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await navigationPanelActions.setArtistTreeFolded(false);
      await searchToolbarActions.search(SEARCH_ARTIST, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(SEARCH_ARTIST);
      await expect(navigationPanelActions.navigationPanel.selectedTreeRows.first()).toBeVisible();
    });
    await stepLogger.step('Open library-wide Loose Tracks', async () => {
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
      await expect(page.getByRole('heading', { name: 'Loose Tracks', exact: true })).toBeVisible();
    });
    await stepLogger.step('Reopen the Artist Tree: Loose Tracks stays the page and no tree row is selected', async () => {
      // Loose Tracks opened on the Custom Collections tree (the kept view rail, owner 2026-12-06); the Artists view
      // button brings the Artist Tree back.
      await navigationPanelActions.showArtistsTree();
      await expect(navigationPanelActions.navigationPanel.sidebarList).toBeVisible();
      await expect(navigationPanelActions.navigationPanel.sidebarArtistNamed(SEARCH_ARTIST).first()).toBeVisible();
      await expect(page.getByRole('heading', { name: 'Loose Tracks', exact: true })).toBeVisible();
      await expect(navigationPanelActions.navigationPanel.selectedTreeRows).toHaveCount(0);
    });
  });
});

test.describe('Loose Tracks navigation on a phone', () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 } });

  test('FTC-LOOSE-NAV-003 Loose Tracks opened from the drawer shows the hamburger that reopens the tree', { tag: '@area:gallery-search' }, async ({
    artistPageSettingsActions,
    galleryActions,
    navigationPanelActions,
    page,
    stepLogger,
  }) => {
    const mobileLayout = new MobileLayoutPage(page);
    const header = mobileLayout.pageHeader;
    const hamburger = header.getByRole('button', { name: 'Open library navigation', exact: true });
    await stepLogger.step('Open Loose Tracks from the library drawer', async () => {
      await galleryActions.goto('/?surface=albums');
      await mobileLayout.openLooseTracksFromDrawer();
      await expect(mobileLayout.pageTitle).toHaveText('Loose Tracks');
      await expect(mobileLayout.artistRail).toHaveAttribute('aria-hidden', 'true');
      // The looseTracks scenario seeds real loose tracks: the page counts and lists exactly them.
      await expect(mobileLayout.pageSummary).toHaveText(`${LIBRARY_WIDE_LOOSE_TRACKS.titles.length} tracks`);
      await artistPageSettingsActions.expectLooseTracksPage(LIBRARY_WIDE_LOOSE_TRACKS);
    });
    await stepLogger.step('The page header shows the hamburger and no Back', async () => {
      await expect(hamburger).toBeVisible();
      await expect(mobileLayout.backButton).toBeHidden();
      const [menu, title] = await Promise.all([hamburger.boundingBox(), mobileLayout.pageTitle.boundingBox()]);
      expect(menu.x + menu.width).toBeLessThanOrEqual(title.x);
    });
    await stepLogger.step('The hamburger reopens the navigation tree over Loose Tracks', async () => {
      await hamburger.click();
      await expect(mobileLayout.artistRail).toHaveAttribute('aria-hidden', 'false');
      await expect(navigationPanelActions.navigationPanel.collectionTreeItems.first()).toBeVisible();
    });
  });
});
