import fs from 'node:fs/promises';
import { expect, test } from '../support/baseFixtures.js';
import { signIn } from '../phase7/actions/authActions.js';

// The web side of the emulator's PhoneWebHandoverTest (FTC-SHELL-016, FTC-SHELL-017), on the same
// account and real server at the same time. Each side asserts what its own page and output show.
test.use({ reuseAuthentication: false, authenticateFreshBrowserSession: false });

const ARTIST = 'Android Handover Fixture';
const ALBUM = 'Phone Signals';
const TITLE = 'Long Phone Signal';
// The phone asserts it continues from at least here.
const WEB_START_SECONDS = 300;
// The phone's app is installed and opened only once the web plays.
const PHONE_WAIT_MS = 8 * 60 * 1000;
// Once the phone has paused, a press here starts at once: there is no pause hold to wait out.
const STARTS_AT_ONCE_MS = 10000;

test('FTC-SHELL-016 FTC-SHELL-017 web side: the phone continues the web\'s song from its place, then after a pause on the phone a press here plays here at once', {
  tag: '@area:playback',
}, async ({ page, galleryActions, globalPlayerActions, playbackEvidence, trackModalActions, stepLogger }) => {
  const player = globalPlayerActions.globalPlayer;
  let track;

  await stepLogger.step('The web plays the long song from 5:00, then lets the phone start', async () => {
    await signIn(page);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({ artist: ARTIST, album: ALBUM, year: '2026' });
    const mark = await playbackEvidence.playbackMark();
    track = await trackModalActions.playTrackByTitle(TITLE);
    await trackModalActions.close();
    const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: track.path });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
    await globalPlayerActions.seekToSeconds(WEB_START_SECONDS);
    await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: WEB_START_SECONDS });
    await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    await fs.writeFile(String(process.env.ANDROID_HANDOVER_WEB_PLAYING_FILE), 'playing\n');
  });

  await stepLogger.step('FTC-SHELL-016: after Play here on the phone, the web is silent and shows the song playing elsewhere', async () => {
    await expect(player.elsewhereOverlay).toBeVisible({ timeout: PHONE_WAIT_MS });
    await globalPlayerActions.expectPlayingElsewhereOverlay({ artist: ARTIST, album: ALBUM, title: TITLE });
    const silent = await playbackEvidence.playbackMark();
    await page.waitForTimeout(3000);
    expect((await playbackEvidence.playbackMark()).renderedFrame).toBe(silent.renderedFrame);
  });

  await stepLogger.step('FTC-SHELL-017: the phone pauses, and Play here sounds here at once', async () => {
    // Paused, the phone gives its claim back, so nothing shows as playing elsewhere.
    await expect(player.elsewhereOverlay).toBeHidden({ timeout: PHONE_WAIT_MS });
    await expect(player.playButton).toHaveAttribute('aria-label', 'Play');
    await expect(player.playButton).toBeEnabled();
    const mark = await playbackEvidence.playbackMark();
    await player.playButton.click();

    const evidence = await playbackEvidence.waitForTrackPlaybackEvidence(
      { after: mark, path: track.path },
      { timeout: STARTS_AT_ONCE_MS },
    );
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
    await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    await expect(player.elsewhereOverlay).toBeHidden();
    await expect(player.title).toContainText(TITLE);

    // It plays on while the phone checks that it stays silent and shows this song as playing elsewhere.
    const playing = await playbackEvidence.playbackMark();
    await page.waitForTimeout(10000);
    expect((await playbackEvidence.playbackMark()).renderedFrame).toBeGreaterThan(playing.renderedFrame);
    await expect(player.elsewhereOverlay).toBeHidden();
  });
});
