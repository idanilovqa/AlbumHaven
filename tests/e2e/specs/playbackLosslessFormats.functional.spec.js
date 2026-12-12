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
      await galleryActions.waitForAlbumVisible(ALBUM);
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

// Owner 2026-12-08 (STREAM-LOSSY-ORIGINAL-01, "Could they be streamed in their original quality if we add decoders
// for them? / Add."): in the browser an OGG Vorbis, an Opus and an AAC track start, seek to the middle and play
// their own audio, not a FLAC copy. Opus and Vorbis decode with the vendored decoders on every browser; AAC needs
// the browser's WebCodecs AAC decoder, and a browser without one gets FLAC.
// The library indexes no .opus file (music_app/services/library_audio_formats.py), so the Opus track is Ogg Opus.
const LOSSY_ARTIST = 'Lossy Formats Playback Artist';
const LOSSY_ALBUM = 'Lossy Formats Playback Album';
const LOSSY_YEAR = 2020;
const LOSSY_TRACKS = [['Vorbis One', 'vorbis'], ['Opus Two', 'opus'], ['AAC Three', 'aac']];

// What the client decodes, and the codec the playing track's stream arrives in.
async function readPlayingStreamCodec(page) {
  // parity-check: allow-read-only-measurement-evaluate -- production streaming engine codec state
  return page.evaluate(() => {
    const engine = streamingEngineState();
    return {
      decodes: [...(engine.encodedCodecs || [])],
      wire: String(engine.roles?.current?.encoded?.codec || ''),
      path: String(engine.roles?.current?.track?.path || ''),
    };
  });
}

test('FTC-PLAYER-037 an OGG Vorbis, an Opus and an AAC track each play and seek to the middle in the browser as their own audio', { tag: '@area:playback' }, async ({
  appBarActions,
  context,
  galleryActions,
  globalPlayerActions,
  managedAppLifecycle,
  page,
  playbackEvidence,
  stepLogger,
  trackModalActions,
}) => {
  test.setTimeout(300000);
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add a folder of an OGG Vorbis, an Opus and an AAC track and rescan the library', async () => {
      await managedAppLifecycle.stop();
      fixture = await createWatchedLosslessAlbumFixture({
        artist: LOSSY_ARTIST, album: LOSSY_ALBUM, year: LOSSY_YEAR, seconds: SECONDS_PER_TRACK, formats: 'lossy',
        context, managedAppLifecycle,
      });
      expect(fixture.fileNames.map((name) => name.split('.').at(-1))).toEqual(['ogg', 'ogg', 'm4a']);
      await managedAppLifecycle.restart();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await appBarActions.triggerFullRescanAndWait();
      await appBarActions.waitForScanAndCoverRefreshIdle();
    });

    await stepLogger.step('The album shows in the gallery and its Album Details list every track and length', async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(LOSSY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      await galleryActions.waitForAlbumVisible(LOSSY_ALBUM);
      await galleryActions.selectAlbumDetailsByIdentity({ artist: LOSSY_ARTIST, album: LOSSY_ALBUM, year: String(LOSSY_YEAR) });
      await trackModalActions.waitForExactAlbumDetails({
        title: `${LOSSY_ARTIST} • ${LOSSY_ALBUM} • ${LOSSY_YEAR}`,
        trackTitles: LOSSY_TRACKS.map(([title]) => title),
        displayedTrackNumbers: [1, 2, 3],
      });
    });

    for (const [title, codec] of LOSSY_TRACKS) {
      await stepLogger.step(`Press ${title}: it is heard as its own ${codec} audio, then seeks to the middle and plays on`, async () => {
        const mark = await playbackEvidence.playbackMark();
        const track = await trackModalActions.playTrackByTitle(title);
        const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: track.path });
        expect(evidence.nonZeroSamples).toBeGreaterThan(0);
        expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
        await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 1 });
        await globalPlayerActions.expectPlayableTrackRestored({ path: track.path, title });
        const stream = await readPlayingStreamCodec(page);
        stepLogger.note(`${title}: the browser decodes ${stream.decodes.join(', ')}; the stream arrives as ${stream.wire}`, 1);
        expect(stream.path).toBe(track.path);
        // Opus and Vorbis decoders ship with the app; AAC is the browser's own WebCodecs decoder.
        if (codec !== 'aac') expect(stream.decodes, `the client decodes ${codec}`).toContain(codec);
        expect(stream.wire, `${title} arrives as its own audio`).toBe(stream.decodes.includes(codec) ? codec : 'flac');

        const middle = SECONDS_PER_TRACK / 2;
        const seekMark = await playbackEvidence.playbackMark();
        await globalPlayerActions.seekToSeconds(middle);
        const afterSeek = await playbackEvidence.waitForTrackPlaybackEvidence({ after: seekMark, path: track.path });
        expect(afterSeek.nonZeroSamples, `${title} is heard after the seek`).toBeGreaterThan(0);
        await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: middle });
        await expect(globalPlayerActions.globalPlayer.time).toHaveText(/^0:0[4-8]\s*\//u);
        expect((await readPlayingStreamCodec(page)).wire, `${title} still plays its own audio after the seek`).toBe(stream.wire);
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
