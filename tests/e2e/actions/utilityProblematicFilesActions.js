import { waitForState } from '../helpers/clockScope.js';
import assert from 'node:assert/strict';
import { expect } from '../helpers/clockExpect.js';
import { isProblematicIndexReady } from '../../../scripts/problematic-index-readiness.cjs';
import { authenticatedPageGet } from '../helpers/authenticatedPageRequest.js';
import { stopPageRecorder } from '../helpers/frameStateRecorder.js';
import { readActionButtonPresentation, readControlAppearance } from '../helpers/problematicDetailEvidence.js';
import { trackFileNames } from '../helpers/trackReferences.js';

export class UtilityProblematicFilesActions {
  constructor(utilityProblematicFilesTab) {
    this.utilityProblematicFilesTab = utilityProblematicFilesTab;
    this.mutationObservation = null;
    this.navigationObservation = null;
  }

  // A restored fixture database fills the Problematic Files index once after startup; a
  // restarted production server already has it. /status reports the fill without warming
  // Problematic Files, so a timed open afterwards stays cold.
  async waitForIndexReady(options = {}) {
    const page = this.utilityProblematicFilesTab.page;
    const deadline = Date.now() + (options.timeout || 600000);
    let last = null;
    while (Date.now() < deadline) {
      const response = await authenticatedPageGet(page, '/status');
      assert.ok(response.ok(), `/status answered ${response.status()} while waiting for the Problematic Files index.`);
      last = await response.json();
      if (isProblematicIndexReady(last)) return;
      await page.waitForTimeout(500);
    }
    throw new Error(`The Problematic Files index did not finish filling: ${JSON.stringify(last?.problematic_index_in_progress)}`);
  }

  // An open Problematic Files list reads again when the page's own /status poll sees the index settle or the
  // inventory advance. A test asserting that an action reloads nothing starts once the index has settled and
  // the page has seen it, so the index fill a rescan started is not counted as the action's reload.
  async waitForPageObservedIndexReady(options = {}) {
    await this.waitForIndexReady(options);
    const response = await authenticatedPageGet(this.utilityProblematicFilesTab.page, '/status');
    assert.ok(response.ok(), `/status answered ${response.status()} after the Problematic Files index settled.`);
    const settled = await response.json();
    assert.ok(isProblematicIndexReady(settled), 'The Problematic Files index started filling again.');
    await this.utilityProblematicFilesTab.waitForPageCondition((expected) => (
      typeof state !== 'undefined'
      && state.status?.problematic_index_in_progress === false
      && Number(state.status?.inventory_mutation_revision || 0) >= expected.inventoryRevision
    ), { timeout: options.timeout || 60000 }, {
      inventoryRevision: Number(settled.inventory_mutation_revision || 0),
    });
  }

  // Diagnostic (FTC-UTIL-PROBLEMS-001): what the page holds and what the server answers.
  async describeProblematicState(searchTerm = '') {
    const page = this.utilityProblematicFilesTab.page;
    // parity-check: allow-read-only-measurement-evaluate -- diagnostic snapshot of client state
    const client = await page.evaluate((term) => {
      if (typeof state === 'undefined') return null;
      const utility = state.utility || {};
      const matches = (item) => !term || String(item?.name || '').includes(term);
      const pick = (items) => (items || []).filter(matches).slice(0, 5).map((item) => ({
        key: item?.key, name: item?.name, reasons: item?.problem_reasons, detailLoaded: item?.detail_loaded,
      }));
      return {
        loading: utility.loading, loaded: utility.loaded, complete: utility.problematicFilesComplete,
        indexing: utility.problematicIndexing, loadError: utility.problematicLoadError,
        summaryToken: utility.problematicSummaryRequestToken, hasLoadPromise: Boolean(utility.loadPromise),
        hasCompleteLoadPromise: Boolean(utility.completeLoadPromise), selected: utility.selectedProblematicKey,
        itemCount: (utility.problematicFiles || []).length, items: pick(utility.problematicFiles),
        searchItems: pick(utility.problematicServerSearchItems),
      };
    }, searchTerm);
    const pills = await this.readAlbumProblemReasons();
    const read = async (url) => {
      const response = await authenticatedPageGet(page, url);
      return { status: response.status(), body: response.ok() ? await response.json() : await response.text() };
    };
    const first = await read('/utilities/problematic-files?limit=50');
    const search = searchTerm ? await read(`/utilities/problematic-files?limit=50&q=${encodeURIComponent(searchTerm)}`) : null;
    const status = await read('/status');
    const summarize = (result) => (result?.body && typeof result.body === 'object' ? {
      status: result.status, count: result.body.count, complete: result.body.complete, indexing: result.body.indexing,
      error: result.body.error, items: (result.body.items || []).filter((item) => !searchTerm
        || String(item?.name || '').includes(searchTerm)).slice(0, 5)
        .map((item) => ({ key: item.key, reasons: item.problem_reasons })),
    } : result);
    return JSON.stringify({
      client, pills, firstPage: summarize(first), search: summarize(search),
      indexInProgress: status.body?.problematic_index_in_progress,
    });
  }

  // The first list page as the server answers it: whether more pages follow, and its albums' names (the Artist
  // rows it also carries are paged apart).
  async readFirstListPage() {
    const response = await authenticatedPageGet(this.utilityProblematicFilesTab.page, '/utilities/problematic-files?limit=50');
    const body = await response.json();
    return {
      hasMore: body.has_more === true,
      albumNames: (body.items || []).filter((item) => item?.entity_kind !== 'artist').map((item) => String(item?.name || '')),
    };
  }

  async waitForReady(options = {}) {
    const timeout = options.timeout || 60000;
    // A failure rethrows with a snapshot of the page and server state appended.
    await this.waitForReadyCondition(options, timeout).then(undefined, async (failure) => {
      failure.message += `
Problematic Files state: ${await this.describeProblematicState(options.diagnosticTerm || '')}`;
      throw failure;
    });
  }

  async waitForReadyCondition(options, timeout) {
    await this.utilityProblematicFilesTab.waitForPageCondition((expected) => {
      if (typeof state !== 'undefined' && state.utility?.loading) return false;
      // A reopened Settings keeps the last session's rows, hidden (visibility only), until its render clears this.
      if (document.querySelector(expected.modalSelector)?.hasAttribute('data-utility-tab-pending')) return false;
      const isVisible = (element) => Boolean(element && (
        element.offsetWidth
        || element.offsetHeight
        || element.getClientRects().length
      ));
      const firstItem = document.querySelector(expected.listItemSelector);
      const activeItem = document.querySelector(expected.activeListItemSelector);
      const detailTitle = document.querySelector(expected.detailTitleSelector);
      const populatedReady = isVisible(firstItem)
        && isVisible(activeItem)
        && isVisible(detailTitle)
        && Boolean(String(detailTitle.textContent || '').trim());
      if (expected.requirePopulated) {
        return populatedReady;
      }
      return populatedReady || isVisible(document.querySelector(expected.listEmptyStateSelector));
    }, { timeout }, {
      requirePopulated: Boolean(options.requirePopulated),
      modalSelector: this.utilityProblematicFilesTab.modalSelector,
      listItemSelector: this.utilityProblematicFilesTab.listItemSelector,
      activeListItemSelector: this.utilityProblematicFilesTab.activeListItemSelector,
      detailTitleSelector: this.utilityProblematicFilesTab.detailTitleSelector,
      listEmptyStateSelector: this.utilityProblematicFilesTab.listEmptyStateSelector,
    });
  }

  async waitForFirstVisible(options = {}) {
    await this.utilityProblematicFilesTab.waitForPageCondition((expected) => {
      const modal = document.querySelector(expected.modalSelector);
      const visible = (element) => {
        if (!element || !modal?.contains(element)) return false;
        for (let ancestor = element; ancestor; ancestor = ancestor.parentElement) {
          const style = getComputedStyle(ancestor);
          if (ancestor.hidden || style.display === 'none' || style.visibility === 'hidden'
            || style.visibility === 'collapse' || Number(style.opacity) === 0) return false;
        }
        const rect = element.getBoundingClientRect();
        const left = Math.max(0, rect.left), right = Math.min(innerWidth, rect.right);
        const top = Math.max(0, rect.top), bottom = Math.min(innerHeight, rect.bottom);
        if (right <= left || bottom <= top) return false;
        const hit = document.elementFromPoint((left + right) / 2, (top + bottom) / 2);
        return Boolean(hit && element.contains(hit));
      };
      const activeTab = modal?.querySelector(expected.activeTabSelector);
      if (!visible(activeTab) || activeTab.getAttribute('data-utility-tab') !== 'problematic-files') return false;
      if (expected.problemType) {
        const filter = Array.from(modal.querySelectorAll(expected.filterOptionSelector))
          .find((option) => option.getAttribute('data-problem-filter-value') === expected.problemType);
        const album = Array.from(modal.querySelectorAll(expected.listItemSelector)).find((item) => {
          const title = String(item.querySelector(expected.listItemTitleSelector)?.textContent || '').trim();
          return title === expected.albumTitle || title.startsWith(`${expected.albumTitle} / `);
        });
        return visible(filter) && visible(album);
      }
      const hasVisibleItem = Array.from(modal.querySelectorAll(expected.listItemSelector)).some(visible);
      const selected = modal.querySelector(expected.activeListItemSelector);
      const title = modal.querySelector(expected.detailTitleSelector);
      if (hasVisibleItem && visible(selected) && visible(title) && String(title.textContent || '').trim()) return true;
      if (expected.requirePopulated || (typeof state !== 'undefined' && state.utility?.loading)) return false;
      return visible(modal.querySelector(expected.listEmptyStateSelector))
        && visible(modal.querySelector(expected.detailEmptyStateSelector));
    }, { timeout: options.timeout || 60000 }, {
      requirePopulated: Boolean(options.requirePopulated),
      modalSelector: this.utilityProblematicFilesTab.modalSelector,
      activeTabSelector: this.utilityProblematicFilesTab.activeTabSelector,
      listItemSelector: this.utilityProblematicFilesTab.listItemSelector,
      activeListItemSelector: this.utilityProblematicFilesTab.activeListItemSelector,
      detailTitleSelector: this.utilityProblematicFilesTab.detailTitleSelector,
      listEmptyStateSelector: this.utilityProblematicFilesTab.listEmptyStateSelector,
      detailEmptyStateSelector: this.utilityProblematicFilesTab.detailEmptyStateSelector,
      problemType: options.problemType || '',
      albumTitle: options.albumTitle || '',
      filterOptionSelector: this.utilityProblematicFilesTab.searchSection?.problemFilterOptionSelector || '',
      listItemTitleSelector: this.utilityProblematicFilesTab.listItemTitleSelector,
    });
  }

  async waitForBoundedPageEvidence(problemType, albumTitle, options = {}) {
    const timeout = options.timeout || 60000;
    // The first bounded response proves the page; with the indexed list the complete list can
    // replace that page before a check of the rendered state runs, so the screen is only
    // required to show the filter and the row.
    const rendered = this.utilityProblematicFilesTab.waitForPageCondition((expected) => {
      const filter = Array.from(document.querySelectorAll(expected.filterOptionSelector))
        .find((option) => option.getAttribute('data-problem-filter-value') === expected.problemType);
      const item = Array.from(document.querySelectorAll(expected.listItemSelector)).find((candidate) => {
        const title = String(candidate.querySelector(expected.listItemTitleSelector)?.textContent || '').trim();
        return title === expected.albumTitle || title.startsWith(`${expected.albumTitle} / `);
      });
      return Boolean(filter && item && item.getClientRects().length);
    }, { timeout }, {
      albumTitle,
      problemType,
      filterOptionSelector: this.utilityProblematicFilesTab.searchSection.problemFilterOptionSelector,
      listItemSelector: this.utilityProblematicFilesTab.listItemSelector,
      listItemTitleSelector: this.utilityProblematicFilesTab.listItemTitleSelector,
    });
    const responsePromise = this.utilityProblematicFilesTab.page.waitForResponse((candidate) => {
      const url = new URL(candidate.url());
      return candidate.ok()
        && candidate.request().method() === 'GET'
        && url.pathname === '/utilities/problematic-files'
        && url.searchParams.has('limit')
        // The Artist rows page shares the path; only the first album page proves the case.
        && !url.searchParams.has('artists')
        && !url.searchParams.has('cursor')
        && !url.searchParams.has('q');
    }, { timeout });
    const [response] = await Promise.all([responsePromise, rendered]);
    const payload = await response.json();
    assert.equal(payload.complete, false, 'Expected the first bounded Problematic Files response.');
    const item = payload.items?.find((candidate) => String(candidate?.name || '') === albumTitle);
    assert.ok(item, `Expected ${albumTitle} in the first bounded Problematic Files response.`);
    assert.ok(item.problem_reasons?.includes(problemType), `Expected ${problemType} on ${albumTitle}.`);
    await Promise.all([
      waitForState(this.utilityProblematicFilesTab.searchSection.filterOptionByValue(problemType), { state: 'visible', timeout }),
      waitForState(this.utilityProblematicFilesTab.listItemByTitle(albumTitle), { state: 'visible', timeout }),
    ]);
  }

  async openProblemFilterMenu(options = {}) {
    const searchSection = this.utilityProblematicFilesTab.searchSection;
    if (!await searchSection.problemFilterMenu.isVisible()) {
      await searchSection.problemFilterButton.click();
    }
    await this.utilityProblematicFilesTab.waitForVisible(searchSection.problemFilterMenu, {
      timeout: options.timeout || 60000,
    });
  }

  async closeProblemFilterMenu(options = {}) {
    const searchSection = this.utilityProblematicFilesTab.searchSection;
    if (await searchSection.problemFilterMenu.isVisible()) {
      await searchSection.problemFilterButton.click();
      await waitForState(searchSection.problemFilterMenu, {
        state: 'hidden',
        timeout: options.timeout || 60000,
      });
    }
  }

  async expectCoreLayoutVisible(options = {}) {
    await this.utilityProblematicFilesTab.waitForVisible(this.utilityProblematicFilesTab.sidebar.search);
    await this.utilityProblematicFilesTab.waitForVisible(this.utilityProblematicFilesTab.searchSection.searchInput);
    await this.utilityProblematicFilesTab.waitForVisible(this.utilityProblematicFilesTab.searchSection.problemFilterButton);
    await this.utilityProblematicFilesTab.waitForVisible(this.utilityProblematicFilesTab.sidebar.list);
    await this.utilityProblematicFilesTab.waitForVisible(this.utilityProblematicFilesTab.mainBody.detail);
    const visibleListItems = await this.utilityProblematicFilesTab.listItems.count();
    if (options.requirePopulated && visibleListItems === 0) {
      throw new Error('Expected Problematic Files to render a populated list, but the utility stayed empty.');
    }
    if (visibleListItems === 0) {
      await this.utilityProblematicFilesTab.waitForVisible(this.utilityProblematicFilesTab.listEmptyState);
      await this.utilityProblematicFilesTab.waitForVisible(this.utilityProblematicFilesTab.detailEmptyState);
      return;
    }
    await this.utilityProblematicFilesTab.waitForVisible(this.utilityProblematicFilesTab.detailOpenInExplorerButton);
    await this.utilityProblematicFilesTab.waitForVisible(this.utilityProblematicFilesTab.detailEditTagsButton);
    await this.utilityProblematicFilesTab.waitForVisible(this.utilityProblematicFilesTab.detailDiscogsButton);
    if (await this.utilityProblematicFilesTab.trackProblemsTable.count()) {
      await this.utilityProblematicFilesTab.waitForVisible(this.utilityProblematicFilesTab.detectedProblemsHeading);
      await this.utilityProblematicFilesTab.waitForVisible(this.utilityProblematicFilesTab.trackProblemsTable);
      const headers = await this.utilityProblematicFilesTab.trackProblemHeaders.allTextContents();
      assert.deepEqual(headers.map(text => text.trim()), ['Track / file', 'Problems', 'Current Value -> Suggested Value']);
    } else {
      // Owner 2026-11-16: an album without per-track problems shows no Detected problems section at all.
      await expect(this.utilityProblematicFilesTab.detectedProblemsHeading).toHaveCount(0);
    }
  }

  async openTagEditor() {
    await this.utilityProblematicFilesTab.waitForVisible(
      this.utilityProblematicFilesTab.detailEditTagsButton,
    );
    await this.utilityProblematicFilesTab.detailEditTagsButton.click();
  }

  async expectTrackVisibleInDetail(trackTitle, options = {}) {
    await this.utilityProblematicFilesTab.waitForVisible(
      this.utilityProblematicFilesTab.problematicTrackRowByTitle(trackTitle),
      { timeout: options.timeout || 60000 },
    );
  }

  async readVisibleListItems() {
    // parity-check: allow-read-only-measurement-evaluate -- one atomic snapshot avoids per-row browser round trips
    return this.utilityProblematicFilesTab.listItems.evaluateAll((elements, selectors) => (
      elements.map((element) => ({
        key: String(element.getAttribute('data-problematic-album-key') || ''),
        title: String(element.querySelector(selectors.titleSelector)?.textContent || '').trim(),
        meta: [selectors.subtitleSelector, selectors.yearSelector]
          .map(selector => String(element.querySelector(selector)?.textContent || '').trim()).filter(Boolean).join(' · '),
        issues: String(element.querySelector(selectors.issuesSelector)?.textContent || '').trim(),
      })).filter((item) => item.key)
    ), {
      titleSelector: this.utilityProblematicFilesTab.listItemTitleSelector,
      subtitleSelector: this.utilityProblematicFilesTab.listItemSubtitleSelector,
      yearSelector: this.utilityProblematicFilesTab.listItemYearSelector,
      issuesSelector: this.utilityProblematicFilesTab.listItemIssuesSelector,
    });
  }

  async *walkListWindows(options = {}) {
    const tab = this.utilityProblematicFilesTab;
    const list = tab.sidebar.list;
    const deadline = Date.now() + (options.timeout || 30000);
    assert.ok(await list.isVisible(), 'Problematic Files native traversal requires a visible list');
    // parity-check: allow-read-only-measurement-evaluate -- measure the native list scroll axis without changing production state
    const readScroll = () => list.evaluate(node => {
      const horizontal = node.dataset.problematicVirtualAxis === 'horizontal';
      return { horizontal, offset: horizontal ? node.scrollLeft : node.scrollTop,
        viewport: horizontal ? node.clientWidth : node.clientHeight,
        extent: horizontal ? node.scrollWidth : node.scrollHeight };
    });
    const wheelTo = async (view, target) => {
      const bounds = await list.boundingBox();
      assert.ok(bounds, 'Problematic Files list must be visible for native traversal');
      await tab.page.mouse.move(bounds.x + bounds.width / 2, bounds.y + bounds.height / 2);
      await tab.page.mouse.wheel(view.horizontal ? target - view.offset : 0,
        view.horizontal ? 0 : target - view.offset);
      const expected = { selector: tab.sidebarListSelector, itemSelector: tab.listItemSelector, target };
      await tab.waitForPageCondition(expected => {
        const node = document.querySelector(expected.selector);
        if (!node) return false;
        const horizontal = node.dataset.problematicVirtualAxis === 'horizontal';
        const offset = horizontal ? node.scrollLeft : node.scrollTop;
        if (Math.abs(offset - expected.target) > 1) return false;
        const rows = Array.from(node.querySelectorAll(expected.itemSelector));
        if (!rows.length) return false;
        const viewport = node.getBoundingClientRect(), first = rows[0].getBoundingClientRect(), last = rows.at(-1).getBoundingClientRect();
        // Wait for a mounted window that covers the native viewport, not just
        // a delivered wheel event with rows from the previous position.
        return horizontal
          ? first.left <= viewport.left + rows[0].offsetWidth && last.right >= viewport.right - rows.at(-1).offsetWidth
          : first.top <= viewport.top + rows[0].offsetHeight && last.bottom >= viewport.bottom - rows.at(-1).offsetHeight;
      }, { timeout: Math.max(1, deadline - Date.now()) }, expected).catch(async (error) => {
        // Say where the list stopped: its offset, extent and the mounted window's edges against the viewport.
        // parity-check: allow-read-only-measurement-evaluate -- failure diagnostics only, after the wait failed
        const seen = await tab.page.evaluate(({ selector, itemSelector }) => {
          const node = document.querySelector(selector);
          if (!node) return 'no list';
          const rows = Array.from(node.querySelectorAll(itemSelector));
          const box = node.getBoundingClientRect();
          const edge = (row) => (row ? Math.round(row.getBoundingClientRect().top - box.top) + '..' + Math.round(row.getBoundingClientRect().bottom - box.top) : '-');
          return JSON.stringify({ scrollTop: node.scrollTop, scrollHeight: node.scrollHeight, clientHeight: node.clientHeight,
            rows: rows.length, first: edge(rows[0]), last: edge(rows.at(-1)), dataset: { ...node.dataset },
            tail: Array.from(node.children).slice(-3).map(child => `${child.tagName}${child.getAttribute('data-problematic-virtual-spacer') ? ':spacer' : ''}${child.hasAttribute('data-problematic-list-footer') ? ':footer' : ''}${child.hasAttribute('data-problematic-scroll-retainer') ? ':retainer' : ''} ${Math.round(child.getBoundingClientRect().height)}px`) });
        }, expected).catch(() => 'unreadable');
        error.message += `\nThe list did not settle at ${target} (wheel from ${view.offset}, extent ${view.extent}, viewport ${view.viewport}); it showed ${seen}`;
        throw error;
      });
    };
    let view = await readScroll();
    const originalOffset = view.offset;
    let traversalError;
    try {
      if (view.offset > 1) { await wheelTo(view, 0); view = await readScroll(); }
      while (Date.now() < deadline) {
        yield await this.readVisibleListItems();
        const end = Math.max(0, view.extent - view.viewport);
        if (view.offset >= end - 1) return;
        const target = Math.min(end, view.offset + Math.max(1, Math.floor(view.viewport * 0.8)));
        await wheelTo(view, target);
        view = await readScroll();
      }
      throw new Error('Problematic Files native traversal did not reach its boundary');
    } catch (error) {
      traversalError = error;
      throw error;
    } finally {
      if (options.restoreScroll) {
        try {
          view = await readScroll();
          if (Math.abs(view.offset - originalOffset) > 1) await wheelTo(view, originalOffset);
        } catch (error) {
          if (traversalError) throw new AggregateError([traversalError, error], 'Problematic Files traversal and scroll restoration failed');
          throw error;
        }
      }
    }
  }

  async revealListItemByIdentity({ key, title, meta }, options = {}) {
    const reveal = async () => {
      for await (const items of this.walkListWindows(options)) {
        const matches = items.filter(item => key ? item.key === key : item.title === title && (meta === undefined || item.meta === meta));
        assert.ok(matches.length <= 1, `Ambiguous Problematic Files identity: ${key || `${title} / ${meta}`}`);
        if (matches.length) return matches[0];
      }
      return null;
    };
    const initialMatch = await reveal();
    if (initialMatch) return initialMatch;
    // The list is paged: load every page (or every page of the active search or filter), then look again.
    await this.scrollListToEnd({ timeout: options.timeout || 30000 });
    const completeMatch = await reveal();
    if (completeMatch) return completeMatch;
    throw new Error(`Exact Problematic Files identity was not found: ${key || `${title} / ${meta}`}`);
  }

  async readCompleteListItems(options = {}) {
    // The list is paged: its every page loads first, and the list returns to where it was.
    await this.scrollListToEnd({ ...options, returnToStart: true });
    const items = new Map();
    for await (const window of this.walkListWindows({ ...options, restoreScroll: true })) {
      for (const item of window) items.set(item.key, item);
    }
    assert.equal(items.size, await this.readVisibleResultCount(), 'Native inventory must match the visible complete result count');
    return [...items.values()];
  }

  async revealListItemWithArtwork(state, options = {}) {
    const tab = this.utilityProblematicFilesTab;
    for await (const _items of this.walkListWindows(options)) {
      const rows = tab.listItemsWithArtwork(state);
      if (await rows.count()) return rows.first().getAttribute('data-problematic-album-key');
    }
    throw new Error(`No Problematic Files row has ${state} artwork`);
  }

  async readActiveListItem() {
    const activeItem = this.utilityProblematicFilesTab.activeListItem;
    return {
      key: (await activeItem.getAttribute('data-problematic-album-key')) || '',
      title: ((await this.utilityProblematicFilesTab.titleForListItem(activeItem).textContent()) || '').trim(),
      meta: await this.utilityProblematicFilesTab.readListItemMeta(activeItem),
    };
  }

  // The list at rest: every page its end asked for has arrived, so nothing shows under its last row.
  async waitForListAtRest(options = {}) {
    await expect(this.utilityProblematicFilesTab.listFooter).toHaveCount(0, { timeout: options.timeout || 30000 });
  }

  // Scrolls the paged list down with the wheel until its last page has loaded (no "Loading more results…"
  // under the last row) and its last row is in view; returns the count of rows the list holds.
  async scrollListToEnd(options = {}) {
    const tab = this.utilityProblematicFilesTab;
    const list = tab.sidebar.list;
    // parity-check: allow-read-only-measurement-evaluate -- read the list's native scroll offset
    const readOffset = () => list.evaluate(node => node.scrollTop);
    const startOffset = options.returnToStart ? await readOffset() : null;
    const box = await list.boundingBox();
    assert.ok(box, 'The Problematic Files list must be visible');
    await tab.page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await expect(async () => {
      await tab.page.mouse.wheel(0, 20000);
      await expect(tab.listFooter).toHaveCount(0, { timeout: 2000 });
      await expect(tab.listItems.last()).toBeInViewport({ timeout: 2000 });
    }).toPass({ timeout: options.timeout || 120000 });
    if (startOffset !== null) {
      // Back where the list was, with the wheel, once every page has loaded; a list that has lost rows since
      // cannot scroll as far, so its end is as close as it gets.
      // parity-check: allow-read-only-measurement-evaluate -- read the list's native scroll range
      const readEndOffset = () => list.evaluate(node => Math.max(0, node.scrollHeight - node.clientHeight));
      await expect(async () => {
        const target = Math.min(startOffset, await readEndOffset());
        const offset = await readOffset();
        if (offset !== target) await tab.page.mouse.wheel(0, target - offset);
        expect(await readOffset()).toBe(target);
      }).toPass({ timeout: 30000 });
    }
    return this.readVisibleResultCount();
  }

  // Wheels the list down until it holds at least `rowCount` rows; its pages load as it scrolls. At normal speed
  // the wheel moves most of a screen and lets a frame paint between moves; fast throws the whole way at once.
  async wheelListUntilRowCount(rowCount, { speed = 'normal', timeout = 120000 } = {}) {
    const tab = this.utilityProblematicFilesTab;
    const box = await tab.sidebar.list.boundingBox();
    assert.ok(box, 'The Problematic Files list must be visible');
    await tab.page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    const deadline = Date.now() + timeout;
    while (await this.readVisibleResultCount() < rowCount) {
      assert.ok(Date.now() < deadline, `The Problematic Files list did not reach ${rowCount} rows by scrolling.`);
      await tab.page.mouse.wheel(0, speed === 'fast' ? 20000 : Math.round(box.height * 0.8));
      await tab.page.waitForFunction(() => new Promise((resolve) => requestAnimationFrame(() => resolve(true))));
    }
    return this.readVisibleResultCount();
  }

  // Ticks or unticks one problem type in the open filter menu, without waiting for the list to answer.
  async clickProblemFilterOption(problemType) {
    await this.openProblemFilterMenu();
    await this.utilityProblematicFilesTab.searchSection.filterOptionByValue(problemType).click();
  }

  async readSelectedProblemFilters() {
    const options = this.utilityProblematicFilesTab.searchSection.selectedProblemFilterOptions;
    return (await Promise.all((await options.all()).map((option) => option.getAttribute('data-problem-filter-value'))))
      .filter(Boolean);
  }

  async readFilterButtonLabel() {
    return this.utilityProblematicFilesTab.searchSection.problemFilterButton.getAttribute('aria-label');
  }

  // The rendered problem table of the open entry: its rows' tracks, problems and current or suggested values.
  async readDetectedTrackTable() {
    return this.utilityProblematicFilesTab.readDetectedTrackTable();
  }

  async readTagDisplayToggle() {
    return readControlAppearance(this.utilityProblematicFilesTab.tagDisplayToggle);
  }

  async toggleTagDisplay() {
    const before = await this.utilityProblematicFilesTab.tagDisplayToggle.getAttribute('aria-pressed');
    await this.utilityProblematicFilesTab.tagDisplayToggle.click();
    await expect(this.utilityProblematicFilesTab.tagDisplayToggle)
      .toHaveAttribute('aria-pressed', before === 'true' ? 'false' : 'true');
    return this.readTagDisplayToggle();
  }

  // Waits until the server lists entries for this search that satisfy `ready` (a watcher change is indexed),
  // reading the same route the list reads. Returns those entries.
  async waitForServerListing(term, ready, options = {}) {
    const page = this.utilityProblematicFilesTab.page;
    let items = [];
    await expect.poll(async () => {
      const response = await authenticatedPageGet(
        page, `/utilities/problematic-files?q=${encodeURIComponent(term)}&limit=50`,
      );
      items = response.ok() ? ((await response.json()).items || []) : [];
      return ready(items);
    }, {
      message: `Problematic Files must list the expected entries for "${term}".`,
      timeout: options.timeout || 120000,
      intervals: [500, 1000, 2000],
    }).toBe(true);
    return items;
  }

  // The detail's cover, clicked: the shown picture's width on screen before, and the full-screen one's width on screen
  // and in the file once it is loaded.
  async openDetailCoverFullSize({ timeout = 30000 } = {}) {
    const { detailCoverButton, detailCoverPicture, lightbox, lightboxImage } = this.utilityProblematicFilesTab;
    const thumbnail = await detailCoverPicture.boundingBox();
    await detailCoverButton.click();
    await expect(lightbox).toBeVisible({ timeout });
    await expect(lightboxImage).toBeVisible({ timeout });
    // parity-check: allow-read-only-measurement-evaluate -- reads whether the picture is loaded, and its file's width.
    await expect.poll(() => lightboxImage.evaluate((image) => image.complete && image.naturalWidth), { timeout })
      .toBeGreaterThan(0);
    return {
      thumbnailWidth: thumbnail.width,
      fullWidth: (await lightboxImage.boundingBox()).width,
      // parity-check: allow-read-only-measurement-evaluate -- reads the loaded picture's own width.
      fileWidth: await lightboxImage.evaluate((image) => image.naturalWidth),
    };
  }

  async closeDetailCoverWithEscape({ timeout = 15000 } = {}) {
    await this.utilityProblematicFilesTab.page.keyboard.press('Escape');
    await expect(this.utilityProblematicFilesTab.lightbox).toBeHidden({ timeout });
  }

  async readDetailTrackCount() {
    const text = String(await this.utilityProblematicFilesTab.detailTrackCount.textContent() || '');
    return Number(text.replace(/^Tracks:\s*/u, ''));
  }

  async readDetailEmptyText() {
    return String(await this.utilityProblematicFilesTab.detailEmptyState.textContent() || '').trim();
  }

  async readMissingAlbumActions() {
    return this.utilityProblematicFilesTab.readMissingAlbumActions();
  }

  async readFirstAlbumProblemLabelHeight() {
    return (await this.utilityProblematicFilesTab.firstAlbumProblemPill.boundingBox())?.height ?? Number.NaN;
  }

  async readEditTagsButtonPresentation() {
    return readActionButtonPresentation(
      this.utilityProblematicFilesTab.detailEditTagsButton,
      this.utilityProblematicFilesTab.detailEditTagsIcon,
    );
  }

  // The highlighted search matches in the open entry, and where each one sits.
  async readDetailSearchMarks() {
    // parity-check: allow-read-only-measurement-evaluate -- read each highlighted match and the cell that holds it
    return this.utilityProblematicFilesTab.detailSearchMarks.evaluateAll((marks) => marks.map((mark) => ({
      text: String(mark.textContent || ''),
      inTrackLabel: Boolean(mark.closest('.utility-track-problem-file')),
      background: getComputedStyle(mark).backgroundColor,
    })));
  }

  // Selects the listed row with this key (revealing it first), and waits for its detail.
  async selectListItemByKey(key) {
    await this.revealListItemByIdentity({ key });
    const row = this.utilityProblematicFilesTab.listItemByKey(key);
    const title = ((await this.utilityProblematicFilesTab.titleForListItem(row).textContent()) || '').trim();
    await row.click();
    await this.waitForSelectedDetailSelection({ expectedKey: key, expectedTitle: title });
    return { key, title };
  }

  async readMountedListItemCount() {
    return this.utilityProblematicFilesTab.listItems.count();
  }

  async readRepresentativeSearchToken() {
    const items = await this.readVisibleListItems();
    return items
      .flatMap((item) => [item.title, item.meta])
      .flatMap((text) => String(text || '').split(/[^A-Za-z0-9\u00C0-\u024F\u0400-\u04FF]+/))
      .map((part) => part.trim())
      .find((part) => part.length >= 4) || 'the';
  }

  async search(searchTerm) {
    await this.utilityProblematicFilesTab.searchSection.searchInput.fill(searchTerm);
  }

  async waitForSearchResults(searchTerm, options = {}) {
    await this.utilityProblematicFilesTab.waitForSearchProjection(searchTerm, options);
  }

  async clearSearch() {
    await this.utilityProblematicFilesTab.searchSection.searchInput.fill('');
    await this.waitForSearchResults('');
  }

  async readProblemFilterValues() {
    const values = await this.utilityProblematicFilesTab.searchSection.problemFilterOptions.all();
    return (await Promise.all(values.map((element) => element.getAttribute('data-problem-filter-value')))).filter(Boolean);
  }

  async applySingleProblemFilter(problemType) {
    const searchSection = this.utilityProblematicFilesTab.searchSection;
    if (await searchSection.selectedFilterOptionByValue(problemType).count()) {
      return;
    }
    await this.openProblemFilterMenu();
    await searchSection.filterOptionByValue(problemType).click();
    await this.utilityProblematicFilesTab.waitForPageCondition((expected) => {
      if (typeof state === 'undefined') return false;
      const selected = state.utility?.selectedProblemFilters || [];
      if (selected.length !== 1 || selected[0] !== expected.problemType) return false;
      return document.querySelector(expected.selectedOptionSelector) !== null;
    }, {
      timeout: 60000,
    }, {
      problemType,
      selectedOptionSelector: searchSection.selectedFilterOptionSelector(problemType),
    });
    await this.waitForServerQueryAnswered();
    if (await searchSection.problemFilterMenu.isVisible()) {
      await searchSection.problemFilterButton.click();
      await waitForState(searchSection.problemFilterMenu, { state: 'hidden', timeout: 60000 });
    }
  }

  // A problem filter (or search) is answered by the server, page by page (BUGFIX-14): wait for its answer.
  async waitForServerQueryAnswered(options = {}) {
    await this.utilityProblematicFilesTab.waitForPageCondition(() => (
      typeof state !== 'undefined' && !state.utility?.problematicServerSearchPendingQuery
    ), { timeout: options.timeout || 60000 });
  }

  async clearProblemFilter(problemType) {
    const searchSection = this.utilityProblematicFilesTab.searchSection;
    if (!await searchSection.selectedFilterOptionByValue(problemType).count()) {
      return;
    }
    const waitForFilterRemoved = async (timeout = 60000) => {
      await this.utilityProblematicFilesTab.waitForPageCondition((expectedProblemType) => {
        if (typeof state === 'undefined') return false;
        const selected = state.utility?.selectedProblemFilters || [];
        return !selected.includes(expectedProblemType);
      }, {
        timeout,
      }, problemType);
    };
    if (!await searchSection.problemFilterMenu.isVisible()) {
      await searchSection.problemFilterButton.click();
      await this.utilityProblematicFilesTab.waitForVisible(searchSection.problemFilterMenu);
    }
    await searchSection.filterOptionByValue(problemType).click();
    await waitForFilterRemoved();
    await this.waitForServerQueryAnswered();
    if (await this.utilityProblematicFilesTab.searchSection.problemFilterMenu.isVisible()) {
      await this.utilityProblematicFilesTab.searchSection.problemFilterButton.click();
      await waitForState(this.utilityProblematicFilesTab.searchSection.problemFilterMenu, { state: 'hidden', timeout: 60000 });
    }
  }

  async readSelectedDetailSummary() {
    const problemReasons = await this.utilityProblematicFilesTab.detailProblemReasons.allTextContents();
    const fileTypes = await this.utilityProblematicFilesTab.detailFileTypeChips.allTextContents();
    // parity-check: allow-read-only-measurement-evaluate -- expose the server summary count with the selected detail
    const issueCount = await this.utilityProblematicFilesTab.page.evaluate(() => (
      // Not a pure read: this calls the app's own selection getter, which may fill the app's memo earlier than the app would.
      typeof getSelectedProblematicAlbum === 'function'
        ? Number(getSelectedProblematicAlbum()?.issue_count)
        : Number.NaN
    ));
    return {
      title: ((await this.utilityProblematicFilesTab.detailTitle.textContent()) || '').trim(),
      artist: ((await this.utilityProblematicFilesTab.detailArtist.textContent()) || '').trim(),
      issueCount,
      problemReasons: problemReasons.map((value) => value.trim()).filter(Boolean),
      fileTypes: fileTypes.map((value) => value.trim()).filter(Boolean),
    };
  }

  async readCueSheetProblemMessage() {
    return ((await this.utilityProblematicFilesTab.detailCueSheetProblemMessage.textContent()) || '').trim();
  }

  async readCueSheetDetailLefts() {
    return this.utilityProblematicFilesTab.readCueSheetDetailLefts();
  }

  /** The folder rows of the open entry's info block, by kind, and the folders its payload carries. */
  async readSelectedDetailFolders() {
    return this.utilityProblematicFilesTab.readDetailFolders();
  }

  async readSelectedDetailLinks() {
    const links = await this.utilityProblematicFilesTab.detailLinks.all();
    return (await Promise.all(links.map(async (link) => (
      await link.isVisible()
        ? (await link.getAttribute('href')) || link.getAttribute('data-open-musicbrainz-url')
        : null
    )))).filter(Boolean);
  }

  async enterManualArtistReference(value) {
    const input = this.utilityProblematicFilesTab.musicBrainzManualArtistInput;
    await input.fill(value);
    return {
      assignEnabled: await this.utilityProblematicFilesTab.musicBrainzAssignButton.isEnabled(),
      openEnabled: await this.utilityProblematicFilesTab.musicBrainzOpenEnteredArtistButton.isEnabled(),
    };
  }

  async waitForVerifiedManualArtist(name) {
    await expect(this.utilityProblematicFilesTab.musicBrainzManualStatus).toHaveText(`Verified: ${name}`, { timeout: 60000 });
    await expect(this.utilityProblematicFilesTab.musicBrainzAssignButton).toBeEnabled();
    await expect(this.utilityProblematicFilesTab.musicBrainzOpenEnteredArtistButton).toBeEnabled();
  }

  // The link opens exactly one new tab, which asks for exactly this MusicBrainz address and holds no handle to the
  // app. Whether and when musicbrainz.org answers is outside the app, so nothing here waits for it: Playwright's popup
  // event and an ordinary click both do. The browser itself names the new tab and whether it can reach its opener.
  async openMusicBrainzPopup(control, expectedUrl) {
    const page = this.utilityProblematicFilesTab.page;
    const context = page.context();
    const pageSession = await context.newCDPSession(page);
    const { targetInfo: app } = await pageSession.send('Target.getTargetInfo');
    await pageSession.detach();
    const browserSession = await context.browser().newBrowserCDPSession();
    const tabs = new Map();
    const contextEvents = [];
    const appRequests = new Set();
    const onTarget = ({ targetInfo }) => {
      if (targetInfo.openerId !== app.targetId) return;
      tabs.set(targetInfo.targetId, tabs.get(targetInfo.targetId) !== false && targetInfo.canAccessOpener === false);
    };
    const onRequest = (request) => contextEvents.push({ request, answered: false });
    const onResponse = (response) => contextEvents.push({ request: response.request(), answered: true });
    const onAppRequest = (request) => appRequests.add(request);
    // What the new tab asked for. Until the site answers, only the link can have made it ask for anything;
    // afterwards the site may send its own tab anywhere.
    const tabRequests = () => {
      const events = contextEvents.filter(({ request }) => request.isNavigationRequest() && !appRequests.has(request));
      const firstAnswer = events.findIndex(({ answered }) => answered);
      return (firstAnswer < 0 ? events : events.slice(0, firstAnswer)).map(({ request }) => request.url());
    };
    browserSession.on('Target.targetCreated', onTarget);
    browserSession.on('Target.targetInfoChanged', onTarget);
    context.on('request', onRequest);
    context.on('response', onResponse);
    page.on('request', onAppRequest);
    try {
      await browserSession.send('Target.setDiscoverTargets', { discover: true });
      await control.click({ noWaitAfter: true });
      await expect.poll(() => tabs.size > 0 && tabRequests().length > 0, {
        message: 'the link opens a new tab that asks for a page', timeout: 15000,
      }).toBe(true);
      for (const targetId of tabs.keys()) await browserSession.send('Target.closeTarget', { targetId });
      expect(tabRequests(), 'the new tab asks for this address, once').toEqual([expectedUrl]);
      expect([...tabs.values()], 'one new tab, with no handle to the app').toEqual([true]);
    } finally {
      context.off('request', onRequest);
      context.off('response', onResponse);
      page.off('request', onAppRequest);
      await browserSession.detach();
    }
  }

  async openEnteredMusicBrainzArtist(expectedUrl) {
    await this.openMusicBrainzPopup(this.utilityProblematicFilesTab.musicBrainzOpenEnteredArtistButton, expectedUrl);
  }

  async openMusicBrainzManualSearch(expectedUrl) {
    await this.openMusicBrainzPopup(this.utilityProblematicFilesTab.musicBrainzFindManuallyButton, expectedUrl);
  }

  async selectMusicBrainzCandidate(name) {
    await this.utilityProblematicFilesTab.musicBrainzIdentityChoice(name).check();
    await expect(this.utilityProblematicFilesTab.musicBrainzAssignButton).toBeEnabled();
  }

  async expectMusicBrainzAssignmentDisabled() {
    await expect(this.utilityProblematicFilesTab.musicBrainzAssignButton).toBeDisabled();
  }

  async readMusicBrainzIdentityTable() {
    const table = this.utilityProblematicFilesTab.musicBrainzIdentityTable;
    return {
      frame: await table.getAttribute('data-cdt-frame'),
      headers: (await table.getByRole('columnheader').allTextContents()).map((value) => value.trim()).filter(Boolean),
      rows: (await this.utilityProblematicFilesTab.musicBrainzIdentityRows.allTextContents()).map((value) => value.trim()),
    };
  }

  // Each suggested release as it reads, with the pages its badges open.
  async readReleaseCandidates() {
    const tab = this.utilityProblematicFilesTab;
    await expect(tab.releaseCandidateRows.first()).toBeVisible({ timeout: 60000 });
    const read = [];
    for (const row of await tab.releaseCandidateRows.all()) {
      const pages = [];
      for (const link of await tab.releaseCandidateLinks(row).all()) pages.push(await link.getAttribute('href'));
      read.push({ text: String(await row.innerText()).replace(/\s+/g, ' ').trim(), pages });
    }
    return read;
  }

  // Picks the suggested release [name] in the album's details and waits until its Save can be pressed.
  async pickSuggestedRelease(name) {
    const tab = this.utilityProblematicFilesTab;
    await tab.musicBrainzIdentityChoice(`Select ${name}`).check();
    await expect(tab.saveReleaseButton).toBeEnabled({ timeout: 30000 });
  }

  // The opened album's details carry exactly these MusicBrainz labels, each named once here.
  async expectMusicBrainzLabels(labels) {
    const tab = this.utilityProblematicFilesTab;
    await expect.poll(async () => [...new Set((await tab.detailAlertLabels.allInnerTexts())
      .map((text) => String(text).replace(/\s+/g, ' ').trim()).filter((text) => text.startsWith('MBID:')))].sort(),
    { timeout: 60000 }).toEqual([...labels].sort());
  }

  // An album unlinked by hand says so and lists its one suggested release, whose row holds every one of ``words``,
  // with nothing picked and Save off.
  async expectUnlinkedSuggestion(words) {
    const tab = this.utilityProblematicFilesTab;
    await expect(tab.mainBody.detail).toContainText(
      'You unlinked this album from MusicBrainz, so no match is picked for it automatically. MusicBrainz suggests the matches below.',
      { timeout: 60000 });
    await expect(tab.unlinkedSuggestionRows).toHaveCount(1);
    for (const word of words) await expect(tab.unlinkedSuggestionRows).toContainText(word);
    await expect(tab.suggestionChoice(tab.unlinkedSuggestionRows)).not.toBeChecked();
    await expect(tab.releasePickLines).toHaveCount(0);
    await expect(tab.saveReleaseButton).toBeDisabled();
  }

  // Picks the unlinked album's suggested release. Returns how often the page read an album's MusicBrainz Info for it.
  async pickUnlinkedSuggestionCountingReads() {
    const tab = this.utilityProblematicFilesTab;
    let reads = 0;
    const count = (request) => {
      if (request.method() === 'GET' && request.url().includes('/api/musicbrainz/albums/identity?')) reads += 1;
    };
    tab.page.on('request', count);
    try {
      await tab.suggestionChoice(tab.unlinkedSuggestionRows).check();
      await expect(tab.saveReleaseButton).toBeEnabled({ timeout: 30000 });
    } finally {
      tab.page.off('request', count);
    }
    return reads;
  }

  // No suggested release is picked yet: every row's choice is open and Save is off.
  async expectNoReleasePicked() {
    const tab = this.utilityProblematicFilesTab;
    await expect(tab.releaseCandidateRows.getByRole('radio', { checked: true })).toHaveCount(0);
    await expect(tab.releasePickLines).toHaveCount(0);
    await expect(tab.saveReleaseButton).toBeDisabled();
  }

  // What saving the picked release would do: each line's words and links, one space apart.
  async readReleasePickLines() {
    const tab = this.utilityProblematicFilesTab;
    const lines = [];
    for (const line of await tab.releasePickLines.all()) {
      lines.push(String((await tab.releasePickLineParts(line).allInnerTexts()).join(' ')).replace(/\s+/g, ' ').trim());
    }
    return lines;
  }

  // Saves the picked release with the details' own Save and waits until the app says it is saved.
  async saveSuggestedRelease() {
    const tab = this.utilityProblematicFilesTab;
    await tab.saveReleaseButton.click();
    await expect(tab.releaseSavedToast).toBeVisible({ timeout: 30000 });
  }

  // All [count] suggested releases and their links stand inside the window, none cut off at a side.
  async expectReleaseCandidatesWhole(count) {
    const tab = this.utilityProblematicFilesTab;
    await expect(tab.releaseCandidateRows).toHaveCount(count, { timeout: 60000 });
    for (const row of await tab.releaseCandidateRows.all()) {
      await row.scrollIntoViewIfNeeded();
      for (const part of [row, ...await tab.releaseCandidateLinks(row).all()]) await expect(part).toBeInViewport({ ratio: 1 });
    }
  }

  async savePicture(path) {
    await this.utilityProblematicFilesTab.page.screenshot({ path });
  }

  async readMusicBrainzRetryStatus() {
    return String(await this.utilityProblematicFilesTab.musicBrainzRetryStatus.innerText() || '')
      .replace(/\s+/g, ' ').trim();
  }

  async retryMusicBrainzIdentity(artistName) {
    await this.utilityProblematicFilesTab.musicBrainzRetryButton.click();
    await expect(this.utilityProblematicFilesTab.listItemByTitle(artistName)).toBeHidden({ timeout: 60000 });
  }

  async readMusicBrainzIdentityPresentation() {
    return this.utilityProblematicFilesTab.readMusicBrainzIdentityPresentation();
  }

  async openMusicBrainzCandidate(name, expectedUrl) {
    await this.openMusicBrainzPopup(this.utilityProblematicFilesTab.musicBrainzArtistLink(name), expectedUrl);
  }

  async assignSelectedMusicBrainzIdentity(artistName) {
    await this.utilityProblematicFilesTab.musicBrainzAssignButton.click();
    await expect(this.utilityProblematicFilesTab.musicBrainzAssignedToast).toBeVisible({ timeout: 60000 });
    await waitForState(this.utilityProblematicFilesTab.listItemByTitle(artistName), { state: 'detached', timeout: 60000 });
  }

  async readMusicBrainzIdentityChoiceChecked(name) {
    return this.utilityProblematicFilesTab.musicBrainzIdentityChoice(name).isChecked();
  }

  async assignMusicBrainzAlbumArtist(albumTitle) {
    await expect(this.utilityProblematicFilesTab.musicBrainzAssignAlbumArtistButton).toBeEnabled();
    await this.utilityProblematicFilesTab.musicBrainzAssignAlbumArtistButton.click();
    await expect(this.utilityProblematicFilesTab.musicBrainzAlbumArtistAssignedToast).toBeVisible({ timeout: 60000 });
    await waitForState(this.utilityProblematicFilesTab.listItemByTitle(albumTitle), { state: 'detached', timeout: 60000 });
  }

  async keepCurrentMusicBrainzIdentity(artistName) {
    await this.utilityProblematicFilesTab.musicBrainzKeepCurrentButton.click();
    await expect(this.utilityProblematicFilesTab.musicBrainzKeptToast).toBeVisible({ timeout: 60000 });
    await waitForState(this.utilityProblematicFilesTab.listItemByTitle(artistName), { state: 'detached', timeout: 60000 });
  }

  async selectListItemByIndex(index) {
    const target = this.utilityProblematicFilesTab.listItems.nth(index);
    const key = (await target.getAttribute('data-problematic-album-key')) || '';
    const title = ((await this.utilityProblematicFilesTab.titleForListItem(target).textContent()) || '').trim();
    await target.click();
    await this.waitForSelectedDetailSelection({ expectedKey: key, expectedTitle: title });
    return { key, title };
  }

  async waitForSelectedDetailSelection({ expectedKey = '', expectedTitle = '' } = {}, options = {}) {
    await this.utilityProblematicFilesTab.waitForPageCondition((expected) => {
      if (typeof state === 'undefined' || state.utility?.loading) return false;
      if (expected.key && String(state.utility?.selectedProblematicKey || '') !== expected.key) {
        return false;
      }
      const activeKey = document.querySelector(expected.activeListItemSelector)?.getAttribute('data-problematic-album-key') || '';
      if (expected.key && activeKey !== expected.key) {
        return false;
      }
      // Not a pure read: this calls the app's own selection getter, which may fill the app's memo earlier than the app would.
      const selectedAlbum = typeof getSelectedProblematicAlbum === 'function'
        ? getSelectedProblematicAlbum()
        : null;
      if (expected.key && String(selectedAlbum?.key || '') !== expected.key) {
        return false;
      }
      // An artist, a CUE sheet without album, or an album listed only for MusicBrainz labels is its own
      // entry: no album detail loads for it.
      if (!['artist', 'cue_sheet', 'musicbrainz_album'].includes(selectedAlbum?.entity_kind)
          && selectedAlbum?.detail_loaded === false) {
        return false;
      }
      if (selectedAlbum?.entity_kind === 'artist') {
        const artistDetail = document.querySelector(expected.artistDetailSelector);
        if (String(artistDetail?.getAttribute('data-musicbrainz-artist-problem') || '')
            !== String(selectedAlbum.local_artist_id || '')) return false;
      }
      const detailTitle = (document.querySelector(expected.detailTitleSelector)?.textContent || '').trim();
      if (!detailTitle) {
        return false;
      }
      return !expected.title || detailTitle === expected.title || activeKey === expected.key;
    }, {
      timeout: options.timeout || 60000,
    }, {
      key: expectedKey,
      title: expectedTitle,
      activeListItemSelector: this.utilityProblematicFilesTab.activeListItemSelector,
      artistDetailSelector: this.utilityProblematicFilesTab.artistDetailSelector,
      detailTitleSelector: this.utilityProblematicFilesTab.detailTitleSelector,
    });
  }

  async readDetectedTrackRows() {
    return this.utilityProblematicFilesTab.readDetectedTrackRows();
  }
  // The answered search found nothing: the list and the detail both say "Nothing found." ("Searching..." or
  // "Loading more results…" is a search still running, never its answer; BUGFIX-13).
  async waitForNoSearchResults(searchTerm, options = {}) {
    const expected = {
      term: searchTerm,
      nothingFound: this.utilityProblematicFilesTab.nothingFoundText,
      listItemSelector: this.utilityProblematicFilesTab.listItemSelector,
      listEmptyStateSelector: this.utilityProblematicFilesTab.listEmptyStateSelector,
      detailEmptyStateSelector: this.utilityProblematicFilesTab.detailEmptyStateSelector,
    };
    // Every clause the answer needs, by name: a timeout reports the ones still false.
    const readClauses = (value) => {
      if (typeof state === 'undefined') return { runtimeLoaded: false };
      const text = (selector) => Array.from(document.querySelectorAll(selector))
        .map((element) => String(element.textContent || '').trim());
      const listTexts = text(value.listEmptyStateSelector);
      const detailTexts = text(value.detailEmptyStateSelector);
      return {
        runtimeLoaded: true,
        searchQuery: (state.utility?.searchQuery || '') === value.term,
        searchAnswered: !state.utility?.problematicServerSearchPendingQuery,
        noListedAlbum: document.querySelectorAll(value.listItemSelector).length === 0,
        listSaysNothingFound: listTexts.length === 1 && listTexts[0] === value.nothingFound,
        detailSaysNothingFound: detailTexts.length === 1 && detailTexts[0] === value.nothingFound,
      };
    };
    const page = this.utilityProblematicFilesTab.page;
    const clausesExpression = `(${readClauses})(${JSON.stringify(expected)})`;
    try {
      await this.utilityProblematicFilesTab.waitForPageCondition(
        `Object.values(${clausesExpression}).every(Boolean)`,
        { timeout: options.timeout || 60000 },
      );
    } catch (error) {
      // What the page held when the answer did not come (FTC-UTIL-PROBLEMS-001).
      // parity-check: allow-read-only-measurement-evaluate -- read which checks of the answer are still false
      const clauses = await page.evaluate(clausesExpression).catch((clauseError) => ({ unavailable: String(clauseError) }));
      // parity-check: allow-read-only-measurement-evaluate -- read the search state after the wait timed out
      const snapshot = await page.evaluate((value) => {
        const utility = typeof state === 'undefined' ? null : state.utility;
        const keys = (items) => Array.from(items || [], (item) => [item?.key, item?.pending === true]);
        return {
          state: utility && {
            activeTab: utility.activeTab,
            searchQuery: utility.searchQuery,
            loaded: utility.loaded,
            loading: utility.loading,
            pendingQuery: utility.problematicServerSearchPendingQuery,
            settledQuery: utility.problematicServerSearchSettledQuery,
            cachedQueries: Object.keys(utility.problematicServerSearchCache || {}),
            summaryToken: utility.problematicSummaryRequestToken,
            searchToken: utility.problematicServerSearchRequestToken,
            pageItems: keys(utility.problematicFiles),
            searchItems: keys(utility.problematicServerSearchItems),
            settledSaves: Array.from(utility.problematicSettledSaves || [], (save) => [save.originalKey, save.hold || null]),
          },
          listedKeys: Array.from(document.querySelectorAll(value.listItemSelector),
            (element) => element.getAttribute('data-problematic-album-key')),
          listText: String(document.querySelector(value.listEmptyStateSelector)?.textContent || '').trim(),
          detailText: String(document.querySelector(value.detailEmptyStateSelector)?.textContent || '').trim(),
        };
      }, expected).catch((snapshotError) => ({ unavailable: String(snapshotError) }));
      error.message = `${error.message}\nProblematic Files search clauses: ${JSON.stringify(clauses)}`
        + `\nProblematic Files search state: ${JSON.stringify(snapshot)}`;
      throw error;
    }
    await expect(this.utilityProblematicFilesTab.listEmptyState).toHaveText(this.utilityProblematicFilesTab.nothingFoundText);
  }

  async waitForTargetAlbumBelowSidebarViewport(albumTitle, options = {}) {
    const targetItem = this.utilityProblematicFilesTab.listItemByTitle(albumTitle);
    await waitForState(targetItem, { state: 'visible', timeout: options.timeout || 60000 });
    await this.utilityProblematicFilesTab.waitForPageCondition((expected) => {
      const scroller = document.querySelector(expected.sidebarListSelector);
      const items = Array.from(document.querySelectorAll(expected.listItemSelector));
      const target = items.find((item) => {
        const title = String(
          item.querySelector(expected.listItemTitleSelector)?.textContent || '',
        ).trim();
        return title === expected.albumTitle || title.startsWith(`${expected.albumTitle} / `);
      });
      if (!(scroller instanceof HTMLElement) || !(target instanceof HTMLElement)) return false;
      const viewport = scroller.getBoundingClientRect();
      const row = target.getBoundingClientRect();
      return items.length >= expected.minimumResultCount
        && scroller.scrollTop === 0
        && row.height > 0
        && row.top >= viewport.bottom;
    }, {
      timeout: options.timeout || 60000,
    }, {
      albumTitle: String(albumTitle || '').trim(),
      minimumResultCount: options.minimumResultCount || 9,
      sidebarListSelector: this.utilityProblematicFilesTab.sidebarListSelector,
      listItemSelector: this.utilityProblematicFilesTab.listItemSelector,
      listItemTitleSelector: this.utilityProblematicFilesTab.listItemTitleSelector,
    });
  }

  async waitForActiveAlbumInSidebarViewport(albumTitle, options = {}) {
    await this.utilityProblematicFilesTab.waitForPageCondition((expected) => {
      const scroller = document.querySelector(expected.sidebarListSelector);
      const activeItem = document.querySelector(expected.activeListItemSelector);
      const activeTitle = String(activeItem?.querySelector(expected.listItemTitleSelector)?.textContent || '').trim();
      if (!(scroller instanceof HTMLElement) || !(activeItem instanceof HTMLElement)) return false;
      const viewport = scroller.getBoundingClientRect();
      const row = activeItem.getBoundingClientRect();
      return (activeTitle === expected.albumTitle || activeTitle.startsWith(`${expected.albumTitle} / `))
        && scroller.scrollTop > 0
        && row.height > 0
        && row.top >= viewport.top
        && row.bottom <= viewport.bottom;
    }, {
      timeout: options.timeout || 60000,
    }, {
      albumTitle: String(albumTitle || '').trim(),
      sidebarListSelector: this.utilityProblematicFilesTab.sidebarListSelector,
      activeListItemSelector: this.utilityProblematicFilesTab.activeListItemSelector,
      listItemTitleSelector: this.utilityProblematicFilesTab.listItemTitleSelector,
    });
  }

  async waitForProblematicTrackInDetailViewport(trackPath, options = {}) {
    const targetRow = this.utilityProblematicFilesTab.problematicTrackRowByPath(trackPath);
    await waitForState(targetRow, { state: 'visible', timeout: options.timeout || 60000 });
    await this.utilityProblematicFilesTab.waitForPageCondition((expected) => {
      const scroller = document.querySelector(expected.detailScrollerSelector);
      const target = Array.from(document.querySelectorAll(expected.problematicTrackRowSelector))
        .find((row) => String(row.getAttribute('data-problematic-track-path') || '') === expected.trackPath);
      if (!(scroller instanceof HTMLElement) || !(target instanceof HTMLElement)) return false;
      const viewport = scroller.getBoundingClientRect();
      const row = target.getBoundingClientRect();
      return row.width > 0
        && row.height > 0
        && scroller.scrollTop > 0
        && row.top >= viewport.top
        && row.bottom <= viewport.bottom;
    }, {
      timeout: options.timeout || 60000,
    }, {
      detailScrollerSelector: this.utilityProblematicFilesTab.detailScrollerSelector,
      problematicTrackRowSelector: this.utilityProblematicFilesTab.problematicTrackRowSelector,
      trackPath: String(trackPath || ''),
    });
    return String(await targetRow.getAttribute('data-problematic-track-path') || '');
  }

  async readVisibleResultCount() {
    return Number(await this.utilityProblematicFilesTab.sidebar.count.textContent());
  }

  // Read at once, without retrying: the tab switch itself must show the kept query, not a later render.
  async expectSearchQueryShown(searchTerm) {
    expect(await this.readSearchQuery()).toBe(searchTerm);
  }

  async readSearchQuery() {
    return this.utilityProblematicFilesTab.searchSection.searchInput.inputValue();
  }

  async waitForAlbumInSidebarList(albumTitle, options = {}) {
    const item = this.utilityProblematicFilesTab.listItemByTitle(albumTitle);
    await waitForState(item, { state: 'visible', timeout: options.timeout || 60000 });
    return ((await this.utilityProblematicFilesTab.titleForListItem(item).textContent()) || '').trim();
  }

  async selectAlbumByTitle(albumTitle, options = {}) {
    await this.revealListItemByIdentity({ title: albumTitle }, {
      ...options,
      timeout: options.timeout || 60000,
    });
    const item = this.utilityProblematicFilesTab.listItemByTitle(albumTitle);
    await waitForState(item, { state: 'visible', timeout: options.timeout || 60000 });
    const key = String(await item.getAttribute('data-problematic-album-key') || '');
    await item.click();
    await this.waitForSelectedDetailSelection({
      expectedKey: key,
      expectedTitle: albumTitle,
    }, options);
    return this.readSelectedDetailSummary();
  }

  // On a phone the chosen album's details take the list's place, so no row stays marked as chosen.
  async openAlbumOnPhone(albumTitle) {
    await this.revealListItemByIdentity({ title: albumTitle }, { timeout: 60000 });
    await this.utilityProblematicFilesTab.listItemByTitle(albumTitle).click();
    await expect(this.utilityProblematicFilesTab.detailTitle).toHaveText(albumTitle, { timeout: 60000 });
    await expect(this.utilityProblematicFilesTab.detailTitle).toBeInViewport();
  }

  async returnToListOnPhone() {
    await this.utilityProblematicFilesTab.phoneBackButton.click();
    await expect(this.utilityProblematicFilesTab.detailTitle).toBeHidden({ timeout: 60000 });
  }

  async readErrorToastCount() {
    return this.utilityProblematicFilesTab.errorToasts.count();
  }

  async waitForErrorToast(text) {
    const toast = this.utilityProblematicFilesTab.errorToasts.filter({ hasText: text }).last();
    await waitForState(toast, { state: 'visible', timeout: 60000 });
    return String(await toast.textContent() || '').trim();
  }

  async readLoadDiagnostics() {
    // parity-check: allow-read-only-measurement-evaluate -- utility timing telemetry only
    return this.utilityProblematicFilesTab.page.evaluate(() => {
      const diagnostics = state?.utility?.problematicDiagnostics || null;
      return diagnostics ? JSON.parse(JSON.stringify(diagnostics)) : null;
    });
  }

  async readApprovedDetectedProblemsLayout() {
    const detail = this.utilityProblematicFilesTab.detailScroller;
    // parity-check: allow-read-only-measurement-evaluate -- capture semantic table structure and geometry atomically
    return detail.evaluate((element, selectors) => {
      const text = (node) => String(node?.textContent || '').trim();
      const table = element.querySelector(selectors.table);
      const albumLabels = Array.from(element.querySelectorAll(selectors.albumProblems));
      const reasonHeader = Array.from(table?.querySelectorAll(selectors.headers) || [])
        .find((header) => text(header) === 'Problems');
      const reasonCells = Array.from(table?.querySelectorAll(selectors.reasonCells) || []);
      return {
        albumLabelsBeforeTable: Boolean(element.querySelector(selectors.albumSection)?.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING),
        detectedHeadingCount: Array.from(element.querySelectorAll(selectors.sectionHeadings)).filter(heading => text(heading) === 'Detected problems').length,
        albumReasons: albumLabels.map(text),
        albumLabelExtraWidths: albumLabels.map((label) => {
          const range = document.createRange();
          range.selectNodeContents(label);
          return Math.round((label.getBoundingClientRect().width - range.getBoundingClientRect().width) * 100) / 100;
        }),
        headers: Array.from(table?.querySelectorAll(selectors.headers) || [], text),
        rows: Array.from(table?.querySelectorAll(selectors.rows) || []).map((row) => ({
          cells: Array.from(row.querySelectorAll(selectors.directCells), (cell) => ({
            column: cell.getAttribute('data-cdt-column'),
            text: text(cell),
          })),
        })),
        reasonOrigins: [reasonHeader, ...reasonCells]
          .filter(Boolean)
          .map((node) => Math.round(node.getBoundingClientRect().left * 100) / 100),
        forbiddenCount: element.querySelectorAll(selectors.forbidden).length,
        pageOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      };
    }, {
      table: this.utilityProblematicFilesTab.trackProblemTableSelector,
      headers: this.utilityProblematicFilesTab.columnHeaderSelector,
      reasonCells: this.utilityProblematicFilesTab.reasonCellSelector,
      albumProblems: this.utilityProblematicFilesTab.albumProblemPillSelector,
      albumSection: this.utilityProblematicFilesTab.albumProblemSectionSelector,
      sectionHeadings: this.utilityProblematicFilesTab.sectionHeadingSelector,
      rows: this.utilityProblematicFilesTab.keyedTableRowSelector,
      directCells: this.utilityProblematicFilesTab.directTableCellSelector,
      forbidden: this.utilityProblematicFilesTab.forbiddenDetectedProblemSelector,
    });
  }

  async selectAlbumProblem(reason) {
    const pill = this.utilityProblematicFilesTab.albumProblemPill(reason);
    await pill.click();
    await waitForState(pill, { state: 'visible', timeout: 60000 });
    await pill.getAttribute('aria-pressed').then((pressed) => {
      if (pressed !== 'true') throw new Error('Expected the album problem to remain selected.');
    });
  }

  async unselectAlbumProblem(reason) {
    const pill = this.utilityProblematicFilesTab.albumProblemPill(reason);
    await pill.click();
    await waitForState(pill, { state: 'visible', timeout: 60000 });
    await pill.getAttribute('aria-pressed').then((pressed) => {
      if (pressed !== 'false') throw new Error('Expected the album problem to become unselected.');
    });
  }

  async selectFileProblem(filename, reason) {
    const pill = await this.utilityProblematicFilesTab.fileProblemPill(filename, reason);
    await pill.click();
    await waitForState(pill, { state: 'visible', timeout: 60000 });
    await pill.getAttribute('aria-pressed').then((pressed) => {
      if (pressed !== 'true') throw new Error('Expected the file problem to remain selected.');
    });
  }

  async unselectFileProblem(filename, reason) {
    const pill = await this.utilityProblematicFilesTab.fileProblemPill(filename, reason);
    await pill.click();
    await waitForState(pill, { state: 'visible', timeout: 60000 });
    await pill.getAttribute('aria-pressed').then((pressed) => {
      if (pressed !== 'false') throw new Error('Expected the file problem to become unselected.');
    });
  }

  async readExcludeProblemEnabled() {
    return this.utilityProblematicFilesTab.excludeProblemButton.isEnabled();
  }

  async waitForMusicBrainzCorrectionRows(options = {}) {
    await waitForState(this.utilityProblematicFilesTab.musicBrainzCorrectionListItems.first(), { timeout: options.timeout || 60000 });
  }

  // Redo of the opened album's undone data corrections: with nothing left to correct, the album leaves the list.
  async redoCorrections(albumTitle, { timeout = 30000 } = {}) {
    await expect(this.utilityProblematicFilesTab.redoCorrectionButton).toBeEnabled({ timeout });
    await this.utilityProblematicFilesTab.redoCorrectionButton.click();
    await expect(this.utilityProblematicFilesTab.listItemByTitle(albumTitle)).toHaveCount(0, { timeout });
  }

  async expectMusicBrainzHasNoInfo({ key, title }) {
    // An album listed only for this has no detail to load (its detail is built from the row).
    await this.utilityProblematicFilesTab.listItemByKey(key).click();
    await expect(this.utilityProblematicFilesTab.listItemByKey(key)).toHaveClass(/is-active/, { timeout: 60000 });
    await expect(this.utilityProblematicFilesTab.detailTitle).toHaveText(title, { timeout: 60000 });
    await expect(this.utilityProblematicFilesTab.detailMusicBrainzHasNoInfoLabel).toBeVisible({ timeout: 60000 });
  }

  async readAlbumProblemReasons() {
    return (await this.utilityProblematicFilesTab.albumProblemPills.allTextContents())
      .map((value) => String(value || '').trim()).filter(Boolean);
  }

  async readDetectedProblemsLayout() {
    // parity-check: allow-read-only-measurement-evaluate -- capture section ordering atomically
    return this.utilityProblematicFilesTab.detailScroller.evaluate((detail, selectors) => {
      const albumSection = detail.querySelector(selectors.albumSection);
      const trackSection = detail.querySelector(selectors.trackSection);
      const actions = detail.querySelectorAll(selectors.actions);
      const action = actions.item(0);
      const follows = (section) => Boolean(
        section
        && action
        && (section.compareDocumentPosition(action) & Node.DOCUMENT_POSITION_FOLLOWING),
      );
      return {
        actionCount: actions.length,
        hasTrackSection: Boolean(trackSection),
        actionAfterAlbum: follows(albumSection),
        actionAfterTrack: follows(trackSection),
      };
    }, {
      albumSection: this.utilityProblematicFilesTab.albumProblemSectionSelector,
      trackSection: this.utilityProblematicFilesTab.trackProblemSectionSelector,
      actions: this.utilityProblematicFilesTab.detectedProblemActionsSelector,
    });
  }

  async chooseFirstSuggestedEditWithoutApplying() {
    const choice = this.utilityProblematicFilesTab.suggestedEditChoices.first();
    await waitForState(choice, { state: 'visible', timeout: 60000 });
    await choice.click();
    return this.readSelectedProblemInstances();
  }

  async readSuggestedEditsApplyEnabled() {
    const button = this.utilityProblematicFilesTab.suggestedEditsApplyButton;
    await waitForState(button, { state: 'visible', timeout: 60000 });
    return button.isEnabled();
  }

  async readSuggestedEditRows() {
    const fields = { Album: 'album', 'Album artist': 'album_artist', Artist: 'artist', Title: 'title', Year: 'year', Track: 'track_number', Disc: 'disc_number', 'Album / disc': 'album_disc_marker' };
    const rendered = await this.utilityProblematicFilesTab.readRenderedSuggestions();
    // A proposal names its file by reference; its file name is that of the fixture file it names.
    const names = await trackFileNames(rendered.map(row => row.path));
    return rendered.map(row => {
      const parts = /^(.*?): (.*?) → (.*)$/u.exec(row.label);
      if (!row.rowKey || !row.path || !parts || !fields[parts[1]]) throw new Error('Expected an identified proposal with its track reference and visible before/after label.');
      return { ...row, filename: names.get(row.path) || '', field: fields[parts[1]], original: parts[2], repaired: parts[3] };
    });
  }

  async applySuggestedEditSubset(selectedRowKey) {
    const rows = await this.readSuggestedEditRows();
    if (rows.length < 2 || !rows.some((row) => row.rowKey === selectedRowKey)) {
      throw new Error('A strict Suggested Edits subset requires one selected row among at least two suggestions.');
    }
    for (const row of rows.filter(item => item.selected !== (item.rowKey === selectedRowKey))) {
      const rowLocator = this.utilityProblematicFilesTab.suggestedEditRowByKey(row.rowKey);
      await rowLocator.click();
    }
    const selected = await this.readSuggestedEditRows();
    if (selected.filter(row => row.selected).map(row => row.rowKey).join() !== selectedRowKey) {
      throw new Error('Suggested Edits did not retain the requested strict repair subset.');
    }
    await this.utilityProblematicFilesTab.suggestedEditsApplyButton.click();
    await waitForState(this.utilityProblematicFilesTab.repairConfirmDialog, { state: 'visible', timeout: 60000 });
    const acknowledgement = this.utilityProblematicFilesTab.page.waitForResponse(response => response.request().method() === 'POST' && new URL(response.url()).pathname === '/utilities/edit-tags');
    await this.utilityProblematicFilesTab.repairConfirmAcceptButton.click();
    const response = await acknowledgement;
    assert.deepEqual(response.request().postDataJSON().proposal_ids, [selectedRowKey]);
    assert.equal(response.ok(), true);
    const outcome = await response.json();
    assert.equal(outcome.ok, true);
    assert.deepEqual(outcome.proposal_outcomes.map(item => ({ id: item.id, status: item.status })), [{ id: selectedRowKey, status: 'committed' }]);
    await waitForState(this.utilityProblematicFilesTab.exclusionConfirmDialog, { state: 'hidden', timeout: 60000 });
    await this.utilityProblematicFilesTab.waitForPageCondition((selectors) => (
      !document.querySelector(selectors.overlay)
      && document.querySelector(selectors.detail)
    ), { timeout: 90000 }, {
      overlay: this.utilityProblematicFilesTab.mutationOverlaySelector,
      detail: this.utilityProblematicFilesTab.detailTitleSelector,
    });
  }

  async dragFileProblemRange(filenames, reason) {
    const pills = await Promise.all(
      filenames.map((filename) => this.utilityProblematicFilesTab.fileProblemPill(filename, reason)),
    );
    const boxes = [];
    for (const pill of pills) {
      boxes.push(await this.readStablePointerBox(
        pill,
        'Expected every Problematic reason pill to have pointer geometry.',
      ));
    }
    const center = (box) => ({ x: box.x + (box.width / 2), y: box.y + (box.height / 2) });
    const start = center(boxes[0]);
    await this.utilityProblematicFilesTab.page.mouse.move(start.x, start.y);
    await this.utilityProblematicFilesTab.page.mouse.down();
    for (const box of boxes.slice(1)) {
      const point = center(box);
      await this.utilityProblematicFilesTab.page.mouse.move(point.x, point.y, { steps: 4 });
    }
    await this.utilityProblematicFilesTab.page.mouse.up();
  }

  async dragBetweenProblemPills(start, end) {
    const pills = await Promise.all([
      this.utilityProblematicFilesTab.fileProblemPill(start.filename, start.reason),
      this.utilityProblematicFilesTab.fileProblemPill(end.filename, end.reason),
    ]);
    const boxes = [];
    for (const pill of pills) {
      boxes.push(await this.readStablePointerBox(
        pill,
        'Expected both boundary pills to have pointer geometry.',
      ));
    }
    const center = (box) => ({ x: box.x + (box.width / 2), y: box.y + (box.height / 2) });
    const startPoint = center(boxes[0]);
    const endPoint = center(boxes[1]);
    await this.utilityProblematicFilesTab.page.mouse.move(startPoint.x, startPoint.y);
    await this.utilityProblematicFilesTab.page.mouse.down();
    await this.utilityProblematicFilesTab.page.mouse.move(endPoint.x, endPoint.y, { steps: 8 });
    await this.utilityProblematicFilesTab.page.mouse.up();
  }

  async readStablePointerBox(locator, message) {
    let box = null;
    await expect.poll(async () => {
      try {
        await locator.scrollIntoViewIfNeeded({ timeout: 5000 });
        box = await locator.boundingBox();
      } catch {
        box = null;
      }
      return box;
    }, { timeout: 60000, message }).not.toBeNull();
    return box;
  }

  async readSelectedProblemInstances() {
    // parity-check: allow-read-only-measurement-evaluate -- capture selected problem identities atomically
    return this.utilityProblematicFilesTab.selectedProblemPills.evaluateAll((elements) => elements.map((element) => ({
      scope: element.getAttribute('data-problem-exclusion-scope'),
      ...(element.hasAttribute('data-album-problem-type')
        ? { scope: 'album', problemType: element.getAttribute('data-album-problem-type') }
        : { key: element.getAttribute('data-problem-exclusion-row-key') }),
      reason: String(element.textContent || '').trim(),
      canonicalReason: element.getAttribute('data-problem-exclusion-reason'),
    })));
  }

  async openExclusionConfirmation() {
    const selected = await this.readSelectedProblemInstances();
    assert.ok(selected.length > 0, 'Exclusion confirmation requires selected real problem labels.');
    const albumKey = await this.utilityProblematicFilesTab.activeListItem.getAttribute('data-problematic-album-key');
    const response = await authenticatedPageGet(this.utilityProblematicFilesTab.page, `/utilities/problematic-files/detail?album_key=${encodeURIComponent(albumKey)}`);
    assert.equal(response.ok(), true);
    const album = await response.json();
    assert.equal(album.key, albumKey);
    const chosenKeys = new Set(selected.filter(item => item.scope === 'file').map(item => item.key));
    const albumReasons = new Set(selected.filter(item => item.scope === 'album').map(item => item.canonicalReason));
    const albumRows = (album.album_problem_rows || []).filter(item => chosenKeys.has(item.row_key) || albumReasons.has(item.reason));
    const fileRows = (album.track_problem_rows || []).flatMap(row => (row.ignorable_reasons || [])
      .filter(item => chosenKeys.has(item.row_key) || albumReasons.has(item.reason))
      .map(item => ({ ...item, path: row.path, filename: row.filename })));
    // The confirmation still names every highlighted label. Persistence stores a
    // covering album rule once, retaining file rules for independent reasons.
    const coveredReasons = new Set(albumRows.map(item => item.reason));
    const requestFileRows = fileRows.filter(item => !coveredReasons.has(item.reason));
    this.expectedExclusionItems = [...albumRows.map(item => ({ row_key: item.row_key, scope: 'album', album_key: item.album_key || albumKey })),
      ...requestFileRows.map(item => ({ row_key: item.row_key, scope: 'file', path: item.path }))];
    assert.ok(this.expectedExclusionItems.length > 0);
    const targets = [...albumRows.map(item => `${album.name || 'Album'} — ${item.display_reason || item.reason}`),
      ...fileRows.map(item => `${item.filename || item.path.split(/[\\/]/).pop()} — ${item.reason}`)];
    await this.utilityProblematicFilesTab.excludeProblemButton.click();
    await this.utilityProblematicFilesTab.waitForVisible(this.utilityProblematicFilesTab.exclusionConfirmDialog);
    const text = String(await this.utilityProblematicFilesTab.exclusionConfirmText.textContent() || '').trim();
    assert.equal(text, `Create an exclusion rule for ${targets.join('; ')}? These problems will be hidden. You can revert this rule in Rules.`);
    return text;
  }

  async clearSelectedProblems() {
    const labels = this.utilityProblematicFilesTab.selectedProblemPills;
    const initialCount = await labels.count();
    for (let index = 0; index < initialCount && await labels.count(); index += 1) await labels.first().click();
    assert.equal(await labels.count(), 0);
  }

  verifyExclusionRequest(request) {
    const sort = items => [...items].sort((a, b) => a.row_key.localeCompare(b.row_key));
    assert.deepEqual(sort(request.postDataJSON().items), sort(this.expectedExclusionItems));
  }

  async cancelExclusion() {
    await this.utilityProblematicFilesTab.exclusionCancelButton.click();
    await waitForState(this.utilityProblematicFilesTab.exclusionConfirmDialog, { state: 'hidden', timeout: 60000 });
  }

  async confirmExclusion() {
    const acknowledgement = this.utilityProblematicFilesTab.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/rules/problem-ignores'
    ));
    await this.utilityProblematicFilesTab.exclusionAcceptButton.click();
    await waitForState(this.utilityProblematicFilesTab.exclusionConfirmDialog, { state: 'hidden', timeout: 60000 });
    await this.utilityProblematicFilesTab.waitForPageCondition((selectors) => (
      !document.querySelector(selectors.overlay)
      && (
        document.querySelector(selectors.detail)
        || document.querySelector(selectors.empty)
      )
    ), { timeout: 90000 }, {
      overlay: this.utilityProblematicFilesTab.mutationOverlaySelector,
      detail: this.utilityProblematicFilesTab.detailTitleSelector,
      empty: this.utilityProblematicFilesTab.listEmptyStateSelector,
    });
    const response = await acknowledgement;
    this.verifyExclusionRequest(response.request());
    if (!response.ok()) {
      throw new Error(`Problem Exclusion creation returned HTTP ${response.status()}.`);
    }
  }

  async beginConfirmExclusion() {
    const requestStarted = this.utilityProblematicFilesTab.page.waitForRequest((request) => (
      request.method() === 'POST'
      && new URL(request.url()).pathname === '/utilities/rules/problem-ignores'
    ));
    const acknowledgement = this.utilityProblematicFilesTab.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/rules/problem-ignores'
    ));
    let acknowledgementSettled = false;
    acknowledgement.then(
      () => { acknowledgementSettled = true; },
      () => { acknowledgementSettled = true; },
    );
    await this.utilityProblematicFilesTab.exclusionAcceptButton.click();
    await waitForState(this.utilityProblematicFilesTab.exclusionConfirmDialog, { state: 'hidden', timeout: 60000 });
    this.verifyExclusionRequest(await requestStarted);
    return {
      isAcknowledgementSettled: () => acknowledgementSettled,
      // Resolves to the server's write status: "applied", or "pending" when a held publication made it
      // keep the exclusion as an intent (it waits at most PUBLICATION_WAIT_MS for the lock).
      waitForAcknowledgement: async () => {
        const response = await acknowledgement;
        if (!response.ok()) {
          throw new Error(`Problem Exclusion creation returned HTTP ${response.status()}.`);
        }
        return String((await response.json())?.status || '');
      },
    };
  }

  async waitForOptimisticAlbumRemoval(albumTitle) {
    await waitForState(this.utilityProblematicFilesTab.listItemByTitle(albumTitle), { state: 'detached', timeout: 60000 });
  }

  async readRepairProgressOverlayVisible() {
    return this.utilityProblematicFilesTab.repairProgressOverlay.isVisible();
  }

  async readTagRepairErrorToastCount() {
    return this.utilityProblematicFilesTab.errorToasts.filter({
      hasText: 'Failed to repair local tags',
    }).count();
  }

  async prepareSelectedMutationContinuity() {
    if (await this.utilityProblematicFilesTab.activeListItem.count() === 0) {
      // parity-check: allow-read-only-measurement-evaluate -- identify the canonical selected row before native reveal
      const key = await this.utilityProblematicFilesTab.page.evaluate(() => String(state.utility?.selectedProblematicKey || ''));
      assert.ok(key, 'Mutation continuity requires an exact selected identity');
      await this.revealListItemByIdentity({ key });
    }
    await this.utilityProblematicFilesTab.activeListItem.scrollIntoViewIfNeeded();
    await this.utilityProblematicFilesTab.waitForSearchProjection(await this.readSearchQuery(), { requireSettledRange: true });
    // parity-check: allow-read-only-measurement-evaluate -- records one snapshot of the list, its later mutation count and what it showed when the overlay appeared; listens only
    this.mutationObservation = await this.utilityProblematicFilesTab.page.evaluateHandle((selectors) => {
      const list = document.querySelector(selectors.listSelector);
      const active = document.querySelector(selectors.activeSelector);
      const items = Array.from(document.querySelectorAll(selectors.itemSelector));
      const removedIndex = items.indexOf(active);
      if (!(list instanceof HTMLElement) || removedIndex <= 0) {
        throw new Error('Mutation continuity requires a selected Problematic row with a previous survivor.');
      }
      const snapshot = {
        removedKey: String(active.getAttribute('data-problematic-album-key') || ''),
        previousKey: String(items[removedIndex - 1].getAttribute('data-problematic-album-key') || ''),
        previousTitle: String(items[removedIndex - 1].querySelector(selectors.titleSelector)?.textContent || '').trim(),
        previousMeta: [selectors.subtitleSelector, selectors.yearSelector]
          .map(selector => String(items[removedIndex - 1].querySelector(selector)?.textContent || '').trim()).filter(Boolean).join(' · '),
        // Where the row above sits in the list's viewport; it must stay there once the album leaves.
        previousTop: Number(items[removedIndex - 1].getBoundingClientRect?.().top ?? 0)
          - Number(list.getBoundingClientRect?.().top ?? 0),
        order: items.map((item) => String(item.getAttribute('data-problematic-album-key') || '')),
        text: items.map((item) => String(item.textContent || '').trim()),
        nodes: items,
        scrollTop: list.scrollTop,
        listMutations: 0,
        // What changed in the list, so a failed continuity check names it.
        listMutationRecords: [],
      };
      const describeNode = (node) => (node instanceof Element
        ? `${node.tagName.toLowerCase()}${node.className ? `.${String(node.className).trim().split(/\s+/).join('.')}` : ''}`
        : String(node?.nodeName || ''));
      const observer = new MutationObserver((records) => {
        snapshot.listMutations += 1;
        Array.from(records || []).slice(0, 10 - snapshot.listMutationRecords.length).forEach((record) => {
          snapshot.listMutationRecords.push({
            type: record.type,
            target: describeNode(record.target),
            attribute: record.attributeName || undefined,
            oldValue: record.oldValue ?? undefined,
            added: Array.from(record.addedNodes || []).map(describeNode),
            removed: Array.from(record.removedNodes || []).map(describeNode),
          });
        });
        if (!Array.from(document.querySelectorAll(selectors.itemSelector)).includes(active)) observer.disconnect();
      });
      observer.observe(list, {
        childList: true, subtree: true, characterData: true, attributes: true, attributeOldValue: true,
      });
      // The overlay can end within milliseconds of a fast acknowledgement: the continuity it shows is read
      // in the same task that first sees it.
      const readWhileOverlaid = () => {
        const overlay = document.querySelector(selectors.overlaySelector);
        if (!overlay || snapshot.atOverlay) return;
        const items = Array.from(document.querySelectorAll(selectors.itemSelector));
        snapshot.atOverlay = {
          listMutations: snapshot.listMutations,
          listMutationRecords: snapshot.listMutationRecords.slice(),
          sameNodes: items.length === snapshot.nodes.length && items.every((item, index) => item === snapshot.nodes[index]),
          sameOrder: items.every((item, index) => item.getAttribute('data-problematic-album-key') === snapshot.order[index]),
          sameText: items.every((item, index) => String(item.textContent || '').trim() === snapshot.text[index]),
          scrollTop: Number(list.scrollTop || 0),
          expectedScrollTop: Number(snapshot.scrollTop || 0),
          overlayText: String(overlay.textContent || '').trim(),
          spinnerCount: overlay.querySelectorAll(selectors.spinnerSelector).length,
          detailBusy: document.querySelector(selectors.detailSelector)?.getAttribute('aria-busy'),
        };
        overlayObserver.disconnect();
      };
      const overlayObserver = new MutationObserver(readWhileOverlaid);
      overlayObserver.observe(document.querySelector(selectors.detailSelector), { childList: true, subtree: true, attributes: true });
      snapshot.observer = observer;
      snapshot.overlayObserver = overlayObserver;
      snapshot.stop = () => {
        observer.disconnect();
        overlayObserver.disconnect();
      };
      return snapshot;
    }, {
      listSelector: this.utilityProblematicFilesTab.sidebarListSelector,
      activeSelector: this.utilityProblematicFilesTab.activeListItemSelector,
      itemSelector: this.utilityProblematicFilesTab.listItemSelector,
      titleSelector: this.utilityProblematicFilesTab.listItemTitleSelector,
      subtitleSelector: this.utilityProblematicFilesTab.listItemSubtitleSelector,
      yearSelector: this.utilityProblematicFilesTab.listItemYearSelector,
      overlaySelector: this.utilityProblematicFilesTab.mutationOverlaySelector,
      spinnerSelector: this.utilityProblematicFilesTab.mutationSpinnerSelector,
      detailSelector: this.utilityProblematicFilesTab.detailScrollerSelector,
    });
    // parity-check: allow-read-only-measurement-evaluate -- read the retained MutationObserver snapshot without changing application state
    return this.mutationObservation.evaluate((snapshot) => ({
      removedKey: snapshot.removedKey,
      previousKey: snapshot.previousKey,
      previousTitle: snapshot.previousTitle,
      previousMeta: snapshot.previousMeta,
      previousTop: snapshot.previousTop,
      scrollTop: snapshot.scrollTop,
    }));
  }

  async waitForMutationOverlayAndReadContinuity() {
    if (!this.mutationObservation) throw new Error('Mutation continuity observation was not prepared.');
    // parity-check: allow-read-only-measurement-evaluate -- wait for the snapshot the page took when the overlay first showed
    await expect.poll(() => this.mutationObservation.evaluate(snapshot => Boolean(snapshot.atOverlay)), { timeout: 60000 }).toBe(true);
    // parity-check: allow-read-only-measurement-evaluate -- read that retained snapshot without changing application state
    const continuity = await this.mutationObservation.evaluate(snapshot => ({ ...snapshot.atOverlay }));
    // The continuity check compares a subset; a changed list logs what changed in full.
    if (continuity.listMutations) console.log(`[mutation-continuity] ${JSON.stringify(continuity)}`);
    return continuity;
  }

  // The selected album has left the list: nothing is selected, the detail pane says so, and the list stays
  // where it was (owner, round 12).
  async waitForMutationRemovalWithoutSelection(expected, options = {}) {
    await this.utilityProblematicFilesTab.waitForMutationRemovalWithoutSelection(expected, options);
    const tab = this.utilityProblematicFilesTab;
    const result = {
      activeCount: await tab.activeListItem.count(),
      detailText: ((await tab.detailEmptyState.textContent()) || '').trim(),
    };
    await this.stopMutationContinuityObservation();
    return result;
  }

  // Ends the observers prepareSelectedMutationContinuity started; call it in a finally.
  async stopMutationContinuityObservation() {
    const observation = this.mutationObservation;
    this.mutationObservation = null;
    await stopPageRecorder(observation);
  }

  // options.includeOpening also records the moment Settings shows (or unhides) its body, so the first frame a
  // user sees is checked even when no render follows it.
  async startNavigationRenderObservation(options = {}) {
    // parity-check: allow-read-only-measurement-evaluate -- records the selection, list window, detail text and overlay at each list or detail mutation; reads the selection by the app's getter
    this.navigationObservation = await this.utilityProblematicFilesTab.page.evaluateHandle((selectors) => {
      const records = [];
      const capture = (mutations) => {
        const overlay = document.querySelector(selectors.modalSelector);
        const detail = document.querySelector(selectors.detailSelector);
        const active = document.querySelector(selectors.activeListItemSelector);
        const selectedKey = String(state.utility?.selectedProblematicKey || '');
        const list = document.querySelector(selectors.sidebarListSelector);
        records.push({
          at: Date.now(),
          activeKey: String(active?.getAttribute('data-problematic-album-key') || ''),
          selectedKey,
          selectedRowMounted: Array.from(list?.querySelectorAll(selectors.listItemSelector) || [])
            .some(row => row.getAttribute('data-problematic-album-key') === selectedKey),
          detailMutation: mutations.some(mutation => ['childList', 'characterData'].includes(mutation.type)
            && (detail === mutation.target || detail?.contains(mutation.target))),
          // Not a pure read: this calls the app's own selection getter, which may fill the app's memo earlier than the app would.
          runtimeKey: String(typeof getSelectedProblematicAlbum === 'function'
            ? getSelectedProblematicAlbum()?.key || '' : ''),
          detailTitle: String(detail?.querySelector(selectors.detailTitleSelector)?.textContent || '').trim(),
          detailText: String(detail?.textContent || '').trim(),
          detailRender: mutations.some(mutation => mutation.type === 'childList' && detail === mutation.target),
          detailRenderCount: mutations.filter(mutation => mutation.type === 'childList' && detail === mutation.target).length,
          listScrollTop: Number(document.querySelector(selectors.sidebarListSelector)?.scrollTop || 0),
          listKeys: Array.from(list?.querySelectorAll(selectors.listItemSelector) || [])
            .map(row => String(row.getAttribute('data-problematic-album-key') || '')),
          // The virtual list's window, as it last rendered.
          listVirtualStart: String(list?.dataset.problematicVirtualStart ?? ''),
          listVirtualEnd: String(list?.dataset.problematicVirtualEnd ?? ''),
          mutationOverlayVisible: Boolean(document.querySelector(selectors.mutationOverlaySelector)),
          // What the user can see: Settings open with its body shown (not held for a pending section).
          visible: Boolean(overlay && !overlay.hidden && !overlay.hasAttribute('data-utility-tab-pending')),
        });
      };
      const targets = [
        document.querySelector(selectors.detailSelector),
        document.querySelector(selectors.sidebarListSelector),
      ].filter(Boolean);
      const observer = new MutationObserver(capture);
      targets.forEach((target) => observer.observe(target, { childList: true, characterData: true, subtree: true, attributes: true }));
      const overlay = document.querySelector(selectors.modalSelector);
      if (selectors.includeOpening && overlay) {
        observer.observe(overlay, { attributes: true, attributeFilter: ['hidden', 'data-utility-tab-pending'] });
      }
      return { records, observer };
    }, {
      includeOpening: options.includeOpening === true,
      modalSelector: this.utilityProblematicFilesTab.modalSelector,
      detailSelector: this.utilityProblematicFilesTab.detailScrollerSelector,
      detailTitleSelector: this.utilityProblematicFilesTab.detailTitleSelector,
      activeListItemSelector: this.utilityProblematicFilesTab.activeListItemSelector,
      sidebarListSelector: this.utilityProblematicFilesTab.sidebarListSelector,
      listItemSelector: this.utilityProblematicFilesTab.listItemSelector,
      mutationOverlaySelector: this.utilityProblematicFilesTab.mutationOverlaySelector,
    });
  }

  // Detail requests and rendered details from now on, until finished after every list load has settled.
  async startDetailLoadObservation() {
    const page = this.utilityProblematicFilesTab.page;
    const detailRequests = [];
    const recordDetailRequest = (request) => {
      const url = new URL(request.url());
      if (url.pathname === '/utilities/problematic-files/detail') detailRequests.push(url.searchParams.get('album_key'));
    };
    page.on('request', recordDetailRequest);
    await this.startNavigationRenderObservation();
    return {
      finish: async () => {
        await this.utilityProblematicFilesTab.waitForPageCondition(() => (
          !state.utility?.loadPromise && !state.utility?.problematicPageLoadPromise
          && !state.utility?.problematicArtistLoadPromise && !Object.keys(state.utility?.detailLoadPromises || {}).length
        ), { timeout: 30000 });
        // The renders those loads scheduled land within two frames.
        await page.waitForFunction(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true)))));
        page.off('request', recordDetailRequest);
        const records = await this.finishNavigationRenderObservation();
        return {
          detailRequests,
          // Renders of a populated detail (its title shown), not of a loading state.
          detailContentRenders: records.filter((record) => record.detailRender && record.detailTitle).length,
        };
      },
    };
  }

  // Records every Problematic Files list answer (its query, size, paging and which of `albumName`'s albums it
  // holds) without touching the traffic, and on demand the page's list state: what a failed step needs to
  // tell an answer that never came from one that came and was not drawn.
  startListingObservation(albumName) {
    const page = this.utilityProblematicFilesTab.page;
    const answers = [];
    const record = async (response) => {
      const url = new URL(response.url());
      if (url.pathname !== '/utilities/problematic-files') return;
      const entry = { at: new Date().toISOString(), query: url.search, status: response.status() };
      answers.push(entry);
      try {
        const data = await response.json();
        const items = Array.isArray(data?.items) ? data.items : [];
        Object.assign(entry, {
          items: items.length, has_more: data?.has_more, complete: data?.complete,
          index_revision: data?.index_revision ?? null,
          owned: items.filter((item) => String(item?.name || '').includes(albumName))
            .map((item) => ({ name: item.name, reasons: item.problem_reasons || [] })),
        });
      } catch (error) {
        entry.body = String(error?.message || error);
      }
    };
    page.on('response', record);
    return {
      stop: () => page.off('response', record),
      read: async () => ({
        answers,
        // parity-check: allow-read-only-measurement-evaluate -- read the page's listing state without changing it
        page: await page.evaluate(({ name, listSelector, itemSelector }) => {
          const utility = typeof state === 'undefined' ? {} : (state.utility || {});
          const owned = (items) => (items || []).filter((item) => String(item?.name || '').includes(name))
            .map((item) => item.name);
          const list = document.querySelector(listSelector);
          return {
            activeTab: utility.activeTab,
            loading: Boolean(utility.loading),
            completeLoad: Boolean(utility.completeLoadPromise),
            pageLoad: Boolean(utility.problematicPageLoadPromise),
            filesComplete: utility.problematicFilesComplete,
            hasMore: utility.problematicHasMore,
            selectedProblemFilters: utility.selectedProblemFilters || [],
            searchQuery: utility.searchQuery || '',
            pendingQuery: utility.problematicServerSearchPendingQuery || '',
            settledQuery: utility.problematicServerSearchSettledQuery || '',
            cachedQueries: Object.keys(utility.problematicServerSearchCache || {}),
            summaryToken: utility.problematicSummaryRequestToken,
            searchToken: utility.problematicServerSearchRequestToken,
            loadedRows: (utility.problematicFiles || []).length,
            ownedLoaded: owned(utility.problematicFiles),
            serverSearchRows: (utility.problematicServerSearchItems || []).length,
            ownedServerSearch: owned(utility.problematicServerSearchItems),
            listShown: Boolean(list && list.offsetParent !== null),
            listRows: list ? list.querySelectorAll(itemSelector).length : null,
            listText: list ? String(list.innerText || '').slice(0, 300) : null,
          };
        }, {
          name: albumName,
          listSelector: this.utilityProblematicFilesTab.sidebarListSelector,
          itemSelector: this.utilityProblematicFilesTab.listItemSelector,
        }),
      }),
    };
  }

  async isMutationOverlayShown() {
    return (await this.utilityProblematicFilesTab.mutationOverlay.count()) > 0;
  }

  async finishNavigationRenderObservation() {
    if (!this.navigationObservation) return [];
    // parity-check: allow-read-only-measurement-evaluate -- finish the read-only MutationObserver capture without changing application state
    const records = await this.navigationObservation.evaluate((observation) => {
      observation.observer.disconnect();
      return observation.records.map((record) => ({ ...record }));
    });
    await this.navigationObservation.dispose();
    this.navigationObservation = null;
    return records;
  }
}
