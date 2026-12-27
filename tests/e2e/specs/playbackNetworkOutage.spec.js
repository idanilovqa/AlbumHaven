import { expect, test } from '../support/baseFixtures.js';
import { observeLastfmJourneyRequests } from '../actions/trackModalActions.js';
import { startCpuLoad } from '../helpers/cpuLoad.js';
import { startNetworkRelay } from '../helpers/networkRelay.js';
import { assertTitleFollowsSound, observeInteractionBreakdown, observeSwitchPresentation } from '../helpers/index.js';
import { defineTimingBudget, expectTimingBudget } from '../helpers/timingBudget.js';
import { TIMED_FUNCTIONAL_FAILURE_TRACE } from '../../../scripts/playwright-trace-options.cjs';

test.use({ trace: TIMED_FUNCTIONAL_FAILURE_TRACE });

// A seek's place is painted within a few frames even at full load; a regression held the page for seconds.
// The limit is the one this check always had, below 500 ms: 500 itself fails, as the helper passes its ceiling.
// The target only sets where the report says the grace began; it is no new approved budget.
const SEEK_PAINT_BUDGET = defineTimingBudget({ targetMaximum: 299.999, graceMs: 200 });

const ARTIST = 'Playback Start Signals';
const ALBUM = 'Length And Repetition';
const TITLE = 'Long Cold Signal';
const OTHER_TITLE = 'Medium Cold Signal 07';
// Just above the fixture song's own rate (1.2 MB over about five minutes, 4 KB/s): it plays without
// stalling, but only its first part has arrived when the network goes, as on a weak mobile network.
const PLAYBACK_BYTES_PER_SECOND = 6 * 1024;

const displayedSeconds = (text) => {
  const match = String(text || '').match(/^(\d+):(\d{2})/u);
  return match ? Number(match[1]) * 60 + Number(match[2]) : Number.NaN;
};

// Every painted frame for [ms] from now: [locator]'s text and its painted seek progress (%), with the
// browser's own timing of a press in that time (Event Timing: when the pointer went down, when the
// click's handlers ended). Start it, press, then await it. Its start is marked, so a breakdown observed over the
// same press (observeInteractionBreakdown lists album-haven: marks) can place the press on its own clock.
const PRESS_SAMPLER_MARK = 'album-haven:press-sampler-start';

function samplePressPaint(locator, ms = 1500) {
  // parity-check: allow-read-only-measurement-evaluate -- frame-by-frame reading of the player after a press
  return locator.evaluate((element, { duration, mark }) => new Promise((resolve) => {
    const frames = [];
    const events = [];
    const started = performance.mark(mark).startTime;
    const observer = new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        if (['pointerdown', 'mousedown', 'click'].includes(entry.name)) {
          events.push({ name: entry.name, startTime: entry.startTime, processingEnd: entry.processingEnd });
        }
      }
    });
    observer.observe({ type: 'event', durationThreshold: 16 });
    const sample = () => {
      frames.push({ at: performance.now(), text: String(element.textContent || ''),
        progress: parseFloat(element.style.getPropertyValue('--player-seek-progress')) || 0,
        current: element.classList.contains('is-current') });
      if (performance.now() - started < duration) {
        requestAnimationFrame(sample);
        return;
      }
      observer.disconnect();
      resolve({ started, frames, events });
    };
    requestAnimationFrame(sample);
  }), { duration: ms, mark: PRESS_SAMPLER_MARK });
}

// When the pointer went down, on the page's clock; the sampler's start when the browser timed no press.
const pressedAtOf = ({ started, events }) => events.find(({ name }) => name !== 'click')?.startTime ?? started;

// The frames painted after the press, timed from it.
function framesAfterPress({ started, frames, events }) {
  const pressedAt = pressedAtOf({ started, events });
  const clickEnded = events.find(({ name }) => name === 'click')?.processingEnd ?? pressedAt;
  return frames.filter(({ at }) => at > pressedAt).map((frame) => ({ ...frame, afterMs: frame.at - pressedAt,
    afterClick: frame.at > clickEnded }));
}

// One line for every seek: which one, where to, and the frame that showed it. A seek over its target (or not shown
// in the sampled frames) adds where the time went: the press and the first three frames, then the browser's long
// tasks, long animation frames with the scripts that ran in them, and requests, in ms on the breakdown's clock.
function printSeekPaint({ index, count, target, frames, painted, sample, timeline }) {
  const shown = painted >= 0 ? `frame ${painted + 1} at ${Math.round(frames[painted].afterMs)} ms` : 'not in the sampled frames';
  console.log(`[seek-paint] ${index + 1}/${count} to ${target}s: ${shown}`);
  if (painted >= 0 && frames[painted].afterMs <= SEEK_PAINT_BUDGET.targetMaximum) return;
  const samplerStartMs = timeline.marks.find(({ name }) => name === PRESS_SAMPLER_MARK)?.atMs ?? null;
  console.log(`[seek-paint-breakdown] ${index + 1}/${count} to ${target}s ${JSON.stringify({
    pressAtMs: samplerStartMs === null ? null : Math.round(samplerStartMs + pressedAtOf(sample) - sample.started),
    pressTimedByBrowser: sample.events.some(({ name }) => name !== 'click'),
    firstFrames: frames.slice(0, 3).map(({ afterMs, seconds, afterClick }) => ({
      afterPressMs: Math.round(afterMs), seconds: Math.round(seconds), afterClick,
    })),
    ...timeline,
  })}`);
}

// Opens the long song's album through [origin] and leaves its details open: the paths of TITLE and OTHER_TITLE.
async function openPlaybackAlbum({ page, galleryActions, navigationPanelActions, trackModalActions }, origin) {
  await page.goto(`${origin}/?surface=albums`);
  await galleryActions.waitForGalleryReady();
  await navigationPanelActions.selectSidebarArtistByName(ARTIST);
  await navigationPanelActions.waitForSidebarSelection(ARTIST);
  await galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
  await trackModalActions.waitForInteractiveSummary();
  const paths = {};
  for (const title of [TITLE, OTHER_TITLE]) {
    paths[title] = String(await trackModalActions.trackModal.trackRowByTitle(title).getAttribute('data-track-row-path') || '');
    expect(paths[title]).not.toBe('');
  }
  return paths;
}

async function expectAudibleWithin(playbackEvidence, mark, path, timeout) {
  const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path }, { timeout });
  expect(evidence.nonZeroSamples).toBeGreaterThan(0);
  expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
}

// Reads the player every 250 ms until the returned stop is awaited: every label the play button had,
// every place the head went back to (more than a second before the furthest it had shown), and any
// moment the player said playback was unavailable or elsewhere.
function watchPlayer(page, player) {
  let stopped = false;
  const seen = { labels: new Set(), wentBack: [], blocked: [] };
  // A failed read ends the watch and fails the test when it is stopped.
  let failure = null;
  const loop = (async () => {
    let furthest = Number.NEGATIVE_INFINITY;
    while (!stopped && !failure) {
      let label;
      let time;
      try {
        label = await player.playButton.getAttribute('aria-label');
        time = await player.time.textContent();
      } catch (error) {
        failure = error;
        break;
      }
      if (label) seen.labels.add(label);
      for (const text of [label, time]) if (/unavailable|another tab/iu.test(String(text))) seen.blocked.push(text);
      const shown = displayedSeconds(time);
      if (shown < furthest - 1) seen.wentBack.push({ from: furthest, to: shown });
      if (Number.isFinite(shown)) furthest = Math.max(furthest, shown);
      await page.waitForTimeout(250);
    }
  })();
  return async () => {
    stopped = true;
    await loop;
    if (failure) throw failure;
    return { ...seen, labels: [...seen.labels] };
  };
}

// How far the playing song had arrived when its socket went (all of it: Infinity), or null while
// the socket is still open.
function receivedThroughSeconds(page) {
  // parity-check: allow-read-only-measurement-evaluate -- read how much of the song the player received before the outage
  return page.evaluate(() => {
    const engine = state.player?.streaming;
    const detached = engine?.detached;
    if (!detached) return null;
    if (detached.kind === 'offline') return Number.POSITIVE_INFINITY;
    return Number.isFinite(detached.spliceFrame) ? detached.spliceFrame / engine.sampleRate : 0;
  });
}

async function seekTo(player, target, durationSeconds) {
  const bounds = await player.timeline.boundingBox();
  await player.timeline.click({ position: { x: bounds.width * (target / durationSeconds), y: bounds.height / 2 } });
  await expect.poll(async () => displayedSeconds(await player.time.textContent()), { timeout: 2000 })
    .toBeGreaterThanOrEqual(target - 1);
}

// A seek past the received audio keeps the player on play, as on mobile, silent until the network is
// back; then it plays on by itself, and Play works with one press.
test('FTC-PLAYBACK-OFFLINE-001 a seek past the received audio offline stays playing silently, resumes by itself when the network returns, and one Play press continues a paused one', {
  tag: '@area:playback',
}, async ({ page, galleryActions, globalPlayerActions, navigationPanelActions, playbackEvidence, stepLogger, trackModalActions }, testInfo) => {
  // Two plays of a song with two outages, each watched for several seconds.
  test.setTimeout(8 * 60 * 1000);
  const appPort = Number(new URL(testInfo.project.use.baseURL).port);
  const relay = await startNetworkRelay(appPort, { playbackBytesPerSecond: PLAYBACK_BYTES_PER_SECOND });
  const player = globalPlayerActions.globalPlayer;
  let track;
  let durationSeconds = 0;

  // Wi-Fi off: the browser reports itself offline (no requests leave it, the
  // `offline` event fires), and the open sockets go silent without closing. Wi-Fi on reverses both.
  const wifiOff = async () => {
    await page.context().setOffline(true);
    relay.stall();
  };
  const wifiOn = async () => {
    await relay.restore();
    await page.context().setOffline(false);
  };
  const playFromTheStart = async () => {
    const mark = await playbackEvidence.playbackMark();
    await trackModalActions.playTrackByTitle(TITLE);
    const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: track.path });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
    await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
  };
  const expectHeldSilentlyAt = async (expectedLabel, targetSeconds) => {
    // The control keeps the state the listener chose, and the place stays where it was put.
    await expect(player.playButton).toHaveAttribute('aria-label', expectedLabel);
    await expect.poll(async () => displayedSeconds(await player.time.textContent()), { timeout: 10000 })
      .toBeGreaterThanOrEqual(targetSeconds - 1);
    const heldAt = displayedSeconds(await player.time.textContent());
    const mark = await playbackEvidence.playbackMark();
    await page.waitForTimeout(4000);
    expect(displayedSeconds(await player.time.textContent())).toBe(heldAt);
    await expect(player.playButton).toHaveAttribute('aria-label', expectedLabel);
    await expect(player.playButton).toBeEnabled();
    expect((await playbackEvidence.playbackMark()).renderedFrame).toBe(mark.renderedFrame);
    return heldAt;
  };
  const expectPlayingOnFrom = async (heldAt) => {
    const mark = await playbackEvidence.playbackMark();
    await expect.poll(async () => displayedSeconds(await player.time.textContent()), { timeout: 30000 })
      .toBeGreaterThan(heldAt);
    expect(displayedSeconds(await player.time.textContent())).toBeLessThan(heldAt + 20);
    const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: track.path });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
    await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
  };

  try {
    await stepLogger.step('Open the long song through a network that delivers it slowly', async () => {
      await page.goto(`${relay.origin}/?surface=albums`);
      await galleryActions.waitForGalleryReady();
      await navigationPanelActions.selectSidebarArtistByName(ARTIST);
      await navigationPanelActions.waitForSidebarSelection(ARTIST);
      await galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
      await trackModalActions.waitForInteractiveSummary();
      const row = trackModalActions.trackModal.trackRowByTitle(TITLE);
      track = { path: String(await row.getAttribute('data-track-row-path') || '') };
      expect(track.path).not.toBe('');
    });

    await stepLogger.step('Playing: the network goes, and a seek past the received audio stays playing in silence', async () => {
      await playFromTheStart();
      await trackModalActions.close();
      await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 3 });
      durationSeconds = (await player.readPlaybackTiming()).duration;
      expect(durationSeconds).toBeGreaterThan(40);
      await wifiOff();
      // The seek comes at once, before the page has noticed its socket is gone, as a listener does.
      await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
      const target = Math.floor(durationSeconds * 0.85);
      const bounds = await player.timeline.boundingBox();
      await player.timeline.click({ position: { x: bounds.width * (target / durationSeconds), y: bounds.height / 2 } });
      const heldAt = await expectHeldSilentlyAt('Pause', target);

      await wifiOn();
      // Nobody presses anything: the song goes on from where the head was put.
      await expectPlayingOnFrom(heldAt);
    });

    await stepLogger.step('Paused: the network goes, a seek past the received audio waits, and one Play continues it', async () => {
      // The song still plays on from step 1: back near its start online, so only that part has arrived.
      const startBounds = await player.timeline.boundingBox();
      await player.timeline.click({ position: { x: startBounds.width * 0.02, y: startBounds.height / 2 } });
      await expectPlayingOnFrom(0);
      expect(displayedSeconds(await player.time.textContent())).toBeLessThan(durationSeconds * 0.5);
      await wifiOff();
      await page.waitForTimeout(1500);
      await player.playButton.click();
      await expect(player.playButton).toHaveAttribute('aria-label', 'Play');
      const target = Math.floor(durationSeconds * 0.85);
      const bounds = await player.timeline.boundingBox();
      await player.timeline.click({ position: { x: bounds.width * (target / durationSeconds), y: bounds.height / 2 } });
      const heldAt = await expectHeldSilentlyAt('Play', target);

      await wifiOn();
      await page.waitForTimeout(3000);
      expect(displayedSeconds(await player.time.textContent())).toBe(heldAt);
      await expect(player.playButton).toHaveAttribute('aria-label', 'Play');
      // One press, once: it is never ignored or needs repeating.
      await player.playButton.click();
      await expectPlayingOnFrom(heldAt);
    });
  } finally {
    // The page reaches the app only through the relay: give the claim back before closing it.
    await wifiOn();
    await globalPlayerActions.pauseToReleasePlaybackClaim();
    relay.close();
  }
});

// On a laptop, a click past the received audio stops the music at once and moves the time there,
// Play never pauses by itself, and after the network is back one press starts another song or Play.
// A laptop that keeps another network interface (a VPN or a virtual
// adapter) never reports `offline`, and connections made before the outage stay dead afterwards.
test('FTC-PLAYBACK-OFFLINE-002 with no offline event, a seek past the received audio falls silent at once and stays playing, and after the network returns one press plays the current or another song', {
  tag: ['@area:playback', '@runner-exclusive'],
}, async ({ page, galleryActions, globalPlayerActions, navigationPanelActions, playbackEvidence, stepLogger, trackModalActions }, testInfo) => {
  test.setTimeout(8 * 60 * 1000);
  const OTHER_TITLE = 'Medium Cold Signal 07';
  // One press must start within this, counted from the press.
  const ONE_PRESS_BUDGET_MS = 8000;
  const appPort = Number(new URL(testInfo.project.use.baseURL).port);
  const relay = await startNetworkRelay(appPort, { playbackBytesPerSecond: PLAYBACK_BYTES_PER_SECOND });
  const player = globalPlayerActions.globalPlayer;
  const paths = {};

  // Wi-Fi off on such a laptop: nothing reaches the server, but the browser never says so.
  const wifiOff = () => relay.stall();
  // Wi-Fi back: new connections work; the ones made before stay dead without closing.
  const wifiOn = () => relay.restore({ revive: false });
  const audibleAfter = async (mark, path) => {
    const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
  };
  const openAlbum = async () => {
    await galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
    await trackModalActions.waitForInteractiveSummary();
  };

  try {
    await stepLogger.step('Open the album through a network that delivers songs slowly', async () => {
      await page.goto(`${relay.origin}/?surface=albums`);
      await galleryActions.waitForGalleryReady();
      await navigationPanelActions.selectSidebarArtistByName(ARTIST);
      await navigationPanelActions.waitForSidebarSelection(ARTIST);
      await openAlbum();
      for (const title of [TITLE, OTHER_TITLE]) {
        paths[title] = String(await trackModalActions.trackModal.trackRowByTitle(title).getAttribute('data-track-row-path') || '');
        expect(paths[title]).not.toBe('');
      }
    });

    await stepLogger.step('Playing: a seek past the received audio falls silent at once and the button stays Pause', async () => {
      const mark = await playbackEvidence.playbackMark();
      await trackModalActions.playTrackByTitle(TITLE);
      await audibleAfter(mark, paths[TITLE]);
      await trackModalActions.close();
      await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 3 });
      const durationSeconds = (await player.readPlaybackTiming()).duration;
      wifiOff();
      const target = Math.floor(durationSeconds * 0.85);
      const bounds = await player.timeline.boundingBox();
      await player.timeline.click({ position: { x: bounds.width * (target / durationSeconds), y: bounds.height / 2 } });

      // The old audio stops within a second of the seek; nothing renders after that.
      await page.waitForTimeout(1200);
      const silentFrom = await playbackEvidence.playbackMark();
      await page.waitForTimeout(3000);
      expect((await playbackEvidence.playbackMark()).renderedFrame, 'no old audio after the seek').toBe(silentFrom.renderedFrame);
      const heldAt = displayedSeconds(await player.time.textContent());
      expect(heldAt).toBeGreaterThanOrEqual(target - 1);
      expect(heldAt).toBeLessThanOrEqual(target + 1);
      // Longer than the socket keepalive: nothing turns the button to Play by itself.
      for (let waited = 0; waited < 35_000; waited += 2500) {
        await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
        expect(displayedSeconds(await player.time.textContent())).toBe(heldAt);
        await page.waitForTimeout(2500);
      }

      const resumed = await playbackEvidence.playbackMark();
      wifiOn();
      // Nobody presses anything: it plays on from the head.
      await expect.poll(async () => displayedSeconds(await player.time.textContent()), { timeout: ONE_PRESS_BUDGET_MS })
        .toBeGreaterThan(heldAt);
      await audibleAfter(resumed, paths[TITLE]);
      await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    });

    await stepLogger.step('Paused through an outage: one Play after the network returns plays on at once', async () => {
      wifiOff();
      await player.playButton.click();
      await expect(player.playButton).toHaveAttribute('aria-label', 'Play');
      await page.waitForTimeout(5000);
      wifiOn();
      await page.waitForTimeout(1000);
      const heldAt = displayedSeconds(await player.time.textContent());
      const mark = await playbackEvidence.playbackMark();
      const pressedAt = Date.now();
      await player.playButton.click();
      await expect.poll(async () => displayedSeconds(await player.time.textContent()), { timeout: ONE_PRESS_BUDGET_MS })
        .toBeGreaterThan(heldAt);
      await audibleAfter(mark, paths[TITLE]);
      expect(Date.now() - pressedAt).toBeLessThan(ONE_PRESS_BUDGET_MS + 2000);
      await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    });

    await stepLogger.step('Paused through an outage: one press on another song after the network returns plays it', async () => {
      wifiOff();
      await player.playButton.click();
      await expect(player.playButton).toHaveAttribute('aria-label', 'Play');
      await page.waitForTimeout(5000);
      wifiOn();
      await page.waitForTimeout(1000);
      await openAlbum();
      const mark = await playbackEvidence.playbackMark();
      const pressedAt = Date.now();
      await trackModalActions.playTrackByTitle(OTHER_TITLE);
      await audibleAfter(mark, paths[OTHER_TITLE]);
      expect(Date.now() - pressedAt, 'one press starts it promptly').toBeLessThan(ONE_PRESS_BUDGET_MS);
      await expect(player.title).toContainText(OTHER_TITLE);
      await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    });
  } finally {
    await relay.restore();
    await globalPlayerActions.pauseToReleasePlaybackClaim();
    relay.close();
  }
});

// On a laptop with the CPU at 100%: a click past the received audio takes, shows its place at once
// and moves the head there with the first click; the waveform stays; playback goes on when the
// network is back; one press starts another song after it. A full CPU excuses none of it.
test('FTC-PLAYBACK-OFFLINE-003 under full CPU load, each seek past the received audio in an outage shows its place at once with one click and keeps the waveform, playback goes on by itself when the network returns, and one press plays another song', {
  tag: ['@area:playback', '@runner-exclusive'],
}, async ({ page, galleryActions, globalPlayerActions, navigationPanelActions, playbackEvidence, settingsModalAppBarActions, stepLogger, trackModalActions, utilityAppearanceActions, utilityTabBarActions }, testInfo) => {
  test.setTimeout(10 * 60 * 1000);
  const OTHER_TITLE = 'Medium Cold Signal 07';
  // A click shows its place within this: at once for a listener, under load included.
  const SHOWN_WITHIN_MS = 1000;
  const ONE_PRESS_BUDGET_MS = 8000;
  // The same limit through the shared helper: 8000 ms itself fails. The grace lies inside it, not on top of it.
  const ONE_PRESS_BUDGET = defineTimingBudget({ targetMaximum: ONE_PRESS_BUDGET_MS - 200.001, graceMs: 200 });
  const appPort = Number(new URL(testInfo.project.use.baseURL).port);
  const relay = await startNetworkRelay(appPort, { playbackBytesPerSecond: PLAYBACK_BYTES_PER_SECOND });
  const player = globalPlayerActions.globalPlayer;
  const paths = {};
  let load = null;
  let durationSeconds = 0;

  // This laptop never reports `offline`; connections made before the outage stay dead.
  const wifiOff = () => relay.stall();
  const wifiOn = () => relay.restore({ revive: false });
  const audibleAfter = async (mark, path) => {
    const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
  };
  const openAlbum = async () => {
    await galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
    await trackModalActions.waitForInteractiveSummary();
  };
  // The song's waveform is painted across the seekbar, not only the playhead line.
  const expectWaveformShown = async (why) => {
    // parity-check: allow-read-only-measurement-evaluate -- read the painted seekbar waveform's pixels
    const shown = await page.evaluate(({ selector, path }) => {
      const canvas = document.querySelector(selector);
      const peaks = state.player?.waveform?.compactPeaks;
      if (!(canvas instanceof HTMLCanvasElement) || canvas.hidden || !canvas.width || !canvas.height
          || String(peaks?.path || '') !== path || !Array.isArray(peaks?.data?.left)) return false;
      const pixels = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
      const columns = new Set();
      for (let pixel = 0; pixel < pixels.length / 4; pixel += 1) {
        if (pixels[(pixel * 4) + 3] > 0) columns.add(pixel % canvas.width);
      }
      return columns.size > canvas.width / 2;
    }, { selector: player.waveformCanvasSelector, path: paths[TITLE] });
    expect(shown, `waveform shown ${why}`).toBe(true);
  };
  // One click: the head shows the clicked place at once and stays there, silent, with the waveform.
  const expectOneClickHeldAt = async (target) => {
    const bounds = await player.timeline.boundingBox();
    await player.timeline.click({ position: { x: bounds.width * (target / durationSeconds), y: bounds.height / 2 } });
    const clickedAt = Date.now();
    await expect.poll(async () => displayedSeconds(await player.time.textContent()), { timeout: SHOWN_WITHIN_MS })
      .toBeGreaterThanOrEqual(target - 1);
    expect(Date.now() - clickedAt, 'the place shows at once').toBeLessThan(SHOWN_WITHIN_MS + 500);
    expect(displayedSeconds(await player.time.textContent())).toBeLessThanOrEqual(target + 1);
    await expectWaveformShown('right after the click');
    await page.waitForTimeout(1500);
    const silentFrom = await playbackEvidence.playbackMark();
    for (let waited = 0; waited < 6000; waited += 1500) {
      await page.waitForTimeout(1500);
      const shownAt = displayedSeconds(await player.time.textContent());
      expect(shownAt, 'stays where it was put').toBeGreaterThanOrEqual(target - 1);
      expect(shownAt).toBeLessThanOrEqual(target + 1);
      await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
      await expectWaveformShown('while it waits for the network');
    }
    expect((await playbackEvidence.playbackMark()).renderedFrame, 'no old audio after the seek').toBe(silentFrom.renderedFrame);
  };

  try {
    await stepLogger.step('Waveform seekbar, and the album through a network that delivers songs slowly', async () => {
      await page.goto(`${relay.origin}/?surface=albums`);
      await galleryActions.waitForGalleryReady();
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('appearance');
      await utilityAppearanceActions.waitForReady();
      await utilityAppearanceActions.saveSeekbarMode('waveform');
      await settingsModalAppBarActions.closeSettings();
      await navigationPanelActions.selectSidebarArtistByName(ARTIST);
      await navigationPanelActions.waitForSidebarSelection(ARTIST);
      await openAlbum();
      for (const title of [TITLE, OTHER_TITLE]) {
        paths[title] = String(await trackModalActions.trackModal.trackRowByTitle(title).getAttribute('data-track-row-path') || '');
        expect(paths[title]).not.toBe('');
      }
    });

    await stepLogger.step('Under full CPU load the long song plays with its waveform', async () => {
      load = await startCpuLoad([page]);
      const mark = await playbackEvidence.playbackMark();
      await trackModalActions.playTrackByTitle(TITLE);
      await audibleAfter(mark, paths[TITLE]);
      await trackModalActions.close();
      await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 3 });
      durationSeconds = (await player.readPlaybackTiming()).duration;
      expect(durationSeconds).toBeGreaterThan(40);
      await globalPlayerActions.waitForRenderedWaveform({ path: paths[TITLE] });
    });

    await stepLogger.step('The network goes: one click past the received audio, at once, shows its place and falls silent', async () => {
      wifiOff();
      await expectOneClickHeldAt(Math.floor(durationSeconds * 0.85));
    });

    await stepLogger.step('Still out, the outage noticed: one more click elsewhere past the received audio moves there at once', async () => {
      await expectOneClickHeldAt(Math.floor(durationSeconds * 0.6));
    });

    await stepLogger.step('The network returns: the song plays on from the place by itself, with its waveform', async () => {
      const heldAt = displayedSeconds(await player.time.textContent());
      const resumed = await playbackEvidence.playbackMark();
      wifiOn();
      await expect.poll(async () => displayedSeconds(await player.time.textContent()), { timeout: ONE_PRESS_BUDGET_MS })
        .toBeGreaterThan(heldAt);
      await audibleAfter(resumed, paths[TITLE]);
      expect(displayedSeconds(await player.time.textContent())).toBeLessThan(heldAt + 20);
      await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
      await expectWaveformShown('after the network returned');
    });

    await stepLogger.step('Playing through another outage: after the network returns one press plays another song', async () => {
      wifiOff();
      await page.waitForTimeout(10_000);
      wifiOn();
      await page.waitForTimeout(1000);
      await openAlbum();
      const mark = await playbackEvidence.playbackMark();
      relay.playbackSnapshot('press');
      const pressedAt = Date.now();
      await trackModalActions.playTrackByTitle(OTHER_TITLE);
      await audibleAfter(mark, paths[OTHER_TITLE]);
      const pressTookMs = Date.now() - pressedAt;
      const relayDiagnostics = relay.playbackDiagnostics();
      if (pressTookMs >= ONE_PRESS_BUDGET_MS) {
        // Failure output only: whether the playback socket still held the older song's audio at the press.
        console.log(`[OFFLINE-003] press at ${pressedAt} took ${pressTookMs} ms; relay: ${JSON.stringify(relayDiagnostics)}`);
      }
      expectTimingBudget(expect, pressTookMs, ONE_PRESS_BUDGET, 'one press starting the other song');
      await expect(player.title).toContainText(OTHER_TITLE);
      await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    });
  } finally {
    await load?.stop();
    await relay.restore();
    await globalPlayerActions.pauseToReleasePlaybackClaim();
    relay.close();
  }
});

// A click in the received audio plays at once, the head never resets to the start, the song goes on
// when the network is back, Play works then, and one press starts another song. The laptop here
// serves the app through a Cloudflare tunnel:
// Wi-Fi off cuts the browser and the server alike, and for about a minute after it returns the
// tunnel answers every request with a 530 error page.
for (const { id, serverBackAfterMs, outcome } of [
  { id: '004', serverBackAfterMs: 0, outcome: 'with Wi-Fi off and on' },
  { id: '005', serverBackAfterMs: 60_000, outcome: 'with the server answering 530 for a minute after Wi-Fi returns' },
]) {
  test(`FTC-PLAYBACK-OFFLINE-${id} owner round 7 ${outcome}: a click in the received audio plays at once, the head never jumps to the start, the song plays on by itself when the server is back, one Play continues it, and one press plays another song`, {
    tag: ['@area:playback', '@runner-exclusive'],
  }, async ({ page, galleryActions, globalPlayerActions, navigationPanelActions, playbackEvidence, settingsModalAppBarActions, stepLogger, trackModalActions, utilityAppearanceActions, utilityTabBarActions }, testInfo) => {
    test.setTimeout(12 * 60 * 1000);
    const OTHER_TITLE = 'Medium Cold Signal 07';
    const SHOWN_WITHIN_MS = 1000;
    const AUDIBLE_WITHIN_MS = 3000;
    const ONE_PRESS_BUDGET_MS = 8000;
    const appPort = Number(new URL(testInfo.project.use.baseURL).port);
    const relay = await startNetworkRelay(appPort);
    const player = globalPlayerActions.globalPlayer;
    const paths = {};
    let load = null;
    let durationSeconds = 0;
    let stopWatching = null;

    const shownSeconds = async () => displayedSeconds(await player.time.textContent());
    // The head is watched all along: it may never show a place before the one the listener put it at.
    const watchHead = () => {
      let lowest = Number.POSITIVE_INFINITY;
      let stopped = false;
      const loop = (async () => {
        while (!stopped) {
          const shown = await shownSeconds().catch(() => Number.NaN);
          if (Number.isFinite(shown)) lowest = Math.min(lowest, shown);
          await page.waitForTimeout(250);
        }
      })();
      stopWatching = async () => {
        stopped = true;
        stopWatching = null;
        await loop;
        return lowest;
      };
    };
    const lowestShown = () => stopWatching();
    const wifiOff = async () => {
      await page.context().setOffline(true);
      relay.stall();
    };
    const wifiOn = async () => {
      await page.context().setOffline(false);
      if (serverBackAfterMs) await relay.tunnelPageForNewConnections();
      else await relay.restore({ revive: false });
    };
    const serverBack = () => relay.restore({ revive: false });
    const audibleWithin = async (mark, path, timeout) => {
      const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path }, { timeout });
      expect(evidence.nonZeroSamples).toBeGreaterThan(0);
      expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
    };
    // How far the song had arrived when the network went (all of it: Infinity).
    // parity-check: allow-read-only-measurement-evaluate -- read how much of the song the player received before the outage
    const receivedThroughSeconds = () => page.evaluate(() => {
      const engine = state.player?.streaming;
      const detached = engine?.detached;
      if (!detached) return null;
      if (detached.kind === 'offline') return Number.POSITIVE_INFINITY;
      return Number.isFinite(detached.spliceFrame) ? detached.spliceFrame / engine.sampleRate : 0;
    });
    const clickAt = async (target) => {
      const bounds = await player.timeline.boundingBox();
      await player.timeline.click({ position: { x: bounds.width * (target / durationSeconds), y: bounds.height / 2 } });
    };
    const clickOnceOffline = async (target, settleMs) => {
      const received = await receivedThroughSeconds();
      const mark = await playbackEvidence.playbackMark();
      await clickAt(target);
      watchHead();
      await expect.poll(shownSeconds, { timeout: SHOWN_WITHIN_MS }).toBeGreaterThanOrEqual(target - 1);
      if (target < received) await audibleWithin(mark, paths[TITLE], AUDIBLE_WITHIN_MS);
      await page.waitForTimeout(settleMs);
      expect(await lowestShown(), 'the head never went back before the clicked place').toBeGreaterThanOrEqual(target - 1);
      await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    };

    try {
      await stepLogger.step('Waveform seekbar; the long song plays half a minute', async () => {
        await page.goto(`${relay.origin}/?surface=albums`);
        await galleryActions.waitForGalleryReady();
        await settingsModalAppBarActions.openSettings();
        await utilityTabBarActions.openTab('appearance');
        await utilityAppearanceActions.waitForReady();
        await utilityAppearanceActions.saveSeekbarMode('waveform');
        await settingsModalAppBarActions.closeSettings();
        await navigationPanelActions.selectSidebarArtistByName(ARTIST);
        await navigationPanelActions.waitForSidebarSelection(ARTIST);
        await galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
        await trackModalActions.waitForInteractiveSummary();
        for (const title of [TITLE, OTHER_TITLE]) {
          paths[title] = String(await trackModalActions.trackModal.trackRowByTitle(title).getAttribute('data-track-row-path') || '');
          expect(paths[title]).not.toBe('');
        }
        if (process.env.CI) load = await startCpuLoad([page]);
        const mark = await playbackEvidence.playbackMark();
        await trackModalActions.playTrackByTitle(TITLE);
        await audibleWithin(mark, paths[TITLE], 60_000);
        await trackModalActions.close();
        durationSeconds = (await player.readPlaybackTiming()).duration;
        expect(durationSeconds).toBeGreaterThan(180);
        await expect.poll(shownSeconds, { timeout: 60_000 }).toBeGreaterThanOrEqual(30);
      });

      await stepLogger.step('Wi-Fi off; one click a minute before the end plays at once if received, else waits there; 40 s on the head never went back', async () => {
        await wifiOff();
        await expect.poll(receivedThroughSeconds, { timeout: 10_000 }).not.toBeNull();
        await clickOnceOffline(Math.floor(durationSeconds - 60), 40_000);
      });

      await stepLogger.step('Still off: one click two minutes before the end does the same', async () => {
        await clickOnceOffline(Math.floor(durationSeconds - 120), 5000);
      });

      await stepLogger.step('Wi-Fi on: once the server answers again the song plays on by itself, nothing pressed', async () => {
        const heldAt = await shownSeconds();
        watchHead();
        await wifiOn();
        if (serverBackAfterMs) {
          await page.waitForTimeout(serverBackAfterMs);
          await expect(player.playButton, 'still on play while the server is away').toHaveAttribute('aria-label', 'Pause');
          await serverBack();
        }
        const mark = await playbackEvidence.playbackMark();
        await audibleWithin(mark, paths[TITLE], ONE_PRESS_BUDGET_MS);
        expect(await lowestShown(), 'the head never went back').toBeGreaterThanOrEqual(heldAt - 1);
        await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
      });

      await stepLogger.step('After the network returned, Pause then one Play continues the song from its place', async () => {
        await player.playButton.click();
        await expect(player.playButton).toHaveAttribute('aria-label', 'Play');
        const pausedAt = await shownSeconds();
        const mark = await playbackEvidence.playbackMark();
        await player.playButton.click();
        await audibleWithin(mark, paths[TITLE], ONE_PRESS_BUDGET_MS);
        await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
        expect(await shownSeconds()).toBeGreaterThanOrEqual(pausedAt);
      });

      await stepLogger.step('Wi-Fi off 10 s and on; one press on another song plays it once the server answers', async () => {
        await galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
        await trackModalActions.waitForInteractiveSummary();
        await wifiOff();
        await page.waitForTimeout(10_000);
        await wifiOn();
        await page.waitForTimeout(1000);
        const mark = await playbackEvidence.playbackMark();
        await trackModalActions.playTrackByTitle(OTHER_TITLE);
        if (serverBackAfterMs) {
          await page.waitForTimeout(serverBackAfterMs);
          await serverBack();
        }
        await audibleWithin(mark, paths[OTHER_TITLE], ONE_PRESS_BUDGET_MS);
        await expect(player.title).toContainText(OTHER_TITLE);
        await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
      });
    } finally {
      await stopWatching?.();
      await load?.stop();
      await page.context().setOffline(false);
      await relay.restore();
      await globalPlayerActions.pauseToReleasePlaybackClaim();
      relay.close();
    }
  });
}

// With the network on, a seek never stops playback, resets the head to the start or dims Play. It did:
// the third seek stopped playback with an
// AudioWorklet protocol rejection, a late chunk of the stream the seek had just replaced.
test('FTC-PLAYBACK-SEEK-001 under full CPU load ten rapid seeks forward and back each show their place, never reset to the start, never stop or disable Play, and the last one plays', {
  tag: ['@area:playback', '@runner-exclusive'],
}, async ({ page, galleryActions, globalPlayerActions, navigationPanelActions, playbackEvidence, stepLogger, trackModalActions }) => {
  test.setTimeout(6 * 60 * 1000);
  const player = globalPlayerActions.globalPlayer;
  let load = null;
  let path = '';
  let durationSeconds = 0;

  try {
    await stepLogger.step('The long song plays under full CPU load', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await navigationPanelActions.selectSidebarArtistByName(ARTIST);
      await navigationPanelActions.waitForSidebarSelection(ARTIST);
      await galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
      await trackModalActions.waitForInteractiveSummary();
      path = String(await trackModalActions.trackModal.trackRowByTitle(TITLE).getAttribute('data-track-row-path') || '');
      load = await startCpuLoad([page]);
      const mark = await playbackEvidence.playbackMark();
      await trackModalActions.playTrackByTitle(TITLE);
      await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path });
      await trackModalActions.close();
      await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 5 });
      durationSeconds = (await player.readPlaybackTiming()).duration;
      expect(durationSeconds).toBeGreaterThan(120);
    });

    // A seek shows the head at its new place at once, as on main.
    await stepLogger.step('Ten rapid seeks: each paints its place within two frames, never the start, and Play stays playing and enabled', async () => {
      const fractions = [0.8, 0.3, 0.65, 0.15, 0.9, 0.5, 0.7, 0.2, 0.85, 0.4];
      const bounds = await player.timeline.boundingBox();
      for (const [index, fraction] of fractions.entries()) {
        const target = Math.floor(durationSeconds * fraction);
        const breakdown = await observeInteractionBreakdown(page);
        const paint = samplePressPaint(player.timeline);
        await player.timeline.click({ position: { x: bounds.width * fraction, y: bounds.height / 2 } });
        const sample = await paint;
        const timeline = await breakdown.stop();
        const frames = framesAfterPress(sample)
          .map((frame) => ({ ...frame, seconds: frame.progress / 100 * durationSeconds }));
        const painted = frames.findIndex(({ seconds }) => Math.abs(seconds - target) <= 2);
        printSeekPaint({ index, count: fractions.length, target, frames, painted, sample, timeline });
        expect(painted, `the seek to ${target}s is on the bar in the first or second frame: ${JSON.stringify(frames.slice(0, 3))}`)
          .toBeGreaterThanOrEqual(0);
        expect(painted).toBeLessThanOrEqual(1);
        expectTimingBudget(expect, frames[painted].afterMs, SEEK_PAINT_BUDGET, `the seek to ${target}s painted after the click`);
        await expect.poll(async () => displayedSeconds(await player.time.textContent()), { timeout: 2000 })
          .toBeGreaterThanOrEqual(target - 2);
        for (let read = 0; read < 4; read += 1) {
          await page.waitForTimeout(150);
          const shown = displayedSeconds(await player.time.textContent());
          expect(shown, `after the seek to ${target}s the head never resets`).toBeGreaterThanOrEqual(target - 2);
          await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
          await expect(player.playButton).toBeEnabled();
        }
      }
    });

    await stepLogger.step('The last seek plays on from its place', async () => {
      const target = Math.floor(durationSeconds * 0.4);
      const mark = await playbackEvidence.playbackMark();
      const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path }, { timeout: 8000 });
      expect(evidence.nonZeroSamples).toBeGreaterThan(0);
      await expect.poll(async () => displayedSeconds(await player.time.textContent()), { timeout: 8000 })
        .toBeGreaterThan(target + 1);
      await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    });

    // Instant even at 100% CPU: while a song plays and decodes under full load, a press on another
    // song shows on its row in the first frame after its click. The player follows the sound: it
    // keeps the playing song's title until the pressed song sounds, then shows the pressed one.
    await stepLogger.step('Under the same load, a press on another song shows on its row in the first frame after the click, and in the player when it sounds', async () => {
      await galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
      await trackModalActions.waitForInteractiveSummary();
      const observer = await observeSwitchPresentation(page, player.titleSelector);
      try {
        const mark = await playbackEvidence.playbackMark();
        const paint = samplePressPaint(trackModalActions.trackModal.trackRowByTitle(OTHER_TITLE), 2000);
        const pressed = await trackModalActions.playTrackByTitle(OTHER_TITLE);
        const frames = framesAfterPress(await paint);
        const firstAfterClick = frames.find(({ afterClick }) => afterClick);
        expect(firstAfterClick?.current, `the pressed row in the first frame after the click: ${JSON.stringify(frames.slice(0, 3))}`).toBe(true);
        await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: pressed.path }, { timeout: 8000 });
        await expect(player.title).toContainText(OTHER_TITLE);
        const samples = await observer.finish();
        assertTitleFollowsSound(expect, { before: samples[0], pressed, samples });
      } finally {
        await observer.finish();
      }
      await trackModalActions.close();
    });
  } finally {
    await load?.stop();
    await globalPlayerActions.pauseToReleasePlaybackClaim();
  }
});

// A click past the received audio leaves Play playing and enabled, the head still for lack of data,
// and the song continues on its own when the network returns.
test('FTC-PLAYBACK-OFFLINE-006 offline, seeks forward and back inside the received audio play, seeks past it wait silently at their place, Play is never dimmed or disabled, and the song plays on by itself when the network returns', {
  tag: '@area:playback',
}, async ({ page, galleryActions, globalPlayerActions, navigationPanelActions, playbackEvidence, stepLogger, trackModalActions }, testInfo) => {
  test.setTimeout(8 * 60 * 1000);
  const appPort = Number(new URL(testInfo.project.use.baseURL).port);
  const relay = await startNetworkRelay(appPort, { playbackBytesPerSecond: PLAYBACK_BYTES_PER_SECOND });
  const player = globalPlayerActions.globalPlayer;
  let path = '';
  let durationSeconds = 0;

  const wifiOff = async () => {
    await page.context().setOffline(true);
    relay.stall();
  };
  const wifiOn = async () => {
    await relay.restore({ revive: false });
    await page.context().setOffline(false);
  };
  const expectPlayingEnabled = async () => {
    await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    await expect(player.playButton).toBeEnabled();
  };
  const seekTo = async (target) => {
    const bounds = await player.timeline.boundingBox();
    await player.timeline.click({ position: { x: bounds.width * (target / durationSeconds), y: bounds.height / 2 } });
    await expect.poll(async () => displayedSeconds(await player.time.textContent()), { timeout: 2000 })
      .toBeGreaterThanOrEqual(target - 1);
  };
  const expectPlaysFrom = async (target) => {
    const mark = await playbackEvidence.playbackMark();
    await seekTo(target);
    const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path }, { timeout: 4000 });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    await expect.poll(async () => displayedSeconds(await player.time.textContent()), { timeout: 4000 })
      .toBeGreaterThan(target);
    await expectPlayingEnabled();
  };
  const expectWaitsSilentlyAt = async (target) => {
    await seekTo(target);
    await page.waitForTimeout(1000);
    const silentFrom = await playbackEvidence.playbackMark();
    for (let read = 0; read < 4; read += 1) {
      await page.waitForTimeout(1000);
      const shown = displayedSeconds(await player.time.textContent());
      expect(shown, 'the head stays where it was put').toBeGreaterThanOrEqual(target - 1);
      expect(shown).toBeLessThanOrEqual(target + 1);
      await expectPlayingEnabled();
    }
    expect((await playbackEvidence.playbackMark()).renderedFrame, 'silent while it waits').toBe(silentFrom.renderedFrame);
  };

  // How far the song had arrived when the network went (all of it: Infinity).
  // parity-check: allow-read-only-measurement-evaluate -- read how much of the song the player received before the outage
  const receivedThroughSeconds = () => page.evaluate(() => {
    const engine = state.player?.streaming;
    const detached = engine?.detached;
    if (!detached) return null;
    if (detached.kind === 'offline') return Number.POSITIVE_INFINITY;
    return Number.isFinite(detached.spliceFrame) ? detached.spliceFrame / engine.sampleRate : 0;
  });
  let received = 0;

  try {
    await stepLogger.step('The long song plays through a slow network for three seconds', async () => {
      await page.goto(`${relay.origin}/?surface=albums`);
      await galleryActions.waitForGalleryReady();
      await navigationPanelActions.selectSidebarArtistByName(ARTIST);
      await navigationPanelActions.waitForSidebarSelection(ARTIST);
      await galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
      await trackModalActions.waitForInteractiveSummary();
      path = String(await trackModalActions.trackModal.trackRowByTitle(TITLE).getAttribute('data-track-row-path') || '');
      const mark = await playbackEvidence.playbackMark();
      await trackModalActions.playTrackByTitle(TITLE);
      await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path });
      await trackModalActions.close();
      durationSeconds = (await player.readPlaybackTiming()).duration;
      expect(durationSeconds).toBeGreaterThan(120);
      await expect.poll(async () => displayedSeconds(await player.time.textContent()), { timeout: 60_000 })
        .toBeGreaterThanOrEqual(3);
    });

    await stepLogger.step('Offline: back and forward inside the received audio, each plays at once', async () => {
      await wifiOff();
      await expect.poll(receivedThroughSeconds, { timeout: 10_000 }).not.toBeNull();
      received = await receivedThroughSeconds();
      // The measured range decides which places are inside and which are past it.
      expect(received, 'only part of the song arrived before the outage').toBeLessThan(durationSeconds * 0.7);
      expect(received).toBeGreaterThan(15);
      await expectPlaysFrom(1);
      await expectPlaysFrom(Math.floor(received - 6));
    });

    await stepLogger.step('Still offline: forward and back past the received audio, each waits silently at its place, playing and enabled', async () => {
      await expectWaitsSilentlyAt(Math.floor(durationSeconds * 0.95));
      await expectWaitsSilentlyAt(Math.floor((received + durationSeconds * 0.95) / 2));
    });

    await stepLogger.step('The network returns: the song plays on from the place by itself', async () => {
      const heldAt = displayedSeconds(await player.time.textContent());
      const mark = await playbackEvidence.playbackMark();
      await wifiOn();
      const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path }, { timeout: 15_000 });
      expect(evidence.nonZeroSamples).toBeGreaterThan(0);
      await expect.poll(async () => displayedSeconds(await player.time.textContent()), { timeout: 15_000 })
        .toBeGreaterThan(heldAt);
      expect(displayedSeconds(await player.time.textContent())).toBeLessThan(heldAt + 20);
      await expectPlayingEnabled();
    });
  } finally {
    await page.context().setOffline(false);
    await relay.restore();
    await globalPlayerActions.pauseToReleasePlaybackClaim();
    relay.close();
  }
});

// The laptop that serves the app stops its server process and starts it again mid-song: the page
// keeps what arrived, waits on Pause at the head, never says playback is unavailable, and plays on by
// itself once the server answers. The song reaches the page slowly, so only part of it has arrived.
test('FTC-PLAYBACK-OFFLINE-007 with the app server stopped mid-song and started again, the head never goes back, the button stays Pause, Playback unavailable never shows, and the song plays on by itself within 3 s of the server answering', {
  tag: ['@area:playback', '@runner-exclusive'],
}, async ({ page, galleryActions, globalPlayerActions, managedAppLifecycle, navigationPanelActions, playbackEvidence, stepLogger, trackModalActions }, testInfo) => {
  test.setTimeout(8 * 60 * 1000);
  const SERVER_DOWN_MS = 20_000;
  const AUDIBLE_WITHIN_MS = 3000;
  const relay = await startNetworkRelay(Number(new URL(testInfo.project.use.baseURL).port), { playbackBytesPerSecond: PLAYBACK_BYTES_PER_SECOND });
  const player = globalPlayerActions.globalPlayer;
  const shownSeconds = async () => displayedSeconds(await player.time.textContent());
  let paths = {};
  let stopWatching = null;
  let serverStopped = false;
  let heldAt = 0;

  try {
    await stepLogger.step('The long song plays through a network that delivers it slowly', async () => {
      paths = await openPlaybackAlbum({ page, galleryActions, navigationPanelActions, trackModalActions }, relay.origin);
      const mark = await playbackEvidence.playbackMark();
      await trackModalActions.playTrackByTitle(TITLE);
      await expectAudibleWithin(playbackEvidence, mark, paths[TITLE], 60_000);
      await trackModalActions.close();
      await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 8 });
    });

    await stepLogger.step('The server process stops: what arrived plays out, then the head waits silently on Pause', async () => {
      const stoppedAt = await shownSeconds();
      const durationSeconds = (await player.readPlaybackTiming()).duration;
      stopWatching = watchPlayer(page, player);
      serverStopped = true;
      // The process ends at once for the page: its connections die, new ones are refused, and what
      // the slow network had not yet delivered never arrives. Its graceful shutdown takes longer.
      relay.stall();
      relay.dropConnections();
      await managedAppLifecycle.stop();
      // Connections reach the relay again; with no server behind it each one is reset.
      await relay.restore();
      // A sine tone streams far ahead even on a slow link: the head is moved to a few seconds before
      // the end of what arrived, so that end is reached while the server is away.
      await expect.poll(() => receivedThroughSeconds(page), { timeout: 10_000 }).not.toBeNull();
      const received = await receivedThroughSeconds(page);
      expect(received, 'only part of the song arrived before the server stopped').toBeLessThan(durationSeconds - 30);
      if (received - 4 > await shownSeconds()) await seekTo(player, Math.floor(received - 4), durationSeconds);
      await page.waitForTimeout(SERVER_DOWN_MS);
      const silentFrom = await playbackEvidence.playbackMark();
      heldAt = await shownSeconds();
      await page.waitForTimeout(3000);
      expect((await playbackEvidence.playbackMark()).renderedFrame, 'silent once what arrived has played').toBe(silentFrom.renderedFrame);
      expect(await shownSeconds(), 'the head waits where the audio ran out').toBe(heldAt);
      expect(heldAt).toBeGreaterThanOrEqual(Math.max(stoppedAt, Math.floor(received) - 1));
      expect(heldAt).toBeLessThanOrEqual(Math.ceil(received) + 1);
      await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
      await expect(player.playButton).toBeEnabled();
    });

    await stepLogger.step('The server starts again: the song plays on from the head by itself within 3 s', async () => {
      // The slow link only kept the song from arriving whole; the server's return is timed on a good one.
      relay.fullSpeed();
      await managedAppLifecycle.restart();
      serverStopped = false;
      const mark = await playbackEvidence.playbackMark();
      await expectAudibleWithin(playbackEvidence, mark, paths[TITLE], AUDIBLE_WITHIN_MS);
      await expect.poll(shownSeconds, { timeout: 5000 }).toBeGreaterThan(heldAt);
      expect(await shownSeconds()).toBeLessThan(heldAt + 20);
      await page.waitForTimeout(2000);
      const seen = await stopWatching();
      stopWatching = null;
      expect(seen.wentBack, 'the head never went back').toEqual([]);
      expect(seen.labels, 'the button stayed Pause all along').toEqual(['Pause']);
      expect(seen.blocked, 'never "Playback unavailable"').toEqual([]);
      await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    });
  } finally {
    await stopWatching?.();
    if (serverStopped) await managedAppLifecycle.restart();
    await relay.restore();
    await globalPlayerActions.pauseToReleasePlaybackClaim();
    relay.close();
  }
});

// A tunnel can hold every request for a server that went away instead of refusing it: nothing is
// answered, nothing is closed. A seek past the received audio waits on Pause and plays on once the
// server answers; a song pressed in such a hang starts with that one press once it answers.
test('FTC-PLAYBACK-OFFLINE-008 while the tunnel takes every connection and answers none, a seek past the received audio waits silently at its place on Pause and plays on by itself within 3 s of the server answering, a song pressed in the hang starts with that one press within 3 s of the server answering, and Playback unavailable never shows', {
  tag: ['@area:playback', '@runner-exclusive'],
}, async ({ page, galleryActions, globalPlayerActions, navigationPanelActions, playbackEvidence, stepLogger, trackModalActions }, testInfo) => {
  test.setTimeout(8 * 60 * 1000);
  const AUDIBLE_WITHIN_MS = 3000;
  const relay = await startNetworkRelay(Number(new URL(testInfo.project.use.baseURL).port), { playbackBytesPerSecond: PLAYBACK_BYTES_PER_SECOND });
  const player = globalPlayerActions.globalPlayer;
  const shownSeconds = async () => displayedSeconds(await player.time.textContent());
  let paths = {};
  let stopWatching = null;
  let durationSeconds = 0;
  let heldAt = 0;

  try {
    await stepLogger.step('The long song plays through a network that delivers it slowly', async () => {
      paths = await openPlaybackAlbum({ page, galleryActions, navigationPanelActions, trackModalActions }, relay.origin);
      const mark = await playbackEvidence.playbackMark();
      await trackModalActions.playTrackByTitle(TITLE);
      await expectAudibleWithin(playbackEvidence, mark, paths[TITLE], 60_000);
      await trackModalActions.close();
      await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 8 });
      durationSeconds = (await player.readPlaybackTiming()).duration;
      expect(durationSeconds).toBeGreaterThan(120);
    });

    await stepLogger.step('The tunnel holds every connection: a seek past the received audio waits silently at its place on Pause', async () => {
      stopWatching = watchPlayer(page, player);
      await relay.hang();
      const target = Math.floor(durationSeconds * 0.85);
      await seekTo(player, target, durationSeconds);
      await page.waitForTimeout(1500);
      const silentFrom = await playbackEvidence.playbackMark();
      for (let waited = 0; waited < 8000; waited += 1000) {
        await page.waitForTimeout(1000);
        const shown = await shownSeconds();
        expect(shown, 'the head stays where it was put').toBeGreaterThanOrEqual(target - 1);
        expect(shown).toBeLessThanOrEqual(target + 1);
        await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
        await expect(player.playButton).toBeEnabled();
      }
      expect((await playbackEvidence.playbackMark()).renderedFrame, 'silent while it waits').toBe(silentFrom.renderedFrame);
      heldAt = await shownSeconds();
    });

    await stepLogger.step('The server answers: the song plays on from the place by itself within 3 s', async () => {
      const mark = await playbackEvidence.playbackMark();
      await relay.restore();
      await expectAudibleWithin(playbackEvidence, mark, paths[TITLE], AUDIBLE_WITHIN_MS);
      await expect.poll(shownSeconds, { timeout: 5000 }).toBeGreaterThan(heldAt);
      expect(await shownSeconds()).toBeLessThan(heldAt + 20);
      const seen = await stopWatching();
      stopWatching = null;
      expect(seen.wentBack, 'the head never went back').toEqual([]);
      expect(seen.labels, 'the button stayed Pause all along').toEqual(['Pause']);
      expect(seen.blocked, 'never "Playback unavailable"').toEqual([]);
    });

    await stepLogger.step('In another hang, one press on another song shows Pause, and it starts within 3 s of the server answering', async () => {
      await galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
      await trackModalActions.waitForInteractiveSummary();
      stopWatching = watchPlayer(page, player);
      await relay.hang();
      const mark = await playbackEvidence.playbackMark();
      await trackModalActions.playTrackByTitle(OTHER_TITLE);
      for (let waited = 0; waited < 10_000; waited += 1000) {
        await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
        await page.waitForTimeout(1000);
      }
      await relay.restore();
      await expectAudibleWithin(playbackEvidence, mark, paths[OTHER_TITLE], AUDIBLE_WITHIN_MS);
      await expect(player.title).toContainText(OTHER_TITLE);
      await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
      // The head moves to the pressed song's start here, so only the button and the status are read.
      const seen = await stopWatching();
      stopWatching = null;
      expect(seen.labels, 'the button stayed Pause all along').toEqual(['Pause']);
      expect(seen.blocked, 'never "Playback unavailable"').toEqual([]);
    });
  } finally {
    await stopWatching?.();
    await relay.restore();
    await globalPlayerActions.pauseToReleasePlaybackClaim();
    relay.close();
  }
});

// Pausing with the network gone: Play shows at once and no "Listening history could not be saved"
// alert ever appears; one Play continues from the audio that arrived; and once the network is back
// the next Pause saves the listen, counted in the playback statistics. The offline Pause comes before the
// ten seconds a listen needs, so it keeps nothing to send: FTC-PLAYBACK-OFFLINE-011 covers that.
test("FTC-PLAYBACK-OFFLINE-009 Pause with the network gone shows Play within 500 ms and never 'Listening history could not be saved', one Play continues the song offline, and a Pause after the network returns saves one listen", {
  tag: ['@area:playback', '@runner-exclusive'],
}, async ({ page, galleryActions, globalPlayerActions, navigationPanelActions, playbackEvidence, settingsModalAppBarActions, stepLogger, trackModalActions, utilityIntegrationsActions, utilityTabBarActions }, testInfo) => {
  test.setTimeout(6 * 60 * 1000);
  const relay = await startNetworkRelay(Number(new URL(testInfo.project.use.baseURL).port));
  const player = globalPlayerActions.globalPlayer;
  const { fullPlays, partialPlays } = utilityIntegrationsActions.utilityIntegrationsTab;
  // A saved listen is a full or a partial play, by how much of the song was heard.
  const shownPlays = async () => Number(await fullPlays.textContent()) + Number(await partialPlays.textContent());
  const historyAlert = player.listenHistoryAlert;
  const shownSeconds = async () => displayedSeconds(await player.time.textContent());
  let paths = {};
  let playcountBefore = 0;
  let alertsSeen = 0;
  let watchingAlerts = false;
  let alertWatch = null;

  const wifiOff = async () => {
    await page.context().setOffline(true);
    relay.stall();
  };
  const wifiOn = async () => {
    await relay.restore();
    await page.context().setOffline(false);
  };
  const openPlaybackStatistics = async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('integrations');
    await utilityIntegrationsActions.waitForReady();
    await utilityIntegrationsActions.utilityIntegrationsTab.scrobbling.click();
    await expect(fullPlays).toBeVisible();
  };

  try {
    await stepLogger.step('The playback statistics before, then the long song plays', async () => {
      await page.goto(`${relay.origin}/?surface=albums`);
      await galleryActions.waitForGalleryReady();
      await openPlaybackStatistics();
      playcountBefore = await shownPlays();
      expect(Number.isInteger(playcountBefore)).toBe(true);
      await settingsModalAppBarActions.closeSettings();
      paths = await openPlaybackAlbum({ page, galleryActions, navigationPanelActions, trackModalActions }, relay.origin);
      const mark = await playbackEvidence.playbackMark();
      await trackModalActions.playTrackByTitle(TITLE);
      await expectAudibleWithin(playbackEvidence, mark, paths[TITLE], 60_000);
      await trackModalActions.close();
      await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 8 });
    });

    await stepLogger.step('Wi-Fi off: Pause shows Play within 500 ms, and no alert about listening history ever appears', async () => {
      // Watched every 100 ms from here until the listen is saved.
      watchingAlerts = true;
      alertWatch = (async () => {
        while (watchingAlerts) {
          alertsSeen = Math.max(alertsSeen, await historyAlert.count());
          await page.waitForTimeout(100);
        }
      })();
      await wifiOff();
      await page.waitForTimeout(1500);
      await player.playButton.click();
      await expect(player.playButton).toHaveAttribute('aria-label', 'Play', { timeout: 500 });
      const pausedAt = await shownSeconds();
      await page.waitForTimeout(8000);
      expect(await shownSeconds(), 'paused where it was').toBe(pausedAt);
      await expect(player.playButton).toHaveAttribute('aria-label', 'Play');
      await expect(historyAlert).toHaveCount(0);
    });

    await stepLogger.step('Still offline: one Play continues the song from the audio that arrived', async () => {
      const pausedAt = await shownSeconds();
      const mark = await playbackEvidence.playbackMark();
      await player.playButton.click();
      await expectAudibleWithin(playbackEvidence, mark, paths[TITLE], 3000);
      await expect.poll(shownSeconds, { timeout: 5000 }).toBeGreaterThan(pausedAt);
      await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
      await expect(historyAlert).toHaveCount(0);
    });

    await stepLogger.step('Wi-Fi on: the song plays on, Pause shows Play, and the listen is saved, counted once in the statistics', async () => {
      await wifiOn();
      await page.waitForTimeout(3000);
      await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
      await player.playButton.click();
      await expect(player.playButton).toHaveAttribute('aria-label', 'Play', { timeout: 500 });
      await openPlaybackStatistics();
      await expect.poll(shownPlays, { timeout: 15_000 }).toBe(playcountBefore + 1);
      await settingsModalAppBarActions.closeSettings();
      watchingAlerts = false;
      await alertWatch;
      expect(alertsSeen, "'Listening history could not be saved' never appeared").toBe(0);
    });
  } finally {
    watchingAlerts = false;
    await alertWatch;
    await wifiOn();
    await globalPlayerActions.pauseToReleasePlaybackClaim();
    relay.close();
  }
});

// A listen long enough to record, paused with the network gone, is kept on the device; the page that stays
// open sends it by itself when the network returns, once, and the listening history has it once.
// FTC-PLAYBACK-LASTFM-018 covers the page that was reloaded meanwhile, and the scrobble.
test('FTC-PLAYBACK-OFFLINE-011 a listen over ten seconds paused offline is kept on the device, sent once by the open page when the network returns, and saved once in the listening history', {
  tag: '@area:playback',
}, async ({ page, galleryActions, globalPlayerActions, navigationPanelActions, playbackEvidence, settingsModalAppBarActions, stepLogger, trackModalActions, utilityIntegrationsActions, utilityTabBarActions }, testInfo) => {
  test.setTimeout(4 * 60 * 1000);
  const player = globalPlayerActions.globalPlayer;
  const journey = observeLastfmJourneyRequests(page);
  let before = null;
  let kept = null;
  let sentBefore = 0;
  const sentSinceReconnect = () => journey.completions.slice(sentBefore)
    .map(({ request, status }) => ({ session: request.session_id, replay: request.replay === true, status }));
  // Read from the server: what was saved, whatever a page shows; the last step checks the page.
  const expectSavedOnce = async () => {
    const saved = await utilityIntegrationsActions.readPersistedPlaybackStatistics();
    expect(saved.full_plays + saved.partial_plays, 'the listen is counted once').toBe(before.full_plays + before.partial_plays + 1);
    const seconds = saved.total_listening_seconds - before.total_listening_seconds;
    expect(Math.abs(seconds - kept.heardSeconds), 'with the seconds the device kept').toBeLessThanOrEqual(1);
    return saved;
  };

  try {
    await stepLogger.step('The playback statistics before, then the long song plays past the ten seconds a listen needs', async () => {
      const paths = await openPlaybackAlbum(
        { page, galleryActions, navigationPanelActions, trackModalActions }, testInfo.project.use.baseURL,
      );
      before = await utilityIntegrationsActions.readPersistedPlaybackStatistics();
      expect(await player.readKeptListens(), 'nothing waits on the device').toEqual([]);
      const mark = await playbackEvidence.playbackMark();
      await trackModalActions.playTrackByTitle(TITLE);
      await expectAudibleWithin(playbackEvidence, mark, paths[TITLE], 60_000);
      await trackModalActions.close();
      await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 14 });
    });

    await stepLogger.step('Network gone: Pause cannot send the listen, and the device keeps it', async () => {
      await page.context().setOffline(true);
      await globalPlayerActions.pauseOfflineAndWaitForUnsentListenCheckpoint();
      const listens = await player.readKeptListens();
      expect(listens).toHaveLength(1);
      [kept] = listens;
      expect(kept.heardSeconds).toBeGreaterThan(10);
      expect(kept.refused).toBe(false);
      await expect(player.listenHistoryAlert).toHaveCount(0);
      sentBefore = journey.completions.length;
    });

    await stepLogger.step('Network back: the open page sends the kept listen once, with no press, and the device lets it go', async () => {
      const sentOnce = [{ session: kept.session, replay: true, status: 200 }];
      await page.context().setOffline(false);
      await expect.poll(sentSinceReconnect, { timeout: 15_000 }).toEqual(sentOnce);
      await expect.poll(() => player.readKeptListens()).toEqual([]);
      await expectSavedOnce();
      await expect(player.playButton).toHaveAttribute('aria-label', 'Play');
    });

    await stepLogger.step('Another outage sends nothing more, the statistics page shows the play, and a reload keeps it at one', async () => {
      await page.context().setOffline(true);
      await page.context().setOffline(false);
      const saved = await expectSavedOnce();
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('integrations');
      await utilityIntegrationsActions.waitForReady();
      await utilityIntegrationsActions.expectPlaybackStatistics({
        fullPlays: saved.full_plays, partialPlays: saved.partial_plays, totalListeningSeconds: saved.total_listening_seconds,
      });
      await settingsModalAppBarActions.closeSettings();
      expect(sentSinceReconnect(), 'sent once in all').toHaveLength(1);
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      expect(await player.readKeptListens()).toEqual([]);
      await expectSavedOnce();
    });
  } finally {
    await page.context().setOffline(false);
    await journey.stop();
    await globalPlayerActions.pauseToReleasePlaybackClaim();
  }
});

// A song pressed with the network gone waits on Pause and starts by itself once the network is back:
// the listener never has to press it again. This laptop never reports `offline`.
test('FTC-PLAYBACK-OFFLINE-010 a song pressed while the network is gone shows Pause and starts by itself within 2 s of the network returning, with no second press', {
  tag: ['@area:playback', '@runner-exclusive'],
}, async ({ page, galleryActions, globalPlayerActions, navigationPanelActions, playbackEvidence, stepLogger, trackModalActions }, testInfo) => {
  test.setTimeout(6 * 60 * 1000);
  const AUDIBLE_WITHIN_MS = 2000;
  const relay = await startNetworkRelay(Number(new URL(testInfo.project.use.baseURL).port));
  const player = globalPlayerActions.globalPlayer;
  let paths = {};
  let stopWatching = null;
  let mark = null;

  try {
    await stepLogger.step('The long song plays, with its album open', async () => {
      paths = await openPlaybackAlbum({ page, galleryActions, navigationPanelActions, trackModalActions }, relay.origin);
      const playing = await playbackEvidence.playbackMark();
      await trackModalActions.playTrackByTitle(TITLE);
      await expectAudibleWithin(playbackEvidence, playing, paths[TITLE], 60_000);
      await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 3 });
    });

    await stepLogger.step('The network goes; one press on another song shows Pause and waits', async () => {
      stopWatching = watchPlayer(page, player);
      relay.stall();
      await page.waitForTimeout(1000);
      mark = await playbackEvidence.playbackMark();
      await trackModalActions.playTrackByTitle(OTHER_TITLE);
      for (let waited = 0; waited < 8000; waited += 1000) {
        await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
        await page.waitForTimeout(1000);
      }
    });

    await stepLogger.step('The network returns: the pressed song sounds within 2 s, nothing pressed again', async () => {
      await relay.restore({ revive: false });
      await expectAudibleWithin(playbackEvidence, mark, paths[OTHER_TITLE], AUDIBLE_WITHIN_MS);
      await expect(player.title).toContainText(OTHER_TITLE);
      await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
      const seen = await stopWatching();
      stopWatching = null;
      expect(seen.labels, 'the button stayed Pause all along').toEqual(['Pause']);
      expect(seen.blocked, 'never "Playback unavailable"').toEqual([]);
    });
  } finally {
    await stopWatching?.();
    await relay.restore();
    await globalPlayerActions.pauseToReleasePlaybackClaim();
    relay.close();
  }
});
