// FTC-SERIES-NAV-002: on a phone, after a series gallery opened from the Series tree, tapping All artists in the
// library drawer opens the All artists gallery. It used to ask for the series again: the All artists view kept the
// series it was built from, so nothing changed on screen. The case drives the real drawer and asserts what the
// owner sees: the gallery's identity in the page chrome, its cards, the series gone and the drawer closed; then a
// second tap, and the way back to a series and out again.
import { expect, test } from '../support/baseFixtures.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import { removeSeriesTreeSeries, seedSeriesTreeSeries } from '../helpers/seriesTreeFixture.js';

const CASE_ID = 'FTC-SERIES-NAV-002';

test.describe(`${CASE_ID} phone All artists after a series`, () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 } });

  test(`${CASE_ID} on a phone All artists in the drawer leaves a series gallery for the All artists gallery, every time`, { tag: '@area:series' }, async ({
    galleryActions,
    navigationPanelActions,
    page,
    stepLogger,
  }) => {
    test.setTimeout(240000);
    const mobile = new MobileLayoutPage(page);
    const panel = navigationPanelActions.navigationPanel;
    const drawerAllArtists = page.locator('#sidebar-list [data-sidebar-all-artists="1"]');
    const contextName = mobile.galleryContextName;
    const galleryBar = page.locator('[data-gallery-bar-instance="gallery"]');
    const seeded = await seedSeriesTreeSeries({ albums: 10, series: 2, lists: 0 });
    try {
      await stepLogger.step('Open the library on a phone and wait for the Series projection', async () => {
        await galleryActions.goto('/albums');
        await expect(mobile.galleryCards.first()).toBeVisible({ timeout: 60000 });
        await expect.poll(async () => (await page.request.get(new URL('/series-tree', page.url()).href,
          { headers: { Accept: 'application/json' } })).ok(), { timeout: 60000 }).toBe(true);
      });

      const openDrawer = async () => {
        if ((await mobile.libraryButton.getAttribute('aria-expanded')) !== 'true') await mobile.libraryButton.tap();
        await expect(mobile.artistRail).toBeVisible();
        await expect(panel.sidebarList).toBeVisible();
      };
      // The drawer hides its view buttons while idle; scrolling its tree brings them back, as a finger does.
      const showView = async (button) => {
        await expect(async () => {
          if (await button.isVisible()) return;
          await panel.sidebarList.hover();
          await page.mouse.wheel(0, 40);
          await expect(button).toBeVisible({ timeout: 2000 });
        }).toPass({ timeout: 15000 });
        await button.tap();
      };
      const openSeries = async () => {
        await openDrawer();
        await showView(panel.seriesViewButton);
        await expect(panel.sidebarList).toHaveAttribute('data-navigation-tree', 'series');
        const row = panel.seriesTreeItems.filter({ hasText: seeded.largestSeries.name }).first();
        await expect(row).toBeVisible({ timeout: 60000 });
        await row.tap();
        await expect(page).toHaveURL(new RegExp(`[?&]series=${seeded.largestSeries.mbid}`));
        await expect(galleryBar).toHaveAttribute('data-gallery-context-kind', 'series', { timeout: 60000 });
        await expect(contextName).toHaveText(seeded.largestSeries.name);
        await expect(mobile.galleryCards).toHaveCount(seeded.largestSeries.count, { timeout: 60000 });
      };
      const tapAllArtists = async () => {
        await openDrawer();
        await showView(panel.artistsViewButton);
        await expect(panel.sidebarList).toHaveAttribute('data-navigation-tree', 'artists');
        await expect(drawerAllArtists).toBeVisible();
        await drawerAllArtists.tap();
      };
      const expectAllArtists = async () => {
        await expect(page).not.toHaveURL(/[?&]series=/u, { timeout: 60000 });
        // The page chrome names the whole library's gallery, not the series, and the tree marks All artists.
        await expect(galleryBar).toHaveAttribute('data-gallery-context-kind', 'gallery', { timeout: 60000 });
        await expect(contextName).toHaveText('Gallery');
        await expect(drawerAllArtists).toHaveClass(/(?:^|\s)active(?:\s|$)/u);
        // The whole library's gallery: more cards than the series held, from more than one artist.
        await expect.poll(() => mobile.galleryCards.count(), { timeout: 60000 }).toBeGreaterThan(seeded.largestSeries.count);
        await expect(mobile.galleryCards.first()).toBeVisible();
        await expect(mobile.libraryButton).toHaveAttribute('aria-expanded', 'false');
        await expect(mobile.artistRail).not.toBeInViewport();
      };

      await stepLogger.step('Series → a series gallery', openSeries);
      await stepLogger.step('Drawer → Artists → All artists opens the All artists gallery and closes the drawer', async () => {
        await tapAllArtists();
        await expectAllArtists();
      });
      await stepLogger.step('A second tap on All artists keeps the All artists gallery', async () => {
        await tapAllArtists();
        await expectAllArtists();
      });
      await stepLogger.step('Back to a series, then All artists again', async () => {
        await openSeries();
        await tapAllArtists();
        await expectAllArtists();
      });
    } finally {
      await removeSeriesTreeSeries();
    }
  });
});
