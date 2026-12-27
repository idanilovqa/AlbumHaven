// FTC-SERIES-NAV-002/003: the library trees between Series and Artists, through the real UI.
// - All artists opens the All artists gallery from a series gallery. It used to ask for the series again: the All
//   artists view kept the series it was built from, so nothing changed on screen.
// - A tree marks only the entry for the view on screen: with a series shown, the Artists tree marks nothing, not
//   even All artists (it used to fall back to All artists), and with an artist shown the Series tree marks nothing.
// - On a phone, every tap on an entry that opens a view closes the tree once the view shows, and the tree no longer
//   covers it.
// - FTC-SERIES-NAV-004: collapsing the desktop side bar marks the tree of the page on screen. A tree only opened,
//   with no item picked, used to stay marked in the collapsed rail over a gallery it does not own. (A phone has no
//   collapsed rail: its trees live in the drawer.)
// - FTC-MBID-040: a series chosen in the tree while a Loose Tracks page is shown opens the series gallery. The row
//   used to be marked while the Loose Tracks page stayed over the gallery.
// - FTC-MBID-041: collapsing the side bar over a tree only browsed is one motion. The browsed tree used to be put
//   back as the collapse started: its heading and rows were swapped while the panel was still folding.
// - FTC-MBID-050: a series or list larger than one page opens with its first page and its full count; the rest loads
//   while scrolling. Every opening used to load all of its albums.
import { expect, test } from '../support/baseFixtures.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import { expectSeriesTreeAnswers, orderSeriesAlbums, removeSeriesTreeSeries, seedSeriesTreeSeries } from '../helpers/seriesTreeFixture.js';
import { startFrameStateRecorder } from '../helpers/frameStateRecorder.js';

const tag = { tag: '@area:series' };

// Drives the trees for one viewport; `phone` opens and checks the drawer around each tap.
function libraryTrees({ page, navigationPanelActions, phone, seeded }) {
  const mobile = new MobileLayoutPage(page);
  const panel = navigationPanelActions.navigationPanel;
  const { galleryBar, galleryContextName: contextName, allArtistsTreeEntry: allArtists, selectedTreeEntries: selectedEntries } = mobile;
  const series = seeded.largestSeries;

  const openTree = async () => {
    if (!phone) return;
    if ((await mobile.libraryButton.getAttribute('aria-expanded')) !== 'true') await mobile.libraryButton.tap();
    await expect(mobile.artistRail).toBeVisible();
    await expect(panel.sidebarList).toBeVisible();
  };
  // The view buttons hide while idle; on a phone scrolling the tree brings them back, on a desktop its edge does.
  const showTree = async (mode, button) => {
    await openTree();
    if ((await panel.sidebarList.getAttribute('data-navigation-tree')) === mode) return;
    if (phone) {
      await expect(async () => {
        if (await button.isVisible()) return;
        await panel.sidebarList.hover();
        await page.mouse.wheel(0, 40);
        await expect(button).toBeVisible({ timeout: 2000 });
      }).toPass({ timeout: 15000 });
      await button.tap();
    } else {
      await navigationPanelActions.revealLibraryViewButton(button);
      await button.click();
    }
    await expect(panel.sidebarList).toHaveAttribute('data-navigation-tree', mode);
  };
  const choose = (entry) => (phone ? entry.tap() : entry.click());
  // After a tap that opens a view: on a phone the tree is closed and off the view.
  const expectTreeOutOfTheWay = async () => {
    if (!phone) return;
    await expect(mobile.libraryButton).toHaveAttribute('aria-expanded', 'false');
    await expect(mobile.artistRail).not.toBeInViewport();
  };
  const expectOnlySelected = async (entry) => {
    await openTree();
    await expect(selectedEntries).toHaveCount(1);
    await expect(entry).toHaveAttribute('aria-current', 'true');
  };

  return {
    async start() {
      await page.goto('/albums');
      // A phone opens on Home, which draws no gallery card; a desktop opens on the gallery.
      await expect(phone ? mobile.home : mobile.galleryCards.first()).toBeVisible({ timeout: 60000 });
      await expectSeriesTreeAnswers(page, expect);
    },
    showSeriesTree: () => showTree('series', panel.seriesViewButton),
    async openSeries(series = seeded.largestSeries) {
      await showTree('series', panel.seriesViewButton);
      const row = panel.seriesTreeItems.filter({ hasText: series.name }).first();
      await expect(row).toBeVisible({ timeout: 60000 });
      await choose(row);
      await expect(page).toHaveURL(new RegExp(`[?&]series=${series.mbid}`));
      await expect(galleryBar).toHaveAttribute('data-gallery-context-kind', 'series', { timeout: 60000 });
      await expect(contextName).toHaveText(series.name);
      await expect(mobile.galleryCards).toHaveCount(series.count, { timeout: 60000 });
      await expectTreeOutOfTheWay();
      await expectOnlySelected(row);
    },
    // The Artists tree, opened over a view it does not own, marks nothing.
    async expectArtistsTreeUnmarked() {
      await showTree('artists', panel.artistsViewButton);
      await expect(allArtists).toBeVisible();
      await expect(selectedEntries).toHaveCount(0);
      await expect(allArtists).not.toHaveAttribute('aria-current');
    },
    async expectSeriesTreeUnmarked() {
      await showTree('series', panel.seriesViewButton);
      await expect(panel.seriesTreeItems.first()).toBeVisible({ timeout: 60000 });
      await expect(selectedEntries).toHaveCount(0);
    },
    async openAllArtists() {
      await showTree('artists', panel.artistsViewButton);
      await expect(allArtists).toBeVisible();
      await choose(allArtists);
      await expect(page).not.toHaveURL(/[?&]series=/u, { timeout: 60000 });
      // The page chrome names the whole library's gallery, not the series.
      await expect(galleryBar).toHaveAttribute('data-gallery-context-kind', 'gallery', { timeout: 60000 });
      await expect(contextName).toHaveText('Gallery');
      // The whole library's gallery: more cards than the series held.
      await expect.poll(() => mobile.galleryCards.count(), { timeout: 60000 }).toBeGreaterThan(series.count);
      await expect(mobile.galleryCards.first()).toBeVisible();
      await expectTreeOutOfTheWay();
      await expectOnlySelected(allArtists);
    },
    async openArtist() {
      await showTree('artists', panel.artistsViewButton);
      const row = mobile.artistTreeEntries.nth(1);
      const name = await row.getAttribute('title');
      const key = await row.getAttribute('data-sidebar-artist');
      await choose(row);
      await expect(page).toHaveURL(/[?&]artist=/u, { timeout: 60000 });
      await expect(galleryBar).toHaveAttribute('data-gallery-context-kind', /^(single-)?artist$/u, { timeout: 60000 });
      await expect(contextName).toHaveText(name);
      await expect(mobile.galleryCards.first()).toBeVisible({ timeout: 60000 });
      await expectTreeOutOfTheWay();
      const marked = mobile.markedArtistTreeEntry;
      await expectOnlySelected(marked);
      await expect(marked).toHaveAttribute('data-sidebar-artist', key);
    },
  };
}

async function runTreeJourney({ navigationPanelActions, page, stepLogger }, phone) {
  test.setTimeout(300000);
  const seeded = await seedSeriesTreeSeries({ albums: 10, series: 2, lists: 0 });
  try {
    const trees = libraryTrees({ page, navigationPanelActions, phone, seeded });
    await stepLogger.step('Open the library and let the Series projection answer', () => trees.start());
    await stepLogger.step('Series tree → a series: the series gallery shows and only its row is marked', () => trees.openSeries());
    await stepLogger.step('The Artists tree over the series marks nothing, All artists included', () => trees.expectArtistsTreeUnmarked());
    await stepLogger.step('All artists opens the All artists gallery and is the only marked entry', () => trees.openAllArtists());
    await stepLogger.step('A second tap on All artists keeps the All artists gallery', () => trees.openAllArtists());
    await stepLogger.step('An artist opens its gallery and is the only marked entry', () => trees.openArtist());
    await stepLogger.step('The Series tree over the artist marks nothing', () => trees.expectSeriesTreeUnmarked());
    await stepLogger.step('Back to a series, then All artists again', async () => {
      await trees.openSeries();
      await trees.openAllArtists();
    });
  } finally {
    await removeSeriesTreeSeries();
  }
}

test.describe('FTC-SERIES-NAV-002 phone library trees', () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 } });

  test('FTC-SERIES-NAV-002 on a phone each tree tap opens its view, closes the tree and marks only that entry', tag,
    ({ navigationPanelActions, page, stepLogger }) => runTreeJourney({ navigationPanelActions, page, stepLogger }, true));
});

test.describe('FTC-SERIES-NAV-003 desktop library trees', () => {
  test('FTC-SERIES-NAV-003 on a desktop a tree marks only the entry for the view on screen', tag,
    ({ navigationPanelActions, page, stepLogger }) => runTreeJourney({ navigationPanelActions, page, stepLogger }, false));
});

// The collapsed rail's view buttons: exactly the expected one is drawn and announced as selected.
async function expectCollapsedRailMarks(mobile, navigationPanelActions, mode) {
  await navigationPanelActions.setArtistTreeFolded(true);
  await expect(mobile.collapsedRailViewButtons.first()).toBeVisible();
  for (const other of ['artists', 'series', 'custom-collections']) {
    const button = mobile.collapsedRailViewButton(other);
    if (!(await button.count())) continue;
    await expect(button).toHaveAttribute('aria-pressed', other === mode ? 'true' : 'false');
    if (other === mode) await expect(button).toHaveClass(/(?:^|\s)is-active(?:\s|$)/u);
    else await expect(button).not.toHaveClass(/(?:^|\s)is-active(?:\s|$)/u);
  }
  await navigationPanelActions.setArtistTreeFolded(false);
}

test.describe('FTC-SERIES-NAV-004 desktop collapsed side bar', () => {
  test('FTC-SERIES-NAV-004 on a desktop the collapsed side bar marks the tree of the page on screen, not a tree only opened', tag,
    async ({ navigationPanelActions, page, stepLogger }) => {
      test.setTimeout(300000);
      const seeded = await seedSeriesTreeSeries({ albums: 10, series: 2, lists: 0 });
      try {
        const trees = libraryTrees({ page, navigationPanelActions, phone: false, seeded });
        const panel = navigationPanelActions.navigationPanel;
        const mobile = new MobileLayoutPage(page);
        const { galleryBar, looseTracksPage } = mobile;
        const showOnly = async (mode, button) => {
          await navigationPanelActions.revealLibraryViewButton(button);
          await button.click();
          await expect(panel.sidebarList).toHaveAttribute('data-navigation-tree', mode);
        };
        const expectGallery = async () => {
          await expect(galleryBar).toHaveAttribute('data-gallery-context-kind', 'gallery');
          await expect(mobile.galleryContextName).toHaveText('Gallery');
          await expect(looseTracksPage).toBeHidden();
        };
        await stepLogger.step('Open the library', () => trees.start());
        await stepLogger.step('Artists tree on the gallery: collapsed, the Artists button is the marked one', async () => {
          await navigationPanelActions.setArtistTreeFolded(false);
          await expectGallery();
          await expectCollapsedRailMarks(mobile, navigationPanelActions, 'artists');
        });
        await stepLogger.step('Series tree opened, no series picked: collapsed, the gallery stays and Artists is marked', async () => {
          await showOnly('series', panel.seriesViewButton);
          await expect(panel.seriesTreeItems.first()).toBeVisible({ timeout: 60000 });
          await expectCollapsedRailMarks(mobile, navigationPanelActions, 'artists');
          await expectGallery();
          await expect(panel.sidebarList).toHaveAttribute('data-navigation-tree', 'artists');
        });
        await stepLogger.step('Custom Collections opened, nothing picked: collapsed, the gallery stays and Artists is marked', async () => {
          await showOnly('custom-collections', panel.viewRailLooseTracksEntryPoint);
          await expect(panel.allLooseTracksTreeItem).toBeVisible({ timeout: 60000 });
          await expectCollapsedRailMarks(mobile, navigationPanelActions, 'artists');
          await expectGallery();
        });
        await stepLogger.step('A series picked: collapsed, the series gallery stays and Series is marked', async () => {
          await trees.openSeries();
          await expectCollapsedRailMarks(mobile, navigationPanelActions, 'series');
          await expect(galleryBar).toHaveAttribute('data-gallery-context-kind', 'series');
          await expect(page).toHaveURL(new RegExp(`[?&]series=${seeded.largestSeries.mbid}`));
        });
        await stepLogger.step('All Loose Tracks picked: collapsed, the Loose Tracks page stays and Custom Collections is marked', async () => {
          await showOnly('custom-collections', panel.viewRailLooseTracksEntryPoint);
          await panel.allLooseTracksTreeItem.click();
          await expect(looseTracksPage).toBeVisible({ timeout: 60000 });
          await expect(panel.allLooseTracksTreeItem).toHaveAttribute('aria-current', 'true');
          await expectCollapsedRailMarks(mobile, navigationPanelActions, 'custom-collections');
          await expect(looseTracksPage).toBeVisible();
        });
      } finally {
        await removeSeriesTreeSeries();
      }
    });
});

test.describe('FTC-MBID-040 a series chosen from a Loose Tracks page', () => {
  test('FTC-MBID-040 on a desktop a series chosen from a Loose Tracks page opens its gallery, and Back returns to the page', tag,
    async ({ navigationPanelActions, page, stepLogger }) => {
      test.setTimeout(300000);
      const seeded = await seedSeriesTreeSeries({ albums: 10, series: 2, lists: 0 });
      try {
        const trees = libraryTrees({ page, navigationPanelActions, phone: false, seeded });
        const panel = navigationPanelActions.navigationPanel;
        const mobile = new MobileLayoutPage(page);
        const { galleryBar, looseTracksPage } = mobile;
        const series = seeded.largestSeries;
        await stepLogger.step('Open the library', () => trees.start());
        await stepLogger.step('Open All Loose Tracks: its page is shown', async () => {
          await navigationPanelActions.setArtistTreeFolded(false);
          await navigationPanelActions.revealLibraryViewButton(panel.viewRailLooseTracksEntryPoint);
          await panel.viewRailLooseTracksEntryPoint.click();
          await expect(panel.sidebarList).toHaveAttribute('data-navigation-tree', 'custom-collections');
          await panel.allLooseTracksTreeItem.click();
          await expect(looseTracksPage).toBeVisible({ timeout: 60000 });
        });
        await stepLogger.step('Choose a series in the Series tree: its header and cards show, the Loose Tracks page is gone', async () => {
          await navigationPanelActions.revealLibraryViewButton(panel.seriesViewButton);
          await panel.seriesViewButton.click();
          await expect(panel.sidebarList).toHaveAttribute('data-navigation-tree', 'series');
          const row = panel.seriesTreeItems.filter({ hasText: series.name }).first();
          await expect(row).toBeVisible({ timeout: 60000 });
          await row.click();
          await expect(looseTracksPage).toBeHidden({ timeout: 60000 });
          await expect(page).toHaveURL(new RegExp(`[?&]series=${series.mbid}`));
          await expect(galleryBar).toHaveAttribute('data-gallery-context-kind', 'series', { timeout: 60000 });
          await expect(mobile.galleryContextName).toHaveText(series.name);
          await expect(galleryBar).toBeInViewport();
          await expect(mobile.galleryCards).toHaveCount(series.count, { timeout: 60000 });
          await expect(mobile.galleryCards.first()).toBeInViewport();
          await expect(row).toHaveAttribute('aria-current', 'true');
        });
        await stepLogger.step('Back returns to the Loose Tracks page', async () => {
          await page.goBack();
          await expect(looseTracksPage).toBeVisible({ timeout: 60000 });
          await expect(page).not.toHaveURL(/[?&]series=/u);
        });
      } finally {
        await removeSeriesTreeSeries();
      }
    });
});

test.describe('FTC-MBID-041 desktop side bar collapse over a browsed tree', () => {
  test('FTC-MBID-041 on a desktop collapsing a tree only browsed is one motion: the panel keeps its tree and the rail highlight changes once', tag,
    async ({ navigationPanelActions, page, stepLogger }) => {
      test.setTimeout(300000);
      const seeded = await seedSeriesTreeSeries({ albums: 10, series: 2, lists: 0 });
      try {
        const trees = libraryTrees({ page, navigationPanelActions, phone: false, seeded });
        const panel = navigationPanelActions.navigationPanel;
        const mobile = new MobileLayoutPage(page);
        await stepLogger.step('Open the library and a series gallery', async () => {
          await trees.start();
          await navigationPanelActions.setArtistTreeFolded(false);
          await trees.openSeries();
        });
        await stepLogger.step('Open the Artists tree and choose nothing', async () => {
          await navigationPanelActions.revealLibraryViewButton(panel.artistsViewButton);
          await panel.artistsViewButton.click();
          await expect(panel.sidebarList).toHaveAttribute('data-navigation-tree', 'artists');
          await expect(mobile.allArtistsTreeEntry).toBeVisible();
        });
        await stepLogger.step('Collapse: the panel keeps the Artists tree while it shows, and Series becomes the marked button once', async () => {
          const recorder = await startFrameStateRecorder(page, mobile.sideBarCollapseProbes);
          await navigationPanelActions.setArtistTreeFolded(true);
          await expect(mobile.collapsedRailViewButton('series')).toHaveAttribute('aria-pressed', 'true');
          await expect(mobile.collapsedRailViewButton('artists')).toHaveAttribute('aria-pressed', 'false');
          await expect(panel.sidebarList).toHaveAttribute('data-navigation-tree', 'series');
          const frames = await recorder.finish();
          const shown = frames.filter(({ state }) => state.panel.visible).map(({ state }) => (
            `${state.heading.text}|${state.tree['data-navigation-tree']}|${state.rows.count}|${state.rows.text}`));
          expect(shown.length, 'the panel was on screen when the recording began').toBeGreaterThan(0);
          expect([...new Set(shown)].slice(1), 'the heading and rows did not change while the panel was on screen').toEqual([]);
          const marked = frames.map(({ state }) => state.marked['data-library-navigation-mode'] ?? null);
          expect(Math.max(...frames.map(({ state }) => state.marked.count)), 'one rail button is marked at a time').toBeLessThanOrEqual(1);
          expect(marked.filter((mode, index) => index > 0 && mode && mode !== marked[index - 1]),
            'the marked rail button changed once, to Series').toEqual(['series']);
        });
        await stepLogger.step('The series gallery stayed, and the expanded side bar shows the Series tree with its series marked', async () => {
          await expect(mobile.galleryBar).toHaveAttribute('data-gallery-context-kind', 'series');
          await expect(mobile.galleryContextName).toHaveText(seeded.largestSeries.name);
          await navigationPanelActions.setArtistTreeFolded(false, { onto: mobile.collapsedRailViewButton('series') });
          await expect(panel.sidebarList).toHaveAttribute('data-navigation-tree', 'series');
          await expect(panel.seriesTreeItems.filter({ hasText: seeded.largestSeries.name }).first())
            .toHaveAttribute('aria-current', 'true');
        });
      } finally {
        await removeSeriesTreeSeries();
      }
    });
});

test.describe('FTC-MBID-032 the order of a series', () => {
  test('FTC-MBID-032 a series gallery lists its albums by year, then by their number in the series', tag,
    async ({ navigationPanelActions, page, stepLogger }) => {
      test.setTimeout(300000);
      const seeded = await seedSeriesTreeSeries({ albums: 10, series: 2, lists: 0 });
      try {
        const expected = await orderSeriesAlbums(seeded.largestSeries.mbid);
        expect(expected).toHaveLength(seeded.largestSeries.count);
        const trees = libraryTrees({ page, navigationPanelActions, phone: false, seeded });
        const mobile = new MobileLayoutPage(page);
        await stepLogger.step('Open the library and let the Series projection answer', () => trees.start());
        await stepLogger.step('Series tree → the series: its gallery shows', () => trees.openSeries());
        await stepLogger.step('The earliest year is first; albums of one year follow their number in the series', async () => {
          await expect(mobile.galleryCardTitles).toHaveCount(expected.length);
          for (const [index, albumKey] of expected.entries()) {
            const title = mobile.galleryCardTitles.nth(index);
            await expect(title).toBeVisible();
            await expect(title).not.toHaveText('');
            await expect(title).toHaveAttribute('data-album-key', albumKey);
          }
        });
        await stepLogger.step('The order is the same after a reload', async () => {
          await page.reload();
          await expect(mobile.galleryBar).toHaveAttribute('data-gallery-context-kind', 'series', { timeout: 60000 });
          await expect(mobile.galleryContextName).toHaveText(seeded.largestSeries.name);
          await expect(mobile.galleryCardTitles).toHaveCount(expected.length, { timeout: 60000 });
          for (const [index, albumKey] of expected.entries()) {
            await expect(mobile.galleryCardTitles.nth(index)).toHaveAttribute('data-album-key', albumKey);
          }
        });
      } finally {
        await removeSeriesTreeSeries();
      }
    });
});

test.describe('FTC-MBID-033 Featured In', () => {
  test('FTC-MBID-033 a list sits under Featured In, its albums name it there, and the tree menu moves a series there and back', tag,
    async ({ navigationPanelActions, page, stepLogger }) => {
      test.setTimeout(300000);
      // One series of five and one list of five; the list is a list by its size on MusicBrainz.
      const seeded = await seedSeriesTreeSeries({ albums: 10, series: 1, lists: 1 });
      const series = seeded.largestSeries;
      const list = { ...seeded.largestList, count: 5 };
      try {
        const trees = libraryTrees({ page, navigationPanelActions, phone: false, seeded });
        const panel = navigationPanelActions.navigationPanel;
        const mobile = new MobileLayoutPage(page);
        const seriesRow = panel.seriesTreeItems.filter({ hasText: series.name });
        const openMenu = async () => {
          await seriesRow.click({ button: 'right' });
          await expect(panel.seriesTreeMenu).toBeVisible();
        };
        const menuItem = (name) => panel.seriesTreeMenu.getByRole('button', { name, exact: true });
        const openFirstAlbum = async () => {
          await mobile.galleryCardTitles.first().click();
          await expect(mobile.albumDetails).toBeVisible({ timeout: 60000 });
        };
        const closeAlbum = async () => {
          await page.keyboard.press('Escape');
          await expect(mobile.albumDetails).toBeHidden();
        };

        await stepLogger.step('Open the library and let the Series projection answer', () => trees.start());
        await stepLogger.step('The series is a series; the list is under the Featured In heading', async () => {
          await trees.showSeriesTree();
          await expect(panel.seriesTreeLabels).toHaveText(['Series', series.name, 'Featured In', list.name], { timeout: 60000 });
          await expect(panel.seriesTreeFeaturedInHeading).toBeVisible();
          await expect(panel.seriesTreeFeaturedInHeading).toHaveAttribute('aria-expanded', 'true');
        });
        await stepLogger.step('An album of the list names it under Featured In, and under no Series line', async () => {
          await trees.openSeries(list);
          await openFirstAlbum();
          await expect(mobile.albumFeaturedInLine).toBeVisible();
          await expect(mobile.albumFeaturedInLine).toContainText('Featured In');
          await expect(mobile.albumFeaturedInLine.getByRole('button', { name: list.name, exact: true })).toBeVisible();
          await expect(mobile.albumSeriesLine).toHaveCount(0);
          await closeAlbum();
        });
        await stepLogger.step('An album of the series names it under Series, and under no Featured In line', async () => {
          await trees.openSeries(series);
          await openFirstAlbum();
          await expect(mobile.albumSeriesLine).toBeVisible();
          await expect(mobile.albumSeriesLine).toContainText('Series');
          await expect(mobile.albumSeriesLine.getByRole('button', { name: series.name, exact: true })).toBeVisible();
          await expect(mobile.albumFeaturedInLine).toHaveCount(0);
          await closeAlbum();
        });
        await stepLogger.step('A right-click on the series offers Mark as Series (its kind, disabled) and Mark as Featured In', async () => {
          await trees.showSeriesTree();
          await openMenu();
          await expect(panel.seriesTreeMenuItems).toHaveText(['Mark as Series', 'Mark as Featured In']);
          await expect(menuItem('Mark as Series')).toBeDisabled();
          await expect(menuItem('Mark as Featured In')).toBeEnabled();
        });
        await stepLogger.step('Mark as Featured In moves the series under Featured In, and its album names it there', async () => {
          await menuItem('Mark as Featured In').click();
          await expect(panel.seriesTreeMenu).toBeHidden();
          await expect(panel.seriesTreeLabels).toHaveText(['Featured In', list.name, series.name], { timeout: 60000 });
          await expect(mobile.galleryCardTitles).toHaveCount(series.count, { timeout: 60000 });
          await openFirstAlbum();
          await expect(mobile.albumFeaturedInLine.getByRole('button', { name: series.name, exact: true })).toBeVisible();
          await expect(mobile.albumSeriesLine).toHaveCount(0);
          await closeAlbum();
        });
        await stepLogger.step('The menu now also offers Use MusicBrainz default, which makes it a series again', async () => {
          await trees.showSeriesTree();
          await openMenu();
          await expect(panel.seriesTreeMenuItems).toHaveText(['Mark as Series', 'Mark as Featured In', 'Use MusicBrainz default']);
          await expect(menuItem('Mark as Featured In')).toBeDisabled();
          await menuItem('Use MusicBrainz default').click();
          await expect(panel.seriesTreeMenu).toBeHidden();
          await expect(panel.seriesTreeLabels).toHaveText(['Series', series.name, 'Featured In', list.name], { timeout: 60000 });
        });
        await stepLogger.step('The choice holds after a reload: the series is a series again', async () => {
          await page.reload();
          await expectSeriesTreeAnswers(page, expect);
          await trees.showSeriesTree();
          await expect(panel.seriesTreeLabels).toHaveText(['Series', series.name, 'Featured In', list.name], { timeout: 60000 });
        });
      } finally {
        await removeSeriesTreeSeries();
      }
    });
});

test.describe('FTC-MBID-050 a series larger than one page', () => {
  test('FTC-MBID-050 a series larger than one page shows its full count at once, scrolls through to its last album with no card missing or twice, and a return from an album keeps the place', tag,
    async ({ galleryActions, navigationPanelActions, page, stepLogger }) => {
      test.setTimeout(480000);
      // One series of five and one list of 230 albums: more than the 200 of a page.
      const seeded = await seedSeriesTreeSeries({ albums: 235, series: 1, lists: 1, listSize: 230 });
      const list = seeded.largestList;
      const mobile = new MobileLayoutPage(page);
      const responses = [];
      page.on('response', (response) => {
        const url = new URL(response.url());
        if (url.pathname === '/view-data' && url.searchParams.get('series') === list.mbid) responses.push(response);
      });
      // What the server answered for the list so far: its count, and how many albums each answer held.
      const answers = () => Promise.all(responses.map(async (response) => {
        const view = await response.json();
        return { later: new URL(response.url()).searchParams.has('gallery_cursor'), count: view.album_count,
          albums: view.artist_groups.flatMap((group) => group.albums).length };
      }));
      const title = (key) => mobile.galleryCardTitle(key);
      const cardTop = async (key) => Math.round((await title(key).boundingBox()).y);
      const expectList = async () => {
        await expect(mobile.galleryBar).toHaveAttribute('data-gallery-context-kind', 'series', { timeout: 60000 });
        await expect(mobile.galleryContextName).toHaveText(list.name);
        await expect.poll(async () => (await mobile.readGalleryHeaderLayout()).subLine, { timeout: 60000 }).toContain('230 albums');
      };
      // Scrolls from the first album to the last. At every stop the cards drawn are one unbroken stretch of the series.
      const scrollThrough = async (expected) => {
        const seen = new Set();
        await expect(title(expected[0])).toBeInViewport({ timeout: 60000 });
        for (let stop = 0; stop < 150; stop += 1) {
          await expect(async () => {
            const drawn = await mobile.readGalleryCardKeys();
            const from = expected.indexOf(drawn[0]);
            expect(drawn.length).toBeGreaterThan(0);
            expect(drawn, 'the cards on screen follow each other as in the series').toEqual(expected.slice(from, from + drawn.length));
            drawn.forEach((key) => seen.add(key));
          }).toPass({ timeout: 30000 });
          const { clientHeight, hasMore, maxScrollTop, scrollTop } = await galleryActions.readGalleryScrollState();
          if (!hasMore && scrollTop >= maxScrollTop - 2) break;
          await galleryActions.scrollGalleryBy(Math.min(clientHeight, Math.max(1, maxScrollTop - scrollTop)));
          await expect.poll(async () => {
            const now = await galleryActions.readGalleryScrollState();
            return now.scrollTop > scrollTop || now.maxScrollTop > maxScrollTop || (!now.hasMore && now.scrollTop >= now.maxScrollTop - 2);
          }, { timeout: 30000 }).toBe(true);
        }
        expect([...seen], 'every album had its card').toEqual(expected);
        await expect(title(expected.at(-1))).toBeInViewport();
        await expectList();
      };
      const expectSamePlace = async (key, top) => {
        await expectList();
        await expect(title(key)).toBeInViewport({ timeout: 60000 });
        await expect.poll(async () => Math.abs((await cardTop(key)) - top), { timeout: 30000 }).toBeLessThanOrEqual(2);
        await expect(title(key)).toHaveCount(1);
      };

      try {
        const expected = await orderSeriesAlbums(list.mbid);
        expect(expected).toHaveLength(list.count);
        const last = expected.at(-1);
        const trees = libraryTrees({ page, navigationPanelActions, phone: false, seeded });
        await stepLogger.step('Open the library and the Series tree', async () => {
          await trees.start();
          await navigationPanelActions.setArtistTreeFolded(false);
          await trees.showSeriesTree();
        });
        await stepLogger.step('Open the list: its first 200 albums are loaded and its header says 230 albums', async () => {
          // The first page is more than the eight screens the gallery loads ahead, so nothing loads before a scroll.
          await page.setViewportSize({ width: 1280, height: 800 });
          const row = navigationPanelActions.navigationPanel.seriesTreeItems.filter({ hasText: list.name }).first();
          await expect(row).toBeVisible({ timeout: 60000 });
          await row.click();
          await expect(page).toHaveURL(new RegExp(`[?&]series=${list.mbid}`));
          await expectList();
          // Beside an open tree the view rail hides after 30 seconds, and the wider gallery takes one more column.
          await navigationPanelActions.foldArtistTreeAndSettle();
          await expect(title(expected[0])).toBeInViewport({ timeout: 60000 });
          await expect.poll(answers, { message: 'one answer, one page' }).toEqual([{ later: false, count: 230, albums: 200 }]);
        });
        await stepLogger.step('Scroll to the end: every album is drawn, in order, and the rest came as one more page', async () => {
          await scrollThrough(expected);
          await expect.poll(answers).toEqual([{ later: false, count: 230, albums: 200 }, { later: true, count: 230, albums: 30 }]);
        });
        await stepLogger.step('Open the last album and close it: the gallery stands where it was', async () => {
          const top = await cardTop(last);
          await title(last).click();
          await expect(mobile.albumDetails).toBeVisible({ timeout: 60000 });
          await expect(mobile.albumRows.first()).toBeVisible({ timeout: 60000 });
          await page.keyboard.press('Escape');
          await expect(mobile.albumDetails).toBeHidden();
          await expectSamePlace(last, top);
        });
        await stepLogger.step('Leave for the account page and go Back: the gallery stands where it was', async () => {
          const top = await cardTop(last);
          await page.goto('/account');
          await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible();
          await page.goBack({ waitUntil: 'domcontentloaded' });
          await expectSamePlace(last, top);
        });
        await stepLogger.step('On a phone the list scrolls to its last album, and Back from that album returns to it', async () => {
          await page.setViewportSize({ width: 390, height: 844 });
          await page.goto(`/albums?series=${list.mbid}`);
          await expectList();
          await scrollThrough(expected);
          const top = await cardTop(last);
          await title(last).click();
          await expect(mobile.albumPage).toBeVisible({ timeout: 60000 });
          await expect(mobile.albumRows.first()).toBeVisible({ timeout: 60000 });
          await mobile.backButton.click();
          await expect(mobile.albumPage).toBeHidden();
          await expectSamePlace(last, top);
        });
      } finally {
        await removeSeriesTreeSeries();
      }
    });
});
