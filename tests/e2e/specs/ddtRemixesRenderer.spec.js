import { expect, test } from '../support/baseFixtures.js';
import { finalizeResponseOverlapCleanup } from '../helpers/failureSafeCleanup.js';
import { readGeneratedMp3AlbumTags } from '../helpers/physicalTagHelpers.js';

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
