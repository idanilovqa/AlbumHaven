import { GlobalPlayerActions } from '../actions/globalPlayerActions.js';
import { GlobalPlayer } from '../poms/globalPlayer.js';
import { InteractionSurfaces, expectAlbumPauseFirstClick, expectSlowActivationLights, expectStableButtonHover } from '../poms/interactionSurfaces.js';
import { expect, test } from '../support/baseFixtures.js';

const CASE_ID = 'FTC-PLAYER-019 / FTC-PLAYER-020 / FTC-PLAYER-021 / FTC-PLAYER-022';
const ALBUM = {
  artist: 'Album Haven Last.fm Fixture',
  album: 'Signed Scrobble Journey',
  year: '2026',
};
// The tenth of the album's 18 songs: over three minutes of play after the first, which the case starts with.
const UNREACHED_TRACK = 9;
const REFLOW_ARTIST = 'ДДТ';

// Owner 2026-12-07: while the artist tree's edge moves, the gallery resizes continuously to its final layout, as a
// phone pinch does. The album being looked at stays put; cards and the artist header (with its separator) move only
// toward their final size and place, never squeezed and then restored, and the motion ends at the final layout.
function expectContinuousArtistTreeReflow({ start, samples, end }) {
  expect(samples.length, 'the gallery is drawn on several frames while the edge moves').toBeGreaterThanOrEqual(3);
  const toward = (now, then, target) => Math.abs(target - now) <= Math.abs(target - then) + 1;
  const headerStays = start.headerTop !== null && end.headerTop !== null && Math.abs(end.headerTop - start.headerTop) <= 1;
  let previous = start;
  for (const sample of samples) {
    expect(Math.abs(sample.cardTop - start.cardTop), 'the anchored album stays still').toBeLessThanOrEqual(1);
    expect(sample.cardWidth, 'cards are never squeezed below both sizes').toBeGreaterThanOrEqual(Math.min(start.cardWidth, end.cardWidth) - 1);
    expect(sample.cardWidth, 'cards never outgrow both sizes').toBeLessThanOrEqual(Math.max(start.cardWidth, end.cardWidth) + 1);
    expect(toward(sample.cardWidth, previous.cardWidth, end.cardWidth), 'card width moves only toward its final size').toBe(true);
    if (headerStays) {
      expect(Math.abs(sample.headerTop - start.headerTop), 'the artist header stays still').toBeLessThanOrEqual(1);
    } else if (sample.headerTop !== null && previous.headerTop !== null && end.headerTop !== null) {
      expect(toward(sample.headerTop, previous.headerTop, end.headerTop), 'the artist header moves only toward its final place').toBe(true);
    }
    previous = sample;
  }
  expect(Math.abs(samples.at(-1).cardWidth - end.cardWidth), 'the motion reaches the final size before the panel settles')
    .toBeLessThanOrEqual(Math.max(1, Math.abs(end.cardWidth - start.cardWidth) / 2));
  expect(Math.abs(end.cardTop - start.cardTop), 'the settled layout keeps the album where the motion left it').toBeLessThanOrEqual(1);
}

test('FTC-ARTIST-TREE-001 folding reflows the virtual gallery without losing browse or player state', { tag: ['@area:playback', '@area:gallery-search'] }, async ({
  galleryActions,
  globalPlayerActions,
  navigationPanelActions,
  page,
  searchToolbarActions,
  stepLogger,
  trackModalActions,
}, testInfo) => {
  let playbackIdentity;
  let persistentPlayer;

  await stepLogger.step('Start playback and browse a scrolled selected-artist search', async () => {
    await page.setViewportSize({ width: 1400, height: 760 });
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await navigationPanelActions.setArtistTreeFolded(false);
    await galleryActions.selectAlbumDetailsByIdentity(ALBUM);
    await trackModalActions.waitForLoadedSummary();
    const selectedTrack = await trackModalActions.playTrackAt(0);
    await globalPlayerActions.waitForCurrentTrack({ path: selectedTrack.path, trackTitle: selectedTrack.title });
    playbackIdentity = await globalPlayerActions.readCurrentPlaybackSummary();
    persistentPlayer = await globalPlayerActions.globalPlayer.player.elementHandle();
    await trackModalActions.close();

    await searchToolbarActions.search(REFLOW_ARTIST, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(REFLOW_ARTIST);
    await navigationPanelActions.waitForSidebarSelection(REFLOW_ARTIST);
    await galleryActions.waitForSelectedArtistGallery(REFLOW_ARTIST, { queryValue: REFLOW_ARTIST });
    await galleryActions.jumpGalleryToMiddle();
  });

  // The gallery moves continuously while the panel moves (owner, 2026-12-07); once settled, the album you were
  // looking at stays on screen, but its exact final position is not part of the contract.
  let expandedColumns;
  // The album the fold and the expand after it keep still: folds in a row keep one anchor, so expanding returns the
  // gallery to where it was before the fold (owner 2026-12-12, Sandbox1: "When I collapse/expand in a sequence on a
  // scrolled down gallery I end up at the top of the gallery with time. This shoud not happen. I should stay where I
  // am"). The first album on screen while folded may sit in another row once expanded.
  let sequenceAnchor;
  await stepLogger.step('Gain one column at 1400px and keep the search, artist and player', async () => {
    const before = await galleryActions.galleryPage.readArtistTreeReflowCheckpoint();
    sequenceAnchor = before;
    expandedColumns = before.columns;
    expect(before.scrollTop).toBeGreaterThan(0);
    expect(before.anchorKey).not.toBe('');
    expect(before.anchorVisible).toBe(true);
    const observation = await galleryActions.galleryPage.startArtistTreeReflowObservation(before);
    await navigationPanelActions.setArtistTreeFolded(true);
    await expect.poll(async () => (await galleryActions.galleryPage.readArtistTreeReflowCheckpoint()).columns)
      .toBe(before.columns + 1);
    const motion = await galleryActions.galleryPage.finishArtistTreeReflowObservation(observation);
    const after = await galleryActions.galleryPage.readArtistTreeReflowCheckpoint(before);
    await testInfo.attach('artist-tree-gain-reflow.json', {
      body: JSON.stringify({ before, after, motion }, null, 2),
      contentType: 'application/json',
    });
    expectContinuousArtistTreeReflow(motion);
    expect(after.anchorKey, 'the album you were looking at').toBe(before.anchorKey);
    expect(after.anchorVisible, 'the album you were looking at is still on screen').toBe(true);
    expect(after.query).toBe(REFLOW_ARTIST);
    expect(after.selectedArtist).toBe(REFLOW_ARTIST);
    const playbackAfter = await globalPlayerActions.readCurrentPlaybackSummary();
    expect(playbackAfter.title).toBe(playbackIdentity.title);
    expect(await globalPlayerActions.globalPlayer.isConnected(persistentPlayer)).toBe(true);
  });

  await stepLogger.step('Gain one column at 1060px: 2 columns open, 3 folded', async () => {
    // Expanding at 1400px gives the column back: it leaves during the motion, not in a redraw after it.
    const folded = await galleryActions.galleryPage.readArtistTreeReflowCheckpoint(sequenceAnchor);
    expect(folded.anchorVisible, 'the album the fold kept still is on screen').toBe(true);
    const expansion = await galleryActions.galleryPage.startArtistTreeReflowObservation(folded);
    await navigationPanelActions.setArtistTreeFolded(false);
    await expect.poll(async () => (await galleryActions.galleryPage.readArtistTreeReflowCheckpoint()).columns)
      .toBe(expandedColumns);
    const expansionMotion = await galleryActions.galleryPage.finishArtistTreeReflowObservation(expansion);
    await testInfo.attach('artist-tree-lose-reflow.json', {
      body: JSON.stringify({ folded, motion: expansionMotion }, null, 2),
      contentType: 'application/json',
    });
    expectContinuousArtistTreeReflow(expansionMotion);
    const expanded = await galleryActions.galleryPage.readArtistTreeReflowCheckpoint(sequenceAnchor);
    expect(Math.abs(expanded.anchorOffset - sequenceAnchor.anchorOffset),
      `the expand returns the album to its place before the fold (${sequenceAnchor.anchorOffset}, now ${expanded.anchorOffset})`)
      .toBeLessThanOrEqual(0.5);
    await page.setViewportSize({ width: 1060, height: 760 });
    await expect.poll(async () => (await galleryActions.galleryPage.readArtistTreeReflowCheckpoint()).columns)
      .toBe(2);
    const before = await galleryActions.galleryPage.readArtistTreeReflowCheckpoint();
    expect(before.anchorVisible).toBe(true);
    const observation = await galleryActions.galleryPage.startArtistTreeReflowObservation(before);
    await navigationPanelActions.setArtistTreeFolded(true);
    await expect.poll(async () => (await galleryActions.galleryPage.readArtistTreeReflowCheckpoint()).columns)
      .toBe(before.columns + 1);
    const motion = await galleryActions.galleryPage.finishArtistTreeReflowObservation(observation);
    const after = await galleryActions.galleryPage.readArtistTreeReflowCheckpoint(before);
    await testInfo.attach('artist-tree-narrow-gain-reflow.json', {
      body: JSON.stringify({ before, after, motion }, null, 2),
      contentType: 'application/json',
    });
    expectContinuousArtistTreeReflow(motion);
    expect(after.anchorKey, 'the album you were looking at').toBe(before.anchorKey);
    expect(after.anchorVisible, 'the album you were looking at is still on screen').toBe(true);
    expect(after.query).toBe(REFLOW_ARTIST);
    expect(after.selectedArtist).toBe(REFLOW_ARTIST);
  });

  await stepLogger.step('Honor reduced motion across another expand and fold cycle', async () => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await navigationPanelActions.setArtistTreeFolded(false);
    await navigationPanelActions.setArtistTreeFolded(true);
    const motion = await navigationPanelActions.navigationPanel.readReducedMotionState();
    expect(motion.duration).toBe('1ms');
    expect(motion.transition).toBe('none');
  });
});

test(`${CASE_ID} switches expanded, docked, and floating player views without sharing runner state`, { tag: '@area:playback' }, async ({
  appearancePreferenceIsolation,
  galleryActions,
  globalPlayerActions,
  navigationPanelActions,
  page,
  playbackEvidence,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityAppearanceActions,
  utilityTabBarActions,
}, testInfo) => {
  const surfaces = new InteractionSurfaces(page);
  let selectedTrack;

  await stepLogger.step('Start generated playback through the production album flow', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await appearancePreferenceIsolation.capture();
    await galleryActions.selectAlbumDetailsByIdentity(ALBUM);
    await trackModalActions.waitForLoadedSummary();
    const playbackMark = await playbackEvidence.playbackMark();
    selectedTrack = await trackModalActions.playTrackAt(0);
    expect(selectedTrack.title).not.toBe('');
    await globalPlayerActions.waitForCurrentTrack({
      path: selectedTrack.path,
      trackTitle: selectedTrack.title,
    });
    const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({
      after: playbackMark,
      path: selectedTrack.path,
    });
    expect(evidence.nonZeroSamples).toBeGreaterThan(0);
    expect(evidence.renderedFrameDelta).toBeGreaterThan(0);
    await expect(surfaces.playingRow).not.toHaveCSS('box-shadow', 'none');
    await expect(surfaces.playingRow).not.toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
    await expectStableButtonHover(page, surfaces.albumArt);
    await expect(surfaces.albumArt).toHaveCSS('outline-style', 'none');
    await expectSlowActivationLights(trackModalActions.trackModal.playButtons.first());
    await globalPlayerActions.waitForPlaybackState({ paused: true });
    await trackModalActions.trackModal.playButtons.first().click();
    await globalPlayerActions.waitForPlaybackState({ paused: false });
    await expectAlbumPauseFirstClick(page, globalPlayerActions);
    await expect(surfaces.playerTitle).not.toHaveCSS('text-shadow', 'none');
    await trackModalActions.close();
  });

  await stepLogger.step('Apply regular and waveform seekbar geometry without changing playback identity', async () => {
    const playbackBeforeGeometry = await globalPlayerActions.readCurrentPlaybackSummary();

    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('appearance');
    await utilityAppearanceActions.waitForReady();
    await utilityAppearanceActions.saveCompactPlayerStyle('docked');
    await utilityAppearanceActions.saveSeekbarMode('default');
    await settingsModalAppBarActions.closeSettings();
    await globalPlayerActions.expectExpandedGeometry('regular');

    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('appearance');
    await utilityAppearanceActions.waitForReady();
    await utilityAppearanceActions.saveSeekbarMode('waveform');
    await settingsModalAppBarActions.closeSettings();
    await globalPlayerActions.expectExpandedGeometry('waveform');

    const playbackAfterGeometry = await globalPlayerActions.readCurrentPlaybackSummary();
    expect(playbackAfterGeometry.title).toBe(playbackBeforeGeometry.title);
    expect(playbackAfterGeometry.paused).toBe(playbackBeforeGeometry.paused);
  });

  await stepLogger.step('Force waveform geometry during loop editing and restore regular geometry on cancel', async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('appearance');
    await utilityAppearanceActions.waitForReady();
    await utilityAppearanceActions.saveSeekbarMode('default');
    await settingsModalAppBarActions.closeSettings();
    await globalPlayerActions.expectExpandedGeometry('regular');

    const playbackBeforeLoop = await globalPlayerActions.readCurrentPlaybackSummary();
    await globalPlayerActions.openLoopEditor();
    await globalPlayerActions.expectExpandedGeometry('waveform');
    const playbackDuringLoop = await globalPlayerActions.readCurrentPlaybackSummary();
    expect(playbackDuringLoop.title).toBe(playbackBeforeLoop.title);
    expect(playbackDuringLoop.paused).toBe(playbackBeforeLoop.paused);

    expect((await globalPlayerActions.cancelLoopEditorWithEscape()).requestCount).toBe(0);
    await globalPlayerActions.expectExpandedGeometry('regular');
    const playbackAfterLoop = await globalPlayerActions.readCurrentPlaybackSummary();
    expect(playbackAfterLoop.title).toBe(playbackBeforeLoop.title);
    expect(playbackAfterLoop.paused).toBe(playbackBeforeLoop.paused);
  });

  await stepLogger.step('Collapse to Docked and expand without changing playback identity', async () => {
    await navigationPanelActions.setArtistTreeFolded(false);
    const before = await globalPlayerActions.readCurrentPlaybackSummary();
    await expect(globalPlayerActions.globalPlayer.expandedPlaybackControls.previousButton).toHaveCount(0);
    await expect(globalPlayerActions.globalPlayer.expandedPlaybackControls.nextButton).toHaveCount(0);
    const docked = await globalPlayerActions.collapsePlayer('docked');
    expect(docked.player.height).toBe(72);
    expect(docked.player.width).toBe(320);
    expect(docked.rootClasses).toContain('has-docked-compact-player');
    await expect(globalPlayerActions.globalPlayer.compactPlayer.controls.previousButton).toBeHidden();
    await expect(globalPlayerActions.globalPlayer.compactPlayer.controls.nextButton).toBeHidden();
    await expect(globalPlayerActions.globalPlayer.compactPlayer.expand.root).toBeHidden();
    await expect(globalPlayerActions.globalPlayer.compactPlayer.controls.playPauseButton).toBeVisible();
    const during = await globalPlayerActions.readCurrentPlaybackSummary();
    expect(during.title).toBe(before.title);
    expect(during.paused).toBe(before.paused);
    await globalPlayerActions.expandPlayer();
    const after = await globalPlayerActions.readCurrentPlaybackSummary();
    expect(after.title).toBe(before.title);
    expect(after.paused).toBe(before.paused);
  });

  await stepLogger.step('Folded Artist Tree follows the saved docked compact-player behavior', async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('appearance');
    await utilityAppearanceActions.waitForReady();
    await utilityAppearanceActions.openSection('seekbar');
    await utilityAppearanceActions.saveDockedCompactPlayerBehavior('follow_sidebar');
    await settingsModalAppBarActions.closeSettings();

    await navigationPanelActions.setArtistTreeFolded(true);
    const followed = await globalPlayerActions.collapsePlayer('docked', { presentation: 'rail_play' });
    expect(followed.player.width).toBe(64);
    expect(followed.player.height).toBe(100);
    await expect(globalPlayerActions.globalPlayer.player).toHaveClass(/\bis-rail-compact\b/);
    await expect(globalPlayerActions.globalPlayer.compactPlayer.coverButton).toHaveCSS('opacity', '0');
    await expect(globalPlayerActions.globalPlayer.compactPlayer.coverButton).toHaveAttribute('tabindex', '-1');
    await expect(globalPlayerActions.globalPlayer.compactPlayer.controls.previousButton).toBeHidden();
    await expect(globalPlayerActions.globalPlayer.compactPlayer.controls.nextButton).toBeHidden();
    await expect(globalPlayerActions.globalPlayer.compactPlayer.controls.playPauseButton).toBeVisible();
    await expect(globalPlayerActions.globalPlayer.compactPlayer.expand.root).toBeHidden();
    await globalPlayerActions.expandPlayer();

    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('appearance');
    await utilityAppearanceActions.waitForReady();
    await utilityAppearanceActions.openSection('seekbar');
    await utilityAppearanceActions.saveDockedCompactPlayerBehavior('stay_docked');
    await settingsModalAppBarActions.closeSettings();

    const stayed = await globalPlayerActions.collapsePlayer('docked');
    expect(stayed.player.width).toBe(320);
    await expect(globalPlayerActions.globalPlayer.player).not.toHaveClass(/\bis-rail-compact\b/);
    await expect(globalPlayerActions.globalPlayer.compactPlayer.coverButton).toBeVisible();
    await expect(globalPlayerActions.globalPlayer.compactPlayer.controls.nextButton).toBeHidden();
    await expect(globalPlayerActions.globalPlayer.compactPlayer.controls.playPauseButton).toBeVisible();
    await globalPlayerActions.expandPlayer();
    await navigationPanelActions.setArtistTreeFolded(false);
  });

  await stepLogger.step('Save Floating in Appearance and collapse into its overlay layout', async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('appearance');
    await utilityAppearanceActions.waitForReady();
    await utilityAppearanceActions.saveCompactPlayerStyle('floating');
    await settingsModalAppBarActions.closeSettings();

    const floating = await globalPlayerActions.collapsePlayer('floating');
    expect(floating.player.width).toBe(96);
    expect(floating.player.height).toBe(96);
    expect(floating.player.x).toBeCloseTo(12, 0);
    // The initial position reserves the 105px control footprint plus its 8px margin.
    expect(page.viewportSize().height - floating.player.y - floating.player.height).toBeCloseTo(17, 0);
    expect(floating.rootClasses).toContain('has-floating-compact-player');
    expect(floating.expandOwnedByCompactShell).toBe(true);
    expect(floating.expand.x).toBeLessThan(floating.player.x);
    await expect(globalPlayerActions.globalPlayer.compactPlayer.controls.previousButton).toBeHidden();
    await expect(globalPlayerActions.globalPlayer.compactPlayer.controls.nextButton).toBeHidden();
    await expect(globalPlayerActions.globalPlayer.compactPlayer.coverButton)
      .toHaveAttribute('aria-label', 'Double-click to open album details');

    await expectStableButtonHover(page, globalPlayerActions.globalPlayer.compactPlayer.expand.root);
    await expect(globalPlayerActions.globalPlayer.compactPlayer.expand.root).toHaveCSS('border-top-width', '1px');
    await page.mouse.move(page.viewportSize().width / 2, page.viewportSize().height / 2);
    await surfaces.search.focus();
    await expect(globalPlayerActions.globalPlayer.player).toHaveCSS('border-top-width', '1px');
    const idleAppearance = (await globalPlayerActions.readViewCheckpoint()).floatingAppearance;
    expect(idleAppearance.borderColor).not.toBe('rgba(0, 0, 0, 0)');
    await globalPlayerActions.globalPlayer.player.hover();
    const hoverAppearance = (await globalPlayerActions.readViewCheckpoint()).floatingAppearance;
    expect(hoverAppearance.borderColor).toBe(idleAppearance.borderColor);
    expect(hoverAppearance.boxShadow).not.toBe(idleAppearance.boxShadow);
    await page.mouse.move(page.viewportSize().width / 2, page.viewportSize().height / 2);
    await globalPlayerActions.globalPlayer.compactPlayer.expand.root.focus();
    const focusAppearance = (await globalPlayerActions.readViewCheckpoint()).floatingAppearance;
    expect(focusAppearance.borderColor).toBe(idleAppearance.borderColor);
    expect(focusAppearance.coverBoxShadow).not.toBe(idleAppearance.coverBoxShadow);
    await globalPlayerActions.globalPlayer.compactPlayer.expand.root.blur();
  });

  await stepLogger.step('Distinguish Floating artwork activation from a bounded drag', async () => {
    await settingsModalAppBarActions.openSettings();
    await globalPlayerActions.globalPlayer.compactPlayer.coverButton.click();
    await expect(trackModalActions.trackModal.dialog).toBeHidden();
    await globalPlayerActions.globalPlayer.compactPlayer.coverButton.dblclick();
    const opened = await trackModalActions.waitForLoadedSummary();
    expect(opened.title).toContain(ALBUM.album);
    await trackModalActions.close();

    await settingsModalAppBarActions.waitForOpen();
    await settingsModalAppBarActions.closeSettings();
    const drag = await globalPlayerActions.dragFloatingPlayerTo('top-right');
    expect(drag.after.player.x).toBeGreaterThan(drag.before.player.x);
    expect(drag.after.player.x + drag.after.player.width).toBeLessThanOrEqual(drag.viewport.width - 3);
    expect(drag.after.player.y).toBeGreaterThanOrEqual(3);
    await expect(trackModalActions.trackModal.dialog).toBeHidden();
  });

  await stepLogger.step('Persist style across reload and exclude compact mode on narrow web', async () => {
    await page.reload();
    await galleryActions.waitForGalleryReady();
    await expect(globalPlayerActions.globalPlayer.documentRoot).toHaveAttribute('data-compact-player-style', 'floating');
    const restored = await globalPlayerActions.readViewCheckpoint();
    expect(restored.style).toBe('floating');

    await page.setViewportSize({ width: 800, height: 760 });
    await expect(globalPlayerActions.globalPlayer.collapse.root).toBeHidden();
    expect((await globalPlayerActions.readViewCheckpoint()).mode).toBe('expanded');

    await page.setViewportSize({ width: 1280, height: 760 });
    await expect(globalPlayerActions.globalPlayer.player).toHaveClass(/\bis-compact\b/);
    expect((await globalPlayerActions.readViewCheckpoint()).style).toBe('floating');
    await globalPlayerActions.expandPlayer();
  });
  // Mockup playback-elsewhere-status v003: Play stays pressable, never dimmed.
  await stepLogger.step('A second tab keeps a pressable Play icon rather than a Locked label', async () => {
    await galleryActions.selectAlbumDetailsByIdentity(ALBUM);
    await trackModalActions.waitForLoadedSummary();
    // A song the case has not reached: a double click starts it from its beginning, whatever the player holds by now.
    // The first song is 20 s long and has played since the first step: on a slow run the reload met its last moment,
    // it came back paused there (no sound before a press), and a double click on its own row played 0.05 s to its end.
    await trackModalActions.trackModal.trackTitleAt(UNREACHED_TRACK).dblclick();
    await globalPlayerActions.waitForPlaybackState({ paused: false });
    const peer = await page.context().newPage();
    try {
      await peer.goto(page.url());
      const peerSurfaces = new InteractionSurfaces(peer);
      await expect(peerSurfaces.play).toBeEnabled();
      await expect(peerSurfaces.play).not.toContainText('Locked');
      await expect(peerSurfaces.play).toHaveAttribute('aria-label', 'Play here');
      const peerPlayer = new GlobalPlayerActions(new GlobalPlayer(peer, testInfo));
      if ((await peerPlayer.readViewCheckpoint()).mode !== 'expanded') await peerPlayer.expandPlayer();
      await expect(peerPlayer.globalPlayer.loopAction).toHaveAttribute('data-loop-action-state', 'disabled');
      const dwell = await peerPlayer.expectScissorsStayFoldedOnPlayHover();
      expect(dwell.after.podBounds).toEqual(dwell.before.podBounds);
    } finally { await peer.close(); }
  });

});
