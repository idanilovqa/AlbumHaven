import { expect, test } from '../support/baseFixtures.js';
import { createAppearancePreferenceIsolation } from '../helpers/appearancePreferenceIsolation.js';
import { execFileSync, spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { startCpuLoad } from '../helpers/cpuLoad.js';
import { TIMED_FUNCTIONAL_FAILURE_TRACE } from '../../../scripts/playwright-trace-options.cjs';

test.use({ trace: TIMED_FUNCTIONAL_FAILURE_TRACE });

const ARTIST = 'Playback Start Signals';
const ALBUM = 'Length And Repetition';
const TITLE = 'Long Cold Signal';

// Every painted frame for four seconds (through the switch and the new song's first second): the player's
// title and time, whether the title names [title], and the browser's own
// timing of the press inside it (Event Timing: when the pointer went down, when the click's handlers
// ended). Start it, press, then await it.
function samplePressPaint(titleAndTimeLocator, title) {
  // parity-check: allow-read-only-measurement-evaluate -- frame-by-frame timing of the visible title after a press
  return titleAndTimeLocator.evaluateAll(([titleElement, timeElement], expected) => new Promise((resolve) => {
    const frames = [];
    const events = [];
    const started = performance.now();
    const observer = new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        if (['pointerdown', 'mousedown', 'click'].includes(entry.name)) {
          events.push({ name: entry.name, startTime: entry.startTime, processingEnd: entry.processingEnd });
        }
      }
    });
    observer.observe({ type: 'event', durationThreshold: 16 });
    const sample = () => {
      const text = String(titleElement.textContent || '');
      frames.push({ at: performance.now(), title: text, time: String(timeElement.textContent || ''), shows: text.includes(expected) });
      if (performance.now() - started < 4000) {
        requestAnimationFrame(sample);
        return;
      }
      observer.disconnect();
      resolve({ started, frames, events });
    };
    requestAnimationFrame(sample);
  }), title);
}

const displayedSeconds = (text) => {
  const match = String(text || '').match(/^(\d+):(\d{2})/u);
  return match ? Number(match[1]) * 60 + Number(match[2]) : Number.NaN;
};

// Every few milliseconds for [ms]: the player's title and time as shown, whether "Playing in another tab"
// shows, the output's underrun count, and whether non-silent audio of the current stream was rendered since
// the last read. Times are wall-clock, so two browsers' reads compare on one clock. Start it, act, await it.
// With [until] ('sound' or 'elsewhere') it ends [forMs] after the first read that sounded or showed
// "Playing in another tab", so a slow press is still covered without reading on to the song's end.
function sampleOutput(session, ms, { until = '', forMs = 0 } = {}) {
  const player = session.globalPlayerActions.globalPlayer;
  const selectors = { title: player.titleSelector, time: player.timeSelector, elsewhere: player.elsewhereOverlaySelector };
  // parity-check: allow-read-only-measurement-evaluate -- rendered output and visible player read every few milliseconds
  return session.page.evaluate(({ duration, until: mark, forMs: after, selectors: owned }) => new Promise((resolve) => {
    const samples = [];
    const started = performance.now();
    let markedAt = Number.POSITIVE_INFINITY;
    let previous = null;
    // When the output plays what the audio thread rendered: each block of the current song it renders it
    // reports with its audio-clock time, which the context's output timestamp turns into wall-clock time.
    let outputFrom = Number.POSITIVE_INFINITY;
    let outputUntil = Number.NEGATIVE_INFINITY;
    let watched = null;
    const hearOutput = ({ data }) => {
      const context = state.player?.streaming?.context;
      if (data?.type !== 'position' || !Number.isFinite(data.contextTime) || !context?.getOutputTimestamp) return;
      const stamp = context.getOutputTimestamp();
      // A context resuming from a suspension still gives the stamp it had when suspended: it mapped a block
      // played now to 80 s earlier (hosted run 46829136906). Only a stamp taken while this read runs maps.
      if (!(stamp.performanceTime >= started)) return;
      const wallAt = (contextTime) => performance.timeOrigin + stamp.performanceTime
        + (contextTime - stamp.contextTime) * 1000;
      outputFrom = Math.min(outputFrom, wallAt(data.contextTime));
      outputUntil = Math.max(outputUntil, wallAt(data.contextTime + 128 / context.sampleRate));
    };
    const watchOutput = () => {
      const node = state.player?.streaming?.node || null;
      if (node === watched) return;
      watched?.port?.removeEventListener('message', hearOutput);
      node?.port?.addEventListener('message', hearOutput);
      watched = node;
    };
    const read = () => {
      watchOutput();
      const snapshot = typeof getStreamingPlaybackSnapshot === 'function' ? getStreamingPlaybackSnapshot() : null;
      const pcm = snapshot?.diagnostics?.renderedPcmEvidence || null;
      const stream = pcm ? `${pcm.generation}:${pcm.streamId}` : '';
      const nonZero = Number(pcm?.nonZeroSamples || 0);
      const overlay = document.querySelector(owned.elsewhere);
      samples.push({
        at: performance.timeOrigin + performance.now(),
        title: String(document.querySelector(owned.title)?.textContent || ''),
        time: String(document.querySelector(owned.time)?.textContent || ''),
        elsewhere: Boolean(overlay?.checkVisibility?.()),
        underruns: Number(snapshot?.diagnostics?.underruns || 0),
        sounded: Boolean(previous) && nonZero > 0
          && (stream !== previous.stream || nonZero > previous.nonZero),
        outputFrom,
        outputUntil,
      });
      previous = { stream, nonZero };
      const latest = samples.at(-1);
      if (markedAt === Number.POSITIVE_INFINITY && mark && (mark === 'sound' ? latest.sounded : latest.elsewhere)) {
        markedAt = performance.now();
      }
      const now = performance.now();
      if (now - started < duration && now - markedAt < after) {
        setTimeout(read, 4);
        return;
      }
      watched?.port?.removeEventListener('message', hearOutput);
      resolve(samples);
    };
    read();
  }), { duration: ms, until, forMs, selectors });
}

// The browser's own timing of each playback claim request answered within [ms], on the wall clock.
function sampleClaimRequests(page, ms) {
  // parity-check: allow-read-only-measurement-evaluate -- the browser's own timing of its playback claim requests
  return page.evaluate((duration) => new Promise((resolve) => {
    const requests = [];
    const observer = new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        if (entry.initiatorType !== 'fetch' || new URL(entry.name).pathname !== '/playback/state') continue;
        requests.push({ startedAt: performance.timeOrigin + entry.startTime, answeredAt: performance.timeOrigin + entry.responseEnd });
      }
    });
    observer.observe({ type: 'resource' });
    setTimeout(() => {
      observer.disconnect();
      resolve(requests);
    }, duration);
  }), ms);
}

// The holder as last seen before it showed the song playing elsewhere, the last audio it rendered, and the
// taker from its first rendered audio on.
function readHandover(holderSamples, takerSamples, titles) {
  // The place is what the holder showed while it last sounded. In the frames of a switch between its last
  // sound and "Playing in another tab" its time read blank once and 1:00 once (hosted runs 46243466444 and
  // 46249120636); a holder that paused before the press sounded nothing in the window, so its last time shown.
  const readable = holderSamples.filter(({ elsewhere, time }) => !elsewhere && Number.isFinite(displayedSeconds(time)));
  const shown = readable.filter(({ sounded }) => sounded).at(-1) || readable.at(-1);
  const lastSoundAt = holderSamples.filter(({ sounded }) => sounded).at(-1)?.at ?? Number.NEGATIVE_INFINITY;
  const firstSound = takerSamples.findIndex(({ sounded }) => sounded);
  const playing = firstSound < 0 ? [] : takerSamples.slice(firstSound);
  const takerShown = playing.find(({ elsewhere, time }) => !elsewhere && Number.isFinite(displayedSeconds(time)));
  const songOf = (title) => titles.find((candidate) => String(title || '').includes(candidate)) || '';
  return {
    song: songOf(shown?.title),
    seconds: displayedSeconds(shown?.time),
    lastSoundAt,
    // On the output clock: the end of the holder's last block played and the start of the taker's first.
    lastOutputAt: holderSamples.at(-1)?.outputUntil ?? Number.NEGATIVE_INFINITY,
    firstOutputAt: takerSamples.at(-1)?.outputFrom ?? Number.NaN,
    firstSoundAt: playing[0]?.at ?? Number.NaN,
    takerSong: songOf(takerShown?.title),
    takerSeconds: displayedSeconds(takerShown?.time),
    playing,
    // What each showed and when it sounded, relative to the holder's last sound, for a failure's message.
    shownText: (() => {
      const base = Number.isFinite(lastSoundAt) ? lastSoundAt : 0;
      const at = (sample) => Math.round(sample.at - base);
      const holderTail = holderSamples.filter(({ at: when }) => when >= base - 6000 && when <= base + 500);
      const sounding = holderTail.filter(({ sounded }) => sounded);
      return `holder ${JSON.stringify([shown?.title, shown?.time])}; holder sounded from ${sounding.length ? at(sounding[0]) : 'n/a'} ms`
        + ` showing ${JSON.stringify([...new Set(sounding.map(({ time }) => time))].slice(-6))},`
        + ` read every ${JSON.stringify(holderTail.slice(-6).map((sample, index, all) => (index ? Math.round(sample.at - all[index - 1].at) : 0)))} ms`
        + ` before its last sound; taker ${JSON.stringify([takerShown?.title, takerShown?.time])} first sounded at ${playing.length ? at(playing[0]) : 'n/a'} ms;`
        + ` output: holder's last block ended at ${Math.round((holderSamples.at(-1)?.outputUntil ?? Number.NaN) - base)} ms,`
        + ` taker's first began at ${Math.round((takerSamples.at(-1)?.outputFrom ?? Number.NaN) - base)} ms`;
    })(),
  };
}

// The taker's audio from its first frame: no underrun, its time never goes back, and it still sounds at the end.
function expectWithoutGlitch(playing, why) {
  expect(playing.length, `${why}: the taker sounded`).toBeGreaterThan(0);
  expect(playing.at(-1).underruns, `${why}: no underrun once it sounds`).toBe(playing[0].underruns);
  const seconds = playing.map(({ time }) => displayedSeconds(time)).filter(Number.isFinite);
  expect(seconds.filter((value, index) => index > 0 && value < seconds[index - 1]), `${why}: time never goes back`).toEqual([]);
  const lastSecond = playing.filter(({ at }) => at >= playing.at(-1).at - 1000);
  expect(lastSecond.some(({ sounded }) => sounded), `${why}: still sounding a second on`).toBe(true);
}

async function openPlaybackAlbum(session) {
  await session.navigationPanelActions.selectSidebarArtistByName(ARTIST);
  await session.navigationPanelActions.waitForSidebarSelection(ARTIST);
  await session.galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
  await session.trackModalActions.waitForInteractiveSummary();
}

async function readTrackPaths(session, titles) {
  const paths = {};
  for (const title of titles) {
    paths[title] = String(await session.trackModalActions.trackModal.trackRowByTitle(title).getAttribute('data-track-row-path') || '');
    expect(paths[title], `${title} is in the album`).not.toBe('');
  }
  return paths;
}

// The next read a tab without the claim makes of what plays elsewhere comes 10-12 s after its heartbeat's read,
// so what follows within seconds still finds "Playing in another tab" shown. Only the heartbeat's read sets that
// pace: a hand-over the tab is still settling reads again on its next renewal tick, and the socket's
// reachability probe (no client named) reads nothing for the player. Hosted run 49765002076: the tab read again
// within 2 s of the read counted here, after the holder's pause, and the press was a plain Play of the taker's own
// song at its own place (0:11) instead of Play here at the paused one (0:14).
async function afterOwnershipRead(session) {
  await expect.poll(() => (
    // parity-check: allow-read-only-measurement-evaluate -- whether the tab still settles a hand-over
    session.page.evaluate(() => {
      const ownership = getPlaybackOwnershipState();
      return !ownership.handedOver && !ownership.askedToStop;
    })), { timeout: 20_000 }).toBe(true);
  // parity-check: allow-read-only-measurement-evaluate -- the browser's own timing of the tab's next read of who plays
  const read = await session.page.evaluate((timeoutMs) => new Promise((resolve) => {
    const observer = new PerformanceObserver((list) => {
      const reads = list.getEntries().some((entry) => {
        const url = new URL(entry.name);
        return entry.initiatorType === 'fetch' && url.pathname === '/playback/state' && url.searchParams.has('client_id');
      });
      if (!reads) return;
      observer.disconnect();
      resolve(true);
    });
    observer.observe({ type: 'resource' });
    setTimeout(() => {
      observer.disconnect();
      resolve(false);
    }, timeoutMs);
  }), 20_000);
  expect(read, 'the tab read who plays').toBe(true);
}

function recordClaimAnswers(page) {
  const answers = [];
  const record = (response) => {
    if (new URL(response.url()).pathname === '/playback/state' && response.request().method() === 'PUT') {
      answers.push(response.status());
    }
  };
  page.on('response', record);
  return { answers, stop: () => page.off('response', record) };
}

async function expectSilent(session, ms, why) {
  const from = await session.playbackEvidence.playbackMark();
  await session.page.waitForTimeout(ms);
  expect((await session.playbackEvidence.playbackMark()).renderedFrame, why).toBe(from.renderedFrame);
}

// It plays [title] on for four seconds: a late refusal would stop it.
async function expectStillPlaying(session, title) {
  const player = session.globalPlayerActions.globalPlayer;
  for (let read = 0; read < 6; read += 1) {
    await session.page.waitForTimeout(500);
    await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
  }
  const still = await session.playbackEvidence.playbackMark();
  await session.page.waitForTimeout(1000);
  expect((await session.playbackEvidence.playbackMark()).renderedFrame, 'still sounding').toBeGreaterThan(still.renderedFrame);
  await expect(player.title).toContainText(title);
  await expect(player.elsewhereOverlay).toBeHidden();
  await expect(player.blockedStartToast).toHaveCount(0);
}

// One Play here press on [taker], right after [act] on [holder] or, [together], at the same time: the taker
// continues the song and place the holder showed last, starting only after the holder's last audio, once,
// with no underrun; the holder falls silent and shows the song playing elsewhere. Each reads until a few
// seconds after the hand-over shows on it, for up to 20 s: on a loaded machine a press alone took seconds.
async function playHereAndExpectContinuity({ holder, taker, titles, paths, why, act = async () => {}, together = false, settle = async () => {} }) {
  const takerPlayer = taker.globalPlayerActions.globalPlayer;
  await expect(takerPlayer.playButton, `${why}: Play here is offered`).toHaveAttribute('aria-label', 'Play here');
  const mark = await taker.playbackEvidence.playbackMark();
  // Reading on to a fixed 20 s let a 60 s song end under the checks that follow (hosted run 46245514975).
  const holderReads = sampleOutput(holder, 20_000, { until: 'elsewhere', forMs: 4000 });
  const takerReads = sampleOutput(taker, 20_000, { until: 'sound', forMs: 3000 });
  if (together) {
    await Promise.all([act(), takerPlayer.playButton.click()]);
  } else {
    await act();
    await takerPlayer.playButton.click();
  }
  const handover = readHandover(await holderReads, await takerReads, titles);
  await settle();

  expect(handover.song, `${why}: the holder showed a song of the album`).not.toBe('');
  expect(Number.isFinite(handover.firstSoundAt), `${why}: one press sounds here`).toBe(true);
  // Read on the output clock: a page's own reads lag what its audio thread rendered, most in a background
  // tab under load (hosted run 46251283593: a holder tab read every 194 ms).
  expect(Number.isFinite(handover.firstOutputAt), `${why}: the taker's output played (${handover.shownText})`).toBe(true);
  expect(handover.firstOutputAt, `${why}: never both browsers sounding at once (${handover.shownText})`).toBeGreaterThan(handover.lastOutputAt);
  expect(handover.takerSong, `${why}: the song the holder had (${handover.shownText})`).toBe(handover.song);
  expect(handover.takerSeconds, `${why}: at the holder's place (${handover.shownText})`).toBeGreaterThanOrEqual(handover.seconds - 1);
  expect(handover.takerSeconds, `${why}: at the holder's place (${handover.shownText})`).toBeLessThanOrEqual(handover.seconds + 2);
  expectWithoutGlitch(handover.playing, why);
  const evidence = await taker.playbackEvidence.waitForTrackPlaybackEvidence(
    { after: mark, path: paths[handover.song] }, { timeout: 5000 });
  expect(evidence.nonZeroSamples, `${why}: the song itself sounds`).toBeGreaterThan(0);
  const starts = taker.playbackEvidence.eventsSince(mark.eventIndex).filter(({ direction, type, path }) => (
    direction === 'sent' && type === 'open' && path === paths[handover.song]));
  // A stream already opened for the song (as for a song it held or showed before) counts as its one start.
  expect(starts.length, `${why}: never started a second time`).toBeLessThanOrEqual(1);
  await expect(takerPlayer.playButton).toHaveAttribute('aria-label', 'Pause');
  await expect(takerPlayer.elsewhereOverlay).toBeHidden();
  await holder.globalPlayerActions.expectPlayingElsewhereOverlay({ artist: ARTIST, album: ALBUM, title: handover.song });
  await expectSilent(holder, 2000, `${why}: the holder hears nothing more`);
  return handover;
}

// Once "Playing in another tab" shows, Play stays actionable: dimmed, it would not look pressable. Play
// takes playback over (playback.claim.takeover): the other device's song continues here from where
// it was, the other device stops and shows "Playing in another tab".
test('FTC-PLAYBACK-TAKEOVER-001 Play on the playing-elsewhere overlay continues the other device\'s song here at its place and stops the other device', {
  tag: '@area:playback',
}, async ({ playbackOwnershipSessions, stepLogger }) => {
  const [first, second] = playbackOwnershipSessions;
  const appearance = createAppearancePreferenceIsolation(second.page);
  let track;
  let heardAt = 0;
  let idleInk = '';

  try {
    await stepLogger.step('The first device plays a long song well past its start', async () => {
      for (const session of [first, second]) {
        await session.galleryActions.goto();
        await session.galleryActions.waitForGalleryReady();
      }
      // "Playing in another tab" keeps its golden tint: a player palette inked that label but not
      // "Nothing is playing"; the second device uses one.
      await appearance.capture();
      await second.settingsModalAppBarActions.openSettings();
      await second.utilityTabBarActions.openTab('appearance');
      await second.utilityAppearanceActions.waitForReady();
      await second.utilityAppearanceActions.choosePalette('harbor-mint');
      await second.utilityAppearanceActions.save();
      await second.settingsModalAppBarActions.closeSettings();
      expect((await second.utilityAppearanceActions.readAppliedStyleSnapshot()).palette).toBe('harbor-mint');
      const idle = second.globalPlayerActions.globalPlayer.timelineWrap;
      await expect(idle).toHaveAttribute('data-idle-label', 'Nothing is playing');
      // parity-check: allow-read-only-measurement-evaluate -- read the visible idle label's rendered ink (a ::after)
      idleInk = await idle.evaluate((element) => getComputedStyle(element, '::after').color);
      await first.navigationPanelActions.selectSidebarArtistByName(ARTIST);
      await first.navigationPanelActions.waitForSidebarSelection(ARTIST);
      await first.galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
      await first.trackModalActions.waitForInteractiveSummary();
      const row = first.trackModalActions.trackModal.trackRowByTitle(TITLE);
      track = { path: String(await row.getAttribute('data-track-row-path') || '') };
      expect(track.path).not.toBe('');
      const mark = await first.playbackEvidence.playbackMark();
      await first.trackModalActions.playTrackByTitle(TITLE);
      await first.trackModalActions.close();
      const evidence = await first.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: track.path });
      expect(evidence.nonZeroSamples).toBeGreaterThan(0);
      expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
      const player = first.globalPlayerActions.globalPlayer;
      const bounds = await player.timeline.boundingBox();
      await player.timeline.click({ position: { x: bounds.width * 0.3, y: bounds.height / 2 } });
      await first.globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 60 });
    });

    // "Playing in another tab" is slightly golden, like "Nothing is playing", and larger; Play's hover
    // says "Play in this tab instead".
    await stepLogger.step('The second device shows the song under a larger golden status, and hovering Play says it plays here instead', async () => {
      await second.globalPlayerActions.expectPlayingElsewhereOverlay({ artist: ARTIST, album: ALBUM, title: TITLE });
      const secondPlayer = second.globalPlayerActions.globalPlayer;
      const label = secondPlayer.elsewhereOverlay.getByText('Playing in another tab');
      await expect(label).toBeVisible();
      await expect(label).toHaveCSS('color', 'rgb(217, 249, 157)');
      await expect(label, 'the same golden ink as "Nothing is playing" in the same palette').toHaveCSS('color', idleInk);
      // parity-check: allow-read-only-measurement-evaluate -- read the visible status label's rendered font size
      const fontSize = Number.parseFloat(await label.evaluate((element) => getComputedStyle(element).fontSize));
      expect(fontSize, 'larger than the 0.68rem idle label').toBeGreaterThanOrEqual(15);
      await secondPlayer.playButton.hover();
      await expect(secondPlayer.playButton).toHaveAttribute('title', 'Play in this tab instead');
    });

    await stepLogger.step('One Play press continues the song here at about its place; the first device stops', async () => {
      const firstPlayer = first.globalPlayerActions.globalPlayer;
      const secondPlayer = second.globalPlayerActions.globalPlayer;
      const mark = await second.playbackEvidence.playbackMark();
      const heardReadAt = Date.now();
      heardAt = displayedSeconds(await firstPlayer.time.textContent());
      await secondPlayer.playButton.click();

      const evidence = await second.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: track.path });
      await expect(secondPlayer.elsewhereOverlay).toBeHidden();
      let startedAt = Number.NaN;
      await expect.poll(async () => {
        startedAt = displayedSeconds(await secondPlayer.time.textContent());
        return Number.isFinite(startedAt);
      }, { message: 'the player shows its time' }).toBe(true);
      const elapsedSeconds = (Date.now() - heardReadAt) / 1000;
      expect(evidence.nonZeroSamples).toBeGreaterThan(0);
      expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
      // "Within a second or two" of the place, read as whole seconds on both players. Neither song can move
      // faster than the clock, so a faithful continuation shows at most the time between the two reads more,
      // plus 2 s for each time display flooring and lagging its song; and never earlier than 1 s before the
      // place the first device showed when Play was pressed (the place it answered is at or after that).
      stepLogger.note(`first device showed ${heardAt} s, this one ${startedAt} s, ${elapsedSeconds.toFixed(1)} s later`, 1);
      expect(startedAt, 'continues where the first device was, not from the start').toBeGreaterThanOrEqual(heardAt - 1);
      expect(startedAt, 'never ahead of where the song can be').toBeLessThanOrEqual(heardAt + elapsedSeconds + 2);
      expect(startedAt).toBeLessThanOrEqual(heardAt + 15);
      await expect(secondPlayer.playButton).toHaveAttribute('aria-label', 'Pause');
      await expect(secondPlayer.playButton).toHaveAttribute('title', '');
      await expect(secondPlayer.title).toContainText(TITLE);

      // The first device hears nothing more and shows the second device's song as playing elsewhere.
      await first.globalPlayerActions.expectPlayingElsewhereOverlay({ artist: ARTIST, album: ALBUM, title: TITLE });
      const silent = await first.playbackEvidence.playbackMark();
      await first.page.waitForTimeout(3000);
      expect((await first.playbackEvidence.playbackMark()).renderedFrame).toBe(silent.renderedFrame);
    });

    await stepLogger.step('The first device takes it back the same way', async () => {
      const mark = await first.playbackEvidence.playbackMark();
      await first.globalPlayerActions.globalPlayer.playButton.click();
      const evidence = await first.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: track.path });
      expect(evidence.nonZeroSamples).toBeGreaterThan(0);
      expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
      await second.globalPlayerActions.expectPlayingElsewhereOverlay({ artist: ARTIST, album: ALBUM, title: TITLE });
    });
  } finally {
    await appearance.restore();
  }
});

// Closing a browser tab that was playing and pressing Play in another browser right after was refused
// (409, "Playback unavailable", then "Playing in another tab") for 15-30 s: the closed tab's claim
// waited for its reload. Closing a playing tab and playing elsewhere is an ordinary way to switch.
test('FTC-PLAYBACK-TAKEOVER-003 after a playing tab closes, one press on a song in another browser plays it within seconds', {
  tag: ['@area:playback', '@runner-exclusive'],
}, async ({ playbackOwnershipSessions, stepLogger }) => {
  const [first, second] = playbackOwnershipSessions;
  const OTHER_TITLE = 'Medium Cold Signal 07';
  const PLAYS_WITHIN_MS = 5000;
  const paths = {};

  await stepLogger.step('The first browser plays a song; the second has the album open', async () => {
    for (const session of [first, second]) {
      await session.galleryActions.goto();
      await session.galleryActions.waitForGalleryReady();
      await session.navigationPanelActions.selectSidebarArtistByName(ARTIST);
      await session.navigationPanelActions.waitForSidebarSelection(ARTIST);
      await session.galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
      await session.trackModalActions.waitForInteractiveSummary();
    }
    for (const title of [TITLE, OTHER_TITLE]) {
      paths[title] = String(await second.trackModalActions.trackModal.trackRowByTitle(title).getAttribute('data-track-row-path') || '');
      expect(paths[title]).not.toBe('');
    }
    const mark = await first.playbackEvidence.playbackMark();
    await first.trackModalActions.playTrackByTitle(TITLE);
    const evidence = await first.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: paths[TITLE] });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    await first.globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 3 });
  });

  await stepLogger.step('The playing tab closes', async () => {
    const closed = first.page.waitForEvent('close');
    await first.page.close({ runBeforeUnload: true });
    await closed;
  });

  await stepLogger.step('Right after, one press on a song in the second browser plays it within seconds', async () => {
    const player = second.globalPlayerActions.globalPlayer;
    const mark = await second.playbackEvidence.playbackMark();
    const pressedAt = Date.now();
    await second.trackModalActions.playTrackByTitle(OTHER_TITLE);
    const evidence = await second.playbackEvidence.waitForTrackPlaybackEvidence(
      { after: mark, path: paths[OTHER_TITLE] }, { timeout: PLAYS_WITHIN_MS });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
    expect(Date.now() - pressedAt, 'one press plays it within seconds').toBeLessThan(PLAYS_WITHIN_MS);
    await second.trackModalActions.close();
    await expect(player.elsewhereOverlay).toBeHidden();
    await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    await expect(player.title).toContainText(OTHER_TITLE);
    await expect(second.page.getByText('Playback is active in another tab.')).toHaveCount(0);
    await second.globalPlayerActions.pauseToReleasePlaybackClaim();
  });
});

// Seen twice at the same step: after a song played, navigating to another artist
// and pressing Play on a song gave no audio for 30 s; the next song pressed played at once. The page
// load left the playing page's claim waiting for a reload for 15 s, and the press was refused.
test('FTC-PLAYBACK-NAV-001 play, open another artist in a new page load, and one press on a song plays it at once', {
  tag: ['@area:playback', '@runner-exclusive'],
}, async ({ page, galleryActions, globalPlayerActions, navigationPanelActions, playbackEvidence, stepLogger, trackModalActions }) => {
  const OTHER_TITLE = 'Medium Cold Signal 07';
  const OTHER_ARTIST = 'Neal Morse';
  const PLAYS_WITHIN_MS = 5000;
  const openAlbum = async () => {
    await navigationPanelActions.selectSidebarArtistByName(ARTIST);
    await navigationPanelActions.waitForSidebarSelection(ARTIST);
    await galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
    await trackModalActions.waitForInteractiveSummary();
  };
  let otherPath = '';

  await stepLogger.step('A song plays', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await openAlbum();
    const path = String(await trackModalActions.trackModal.trackRowByTitle(TITLE).getAttribute('data-track-row-path') || '');
    otherPath = String(await trackModalActions.trackModal.trackRowByTitle(OTHER_TITLE).getAttribute('data-track-row-path') || '');
    const mark = await playbackEvidence.playbackMark();
    await trackModalActions.playTrackByTitle(TITLE);
    const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    await trackModalActions.close();
    await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 3 });
  });

  await stepLogger.step('Another artist opens in a new page load; then one press on a song plays it at once', async () => {
    const claimAnswers = [];
    const recordClaim = (response) => {
      if (new URL(response.url()).pathname === '/playback/state' && response.request().method() === 'PUT') claimAnswers.push(response.status());
    };
    page.on('response', recordClaim);
    await page.goto(`/?surface=albums&artist=${encodeURIComponent(OTHER_ARTIST)}&gallery_scope=all`);
    await galleryActions.waitForGalleryReady();
    await openAlbum();
    const mark = await playbackEvidence.playbackMark();
    const pressedAt = Date.now();
    await trackModalActions.playTrackByTitle(OTHER_TITLE);
    const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: otherPath }, { timeout: PLAYS_WITHIN_MS });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
    expect(Date.now() - pressedAt, 'the first press plays it').toBeLessThan(PLAYS_WITHIN_MS);
    page.off('response', recordClaim);
    expect(claimAnswers.length, 'the press asked for playback').toBeGreaterThan(0);
    expect(claimAnswers.filter((status) => status !== 200), 'no claim was refused after the page load').toEqual([]);
    await trackModalActions.close();
    const player = globalPlayerActions.globalPlayer;
    await expect(player.title).toContainText(OTHER_TITLE);
    await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    await expect(page.getByText('Playback is active in another tab.')).toHaveCount(0);
    await globalPlayerActions.pauseToReleasePlaybackClaim();
  });
});

// Pressing a new song never shows the playing song's title again before the pressed one's.
test('FTC-PLAYBACK-TITLE-001 pressing another song while one plays never shows the playing song again once the pressed one shows', {
  tag: '@area:playback',
}, async ({ page, galleryActions, globalPlayerActions, navigationPanelActions, playbackEvidence, stepLogger, trackModalActions }) => {
  const OTHER_TITLE = 'Medium Cold Signal 07';
  const player = globalPlayerActions.globalPlayer;
  const paths = {};

  await stepLogger.step('A song plays', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.selectSidebarArtistByName(ARTIST);
    await navigationPanelActions.waitForSidebarSelection(ARTIST);
    await galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
    await trackModalActions.waitForInteractiveSummary();
    for (const title of [TITLE, OTHER_TITLE]) {
      paths[title] = String(await trackModalActions.trackModal.trackRowByTitle(title).getAttribute('data-track-row-path') || '');
    }
    const mark = await playbackEvidence.playbackMark();
    await trackModalActions.playTrackByTitle(TITLE);
    await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: paths[TITLE] });
    // Well into the song, so its running time cannot pass for the pressed song's.
    await globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 8 });
    await expect(player.title).toContainText(TITLE);
  });

  // Every part of the player switches with the title. The time is read right after each title: one
  // redraw sets both.
  await stepLogger.step('Read continuously from the press until the other song has played a second, the title never goes back and the time switches with it', async () => {
    // Title and time are read together in every painted frame: a flicker a listener sees cannot fall
    // between two reads, and neither can be read a frame later than the other.
    const mark = await playbackEvidence.playbackMark();
    const pressPaint = samplePressPaint(player.titleAndTime, OTHER_TITLE);
    await trackModalActions.playTrackByTitle(OTHER_TITLE);
    const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: paths[OTHER_TITLE] });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    await page.waitForTimeout(1000);
    const { frames } = await pressPaint;
    const samples = frames.map(({ title, time }) => ({ title, seconds: displayedSeconds(time) }));
    // The title changes when the pressed song sounds, not at the press.
    expect(frames.find(({ shows }) => shows), 'the pressed title is painted').toBeTruthy();
    expect(samples.length, 'read often enough to see a flicker').toBeGreaterThan(50);
    const firstPressed = samples.findIndex(({ title }) => title.includes(OTHER_TITLE));
    expect(firstPressed, 'the pressed song shows').toBeGreaterThanOrEqual(0);
    expect(samples.slice(firstPressed).filter(({ title }) => !title.includes(OTHER_TITLE)), 'never the playing song again').toEqual([]);
    // From its first frame the pressed song shows its own time, from its start: never the old song's
    // running time (8 s and more) under the new title.
    expect(samples.slice(firstPressed).filter(({ seconds }) => !(seconds < 5)), 'the time switches with the title').toEqual([]);
    await trackModalActions.close();
    await globalPlayerActions.pauseToReleasePlaybackClaim();
  });
});

// A browser that closed without a word (a crash, a killed process) kept its claim,
// and the first press in another browser started the song and stopped it 6 ms later on the refusal.
// A holder that stopped renewing gives way: the press plays, with no stop and no refused claim.
test('FTC-PLAYBACK-TAKEOVER-004 after a playing browser closes without a word, the first press in another browser plays the song and never stops it', {
  tag: '@area:playback',
}, async ({ playbackOwnershipSessions, stepLogger }) => {
  const [first, second] = playbackOwnershipSessions;
  const OTHER_TITLE = 'Medium Cold Signal 07';
  // The server takes a browser that has not renewed for 10 s as gone.
  const SILENT_HOLDER_MS = 11_000;
  const paths = {};
  let closedAt = 0;

  await stepLogger.step('The first browser plays a song; the second has the album open', async () => {
    for (const session of [first, second]) {
      await session.galleryActions.goto();
      await session.galleryActions.waitForGalleryReady();
      await session.navigationPanelActions.selectSidebarArtistByName(ARTIST);
      await session.navigationPanelActions.waitForSidebarSelection(ARTIST);
      await session.galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
      await session.trackModalActions.waitForInteractiveSummary();
    }
    for (const title of [TITLE, OTHER_TITLE]) {
      paths[title] = String(await second.trackModalActions.trackModal.trackRowByTitle(title).getAttribute('data-track-row-path') || '');
    }
    const mark = await first.playbackEvidence.playbackMark();
    await first.trackModalActions.playTrackByTitle(TITLE);
    await first.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: paths[TITLE] });
    await first.globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 3 });
  });

  await stepLogger.step('The first browser closes without a word, as a crash does', async () => {
    await first.page.context().close();
    closedAt = Date.now();
  });

  await stepLogger.step('Once the closed browser has gone silent, one press in the other browser plays the song and keeps playing', async () => {
    const page = second.page;
    const player = second.globalPlayerActions.globalPlayer;
    const refused = [];
    const record = (response) => {
      if (new URL(response.url()).pathname === '/playback/state' && response.request().method() === 'PUT'
          && response.status() !== 200) refused.push(response.status());
    };
    page.on('response', record);
    await page.waitForTimeout(Math.max(0, SILENT_HOLDER_MS - (Date.now() - closedAt)));
    const mark = await second.playbackEvidence.playbackMark();
    await second.trackModalActions.playTrackByTitle(OTHER_TITLE);
    const evidence = await second.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: paths[OTHER_TITLE] }, { timeout: 8000 });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    await second.trackModalActions.close();
    // It keeps playing: a late refusal would stop it.
    for (let read = 0; read < 6; read += 1) {
      await page.waitForTimeout(500);
      await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    }
    const still = await second.playbackEvidence.playbackMark();
    await page.waitForTimeout(1000);
    expect((await second.playbackEvidence.playbackMark()).renderedFrame, 'still sounding').toBeGreaterThan(still.renderedFrame);
    page.off('response', record);
    expect(refused, 'no claim was refused').toEqual([]);
    await expect(player.elsewhereOverlay).toBeHidden();
    await second.globalPlayerActions.pauseToReleasePlaybackClaim();
  });
});

// The same press while the other browser really plays: it never starts and stops; the player shows
// "Playing in another tab" at once, with Play here, and the other browser plays on.
test('FTC-PLAYBACK-TAKEOVER-005 while another browser really plays, a press on a song shows the playing-elsewhere overlay at once and never starts the song here', {
  tag: '@area:playback',
}, async ({ playbackOwnershipSessions, stepLogger }) => {
  const [first, second] = playbackOwnershipSessions;
  const OTHER_TITLE = 'Medium Cold Signal 07';
  const paths = {};

  await stepLogger.step('The first browser plays a song; the second shows it playing elsewhere', async () => {
    for (const session of [first, second]) {
      await session.galleryActions.goto();
      await session.galleryActions.waitForGalleryReady();
      await session.navigationPanelActions.selectSidebarArtistByName(ARTIST);
      await session.navigationPanelActions.waitForSidebarSelection(ARTIST);
      await session.galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
      await session.trackModalActions.waitForInteractiveSummary();
    }
    for (const title of [TITLE, OTHER_TITLE]) {
      paths[title] = String(await second.trackModalActions.trackModal.trackRowByTitle(title).getAttribute('data-track-row-path') || '');
    }
    const mark = await first.playbackEvidence.playbackMark();
    await first.trackModalActions.playTrackByTitle(TITLE);
    await first.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: paths[TITLE] });
    await first.trackModalActions.close();
    await second.trackModalActions.close();
    await second.globalPlayerActions.expectPlayingElsewhereOverlay({ artist: ARTIST, album: ALBUM, title: TITLE });
  });

  await stepLogger.step('One press on another song: the overlay stays with Play here, nothing sounds here, the first browser plays on', async () => {
    const player = second.globalPlayerActions.globalPlayer;
    await second.galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
    await second.trackModalActions.waitForInteractiveSummary();
    const silentFrom = await second.playbackEvidence.playbackMark();
    const firstFrom = await first.playbackEvidence.playbackMark();
    await second.trackModalActions.playTrackByTitle(OTHER_TITLE);
    await second.trackModalActions.close();
    await expect(player.elsewhereOverlay).toBeVisible({ timeout: 2000 });
    await expect(player.playButton).toHaveAttribute('aria-label', 'Play here');
    await second.page.waitForTimeout(3000);
    expect((await second.playbackEvidence.playbackMark()).renderedFrame, 'nothing started here').toBe(silentFrom.renderedFrame);
    expect((await first.playbackEvidence.playbackMark()).renderedFrame, 'the first browser plays on')
      .toBeGreaterThan(firstFrom.renderedFrame);
    await first.globalPlayerActions.pauseToReleasePlaybackClaim();
  });
});

// Owner-approved wording. Play here is the hand-over between browsers: whatever the other browser was doing a
// moment before, the song and place go on here, with no overlap and no glitch, on a loaded machine too.
// Trial branch only, never merged: the same case with the app server one priority step higher, to see whether its slow
// seconds are missing processor time.
function setServerPriority(page, level) {
  const port = Number(new URL(page.url()).port);
  const script = `$p = Get-Process -Id (Get-NetTCPConnection -LocalPort ${port} -State Listen)[0].OwningProcess; `
    + `$p.PriorityClass = '${level}'; $p.Refresh(); "$($p.ProcessName) $($p.PriorityClass) pid=$($p.Id)"`;
  const answer = execFileSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', script], { encoding: 'utf8' });
  process.stderr.write(`[trial] ${new Date().toISOString()} server ${answer.trim()}\n`);
  expect(answer).toContain(level);
  return Number(answer.match(/pid=(\d+)/)[1]);
}
// Who has the processor and who waits for it, read by a process of its own; printed when the load has stopped.
function readThreads(serverPid) {
  const stopFile = path.join(os.tmpdir(), `trial-threads-${process.pid}-${Date.now()}.stop`);
  const reader = spawn('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
    '-File', path.resolve('tests/e2e/helpers/trialThreads.ps1'),
    '-ServerPid', String(serverPid), '-LoadPid', String(process.pid), '-StopFile', stopFile], { windowsHide: true });
  let text = '';
  reader.stdout.on('data', (chunk) => { text += chunk; });
  reader.stderr.on('data', (chunk) => { text += chunk; });
  const closed = new Promise((resolve) => { reader.on('close', resolve); reader.on('error', resolve); });
  return async () => {
    fs.writeFileSync(stopFile, '');
    await closed;
    fs.unlinkSync(stopFile);
    process.stderr.write(text.split(/\r?\n/).filter(Boolean).map((line) => `[trial] threads ${line}\n`).join(''));
  };
}
for (const [id, serverPriority] of [['006', 'Normal'], ['906', 'AboveNormal']]) {
test(`FTC-PLAYBACK-TAKEOVER-${id} Play here continues the exact song and place the other browser was sounding, right after a seek, after next, after previous, during a switch and while paused, under full CPU load, with never both browsers sounding at once and without a glitch`, {
  tag: ['@area:playback', '@runner-exclusive'],
}, async ({ playbackOwnershipSessions, stepLogger }) => {
  test.setTimeout(10 * 60 * 1000);
  const [first, second] = playbackOwnershipSessions;
  // The 300 s song and the 60 s one after it: under the load a step took a minute, and a 60 s song played on
  // since the press before it ended under the checks after a hand-over (hosted run 46822799155).
  const SONG = 'Long Cold Signal';
  const NEXT = 'Eager Neighbour 01';
  const SWITCHED = 'Medium Cold Signal 02';
  const titles = [SONG, NEXT, SWITCHED];
  const SEEK_TO_SECONDS = 30;
  let paths = {};
  let load = null;
  let stopReading = null;
  const handOver = (options) => playHereAndExpectContinuity({ titles, paths, ...options });

  try {
    await stepLogger.step('The first browser plays a song of the album; the second shows it playing elsewhere; full CPU load starts', async () => {
      for (const session of [first, second]) {
        await session.galleryActions.goto();
        await session.galleryActions.waitForGalleryReady();
        await openPlaybackAlbum(session);
      }
      paths = await readTrackPaths(second, titles);
      const mark = await first.playbackEvidence.playbackMark();
      await first.trackModalActions.playTrackByTitle(SONG);
      await first.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: paths[SONG] });
      await first.globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 2 });
      await first.trackModalActions.close();
      await second.trackModalActions.close();
      await second.globalPlayerActions.expectPlayingElsewhereOverlay({ artist: ARTIST, album: ALBUM, title: SONG });
      stopReading = readThreads(setServerPriority(first.page, serverPriority));
      load = await startCpuLoad([first.page, second.page]);
    });

    await stepLogger.step('After next: the song ends and the next one plays; Play here in the second continues the next one at its place', async () => {
      // A plain press near its end: the seek helper's check of the place within 1 s missed it when the press
      // itself took 7.8 s and the song ended meanwhile (hosted runs 46822785683, 46822812691). The title
      // turning to the next song is what this step waits for.
      const timeline = first.globalPlayerActions.globalPlayer.timeline;
      const songSeconds = (await first.globalPlayerActions.globalPlayer.readPlaybackTiming()).duration;
      const bounds = await timeline.boundingBox();
      await timeline.click({ position: { x: bounds.width * ((songSeconds - 4) / songSeconds), y: bounds.height / 2 } });
      const mark = await first.playbackEvidence.playbackMark();
      await expect(first.globalPlayerActions.globalPlayer.title).toContainText(NEXT, { timeout: 30_000 });
      await first.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: paths[NEXT] });
      await first.globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 1 });
      const handover = await handOver({ holder: first, taker: second, why: 'after next' });
      expect(handover.song).toBe(NEXT);
    });

    await stepLogger.step('Right after a seek: Play here in the first, pressed just after the second seeks, continues at the sought place', async () => {
      const timeline = second.globalPlayerActions.globalPlayer.timeline;
      const durationSeconds = (await second.globalPlayerActions.globalPlayer.readPlaybackTiming()).duration;
      expect(durationSeconds).toBeGreaterThan(SEEK_TO_SECONDS + 10);
      const handover = await handOver({
        holder: second,
        taker: first,
        why: 'right after a seek',
        act: async () => {
          const bounds = await timeline.boundingBox();
          await timeline.click({ position: { x: bounds.width * (SEEK_TO_SECONDS / durationSeconds), y: bounds.height / 2 } });
        },
      });
      expect(handover.song).toBe(NEXT);
      expect(handover.takerSeconds, 'the sought place, not where it was before the seek').toBeGreaterThanOrEqual(SEEK_TO_SECONDS - 1);
      expect(handover.takerSeconds).toBeLessThanOrEqual(SEEK_TO_SECONDS + 3);
    });

    await stepLogger.step('After previous: the first presses the song before the playing one; Play here in the second continues it at its place', async () => {
      await first.galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
      await first.trackModalActions.waitForInteractiveSummary();
      const mark = await first.playbackEvidence.playbackMark();
      await first.trackModalActions.playTrackByTitle(SONG);
      await first.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: paths[SONG] });
      await first.globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 1 });
      await first.trackModalActions.close();
      const handover = await handOver({ holder: first, taker: second, why: 'after previous' });
      expect(handover.song).toBe(SONG);
    });

    await stepLogger.step('During a switch: Play here in the first, pressed just after the second presses another song, continues what the second was sounding', async () => {
      await second.galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
      await second.trackModalActions.waitForInteractiveSummary();
      const handover = await handOver({
        holder: second,
        taker: first,
        why: 'during a switch',
        // Pressed together: under load one press after the other let the switch finish first.
        act: () => second.trackModalActions.playTrackByTitle(SWITCHED),
        together: true,
        settle: () => second.trackModalActions.close(),
      });
      expect([SONG, SWITCHED]).toContain(handover.song);
    });

    await stepLogger.step('While paused: the first pauses; Play here in the second continues its song at the paused place', async () => {
      const player = first.globalPlayerActions.globalPlayer;
      // Room to play on after the hand-over: a slow switch step left the 60 s song at 0:57, and it ended
      // under the checks that follow (hosted run 46812405314).
      // A plain press, as the seek helper's 1 s check of the place missed it under the load (hosted run 46831506167).
      const timeline = player.timeline;
      const songSeconds = (await player.readPlaybackTiming()).duration;
      const bounds = await timeline.boundingBox();
      await timeline.click({ position: { x: bounds.width * (10 / songSeconds), y: bounds.height / 2 } });
      await first.globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 10 });
      await afterOwnershipRead(second);
      const handover = await handOver({
        holder: first,
        taker: second,
        why: 'while paused',
        act: async () => {
          await player.playButton.click();
          await expect(player.playButton).toHaveAttribute('aria-label', 'Play');
        },
      });
      expect(handover.song).not.toBe('');
    });
  } finally {
    await load?.stop();
    await stopReading?.();
  }
  await second.globalPlayerActions.pauseToReleasePlaybackClaim();
});
}

// A pause gives the claim back once its listen writes finish; there is no pause hold. A press elsewhere right
// after it plays at once, and the paused browser's own next Play asks the server before it sounds.
test('FTC-PLAYBACK-TAKEOVER-007 right after a browser pauses, one press on a song in another browser plays it at once while the paused one stays silent, and Play after Pause asks the server before it sounds', {
  tag: ['@area:playback', '@runner-exclusive'],
}, async ({ playbackOwnershipSessions, stepLogger }) => {
  const [first, second] = playbackOwnershipSessions;
  const OTHER_TITLE = 'Medium Cold Signal 07';
  const PLAYS_WITHIN_MS = 3000;
  let paths = {};

  await stepLogger.step('The first browser plays a song; the second has the album open', async () => {
    for (const session of [first, second]) {
      await session.galleryActions.goto();
      await session.galleryActions.waitForGalleryReady();
      await openPlaybackAlbum(session);
    }
    paths = await readTrackPaths(second, [TITLE, OTHER_TITLE]);
    const mark = await first.playbackEvidence.playbackMark();
    await first.trackModalActions.playTrackByTitle(TITLE);
    await first.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: paths[TITLE] });
    await first.trackModalActions.close();
    await first.globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 3 });
  });

  await stepLogger.step('The first pauses; right after, one press in the second plays at once; the first stays silent and shows it playing elsewhere', async () => {
    const pausedPlayer = first.globalPlayerActions.globalPlayer;
    const player = second.globalPlayerActions.globalPlayer;
    await pausedPlayer.playButton.click();
    await expect(pausedPlayer.playButton, 'Play shows at once').toHaveAttribute('aria-label', 'Play', { timeout: 1000 });
    const pausedAt = Date.now();
    await first.globalPlayerActions.waitForPlaybackState({ paused: true });
    const claims = recordClaimAnswers(second.page);
    const mark = await second.playbackEvidence.playbackMark();
    const pressedAt = Date.now();
    await second.trackModalActions.playTrackByTitle(OTHER_TITLE);
    const evidence = await second.playbackEvidence.waitForTrackPlaybackEvidence(
      { after: mark, path: paths[OTHER_TITLE] }, { timeout: PLAYS_WITHIN_MS });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    expect(Date.now() - pressedAt, 'one press plays it within 3 s').toBeLessThan(PLAYS_WITHIN_MS);
    expect(pressedAt - pausedAt, 'pressed right after the pause').toBeLessThan(2000);
    await second.trackModalActions.close();
    await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    await expect(player.title).toContainText(OTHER_TITLE);
    await expect(player.elsewhereOverlay).toBeHidden();
    await expect(player.blockedStartToast).toHaveCount(0);
    claims.stop();
    expect(claims.answers.length, 'the press asked for playback').toBeGreaterThan(0);
    expect(claims.answers.filter((status) => status !== 200), 'no claim was refused').toEqual([]);
    await first.globalPlayerActions.expectPlayingElsewhereOverlay({ artist: ARTIST, album: ALBUM, title: OTHER_TITLE });
    await expectSilent(first, 3000, 'the paused browser hears nothing');
  });

  await stepLogger.step('The second pauses; five seconds later its Play asks the server and sounds only after the answer; the first shows it playing elsewhere again', async () => {
    const player = second.globalPlayerActions.globalPlayer;
    await player.playButton.click();
    await expect(player.playButton).toHaveAttribute('aria-label', 'Play', { timeout: 1000 });
    await second.globalPlayerActions.waitForPlaybackState({ paused: true });
    await second.page.waitForTimeout(5000);
    const mark = await second.playbackEvidence.playbackMark();
    const reads = sampleOutput(second, 6000);
    const claimTiming = sampleClaimRequests(second.page, 6000);
    const pressedAt = Date.now();
    await player.playButton.click();
    const firstSound = (await reads).find(({ sounded }) => sounded);
    expect(firstSound, 'Play sounds').toBeTruthy();
    const answered = second.playbackEvidence.eventsSince(mark.eventIndex).filter(({ type, method, pathname }) => (
      type === 'http-response' && method === 'PUT' && pathname === '/playback/state'));
    expect(answered.map(({ status }) => status), 'Play asked the server, which answered').toContain(200);
    const requests = (await claimTiming).filter(({ startedAt }) => startedAt >= pressedAt - 50);
    expect(requests.length, 'a claim request after the press').toBeGreaterThan(0);
    expect(firstSound.at, 'sounds only after the server answered').toBeGreaterThan(Math.min(...requests.map(({ answeredAt }) => answeredAt)));
    await second.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: paths[OTHER_TITLE] });
    await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    await first.globalPlayerActions.expectPlayingElsewhereOverlay({ artist: ARTIST, album: ALBUM, title: OTHER_TITLE });
    await expectSilent(first, 2000, 'the first browser stays silent');
    await second.globalPlayerActions.pauseToReleasePlaybackClaim();
  });
});

// A paused tab has given its claim back, so closing it holds nothing.
test('FTC-PLAYBACK-TAKEOVER-008 a paused tab that closes holds nothing: one press in another browser right after plays within 2 s', {
  tag: ['@area:playback', '@runner-exclusive'],
}, async ({ playbackOwnershipSessions, stepLogger }) => {
  const [first, second] = playbackOwnershipSessions;
  const OTHER_TITLE = 'Medium Cold Signal 07';
  const PLAYS_WITHIN_MS = 2000;
  let paths = {};
  let pausedAt = 0;

  await stepLogger.step('The first browser plays a song; the second has the album open', async () => {
    for (const session of [first, second]) {
      await session.galleryActions.goto();
      await session.galleryActions.waitForGalleryReady();
      await openPlaybackAlbum(session);
    }
    paths = await readTrackPaths(second, [TITLE, OTHER_TITLE]);
    const mark = await first.playbackEvidence.playbackMark();
    await first.trackModalActions.playTrackByTitle(TITLE);
    await first.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: paths[TITLE] });
    await first.trackModalActions.close();
    await first.globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 3 });
  });

  await stepLogger.step('The first pauses and its tab closes right after', async () => {
    const player = first.globalPlayerActions.globalPlayer;
    await player.playButton.click();
    await expect(player.playButton).toHaveAttribute('aria-label', 'Play', { timeout: 1000 });
    pausedAt = Date.now();
    const closed = first.page.waitForEvent('close');
    await first.page.close({ runBeforeUnload: true });
    await closed;
  });

  await stepLogger.step('One press in the second plays within 2 s and keeps playing', async () => {
    const { page } = second;
    const player = second.globalPlayerActions.globalPlayer;
    const claims = recordClaimAnswers(page);
    const mark = await second.playbackEvidence.playbackMark();
    const pressedAt = Date.now();
    await second.trackModalActions.playTrackByTitle(OTHER_TITLE);
    const evidence = await second.playbackEvidence.waitForTrackPlaybackEvidence(
      { after: mark, path: paths[OTHER_TITLE] }, { timeout: PLAYS_WITHIN_MS });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    expect(Date.now() - pressedAt, 'one press plays it within 2 s').toBeLessThan(PLAYS_WITHIN_MS);
    expect(pressedAt - pausedAt, 'pressed right after the pause').toBeLessThan(3000);
    await second.trackModalActions.close();
    await expectStillPlaying(second, OTHER_TITLE);
    claims.stop();
    expect(claims.answers.filter((status) => status !== 200), 'no claim was refused').toEqual([]);
    await second.globalPlayerActions.pauseToReleasePlaybackClaim();
  });
});

// A real crash: the playing browser's process is killed, with no page event or beacon, just after its claim
// was renewed. A holder with no socket is gone once its claim was last granted 3 s ago (the server's socket
// grace for a client that has just claimed); before that a press is refused, never started and stopped.
test('FTC-PLAYBACK-TAKEOVER-009 after a playing browser\'s process is killed, a press elsewhere while its claim was granted under 3 s ago sounds nothing and shows it playing elsewhere, and one press once that grant is 3 s old plays at once and never stops', {
  tag: ['@area:playback', '@runner-exclusive'],
}, async ({ crashablePlaybackSession, page, galleryActions, globalPlayerActions, navigationPanelActions, playbackEvidence, stepLogger, trackModalActions }) => {
  const crashing = crashablePlaybackSession;
  const second = { page, galleryActions, globalPlayerActions, navigationPanelActions, playbackEvidence, trackModalActions };
  const OTHER_TITLE = 'Medium Cold Signal 07';
  const PLAYS_WITHIN_MS = 5000;
  // SOCKET_GRACE_SECONDS in playback_claims_postgres.py.
  const GRANT_GRACE_MS = 3000;
  let paths = {};
  let renewedAt = 0;

  await stepLogger.step('A browser in a process of its own plays a song; the other shows it playing elsewhere and opens the album', async () => {
    await crashing.galleryActions.goto();
    await crashing.galleryActions.waitForGalleryReady();
    await openPlaybackAlbum(crashing);
    paths = await readTrackPaths(crashing, [TITLE, OTHER_TITLE]);
    const mark = await crashing.playbackEvidence.playbackMark();
    await crashing.trackModalActions.playTrackByTitle(TITLE);
    await crashing.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: paths[TITLE] });
    await crashing.trackModalActions.close();
    await crashing.globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 3 });
    await second.galleryActions.goto();
    await second.galleryActions.waitForGalleryReady();
    await second.globalPlayerActions.expectPlayingElsewhereOverlay({ artist: ARTIST, album: ALBUM, title: TITLE });
    await openPlaybackAlbum(second);
  });

  await stepLogger.step('Its process is killed right after its claim was renewed', async () => {
    const renewed = await crashing.page.waitForResponse((response) => (
      response.request().method() === 'PUT' && new URL(response.url()).pathname === '/playback/state'), { timeout: 15_000 });
    renewedAt = Date.now();
    expect(renewed.ok()).toBe(true);
    await crashing.crash();
  });

  await stepLogger.step('A press while the claim was granted under 3 s ago sounds nothing and shows the song playing elsewhere', async () => {
    const player = second.globalPlayerActions.globalPlayer;
    const claims = recordClaimAnswers(page);
    const silentFrom = await second.playbackEvidence.playbackMark();
    await second.trackModalActions.playTrackByTitle(OTHER_TITLE);
    const pressedAt = Date.now();
    await expect.poll(() => claims.answers, { timeout: 5000 }).toEqual([409]);
    expect(pressedAt - renewedAt, 'pressed inside the 3 s after the grant').toBeLessThan(2000);
    await expect(player.blockedStartToast).toBeVisible();
    await second.trackModalActions.close();
    await second.globalPlayerActions.expectPlayingElsewhereOverlay({ artist: ARTIST, album: ALBUM, title: TITLE });
    expect((await second.playbackEvidence.playbackMark()).renderedFrame, 'nothing started here').toBe(silentFrom.renderedFrame);
    claims.stop();
  });

  await stepLogger.step('Once the grant is 3 s old, one press plays the song at once and keeps playing', async () => {
    await second.galleryActions.clickAlbumDetailsByArtistAndAlbum(ARTIST, ALBUM);
    await second.trackModalActions.waitForInteractiveSummary();
    await page.waitForTimeout(Math.max(0, GRANT_GRACE_MS + 500 - (Date.now() - renewedAt)));
    const claims = recordClaimAnswers(page);
    const mark = await second.playbackEvidence.playbackMark();
    const pressedAt = Date.now();
    await second.trackModalActions.playTrackByTitle(OTHER_TITLE);
    const evidence = await second.playbackEvidence.waitForTrackPlaybackEvidence(
      { after: mark, path: paths[OTHER_TITLE] }, { timeout: PLAYS_WITHIN_MS });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    expect(Date.now() - pressedAt, 'one press plays it at once').toBeLessThan(PLAYS_WITHIN_MS);
    await second.trackModalActions.close();
    await expectStillPlaying(second, OTHER_TITLE);
    claims.stop();
    expect(claims.answers.length, 'the press asked for playback').toBeGreaterThan(0);
    expect(claims.answers.filter((status) => status !== 200), 'no claim was refused').toEqual([]);
  });
});

// Two tabs of one browser hand playback over as two browsers do, and a reload of the playing tab continues
// its song there.
test('FTC-PLAYBACK-TAKEOVER-010 in two tabs of one browser, Play here continues the other tab\'s song at its place, the other tab falls silent, and a reload of the playing tab continues the song', {
  tag: '@area:playback',
}, async ({ playbackOwnershipSessions, stepLogger }) => {
  const [first, otherBrowser] = playbackOwnershipSessions;
  const titles = [TITLE];
  let paths = {};
  let tab = null;
  let continuedAt = 0;

  await stepLogger.step('The first tab plays a long song well past its start; a second tab of the same browser shows it playing elsewhere', async () => {
    await first.galleryActions.goto();
    await first.galleryActions.waitForGalleryReady();
    await openPlaybackAlbum(first);
    paths = await readTrackPaths(first, titles);
    const mark = await first.playbackEvidence.playbackMark();
    await first.trackModalActions.playTrackByTitle(TITLE);
    await first.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: paths[TITLE] });
    await first.trackModalActions.close();
    const timeline = first.globalPlayerActions.globalPlayer.timeline;
    const bounds = await timeline.boundingBox();
    await timeline.click({ position: { x: bounds.width * 0.2, y: bounds.height / 2 } });
    await first.globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 55 });
    tab = await first.openTab();
    await tab.galleryActions.goto();
    await tab.galleryActions.waitForGalleryReady();
    await tab.globalPlayerActions.expectPlayingElsewhereOverlay({ artist: ARTIST, album: ALBUM, title: TITLE });
  });

  await stepLogger.step('Play here in the second tab continues the song at its place; the first tab falls silent and shows it playing elsewhere, as does another browser', async () => {
    const handover = await playHereAndExpectContinuity({ holder: first, taker: tab, titles, paths, why: 'in a second tab' });
    continuedAt = handover.takerSeconds;
    expect(continuedAt, 'well past the start').toBeGreaterThanOrEqual(54);
    await otherBrowser.galleryActions.goto();
    await otherBrowser.galleryActions.waitForGalleryReady();
    await otherBrowser.globalPlayerActions.expectPlayingElsewhereOverlay({ artist: ARTIST, album: ALBUM, title: TITLE });
  });

  // Whether a reloaded page may sound by itself is the browser's autoplay rule: where it may not, one Play
  // continues the song (FTC-PLAYER-015 covers a browser that allows it).
  await stepLogger.step('The playing tab reloads and continues the song there; the first tab still shows it playing elsewhere', async () => {
    const player = tab.globalPlayerActions.globalPlayer;
    const before = tab.playbackEvidence.eventMark();
    const claims = recordClaimAnswers(tab.page);
    await tab.globalPlayerActions.reloadAndWaitForRestoredTrack({ path: paths[TITLE], trackTitle: TITLE });
    const evidence = await tab.playbackEvidence.waitForTrackPlaybackEvidence(
      { after: { eventIndex: before }, path: paths[TITLE] }, { timeout: 15_000 });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    claims.stop();
    expect(claims.answers.filter((status) => status !== 200), 'the reloaded tab keeps playback').toEqual([]);
    await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    await expect(player.title).toContainText(TITLE);
    await expect(player.elsewhereOverlay).toBeHidden();
    expect(displayedSeconds(await player.time.textContent()), 'continues, not from the start').toBeGreaterThanOrEqual(continuedAt);
    await first.globalPlayerActions.expectPlayingElsewhereOverlay({ artist: ARTIST, album: ALBUM, title: TITLE });
    await expectSilent(first, 2000, 'the first tab stays silent');
    await tab.globalPlayerActions.pauseToReleasePlaybackClaim();
  });
});

// Play here never starts a song at or after its end, where it would start and end at once: a song the other
// browser played to its end starts from 0:00, and a closed browser's song, whose time since it was last heard
// would put it past its end, goes on where it was last heard.
test('FTC-PLAYBACK-TAKEOVER-011 Play here on a song the other browser played to its end starts it from 0:00, and on a song whose closed browser would be past its end continues where it was last heard', {
  tag: '@area:playback',
}, async ({ playbackOwnershipSessions, stepLogger }) => {
  const [first, second] = playbackOwnershipSessions;
  // The album's last song: at its end nothing follows.
  const LAST = 'Eager Neighbour 09';
  const LAST_HEARD_SECONDS = 56;
  let paths = {};

  await stepLogger.step('The first browser plays the album\'s last song to its end; the second shows it playing elsewhere', async () => {
    for (const session of [first, second]) {
      await session.galleryActions.goto();
      await session.galleryActions.waitForGalleryReady();
    }
    await openPlaybackAlbum(first);
    paths = await readTrackPaths(first, [LAST]);
    const mark = await first.playbackEvidence.playbackMark();
    await first.trackModalActions.playTrackByTitle(LAST);
    await first.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: paths[LAST] });
    await first.trackModalActions.close();
    await second.globalPlayerActions.expectPlayingElsewhereOverlay({ artist: ARTIST, album: ALBUM, title: LAST });
    await first.globalPlayerActions.seekToSeconds(55);
    const player = first.globalPlayerActions.globalPlayer;
    await expect(player.playButton, 'the song ended').toHaveAttribute('aria-label', 'Play', { timeout: 15_000 });
    expect(displayedSeconds(await player.time.textContent()), 'at its end').toBeGreaterThanOrEqual(59);
  });

  await stepLogger.step('Right after, Play here in the second starts the song from 0:00 and plays it', async () => {
    const player = second.globalPlayerActions.globalPlayer;
    await expect(player.playButton).toHaveAttribute('aria-label', 'Play here');
    const mark = await second.playbackEvidence.playbackMark();
    const reads = sampleOutput(second, 6000);
    await player.playButton.click();
    const handover = readHandover([], await reads, [LAST]);
    expect(handover.takerSong, 'the song the first browser played').toBe(LAST);
    expect(handover.takerSeconds, 'from 0:00, never at its end').toBeLessThanOrEqual(1);
    await second.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: paths[LAST] });
    await second.globalPlayerActions.waitForPlaybackState({ paused: false, minimumCurrentTime: 3 });
    await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    await first.globalPlayerActions.expectPlayingElsewhereOverlay({ artist: ARTIST, album: ALBUM, title: LAST });
  });

  await stepLogger.step('The second seeks near the end and its tab closes; when the song would be past its end, Play here in the first continues it where it was last heard', async () => {
    const player = first.globalPlayerActions.globalPlayer;
    await afterOwnershipRead(first);
    await second.globalPlayerActions.seekToSeconds(LAST_HEARD_SECONDS);
    const closed = second.page.waitForEvent('close');
    await second.page.close({ runBeforeUnload: true });
    await closed;
    // Five seconds on, the time since it was last heard puts the 60 s song past its end.
    await first.page.waitForTimeout(5000);
    const mark = await first.playbackEvidence.playbackMark();
    const reads = sampleOutput(first, 4000);
    await expect(player.playButton).toHaveAttribute('aria-label', 'Play here');
    await player.playButton.click();
    const handover = readHandover([], await reads, [LAST]);
    expect(handover.takerSong).toBe(LAST);
    expect(handover.takerSeconds, 'where it was last heard').toBeGreaterThanOrEqual(LAST_HEARD_SECONDS - 1);
    expect(handover.takerSeconds, 'not where the time since would put it, nor its end').toBeLessThanOrEqual(LAST_HEARD_SECONDS + 1);
    const evidence = await first.playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: paths[LAST] });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
  });
});
