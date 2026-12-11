import { expect, test } from '../support/baseFixtures.js';
import { createWatchedLosslessAlbumFixture } from '../helpers/libraryFilesystemWatcherFixture.js';

// Owner decision 2026-12-11 ("add, yes"): the library indexes WavPack (.wv) and TTA (.tta) files. Before,
// such an album never entered the library, though both formats already stream as their own audio.
const ARTIST = 'Lossless Formats Playback Artist';
const ALBUM = 'Lossless Formats Playback Album';
const YEAR = 2019;
const TRACKS = ['WavPack One', 'WavPack Two', 'TTA Three', 'TTA Four'];
const SECONDS_PER_TRACK = 8;

test('FTC-PLAYER-036 a WavPack and TTA album appears in the gallery with its tags and lengths, and both formats play', { tag: '@area:playback' }, async ({
  appBarActions,
  context,
  galleryActions,
  globalPlayerActions,
  managedAppLifecycle,
  playbackEvidence,
  stepLogger,
  trackModalActions,
}) => {
  test.setTimeout(300000);
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add a folder of two WavPack and two TTA tracks and rescan the library', async () => {
      await managedAppLifecycle.stop();
      fixture = await createWatchedLosslessAlbumFixture({
        artist: ARTIST, album: ALBUM, year: YEAR, seconds: SECONDS_PER_TRACK, context, managedAppLifecycle,
      });
      expect(fixture.fileNames.map((name) => name.split('.').at(-1))).toEqual(['wv', 'wv', 'tta', 'tta']);
      await managedAppLifecycle.restart();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await appBarActions.triggerFullRescanAndWait();
      await appBarActions.waitForScanAndCoverRefreshIdle();
    });

    await stepLogger.step('The album shows in the gallery and its Album Details list every track and length', async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      await galleryActions.waitForAlbumVisibleUnderHeading(ARTIST, ALBUM);
      await galleryActions.selectAlbumDetailsByIdentity({ artist: ARTIST, album: ALBUM, year: String(YEAR) });
      await trackModalActions.waitForExactAlbumDetails({
        title: `${ARTIST} • ${ALBUM} • ${YEAR}`, trackTitles: TRACKS, displayedTrackNumbers: [1, 2, 3, 4],
      });
      expect(await trackModalActions.readTotalLengthSeconds()).toBe(TRACKS.length * SECONDS_PER_TRACK);
    });

    for (const title of [TRACKS[0], TRACKS[2]]) {
      await stepLogger.step(`Press ${title}: it is heard, its time moves and the player shows it`, async () => {
        const mark = await playbackEvidence.playbackMark();
        const track = await trackModalActions.playTrackByTitle(title);
        const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: track.path });
        expect(evidence.nonZeroSamples).toBeGreaterThan(0);
        expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
        await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 1 });
        await globalPlayerActions.expectPlayableTrackRestored({ path: track.path, title });
        await expect(globalPlayerActions.globalPlayer.time).not.toHaveText(/^0:00\s*\//u);
      });
    }
    await globalPlayerActions.pauseIfPlaying();
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});
