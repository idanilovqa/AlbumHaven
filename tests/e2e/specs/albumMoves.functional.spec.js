import fs from 'node:fs';
import path from 'node:path';

import { expect, test } from '../support/baseFixtures.js';
import { createLibraryRootsFixture } from '../helpers/libraryRootsFixture.js';
import { readResponseEnd, recordAlbumCardFrames } from '../helpers/libraryRootFrames.js';

// Owner-approved 2026-11-29 (catalog N9, FTC-LIBROOTS-003B/004/004A/004B/005): a New Arrivals album
// moves to the Hoard or the Main Library from its gallery context menu, following the move policy
// saved in Settings › Integrations › Library.
const MOVE_ARTIST = 'Roots Move Artist';
const HOARD_ALBUM = 'Roots Move Hoard Album';
const LIBRARY_ALBUM = 'Roots Move Library Album';
const SECOND_LIBRARY_ALBUM = 'Roots Move Second Library Album';
const ARRIVALS_YEAR_FOLDER = `${new Date().getFullYear()} Arrivals`;

test('FTC-LIBROOTS-004 / 004A / 004B / 005 Move to Hoard and Move to Library move a New Arrivals album from its context menu', {
  tag: '@area:album-details',
}, async ({
  page, galleryActions, globalPlayerActions, libraryRootsActions, searchToolbarActions, stepLogger, trackModalActions,
}) => {
  test.setTimeout(420000);
  const { albumCard } = galleryActions.galleryPage;
  const { trackModal } = trackModalActions;
  let before;
  let fixture;
  let roots;
  const openArtist = async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(MOVE_ARTIST, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(MOVE_ARTIST);
  };
  try {
    await stepLogger.step('Save a New Arrivals, a Hoard and a Main Library root with both move destinations', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await libraryRootsActions.open();
      before = await libraryRootsActions.readSettings();
      fixture = createLibraryRootsFixture(await libraryRootsActions.readPickerBase());
      roots = fixture.moveRoots('Move');
      await fixture.album({
        directory: path.join(roots.arrivals, HOARD_ALBUM), artist: MOVE_ARTIST, album: HOARD_ALBUM, year: 2019,
        titles: ['Hoard Signal One', 'Hoard Signal Two'], cover: 'navy',
      });
      await fixture.album({
        directory: path.join(roots.arrivals, LIBRARY_ALBUM), artist: MOVE_ARTIST, album: LIBRARY_ALBUM, year: 2020,
        titles: ['Library Signal'],
      });
      await fixture.album({
        directory: path.join(roots.arrivals, SECOND_LIBRARY_ALBUM), artist: MOVE_ARTIST, album: SECOND_LIBRARY_ALBUM, year: 2021,
        titles: ['Second Library Signal'],
      });
      await libraryRootsActions.saveMoveRoots(roots);
      await openArtist();
      for (const album of [HOARD_ALBUM, LIBRARY_ALBUM, SECOND_LIBRARY_ALBUM]) {
        await galleryActions.waitForAlbumVisible(album, { timeout: 60000 });
        await expect(albumCard.cardByAlbumName(album)).toHaveAttribute('data-library-sources', 'new_arrivals');
      }
    });

    const hoardDestination = path.join(roots.hoard, ARRIVALS_YEAR_FOLDER, `2019 - ${MOVE_ARTIST} - ${HOARD_ALBUM}`);
    await stepLogger.step('The context menu offers both moves, and the confirmation names the Hoard folder', async () => {
      expect(await libraryRootsActions.readMoveItems(HOARD_ALBUM)).toEqual(['Move to Hoard', 'Move to Library']);
      const declined = await libraryRootsActions.moveFromContextMenu(HOARD_ALBUM, 'Move to Hoard', { accept: false });
      expect(declined.confirmation).toEqual({
        type: 'confirm',
        message: `Move "${HOARD_ALBUM}" to Hoard as "2019 - ${MOVE_ARTIST} - ${HOARD_ALBUM}"?`,
      });
      await expect(albumCard.cardByAlbumName(HOARD_ALBUM)).toHaveAttribute('data-library-sources', 'new_arrivals');
      expect(fs.existsSync(path.join(roots.arrivals, HOARD_ALBUM))).toBe(true);
    });

    await stepLogger.step('Move to Hoard: the card stays put until the server answers, then wears the Hoard badge', async () => {
      await expect(galleryActions.albumCoverByName(HOARD_ALBUM)).toBeVisible();
      const recording = await recordAlbumCardFrames(albumCard, HOARD_ALBUM);
      let move;
      let frames;
      try {
        move = await libraryRootsActions.moveFromContextMenu(HOARD_ALBUM, 'Move to Hoard');
        await expect(trackModal.toastWithText('Album moved to Hoard.')).toBeVisible();
        await expect(albumCard.cardByAlbumName(HOARD_ALBUM)).toHaveAttribute('data-library-sources', 'hoard');
      } finally {
        frames = await recording.finish();
      }
      // Only the album key and the action go to the server; it plans the destination itself.
      expect(Object.keys(move.requestBody).sort()).toEqual(['action', 'album_key', 'confirmed']);
      expect(move.requestBody.action).toBe('move_to_hoard');
      expect(move.status).toBe(200);
      expect(move.payload.ok).toBe(true);
      const responseEnd = await readResponseEnd(page, '/utilities/move-album');
      expect(responseEnd).not.toBeNull();
      // No frame loses the card, and no frame re-badges it before the move is done.
      expect(frames.filter((frame) => frame.cards !== 1)).toEqual([]);
      expect(frames.filter((frame) => frame.at < responseEnd && frame.sources[0] !== 'new_arrivals')).toEqual([]);
      expect([...new Set(frames.map((frame) => frame.sources[0]))]).toEqual(['new_arrivals', 'hoard']);
      expect(frames.filter((frame) => frame.missingAlerts > 0)).toEqual([]);
      await expect(albumCard.sourceBadgeByAlbumName(HOARD_ALBUM, 'hoard')).toHaveCount(1);
      await expect(albumCard.sourceBadgeByAlbumName(HOARD_ALBUM, 'new_arrivals')).toHaveCount(0);
      await expect(galleryActions.albumCoverByName(HOARD_ALBUM)).toBeVisible();
    });

    await stepLogger.step('The folder now sits in the Hoard year folder, and the album opens and plays from there', async () => {
      expect(fs.existsSync(path.join(roots.arrivals, HOARD_ALBUM))).toBe(false);
      expect(fixture.listFiles(hoardDestination)).toEqual(['01 - Hoard Signal One.mp3', '02 - Hoard Signal Two.mp3', 'cover.jpg']);
      await galleryActions.clickAlbumDetailsByAlbumName(HOARD_ALBUM);
      await trackModalActions.waitForReady();
      await expect(trackModal.trackRows).toHaveCount(2);
      await expect(trackModal.sourceMarker('hoard')).toHaveCount(1);
      await expect(trackModal.sourceMarker('new_arrivals')).toHaveCount(0);
      await trackModalActions.waitForCoverImageLoaded();
      const first = await trackModalActions.readTrackAt(0);
      expect(path.resolve(first.path)).toBe(path.join(hoardDestination, '01 - Hoard Signal One.mp3'));
      await trackModalActions.playTrackAt(0);
      await globalPlayerActions.waitForCurrentTrack({ path: first.path, trackTitle: 'Hoard Signal One' });
      await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 0.5 });
      await globalPlayerActions.pauseToReleasePlaybackClaim();
      await trackModalActions.close();
    });

    await stepLogger.step('Move to Library builds Artist/Year - Album in the chosen root and reuses that artist folder next time', async () => {
      const libraryMove = await libraryRootsActions.moveFromContextMenu(LIBRARY_ALBUM, 'Move to Library');
      expect(libraryMove.confirmation.message).toBe(`Move "${LIBRARY_ALBUM}" to Main Library as "2020 - ${LIBRARY_ALBUM}"?`);
      expect(libraryMove.status).toBe(200);
      await expect(trackModal.toastWithText('Album moved to Main Library.')).toBeVisible();
      await expect(albumCard.cardByAlbumName(LIBRARY_ALBUM)).toHaveAttribute('data-library-sources', 'main_library');
      await expect(albumCard.sourceBadgeByAlbumName(LIBRARY_ALBUM, 'new_arrivals')).toHaveCount(0);
      const secondMove = await libraryRootsActions.moveFromContextMenu(SECOND_LIBRARY_ALBUM, 'Move to Library');
      expect(secondMove.confirmation.message).toBe(`Move "${SECOND_LIBRARY_ALBUM}" to Main Library as "2021 - ${SECOND_LIBRARY_ALBUM}"?`);
      expect(secondMove.status).toBe(200);
      await expect(albumCard.cardByAlbumName(SECOND_LIBRARY_ALBUM)).toHaveAttribute('data-library-sources', 'main_library');
      expect(fs.readdirSync(roots.main)).toEqual([MOVE_ARTIST]);
      expect(fs.readdirSync(path.join(roots.main, MOVE_ARTIST)).sort())
        .toEqual([`2020 - ${LIBRARY_ALBUM}`, `2021 - ${SECOND_LIBRARY_ALBUM}`]);
      expect(fs.readdirSync(roots.arrivals)).toEqual([]);
      // A Main Library album offers no move.
      expect(await libraryRootsActions.readMoveItems(LIBRARY_ALBUM)).toEqual([]);
    });

    await stepLogger.step('After a reload every album keeps its new source and its tracks', async () => {
      await openArtist();
      await expect(albumCard.cardByAlbumName(HOARD_ALBUM)).toHaveAttribute('data-library-sources', 'hoard');
      for (const album of [LIBRARY_ALBUM, SECOND_LIBRARY_ALBUM]) {
        await expect(albumCard.cardByAlbumName(album)).toHaveAttribute('data-library-sources', 'main_library');
      }
      await expect(albumCard.cardByAlbumName(HOARD_ALBUM)).toHaveCount(1);
      await galleryActions.clickAlbumDetailsByAlbumName(SECOND_LIBRARY_ALBUM);
      await trackModalActions.waitForReady();
      await expect(trackModal.trackRows).toHaveCount(1);
      const moved = await trackModalActions.readTrackAt(0);
      expect(path.resolve(moved.path)).toBe(path.join(
        roots.main, MOVE_ARTIST, `2021 - ${SECOND_LIBRARY_ALBUM}`, '01 - Second Library Signal.mp3',
      ));
      await trackModalActions.close();
    });
  } finally {
    if (before) await libraryRootsActions.restore(before);
    fixture?.cleanup();
  }
});

const BLOCKED_ARTIST = 'Roots Blocked Artist';
const NO_YEAR_ALBUM = 'Roots Blocked No Year Album';
const DUPLICATE_ALBUM = 'Roots Blocked Duplicate Album';
const COLLISION_ALBUM = 'Roots Blocked Collision Album';

test('FTC-LIBROOTS-008 / 008A / 012 / 013 a move is withheld without a year or for duplicate copies and a taken destination fails before anything moves', {
  tag: '@area:album-details',
}, async ({
  galleryActions, libraryFilesystemWatcherActions, libraryRootsActions, searchToolbarActions, stepLogger, trackModalActions,
}) => {
  test.setTimeout(420000);
  const { albumCard } = galleryActions.galleryPage;
  let before;
  let fixture;
  let roots;
  const openArtist = async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(BLOCKED_ARTIST, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(BLOCKED_ARTIST);
  };
  try {
    await stepLogger.step('Save move roots holding a yearless album, two copies of one album and a collision', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await libraryRootsActions.open();
      before = await libraryRootsActions.readSettings();
      fixture = createLibraryRootsFixture(await libraryRootsActions.readPickerBase());
      roots = fixture.moveRoots('Blocked');
      await fixture.album({
        directory: path.join(roots.arrivals, NO_YEAR_ALBUM), artist: BLOCKED_ARTIST, album: NO_YEAR_ALBUM, year: null,
        titles: ['Yearless Signal'],
      });
      for (const folder of [DUPLICATE_ALBUM, `${DUPLICATE_ALBUM} copy`]) {
        await fixture.album({
          directory: path.join(roots.arrivals, folder), artist: BLOCKED_ARTIST, album: DUPLICATE_ALBUM, year: 2016,
          titles: ['Duplicate Signal'],
        });
      }
      await fixture.album({
        directory: path.join(roots.arrivals, COLLISION_ALBUM), artist: BLOCKED_ARTIST, album: COLLISION_ALBUM, year: 2018,
        titles: ['Collision Signal'],
      });
      await libraryRootsActions.saveMoveRoots(roots);
      await openArtist();
      for (const album of [NO_YEAR_ALBUM, DUPLICATE_ALBUM, COLLISION_ALBUM]) {
        await galleryActions.waitForAlbumVisible(album, { timeout: 60000 });
      }
    });

    await stepLogger.step('A New Arrivals album without a year offers no move and gets no Unknown Year folder', async () => {
      await expect(albumCard.cardByAlbumName(NO_YEAR_ALBUM)).toHaveAttribute('data-library-sources', 'new_arrivals');
      expect(await libraryRootsActions.readMoveItems(NO_YEAR_ALBUM)).toEqual([]);
      expect(fs.readdirSync(roots.hoard)).toEqual([]);
      expect(fs.readdirSync(roots.main)).toEqual([]);
    });

    await stepLogger.step('Two copies of one album offer no move until one copy is gone', async () => {
      await expect(albumCard.cardByAlbumName(DUPLICATE_ALBUM)).toHaveCount(1);
      await expect(albumCard.duplicateMarkerByAlbumName(DUPLICATE_ALBUM)).toHaveCount(1);
      expect(await libraryRootsActions.readMoveItems(DUPLICATE_ALBUM)).toEqual([]);
      const { inventory_mutation_revision: revision } = await libraryFilesystemWatcherActions.readStatus();
      fs.rmSync(path.join(roots.arrivals, `${DUPLICATE_ALBUM} copy`), { recursive: true });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(revision);
      await openArtist();
      await expect(albumCard.duplicateMarkerByAlbumName(DUPLICATE_ALBUM)).toHaveCount(0, { timeout: 60000 });
      await expect.poll(() => libraryRootsActions.readMoveItems(DUPLICATE_ALBUM), { timeout: 60000 })
        .toEqual(['Move to Hoard', 'Move to Library']);
    });

    await stepLogger.step('A Hoard folder already holding the destination fails loudly and moves nothing', async () => {
      const taken = path.join(roots.hoard, ARRIVALS_YEAR_FOLDER, `2018 - ${BLOCKED_ARTIST} - ${COLLISION_ALBUM}`);
      fs.mkdirSync(taken, { recursive: true });
      fs.writeFileSync(path.join(taken, 'keep.txt'), 'owner data');
      const move = await libraryRootsActions.moveFromContextMenu(COLLISION_ALBUM, 'Move to Hoard');
      expect(move.status).toBe(409);
      expect(move.payload).toEqual({ ok: false, error: 'Destination folder already exists' });
      await expect(trackModalActions.trackModal.toastWithText('Destination folder already exists')).toBeVisible();
      await expect(albumCard.cardByAlbumName(COLLISION_ALBUM)).toHaveAttribute('data-library-sources', 'new_arrivals');
      expect(fixture.listFiles(path.join(roots.arrivals, COLLISION_ALBUM))).toEqual(['01 - Collision Signal.mp3']);
      expect(fixture.listFiles(taken)).toEqual(['keep.txt']);
      await openArtist();
      await expect(albumCard.cardByAlbumName(COLLISION_ALBUM)).toHaveAttribute('data-library-sources', 'new_arrivals');
    });
  } finally {
    if (before) await libraryRootsActions.restore(before);
    fixture?.cleanup();
  }
});
