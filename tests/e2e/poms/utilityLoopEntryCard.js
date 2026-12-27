import { expect } from '../helpers/clockExpect.js';
import { BasePage } from './basePage.js';
import { waitForSettledMotion } from '../helpers/settledMotion.js';

function escapeRegExp(value) {
  return String(value).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

export class UtilityLoopEntryCard extends BasePage {
  controlStyleForEntry(entry) {
    return entry.locator('[data-loop-control-style]');
  }

  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.entries = page.locator('[data-utility-loop-entry]');
    this.detailEntries = page.locator('#utility-problematic-detail [data-utility-loop-entry]');
    this.detailHeader = page.locator('.utility-loop-detail-header');
    this.detailTitle = this.detailHeader.locator('.utility-detail-title');
    this.detailMetas = this.detailHeader.locator('.utility-detail-meta');
    this.playButtons = page.locator('[data-loop-play]');
    this.repeatButtons = page.locator('[data-toggle-loop-repeat]');
    this.timelines = page.locator('[data-loop-timeline]');
    this.deleteConfirmOverlay = page.locator('#repair-confirm-modal');
    this.deleteConfirmDialog = this.deleteConfirmOverlay.getByRole('dialog', {
      name: 'Delete saved loop?',
      exact: true,
    });
    this.deleteConfirmText = this.deleteConfirmDialog.locator('#repair-confirm-text');
    this.deleteConfirmNo = this.deleteConfirmDialog.getByRole('button', { name: 'No', exact: true });
    this.deleteConfirmYes = this.deleteConfirmDialog.getByRole('button', { name: 'Yes', exact: true });
  }

  entryByName(name) {
    const exactName = new RegExp(`^\\s*${escapeRegExp(name)}\\s*$`);
    return this.entries.filter({
      has: this.page.locator('.utility-detail-title').filter({ hasText: exactName }),
    });
  }

  ordinaryWaveformForEntry(entry) {
    return entry.locator('canvas[data-loop-stereo-waveform]');
  }

  async readOrdinaryWaveformMiddlePaint(entry) {
    // parity-check: allow-read-only-measurement-evaluate -- count real waveform paint in the middle 80%, away from the paused left-edge playhead
    return this.ordinaryWaveformForEntry(entry).evaluate(element => {
      const pixels = element.getContext('2d').getImageData(0, 0, element.width, element.height).data;
      let painted = 0;
      for (let y = 0; y < element.height; y += 1) {
        for (let x = Math.ceil(element.width * 0.1); x < element.width * 0.9; x += 1) {
          if (pixels[(y * element.width + x) * 4 + 3] > 0) painted += 1;
        }
      }
      return painted;
    });
  }

  playButtonForEntry(entry) {
    return entry.locator('[data-loop-play]');
  }

  audioForEntry(entry) {
    return entry.locator('[data-loop-audio]');
  }

  dragHandleForEntry(entry) {
    return entry.locator('.utility-loop-drag-handle');
  }

  async readPanelOrder() {
    // parity-check: allow-read-only-measurement-evaluate -- read rendered saved-loop membership and order
    return this.detailEntries.evaluateAll(nodes => nodes.map(node => node.getAttribute('data-utility-loop-entry')));
  }

  async readInsertionCue(entry, position) {
    // parity-check: allow-read-only-measurement-evaluate -- inspect the real insertion marker paint and clipping bounds during native drag
    return entry.evaluate((node, side) => {
      const marker = getComputedStyle(node, side === 'before' ? '::before' : '::after');
      const bounds = node.getBoundingClientRect();
      const height = parseFloat(marker.height);
      const top = side === 'before' ? bounds.top + parseFloat(marker.top) : bounds.bottom - parseFloat(marker.bottom) - height;
      let visibleTop = 0;
      let visibleBottom = innerHeight;
      for (let parent = node.parentElement; parent; parent = parent.parentElement) {
        if (/(auto|scroll|hidden|clip)/.test(getComputedStyle(parent).overflowY)) {
          const rect = parent.getBoundingClientRect();
          visibleTop = Math.max(visibleTop, rect.top);
          visibleBottom = Math.min(visibleBottom, rect.bottom);
        }
      }
      return { painted: marker.content !== 'none' && height > 0 && marker.backgroundColor !== 'rgba(0, 0, 0, 0)', unclipped: top >= visibleTop && top + height <= visibleBottom };
    }, position);
  }

  async readInsertionTarget(entry, position, offset) {
    // parity-check: allow-read-only-measurement-evaluate -- locate the native drag point and its scroll viewport without changing the page
    return entry.evaluate((node, { position, offset }) => {
      const bounds = node.getBoundingClientRect();
      let top = 0;
      let bottom = innerHeight;
      for (let parent = node.parentElement; parent; parent = parent.parentElement) {
        if (/(auto|scroll|hidden|clip)/.test(getComputedStyle(parent).overflowY)) {
          const rect = parent.getBoundingClientRect();
          top = Math.max(top, rect.top);
          bottom = Math.min(bottom, rect.bottom);
        }
      }
      const y = (position === 'before' ? bounds.top : bounds.bottom) + offset;
      return { x: bounds.left + Math.min(30, bounds.width / 2), y, visible: y > top + 3 && y < bottom - 3, scrollBy: y - (top + bottom) / 2, rowY: Math.max(top + 4, Math.min(bottom - 4, bounds.top + bounds.height / 2)) };
    }, { position, offset });
  }

  repeatButtonForEntry(entry) {
    return entry.locator('[data-toggle-loop-repeat]');
  }

  async expectRepeatPressedForEntry(entry) {
    await expect(this.repeatButtonForEntry(entry)).toHaveAttribute('aria-pressed', 'true');
  }

  async repeatPressedForEntry(entry) {
    return await this.repeatButtonForEntry(entry).getAttribute('aria-pressed') === 'true';
  }

  speedValueButtonForEntry(entry) {
    return entry.locator('[data-loop-speed-value-button]');
  }

  deleteButtonForEntry(entry) {
    return entry.locator('[data-delete-saved-loop]');
  }

  async readDeleteConfirmationStack() {
    // parity-check: allow-read-only-measurement-evaluate -- measure modal stacking and hit-testing only
    return this.deleteConfirmDialog.evaluate((dialog) => {
      const overlay = document.getElementById('repair-confirm-modal');
      const utility = document.getElementById('utility-modal');
      const bounds = dialog.getBoundingClientRect();
      const centerX = bounds.left + (bounds.width / 2);
      const centerY = bounds.top + (bounds.height / 2);
      const topElement = document.elementsFromPoint(centerX, centerY)[0] || null;
      return {
        deleteZIndex: Number(getComputedStyle(overlay).zIndex) || 0,
        utilityZIndex: Number(getComputedStyle(utility).zIndex) || 0,
        deleteOwnsTopElement: Boolean(topElement?.closest?.('#repair-confirm-modal')),
      };
    });
  }

  async selectDeleteConfirmationTextAndReleaseOnBackdrop() {
    const [textBounds, dialogBounds, overlayBounds] = await Promise.all([
      this.deleteConfirmText.boundingBox(),
      this.deleteConfirmDialog.boundingBox(),
      this.deleteConfirmOverlay.boundingBox(),
    ]);
    if (!textBounds || !dialogBounds || !overlayBounds) {
      throw new Error('Expected visible delete-confirmation text, dialog, and backdrop bounds.');
    }
    const startX = textBounds.x + Math.max(2, textBounds.width - 4);
    const startY = textBounds.y + (textBounds.height / 2);
    const endX = Math.max(overlayBounds.x + 4, dialogBounds.x - 12);
    const endY = dialogBounds.y + (dialogBounds.height / 2);
    await this.page.mouse.move(startX, startY);
    await this.page.mouse.down();
    await this.page.mouse.move(endX, endY, { steps: 10 });
    await this.page.mouse.up();
  }

  speedControlForEntry(entry) {
    return entry.locator('[data-loop-speed-control]');
  }

  speedOptionForEntry(entry, speed) {
    return entry.locator('[data-loop-speed-option="' + Number(speed).toFixed(2) + '"]');
  }

  pitchStepButtonForEntry(entry, step) {
    return entry.locator('[data-loop-pitch-step="' + Number(step) + '"]');
  }

  pitchValueForEntry(entry) {
    return entry.locator('[data-loop-pitch-value]');
  }

  loopActionForEntry(entry) {
    return entry.locator('[data-loop-action-owner]');
  }

  loopPodForEntry(entry) {
    return this.loopActionForEntry(entry).locator('[data-loop-action-pod]');
  }

  loopDividerForEntry(entry) {
    return this.loopActionForEntry(entry).locator('[data-loop-action-divider]');
  }

  loopScissorsButtonForEntry(entry) {
    return this.loopActionForEntry(entry).getByRole('button', { name: 'Create another loop', exact: true });
  }

  loopCreateButtonForEntry(entry) {
    return this.loopActionForEntry(entry).getByRole('button', { name: 'Create loop', exact: true });
  }

  loopCancelButtonForEntry(entry) {
    return this.loopActionForEntry(entry).getByRole('button', { name: 'Cancel loop creation', exact: true });
  }

  savedLoopMainSurfaceForEntry(entry) {
    return entry.locator('[data-saved-loop-main-surface]');
  }

  savedLoopEditRangeForEntry(entry, loopId = '') {
    return entry.locator(loopId
      ? '[data-loop-range-owner="saved-loop-' + String(loopId) + '"]'
      : '[data-loop-range-owner]');
  }

  savedLoopWaveformForEntry(entry, loopId = '') {
    return entry.locator(loopId
      ? '[data-loop-range-owner="saved-loop-' + String(loopId) + '"] canvas[data-loop-range-waveform]'
      : 'canvas[data-loop-range-waveform]');
  }

  savedLoopTimeForEntry(entry) {
    return entry.locator('[data-loop-time]');
  }

  savedLoopBoundaryHandleForEntry(entry, boundary, loopId = '') {
    const editor = this.savedLoopEditRangeForEntry(entry, loopId);
    return editor.getByRole('slider', {
      name: boundary === 'start' ? 'Loop start' : 'Loop end',
      exact: true,
    });
  }

  savedLoopSelectionForEntry(entry, loopId = '') {
    return this.savedLoopEditRangeForEntry(entry, loopId).locator('.loop-range-selection');
  }

  ordinaryTimelineForEntry(entry) {
    return entry.locator('[data-loop-timeline]');
  }

  ordinaryTimeForEntry(entry) {
    return this.savedLoopTimeForEntry(entry);
  }

  topRowForEntry(entry) {
    return entry.locator('[data-loop-player-top-row]');
  }

  pitchControlForEntry(entry) {
    return entry.locator('[data-loop-pitch-control]');
  }

  timelineWrapForEntry(entry) {
    return entry.locator('.utility-loop-timeline-wrap');
  }

  utilityMainForEntry(entry) {
    return entry.locator('.utility-loop-main');
  }

  async readSavedLoopEditorSnapshot(entry) {
    const loopId = String(await entry.getAttribute('data-utility-loop-entry') || '');
    const editor = this.savedLoopEditRangeForEntry(entry, loopId);
    const waveform = this.savedLoopWaveformForEntry(entry, loopId);
    const time = this.savedLoopTimeForEntry(entry);
    const startHandle = this.savedLoopBoundaryHandleForEntry(entry, 'start', loopId);
    const endHandle = this.savedLoopBoundaryHandleForEntry(entry, 'end', loopId);
    const editControl = this.loopActionForEntry(entry);
    const counts = {
      editor: await editor.count(),
      waveform: await waveform.count(),
      timeSlot: await time.count(),
      legacyBoundaryTimes: await entry.locator('[data-loop-range-time]').count(),
      startHandle: await startHandle.count(),
      endHandle: await endHandle.count(),
    };
    const visibility = {
      editor: counts.editor === 1 && await editor.isVisible(),
      waveform: counts.waveform === 1 && await waveform.isVisible(),
      timeSlot: counts.timeSlot === 1 && await time.isVisible(),
      startHandle: counts.startHandle === 1 && await startHandle.isVisible(),
      endHandle: counts.endHandle === 1 && await endHandle.isVisible(),
    };
    if (!visibility.editor) {
      return { counts, visibility };
    }

    const [
      waveformBox,
      selectionBox,
      startHandleBox,
      endHandleBox,
      mainBox,
      timeBox,
      pitchBox,
      editControlBox,
    ] = await Promise.all([
      waveform.boundingBox(),
      this.savedLoopSelectionForEntry(entry, loopId).boundingBox(),
      startHandle.boundingBox(),
      endHandle.boundingBox(),
      this.utilityMainForEntry(entry).boundingBox(),
      time.boundingBox(),
      this.pitchControlForEntry(entry).boundingBox(),
      editControl.boundingBox(),
    ]);
    if (!waveformBox || !selectionBox || !startHandleBox || !endHandleBox || !mainBox || !timeBox || !editControlBox) {
      throw new Error('Expected the saved-loop waveform, selection, timestamp, and both boundary handles to have rendered bounds.');
    }
    // parity-check: allow-read-only-measurement-evaluate -- read real media duration and rendered waveform pixels
    const [duration, waveformPixels] = await Promise.all([
      this.audioForEntry(entry).evaluate((audio) => Number(audio.duration || 0)),
      // parity-check: allow-read-only-measurement-evaluate -- read rendered waveform pixels only
      waveform.evaluate((canvas) => {
        const pixels = canvas.getContext('2d')?.getImageData(0, 0, canvas.width, canvas.height).data || [];
        let nonTransparent = 0;
        for (let index = 3; index < pixels.length; index += 4) {
          if (pixels[index] > 0) nonTransparent += 1;
        }
        return nonTransparent;
      }),
    ]);
    const fractionForHandle = (box) => (
      ((box.x + (box.width / 2)) - waveformBox.x) / waveformBox.width
    );
    const fractionForEdge = (edge) => ((edge - waveformBox.x) / waveformBox.width);
    const startHandleCenter = startHandleBox.x + (startHandleBox.width / 2);
    const startHandleCenterY = startHandleBox.y + (startHandleBox.height / 2);
    const endHandleCenter = endHandleBox.x + (endHandleBox.width / 2);
    const selectionLeft = selectionBox.x;
    const selectionRight = selectionBox.x + selectionBox.width;
    // parity-check: allow-read-only-measurement-evaluate -- inspect rendered saved-loop cursor and visibility contracts only
    const styles = await editor.evaluate((surface) => {
      const selection = surface.querySelector('.loop-range-selection');
      const start = surface.querySelector('[data-loop-range-handle="start"]');
      const end = surface.querySelector('[data-loop-range-handle="end"]');
      return {
        surfaceCursor: getComputedStyle(surface).cursor,
        selectionCursor: selection ? getComputedStyle(selection).cursor : '',
        startHandleCursor: start ? getComputedStyle(start).cursor : '',
        endHandleCursor: end ? getComputedStyle(end).cursor : '',
      };
    });
    const timeLabel = String(await time.textContent() || '').trim();
    const [startLabel = '', endLabel = ''] = timeLabel.split(/\s+-\s+/, 2);
    const overlapLeft = Math.max(startHandleBox.x, editControlBox.x);
    const overlapRight = Math.min(
      startHandleBox.x + startHandleBox.width,
      editControlBox.x + editControlBox.width,
    );
    const overlapTop = Math.max(startHandleBox.y, editControlBox.y);
    const overlapBottom = Math.min(
      startHandleBox.y + startHandleBox.height,
      editControlBox.y + editControlBox.height,
    );
    const startHandleOverlapsEditControl = overlapRight > overlapLeft && overlapBottom > overlapTop;
    const overlapProbe = {
      x: overlapLeft + ((overlapRight - overlapLeft) / 2),
      y: overlapTop + ((overlapBottom - overlapTop) / 2),
    };
    // parity-check: allow-read-only-measurement-evaluate -- inspect the browser's real paint order at the overlap point
    const editControlPaintsAboveStartHandle = await this.page.evaluate(({ x, y }) => {
      const stack = document.elementsFromPoint(x, y);
      const editControlIndex = stack.findIndex((element) => element.closest?.('[data-loop-action-owner]'));
      const handleIndex = stack.findIndex((element) => element.closest?.('[data-loop-range-handle="start"]'));
      return editControlIndex >= 0 && handleIndex >= 0 && editControlIndex < handleIndex;
    }, overlapProbe);
    return {
      counts,
      visibility,
      duration,
      timeLabel,
      startLabel,
      endLabel,
      startValueNow: Number(await startHandle.getAttribute('aria-valuenow')),
      endValueNow: Number(await endHandle.getAttribute('aria-valuenow')),
      startHandleFraction: fractionForHandle(startHandleBox),
      endHandleFraction: fractionForHandle(endHandleBox),
      selectionLeftFraction: fractionForEdge(selectionLeft),
      selectionRightFraction: fractionForEdge(selectionRight),
      selectionStartErrorPixels: Math.abs(selectionLeft - startHandleCenter),
      selectionEndErrorPixels: Math.abs(selectionRight - endHandleCenter),
      waveformPixels,
      waveformBounds: waveformBox,
      selectionBounds: selectionBox,
      startHandleBounds: startHandleBox,
      endHandleBounds: endHandleBox,
      startHandleOverlapsEditControl,
      editControlPaintsAboveStartHandle,
      cursors: styles,
      pitchVisible: Boolean(pitchBox),
      timestampVisible: visibility.timeSlot,
      timeWaveformOverlap: timeBox.y < waveformBox.y + waveformBox.height
        && timeBox.y + timeBox.height > waveformBox.y,
      playerHeight: mainBox.height,
      waveformHeight: waveformBox.height,
    };
  }

  async readCompactLayoutSnapshot(entry) {
    const [entryBounds, playBounds, actionBounds, mainBounds, topRowBounds, pitchBounds, timelineBounds, timeBounds, repeatBounds, speedBounds, headerBounds, headingBounds, shellBounds] = await Promise.all([
      entry.boundingBox(),
      this.playButtonForEntry(entry).boundingBox(),
      this.loopActionForEntry(entry).boundingBox(),
      this.utilityMainForEntry(entry).boundingBox(),
      this.topRowForEntry(entry).boundingBox(),
      this.pitchControlForEntry(entry).boundingBox(),
      this.timelineWrapForEntry(entry).boundingBox(),
      this.savedLoopTimeForEntry(entry).boundingBox(),
      this.repeatButtonForEntry(entry).boundingBox(),
      this.speedControlForEntry(entry).boundingBox(),
      this.detailHeader.boundingBox(),
      entry.locator('.utility-loop-heading').boundingBox(),
      entry.locator('.utility-loop-shell').boundingBox(),
    ]);
    if (!entryBounds || !playBounds || !actionBounds || !mainBounds || !topRowBounds || !timelineBounds || !timeBounds || !repeatBounds || !speedBounds || !headerBounds || !headingBounds || !shellBounds) {
      throw new Error('Expected rendered compact saved-loop controls and top row.');
    }
    // parity-check: allow-read-only-measurement-evaluate -- read approved L03/L04 card insets independently of painted control bounds
    const cardInsets = await entry.evaluate(element => {
      const style = getComputedStyle(element);
      return {
        top: Number.parseFloat(style.paddingTop), right: Number.parseFloat(style.paddingRight),
        bottom: Number.parseFloat(style.paddingBottom), left: Number.parseFloat(style.paddingLeft),
        rowGap: Number.parseFloat(style.rowGap), border: Number.parseFloat(style.borderTopWidth),
      };
    });
    return {
      entryBounds,
      headingBounds,
      shellBounds,
      cardInsets,
      playBounds,
      scissorsBounds: actionBounds,
      mainBounds,
      topRowBounds,
      pitchBounds,
      timelineBounds,
      timeBounds,
      repeatBounds,
      speedBounds,
      headerBounds,
      firstEntryGap: entryBounds.y - (headerBounds.y + headerBounds.height),
      timeSlotCount: await entry.locator('[data-loop-time]').count(),
      legacyBoundaryTimeCount: await entry.locator('[data-loop-range-time]').count(),
      pitchText: String(await this.pitchControlForEntry(entry).textContent() || '').replace(/\s+/g, ' ').trim(),
      ordinaryTimelineVisible: await this.ordinaryTimelineForEntry(entry).isVisible(),
    };
  }

  async readLoopPodWidth(entry) {
    // parity-check: allow-read-only-measurement-evaluate -- read the rendered saved-loop pod width
    return this.loopPodForEntry(entry).evaluate(element => parseFloat(getComputedStyle(element).width));
  }

  async readLoopActionVisualSnapshot(entry) {
    // A hover widens the pod over 150 ms; its eased tail sits within a layout quantum of the end, so measure the
    // resting layout, not a frame of the transition.
    await waitForSettledMotion(entry);
    const action = this.loopActionForEntry(entry);
    const [rootBounds, podBounds, entryBounds, mainBounds, timelineBounds] = await Promise.all([
      action.boundingBox(),
      this.loopPodForEntry(entry).boundingBox(),
      entry.boundingBox(),
      this.utilityMainForEntry(entry).boundingBox(),
      this.timelineWrapForEntry(entry).boundingBox(),
    ]);
    if (!rootBounds || !podBounds || !entryBounds || !mainBounds || !timelineBounds) {
      throw new Error('Expected rendered saved-loop action and player geometry.');
    }
    // parity-check: allow-read-only-measurement-evaluate -- inspect rendered shared-loop visual state only
    const styles = await action.evaluate((root) => {
      const read = (selector) => {
        const element = root.querySelector(selector);
        if (!(element instanceof HTMLElement)) return null;
        const style = getComputedStyle(element);
        return { color: style.color, cursor: style.cursor, display: style.display, opacity: Number(style.opacity), textShadow: style.textShadow };
      };
      return {
        state: root.getAttribute('data-loop-action-state'),
        engaged: root.getAttribute('data-loop-action-engaged'),
        pod: read('[data-loop-action-pod]'),
        enter: read('[data-loop-action="enter"]'),
        create: read('[data-loop-action="create"]'),
        cancel: read('[data-loop-action="cancel"]'),
        divider: read('[data-loop-action-divider]'),
      };
    });
    return { rootBounds, podBounds, entryBounds, mainBounds, timelineBounds, styles };
  }

  async readSavedLoopVisualSnapshot(entry) {
    const loopId = String(await entry.getAttribute('data-utility-loop-entry') || '');
    const waveform = this.savedLoopWaveformForEntry(entry, loopId);
    const [waveformBounds, timelineBounds] = await Promise.all([
      waveform.boundingBox(),
      this.ordinaryTimelineForEntry(entry).boundingBox(),
    ]);
    if (!waveformBounds || !timelineBounds) throw new Error('Expected rendered saved-loop waveform and live playhead.');
    // parity-check: allow-read-only-measurement-evaluate -- inspect combined waveform symmetry and live playhead rendering
    const canvas = await waveform.evaluate((element) => {
      const pixels = element.getContext('2d')?.getImageData(0, 0, element.width, element.height).data || [];
      const midpoint = Math.floor(element.height / 2);
      let upperPixels = 0;
      let lowerPixels = 0;
      for (let y = 0; y < element.height; y += 1) {
        for (let x = 0; x < element.width; x += 1) {
          if (pixels[((y * element.width + x) * 4) + 3] === 0) continue;
          if (y < midpoint) upperPixels += 1;
          if (y > midpoint) lowerPixels += 1;
        }
      }
      return { upperPixels, lowerPixels };
    });
    // parity-check: allow-read-only-measurement-evaluate -- inspect the visible saved-loop playhead only
    const timeline = await this.ordinaryTimelineForEntry(entry).evaluate((element) => ({
      appearance: getComputedStyle(element).appearance,
      opacity: Number(getComputedStyle(element).opacity),
      trackBackground: getComputedStyle(element, '::-webkit-slider-runnable-track').backgroundColor,
      value: Number(element.value || 0),
      maximum: Number(element.max || 0),
      visible: !element.hidden && getComputedStyle(element).visibility !== 'hidden',
    }));
    // parity-check: allow-read-only-measurement-evaluate -- verify the canvas owns the saved-loop playhead paint
    const playhead = await waveform.evaluate((element, progressRatio) => {
      const pixels = element.getContext('2d')?.getImageData(0, 0, element.width, element.height).data || [];
      const playheadX = Math.max(0, Math.min(element.width - 1, Math.round(element.width * progressRatio)));
      let paintedRows = 0;
      for (let y = 0; y < element.height; y += 1) {
        if (pixels[((y * element.width + playheadX) * 4) + 3] > 0) paintedRows += 1;
      }
      return { paintedRowRatio: paintedRows / Math.max(1, element.height) };
    }, timeline.maximum > 0 ? timeline.value / timeline.maximum : 0);
    return { canvas, playhead, timeline, waveformBounds, timelineBounds };
  }

  audioByLoopId(loopId) {
    return this.page.locator(this.audioSelectorByLoopId(loopId));
  }

  async readAudioSnapshot(loopId) {
    const audio = this.audioByLoopId(loopId);
    // parity-check: allow-read-only-measurement-evaluate -- inspect native media state without mutating the app
    return audio.evaluate((element) => ({
      connected: element.isConnected,
      currentTime: Number(element.currentTime || 0),
      duration: Number(element.duration || 0),
      paused: Boolean(element.paused),
      playbackRate: Number(element.playbackRate || 0),
      pitch: Number(element.dataset.pitch || 0),
      speed: Number(element.dataset.speed || 0),
      src: String(element.currentSrc || element.getAttribute('src') || ''),
    }));
  }

  async readPlayingAudioCount() {
    // parity-check: allow-read-only-measurement-evaluate -- count connected native saved-loop players that remain unpaused
    return this.page.locator('[data-loop-audio]').evaluateAll(elements => (
      elements.filter(element => element.isConnected && !element.paused).length
    ));
  }

  async readWaveformBrightnessBalance(entry) {
    const waveform = this.ordinaryWaveformForEntry(entry);
    const timeline = this.ordinaryTimelineForEntry(entry);
    // parity-check: allow-read-only-measurement-evaluate -- read the semantic timeline progress used by the canvas
    const progressRatio = await timeline.evaluate((element) => {
      const maximum = Number(element.max || 0);
      return maximum > 0 ? Number(element.value || 0) / maximum : 0;
    });
    // parity-check: allow-read-only-measurement-evaluate -- compare rendered canvas opacity on either side of the live playhead
    return waveform.evaluate((element, progress) => {
      const context = element.getContext('2d');
      const pixels = context?.getImageData(0, 0, element.width, element.height).data || [];
      const playheadX = Math.round(element.width * progress);
      const margin = Math.max(4, Math.round(element.width * 0.02));
      const measure = (startX, endX) => {
        let alphaTotal = 0;
        const paintedAlphas = [];
        for (let y = 0; y < element.height; y += 1) {
          for (let x = startX; x < endX; x += 1) {
            const alpha = pixels[((y * element.width + x) * 4) + 3];
            if (alpha <= 0) continue;
            alphaTotal += alpha;
            paintedAlphas.push(alpha);
          }
        }
        paintedAlphas.sort((left, right) => left - right);
        const paintedPixels = paintedAlphas.length;
        return {
          meanAlpha: paintedPixels ? alphaTotal / paintedPixels : 0,
          paintedPixels,
          strongAlpha: paintedPixels
            ? paintedAlphas[Math.floor((paintedPixels - 1) * 0.9)]
            : 0,
        };
      };
      return {
        played: measure(0, Math.max(0, playheadX - margin)),
        unplayed: measure(Math.min(element.width, playheadX + margin), element.width),
        progressRatio: progress,
      };
    }, progressRatio);
  }

  errorToastByText(message) {
    return this.page.locator('#toast-layer .toast.is-error').filter({ hasText: message }).last();
  }

  async captureAudioHandle(loopId) {
    const handle = await this.audioByLoopId(loopId).elementHandle();
    if (!handle) throw new Error('Expected saved-loop audio for ' + loopId + '.');
    return handle;
  }

  async readAudioContinuity(previousHandle, loopId) {
    const currentHandle = await this.captureAudioHandle(loopId);
    // parity-check: allow-read-only-measurement-evaluate -- compare retained/current audio node identity only
    const sameNode = await previousHandle.evaluate(
      (previousNode, currentNode) => previousNode === currentNode && currentNode.isConnected,
      currentHandle,
    );
    return {
      sameNode,
      snapshot: await this.readAudioSnapshot(loopId),
    };
  }

  audioSelectorByLoopId(loopId) {
    return `[data-loop-audio="${loopId}"]`;
  }

  get detailHeaderTitleSelector() {
    return '#utility-problematic-detail .utility-loop-detail-header .utility-detail-title';
  }
}
