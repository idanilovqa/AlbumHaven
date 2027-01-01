import { expect, test as base } from '../support/baseFixtures.js';
import { PERFORMANCE_AUTH_USERNAME } from '../support/performanceAuthentication.js';
import { withRestoredAppearanceFixture } from '../helpers/appearanceFixture.js';
import { InteractionSurfaces, expectAnchorFollowsUnfold, expectPreviewOccludesControls, expectSharedOutlineGeometry, expectSelectionDragStaysInside } from '../poms/interactionSurfaces.js';
import { SettingsModalAppBarActions } from '../actions/settingsModalAppBarActions.js';
import { UtilityAppearanceActions } from '../actions/utilityAppearanceActions.js';
import { UtilityTabBarActions } from '../actions/utilityTabBarActions.js';
import { SettingsModalAppBar, readThemeColorChannels } from '../poms/settingsModalAppBar.js';
import { UtilityAppearanceTab } from '../poms/utilityAppearanceTab.js';
import { UtilityTabBar } from '../poms/utilityTabBar.js';

const test = base.extend({
  appearanceBaseline: [async ({ context, managedAppLifecycle }, use) => {
    await withRestoredAppearanceFixture({
      username: PERFORMANCE_AUTH_USERNAME, context, managedAppLifecycle,
    }, use);
  }, { auto: true }],
});

const CASE_ID = 'FTC-APPEARANCE-001';
// SETTINGS-NETZERO-01: Cancel closes Settings (an unsaved draft is discarded through the close button's dialog), so
// a test that keeps working reopens Settings on the same Appearance section and sees the saved values.
async function cancelAndReopenAppearance({ settingsModalAppBarActions, utilityTabBarActions, utilityAppearanceActions }, section) {
  await utilityAppearanceActions.cancel();
  await settingsModalAppBarActions.openSettings();
  await utilityTabBarActions.openTab('appearance');
  await utilityAppearanceActions.waitForReady();
  await utilityAppearanceActions.openSection(section);
  await expect(utilityAppearanceActions.utilityAppearanceTab.editorFooter.status).toHaveText('Saved to your account');
}
test.describe(() => {
test.use({ hasTouch: true });

test('FTC-SETTINGS-A01 shared search preserves the staged loop style and Save hydrates it before Settings opens', { tag: '@area:settings' }, async ({
  appearancePreferenceIsolation, galleryActions, globalPlayerActions, page, playbackEvidence, settingsModalAppBarActions, trackModalActions, utilityAppearanceActions, utilityTabBarActions,
}) => {
  const appearance = utilityAppearanceActions.utilityAppearanceTab;
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appearancePreferenceIsolation.capture();
  await settingsModalAppBarActions.openSettings();
  await utilityTabBarActions.openTab('appearance');
  await utilityAppearanceActions.waitForReady();
  await utilityAppearanceActions.expectSupportedDeviceControls();
  await utilityAppearanceActions.openSection('seekbar');
  const savedStyle = await appearance.liveLoopCluster.getAttribute('data-loop-control-style');
  const otherStyle = savedStyle === 'companion' ? 'capsule' : 'companion';
  await appearance.loopStyleButton(otherStyle).click();
  await expect(appearance.liveLoopCluster).toHaveAttribute('data-loop-control-style', savedStyle);
  const editor = await appearance.editor.elementHandle();
  await appearance.sidebar.search.fill('Album page');
  await expect(appearance.sectionButton('album-page')).toBeVisible();
  await expect(appearance.sectionButton('seekbar')).toBeHidden();
  await expect(appearance.loopStyleButton(otherStyle)).toHaveAttribute('aria-pressed', 'true');
  expect(await appearance.isRetainedEditor(editor)).toBe(true);
  await editor.dispose();
  await appearance.sidebar.search.fill('');
  await cancelAndReopenAppearance({ settingsModalAppBarActions, utilityTabBarActions, utilityAppearanceActions }, 'seekbar');
  await expect(appearance.loopStyleButton(savedStyle)).toHaveAttribute('aria-pressed', 'true');
  await utilityAppearanceActions.expectSupportedDeviceControls();
  await appearance.loopStyleButton('companion').click();
  if (savedStyle !== 'companion') await utilityAppearanceActions.save();
  await utilityAppearanceActions.openSection('backgrounds');
  await utilityAppearanceActions.choosePalette('harbor-mint');
  await utilityAppearanceActions.save();
  await page.reload();
  await galleryActions.waitForGalleryReady();
  await expect(appearance.liveLoopCluster).toHaveAttribute('data-loop-control-style', 'companion');
  await settingsModalAppBarActions.openSettings();
  await utilityTabBarActions.openTab('appearance');
  await utilityAppearanceActions.waitForReady();
  await utilityAppearanceActions.openSection('seekbar');
  await expect(appearance.loopStyleButton('companion')).toHaveAttribute('aria-pressed', 'true');
  await utilityAppearanceActions.expectSupportedDeviceControls();
  const desktopSeekbarMode = await appearance.seekbarModeInput('waveform').isChecked() ? 'waveform' : 'default';
  const mobileSeekbarMode = desktopSeekbarMode === 'waveform' ? 'default' : 'waveform';
  await appearance.deviceButton('Mobile').click();
  await appearance.customMobileMode.click();
  await expect(appearance.loopStyleButton('capsule')).toHaveCount(0);
  await expect(appearance.loopStyleButton('companion')).toHaveCount(0);
  await utilityAppearanceActions.selectSeekbarMode(mobileSeekbarMode);
  await utilityAppearanceActions.save();
  await expect(appearance.liveLoopCluster).toHaveAttribute('data-loop-control-style', 'companion');
  await page.reload();
  await galleryActions.waitForGalleryReady();
  await expect(appearance.liveLoopCluster).toHaveAttribute('data-loop-control-style', 'companion');
  await settingsModalAppBarActions.openSettings();
  await utilityTabBarActions.openTab('appearance');
  await utilityAppearanceActions.waitForReady();
  await utilityAppearanceActions.openSection('seekbar');
  await expect(appearance.seekbarModeInput(desktopSeekbarMode)).toBeChecked();
  await appearance.deviceButton('Mobile').click();
  await expect(appearance.customMobileMode).toHaveAttribute('aria-pressed', 'true');
  await expect(appearance.seekbarModeInput(mobileSeekbarMode)).toBeChecked();
  await expect(appearance.loopStyleButton('capsule')).toHaveCount(0);
  await expect(appearance.loopStyleButton('companion')).toHaveCount(0);
  await appearance.deviceButton('Web / Desktop').click();
  await expect(appearance.seekbarModeInput(desktopSeekbarMode)).toBeChecked();
  await expect(appearance.loopStyleButton('companion')).toHaveAttribute('aria-pressed', 'true');
  await utilityAppearanceActions.expectSupportedDeviceControls();
  await appearance.editorFooter.reset.root.click();
  await expect(appearance.loopStyleButton('capsule')).toHaveAttribute('aria-pressed', 'true');
  await expect(appearance.liveLoopCluster).toHaveAttribute('data-loop-control-style', 'companion');
  await cancelAndReopenAppearance({ settingsModalAppBarActions, utilityTabBarActions, utilityAppearanceActions }, 'seekbar');
  await expect(appearance.loopStyleButton('companion')).toHaveAttribute('aria-pressed', 'true');
  await settingsModalAppBarActions.closeSettings();
  await galleryActions.selectAlbumDetailsByIdentity({ artist: 'Album Haven Last.fm Fixture', album: 'Signed Scrobble Journey', year: '2026' });
  const playbackMark = await playbackEvidence.playbackMark();
  const touchTrack = await trackModalActions.playTrackAt(0);
  const renderedAudio = await playbackEvidence.waitForTrackPlaybackEvidence({ after: playbackMark, path: touchTrack.path });
  expect(renderedAudio.nonZeroSamples).toBeGreaterThan(0);
  expect(renderedAudio.renderedFrameDelta).toBeGreaterThan(0);
  await trackModalActions.close();
  await globalPlayerActions.waitForFullTrackTiming();
  for (const style of ['companion', 'capsule']) {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('appearance');
    await utilityAppearanceActions.waitForReady();
    await utilityAppearanceActions.openSection('seekbar');
    await appearance.loopStyleButton(style).click();
    if (await appearance.liveLoopCluster.getAttribute('data-loop-control-style') !== style) await utilityAppearanceActions.save();
    await settingsModalAppBarActions.closeSettings();
    await expect(appearance.liveLoopCluster).toHaveAttribute('data-loop-control-style', style);
    await globalPlayerActions.verifyTouchLoopCreationAndCancel();
  }
});
});
const PLAYER_COLORS = Object.freeze({
  surfaceStart: '#123456',
  surfaceEnd: '#234567',
  controlFill: '#345678',
  controlBorder: '#456789',
  pairedControlFill: '#51A1C4',
  pairedControlBorder: '#2F91D1',
  waveformFill: '#56789A',
  waveformEdge: '#6789AB',
  pairedControlFill: '#51A1C4',
  pairedControlBorder: '#2F91D1',
  handle: '#789ABC',
});
const INTERACTION_COLORS = Object.freeze({
  navigationHover: 'rgb(49, 70, 93)',
  navigationSelected: 'rgb(63, 95, 126)',
  itemHover: 'rgb(39, 56, 75)',
  itemBorder: 'rgb(134, 183, 239)',
  itemPressed: 'rgb(32, 50, 70)',
  focus: 'rgb(134, 183, 239)',
});

test(`${CASE_ID} applies every Appearance control family to real UI and preserves it across reload`, { tag: '@area:responsive-visual' }, async ({
  appearancePreferenceIsolation,
  artistFamilyActions,
  galleryActions,
  navigationPanelActions,
  page,
  settingsModalAppBarActions,
  searchToolbarActions,
  stepLogger,
  utilityAppearanceActions,
  utilityTabBarActions,
}) => {
  const surfaces = new InteractionSurfaces(page);
  test.setTimeout(240000);
  const appearance = utilityAppearanceActions.utilityAppearanceTab;
  let savedSnapshot;
  let savedBeforePreview;
  let mainPreview;

  await stepLogger.step('Preview Main live while account preferences and other drafts stay isolated', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await appearancePreferenceIsolation.capture();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('appearance');
    await utilityAppearanceActions.waitForReady();
    expect((await utilityAppearanceActions.readSummary()).sectionLabels)
      .toEqual(['Main elements', 'Player & Seekbar', 'Selection & Hover', 'Alerts', 'Album page']);
    savedBeforePreview = await appearance.readSavedPreferences();

    await expect(appearance.customizePlayerButton).toHaveCount(0);
    await expect(appearance.customizePlayerHelp).toBeVisible();
    await utilityAppearanceActions.openSection('seekbar');
    await expect(appearance.editorHeading).toHaveText('Player & Seekbar');
    await appearance.matchPaletteButton.click();
    await expect(appearance.matchPaletteButton).toHaveAttribute('aria-pressed', 'true');
    await utilityAppearanceActions.openSection('backgrounds');
    await expect(appearance.matchPlayerButton).toHaveCount(0);
    await utilityAppearanceActions.choosePalette('paper', 1);
    mainPreview = await utilityAppearanceActions.readAppliedStyleSnapshot();
    expect(mainPreview).toMatchObject({ palette: 'paper', mode: 'light',
      tokens: { 'main-surface': '#FFFFFF', 'panel-background': '#E6E6E6' },
      body: { backgroundColor: 'rgb(255, 255, 255)' },
      appBar: { backgroundColor: 'rgb(230, 230, 230)' },
    });
    const mainSticky = await utilityAppearanceActions
      .readStickyPreviewCheckpoint(appearance.mainPreviewColumn);
    expect(mainSticky.scrollTop).toBeGreaterThan(100);
    expect(mainSticky.previewTop).toBeGreaterThanOrEqual(mainSticky.viewportTop);
    expect(mainSticky.previewTop).toBeLessThanOrEqual(mainSticky.viewportTop + 24);
    expect(mainSticky.previewBottom).toBeLessThanOrEqual(mainSticky.viewportBottom);
    await utilityAppearanceActions.openSection('seekbar');
    await utilityAppearanceActions.selectSeekbarMode('default');
    await expect(appearance.playerThemeButton('midnight-blue')).toBeVisible();
    await expect(appearance.recentSetsHeading).toBeVisible();
    await expect(appearance.playerSurfaceModeButton('gradient')).toBeVisible();
    await expect(appearance.playerTabButton('controls')).toBeVisible();
    await expect(appearance.compactStyleButton('floating')).toBeVisible();
    await expect(appearance.waveformHex('fill')).toHaveCount(0);
    await expect(appearance.playerTabButton('waveform')).toHaveCount(0);

    await utilityAppearanceActions.choosePlayerTheme('midnight-blue');
    const beforeSave = await utilityAppearanceActions.readAppliedStyleSnapshot();
    expect(beforeSave.palette).toBe(mainPreview.palette);
    expect(beforeSave.tokens).toEqual(mainPreview.tokens);
    expect(beforeSave.appBar.brandLabel).toEqual(mainPreview.appBar.brandLabel);
    expect(beforeSave.player).toEqual(mainPreview.player);
    expect(await appearance.readSavedPreferences()).toEqual(savedBeforePreview);
  });

  await stepLogger.step('Preview every alert severity and both album states without saving preview state', async () => {
    await utilityAppearanceActions.openSection('alerts');
    await utilityAppearanceActions.selectAlertFamily('signal');
    for (const severity of ['error', 'warning', 'info']) {
      await utilityAppearanceActions.selectAlertPreviewSeverity(severity);
    }

    await utilityAppearanceActions.openSection('album-page');
    for (const layout of ['classic_bar', 'stacked_bar', 'editorial_canvas']) {
      await utilityAppearanceActions.selectAlbumLayout(layout);
    }
    await utilityAppearanceActions.selectAlbumPreviewState('missing');
    await expect(appearance.albumPreviewFileActions).toHaveCount(2);
    await expect(appearance.albumPreviewFileActions.nth(0)).toBeDisabled();
    await expect(appearance.albumPreviewFileActions.nth(1)).toBeDisabled();
    await expect(appearance.albumPreviewMissingContent).toBeVisible();
    await expect(appearance.albumPreviewPresentContent).toBeHidden();
    await utilityAppearanceActions.selectAlbumPreviewState('present');
    await expect(appearance.albumPreviewFileActions.nth(0)).toBeEnabled();
    await expect(appearance.albumPreviewFileActions.nth(1)).toBeEnabled();
    await expect(appearance.albumPreviewPresentContent).toBeVisible();
    await expect(appearance.albumPreviewMissingContent).toBeHidden();

    await utilityAppearanceActions.setAlbumPlayingRowAnimation(true);
    const animatedRow = await utilityAppearanceActions.readAlbumPlayingRowAppearance();
    expect(animatedRow.outlineColor).not.toBe('rgba(0, 0, 0, 0)');
    expect(animatedRow.perimeter.animationName).toBe('appearance-track-spectrum');
    expect(animatedRow.perimeter.backgroundImage).toContain('conic-gradient');
    expect(animatedRow.perimeter.display).not.toBe('none');
    expect(`${animatedRow.perimeter.maskComposite} ${animatedRow.perimeter.webkitMaskComposite}`)
      .toMatch(/exclude|xor/);
    expect(animatedRow.perimeter.opacity).toBe('0.55');
    expect(animatedRow.perimeter.paddingTop).toBe('1px');
    expect(animatedRow.perimeter.transform).toBe('none');

    await utilityAppearanceActions.setAlbumPlayingRowAnimation(false);
    const staticRow = await utilityAppearanceActions.readAlbumPlayingRowAppearance();
    expect(staticRow.outlineColor).toBe(animatedRow.outlineColor);
    expect(staticRow.perimeter.display).toBe('none');
    await utilityAppearanceActions.setAlbumPlayingRowAnimation(true);
  });

  await stepLogger.step('Override one value through every Player and Seekbar control group', async () => {
    await utilityAppearanceActions.openSection('seekbar');
    const matchPalette = appearance.matchPaletteButton;
    await matchPalette.click();
    await expect(matchPalette).toHaveAttribute('aria-pressed', 'true');
    const customPlayer = appearance.customPlayerColorsButton;
    await customPlayer.click();
    await expect(customPlayer).toHaveAttribute('aria-pressed', 'true');
    await utilityAppearanceActions.choosePlayerTheme('midnight-blue');
    await utilityAppearanceActions.selectPlayerSurfaceMode('solid');
    await utilityAppearanceActions.selectPlayerSurfaceMode('gradient');
    await utilityAppearanceActions.setPlayerStyleColor('surface.start', PLAYER_COLORS.surfaceStart);
    await utilityAppearanceActions.setPlayerStyleColor('surface.end', PLAYER_COLORS.surfaceEnd);
    await utilityAppearanceActions.setPlayerAngle(137);
    await utilityAppearanceActions.selectPlayerTab('controls');
    await utilityAppearanceActions.setPlayerStyleColor('controls.fill', PLAYER_COLORS.controlFill);
    await utilityAppearanceActions.setPlayerStyleColor('controls.border', PLAYER_COLORS.controlBorder);

    await utilityAppearanceActions.selectSeekbarMode('waveform');
    await expect(appearance.playerTabPanel('controls', 'player')).toBeVisible();
    await expect(appearance.playerTabPanel('waveform', 'waveform')).toBeVisible();
    await utilityAppearanceActions.selectPlayerTab('waveform');
    await utilityAppearanceActions.setWaveformColor('fill', PLAYER_COLORS.waveformFill);
    await utilityAppearanceActions.setWaveformColor('edge', PLAYER_COLORS.waveformEdge);
    await utilityAppearanceActions.selectPlayerTab('handles');
    await expect(appearance.playerTabPanel('controls', 'player')).toBeVisible();
    await expect(appearance.playerTabPanel('handles', 'waveform')).toBeVisible();
    await utilityAppearanceActions.setPlayerStyleColor('handles.color', PLAYER_COLORS.handle);
    await expect(appearance.playerLivePreview).toHaveAttribute('data-show-handles', 'true');
    await utilityAppearanceActions.selectCompactPlayerStyle('floating');
    const playerSticky = await utilityAppearanceActions
      .readStickyPreviewCheckpoint(appearance.playerPreviewDock);
    expect(playerSticky.scrollTop).toBeGreaterThan(100);
    expect(playerSticky.previewTop).toBeGreaterThanOrEqual(playerSticky.viewportTop);
    expect(playerSticky.previewTop).toBeLessThanOrEqual(playerSticky.viewportTop + 24);
    expect(playerSticky.previewBottom).toBeLessThanOrEqual(playerSticky.viewportBottom);
    await expectPreviewOccludesControls(appearance.playerPreviewDock);
  });

  await stepLogger.step('Override selection accent plus all five hover and interaction states', async () => {
    await utilityAppearanceActions.openSection('selection-accent');
    const accentEnabled = (await utilityAppearanceActions.readPreviewStyles())['navigation-selected'];
    expect(accentEnabled.borders).toEqual(Array(4).fill('1px solid rgb(184, 189, 197)'));
    expect(accentEnabled.boxShadow).toMatch(/ 3px 0px 0px 0px inset$/);
    await utilityAppearanceActions.setSelectionAccentEnabled(false);
    const accentDisabled = (await utilityAppearanceActions.readPreviewStyles())['navigation-selected'];
    expect(accentDisabled.borders).toEqual(accentEnabled.borders);
    expect([accentDisabled.width, accentDisabled.height]).toEqual([accentEnabled.width, accentEnabled.height]);
    expect(accentDisabled.boxShadow).toBe(accentEnabled.boxShadow.replace(' 3px ', ' 0px '));
    await utilityAppearanceActions.setSelectionAccentEnabled(true);
    const accentRestored = (await utilityAppearanceActions.readPreviewStyles())['navigation-selected'];
    expect(accentRestored.borders).toEqual(accentEnabled.borders);
    expect([accentRestored.width, accentRestored.height]).toEqual([accentEnabled.width, accentEnabled.height]);
    expect(accentRestored.boxShadow).toBe(accentEnabled.boxShadow);
    await utilityAppearanceActions.chooseSelectionAccent('#22D3EE');
    await utilityAppearanceActions.setSelectionAccent('#A1B2C3');
    await utilityAppearanceActions.setInteractionFamily('blue');
    const preview = await utilityAppearanceActions.readPreviewStyles();
    expect(preview['navigation-hover'].backgroundColor).toBe(INTERACTION_COLORS.navigationHover);
    expect(preview['navigation-selected'].backgroundColor).toBe(INTERACTION_COLORS.navigationSelected);
    expect(preview['navigation-selected'].boxShadow).toBe('rgb(161, 178, 195) 3px 0px 0px 0px inset');
    expect(preview['navigation-selected'].borders).toEqual(accentEnabled.borders);
    expect(preview['item-hover-background'].backgroundColor).toBe(INTERACTION_COLORS.itemHover);
    expect(preview['item-outline'].borderColor).toBe(INTERACTION_COLORS.focus);
    expect(preview['item-outline'].outlineColor).toBe(INTERACTION_COLORS.focus);
    expect(preview['item-pressed'].backgroundColor).toBe(INTERACTION_COLORS.itemPressed);
    const beforeSave = await utilityAppearanceActions.readAppliedStyleSnapshot();
    expect(beforeSave).toMatchObject({
      palette: mainPreview.palette,
      mode: mainPreview.mode,
      compactPlayerStyle: mainPreview.compactPlayerStyle,
      alertFamily: mainPreview.alertFamily,
      albumDetailsLayout: mainPreview.albumDetailsLayout,
      albumPlayingRowAnimation: mainPreview.albumPlayingRowAnimation,
      selectionAccentColor: mainPreview.selectionAccentColor,
      selectionAccentWidth: mainPreview.selectionAccentWidth,
      tokens: mainPreview.tokens,
      body: mainPreview.body,
      navigationRail: mainPreview.navigationRail,
      player: mainPreview.player,
      playButton: mainPreview.playButton,
      timeline: mainPreview.timeline,
      coverButton: mainPreview.coverButton,
      loopSelection: mainPreview.loopSelection,
      appBar: { backgroundColor: mainPreview.appBar.backgroundColor,
        brandLabel: mainPreview.appBar.brandLabel },
    });
    expect(await appearance.readSavedPreferences()).toEqual(savedBeforePreview);
    await utilityAppearanceActions.save();
  });

  await stepLogger.step('Apply the saved colors to real shell, navigation, and player elements', async () => {
    await expect(appearance.appBar.notificationGlyphDefaultImage).toHaveCSS('opacity', '0');
    savedSnapshot = await utilityAppearanceActions.readAppliedStyleSnapshot();
    expect(savedSnapshot).toMatchObject({
      palette: 'paper',
      mode: 'light',
      compactPlayerStyle: 'floating',
      alertFamily: 'signal',
      albumDetailsLayout: 'editorial_canvas',
      albumPlayingRowAnimation: 'enabled',
      selectionAccentColor: '#A1B2C3',
      selectionAccentWidth: '3px',
    });
    expect(savedSnapshot.tokens).toMatchObject({
      'main-surface': '#FFFFFF',
      'panel-background': '#E6E6E6',
      'player-surface-start': PLAYER_COLORS.surfaceStart,
      'player-surface-end': PLAYER_COLORS.surfaceEnd,
      'player-surface-angle': '137deg',
      play: PLAYER_COLORS.pairedControlFill,
      'player-control-border': PLAYER_COLORS.pairedControlBorder,
      'waveform-fill': PLAYER_COLORS.waveformFill,
      'waveform-edge': PLAYER_COLORS.waveformEdge,
      'player-handle': PLAYER_COLORS.handle,
      'item-hover': '#31465D',
      'item-selected': '#3F5F7E',
      'item-action-hover-background': '#27384B',
      'item-action-pressed': '#203246',
      'interaction-outline': '#86B7EF',
    });
    expect(savedSnapshot.body.backgroundColor).toBe('rgb(255, 255, 255)');
    expect(savedSnapshot.appBar.backgroundColor).toBe('rgb(230, 230, 230)');
    expect(savedSnapshot.appBar.brandArt).toEqual({ filter: 'brightness(0)', opacity: '0.78' });
    expect(savedSnapshot.appBar.brandLabel.backgroundColor).toBe('rgb(81, 161, 196)');
    expect(savedSnapshot.appBar.notificationGlyph.imageOpacity).toBe('0');
    expect(savedSnapshot.appBar.notificationGlyph.pseudoBackgroundColor).toBe('rgb(32, 33, 36)');
    expect(savedSnapshot.appBar.notificationGlyph.pseudoMaskImage).not.toBe('none');
    expect(savedSnapshot.appBar.notificationGlyph).toMatchObject({ width: '20px', height: '20px' });
    expect(savedSnapshot.navigationRail.backgroundColor).toBe('rgb(230, 230, 230)');
    expect(savedSnapshot.selectedAppearanceItem.backgroundColor).toBe(INTERACTION_COLORS.navigationSelected);
    expect(savedSnapshot.selectedAppearanceAccent).toMatchObject({
      backgroundColor: 'rgb(161, 178, 195)', width: '3px', content: '""',
      display: 'block', visibility: 'visible', opacity: '1', top: '0px', bottom: '0px', left: '0px',
    });
    expect(parseFloat(savedSnapshot.selectedAppearanceAccent.height)).toBeGreaterThan(0);
    expect(savedSnapshot.player.backgroundImage).toContain('137deg');
    expect(savedSnapshot.player.backgroundImage).toContain('rgb(18, 52, 86)');
    expect(savedSnapshot.player.backgroundImage).toContain('rgb(35, 69, 103)');
    expect(savedSnapshot.playButton.backgroundColor).toBe('rgb(81, 161, 196)');
    expect(savedSnapshot.playButton.borderColor).toBe('rgb(47, 145, 209)');
    expect(savedSnapshot.timeline.accentColor).toBe('rgb(86, 120, 154)');
    expect(savedSnapshot.coverButton.borderColor).toBe('rgb(103, 137, 171)');
    expect(savedSnapshot.loopSelection.borderLeftColor).toBe('rgb(120, 154, 188)');
    expect(savedSnapshot.loopSelection.borderRightColor).toBe('rgb(120, 154, 188)');
    expect(savedSnapshot.loopSelection.backgroundColor).toMatch(
      /rgba\(120,\s*154,\s*188,\s*0\.1\)|color\(srgb\s+0\.470588\s+0\.603922\s+0\.737255\s*\/\s*0\.1\)/,
    );
    expect(savedSnapshot.loopSelection.boxShadow).toMatch(
      /rgb\(120,\s*154,\s*188\)|color\(srgb\s+0\.470588\s+0\.603922\s+0\.737255/,
    );
  });

  await stepLogger.step('Apply palette integration tokens to real shell components and Artist Family controls', async () => {
    await settingsModalAppBarActions.closeSettings();
    const galleryOptionsIdle = await galleryActions.galleryPage.readGalleryOptionsAppearance();
    expect(galleryOptionsIdle).toEqual({
      backgroundColor: 'rgb(244, 245, 246)',
      borderColor: 'rgb(184, 189, 197)',
      color: 'rgb(32, 33, 36)',
    });
    await galleryActions.galleryPage.galleryOptionsButton.hover();
    const galleryOptionsHover = await galleryActions.galleryPage.readGalleryOptionsAppearance();
    // The desktop Gallery control is #F4F5F6; light hover mixes 85% of it with 15% white.
    expect(galleryOptionsHover.backgroundColor).toBe('color(srgb 0.963333 0.966667 0.97)');
    expect(galleryOptionsHover.borderColor).toBe(INTERACTION_COLORS.itemBorder);

    await navigationPanelActions.selectSidebarArtistByName('Neal Morse');
    await artistFamilyActions.waitForViewReady('Neal Morse');
    await artistFamilyActions.expand();
    await artistFamilyActions.waitForPrimaryChipActive('Neal Morse');
    await artistFamilyActions.selectOnlyChipByName('Neal Morse');
    const familySelected = await artistFamilyActions.artistFamily.readAppearanceCheckpoint();
    expect(familySelected.box.backgroundColor).toBe('rgb(255, 255, 255)');
    expect(familySelected.box.borderColor).toBe('rgb(184, 189, 197)');
    expect(familySelected.primary.backgroundColor).toBe('color(srgb 0.294118 0.756863 0.45098 / 0.2)');
    expect(familySelected.primary.borderColor).toBe('rgb(75, 193, 115)');
    expect(familySelected.primary.markerVisible).toBe('visible');
    expect(familySelected.firstInactive.markerVisible).toBe('hidden');
    expect(familySelected.firstInactive.borderColor).toBe('rgb(184, 189, 197)');
    // Paper uses white cards, #F4F5F6 controls and #202124 ink; the saved play fill is #51A1C4.
    expect(familySelected.primary.badgeBackground).toBe('color(srgb 0.877176 0.933647 0.958353)');
    expect(familySelected.firstInactive.badgeBackground).toBe('color(srgb 0.823843 0.827765 0.832941)');
    for (const row of [familySelected.primary, familySelected.firstInactive]) {
      expect(row.height).toBe(60);
      expect(row.borderWidth).toBe('1px');
      expect(row.boxShadow).toBe('none');
      expect(row.thumbnailWidth).toBe(48);
      expect(row.thumbnailHeight).toBe(48);
      expect(row.badgeWidth).toBe(44);
      expect(row.badgeHeight).toBe(32);
    }
    const inactiveName = await artistFamilyActions.artistFamily.firstInactiveChip
      .getAttribute('data-gallery-family-artist');
    expect(inactiveName).toBeTruthy();
    const familyHover = await artistFamilyActions.readChipHoverState(inactiveName);
    expect(familyHover.before.backgroundColor).toBe(familySelected.firstInactive.backgroundColor);
    expect(familyHover.after.backgroundColor).not.toBe(familyHover.before.backgroundColor);
    const [rowFill, text, panel] = familyHover.after.rowFill;
    const expectedFill = readThemeColorChannels(rowFill || `color-mix(in srgb, ${text} 8%, ${panel})`);
    readThemeColorChannels(familyHover.after.backgroundColor).forEach((channel, index) => {
      expect(Math.abs(channel - expectedFill[index]), 'an artist row takes the dropdown rows\' fill').toBeLessThanOrEqual(1);
    });
    expect(familyHover.after.labelDecoration).toBe('none');
    await artistFamilyActions.expectSwitchRowsWithoutFill();

    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('appearance');
    await utilityAppearanceActions.waitForReady();
  });

  await stepLogger.step('Restore the saved complete player set from Recent sets', async () => {
    await utilityAppearanceActions.openSection('seekbar');
    await utilityAppearanceActions.selectPlayerTab('waveform');
    await utilityAppearanceActions.chooseRecentWaveformColor('fill', PLAYER_COLORS.waveformEdge);
    await cancelAndReopenAppearance({ settingsModalAppBarActions, utilityTabBarActions, utilityAppearanceActions }, 'seekbar');
    await utilityAppearanceActions.selectPlayerTab('waveform');
    await expect(appearance.waveformHex('fill')).toHaveValue(PLAYER_COLORS.waveformFill);
    await utilityAppearanceActions.choosePlayerTheme('classic-green');
    await expect(appearance.playerStyleHex('surface.start')).not.toHaveValue(PLAYER_COLORS.surfaceStart);
    const latestSet = appearance.latestPlayerSetButton;
    await expect(latestSet).toBeVisible();
    await latestSet.click();
    await expect(appearance.playerStyleHex('surface.start')).toHaveValue(PLAYER_COLORS.surfaceStart);
    await expect(appearance.playerStyleHex('surface.end')).toHaveValue(PLAYER_COLORS.surfaceEnd);
    await expect(appearance.playerAngleInput).toHaveValue('137');
    await expect(appearance.playerSurfaceModeButton('gradient')).toHaveAttribute('aria-pressed', 'true');
    await expect(appearance.playerStyleHex('controls.fill')).toHaveValue(PLAYER_COLORS.pairedControlFill);
    await expect(appearance.playerStyleHex('controls.border')).toHaveValue(PLAYER_COLORS.pairedControlBorder);
    await expect(appearance.waveformHex('fill')).toHaveValue(PLAYER_COLORS.waveformFill);
    await expect(appearance.waveformHex('edge')).toHaveValue(PLAYER_COLORS.waveformEdge);
    await expect(appearance.playerStyleHex('handles.color')).toHaveValue(PLAYER_COLORS.handle);
    await expect(appearance.compactStyleButton('floating')).toHaveAttribute('aria-pressed', 'true');
    // Restoring the saved aggregate leaves no pending work to save; Cancel stays enabled to close Settings.
    await expect(appearance.editorFooter.secondary.root).toBeEnabled();
    await expect(appearance.editorFooter.primary.root).toBeDisabled();
    await expect(appearance.editorFooter.status).toHaveText('Saved to your account');
  });

  await stepLogger.step('Keep other pending pages while Reset affects only Player and Seekbar', async () => {
    await utilityAppearanceActions.openSection('backgrounds');
    await utilityAppearanceActions.choosePalette('steelblue', 2);
    await utilityAppearanceActions.openSection('seekbar');
    await utilityAppearanceActions.choosePlayerTheme('soft-black');
    await appearance.editorFooter.reset.root.click();
    await expect(appearance.editorFooter.status).toHaveText('Unsaved appearance changes');
    await utilityAppearanceActions.openSection('backgrounds');
    await expect(appearance.paletteButton('steelblue')).toHaveAttribute('aria-pressed', 'true');
    await cancelAndReopenAppearance({ settingsModalAppBarActions, utilityTabBarActions, utilityAppearanceActions }, 'backgrounds');
    await expect(appearance.paletteButton('paper')).toHaveAttribute('aria-pressed', 'true');
    const cancelled = await utilityAppearanceActions.readAppliedStyleSnapshot();
    expect(cancelled.palette).toBe(savedSnapshot.palette);
    expect(cancelled.tokens).toEqual(savedSnapshot.tokens);
    expect(cancelled.appBar.brandLabel).toEqual(savedSnapshot.appBar.brandLabel);
  });

  await stepLogger.step('Use theme interactions, then use Cancel to restore the saved set', async () => {
    await utilityAppearanceActions.openSection('selection-accent');
    await appearance.useThemeInteractionsButton.click();
    const interactionRoles = [
      'item_hover',
      'item_selected',
      'button_hover_background',
      'item_outline',
      'button_pressed',
    ];
    for (const role of interactionRoles) {
      await expect(appearance.interactionColorButton(role, 'blue')).toHaveAttribute('aria-pressed', 'false');
    }
    await cancelAndReopenAppearance({ settingsModalAppBarActions, utilityTabBarActions, utilityAppearanceActions }, 'selection-accent');
    for (const role of interactionRoles) {
      await expect(appearance.interactionColorButton(role, 'blue')).toHaveAttribute('aria-pressed', 'true');
    }
    const restored = await utilityAppearanceActions.readPreviewStyles();
    expect(restored['navigation-hover'].backgroundColor).toBe(INTERACTION_COLORS.navigationHover);
  });

  await stepLogger.step('SETTINGS-NETZERO-01: Cancel asks the close button\'s question for a real change only', async () => {
    await utilityAppearanceActions.openSection('backgrounds');
    await expect(appearance.editorFooter.status).toHaveText('Saved to your account');
    const { palette: savedPalette, panel: savedPanel } = await appearance.readPressedPalette();
    await utilityAppearanceActions.choosePalette('black', 0);
    await expect(appearance.editorFooter.status).toHaveText('Unsaved appearance changes');
    for (const [name, control] of [['Cancel', appearance.editorFooter.secondary.root],
      ['the close button', settingsModalAppBarActions.settingsModalAppBar.closeButton]]) {
      await expect(control, `${name} is enabled`).toBeEnabled();
      await control.click();
      await expect(appearance.appConfirmDialog.title, `${name} asks`).toHaveText('Discard appearance changes?');
      await expect(appearance.appConfirmDialog.cancelButton).toHaveText('Keep editing');
      await expect(appearance.appConfirmDialog.acceptButton).toHaveText('Discard changes');
      await appearance.appConfirmDialog.cancelButton.click();
      await expect(appearance.appConfirmDialog.overlay).toBeHidden();
      await expect(appearance.settingsModal, `Keep editing after ${name} keeps Settings`).toBeVisible();
      await expect(appearance.paletteButton('black')).toHaveAttribute('aria-pressed', 'true');
    }
    // Back to the saved palette: the edits add up to the saved state, so Cancel closes at once.
    await utilityAppearanceActions.choosePalette(savedPalette, savedPanel);
    await expect(appearance.editorFooter.status).toHaveText('Saved to your account');
    await appearance.editorFooter.secondary.root.click();
    await expect(appearance.settingsModal).toBeHidden();
    await expect(appearance.appConfirmDialog.overlay).toBeHidden();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('appearance');
    await utilityAppearanceActions.waitForReady();
    await utilityAppearanceActions.openSection('backgrounds');
    await expect(appearance.paletteButton(savedPalette)).toHaveAttribute('aria-pressed', 'true');
  });

  await stepLogger.step('Use the app confirmation dialog to keep or discard an unsaved draft', async () => {
    await utilityAppearanceActions.openSection('backgrounds');
    await utilityAppearanceActions.choosePalette('black', 0);
    await utilityTabBarActions.utilityTabBar.tabByKey('rules').click();
    await expect(appearance.appConfirmDialog.overlay).toBeVisible();
    const confirmationStack = await appearance.appConfirmDialog
      .readStackingCheckpoint('#utility-modal');
    expect(confirmationStack.confirmationZIndex).toBeGreaterThan(confirmationStack.underlyingZIndex);
    expect(confirmationStack.confirmationOwnsTopElement).toBe(true);
    await expect(appearance.appConfirmDialog.message)
      .toHaveText('Your unsaved Appearance changes will be lost.');
    await expect(appearance.appConfirmDialog.cancelButton).toHaveText('Keep editing');
    await appearance.appConfirmDialog.cancelButton.click();
    await utilityTabBarActions.waitForTabActive('appearance');
    await expect(appearance.paletteButton('black')).toHaveAttribute('aria-pressed', 'true');

    await utilityTabBarActions.utilityTabBar.tabByKey('rules').click();
    await expect(appearance.appConfirmDialog.overlay).toBeVisible();
    await expect(appearance.appConfirmDialog.acceptButton).toHaveText('Discard changes');
    await appearance.appConfirmDialog.acceptButton.click();
    await utilityTabBarActions.waitForTabActive('rules');
    const discarded = await utilityAppearanceActions.readAppliedStyleSnapshot();
    expect(discarded.palette).toBe(savedSnapshot.palette);
    expect(discarded.tokens).toEqual(savedSnapshot.tokens);
    expect(discarded.appBar.brandLabel).toEqual(savedSnapshot.appBar.brandLabel);
  });

  await stepLogger.step('Reload and hydrate the same account-owned colors from Postgres', async () => {
    await page.reload();
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('appearance');
    await utilityAppearanceActions.waitForReady();
    const reloaded = await utilityAppearanceActions.readAppliedStyleSnapshot();
    expect(reloaded.palette).toBe(savedSnapshot.palette);
    expect(reloaded.mode).toBe(savedSnapshot.mode);
    expect(reloaded.compactPlayerStyle).toBe(savedSnapshot.compactPlayerStyle);
    expect(reloaded.alertFamily).toBe(savedSnapshot.alertFamily);
    expect(reloaded.albumDetailsLayout).toBe(savedSnapshot.albumDetailsLayout);
    expect(reloaded.albumPlayingRowAnimation).toBe(savedSnapshot.albumPlayingRowAnimation);
    expect(reloaded.selectionAccentColor.toUpperCase())
      .toBe(savedSnapshot.selectionAccentColor.toUpperCase());
    expect(reloaded.tokens).toEqual(savedSnapshot.tokens);
    expect(reloaded.body.backgroundColor).toBe(savedSnapshot.body.backgroundColor);
    expect(reloaded.appBar.backgroundColor).toBe(savedSnapshot.appBar.backgroundColor);
    expect(reloaded.player.backgroundImage).toBe(savedSnapshot.player.backgroundImage);
    expect(reloaded.playButton.backgroundColor).toBe(savedSnapshot.playButton.backgroundColor);
    expect(reloaded.timeline.accentColor).toBe(savedSnapshot.timeline.accentColor);
    expect(reloaded.loopSelection.borderLeftColor).toBe(savedSnapshot.loopSelection.borderLeftColor);
    expect(reloaded.loopSelection.borderRightColor).toBe(savedSnapshot.loopSelection.borderRightColor);
    expect(reloaded.loopSelection.backgroundColor).toBe(savedSnapshot.loopSelection.backgroundColor);
  });

  await stepLogger.step('Keep a stale complete draft through a real revision conflict and retry it', async () => {
    const peerPage = await page.context().newPage();
    const peerSettings = new SettingsModalAppBarActions(new SettingsModalAppBar(peerPage));
    const peerTabs = new UtilityTabBarActions(new UtilityTabBar(peerPage));
    const peerAppearance = new UtilityAppearanceActions(new UtilityAppearanceTab(peerPage));
    try {
      await peerPage.goto(page.url());
      await expect(peerSettings.settingsModalAppBar.settingsButton).toBeVisible({ timeout: 60000 });
      await peerSettings.openSettings();
      await peerTabs.openTab('appearance');
      await peerAppearance.waitForReady();
      await peerAppearance.choosePalette('graphite', 0);

      await utilityAppearanceActions.openSection('backgrounds');
      await utilityAppearanceActions.choosePalette('navy', 0);
      await utilityAppearanceActions.save();

      await peerAppearance.utilityAppearanceTab.editorFooter.primary.root.click();
      await expect(peerAppearance.utilityAppearanceTab.requestError).toHaveText(
        'Appearance changed elsewhere. Your draft is kept; review it and try Save again.',
        { timeout: 60000 },
      );
      await expect(peerAppearance.utilityAppearanceTab.paletteButton('graphite'))
        .toHaveAttribute('aria-pressed', 'true');
      await expect(peerAppearance.utilityAppearanceTab.editorFooter.primary.root).toBeEnabled();

      await peerAppearance.utilityAppearanceTab.editorFooter.primary.root.click();
      await expect(peerAppearance.utilityAppearanceTab.editorFooter.status)
        .toHaveText('Saved to your account', { timeout: 60000 });
    } finally {
      await peerPage.close();
    }

    await page.reload();
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('appearance');
    await utilityAppearanceActions.waitForReady();
    await expect(appearance.paletteButton('graphite')).toHaveAttribute('aria-pressed', 'true');
  });
  await stepLogger.step('Keep panel outlines blue by default and persist an explicit override', async () => {
    await utilityAppearanceActions.openSection('selection-accent');
    await surfaces.panelDefault.click();
    await utilityAppearanceActions.save();
    await expect(surfaces.root).toHaveCSS('--appearance-selected-accent', '#55c7ff');
    const swatch = surfaces.panelSwatches.first();
    const customColor = await swatch.getAttribute('data-color');
    await swatch.click();
    await utilityAppearanceActions.save();
    await page.reload();
    await galleryActions.waitForGalleryReady();
    await expect(surfaces.root).toHaveCSS('--appearance-selected-accent', customColor);
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('appearance');
    await utilityAppearanceActions.waitForReady();
    await utilityAppearanceActions.openSection('selection-accent');
    await surfaces.panelDefault.click();
    await utilityAppearanceActions.save();
    await settingsModalAppBarActions.closeSettings();
  });

  await stepLogger.step('Combine similar artists without losing albums or main-artist information', async () => {
    await navigationPanelActions.selectSidebarArtistByName('Neal Morse');
    await artistFamilyActions.waitForViewReady('Neal Morse');
    await artistFamilyActions.expand();
    await artistFamilyActions.selectAllChips();
    const combine = surfaces.combine;
    if (await combine.getAttribute('aria-checked') !== 'true') await combine.click();
    await surfaces.familyTrigger.click();
    await expect(surfaces.combinedHeading).toBeVisible();
    const info = surfaces.mainArtistInfo;
    await expect(info).toBeVisible();
    await expect(surfaces.cards.first()).toBeVisible();
    await info.click();
    const panel = surfaces.infoPanel;
    await expect(panel.getByRole('heading', { name: 'Neal Morse', exact: true })).toBeVisible();
    await expectSelectionDragStaysInside(page, panel);
  });

  await stepLogger.step('Reopen recent-search options when typing after clearing', async () => {
    await searchToolbarActions.search('Neal Morse', { submitWithEnter: true });
    await searchToolbarActions.waitForQuery('Neal Morse');
    await searchToolbarActions.searchToolbar.input.fill('');
    await searchToolbarActions.searchToolbar.input.fill('Neal');
    await expect(searchToolbarActions.searchToolbar.recentSearchPopover).toBeVisible();
    await expect(searchToolbarActions.searchToolbar.recentSearchOptions.first()).toBeVisible();
    await searchToolbarActions.searchToolbar.input.press('Escape');
    await searchToolbarActions.searchToolbar.input.press('Enter');
    await searchToolbarActions.waitForQuery('Neal');
  });

  await stepLogger.step('Opening another dropdown dismisses the previous surface', async () => {
    const family = surfaces.familyTrigger;
    const types = surfaces.typeTrigger;
    // parity-check: allow-read-only-measurement-evaluate -- read the closed trigger's border before it opens
    const closedBorderTopWidth = await family.evaluate((el) => getComputedStyle(el).borderTopWidth);
    await family.click();
    await expect(surfaces.familyPanel).toBeVisible();
    await expectSharedOutlineGeometry(surfaces, { closedBorderTopWidth });
    await expectAnchorFollowsUnfold(page, surfaces);
    await types.click();
    await expect(surfaces.familyPanel).toBeHidden();
    await expect(surfaces.typeMenu).toBeVisible();
    await expect(types).toHaveCSS('outline-style', 'none');
    await surfaces.sourcesTrigger.click();
    await expect(surfaces.typeMenu).toBeHidden();
    await expect(surfaces.sourcesMenu).toBeVisible();
    await surfaces.sourcesTrigger.click();
  });

});
