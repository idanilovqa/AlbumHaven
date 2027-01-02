import { expect } from '../helpers/clockExpect.js';
import { isSearchLooseTracksPrefetchUrl } from '../helpers/productionViewObserver.js';

export class SearchToolbarActions {
  constructor(searchToolbar) {
    this.searchToolbar = searchToolbar;
  }

  async waitForVisible(options = {}) {
    await this.searchToolbar.waitForVisible(
      this.searchToolbar.input,
      { timeout: options.timeout || 30000 },
    );
  }

  async search(query, options = {}) {
    await this.searchToolbar.input.click();
    await this.searchToolbar.input.fill(query);
    // Search submission is explicit in the product flow. Keep the helper's
    // default aligned with that contract; callers that need draft-only input
    // can opt out explicitly.
    if (options.submitWithEnter !== false && !options.clickApply) {
      if (typeof options.recordSubmissionBoundary === 'function') {
        await options.recordSubmissionBoundary();
      }
      await this.searchToolbar.input.press('Enter');
      return;
    }
    if (options.clickApply) {
      if (typeof options.recordSubmissionBoundary === 'function') {
        options.recordSubmissionBoundary();
      }
      await this.searchToolbar.applyButton.click();
    }
  }

  async submitPreparedQueryWithEnter(query, options = {}) {
    const normalizedQuery = String(query || '').trim();
    await this.searchToolbar.input.fill(normalizedQuery);
    await expect(this.searchToolbar.input).toHaveValue(normalizedQuery);
    if (typeof options.recordSubmissionBoundary === 'function') {
      await options.recordSubmissionBoundary();
    }
    await this.searchToolbar.input.press('Enter');
  }

  async settleDebouncedPrefixesThenSubmit(query, prefixes, options = {}) {
    const completedQuery = String(query || '');
    await expect(this.searchToolbar.galleryHeader).toBeVisible();
    for (const prefix of prefixes) {
      const typedPrefix = String(prefix || '');
      await this.searchToolbar.input.fill(typedPrefix);
      await expect(this.searchToolbar.input).toHaveValue(typedPrefix);
      await expect(this.searchToolbar.galleryHeader).toBeVisible();
    }
    if (await this.searchToolbar.input.inputValue() !== completedQuery) {
      await this.searchToolbar.input.fill(completedQuery);
      await expect(this.searchToolbar.input).toHaveValue(completedQuery);
    }
    await this.searchToolbar.input.press('Enter');
    await this.waitForQuery(completedQuery, options);
    await expect(this.searchToolbar.galleryHeader).toBeVisible();
  }

  async searchAndReadViewDataPayload(query, options = {}) {
    const expectedQuery = String(query || '').trim();
    const responsePromise = this.searchToolbar.page.waitForResponse((response) => {
      if (response.request().method() !== 'GET' || !response.ok()) return false;
      const url = new URL(response.url());
      return url.pathname === '/view-data'
        && String(url.searchParams.get('q') || '').trim() === expectedQuery
        && !isSearchLooseTracksPrefetchUrl(url);
    });
    await this.search(expectedQuery, options);
    const response = await responsePromise;
    return response.json();
  }

  async clearSearch(options = {}) {
    await this.searchToolbar.input.fill('');
    if (options.submitWithEnter) {
      await this.searchToolbar.input.press('Enter');
      return;
    }
    if (options.clickApply) {
      await this.searchToolbar.applyButton.click();
    }
  }

  // Empties the field and leaves it by clicking empty space, without Enter: on the desktop that blur clears the
  // search (moving focus to another control leaves that control's own action in charge).
  async clearSearchByBlur(options = {}) {
    await this.searchToolbar.input.fill('');
    const viewport = this.searchToolbar.page.viewportSize();
    if (!viewport) throw new Error('Clearing the search by blur requires a fixed viewport.');
    await this.searchToolbar.page.mouse.click(Math.max(1, viewport.width - 32), Math.max(1, viewport.height - 32));
    await this.waitForQuery('', options);
  }

  async clearSearchWithEnter(options = {}) {
    await this.searchToolbar.input.fill('');
    await expect(this.searchToolbar.recentSearchPopover).toBeHidden({
      timeout: options.popoverTimeout || 1000,
    });
    await this.searchToolbar.input.press('Enter');
    await this.waitForQuery('', options);
  }

  // Empties the field without submitting, then keeps focus in it for `holdMs` so a pending
  // apply would have had time to happen.
  async emptySearchFieldAndHold(holdMs = 1000) {
    await this.searchToolbar.input.fill('');
    await expect(this.searchToolbar.input).toHaveValue('');
    await this.searchToolbar.page.waitForTimeout(holdMs);
    await expect(this.searchToolbar.input).toBeFocused();
  }

  async clickOutsideSearch() {
    await this.searchToolbar.outsideSearchTarget.click();
    await expect(this.searchToolbar.input).not.toBeFocused();
  }

  async submitEmptySearch() {
    await this.searchToolbar.input.click();
    await expect(this.searchToolbar.input).toHaveValue('');
    await this.searchToolbar.input.press('Enter');
  }

  // Types a query one key at a time without submitting it.
  async typeDraftQuery(query, options = {}) {
    await this.searchToolbar.input.click();
    await this.searchToolbar.input.fill('');
    await this.searchToolbar.input.pressSequentially(String(query || ''), { delay: options.delay ?? 120 });
    await expect(this.searchToolbar.input).toHaveValue(String(query || ''));
  }

  // Clicks into the field and types on the keyboard, then presses Enter. Nothing focuses the field
  // for the person: if the click does not reach it, the keys go nowhere.
  async clickTypeAndSubmit(query) {
    await this.searchToolbar.input.click();
    await this.searchToolbar.page.keyboard.type(String(query || ''));
    await this.searchToolbar.page.keyboard.press('Enter');
  }

  async submitDraftWithEnter() {
    await this.searchToolbar.input.press('Enter');
  }

  async enterLiteralSpace(options = {}) {
    await this.searchToolbar.input.fill('');
    await this.searchToolbar.input.press('Space');
    await expect(this.searchToolbar.input).toHaveValue(' ', {
      timeout: options.timeout || 30000,
    });
  }

  async clearSearchAndObserveStableGallery(options = {}) {
    await this.searchToolbar.input.focus();
    const transitionObservation = await this.searchToolbar
      .startSearchClearTransitionObservation();
    try {
      await this.clearSearch(options);
      await this.searchToolbar.waitForLocalSearchClearSettled(
        transitionObservation,
        options,
      );
      return await transitionObservation.finish();
    } catch (error) {
      await transitionObservation.finish();
      throw error;
    }
  }

  async observeMountedGalleryTransition(action, settle) {
    const transitionObservation = await this.searchToolbar
      .startSearchClearTransitionObservation();
    try {
      await action();
      await settle();
      // parity-check: allow-read-only-measurement-evaluate -- two paints capture transient loader visibility after a local gallery action
      await this.searchToolbar.page.evaluate(() => new Promise((resolve) => {
        requestAnimationFrame(() => requestAnimationFrame(resolve));
      }));
      return await transitionObservation.finish();
    } catch (error) {
      await transitionObservation.finish();
      throw error;
    }
  }

  async waitForQuery(expectedQuery, options = {}) {
    await this.searchToolbar.waitForQuerySettled(expectedQuery, options);
  }

  async waitForUrlWithoutQueryParameter(parameterName, options = {}) {
    const expectedParameterName = String(parameterName || '').trim();
    await this.searchToolbar.page.waitForURL((url) => (
      !url.searchParams.has(expectedParameterName)
    ), {
      timeout: options.timeout || 10000,
    });
  }

  async waitForDefaultRootUrl(options = {}) {
    await this.searchToolbar.page.waitForURL((url) => (
      url.pathname === '/'
      && [...url.searchParams.keys()].length === 0
    ), {
      timeout: options.timeout || 30000,
    });
  }

  readLocation() {
    const url = new URL(this.searchToolbar.page.url());
    return {
      pathname: url.pathname,
      search: url.search,
    };
  }

  readCanonicalSearchState(options = {}) {
    return this.searchToolbar.readCanonicalSearchState(options);
  }

  async expectBrowserAutocompleteDisabled() {
    await expect(this.searchToolbar.input).toHaveAttribute('autocomplete', 'off');
  }

  // Runs `selectArtist` in a search's tree, then takes the search field at once. An artist shown from memory is asked
  // for again 1200 ms later, and that answer holds only the search's matches of the family: a clear then rightly loads
  // the whole family. Focus in the field cancels that request, so the gallery shown stays the one remembered.
  async selectArtistAndKeepRememberedGallery(selectArtist, query) {
    const { page, input } = this.searchToolbar;
    const followUps = [];
    const recordFollowUp = (request) => {
      const url = new URL(request.url());
      if (url.pathname === '/view-data' && url.searchParams.get('q') === query && url.searchParams.has('artist')) {
        followUps.push(request.url());
      }
    };
    page.on('request', recordFollowUp);
    try {
      await selectArtist();
      await input.focus();
      await expect(input).toBeFocused();
    } finally {
      page.off('request', recordFollowUp);
    }
    expect(followUps, 'the search field was taken before the chosen artist was asked for again').toEqual([]);
  }

  async openRecentSearches() {
    await this.searchToolbar.input.click();
    await expect(this.searchToolbar.recentSearchPopover).toBeVisible();
    await expect(this.searchToolbar.input).toHaveAttribute('aria-expanded', 'true');
  }

  // Runs `movement` with the suggestions open and waits until the search box has moved and stands still: they stay open,
  // and at the search box in every painted frame. Returns how far it moved and in how many frames it was on its way.
  async expectRecentSearchesStayAtTheBox(movement) {
    const left = async () => (await this.searchToolbar.readRecentSearchGeometry()).input.x;
    const from = await left();
    const recording = await this.searchToolbar.startRecentSearchFrames();
    await movement();
    let last = from;
    await expect.poll(async () => {
      const now = await left();
      const still = now !== from && now === last;
      last = now;
      return still;
    }, { message: 'the search box moved and stands still', timeout: 5000, intervals: [250] }).toBe(true);
    // parity-check: allow-read-only-measurement-evaluate -- stop the read-only frame recorder and return its samples
    const frames = await recording.evaluate(current => current.stop());
    await recording.dispose();
    await expect(this.searchToolbar.recentSearchPopover).toBeVisible();
    await expect(this.searchToolbar.input).toHaveAttribute('aria-expanded', 'true');
    const gap = frames[0].popover.top - frames[0].control.bottom;
    const apart = Math.max(...frames.flatMap(({ control, popover }) => [
      Math.abs(popover.left - control.left), Math.abs(popover.right - control.right), Math.abs(popover.top - control.bottom - gap)]));
    expect(apart, `the farthest the suggestions were from the search box in ${frames.length} frames`).toBeLessThanOrEqual(1);
    return { travel: Math.abs(last - from),
      moving: frames.filter(({ control }) => Math.abs(control.left - from) > 1 && Math.abs(control.left - last) > 1).length };
  }

  async expectNoRecentSearches() {
    await this.searchToolbar.input.click();
    await expect(this.searchToolbar.recentSearchOptions).toHaveCount(0);
    await this.expectRecentSearchesDismissed();
  }

  async readRecentSearchQueries() {
    return (await this.searchToolbar.recentSearchOptions.allTextContents())
      .map((query) => String(query || '').trim())
      .filter(Boolean);
  }

  async selectRecentSearchWithMouse(query) {
    await this.searchToolbar.recentSearchOption(query).click();
    await this.expectRecentSearchesDismissed();
  }

  async selectRecentSearchWithKeyboard(expectedActiveQueries) {
    for (const query of expectedActiveQueries) {
      const option = this.searchToolbar.recentSearchOption(query);
      const optionId = await option.getAttribute('id');
      if (!optionId) {
        throw new Error(`Recent-search option "${query}" requires an id for aria-activedescendant.`);
      }
      await this.searchToolbar.input.press('ArrowDown');
      await expect(this.searchToolbar.input).toHaveAttribute('aria-activedescendant', optionId);
      await expect(option).toHaveAttribute('aria-selected', 'true');
    }
    await this.searchToolbar.input.press('Enter');
    await this.expectRecentSearchesDismissed();
  }

  async expectRecentSearchesDismissed() {
    await expect(this.searchToolbar.recentSearchPopover).toBeHidden();
    await expect(this.searchToolbar.input).toHaveAttribute('aria-expanded', 'false');
    await expect(this.searchToolbar.input).not.toHaveAttribute('aria-activedescendant', /.+/);
  }

  async reloadCurrentView() {
    await this.searchToolbar.page.reload();
  }

  async dismissRecentSearchesWithEscape() {
    await this.searchToolbar.input.press('Escape');
    await this.expectRecentSearchesDismissed();
  }

  async dismissRecentSearchesWithEnter() {
    await this.searchToolbar.input.press('Enter');
    await this.expectRecentSearchesDismissed();
  }

  async dismissRecentSearchesWithTab() {
    await this.searchToolbar.input.press('Tab');
    await this.expectRecentSearchesDismissed();
  }

  async dismissRecentSearchesWithFocusLoss() {
    await this.searchToolbar.input.press('Tab');
    await expect(this.searchToolbar.clearButton).toBeFocused();
    await this.searchToolbar.clearButton.press('Tab');
    await expect(this.searchToolbar.applyButton).toBeFocused();
    await this.searchToolbar.applyButton.press('Tab');
    await expect(this.searchToolbar.input).not.toBeFocused();
    await expect(this.searchToolbar.clearButton).not.toBeFocused();
    await expect(this.searchToolbar.applyButton).not.toBeFocused();
    await this.expectRecentSearchesDismissed();
  }

  async dismissRecentSearchesWithOutsideClick() {
    const viewport = this.searchToolbar.page.viewportSize();
    if (!viewport) {
      throw new Error('Recent-search outside dismissal requires a fixed viewport.');
    }
    await this.searchToolbar.page.mouse.click(
      Math.max(1, viewport.width - 32),
      Math.max(1, viewport.height - 32),
    );
    await this.expectRecentSearchesDismissed();
  }

  async readRecentSearchGeometry() {
    await expect(this.searchToolbar.input).toBeVisible();
    await expect(this.searchToolbar.recentSearchPopover).toBeVisible();
    const [control, popover] = await Promise.all([
      this.searchToolbar.control.boundingBox(),
      this.searchToolbar.recentSearchPopover.boundingBox(),
    ]);
    if (!control || !popover) {
      throw new Error('Recent-search geometry requires visible control and popover bounds.');
    }
    return { control, popover };
  }

  async expectRecentSearchControlScreenshot(name, options = {}) {
    const { control, popover } = await this.readRecentSearchGeometry();
    const viewport = this.searchToolbar.page.viewportSize();
    if (!viewport) {
      throw new Error('Recent-search screenshot requires a fixed viewport.');
    }
    const margin = Number(options.margin ?? 4);
    const left = Math.max(0, Math.floor(Math.min(control.x, popover.x) - margin));
    const top = Math.max(0, Math.floor(Math.min(control.y, popover.y) - margin));
    const right = Math.min(
      viewport.width,
      Math.ceil(Math.max(control.x + control.width, popover.x + popover.width) + margin),
    );
    const bottom = Math.min(
      viewport.height,
      Math.ceil(Math.max(control.y + control.height, popover.y + popover.height) + margin),
    );
    await expect(this.searchToolbar.page).toHaveScreenshot(name, {
      animations: 'disabled',
      clip: {
        x: left,
        y: top,
        width: right - left,
        height: bottom - top,
      },
      maxDiffPixels: 0,
      threshold: 0,
    });
  }
}
