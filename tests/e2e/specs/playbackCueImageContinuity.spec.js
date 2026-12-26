import { expect, test } from '../support/baseFixtures.js';
import { createWatchedCueAlbumFixture } from '../helpers/libraryFilesystemWatcherFixture.js';
import { startCpuLoad } from '../helpers/cpuLoad.js';
import { startNetworkRelay } from '../helpers/networkRelay.js';
import { slowPlaybackReferences } from '../helpers/playbackResumeHelpers.js';
import {
  defineStrictContinuityBudget,
  defineTimingBudget,
  expectTimingBudget,
  forgetKeptStreamingTracks,
  readGaplessPlaybackDiagnostics,
} from '../helpers/index.js';

// Owner reports, Sandbox1 2026-12-09, on the test album (four tones in one WAV image with a CUE sheet):
// "on album haven test album 4th track cannot even start" (0:00 / 0:10, pending) and "CUE playing always
// stalls at the end of the cue track, does not go smoothly to the next." The server started FFmpeg twice
// per track (a probe, then the encoder): 3.3 s to the encoder and 5.6 s to the first frame.
const ARTIST = 'CUE Playback Fixture Artist';
const ALBUM = 'Four Tone CUE Playback Fixture';
const YEAR = 2012;
const TRACKS = ['Tone One', 'Tone Two', 'Tone Three', 'Tone Four'];
const SECONDS_PER_TRACK = 8;
const CPU_SLOWDOWN = 4;
// FTC-PLAYER-026's press-to-sound budget, unchanged for a CUE track of a WAV image.
const CUE_TRACK_START_BUDGET = defineTimingBudget({
  metricId: 'playback-start.cueImageTrackClickToSoundMs',
  targetMaximum: 1000,
  graceMs: 400,
});
// The other computer shows what plays within two of its playback heartbeats (10 s each).
const PLAYING_ELSEWHERE_BUDGET = defineTimingBudget({
  metricId: 'playback-ownership.playingElsewhereShownMs',
  targetMaximum: 20000,
  graceMs: 400,
});
// The album's position never stops for more than half a second of wall time (strict: no grace).
const STILL_POSITION_LIMIT = defineStrictContinuityBudget({
  metricId: 'playback-cue-image.continuity.longestStillMs',
  targetMaximum: 500,
});
// One rendered frame at 60 Hz, doubled for a page slowed by CPU throttling: a boundary may show the
// buffering state for no longer than that (strict: no grace).
const BUFFERING_LIMIT = defineStrictContinuityBudget({
  metricId: 'playback-cue-image.continuity.longestBufferingMs',
  targetMaximum: 2 * (1000 / 60),
});
// A slow connection that still carries the stream faster than it plays (WAV of 22.05 kHz mono as FLAC).
const PLAYBACK_BYTES_PER_SECOND = 96 * 1024;

async function withCueAlbum({ appBarActions, context, galleryActions, managedAppLifecycle }, run) {
  let fixture;
  let originalFailure;
  try {
    await managedAppLifecycle.stop();
    fixture = await createWatchedCueAlbumFixture({
      artist: ARTIST, album: ALBUM, year: YEAR, trackTitles: TRACKS, secondsPerTrack: SECONDS_PER_TRACK,
      context, managedAppLifecycle,
    });
    await managedAppLifecycle.restart();
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await appBarActions.triggerFullRescanAndWait();
    await appBarActions.waitForScanAndCoverRefreshIdle();
    await run();
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
}

async function openCueAlbum({ galleryActions, navigationPanelActions, page, trackModalActions }, origin = '') {
  await page.goto(`${origin}/?surface=albums`);
  await forgetKeptStreamingTracks(page);
  await galleryActions.waitForGalleryReady();
  await navigationPanelActions.selectSidebarArtistByName(ARTIST);
  await navigationPanelActions.waitForSidebarSelection(ARTIST);
  await galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
  await trackModalActions.waitForInteractiveSummary();
  for (const [index, title] of TRACKS.entries()) {
    expect((await trackModalActions.readTrackAt(index)).title).toBe(title);
  }
}

// Every animation frame from now on: the playing track, its time, and whether the player waits for audio.
async function startPositionRecorder(page) {
  // parity-check: allow-read-only-measurement-evaluate -- per-frame production playback snapshot
  const recording = await page.evaluateHandle(() => {
    const samples = [];
    let stopped = false;
    const record = () => {
      if (stopped) return;
      const snapshot = getStreamingPlaybackSnapshot();
      samples.push({
        atMs: performance.now(),
        path: String(state.player?.current?.path || ''),
        currentTime: Number(snapshot.currentTime || 0),
        paused: Boolean(snapshot.paused),
        buffering: Boolean(snapshot.diagnostics?.buffering),
        underruns: Number(snapshot.diagnostics?.underruns || 0),
      });
      requestAnimationFrame(record);
    };
    requestAnimationFrame(record);
    return { finish: () => { stopped = true; return samples; } };
  });
  return {
    async stop() {
      // parity-check: allow-read-only-measurement-evaluate -- stop the read-only recorder and return its samples
      const samples = await recording.evaluate((handle) => handle.finish());
      await recording.dispose();
      return samples;
    },
  };
}

function longestBufferingMs(samples) {
  let longest = 0;
  let since = null;
  for (const sample of samples) {
    if (sample.buffering && since === null) since = sample.atMs;
    if (!sample.buffering && since !== null) {
      longest = Math.max(longest, sample.atMs - since);
      since = null;
    }
  }
  if (since !== null) longest = Math.max(longest, samples.at(-1).atMs - since);
  return longest;
}

test('FTC-PLAYER-031 each track of a CUE album in one WAV image is heard within the press budget', { tag: ['@area:playback', '@runner-exclusive'] }, async ({
  appBarActions,
  context,
  galleryActions,
  globalPlayerActions,
  managedAppLifecycle,
  navigationPanelActions,
  page,
  playbackEvidence,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityAppearanceActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(6 * 60 * 1000);
  await withCueAlbum({ appBarActions, context, galleryActions, managedAppLifecycle }, async () => {
    await openCueAlbum({ galleryActions, navigationPanelActions, page, trackModalActions });
    let lastPlayed = null;
    try {
      for (const [index, title] of TRACKS.entries()) {
        await stepLogger.step(`Press ${title}: it is heard and its time moves`, async () => {
          const mark = await playbackEvidence.playbackMark();
          let pressedAtMs = 0;
          const track = await trackModalActions.playTrackAt(index, {
            async recordClickBoundary() {
              // parity-check: allow-read-only-measurement-evaluate -- the press's page clock
              pressedAtMs = await page.evaluate(() => performance.now());
            },
          });
          const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: track.path });
          expect(evidence.nonZeroSamples).toBeGreaterThan(0);
          expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
          await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 1 });
          await expect(globalPlayerActions.globalPlayer.title).toContainText(title);
          await expect(globalPlayerActions.globalPlayer.time).not.toHaveText(/^0:00\s*\//u);
          const elapsedMs = evidence.firstFrameAtMs - pressedAtMs;
          stepLogger.note(`${title}: ${Math.round(elapsedMs)} ms press to sound`, 1);
          expectTimingBudget(expect, elapsedMs, CUE_TRACK_START_BUDGET, `${title} press to sound`);
          lastPlayed = { path: track.path, trackTitle: title };
        });
      }

      // CUE-RESTORE-01 (owner, review 2026-12-05 and 2026-12-06: "can't play cue"): play a CUE track, reload,
      // press Play: the same track plays. CUE-PLAYBACK-01 ("after reload the played track is on pause, but the
      // waveform is absent"): the paused, restored CUE track shows its waveform.
      const saveSeekbarMode = async (mode) => {
        await trackModalActions.closeIfOpen();
        await settingsModalAppBarActions.openSettings();
        await utilityTabBarActions.openTab('appearance');
        await utilityAppearanceActions.waitForReady();
        await utilityAppearanceActions.saveSeekbarMode(mode);
        await settingsModalAppBarActions.closeSettings();
      };
      await stepLogger.step(`Waveform seekbar; pause ${TRACKS.at(-1)}, reload: it is restored paused with its waveform, and Play plays it`, async () => {
        await saveSeekbarMode('waveform');
        await globalPlayerActions.pauseIfPlaying();
        await globalPlayerActions.reloadAndWaitForRestoredTrack(lastPlayed, { paused: true });
        await expect(globalPlayerActions.globalPlayer.title).toContainText(lastPlayed.trackTitle);
        await globalPlayerActions.waitForRenderedWaveform({ path: lastPlayed.path });
        const mark = await playbackEvidence.playbackMark();
        await globalPlayerActions.resumeIfPaused();
        const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: lastPlayed.path });
        expect(evidence.nonZeroSamples, 'the restored CUE track is heard').toBeGreaterThan(0);
        expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
        await globalPlayerActions.waitForCurrentTrack(lastPlayed);
        await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 1 });
        await expect(globalPlayerActions.globalPlayer.time).not.toHaveText(/^0:00\s*\//u);
        await saveSeekbarMode('default');
      });
    } finally {
      await globalPlayerActions.pauseIfPlaying();
    }
  });
});

// Hosted FTC-PLAYER-031 (2026-12-14 on): after a reload, Play on the restored, paused CUE track claimed
// playback and showed Pause, but nothing was heard and its time stood still. The reloaded page opens the
// song paused only once its segment reference comes back; a Play before then resumed a song with no stream.
// Here that reference takes four seconds, so the Play always lands before the restored song opened.
const RESTORED_REFERENCE_LATENCY_MS = 4000;

test('FTC-PLAYER-038 Play on a restored CUE track before it has opened plays it from its saved place', { tag: '@area:playback' }, async ({
  appBarActions,
  context,
  galleryActions,
  globalPlayerActions,
  managedAppLifecycle,
  navigationPanelActions,
  page,
  playbackEvidence,
  stepLogger,
  trackModalActions,
}) => {
  test.setTimeout(5 * 60 * 1000);
  await withCueAlbum({ appBarActions, context, galleryActions, managedAppLifecycle }, async () => {
    await openCueAlbum({ galleryActions, navigationPanelActions, page, trackModalActions });
    const title = TRACKS[1];
    let played = null;
    let savedSeconds = 0;
    let slowReferences = null;
    try {
      await stepLogger.step(`Play ${title} for a few seconds, then pause it`, async () => {
        const mark = await playbackEvidence.playbackMark();
        const track = await trackModalActions.playTrackAt(1);
        const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: track.path });
        expect(evidence.nonZeroSamples).toBeGreaterThan(0);
        await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 3 });
        await globalPlayerActions.pauseIfPlaying();
        savedSeconds = (await globalPlayerActions.globalPlayer.readPlaybackTiming()).currentTime;
        expect(savedSeconds).toBeGreaterThanOrEqual(3);
        played = { path: track.path, trackTitle: title };
      });

      await stepLogger.step('Reload: the paused song is back, and Play before it opened is heard from its saved place', async () => {
        await trackModalActions.closeIfOpen();
        slowReferences = await slowPlaybackReferences(page, RESTORED_REFERENCE_LATENCY_MS);
        await globalPlayerActions.reloadAndWaitForRestoredTrack(played, { paused: true });
        await expect(globalPlayerActions.globalPlayer.title).toContainText(title);
        await expect(globalPlayerActions.globalPlayer.playButton).toHaveAttribute('aria-label', 'Play');
        // The press lands while the restored song is still waiting for its reference: nothing opened yet.
        expect((await readGaplessPlaybackDiagnostics(page)).currentStreamId, 'the restored song has not opened').toBe(0);
        const mark = await playbackEvidence.playbackMark();
        await globalPlayerActions.resumeIfPaused();
        const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: played.path });
        expect(evidence.nonZeroSamples, 'the restored CUE track is heard').toBeGreaterThan(0);
        expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
        // It goes on from where it was paused, not from the start (paused at 3 s or later)...
        const heardAt = (await globalPlayerActions.globalPlayer.readPlaybackTiming()).currentTime;
        expect(heardAt, 'heard from its saved place').toBeGreaterThanOrEqual(savedSeconds - 0.25);
        await globalPlayerActions.waitForCurrentTrack(played);
        await expect(globalPlayerActions.globalPlayer.title).toContainText(title);
        await expect(globalPlayerActions.globalPlayer.playButton).toHaveAttribute('aria-label', 'Pause');
        // ...and its time moves.
        await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: heardAt + 1 });
        await expect(globalPlayerActions.globalPlayer.time).not.toHaveText(/^0:00\s*\//u);
      });
    } finally {
      if (slowReferences) await slowReferences.dispose();
      await globalPlayerActions.pauseIfPlaying();
    }
  });
});

// Hosted FTC-PLAYER-031: the reload cut off the paused page's request that gives playback back, so the server
// still named that page as playing. The next page came back as another client and showed "Playing in another tab"
// with Play here over its own paused song. Here the relay holds that request on every run until the page has
// read the shared state and Play was pressed; then it arrives, late, and must not end the new playback. The server
// does not learn meanwhile that the old page has gone, so a wrong label stays instead of righting itself in 4 s.
test('FTC-PLAYER-039 a CUE track reloaded while its pause gives playback back shows Play, and plays on from its place', { tag: '@area:playback' }, async ({
  appBarActions,
  context,
  galleryActions,
  globalPlayerActions,
  managedAppLifecycle,
  navigationPanelActions,
  page,
  playbackEvidence,
  stepLogger,
  trackModalActions,
}, testInfo) => {
  test.setTimeout(5 * 60 * 1000);
  await withCueAlbum({ appBarActions, context, galleryActions, managedAppLifecycle }, async () => {
    const relay = await startNetworkRelay(Number(new URL(testInfo.project.use.baseURL).port), { holdsRequests: true });
    const player = globalPlayerActions.globalPlayer;
    const isClaimCall = (response, method) => (
      response.request().method() === method && new URL(response.url()).pathname === '/playback/state');
    let played = null;
    let savedSeconds = 0;
    try {
      await openCueAlbum({ galleryActions, navigationPanelActions, page, trackModalActions }, relay.origin);
      await stepLogger.step('Play a CUE track, and pause it while the request giving playback back is held', async () => {
        const mark = await playbackEvidence.playbackMark();
        const track = await trackModalActions.playTrackAt(1);
        await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: track.path });
        await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 3 });
        relay.holdRequests('DELETE /playback/state');
        const givingBack = page.waitForRequest((request) => (
          request.method() === 'DELETE' && new URL(request.url()).pathname === '/playback/state'));
        await globalPlayerActions.pauseIfPlaying();
        await givingBack;
        savedSeconds = (await player.readPlaybackTiming()).currentTime;
        played = { path: track.path, trackTitle: TRACKS[1] };
        await trackModalActions.closeIfOpen();
      });

      await stepLogger.step('Reload: the song is back with Play, and nothing says it plays in another tab', async () => {
        const firstRead = page.waitForEvent('framenavigated', (frame) => frame === page.mainFrame())
          .then(() => page.waitForResponse((response) => isClaimCall(response, 'GET')));
        await globalPlayerActions.reloadAndWaitForRestoredTrack(played, { paused: true });
        const shared = await (await firstRead).json();
        expect(shared.is_playing_here || shared.is_playing_elsewhere, 'the server still names the paused page').toBe(true);
        await expect(player.title).toContainText(TRACKS[1]);
        await expect(player.playButton, 'the reloaded page offers Play').toHaveAttribute('aria-label', 'Play');
        await expect(player.elsewhereOverlay).toBeHidden();
      });

      await stepLogger.step('Play is heard from the place it was paused, and the late request does not stop it', async () => {
        const mark = await playbackEvidence.playbackMark();
        await globalPlayerActions.resumeIfPaused();
        const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: played.path });
        expect(evidence.nonZeroSamples).toBeGreaterThan(0);
        expect((await player.readPlaybackTiming()).currentTime, 'heard from its place').toBeGreaterThanOrEqual(savedSeconds - 0.25);
        relay.releaseRequests();
        // The next two renewals ask the server for the claim the late request could have ended.
        for (let renewal = 0; renewal < 2; renewal += 1) {
          expect((await page.waitForResponse((response) => isClaimCall(response, 'PUT'))).status()).toBe(200);
        }
        await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
        await expect(player.elsewhereOverlay).toBeHidden();
      });
    } finally {
      relay.releaseRequests();
      await globalPlayerActions.pauseIfPlaying();
      relay.close();
    }
  });
});

test('FTC-PLAYER-032 a CUE album in one WAV image plays across every track boundary without stalling', { tag: ['@area:playback', '@runner-exclusive'] }, async ({
  appBarActions,
  context,
  galleryActions,
  globalPlayerActions,
  managedAppLifecycle,
  navigationPanelActions,
  page,
  playbackEvidence,
  stepLogger,
  trackModalActions,
}) => {
  test.setTimeout(8 * 60 * 1000);
  await withCueAlbum({ appBarActions, context, galleryActions, managedAppLifecycle }, async () => {
    await openCueAlbum({ galleryActions, navigationPanelActions, page, trackModalActions });
    const tracks = [];
    for (const index of TRACKS.keys()) tracks.push(await trackModalActions.readTrackAt(index));
    const load = await startCpuLoad([page], { slowdown: CPU_SLOWDOWN });
    let recorder = null;
    try {
      await stepLogger.step('Play the first track, then let the album play on by itself to its last track', async () => {
        const mark = await playbackEvidence.playbackMark();
        await trackModalActions.playTrackAt(0);
        const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: tracks[0].path });
        expect(evidence.nonZeroSamples).toBeGreaterThan(0);
        recorder = await startPositionRecorder(page);
        await globalPlayerActions.waitForCurrentTrack({ path: tracks.at(-1).path, trackTitle: TRACKS.at(-1) });
        await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 1 });
      });

      await stepLogger.step('Every boundary was crossed with the time moving on and no wait for audio', async () => {
        const samples = await recorder.stop();
        recorder = null;
        const diagnostics = await readGaplessPlaybackDiagnostics(page);
        const order = tracks.map(track => track.path);
        const position = sample => order.indexOf(sample.path) * SECONDS_PER_TRACK + sample.currentTime;
        const played = samples.filter(sample => order.includes(sample.path) && !sample.paused);
        expect(new Set(played.map(sample => sample.path))).toEqual(new Set(order));
        // The album's position never goes back and never stops for more than half a second of wall time.
        let longestStillMs = 0;
        let stillSince = played[0].atMs;
        for (let index = 1; index < played.length; index += 1) {
          expect(position(played[index]), `position at sample ${index}`).toBeGreaterThanOrEqual(position(played[index - 1]) - 0.05);
          if (position(played[index]) > position(played[index - 1])) stillSince = played[index].atMs;
          longestStillMs = Math.max(longestStillMs, played[index].atMs - stillSince);
        }
        stepLogger.note(`longest still: ${Math.round(longestStillMs)} ms, longest buffering: ${Math.round(longestBufferingMs(samples))} ms`, 1);
        expectTimingBudget(expect, longestStillMs, STILL_POSITION_LIMIT, 'The position kept moving across every boundary; longest still');
        expectTimingBudget(expect, longestBufferingMs(samples), BUFFERING_LIMIT, 'No boundary waited for audio; longest buffering');
        expect(played.at(-1).underruns - played[0].underruns, 'no underrun at any boundary').toBe(0);
        expect(diagnostics.lastError).toBeNull();
      });
    } finally {
      if (recorder) await recorder.stop();
      await load.stop();
      await globalPlayerActions.pauseIfPlaying();
    }
  });
});

test('FTC-PLAYER-033 another computer shows the song playing elsewhere while it plays through a slow, loaded stream', { tag: ['@area:playback', '@runner-exclusive'] }, async ({
  playbackOwnershipSessions,
  stepLogger,
}, testInfo) => {
  // Owner, Sandbox1 2026-12-09: "playback stuttered so much, that opening the tab from another computer did
  // not even show Playing in another tab - which worked flawlessly before."
  test.setTimeout(4 * 60 * 1000);
  const [playing, other] = playbackOwnershipSessions;
  const appPort = Number(new URL(testInfo.project.use.baseURL).port);
  const relay = await startNetworkRelay(appPort, { playbackBytesPerSecond: PLAYBACK_BYTES_PER_SECOND });
  const artist = 'Playback Start Signals';
  const album = 'Length And Repetition';
  const load = await startCpuLoad([playing.page], { slowdown: CPU_SLOWDOWN });
  let track;
  try {
    await stepLogger.step('One computer plays a song through a slow stream with its CPU loaded', async () => {
      await playing.page.goto(`${relay.origin}/?surface=albums`);
      await playing.galleryActions.waitForGalleryReady();
      await playing.navigationPanelActions.selectSidebarArtistByName(artist);
      await playing.navigationPanelActions.waitForSidebarSelection(artist);
      await playing.galleryActions.clickAlbumDetailsByArtistAndAlbum(artist, album);
      await playing.trackModalActions.waitForInteractiveSummary();
      const mark = await playing.playbackEvidence.playbackMark();
      track = await playing.trackModalActions.playTrackAt(0);
      await playing.trackModalActions.close();
      const evidence = await playing.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: track.path });
      expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    });

    await stepLogger.step('The other computer opens the app and shows it playing elsewhere, and keeps showing it', async () => {
      const openedAt = Date.now();
      await other.galleryActions.goto();
      await other.galleryActions.waitForGalleryReady();
      await expect(other.globalPlayerActions.globalPlayer.elsewhereOverlay)
        .toBeVisible({ timeout: PLAYING_ELSEWHERE_BUDGET.hardCeiling });
      const shownMs = Date.now() - openedAt;
      stepLogger.note(`shown after ${shownMs} ms`, 1);
      expectTimingBudget(expect, shownMs, PLAYING_ELSEWHERE_BUDGET, 'Playing elsewhere shown');
      await other.globalPlayerActions.expectPlayingElsewhereOverlay({ artist, album, title: track.title });
      // Through two more heartbeats of both computers, while the slow stream still plays.
      const before = await playing.playbackEvidence.playbackMark();
      for (let check = 0; check < 5; check += 1) {
        await other.page.waitForTimeout(5000);
        await expect(other.globalPlayerActions.globalPlayer.elsewhereOverlay).toBeVisible();
        await expect(other.globalPlayerActions.globalPlayer.elsewhereOverlay).toHaveText('Playing in another tab');
      }
      const after = await playing.playbackEvidence.playbackMark();
      expect(after.renderedFrame, 'the playing computer kept playing').toBeGreaterThan(before.renderedFrame);
    });
  } finally {
    await load.stop();
    await playing.globalPlayerActions.pauseIfPlaying();
    relay.close();
  }
});
