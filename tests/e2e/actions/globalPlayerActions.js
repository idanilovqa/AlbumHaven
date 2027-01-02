import { expect } from '../helpers/clockExpect.js';
import { pageHoldsPlaybackClaim } from '../helpers/gaplessPlaybackHelpers.js';

function parseDisplayedPlayerTime(label) {
  const currentLabel = String(label || '').split('/')[0].trim();
  const parts = currentLabel.split(':').map((value) => Number(value));
  if (!parts.length || parts.some((value) => !Number.isFinite(value) || value < 0)) {
    return Number.NaN;
  }
  return parts.reduce((total, value) => (total * 60) + value, 0);
}

export class GlobalPlayerActions {
  constructor(globalPlayer) {
    this.globalPlayer = globalPlayer;
  }

  async installLoopEditExpiryClock() {
    await this.globalPlayer.page.clock.install({ time: Date.now() });
    await this.globalPlayer.appKeyboardSurface.focus();
  }

  async advanceLoopEditExpiryClock(milliseconds) {
    await this.globalPlayer.page.clock.fastForward(milliseconds);
  }

  async pauseLoopEditExpiryClockBeforeRenewal() {
    // This setup advance precedes the native drag that starts the measured lease.
    // Freeze driver/geometry overhead out of the unchanged 299000/1000ms checks.
    const currentTime = await this.globalPlayer.readWallClockTimeMs();
    await this.globalPlayer.page.clock.pauseAt(currentTime + 1000);
    return this.expectLoopEditorActive();
  }

  async resumeLoopEditExpiryClock() {
    await this.globalPlayer.page.clock.resume();
  }

  async elapseLoopEditExpiryClockWithoutTimers(milliseconds) {
    const currentTime = await this.globalPlayer.readWallClockTimeMs();
    await this.globalPlayer.page.clock.setSystemTime(currentTime + milliseconds);
  }

  async reactivateAfterBackgrounding() {
    const backgroundPage = await this.globalPlayer.page.context().newPage();
    try {
      await backgroundPage.bringToFront();
      await this.globalPlayer.page.bringToFront();
      await this.globalPlayer.appKeyboardSurface.click({ position: { x: 1, y: 1 } });
    } finally {
      await backgroundPage.close();
    }
  }

  async waitForCurrentTrack(expected, options = {}) {
    await this.globalPlayer.waitForPageCondition((selectors) => {
      if (typeof state === 'undefined') return false;
      const current = state.player?.current || null;
      if (!current) return false;
      if (selectors.path && String(current.path || '') !== selectors.path) return false;
      if (selectors.trackTitle && String(current.title || '') !== selectors.trackTitle) return false;
      const visibleTitle = (document.querySelector(selectors.titleSelector)?.textContent || '').trim();
      if (selectors.visibleTitle && visibleTitle !== selectors.visibleTitle) return false;
      return true;
    }, {
      timeout: options.timeout || 60000,
    }, {
      path: String(expected.path || ''),
      trackTitle: String(expected.trackTitle || ''),
      visibleTitle: String(expected.visibleTitle || ''),
      titleSelector: this.globalPlayer.titleSelector,
    });
  }

  async expectVisiblePlayer(options = {}) {
    await expect(this.globalPlayer.player).toBeVisible({
      timeout: options.timeout || 60000,
    });
  }

  // One click on the docked player's heart: the save the app sends is accepted and the heart keeps its new tier.
  async clickCompactLove(expectedTier) {
    const { page, compactPlayer } = this.globalPlayer;
    const saved = page.waitForResponse((response) => new URL(response.url()).pathname === '/track-preferences'
      && response.request().method() === 'POST');
    await compactPlayer.loveButton.click();
    expect((await saved).ok()).toBe(true);
    await expect(compactPlayer.loveButton).toHaveAttribute('data-love-tier', expectedTier);
  }

  async collapsePlayer(expectedStyle, options = {}) {
    await expect(this.globalPlayer.collapse.root).toBeVisible({ timeout: options.timeout || 60000 });
    await this.globalPlayer.collapse.root.click();
    await expect(this.globalPlayer.player).toHaveClass(/\bis-compact\b/, { timeout: options.timeout || 60000 });
    await expect(this.globalPlayer.compactPlayer.root).toHaveAttribute('aria-hidden', 'false');
    const presentation = options.presentation || expectedStyle;
    await expect(this.globalPlayer.player).toHaveAttribute('data-compact-presentation', presentation);
    if (expectedStyle === 'floating') {
      await expect(this.globalPlayer.player).toHaveCSS('width', '96px', { timeout: options.timeout || 60000 });
      await expect(this.globalPlayer.player).toHaveCSS('height', '96px', { timeout: options.timeout || 60000 });
    } else if (expectedStyle === 'docked') {
      const height = presentation === 'rail_play' || presentation === 'rail_artbox' ? '100px' : '72px';
      await expect(this.globalPlayer.player).toHaveCSS('height', height, { timeout: options.timeout || 60000 });
    }
    const checkpoint = await this.globalPlayer.readViewCheckpoint();
    expect(checkpoint.mode).toBe('compact');
    expect(checkpoint.style).toBe(expectedStyle);
    return checkpoint;
  }

  async expandPlayer(options = {}) {
    const presentation = await this.globalPlayer.player.getAttribute('data-compact-presentation');
    if (presentation === 'floating') {
      await expect(this.globalPlayer.compactPlayer.expand.root).toBeVisible({ timeout: options.timeout || 60000 });
      await this.globalPlayer.compactPlayer.expand.root.click();
    } else {
      if (presentation === 'rail_play') await this.globalPlayer.compactPlayer.controls.playPauseButton.hover();
      await expect(this.globalPlayer.compactPlayer.coverButton).toBeVisible({ timeout: options.timeout || 60000 });
      await expect(this.globalPlayer.compactPlayer.coverButton).toHaveCSS('opacity', '1');
      await this.globalPlayer.compactPlayer.coverButton.click();
    }
    await expect(this.globalPlayer.player).not.toHaveClass(/\bis-compact\b/, { timeout: options.timeout || 60000 });
    await expect(this.globalPlayer.expandedShell).toHaveAttribute('aria-hidden', 'false');
    const checkpoint = await this.globalPlayer.readViewCheckpoint();
    expect(checkpoint.mode).toBe('expanded');
    return checkpoint;
  }

  async readViewCheckpoint() {
    return this.globalPlayer.readViewCheckpoint();
  }

  async expectExpandedGeometry(mode) {
    const normalized = mode === 'waveform' ? 'waveform' : 'regular';
    await expect(this.globalPlayer.player).toHaveAttribute(
      'data-player-seekbar-presentation',
      normalized,
    );
    const expected = normalized === 'waveform'
      ? { height: 100, centerline: 57, metadataTop: 7, timestampTop: 8, timelineHeight: 56 }
      : { height: 76, centerline: 39, metadataTop: 10, timestampTop: 11, timelineHeight: 48 };
    await expect(this.globalPlayer.player).toHaveCSS('height', `${expected.height}px`);
    // Regular mode folds the retained canvas to preserve the mode-transition animation.
    // Verify its painted/interactive state, not DOM removal or a null bounding box.
    await expect(this.globalPlayer.waveformCanvas).toHaveCSS('opacity', normalized === 'waveform' ? '1' : '0');
    await expect(this.globalPlayer.waveformCanvas).toHaveCSS('pointer-events', 'none');
    const checkpoint = await this.globalPlayer.readExpandedGeometryCheckpoint();
    const centerY = (bounds) => bounds.y + (bounds.height / 2);
    const expectedCenterY = checkpoint.player.y + expected.centerline;

    expect(checkpoint.presentation).toBe(normalized);
    expect(Math.abs(checkpoint.player.height - expected.height)).toBeLessThanOrEqual(0.25);
    for (const [name, bounds] of [
      ['collapse', checkpoint.collapse],
      ['cover', checkpoint.cover],
      ['play', checkpoint.play],
      ['timeline', checkpoint.timeline],
    ]) {
      expect.soft(Math.abs(centerY(bounds) - expectedCenterY), `${name} centerline offset`)
        .toBeLessThanOrEqual(1);
    }
    expect(Math.abs(checkpoint.metadata.y - (checkpoint.player.y + expected.metadataTop)))
      .toBeLessThanOrEqual(1);
    expect(Math.abs(checkpoint.timestamp.y - (checkpoint.player.y + expected.timestampTop)))
      .toBeLessThanOrEqual(1);
    expect(Math.abs(checkpoint.timeline.height - expected.timelineHeight)).toBeLessThanOrEqual(0.25);

    if (normalized === 'waveform') {
      expect(checkpoint.waveform).not.toBeNull();
      expect(Math.abs(centerY(checkpoint.waveform) - expectedCenterY)).toBeLessThanOrEqual(1);
      expect(Math.abs(checkpoint.metadata.x - (checkpoint.player.x + checkpoint.paddingLeft)))
        .toBeLessThanOrEqual(1);
    } else {
      expect(checkpoint.waveform).not.toBeNull();
      expect(Math.abs(checkpoint.metadata.x - checkpoint.timeline.x)).toBeLessThanOrEqual(1);
      const bottomGap = (checkpoint.player.y + checkpoint.player.height)
        - (checkpoint.timeline.y + checkpoint.timeline.height);
      expect(Math.abs(bottomGap - 13)).toBeLessThanOrEqual(1);
    }
    return checkpoint;
  }

  async dragFloatingPlayerTo(viewportEdge = 'top-right') {
    const before = await this.globalPlayer.readViewCheckpoint();
    const cover = before.cover;
    const viewport = this.globalPlayer.page.viewportSize();
    if (!cover || !viewport) throw new Error('Floating player geometry is unavailable for dragging.');
    const startX = cover.x + (cover.width / 2);
    const startY = cover.y + (cover.height / 2);
    const target = viewportEdge === 'top-right'
      ? { x: viewport.width + 200, y: -200 }
      : { x: -200, y: viewport.height + 200 };
    await this.globalPlayer.page.mouse.move(startX, startY);
    await this.globalPlayer.page.mouse.down();
    await this.globalPlayer.page.mouse.move(target.x, target.y, { steps: 8 });
    await this.globalPlayer.page.mouse.up();
    return { before, after: await this.globalPlayer.readViewCheckpoint(), viewport };
  }

  async expectForegroundPlayerAndToggle(surfaceName, expectedState, options = {}) {
    const surface = this.globalPlayer.foregroundSurface(surfaceName);
    await expect(surface).toBeVisible({ timeout: options.timeout || 60000 });
    await this.expectVisiblePlayer(options);

    const checkpoint = await this.globalPlayer.readForegroundLaneCheckpoint(surfaceName);
    expect(Math.abs(checkpoint.player.bottom - checkpoint.viewport.height)).toBeLessThanOrEqual(1);
    expect(checkpoint.player.height).toBeGreaterThan(0);
    expect(checkpoint.surface.height).toBeGreaterThan(0);
    expect(checkpoint.surface.bottom).toBeLessThanOrEqual(checkpoint.player.top + 1);

    await this.globalPlayer.playButton.click({ trial: true });
    await this.globalPlayer.playButton.click();
    await this.waitForPlaybackState(expectedState, options);
    await expect(surface).toBeVisible({ timeout: options.timeout || 60000 });
    return checkpoint;
  }

  async waitForPlaybackState(expectedState, options = {}) {
    await this.globalPlayer.waitForPageCondition((expected) => {
      if (typeof getPlayerPlaybackSnapshot !== 'function') return false;
      const playback = getPlayerPlaybackSnapshot();
      const currentTime = Number(playback.currentTime) || 0;
      if (expected.paused === false && playback.paused) return false;
      if (expected.paused === true && !playback.paused) return false;
      if (Number.isFinite(expected.minimumCurrentTime) && currentTime < expected.minimumCurrentTime) return false;
      return true;
    }, {
      timeout: options.timeout || 60000,
    }, {
      paused: expectedState.paused,
      minimumCurrentTime: Number(expectedState.minimumCurrentTime),
    });
  }

  async readCurrentPlaybackSummary() {
    return this.globalPlayer.readPlaybackSummary();
  }

  // After a play or pause, the player repaints its control from the playback
  // snapshot asynchronously; wait for the visible summary to settle on `expected`.
  async expectSettledPlaybackSummary(expected, options = {}) {
    await expect.poll(() => this.readCurrentPlaybackSummary(), { timeout: options.timeout || 10000 }).toEqual(expected);
  }

  /**
   * Mockup playback-elsewhere-status v003: "Playing in another tab" centred over
   * the whole dimmed player, the other device's song still there underneath, and Play lifted above
   * the dimming, enabled and pressable.
   */
  async expectPlayingElsewhereOverlay({ artist, album, title }) {
    const player = this.globalPlayer;
    await expect(player.elsewhereOverlay).toBeVisible();
    await expect(player.elsewhereOverlay).toHaveText('Playing in another tab');
    await expect(player.time).toBeHidden();
    await expect(player.title).toContainText(artist);
    await expect(player.title).toContainText(title);
    await expect(player.albumLink).toHaveText(album);
    await expect(player.timeline).toBeDisabled();
    await expect(player.timelineWrap).not.toHaveClass(/\bis-idle\b/u);
    expect(['none', 'normal']).toContain(await player.readIdleOverlayContent());
    await expect(player.playButton).toBeEnabled();
    await expect(player.playButton).toHaveAttribute('aria-label', 'Play here');
    await expect(player.playButton).toHaveCSS('opacity', '1');
    await expect(player.playButton).toHaveCSS('cursor', 'pointer');
    const geometry = await player.readElsewhereOverlayGeometry();
    expect(geometry.labelText).toBe('Playing in another tab');
    for (const side of ['left', 'right', 'top', 'bottom']) {
      expect(Math.abs(geometry.overlay[side] - geometry.player[side]), `overlay ${side} edge`).toBeLessThanOrEqual(1);
    }
    const centre = edges => [(edges.left + edges.right) / 2, (edges.top + edges.bottom) / 2];
    const [labelX, labelY] = centre(geometry.label);
    const [playerX, playerY] = centre(geometry.player);
    expect(Math.abs(labelX - playerX), 'label centred across the player').toBeLessThanOrEqual(2);
    expect(Math.abs(labelY - playerY), 'label centred down the player').toBeLessThanOrEqual(2);
    expect(geometry.overlayBackground).toContain('radial-gradient');
    expect(geometry.playReceivesPress, 'Play sits above the dimming').toBe(true);
    expect(geometry.titleCoveredByOverlay, 'the rest of the player is dimmed under the overlay').toBe(true);
  }

  /**
   * Owner 2026-12-09: a song whose file was removed. The player's own message (the overlay label that also
   * says "Playing in another tab") reads "Playback unavailable for this track" over the song, no waveform box
   * or time shows, Play is disabled, and no playback toast stands in for the message.
   */
  async expectUnplayableTrackMessage({ title }) {
    const player = this.globalPlayer;
    await expect(player.elsewhereOverlay).toBeVisible();
    await expect(player.elsewhereOverlay).toHaveText('Playback unavailable for this track');
    await expect(player.title).toContainText(title);
    await expect(player.timelineWrap).toBeHidden();
    await expect(player.waveformCanvas).toBeHidden();
    await expect(player.time).toBeHidden();
    await expect(player.playButton).toBeVisible();
    await expect(player.playButton).toBeDisabled();
    await expect(player.playButton).toHaveCSS('opacity', '0.38');
    await expect(player.playbackErrorToasts).toHaveCount(0);
  }

  /** A playable song after an unplayable one: its waveform box shows again and Play is enabled. */
  async expectPlayableTrackRestored({ path, title }) {
    const player = this.globalPlayer;
    await this.waitForCurrentTrack({ path, trackTitle: title });
    await expect(player.elsewhereOverlay).toBeHidden();
    await expect(player.title).toContainText(title);
    await expect(player.timelineWrap).toBeVisible();
    await expect(player.waveformCanvas).toBeVisible({ timeout: 30000 });
    await expect(player.playButton).toBeEnabled();
    await expect(player.playbackErrorToasts).toHaveCount(0);
  }

  async pauseAndReadListenCheckpoint() {
    const player = this.globalPlayer;
    await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    const checkpointResponse = player.page.waitForResponse(response => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/playback/session/complete'
      && response.request().postDataJSON()?.finalized === true
      && response.request().postDataJSON()?.completion_reason === 'paused'
    ));
    const releasedResponse = player.page.waitForResponse(response => (
      response.request().method() === 'DELETE' && new URL(response.url()).pathname === '/playback/state'
    ));
    await player.playButton.click();
    const [checkpoint, released] = await Promise.all([checkpointResponse, releasedResponse]);
    expect(checkpoint.ok()).toBe(true);
    expect(released.ok()).toBe(true);
    const result = await checkpoint.json();
    expect(result.entry.finalized).toBe(true);
    await expect(player.playButton).toHaveAttribute('aria-label', 'Play');
    await this.waitForPlaybackState({ paused: true });
    return { request: checkpoint.request().postDataJSON(), entry: result.entry };
  }

  // Offline, Pause shows Play at once, and its listen checkpoint cannot be answered: it fails once sent, after the
  // page has kept the listen. A reload sent before that lets the checkpoint go out during the page's unload, which
  // Chromium's offline emulation does not hold back (FTC-PLAYBACK-LASTFM-018, run 47671112641).
  async pauseOfflineAndWaitForUnsentListenCheckpoint() {
    const player = this.globalPlayer;
    await expect(player.playButton).toHaveAttribute('aria-label', 'Pause');
    const checkpoint = player.page.waitForEvent('requestfailed', (request) => (
      request.method() === 'POST'
      && new URL(request.url()).pathname === '/playback/session/complete'
      && request.postDataJSON()?.finalized === true
      && request.postDataJSON()?.completion_reason === 'paused'
    ));
    await player.playButton.click();
    await expect(player.playButton).toHaveAttribute('aria-label', 'Play', { timeout: 500 });
    expect((await checkpoint).failure()?.errorText).toBe('net::ERR_INTERNET_DISCONNECTED');
  }

  async waitForFullTrackTiming(options = {}) {
    await expect.poll(
      async () => (await this.globalPlayer.readPlaybackTiming()).duration,
      { timeout: options.timeout || 60000 },
    ).toBeGreaterThan(0);
    return this.globalPlayer.readPlaybackTiming();
  }

  async clickOwnershipSurface() {
    const before = await this.readCurrentPlaybackSummary();
    await expect(this.globalPlayer.ownershipSurface).toBeVisible();
    await this.globalPlayer.ownershipSurface.click();
    const after = await this.readCurrentPlaybackSummary();
    expect(after).toEqual(before);
    return { before, after };
  }

  // The player's art returns to where the current track lives (its album, or the Loose Tracks it was played from).
  async openCurrentTrackSourceFromArt() {
    await this.globalPlayer.coverButton.click();
  }

  async readDisplayedCurrentTimeSeconds() {
    const value = parseDisplayedPlayerTime(await this.globalPlayer.time.textContent());
    if (!Number.isFinite(value)) {
      throw new Error('Expected the global player to expose a readable current-time label.');
    }
    return value;
  }

  async seekToSeconds(seconds, options = {}) {
    const targetSeconds = Number(seconds);
    const timing = await this.globalPlayer.readPlaybackTiming();
    if (!Number.isFinite(targetSeconds) || targetSeconds < 0 || !(timing.duration > 0)) {
      throw new RangeError(`Cannot seek to ${JSON.stringify(seconds)} seconds with duration ${timing.duration}.`);
    }
    const bounds = await this.globalPlayer.timeline.boundingBox();
    if (!bounds || !(bounds.width > 0 && bounds.height > 0)) {
      throw new Error('The visible player timeline has no clickable bounds.');
    }
    const ratio = Math.min(1, targetSeconds / timing.duration);
    const beforeSeek = await this.globalPlayer.readSeekBaselineCheckpoint();
    await this.globalPlayer.timeline.click({
      position: {
        x: Math.max(1, Math.min(bounds.width - 1, bounds.width * ratio)),
        y: bounds.height / 2,
      },
    });
    await this.globalPlayer.waitForPageCondition((expected) => {
      if (typeof getPlayerPlaybackSnapshot !== 'function'
          || typeof getStreamingPlaybackSnapshot !== 'function'
          || typeof state === 'undefined') return false;
      const playback = getPlayerPlaybackSnapshot();
      const streaming = getStreamingPlaybackSnapshot();
      const current = state.player?.streaming?.roles?.current || null;
      const currentTime = Number(playback.currentTime || 0);
      const currentPath = String(current?.track?.path || '');
      const currentStreamId = Number(current?.streamId || 0);
      const sameCurrentStream = currentStreamId === expected.currentStreamId;
      const replacementCurrentStream = currentStreamId !== expected.currentStreamId
        && currentStreamId !== expected.continuityStreamId;
      const firstFrameAtMs = Number(streaming.diagnostics?.firstFrameAtMs || 0);
      const seekCommittedAtMs = Number(streaming.diagnostics?.seekCommittedAtMs || 0);
      return streaming.mode === 'playing'
        && Number(streaming.generation || 0) === expected.generation
        && currentPath === expected.currentPath
        && currentStreamId > 0
        && currentStreamId !== expected.continuityStreamId
        && (sameCurrentStream || replacementCurrentStream)
        && seekCommittedAtMs > expected.seekCommittedAtMs
        && firstFrameAtMs > expected.firstFrameAtMs
        && Math.abs(currentTime - expected.targetSeconds) <= expected.toleranceSeconds;
    }, { timeout: options.timeout || 60000 }, {
      targetSeconds,
      toleranceSeconds: Number(options.toleranceSeconds || 1),
      generation: beforeSeek.generation,
      currentPath: beforeSeek.currentPath,
      currentStreamId: beforeSeek.currentStreamId,
      continuityStreamId: beforeSeek.continuityStreamId,
      firstFrameAtMs: beforeSeek.firstFrameAtMs,
      seekCommittedAtMs: beforeSeek.seekCommittedAtMs,
    });
    const completion = await this.globalPlayer.readSeekCompletionCheckpoint();
    return {
      targetSeconds,
      durationBeforeSeek: timing.duration,
      durationAfterSeek: completion.duration,
      timelineValueAfterSeek: completion.timelineValue,
      startedAtMs: completion.seekRequestedAtMs,
      completedAtMs: completion.completedAtMs,
      elapsedMs: Math.max(0, completion.seekCommittedAtMs - completion.seekRequestedAtMs),
      generation: completion.generation,
      firstFrameAtMs: completion.firstFrameAtMs,
      seekRequestedAtMs: completion.seekRequestedAtMs,
      seekCommittedAtMs: completion.seekCommittedAtMs,
      seekSilentFrames: completion.seekSilentFrames,
      seekCapture: completion.seekCapture,
      currentPath: completion.currentPath,
      currentStreamId: completion.currentStreamId,
      continuityStreamIdBeforeSeek: beforeSeek.continuityStreamId,
      visibleReadinessErrors: await this.globalPlayer.readinessErrorToasts.allTextContents(),
    };
  }

  // A Play the server had not answered yet plays without a claim, so its pause has none to give back.
  async pauseToReleasePlaybackClaim() {
    const player = this.globalPlayer;
    if (player.page.isClosed() || !await player.playButton.isVisible()
        || await player.playButton.getAttribute('aria-label') !== 'Pause') return;
    const released = await pageHoldsPlaybackClaim(player.page) && player.page.waitForResponse(response => (
      response.request().method() === 'DELETE' && new URL(response.url()).pathname === '/playback/state'
    ));
    await this.togglePlaybackWithSpace({ paused: true });
    if (released) expect((await released).ok()).toBe(true);
  }

  async togglePlaybackWithSpace(expectedState, options = {}) {
    await this.globalPlayer.timeline.focus();
    await expect(this.globalPlayer.timeline).toBeFocused();
    // A timed press marks its start here, after focus and just before the key.
    if (typeof options.beforePress === 'function') await options.beforePress();
    await this.globalPlayer.timeline.press('Space');
    await this.waitForPlaybackState(expectedState, options);
    return this.readCurrentPlaybackSummary();
  }

  async waitForDisplayedPlaybackAdvance(afterSeconds) {
    await expect.poll(() => this.readDisplayedCurrentTimeSeconds()).toBeGreaterThan(afterSeconds);
    return this.readDisplayedCurrentTimeSeconds();
  }

  async waitForRenderedWaveform(options = {}) {
    const selector = this.globalPlayer.waveformCanvasSelector;
    const expectedPath = String(options.path || '');
    try {
      await this.waitForRenderedWaveformCondition(selector, expectedPath, options);
    } catch (error) {
      const shown = await this.globalPlayer.readWaveformState();
      throw new Error(
        `No waveform was drawn for ${JSON.stringify(expectedPath)}; the player shows ${JSON.stringify(shown)}.`,
        { cause: error },
      );
    }
    return this.globalPlayer.readRenderedWaveformCheckpoint();
  }

  async waitForRenderedWaveformCondition(selector, expectedPath, options) {
    await this.globalPlayer.waitForPageCondition(({ canvasSelector, path }) => {
      const canvas = document.querySelector(canvasSelector);
      const compactPeaks = state.player?.waveform?.compactPeaks;
      const peaks = compactPeaks?.data;
      if (!(canvas instanceof HTMLCanvasElement) || canvas.hidden
          || (path && String(compactPeaks?.path || '') !== path)
          || !Array.isArray(peaks?.left) || peaks.left.length !== 720
          || !Array.isArray(peaks?.right) || peaks.right.length !== 720) return false;
      const context = canvas.getContext('2d');
      if (!context || canvas.width <= 0 || canvas.height <= 0) return false;
      const pixels = context.getImageData(0, 0, canvas.width, canvas.height).data;
      const playback = getStreamingPlaybackSnapshot();
      const progress = Number(playback.duration) > 0
        ? Math.max(0, Math.min(1, Number(playback.currentTime || 0) / Number(playback.duration)))
        : 0;
      const playheadX = Math.round(progress * canvas.width);
      for (let pixel = 0; pixel < pixels.length / 4; pixel += 1) {
        const x = pixel % canvas.width;
        if (Math.abs(x - playheadX) > 4 && pixels[(pixel * 4) + 3] > 0) return true;
      }
      return false;
    }, { timeout: options.timeout || 60000 }, { canvasSelector: selector, path: expectedPath });
  }

  async waitForWaveformPlayheadAt(seconds, options = {}) {
    const targetSeconds = Number(seconds);
    const toleranceSeconds = Number(options.toleranceSeconds || 0.3);
    const canvasSelector = this.globalPlayer.waveformCanvasSelector;
    const timelineSelector = this.globalPlayer.timelineSelector;
    const handle = await this.globalPlayer.page.waitForFunction((expected) => {
      const canvas = document.querySelector(expected.canvasSelector);
      if (!(canvas instanceof HTMLCanvasElement) || canvas.hidden) return false;
      if (expected.path && String(state.player?.current?.path || '') !== expected.path) return false;
      const playback = getStreamingPlaybackSnapshot();
      const duration = Number(playback.duration || 0);
      const currentTime = Number(playback.currentTime || 0);
      if (!(duration > 0) || Math.abs(currentTime - expected.targetSeconds) > expected.toleranceSeconds) {
        return false;
      }
      const expectedX = Math.round((currentTime / duration) * canvas.width);
      const pixels = canvas.getContext('2d')?.getImageData(0, 0, canvas.width, canvas.height).data;
      if (!pixels) return false;
      let topPlayheadPixels = 0;
      for (let y = 0; y < Math.min(4, canvas.height); y += 1) {
        for (let x = Math.max(0, expectedX - 4); x <= Math.min(canvas.width - 1, expectedX + 4); x += 1) {
          if (pixels[((y * canvas.width + x) * 4) + 3] > 0) topPlayheadPixels += 1;
        }
      }
      if (topPlayheadPixels <= 0) return false;
      const timeline = document.querySelector(expected.timelineSelector);
      return {
        currentTime,
        duration,
        playheadX: expectedX,
        timelineValue: Number(timeline?.value || 0),
        topPlayheadPixels,
        width: canvas.width,
      };
    }, {
      canvasSelector,
      path: String(options.path || ''),
      targetSeconds,
      timelineSelector,
      toleranceSeconds,
    }, { timeout: options.timeout || 60000 });
    try {
      return await handle.jsonValue();
    } finally {
      await handle.dispose();
    }
  }

  async waitForStreamingContinuity(path, options = {}) {
    const expectedPath = String(path || '');
    if (!expectedPath) throw new TypeError('Expected a queued continuity track path.');
    await this.globalPlayer.waitForPageCondition((expected) => {
      if (typeof state === 'undefined' || typeof getStreamingPlaybackSnapshot !== 'function') {
        return false;
      }
      const streaming = state.player?.streaming || {};
      return Number(streaming.generation || 0) === expected.generation
        && String(streaming.roles?.continuity?.track?.path || '') === expected.path
        && !streaming.pendingPromotion;
    }, { timeout: options.timeout || 60000 }, {
      generation: Number(options.generation || 0),
      path: expectedPath,
    });
  }

  async waitForLoadedCover(options = {}) {
    return this.globalPlayer.waitForLoadedCover(options);
  }

  async openCurrentAlbumFromCover() {
    await this.globalPlayer.coverButton.click();
  }

  async waitForReloadPlaybackOutcome(expected, options = {}) {
    const expectedPath = String(expected.path || '');
    try {
      await this.globalPlayer.waitForPageCondition((path) => {
        if (typeof state === 'undefined'
            || typeof getPlayerPlaybackSnapshot !== 'function'
            || typeof getStreamingPlaybackSnapshot !== 'function') return false;
        const playback = getPlayerPlaybackSnapshot();
        const streaming = getStreamingPlaybackSnapshot();
        const role = state.player?.streaming?.roles?.current || null;
        if (String(role?.track?.path || '') !== path
            || Number(role?.generation || 0) <= 0
            || Number(role?.streamId || 0) <= 0) return false;
        const contextState = String(streaming.diagnostics?.contextState || '');
        const active = !playback.paused
          && streaming.mode === 'playing'
          && contextState === 'running';
        const blocked = Boolean(playback.paused)
          && streaming.mode === 'paused'
          && contextState === 'suspended';
        return active || blocked;
      }, { timeout: options.timeout || 60000 }, expectedPath);
    } catch (error) {
      const checkpoint = await this.globalPlayer.readReloadPlaybackCheckpoint();
      throw new Error(
        `Reload playback did not settle for ${JSON.stringify(expectedPath)}; final checkpoint ${JSON.stringify(checkpoint)}.`,
        { cause: error },
      );
    }
    return this.globalPlayer.readReloadPlaybackCheckpoint();
  }

  async reloadAndWaitForRestoredTrack(expected, options = {}) {
    const preReload = await this.globalPlayer.readPlaybackTiming();
    await this.globalPlayer.page.reload({ waitUntil: 'domcontentloaded' });
    await this.waitForCurrentTrack(expected, options);
    await this.expectVisiblePlayer(options);
    if (options.paused === true) {
      await this.waitForPlaybackState({ paused: true }, options);
      return this.readCurrentPlaybackSummary();
    }
    const initialRestore = await this.waitForReloadPlaybackOutcome(expected, options);
    if (!initialRestore.paused) {
      return {
        ...(await this.readCurrentPlaybackSummary()),
        reloadOutcome: 'autoplay',
        initialRestore,
        preReload,
      };
    }
    if (options.requireAutoplay === true) {
      throw new Error(`Expected Chrome to allow reload autoplay, received ${JSON.stringify(initialRestore)}.`);
    }
    await this.resumeIfPaused(options);
    return {
      ...(await this.readCurrentPlaybackSummary()),
      reloadOutcome: 'blocked-resumed',
      initialRestore,
      preReload,
    };
  }

  async pauseIfPlaying(options = {}) {
    const playback = await this.readCurrentPlaybackSummary();
    const playbackLabel = String(await this.globalPlayer.playButton.getAttribute('aria-label') || '').trim();
    if (playback.paused) {
      return;
    }
    if (!['Play', 'Pause'].includes(playbackLabel)) {
      throw new Error(`Expected the global player control to expose Play or Pause, received ${JSON.stringify(playbackLabel)}.`);
    }
    await this.globalPlayer.playButton.click();
    await this.waitForPlaybackState({ paused: true }, options);
  }

  async resumeIfPaused(options = {}) {
    const playback = await this.readCurrentPlaybackSummary();
    const playbackLabel = String(await this.globalPlayer.playButton.getAttribute('aria-label') || '').trim();
    if (!playback.paused) {
      return;
    }
    if (!['Play', 'Pause'].includes(playbackLabel)) {
      throw new Error(`Expected the global player control to expose Play or Pause, received ${JSON.stringify(playbackLabel)}.`);
    }
    await this.globalPlayer.playButton.click();
    await this.waitForPlaybackState({ paused: false }, options);
  }

  async openLoopEditor(options = {}) {
    await expect(this.globalPlayer.legacyLoopButton).toHaveCount(0);
    await expect(this.globalPlayer.legacyLoopPopup).toHaveCount(0);
    await this.hoverLoopAction('enter');
    await this.globalPlayer.loopScissorsButton.click();
    await expect(this.globalPlayer.loopAction).toHaveAttribute('data-loop-action-state', 'editing');
    await expect(this.globalPlayer.loopCreateButton).toBeVisible({ timeout: options.timeout || 60000 });
    await expect(this.globalPlayer.loopCancelButton).toBeVisible({ timeout: options.timeout || 60000 });
    await expect(this.globalPlayer.loopEditSurface).toBeVisible({ timeout: options.timeout || 60000 });
    await expect(this.globalPlayer.loopStartHandle).toBeVisible({ timeout: options.timeout || 60000 });
    await expect(this.globalPlayer.loopEndHandle).toBeVisible({ timeout: options.timeout || 60000 });
    await expect(this.globalPlayer.time).toBeVisible({ timeout: options.timeout || 60000 });
    const snapshot = await this.globalPlayer.readLoopEditorSnapshot();
    await expect(this.globalPlayer.time).toContainText(snapshot.startLabel);
    await expect(this.globalPlayer.time).toContainText(snapshot.endLabel);
    return snapshot;
  }

  async expectLoopEditorActive(options = {}) {
    await expect(this.globalPlayer.loopAction).toHaveAttribute('data-loop-action-state', 'editing', {
      timeout: options.timeout || 60000,
    });
    await expect(this.globalPlayer.loopEditSurface).toBeVisible({ timeout: options.timeout || 60000 });
    return this.readCurrentPlaybackSummary();
  }

  async expectLoopEditorInactive(options = {}) {
    await expect(this.globalPlayer.loopAction).toHaveAttribute('data-loop-action-state', 'idle', {
      timeout: options.timeout || 60000,
    });
    await expect(this.globalPlayer.loopEditSurface).toBeHidden({ timeout: options.timeout || 60000 });
    await expect(this.globalPlayer.loopStartHandle).toBeHidden({ timeout: options.timeout || 60000 });
    await expect(this.globalPlayer.loopEndHandle).toBeHidden({ timeout: options.timeout || 60000 });
    return this.readCurrentPlaybackSummary();
  }

  async waitForAutomaticLoopEditorExpiry(options = {}) {
    await expect(this.globalPlayer.loopAction).toHaveAttribute('data-loop-action-state', 'idle', {
      timeout: options.timeout || 60000,
    });
    await expect(this.globalPlayer.loopEditSurface).toBeHidden({ timeout: options.timeout || 60000 });
    await this.waitForPlaybackState({ paused: true }, options);
    return this.readCurrentPlaybackSummary();
  }

  async readLoopActionVisualState() {
    return this.globalPlayer.readLoopActionVisualSnapshot();
  }

  async expectUnavailableLoopAction() {
    const requests = [];
    const observe = (request) => {
      if (request.method() === 'POST' && new URL(request.url()).pathname === '/loops/create') requests.push(request);
    };
    this.globalPlayer.page.on('request', observe);
    try {
      await expect(this.globalPlayer.loopAction).toHaveAttribute('data-loop-action-state', 'disabled');
      await expect(this.globalPlayer.loopScissorsButton).toBeDisabled();
      await expect(this.globalPlayer.loopScissorsButton)
        .toHaveAttribute('title', 'Start playing the track to edit the loop');
      const bounds = await this.globalPlayer.loopScissorsButton.boundingBox();
      if (!bounds) throw new Error('Expected the disabled loop action to have rendered bounds.');
      await this.globalPlayer.page.mouse.click(
        bounds.x + (bounds.width / 2),
        bounds.y + (bounds.height / 2),
      );
      await expect(this.globalPlayer.loopAction).toHaveAttribute('data-loop-action-state', 'disabled');
    } finally {
      this.globalPlayer.page.off('request', observe);
    }
    return { requestCount: requests.length, visual: await this.readLoopActionVisualState() };
  }

  async expectAvailableLoopAction(options = {}) {
    const timeout = options.timeout || 60000;
    await expect(this.globalPlayer.loopAction).toHaveAttribute('data-loop-action-state', 'idle', {
      timeout,
    });
    await expect(this.globalPlayer.loopScissorsButton).toBeEnabled({ timeout });
    return this.readLoopActionVisualState();
  }

  async expectScissorsStayFoldedOnPlayHover() {
    const before = await this.readLoopActionVisualState();
    const playBounds = await this.globalPlayer.playButton.boundingBox();
    if (!playBounds) throw new Error('Expected Play to have rendered bounds before hovering it.');
    await this.globalPlayer.page.mouse.move(
      playBounds.x + (playBounds.width / 2),
      playBounds.y + (playBounds.height / 2),
    );
    // Three times the 300 ms reveal dwell: an unusable player must never slide the scissors out.
    await this.globalPlayer.page.waitForTimeout(900);
    await expect(this.globalPlayer.loopAction).toHaveAttribute('data-loop-action-engaged', 'false');
    const after = await this.readLoopActionVisualState();
    await this.globalPlayer.page.mouse.move(0, 0);
    return { before, after };
  }

  async hoverLoopAction(target = 'enter') {
    const playBounds = await this.globalPlayer.playButton.boundingBox();
    if (!playBounds) throw new Error('Expected Play to have rendered bounds before revealing loop actions.');
    await this.globalPlayer.page.mouse.move(
      playBounds.x + (playBounds.width / 2),
      playBounds.y + (playBounds.height / 2),
    );
    if (await this.globalPlayer.loopAction.getAttribute('data-loop-action-state') !== 'disabled') {
      await expect(this.globalPlayer.loopAction).toHaveAttribute('data-loop-action-engaged', 'true');
    }
    const locator = target === 'create'
      ? this.globalPlayer.loopCreateButton
      : target === 'cancel'
        ? this.globalPlayer.loopCancelButton
        : this.globalPlayer.loopScissorsButton;
    const bounds = await locator.boundingBox();
    if (!bounds) throw new Error(`Expected the ${target} loop action to have rendered bounds.`);
    await this.globalPlayer.page.mouse.move(
      bounds.x + (bounds.width / 2),
      bounds.y + (bounds.height / 2),
    );
    if (target === 'cancel' || target === 'create') {
      const semanticColor = await this.globalPlayer.readLoopActionHoverColor(target);
      await expect(locator).toHaveCSS('color', semanticColor);
    }
    return this.readLoopActionVisualState();
  }

  async verifyTouchLoopCreationAndCancel() {
    await this.globalPlayer.playButton.tap();
    await expect(this.globalPlayer.loopAction).toHaveAttribute('data-loop-action-engaged', 'true');
    await this.globalPlayer.loopScissorsButton.tap();
    await expect(this.globalPlayer.loopAction).toHaveAttribute('data-loop-action-state', 'editing');
    await expect(this.globalPlayer.loopCancelButton).toBeVisible();
    await this.globalPlayer.loopCancelButton.tap();
    await expect(this.globalPlayer.loopAction).toHaveAttribute('data-loop-action-state', 'idle');
  }

  async moveAwayFromLoopAction() {
    await this.globalPlayer.page.mouse.move(2, 2);
    await expect(this.globalPlayer.loopAction).toHaveAttribute('data-loop-action-engaged', 'false');
    await expect(this.globalPlayer.loopAction).toHaveCSS('opacity', '0');
    return this.readLoopActionVisualState();
  }

  async focusLoopAction(target = 'create') {
    const locator = target === 'cancel'
      ? this.globalPlayer.loopCancelButton
      : target === 'enter'
        ? this.globalPlayer.loopScissorsButton
        : this.globalPlayer.loopCreateButton;
    await locator.focus();
    await expect(locator).toBeFocused();
    return this.readLoopActionVisualState();
  }

  async readMainLoopVisualState() {
    return this.globalPlayer.readMainLoopVisualSnapshot();
  }

  async waitForMainLoopPlayheadAdvance(options = {}) {
    const { startSeconds, endSeconds } = await this.globalPlayer.readLoopEditorSnapshot();
    await this.globalPlayer.waitForPageCondition((expected) => {
      const timeline = document.querySelector(expected.timelineSelector);
      if (!(timeline instanceof HTMLInputElement)) return false;
      const currentValue = Number(timeline.value || 0);
      return currentValue >= expected.startSeconds && currentValue <= expected.endSeconds;
    }, {
      timeout: options.timeout || 60000,
    }, {
      timelineSelector: this.globalPlayer.timelineSelector,
      startSeconds,
      endSeconds,
    });
    const baseline = await this.readMainLoopVisualState();
    await this.globalPlayer.waitForPageCondition((expected) => {
      const timeline = document.querySelector(expected.timelineSelector);
      if (!(timeline instanceof HTMLInputElement)) return false;
      const currentValue = Number(timeline.value || 0);
      const inRange = currentValue >= expected.startSeconds && currentValue <= expected.endSeconds;
      const wrapped = currentValue < expected.baselineValue;
      const linearDelta = currentValue - expected.baselineValue;
      const circularDelta = (expected.endSeconds - expected.baselineValue) + (currentValue - expected.startSeconds);
      return inRange && (
        (!wrapped && linearDelta >= expected.minimumDelta)
        || (wrapped && circularDelta >= expected.minimumDelta)
      );
    }, {
      timeout: options.timeout || 60000,
    }, {
      timelineSelector: this.globalPlayer.timelineSelector,
      startSeconds,
      endSeconds,
      baselineValue: baseline.timeline.value,
      minimumDelta: Number(options.minimumDelta || 0.1),
    });
    const advanced = await this.readMainLoopVisualState();
    return {
      playheadAdvanced: true,
      timeline: advanced.timeline,
    };
  }

  async setLoopRange(range, options = {}) {
    const snapshot = await this.globalPlayer.readLoopEditorSnapshot();
    if (!(snapshot.duration > 0)) throw new Error('Expected a positive player duration before setting a loop range.');
    await this.dragLoopBoundary('start', Number(range.startSeconds) / snapshot.duration);
    await this.dragLoopBoundary('end', Number(range.endSeconds) / snapshot.duration);
    await this.globalPlayer.waitForPageCondition((expected) => {
      if (typeof state === 'undefined') return false;
      const start = Number(state.player?.loopStart) || 0;
      const end = Number(state.player?.loopEnd) || 0;
      return Math.abs(start - expected.startSeconds) < 0.01
        && Math.abs(end - expected.endSeconds) < 0.01;
    }, {
      timeout: options.timeout || 60000,
    }, {
      startSeconds: Number(range.startSeconds),
      endSeconds: Number(range.endSeconds),
    });
    const updatedSnapshot = await this.globalPlayer.readLoopEditorSnapshot();
    expect(updatedSnapshot.startLabel).toBe(String(range.startLabel));
    expect(updatedSnapshot.endLabel).toBe(String(range.endLabel));
    return updatedSnapshot;
  }

  async clickLoopRangeAt(targetFraction) {
    const fraction = Math.min(0.98, Math.max(0.02, Number(targetFraction)));
    const waveformBox = await this.globalPlayer.loopWaveform.boundingBox();
    if (!waveformBox) throw new Error('Expected a rendered bottom-player loop waveform.');
    const before = await this.globalPlayer.readLoopEditorSnapshot();
    const x = waveformBox.x + (waveformBox.width * fraction);
    const y = waveformBox.y + (waveformBox.height / 2);
    await this.globalPlayer.page.mouse.click(x, y);
    const targetSeconds = before.duration * fraction;
    await expect.poll(
      async () => (await this.globalPlayer.readPlaybackTiming()).currentTime,
      { timeout: 60000 },
    ).toBeCloseTo(targetSeconds, 0);
    return {
      targetFraction: fraction,
      targetSeconds,
      timing: await this.globalPlayer.readPlaybackTiming(),
      before,
      after: await this.globalPlayer.readLoopEditorSnapshot(),
    };
  }

  async dragLoopRangeFromTo(originFraction, targetFraction) {
    const origin = Math.min(0.98, Math.max(0.02, Number(originFraction)));
    const target = Math.min(0.98, Math.max(0.02, Number(targetFraction)));
    const waveformBox = await this.globalPlayer.loopWaveform.boundingBox();
    if (!waveformBox) throw new Error('Expected a rendered bottom-player loop waveform.');
    const y = waveformBox.y + (waveformBox.height / 2);
    await this.globalPlayer.page.mouse.move(waveformBox.x + (waveformBox.width * origin), y);
    await this.globalPlayer.page.mouse.down();
    await this.globalPlayer.page.mouse.move(
      waveformBox.x + (waveformBox.width * target),
      y,
      { steps: 8 },
    );
    const dragSnapshot = await this.globalPlayer.readLoopEditorSnapshot();
    await this.globalPlayer.page.mouse.up();
    return {
      originFraction: origin,
      targetFraction: target,
      dragSnapshot,
      after: await this.globalPlayer.readLoopEditorSnapshot(),
    };
  }

  async dragLoopBoundary(boundary, targetFraction) {
    if (!['start', 'end'].includes(boundary)) throw new Error('Loop boundary must be start or end.');
    const fraction = Math.min(0.98, Math.max(0.02, Number(targetFraction)));
    const waveformBox = await this.globalPlayer.loopWaveform.boundingBox();
    const handle = boundary === 'start' ? this.globalPlayer.loopStartHandle : this.globalPlayer.loopEndHandle;
    if (!waveformBox || !await handle.boundingBox()) {
      throw new Error('Expected rendered waveform and loop boundary handle bounds before dragging.');
    }
    await handle.hover();
    await this.globalPlayer.page.mouse.down();
    await this.globalPlayer.page.mouse.move(
      waveformBox.x + (waveformBox.width * fraction),
      waveformBox.y + (waveformBox.height / 2),
      { steps: 8 },
    );
    const dragSnapshot = await this.globalPlayer.readLoopEditorSnapshot();
    await this.globalPlayer.page.mouse.up();
    return {
      ...await this.globalPlayer.readLoopEditorSnapshot(),
      dragSnapshot,
    };
  }

  async enableStreamingLoopRange(range, options = {}) {
    await this.openLoopEditor(options);
    await this.setLoopRange(range, options);
    await expect(this.globalPlayer.loopAction).toHaveAttribute('data-loop-action-state', 'editing');
    await this.globalPlayer.waitForPageCondition((expected) => {
      if (typeof state === 'undefined' || typeof getStreamingPlaybackSnapshot !== 'function') {
        return false;
      }
      const streaming = state.player?.streaming || {};
      return state.player?.loopActive === true
        && Math.abs((Number(state.player?.loopStart) || 0) - expected.startSeconds) < 0.01
        && Math.abs((Number(state.player?.loopEnd) || 0) - expected.endSeconds) < 0.01
        && Number(streaming.roles?.current?.streamId || 0) > 0
        && Number(streaming.roles?.continuity?.streamId || 0) > 0
        && !streaming.pendingPromotion;
    }, {
      timeout: options.timeout || 60000,
    }, {
      startSeconds: Number(range.startSeconds),
      endSeconds: Number(range.endSeconds),
    });
    return this.globalPlayer.readStreamingLoopIdentityCheckpoint();
  }

  async waitForStreamingLoopBoundary(previousCurrentStreamId, options = {}) {
    const priorStreamId = Number(previousCurrentStreamId);
    const expectedPromotedStreamId = Number(options.expectedPromotedStreamId);
    if (!(priorStreamId > 0)) {
      throw new RangeError(`Expected a positive current stream ID, received ${previousCurrentStreamId}.`);
    }
    await this.globalPlayer.waitForPageCondition((expected) => {
      if (typeof state === 'undefined' || typeof getStreamingPlaybackSnapshot !== 'function') {
        return false;
      }
      const snapshot = getStreamingPlaybackSnapshot();
      const streaming = state.player?.streaming || {};
      const currentStreamId = Number(streaming.roles?.current?.streamId || 0);
      const continuityStreamId = Number(streaming.roles?.continuity?.streamId || 0);
      return state.player?.loopActive === true
        && currentStreamId > 0
        && currentStreamId !== expected.priorStreamId
        && (!(expected.expectedPromotedStreamId > 0)
          || currentStreamId === expected.expectedPromotedStreamId)
        && continuityStreamId > 0
        && Boolean(snapshot.diagnostics?.boundaryCapture)
        && !streaming.pendingPromotion;
    }, {
      timeout: options.timeout || 60000,
    }, { priorStreamId, expectedPromotedStreamId });
    return this.globalPlayer.readStreamingLoopBoundaryCheckpoint();
  }

  async disableStreamingLoop(options = {}) {
    const requests = [];
    const observe = (request) => {
      if (request.method() === 'POST' && new URL(request.url()).pathname === '/loops/create') requests.push(request);
    };
    this.globalPlayer.page.on('request', observe);
    try {
      await this.globalPlayer.loopCancelButton.click();
      await expect(this.globalPlayer.loopAction).toHaveAttribute('data-loop-action-state', 'idle');
      await expect(this.globalPlayer.loopScissorsButton).toBeVisible({ timeout: options.timeout || 60000 });
      await expect(this.globalPlayer.loopEditSurface).toBeHidden({ timeout: options.timeout || 60000 });
      await expect(this.globalPlayer.loopStartHandle).toBeHidden({ timeout: options.timeout || 60000 });
      await expect(this.globalPlayer.loopEndHandle).toBeHidden({ timeout: options.timeout || 60000 });
      await expect(this.globalPlayer.loopLegacyBoundaryTimes).toHaveCount(0);
      await expect(this.globalPlayer.timeline).toBeVisible({ timeout: options.timeout || 60000 });
      await expect(this.globalPlayer.timeline).toBeEnabled({ timeout: options.timeout || 60000 });
      await expect(this.globalPlayer.timeline).toHaveCSS('pointer-events', 'auto');
      await expect(this.globalPlayer.time).toBeVisible({ timeout: options.timeout || 60000 });
      await expect(this.globalPlayer.time).toHaveText(/^\d+:\d{2}(?::\d{2})?\s*\/\s*\d+:\d{2}(?::\d{2})?$/);
      if (options.waitForStreaming !== false) {
        await this.globalPlayer.waitForPageCondition(() => {
          if (typeof state === 'undefined' || typeof getStreamingPlaybackSnapshot !== 'function') {
            return false;
          }
          const streaming = state.player?.streaming || {};
          return state.player?.loopActive === false
            && Number(streaming.roles?.current?.streamId || 0) > 0
            && Number(streaming.roles?.continuity?.streamId || 0) > 0
            && !streaming.pendingPromotion;
        }, { timeout: options.timeout || 60000 });
      }
    } finally {
      this.globalPlayer.page.off('request', observe);
    }
    return {
      requestCount: requests.length,
      exit: await this.globalPlayer.readStreamingLoopExitCheckpoint(),
    };
  }

  async cancelLoopEditorWithEscape(options = {}) {
    const requests = [];
    const observe = (request) => {
      if (request.method() === 'POST' && new URL(request.url()).pathname === '/loops/create') requests.push(request);
    };
    this.globalPlayer.page.on('request', observe);
    try {
      await this.globalPlayer.loopStartHandle.focus();
      await this.globalPlayer.page.keyboard.press('Escape');
      await expect(this.globalPlayer.loopAction).toHaveAttribute('data-loop-action-state', 'idle');
      await expect(this.globalPlayer.loopScissorsButton).toBeVisible({ timeout: options.timeout || 60000 });
      await expect(this.globalPlayer.loopEditSurface).toBeHidden({ timeout: options.timeout || 60000 });
      await expect(this.globalPlayer.loopStartHandle).toBeHidden({ timeout: options.timeout || 60000 });
      await expect(this.globalPlayer.loopEndHandle).toBeHidden({ timeout: options.timeout || 60000 });
      await expect(this.globalPlayer.loopLegacyBoundaryTimes).toHaveCount(0);
      await expect(this.globalPlayer.timeline).toBeVisible({ timeout: options.timeout || 60000 });
      await expect(this.globalPlayer.timeline).toBeEnabled({ timeout: options.timeout || 60000 });
      await expect(this.globalPlayer.timeline).toHaveCSS('pointer-events', 'auto');
      await expect(this.globalPlayer.time).toBeVisible({ timeout: options.timeout || 60000 });
      await expect(this.globalPlayer.time).toHaveText(/^\d+:\d{2}(?::\d{2})?\s*\/\s*\d+:\d{2}(?::\d{2})?$/);
    } finally {
      this.globalPlayer.page.off('request', observe);
    }
    return { requestCount: requests.length };
  }

  async waitForLoopNameDialog(options = {}) {
    const timeout = options.timeout || 60000;
    await expect(this.globalPlayer.loopNameModal).toBeVisible({ timeout });
    await expect(this.globalPlayer.loopNameInput).toBeVisible({ timeout });
    await expect(this.globalPlayer.loopNameInput).toBeFocused({ timeout });
    return {
      visible: true,
      focused: true,
      error: String(await this.globalPlayer.loopNameError.textContent() || '').trim(),
    };
  }

  async openLoopNameDialog(options = {}) {
    await this.hoverLoopAction('create');
    await this.globalPlayer.loopCreateButton.click();
    return this.waitForLoopNameDialog(options);
  }

  async openLoopNameDialogWithEnter(options = {}) {
    await this.globalPlayer.loopStartHandle.focus();
    await this.globalPlayer.loopStartHandle.press('Enter');
    return this.waitForLoopNameDialog(options);
  }

  async submitBlankLoopName(options = {}) {
    const timeout = options.timeout || 60000;
    await this.globalPlayer.loopNameInput.fill('');
    await this.globalPlayer.loopNameSubmitButton.click();
    await expect(this.globalPlayer.loopNameModal).toBeVisible({ timeout });
    await expect(this.globalPlayer.loopNameError).toBeVisible({ timeout });
    await expect(this.globalPlayer.loopNameError).not.toHaveText('', { timeout });
    await expect(this.globalPlayer.loopNameInput).toBeFocused({ timeout });
    return String(await this.globalPlayer.loopNameError.textContent() || '').trim();
  }

  async cancelLoopNameDialog(options = {}) {
    const requests = [];
    const observe = (request) => {
      if (request.method() === 'POST' && new URL(request.url()).pathname === '/loops/create') requests.push(request);
    };
    this.globalPlayer.page.on('request', observe);
    try {
      await this.globalPlayer.loopNameCancelButton.click();
      await expect(this.globalPlayer.loopNameModal).toBeHidden({ timeout: options.timeout || 60000 });
    } finally {
      this.globalPlayer.page.off('request', observe);
    }
    return { requestCount: requests.length };
  }

  async submitLoopName(name, options = {}) {
    const createRequests = [];
    const observeCreateRequest = (request) => {
      if (request.method() === 'POST' && new URL(request.url()).pathname === '/loops/create') {
        createRequests.push(request);
      }
    };
    this.globalPlayer.page.on('request', observeCreateRequest);
    const createResponsePromise = this.globalPlayer.page.waitForResponse((response) => (
      response.request().method() === 'POST'
        && new URL(response.url()).pathname === '/loops/create'
    ), { timeout: options.timeout || 60000 });
    await this.globalPlayer.loopNameInput.fill(String(name));
    if (options.submitWithEnter) {
      await this.globalPlayer.loopNameInput.press('Enter');
    } else {
      await this.globalPlayer.loopNameSubmitButton.click();
    }
    try {
      const response = await createResponsePromise;
      if (!response.ok()) {
        throw new Error(`Loop create request failed with ${response.status()}.`);
      }
      await expect(this.globalPlayer.loopNameModal).toBeHidden({ timeout: options.timeout || 60000 });
      return {
        requestCount: createRequests.length,
        payload: await response.json(),
      };
    } finally {
      this.globalPlayer.page.off('request', observeCreateRequest);
    }
  }

  async saveLoopWithName(name, options = {}) {
    await this.openLoopNameDialog(options);
    return this.submitLoopName(name, options);
  }
}
