import { expect } from '@playwright/test';
import { decodeAudioSampleEvidence } from '../helpers/loopPlaybackEvidence.js';
import { authenticatedPageGet } from '../helpers/authenticatedPageRequest.js';

// The display preview edge the gallery's cover URLs ask for (DISPLAY_COVER_MAX_SIZE).
const LOOP_ARTWORK_PREVIEW_SIZE = 480;

function parseLoopTimeLabel(label) {
  const match = /^(?:(\d+):)?(\d+):([0-5]\d)\.(\d{3})$/.exec(String(label).trim());
  if (!match) return Number.NaN;
  const hours = Number(match[1] || 0);
  const minutes = Number(match[2]);
  if (match[1] !== undefined && minutes >= 60) return Number.NaN;
  return (hours * 3600) + (minutes * 60) + Number(match[3]) + (Number(match[4]) / 1000);
}

export class UtilityLoopsActions {
  async expectPausedLoopWaveformPainted(entry, loopId) {
    const card = this.utilityLoopsTab.loopEntryCard;
    await expect(entry).toBeAttached();
    const audio = card.audioByLoopId(loopId);
    await expect(audio).toHaveJSProperty('paused', true);
    await expect(card.ordinaryWaveformForEntry(entry)).toBeVisible();
    await expect.poll(() => card.readOrdinaryWaveformMiddlePaint(entry)).toBeGreaterThan(0);
    await expect(audio).toHaveJSProperty('paused', true);
  }

  async observeGroupWaveformLoad(title, expectedNames) {
    const frames = this.utilityLoopsTab.observeWaveformPresentationFrames(expectedNames);
    await this.selectGroupByTitle(title);
    return frames;
  }

  async startLoopAndExpectExclusive(previousLoopId, next) {
    const card = this.utilityLoopsTab.loopEntryCard;
    await card.playButtonForEntry(next.entry).click();
    await this.waitForLoopPlayback(next.loopId);
    await expect(card.audioByLoopId(previousLoopId)).toHaveJSProperty('paused', true);
    await expect(card.audioByLoopId(next.loopId)).toHaveJSProperty('paused', false);
    const previousPaused = await this.readLoopPlaybackSnapshot(previousLoopId);
    const nextStarted = await this.readLoopPlaybackSnapshot(next.loopId);
    const nextProgressed = await this.waitForLoopProgress(next.loopId, {
      afterCurrentTime: nextStarted.currentTime,
      allowWrap: false,
    });
    const previousAfterNextProgress = await this.readLoopPlaybackSnapshot(previousLoopId);
    expect(previousAfterNextProgress.currentTime).toBeCloseTo(previousPaused.currentTime, 3);
    expect(nextProgressed.currentTime).toBeGreaterThan(nextStarted.currentTime);
    expect(await card.readPlayingAudioCount()).toBe(1);
    return { previousPaused, previousAfterNextProgress, nextStarted, nextProgressed };
  }

  constructor(utilityLoopsTab) {
    this.utilityLoopsTab = utilityLoopsTab;
  }

  async waitForLoopPlayback(loopId, options = {}) {
    await this.utilityLoopsTab.waitForPageCondition((audioSelector) => {
      const audio = document.querySelector(audioSelector);
      return audio instanceof HTMLMediaElement
        && Number(audio.duration || 0) > 0
        && !audio.paused;
    }, {
      timeout: options.timeout || 10000,
    }, this.utilityLoopsTab.loopEntryCard.audioSelectorByLoopId(loopId));
  }

  async waitForLoopPlaybackState(loopId, expected, options = {}) {
    await this.utilityLoopsTab.waitForPageCondition((checkpoint) => {
      const audio = document.querySelector(checkpoint.audioSelector);
      return audio instanceof HTMLMediaElement
        && Boolean(audio.paused) === checkpoint.paused;
    }, {
      timeout: options.timeout || 10000,
    }, {
      audioSelector: this.utilityLoopsTab.loopEntryCard.audioSelectorByLoopId(loopId),
      paused: Boolean(expected.paused),
    });
    return this.readLoopPlaybackSnapshot(loopId);
  }

  async waitForLoopMediaReady(loopId, options = {}) {
    await this.utilityLoopsTab.waitForPageCondition((audioSelector) => {
      const audio = document.querySelector(audioSelector);
      return audio instanceof HTMLMediaElement
        && (
          Number(audio.duration || 0) > 0
          || Number(audio.readyState || 0) >= 1
          || Number(audio.networkState || 0) === HTMLMediaElement.NETWORK_IDLE
        );
    }, {
      timeout: options.timeout || 10000,
    }, this.utilityLoopsTab.loopEntryCard.audioSelectorByLoopId(loopId));
  }

  // Opening the tab draws a "Loading..." placeholder in the empty-state slot two frames before the list's load
  // starts, and only that start raises the data generation. After a cold reload the generation is 0, so ready
  // means a load has started and finished: a generation above the caller's (default 0) with no load in flight.
  async waitForReady(options = {}) {
    await this.utilityLoopsTab.waitForPageCondition((selectors) => {
      if (typeof state === 'undefined' || state.utility?.activeTab !== 'loops') return false;
      if (state.utility?.loopsLoading) return false;
      if (Number(state.utility.loopDataGeneration || 0) <= selectors.afterGeneration) return false;
      return Boolean(document.querySelector(selectors.treeSelector))
        || Boolean(document.querySelector(selectors.emptyStateSelector));
    }, {
      timeout: options.timeout || 60000,
    }, {
      afterGeneration: options.afterGeneration ?? 0,
      treeSelector: this.utilityLoopsTab.loopTree.treeSelector,
      emptyStateSelector: this.utilityLoopsTab.mainBody.emptyStateSelector,
    });
  }

  // Reopening Settings on the Loops tab reloads the list two frames after
  // paint, while the previous list still satisfies waitForReady. Wait for
  // that reload's own generation instead.
  async reopenAndWaitForReload(reopen, options = {}) {
    const afterGeneration = await this.utilityLoopsTab.readLoopDataGeneration();
    await reopen();
    await this.waitForReady({ ...options, afterGeneration });
  }

  async readSummary() {
    const emptyStateCount = await this.utilityLoopsTab.emptyState.count();
    return {
      groupCount: await this.utilityLoopsTab.loopTree.trees.count(),
      entryCount: await this.utilityLoopsTab.loopEntryCard.entries.count(),
      hasHeader: await this.utilityLoopsTab.loopEntryCard.detailHeader.count() > 0,
      emptyState: emptyStateCount
        ? String(await this.utilityLoopsTab.emptyState.textContent() || '').trim()
        : '',
    };
  }

  async selectGroupByTitle(title, options = {}) {
    await this.utilityLoopsTab.loopTree.groupButtonByTitle(title).click();
    await this.utilityLoopsTab.waitForPageCondition((expected) => {
      const headerTitle = (document.querySelector(expected.detailHeaderTitleSelector)?.textContent || '').trim();
      return headerTitle === expected.title;
    }, {
      timeout: options.timeout || 60000,
    }, {
      title,
      detailHeaderTitleSelector: this.utilityLoopsTab.loopEntryCard.detailHeaderTitleSelector,
    });
  }

  async readGroupSummaryByTitle(title) {
    const button = this.utilityLoopsTab.loopTree.groupButtonByTitle(title);
    const count = this.utilityLoopsTab.loopTree.countForGroup(button);
    await expect(count).toHaveCount(1);
    await expect(count).toHaveAttribute('hidden', '');
    return {
      title: ((await this.utilityLoopsTab.loopTree.titleForGroup(button).textContent()) || '').trim(),
      meta: ((await this.utilityLoopsTab.loopTree.metaForGroup(button).textContent()) || '').trim(),
      count: Number((await count.textContent()).trim()),
    };
  }

  async readDetailSummary() {
    const entryCard = this.utilityLoopsTab.loopEntryCard;
    return {
      title: String(await entryCard.detailTitle.textContent() || '').trim(),
      meta: (await entryCard.detailMetas.allTextContents())
        .map((value) => String(value || '').trim())
        .filter(Boolean),
      entryCount: await entryCard.detailEntries.count(),
    };
  }

  async resolveLoopEntryByName(name) {
    const entry = this.utilityLoopsTab.loopEntryCard.entryByName(name);
    const matchingEntryCount = await entry.count();
    if (matchingEntryCount !== 1) {
      throw new Error(
        'Expected exactly one saved loop entry named '
        + JSON.stringify(name)
        + ', found '
        + matchingEntryCount
        + '. Use a stable loop identity when names are duplicated.',
      );
    }
    const loopId = String(await entry.getAttribute('data-utility-loop-entry') || '');
    if (!loopId) {
      throw new Error('Expected a saved loop entry named ' + JSON.stringify(name) + '.');
    }
    return { entry, loopId };
  }

  async pressSpaceBeforeLoopOwnership(groupTitle, options = {}) {
    await expect(this.utilityLoopsTab.loopEntryCard.detailTitle).toHaveText(groupTitle);
    // A NavigationTree button owns native Space activation. Click noninteractive
    // heading text, then use the body shortcut without claiming a saved loop.
    await this.utilityLoopsTab.loopEntryCard.detailTitle.click();
    const neutralControl = this.utilityLoopsTab.neutralKeyboardTarget;
    await neutralControl.focus();
    await expect(neutralControl).toBeFocused();
    await neutralControl.press('Space');
    await options.afterSpace?.();
    await expect(neutralControl).toBeFocused();
  }

  async pressSpaceForOwnedLoopByName(name, expected, options = {}) {
    const { entry, loopId } = await this.resolveLoopEntryByName(name);
    const playButton = this.utilityLoopsTab.loopEntryCard.playButtonForEntry(entry);
    await playButton.focus();
    await expect(playButton).toBeFocused();
    await playButton.press('Space');
    const snapshot = await this.waitForLoopPlaybackState(loopId, expected, options);
    await expect(playButton).toBeFocused();
    return { loopId, snapshot };
  }

  async pressNeutralSpaceForOwnedLoop(groupTitle, loopId, expected, options = {}) {
    await expect(this.utilityLoopsTab.loopEntryCard.detailTitle).toHaveText(groupTitle);
    // A NavigationTree button owns native Space activation. Click noninteractive
    // heading text, then use the body shortcut without claiming a saved loop.
    await this.utilityLoopsTab.loopEntryCard.detailTitle.click();
    const neutralControl = this.utilityLoopsTab.neutralKeyboardTarget;
    await neutralControl.focus();
    await expect(neutralControl).toBeFocused();
    await neutralControl.press('Space');
    const snapshot = await this.waitForLoopPlaybackState(loopId, expected, options);
    await expect(neutralControl).toBeFocused();
    return snapshot;
  }

  async pressNeutralSpaceAfterGlobalReclaim(groupTitle, loopId, expectedLoop, options = {}) {
    await expect(this.utilityLoopsTab.loopEntryCard.detailTitle).toHaveText(groupTitle);
    // A NavigationTree button owns native Space activation. Click noninteractive
    // heading text, then use the body shortcut without claiming a saved loop.
    await this.utilityLoopsTab.loopEntryCard.detailTitle.click();
    const neutralControl = this.utilityLoopsTab.neutralKeyboardTarget;
    await neutralControl.focus();
    await expect(neutralControl).toBeFocused();
    await neutralControl.press('Space');
    await options.afterSpace?.();
    const snapshot = await this.waitForLoopPlaybackState(loopId, expectedLoop, options);
    await expect(neutralControl).toBeFocused();
    return snapshot;
  }

  async pressSpaceAfterLoopOwnershipReset(groupTitle, options = {}) {
    await expect(this.utilityLoopsTab.loopEntryCard.detailTitle).toHaveText(groupTitle);
    // A NavigationTree button owns native Space activation. Click noninteractive
    // heading text, then use the body shortcut without claiming a saved loop.
    await this.utilityLoopsTab.loopEntryCard.detailTitle.click();
    const neutralControl = this.utilityLoopsTab.neutralKeyboardTarget;
    await neutralControl.focus();
    await expect(neutralControl).toBeFocused();
    await neutralControl.press('Space');
    await options.afterSpace?.();
    await expect(neutralControl).toBeFocused();
  }

  async readLoopPlaybackSnapshot(loopId) {
    return this.utilityLoopsTab.loopEntryCard.readAudioSnapshot(loopId);
  }

  async readDecodedLoopSampleEvidence(loopId) {
    const snapshot = await this.readLoopPlaybackSnapshot(loopId);
    if (!snapshot.src) throw new Error(`Loop ${loopId} has no exact current source.`);
    const response = await authenticatedPageGet(this.utilityLoopsTab.page, snapshot.src);
    if (!response.ok()) {
      throw new Error(`Loop media returned HTTP ${response.status()} for ${snapshot.src}.`);
    }
    return {
      currentSrc: snapshot.src,
      ...decodeAudioSampleEvidence(await response.body()),
    };
  }

  async captureLoopAudioHandle(loopId) {
    return this.utilityLoopsTab.loopEntryCard.captureAudioHandle(loopId);
  }

  async dragLoopAfterByName(sourceName, targetName) {
    const card = this.utilityLoopsTab.loopEntryCard;
    const { entry: source } = await this.resolveLoopEntryByName(sourceName);
    const { entry: target } = await this.resolveLoopEntryByName(targetName);
    const bounds = await target.boundingBox();
    if (!bounds) throw new Error('Expected a visible reorder target.');
    const [response] = await Promise.all([
      this.utilityLoopsTab.page.waitForResponse(response =>
        response.request().method() === 'POST' && new URL(response.url()).pathname === '/loops/reorder'),
      card.dragHandleForEntry(source).dragTo(target, {
        targetPosition: { x: Math.min(30, bounds.width / 2), y: bounds.height - 12 },
      }),
    ]);
    expect(response.status()).toBe(200);
    const result = await response.json();
    await expect.poll(() => card.readPanelOrder()).toEqual(result.ordered_ids);
    return result;
  }

  async verifyLoopInsertionCues() {
    const page = this.utilityLoopsTab.page;
    const card = this.utilityLoopsTab.loopEntryCard;
    const originalOrder = await card.readPanelOrder();
    expect(originalOrder.length).toBeGreaterThanOrEqual(3);
    for (const [sourceIndex, targetIndex, position, offset] of [
      [originalOrder.length - 1, 0, 'before', -5],
      [originalOrder.length - 1, 1, 'before', -6],
      [0, originalOrder.length - 1, 'after', 5],
    ]) {
      const source = card.detailEntries.nth(sourceIndex);
      const target = card.detailEntries.nth(targetIndex);
      await card.dragHandleForEntry(source).hover();
      await page.mouse.down();
      try {
        const handle = await card.dragHandleForEntry(source).boundingBox();
        expect(handle).not.toBeNull();
        await page.mouse.move(handle.x + handle.width / 2 + 12, handle.y + handle.height / 2, { steps: 4 });
        await target.scrollIntoViewIfNeeded();
        let point = await card.readInsertionTarget(target, position, offset);
        if (!point.visible) {
          await page.mouse.move(point.x, point.rowY);
          await page.mouse.wheel(0, point.scrollBy);
          await expect.poll(async () => (await card.readInsertionTarget(target, position, offset)).visible).toBe(true);
          point = await card.readInsertionTarget(target, position, offset);
        }
        const { x, y } = point;
        await page.mouse.move(x, y, { steps: 8 });
        await page.mouse.move(x, y);
        await expect(target).toHaveClass(new RegExp(`\\bis-drop-${position}\\b`));
        expect(await card.readInsertionCue(target, position)).toEqual({ painted: true, unclipped: true });
      } finally {
        await page.keyboard.press('Escape');
        await page.mouse.up();
      }
      await expect(target).not.toHaveClass(/\bis-drop-(before|after)\b/);
      expect(await card.readPanelOrder()).toEqual(originalOrder);
    }
  }

  // [artworkRequests]: tab.recordLoopArtworkRequests(), started before Loops opened.
  async verifySongArtworkAndYear(title, expectedYear, artworkRequests) {
    const tab = this.utilityLoopsTab;
    const song = tab.loopTree.groupButtonByTitle(title);
    await expect(tab.loopTree.metaForGroup(song)).toContainText(String(expectedYear));
    await expect(tab.headerArtbox).toHaveAttribute('data-album-artbox-state', 'ready');
    // The small artboxes (the song's tree row and the detail header) show the display preview, never full size.
    await expect.poll(async () => {
      const images = await tab.readArtboxImageEvidence();
      return images.length >= 2 && images.every((image) => image.complete && image.naturalWidth > 0);
    }, { message: 'every Loops artbox image decodes' }).toBe(true);
    const previews = await tab.readArtboxImageEvidence();
    for (const preview of previews) {
      expect(new URL(preview.src).searchParams.get('size'), preview.src).toBe(String(LOOP_ARTWORK_PREVIEW_SIZE));
      expect(Math.max(preview.naturalWidth, preview.naturalHeight), preview.src)
        .toBeLessThanOrEqual(LOOP_ARTWORK_PREVIEW_SIZE);
    }
    expect(artworkRequests.length, 'Loops requested its artwork').toBeGreaterThan(0);
    expect(artworkRequests.filter((url) => (
      new URL(url).searchParams.get('size') !== String(LOOP_ARTWORK_PREVIEW_SIZE)
    )), 'every Loops artbox request is the preview variant').toEqual([]);
    const fullSource = new URL(await tab.headerArtworkTrigger.getAttribute('data-cover-src'), previews[0].src).href;
    expect(new URL(fullSource).searchParams.has('size'), fullSource).toBe(false);
    const retained = await song.elementHandle();
    try {
      await tab.headerArtworkTrigger.click();
      await expect(tab.lightbox).toBeVisible();
      await expect(tab.lightboxImage).toBeVisible();
      // Enlarging loads the full-size artwork through the shared lightbox, at its exact URL.
      await expect.poll(async () => {
        const enlarged = await tab.readLightboxImageEvidence();
        return enlarged.src === fullSource && enlarged.complete && enlarged.naturalWidth > 0;
      }, { message: 'the lightbox decodes the full-size loop artwork' }).toBe(true);
      expect(artworkRequests).toContain(fullSource);
      expect((await tab.readLightboxImageEvidence()).naturalWidth)
        .toBeGreaterThanOrEqual(Math.max(...previews.map((preview) => preview.naturalWidth)));
      await tab.lightboxClose.click();
      await expect(tab.lightbox).toBeHidden();
      expect(await tab.loopTree.isRetainedSelectedSong(retained)).toBe(true);
    } finally { await retained.dispose(); }
  }

  async readLoopContinuity(previousHandle, loopId) {
    return this.utilityLoopsTab.loopEntryCard.readAudioContinuity(previousHandle, loopId);
  }

  async readLoopEditorStateByName(name) {
    const { entry, loopId } = await this.resolveLoopEntryByName(name);
    const snapshot = await this.utilityLoopsTab.loopEntryCard.readSavedLoopEditorSnapshot(entry);
    return {
      ...snapshot,
      loopId,
      startSeconds: snapshot.startLabel === undefined
        ? Number.NaN
        : parseLoopTimeLabel(snapshot.startLabel),
      endSeconds: snapshot.endLabel === undefined
        ? Number.NaN
        : parseLoopTimeLabel(snapshot.endLabel),
    };
  }

  async readCompactLoopLayoutByName(name) {
    const { entry, loopId } = await this.resolveLoopEntryByName(name);
    return {
      loopId,
      ...await this.utilityLoopsTab.loopEntryCard.readCompactLayoutSnapshot(entry),
    };
  }

  async readSidebarExpansionSummary() {
    return {
      groupCount: await this.utilityLoopsTab.loopTree.groupButtons.count(),
      expandedGroupCount: await this.utilityLoopsTab.loopTree.expandedToggles.count(),
      childLoopCount: await this.utilityLoopsTab.loopTree.childButtons.count(),
    };
  }

  async expandGroupByTitle(title) {
    const groupButton = this.utilityLoopsTab.loopTree.groupButtonByTitle(title);
    const toggle = this.utilityLoopsTab.loopTree.collapseToggleForGroup(groupButton);
    await expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await toggle.click();
    await expect(this.utilityLoopsTab.loopTree.collapseToggleForGroup(
      this.utilityLoopsTab.loopTree.groupButtonByTitle(title),
    )).toHaveAttribute('aria-expanded', 'true');
  }

  async readLoopActionVisualStateByName(name) {
    const { entry, loopId } = await this.resolveLoopEntryByName(name);
    return { loopId, ...await this.utilityLoopsTab.loopEntryCard.readLoopActionVisualSnapshot(entry) };
  }

  async hoverLoopActionByName(name, target = 'enter') {
    const { entry } = await this.resolveLoopEntryByName(name);
    const entryCard = this.utilityLoopsTab.loopEntryCard;
    await entryCard.playButtonForEntry(entry).hover();
    await expect(entryCard.loopActionForEntry(entry)).toHaveAttribute('data-loop-action-engaged', 'true');
    const locator = target === 'create'
      ? entryCard.loopCreateButtonForEntry(entry)
      : target === 'cancel'
        ? entryCard.loopCancelButtonForEntry(entry)
        : entryCard.loopScissorsButtonForEntry(entry);
    const bounds = await locator.boundingBox();
    if (!bounds) throw new Error(`Expected the ${target} loop action for ${JSON.stringify(name)} to have rendered bounds.`);
    await this.utilityLoopsTab.page.mouse.move(
      bounds.x + (bounds.width / 2),
      bounds.y + (bounds.height / 2),
    );
    await expect(entryCard.loopActionForEntry(entry))
      .toHaveAttribute('data-loop-action-engaged', 'true');
    const style = await entryCard.controlStyleForEntry(entry).getAttribute('data-loop-control-style');
    const editing = await entryCard.loopActionForEntry(entry).getAttribute('data-loop-action-state') === 'editing';
    const expectedWidth = style === 'companion' ? (editing ? 88 : 58) : (editing ? 65 : 34);
    // One CSS layout quantum, accounting for the saved-loop 0.8 scale.
    await expect.poll(async () => Math.abs((await entryCard.readLoopPodWidth(entry)) - expectedWidth))
      .toBeLessThanOrEqual(1 / (64 * 0.8));
    return entryCard.readLoopActionVisualSnapshot(entry);
  }

  async moveAwayFromLoopActionByName(name) {
    const { entry } = await this.resolveLoopEntryByName(name);
    await this.utilityLoopsTab.page.mouse.move(2, 2);
    await expect(this.utilityLoopsTab.loopEntryCard.loopActionForEntry(entry))
      .toHaveAttribute('data-loop-action-engaged', 'false');
    await expect(this.utilityLoopsTab.loopEntryCard.loopActionForEntry(entry)).toHaveCSS('opacity', '0');
    return this.utilityLoopsTab.loopEntryCard.readLoopActionVisualSnapshot(entry);
  }

  async readSavedLoopVisualStateByName(name) {
    const { entry, loopId } = await this.resolveLoopEntryByName(name);
    return { loopId, ...await this.utilityLoopsTab.loopEntryCard.readSavedLoopVisualSnapshot(entry) };
  }

  async activateCreateAnotherLoopByName(name) {
    const { entry, loopId } = await this.resolveLoopEntryByName(name);
    await this.hoverLoopActionByName(name, 'create');
    await this.utilityLoopsTab.loopEntryCard.loopCreateButtonForEntry(entry).click();
    return loopId;
  }

  async activateCreateAnotherLoopWithEnterByName(name) {
    const { entry, loopId } = await this.resolveLoopEntryByName(name);
    const requests = [];
    const observe = (request) => {
      if (request.method() === 'POST' && new URL(request.url()).pathname === '/loops/create') requests.push(request);
    };
    this.utilityLoopsTab.page.on('request', observe);
    try {
      const focusTarget = this.utilityLoopsTab.loopEntryCard.savedLoopBoundaryHandleForEntry(
        entry,
        'start',
        loopId,
      );
      await focusTarget.focus();
      await expect(focusTarget).toBeFocused();
      await focusTarget.press('Enter');
    } finally {
      this.utilityLoopsTab.page.off('request', observe);
    }
    return { loopId, requestCount: requests.length };
  }

  async revealCreateAnotherLoopEditorByName(name, options = {}) {
    const { entry, loopId } = await this.resolveLoopEntryByName(name);
    await this.hoverLoopActionByName(name, 'enter');
    await this.utilityLoopsTab.loopEntryCard.loopScissorsButtonForEntry(entry).click();
    const entryCard = this.utilityLoopsTab.loopEntryCard;
    await expect(entryCard.savedLoopEditRangeForEntry(entry, loopId)).toBeVisible({
      timeout: options.timeout || 60000,
    });
    await expect(entryCard.savedLoopWaveformForEntry(entry, loopId)).toBeVisible({
      timeout: options.timeout || 60000,
    });
    await expect(entryCard.savedLoopBoundaryHandleForEntry(entry, 'start', loopId)).toBeVisible({
      timeout: options.timeout || 60000,
    });
    await expect(entryCard.savedLoopBoundaryHandleForEntry(entry, 'end', loopId)).toBeVisible({
      timeout: options.timeout || 60000,
    });
    return {
      loopId,
      ...await entryCard.readSavedLoopEditorSnapshot(entry),
    };
  }

  async cancelCreateAnotherLoopByName(name, options = {}) {
    const { entry } = await this.resolveLoopEntryByName(name);
    const requests = [];
    const observe = (request) => {
      if (request.method() === 'POST' && new URL(request.url()).pathname === '/loops/create') requests.push(request);
    };
    this.utilityLoopsTab.page.on('request', observe);
    const entryCard = this.utilityLoopsTab.loopEntryCard;
    try {
      await this.hoverLoopActionByName(name, 'cancel');
      await entryCard.loopCancelButtonForEntry(entry).click();
      await expect(entryCard.loopActionForEntry(entry)).toHaveAttribute('data-loop-action-state', 'idle');
      await expect(entryCard.savedLoopMainSurfaceForEntry(entry)).toBeVisible({ timeout: options.timeout || 60000 });
      await expect(entryCard.savedLoopEditRangeForEntry(entry)).toBeHidden({ timeout: options.timeout || 60000 });
      await expect(entryCard.ordinaryTimelineForEntry(entry)).toBeVisible({ timeout: options.timeout || 60000 });
      await expect(entryCard.ordinaryTimeForEntry(entry)).toBeVisible({ timeout: options.timeout || 60000 });
    } finally {
      this.utilityLoopsTab.page.off('request', observe);
    }
    return { requestCount: requests.length };
  }

  async escapeCreateAnotherLoopByName(name, options = {}) {
    const { entry } = await this.resolveLoopEntryByName(name);
    const requests = [];
    const observe = (request) => {
      if (request.method() === 'POST' && new URL(request.url()).pathname === '/loops/create') requests.push(request);
    };
    this.utilityLoopsTab.page.on('request', observe);
    const entryCard = this.utilityLoopsTab.loopEntryCard;
    try {
      const focusTarget = options.focusTarget === 'repeat'
        ? entryCard.repeatButtonForEntry(entry)
        : entryCard.savedLoopBoundaryHandleForEntry(entry, 'start');
      await focusTarget.focus();
      await expect(focusTarget).toBeFocused();
      await focusTarget.press('Escape');
      await expect(entry).toBeVisible();
      await expect(entryCard.loopActionForEntry(entry)).toHaveAttribute('data-loop-action-state', 'idle');
      await expect(entryCard.savedLoopMainSurfaceForEntry(entry)).toBeVisible({ timeout: options.timeout || 60000 });
      await expect(entryCard.savedLoopEditRangeForEntry(entry)).toBeHidden({ timeout: options.timeout || 60000 });
      await expect(entryCard.ordinaryTimelineForEntry(entry)).toBeVisible({ timeout: options.timeout || 60000 });
      await expect(entryCard.ordinaryTimeForEntry(entry)).toBeVisible({ timeout: options.timeout || 60000 });
    } finally {
      this.utilityLoopsTab.page.off('request', observe);
    }
    return { requestCount: requests.length };
  }

  async clickLoopRangeByName(name, targetFraction) {
    const fraction = Math.min(0.98, Math.max(0.02, Number(targetFraction)));
    const { entry, loopId } = await this.resolveLoopEntryByName(name);
    const waveform = this.utilityLoopsTab.loopEntryCard.savedLoopWaveformForEntry(entry, loopId);
    const waveformBox = await waveform.boundingBox();
    if (!waveformBox) throw new Error('Expected a rendered saved-loop waveform.');
    const before = await this.readLoopEditorStateByName(name);
    await this.utilityLoopsTab.page.mouse.click(
      waveformBox.x + (waveformBox.width * fraction),
      waveformBox.y + (waveformBox.height / 2),
    );
    const targetSeconds = before.duration * fraction;
    await expect.poll(
      async () => (await this.readLoopPlaybackSnapshot(loopId)).currentTime,
      { timeout: 60000 },
    ).toBeCloseTo(targetSeconds, 0);
    return {
      targetFraction: fraction,
      targetSeconds,
      playback: await this.readLoopPlaybackSnapshot(loopId),
      before,
      after: await this.readLoopEditorStateByName(name),
    };
  }

  async dragLoopBoundaryByName(name, boundary, targetFraction) {
    const normalizedBoundary = String(boundary);
    if (!['start', 'end'].includes(normalizedBoundary)) {
      throw new Error('Loop boundary must be start or end.');
    }
    const fraction = Math.min(0.95, Math.max(0.05, Number(targetFraction)));
    const { entry, loopId } = await this.resolveLoopEntryByName(name);
    const entryCard = this.utilityLoopsTab.loopEntryCard;
    // The expanded edit controls intentionally paint above the start handle.
    // Leave the compound control so its normal hover lifecycle exposes the handle.
    await entryCard.detailTitle.hover();
    await expect(entryCard.loopActionForEntry(entry)).toHaveAttribute('data-loop-action-engaged', 'false');
    const waveform = entryCard.savedLoopWaveformForEntry(entry, loopId);
    const handle = entryCard.savedLoopBoundaryHandleForEntry(entry, normalizedBoundary, loopId);
    const waveformBox = await waveform.boundingBox();
    const handleBox = await handle.boundingBox();
    if (!waveformBox || !handleBox) {
      throw new Error('Expected rendered waveform and loop boundary handle bounds before dragging.');
    }
    await handle.hover();
    await this.utilityLoopsTab.page.mouse.down();
    await this.utilityLoopsTab.page.mouse.move(
      waveformBox.x + (waveformBox.width * fraction),
      waveformBox.y + (waveformBox.height / 2),
      { steps: 8 },
    );
    const dragSnapshot = await this.readLoopEditorStateByName(name);
    await this.utilityLoopsTab.page.mouse.up();
    return {
      ...await this.readLoopEditorStateByName(name),
      dragSnapshot,
    };
  }

  async adjustLoopBoundaryWithKeyboard(name, boundary, key) {
    const { entry, loopId } = await this.resolveLoopEntryByName(name);
    const handle = this.utilityLoopsTab.loopEntryCard.savedLoopBoundaryHandleForEntry(entry, boundary, loopId);
    await handle.focus();
    await handle.press(key);
    return Number(await handle.getAttribute('aria-valuenow'));
  }

  async expectCreateAnotherLoopEditorActiveByName(name, options = {}) {
    const { entry, loopId } = await this.resolveLoopEntryByName(name);
    const entryCard = this.utilityLoopsTab.loopEntryCard;
    await expect(entryCard.loopActionForEntry(entry)).toHaveAttribute('data-loop-action-state', 'editing', {
      timeout: options.timeout || 60000,
    });
    await expect(entryCard.savedLoopEditRangeForEntry(entry, loopId)).toBeVisible({
      timeout: options.timeout || 60000,
    });
    return this.readLoopPlaybackSnapshot(loopId);
  }

  async waitForAutomaticLoopEditorExpiryByName(name, options = {}) {
    const { entry, loopId } = await this.resolveLoopEntryByName(name);
    const entryCard = this.utilityLoopsTab.loopEntryCard;
    await expect(entryCard.loopActionForEntry(entry)).toHaveAttribute('data-loop-action-state', 'idle', {
      timeout: options.timeout || 60000,
    });
    await expect(entryCard.savedLoopEditRangeForEntry(entry, loopId)).toBeHidden({
      timeout: options.timeout || 60000,
    });
    return this.waitForLoopPlaybackState(loopId, { paused: true }, options);
  }

  async waitForLoopProgress(loopId, options = {}) {
    const afterCurrentTime = Math.max(0, Number(options.afterCurrentTime) || 0);
    const minimumDelta = Math.max(0.05, Number(options.minimumDelta) || 0.2);
    await this.utilityLoopsTab.waitForPageCondition((expected) => {
      const audio = document.querySelector(expected.audioSelector);
      if (!(audio instanceof HTMLMediaElement) || audio.paused) return false;
      const currentTime = Number(audio.currentTime || 0);
      return currentTime >= expected.afterCurrentTime + expected.minimumDelta
        || (
          expected.allowWrap
          && expected.afterCurrentTime >= expected.minimumDelta
          && currentTime <= expected.afterCurrentTime - expected.minimumDelta
        );
    }, {
      timeout: options.timeout || 60000,
    }, {
      audioSelector: this.utilityLoopsTab.loopEntryCard.audioSelectorByLoopId(loopId),
      afterCurrentTime,
      minimumDelta,
      allowWrap: options.allowWrap !== false,
    });
    return this.readLoopPlaybackSnapshot(loopId);
  }

  async enableRepeatByName(name) {
    const { entry, loopId } = await this.resolveLoopEntryByName(name);
    const repeatButton = this.utilityLoopsTab.loopEntryCard.repeatButtonForEntry(entry);
    if (await repeatButton.getAttribute('aria-pressed') !== 'true') {
      await repeatButton.click();
    }
    await this.utilityLoopsTab.loopEntryCard.expectRepeatPressedForEntry(entry);
    return loopId;
  }

  // Repeat first, then Play, as a user can: the repeat button works on a paused loop. Pressing repeat after Play
  // races the loop's own end, and a loop that ended before the click stays paused at its end with repeat on
  // (FTC-PLAYER-017, PR Gates run 51674354272: a 0.6 s loop left the click 0.4 s).
  async playLoopOnRepeatByName(name, options = {}) {
    await this.enableRepeatByName(name);
    return this.playLoopByName(name, options);
  }

  async readRepeatPressedByName(name) {
    const { entry } = await this.resolveLoopEntryByName(name);
    return this.utilityLoopsTab.loopEntryCard.repeatPressedForEntry(entry);
  }

  async waitForRepeatCycle(loopId, options = {}) {
    const initial = await this.readLoopPlaybackSnapshot(loopId);
    const nearEnd = Math.max(0.4, initial.duration - 0.35);
    await this.utilityLoopsTab.waitForPageCondition((expected) => {
      const audio = document.querySelector(expected.audioSelector);
      return audio instanceof HTMLMediaElement
        && !audio.paused
        && Number(audio.currentTime || 0) >= expected.nearEnd;
    }, {
      timeout: options.timeout || 60000,
    }, {
      audioSelector: this.utilityLoopsTab.loopEntryCard.audioSelectorByLoopId(loopId),
      nearEnd,
    });
    await this.utilityLoopsTab.waitForPageCondition((expected) => {
      const audio = document.querySelector(expected.audioSelector);
      return audio instanceof HTMLMediaElement
        && !audio.paused
        && Number(audio.currentTime || 0) <= expected.restartCeiling;
    }, {
      timeout: options.timeout || 60000,
    }, {
      audioSelector: this.utilityLoopsTab.loopEntryCard.audioSelectorByLoopId(loopId),
      restartCeiling: Math.min(0.45, Math.max(0.2, initial.duration * 0.3)),
    });
    return this.waitForLoopProgress(loopId, {
      afterCurrentTime: 0,
      minimumDelta: 0.2,
      allowWrap: false,
      timeout: options.timeout || 60000,
    });
  }

  async setSpeedByName(name, speed, options = {}) {
    const { entry, loopId } = await this.resolveLoopEntryByName(name);
    const before = await this.readLoopPlaybackSnapshot(loopId);
    await this.utilityLoopsTab.loopEntryCard.speedValueButtonForEntry(entry).click();
    await this.utilityLoopsTab.loopEntryCard.speedOptionForEntry(entry, speed).click();
    await expect(this.utilityLoopsTab.loopEntryCard.speedValueButtonForEntry(entry))
      .toHaveText(Number(speed).toFixed(2).replace(/\.?0+$/, '') + 'x');
    return this.waitForLoopProgress(loopId, {
      afterCurrentTime: before.currentTime,
      timeout: options.timeout || 60000,
    });
  }

  async stepPitchByName(name, step, expectedLabel, options = {}) {
    const { entry, loopId } = await this.resolveLoopEntryByName(name);
    const requested = await this.readLoopPlaybackSnapshot(loopId);
    const pitchResponse = this.utilityLoopsTab.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/loops/pitch-preview'
    ), { timeout: options.timeout || 60000 });
    await this.utilityLoopsTab.loopEntryCard.pitchStepButtonForEntry(entry, step).click();
    const response = await pitchResponse;
    const payload = await response.json();
    if (!response.ok() || payload?.ok !== true) {
      throw new Error(
        'Pitch preview failed with HTTP ' + response.status() + ': ' + JSON.stringify(payload),
      );
    }
    const mediaUrl = String(payload.media_url || '').trim();
    if (!mediaUrl) {
      throw new Error('Successful pitch preview response omitted media_url.');
    }
    await this.utilityLoopsTab.waitForPageCondition((expected) => {
      const audio = document.querySelector(expected.audioSelector);
      const source = String(audio?.currentSrc || audio?.getAttribute?.('src') || '');
      return audio instanceof HTMLMediaElement
        && source.includes(expected.mediaUrl)
        && !audio.paused;
    }, {
      timeout: options.timeout || 60000,
    }, {
      audioSelector: this.utilityLoopsTab.loopEntryCard.audioSelectorByLoopId(loopId),
      mediaUrl,
    });
    await expect(this.utilityLoopsTab.loopEntryCard.pitchValueForEntry(entry))
      .toHaveText(expectedLabel, { timeout: options.timeout || 60000 });
    await this.waitForLoopPlayback(loopId, { timeout: options.timeout || 60000 });
    const restored = await this.readLoopPlaybackSnapshot(loopId);
    const progressed = await this.waitForLoopProgress(loopId, {
      afterCurrentTime: restored.currentTime,
      timeout: options.timeout || 60000,
    });
    return { requested, restored, progressed };
  }

  async playLoopByName(name, options = {}) {
    const entry = this.utilityLoopsTab.loopEntryCard.entryByName(name);
    const matchingEntryCount = await entry.count();
    if (matchingEntryCount !== 1) {
      throw new Error(
        `Expected exactly one saved loop entry named ${JSON.stringify(name)}, found ${matchingEntryCount}. Use a stable loop identity when names are duplicated.`,
      );
    }
    const loopId = String(await entry.getAttribute('data-utility-loop-entry') || '');
    if (!loopId) {
      throw new Error(`Expected a saved loop entry named ${JSON.stringify(name)}.`);
    }
    const playButton = this.utilityLoopsTab.loopEntryCard.playButtonForEntry(entry);
    await playButton.click();
    await this.waitForLoopMediaReady(loopId, { timeout: options.timeout || 60000 });
    await this.waitForLoopPlayback(loopId, { timeout: options.timeout || 60000 });
    const started = await this.readLoopPlaybackSnapshot(loopId);
    await this.waitForLoopProgress(loopId, {
      afterCurrentTime: started.currentTime,
      minimumDelta: 0.2,
      allowWrap: false,
      timeout: options.timeout || 60000,
    });
    return loopId;
  }

  async openDeleteConfirmationByName(name) {
    const { entry } = await this.resolveLoopEntryByName(name);
    const entryCard = this.utilityLoopsTab.loopEntryCard;
    const nativeDialogs = [];
    const recordNativeDialog = async (dialog) => {
      nativeDialogs.push({ type: dialog.type(), message: dialog.message() });
      await dialog.dismiss();
    };
    this.utilityLoopsTab.page.on('dialog', recordNativeDialog);
    try {
      await entryCard.deleteButtonForEntry(entry).click();
      await expect(entryCard.deleteConfirmDialog).toBeVisible();
      await expect(entryCard.deleteConfirmNo).toBeFocused();
      return {
        nativeDialogs,
        text: String(await entryCard.deleteConfirmText.textContent() || '').trim(),
        stacking: await entryCard.readDeleteConfirmationStack(),
      };
    } finally {
      this.utilityLoopsTab.page.off('dialog', recordNativeDialog);
    }
  }

  async cancelDeleteConfirmationByName(name) {
    const entryCard = this.utilityLoopsTab.loopEntryCard;
    let requestCount = 0;
    const countDeleteRequest = (request) => {
      if (request.method() === 'POST' && new URL(request.url()).pathname === '/loops/delete') {
        requestCount += 1;
      }
    };
    this.utilityLoopsTab.page.on('request', countDeleteRequest);
    try {
      await entryCard.deleteConfirmNo.click();
      await expect(entryCard.deleteConfirmOverlay).toBeHidden();
      await expect(this.utilityLoopsTab.loopEntryCard.entryByName(name)).toHaveCount(1);
      return { requestCount };
    } finally {
      this.utilityLoopsTab.page.off('request', countDeleteRequest);
    }
  }

  async selectDeleteConfirmationTextOutsideDialog() {
    const entryCard = this.utilityLoopsTab.loopEntryCard;
    await entryCard.selectDeleteConfirmationTextAndReleaseOnBackdrop();
    await expect(entryCard.deleteConfirmDialog).toBeVisible();
    return String(await entryCard.deleteConfirmText.textContent() || '').trim();
  }

  async confirmDeleteByName(name, options = {}) {
    const entryCard = this.utilityLoopsTab.loopEntryCard;
    const responsePromise = this.utilityLoopsTab.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/loops/delete'
    ), { timeout: options.timeout || 60000 });
    await entryCard.deleteConfirmYes.click();
    const response = await responsePromise;
    const payload = await response.json();
    expect(response.ok()).toBe(true);
    expect(payload?.ok).toBe(true);
    await expect(entryCard.deleteConfirmOverlay).toBeHidden();
    await expect(entryCard.entryByName(name)).toHaveCount(0, { timeout: options.timeout || 60000 });
    return { requestCount: 1 };
  }
}
