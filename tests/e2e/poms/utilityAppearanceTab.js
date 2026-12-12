import { authenticatedPageGet } from '../helpers/authenticatedPageRequest.js';
import { BasePage } from './basePage.js';
import { AppBar } from './appBar.js';
import { AppConfirmDialog } from './components/appConfirmDialog.js';
import { CompactPlayerStyleControl } from './components/compactPlayerStyleControl.js';
import { EditorFooter } from './components/editorFooter.js';
import { NavigationTree } from './components/navigationTree.js';
import { UtilityMainBody } from './utilityMainBody.js';
import { UtilitySidebarSection } from './utilitySidebarSection.js';

export class UtilityAppearanceTab extends BasePage {
  async readSavedPreferences() {
    const response = await authenticatedPageGet(this.page, '/account/appearance');
    if (!response.ok()) throw new Error(`Appearance read failed: HTTP ${response.status()}.`);
    // Compare account preferences/revision without exposing the transport credential in assertion output.
    const { csrf_token, ...preferences } = await response.json();
    return preferences;
  }

  async isRetainedEditor(handle) {
    // parity-check: allow-read-only-measurement-evaluate -- compare the mounted draft editor after shared search
    return handle.evaluate(node => node.isConnected && node === document.querySelector('.appearance-background-editor'));
  }

  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.sidebar = new UtilitySidebarSection(page, testInfo);
    this.documentRoot = page.locator('html');
    this.documentBody = page.locator('body');
    this.mainBody = new UtilityMainBody(page, testInfo);
    this.detailScroller = this.mainBody.detail;
    this.editor = page.locator('.appearance-background-editor');
    this.settingsModal = page.locator('#utility-modal');
    this.deviceControls = page.locator('.appearance-device-controls');
    this.deviceModeControls = page.locator('[data-appearance-device-mode]');
    this.deviceModeGroup = this.deviceControls.getByRole('group', { name: 'Appearance linking', includeHidden: true });
    this.followMobileMode = this.deviceControls.getByRole('button', { name: 'Follow Web / Desktop', exact: true });
    this.customMobileMode = this.deviceControls.getByRole('button', { name: 'Custom mobile', exact: true });
    // The section's own title (the h3 its aria-labelledby names): the Album page previews render real gallery
    // cards with their own h3 album titles (owner 2026-11-21, 205a7ea02).
    this.editorHeading = this.editor.locator('h3[id^="appearance-"][id$="-title"]');
    this.navigationTree = new NavigationTree(this.sidebar.list);
    this.visibleSectionButtons = this.sidebar.list.locator('[data-utility-appearance-key]:visible');
    this.searchEmpty = this.sidebar.list.locator('[data-appearance-search-empty]');
    this.seekbarModeInputs = page.locator(this.seekbarModeSelector);
    this.colorInputs = page.locator('[data-appearance-color]');
    this.compactPlayerStyle = new CompactPlayerStyleControl(
      this.editor.locator('.compact-player-style-section'),
    );
    this.playerAngleInput = page.locator('[data-player-style-angle]');
    this.playerAngleOutput = page.locator('[data-player-angle-output]');
    this.playerLivePreview = page.locator('[data-player-live-preview]');
    this.playerPreviewDock = this.editor.locator('.player-preview-dock');
    this.mainPreviewColumn = this.editor.locator('.background-preview-column');
    this.selectionAccentEnabledInput = this.editor.locator('[data-aggregate-accent-enabled]');
    this.selectionAccentCustomInput = page.locator('[data-aggregate-accent-custom]');
    this.matchPaletteButton = this.editor.getByRole('button', { name: 'Match palette', exact: true });
    this.customPlayerColorsButton = this.editor.getByRole('button', { name: 'Custom player colors', exact: true });
    this.matchPlayerButton = this.editor.getByRole('button', { name: 'Match player', exact: true });
    this.customizePlayerButton = this.editor.getByRole('button', { name: 'Customize', exact: true });
    this.customizePlayerHelp = this.editor.getByText("You can customize your player's colors in the “Player & Seekbar” setting.", { exact: true });
    this.recentSetsHeading = this.editor.getByText('Recent sets', { exact: true });
    this.latestPlayerSetButton = this.editor.getByRole('button', { name: 'Restore latest set', exact: true });
    this.useThemeInteractionsButton = this.editor.getByRole('button', { name: 'Use theme', exact: true });
    this.requestError = this.editor.locator(
      '[data-background-request-error] .on-page-alert__message',
    );
    this.editorFooter = new EditorFooter(page.locator('#utility-modal-footer'));
    this.appBar = new AppBar(page, testInfo);
    this.navigationRail = page.locator('#shell-navigation-rail');
    this.globalPlayer = page.locator('.global-player');
    this.globalPlayerLoopSelection = this.globalPlayer.locator('.loop-range-selection');
    this.playerPlayButton = page.locator('#player-play');
    this.playerTimeline = page.locator('#player-timeline');
    this.playerCoverButton = page.locator('#player-cover-button');
    this.appConfirmDialog = new AppConfirmDialog(page);
  }

  get seekbarModeSelector() {
    return '[data-appearance-seekbar-mode]';
  }

  seekbarModeInput(mode) {
    return this.page.locator(this.seekbarModeSelectorFor(mode));
  }

  seekbarModeSelectorFor(mode) {
    return `[data-appearance-seekbar-mode="${mode}"]`;
  }

  compactStyleButton(style) {
    return this.compactPlayerStyle.button(style);
  }

  deviceButton(name) {
    return this.deviceControls.getByRole('button', { name, exact: true });
  }

  dockedCompactPlayerBehaviorButton(behavior) {
    return this.compactPlayerStyle.behaviorButton(behavior);
  }

  loopStyleButton(style) {
    return this.editor.locator(`[data-loop-control-style-choice="${style}"]`);
  }

  get liveLoopCluster() {
    return this.globalPlayer.locator('[data-playback-control-cluster][data-loop-control-style]');
  }

  sectionButton(key) {
    return this.navigationTree.itemByKey(key).root;
  }

  get sectionButtons() {
    return this.navigationTree.items;
  }

  paletteButton(paletteId) {
    return this.page.locator(`[data-background-palette="${paletteId}"]`);
  }

  panelButton(index) {
    return this.page.locator(`[data-background-panel="${index}"]`);
  }

  // The palette and panel the draft shows, as their pressed buttons name them.
  async readPressedPalette() {
    const palette = await this.page.locator('[data-background-palette][aria-pressed="true"]').getAttribute('data-background-palette');
    const panel = await this.page.locator('[data-background-panel][aria-pressed="true"]').getAttribute('data-background-panel');
    return { palette, panel: Number(panel) };
  }

  playerThemeButton(themeId) {
    return this.page.locator(`[data-player-theme="${themeId}"]`);
  }

  playerTabButton(tab, group) {
    const groupSelector = group ? `[data-player-tab-group="${group}"]` : '';
    return this.page.locator(`${groupSelector}[data-player-tab="${tab}"]`);
  }

  playerTabPanel(tab, group) {
    return this.page.locator(`[data-player-panel-group="${group}"][data-player-panel="${tab}"]`);
  }

  playerSurfaceModeButton(mode) {
    return this.page.locator(`[data-player-surface-mode="${mode}"]`);
  }

  playerStyleHex(path) {
    return this.page.locator(`[data-player-style-hex="${path}"]`);
  }

  waveformHex(field) {
    return this.page.locator(`[data-player-hex="${field}"]`);
  }

  waveformRecentButton(field, color) {
    return this.editor.locator(
      `[data-waveform-recent="${color}"][data-waveform-field="${field}"]`,
    );
  }

  async readPlayerPreviewColors() {
    // parity-check: allow-read-only-measurement-evaluate -- read the live preview's resolved CSS custom properties
    return this.playerLivePreview.evaluate((preview) => {
      const style = getComputedStyle(preview);
      return {
        waveformFill: style.getPropertyValue('--preview-waveform-fill').trim(),
        waveformEdge: style.getPropertyValue('--preview-waveform-edge').trim(),
      };
    });
  }

  interactionColorButton(role, family) {
    const colorAttribute = role === 'item_outline'
      ? 'data-item-outline-color'
      : `data-interaction-color="${role}"`;
    return this.editor.locator(`[${colorAttribute}][data-color-family="${family}"]`);
  }

  selectionAccentButton(color) {
    return this.editor.locator(`[data-aggregate-accent-color="${color}"]`);
  }

  previewState(state) {
    return this.page.locator(`[data-preview-state="${state}"]`);
  }

  alertFamilyButton(family) {
    return this.editor.locator(`button[data-alert-family="${family}"]`);
  }

  alertSeverityButton(severity) {
    return this.editor.locator(`[data-alert-preview-severity="${severity}"]`);
  }

  get alertLivePreview() {
    return this.editor.locator('[data-alert-live-preview]');
  }

  albumLayoutButton(layout) {
    return this.editor.locator(`[data-album-details-layout="${layout}"]`);
  }

  albumPreviewStateButton(state) {
    return this.editor.locator(`[data-album-preview-state="${state}"]`);
  }

  // A compact Text Switch (owner 2026-11-18): one button, pressed while the animation is enabled.
  get albumPlayingRowAnimationSwitch() {
    return this.editor.locator('button[data-album-playing-row-animation-switch]');
  }

  get albumPageLivePreview() {
    return this.editor.locator('[data-album-page-live-preview]');
  }

  get albumPreviewFileActions() {
    return this.editor.locator('[data-album-preview-file-action]');
  }

  get albumPreviewPresentContent() {
    return this.editor.locator('[data-album-preview-present]');
  }

  get albumPreviewTracks() {
    return this.albumPageLivePreview.locator('.appearance-album-preview__track');
  }

  get albumPreviewPlayingTrack() {
    return this.albumPageLivePreview.locator('.appearance-album-preview__track.is-playing');
  }

  get albumPreviewMissingContent() {
    return this.editor.locator('[data-album-preview-missing]');
  }
}
