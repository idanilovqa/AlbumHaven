// FTC-SERIES-NAV-001P: on the production-calibration library with
// 3,000 decided albums in 400 series and 10 lists, the Series tree opens from the view rail, and a
// series gallery opens from the tree, within 1000 ms, cold and warm. The tree reads the persisted
// projection (migration 0398), which the spec lets finish its backfill before measuring.
import { expect, test } from '../support/performanceFixtures.js';
import { authenticatedPageGet } from '../helpers/authenticatedPageRequest.js';
import {
  expectTimingBudget,
  measureInteractionToPaint,
  performanceTimingBudget,
} from '../helpers/index.js';
import { performanceTestTimeout } from '../helpers/performanceTestTimeout.js';
import { requirePostgresRuntimeEnv, waitForPostgresBrowseWarmRoot } from '../helpers/realAppBenchmarkHelpers.js';
import {
  removeSeriesTreeSeries,
  seedSeriesTreeSeries,
  seriesTreeProjectionSettled,
} from '../helpers/seriesTreeFixture.js';

const CASE_ID = 'FTC-SERIES-NAV-001P';
const TREE_OPEN_BUDGET = performanceTimingBudget('series-tree-navigation.treeOpenMs');
const SERIES_GALLERY_BUDGET = performanceTimingBudget('series-tree-navigation.seriesGalleryMs');

// Asks for the tree until its projection holds every seeded row: a read queues the background pass,
// which backfills and then evaluates the marked albums.
async function waitForSeriesTreeProjection(page) {
  await expect.poll(async () => {
    const response = await authenticatedPageGet(page, new URL('/series-tree', page.url()).href,
      { headers: { Accept: 'application/json' } });
    expect(response.ok()).toBe(true);
    return seriesTreeProjectionSettled();
  }, { timeout: 180000, intervals: [500] }).toBe(true);
}

async function attachTiming(testInfo, name, measurement) {
  await testInfo.attach(name, { body: JSON.stringify(measurement, null, 2), contentType: 'application/json' });
}

test.describe(`${CASE_ID} Series tree on the production-calibration library`, () => {
  test('the Series tree and a series gallery open within budget, cold and warm', async ({
    galleryActions,
    navigationPanelActions,
    page,
    stepLogger,
  }, testInfo) => {
    test.setTimeout(performanceTestTimeout(300000));
    requirePostgresRuntimeEnv('the Series tree performance benchmark');
    const seeded = await seedSeriesTreeSeries();
    try {
      const panel = navigationPanelActions.navigationPanel;
      const gallery = galleryActions.galleryPage;
      await stepLogger.step('Load the root gallery and let the Series projection finish', async () => {
        await galleryActions.goto('/?surface=albums');
        await waitForPostgresBrowseWarmRoot(page, galleryActions, navigationPanelActions);
        await waitForSeriesTreeProjection(page);
      });

      const openTree = async (label) => {
        await navigationPanelActions.revealLibraryViewButton(panel.seriesViewButton);
        const measured = await measureInteractionToPaint(page, () => panel.seriesViewButton.click(), async () => {
          await expect(panel.seriesTreeItems.first()).toHaveText(new RegExp(seeded.firstSeries),
            { timeout: TREE_OPEN_BUDGET.hardCeiling });
          await expect(panel.seriesTreeItems).toHaveCount(seeded.rows, { timeout: TREE_OPEN_BUDGET.hardCeiling });
        });
        await attachTiming(testInfo, `series-tree-open-${label}`, measured);
        expectTimingBudget(expect, measured.durationMs, TREE_OPEN_BUDGET, `Series tree open (${label})`);
        await expect(panel.seriesViewButton).toHaveAttribute('aria-pressed', 'true');
      };
      await stepLogger.step('Open the Series tree cold (first open on the page)', () => openTree('cold'));
      await stepLogger.step('Open it again after the Artists tree (warm)', async () => {
        await navigationPanelActions.showArtistsTree();
        await openTree('warm');
      });

      const openSeries = async (series, label) => {
        const row = panel.seriesTreeItems.filter({ hasText: series.name }).first();
        await row.scrollIntoViewIfNeeded();
        const measured = await measureInteractionToPaint(page, () => row.click(), async () => {
          // One series has no section headings: the Gallery Bar names it.
          await expect(gallery.galleryContextName).toHaveText(series.name,
            { timeout: SERIES_GALLERY_BUDGET.hardCeiling });
          await expect(gallery.albumCards.first()).toBeVisible({ timeout: SERIES_GALLERY_BUDGET.hardCeiling });
        });
        await attachTiming(testInfo, `series-gallery-${label}`, measured);
        expectTimingBudget(expect, measured.durationMs, SERIES_GALLERY_BUDGET, `Series gallery (${label})`);
        // Only that series: one group, its albums, the tree's own row selected.
        await expect(gallery.artistSections).toHaveCount(1);
        await expect(row).toHaveAttribute('aria-current', 'true');
        expect(new URL(page.url()).searchParams.get('series')).toBe(series.mbid);
      };
      await stepLogger.step('Open the largest list (100 albums), cold', () => openSeries(seeded.largestList, 'list-cold'));
      await stepLogger.step('Open a series of five, warm', () => openSeries(seeded.largestSeries, 'series-warm'));
      await stepLogger.step('Open the list again, warm', () => openSeries(seeded.largestList, 'list-warm'));
    } finally {
      await removeSeriesTreeSeries();
    }
  });
});
