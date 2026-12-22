import { expect, test } from '../support/baseFixtures.js';
import { createWatchedCueAlbumFixture } from '../helpers/libraryFilesystemWatcherFixture.js';
import { startCpuLoad } from '../helpers/cpuLoad.js';
import { startNetworkRelay } from '../helpers/networkRelay.js';
import {
  defineStrictContinuityBudget,
  expectTimingBudget,
  forgetKeptStreamingTracks,
  readGaplessPlaybackDiagnostics,
} from '../helpers/index.js';

// Owner decision (2026-12-09): the playing song changes step mid-song as the connection weakens and
// recovers, without a pause. The owner suspected switching of causing stalls, so this proves through the
// real player, on a 4x slower processor, that a switch never pauses or stalls the song, and that another
// computer keeps showing it playing elsewhere throughout.
const ARTIST = 'Quality Switch Fixture Artist';
const ALBUM = 'Noise Quality Switch Fixture';
const YEAR = 2013;
const TITLE = 'Noise For Every Step';
const SECONDS = 180;
const CPU_SLOWDOWN = 4;
// FLAC of CD noise needs about 1.4 Mbit/s: a good connection carries it, a weak one (about 200 kbit/s)
// carries only the 128k step with headroom.
const GOOD_BYTES_PER_SECOND = 4 * 1024 * 1024;
const WEAK_BYTES_PER_SECOND = 25 * 1024;
const SWITCH_TIMEOUT_MS = 120_000;
// One rendered frame at 60 Hz, doubled for a page slowed by CPU throttling (FTC-PLAYER-032's limit):
// the player waits for audio no longer than that (strict: no grace).
const BUFFERING_LIMIT = defineStrictContinuityBudget({
  metricId: 'playback-quality-switch.continuity.longestBufferingMs',
  targetMaximum: 2 * (1000 / 60),
});
// The song's time never stops for more than half a second of wall time (strict: no grace).
const STILL_LIMIT = defineStrictContinuityBudget({
  metricId: 'playback-quality-switch.continuity.longestStillMs',
  targetMaximum: 500,
});

// Every animation frame from now on: the song's time, whether the player is paused or waits for audio,
// and the switches of its step.
async function startPlayingRecorder(page) {
  // parity-check: allow-read-only-measurement-evaluate -- per-frame production playback snapshot
  const recording = await page.evaluateHandle(() => {
    const samples = [];
    let stopped = false;
    const record = () => {
      if (stopped) return;
      const snapshot = getStreamingPlaybackSnapshot();
      const switches = snapshot.diagnostics?.qualitySwitches || {};
      samples.push({
        atMs: performance.now(),
        path: String(state.player?.current?.path || ''),
        currentTime: Number(snapshot.currentTime || 0),
        paused: Boolean(snapshot.paused),
        buffering: Boolean(snapshot.diagnostics?.buffering),
        underruns: Number(snapshot.diagnostics?.underruns || 0),
        begun: Number(switches.begun || 0),
        joined: Number(switches.joined || 0),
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

// Every animation frame on the other computer: whether it shows the song playing elsewhere.
async function startElsewhereRecorder(page, selector) {
  // parity-check: allow-read-only-measurement-evaluate -- per-frame reading of the rendered overlay
  const recording = await page.evaluateHandle((overlaySelector) => {
    const samples = [];
    let stopped = false;
    const record = () => {
      if (stopped) return;
      const overlay = document.querySelector(overlaySelector);
      const shown = Boolean(overlay) && overlay.getClientRects().length > 0
        && getComputedStyle(overlay).visibility !== 'hidden';
      samples.push({ atMs: performance.now(), shown, text: shown ? overlay.textContent.trim() : '' });
      requestAnimationFrame(record);
    };
    requestAnimationFrame(record);
    return { finish: () => { stopped = true; return samples; } };
  }, selector);
  return {
    async stop() {
      // parity-check: allow-read-only-measurement-evaluate -- stop the read-only recorder and return its samples
      const samples = await recording.evaluate((handle) => handle.finish());
      await recording.dispose();
      return samples;
    },
  };
}

function longestRunMs(samples, predicate) {
  let longest = 0;
  let since = null;
  for (const sample of samples) {
    if (predicate(sample) && since === null) since = sample.atMs;
    if (!predicate(sample) && since !== null) {
      longest = Math.max(longest, sample.atMs - since);
      since = null;
    }
  }
  if (since !== null) longest = Math.max(longest, samples.at(-1).atMs - since);
  return longest;
}

async function readQualitySwitches(page) {
  // parity-check: allow-read-only-measurement-evaluate -- production streaming diagnostics
  return page.evaluate(() => ({ ...(getStreamingPlaybackSnapshot().diagnostics?.qualitySwitches || {}) }));
}

// What the engine weighs before a switch, reported when one does not come.
async function readSwitchInputs(page) {
  // parity-check: allow-read-only-measurement-evaluate -- production streaming engine state for a failure report
  return page.evaluate(() => {
    const engine = streamingEngineState();
    const current = engine.roles.current;
    const wire = current?.encoded?.wire;
    const sampleRate = engine.sampleRate;
    const received = wire ? streamingReceivedThroughFrame(current.encoded) : null;
    return {
      quality: current?.quality,
      codecs: engine.encodedCodecs,
      preference: engine.qualityPreference,
      mode: engine.mode,
      sampleRate,
      allowed: current ? streamingQualitySwitchAllowed(engine, current, performance.now()) : false,
      steps: current ? streamingQualitySteps(current.track) : [],
      ownStep: engine.qualitySwitchOwnStep || null,
      stepRates: current ? streamingQualitySteps(current.track).map(([step]) => [step, streamingStepSampleRate(engine, current, step)]) : [],
      currentTime: engine.snapshot.currentTime,
      receivedAheadSeconds: received === null ? null : received / sampleRate - engine.snapshot.currentTime,
      deliveredAheadSeconds: current?.encoded ? streamingDeliveredThroughFrame(current.encoded) / sampleRate - engine.snapshot.currentTime : null,
      eos: Boolean(wire?.eos),
      table: Boolean(wire?.table),
      recentKbps: streamingRecentBitsPerSecond(engine) / 1000,
      lastKbps: streamingRecentBitsPerSecond(engine, 'last') / 1000,
      receivedBytes: wire?.receivedBytes,
      switches: engine.diagnostics.qualitySwitches || null,
      continuity: engine.roles.continuity?.continuityOptions?.kind || null,
    };
  });
}

// Main-thread CPU time of the page so far, in milliseconds (Chromium's own TaskDuration).
async function readTaskMs(session) {
  const { metrics } = await session.send('Performance.getMetrics');
  return 1000 * metrics.find(({ name }) => name === 'TaskDuration').value;
}

test('FTC-PLAYER-034 a weakening and recovering connection changes the playing song\'s step without a pause or stall, on a 4x slower processor, while another computer shows it playing elsewhere', { tag: ['@area:playback', '@runner-exclusive'] }, async ({
  appBarActions,
  context,
  galleryActions,
  managedAppLifecycle,
  playbackOwnershipSessions,
  stepLogger,
}, testInfo) => {
  test.setTimeout(10 * 60 * 1000);
  const [playing, other] = playbackOwnershipSessions;
  let fixture;
  let originalFailure;
  try {
    await managedAppLifecycle.stop();
    fixture = await createWatchedCueAlbumFixture({
      artist: ARTIST, album: ALBUM, year: YEAR, trackTitles: [TITLE], secondsPerTrack: SECONDS, signal: 'noise',
      context, managedAppLifecycle,
    });
    await managedAppLifecycle.restart();
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await appBarActions.triggerFullRescanAndWait();
    await appBarActions.waitForScanAndCoverRefreshIdle();

    const appPort = Number(new URL(testInfo.project.use.baseURL).port);
    const relay = await startNetworkRelay(appPort, { playbackBytesPerSecond: GOOD_BYTES_PER_SECOND });
    // Every control the playing computer sends on its playback socket.
    const controls = [];
    playing.page.on('websocket', (socket) => {
      if (!socket.url().includes('/playback/pcm')) return;
      socket.on('framesent', ({ payload }) => {
        if (typeof payload !== 'string') return;
        // A frame that is not a JSON control is kept under its own text, so the allowed-controls check fails on it.
        const message = payload.startsWith('{') ? JSON.parse(payload) : { type: `text:${payload.slice(0, 40)}` };
        if (message.type !== 'credit') controls.push({ type: message.type, quality: message.quality || 'original' });
      });
    });
    const load = await startCpuLoad([playing.page], { slowdown: CPU_SLOWDOWN });
    const cdp = await playing.page.context().newCDPSession(playing.page);
    await cdp.send('Performance.enable');
    let recorder = null;
    let elsewhere = null;
    try {
      let track;
      await stepLogger.step('One computer plays the song through a good connection with its CPU loaded', async () => {
        await playing.page.goto(`${relay.origin}/?surface=albums`);
        await forgetKeptStreamingTracks(playing.page);
        await playing.galleryActions.waitForGalleryReady();
        await playing.navigationPanelActions.selectSidebarArtistByName(ARTIST);
        await playing.navigationPanelActions.waitForSidebarSelection(ARTIST);
        await playing.galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
        await playing.trackModalActions.waitForInteractiveSummary();
        const mark = await playing.playbackEvidence.playbackMark();
        track = await playing.trackModalActions.playTrackAt(0);
        await playing.trackModalActions.close();
        const evidence = await playing.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: track.path });
        expect(evidence.nonZeroSamples).toBeGreaterThan(0);
        expect(evidence.renderedFrameDelta, 'the song really renders').toBeGreaterThan(0);
        await playing.globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 1 });
      });

      await stepLogger.step('The other computer shows the song playing elsewhere', async () => {
        await other.galleryActions.goto();
        await other.galleryActions.waitForGalleryReady();
        await other.globalPlayerActions.expectPlayingElsewhereOverlay({ artist: ARTIST, album: ALBUM, title: TITLE });
        recorder = await startPlayingRecorder(playing.page);
        elsewhere = await startElsewhereRecorder(other.page, other.globalPlayerActions.globalPlayer.elsewhereOverlaySelector);
        await playing.page.waitForTimeout(6_000);
        expect((await readQualitySwitches(playing.page)).begun || 0, 'a good connection keeps the top step').toBe(0);
      });

      const cpu = [];
      const awaitStep = async (step) => {
        const before = await readQualitySwitches(playing.page);
        const taskMsBefore = await readTaskMs(cdp);
        const startedAt = Date.now();
        try {
          await expect.poll(async () => {
            const switches = await readQualitySwitches(playing.page);
            return switches.to === step && switches.joined === switches.begun;
          }, { timeout: SWITCH_TIMEOUT_MS, intervals: [500] }).toBe(true);
        } catch (error) {
          stepLogger.note(`no switch to ${step}: ${JSON.stringify(await readSwitchInputs(playing.page))}`, 1);
          throw error;
        }
        const after = await readQualitySwitches(playing.page);
        const seconds = (Date.now() - startedAt) / 1000;
        cpu.push({ step, switches: after.joined - (before.joined || 0), taskMsPerSecond: (await readTaskMs(cdp) - taskMsBefore) / seconds });
      };

      await stepLogger.step('The connection weakens: the song steps down to 128k and plays on', async () => {
        relay.setPlaybackBytesPerSecond(WEAK_BYTES_PER_SECOND);
        await awaitStep('128');
        await expect(playing.globalPlayerActions.globalPlayer.title).toContainText(TITLE);
      });

      await stepLogger.step('The connection recovers: the song steps back up to its own audio and plays on', async () => {
        const taskMsBefore = await readTaskMs(cdp);
        await playing.page.waitForTimeout(3_000);
        cpu.push({ step: 'steady', switches: 0, taskMsPerSecond: (await readTaskMs(cdp) - taskMsBefore) / 3 });
        relay.setPlaybackBytesPerSecond(GOOD_BYTES_PER_SECOND);
        await awaitStep('original');
        await playing.page.waitForTimeout(3_000);
      });

      await stepLogger.step('No switch paused, stalled or rewound the song, and the other computer showed it throughout', async () => {
        const samples = await recorder.stop();
        recorder = null;
        const shown = await elsewhere.stop();
        elsewhere = null;
        const switches = await readQualitySwitches(playing.page);
        const diagnostics = await readGaplessPlaybackDiagnostics(playing.page);
        expect(new Set(samples.map(({ path }) => path))).toEqual(new Set([track.path]));
        expect(samples.filter(({ paused }) => paused), 'the song never paused').toEqual([]);
        let stillSince = samples[0].atMs;
        let longestStillMs = 0;
        for (let index = 1; index < samples.length; index += 1) {
          expect(samples[index].currentTime, `time at frame ${index}`).toBeGreaterThanOrEqual(samples[index - 1].currentTime - 0.05);
          if (samples[index].currentTime > samples[index - 1].currentTime) stillSince = samples[index].atMs;
          longestStillMs = Math.max(longestStillMs, samples[index].atMs - stillSince);
        }
        const bufferingMs = longestRunMs(samples, ({ buffering }) => buffering);
        stepLogger.note(`switches: ${JSON.stringify(switches)}; longest still ${Math.round(longestStillMs)} ms, longest buffering ${Math.round(bufferingMs)} ms`, 1);
        stepLogger.note(`main-thread CPU (ms per second): ${cpu.map(({ step, switches: count, taskMsPerSecond }) => `${step} (${count} switches) ${Math.round(taskMsPerSecond)}`).join(', ')}`, 1);
        expect(samples.at(-1).joined - samples[0].joined, 'the song stepped down and back up').toBeGreaterThanOrEqual(2);
        expectTimingBudget(expect, longestStillMs, STILL_LIMIT, 'The time kept moving through every switch; longest still');
        expectTimingBudget(expect, bufferingMs, BUFFERING_LIMIT, 'No switch waited for audio; longest buffering');
        expect(samples.at(-1).underruns - samples[0].underruns, 'no underrun at any switch').toBe(0);
        expect(diagnostics.lastError).toBeNull();
        // One stream opened and one cut-over per switch: nothing else crossed the socket for them.
        const afterStart = controls.slice(controls.findIndex(({ type }) => type === 'open') + 1);
        stepLogger.note(`controls after the start: ${afterStart.map(({ type, quality }) => `${type}:${quality}`).join(', ')}`, 1);
        expect(afterStart.filter(({ type }) => type === 'open')).toHaveLength(switches.begun);
        expect(afterStart.filter(({ type }) => type === 'promote')).toHaveLength(switches.joined);
        // Besides them only the socket's periodic output reports and keepalives.
        expect(afterStart.filter(({ type }) => !['open', 'promote', 'close', 'output-report', 'keepalive'].includes(type))).toEqual([]);
        expect(shown.length, 'the other computer rendered frames').toBeGreaterThan(0);
        expect(shown.filter(({ shown: visible, text }) => !visible || text !== 'Playing in another tab'), 'Playing in another tab throughout').toEqual([]);
      });
    } finally {
      if (recorder) await recorder.stop();
      if (elsewhere) await elsewhere.stop();
      await cdp.detach();
      await load.stop();
      await playing.globalPlayerActions.pauseIfPlaying();
      relay.close();
    }
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});
