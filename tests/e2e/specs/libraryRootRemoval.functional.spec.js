import fs from 'node:fs';
import path from 'node:path';

import { expect, test } from '../support/baseFixtures.js';
import { createLibraryRootsFixture } from '../helpers/libraryRootsFixture.js';
import { framesShowing, recordNamedElementFrames } from '../helpers/namedElementFrames.js';

const MEMBERSHIP_ARTIST = 'Roots Removal Artist';
const MEMBERSHIP_ALBUMS = Object.freeze({
  first: 'Roots Removal First Album',
  second: 'Roots Removal Second Album',
  hoard: 'Roots Removal Hoard Album',
  arrivals: 'Roots Removal Arrival Album',
});
// Only the second root holds this artist, so the Artist Tree must drop and restore it with the root.
const DEPARTING_ARTIST = 'Roots Removal Departing Artist';
const DEPARTING_ALBUM = 'Roots Removal Departing Album';
// Deleted on disk before the root is removed, so it already shows "Album not found".
const MISSING_ALBUM = 'Roots Removal Missing Album';

// Owner-reported 2026-11-29 (FTC-LIBROOTS-026): removing a library root in Settings › Integrations › Library takes
// that root's albums out of the gallery, search, the Artist Tree and Problematic Files, without a single frame of
// them, an album already shown as "Album not found" included; its folder stays on disk, and adding the root back
// brings the albums back.
test('FTC-LIBROOTS-026 removing a root hides its albums from the gallery, search, the Artist Tree and Problematic Files until it is added back', {
  tag: '@area:integrations',
}, async ({
  page, appBarActions, galleryActions, libraryFilesystemWatcherActions, libraryRootsActions, navigationPanelActions, searchToolbarActions,
  settingsModalAppBarActions, stepLogger, utilityProblematicFilesActions, utilityTabBarActions,
}) => {
  test.setTimeout(600000);
  const { albumCard } = galleryActions.galleryPage;
  const { navigationPanel } = navigationPanelActions;
  const problematicTab = utilityProblematicFilesActions.utilityProblematicFilesTab;
  const removedTargets = {
    secondCard: { selector: albumCard.cardSelector, labelSelector: albumCard.titleButtonSelector, name: MEMBERSHIP_ALBUMS.second },
    departingCard: { selector: albumCard.cardSelector, labelSelector: albumCard.titleButtonSelector, name: DEPARTING_ALBUM },
    missingCard: { selector: albumCard.cardSelector, labelSelector: albumCard.titleButtonSelector, name: MISSING_ALBUM },
    departingArtist: { selector: navigationPanel.sidebarArtistSelectorByName(DEPARTING_ARTIST), name: '' },
    secondProblem: {
      selector: problematicTab.listItemSelector, labelSelector: problematicTab.listItemTitleSelector, name: MEMBERSHIP_ALBUMS.second,
    },
    missingProblem: {
      selector: problematicTab.listItemSelector, labelSelector: problematicTab.listItemTitleSelector, name: MISSING_ALBUM,
    },
  };
  let before;
  let fixture;
  let roots;
  let paths;
  const openSearch = async (query) => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(query, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(query);
  };
  const openMembership = () => openSearch(MEMBERSHIP_ARTIST);
  const expectAlbums = async (visible) => {
    for (const [key, album] of Object.entries(MEMBERSHIP_ALBUMS)) {
      await expect(albumCard.cardByAlbumName(album)).toHaveCount(visible.includes(key) ? 1 : 0, { timeout: 60000 });
    }
  };
  // Every frame from a fresh gallery through the search settling: the removed root's albums and its artist
  // are never shown. One search per load, as a person opening the app would.
  const expectRemovedNeverShown = async (query, expectSettled) => {
    await galleryActions.goto('/?surface=albums');
    const recording = await recordNamedElementFrames(page, removedTargets);
    let frames;
    try {
      await galleryActions.waitForGalleryReady();
      await searchToolbarActions.search(query, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(query);
      await expectSettled();
    } finally {
      frames = await recording.finish();
    }
    expect(frames.length).toBeGreaterThan(1);
    expect(framesShowing(frames, ['secondCard', 'departingCard', 'missingCard', 'departingArtist'])).toEqual([]);
  };
  // Problematic Files, searched by the shared artist: every listed title, and every frame of the list.
  const readProblemTitles = async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady();
    const recording = await recordNamedElementFrames(page, removedTargets);
    let frames;
    let titles;
    try {
      await utilityProblematicFilesActions.search(MEMBERSHIP_ARTIST);
      await utilityProblematicFilesActions.waitForSearchResults(MEMBERSHIP_ARTIST);
      titles = (await utilityProblematicFilesActions.readCompleteListItems()).map((item) => item.title);
    } finally {
      frames = await recording.finish();
    }
    return { titles, frames };
  };
  const listed = (titles, album) => titles.some((title) => title.includes(album));
  try {
    await stepLogger.step('Main, Hoard and New Arrivals roots saved together list every album everywhere', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await libraryRootsActions.open();
      before = await libraryRootsActions.readSettings();
      fixture = createLibraryRootsFixture(await libraryRootsActions.readPickerBase());
      roots = {
        first: fixture.root('Roots E2E Removal First'),
        second: fixture.root('Roots E2E Removal Second'),
        hoard: fixture.root('Roots E2E Removal Hoard'),
        arrivals: fixture.root('Roots E2E Removal Arrivals'),
      };
      for (const [key, album] of Object.entries(MEMBERSHIP_ALBUMS)) {
        // The second root's album has no year, so Problematic Files lists it.
        await fixture.album({
          directory: path.join(roots[key], album), artist: MEMBERSHIP_ARTIST, album,
          year: key === 'second' ? null : 2008, titles: [`${key} Removal Signal`],
        });
      }
      await fixture.album({
        directory: path.join(roots.second, MISSING_ALBUM), artist: MEMBERSHIP_ARTIST, album: MISSING_ALBUM, year: 2007,
        titles: ['Missing Removal Signal'],
      });
      await fixture.album({
        directory: path.join(roots.second, DEPARTING_ALBUM), artist: DEPARTING_ARTIST, album: DEPARTING_ALBUM, year: 2009,
        titles: ['Departing Removal Signal'],
      });
      paths = {};
      for (const [key, title] of [['first', 'Main Library'], ['second', 'Main Library'], ['hoard', 'Hoard'], ['arrivals', 'New Arrivals']]) {
        paths[key] = await libraryRootsActions.chooseRoot(title, path.basename(roots[key]));
      }
      await libraryRootsActions.saveAndIndex();
      await openMembership();
      await expectAlbums(['first', 'second', 'hoard', 'arrivals']);
      await expect(albumCard.cardByAlbumName(MISSING_ALBUM)).toHaveCount(1);
      await openSearch(DEPARTING_ARTIST);
      await expect(albumCard.cardByAlbumName(DEPARTING_ALBUM)).toHaveCount(1, { timeout: 60000 });
      await expect(navigationPanel.sidebarArtistByName(DEPARTING_ARTIST)).toHaveCount(1);
    });

    await stepLogger.step('An album deleted on disk shows Album not found before its root is removed', async () => {
      const { inventory_mutation_revision: revision } = await libraryFilesystemWatcherActions.readStatus();
      fs.rmSync(path.join(roots.second, MISSING_ALBUM), { recursive: true });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(revision);
      await openMembership();
      await expect(albumCard.artboxByAlbumName(MISSING_ALBUM)).toHaveAttribute('data-album-artbox-state', 'missing', { timeout: 60000 });
      const { titles } = await readProblemTitles();
      expect(listed(titles, MEMBERSHIP_ALBUMS.second)).toBe(true);
      expect(listed(titles, MISSING_ALBUM)).toBe(true);
    });

    await stepLogger.step('Removing a root hides only its album from the gallery and the artist tree', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await libraryRootsActions.open();
      await libraryRootsActions.removeRoot('Main Library', paths.second);
      await libraryRootsActions.saveAndIndex();
      await openMembership();
      await expectAlbums(['first', 'hoard', 'arrivals']);
      await expect(appBarActions.appBar.errorToasts).toHaveCount(0);
      await expect(navigationPanelActions.navigationPanel.sidebarArtistByName(MEMBERSHIP_ARTIST)).toHaveCount(1);
      expect(fs.existsSync(path.join(roots.second, MEMBERSHIP_ALBUMS.second))).toBe(true);
      expect(fs.existsSync(path.join(roots.second, DEPARTING_ALBUM))).toBe(true);
    });

    await stepLogger.step('No frame of the gallery, search or Artist Tree shows the removed root', async () => {
      await expectRemovedNeverShown(MEMBERSHIP_ARTIST, async () => {
        await expectAlbums(['first', 'hoard', 'arrivals']);
        await expect(albumCard.cardByAlbumName(MISSING_ALBUM)).toHaveCount(0);
      });
      await expectRemovedNeverShown(DEPARTING_ARTIST, async () => {
        await expect(albumCard.cardByAlbumName(DEPARTING_ALBUM)).toHaveCount(0);
        await expect(navigationPanel.sidebarArtistByName(DEPARTING_ARTIST)).toHaveCount(0);
      });
    });

    await stepLogger.step('Problematic Files no longer lists the removed root, in any frame', async () => {
      const { titles, frames } = await readProblemTitles();
      expect(listed(titles, MEMBERSHIP_ALBUMS.second)).toBe(false);
      expect(listed(titles, MISSING_ALBUM)).toBe(false);
      expect(frames.length).toBeGreaterThan(1);
      expect(framesShowing(frames, ['secondProblem', 'missingProblem'])).toEqual([]);
    });

    await stepLogger.step('Adding the root back brings its album back', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await libraryRootsActions.open();
      await libraryRootsActions.chooseRoot('Main Library', path.basename(roots.second));
      await libraryRootsActions.saveAndIndex();
      await openMembership();
      await expectAlbums(['first', 'second', 'hoard', 'arrivals']);
      await expect(albumCard.artboxByAlbumName(MEMBERSHIP_ALBUMS.second)).not.toHaveAttribute('data-album-artbox-state', 'missing');
      await expect(albumCard.artboxByAlbumName(MISSING_ALBUM)).toHaveAttribute('data-album-artbox-state', 'missing');
      await openSearch(DEPARTING_ARTIST);
      await expect(albumCard.cardByAlbumName(DEPARTING_ALBUM)).toHaveCount(1, { timeout: 60000 });
      await expect(navigationPanel.sidebarArtistByName(DEPARTING_ARTIST)).toHaveCount(1);
      const { titles } = await readProblemTitles();
      expect(listed(titles, MEMBERSHIP_ALBUMS.second)).toBe(true);
      expect(listed(titles, MISSING_ALBUM)).toBe(true);
    });
  } finally {
    if (before) {
      await galleryActions.goto();
      await libraryRootsActions.restore(before);
    }
    fixture?.cleanup();
  }
});
