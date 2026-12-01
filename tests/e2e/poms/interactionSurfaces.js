import { readNavigationSelectionPaint } from './components/navigationTree.js';
import { expect } from '@playwright/test';

// All evaluations below observe rendered state; interactions use native Playwright input.
export async function expectStableButtonHover(page, button) {
  await page.mouse.move(1, 1);
  // parity-check: allow-read-only-measurement-evaluate -- compare rendered button colors
  const before = await button.evaluate(el => {
    const s = getComputedStyle(el);
    return { background: s.backgroundColor, image: s.backgroundImage, color: s.color };
  });
  // parity-check: allow-read-only-measurement-evaluate -- sample every frame across hover entry, including transient flashes
  const frames = button.evaluate(el => new Promise(resolve => {
    const samples = [];
    const started = performance.now();
    const sample = () => {
      const s = getComputedStyle(el);
      samples.push({ background: s.backgroundColor, image: s.backgroundImage, color: s.color });
      if (performance.now() - started >= 600) resolve(samples);
      else requestAnimationFrame(sample);
    };
    requestAnimationFrame(sample);
  }));
  await button.hover();
  for (const frame of await frames) expect(frame).toEqual(before);
}

export async function expectSelectionDragStaysInside(page, panel) {
  const text = panel.locator('[data-artist-info-summary]');
  await expect(text).not.toBeEmpty();
  const box = await text.boundingBox();
  const panelBox = await panel.boundingBox();
  const outside = { x: Math.max(2, panelBox.x - 12), y: box.y + 10 };
  await page.mouse.move(box.x + 12, box.y + 10);
  await page.mouse.down();
  try {
    await page.mouse.move(box.x + Math.min(box.width - 5, 160), box.y + 10, { steps: 12 });
    for (let i = 1; i <= 8; i++) {
      await page.mouse.move(outside.x, outside.y + i * 3);
      // parity-check: allow-read-only-measurement-evaluate -- inspect selection containment and pre-paint suppression
      const observed = await panel.evaluate(el => {
        const selection = document.getSelection();
        const cards = [...document.querySelectorAll('.album-card')];
        return {
          selectionInside: Boolean(selection?.anchorNode && el.contains(selection.anchorNode) && el.contains(selection.focusNode)),
          cardsUnselectable: cards.length > 0 && cards.every(card => getComputedStyle(card).userSelect === 'none'),
        };
      });
      expect(observed).toEqual({ selectionInside: true, cardsUnselectable: true });
      await expect(panel).toBeVisible();
    }
  } finally { await page.mouse.up(); }
  await expect(panel).toBeVisible();
  await page.mouse.click(outside.x, outside.y);
  await expect(panel).toBeHidden();
}

export async function expectCombinedLoopWaveform(page) {
  const canvas = page.locator('[data-loop-stereo-waveform]:visible').first();
  await expect(canvas).toBeVisible();
  // parity-check: allow-read-only-measurement-evaluate -- inspect rendered canvas pixels, no injected peaks
  await expect.poll(() => canvas.evaluate(el => {
    const { width, height } = el;
    const pixels = el.getContext('2d').getImageData(0, 0, width, height).data;
    const center = Math.floor(height / 2);
    let painted = 0;
    let connected = 0;
    for (let x = 4; x < width - 4; x++) {
      let min = height, max = -1;
      for (let y = 0; y < height; y++) if (pixels[(y * width + x) * 4 + 3] > 0) { min = Math.min(min, y); max = y; }
      if (max < 0) continue;
      painted++;
      if (min <= center && max >= center && pixels[(center * width + x) * 4 + 3] > 0) connected++;
    }
    return painted > width / 4 && connected / painted > 0.95;
  }), { message: 'L+R must form one connected waveform around a single centerline' }).toBe(true);
}

export async function expectAlbumPauseFirstClick(page, globalPlayerActions) {
  const play = page.locator('#track-modal .play-track-button').first();
  for (const delay of [0, 180, 350]) {
    await expect(play).toHaveAttribute('aria-label', 'Pause track');
    await play.click({ delay });
    await globalPlayerActions.waitForPlaybackState({ paused: true });
    await expect(play).toHaveAttribute('aria-label', 'Play track');
    await play.click();
    await globalPlayerActions.waitForPlaybackState({ paused: false });
  }
}

export async function expectLoopPauseFirstClick(page) {
  const play = page.locator('[data-loop-play]:visible').first();
  const id = await play.getAttribute('data-loop-play');
  const audio = page.locator(`[data-loop-audio="${id}"]`);
  // parity-check: allow-read-only-measurement-evaluate -- observe rendered DOM, canvas, or media state
  if (await audio.evaluate(el => el.paused)) await play.click();
  for (const delay of [0, 180, 350]) {
  // parity-check: allow-read-only-measurement-evaluate -- observe rendered DOM, canvas, or media state
    await expect.poll(() => audio.evaluate(el => el.paused)).toBe(false);
    await play.click({ delay });
  // parity-check: allow-read-only-measurement-evaluate -- observe rendered DOM, canvas, or media state
    await expect.poll(() => audio.evaluate(el => el.paused)).toBe(true);
    await expect(play).toHaveAttribute('aria-label', 'Play');
    await play.click();
  }
  // parity-check: allow-read-only-measurement-evaluate -- observe rendered DOM, canvas, or media state
  await expect.poll(() => audio.evaluate(el => el.paused)).toBe(false);
  await play.click();
  // parity-check: allow-read-only-measurement-evaluate -- observe rendered DOM, canvas, or media state
  await expect.poll(() => audio.evaluate(el => el.paused)).toBe(true);
}

export class InteractionSurfaces {
  constructor(page) {
    this.root = page.locator('html');
    this.play = page.locator('#player-play');
    this.sourcesTrigger = page.getByRole('button', { name: 'Sources', exact: true });
    this.sourcesMenu = page.locator('#gallery-sources-menu');
    this.settingsTrigger = page.getByRole('button', { name: 'Settings', exact: true });
    this.settingsMenu = page.locator('#account-menu');
    this.preview = page.locator('.player-preview-dock');
    this.playerTitle = page.locator('.player-title');
    this.selectedTreeItem = page.locator('.navigation-tree-item.is-selected').first();
    this.panelDefault = page.locator('[data-panel-outline-theme]');
    this.panelSwatches = page.locator('[data-interaction-color="panel_outline"]');
    this.combine = page.locator('[data-toggle-combine-similar-artists]');
    this.familyTrigger = page.locator('[data-gallery-bar-action="artist-family"]');
    this.viewTrigger = page.locator('[data-gallery-view-cluster] button.is-active');
    this.typeTrigger = page.locator('[data-gallery-bar-action="album-types"]');
    this.familyPanel = page.locator('#artist-family-panel');
    this.typeMenu = page.locator('#gallery-album-types-menu');
    this.combinedHeading = page.locator('.family-artist-header .artist-name').filter({ hasText: /^Neal Morse \/ / });
    this.mainArtistInfo = page.locator('.family-artist-header [data-artist-info-trigger][data-artist="Neal Morse"]').first();
    this.infoPanel = page.locator('[data-artist-info-overlay]');
    this.cards = page.locator('.album-card');
    this.albumArt = page.locator('#track-modal .track-modal-cover-button');
    this.playingRow = page.locator('#track-modal .album-track-table__row--playing');
    this.galleryScroll = page.locator('#albums-scroll');
    this.coverCards = page.locator('.album-card[data-gallery-display="covers"]');
    this.search = page.getByRole('combobox', { name: 'Search music' });
    this.recentSearches = page.locator('#recent-search-popover');
    this.loopPlay = page.locator('[data-loop-play]:visible').first();
    this.tagEditor = page.locator('#tag-editor-modal');
    this.tagTrackList = this.tagEditor.getByRole('list', { name: 'Files to edit', exact: true });
    this.tagFooter = this.tagEditor.locator('.editor-footer');
    this.tagRows = this.tagEditor.locator('[data-tag-editor-track]');
    this.tagSelectionButtons = this.tagRows.locator('.tag-editor-track-select');
    this.tagSelectionAccents = this.tagRows.locator('.tag-editor-track-accent');
  }

  async readTagSelectionPaint(index) {
    const reference = await readNavigationSelectionPaint(this.selectedTreeItem);
    const edge = reference?.accent;
    if (!edge || edge.content !== '""' || edge.width !== '3px' || !(parseFloat(edge.height) > 0)
      || edge.display === 'none' || edge.visibility !== 'visible' || Number(edge.opacity) <= 0
      || /^(?:transparent|rgba\([^)]*, 0\)|color\([^)]*\/ 0\))$/u.test(edge.backgroundColor)) {
      throw new Error('The selected artist must render its configured 3px selection edge');
    }
    // parity-check: allow-read-only-measurement-evaluate -- read actual Tag Editor selection paint independently of its NavigationTree reference
    const paint = await this.tagRows.nth(index).evaluate(row => {
      const style = getComputedStyle(row);
      const accent = getComputedStyle(row.querySelector('.tag-editor-track-accent'));
      return {
        fill: style.backgroundColor,
        accent: accent.backgroundColor,
        fillRole: style.getPropertyValue('--tag-editor-selection-fill').trim(),
        ink: style.getPropertyValue('--text').trim(),
        expectedFillRole: style.getPropertyValue('--selection-body-background').trim(),
      };
    });
    const expectedFill = reference.fill;
    return { ...paint, expectedFill, expectedAccent: edge.backgroundColor };
  }
}

export async function expectPartialCoverRow(page, surfaces) {
  await expect(surfaces.coverCards.first()).toBeVisible();
  await surfaces.galleryScroll.hover();
  await page.mouse.wheel(0, 75);
  // parity-check: allow-read-only-measurement-evaluate -- ensure virtualized cards intersect the bottom clipping edge
  await expect.poll(() => surfaces.galleryScroll.evaluate(scroll => {
    const bounds = scroll.getBoundingClientRect();
    return [...scroll.querySelectorAll('.album-card')].some(card => {
      const rect = card.getBoundingClientRect();
      return rect.top < bounds.bottom - 2 && rect.bottom > bounds.bottom + 2;
    });
  })).toBe(true);
  const last = surfaces.coverCards.last();
  await last.scrollIntoViewIfNeeded();
  await expect(last).toBeVisible();
}

export async function expectPreviewOccludesControls(preview) {
  // parity-check: allow-read-only-measurement-evaluate -- verify hit testing inside the sticky preview including its opaque padding
  const result = await preview.evaluate(el => {
    const box = el.getBoundingClientRect();
    const owner = document.elementFromPoint(box.left + 3, box.top + 3);
    const before = getComputedStyle(el, '::before');
    return { owned: owner === el || el.contains(owner), background: before.backgroundColor, pointerEvents: before.pointerEvents };
  });
  expect(result.owned).toBe(true);
  expect(result.background).not.toBe('rgba(0, 0, 0, 0)');
  expect(result.pointerEvents).toBe('auto');
}

export async function expectSlowActivationLights(play) {
  await play.click();
  // parity-check: allow-read-only-measurement-evaluate -- inspect the two CSS animation definitions
  const motion = await play.evaluate(el => ['::before', '::after'].map(pseudo => {
    const s = getComputedStyle(el, pseudo);
    return { duration: parseFloat(s.animationDuration), name: s.animationName, image: s.backgroundImage };
  }));
  for (const light of motion) {
    expect(light.duration).toBeCloseTo(0.95, 2);
    expect(light.name).toBe('album-track-play-activation');
    expect(light.image).toContain('conic-gradient');
  }
}

export async function expectSharedOutlineGeometry(surfaces, { closedBorderTopWidth } = {}) {
  if (!closedBorderTopWidth) throw new Error('Pass the closed Artist Family trigger border width read before opening.');
  // parity-check: allow-read-only-measurement-evaluate -- measure CSS joins and gradients without altering the page
  const join = await surfaces.familyTrigger.evaluate(trigger => {
    const owner = trigger.closest('[data-gallery-bar]');
    if (!owner) throw new Error('Artist Family trigger has no owning GalleryBar.');
    const panel = document.getElementById(trigger.getAttribute('aria-controls'));
    const bar = owner.getBoundingClientRect();
    const ownerStyle = getComputedStyle(owner);
    const rect = panel.getBoundingClientRect();
    const top = getComputedStyle(panel, '::after');
    return { y: rect.top + parseFloat(top.top), dividerY: bar.bottom - 1, height: top.height, fade: top.backgroundImage,
      ownerVisible: bar.width > 0 && bar.height > 0 && ownerStyle.display !== 'none'
        && ownerStyle.visibility === 'visible' };
  });
  expect(join.ownerVisible).toBe(true);
  expect(Math.abs(join.y - join.dividerY)).toBeLessThanOrEqual(1);
  // Mobile's Family divider is 2px; the separate button/gap outline is checked below.
  expect(join.height).toBe('2px');
  expect(join.fade).toContain('linear-gradient');
  // parity-check: allow-read-only-measurement-evaluate -- inspect interpolation and border continuity at the trigger
  const idle = await surfaces.familyTrigger.evaluate(el => {
    const s = getComputedStyle(el);
    const outline = getComputedStyle(el, '::after');
    const interior = getComputedStyle(el, '::before');
    return { image: s.backgroundImage, top: s.borderTopWidth, shadow: s.boxShadow, transition: s.transitionProperty,
      joinSideWidths: [parseFloat(interior.left) - parseFloat(outline.left),
        parseFloat(interior.right) - parseFloat(outline.right)] };
  });
  expect(idle.image).toContain('linear-gradient');
  // Owner-approved (2026-11-29): opening keeps the trigger's own border width (the 2px ring is its ::after),
  // so its contents never move.
  expect(idle.top).toBe(closedBorderTopWidth);
  expect(idle.joinSideWidths).toEqual([2, 2]);
  expect(idle.shadow).toBe('none');
  expect(idle.transition).toContain('--trigger-anchor-cap');
}

export async function expectAnchorFollowsUnfold(page, surfaces) {
  // parity-check: allow-read-only-measurement-evaluate -- observe each rendered anchor and panel join after its layout update
  const measurement = surfaces.familyPanel.evaluate(panel => new Promise(resolve => {
    const trigger = document.querySelector('[data-gallery-bar-action="artist-family"]');
    const samples = [];
    let pendingSample = null;
    const read = () => {
      const box = panel.getBoundingClientRect();
      const style = getComputedStyle(panel);
      // Where the joining line opens across the trigger, as trigger-anchor.css places it: the line box starts at
      // the panel's padding edge plus the ::after's left, and opens at --trigger-anchor-left inside that box.
      // It must stay on the inner edge of the trigger's painted ring (the ring's ::after box plus its line) while
      // the bar unfolds.
      const lineBoxLeft = box.left + parseFloat(style.borderLeftWidth) + parseFloat(getComputedStyle(panel, '::after').left);
      const openLeft = lineBoxLeft + parseFloat(style.getPropertyValue('--trigger-anchor-left'));
      const triggerStyle = getComputedStyle(trigger);
      const ringInner = trigger.getBoundingClientRect().left + parseFloat(triggerStyle.borderLeftWidth)
        + parseFloat(getComputedStyle(trigger, '::after').left) + (parseFloat(style.getPropertyValue('--trigger-anchor-line')) || 2);
      return { offset: Math.abs(openLeft - ringInner), devicePixelRatio: window.devicePixelRatio,
        visible: !panel.hidden && style.visibility !== 'hidden' && box.width > 0 && box.height > 0 };
    };
    // Production registered its observer when the panel opened. This observer
    // records the resulting geometry later in the same rendering update.
    const resize = new ResizeObserver(() => {
      if (pendingSample) pendingSample = read();
    });
    resize.observe(trigger);
    resize.observe(panel);
    resize.observe(trigger.parentElement);
    const sampleFrame = () => {
      // Finalize the preceding frame without forcing a newer animated layout.
      // If no resize callback corrected it, its provisional result still counts.
      if (pendingSample) samples.push(pendingSample);
      if (samples.length === 24) {
        resize.disconnect();
        resolve(samples);
        return;
      }
      pendingSample = read();
      requestAnimationFrame(sampleFrame);
    };
    requestAnimationFrame(sampleFrame);
  }));
  await surfaces.viewTrigger.click();
  const samples = await measurement;
  expect(samples.every(sample => sample.visible)).toBe(true);
  // Measure corrected, strictness kept: the join may differ from the ring only by the one-device-pixel rounding
  // trigger-anchor.js applies, so any lag while the bar unfolds still fails.
  const devicePixel = 1 / samples[0].devicePixelRatio;
  expect(Math.max(...samples.map(sample => sample.offset)), `join offset (allowed ${devicePixel}px)`).toBeLessThanOrEqual(devicePixel);
  await surfaces.viewTrigger.click();
}
