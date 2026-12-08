import { expect } from '@playwright/test';

export class NavigationPanelActions {
  constructor(navigationPanel) {
    this.navigationPanel = navigationPanel;
  }

  async openArtistTree() {
    const mobileButton = this.navigationPanel.mobileArtistTreeButton;
    if (await mobileButton.isVisible()) {
      if (await mobileButton.getAttribute('aria-expanded') !== 'true') await mobileButton.click();
      await expect(this.navigationPanel.artistRail).toHaveAttribute('aria-hidden', 'false');
      return;
    }
    await this.showArtistsTree();
  }

  async setArtistTreeFolded(folded) {
    const expectedFolded = Boolean(folded);
    const current = await this.navigationPanel.readArtistTreeFoldState();
    if (current.folded !== expectedFolded) {
      const control = expectedFolded
        ? this.navigationPanel.artistTreeFoldButton
        : this.navigationPanel.artistTreeNavigationButton;
      await control.click();
    }
    await expect.poll(
      async () => this.navigationPanel.readArtistTreeFoldState(),
      { timeout: 5000 },
    ).toMatchObject({ folded: expectedFolded, transitioning: false });
    return this.navigationPanel.readArtistTreeFoldState();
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

  // Shows the Artists tree as a user would: a folded panel unfolds onto it from its Artist Tree button; an unfolded
  // panel switches to it on the view rail, brought back first when it has hidden itself.
  async showArtistsTree() {
    const panel = this.navigationPanel;
    if ((await panel.readArtistTreeFoldState()).folded) {
      await this.setArtistTreeFolded(false);
    } else if ((await panel.sidebarList.getAttribute('data-navigation-tree')) !== 'artists') {
      // Pointing at the edge can already bring the view rail back over it; the rail's button is then the target.
      await expect(async () => {
        if (await panel.artistsViewButton.isVisible()) return;
        await panel.libraryViewsEdge.click({ timeout: 2000 });
        await expect(panel.artistsViewButton).toBeVisible({ timeout: 2000 });
      }).toPass({ timeout: 10000 });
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

  // Owner 2026-12-08: All artists shows no number. The tree's artist total is the rows it holds (a virtualized
  // tree scrolls through its whole source); the library total is the artist count in the All artists Gallery
  // header ("N artists · M albums").
  async readTreeArtistTotal() {
    // parity-check: allow-read-only-measurement-evaluate -- one atomic read of the rendered tree and its virtual source
    return this.navigationPanel.sidebarArtists.evaluateAll((elements, sidebarListSelector) => {
      const sidebarList = document.querySelector(sidebarListSelector);
      if (sidebarList?.getAttribute('data-sidebar-virtualized') === 'true') {
        return Array.isArray(sidebarList.albumHavenSidebarArtistsSource) ? sidebarList.albumHavenSidebarArtistsSource.length : 0;
      }
      return elements.length;
    }, this.navigationPanel.sidebarListSelector);
  }

  // The artist count of the All artists Gallery header, or null while it shows no artist count.
  async readLibraryArtistTotal() {
    const summary = await this.navigationPanel.page.locator(this.navigationPanel.libraryArtistTotalSelector).first().textContent();
    const match = String(summary || '').match(/(\d+)\s+artists?\b/u);
    return match ? Number(match[1]) : null;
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

  async waitForTreeArtistTotalGreaterThan(previousCount, options = {}) {
    await this.navigationPanel.waitForPageCondition((selectors) => {
      const sidebarList = document.querySelector(selectors.sidebarListSelector);
      const treeTotal = sidebarList?.getAttribute('data-sidebar-virtualized') === 'true'
        ? (Array.isArray(sidebarList.albumHavenSidebarArtistsSource) ? sidebarList.albumHavenSidebarArtistsSource.length : 0)
        : document.querySelectorAll(selectors.sidebarArtistSelector).length;
      return treeTotal > selectors.previousCount;
    }, {
      timeout: options.timeout || 30000,
    }, {
      sidebarArtistSelector: this.navigationPanel.sidebarArtistSelector,
      sidebarListSelector: this.navigationPanel.sidebarListSelector,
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
      const summary = String(document.querySelector(selectors.libraryArtistTotalSelector)?.textContent || '');
      const summaryMatch = summary.match(/(\d+)\s+artists?\b/u);
      if (!summaryMatch) return false;
      const libraryTotal = Number(summaryMatch[1]);
      const sidebarList = document.querySelector(selectors.sidebarListSelector);
      if (
        sidebarList instanceof HTMLElement
        && sidebarList.getAttribute('data-sidebar-virtualized') === 'true'
      ) {
        const runtimeSidebarCount = Array.isArray(sidebarList.albumHavenSidebarArtistsSource)
          ? sidebarList.albumHavenSidebarArtistsSource.length
          : 0;
        return sidebarArtists > 0
          && runtimeSidebarCount > 0
          && libraryTotal === runtimeSidebarCount;
      }
      return libraryTotal === sidebarArtists;
    }, {
      timeout: options.timeout || 60000,
    }, {
      sidebarArtistSelector: this.navigationPanel.sidebarArtistSelector,
      sidebarListSelector: this.navigationPanel.sidebarListSelector,
      libraryArtistTotalSelector: this.navigationPanel.libraryArtistTotalSelector,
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
        ? (Array.isArray(sidebarList.albumHavenSidebarArtistsSource) ? sidebarList.albumHavenSidebarArtistsSource.length : 0)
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

  // The tree holds every artist the All artists Gallery header counts.
  async waitForSidebarMatchesLibraryArtistTotal(options = {}) {
    await this.navigationPanel.waitForPageCondition((selectors) => {
      const mountedArtists = document.querySelectorAll(selectors.sidebarArtistSelector).length;
      if (!mountedArtists) return false;
      const sidebarList = document.querySelector(selectors.sidebarListSelector);
      const virtualized = sidebarList?.getAttribute('data-sidebar-virtualized') === 'true';
      const sidebarArtists = virtualized
        ? (Array.isArray(sidebarList.albumHavenSidebarArtistsSource) ? sidebarList.albumHavenSidebarArtistsSource.length : 0)
        : mountedArtists;
      if (!(sidebarArtists > selectors.minimumSidebarCount)) return false;
      const summary = String(document.querySelector(selectors.libraryArtistTotalSelector)?.textContent || '');
      const summaryMatch = summary.match(/(\d+)\s+artists?\b/u);
      return Boolean(summaryMatch) && Number(summaryMatch[1]) === sidebarArtists;
    }, {
      timeout: options.timeout || 60000,
    }, {
      sidebarArtistSelector: this.navigationPanel.sidebarArtistSelector,
      sidebarListSelector: this.navigationPanel.sidebarListSelector,
      libraryArtistTotalSelector: this.navigationPanel.libraryArtistTotalSelector,
      minimumSidebarCount: Number(options.minimumSidebarCount || 100),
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
    return this.navigationPanel.sidebarArtists.evaluateAll((elements, sidebarListSelector) => {
      const sidebarList = document.querySelector(sidebarListSelector);
      if (sidebarList?.getAttribute('data-sidebar-virtualized') === 'true') {
        const source = sidebarList.albumHavenSidebarArtistsSource;
        return Array.isArray(source)
          ? source.map(item => String(item?.artist || '').trim()).filter(Boolean)
          : [];
      }
      return elements.map(element => String(element.getAttribute('data-sidebar-artist') || '').trim()).filter(Boolean);
    }, this.navigationPanel.sidebarListSelector);
  }

  async readRuntimeSidebarArtistNames() {
    return this.navigationPanel.readRuntimeSidebarArtistNames();
  }

  async waitForRuntimeSidebarArtistNames(expectedNames, options = {}) {
    const expected = Array.isArray(expectedNames)
      ? expectedNames.map((name) => String(name || '').trim()).filter(Boolean)
      : [];
    await this.navigationPanel.waitForPageCondition((expectedArtists) => {
      const names = Array.isArray(state?.view?.artists_sidebar)
        ? state.view.artists_sidebar
          .map((item) => String(item?.artist_display || item?.artist || '').trim())
          .filter(Boolean)
        : [];
      return names.length === expectedArtists.length
        && names.every((name, index) => name === expectedArtists[index]);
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
    await this.clickVisibleSidebarArtistByName(artistName, options);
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
