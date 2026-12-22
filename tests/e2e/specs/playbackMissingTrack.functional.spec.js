import { expect, test } from '../support/baseFixtures.js';
import { createWatchedAlbumFixture } from '../helpers/libraryFilesystemWatcherFixture.js';

// Owner report 2026-12-09 (ДДТ – Ремиксы, one track's file removed from disk): "when i removed song playback
// cannot start on it in the table. so let's have 'Playback unavailable for this track' in the player message
// (same style as other messages), and no empty waveform box, and play button disabled." Before, a generic
// "Playback is unavailable." toast showed while the player kept an empty waveform box and an enabled Play.
const ARTIST = 'Missing Track Playback Artist';
const ALBUM = 'Missing Track Playback Album';
const YEAR = 2012;
const TRACKS = ['Removed From Disk', 'Still On Disk'];
const OWNED_DIRECTORY = 'missing-track-playback';

test('FTC-PLAYER-035 a song whose file was removed says "Playback unavailable for this track" in the player, and a playable song restores it', { tag: '@area:playback' }, async ({
  appBarActions,
  context,
  galleryActions,
  globalPlayerActions,
  managedAppLifecycle,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.setTimeout(300000);
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Index an owned two-track album and open its Album Details', async () => {
      await managedAppLifecycle.stop();
      fixture = await createWatchedAlbumFixture({
        artist: ARTIST, album: ALBUM, year: YEAR, trackTitles: TRACKS,
        ownedDirectoryName: OWNED_DIRECTORY, context, managedAppLifecycle,
      });
      await managedAppLifecycle.restart();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await appBarActions.triggerFullRescanAndWait();
      await appBarActions.waitForScanAndCoverRefreshIdle();
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      await galleryActions.selectAlbumDetailsByIdentity({ artist: ARTIST, album: ALBUM, year: String(YEAR) });
      await trackModalActions.waitForExactAlbumDetails({
        title: `${ARTIST} • ${ALBUM} • ${YEAR}`, trackTitles: TRACKS,
      });
    });

    await stepLogger.step('Remove the first song\'s file and press it: the player says it cannot play it', async () => {
      const claim = page.waitForResponse((response) => response.request().method() === 'PUT'
        && new URL(response.url()).pathname === '/playback/state');
      fixture.deleteTrack(0);
      await trackModalActions.playTrackByTitle(TRACKS[0]);
      expect((await claim).status(), 'the server finds no file for the removed song').toBe(404);
      await globalPlayerActions.expectUnplayableTrackMessage({ title: TRACKS[0] });
    });

    await stepLogger.step('Press the song still on disk: waveform, time and an enabled Play return', async () => {
      const track = await trackModalActions.playTrackByTitle(TRACKS[1]);
      await globalPlayerActions.expectPlayableTrackRestored({ path: track.path, title: TRACKS[1] });
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});
