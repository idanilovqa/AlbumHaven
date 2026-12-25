import { expect, test } from '../support/baseFixtures.js';
import { NavigationFrameActions } from '../actions/navigationFrameActions.js';
import { PointerMenuActions } from '../actions/pointerMenuActions.js';
import { ProblematicSearchFrames } from '../poms/problematicSearchFrames.js';
import { recordAppRequests } from '../helpers/appRequestRecorder.js';
import {
  framesWithTreeOutside,
  keepsOrderOf,
  repaintsAfterFirstPopulatedFrame,
} from '../helpers/navigationFrameChecks.js';

// Owner defects REC-007, REC-007-EXACT, SEARCH-CLEAR-APPLY, MAIN-MERGE-BLUR-01, NEW-SEARCH-CLEAR-01:
// emptying the field applies nothing until the user clicks outside; then the whole tree returns
// with the artist still selected and in view, and the gallery is not reloaded.
const CLEAR_ROUNDS = Object.freeze([
  { query: 'Neal Morse', selected: 'Neal Morse' },
  { query: 'flower kings', selected: 'The Flower Kings' },
]);
// SMALL-15, SEARCH-URL-SAME-01, INT-022: a word many unrelated artists share.
const SHARED_WORD_QUERY = 'signal';
const SHARED_WORD_URL = `/?surface=albums&q=${SHARED_WORD_QUERY}`;
// SMALL-10, PERF-8, BUGFIX-13 (gallery): a query that matches nothing.
const NO_MATCH_QUERY = 'attt';
const FAMILY_ARTIST = 'Transatlantic';

test('FTC-SEARCH-NAV-050 an emptied search applies only on a click outside and restores the full tree with the artist kept', {
  tag: '@area:gallery-search',
}, async ({ galleryActions, navigationPanelActions, page, searchToolbarActions, stepLogger }, testInfo) => {
  const frames = new NavigationFrameActions(page, testInfo);

  const root = await stepLogger.step('Open the library and record its complete Artist Tree', async () => {
    await galleryActions.goto('/');
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.waitForAllArtistsVisibility(true);
    const settled = await frames.readSettled();
    expect(settled.tree.length).toBeGreaterThan(CLEAR_ROUNDS.length);
    expect(settled.allArtistsActive).toBe(true);
    return settled;
  });

  await stepLogger.step('SEARCH-EMPTY-NO-RELOAD: an empty search on an unsearched gallery sends nothing and changes nothing', async () => {
    const requests = recordAppRequests(page);
    const recording = await frames.record();
    await searchToolbarActions.submitEmptySearch();
    await searchToolbarActions.clickOutsideSearch();
    await frames.holdStill(1500);
    const recorded = await recording.finish();
    expect(requests.stop()).toEqual([]);
    expect(framesWithTreeOutside(recorded, [root.tree])).toEqual([]);
    expect(recorded.filter(frame => frame.loaderVisible || !frame.allArtistsActive)).toEqual([]);
    // No card the gallery showed is removed or replaced (its own next page may still append cards).
    expect(recorded.filter(frame => recorded[0].cardNodes.some(node => !frame.cardNodes.includes(node)))).toEqual([]);
    await searchToolbarActions.waitForQuery('');
  });

  for (const { query, selected } of CLEAR_ROUNDS) {
    const searched = await stepLogger.step(`Search "${query}" and keep its best match selected`, async () => {
      await searchToolbarActions.search(query, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(query);
      await navigationPanelActions.waitForSidebarSelection(selected);
      await galleryActions.waitForSelectedArtistGallery(selected, { queryValue: query });
      const settled = await frames.readSettled();
      expect(settled.tree).toContain(selected);
      expect(settled.tree).not.toEqual(root.tree);
      return settled;
    });

    const recording = await frames.record();
    const requests = recordAppRequests(page);
    await stepLogger.step(`Empty the "${query}" field: nothing applies while the field keeps focus`, async () => {
      await searchToolbarActions.emptySearchFieldAndHold(1000);
      const pending = await recording.read();
      expect(requests.read()).toEqual([]);
      expect(framesWithTreeOutside(pending, [searched.tree])).toEqual([]);
      expect(pending.filter(frame => frame.loaderVisible || frame.allArtistsActive)).toEqual([]);
      expect(pending.filter(frame => JSON.stringify(frame.cardNodes) !== JSON.stringify(pending[0].cardNodes))).toEqual([]);
      expect(pending[0].cardTitles).toEqual(searched.cardTitles);
      expect(new URL(page.url()).searchParams.get('q')).toBe(query);
    });

    await stepLogger.step(`Click outside: the whole tree returns with ${selected} selected and in view, without a reload`, async () => {
      await searchToolbarActions.clickOutsideSearch();
      await searchToolbarActions.waitForQuery('');
      await navigationPanelActions.waitForSidebarSelection(selected);
      await navigationPanelActions.waitForActiveSelectionInViewport();
      const recorded = await frames.finishWhenQuiet(recording);
      const viewRequests = requests.stop();
      const settled = recorded.at(-1);
      expect(settled.tree).toEqual(root.tree);
      expect(settled.activeArtist).toBe(selected);
      // Every painted tree is the searched one or the complete one: never a partial or random list.
      expect(framesWithTreeOutside(recorded, [searched.tree, root.tree])).toEqual([]);
      expect(recorded.filter(frame => frame.loaderVisible || frame.allArtistsActive
        || (frame.activeArtist && frame.activeArtist !== selected))).toEqual([]);
      // The selected artist's mounted gallery stays: no card is removed, replaced or blanked.
      expect(recorded.filter(frame => !frame.galleryVisible
        || JSON.stringify(frame.cardNodes) !== JSON.stringify(recorded[0].cardNodes))).toEqual([]);
      expect(viewRequests.length).toBeLessThanOrEqual(1);
      for (const request of viewRequests) {
        const url = new URL(request, 'http://app.local');
        expect(url.searchParams.has('q')).toBe(false);
        expect(url.searchParams.get('artist')).toBe(selected);
      }
    });
  }
});

test('FTC-SEARCH-NAV-051 a typed search a search link and a reload show the same alphabetical tree and albums and the reload paints once', {
  tag: '@area:gallery-search',
}, async ({ freshBrowserSession, galleryActions, navigationPanelActions, page, searchToolbarActions, stepLogger }, testInfo) => {
  const frames = new NavigationFrameActions(page, testInfo);

  const root = await stepLogger.step('Open the library and record its complete Artist Tree', async () => {
    await galleryActions.goto('/');
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.waitForAllArtistsVisibility(true);
    return frames.readSettled();
  });

  await stepLogger.step('UI-SUBTITLE: the Gallery header summary has even space on both sides of every separator', async () => {
    const gaps = await frames.readSummarySeparatorGaps();
    expect(gaps.length).toBeGreaterThan(0);
    expect(gaps.filter(({ before, after }) => Math.abs(before - after) > 1)).toEqual([]);
  });

  await stepLogger.step('INT-001: the Gallery header stays on screen, unchanged, on every frame while a search is typed', async () => {
    const recording = await frames.record();
    await searchToolbarActions.typeDraftQuery(SHARED_WORD_QUERY);
    const typed = await recording.finish();
    expect(typed.length).toBeGreaterThan(0);
    expect(typed.filter(frame => frame.contextName !== root.contextName || frame.summary === null)).toEqual([]);
  });

  const typed = await stepLogger.step('SMALL-15: the typed search tree keeps library order and selects one best match in view', async () => {
    await searchToolbarActions.submitDraftWithEnter();
    await searchToolbarActions.waitForQuery(SHARED_WORD_QUERY);
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.waitForActiveSelectionInViewport();
    const settled = await frames.readSettled();
    expect(settled.tree.length).toBeGreaterThanOrEqual(3);
    expect(keepsOrderOf(settled.tree, root.tree)).toBe(true);
    expect(settled.tree).toContain(settled.activeArtist);
    expect(settled.cardTitles.length).toBeGreaterThan(0);
    return settled;
  });

  const linked = await stepLogger.step('SEARCH-URL-SAME-01: the same search opened from its link shows the same tree, selection and albums', async () => {
    const session = await freshBrowserSession.create();
    const sessionFrames = new NavigationFrameActions(session.page, testInfo);
    await session.galleryActions.goto(SHARED_WORD_URL);
    await session.galleryActions.waitForGalleryReady();
    await session.searchToolbarActions.waitForQuery(SHARED_WORD_QUERY);
    const settled = await sessionFrames.readSettled();
    // The leading albums: a fresh window can lay out a different number of columns, so not every mounted card.
    expect({
      tree: settled.tree, activeArtist: settled.activeArtist, contextName: settled.contextName, albums: settled.cardTitles.slice(0, 8),
    }).toEqual({
      tree: typed.tree, activeArtist: typed.activeArtist, contextName: typed.contextName, albums: typed.cardTitles.slice(0, 8),
    });
    return settled;
  });

  await stepLogger.step('SEARCH-RELOAD-SAME-TREE and INT-022: a reload paints the same search once, with no blink or second render', async () => {
    const recording = await frames.reloadAndRecord();
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.waitForQuery(SHARED_WORD_QUERY);
    await frames.holdStill(3000);
    const recorded = await frames.finishWhenQuiet(recording);
    const { first, repaints } = repaintsAfterFirstPopulatedFrame(recorded);
    expect(first).not.toBeNull();
    expect(repaints).toEqual([]);
    const settled = recorded.at(-1);
    expect({
      tree: settled.tree, activeArtist: settled.activeArtist, contextName: settled.contextName, albums: settled.cardTitles.slice(0, 8),
    }).toEqual({
      tree: linked.tree, activeArtist: linked.activeArtist, contextName: linked.contextName, albums: linked.cardTitles.slice(0, 8),
    });
  });
});

test('FTC-GALLERY-NAV-050 Home after a search with no match resets the tree gallery family panel and search and stays put', {
  tag: '@area:gallery-search',
}, async ({ appBarActions, artistFamilyActions, galleryActions, navigationPanelActions, page, searchToolbarActions, stepLogger }, testInfo) => {
  const frames = new NavigationFrameActions(page, testInfo);

  await stepLogger.step('SMALL-10 and UI-STICKY-TREE: select an artist with a family, open Artist Family, and scroll the tree', async () => {
    await galleryActions.goto('/');
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.selectSidebarArtistByName(FAMILY_ARTIST);
    await navigationPanelActions.waitForSidebarSelection(FAMILY_ARTIST);
    await galleryActions.waitForSelectedArtistGallery(FAMILY_ARTIST);
    await artistFamilyActions.waitForViewReady(FAMILY_ARTIST);
    await artistFamilyActions.expand();
    await artistFamilyActions.waitForVisible();
    const headerTop = await frames.readTreeHeaderTop();
    await navigationPanelActions.scrollArtistTreeToEnd();
    const settled = await frames.readSettled();
    expect(settled.treeScrollTop).toBeGreaterThan(0);
    // UI-STICKY-TREE: the tree header stays where it was while the list scrolls under it.
    expect(Math.abs((await frames.readTreeHeaderTop()) - headerTop)).toBeLessThanOrEqual(0.5);
  });

  await stepLogger.step('BUGFIX-13: a search with no match says Nothing found and then stays still', async () => {
    const recording = await frames.record();
    await searchToolbarActions.search(NO_MATCH_QUERY, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(NO_MATCH_QUERY);
    await expect.poll(async () => (await recording.read()).at(-1)?.loaderTitle).toBe('Nothing found');
    const requests = recordAppRequests(page);
    await frames.holdStill(2000);
    const recorded = await recording.finish();
    const answered = recorded.findIndex(frame => frame.loaderTitle === 'Nothing found');
    // Once it says Nothing found it never goes back to searching or loading.
    expect(recorded.slice(answered).filter(frame => frame.loaderTitle !== 'Nothing found')).toEqual([]);
    expect(requests.stop()).toEqual([]);
  });

  const home = await stepLogger.step('SMALL-10: Home resets the tree, the gallery, Artist Family and the search', async () => {
    const recording = await frames.record();
    await appBarActions.openLibraryHome();
    await searchToolbarActions.waitForQuery('');
    await navigationPanelActions.waitForAllArtistsVisibility(true);
    await galleryActions.waitForGalleryReady();
    await artistFamilyActions.waitForHidden();
    const recorded = await frames.finishWhenQuiet(recording);
    const settled = recorded.at(-1);
    expect(settled).toMatchObject({ allArtistsActive: true, activeArtist: '', treeScrollTop: 0, galleryScrollTop: 0 });
    expect(new URL(page.url()).searchParams.get('q')).toBeNull();
    expect(new URL(page.url()).searchParams.get('artist')).toBeNull();
    return settled;
  });

  await stepLogger.step('PERF-8: the Home gallery stays put afterwards and does not run away loading artists', async () => {
    const recording = await frames.record();
    await frames.holdStill(3000);
    const recorded = await recording.finish();
    expect(recorded.filter(frame => frame.galleryScrollTop !== home.galleryScrollTop
      || frame.treeScrollTop !== home.treeScrollTop
      || frame.contextName !== home.contextName
      || frame.cardTitles[0] !== home.cardTitles[0])).toEqual([]);
  });
});

test('FTC-UTIL-PROBLEMS-050 a Problematic Files search with no match says Nothing found and stops', {
  tag: '@area:problematic-files',
}, async ({ galleryActions, page, settingsModalAppBarActions, stepLogger, utilityProblematicFilesActions, utilityTabBarActions }, testInfo) => {
  const listFrames = new ProblematicSearchFrames(page, testInfo);
  const frames = new NavigationFrameActions(page, testInfo);

  await stepLogger.step('Open Problematic Files with its first page listed', async () => {
    await galleryActions.goto('/');
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
    // The first page is listed while its Artist page is still being read, and until that answers the list truly
    // says "Loading more results…" under its last row. The search starts from a list at rest, so every frame
    // recorded below belongs to the search.
    await utilityProblematicFilesActions.waitForListAtRest();
  });

  await stepLogger.step('BUGFIX-13: "attt" ends on Nothing found, never on Loading more results, and sends nothing more', async () => {
    const recording = await listFrames.start();
    await utilityProblematicFilesActions.search(NO_MATCH_QUERY);
    await expect.poll(async () => (await recording.read()).at(-1)?.message, { timeout: 30000 }).toBe('Nothing found.');
    const requests = recordAppRequests(page, ['/utilities/problematic-files', '/utilities/problematic-files/detail']);
    await frames.holdStill(2000);
    const recorded = await recording.finish();
    expect(requests.stop()).toEqual([]);
    expect(recorded.filter(frame => frame.message === 'Loading more results…')).toEqual([]);
    const answered = recorded.findIndex(frame => frame.message === 'Nothing found.');
    expect(recorded.slice(answered).filter(frame => frame.message !== 'Nothing found.' || frame.rows !== 0)).toEqual([]);
  });
});

test('FTC-GALLERY-NAV-051 context menus opened just above the player open above it', {
  tag: '@area:gallery-search',
}, async ({ galleryActions, page, stepLogger }, testInfo) => {
  const menus = new PointerMenuActions(page, testInfo);
  const { pointerMenus } = menus;

  await stepLogger.step('Open the library', async () => {
    await galleryActions.goto('/');
    await galleryActions.waitForGalleryReady();
    await expect(pointerMenus.player).toBeVisible();
  });

  for (const [surface, targetSelector, menu] of [
    ['album card', pointerMenus.albumCardSelector, pointerMenus.albumCardMenu],
    ['Artist Tree row', pointerMenus.artistTreeRowSelector, pointerMenus.artistTreeMenu],
  ]) {
    await stepLogger.step(`MENUS-ABOVE-PLAYER: an ${surface} menu opened at the player's edge sits fully above the player`, async () => {
      const placement = await menus.openMenuJustAbovePlayer(targetSelector, menu);
      expect(placement.menuBottom).toBeLessThanOrEqual(placement.playerTop);
      expect(placement.menuTop).toBeGreaterThanOrEqual(0);
      expect(placement.menuRight).toBeLessThanOrEqual(placement.viewportWidth);
      await menus.closeMenu(menu);
    });
  }
});

test('FTC-SEARCH-NAV-054 a dropped connection keeps the selected artist its mounted gallery and its position', {
  tag: '@area:gallery-search',
}, async ({ galleryActions, navigationPanelActions, page, stepLogger }, testInfo) => {
  const frames = new NavigationFrameActions(page, testInfo);
  const selected = CLEAR_ROUNDS[0].selected;

  const before = await stepLogger.step('Select an artist', async () => {
    await galleryActions.goto('/');
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.selectSidebarArtistByName(selected);
    await navigationPanelActions.waitForSidebarSelection(selected);
    await galleryActions.waitForSelectedArtistGallery(selected);
    return frames.readSettled();
  });

  await stepLogger.step('REC-003: ten seconds offline and the reconnect change neither the selection, the cards nor the scroll', async () => {
    const recording = await frames.record();
    await frames.dropConnectionFor(10000);
    await frames.holdStill(5000);
    const recorded = await frames.finishWhenQuiet(recording);
    expect(recorded.filter(frame => frame.activeArtist !== selected || frame.allArtistsActive
      || frame.loaderVisible || !frame.galleryVisible
      || recorded[0].cardNodes.some(node => !frame.cardNodes.includes(node))
      || frame.galleryScrollTop !== before.galleryScrollTop
      || frame.contextName !== before.contextName)
      .map(({ at, activeArtist, loaderVisible, galleryScrollTop, contextName }) => ({
        at, activeArtist, loaderVisible, galleryScrollTop, contextName,
      }))).toEqual([]);
    expect(recorded.at(-1).cardTitles).toEqual(before.cardTitles);
  });
});
