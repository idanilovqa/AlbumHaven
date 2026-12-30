import fs from 'node:fs';
import path from 'node:path';

import { expect, test } from '../support/baseFixtures.js';
import { finalizeResponseOverlapCleanup } from '../helpers/failureSafeCleanup.js';
import { resolveWritableFixtureMediaRoot } from '../helpers/fixtureMediaRoot.js';
import { changedId3Frames, readGeneratedMp3AlbumTags, readGeneratedMp3TagSnapshots } from '../helpers/physicalTagHelpers.js';
import { holdSaveBeforeMediaWrite } from '../helpers/structuralSavePollWindowHelpers.js';
import {
  expectEveryAlbumDetailsFrame,
  expectOnlyNotificationSurface,
  expectTruthfulSearchLabels,
} from '../helpers/editTagsFrameExpectations.js';
import { AlbumDetailsFrames } from '../poms/albumDetailsFrames.js';

const ARTIST = 'ДДТ';
const SOURCE_ALBUM = 'Ремиксы';
const DESTINATION_ALBUM = 'Ремиксы6';
const YEAR = '2000';
const ARTIST_VIEW_URL = `/?surface=albums&artist=${encodeURIComponent(ARTIST)}`;
const TRACKS = [
  ['01. Фонограммщик.mp3', 'Фонограммщик'],
  ['02. Террорист.mp3', 'Террорист'],
  ['03. Конвейер.mp3', 'Конвейер'],
  ['04. Храм.mp3', 'Храм'],
  ['05. Российское танго.mp3', 'Российское Танго'],
  ['06. В последнюю осень.mp3', 'В последнюю осень'],
  ['07. Милиционер в рок-клубе.mp3', 'Mилиционер в рок-клубе'],
  ['08. Революция.mp3', 'Революция'],
  ['09. Мальчик слепой.mp3', 'Мальчик слепой'],
  ['10. Это все.mp3', 'Это всё'],
].map(([filename, title]) => ({ filename, title }));
const MOVE_ORDER = [
  '07. Милиционер в рок-клубе.mp3',
  '06. В последнюю осень.mp3',
  '03. Конвейер.mp3',
  '09. Мальчик слепой.mp3',
  '08. Революция.mp3',
];
const albumDetailsTitle = (album) => `${ARTIST} • ${album} • ${YEAR}`;

test('FTC-TAGS-015 preserves the surrounding DDT gallery through five Ремиксы rerenders', { tag: '@area:tag-edit' }, async ({
  freshBrowserSession,
  galleryActions,
  page,
  stepLogger,
  tagEditorActions,
  testArtifacts,
  trackModalActions,
}, testInfo) => {
  await page.setViewportSize({ width: 1280, height: 720 });
  const movedFilenames = [];
  const topologyObservations = [];
  const sourceTracks = () => TRACKS.filter(
    (track) => !movedFilenames.includes(track.filename),
  );
  const destinationTracks = () => TRACKS.filter(
    (track) => movedFilenames.includes(track.filename),
  );

  const verifyAlbum = async (album, tracks) => {
    await galleryActions.selectAlbumDetailsByIdentity({
      artist: ARTIST,
      album,
      year: YEAR,
    });
    await trackModalActions.waitForExactAlbumDetails({
      title: albumDetailsTitle(album),
      trackTitles: tracks.map((track) => track.title),
    });
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: tracks.length });
    expect((await tagEditorActions.readSummary()).trackFilenames).toEqual(
      tracks.map((track) => track.filename),
    );
  };

  await stepLogger.step(
    'Open the ten-track Ремиксы fixture among the surrounding DDT album cards',
    async () => {
      await galleryActions.goto(ARTIST_VIEW_URL);
      await galleryActions.waitForGalleryReady();
      await verifyAlbum(SOURCE_ALBUM, TRACKS);
      await page.screenshot({
        path: testInfo.outputPath('ftc-tags-015-ddt-remixes-initial-editor.png'),
        fullPage: true,
      });
    },
  );

  for (const [index, filename] of MOVE_ORDER.entries()) {
    const movedCount = index + 1;
    await stepLogger.step(
      `Move ${filename} to ${DESTINATION_ALBUM} and verify both live cards`,
      async () => {
        if (index > 0) {
          await verifyAlbum(SOURCE_ALBUM, sourceTracks());
        }
        await tagEditorActions.selectTrackByFilename(filename);
        await tagEditorActions.setAlbumName(DESTINATION_ALBUM);
        movedFilenames.push(filename);
        const { actionResult, observation } =
          await galleryActions.expectStableAlbumTopologyTransitionDuring({
            artist: ARTIST,
            identities: [
              {
                album: SOURCE_ALBUM,
                trackCount: `${TRACKS.length - movedCount} tracks`,
                year: YEAR,
              },
              {
                album: DESTINATION_ALBUM,
                trackCount: movedCount === 1 ? '1 track' : `${movedCount} tracks`,
                year: YEAR,
              },
            ],
          }, (checkpoint) => tagEditorActions.applyAndObserveOptimisticState({
            expectedField: 'album',
            expectedValue: DESTINATION_ALBUM,
            expectedFilename: filename,
            readOptimisticState: (stage) => checkpoint(stage, { arm: true }),
            readCompletedState: (stage) => checkpoint(stage),
          }));
        expect(String(actionResult.payload?.save_task_id || '').trim()).not.toBe('');
        topologyObservations.push({
          transition: `move-${movedCount}`,
          filename,
          ...observation,
        });
        await trackModalActions.closeIfOpen();

        await verifyAlbum(SOURCE_ALBUM, sourceTracks());
        await tagEditorActions.close();
        await trackModalActions.close();
        await verifyAlbum(DESTINATION_ALBUM, destinationTracks());
        if (movedCount === MOVE_ORDER.length) {
          await page.screenshot({
            path: testInfo.outputPath('ftc-tags-015-ddt-remixes-after-five-moves.png'),
            fullPage: true,
          });
        }
        await tagEditorActions.close();
        await trackModalActions.close();
      },
    );
  }

  await stepLogger.step(
    'Restore all five tracks in one merge and retain every unrelated DDT card',
    async () => {
      await verifyAlbum(DESTINATION_ALBUM, destinationTracks());
      await tagEditorActions.selectAllTracks();
      await tagEditorActions.setAlbumName(SOURCE_ALBUM);
      const { actionResult, observation } =
        await galleryActions.expectStableAlbumTopologyTransitionDuring({
          artist: ARTIST,
          identities: [{
            album: SOURCE_ALBUM,
            trackCount: `${TRACKS.length} tracks`,
            year: YEAR,
          }],
          absentIdentities: [{
            album: DESTINATION_ALBUM,
            year: YEAR,
          }],
        }, (checkpoint) => tagEditorActions.applyAndObserveOptimisticState({
          expectedField: 'album',
          expectedValue: SOURCE_ALBUM,
          expectedFilenames: destinationTracks().map((track) => track.filename),
          readOptimisticState: (stage) => checkpoint(stage, { arm: true }),
          whileEditInFlight: async () => {
            await trackModalActions.closeIfOpen();
            await galleryActions.selectAlbumDetailsByIdentity({
              artist: ARTIST,
              album: SOURCE_ALBUM,
              year: YEAR,
            });
            await expect(trackModalActions.trackModal.title)
              .toHaveText(albumDetailsTitle(SOURCE_ALBUM));
            await expect.poll(() => trackModalActions.readTrackTitles())
              .toEqual(TRACKS.map((track) => track.title));
          },
          readCompletedState: (stage) => checkpoint(stage),
        }));
      expect(String(actionResult.payload?.save_task_id || '').trim()).not.toBe('');
      topologyObservations.push({
        transition: 'restore-final-merge',
        ...observation,
      });
      await trackModalActions.closeIfOpen();
      movedFilenames.length = 0;
      await galleryActions.waitForPositiveRenderedAlbumCardTrackCounts({
        artist: ARTIST,
        album: SOURCE_ALBUM,
        year: YEAR,
        trackCount: TRACKS.length,
      });
      await verifyAlbum(SOURCE_ALBUM, TRACKS);
      await tagEditorActions.close();
      await trackModalActions.close();
      await galleryActions.waitForAlbumHidden(DESTINATION_ALBUM);
    },
  );

  await stepLogger.step('Verify physical tags and a fresh-browser ten-track view', async () => {
    const physicalTags = await readGeneratedMp3AlbumTags({
      artist: ARTIST,
      album: SOURCE_ALBUM,
    });
    expect(
      physicalTags
        .map((track) => track.filename)
        .sort((left, right) => left.localeCompare(right)),
    ).toEqual(
      TRACKS
        .map((track) => track.filename)
        .sort((left, right) => left.localeCompare(right)),
    );
    for (const track of physicalTags) {
      expect(track.albumValues).toEqual([SOURCE_ALBUM]);
    }

    const freshSession = await freshBrowserSession.create();
    await freshSession.galleryActions.goto(ARTIST_VIEW_URL);
    await freshSession.galleryActions.waitForGalleryReady();
    await freshSession.galleryActions.waitForAlbumHidden(DESTINATION_ALBUM);
    await freshSession.galleryActions.selectAlbumDetailsByIdentity({
      artist: ARTIST,
      album: SOURCE_ALBUM,
      year: YEAR,
    });
    await freshSession.trackModalActions.waitForExactAlbumDetails({
      title: albumDetailsTitle(SOURCE_ALBUM),
      trackTitles: TRACKS.map((track) => track.title),
    });
  });

  testArtifacts.queueJsonAttachment(
    'ftc-tags-015-ddt-remixes-topology-observations',
    topologyObservations,
  );
});

test('FTC-TAGS-047 opens Edit Tags from the context menu of an album a save just created, with no frame left on its card', { tag: '@area:tag-edit' }, async ({
  galleryActions,
  page,
  searchToolbarActions,
  stepLogger,
  tagEditorActions,
}) => {
  const SPLIT_ALBUM = 'Ремиксы2';
  const splitFilenames = TRACKS.slice(0, 3).map((track) => track.filename);
  const { albumCard } = galleryActions.galleryPage;
  let accepted = null;
  let splitSaved = false;
  let splitCompleted = false;
  let testFailure = null;

  // The context menu action must open the editor for the right-clicked album, and the card that
  // was right-clicked must not keep a focus frame once the editor is up.
  const openEditorFromContextMenu = async (album, expectedFilenames) => {
    await galleryActions.openAlbumTagEditorFromContextMenu(album);
    await tagEditorActions.waitForOpen({ expectedTrackCount: expectedFilenames.length });
    await expect(tagEditorActions.tagEditor.dialog).toBeVisible();
    expect((await tagEditorActions.readSummary()).trackFilenames).toEqual(expectedFilenames);
    const card = albumCard.cardByAlbumName(album).first();
    await expect(albumCard.focusVisibleWithinCard(card)).toHaveCount(0);
    // parity-check: allow-read-only-measurement-evaluate -- read the right-clicked card's own frame
    const frame = await card.evaluate((element) => {
      const style = getComputedStyle(element);
      return { outline: style.outlineStyle, focusWithin: element.matches(':focus-visible, :focus-within') };
    });
    expect(frame).toEqual({ outline: 'none', focusWithin: false });
  };

  try {
    await stepLogger.step('Search ДДТ and split three Ремиксы tracks into Ремиксы2 from the card menu', async () => {
      await galleryActions.goto('/');
      await galleryActions.waitForGalleryReady();
      await searchToolbarActions.search(ARTIST, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(ARTIST);
      await galleryActions.waitForSelectedArtistGallery(ARTIST, { queryValue: ARTIST });
      await openEditorFromContextMenu(SOURCE_ALBUM, TRACKS.map((track) => track.filename));
      await tagEditorActions.selectTracksByFilenames(splitFilenames);
      await tagEditorActions.setAlbumName(SPLIT_ALBUM);
      accepted = await tagEditorActions.applyAndReturnAcceptedEdit();
      splitSaved = true;
    });

    await stepLogger.step('Edit Tags on the new Ремиксы2 card opens while the save finishes', async () => {
      await expect(albumCard.cardByAlbumName(SPLIT_ALBUM)).toBeVisible();
      await openEditorFromContextMenu(SPLIT_ALBUM, splitFilenames);
      await tagEditorActions.close();
    });

    await stepLogger.step('Edit Tags on Ремиксы2 still opens after the save completes', async () => {
      await accepted.waitForCompletion({ timeout: 90000 });
      splitCompleted = true;
      await openEditorFromContextMenu(SPLIT_ALBUM, splitFilenames);
      await tagEditorActions.close();
    });

    // The finished save re-reads the search right after it completes; that refresh dropped the card's
    // album from the index. The owner repeats the click once the notification has settled.
    await stepLogger.step('Edit Tags on Ремиксы2 still opens once the finished save has settled', async () => {
      await tagEditorActions.waitForSavedNotificationClosed();
      await expect(albumCard.cardByAlbumName(SPLIT_ALBUM)).toBeVisible();
      await openEditorFromContextMenu(SPLIT_ALBUM, splitFilenames);
      await tagEditorActions.close();
    });
  } catch (error) {
    testFailure = error;
  } finally {
    // Every restore step runs; a failed step is reported with the test's own failure, never dropped.
    await finalizeResponseOverlapCleanup(testFailure, splitSaved ? [
      () => tagEditorActions.closeIfOpen(),
      () => (splitCompleted ? undefined : accepted.waitForCompletion({ timeout: 90000 })),
      async () => {
        await galleryActions.openAlbumTagEditorFromContextMenu(SPLIT_ALBUM);
        await tagEditorActions.waitForOpen({ expectedTrackCount: splitFilenames.length });
        await tagEditorActions.selectAllTracks();
        await tagEditorActions.setAlbumName(SOURCE_ALBUM);
        const restored = await tagEditorActions.applyAndReturnAcceptedEdit();
        await restored.waitForCompletion({ timeout: 90000 });
        await galleryActions.waitForAlbumHidden(SPLIT_ALBUM);
      },
    ] : [], 'FTC-TAGS-047 and its Ремиксы2 restore failed.');
  }
});

test('FTC-TAGS-048 keeps every other search match on screen through a merge and an album rename saved from the results', { tag: '@area:tag-edit' }, async ({
  galleryActions,
  page,
  searchToolbarActions,
  stepLogger,
  tagEditorActions,
}) => {
  const QUERY = 'ремиксы';
  const SECOND = 'Ремиксы2';
  const THIRD = 'Ремиксы3';
  const RENAMED = 'Ремиксы22';
  const secondFilenames = TRACKS.slice(0, 3).map((track) => track.filename);
  const thirdFilenames = TRACKS.slice(3, 5).map((track) => track.filename);
  const { albumCard } = galleryActions.galleryPage;
  const splitAlbums = new Set();
  const visibleTitles = async () => (await albumCard.visibleTitles.allTextContents())
    .map((title) => title.trim())
    .filter(Boolean)
    .sort((left, right) => left.localeCompare(right));
  // Every match other than the edited albums stays on screen, before and after the save settles: the
  // search box keeps the query, the address stays the same search, and the cards are exactly the matches.
  const expectMatches = async (expected) => {
    await expect(searchToolbarActions.searchToolbar.input).toHaveValue(QUERY);
    await expect.poll(visibleTitles).toEqual([...expected].sort((left, right) => left.localeCompare(right)));
    const address = new URL(page.url()).searchParams;
    expect(address.get('q')).toBe(QUERY);
    expect(address.has('all_artists')).toBe(false);
  };
  // Tracks each album holds, so the editor is used only once its track list has loaded.
  const trackCounts = new Map([[SOURCE_ALBUM, TRACKS.length], [SECOND, 0], [THIRD, 0], [RENAMED, 0]]);
  const saveFromContextMenu = async (album, filenames, albumName) => {
    await galleryActions.openAlbumTagEditorFromContextMenu(album);
    await tagEditorActions.waitForOpen({ expectedTrackCount: trackCounts.get(album) });
    const moved = filenames ? filenames.length : trackCounts.get(album);
    trackCounts.set(album, trackCounts.get(album) - moved);
    trackCounts.set(albumName, trackCounts.get(albumName) + moved);
    if (filenames) await tagEditorActions.selectTracksByFilenames(filenames);
    else await tagEditorActions.selectAllTracks();
    await tagEditorActions.setAlbumName(albumName);
    return tagEditorActions.applyAndReturnAcceptedEdit();
  };

  try {
    await stepLogger.step('Split Ремиксы into Ремиксы, Ремиксы2 and Ремиксы3', async () => {
      await galleryActions.goto(ARTIST_VIEW_URL);
      await galleryActions.waitForGalleryReady();
      for (const [album, filenames] of [[SECOND, secondFilenames], [THIRD, thirdFilenames]]) {
        const accepted = await saveFromContextMenu(SOURCE_ALBUM, filenames, album);
        splitAlbums.add(album);
        await accepted.waitForCompletion({ timeout: 90000 });
        await galleryActions.waitForAlbumVisible(album);
      }
    });

    let baseline = [];
    await stepLogger.step('Search ремиксы and record every match', async () => {
      await galleryActions.goto('/');
      await galleryActions.waitForGalleryReady();
      await searchToolbarActions.search(QUERY, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(QUERY);
      await galleryActions.waitForAlbumVisible(THIRD);
      baseline = await visibleTitles();
      expect(baseline).toEqual(expect.arrayContaining([SOURCE_ALBUM, SECOND, THIRD]));
    });

    await stepLogger.step('Merging Ремиксы3 into Ремиксы keeps every other match', async () => {
      const expected = baseline.filter((title) => title !== THIRD);
      const accepted = await saveFromContextMenu(THIRD, null, SOURCE_ALBUM);
      splitAlbums.delete(THIRD);
      await expectMatches(expected);
      await accepted.waitForCompletion({ timeout: 90000 });
      await expectMatches(expected);
      await tagEditorActions.waitForSavedNotificationClosed();
      await expectMatches(expected);
      baseline = expected;
    });

    await stepLogger.step('Renaming Ремиксы2 keeps every other match', async () => {
      const expected = baseline.map((title) => (title === SECOND ? RENAMED : title));
      const accepted = await saveFromContextMenu(SECOND, null, RENAMED);
      splitAlbums.delete(SECOND);
      splitAlbums.add(RENAMED);
      await expectMatches(expected);
      await accepted.waitForCompletion({ timeout: 90000 });
      await expectMatches(expected);
      await tagEditorActions.waitForSavedNotificationClosed();
      await expectMatches(expected);
    });
  } finally {
    if (splitAlbums.size) {
      await tagEditorActions.closeIfOpen();
      await galleryActions.goto(ARTIST_VIEW_URL);
      await galleryActions.waitForGalleryReady();
      for (const album of splitAlbums) {
        const restored = await saveFromContextMenu(album, null, SOURCE_ALBUM);
        await restored.waitForCompletion({ timeout: 90000 });
        await galleryActions.waitForAlbumHidden(album);
      }
    }
  }
});

// UI-5 / BUGFIX-05 / BUGFIX-07 / BUGFIX-16 / PERF-MERGE / MERGED-ALBUM-TRACKLIST (owner, 11-09..11-29): with a cover
// lookup searching for Ремиксы, split five tracks into Ремиксы2 and merge them back, twice. Before the files are
// written: the notification's first click opens the release chooser after each split and Cover Look Up for Ремиксы
// after each merge, and the other surface never paints; each album's Album Details lists its own tracks with each
// track's own number from its first frame. UI-5 #3: the searching card says Searching the whole time.
test('FTC-TAGS-053 a split and merge round trip opens the release chooser after each split and Cover Look Up after each merge on the first notification click before the files are written and Album Details lists each album with its own track numbers from the first frame', { tag: ['@area:tag-edit', '@area:cover-providers'] }, async ({
  coverLookupActions,
  galleryActions,
  page,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(420_000);
  await page.setViewportSize({ width: 1280, height: 720 });
  const SPLIT_ALBUM = 'Ремиксы2';
  const splitTracks = TRACKS.filter((track) => MOVE_ORDER.includes(track.filename));
  const keptTracks = TRACKS.filter((track) => !MOVE_ORDER.includes(track.filename));
  const rowsOf = (tracks) => tracks.map((track) => ({
    number: TRACKS.indexOf(track) + 1,
    title: track.title,
    artist: '',
  }));
  const identity = (album) => ({ artist: ARTIST, album, year: YEAR });
  let taskId = '';
  let statusRecording = null;
  let saveGate = null;
  let split = false;
  let testFailure = null;

  // Opens the album's card while the save is held and records Album Details from the click.
  const expectAlbumDetailsFromFirstFrame = async (album, tracks) => {
    const frames = new AlbumDetailsFrames(page);
    await frames.start();
    let seen;
    try {
      await galleryActions.selectAlbumDetailsByIdentity(identity(album));
      await trackModalActions.waitForExactAlbumDetails({
        title: albumDetailsTitle(album),
        trackTitles: tracks.map((track) => track.title),
        displayedTrackNumbers: rowsOf(tracks).map(({ number }) => number),
      });
    } finally {
      seen = await frames.stop();
    }
    expectEveryAlbumDetailsFrame(seen.frames, { title: album, rows: rowsOf(tracks) });
    await trackModalActions.close();
  };

  // Saves with the media write held; ``whileHeld`` runs before any file is written, then the write is released.
  const saveHeld = async ({ album, trackCount, filenames, newName }, whileHeld) => {
    await tagEditorActions.openForAlbum({ ...identity(album), expectedTrackCount: trackCount, galleryActions, trackModalActions });
    if (filenames) await tagEditorActions.selectTracksByFilenames(filenames);
    else await tagEditorActions.selectAllTracks();
    await tagEditorActions.setAlbumName(newName);
    saveGate = await holdSaveBeforeMediaWrite();
    const accepted = await tagEditorActions.applyAndReturnAcceptedEdit({
      onBeforeResponse: async () => {
        await expect(tagEditorActions.tagEditor.overlay).toBeHidden();
        await trackModalActions.closeIfOpen();
        await whileHeld();
        await saveGate.release();
        saveGate = null;
      },
    });
    await accepted.waitForCompletion({ timeout: 90000 });
  };

  try {
    await stepLogger.step('Start a cover lookup for Ремиксы that keeps searching', async () => {
      await galleryActions.goto(ARTIST_VIEW_URL);
      await galleryActions.waitForGalleryReady();
      await galleryActions.selectAlbumDetailsByIdentity(identity(SOURCE_ALBUM));
      await trackModalActions.waitForLoadedSummary();
      await trackModalActions.openCoverLookup();
      await coverLookupActions.waitForModalResultsReady();
      await coverLookupActions.setProviderFixtureMode('split-identity');
      await coverLookupActions.holdLaterProviderFixture();
      const task = await coverLookupActions.startSearch();
      taskId = String(task.task?.id || '').trim();
      expect(taskId).not.toBe('');
      await coverLookupActions.closeModal();
      await trackModalActions.closeIfOpen();
      await coverLookupActions.openDrawer();
      statusRecording = await coverLookupActions.startTaskStatusRecording(taskId);
      await coverLookupActions.waitForTaskStatusById(taskId, 'Searching');
      await coverLookupActions.closeDrawer();
    });

    for (const round of [1, 2]) {
      await stepLogger.step(`Round ${round}: split five tracks into ${SPLIT_ALBUM}; before the write the notification opens only the chooser`, async () => {
        await saveHeld({ album: SOURCE_ALBUM, trackCount: TRACKS.length, filenames: splitTracks.map((track) => track.filename), newName: SPLIT_ALBUM }, async () => {
          split = true;
          await coverLookupActions.openDrawer();
          const surfaces = await coverLookupActions.openTaskByIdRecordingSurfaces(taskId, 'chooser');
          expectOnlyNotificationSurface(surfaces, 'chooser');
          const names = (await coverLookupActions.coverLookup.splitReleaseChoices.allTextContents()).join(' ');
          expect(names).toContain(SOURCE_ALBUM);
          expect(names).toContain(SPLIT_ALBUM);
          await coverLookupActions.closeSplitReleaseChooser();
          await coverLookupActions.closeDrawer();
          await expectAlbumDetailsFromFirstFrame(SOURCE_ALBUM, keptTracks);
          await expectAlbumDetailsFromFirstFrame(SPLIT_ALBUM, splitTracks);
        });
      });

      await stepLogger.step(`Round ${round}: merge ${SPLIT_ALBUM} back; before the write the notification opens only Cover Look Up for ${SOURCE_ALBUM}`, async () => {
        await saveHeld({ album: SPLIT_ALBUM, trackCount: splitTracks.length, newName: SOURCE_ALBUM }, async () => {
          split = false;
          await coverLookupActions.openDrawer();
          const surfaces = await coverLookupActions.openTaskByIdRecordingSurfaces(taskId, 'lookup');
          expectOnlyNotificationSurface(surfaces, 'lookup', { album: SOURCE_ALBUM, notAlbum: SPLIT_ALBUM });
          await coverLookupActions.closeModal();
          await coverLookupActions.closeDrawer();
          await expectAlbumDetailsFromFirstFrame(SOURCE_ALBUM, TRACKS);
        });
      });
    }

    await stepLogger.step('The card said Searching for the whole search, then found covers', async () => {
      await coverLookupActions.releaseLaterProviderFixture();
      await coverLookupActions.openDrawer();
      await coverLookupActions.waitForTaskStatusById(taskId, /covers found$/u, { timeout: 120000 });
      expectTruthfulSearchLabels(await coverLookupActions.finishTaskStatusRecording(statusRecording), {
        finished: /covers found$/u,
      });
      statusRecording = null;
    });
  } catch (error) {
    testFailure = error;
  } finally {
    await finalizeResponseOverlapCleanup(testFailure, [
      () => saveGate?.dispose(),
      () => (statusRecording ? coverLookupActions.finishTaskStatusRecording(statusRecording) : undefined),
      () => coverLookupActions.releaseLaterProviderFixture(),
      async () => {
        if (await coverLookupActions.coverLookup.splitReleaseChooser.isVisible()) {
          await coverLookupActions.closeSplitReleaseChooser();
        }
        if (await coverLookupActions.coverLookup.modal.isVisible()) await coverLookupActions.closeModal();
        await coverLookupActions.closeDrawer();
        await tagEditorActions.closeIfOpen();
        await trackModalActions.closeIfOpen();
      },
      async () => {
        if (!split) return;
        await tagEditorActions.openForAlbum({
          ...identity(SPLIT_ALBUM), expectedTrackCount: splitTracks.length, galleryActions, trackModalActions,
        });
        await tagEditorActions.selectAllTracks();
        await tagEditorActions.setAlbumName(SOURCE_ALBUM);
        await tagEditorActions.applyAndWaitForSavedFiles();
        await trackModalActions.closeIfOpen();
      },
      async () => {
        if (!taskId) return;
        await coverLookupActions.openDrawer();
        await coverLookupActions.clearTask(SOURCE_ALBUM);
        await coverLookupActions.closeDrawer();
      },
    ], 'FTC-TAGS-053 and its Ремиксы restore failed.');
  }
});

// BUGFIX-05 case 2 (owner, 2026-11-24; regression 2026-12-11 on Sandbox1): one of the split's files is missing
// from disk, so the split saves only the others (EDIT-TAGS-PARTIAL-SAVE). The notification opens the chooser of
// the albums the save made; once Ремиксы2 is merged back it opens Cover Look Up of the one Ремиксы, never the
// chooser again.
test('FTC-TAGS-065 a split that leaves a missing file unsaved opens the release chooser, and once merged back the notification opens Cover Look Up of the merged album', { tag: ['@area:tag-edit', '@area:cover-providers'] }, async ({
  coverLookupActions,
  galleryActions,
  page,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(300_000);
  await page.setViewportSize({ width: 1280, height: 720 });
  const SPLIT_ALBUM = 'Ремиксы2';
  const MISSING = '03. Конвейер.mp3';
  const splitFilenames = TRACKS.map(({ filename }) => filename).filter((filename) => MOVE_ORDER.includes(filename));
  const savedSplit = splitFilenames.filter((filename) => filename !== MISSING);
  const albumDirectory = path.join(resolveWritableFixtureMediaRoot(process.env), ARTIST, SOURCE_ALBUM);
  const missingPath = path.join(albumDirectory, MISSING);
  const hiddenPath = `${missingPath}.e2e-missing`;
  const identity = (album) => ({ artist: ARTIST, album, year: YEAR });
  const lookup = coverLookupActions.coverLookup;
  let taskId = '';
  let saveGate = null;
  let split = false;
  let testFailure = null;

  try {
    await stepLogger.step('Start a cover lookup for Ремиксы that keeps searching', async () => {
      await galleryActions.goto(ARTIST_VIEW_URL);
      await galleryActions.waitForGalleryReady();
      await galleryActions.selectAlbumDetailsByIdentity(identity(SOURCE_ALBUM));
      await trackModalActions.waitForLoadedSummary();
      await trackModalActions.openCoverLookup();
      await coverLookupActions.waitForModalResultsReady();
      await coverLookupActions.setProviderFixtureMode('split-identity');
      await coverLookupActions.holdLaterProviderFixture();
      const task = await coverLookupActions.startSearch();
      taskId = String(task.task?.id || '').trim();
      expect(taskId).not.toBe('');
      await coverLookupActions.closeModal();
      await trackModalActions.closeIfOpen();
    });

    await stepLogger.step(`Split five tracks into ${SPLIT_ALBUM}; ${MISSING} leaves the disk before the write and stays unsaved`, async () => {
      await tagEditorActions.openForAlbum({ ...identity(SOURCE_ALBUM), expectedTrackCount: TRACKS.length, galleryActions, trackModalActions });
      await tagEditorActions.selectTracksByFilenames(splitFilenames);
      await tagEditorActions.setAlbumName(SPLIT_ALBUM);
      saveGate = await holdSaveBeforeMediaWrite();
      const accepted = await tagEditorActions.applyAndReturnAcceptedEdit({
        onBeforeResponse: async () => {
          await expect(tagEditorActions.tagEditor.overlay).toBeHidden();
          await saveGate.reached();
          fs.renameSync(missingPath, hiddenPath);
          split = true;
          await saveGate.release();
          saveGate = null;
        },
      });
      expect(accepted.payload.unsaved_tracks.map(({ file_name: fileName }) => fileName)).toEqual([MISSING]);
      await expect(tagEditorActions.tagEditor.repairAlertMessage).toContainText('Not saved: “Конвейер”', { timeout: 90000 });
      await trackModalActions.closeIfOpen();
    });

    await stepLogger.step('The notification opens only the chooser, listing Ремиксы and Ремиксы2', async () => {
      await coverLookupActions.openDrawer();
      const surfaces = await coverLookupActions.openTaskByIdRecordingSurfaces(taskId, 'chooser');
      expectOnlyNotificationSurface(surfaces, 'chooser');
      await expect(lookup.splitReleaseChoices).toHaveCount(2);
      // The counts of what the save wrote (owner's screenshot: the chooser counted every selected track).
      await expect(lookup.splitReleaseChoiceByTitle(SPLIT_ALBUM)).toHaveCount(1);
      await expect(lookup.splitReleaseChoiceByTitle(SPLIT_ALBUM)).toContainText(`${savedSplit.length} tracks`);
      await coverLookupActions.closeSplitReleaseChooser();
      await coverLookupActions.closeDrawer();
    });

    await stepLogger.step(`Merge the ${savedSplit.length} saved tracks of ${SPLIT_ALBUM} back into ${SOURCE_ALBUM}`, async () => {
      await tagEditorActions.openForAlbum({ ...identity(SPLIT_ALBUM), expectedTrackCount: savedSplit.length, galleryActions, trackModalActions });
      await tagEditorActions.selectAllTracks();
      await tagEditorActions.setAlbumName(SOURCE_ALBUM);
      await tagEditorActions.applyAndWaitForSavedFiles();
      split = false;
      await trackModalActions.closeIfOpen();
    });

    await stepLogger.step(`The notification opens only Cover Look Up of the merged ${SOURCE_ALBUM}, never the chooser`, async () => {
      await coverLookupActions.openDrawer();
      const surfaces = await coverLookupActions.openTaskByIdRecordingSurfaces(taskId, 'lookup');
      expectOnlyNotificationSurface(surfaces, 'lookup', { album: SOURCE_ALBUM, notAlbum: SPLIT_ALBUM });
      await expect(lookup.splitReleaseChooser).toHaveCount(0);
      await coverLookupActions.closeModal();
      await coverLookupActions.closeDrawer();
    });
  } catch (error) {
    testFailure = error;
  } finally {
    await finalizeResponseOverlapCleanup(testFailure, [
      () => saveGate?.dispose(),
      () => {
        if (fs.existsSync(hiddenPath)) fs.renameSync(hiddenPath, missingPath);
      },
      () => coverLookupActions.releaseLaterProviderFixture(),
      async () => {
        if (await lookup.splitReleaseChooser.isVisible()) await coverLookupActions.closeSplitReleaseChooser();
        if (await lookup.modal.isVisible()) await coverLookupActions.closeModal();
        await coverLookupActions.closeDrawer();
        await tagEditorActions.closeIfOpen();
        await trackModalActions.closeIfOpen();
      },
      async () => {
        if (!split) return;
        await tagEditorActions.openForAlbum({
          ...identity(SPLIT_ALBUM), expectedTrackCount: savedSplit.length, galleryActions, trackModalActions,
        });
        await tagEditorActions.selectAllTracks();
        await tagEditorActions.setAlbumName(SOURCE_ALBUM);
        await tagEditorActions.applyAndWaitForSavedFiles();
        await trackModalActions.closeIfOpen();
      },
      async () => {
        if (!taskId) return;
        await coverLookupActions.openDrawer();
        await coverLookupActions.clearTask(SOURCE_ALBUM);
        await coverLookupActions.closeDrawer();
      },
    ], 'FTC-TAGS-065 and its Ремиксы restore failed.');
  }
});

// EDIT-TAGS-MISSING-FILE (owner, 2026-12-07 "None saved"; steps of 2026-12-09): Edit Tags on three tracks with new
// titles, one file moved out of its folder outside the app, then Apply. The two present tracks save; the alert names
// the missing one and links to Log History, which names its file and why, newest entries on top.
test('FTC-TAGS-070 a title edit of three tracks with one file moved away saves the other two, names the missing track and opens its Log History entry, newest first', { tag: '@area:tag-edit' }, async ({
  galleryActions,
  page,
  settingsModalAppBarActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
  utilityLogHistoryActions,
}) => {
  test.setTimeout(300_000);
  await page.setViewportSize({ width: 1280, height: 720 });
  const MISSING = '02. Террорист.mp3';
  const EDITS = [
    { filename: '01. Фонограммщик.mp3', title: 'Фонограммщик (ремикс)' },
    { filename: MISSING, title: 'Террорист (ремикс)' },
    { filename: '04. Храм.mp3', title: 'Храм (ремикс)' },
  ];
  const SAVED = EDITS.filter(({ filename }) => filename !== MISSING);
  const identity = { artist: ARTIST, album: SOURCE_ALBUM, year: YEAR };
  const missingPath = path.join(resolveWritableFixtureMediaRoot(process.env), ARTIST, SOURCE_ALBUM, MISSING);
  const hiddenPath = `${missingPath}.e2e-missing`;
  const titleAfterSave = ({ filename, title }) => SAVED.find((edit) => edit.filename === filename)?.title || title;
  let saved = false;
  let testFailure = null;

  try {
    const filesBefore = await readGeneratedMp3TagSnapshots({ artist: ARTIST, album: SOURCE_ALBUM });

    await stepLogger.step(`Give three tracks new titles, move ${MISSING} out of its folder, then Apply`, async () => {
      await galleryActions.goto(ARTIST_VIEW_URL);
      await galleryActions.waitForGalleryReady();
      await tagEditorActions.openForAlbum({ ...identity, expectedTrackCount: TRACKS.length, galleryActions, trackModalActions });
      for (const { filename, title } of EDITS) {
        await tagEditorActions.selectTrackByFilename(filename);
        await tagEditorActions.setTrackName(title);
      }
      await tagEditorActions.expectPendingChanges(EDITS.map(({ filename }) => filename));
      fs.renameSync(missingPath, hiddenPath);
      const accepted = await tagEditorActions.applyAndReturnAcceptedEdit();
      saved = true;
      expect(accepted.payload.unsaved_tracks.map(({ file_name: fileName }) => fileName)).toEqual([MISSING]);
    });

    await stepLogger.step('The alert says two of three tracks saved and names the missing one', async () => {
      const alert = tagEditorActions.tagEditor;
      await expect(alert.repairAlert).toContainText('Some tracks not saved', { timeout: 90000 });
      await expect(alert.repairAlertMessage).toHaveText(
        `Saved changes to 2 of 3 tracks in “${SOURCE_ALBUM}”. Not saved: “Террорист”.`,
      );
      await expect(alert.repairAlert).toHaveClass(/has-log-history-link/u);
    });

    await stepLogger.step('Its Log History link opens the entry: the file by name and why, no folder, newest on top', async () => {
      await tagEditorActions.openLogHistoryFromFailure();
      await utilityLogHistoryActions.waitForReady();
      const historyText = await utilityLogHistoryActions.readVisibleHistoryText();
      expect(historyText).toContain(`Not saved: ${MISSING} (the file is missing)`);
      expect(historyText).not.toContain(path.join(ARTIST, SOURCE_ALBUM));
      expect(historyText).not.toContain(`${ARTIST}/${SOURCE_ALBUM}/`);
      const selectedId = await utilityLogHistoryActions.readSelectedEntryId();
      const entries = await utilityLogHistoryActions.readListedEntries();
      const label = JSON.stringify(entries);
      expect(entries.find((entry) => entry.id === selectedId)?.action, label).toBe('Tag edit failed');
      // Owner (2026-12-07): the newest events are at the top; this save's entries come before every earlier one.
      expect(entries.length, label).toBeGreaterThan(1);
      const timestamps = entries.map((entry) => Date.parse(entry.timestamp));
      expect(timestamps.every(Number.isFinite), label).toBe(true);
      expect(timestamps, label).toEqual([...timestamps].sort((left, right) => right - left));
      expect(timestamps[0], label).toBeGreaterThan(timestamps.at(-1));
      await settingsModalAppBarActions.closeSettings();
    });

    await stepLogger.step('On disk the two present files have their new titles and the moved file is unchanged', async () => {
      fs.renameSync(hiddenPath, missingPath);
      const filesAfter = await readGeneratedMp3TagSnapshots({ artist: ARTIST, album: SOURCE_ALBUM });
      const changed = changedId3Frames(filesBefore, filesAfter)
        .filter(({ changedFrames }) => changedFrames.length)
        .map(({ filename, changedFrames }) => ({ filename, titleChanged: changedFrames.includes('TIT2') }));
      expect(changed).toEqual(SAVED.map(({ filename }) => ({ filename, titleChanged: true })));
    });

    await stepLogger.step('After a reload Album Details lists the two new titles and the old title of the moved track', async () => {
      const expected = TRACKS.map((track) => titleAfterSave(track));
      await expect.poll(async () => {
        await trackModalActions.closeIfOpen();
        await galleryActions.goto(ARTIST_VIEW_URL);
        await galleryActions.waitForGalleryReady();
        await galleryActions.selectAlbumDetailsByIdentity(identity);
        await trackModalActions.waitForInteractiveSummary();
        return (await trackModalActions.trackModal.readExactAlbumDetailsSnapshot()).trackTitles;
      }, { message: 'the library holds the saved titles and the returned track', timeout: 90000, intervals: [2000] })
        .toEqual(expected);
      await trackModalActions.close();
    });
  } catch (error) {
    testFailure = error;
  } finally {
    await finalizeResponseOverlapCleanup(testFailure, [
      () => {
        if (fs.existsSync(hiddenPath)) fs.renameSync(hiddenPath, missingPath);
      },
      async () => {
        if (await settingsModalAppBarActions.settingsModalAppBar.closeButton.isVisible()) {
          await settingsModalAppBarActions.closeSettings();
        }
        await tagEditorActions.closeIfOpen();
        await trackModalActions.closeIfOpen();
      },
      async () => {
        if (!saved) return;
        await galleryActions.goto(ARTIST_VIEW_URL);
        await galleryActions.waitForGalleryReady();
        await tagEditorActions.openForAlbum({ ...identity, expectedTrackCount: TRACKS.length, galleryActions, trackModalActions });
        for (const { filename } of SAVED) {
          await tagEditorActions.selectTrackByFilename(filename);
          await tagEditorActions.setTrackName(TRACKS.find((track) => track.filename === filename).title);
        }
        await tagEditorActions.applyAndWaitForSavedFiles();
        await trackModalActions.closeIfOpen();
      },
    ], 'FTC-TAGS-070 and its Ремиксы restore failed.');
  }
});

// The owner's partial split (FTC-TAGS-065): five tracks become Ремиксы2, and `03. Конвейер.mp3` leaves the disk
// while the save is held, so the save writes the other four and the library drops the missing track.
// With `leaveMissing: false` every split file is saved (the owner's split on Sandbox1).
function partialRemixesSplit({ galleryActions, tagEditorActions, trackModalActions }, { leaveMissing = true } = {}) {
  const splitAlbum = 'Ремиксы2';
  const missing = leaveMissing ? '03. Конвейер.mp3' : '';
  const splitFilenames = TRACKS.map(({ filename }) => filename).filter((filename) => MOVE_ORDER.includes(filename));
  const missingPath = path.join(resolveWritableFixtureMediaRoot(process.env), ARTIST, SOURCE_ALBUM, missing || '03. Конвейер.mp3');
  const hiddenPath = `${missingPath}.e2e-missing`;
  const identity = (album) => ({ artist: ARTIST, album, year: YEAR });
  const state = { split: false, saveGate: null };
  return {
    splitAlbum,
    missing,
    savedSplit: splitFilenames.filter((filename) => filename !== missing),
    identity,
    state,
    async split() {
      await tagEditorActions.openForAlbum({ ...identity(SOURCE_ALBUM), expectedTrackCount: TRACKS.length, galleryActions, trackModalActions });
      await tagEditorActions.selectTracksByFilenames(splitFilenames);
      await tagEditorActions.setAlbumName(splitAlbum);
      state.saveGate = await holdSaveBeforeMediaWrite();
      const accepted = await tagEditorActions.applyAndReturnAcceptedEdit({
        onBeforeResponse: async () => {
          await expect(tagEditorActions.tagEditor.overlay).toBeHidden();
          if (leaveMissing) {
            await state.saveGate.reached();
            fs.renameSync(missingPath, hiddenPath);
          }
          state.split = true;
          await state.saveGate.release();
          state.saveGate = null;
        },
      });
      if (leaveMissing) {
        expect(accepted.payload.unsaved_tracks.map(({ file_name: fileName }) => fileName)).toEqual([missing]);
        await expect(tagEditorActions.tagEditor.repairAlertMessage).toContainText('Not saved: “Конвейер”', { timeout: 90000 });
      } else {
        await accepted.waitForCompletion({ timeout: 90000 });
      }
      await trackModalActions.closeIfOpen();
    },
    async mergeBack() {
      await tagEditorActions.openForAlbum({
        ...identity(splitAlbum), expectedTrackCount: this.savedSplit.length, galleryActions, trackModalActions,
      });
      await tagEditorActions.selectAllTracks();
      await tagEditorActions.setAlbumName(SOURCE_ALBUM);
      await tagEditorActions.applyAndWaitForSavedFiles();
      state.split = false;
      await trackModalActions.closeIfOpen();
    },
    // Cleanup steps, in order: the held save, the hidden file, then the merge back if the split stayed.
    restore() {
      return [
        () => state.saveGate?.dispose(),
        () => {
          if (fs.existsSync(hiddenPath)) fs.renameSync(hiddenPath, missingPath);
        },
        async () => {
          if (state.split) await this.mergeBack();
        },
      ];
    },
  };
}

// Records the status of every Cover Look Up gallery read from now on.
// Also counts the answered task polls (`/utilities/cover-lookup/tasks`), the reads that refresh an open lookup.
function recordGalleryStatuses(page) {
  const statuses = [];
  const recorder = { statuses, taskPolls: 0 };
  const listener = (response) => {
    const { pathname } = new URL(response.url());
    if (pathname === '/utilities/cover-lookup/gallery') statuses.push(response.status());
    if (pathname === '/utilities/cover-lookup/tasks') recorder.taskPolls += 1;
  };
  page.on('response', listener);
  recorder.stop = () => page.off('response', listener);
  return recorder;
}

// Owner (2026-12-11, Sandbox1): after the partial split, choosing Ремиксы2 in the chooser answered 409 "Lookup task
// does not belong to this album", because the task still listed the track the library dropped. Choosing a release
// opens Cover Look Up of that release's tracks the library has.
test('FTC-TAGS-066 after a split that leaves a missing file unsaved, choosing Ремиксы2 in the chooser opens Cover Look Up of Ремиксы2', { tag: ['@area:tag-edit', '@area:cover-providers'] }, async ({
  coverLookupActions,
  galleryActions,
  page,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(300_000);
  await page.setViewportSize({ width: 1280, height: 720 });
  const remixes = partialRemixesSplit({ galleryActions, tagEditorActions, trackModalActions });
  const lookup = coverLookupActions.coverLookup;
  let taskId = '';
  let gallery = null;
  let testFailure = null;

  try {
    await stepLogger.step('Start a cover lookup for Ремиксы that keeps searching', async () => {
      await galleryActions.goto(ARTIST_VIEW_URL);
      await galleryActions.waitForGalleryReady();
      await galleryActions.selectAlbumDetailsByIdentity(remixes.identity(SOURCE_ALBUM));
      await trackModalActions.waitForLoadedSummary();
      await trackModalActions.openCoverLookup();
      await coverLookupActions.waitForModalResultsReady();
      await coverLookupActions.setProviderFixtureMode('split-identity');
      await coverLookupActions.holdLaterProviderFixture();
      const task = await coverLookupActions.startSearch();
      taskId = String(task.task?.id || '').trim();
      expect(taskId).not.toBe('');
      await coverLookupActions.closeModal();
      await trackModalActions.closeIfOpen();
    });

    await stepLogger.step(`Split five tracks into ${remixes.splitAlbum}; ${remixes.missing} leaves the disk and stays unsaved`, async () => {
      await remixes.split();
    });

    await stepLogger.step(`Choose ${remixes.splitAlbum} in the chooser: Cover Look Up of ${remixes.splitAlbum} opens and stays`, async () => {
      await coverLookupActions.openDrawer();
      const surfaces = await coverLookupActions.openTaskByIdRecordingSurfaces(taskId, 'chooser');
      expectOnlyNotificationSurface(surfaces, 'chooser');
      await expect(lookup.splitReleaseChoiceByTitle(remixes.splitAlbum)).toContainText(`${remixes.savedSplit.length} tracks`);
      gallery = recordGalleryStatuses(page);
      await lookup.splitReleaseChoiceByTitle(remixes.splitAlbum).click();
      await lookup.splitReleaseOpenButton.click();
      await expect(lookup.modal).toBeVisible();
      await coverLookupActions.waitForModalResultsReady();
      await expect(lookup.modalSubtitle).toContainText(remixes.splitAlbum);
      await expect(lookup.splitReleaseChooser).toBeHidden();
      // The search is still running; its progress polls read the gallery again and must keep it. Two polls
      // answered after the results showed: the page polls one at a time, so the first one's refresh has run.
      const pollsAtResults = gallery.taskPolls;
      await expect.poll(() => gallery.taskPolls - pollsAtResults, { timeout: 10_000 }).toBeGreaterThanOrEqual(2);
      await expect(lookup.modal).toBeVisible();
      await expect(lookup.modalSubtitle).toContainText(remixes.splitAlbum);
      expect(gallery.statuses.length).toBeGreaterThan(0);
      expect(gallery.statuses.filter((status) => status !== 200), 'A Cover Look Up gallery read failed.').toEqual([]);
      gallery.stop();
      gallery = null;
      await coverLookupActions.closeModal();
      await coverLookupActions.closeDrawer();
    });
  } catch (error) {
    testFailure = error;
  } finally {
    const [disposeSaveGate, restoreMissingFile, mergeBack] = remixes.restore();
    await finalizeResponseOverlapCleanup(testFailure, [
      disposeSaveGate,
      restoreMissingFile,
      () => gallery?.stop(),
      () => coverLookupActions.releaseLaterProviderFixture(),
      async () => {
        if (await lookup.splitReleaseChooser.isVisible()) await coverLookupActions.closeSplitReleaseChooser();
        if (await lookup.modal.isVisible()) await coverLookupActions.closeModal();
        await coverLookupActions.closeDrawer();
        await tagEditorActions.closeIfOpen();
        await trackModalActions.closeIfOpen();
      },
      mergeBack,
      async () => {
        if (!taskId) return;
        await coverLookupActions.openDrawer();
        await coverLookupActions.clearTask(SOURCE_ALBUM);
        await coverLookupActions.closeDrawer();
      },
    ], 'FTC-TAGS-066 and its Ремиксы restore failed.');
  }
});

// BUGFIX-05 case 4 (owner): a lookup started on the split's second album, Ремиксы2. Once Ремиксы2 is merged back,
// its notification, opened on a freshly loaded page, opens Cover Look Up of the merged Ремиксы, never the chooser.
test('FTC-TAGS-067 a lookup on the split album Ремиксы2, merged back, opens Cover Look Up of the merged Ремиксы from its notification on a fresh page', { tag: ['@area:tag-edit', '@area:cover-providers'] }, async ({
  coverLookupActions,
  galleryActions,
  page,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(300_000);
  await page.setViewportSize({ width: 1280, height: 720 });
  const remixes = partialRemixesSplit({ galleryActions, tagEditorActions, trackModalActions });
  const lookup = coverLookupActions.coverLookup;
  let taskId = '';
  let testFailure = null;

  try {
    await stepLogger.step(`Split five tracks into ${remixes.splitAlbum}; ${remixes.missing} leaves the disk and stays unsaved`, async () => {
      await galleryActions.goto(ARTIST_VIEW_URL);
      await galleryActions.waitForGalleryReady();
      await remixes.split();
    });

    await stepLogger.step(`Start a cover lookup for ${remixes.splitAlbum} that keeps searching`, async () => {
      await galleryActions.selectAlbumDetailsByIdentity(remixes.identity(remixes.splitAlbum));
      await trackModalActions.waitForLoadedSummary();
      await trackModalActions.openCoverLookup();
      await coverLookupActions.waitForModalResultsReady();
      await coverLookupActions.setProviderFixtureMode('split-identity');
      await coverLookupActions.holdLaterProviderFixture();
      const task = await coverLookupActions.startSearch();
      taskId = String(task.task?.id || '').trim();
      expect(taskId).not.toBe('');
      await coverLookupActions.closeModal();
      await trackModalActions.closeIfOpen();
    });

    await stepLogger.step(`Merge the ${remixes.savedSplit.length} saved tracks of ${remixes.splitAlbum} back into ${SOURCE_ALBUM}`, async () => {
      await remixes.mergeBack();
    });

    await stepLogger.step(`On a freshly loaded page the ${remixes.splitAlbum} notification opens only Cover Look Up of ${SOURCE_ALBUM}`, async () => {
      await galleryActions.goto(ARTIST_VIEW_URL);
      await galleryActions.waitForGalleryReady();
      await coverLookupActions.openDrawer();
      const surfaces = await coverLookupActions.openTaskByIdRecordingSurfaces(taskId, 'lookup');
      expectOnlyNotificationSurface(surfaces, 'lookup', { album: SOURCE_ALBUM, notAlbum: remixes.splitAlbum });
      await expect(lookup.splitReleaseChooser).toHaveCount(0);
      await coverLookupActions.closeModal();
      await coverLookupActions.closeDrawer();
    });
  } catch (error) {
    testFailure = error;
  } finally {
    const [disposeSaveGate, restoreMissingFile, mergeBack] = remixes.restore();
    await finalizeResponseOverlapCleanup(testFailure, [
      disposeSaveGate,
      restoreMissingFile,
      () => coverLookupActions.releaseLaterProviderFixture(),
      async () => {
        if (await lookup.splitReleaseChooser.isVisible()) await coverLookupActions.closeSplitReleaseChooser();
        if (await lookup.modal.isVisible()) await coverLookupActions.closeModal();
        await coverLookupActions.closeDrawer();
        await tagEditorActions.closeIfOpen();
        await trackModalActions.closeIfOpen();
      },
      mergeBack,
      async () => {
        if (!taskId) return;
        await coverLookupActions.openDrawer();
        await lookup.taskCardById(taskId).getByRole('button', { name: 'Delete notification', exact: true }).click();
        await coverLookupActions.closeDrawer();
      },
    ], 'FTC-TAGS-067 and its Ремиксы restore failed.');
  }
});

// Owner (2026-12-11, Sandbox1), three reports on one flow. After a split, the release chooser lists the releases in
// the gallery's order (artist, year, album name: Ремиксы before Ремиксы2). A chosen release owns the notification
// for good: reopening it, on the same page or a freshly loaded one, opens that release's Cover Look Up and never the
// chooser again. The lookup header's album link opens that release's Album Details and keeps it open.
for (const [caseId, choice] of [['FTC-TAGS-068', 'Ремиксы'], ['FTC-TAGS-069', 'Ремиксы2']]) {
  test(`${caseId} after a split the chooser lists Ремиксы before Ремиксы2, and once ${choice} is chosen its notification opens Cover Look Up of ${choice} again on the same and a fresh page, whose header opens Album Details of ${choice}`, { tag: ['@area:tag-edit', '@area:cover-providers'] }, async ({
    coverLookupActions,
    galleryActions,
    page,
    stepLogger,
    tagEditorActions,
    trackModalActions,
  }) => {
    test.setTimeout(360_000);
    await page.setViewportSize({ width: 1280, height: 720 });
    const remixes = partialRemixesSplit({ galleryActions, tagEditorActions, trackModalActions }, { leaveMissing: false });
    const lookup = coverLookupActions.coverLookup;
    const chosenTracks = TRACKS.filter((track) => (
      choice === remixes.splitAlbum ? remixes.savedSplit : TRACKS.map(({ filename }) => filename)
        .filter((filename) => !remixes.savedSplit.includes(filename))
    ).includes(track.filename));
    let taskId = '';
    let gallery = null;
    let testFailure = null;

    // The notification opens only Cover Look Up of the chosen release, and every gallery read succeeds.
    const reopenShowsChosenRelease = async () => {
      gallery = recordGalleryStatuses(page);
      await coverLookupActions.openDrawer();
      const surfaces = await coverLookupActions.openTaskByIdRecordingSurfaces(taskId, 'lookup');
      expectOnlyNotificationSurface(surfaces, 'lookup', {
        album: choice, notAlbum: choice === SOURCE_ALBUM ? remixes.splitAlbum : undefined,
      });
      await expect(lookup.splitReleaseChooser).toHaveCount(0);
      expect(gallery.statuses.filter((status) => status !== 200), 'A Cover Look Up gallery read failed.').toEqual([]);
      gallery.stop();
      gallery = null;
    };

    try {
      await stepLogger.step('Start a cover lookup for Ремиксы that keeps searching', async () => {
        await galleryActions.goto(ARTIST_VIEW_URL);
        await galleryActions.waitForGalleryReady();
        await galleryActions.selectAlbumDetailsByIdentity(remixes.identity(SOURCE_ALBUM));
        await trackModalActions.waitForLoadedSummary();
        await trackModalActions.openCoverLookup();
        await coverLookupActions.waitForModalResultsReady();
        await coverLookupActions.setProviderFixtureMode('split-identity');
        await coverLookupActions.holdLaterProviderFixture();
        const task = await coverLookupActions.startSearch();
        taskId = String(task.task?.id || '').trim();
        expect(taskId).not.toBe('');
        await coverLookupActions.closeModal();
        await trackModalActions.closeIfOpen();
      });

      await stepLogger.step(`Split five tracks into ${remixes.splitAlbum}`, async () => {
        await remixes.split();
      });

      await stepLogger.step(`The chooser lists ${SOURCE_ALBUM} before ${remixes.splitAlbum}; choosing ${choice} opens its Cover Look Up`, async () => {
        await coverLookupActions.openDrawer();
        const surfaces = await coverLookupActions.openTaskByIdRecordingSurfaces(taskId, 'chooser');
        expectOnlyNotificationSurface(surfaces, 'chooser');
        await expect(lookup.splitReleaseChoices).toHaveCount(2);
        await expect(lookup.splitReleaseChoices.nth(0)).toContainText(SOURCE_ALBUM);
        await expect(lookup.splitReleaseChoices.nth(0)).not.toContainText(remixes.splitAlbum);
        await expect(lookup.splitReleaseChoices.nth(1)).toContainText(remixes.splitAlbum);
        gallery = recordGalleryStatuses(page);
        // The rows are in the order just checked; a title filter for Ремиксы would also match Ремиксы2.
        await lookup.splitReleaseChoices.nth(choice === SOURCE_ALBUM ? 0 : 1).click();
        await lookup.splitReleaseOpenButton.click();
        await expect(lookup.modal).toBeVisible();
        await coverLookupActions.waitForModalResultsReady();
        await expect(lookup.modalSubtitle).toContainText(choice);
        expect(gallery.statuses.filter((status) => status !== 200), 'A Cover Look Up gallery read failed.').toEqual([]);
        gallery.stop();
        gallery = null;
      });

      await stepLogger.step(`The header's album link opens Album Details of ${choice}, and it stays open`, async () => {
        await lookup.albumDetailsLink.click();
        await trackModalActions.waitForExactAlbumDetails({
          title: albumDetailsTitle(choice),
          trackTitles: chosenTracks.map((track) => track.title),
          displayedTrackNumbers: chosenTracks.map((track) => TRACKS.indexOf(track) + 1),
        });
        // Still the chosen release 1.5 s later: nothing replaces it once it showed.
        await page.waitForTimeout(1500);
        await trackModalActions.waitForExactAlbumDetails({
          title: albumDetailsTitle(choice),
          trackTitles: chosenTracks.map((track) => track.title),
          displayedTrackNumbers: chosenTracks.map((track) => TRACKS.indexOf(track) + 1),
        });
        await trackModalActions.close();
        await coverLookupActions.closeDrawer();
      });

      await stepLogger.step(`Reopened on the same page, the notification opens only Cover Look Up of ${choice}`, async () => {
        await reopenShowsChosenRelease();
        await coverLookupActions.closeModal();
        await coverLookupActions.closeDrawer();
      });

      await stepLogger.step(`Reopened on a freshly loaded page, the notification opens only Cover Look Up of ${choice}`, async () => {
        await galleryActions.goto(ARTIST_VIEW_URL);
        await galleryActions.waitForGalleryReady();
        await reopenShowsChosenRelease();
        await coverLookupActions.closeModal();
        await coverLookupActions.closeDrawer();
      });
    } catch (error) {
      testFailure = error;
    } finally {
      const [disposeSaveGate, restoreMissingFile, mergeBack] = remixes.restore();
      await finalizeResponseOverlapCleanup(testFailure, [
        disposeSaveGate,
        restoreMissingFile,
        () => gallery?.stop(),
        () => coverLookupActions.releaseLaterProviderFixture(),
        async () => {
          if (await lookup.splitReleaseChooser.isVisible()) await coverLookupActions.closeSplitReleaseChooser();
          if (await lookup.modal.isVisible()) await coverLookupActions.closeModal();
          await coverLookupActions.closeDrawer();
          await tagEditorActions.closeIfOpen();
          await trackModalActions.closeIfOpen();
        },
        mergeBack,
        async () => {
          if (!taskId) return;
          await coverLookupActions.openDrawer();
          await lookup.taskCardById(taskId).getByRole('button', { name: 'Delete notification', exact: true }).click();
          await coverLookupActions.closeDrawer();
        },
      ], `${caseId} and its Ремиксы restore failed.`);
    }
  });
}
