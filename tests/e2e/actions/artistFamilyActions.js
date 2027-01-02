import { expect } from '../helpers/clockExpect.js';
import { waitForState } from '../helpers/clockScope.js';
import { stopPageRecorder } from '../helpers/frameStateRecorder.js';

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
    // parity-check: allow-read-only-measurement-evaluate -- records the distinct states of the artist-family panel (shown, chip texts) after the first press; listens only
    this.panelStateObservation = await this.artistFamily.page.evaluateHandle((selectors) => {
      const states = [];
      let pressed = false;
      const onPress = () => { pressed = true; };
      document.addEventListener('pointerdown', onPress, { capture: true, once: true });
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
      const stop = () => {
        observer.disconnect();
        document.removeEventListener('pointerdown', onPress, { capture: true });
      };
      return { states, read, stop };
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
      observation.stop();
      observation.read();
      return observation.states;
    });
    await this.panelStateObservation.dispose();
    this.panelStateObservation = null;
    return states;
  }

  // Ends the recorder when the test never reached finishPanelStateObservation(); call it in a finally.
  async stopPanelStateObservation() {
    const observation = this.panelStateObservation;
    this.panelStateObservation = null;
    await stopPageRecorder(observation);
  }

  async waitForHidden(options = {}) {
    await waitForState(this.artistFamily.box, {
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

  // A switch row never fills: not at rest, under the pointer or pressed. Each press is let go over the header, so it
  // changes no choice.
  async expectSwitchRowsWithoutFill() {
    const { header, page, switches } = this.artistFamily;
    await expect(switches).toHaveCount(2);
    for (const control of await switches.all()) {
      const read = async () => {
        await page.waitForTimeout(200);
        return this.artistFamily.readSwitchRowPaint(control);
      };
      await header.hover();
      const before = await read();
      const plain = { backgroundColor: 'rgba(0, 0, 0, 0)', backgroundImage: 'none', checked: before.checked };
      expect(before).toEqual({ ...plain, hovered: false, pressed: false });
      await control.hover();
      expect(await read()).toEqual({ ...plain, hovered: true, pressed: false });
      await page.mouse.down();
      expect(await read()).toEqual({ ...plain, hovered: true, pressed: true });
      await header.hover();
      await page.mouse.up();
      expect(await read()).toEqual(before);
    }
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
    await waitForState(this.artistFamily.chipByName(name), {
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

  async expectInterviewAlbumExcludedFromFamily({ primaryArtist, excludedArtist, excludedAlbum,
    controls, query = '', galleryActions, navigationPanelActions, searchToolbarActions }) {
    const placement = await galleryActions.startPaintedPlacementRecorder();
    await navigationPanelActions.selectSidebarArtistByName(primaryArtist);
    await navigationPanelActions.waitForSidebarSelection(primaryArtist);
    await searchToolbarActions.waitForQuery(query);
    await this.waitForViewReady(primaryArtist, { queryValue: query });
    await galleryActions.expectSelectedGalleryFirstPaintedAtTop(placement, primaryArtist);
    await this.selectAllChips();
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
