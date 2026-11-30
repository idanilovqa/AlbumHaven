import fs from 'node:fs';
import path from 'node:path';

import { expect, test } from '../support/baseFixtures.js';
import { createLibraryRootsFixture, unplugOwnedRoot } from '../helpers/libraryRootsFixture.js';
import {
  countScanCycles, recordAlbumCardFrames, recordScanIndicatorFrames, recordWatcherWarningFrames,
} from '../helpers/libraryRootFrames.js';

const CLEANUP_QUERY = 'Roots Cleanup';
const ARRIVAL_ARTIST = 'Roots Cleanup Arrival Artist';
const ARRIVAL_ALBUM = 'Roots Cleanup Arrival Album';
const HOARD_ARTIST = 'Roots Cleanup Hoard Artist';
const HOARD_ALBUM = 'Roots Cleanup Hoard Album';

// Owner rule (2026-11-08, corrected 2026-11-18; REC-006, REC-014): an untouched New Arrivals album whose
// files are deleted leaves the library by itself, with no "Album not found" card, while a deleted Hoard
// album (like a Main Library one) keeps its card with "Album not found" until the owner confirms removal.
test('FTC-LIBROOTS-022 a deleted New Arrivals album leaves by itself while a deleted Hoard album waits for confirmed removal', {
  tag: '@area:album-details',
}, async ({
  galleryActions, libraryFilesystemWatcherActions, libraryRootsActions, navigationPanelActions,
  searchToolbarActions, stepLogger, trackModalActions,
}) => {
  test.setTimeout(420000);
  const { albumCard } = galleryActions.galleryPage;
  const { navigationPanel } = navigationPanelActions;
  const { trackModal } = trackModalActions;
  let before;
  let fixture;
  let roots;
  // A search that names one artist opens that artist; the shared prefix lists both in the tree.
  const openSearch = async (query) => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(query, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(query);
  };
  try {
    await stepLogger.step('Save a New Arrivals root and a Hoard root, each holding one album', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await libraryRootsActions.open();
      before = await libraryRootsActions.readSettings();
      fixture = createLibraryRootsFixture(await libraryRootsActions.readPickerBase());
      roots = { arrivals: fixture.root('Roots E2E Cleanup Arrivals'), hoard: fixture.root('Roots E2E Cleanup Hoard') };
      await fixture.album({
        directory: path.join(roots.arrivals, ARRIVAL_ALBUM), artist: ARRIVAL_ARTIST, album: ARRIVAL_ALBUM, year: 2022,
        titles: ['Arrival Cleanup Signal'],
      });
      await fixture.album({
        directory: path.join(roots.hoard, HOARD_ALBUM), artist: HOARD_ARTIST, album: HOARD_ALBUM, year: 2012,
        titles: ['Hoard Cleanup Signal'],
      });
      await libraryRootsActions.chooseRoot('New Arrivals', path.basename(roots.arrivals));
      await libraryRootsActions.chooseRoot('Hoard', path.basename(roots.hoard));
      await libraryRootsActions.saveAndIndex();
      await openSearch(CLEANUP_QUERY);
      await expect(navigationPanel.sidebarArtistByName(ARRIVAL_ARTIST)).toHaveCount(1, { timeout: 60000 });
      await expect(navigationPanel.sidebarArtistByName(HOARD_ARTIST)).toHaveCount(1);
      await openSearch(HOARD_ARTIST);
      await expect(albumCard.cardByAlbumName(HOARD_ALBUM)).toHaveAttribute('data-library-sources', 'hoard', { timeout: 60000 });
      await openSearch(ARRIVAL_ARTIST);
      await expect(albumCard.cardByAlbumName(ARRIVAL_ALBUM)).toHaveAttribute('data-library-sources', 'new_arrivals', { timeout: 60000 });
    });

    await stepLogger.step('Deleting the New Arrivals folder removes its card live, never showing it as missing', async () => {
      const recording = await recordAlbumCardFrames(albumCard, ARRIVAL_ALBUM);
      let frames;
      try {
        const { inventory_mutation_revision: revision } = await libraryFilesystemWatcherActions.readStatus();
        fs.rmSync(path.join(roots.arrivals, ARRIVAL_ALBUM), { recursive: true });
        await libraryFilesystemWatcherActions.waitForRevisionAfter(revision);
        await expect(albumCard.cardByAlbumName(ARRIVAL_ALBUM)).toHaveCount(0, { timeout: 60000 });
      } finally {
        frames = await recording.finish();
      }
      expect(frames.some((frame) => frame.cards === 1)).toBe(true);
      expect(frames.filter((frame) => frame.artboxStates.includes('missing') || frame.missingAlerts > 0)).toEqual([]);
      await expect(navigationPanel.sidebarArtistByName(ARRIVAL_ARTIST)).toHaveCount(0, { timeout: 60000 });
      await openSearch(CLEANUP_QUERY);
      await expect(navigationPanel.sidebarArtistByName(HOARD_ARTIST)).toHaveCount(1, { timeout: 60000 });
      await expect(navigationPanel.sidebarArtistByName(ARRIVAL_ARTIST)).toHaveCount(0);
      await expect(albumCard.cardByAlbumName(ARRIVAL_ALBUM)).toHaveCount(0);
    });

    await stepLogger.step('Deleting the Hoard folder keeps its card with Album not found', async () => {
      await openSearch(HOARD_ARTIST);
      await expect(albumCard.cardByAlbumName(HOARD_ALBUM)).toHaveCount(1, { timeout: 60000 });
      const { inventory_mutation_revision: revision } = await libraryFilesystemWatcherActions.readStatus();
      fs.rmSync(path.join(roots.hoard, HOARD_ALBUM), { recursive: true });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(revision);
      await expect(albumCard.artboxByAlbumName(HOARD_ALBUM)).toHaveAttribute('data-album-artbox-state', 'missing', { timeout: 60000 });
      const alert = albumCard.missingAlertByAlbumName(HOARD_ALBUM);
      await alert.root.hover();
      await expect(alert.text).toHaveText('Album not found');
      await openSearch(HOARD_ARTIST);
      await expect(albumCard.artboxByAlbumName(HOARD_ALBUM)).toHaveAttribute('data-album-artbox-state', 'missing');
    });

    await stepLogger.step('Confirming the removal takes the Hoard card away for good', async () => {
      await galleryActions.clickAlbumDetailsByAlbumName(HOARD_ALBUM);
      await expect(trackModal.missingAlert).toContainText('Album details unavailable', { timeout: 60000 });
      await trackModal.removeMissingAlbumButton.click();
      await expect(trackModal.appConfirmDialog.overlay).toBeVisible();
      await trackModal.appConfirmDialog.acceptButton.click();
      await expect(trackModal.dialog).toBeHidden({ timeout: 60000 });
      await expect(albumCard.cardByAlbumName(HOARD_ALBUM)).toHaveCount(0);
      // A fresh load; the search now finds nothing, so the gallery is ready before it runs.
      await openSearch(CLEANUP_QUERY);
      await expect(navigationPanel.sidebarArtistByName(HOARD_ARTIST)).toHaveCount(0, { timeout: 60000 });
      await expect(albumCard.cardByAlbumName(HOARD_ALBUM)).toHaveCount(0);
    });
  } finally {
    if (before) await libraryRootsActions.restore(before);
    fixture?.cleanup();
  }
});

const HEALTH_ARTIST = 'Roots Health Artist';
const UNPLUGGED_ALBUM = 'Roots Health Unplugged Album';
const LATE_ALBUM = 'Roots Health Late Album';
const WATCHER_WARNING = 'Library watcher needs attention';

// Catalog FTC-LIBROOTS-019 (watcher health) and UI-023 / S-ROOT-3: an unplugged root keeps its albums
// and raises the watcher warning; a dismissed warning stays dismissed through a real watcher
// reconciliation; plugging the drive back and running Full Rescan clears the warning.
test('FTC-LIBROOTS-023 an unplugged root keeps its albums and a dismissed watcher warning stays dismissed until Full Rescan recovers it', {
  tag: '@area:album-details',
}, async ({
  page, appBarActions, galleryActions, libraryFilesystemWatcherActions, libraryRootsActions, managedAppLifecycle,
  scanPageActions, searchToolbarActions, stepLogger, trackModalActions,
}) => {
  test.setTimeout(480000);
  const { albumCard } = galleryActions.galleryPage;
  let before;
  let fixture;
  let roots;
  let drive;
  const openHealthArtist = async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(HEALTH_ARTIST, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(HEALTH_ARTIST);
  };
  try {
    await stepLogger.step('Save two Main Library roots; one holds an album', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await libraryRootsActions.open();
      before = await libraryRootsActions.readSettings();
      fixture = createLibraryRootsFixture(await libraryRootsActions.readPickerBase());
      roots = { drive: fixture.root('Roots E2E Health Drive'), steady: fixture.root('Roots E2E Health Steady') };
      await fixture.album({
        directory: path.join(roots.drive, UNPLUGGED_ALBUM), artist: HEALTH_ARTIST, album: UNPLUGGED_ALBUM, year: 2014,
        titles: ['Unplugged Signal One', 'Unplugged Signal Two'],
      });
      await libraryRootsActions.chooseRoot('Main Library', path.basename(roots.drive));
      await libraryRootsActions.chooseRoot('Main Library', path.basename(roots.steady));
      await libraryRootsActions.saveAndIndex();
      await openHealthArtist();
      await galleryActions.waitForAlbumVisible(UNPLUGGED_ALBUM, { timeout: 60000 });
    });

    // A drive unplugged while the app is down (a laptop started without its USB drive); a renamed
    // folder keeps an open Windows watch handle, so it cannot stand in for a live unplug.
    await stepLogger.step('Starting with the drive unplugged raises the watcher warning and keeps the album', async () => {
      await managedAppLifecycle.stop();
      try {
        drive = unplugOwnedRoot(roots.drive);
      } finally {
        await managedAppLifecycle.restart();
      }
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await expect(libraryRootsActions.watcherWarning).toBeVisible({ timeout: 60000 });
      await openHealthArtist();
      await expect(albumCard.cardByAlbumName(UNPLUGGED_ALBUM)).toHaveCount(1);
      await expect(appBarActions.appBar.scanIndicator).toHaveClass(/is-warning/u, { timeout: 60000 });
      await appBarActions.openStatusMenu();
      await scanPageActions.openStatusPageFromMenu();
      await scanPageActions.expectUnavailableRootWarning();
      await scanPageActions.backToLibrary();
    });

    await stepLogger.step('A dismissed warning stays hidden while the watcher reconciles a new album', async () => {
      await expect(libraryRootsActions.watcherWarning).toBeVisible({ timeout: 60000 });
      await scanPageActions.acknowledgeUnavailableRoot();
      const recording = await recordWatcherWarningFrames(page, scanPageActions.scanPage.frameSelectors, WATCHER_WARNING);
      let frames;
      try {
        const { inventory_mutation_revision: revision } = await libraryFilesystemWatcherActions.readStatus();
        await fixture.album({
          directory: path.join(roots.steady, LATE_ALBUM), artist: HEALTH_ARTIST, album: LATE_ALBUM, year: 2015,
          titles: ['Late Signal'],
        });
        await libraryFilesystemWatcherActions.waitForRevisionAfter(revision);
        await galleryActions.waitForAlbumVisible(LATE_ALBUM, { timeout: 60000 });
      } finally {
        frames = await recording.finish();
      }
      expect(frames.length).toBeGreaterThan(0);
      expect(frames.filter((frame) => frame.warnings > 0)).toEqual([]);
      await expect(appBarActions.appBar.scanIndicator).toHaveClass(/is-warning/u);
      await page.reload();
      await galleryActions.waitForGalleryReady();
      await expect(appBarActions.appBar.scanIndicator).toHaveClass(/is-warning/u, { timeout: 60000 });
      await expect(libraryRootsActions.watcherWarning).toBeHidden();
    });

    await stepLogger.step('Plugging the drive back and running Full Rescan clears the warning and restores the album', async () => {
      drive.plugBack();
      drive = null;
      await appBarActions.triggerFullRescanAndWait({ timeout: 240000 });
      await expect(appBarActions.appBar.scanIndicator).not.toHaveClass(/is-warning/u, { timeout: 60000 });
      await expect(libraryRootsActions.watcherWarning).toBeHidden();
      await openHealthArtist();
      await expect(albumCard.artboxByAlbumName(UNPLUGGED_ALBUM)).not.toHaveAttribute('data-album-artbox-state', 'missing');
      await galleryActions.clickAlbumDetailsByAlbumName(UNPLUGGED_ALBUM);
      await trackModalActions.waitForReady();
      await expect(trackModalActions.trackModal.trackRows).toHaveCount(2);
      await trackModalActions.close();
      await appBarActions.openStatusMenu();
      await scanPageActions.openStatusPageFromMenu();
      await expect(scanPageActions.scanPage.healthWarning).toBeHidden();
      await scanPageActions.backToLibrary();
    });
  } finally {
    drive?.plugBack();
    if (before) await libraryRootsActions.restore(before);
    fixture?.cleanup();
  }
});

const MEMBERSHIP_ARTIST = 'Roots Membership Artist';
const MEMBERSHIP_ALBUMS = Object.freeze({
  first: 'Roots Membership First Album',
  second: 'Roots Membership Second Album',
  hoard: 'Roots Membership Hoard Album',
  arrivals: 'Roots Membership Arrival Album',
});

// Owner-approved 2026-11-29 (FTC-LIBROOTS-002 / 002B, catalog N8 / N10): a path already used by another
// category, or nested in one, is refused without changing anything; several roots saved together index
// in one scan; removing a root hides its albums and adding it back brings them back.
test('FTC-LIBROOTS-024 roots saved together index once and removing a root hides its albums until it is added back', {
  tag: '@area:integrations',
}, async ({
  appBarActions, galleryActions, libraryRootsActions, navigationPanelActions, searchToolbarActions, stepLogger,
}) => {
  test.setTimeout(480000);
  const { albumCard } = galleryActions.galleryPage;
  let before;
  let fixture;
  let roots;
  let paths;
  const openMembership = async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(MEMBERSHIP_ARTIST, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(MEMBERSHIP_ARTIST);
  };
  const expectAlbums = async (visible) => {
    for (const [key, album] of Object.entries(MEMBERSHIP_ALBUMS)) {
      await expect(albumCard.cardByAlbumName(album)).toHaveCount(visible.includes(key) ? 1 : 0, { timeout: 60000 });
    }
  };
  try {
    await stepLogger.step('A path used by another category, or nested in one, is refused and nothing changes', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await libraryRootsActions.open();
      before = await libraryRootsActions.readSettings();
      fixture = createLibraryRootsFixture(await libraryRootsActions.readPickerBase());
      roots = {
        first: fixture.root('Roots E2E Membership First'),
        second: fixture.root('Roots E2E Membership Second'),
        hoard: fixture.root('Roots E2E Membership Hoard'),
        arrivals: fixture.root('Roots E2E Membership Arrivals'),
      };
      for (const [key, album] of Object.entries(MEMBERSHIP_ALBUMS)) {
        await fixture.album({ directory: path.join(roots[key], album), artist: MEMBERSHIP_ARTIST, album, year: 2008, titles: [`${key} Signal`] });
      }
      const firstPath = await libraryRootsActions.chooseRoot('Main Library', path.basename(roots.first));
      await libraryRootsActions.typeRoot('Hoard', firstPath);
      let result = await libraryRootsActions.saveResult();
      expect(result.status).toBe(400);
      await expect(libraryRootsActions.error).toContainText('Duplicate library root path');
      expect(await libraryRootsActions.readSettings()).toEqual(before);
      await libraryRootsActions.removeRoot('Hoard', firstPath);
      await libraryRootsActions.typeRoot('New Arrivals', path.join(firstPath, MEMBERSHIP_ALBUMS.first));
      result = await libraryRootsActions.saveResult();
      expect(result.status).toBe(400);
      await expect(libraryRootsActions.error).toContainText('Library roots cannot overlap or nest');
      expect(await libraryRootsActions.readSettings()).toEqual(before);
      await libraryRootsActions.removeRoot('New Arrivals', path.join(firstPath, MEMBERSHIP_ALBUMS.first));
    });

    await stepLogger.step('Main, Hoard and New Arrivals roots saved together index in one scan', async () => {
      paths = {
        first: await libraryRootsActions.settings.roots('Main Library').last().inputValue(),
        second: await libraryRootsActions.chooseRoot('Main Library', path.basename(roots.second)),
        hoard: await libraryRootsActions.chooseRoot('Hoard', path.basename(roots.hoard)),
        arrivals: await libraryRootsActions.chooseRoot('New Arrivals', path.basename(roots.arrivals)),
      };
      const recording = await recordScanIndicatorFrames(appBarActions.appBar);
      let frames;
      try {
        await libraryRootsActions.saveAndIndex();
        await appBarActions.waitForScanAndCoverRefreshIdle({ timeout: 180000 });
      } finally {
        frames = await recording.finish();
      }
      expect(countScanCycles(frames)).toBeLessThanOrEqual(1);
      await openMembership();
      await expectAlbums(['first', 'second', 'hoard', 'arrivals']);
    });

    await stepLogger.step('Removing a root hides only its album from the gallery and the artist tree', async () => {
      await libraryRootsActions.open();
      await libraryRootsActions.removeRoot('Main Library', paths.second);
      await libraryRootsActions.saveAndIndex();
      await openMembership();
      await expectAlbums(['first', 'hoard', 'arrivals']);
      await expect(appBarActions.appBar.errorToasts).toHaveCount(0);
      await expect(navigationPanelActions.navigationPanel.sidebarArtistByName(MEMBERSHIP_ARTIST)).toHaveCount(1);
      expect(fs.existsSync(path.join(roots.second, MEMBERSHIP_ALBUMS.second))).toBe(true);
    });

    await stepLogger.step('Adding the root back brings its album back', async () => {
      await libraryRootsActions.open();
      await libraryRootsActions.chooseRoot('Main Library', path.basename(roots.second));
      await libraryRootsActions.saveAndIndex();
      await openMembership();
      await expectAlbums(['first', 'second', 'hoard', 'arrivals']);
      await expect(albumCard.artboxByAlbumName(MEMBERSHIP_ALBUMS.second)).not.toHaveAttribute('data-album-artbox-state', 'missing');
    });
  } finally {
    if (before) await libraryRootsActions.restore(before);
    fixture?.cleanup();
  }
});
