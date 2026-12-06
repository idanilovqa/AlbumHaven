import fs from 'node:fs';
import path from 'node:path';

import { expect, test } from '../support/baseFixtures.js';
import { AlbumSourceMarkers } from '../poms/albumSourceMarkers.js';
import { createLibraryRootsFixture, unplugOwnedRoot } from '../helpers/libraryRootsFixture.js';
import { readMp3AlbumTagsUnderRoot } from '../helpers/physicalTagHelpers.js';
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

const TWO_SOURCE_QUERY = 'Roots TwoSource';
const TWO_SOURCE_ARTIST = 'Roots TwoSource Artist';
const SHARED_ALBUM = 'Roots TwoSource Shared Album';
const SHARED_TITLES = ['Shared Signal One', 'Shared Signal Two', 'Shared Signal Three'];
const PART_ALBUM = 'Roots TwoSource Hoard Part Album';
const PART_TITLES = ['Part Signal One', 'Part Signal Two', 'Part Signal Three', 'Part Signal Four'];
const PART_RENAMED = 'Roots TwoSource Hoard Part Renamed';
const SHRINK_ALBUM = 'Roots TwoSource Arrival Shrink Album';
const SHRINK_TITLES = ['Shrink Signal One', 'Shrink Signal Two', 'Shrink Signal Three'];
const trackFile = (titles, index) => `${String(index + 1).padStart(2, '0')} - ${titles[index]}.mp3`;

// Owner journey J-D (E2E backfill, 2026-12-05): one release held in both the Hoard and New Arrivals.
// SMALL-14 / ID-008: both copies make one card, no version tabs, and a Duplicate files alert naming each copy.
// INT-020 / INT-040: Album Details shows exactly the sources present, on desktop and phone.
// REC-001 / INT-018: a partial retag of a Hoard album shows the renamed part and the remainder at once, both
// with Hoard source styling, and a reload agrees with the files.
// REC-014: deleting one file of a New Arrivals album updates its track list live.
// LIB-011 / REC-006 / REC-014: deleting the New Arrivals copy removes only that copy; the Hoard card, its
// tracks and its marker stay on every frame, and the New Arrivals marker is gone.
test('FTC-LIBROOTS-027 a release held in the Hoard and New Arrivals keeps its Hoard copy through a partial retag and the New Arrivals deletion', {
  tag: '@area:album-details',
}, async ({
  page, freshBrowserSession, galleryActions, libraryFilesystemWatcherActions, libraryRootsActions,
  stepLogger, tagEditorActions, trackModalActions,
}) => {
  test.setTimeout(480000);
  const { albumCard } = galleryActions.galleryPage;
  const { trackModal } = trackModalActions;
  const markers = new AlbumSourceMarkers(page);
  let before;
  let fixture;
  let roots;
  const openArtist = async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(TWO_SOURCE_ARTIST)}`);
    await galleryActions.waitForGalleryReady();
  };
  const openDetails = async (album, trackCount) => {
    await galleryActions.clickAlbumDetailsByAlbumName(album);
    await trackModalActions.waitForTitle(`${TWO_SOURCE_ARTIST} • ${album} • 2019`);
    await expect.poll(async () => (await trackModalActions.waitForInteractiveSummary()).trackRows,
      { timeout: 60000 }).toBe(trackCount);
  };
  const expectDetailsSources = async (detailsMarkers, present, absent) => {
    for (const category of present) await expect(detailsMarkers.detailsMarker(category)).toBeVisible();
    for (const category of absent) await expect(detailsMarkers.detailsMarker(category)).toHaveCount(0);
  };
  try {
    await stepLogger.step('Save a Hoard and a New Arrivals root; the shared release sits in both', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await libraryRootsActions.open();
      before = await libraryRootsActions.readSettings();
      fixture = createLibraryRootsFixture(await libraryRootsActions.readPickerBase());
      roots = { arrivals: fixture.root('Roots E2E TwoSource Arrivals'), hoard: fixture.root('Roots E2E TwoSource Hoard') };
      const write = (root, album, titles) => fixture.album({
        directory: path.join(root, album), artist: TWO_SOURCE_ARTIST, album, year: 2019, titles,
      });
      await write(roots.hoard, SHARED_ALBUM, SHARED_TITLES);
      await write(roots.arrivals, SHARED_ALBUM, SHARED_TITLES);
      await write(roots.hoard, PART_ALBUM, PART_TITLES);
      await write(roots.arrivals, SHRINK_ALBUM, SHRINK_TITLES);
      await libraryRootsActions.chooseRoot('New Arrivals', path.basename(roots.arrivals));
      await libraryRootsActions.chooseRoot('Hoard', path.basename(roots.hoard));
      await libraryRootsActions.saveAndIndex();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await openArtist();
      await expect(albumCard.cardByAlbumName(SHARED_ALBUM)).toHaveAttribute('data-library-sources', 'hoard new_arrivals', { timeout: 60000 });
      await expect(albumCard.cardByAlbumName(PART_ALBUM)).toHaveAttribute('data-library-sources', 'hoard');
      await expect(albumCard.cardByAlbumName(SHRINK_ALBUM)).toHaveAttribute('data-library-sources', 'new_arrivals');
    });

    await stepLogger.step('SMALL-14 / INT-020: one card, no version tabs, a Duplicate files alert and both source markers', async () => {
      await expect(albumCard.cardByAlbumName(SHARED_ALBUM)).toHaveCount(1);
      await expect(albumCard.duplicateMarkerByAlbumName(SHARED_ALBUM)).toHaveCount(1);
      await openDetails(SHARED_ALBUM, SHARED_TITLES.length);
      await expect(trackModal.releaseTabs).toHaveCount(0);
      await expect(trackModal.duplicateWarning).toContainText('Duplicate album files');
      await expect(trackModal.duplicateFolderButtons).toHaveCount(2);
      await expect(trackModal.duplicateSourceTabs).toHaveCount(2);
      await expectDetailsSources(markers, ['hoard', 'new_arrivals'], []);
      await trackModalActions.close();
    });

    await stepLogger.step('REC-001 / INT-018: a partial retag shows the renamed part and the remainder at once, both from the Hoard', async () => {
      const scrollBefore = await galleryActions.readGalleryScrollState();
      await openDetails(PART_ALBUM, PART_TITLES.length);
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: PART_TITLES.length });
      await tagEditorActions.selectTracksByFilenames([trackFile(PART_TITLES, 0), trackFile(PART_TITLES, 1)]);
      await tagEditorActions.setAlbumName(PART_RENAMED);
      expect((await tagEditorActions.applyAndWaitForSavedFiles()).save_task_status).toBe('completed');
      await tagEditorActions.closeIfOpen();
      if (await trackModal.dialog.isVisible()) await trackModalActions.close();
      // No reload: the gallery already shows both cards, two tracks each, with the Hoard styling, in place.
      for (const album of [PART_RENAMED, PART_ALBUM]) {
        await expect(albumCard.cardByAlbumName(album)).toHaveAttribute('data-library-sources', 'hoard', { timeout: 60000 });
        await expect(albumCard.cardByAlbumName(album).locator(albumCard.trackCountWithinCardSelector)).toHaveText('2 tracks');
      }
      expect(Math.abs((await galleryActions.readGalleryScrollState()).scrollTop - scrollBefore.scrollTop)).toBeLessThanOrEqual(2);
      await openDetails(PART_RENAMED, 2);
      await expectDetailsSources(markers, ['hoard'], ['new_arrivals']);
      await trackModalActions.close();
      await openDetails(PART_ALBUM, 2);
      await trackModalActions.close();
      // The files agree, and a reload shows the same two Hoard cards.
      const partFiles = (await readMp3AlbumTagsUnderRoot(roots.hoard)).filter(({ filename }) => filename.includes('Part Signal'));
      expect(partFiles).toEqual(PART_TITLES.map((_, index) => ({
        filename: trackFile(PART_TITLES, index), albumValues: [index < 2 ? PART_RENAMED : PART_ALBUM],
      })));
      await openArtist();
      await expect(albumCard.cardByAlbumName(PART_RENAMED)).toHaveAttribute('data-library-sources', 'hoard', { timeout: 60000 });
      await expect(albumCard.cardByAlbumName(PART_ALBUM)).toHaveAttribute('data-library-sources', 'hoard');
      await openDetails(PART_RENAMED, 2);
      await trackModalActions.close();
    });

    await stepLogger.step('REC-014: deleting one New Arrivals file updates that album live', async () => {
      await openArtist();
      await openDetails(SHRINK_ALBUM, SHRINK_TITLES.length);
      await trackModalActions.close();
      const { inventory_mutation_revision: revision } = await libraryFilesystemWatcherActions.readStatus();
      fs.rmSync(path.join(roots.arrivals, SHRINK_ALBUM, trackFile(SHRINK_TITLES, 2)));
      await libraryFilesystemWatcherActions.waitForRevisionAfter(revision);
      await expect(albumCard.cardByAlbumName(SHRINK_ALBUM)).toHaveCount(1);
      await expect(albumCard.artboxByAlbumName(SHRINK_ALBUM)).not.toHaveAttribute('data-album-artbox-state', 'missing');
      await openDetails(SHRINK_ALBUM, SHRINK_TITLES.length - 1);
      await expect(trackModal.dialog).not.toContainText(SHRINK_TITLES[2]);
      await trackModalActions.close();
    });

    await stepLogger.step('LIB-011 / REC-006: deleting the New Arrivals copy keeps the Hoard card on every frame', async () => {
      await openArtist();
      const recording = await recordAlbumCardFrames(albumCard, SHARED_ALBUM);
      let frames;
      try {
        const { inventory_mutation_revision: revision } = await libraryFilesystemWatcherActions.readStatus();
        fs.rmSync(path.join(roots.arrivals, SHARED_ALBUM), { recursive: true });
        await libraryFilesystemWatcherActions.waitForRevisionAfter(revision);
        await expect(albumCard.cardByAlbumName(SHARED_ALBUM)).toHaveAttribute('data-library-sources', 'hoard', { timeout: 60000 });
      } finally {
        frames = await recording.finish();
      }
      expect(frames.filter((frame) => frame.cards !== 1), 'the card never leaves or doubles').toEqual([]);
      expect(frames.filter((frame) => frame.artboxStates.includes('missing') || frame.missingAlerts > 0),
        'the surviving copy is never shown as missing').toEqual([]);
      expect(frames.filter((frame) => !['hoard new_arrivals', 'hoard'].includes(frame.sources[0])),
        'the card only ever shows both sources, then the Hoard alone').toEqual([]);
      await expect(albumCard.duplicateMarkerByAlbumName(SHARED_ALBUM)).toHaveCount(0);
      await openDetails(SHARED_ALBUM, SHARED_TITLES.length);
      await expect(trackModal.duplicateWarning).toHaveCount(0);
      await expect(trackModal.duplicateSourceTabs).toHaveCount(0);
      await expectDetailsSources(markers, ['hoard'], ['new_arrivals']);
      await trackModalActions.close();
      // A fresh load agrees.
      await openArtist();
      await expect(albumCard.cardByAlbumName(SHARED_ALBUM)).toHaveAttribute('data-library-sources', 'hoard', { timeout: 60000 });
    });

    await stepLogger.step('INT-040: on a phone, Album Details shows the Hoard marker and no New Arrivals marker', async () => {
      const phone = await freshBrowserSession.create({ phone: true });
      const phoneMarkers = new AlbumSourceMarkers(phone.page);
      await phone.galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(TWO_SOURCE_ARTIST)}`);
      await phone.galleryActions.waitForAlbumVisible(SHARED_ALBUM, { timeout: 60000 });
      await phone.galleryActions.clickAlbumDetailsByAlbumName(SHARED_ALBUM);
      await expectDetailsSources(phoneMarkers, ['hoard'], ['new_arrivals']);
    });
  } finally {
    if (before) await libraryRootsActions.restore(before);
    fixture?.cleanup();
  }
});

const LENGTH_ARTIST = 'Roots Length Artist';
const LENGTH_ALBUM = 'Roots Length Album';
const LENGTH_TITLES = ['Length Whole', 'Length Truncated', 'Length Headerless'];
const lengthFile = (index) => `${String(index + 1).padStart(2, '0')} - ${LENGTH_TITLES[index]}.mp3`;
const toSeconds = (text) => {
  const match = /(\d+):(\d{2})/u.exec(String(text || ''));
  return match ? Number(match[1]) * 60 + Number(match[2]) : Number.NaN;
};

// Cut an MP3 in half after its tags and VBR header were written, so the header still claims the whole length.
function truncateAudioByHalf(filePath) {
  const size = fs.statSync(filePath).size;
  fs.truncateSync(filePath, Math.floor(size / 2) + 4096);
}

// Blank the Xing/Info marker of a VBR MP3, as an encoder that writes no VBR header leaves it: a header-based
// length then comes from the first frame's bitrate and is wrong, while the audio itself is complete.
function removeVbrHeader(filePath) {
  const bytes = fs.readFileSync(filePath);
  const window = bytes.subarray(0, Math.min(bytes.length, 256 * 1024));
  const at = [window.indexOf('Xing'), window.indexOf('Info')].filter((index) => index >= 0).sort((a, b) => a - b)[0];
  if (at === undefined) throw new Error('The generated MP3 has no VBR header to remove.');
  bytes.fill(0, at, at + 4);
  fs.writeFileSync(filePath, bytes);
}

// LIB-010 (owner Q9 and the revised contract, 2026-12-05: "full length if full length of data signal is present,
// otherwise - expected full length with a PF label"). Album Details shows each track's full length: the real
// decoded length when the whole audio is there, also for a VBR file without a header; the expected full length
// for a file truncated after its header was written. The total adds them up, and a file the watcher sees change
// shows its new length.
test('FTC-LIBROOTS-028 Album Details shows a VBR MP3 without a header at its real length and a truncated MP3 at its expected full length, on indexing and after a watcher change', {
  tag: '@area:album-details',
}, async ({
  galleryActions, libraryFilesystemWatcherActions, libraryRootsActions, stepLogger, trackModalActions,
}) => {
  test.setTimeout(300000);
  const { trackModal } = trackModalActions;
  let before;
  let fixture;
  let albumFolder;
  const readLengths = async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(LENGTH_ARTIST)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({ artist: LENGTH_ARTIST, album: LENGTH_ALBUM, year: '2018' });
    await trackModalActions.waitForInteractiveSummary();
    const lengths = [];
    for (const title of LENGTH_TITLES) lengths.push(toSeconds(await trackModal.durationCellByTrackTitle(title).textContent()));
    // The album total reads like "Total Length: 0m 42s".
    const total = await trackModal.readAlbumTrackTableTotal();
    const match = /(?:(\d+)m\s*)?(\d+)s/u.exec(total);
    const totalSeconds = match ? Number(match[1] || 0) * 60 + Number(match[2]) : Number.NaN;
    await trackModalActions.close();
    return { lengths, total, totalSeconds };
  };
  try {
    await stepLogger.step('Index an album with a whole track, a truncated track and a VBR track without a header', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await libraryRootsActions.open();
      before = await libraryRootsActions.readSettings();
      fixture = createLibraryRootsFixture(await libraryRootsActions.readPickerBase());
      const hoard = fixture.root('Roots E2E Length Hoard');
      albumFolder = path.join(hoard, LENGTH_ALBUM);
      await fixture.album({ directory: albumFolder, artist: LENGTH_ARTIST, album: LENGTH_ALBUM, year: 2018, titles: LENGTH_TITLES });
      truncateAudioByHalf(path.join(albumFolder, lengthFile(1)));
      removeVbrHeader(path.join(albumFolder, lengthFile(2)));
      await libraryRootsActions.chooseRoot('Hoard', path.basename(hoard));
      await libraryRootsActions.saveAndIndex();
    });

    await stepLogger.step('Every track shows its full length and the total adds up', async () => {
      const { lengths, total, totalSeconds } = await readLengths();
      // The generated source is 14 s of audio (tests/e2e/support/isolatedLibraryApp.py ensure_playable_loop_source).
      expect(lengths[0]).toBeGreaterThanOrEqual(13);
      expect(lengths[0]).toBeLessThanOrEqual(14);
      expect(lengths[1], 'the truncated track shows its expected full length').toBe(lengths[0]);
      expect(lengths[2], 'the VBR track without a header shows its real length').toBe(lengths[0]);
      expect(Math.abs(totalSeconds - (lengths[0] + lengths[1] + lengths[2])), `album total "${total}"`).toBeLessThanOrEqual(1);
    });

    await stepLogger.step('A whole track whose VBR header the watcher sees removed keeps its real length', async () => {
      const { inventory_mutation_revision: revision } = await libraryFilesystemWatcherActions.readStatus();
      removeVbrHeader(path.join(albumFolder, lengthFile(0)));
      await libraryFilesystemWatcherActions.waitForRevisionAfter(revision);
      const { lengths } = await readLengths();
      expect(lengths[0]).toBeGreaterThanOrEqual(13);
      expect(lengths[0]).toBeLessThanOrEqual(14);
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
    });

    await stepLogger.step('A dismissed warning stays hidden while the watcher reconciles a new album', async () => {
      await expect(libraryRootsActions.watcherWarning).toBeVisible({ timeout: 60000 });
      await scanPageActions.acknowledgeUnavailableRoot();
      // FTC-GALLERY-033: once the floating warning is dismissed, the Library Status Page carries it.
      await appBarActions.openStatusMenu();
      await scanPageActions.openStatusPageFromMenu();
      await scanPageActions.expectUnavailableRootWarning();
      await scanPageActions.backToLibrary();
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

// Owner-approved 2026-11-29 (FTC-LIBROOTS-002, catalog N10): a path already used by another category, or
// nested in one, is refused without changing anything; several roots saved together index in one scan.
test('FTC-LIBROOTS-024 a root used by another category or nested in one is refused and roots saved together index once', {
  tag: '@area:integrations',
}, async ({
  appBarActions, galleryActions, libraryRootsActions, searchToolbarActions, stepLogger,
}) => {
  test.setTimeout(480000);
  const { albumCard } = galleryActions.galleryPage;
  let before;
  let fixture;
  let roots;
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
      await libraryRootsActions.chooseRoot('Main Library', path.basename(roots.second));
      await libraryRootsActions.chooseRoot('Hoard', path.basename(roots.hoard));
      await libraryRootsActions.chooseRoot('New Arrivals', path.basename(roots.arrivals));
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

  } finally {
    if (before) await libraryRootsActions.restore(before);
    fixture?.cleanup();
  }
});
