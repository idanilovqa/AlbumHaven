export class ArtistFamilyActions {
  constructor(artistFamily) {
    this.artistFamily = artistFamily;
  }

  async waitForVisible(options = {}) {
    await this.artistFamily.waitForPageCondition((selectors) => {
      const toggle = document.querySelector(selectors.toggleSelector);
      const list = document.querySelector(selectors.listSelector);
      return toggle instanceof HTMLElement
        && list instanceof HTMLElement
        && list.childElementCount > 0
        && !list.querySelector(selectors.pendingCoverSelector);
    }, {
      timeout: options.timeout || 30000,
    }, {
      toggleSelector: this.artistFamily.toggleSelector,
      listSelector: this.artistFamily.listSelector,
      pendingCoverSelector: this.artistFamily.pendingCoverSelector,
    });
  }

  async waitForViewReady(expectedArtist, options = {}) {
    const expectedQuery = String(options.queryValue || '').trim();
    await this.artistFamily.waitForPageCondition((expected) => {
      // Optimistic artist selection may still expose the previous artist's family.
      if (typeof state === 'undefined' || !state?.view || state.busy
          || state.ui?.activeViewRequestUrl || state.ui?.pendingViewRequest) {
        return false;
      }
      const view = state.view;
      if (String(view.selected_artist || '').trim() !== expected.artist) {
        return false;
      }
      if (expected.query && String(view.query || '').trim() !== expected.query) {
        return false;
      }
      const primaryGroups = Array.isArray(view.primary_artist_groups) ? view.primary_artist_groups : [];
      const familyGroups = Array.isArray(view.family_artist_groups) ? view.family_artist_groups : [];
      const relatedArtists = Array.isArray(view.related_artists) ? view.related_artists : [];
      return (primaryGroups.length > 0 || familyGroups.length > 0) && relatedArtists.length > 0;
    }, {
      timeout: options.timeout || 120000,
    }, {
      artist: String(expectedArtist || '').trim(),
      query: expectedQuery,
    });
  }

  async expand(options = {}) {
    const expanded = await this.artistFamily.toggle.getAttribute('aria-expanded');
    if (expanded !== 'true') {
      await this.artistFamily.toggle.click({ noWaitAfter: true, ...options });
    }
    await this.artistFamily.waitForPageCondition((selectors) => {
      const toggle = document.querySelector(selectors.toggleSelector);
      return toggle instanceof HTMLElement && toggle.getAttribute('aria-expanded') === 'true';
    }, {
      timeout: options.timeout || 10000,
    }, {
      toggleSelector: this.artistFamily.toggleSelector,
    });
  }

  async readChipTexts() {
    return this.artistFamily.chipLabels.allTextContents();
  }

  async readPanelState() {
    return {
      visible: await this.artistFamily.box.isVisible(),
      chipTexts: (await this.artistFamily.chipLabels.allTextContents())
        .map((text) => String(text || '').trim())
        .filter(Boolean),
    };
  }

  // Records every state the panel renders from the next press until finishPanelStateObservation(). A
  // single read can land after a fast load has already replaced the loading state; the observer sees
  // each rendered state. States before the press (hover, scrolling the row into view) are not recorded.
  async startPanelStateObservation() {
    await this.finishPanelStateObservation();
    this.panelStateObservation = await this.artistFamily.page.evaluateHandle((selectors) => {
      const states = [];
      let pressed = false;
      document.addEventListener('pointerdown', () => { pressed = true; }, { capture: true, once: true });
      const read = () => {
        if (!pressed) return;
        const box = document.querySelector(selectors.boxSelector);
        const rect = box?.getBoundingClientRect();
        const state = {
          visible: Boolean(box && rect.width > 0 && rect.height > 0
            && getComputedStyle(box).visibility !== 'hidden'),
          chipTexts: Array.from(document.querySelectorAll(selectors.chipLabelSelector))
            .map((label) => String(label.textContent || '').trim())
            .filter(Boolean),
        };
        if (JSON.stringify(states.at(-1)) !== JSON.stringify(state)) states.push(state);
      };
      const observer = new MutationObserver(read);
      observer.observe(document.body, { attributes: true, characterData: true, childList: true, subtree: true });
      return { states, read, observer };
    }, {
      boxSelector: this.artistFamily.boxSelector,
      chipLabelSelector: `${this.artistFamily.chipSelector} ${this.artistFamily.chipLabelSelector}`,
    });
  }

  async recordPanelState() {
    // parity-check: allow-read-only-measurement-evaluate -- record the panel's current state without changing it
    await this.panelStateObservation.evaluate((observation) => observation.read());
  }

  async finishPanelStateObservation() {
    if (!this.panelStateObservation) return [];
    // parity-check: allow-read-only-measurement-evaluate -- end the read-only MutationObserver capture
    const states = await this.panelStateObservation.evaluate((observation) => {
      observation.observer.disconnect();
      observation.read();
      return observation.states;
    });
    await this.panelStateObservation.dispose();
    this.panelStateObservation = null;
    return states;
  }

  async waitForHidden(options = {}) {
    await this.artistFamily.box.waitFor({
      state: 'hidden',
      timeout: options.timeout || 30000,
    });
  }

  async clickPrimaryChip(options = {}) {
    await this.expand(options);
    await this.artistFamily.primaryChip.click({ noWaitAfter: true, ...options });
  }

  async clickChipByName(name, options = {}) {
    await this.expand(options);
    await this.artistFamily.chipByName(name).click({ noWaitAfter: true, ...options });
  }

  async readChipCountByName(name, options = {}) {
    await this.expand(options);
    return Number.parseInt(String(await this.artistFamily.chipCountByName(name).textContent() || '0'), 10);
  }

  async readPanelStructure() {
    const [headerBox, combineBox, panelBox, toggleBox] = await Promise.all([
      this.artistFamily.header.boundingBox(),
      this.artistFamily.combineRow.boundingBox(),
      this.artistFamily.box.boundingBox(),
      this.artistFamily.toggle.boundingBox(),
    ]);
    const envelope = await this.artistFamily.readPanelStructure();
    return {
      headerBox,
      combineBox,
      panelBox,
      toggleBox,
      total: String(await this.artistFamily.total.textContent() || '').trim(),
      primaryDraggable: await this.artistFamily.primaryChip.getAttribute('draggable'),
      ...envelope,
    };
  }

  async readChipHoverState(name) {
    const chip = this.artistFamily.chipByName(name);
    await this.artistFamily.header.hover();
    await this.artistFamily.page.waitForTimeout(200);
    const before = await this.artistFamily.readChipInteractionState(chip);
    await chip.hover();
    await this.artistFamily.page.waitForTimeout(200);
    const after = await this.artistFamily.readChipInteractionState(chip);
    await this.artistFamily.header.hover();
    return { before, after };
  }

  async readCombineHoverState() {
    const control = this.artistFamily.combineSwitch;
    await this.artistFamily.header.hover();
    await this.artistFamily.page.waitForTimeout(200);
    const before = await this.artistFamily.readCombineInteractionState();
    await control.hover();
    await this.artistFamily.page.waitForTimeout(200);
    const after = await this.artistFamily.readCombineInteractionState();
    await this.artistFamily.header.hover();
    return { before, after };
  }

  async dragAcrossChips(sourceName, targetName) {
    await this.expand();
    const source = await this.artistFamily.chipByName(sourceName).boundingBox();
    const target = await this.artistFamily.chipByName(targetName).boundingBox();
    if (!source || !target) throw new Error('Both family chips must be visible before dragging.');
    const page = this.artistFamily.page;
    await page.mouse.move(source.x + source.width / 2, source.y + source.height / 2);
    await page.mouse.down();
    try {
      await page.mouse.move(target.x + target.width / 2, target.y + target.height / 2, { steps: 24 });
    } finally {
      await page.mouse.up();
    }
  }

  async selectOnlyChipByName(name, options = {}) {
    await this.expand(options);
    await this.artistFamily.chipByName(name).waitFor({
      state: 'visible', timeout: options.timeout || 30000,
    });
    const labels = (await this.readChipTexts())
      .map((text) => String(text || '').trim())
      .filter(Boolean);
    if (!labels.includes(name)) {
      throw new Error(`Artist Family does not contain ${JSON.stringify(name)}.`);
    }
    for (const label of labels) {
      if (label === name) continue;
      const chip = this.artistFamily.chipByName(label);
      if (String(await chip.getAttribute('class') || '').split(/\s+/).includes('is-active')) {
        await chip.click({ noWaitAfter: true, ...options });
        await this.waitForChipActive(label, false, options);
      }
    }
    const target = this.artistFamily.chipByName(name);
    if (!String(await target.getAttribute('class') || '').split(/\s+/).includes('is-active')) {
      await target.click({ noWaitAfter: true, ...options });
    }
    await this.waitForChipActive(name, true, options);
  }

  // Diagnostic (ALBUM-DETAILS-021): every write to the Gallery's family selection and every change of the
  // panel's pressed chips, in order, so a failure says which path brought back an earlier selection.
  async startFamilySelectionRecorder(excludedAlbum = '') {
    return this.artistFamily.page.evaluateHandle((selectors) => {
      const records = [];
      const stack = () => String(new Error().stack || '').split('\n').slice(3, 9).map(line => line.trim()).join(' < ');
      const push = (kind, main) => records.push({ at: Date.now(), kind, artist: String(state.view?.selected_artist || ''),
        familyArtists: Array.isArray(main?.familyArtists) ? main.familyArtists.slice() : null,
        explicit: main?.familySelectionExplicit === true, stack: stack() });
      const watch = (main) => {
        if (!main || typeof main !== 'object' || Object.hasOwn(main, '__familyRecorder')) return main;
        let artists = main.familyArtists;
        Object.defineProperty(main, '__familyRecorder', { value: true });
        Object.defineProperty(main, 'familyArtists', { configurable: true, enumerable: true, get: () => artists,
          set: (value) => { artists = value; push('familyArtists', main); } });
        return main;
      };
      const gallery = state.gallery;
      let current = watch(gallery.mainState);
      Object.defineProperty(gallery, 'mainState', { configurable: true, enumerable: true, get: () => current,
        set: (value) => { current = watch(value); push('mainState', value); } });
      push('start', current);
      const summarizeGroups = groups => (Array.isArray(groups) ? groups.map((group) => {
        const albums = Array.isArray(group?.albums) ? group.albums : [];
        return `${String(group?.artist || group?.display_artist || group?.name || '?')}:${albums.length}`
          + (selectors.excludedAlbum && JSON.stringify(albums).includes(selectors.excludedAlbum) ? '+excluded' : '');
      }) : null);
      let view = state.view;
      Object.defineProperty(state, 'view', { configurable: true, enumerable: true, get: () => view,
        set: (value) => {
          view = value;
          records.push({ at: Date.now(), kind: 'view', artist: String(value?.selected_artist || ''),
            query: String(value?.query || ''), primary: summarizeGroups(value?.primary_artist_groups),
            family: summarizeGroups(value?.family_artist_groups), all: summarizeGroups(value?.artist_groups),
            relatedFilter: value?.related_filter_artists || null, stack: stack() });
        } });
      const originalFetch = window.fetch;
      window.fetch = function recordedFetch(input, ...rest) {
        const url = String(input?.url || input || '');
        const started = Date.now();
        const result = originalFetch.call(this, input, ...rest);
        result.then(
          response => records.push({ at: Date.now(), kind: 'fetch', url, started, status: response.status }),
          error => records.push({ at: Date.now(), kind: 'fetch', url, started, error: String(error?.name || error) }),
        );
        return result;
      };
      const scroller = document.getElementById('albums-scroll');
      const scrollMetrics = () => ({ top: Math.round(scroller?.scrollTop || 0), height: scroller?.scrollHeight || 0,
        client: scroller?.clientHeight || 0 });
      let lastScroll = '';
      const onScroll = () => {
        const metrics = scrollMetrics();
        const key = JSON.stringify(metrics);
        if (key === lastScroll) return;
        lastScroll = key;
        records.push({ at: Date.now(), kind: 'scroll', ...metrics });
      };
      scroller?.addEventListener('scroll', onScroll, { passive: true });
      const originalSetGroups = virtualGrid.setGroups;
      virtualGrid.setGroups = function recordedSetGroups(primaryGroups, familyGroups, fallbackGroups, options, ...rest) {
        const before = scrollMetrics();
        const result = originalSetGroups.call(this, primaryGroups, familyGroups, fallbackGroups, options, ...rest);
        records.push({ at: Date.now(), kind: 'setGroups', primary: summarizeGroups(primaryGroups),
          family: summarizeGroups(familyGroups), fallback: summarizeGroups(fallbackGroups),
          options: Object.fromEntries(Object.entries(options || {}).filter(([, value]) => typeof value !== 'object'
            && typeof value !== 'function')),
          before, after: scrollMetrics(), stack: stack() });
        return result;
      };
      const restore = () => {
        window.fetch = originalFetch;
        virtualGrid.setGroups = originalSetGroups;
        scroller?.removeEventListener('scroll', onScroll);
        Object.defineProperty(state, 'view', { configurable: true, enumerable: true, writable: true, value: view });
        Object.defineProperty(gallery, 'mainState', { configurable: true, enumerable: true, writable: true, value: current });
      };
      const header = () => String(document.querySelector('[aria-label="Gallery controls"]')?.textContent || '')
        .replace(/\s+/g, ' ').trim();
      let lastHeader = '';
      const pressed = () => Array.from(document.querySelectorAll(selectors.chipSelector))
        .filter(chip => chip.classList.contains('is-active'))
        .map(chip => (chip.querySelector(selectors.chipLabelSelector)?.textContent || '').trim());
      let lastPressed = '';
      const observer = new MutationObserver(() => {
        const headerText = header();
        if (headerText !== lastHeader) {
          lastHeader = headerText;
          records.push({ at: Date.now(), kind: 'header', text: headerText, ...scrollMetrics() });
        }
        const now = JSON.stringify(pressed());
        if (now === lastPressed) return;
        lastPressed = now;
        records.push({ at: Date.now(), kind: 'chips', pressed: JSON.parse(now), galleryReplaced: state.gallery !== gallery });
      });
      observer.observe(document.body, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['class'] });
      return { records, observer, restore };
    }, { chipSelector: this.artistFamily.chipSelector, chipLabelSelector: this.artistFamily.chipLabelSelector, excludedAlbum });
  }

  async expectInterviewAlbumExcludedFromFamily(options) {
    const recorder = await this.startFamilySelectionRecorder(options.excludedAlbum);
    this.familyRecorder = recorder;
    try {
      await this.expectInterviewAlbumExcludedFromFamilyNow(options);
      const records = await recorder.evaluate(({ records }) => records);
      console.log(`[a021-diagnostic] Family selection writes (passed): ${JSON.stringify(records)}`);
    } catch (error) {
      const records = await recorder.evaluate(({ records }) => records).catch(() => []);
      error.message = `${error.message}\nFamily selection writes: ${JSON.stringify(records)}`;
      throw error;
    } finally {
      await recorder.evaluate(({ observer, restore }) => { observer.disconnect(); restore(); }).catch(() => {});
      this.familyRecorder = null;
      await recorder.dispose().catch(() => {});
    }
  }

  async expectInterviewAlbumExcludedFromFamilyNow({ primaryArtist, excludedArtist, excludedAlbum,
    controls, query = '', galleryActions, navigationPanelActions, searchToolbarActions }) {
    await navigationPanelActions.selectSidebarArtistByName(primaryArtist);
    await navigationPanelActions.waitForSidebarSelection(primaryArtist);
    await searchToolbarActions.waitForQuery(query);
    await this.waitForViewReady(primaryArtist, { queryValue: query });
    await this.selectAllChips();
    await this.familyRecorder?.evaluate(({ records }) => records.push({ at: Date.now(), kind: 'test', step: 'scroll to controls' }));
    for (const [artist, album] of controls) {
      await galleryActions.scrollToAlbumUnderHeading(artist, album);
      await galleryActions.waitForAlbumVisibleUnderHeading(artist, album);
    }
    await galleryActions.expectAlbumAbsentFromSettledGallery({
      artist: excludedArtist, album: excludedAlbum, query,
    });
  }

  async selectMemberAndVerifyAlbumScope({ primaryArtist, memberArtist, ownedAlbum, excludedAlbum,
    query = '', galleryActions, navigationPanelActions }) {
    await navigationPanelActions.selectSidebarArtistByName(primaryArtist);
    await navigationPanelActions.waitForSidebarSelection(primaryArtist);
    await this.waitForViewReady(primaryArtist, { queryValue: query });
    await this.selectOnlyChipByName(memberArtist);
    await galleryActions.waitForAlbumVisibleUnderHeading(memberArtist, ownedAlbum);
    await galleryActions.expectAlbumAbsentFromSettledGallery({ artist: memberArtist, album: excludedAlbum, query });
  }

  async waitForAllChipsActive(expectedNames, options = {}) {
    await this.artistFamily.waitForPageCondition((expected) => {
      const chips = Array.from(document.querySelectorAll(expected.chipSelector));
      const activeNames = new Set(chips
        .filter((chip) => chip.classList.contains('is-active'))
        .map((chip) => (chip.querySelector(expected.chipLabelSelector)?.textContent || '').trim()));
      return expected.names.every((name) => activeNames.has(name));
    }, {
      timeout: options.timeout || 30000,
    }, {
      chipSelector: this.artistFamily.chipSelector,
      chipLabelSelector: this.artistFamily.chipLabelSelector,
      names: expectedNames.map((name) => String(name || '').trim()).filter(Boolean),
    });
  }

  async selectAllChips(options = {}) {
    await this.expand(options);
    const labels = (await this.readChipTexts()).map((text) => String(text || '').trim()).filter(Boolean);
    for (const label of labels) {
      const chip = this.artistFamily.chipByName(label);
      if (!String(await chip.getAttribute('class') || '').split(/\s+/).includes('is-active')) {
        await chip.click({ noWaitAfter: true, ...options });
        await this.waitForChipActive(label, true, options);
      }
    }
    await this.waitForAllChipsActive(labels, options);
  }

  async waitForPrimaryChipActive(expectedText, options = {}) {
    await this.artistFamily.waitForPageCondition((selectors) => {
      const chip = document.querySelector(selectors.primaryChipSelector);
      if (!(chip instanceof HTMLElement)) return false;
      return chip.classList.contains('is-primary')
        && (chip.querySelector(selectors.chipLabelSelector)?.textContent || '').trim() === selectors.expectedText;
    }, {
      timeout: options.timeout || 30000,
    }, {
      primaryChipSelector: this.artistFamily.primaryChipSelector,
      chipLabelSelector: this.artistFamily.chipLabelSelector,
      expectedText,
    });
  }

  async waitForChipActive(name, active = true, options = {}) {
    await this.artistFamily.waitForPageCondition((selectors) => {
      const chip = Array.from(document.querySelectorAll(selectors.chipSelector)).find((element) => (
        (element.querySelector(selectors.chipLabelSelector)?.textContent || '').trim() === selectors.expectedText
      ));
      if (!(chip instanceof HTMLElement)) return false;
      return chip.classList.contains('is-active') === selectors.active;
    }, {
      timeout: options.timeout || 30000,
    }, {
      chipSelector: this.artistFamily.chipSelector,
      chipLabelSelector: this.artistFamily.chipLabelSelector,
      expectedText: name,
      active: Boolean(active),
    });
  }

  async waitForPrimaryAndRelatedFilterActive(relatedArtist, options = {}) {
    await this.artistFamily.waitForPageCondition((expectedArtist) => {
      if (typeof state === 'undefined') return false;
      const galleryState = state.gallery?.mainState;
      return galleryState?.familySelectionExplicit === true
        && Array.isArray(galleryState.familyArtists)
        && galleryState.familyArtists.includes(expectedArtist);
    }, {
      timeout: options.timeout || 60000,
    }, String(relatedArtist || '').trim());
  }
}
