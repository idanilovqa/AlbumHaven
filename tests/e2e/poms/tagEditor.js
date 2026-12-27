import { BasePage } from './basePage.js';

function exactNormalizedText(value) {
  const escaped = String(value || '').trim().replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return new RegExp(`^\\s*${escaped.replace(/\\s+/g, '\\s+')}\\s*$`, 'u');
}

// Runs in the page and only reads. Measures the alert's bounds against independently hit-tested actionable controls.
export function measureRepairAlert(alert) {
  const bounds = alert.getBoundingClientRect();
  const overlaps = [];
  const selector = 'button, a[href], input:not([type="hidden"]), select, textarea, summary, [contenteditable="true"], [tabindex]:not([tabindex="-1"]), [data-loop-range-surface], [role="button"], [role="link"], [role="tab"], [role="menuitem"], [role="checkbox"], [role="radio"], [role="switch"], [role="slider"]';
  for (const control of document.querySelectorAll(selector)) {
    if (alert.contains(control) || control.matches(':disabled')
      || control.closest('[hidden], [inert], [aria-hidden="true"], [aria-disabled="true"]')) continue;
    const style = getComputedStyle(control);
    if (style.visibility !== 'visible' || Number(style.opacity) === 0) continue;
    const rect = control.getBoundingClientRect();
    const left = Math.max(0, bounds.left, rect.left);
    const right = Math.min(innerWidth, bounds.right, rect.right);
    const top = Math.max(0, bounds.top, rect.top);
    const bottom = Math.min(innerHeight, bounds.bottom, rect.bottom);
    if (right <= left || bottom <= top) continue;
    const hit = document.elementsFromPoint((left + right) / 2, (top + bottom) / 2)
      .find((element) => !alert.contains(element));
    if (hit && (hit === control || control.contains(hit))) {
      overlaps.push(control.getAttribute('aria-label') || control.textContent.trim() || control.tagName);
    }
  }
  // Shown as Playwright judges visibility, read in the same evaluation as its placement.
  const rendered = bounds.width > 0 && bounds.height > 0
    && getComputedStyle(alert).visibility === 'visible';
  return {
    rendered,
    withinViewport: rendered
      && bounds.left >= 0 && bounds.top >= 0
      && bounds.right <= innerWidth && bounds.bottom <= innerHeight,
    overlaps,
  };
}

// Runs in the page. Returns a live list that a read-only observer fills with the message and measurement of each
// presentation, taken when the alert is visible on its required surface. A function sent to the page travels
// alone, so its measurement is the body of measureRepairAlert again; a test holds the two to the same text.
export function inspectRepairAlert(alert, options) {
  const measure = () => {
    const bounds = alert.getBoundingClientRect();
    const overlaps = [];
    const selector = 'button, a[href], input:not([type="hidden"]), select, textarea, summary, [contenteditable="true"], [tabindex]:not([tabindex="-1"]), [data-loop-range-surface], [role="button"], [role="link"], [role="tab"], [role="menuitem"], [role="checkbox"], [role="radio"], [role="switch"], [role="slider"]';
    for (const control of document.querySelectorAll(selector)) {
      if (alert.contains(control) || control.matches(':disabled')
        || control.closest('[hidden], [inert], [aria-hidden="true"], [aria-disabled="true"]')) continue;
      const style = getComputedStyle(control);
      if (style.visibility !== 'visible' || Number(style.opacity) === 0) continue;
      const rect = control.getBoundingClientRect();
      const left = Math.max(0, bounds.left, rect.left);
      const right = Math.min(innerWidth, bounds.right, rect.right);
      const top = Math.max(0, bounds.top, rect.top);
      const bottom = Math.min(innerHeight, bounds.bottom, rect.bottom);
      if (right <= left || bottom <= top) continue;
      const hit = document.elementsFromPoint((left + right) / 2, (top + bottom) / 2)
        .find((element) => !alert.contains(element));
      if (hit && (hit === control || control.contains(hit))) {
        overlaps.push(control.getAttribute('aria-label') || control.textContent.trim() || control.tagName);
      }
    }
    // Shown as Playwright judges visibility, read in the same evaluation as its placement.
    const rendered = bounds.width > 0 && bounds.height > 0
      && getComputedStyle(alert).visibility === 'visible';
    return {
      rendered,
      withinViewport: rendered
        && bounds.left >= 0 && bounds.top >= 0
        && bounds.right <= innerWidth && bounds.bottom <= innerHeight,
      overlaps,
    };
  };
  const messageSelector = typeof options === 'string' ? options : options.messageSelector;
  const requiresSurface = typeof options !== 'string' && Boolean(options.surfaceSelector);
  const surface = !requiresSurface
    ? null
    : document.querySelector(options.surfaceSelector);
  const presentations = [];
  let shown = false;
  const record = () => {
    const surfaceStyle = surface ? getComputedStyle(surface) : null;
    const surfaceActive = !requiresSurface || Boolean(surface && (
      !surface.hidden
      && surfaceStyle.display !== 'none'
      && surfaceStyle.visibility !== 'hidden'
    ));
    const visible = alert.classList.contains('is-visible') && surfaceActive;
    if (visible && !shown) {
      const message = String(alert.querySelector(messageSelector)?.textContent || '').trim();
      presentations.push({ message, ...measure() });
    }
    shown = visible;
  };
  const observer = new MutationObserver(record);
  observer.observe(alert, { attributes: true, attributeFilter: ['class'] });
  if (surface) observer.observe(surface, { attributes: true, attributeFilter: ['class', 'hidden', 'style'] });
  record();
  // The alert node outlives the delivery, so the caller stops observing once it has read the list.
  presentations.stop = () => observer.disconnect();
  return presentations;
}

// Relative luminance of a computed colour: rgb()/rgba() in 0-255 or color(srgb ...) in 0-1 (color-mix results).
function relativeLuminance(color) {
  const values = (String(color).match(/[\d.]+/gu) || []).map(Number);
  const channels = /^color\(srgb/u.test(String(color)) ? values.slice(0, 3) : values.slice(0, 3).map(value => value / 255);
  const [r, g, b] = channels.map(channel => (channel <= 0.03928 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4));
  return (0.2126 * r) + (0.7152 * g) + (0.0722 * b);
}

export class TagEditor extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.overlay = page.locator('#tag-editor-modal');
    this.dialog = this.overlay.getByRole('dialog', { name: 'Edit tags', exact: true });
    this.subtitle = this.overlay.locator('#tag-editor-subtitle');
    this.body = this.overlay.locator('.tag-editor-body');
    this.form = this.overlay.locator('#tag-editor-form');
    this.formLabels = this.form.locator('label');
    this.footer = this.overlay.locator('.tag-editor-actions');
    this.autoNumberControls = this.footer.locator('#tag-editor-auto-number-controls');
    this.trackList = this.overlay.locator('#tag-editor-track-list');
    this.trackButtons = this.overlay.locator('[data-tag-editor-track]');
    this.trackTitles = this.overlay.locator('[data-tag-editor-track] .tag-editor-track-title');
    this.trackListFolderLabels = this.trackList.locator(this.trackFolderLabelSelector);
    this.artwork = this.overlay.locator('#tag-editor-artwork');
    this.artworkVisual = this.artwork.locator('img, .tag-editor-artwork-placeholder').first();
    this.folderPath = this.overlay.locator('.tag-editor-folder-path');
    this.folderOpenButton = this.overlay.locator('.tag-editor-open-folder');
    this.folderLoadButton = this.artwork.getByRole('button', {
      name: 'Load all tracks from the folder',
      exact: true,
    });
    this.cueStructureTab = this.overlay.getByRole('tab', { name: 'CUE structure', exact: true });
    this.cueIndex01Input = this.overlay.getByRole('textbox', { name: 'INDEX 01', exact: true });
    this.cueEndInput = this.overlay.getByRole('textbox', { name: 'End', exact: true });
    this.cueAlert = this.overlay.locator('#tag-editor-cue-alert');
    this.reorderCueRows = this.trackList.locator(
      '[data-tag-editor-track].is-reorder-before, [data-tag-editor-track].is-reorder-dragged',
    );
    this.activeTrackButtons = this.trackButtons.filter({
      has: this.page.locator('.tag-editor-track-select[aria-pressed="true"]'),
    });
    this.activeTrackTitles = this.activeTrackButtons.locator('.tag-editor-track-title');
    this.albumNameInput = this.overlay.locator('input[data-tag-field="album"]');
    this.artistInput = this.overlay.locator('input[data-tag-field="artist"]');
    this.albumArtistInput = this.overlay.locator('input[data-tag-field="album_artist"]');
    this.trackNameInput = this.overlay.locator('input[data-tag-field="title"]');
    this.genreInput = this.overlay.locator('input[data-tag-field="genre"]');
    this.yearInput = this.overlay.locator('input[data-tag-field="year"]');
    this.albumRatingInput = this.overlay.locator('input[data-tag-field="album_rating"]');
    this.editionInput = this.overlay.locator('input[data-tag-field="edition"]');
    this.albumTypeInput = this.overlay.locator('input[data-tag-field="album_type"]');
    this.title = this.overlay.locator('#tag-editor-title');
    this.trackNumberInput = this.overlay.locator('input[data-tag-field="track_number"]');
    this.discNumberInput = this.overlay.locator('input[data-tag-field="disc_number"]');
    this.exceptionSelect = this.overlay.locator('input[data-tag-field="exception_type"]');
    // Owner rule (2026-11-29): the shared confirm dialog that guards an exception beside a non-empty Album tag.
    this.albumExceptionConfirm = page.locator('#app-confirm-modal');
    this.albumExceptionConfirmTitle = this.albumExceptionConfirm.locator('#app-confirm-title');
    this.albumExceptionConfirmAccept = this.albumExceptionConfirm.locator('#app-confirm-accept');
    this.albumExceptionConfirmCancel = this.albumExceptionConfirm.locator('#app-confirm-cancel');
    this.exceptionMenu = this.page.locator('#tag-editor-exception-menu');
    this.exceptionOptions = this.exceptionMenu.locator('[data-tag-editor-exception-option]');
    this.exceptionNoneOption = page.locator(
      '#tag-editor-exception-menu [data-tag-editor-exception-option=""]',
    );
    this.customCollectionNameInput = this.overlay.locator(
      'input[data-tag-field="custom_collection_name"]',
    );
    this.autoNumberButton = this.overlay.getByRole('button', {
      name: 'Auto-number',
      exact: true,
    });
    this.startAtInput = this.overlay.getByLabel('Start at', { exact: true });
    this.autoNumberHelp = this.overlay.locator('#tag-editor-auto-number-help');
    this.autoNumberStatus = this.overlay.locator('#tag-editor-auto-number-status');
    this.applyButton = this.overlay.getByRole('button', { name: 'Apply', exact: true });
    this.closeButton = this.overlay.getByRole('button', { name: 'Close tag editor', exact: true });
    this.cancelButton = this.overlay.getByRole('button', { name: 'Cancel', exact: true });
    this.confirmOverlay = page.locator('#tag-edit-confirm-modal');
    this.confirmDialog = this.confirmOverlay.getByRole('dialog', {
      name: 'Apply tag edits',
      exact: true,
    });
    this.confirmButton = this.confirmOverlay.getByRole('button', {
      name: 'Yes, apply tags',
      exact: true,
    });
    this.confirmCancelButton = this.confirmDialog.getByRole('button', {
      name: 'Cancel',
      exact: true,
    });
    this.nonAlbumRarityWarning = this.confirmDialog.getByRole('alert');
    this.nonAlbumRarityWarningIcon = this.nonAlbumRarityWarning.locator(
      '.on-page-alert__icon',
    );
    this.nonAlbumRarityWarningIconSvg = this.nonAlbumRarityWarningIcon.locator('svg');
    this.nonAlbumRarityWarningText = this.nonAlbumRarityWarning.locator(
      '.on-page-alert__message',
    );
    this.repairAlertMessageSelector = '#repair-alert-message';
    this.repairAlertLogHistorySelector = '#repair-alert-log-history';
    this.repairAlert = page.locator('#repair-alert');
    this.repairAlertMessage = page.locator(this.repairAlertMessageSelector);
    this.repairAlertLogHistory = page.locator(this.repairAlertLogHistorySelector);
    // The on-page alert inside the repair alert carries its severity (warning, error, success).
    this.repairAlertSeverity = this.repairAlert.locator('[data-on-page-alert]');
    this.repairAlertDismiss = this.repairAlert.getByRole('button', { name: 'Dismiss repair alert', exact: true });
    // Its own notice: the save's alert keeps its progress (owner, 2026-12-11).
    this.foldUncheckedNotice = page.locator('#toast-layer .toast').filter({ hasText: /fold couldn.t be checked/iu });
    // A save the server did not answer, kept on the device to be sent again.
    this.keptSaveNotice = page.locator('#toast-layer .toast').filter({ hasText: /tag edit is kept/iu });
    // Delivery 2 tag warnings: the glowing fields, the hint under a field, the difference panel and the footer note.
    this.glowingFields = this.form.locator('.ui-field-warning-glow');
    this.musicbrainzHints = this.form.locator('.tag-editor-musicbrainz-hint');
    this.musicbrainzPanel = this.form.locator('[data-tag-editor-musicbrainz-panel]');
    this.musicbrainzPanelLines = this.musicbrainzPanel.locator('.musicbrainz-differs-list > li');
    this.musicbrainzNote = this.overlay.locator('#tag-editor-musicbrainz-note');
    // The confirm dialog in its MusicBrainz form (rows 7–8), named by its own title.
    this.musicbrainzConfirmDialog = this.confirmOverlay.getByRole('dialog', {
      name: 'This edit no longer matches MusicBrainz', exact: true,
    });
    this.musicbrainzConfirmDiffers = this.confirmOverlay.locator('#tag-edit-musicbrainz-differs');
    this.musicbrainzConfirmDiffersLines = this.musicbrainzConfirmDiffers.locator('li');
    this.musicbrainzConfirmNo = this.confirmOverlay.getByRole('button', { name: 'No', exact: true });
    this.musicbrainzConfirmContinue = this.confirmOverlay.getByRole('button', { name: 'Continue', exact: true });
    this.musicbrainzConfirmUnlink = this.confirmOverlay.getByRole('button', { name: 'Continue & Unlink', exact: true });
    // "Saving makes a new album" (row 11, and with rows 7–8 the one combined dialog): the shared form dialog.
    this.newAlbumOverlay = page.locator('#app-form-modal');
    this.newAlbumDialog = this.newAlbumOverlay.getByRole('dialog', { name: 'Saving makes a new album', exact: true });
    this.newAlbumSuggestions = this.newAlbumOverlay.locator('[data-new-album-suggestion]');
    this.newAlbumDiffers = this.newAlbumOverlay.locator('.musicbrainz-differs-list > li');
    this.newAlbumActions = this.newAlbumOverlay.locator('#app-form-cancel, #app-form-submit, #app-form-alternate');
  }

  // The hint line under one field (``album``, ``album_artist`` or ``title``).
  musicbrainzHintFor(field) {
    return this.form.locator(`input[data-tag-field="${field}"] + .tag-editor-musicbrainz-hint`);
  }

  musicbrainzHintIconFor(field) {
    return this.musicbrainzHintFor(field).locator('.ui-external-link--musicbrainz');
  }

  // "Use this" for one field, in its hint line or its panel line.
  musicbrainzUseThis(field) {
    return this.form.locator(`[data-use-musicbrainz-value="${field}"]`);
  }

  // Owner-approved (2026-11-29): the library state a saved notification returns to is the one after the save's
  // post-save view request has finished; the app shows "Saved" before that refresh lands (owner, 2026-11-19).
  async waitForPostSaveViewRequestFinished({ timeout }) {
    await this.waitForPageCondition(() => (
      typeof state !== 'undefined' && Boolean(state.view) && !state.ui?.activeViewRequestController
    ), { timeout });
  }

  async readLibraryReturnState() {
    // parity-check: allow-read-only-measurement-evaluate -- compare the canonical library view and real scroll before and after native Status navigation
    return this.page.evaluate(() => {
      const scroll = document.querySelector('#albums-scroll');
      if (!scroll || typeof state === 'undefined' || !state.view) {
        throw new Error('Saved notification delivery requires the canonical library view');
      }
      return {
        url: location.href,
        artist: String(state.view.selected_artist || ''),
        query: String(state.view.query || ''),
        scrollTop: scroll.scrollTop,
      };
    });
  }

  async readRepairAlertOverlap() {
    // parity-check: allow-read-only-measurement-evaluate -- measure notification bounds against independently hit-tested actionable controls
    return this.repairAlert.evaluate(measureRepairAlert);
  }

  // True once the current alert has been put on screen (or has already closed again).
  async readRepairAlertPresentationSettled() {
    // parity-check: allow-read-only-measurement-evaluate -- read the alert's own presentation state without changing it
    return this.repairAlert.evaluate((alert) => alert.hidden || alert.classList.contains('is-visible'));
  }

  // A live list of each presentation from now on, measured as readRepairAlertOverlap does while it is
  // shown, so a timed toast that closes before it can be read is still proven rendered and placed.
  async recordRepairAlertPresentations(options = {}) {
    // parity-check: allow-read-only-measurement-evaluate -- observe the alert's class without changing it and measure each presentation
    return this.repairAlert.evaluateHandle(inspectRepairAlert, {
      messageSelector: this.repairAlertMessageSelector,
      ...options,
    });
  }

  async stopRecordingRepairAlertPresentations(presentations) {
    // parity-check: allow-read-only-measurement-evaluate -- disconnect this probe's own observer; the app is untouched
    await presentations.evaluate((list) => list.stop());
    await presentations.dispose();
  }

  async readFormAndStripeColors() {
    // parity-check: allow-read-only-measurement-evaluate -- read the existing tag form and alternating unselected rows.
    return this.overlay.evaluate(node => {
      const paint = element => {
        const layers = [];
        for (let node = element; node; node = node.parentElement) {
          const color = getComputedStyle(node).backgroundColor;
          const values = color.match(/[\d.]+/g).map(Number);
          const rgb = values.slice(0, 3).map(value => color.startsWith('color(') ? value * 255 : value);
          const alpha = values[3] ?? 1;
          layers.unshift({ rgb, alpha });
          if (alpha === 1) break;
        }
        const rgb = layers.reduce((under, layer) => layer.rgb.map((value, index) => value * layer.alpha + under[index] * (1 - layer.alpha)), [255, 255, 255]);
        return { background: `rgb(${rgb.join(', ')})`, ink: getComputedStyle(element).color };
      };
      const rows = [...node.querySelectorAll('.tag-editor-track:not(.is-active)')].slice(0, 3);
      return { rows: rows.map(paint), input: paint(node.querySelector('[data-tag-field="album"]')), apply: paint(node.querySelector('[data-open-tag-edit-confirm]')) };
    });
  }

  get dialogSelector() {
    return '.tag-editor-dialog';
  }

  get footerSelector() {
    return '.tag-editor-actions';
  }

  get autoNumberControlsSelector() {
    return '#tag-editor-auto-number-controls';
  }

  get cancelButtonSelector() {
    return '#tag-editor-footer [data-close-tag-editor="1"]';
  }

  get applyButtonSelector() {
    return '[data-open-tag-edit-confirm="1"]';
  }

  get trackFolderLabelSelector() {
    return '.tag-editor-track-folder';
  }

  trackListRowByPath(path) {
    return this.trackList.locator(`[data-tag-editor-track="${String(path).replace(/["\\]/gu, '\\$&')}"]`);
  }

  trackFolderLabel(row) {
    return row.locator(this.trackFolderLabelSelector);
  }

  trackButtonByFilename(filename) {
    return this.trackButtons.filter({
      has: this.page.locator('.tag-editor-track-title').filter({
        hasText: exactNormalizedText(filename),
      }),
    });
  }

  selectionToggleWithin(track) {
    return track.locator('.tag-editor-track-select');
  }

  selectionToggleByFilename(filename) {
    return this.trackButtonByFilename(filename).locator('.tag-editor-track-select');
  }

  reorderGripByFilename(filename) {
    return this.trackButtonByFilename(filename).getByRole('button', {
      name: exactNormalizedText(`Reorder ${filename}; use Arrow Up or Arrow Down`),
    });
  }

  pendingMarkerForTrack(filename) {
    return this.trackButtonByFilename(filename).getByRole('img', {
      name: 'Pending changes',
      exact: true,
    });
  }

  async readFormLabelTexts() {
    // parity-check: allow-read-only-measurement-evaluate -- read visible form-label text without driving application state
    // Hidden sections (the CUE structure for non-CUE tracks) are not part of the visible form.
    return this.formLabels.evaluateAll((labels) => labels.filter((label) => !label.closest('[hidden]')).map(
      (label) => Array.from(label.childNodes)
        .filter((node) => node.nodeType === Node.TEXT_NODE)
        .map((node) => String(node.textContent || '').trim())
        .filter(Boolean)
        .join(' '),
    ));
  }

  async readAutoNumberResponsiveMetrics() {
    // parity-check: allow-read-only-measurement-evaluate -- measure approved responsive footer geometry without driving application state
    return this.overlay.evaluate((overlay, selectors) => {
      const dialog = overlay.querySelector(selectors.dialogSelector);
      const footer = overlay.querySelector(selectors.footerSelector);
      const controls = overlay.querySelector(selectors.autoNumberControlsSelector);
      const cancel = overlay.querySelector(selectors.cancelButtonSelector);
      const apply = overlay.querySelector(selectors.applyButtonSelector);
      const rect = (element) => {
        const box = element?.getBoundingClientRect();
        return box ? { bottom: box.bottom, left: box.left, right: box.right, top: box.top } : null;
      };
      return {
        cancel: rect(cancel),
        controls: rect(controls),
        dialog: rect(dialog),
        footer: rect(footer),
        apply: rect(apply),
        pageOverflows: document.documentElement.scrollWidth > document.documentElement.clientWidth,
      };
    }, {
      applyButtonSelector: this.applyButtonSelector,
      autoNumberControlsSelector: this.autoNumberControlsSelector,
      cancelButtonSelector: this.cancelButtonSelector,
      dialogSelector: this.dialogSelector,
      footerSelector: this.footerSelector,
    });
  }

  async readBackdropGesturePoint() {
    const overlayBox = await this.overlay.boundingBox();
    const dialogBox = await this.dialog.boundingBox();
    if (!overlayBox || !dialogBox) {
      throw new Error('The visible tag editor backdrop and dialog are required for a pointer gesture.');
    }
    const point = {
      x: overlayBox.x + 8,
      y: overlayBox.y + 8,
    };
    const pointOverlapsDialog = (
      point.x >= dialogBox.x
      && point.x <= dialogBox.x + dialogBox.width
      && point.y >= dialogBox.y
      && point.y <= dialogBox.y + dialogBox.height
    );
    if (pointOverlapsDialog) {
      throw new Error('The tag editor backdrop gesture point overlaps the dialog.');
    }
    return point;
  }

  // UI-LOAD-FOLDER-LINK (owner, 11-14): the folder link's type, colour, underline and box beside the path and the
  // editor's title, read in one evaluation.
  async readFolderLinkPresentation() {
    const { color, pathColor, ...presentation } = await this.readFolderLinkStyles();
    return { ...presentation, luminance: relativeLuminance(color), pathLuminance: relativeLuminance(pathColor) };
  }

  // The open-folder button's right edge against the folder row's content box. Measured from the row,
  // which the folder-completeness answer redraws in place (replacing the button), in one read.
  async readFolderOpenButtonRightGap() {
    // parity-check: allow-read-only-measurement-evaluate -- right edge of the button against the row's content box
    return this.artwork.evaluate((row, buttonSelector) => {
      const button = row.querySelector(buttonSelector);
      const rowRight = row.getBoundingClientRect().right - parseFloat(getComputedStyle(row).paddingRight || '0');
      return rowRight - button.getBoundingClientRect().right;
    }, '.tag-editor-open-folder');
  }

  async readFolderLinkStyles() {
    // parity-check: allow-read-only-measurement-evaluate -- read the rendered folder link, path and title styles
    return this.folderLoadButton.evaluate((link, selectors) => {
      const style = getComputedStyle(link);
      const path = document.querySelector(selectors.path);
      const title = document.querySelector(selectors.title);
      const box = link.getBoundingClientRect();
      return {
        fontSize: parseFloat(style.fontSize),
        titleFontSize: parseFloat(getComputedStyle(title).fontSize),
        pathFontSize: parseFloat(getComputedStyle(path).fontSize),
        color: style.color,
        pathColor: getComputedStyle(path).color,
        underline: style.textDecorationLine,
        background: style.backgroundColor,
        box: { x: box.x, y: box.y, width: box.width, height: box.height },
      };
    }, { path: '#tag-editor-modal .tag-editor-folder-path', title: '#tag-editor-title' });
  }

  // SMALL-EDITTAGS-DELAYED-FAILURE (owner): records every animation frame in which the Edit Tags window is on
  // screen, so a reopening that lasts one frame is caught.
  async startVisibilityFrames() {
    // parity-check: allow-read-only-measurement-evaluate -- record whether the editor is painted per animation frame
    return this.overlay.evaluateHandle((overlay) => {
      const startedAt = performance.now();
      const shownAt = [];
      let running = true;
      const sample = () => {
        if (!running) return;
        if (!overlay.hidden && overlay.getClientRects().length && getComputedStyle(overlay).visibility !== 'hidden') {
          shownAt.push(Math.round(performance.now() - startedAt));
        }
        requestAnimationFrame(sample);
      };
      sample();
      return { finish() { running = false; return shownAt; } };
    });
  }

  async finishVisibilityFrames(handle) {
    try {
      // parity-check: allow-read-only-measurement-evaluate -- stop and read the editor visibility frames
      return await handle.evaluate(observation => observation.finish());
    } finally {
      await handle.dispose();
    }
  }

  async startRepairAlertLifecycleObservation() {
    // parity-check: allow-read-only-measurement-evaluate -- observe production notification text and visibility without driving application state
    const observation = await this.repairAlert.evaluateHandle((alert, messageSelector) => {
      const samples = [];
      const inspect = (phase) => {
        const message = alert.querySelector(messageSelector);
        const style = getComputedStyle(alert);
        // Displayed, not just set: connected, not hidden, and laid out with a size, alert and message alike.
        const hasSize = (element) => {
          const bounds = element?.getBoundingClientRect();
          return Boolean(bounds && bounds.width > 0 && bounds.height > 0);
        };
        samples.push({
          atMs: performance.now(),
          error: alert.classList.contains('is-error'),
          phase,
          text: String(message?.textContent || '').trim(),
          visible: alert.isConnected && !alert.hidden && style.display !== 'none' && style.visibility !== 'hidden'
            && hasSize(alert) && hasSize(message),
          shown: alert.classList.contains('is-visible'),
        });
      };
      inspect('initial');
      const observer = new MutationObserver(() => inspect('mutation'));
      observer.observe(alert, {
        attributes: true,
        childList: true,
        characterData: true,
        subtree: true,
      });
      return {
        finish() {
          const pending = observer.takeRecords();
          if (pending.length) inspect('pending-mutation');
          inspect('final');
          observer.disconnect();
          return [...samples];
        },
      };
    }, this.repairAlertMessageSelector);
    let finished = false;
    return {
      async finish() {
        if (finished) return [];
        finished = true;
        // parity-check: allow-read-only-measurement-evaluate -- disconnect the notification observer and return buffered observations without mutating application state
        return observation.evaluate((ownedObservation) => ownedObservation.finish());
      },
    };
  }

  async startRequestTimelineObservation() {
    // parity-check: allow-read-only-measurement-evaluate -- record request timing on the page clock without touching application state
    const timeline = await this.page.evaluateHandle(() => {
      const entries = [];
      const collect = (list) => list.forEach((entry) => entries.push({
        url: entry.name,
        startMs: entry.startTime,
        endMs: entry.responseEnd,
      }));
      const observer = new PerformanceObserver((list) => collect(list.getEntries()));
      observer.observe({ type: 'resource' });
      return {
        finish() {
          collect(observer.takeRecords());
          observer.disconnect();
          return entries;
        },
      };
    });
    let finished = false;
    return {
      async finish() {
        if (finished) return [];
        finished = true;
        // parity-check: allow-read-only-measurement-evaluate -- disconnect the request timing observer and return its entries
        return timeline.evaluate((ownedTimeline) => ownedTimeline.finish());
      },
    };
  }
}
