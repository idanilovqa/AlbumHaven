import { stopPageRecorder } from '../helpers/frameStateRecorder.js';
import { BasePage } from './basePage.js';

export class CoverLookup extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.modal = page.locator(this.modalSelector);
    this.mobilePage = page.locator('#cover-lookup-modal.is-mobile-page');
    this.mobileSheet = page.locator('#cover-lookup-modal.is-mobile-sheet');
    this.mobileBackButton = page.locator('#mobile-back-button');
    this.splitReleaseChooser = page.getByRole('dialog', { name: 'Choose the current release' });
    this.splitReleaseChoices = this.splitReleaseChooser.locator('[data-cover-lookup-split-release]');
    this.splitReleaseOpenButton = this.splitReleaseChooser.getByRole('button', { name: 'Open Cover Look Up', exact: true });
    this.modalDialog = page.locator(this.modalDialogSelector);
    this.modalHeader = this.modal.locator('.cover-lookup-modal-header');
    this.modalDialog = this.modal.locator('.cover-lookup-modal-dialog');
    this.modalBody = page.locator(this.modalBodySelector);
    this.modalSubtitle = page.locator(this.modalSubtitleSelector);
    this.albumDetailsLink = this.modalSubtitle.locator("[data-open-cover-lookup-album-details]");
    // A split notification asks for its current release in the shared app-form dialog (NavigationTree wide items).
    this.splitChoiceDialog = this.page.locator('#app-form-modal');
    this.currentReleaseChoices = this.splitChoiceDialog.locator('[data-cover-lookup-split-release]');
    this.openChosenReleaseButton = this.splitChoiceDialog.getByRole('button', { name: 'Open Cover Look Up', exact: true });
    this.modalStatus = page.locator(this.modalStatusSelector);
    this.modalStatusTitle = this.modalStatus.locator('.on-page-alert__title');
    this.modalStatusMessage = this.modalStatus.locator('.on-page-alert__message');
    this.modalActions = page.locator(this.modalActionsSelector);
    this.findBetterButton = page.locator(this.findBetterButtonSelector);
    this.saveRemoteButton = page.locator(this.saveRemoteButtonSelector);
    this.cancelButton = this.modal.getByRole('button', { name: 'Cancel', exact: true });
    this.manualUrlInput = page.locator(this.manualUrlInputSelector);
    this.manualExtractButton = page.locator(this.manualExtractButtonSelector);
    this.manualStatus = this.modal.locator('.cover-lookup-manual-status');
    this.addImageButton = this.modal.getByRole('button', { name: 'Add image', exact: true });
    this.manualDropZone = this.modal.locator('[data-cover-lookup-drop-zone]');
    this.pendingAttachments = this.modal.locator('[data-cover-lookup-pending-attachment]');
    this.stagedCoverCards = this.modal.locator('[data-select-pasted-cover]');
    this.selectedCoverCards = this.modal.locator('.cover-lookup-art-card.is-active');
    this.searchProgress = this.modalBody.locator('.cover-lookup-search-progress');
    this.searchChips = this.modalBody.locator('.cover-lookup-search-chip');
    this.sectionTitles = this.modalBody.locator('.cover-lookup-section-title');
    this.subsectionTitles = this.modalBody.locator('.cover-lookup-subsection-title');
    this.otherArtGallery = this.subsectionTitles.filter({ hasText: 'Other art' }).locator(
      'xpath=following-sibling::div[contains(concat(" ", normalize-space(@class), " "), " cover-lookup-gallery ")][1]',
    );
    this.otherArtItems = this.otherArtGallery.locator('[data-cover-lookup-item-key]');
    this.otherArtLocalItems = this.otherArtGallery.locator('[data-cover-lookup-item-key^="local:"]');
    this.localCoverCards = this.modalBody.locator('[data-select-local-cover]');
    this.localCoverDeleteButtons = this.localCoverCards.locator('[data-delete-local-cover]');
    this.localEmptyState = this.modalBody.locator('.cover-lookup-empty', { hasText: 'No local cover art found' });
    this.localSectionCoverCards = this.modalBody
      .locator('.cover-lookup-section')
      .filter({ has: this.page.getByRole('heading', { name: /^LOCAL(?: · \d+ images?)?$/ }) })
      .locator(':scope > .cover-lookup-gallery')
      .first()
      .locator('[data-select-local-cover]');
    this.deleteConfirm = page.locator('#cover-lookup-delete-confirm-modal');
    this.deleteConfirmDialog = this.deleteConfirm.getByRole('dialog');
    this.deleteConfirmButton = this.deleteConfirm.getByRole('button', { name: 'Delete', exact: true });
    this.deleteFailureAlerts = page.locator('.toast, [role="alert"]').filter({ hasText: /delete|failed/i });
    this.errorToasts = page.locator('#toast-layer .toast.is-error');
    this.musicBrainzAlbumLookupToast = page.locator('#toast-layer .toast')
      .filter({ hasText: 'Searching MusicBrainz for the album. The result appears in notifications.' });
    this.activeLocalCoverCard = this.modalBody
      .locator('[data-select-local-cover][data-cover-lookup-local-active]')
      .first();
    this.inactiveLocalCoverCards = this.modalBody
      .locator('[data-select-local-cover]:not([data-cover-lookup-local-active])');
    this.remoteCoverCards = this.modalBody.locator('[data-select-remote-cover]');
    this.suggestedCoverCards = this.modalBody.locator('.is-suggested');
    this.firstRemoteCoverCard = this.remoteCoverCards.first();
    this.savedRemoteCoverCards = this.modalBody.locator('[data-cover-lookup-saved-remote]');
    this.savedRemoteCoverCard = this.savedRemoteCoverCards.first();
    this.openLightboxButtons = this.modalBody.locator('[data-cover-lookup-open-lightbox]');
    this.lightboxImage = page.locator(this.lightboxImageSelector);
    this.activeLocalCoverImage = this.modalBody
      .locator('[data-cover-lookup-local-active] .cover-lookup-art-preview-image')
      .first();
    this.firstRemoteMatchImage = this.modalBody
      .locator('[data-select-remote-cover] .cover-lookup-art-preview-image')
      .first();
    this.closeModalButton = page.locator(this.closeModalButtonSelector).first();
    this.drawerButton = page.locator(this.drawerButtonSelector);
    this.drawer = page.locator(this.drawerSelector);
    this.drawerTitle = this.drawer.locator('.cover-lookup-drawer-title');
    this.drawerBadge = page.locator(this.drawerBadgeSelector);
    this.drawerBody = page.locator(this.drawerBodySelector);
    this.taskOpenButtons = this.drawer.locator(this.taskOpenButtonWithinCardSelector);
    this.drawerCloseButton = page.locator(this.drawerCloseButtonSelector);
    this.drawerClearCompletedButton = page.locator(this.drawerClearCompletedButtonSelector);
    this.drawerEmptyState = page.locator(this.drawerEmptyStateSelector);
    this.notificationClearedToast = page
      .locator(this.toastSelector)
      .filter({ hasText: 'Notification cleared.' });
    this.searchAlreadyFinishedToast = page
      .locator(this.toastSelector)
      .filter({ hasText: 'This search had already finished.' });
    this.toolbarRight = page.locator(this.toolbarRightSelector);
  }

  /** Frame-recorder probes for the phone Cover Look Up bottom sheet: the sliding dialog and its backdrop overlay. */
  get mobileSheetProbes() {
    return {
      sheet: { selector: '#cover-lookup-modal > .cover-lookup-modal-dialog', animations: true, rect: true },
      overlay: { selector: '#cover-lookup-modal', attributes: ['class'], animations: true },
    };
  }

  get modalSelector() {
    return '#cover-lookup-modal';
  }

  get modalSubtitleSelector() {
    return '#cover-lookup-modal-subtitle';
  }

  get modalDialogSelector() {
    return '#cover-lookup-modal .cover-lookup-modal-dialog';
  }

  get modalBodySelector() {
    return '#cover-lookup-modal-body';
  }

  get modalStatusSelector() {
    return '#cover-lookup-modal-status';
  }

  get modalActionsSelector() {
    return '#cover-lookup-modal .cover-lookup-modal-actions';
  }

  get findBetterButtonSelector() {
    return '#cover-lookup-find-better-button';
  }

  get saveRemoteButtonSelector() {
    return '#cover-lookup-save-remote-button';
  }

  get manualUrlInputSelector() {
    return '#cover-lookup-pasted-urls';
  }

  providerGallery(providerGroup) {
    return this.modalBody.locator(
      `[data-cover-lookup-provider-group="${String(providerGroup || '').trim()}"]`,
    );
  }

  providerRemoteCoverCards(providerGroup) {
    return this.providerGallery(providerGroup).locator('[data-select-remote-cover]');
  }

  providerOtherArtCards(providerGroup) {
    return this.providerGallery(providerGroup).locator('[data-cover-lookup-other-remote-art]');
  }

  get manualExtractButtonSelector() {
    return '[data-add-cover-lookup-remote="1"]';
  }

  get initialGalleryLoadingSelector() {
    return '#cover-lookup-modal-body .cover-lookup-gallery-resolving, #cover-lookup-modal-body [data-cover-lookup-loading-section]:not([data-cover-lookup-loading-section="pasted"])';
  }

  get closeModalButtonSelector() {
    return '#cover-lookup-modal [data-close-cover-lookup-modal="1"]';
  }

  get drawerButtonSelector() {
    return '#cover-lookup-drawer-button';
  }

  get drawerSelector() {
    return '#cover-lookup-drawer';
  }

  get drawerBadgeSelector() {
    return '#cover-lookup-drawer-badge';
  }

  get drawerBodySelector() {
    return '#cover-lookup-drawer-body';
  }

  get drawerCloseButtonSelector() {
    return '[data-close-cover-lookup-drawer="1"]';
  }

  async notificationActionDimensions() {
    const dimensions = [];
    for (const button of [this.drawerClearCompletedButton, this.drawerCloseButton]) {
      // parity-check: allow-read-only-measurement-evaluate -- compare the shared notification action hit targets and glyph boxes.
      dimensions.push(await button.evaluate(node => {
        const box = node.getBoundingClientRect(), glyph = node.querySelector('svg').getBoundingClientRect();
        return { width: box.width, height: box.height, glyphWidth: glyph.width, glyphHeight: glyph.height };
      }));
    }
    return dimensions;
  }

  get drawerClearCompletedButtonSelector() {
    return '#cover-lookup-drawer-clear';
  }

  get drawerEmptyStateSelector() {
    return '#cover-lookup-drawer-body .cover-lookup-drawer-empty';
  }

  get toastSelector() {
    return '#toast-layer .toast';
  }

  get toolbarRightSelector() {
    return '.toolbar-right';
  }

  get toastOcclusionTargetSelectors() {
    return {
      modalDialog: this.modalDialogSelector,
      modalActions: this.modalActionsSelector,
      toolbarRight: this.toolbarRightSelector,
    };
  }

  get taskCardSelector() {
    return '#cover-lookup-drawer-body .cover-lookup-task-card';
  }

  get taskCardWithinDrawerSelector() {
    return '.cover-lookup-task-card';
  }

  get taskSpacerWithinDrawerSelector() {
    return '.cover-lookup-task-spacer';
  }

  get taskTitleWithinCardSelector() {
    return '.cover-lookup-task-title';
  }

  // Every cover card is titled "Cover lookups"; its second line names the album first.
  get taskBylineWithinCardSelector() {
    return '.cover-lookup-task-byline';
  }

  get taskStatusWithinCardSelector() {
    return '.cover-lookup-task-status-label';
  }

  pendingAttachmentByName(name) {
    return this.pendingAttachments.filter({ has: this.page.getByRole('button', { name: `Remove ${name}`, exact: true }) });
  }

  stagedCoverCardByName(name) {
    return this.stagedCoverCards.filter({ has: this.page.getByText(name, { exact: true }) });
  }

  // A MusicBrainz look up's card in the same drawer, by the one album or artist it looks up.
  musicBrainzLookupCard(title) {
    const root = this.drawer.locator(this.taskCardWithinDrawerSelector)
      .filter({ has: this.page.locator('[data-open-musicbrainz-lookup-batch]') })
      .filter({ has: this.page.locator(this.taskBylineWithinCardSelector, { hasText: title }) });
    return { root, status: root.locator(this.taskStatusWithinCardSelector) };
  }

  // The results popup a MusicBrainz look up's card opens, and its row for one album.
  get musicBrainzLookupResults() {
    return this.page.locator('#musicbrainz-lookup-results-modal');
  }

  musicBrainzLookupResult(title) {
    return this.musicBrainzLookupResults.locator('.musicbrainz-lookup-result').filter({ hasText: title });
  }

  get taskElapsedWithinCardSelector() {
    return '.cover-lookup-task-elapsed';
  }

  get taskOpenButtonWithinCardSelector() {
    return '[data-open-cover-lookup-task]';
  }

  async isDrawerOpen() {
    // parity-check: allow-read-only-measurement-evaluate -- cover lookup drawer product open state only
    return this.drawer.evaluate((element) => (
      element instanceof HTMLElement
      && !element.hidden
      && element.classList.contains('is-open')
    ));
  }

  /**
   * Reads every frame from before the search until the started toast leaves: its entrance, then one reading for
   * each frame it is shown settled, so the dialog's redraw after the search answered is read under it too. The
   * toast lives for a couple of seconds, so nothing may look for it again later.
   */
  async observeStartedToastEntrance(options = {}) {
    // parity-check: allow-read-only-measurement-evaluate -- observe running-layout geometry through native toast entrance; no application state or DOM mutations
    return this.page.evaluateHandle(({
      findBetterButtonSelector,
      modalSelector,
      modalStatusSelector,
      occlusionTargetSelectors,
      toastSelector,
      timeout,
    }) => {
      let frame;
      let timer;
      let finish;
      let baseline;
      let busyButtonSeen = false;
      let startedStatusSeen = false;
      let startedToast;
      let toastSeen = false;
      let searchEnded = false;
      let sampledFrames = 0;
      const readings = [];
      const delta = { height: 0, width: 0, x: 0, y: 0 };
      const findStartedToast = () => Array.from(document.querySelectorAll(toastSelector)).findLast(
        (candidate) => candidate.querySelector('.on-page-alert__message')
          ?.textContent?.trim() === 'Cover search started.',
      );
      const readBox = (element) => {
        if (!element?.getClientRects().length) return null;
        const { x, y, width, height } = element.getBoundingClientRect();
        return { x, y, width, height };
      };
      const isShown = (element) => {
        const box = readBox(element);
        return Boolean(box) && box.width > 0 && box.height > 0 && getComputedStyle(element).visibility === 'visible';
      };
      const readVisualState = (toast) => {
        const style = getComputedStyle(toast);
        return {
          activeAnimationCount: toast.getAnimations().filter((animation) => animation.playState === 'running').length,
          isVisibleClass: toast.classList.contains('is-visible'),
          opacity: style.opacity,
          rectangle: readBox(toast),
          transform: style.transform,
        };
      };
      const readHighestStackingZIndex = (element) => {
        let highestZIndex = 0;
        for (let current = element; current instanceof HTMLElement; current = current.parentElement) {
          const zIndex = Number.parseInt(getComputedStyle(current).zIndex, 10);
          if (Number.isFinite(zIndex)) highestZIndex = Math.max(highestZIndex, zIndex);
        }
        return highestZIndex;
      };
      const readStacking = (toast) => {
        const toastLayer = toast.closest('.toast-layer');
        if (!(toastLayer instanceof HTMLElement)) {
          return { error: 'Expected the cover lookup toast inside the global toast layer.' };
        }
        const toastLayerStyle = getComputedStyle(toastLayer);
        if (toastLayerStyle.position !== 'fixed') {
          return { error: 'Expected the toast layer out of document flow with fixed positioning.' };
        }
        const box = toast.getBoundingClientRect();
        const underlying = document.elementFromPoint(box.left + (box.width / 2), box.top + (box.height / 2));
        const toastLayerZIndex = Number.parseInt(toastLayerStyle.zIndex, 10) || 0;
        const underlyingStackingZIndex = readHighestStackingZIndex(underlying);
        return {
          pointerEvents: toastLayerStyle.pointerEvents,
          toastLayerZIndex,
          underlyingCenterElement: underlying?.tagName || '',
          underlyingOverlayId: underlying?.closest('#cover-lookup-modal')?.id || '',
          underlyingStackingZIndex,
          topmostAtCenter: toastLayerZIndex > underlyingStackingZIndex,
        };
      };
      const readFrame = (toast, visualState, progress, searchRunning) => ({
        message: String(toast.querySelector('.on-page-alert__message')?.textContent || '').trim(),
        toastShown: isShown(toast),
        searchRunning,
        progressShown: isShown(progress),
        visualState,
        targetBoxes: Object.fromEntries(Object.entries(occlusionTargetSelectors)
          .map(([name, selector]) => [name, readBox(document.querySelector(selector))])),
        stacking: readStacking(toast),
      });
      const initialModal = document.querySelector(modalSelector);
      const startedToastAlreadyPresent = Boolean(findStartedToast());
      if (initialModal && !startedToastAlreadyPresent) baseline = initialModal.getBoundingClientRect();
      const result = new Promise((resolve) => {
        finish = (value) => {
          cancelAnimationFrame(frame);
          clearTimeout(timer);
          resolve(value);
        };
        const sample = () => {
          if (startedToastAlreadyPresent) {
            finish({ error: 'Cover search started toast was already present before observation.' });
            return;
          }
          const modal = document.querySelector(modalSelector);
          const progress = modal?.querySelector('.cover-lookup-search-progress');
          const findBetterButton = document.querySelector(findBetterButtonSelector);
          const modalStatus = document.querySelector(modalStatusSelector);
          busyButtonSeen = busyButtonSeen || (
            findBetterButton instanceof HTMLButtonElement
            && findBetterButton.disabled
          );
          startedStatusSeen = startedStatusSeen
            || String(modalStatus?.textContent || '').includes('Cover search started.');
          startedToast ||= findStartedToast();
          const searchRunning = Boolean(modal) && progress?.getBoundingClientRect().height > 0;
          if (searchRunning && !startedToast && !baseline) baseline = modal.getBoundingClientRect();
          const visualState = startedToast && readVisualState(startedToast);
          if (startedToast) {
            const leaving = !startedToast.isConnected || (readings.length > 0 && !visualState.isVisibleClass);
            // Three settled frames, two paints apart, prove a settled transform and rectangle.
            if (leaving && readings.length >= 3) {
              finish({
                busyButtonSeen, delta, sampledFrames, startedStatusSeen, baselineUnsettled: true, readings,
              });
              return;
            }
            // The search may end while the settled toast is still shown, but not come back.
            if (leaving || (toastSeen && !searchRunning && readings.length < 3) || (searchRunning && searchEnded)) {
              finish({ error: 'Running progress or toast disappeared during the toast measurement.' });
              return;
            }
            toastSeen ||= searchRunning;
            searchEnded = toastSeen && !searchRunning;
          }
          if (startedToast && toastSeen) {
            const settled = visualState.isVisibleClass && visualState.opacity === '1'
              && visualState.activeAnimationCount === 0;
            if (!baseline) {
              if (settled) {
                finish({ error: 'Toast already settled before running-layout baseline was observed.' });
                return;
              }
              baseline = modal.getBoundingClientRect();
            }
            // The running layout's geometry; a finished search lays its results out anew.
            if (searchRunning) {
              const rectangle = modal.getBoundingClientRect();
              for (const key of Object.keys(delta)) {
                delta[key] = Math.max(delta[key], Math.abs(rectangle[key] - baseline[key]));
              }
            }
            sampledFrames += 1;
            if (settled || readings.length > 0) {
              readings.push(readFrame(startedToast, visualState, progress, searchRunning));
            }
          }
          frame = requestAnimationFrame(sample);
        };
        timer = setTimeout(() => finish({ error: 'Timed out observing cover lookup toast entrance.' }), timeout);
        frame = requestAnimationFrame(sample);
      });
      return { result, cancel: () => finish({ error: 'Toast entrance observation cancelled.' }) };
    }, {
      modalSelector: this.modalDialogSelector,
      modalStatusSelector: this.modalStatusSelector,
      findBetterButtonSelector: this.findBetterButtonSelector,
      occlusionTargetSelectors: this.toastOcclusionTargetSelectors,
      toastSelector: this.toastSelector,
      timeout: options.timeout || 30000,
    });
  }

  /**
   * Every frame of notification hydration from now on: the visible badge text, the listed task ids, and the
   * error alerts shown in the drawer or as toasts. Read-only; call finish() for the frames.
   */
  async recordNotificationHydration() {
    // parity-check: allow-read-only-measurement-evaluate -- install a read-only notification hydration sampler
    const handle = await this.page.evaluateHandle((selectors) => {
      const frames = [];
      const sample = () => {
        const badge = document.querySelector(selectors.badge);
        const badgeShown = badge instanceof HTMLElement && !badge.hidden && badge.getClientRects().length > 0;
        const body = document.querySelector(selectors.body);
        frames.push({
          badge: badgeShown ? String(badge.textContent || '').trim() : null,
          ids: [...(body?.querySelectorAll(selectors.taskOpen) || [])]
            .map(node => String(node.getAttribute('data-open-cover-lookup-task') || '')),
          errors: (body?.querySelectorAll(selectors.errorAlert).length || 0)
            + document.querySelectorAll(`${selectors.toast} ${selectors.errorAlert}`).length,
        });
      };
      let frame = requestAnimationFrame(function tick() { sample(); frame = requestAnimationFrame(tick); });
      const observer = new MutationObserver(sample);
      observer.observe(document.body, { subtree: true, childList: true, characterData: true, attributes: true });
      sample();
      return { finish() { cancelAnimationFrame(frame); observer.disconnect(); sample(); return frames; } };
    }, {
      badge: this.drawerBadgeSelector,
      body: this.drawerBodySelector,
      taskOpen: this.taskOpenButtonWithinCardSelector,
      toast: this.toastSelector,
      errorAlert: '[data-on-page-alert="error"]',
    });
    return {
      async finish() {
        try {
          // parity-check: allow-read-only-measurement-evaluate -- stop the sampler and return its frames
          return await handle.evaluate(recorder => recorder.finish());
        } finally { await handle.dispose(); }
      },
    };
  }

  async observeDrawerInitialLoad(options = {}) {
    // parity-check: allow-read-only-measurement-evaluate -- observe transient notification loading markup without changing app state
    return this.page.evaluateHandle(({ bodySelector, timeout }) => {
      const body = document.querySelector(bodySelector);
      if (!(body instanceof HTMLElement)) throw new Error('Notification drawer body is unavailable.');
      let loadingSeen = false;
      let falseEmptySeen = false;
      let observer;
      let timer;
      let finish;
      const result = new Promise((resolve) => {
        finish = (value) => {
          observer?.disconnect();
          clearTimeout(timer);
          resolve(value);
        };
        const sample = () => {
          const loading = Boolean(body.querySelector('.cover-lookup-task-card.is-loading'));
          loadingSeen = loadingSeen || loading;
          falseEmptySeen = falseEmptySeen || (
            !loadingSeen
            && /not looking for anything at the moment/i.test(body.textContent || '')
          );
          const settled = loadingSeen
            && !loading
            && Boolean(body.querySelector('.cover-lookup-task-card:not(.is-loading), .cover-lookup-drawer-empty'));
          if (settled) finish({ loadingSeen, falseEmptySeen });
        };
        observer = new MutationObserver(sample);
        observer.observe(body, { childList: true, subtree: true, characterData: true });
        sample();
        timer = setTimeout(
          () => finish({ error: 'Timed out observing notification history loading.', loadingSeen, falseEmptySeen }),
          timeout,
        );
      });
      return { result, cancel: () => finish({ error: 'Notification loading observation cancelled.' }) };
    }, {
      bodySelector: this.drawerBodySelector,
      timeout: options.timeout || 30000,
    });
  }

  async waitForDrawerState(expectedOpen, options = {}) {
    await this.waitForPageCondition((selectors) => {
      const drawer = document.querySelector(selectors.drawerSelector);
      if (!(drawer instanceof HTMLElement)) return false;
      const isOpen = !drawer.hidden && drawer.classList.contains('is-open');
      return isOpen === selectors.expectedOpen;
    }, {
      timeout: options.timeout || 30000,
    }, {
      drawerSelector: this.drawerSelector,
      expectedOpen: Boolean(expectedOpen),
    });
  }

  get localCoverImageWithinCardSelector() {
    return '.cover-lookup-art-preview-image';
  }

  get localCoverNameWithinCardSelector() {
    return '.cover-lookup-art-name';
  }

  // The card's select target: the Select label on local cards, the card name on remote cards, which carry a
  // provider badge instead of a Select word (owner 2026-11-19). The badge itself opens its popover, never a selection.
  get localCoverActionWithinCardSelector() {
    return '.cover-lookup-art-action-label';
  }

  get localCoverResolutionWithinCardSelector() {
    return '.cover-lookup-art-resolution';
  }

  get lightboxImageSelector() {
    return '#image-lightbox-image';
  }

  get remoteCoverImageWithinCardSelector() {
    return '.cover-lookup-art-preview-image';
  }

  get remoteCoverNameWithinCardSelector() {
    return '.cover-lookup-art-name';
  }

  get remoteCoverResolutionWithinCardSelector() {
    return '.cover-lookup-art-resolution';
  }

  get remoteCoverSourceWithinCardSelector() {
    return '.cover-lookup-art-source';
  }

  localCoverCardByReference(reference) {
    return this.modalBody.locator(`[data-select-local-cover="${reference}"]`);
  }

  localCoverImageWithin(card) {
    return card.locator(this.localCoverImageWithinCardSelector).first();
  }

  localCoverNameWithin(card) {
    return card.locator(this.localCoverNameWithinCardSelector).first();
  }

  localCoverActionWithin(card) {
    const label = card.locator(this.localCoverActionWithinCardSelector);
    return label.or(card.locator(':scope:not(:has(.cover-lookup-art-action-label)) .cover-lookup-art-name')).first();
  }

  localCoverDeleteWithin(card) {
    return card.locator('[data-delete-local-cover]').first();
  }

  async readDeleteConfirmStacking() {
    // parity-check: allow-read-only-measurement-evaluate -- Cover Lookup owns its confirmation stacking evidence
    return this.deleteConfirmDialog.evaluate((dialog) => {
      const confirmation = dialog.closest('#cover-lookup-delete-confirm-modal');
      const lookup = document.querySelector('#cover-lookup-modal');
      const bounds = dialog.getBoundingClientRect();
      const topmost = document.elementFromPoint(
        bounds.left + (bounds.width / 2),
        bounds.top + (bounds.height / 2),
      );
      return {
        confirmationZIndex: Number(getComputedStyle(confirmation).zIndex) || 0,
        lookupZIndex: Number(getComputedStyle(lookup).zIndex) || 0,
        confirmationOwnsTopElement: Boolean(topmost?.closest('#cover-lookup-delete-confirm-modal')),
      };
    });
  }

  async readMobileSheetStacking() {
    // parity-check: allow-read-only-measurement-evaluate -- Cover Lookup owns its mobile-sheet stacking evidence
    return this.mobileSheet.evaluate((sheet) => {
      const dialog = sheet.querySelector('.cover-lookup-modal-dialog');
      const drawer = document.getElementById('cover-lookup-drawer');
      const sheetBox = dialog?.getBoundingClientRect();
      return {
        bottomGap: sheetBox ? Math.abs(window.innerHeight - sheetBox.bottom) : Number.POSITIVE_INFINITY,
        sheetZ: Number.parseInt(getComputedStyle(sheet).zIndex, 10) || 0,
        drawerZ: drawer ? Number.parseInt(getComputedStyle(drawer).zIndex, 10) || 0 : 0,
      };
    });
  }

  localCoverResolutionWithin(card) {
    return card.locator(this.localCoverResolutionWithinCardSelector).first();
  }

  // A card is revealed when it lies wholly inside the modal body's visible scroll box.
  isCardInsideModalBody(card) {
    // parity-check: allow-read-only-measurement-evaluate -- read the card and modal body geometry only.
    return card.evaluate((element, bodySelector) => {
      const body = document.querySelector(bodySelector)?.getBoundingClientRect();
      const box = element.getBoundingClientRect();
      return Boolean(body && box.height > 0 && box.top >= body.top - 0.5 && box.bottom <= body.bottom + 0.5);
    }, this.modalBodySelector);
  }

  localCoverCardByName(name) {
    return this.localCoverCards.filter({
      has: this.page.getByText(name, { exact: true }),
    });
  }

  remoteCoverImageWithin(card) {
    return card.locator(this.remoteCoverImageWithinCardSelector).first();
  }

  openLightboxButtonWithin(card) {
    return card.locator('[data-cover-lookup-open-lightbox]').first();
  }

  remoteCoverNameWithin(card) {
    return card.locator(this.remoteCoverNameWithinCardSelector).first();
  }

  remoteCoverResolutionWithin(card) {
    return card.locator(this.remoteCoverResolutionWithinCardSelector).first();
  }

  remoteCoverSourceWithin(card) {
    return card.locator(this.remoteCoverSourceWithinCardSelector).first();
  }

  remoteCoverCardById(candidateId) {
    return this.modalBody.locator(
      `[data-select-remote-cover="${String(candidateId || '').replaceAll('"', '\\"')}"]`,
    ).first();
  }

  async startLocalInventoryObservation(expectedCount) {
    // parity-check: allow-read-only-measurement-evaluate -- Observe rendered inventory, never application state.
    return this.modalBody.evaluateHandle((body, expected) => {
      const observation = { samples: [], sawKnownCards: false };
      const sample = () => {
        if (!body.getClientRects().length) return;
        const count = body.querySelectorAll('[data-select-local-cover]').length;
        const placeholders = body.querySelectorAll('[data-cover-lookup-loading-section="local"]').length;
        const empty = Array.from(body.querySelectorAll('.cover-lookup-empty'))
          .some((element) => element.textContent.includes('No local cover art'));
        observation.samples.push({
          empty,
          // INT-028: while LOCAL lists, only covers already known (the album's own) show as placeholders.
          wrongPlaceholderCount: placeholders > expected,
          lostKnownCards: observation.sawKnownCards && count !== expected,
        });
        if (count === expected) observation.sawKnownCards = true;
      };
      observation.observer = new MutationObserver(sample);
      observation.observer.observe(body, { childList: true, subtree: true });
      sample();
      return observation;
    }, expectedCount);
  }

  // FTC-COVERS-048 (owner, 2026-11-18): an opening paints every card at once; only an image still loading
  // inside its own card may blink. Armed before the click, sampled on every DOM change until finished.
  async startOpeningObservation() {
    // parity-check: allow-read-only-measurement-evaluate -- time rendered Cover Lookup cards, never application state.
    return this.page.evaluateHandle(() => {
      const modal = document.getElementById('cover-lookup-modal');
      const body = document.getElementById('cover-lookup-modal-body');
      const startedAt = performance.now();
      const observation = { samples: [] };
      const count = selector => body.querySelectorAll(selector).length;
      const sample = () => {
        if (!modal || modal.hidden || modal.hasAttribute('data-awaiting-identity') || !body.getClientRects().length) return;
        const selectedImage = body.querySelector('[data-cover-lookup-local-active] img.cover-lookup-art-preview-image');
        observation.samples.push({
          atMs: Math.round(performance.now() - startedAt),
          local: count('[data-select-local-cover]'),
          localPreviews: count('[data-select-local-cover] img.cover-lookup-art-preview-image'),
          localPlaceholders: count('[data-cover-lookup-loading-section="local"]'),
          remote: count('[data-select-remote-cover]'),
          remotePlaceholders: count('[data-cover-lookup-loading-section="remote"]'),
          // COVER-LOOKUP-INSTANT-01: candidates not known yet wait under POSSIBLE MATCHES, one placeholder each.
          matchPlaceholders: count('.cover-lookup-results [data-cover-lookup-loading-section="possible-matches"]'),
          loadingLines: count('.cover-lookup-task-loading-line'),
          emptyLocal: Array.from(body.querySelectorAll('.cover-lookup-empty'))
            .some(element => element.textContent.includes('No local cover art')),
          activeLocal: String(body.querySelector('[data-cover-lookup-local-active]')
            ?.getAttribute('data-select-local-cover') || ''),
          activeRemote: String(body.querySelector('[data-select-remote-cover].is-active')
            ?.getAttribute('data-select-remote-cover') || ''),
          savedRemoteActive: Boolean(body.querySelector('[data-cover-lookup-saved-remote].is-active')),
          // INT-028: the lookup opens at its top row with the selected cover in view.
          scrollTop: body.scrollTop,
          activeInView: (() => {
            const active = body.querySelector('.cover-lookup-art-card.is-active');
            if (!active) return null;
            const box = active.getBoundingClientRect();
            const view = body.getBoundingClientRect();
            return box.height > 0 && box.top >= view.top - 0.5 && box.bottom <= view.bottom + 0.5;
          })(),
          selectedImageComplete: Boolean(selectedImage?.complete && selectedImage.naturalWidth > 0),
        });
      };
      // Sample once per frame, not inside the mutating task: body.getClientRects() in a mutation callback forced a
      // whole-page layout inside the measured opening click (52-326 ms in traced runs), which the opening budget
      // then charged to the app. A frame callback sees each state the user can see.
      observation.frame = 0;
      observation.sample = sample;
      observation.observer = new MutationObserver(() => {
        if (!observation.frame) observation.frame = requestAnimationFrame(() => { observation.frame = 0; sample(); });
      });
      observation.observer.observe(modal, { attributes: true, childList: true, subtree: true });
      sample();
      return observation;
    });
  }

  async finishOpeningObservation(handle) {
    try {
      // parity-check: allow-read-only-measurement-evaluate -- stop and read the armed opening observer.
      return await handle.evaluate((observation) => {
        observation.observer.disconnect();
        // A change still waiting for its frame is sampled now, so no rendered state is lost.
        if (observation.frame) {
          cancelAnimationFrame(observation.frame);
          observation.sample();
        }
        return observation.samples;
      });
    } finally {
      await handle.dispose();
    }
  }

  // UI-5 / BUGFIX-05 (owner): a split album's notification opens only the release chooser, a merged album's
  // only Cover Look Up. Records, on every animation frame until finished, which of the two is on screen, so a
  // surface painted for a single frame before the right one is caught.
  async startNotificationSurfaceFrames() {
    // parity-check: allow-read-only-measurement-evaluate -- record which notification surface each frame paints
    return this.page.evaluateHandle((selectors) => {
      const startedAt = performance.now();
      const frames = [];
      let running = true;
      const shown = (node) => Boolean(node && !node.hidden && node.getClientRects().length
        && getComputedStyle(node).visibility !== 'hidden');
      const sample = () => {
        if (!running) return;
        const modal = document.querySelector(selectors.modal);
        const form = document.querySelector(selectors.chooser);
        const frame = {
          lookup: shown(modal) && !modal.hasAttribute('data-awaiting-identity'),
          chooser: shown(form) && Boolean(form.querySelector(selectors.choice)),
          subtitle: String(document.querySelector(selectors.subtitle)?.textContent || '').replace(/\s+/gu, ' ').trim(),
        };
        const last = frames.at(-1);
        if (!last || last.lookup !== frame.lookup || last.chooser !== frame.chooser
          || (frame.lookup && last.subtitle !== frame.subtitle)) {
          frames.push({ at: Math.round(performance.now() - startedAt), ...frame });
        }
        requestAnimationFrame(sample);
      };
      sample();
      return { finish() { running = false; return frames; } };
    }, {
      modal: this.modalSelector,
      chooser: '#app-form-modal',
      choice: '[data-cover-lookup-split-release]',
      subtitle: this.modalSubtitleSelector,
    });
  }

  async finishNotificationSurfaceFrames(handle) {
    try {
      // parity-check: allow-read-only-measurement-evaluate -- stop and read the notification surface frames
      return await handle.evaluate(observation => observation.finish());
    } finally {
      await handle.dispose();
    }
  }

  // UI-5 #3 (owner, 11-11): a task card's status label must say what the lookup is doing. Records every
  // distinct label the card shows, per animation frame, while the card is rendered.
  async startTaskStatusFrames(taskId) {
    // parity-check: allow-read-only-measurement-evaluate -- record a task card's status label per animation frame
    return this.page.evaluateHandle(({ opener, status }) => {
      const startedAt = performance.now();
      const labels = [];
      let running = true;
      const sample = () => {
        if (!running) return;
        const card = document.querySelector(opener)?.parentElement;
        const label = card ? String(card.querySelector(status)?.textContent || '').trim() : '';
        if (label && labels.at(-1)?.label !== label) {
          labels.push({ at: Math.round(performance.now() - startedAt), label });
        }
        requestAnimationFrame(sample);
      };
      sample();
      return {
        read: () => labels,
        finish() { running = false; return labels; },
      };
    }, {
      opener: `[data-open-cover-lookup-task="${String(taskId || '').replaceAll('"', '\\"')}"]`,
      status: this.taskStatusWithinCardSelector,
    });
  }

  async readTaskStatusFrames(handle) {
    // parity-check: allow-read-only-measurement-evaluate -- read the recorded status labels
    return handle.evaluate(observation => observation.read());
  }

  async finishTaskStatusFrames(handle) {
    try {
      // parity-check: allow-read-only-measurement-evaluate -- stop and read the recorded status labels
      return await handle.evaluate(observation => observation.finish());
    } finally {
      await handle.dispose();
    }
  }

  // Owner (2026-11-15, 2026-11-29): a reopen paints every LOCAL card at once, in its final order and with its
  // final name. Every painted frame while the modal is shown is recorded, including frames whose LOCAL section is
  // still empty or loading, so a late first paint or a transient name is caught.
  async startLocalCoverOrderObservation() {
    // parity-check: allow-read-only-measurement-evaluate -- record every rendered LOCAL frame without driving app state.
    return this.page.evaluateHandle((selectors) => {
      let running = true;
      // Stopping waits for the next painted frame, whose sample runs first: a state painted only after the
      // last command (a synchronous render, say) is still recorded.
      const observation = {
        samples: [],
        stop: () => new Promise((resolve) => requestAnimationFrame(() => { running = false; resolve(); })),
      };
      const text = (element) => String(element?.textContent || '').replace(/\s+/g, ' ').trim();
      const sample = () => {
        const modal = document.getElementById('cover-lookup-modal');
        const body = document.getElementById('cover-lookup-modal-body');
        if (!modal || !body || modal.hidden || modal.hasAttribute('data-awaiting-identity')
          || !body.getClientRects().length) return;
        const localSection = Array.from(body.querySelectorAll('.cover-lookup-section')).find((section) => (
          /^LOCAL(?:\s|·|$)/.test(text(section.querySelector('.cover-lookup-section-title')))
        ));
        const cards = Array.from(
          localSection?.querySelector(':scope > .cover-lookup-gallery')
            ?.querySelectorAll('[data-select-local-cover]') || [],
        );
        const otherArtTitle = Array.from(body.querySelectorAll('.cover-lookup-subsection-title'))
          .find((title) => text(title).startsWith('Other art'));
        let otherArtGallery = otherArtTitle?.nextElementSibling || null;
        while (otherArtGallery && !otherArtGallery.classList.contains('cover-lookup-gallery')) {
          otherArtGallery = otherArtGallery.nextElementSibling;
        }
        const entry = {
          paths: cards.map(card => String(card.getAttribute('data-select-local-cover') || '').trim()),
          names: cards.map(card => text(card.querySelector('.cover-lookup-art-name'))),
          activeIndexes: cards.flatMap((card, index) => (
            card.hasAttribute('data-cover-lookup-local-active') ? [index] : []
          )),
          localPlaceholders: body.querySelectorAll('[data-cover-lookup-loading-section="local"]').length,
          otherArtNames: Array.from(otherArtGallery?.querySelectorAll('[data-cover-lookup-item-key]') || [])
            .map(item => text(item.querySelector('.cover-lookup-art-name')) || text(item)),
          saveEnabled: (() => {
            const save = document.querySelector(selectors.save);
            return Boolean(save && !save.disabled && save.getAttribute('aria-disabled') !== 'true');
          })(),
        };
        const previous = observation.samples.at(-1);
        if (previous && JSON.stringify(previous) === JSON.stringify(entry)) return;
        observation.samples.push(entry);
      };
      const frame = () => {
        if (!running) return;
        sample();
        requestAnimationFrame(frame);
      };
      // A DOM change samples in its next frame, and every frame samples, so each painted state is recorded once.
      observation.observer = new MutationObserver(() => requestAnimationFrame(sample));
      observation.observer.observe(document.getElementById('cover-lookup-modal') || document.body, {
        attributes: true, childList: true, subtree: true,
      });
      requestAnimationFrame(frame);
      return observation;
    }, { save: this.saveRemoteButtonSelector });
  }

  // UI-3 / COV-004: which REMOTE cards are suggested (green) and which are selected (blue) in every painted frame.
  async startRemoteSuggestionObservation() {
    // parity-check: allow-read-only-measurement-evaluate -- record rendered suggestion and selection frames only.
    return this.page.evaluateHandle((selectors) => {
      let running = true;
      // Stopping waits for the next painted frame, whose sample runs first: a state painted only after the
      // last command (a synchronous render, say) is still recorded.
      const observation = {
        samples: [],
        stop: () => new Promise((resolve) => requestAnimationFrame(() => { running = false; resolve(); })),
      };
      const frame = () => {
        if (!running) return;
        const modal = document.querySelector(selectors.modal);
        if (modal && !modal.hidden && !modal.hasAttribute('data-awaiting-identity')) {
          const cards = Array.from(document.querySelectorAll(`${selectors.body} [data-select-remote-cover]`));
          const ids = (className) => cards.filter(card => card.classList.contains(className))
            .map(card => String(card.getAttribute('data-select-remote-cover') || ''));
          const entry = { suggested: ids('is-suggested'), active: ids('is-active'), remote: cards.length };
          if (JSON.stringify(observation.samples.at(-1)) !== JSON.stringify(entry)) observation.samples.push(entry);
        }
        requestAnimationFrame(frame);
      };
      requestAnimationFrame(frame);
      return observation;
    }, { modal: this.modalSelector, body: this.modalBodySelector });
  }

  // NEW-LOOKUP-CARD: what each notification is about (its second line's first part: the album of a cover card)
  // in drawer order, in every painted frame.
  async startDrawerOrderObservation() {
    // parity-check: allow-read-only-measurement-evaluate -- record the rendered drawer order per frame.
    return this.page.evaluateHandle((selectors) => {
      let running = true;
      // Stopping waits for the next painted frame, whose sample runs first: a state painted only after the
      // last command (a synchronous render, say) is still recorded.
      const observation = {
        samples: [],
        stop: () => new Promise((resolve) => requestAnimationFrame(() => { running = false; resolve(); })),
      };
      const frame = () => {
        if (!running) return;
        const titles = Array.from(document.querySelectorAll(selectors.card))
          .filter(card => card.getClientRects().length)
          .map(card => String(card.querySelector(selectors.byline)?.textContent || '').split(' · ')[0].trim());
        if (JSON.stringify(observation.samples.at(-1)) !== JSON.stringify(titles)) observation.samples.push(titles);
        requestAnimationFrame(frame);
      };
      requestAnimationFrame(frame);
      return observation;
    }, { card: this.taskCardSelector, byline: this.taskBylineWithinCardSelector });
  }

  async finishFrameObservation(handle) {
    try {
      // parity-check: allow-read-only-measurement-evaluate -- stop and read a frame observer.
      return await handle.evaluate(async (observation) => {
        await observation.stop();
        return observation.samples;
      });
    } finally {
      await handle.dispose();
    }
  }

  // UI-032: the album-name link's hover presentation.
  readAlbumDetailsLinkStyle() {
    // parity-check: allow-read-only-measurement-evaluate -- read the hovered link's computed style only.
    return this.albumDetailsLink.evaluate((link) => {
      const style = getComputedStyle(link);
      return { background: style.backgroundColor, decoration: style.textDecorationLine };
    });
  }

  // Records the album's notification card text in every painted frame, so a brief wrong label is caught.
  async startTaskStatusObservation(taskTitle) {
    // parity-check: allow-read-only-measurement-evaluate -- record the rendered notification card text per frame.
    return this.page.evaluateHandle((selectors) => {
      let running = true;
      // Stopping waits for the next painted frame, whose sample runs first: a state painted only after the
      // last command (a synchronous render, say) is still recorded.
      const observation = {
        samples: [],
        stop: () => new Promise((resolve) => requestAnimationFrame(() => { running = false; resolve(); })),
      };
      const frame = () => {
        if (!running) return;
        const card = Array.from(document.querySelectorAll(selectors.card)).find(item => (
          String(item.querySelector(selectors.byline)?.textContent || '').includes(selectors.taskTitle)
        ));
        const status = String(card?.textContent || '').replace(/\s+/g, ' ').trim();
        if (observation.samples.at(-1) !== status) observation.samples.push(status);
        requestAnimationFrame(frame);
      };
      requestAnimationFrame(frame);
      return observation;
    }, { card: this.taskCardSelector, byline: this.taskBylineWithinCardSelector, taskTitle });
  }

  readOtherArtLocalPaths() {
    // parity-check: allow-read-only-measurement-evaluate -- read the local paths rendered under Other art
    return this.otherArtLocalItems.evaluateAll((cards) => (
      cards.map((card) => String(card.getAttribute('data-cover-lookup-item-key') || '').slice(6))
    ));
  }

  async finishLocalCoverOrderObservation(handle) {
    try {
      // parity-check: allow-read-only-measurement-evaluate -- stop and read the rendered LOCAL order observer.
      return await handle.evaluate(async (observation) => {
        await observation.stop();
        observation.observer.disconnect();
        return observation.samples;
      });
    } finally {
      await handle.dispose();
    }
  }

  remotePreviewById(candidateId) {
    return this.remoteCoverCardById(candidateId).locator('.cover-lookup-art-preview');
  }

  async finishLocalInventoryObservation(handle) {
    try {
      // parity-check: allow-read-only-measurement-evaluate -- Read and stop the rendered inventory observer.
      return await handle.evaluate((observation) => {
        observation.observer.disconnect();
        return { sawKnownCards: observation.sawKnownCards, samples: observation.samples };
      });
    } finally {
      await handle.dispose();
    }
  }

  async startRemoteCandidateContinuityObservation(expectedIds) {
    // parity-check: allow-read-only-measurement-evaluate -- Cover Lookup owns candidate-card continuity evidence
    return this.modalBody.evaluateHandle((body, expectedCandidateIds) => {
      const cards = () => Array.from(body.querySelectorAll('[data-select-remote-cover]'));
      const readIds = () => cards().map(
        (card) => String(card.getAttribute('data-select-remote-cover') || '').trim(),
      );
      const observation = {
        body,
        expectedIds: expectedCandidateIds,
        originalCards: new Map(cards().map(
          (card) => [String(card.getAttribute('data-select-remote-cover') || '').trim(), card],
        )),
        samples: [],
      };
      const sample = () => observation.samples.push(readIds());
      observation.observer = new MutationObserver(sample);
      observation.observer.observe(body, { childList: true, subtree: true });
      sample();
      return observation;
    }, expectedIds);
  }

  async finishRemoteCandidateContinuityObservation(observationHandle) {
    try {
      // parity-check: allow-read-only-measurement-evaluate -- Cover Lookup owns candidate-card continuity evidence
      return await observationHandle.evaluate((observation) => {
        observation?.observer?.disconnect();
        const currentCards = new Map(Array.from(
          observation.body.querySelectorAll('[data-select-remote-cover]'),
          (card) => [String(card.getAttribute('data-select-remote-cover') || '').trim(), card],
        ));
        return {
          samples: observation.samples,
          retainedNodes: observation.expectedIds.every(
            (id) => observation.originalCards.get(id) === currentCards.get(id),
          ),
        };
      });
    } finally {
      await observationHandle.dispose();
    }
  }

  // A cover card by its album, which its second line names first.
  taskCardByTitle(albumTitle) {
    return this.page.locator(this.taskCardSelector).filter({
      has: this.page.locator(this.taskBylineWithinCardSelector).filter({ hasText: albumTitle }),
    }).first();
  }

  taskCardById(taskId) {
    return this.page.locator(
      `[data-open-cover-lookup-task="${String(taskId || '').replaceAll('"', '\\"')}"]`,
    ).locator('..');
  }

  readTaskCardEvidenceById(taskId) {
    // parity-check: allow-read-only-measurement-evaluate -- atomically bind card identity, click target, and rendered art
    return this.taskCardById(taskId).evaluate((element) => {
      const opener = element.querySelector('[data-open-cover-lookup-task]');
      const image = element.querySelector('img.cover-lookup-task-cover');
      // The preview cache shows a blob, so the image's identity is the production address it was resolved from.
      // currentSrc stays empty until a lazy image starts loading; resolve the attribute to the same absolute form.
      const imageSrc = image instanceof HTMLImageElement
        ? String(image.getAttribute('data-production-cover-src') || image.currentSrc || image.getAttribute('src') || '').trim()
        : '';
      return {
        taskId: String(opener?.getAttribute('data-open-cover-lookup-task') || ''),
        title: String(element.querySelector('.cover-lookup-task-title')?.textContent || '').trim(),
        byline: String(element.querySelector('.cover-lookup-task-byline')?.textContent || '').trim(),
        imageSrc: imageSrc ? new URL(imageSrc, document.baseURI).href : '',
      };
    });
  }

  taskOpenButtonById(taskId) {
    return this.taskCardById(taskId).locator('.cover-lookup-task-open');
  }

  // The shared spinner a card's artbox shows from its click until Cover Look Up is on screen.
  taskOpeningSpinnerById(taskId) {
    return this.taskOpenButtonById(taskId).locator('.ui-spinner');
  }

  localCoverPreviewImage(index) {
    return this.localCoverCards.nth(index).locator('img.cover-lookup-art-preview-image');
  }

  localCoverPreview(index) {
    return this.localCoverCards.nth(index).locator('.cover-lookup-art-preview');
  }

  readVisibleTaskIds() {
    // parity-check: allow-read-only-measurement-evaluate -- read the rendered notification order from POM-owned task controls
    return this.taskOpenButtons.evaluateAll((elements) => elements
      .map((element) => String(element.getAttribute('data-open-cover-lookup-task') || '').trim())
      .filter(Boolean));
  }

  readFirstVisibleTaskAnchor() {
    // parity-check: allow-read-only-measurement-evaluate -- read visible notification identity and exact pixel offset
    return this.taskOpenButtons.evaluateAll((elements, drawerBodySelector) => {
      const body = document.querySelector(drawerBodySelector);
      const bodyRect = body?.getBoundingClientRect();
      if (!bodyRect) return null;
      const task = elements.find((element) => {
        const rect = element.getBoundingClientRect();
        return rect.bottom > bodyRect.top && rect.top < bodyRect.bottom;
      });
      const taskRect = task?.getBoundingClientRect();
      const taskId = String(task?.getAttribute('data-open-cover-lookup-task') || '').trim();
      return taskId && taskRect ? { taskId, offset: taskRect.top - bodyRect.top } : null;
    }, this.drawerBodySelector);
  }

  taskCoverById(taskId) {
    return this.taskCardById(taskId).locator('img.cover-lookup-task-cover').first();
  }

  taskInfoByTitle(taskTitle) {
    return this.taskCardByTitle(taskTitle).locator('.cover-lookup-task-open');
  }

  taskCoverByTitle(taskTitle) {
    return this.taskCardByTitle(taskTitle).locator('img.cover-lookup-task-cover').first();
  }

  // A card's art slot: its cover image, or the shared Album Artbox's compact missing-art disc.
  get taskArtSlotWithinCardSelector() {
    return '.cover-lookup-task-cover';
  }

  get taskMissingArtDiscClass() {
    return 'album-artbox-compact';
  }

  // What each rendered notification card shows where its art goes (NOTIF-ART-01): 'image' for a decoded, shown
  // cover, 'missing-disc' for the drawn crossed disc, 'blank' for anything else (an empty, failed or pending box).
  readTaskCardArtSlots() {
    // parity-check: allow-read-only-measurement-evaluate -- every rendered notification card's art slot as painted
    return this.page.locator(this.taskCardSelector).evaluateAll((cards, selectors) => cards.map((card) => {
      // The album a cover card is about: its second line's first part.
      const title = String(card.querySelector(selectors.byline)?.textContent || '').split(' · ')[0].trim();
      const slots = Array.from(card.querySelectorAll(selectors.slot));
      if (slots.length !== 1) return { title, kind: 'blank', slots: slots.length };
      const [slot] = slots;
      const rect = slot.getBoundingClientRect();
      const style = getComputedStyle(slot);
      const shown = rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden' && Number(style.opacity) > 0;
      if (slot instanceof HTMLImageElement) {
        const decoded = slot.complete && slot.naturalWidth > 0;
        const visualState = slot.getAttribute('data-cover-visual-state');
        const ready = visualState !== 'pending' && slot.getAttribute('aria-hidden') !== 'true';
        return { title, kind: decoded && ready && shown ? 'image' : 'blank', decoded, visualState, shown };
      }
      const disc = getComputedStyle(slot, '::before');
      const mask = String(disc.maskImage || disc.webkitMaskImage || 'none');
      const drawn = slot.classList.contains(selectors.discClass) && disc.content !== 'none'
        && mask !== 'none' && parseFloat(disc.width) > 0 && parseFloat(disc.height) > 0;
      return { title, kind: drawn && shown ? 'missing-disc' : 'blank', className: String(slot.className || ''), shown };
    }), {
      byline: this.taskBylineWithinCardSelector,
      slot: this.taskArtSlotWithinCardSelector,
      discClass: this.taskMissingArtDiscClass,
    });
  }

  async readTaskClearHoverStyle(taskTitle) {
    // parity-check: allow-read-only-measurement-evaluate -- wait for the control's finite hover transitions before comparing its computed styles
    return this.taskClearButtonByTitle(taskTitle).evaluate(async (element) => {
      await Promise.all(element.getAnimations()
        .filter((animation) => Number.isFinite(animation.effect?.getComputedTiming().endTime))
        .map((animation) => animation.finished));
      const style=getComputedStyle(element);
      return {outline:style.outline,background:style.backgroundColor,cursor:style.cursor};
    });
  }

  taskCancelButtonByTitle(taskTitle) {
    return this.taskCardByTitle(taskTitle).getByRole('button', { name: 'Stop lookup' });
  }

  taskClearButtonByTitle(taskTitle) {
    return this.taskCardByTitle(taskTitle).getByRole('button', { name: 'Delete notification', exact: true });
  }

  taskRetryIconByTitle(taskTitle) {
    return this.taskCardByTitle(taskTitle)
      .getByRole('button', { name: 'Retry lookup', exact: true })
      .locator('.ui-icon');
  }

  taskStatusByTitle(taskTitle) {
    return this.taskCardByTitle(taskTitle).locator(this.taskStatusWithinCardSelector).first();
  }

  taskStatusById(taskId) {
    return this.taskCardById(taskId).locator(this.taskStatusWithinCardSelector).first();
  }

  taskProgressWithin(card) {
    return card.locator('.cover-lookup-task-progress > span');
  }

  taskBylineByTitle(taskTitle) {
    return this.taskCardByTitle(taskTitle).locator(this.taskBylineWithinCardSelector);
  }

  taskTitleByTitle(taskTitle) {
    return this.taskCardByTitle(taskTitle).locator(this.taskTitleWithinCardSelector).first();
  }

  taskElapsedByTitle(taskTitle) {
    return this.taskCardByTitle(taskTitle).locator(this.taskElapsedWithinCardSelector).first();
  }

  taskOpenButtonByTitle(taskTitle) {
    return this.taskCardByTitle(taskTitle).locator(this.taskOpenButtonWithinCardSelector).first();
  }

  splitReleaseChoiceByTitle(albumName) {
    return this.splitReleaseChoices.filter({
      has: this.page.locator('.utility-list-item-title', { hasText: albumName }),
    });
  }

  /** Every LOCAL card with this file name, including the dimmed ones another artbox holds. */
  localArtCardByName(name) {
    return this.modalBody.locator('.cover-lookup-art-card')
      .filter({ has: this.page.getByText(name, { exact: true }) });
  }

  artCardCheck(card) {
    return card.locator('.cover-lookup-art-check');
  }

  artCardNameWithin(card) {
    return card.locator(this.remoteCoverNameWithinCardSelector);
  }

  artCardActionLabelWithin(card) {
    return card.locator(this.localCoverActionWithinCardSelector);
  }

  get artCardNames() {
    return this.modalBody.locator('.cover-lookup-art-card .cover-lookup-art-name');
  }

  get greyedArtCardNames() {
    return this.modalBody.locator('.cover-lookup-art-card[aria-disabled="true"] .cover-lookup-art-name');
  }

  get selectionLimitedArtCards() {
    return this.modalBody.locator('.cover-lookup-art-card.is-selection-limited');
  }

  /** Every selected card, numbered or checkmarked. */
  get activeArtCards() {
    return this.modalBody.locator('.cover-lookup-art-card.is-active');
  }

  /** The first card on the page that can be selected. */
  get firstSelectableArtCard() {
    return this.modalBody.locator('.cover-lookup-art-card[data-cover-selection-key]').first();
  }

  /**
   * Records, on every frame until the split-release chooser shows, whether Cover Look Up is visible.
   * Read-only: it only observes the rendered nodes.
   */
  async startLookupBeforeChooserObservation() {
    // parity-check: allow-read-only-measurement-evaluate -- records on each frame whether the Cover Lookup modal and the chooser are visible, until the chooser shows; reads only
    this.lookupBeforeChooserObservation = await this.page.evaluateHandle((selectors) => {
      const frames = [];
      let stopped = false;
      const read = () => {
        if (stopped) return;
        const modal = document.querySelector(selectors.modal);
        const chooser = [...document.querySelectorAll(selectors.dialogs)].some((node) => /Choose the current release/.test(node.textContent || '') && node.checkVisibility());
        frames.push({ lookup: Boolean(modal?.checkVisibility?.({ visibilityProperty: true })), chooser });
        if (!chooser) requestAnimationFrame(read);
      };
      requestAnimationFrame(read);
      return { frames, stop: () => { stopped = true; } };
    }, { modal: this.modalSelector, dialogs: '[role="dialog"]' });
  }

  // Ends the frame loop when the chooser never showed; call it in a finally.
  async stopLookupBeforeChooserObservation() {
    const observation = this.lookupBeforeChooserObservation;
    this.lookupBeforeChooserObservation = null;
    await stopPageRecorder(observation);
  }

  async finishLookupBeforeChooserObservation() {
    // parity-check: allow-read-only-measurement-evaluate -- return the frames the read-only recorder captured
    const frames = await this.lookupBeforeChooserObservation.evaluate((observation) => [...observation.frames]);
    await this.stopLookupBeforeChooserObservation();
    return frames;
  }

  /**
   * Records, on every frame for `durationMs`, whether the split-release chooser is present, whether Cover Look Up
   * is visible and its subtitle text. Read-only: it only observes the rendered nodes.
   */
  async recordSplitReleaseFrames(durationMs) {
    // parity-check: allow-read-only-measurement-evaluate -- observe every frame for a fixed window without changing the page
    return this.page.evaluate(({ selectors, durationMs }) => new Promise((resolve) => {
      const frames = [];
      const until = performance.now() + durationMs;
      const read = () => {
        const chooserCount = [...document.querySelectorAll(selectors.dialogs)]
          .filter((node) => /Choose the current release/.test(node.textContent || '') && node.checkVisibility()).length;
        const modal = document.querySelector(selectors.modal);
        frames.push({
          chooserCount,
          lookupVisible: Boolean(modal?.checkVisibility?.({ visibilityProperty: true })),
          subtitle: String(document.querySelector(selectors.subtitle)?.textContent || ''),
        });
        if (performance.now() < until) requestAnimationFrame(read);
        else resolve(frames);
      };
      requestAnimationFrame(read);
    }), { selectors: { dialogs: '[role="dialog"]', modal: this.modalSelector, subtitle: this.modalSubtitleSelector }, durationMs });
  }
}
