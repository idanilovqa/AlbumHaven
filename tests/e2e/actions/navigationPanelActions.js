import { waitForState } from '../helpers/clockScope.js';
import { expect } from '../helpers/clockExpect.js';

export class NavigationPanelActions {
  constructor(navigationPanel) {
    this.navigationPanel = navigationPanel;
  }

  async openArtistTree() {
    const mobileButton = this.navigationPanel.mobileArtistTreeButton;
    if (await mobileButton.isVisible()) {
      if (await mobileButton.getAttribute('aria-expanded') !== 'true') await mobileButton.click();
      await expect(this.navigationPanel.artistRail).toHaveAttribute('aria-hidden', 'false');
      // The phone drawer slides in from off screen (180 ms); its tree can be scrolled only once it is all shown.
      await expect(this.navigationPanel.artistRail).toBeInViewport({ ratio: 1 });
      return;
    }
    await this.showArtistsTree();
  }

  // Each button of the folded rail unfolds the panel onto its own tree; `onto` names it, the Artist Tree's by default.
  async setArtistTreeFolded(folded, { onto = this.navigationPanel.artistTreeNavigationButton } = {}) {
    const expectedFolded = Boolean(folded);
    const current = await this.navigationPanel.readArtistTreeFoldState();
    if (current.folded !== expectedFolded) {
      const control = expectedFolded
        ? this.navigationPanel.artistTreeFoldButton
        : onto;
      await control.click();
    }
    await expect.poll(
      async () => this.navigationPanel.readArtistTreeFoldState(),
      { timeout: 5000 },
    ).toMatchObject({ folded: expectedFolded, transitioning: false });
    return this.navigationPanel.readArtistTreeFoldState();
  }

  // Folds the expanded Artist Tree through its control and waits until the fold has settled: the shell's
  // artist-tree-settled event, then a main surface width that holds still. A folded tree keeps the view rail from
  // auto-hiding, so no timed side bar refit can follow.
  async foldArtistTreeAndSettle() {
    const { navigationPanel } = this;
    expect(await navigationPanel.readArtistTreeFoldState(), 'the Artist Tree starts expanded').toMatchObject({ folded: false });
    const observation = await navigationPanel.startArtistTreeSettledObservation();
    await this.setArtistTreeFolded(true);
    expect(await navigationPanel.waitForArtistTreeSettled(observation), 'the fold announced its settle').toEqual({ folded: true });
    let previousWidth = null;
    await expect.poll(async () => {
      const { mainWidth } = await navigationPanel.readArtistTreeFoldState();
      const steady = mainWidth === previousWidth;
      previousWidth = mainWidth;
      return steady;
    }, { message: 'the gallery width held still after the fold', timeout: 5000, intervals: [250] }).toBe(true);
    const state = await navigationPanel.readArtistTreeFoldState();
    expect(state, 'the Artist Tree is folded').toMatchObject({ folded: true, transitioning: false });
    return state;
  }

  // UI-LT-RAIL-ACTIVE on the kept view rail (owner 2026-12-06): while library-wide Loose Tracks is the page, the
  // side bar's Custom Collections button is drawn selected (not only announced) and Artist Tree is not, and the
  // Custom Collections tree's All Loose Tracks row is the current page.
  async expectLooseTracksRailSelected() {
    const button = this.navigationPanel.libraryWideLooseTracksSideBarButton;
    await expect(button).toHaveAttribute('aria-pressed', 'true');
    await expect(button).toHaveClass(/(?:^|\s)is-active(?:\s|$)/u);
    await expect(this.navigationPanel.artistTreeModeButton).toHaveAttribute('aria-pressed', 'false');
    const row = this.navigationPanel.allLooseTracksTreeItem;
    await expect(row).toHaveAttribute('aria-current', 'true');
    await expect(row).toHaveClass(/(?:^|\s)is-selected(?:\s|$)/u);
  }

  // Brings the auto-hidden view rail back, as pointing at its edge does, so the next click is the view button's own.
  async revealLibraryViewButton(button) {
    const panel = this.navigationPanel;
    await expect(async () => {
      if (await button.isVisible()) return;
      await panel.libraryViewsEdge.click({ timeout: 2000 });
      await expect(button).toBeVisible({ timeout: 2000 });
    }).toPass({ timeout: 10000 });
  }

  // Shows the Artists tree as a user would: a folded panel unfolds onto it from its Artist Tree button; an unfolded
  // panel switches to it on the view rail, brought back first when it has hidden itself.
  async showArtistsTree() {
    const panel = this.navigationPanel;
    if ((await panel.readArtistTreeFoldState()).folded) {
      await this.setArtistTreeFolded(false);
    } else if ((await panel.sidebarList.getAttribute('data-navigation-tree')) !== 'artists') {
      // Pointing at the edge can already bring the view rail back over it; the rail's button is then the target.
      await this.revealLibraryViewButton(panel.artistsViewButton);
      await panel.artistsViewButton.click();
    }
    await expect(panel.sidebarList).toHaveAttribute('data-navigation-tree', 'artists');
    await expect(panel.sidebarList).toBeVisible();
  }

  // Scrolls the Artist Tree to its end with the mouse wheel over the tree list, as a user would.
  async scrollArtistTreeToEnd() {
    const { scrollHeight } = await this.navigationPanel.readArtistRailScrollGeometry();
    await this.navigationPanel.sidebarList.hover();
    await this.navigationPanel.page.mouse.wheel(0, scrollHeight);
  }

  parseVisibleCount(text) {
    const normalized = String(text || '').replace(/[^\d-]/g, '').trim();
    return Number.parseInt(normalized, 10) || 0;
  }

  async readAllArtistsCount() {
    return this.navigationPanel.allArtistsLink.count();
  }

  async waitForAllArtistsVisibility(visible, options = {}) {
    await this.navigationPanel.waitForPageCondition((selectors) => {
      const allArtistsLink = document.querySelector(selectors.allArtistsSelector);
      return Boolean(allArtistsLink) === selectors.visible;
    }, {
      timeout: options.timeout || 30000,
    }, {
      allArtistsSelector: this.navigationPanel.allArtistsSelector,
      visible: Boolean(visible),
    });
  }

  async readAllArtistsVisibleCount() {
    const text = await this.navigationPanel.allArtistsCount.textContent();
    return this.parseVisibleCount(text);
  }

  async waitForAllArtistsVisibleCountGreaterThan(previousCount, options = {}) {
    await this.navigationPanel.waitForPageCondition((selectors) => {
      const countNode = document.querySelector(selectors.allArtistsCountSelector);
      if (!(countNode instanceof HTMLElement)) return false;
      const nextCount = Number.parseInt(String(countNode.textContent || '').replace(/[^\d-]/g, '').trim(), 10) || 0;
      return nextCount > selectors.previousCount;
    }, {
      timeout: options.timeout || 30000,
    }, {
      allArtistsCountSelector: this.navigationPanel.allArtistsCountSelector,
      previousCount: Number(previousCount || 0),
    });
  }

  async waitForSidebarPreviewHydrated(options = {}) {
    await this.navigationPanel.waitForPageCondition((selectors) => {
      const sidebarArtists = document.querySelectorAll(selectors.sidebarArtistSelector).length;
      if (!(sidebarArtists > 0)) return false;
      if (sidebarArtists <= selectors.maximumSidebarCount) {
        return true;
      }
      const countNode = document.querySelector(selectors.allArtistsCountSelector);
      if (!(countNode instanceof HTMLElement)) return false;
      const visibleCount = Number.parseInt(String(countNode.textContent || '').replace(/[^\d-]/g, '').trim(), 10) || 0;
      const sidebarList = document.querySelector(selectors.sidebarListSelector);
      if (
        sidebarList instanceof HTMLElement
        && sidebarList.getAttribute('data-sidebar-virtualized') === 'true'
      ) {
        // The whole tree's length: the root tree is held a window at a time (0374).
        const runtimeSidebarCount = Number(sidebarList.albumHavenSidebarArtistList?.length
          ?? sidebarList.albumHavenSidebarArtistsSource?.length ?? 0);
        return sidebarArtists > 0
          && runtimeSidebarCount > 0
          && visibleCount === runtimeSidebarCount;
      }
      return visibleCount === sidebarArtists;
    }, {
      timeout: options.timeout || 60000,
    }, {
      sidebarArtistSelector: this.navigationPanel.sidebarArtistSelector,
      sidebarListSelector: this.navigationPanel.sidebarListSelector,
      allArtistsCountSelector: this.navigationPanel.allArtistsCountSelector,
      maximumSidebarCount: Number(options.maximumSidebarCount || 40),
    });
  }

  async waitForSidebarFullyHydrated(options = {}) {
    await this.navigationPanel.waitForPageCondition((selectors) => {
      const mountedArtists = document.querySelectorAll(selectors.sidebarArtistSelector).length;
      if (!mountedArtists) return false;
      const sidebarList = document.querySelector(selectors.sidebarListSelector);
      const virtualized = sidebarList?.getAttribute('data-sidebar-virtualized') === 'true';
      const sidebarArtists = virtualized
        ? Number(sidebarList.albumHavenSidebarArtistList?.length ?? sidebarList.albumHavenSidebarArtistsSource?.length ?? 0)
        : mountedArtists;
      return sidebarArtists > selectors.minimumSidebarCount;
    }, {
      timeout: options.timeout || 60000,
    }, {
      sidebarArtistSelector: this.navigationPanel.sidebarArtistSelector,
      sidebarListSelector: this.navigationPanel.sidebarListSelector,
      minimumSidebarCount: Number(options.minimumSidebarCount || 100),
    });
  }

  async waitForSidebarAndAllArtistsCountSynchronized(options = {}) {
    await this.navigationPanel.waitForPageCondition((selectors) => {
      const mountedArtists = document.querySelectorAll(selectors.sidebarArtistSelector).length;
      if (!mountedArtists) return false;
      const sidebarList = document.querySelector(selectors.sidebarListSelector);
      const virtualized = sidebarList?.getAttribute('data-sidebar-virtualized') === 'true';
      const sidebarArtists = virtualized
        ? Number(sidebarList.albumHavenSidebarArtistList?.length ?? sidebarList.albumHavenSidebarArtistsSource?.length ?? 0)
        : mountedArtists;
      if (!(sidebarArtists > selectors.minimumSidebarCount)) return false;
      const countNode = document.querySelector(selectors.allArtistsCountSelector);
      if (!(countNode instanceof HTMLElement)) return false;
      const visibleCount = Number.parseInt(String(countNode.textContent || '').replace(/[^\d-]/g, '').trim(), 10) || 0;
      return visibleCount === sidebarArtists;
    }, {
      timeout: options.timeout || 60000,
    }, {
      sidebarArtistSelector: this.navigationPanel.sidebarArtistSelector,
      sidebarListSelector: this.navigationPanel.sidebarListSelector,
      allArtistsCountSelector: this.navigationPanel.allArtistsCountSelector,
      minimumSidebarCount: Number(options.minimumSidebarCount || 100),
    });
  }

  async waitForAllArtistsVisibleCount(expectedCount, options = {}) {
    await this.navigationPanel.waitForPageCondition((selectors) => {
      const countNode = document.querySelector(selectors.allArtistsCountSelector);
      if (!(countNode instanceof HTMLElement)) return false;
      const visibleCount = Number.parseInt(String(countNode.textContent || '').replace(/[^\d-]/g, '').trim(), 10) || 0;
      return visibleCount === selectors.expectedCount;
    }, {
      timeout: options.timeout || 60000,
    }, {
      allArtistsCountSelector: this.navigationPanel.allArtistsCountSelector,
      expectedCount: Number(expectedCount || 0),
    });
  }

  async waitForAllArtistsVisibleCountMatchesInitialRefreshTotal(options = {}) {
    await this.navigationPanel.waitForPageCondition((selectors) => {
      const targetCount = Number(window.__ALBUM_HAVEN_STARTUP_METRICS__?.marks?.initial_refresh_complete?.detail?.artistCount || 0);
      if (!(targetCount > 0)) return false;
      const countNode = document.querySelector(selectors.allArtistsCountSelector);
      if (!(countNode instanceof HTMLElement)) return false;
      const visibleCount = Number.parseInt(String(countNode.textContent || '').replace(/[^\d-]/g, '').trim(), 10) || 0;
      return visibleCount === targetCount;
    }, {
      timeout: options.timeout || 60000,
    }, {
      allArtistsCountSelector: this.navigationPanel.allArtistsCountSelector,
    });
  }

  async waitForAllArtistsVisibleCountMatchesRuntimeArtistCount(options = {}) {
    await this.navigationPanel.waitForPageCondition((selectors) => {
      const targetCount = Number(globalThis.state?.view?.artist_count || 0);
      if (!(targetCount > 0)) return false;
      const countNode = document.querySelector(selectors.allArtistsCountSelector);
      if (!(countNode instanceof HTMLElement)) return false;
      const visibleCount = Number.parseInt(String(countNode.textContent || '').replace(/[^\d-]/g, '').trim(), 10) || 0;
      return visibleCount === targetCount;
    }, {
      timeout: options.timeout || 60000,
    }, {
      allArtistsCountSelector: this.navigationPanel.allArtistsCountSelector,
    });
  }

  async readSidebarArtistCount() {
    return this.navigationPanel.sidebarArtists.count();
  }

  async readSidebarArtistNames() {
    // parity-check: allow-read-only-measurement-evaluate -- one atomic snapshot avoids per-row browser round trips
    return this.navigationPanel.sidebarArtists.evaluateAll((elements) => (
      elements
        .map((element) => String(element.getAttribute('data-sidebar-artist') || '').trim())
        .filter(Boolean)
    ));
  }

  async readHydratedSidebarArtistNames() {
    // parity-check: allow-read-only-measurement-evaluate -- read the production virtual list source; mounted rows remain independently observable
    const names = await this.navigationPanel.sidebarArtists.evaluateAll((elements, sidebarListSelector) => {
      const sidebarList = document.querySelector(sidebarListSelector);
      // A window of the root tree (0374) holds only some of its rows: the whole tree is read by window below.
      if (sidebarList?.albumHavenSidebarArtistList?.windowed) return null;
      if (sidebarList?.getAttribute('data-sidebar-virtualized') === 'true') {
        const source = sidebarList.albumHavenSidebarArtistsSource;
        return Array.isArray(source)
          ? source.map(item => String(item?.artist || '').trim()).filter(Boolean)
          : [];
      }
      return elements.map(element => String(element.getAttribute('data-sidebar-artist') || '').trim()).filter(Boolean);
    }, this.navigationPanel.sidebarListSelector);
    return names ?? this.navigationPanel.readRuntimeSidebarArtistNames({ field: 'artist' });
  }

  async readRuntimeSidebarArtistNames(options = {}) {
    return this.navigationPanel.readRuntimeSidebarArtistNames(options);
  }

  async readArtistTreeRank(artist) {
    return this.navigationPanel.readArtistTreeRank(artist);
  }

  async scrollArtistTreeToRank(rank) {
    await this.setArtistTreeFolded(false);
    await this.navigationPanel.scrollArtistTreeToRank(rank);
  }

  async readSidebarViewportRows() {
    return this.navigationPanel.readSidebarViewportRows();
  }

  async waitForRuntimeSidebarArtistNames(expectedNames, options = {}) {
    const expected = Array.isArray(expectedNames)
      ? expectedNames.map((name) => String(name || '').trim()).filter(Boolean)
      : [];
    // The names readRuntimeSidebarArtistNames reads: a search's whole list, or the root tree (0374), of which
    // the page holds one window at its rank and the route the rest, so the held window and the tree's total
    // are what the page itself can be waiting on.
    await this.navigationPanel.waitForPageCondition((expectedArtists) => {
      const rows = Array.isArray(state?.view?.artists_sidebar) ? state.view.artists_sidebar : [];
      const names = rows.map((item) => String(item?.artist_display || item?.artist || '').trim()).filter(Boolean);
      const start = state?.view?.artists_sidebar_start;
      if (!Number.isSafeInteger(start)) {
        return names.length === expectedArtists.length
          && names.every((name, index) => name === expectedArtists[index]);
      }
      return Number(state.view.artist_count || 0) === expectedArtists.length
        && names.length === rows.length
        && start + names.length <= expectedArtists.length
        && names.every((name, index) => name === expectedArtists[start + index]);
    }, {
      timeout: options.timeout || 60000,
    }, expected);
  }

  async readSidebarAlphabeticalState() {
    const displayedNames = await this.readSidebarArtistNames();
    const collator = new Intl.Collator('en', { numeric: true, sensitivity: 'base' });
    return {
      displayedNames,
      alphabeticalNames: [...displayedNames].sort(collator.compare),
    };
  }

  async waitForSidebarArtistNames(expectedNames, options = {}) {
    const expected = Array.isArray(expectedNames)
      ? expectedNames.map((name) => String(name || '').trim()).filter(Boolean)
      : [];
    await this.navigationPanel.waitForPageCondition((selectors) => {
      const names = Array.from(document.querySelectorAll(selectors.sidebarArtistSelector))
        .map((element) => String(element.getAttribute('data-sidebar-artist') || '').trim())
        .filter(Boolean);
      return names.length === selectors.expected.length
        && names.every((name, index) => name === selectors.expected[index]);
    }, {
      timeout: options.timeout || 60000,
    }, {
      sidebarArtistSelector: this.navigationPanel.sidebarArtistSelector,
      expected,
    });
  }

  async readActiveSidebarArtistName() {
    const activeLink = this.navigationPanel.activeSidebarLink;
    if (await activeLink.count() !== 1) return '';
    return String(await activeLink.getAttribute('data-sidebar-artist') || '').trim();
  }

  async readSidebarArtistLabelLayout(artistName) {
    return this.navigationPanel.readSidebarArtistLabelLayout(artistName);
  }

  async readSidebarArtistNameCount(artistName) {
    return this.navigationPanel.sidebarArtistByName(artistName).count();
  }

  async readSidebarArtistAlbumCount(artistName) {
    const text = await this.navigationPanel.sidebarArtistCountByName(artistName).textContent();
    return this.parseVisibleCount(text);
  }

  async readSidebarArtistLabel(artistName) {
    const text = await this.navigationPanel.sidebarArtistLabelByName(artistName).textContent();
    return String(text || '').trim();
  }

  async readSidebarArtistLabelCount(artistName) {
    return this.navigationPanel.sidebarArtistLabelsByText(artistName).count();
  }

  async waitForSidebarSelection(expected, options = {}) {
    await this.navigationPanel.waitForPageCondition((selectors) => {
      const activeLinks = Array.from(document.querySelectorAll(selectors.activeSidebarLinkSelector));
      return activeLinks.some((link) => (
        link instanceof HTMLElement
        && (
          String(link.getAttribute(selectors.sidebarArtistAttribute) || '').trim() === selectors.expectedArtist
          || (
            String(link.getAttribute(selectors.sidebarAllArtistsAttribute) || '').trim() === selectors.allArtistsActiveValue
            && String(link.textContent || '').trim().includes(selectors.expectedArtist)
          )
        )
      ));
    }, {
      timeout: options.timeout || 10000,
    }, {
      activeSidebarLinkSelector: this.navigationPanel.activeSidebarLinkSelector,
      allArtistsActiveValue: '1',
      sidebarAllArtistsAttribute: 'data-sidebar-all-artists',
      sidebarArtistAttribute: 'data-sidebar-artist',
      expectedArtist: String(expected || '').trim(),
    });
  }

  async selectSidebarArtistAt(index, options = {}) {
    await this.openArtistTree();
    const artistLocator = this.navigationPanel.sidebarArtists.nth(index);
    const artistName = await artistLocator.getAttribute('data-sidebar-artist');
    if (!artistName) {
      throw new Error(`Expected a visible artist row at index ${index + 1} under All artists.`);
    }
    await artistLocator.click({ noWaitAfter: true, ...options });
    return artistName;
  }

  async selectSidebarArtistByName(artistName, options = {}) {
    await this.openArtistTree();
    await this.scrollToUnmountedSidebarArtist(artistName);
    await this.clickVisibleSidebarArtistByName(artistName, options);
  }

  // The root tree is held a window at a time (0374): a row outside the held window is not mounted until the
  // tree is scrolled to it, as a user scrolls to an artist further down the list.
  async scrollToUnmountedSidebarArtist(artistName) {
    const selectedArtist = String(artistName || '').trim();
    const row = this.navigationPanel.sidebarArtistByName(selectedArtist);
    if (await row.count()) return;
    const rank = await this.readArtistTreeRank(selectedArtist);
    if (rank >= 0) await this.scrollArtistTreeToRank(rank);
    const mounted = await waitForState(row, { state: 'attached', timeout: 30000 }).then(() => true, () => false);
    if (mounted) return;
    const held = await this.navigationPanel.readArtistTreeHeldState();
    throw new Error(`Sidebar artist "${selectedArtist}" (tree rank ${rank}) is not mounted`
      + `${rank >= 0 ? ' after scrolling the tree to it' : ''}: ${JSON.stringify(held)}`);
  }

  async clickVisibleSidebarArtistByName(artistName, options = {}) {
    const selectedArtist = String(artistName || '').trim();
    const artistLocator = this.navigationPanel.sidebarArtistByName(selectedArtist);
    await artistLocator.click({ noWaitAfter: true, ...options });
  }

  async moveSidebarArtistOutsideViewport(artistName, options = {}) {
    await this.openArtistTree();
    const selectedArtist = String(artistName || '').trim();
    const targetArtist = this.navigationPanel.sidebarArtistByName(selectedArtist);
    if (await targetArtist.count() !== 1) {
      throw new Error(`Expected one sidebar row for "${selectedArtist}" before scrolling.`);
    }
    const firstArtist = this.navigationPanel.sidebarArtists.first();
    const lastArtist = this.navigationPanel.sidebarArtists.last();
    const artistCount = await this.navigationPanel.sidebarArtists.count();
    let targetIndex = -1;
    for (let index = 0; index < artistCount; index += 1) {
      const candidateName = String(
        await this.navigationPanel.sidebarArtists.nth(index).getAttribute('data-sidebar-artist')
        || '',
      ).trim();
      if (candidateName === selectedArtist) {
        targetIndex = index;
        break;
      }
    }
    if (targetIndex < 0) {
      throw new Error(`Could not locate sidebar row "${selectedArtist}" within the rendered artist list.`);
    }
    const boundaryArtist = targetIndex >= artistCount / 2
      ? firstArtist
      : lastArtist;
    await boundaryArtist.scrollIntoViewIfNeeded();
    await this.navigationPanel.waitForPageCondition((selectors) => {
      const target = Array.from(
        document.querySelectorAll(selectors.sidebarArtistSelector),
      ).find((element) => (
        String(element.getAttribute('data-sidebar-artist') || '').trim()
        === selectors.selectedArtist
      ));
      const sidebar = document.querySelector(selectors.sidebarScrollContainerSelector);
      const globalPlayer = document.querySelector(selectors.globalPlayerSelector);
      if (
        !(target instanceof HTMLElement)
        || !(sidebar instanceof HTMLElement)
        || !(globalPlayer instanceof HTMLElement)
      ) return false;
      const targetRect = target.getBoundingClientRect();
      const sidebarRect = sidebar.getBoundingClientRect();
      const playerRect = globalPlayer.getBoundingClientRect();
      const visibleTop = sidebarRect.top + selectors.viewportPadding;
      const visibleBottom = Math.min(
        sidebarRect.bottom - selectors.viewportPadding,
        playerRect.top - selectors.viewportPadding,
      );
      return targetRect.bottom <= visibleTop || targetRect.top >= visibleBottom;
    }, {
      timeout: options.timeout || 10000,
    }, {
      globalPlayerSelector: this.navigationPanel.globalPlayerSelector,
      selectedArtist,
      sidebarArtistSelector: this.navigationPanel.sidebarArtistSelector,
      sidebarScrollContainerSelector: this.navigationPanel.sidebarScrollContainerSelector,
      viewportPadding: Number(options.viewportPadding ?? 8),
    });
  }

  async selectMountedFamilyArtistAndObserveTransition(artistName, options = {}) {
    const selectedArtist = String(artistName || '').trim();
    await this.openArtistTree();
    const observation = await this.navigationPanel.startMountedFamilySelectionObservation();
    try {
      await this.selectSidebarArtistByName(selectedArtist, options);
      await this.navigationPanel.waitForMountedFamilySelectionSettled(
        selectedArtist,
        options,
      );
      return await observation.finish();
    } catch (error) {
      const transition = await observation.finish();
      throw new Error(
        `${error.message} Last mounted-family transition: ${JSON.stringify(transition)}`,
        { cause: error },
      );
    }
  }

  async clickAllArtists(options = {}) {
    const {
      expectArtistQueryCleared = false,
      waitTimeout,
      timeout,
      force,
      ...clickOptions
    } = options;
    if (force !== undefined) {
      throw new Error('clickAllArtists does not accept forced clicks; the All Artists link must be interactable through the real UI.');
    }
    await this.openArtistTree();
    await this.navigationPanel.allArtistsLink.scrollIntoViewIfNeeded();
    await this.navigationPanel.allArtistsLink.click({
      noWaitAfter: true,
      ...clickOptions,
    });
    if (!expectArtistQueryCleared) {
      return;
    }
    await this.navigationPanel.waitForPageCondition(() => !window.location.search.includes('artist='), {
      timeout: waitTimeout || timeout || 10000,
    });
  }

  async waitForActiveSelectionInViewport(options = {}) {
    await this.setArtistTreeFolded(false);
    await this.navigationPanel.waitForPageCondition((selectors) => {
      const activeLink = document.querySelector(selectors.activeSidebarLinkSelector);
      const sidebar = document.querySelector(selectors.sidebarScrollContainerSelector);
      const globalPlayer = document.querySelector(selectors.globalPlayerSelector);
      if (
        !(activeLink instanceof HTMLElement)
        || !(sidebar instanceof HTMLElement)
        || !(globalPlayer instanceof HTMLElement)
      ) return false;
      const activeRect = activeLink.getBoundingClientRect();
      const sidebarRect = sidebar.getBoundingClientRect();
      const playerRect = globalPlayer.getBoundingClientRect();
      const visibleBottom = Math.min(
        sidebarRect.bottom - selectors.viewportPadding,
        playerRect.top - selectors.viewportPadding,
      );
      // The tree list itself scrolls (owner 2026-12-06): unscrolled, its first row sits on the list's own top edge,
      // fully shown; once scrolled, a row must clear that edge by the padding.
      const topPadding = sidebar.scrollTop > 0 ? selectors.viewportPadding : 0;
      return activeRect.top >= sidebarRect.top + topPadding
        && activeRect.bottom <= visibleBottom;
    }, {
      timeout: options.timeout || 10000,
    }, {
      activeSidebarLinkSelector: this.navigationPanel.activeSidebarLinkSelector,
      sidebarScrollContainerSelector: this.navigationPanel.sidebarScrollContainerSelector,
      globalPlayerSelector: this.navigationPanel.globalPlayerSelector,
      viewportPadding: Number(options.viewportPadding ?? 8),
    });
  }
}
