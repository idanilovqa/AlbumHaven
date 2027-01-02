import { stopPageRecorder } from '../helpers/frameStateRecorder.js';
import { BasePage } from './basePage.js';
import { AlbumTrackTable } from './components/albumTrackTable.js';
import { AppConfirmDialog } from './components/appConfirmDialog.js';

function exactNormalizedText(value) {
  const escaped = String(value || '').trim().replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return new RegExp(`^\\s*${escaped.replace(/\\s+/g, '\\s+')}\\s*$`, 'u');
}

export class TrackModal extends BasePage {
  async pressEscape() {
    await this.page.keyboard.press('Escape');
  }

  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.dialog = page.locator(this.dialogSelector);
    this.albumTrackTable = new AlbumTrackTable(this.dialog);
    this.loadingRow = page.locator(this.loadingRowSelector);
    this.unreachableNotice = this.dialog.locator('.track-modal-unreachable-row [data-offline-notice]');
    this.unreachableTitle = this.unreachableNotice.locator('.offline-notice__title');
    this.unreachableDetail = this.unreachableNotice.locator('.offline-notice__text');
    this.offlineArtbox = this.dialog.locator('[data-album-artbox-state="offline"]');
    this.trackRows = page.locator(this.trackRowSelector);
    this.closeButton = page.locator(this.closeButtonSelector);
    this.mobilePage = page.locator('#track-modal.is-mobile-page');
    this.albumSurface = page.locator('.shell-main-surface:has(> #mobile-page-outlet[data-mobile-page-kind="album"])');
    this.mobileSummary = this.albumSurface.locator('#mobile-page-summary');
    this.identitySecondary = this.albumSurface.locator('#track-modal-subtitle');
    this.mobileBackButton = page.locator('#mobile-back-button');
    this.title = page.locator(this.titleSelector);
    this.subtitle = page.locator(this.subtitleSelector);
    // An open album regrouped into several albums asks which one to open; nothing else shows this dialog.
    this.splitChooser = page.getByRole('dialog', { name: 'Album regrouped' });
    this.splitChooserChoices = this.splitChooser.locator('[data-album-release-choice]');
    this.changedAlbumNotice = page.locator('#toast-layer .toast', {
      hasText: 'This album changed—choose it again in the gallery.',
    });
    this.footer = page.locator(this.footerSelector);
    this.discHeaders = this.dialog.locator('.album-track-table__disc-heading');
    this.discTotals = this.dialog.locator('.album-track-table__disc-total');
    this.coverImage = page.locator(this.coverImageSelector);
    this.detailedCoverImage = page.locator(this.detailedCoverImageSelector);
    this.artQualityAlert = page.locator(this.artQualityAlertSelector);
    this.coverPlaceholder = page.locator(this.coverPlaceholderSelector);
    this.missingArtbox = page.locator(this.missingArtboxSelector);
    this.playButtons = page.locator(this.playButtonSelector);
    this.problemButtons = this.dialog.getByRole('button', {
      name: 'Open this track in Problematic Files',
      exact: true,
    });
    this.coverLookupButton = page.locator(this.coverLookupButtonSelector);
    this.fastCoverFetchButton = page.locator(this.fastCoverFetchButtonSelector);
    this.releaseTabs = page.locator('#track-modal-tabs [data-track-tab-index]');
    this.unselectedReleaseTabs = this.releaseTabs.and(page.locator('[aria-selected="false"]'));
    this.duplicateSourceTabs = page.locator('#track-modal-duplicate-tabs [data-track-duplicate-source-index]');
    this.duplicateWarning = page.locator('#track-modal-duplicate-warning [data-on-page-alert]');
    // Each duplicate copy's chip: its tab, its folder icon (naming its folder in its tooltip) and its Problematic
    // Files "!" (owner, 2026-12-07). The duplicate-files alert carries no buttons.
    this.duplicateCopyChips = page.locator('#track-modal-duplicate-tabs .track-modal-duplicate-copy');
    this.duplicateFolderButtons = page.locator('#track-modal-duplicate-tabs .track-modal-duplicate-folder');
    this.duplicateProblemButtons = page.locator('#track-modal-duplicate-tabs .track-problem-link');
    this.duplicateWarningButtons = page.locator('#track-modal-duplicate-warning button');
    // One copy's chip parts.
    this.duplicateCopyChipTab = chip => chip.locator('.track-modal-duplicate-tab');
    this.duplicateCopyChipFolderButton = chip => chip.locator('.track-modal-duplicate-folder');
    this.duplicateCopyChipProblemButton = chip => chip.locator('.track-problem-link');
    this.editTagsButton = page.getByRole('button', { name: 'Edit album tags', exact: true });
    this.editTagsIcon = this.editTagsButton.locator('.album-details-header__action-icon');
    this.coverLightboxButton = page.locator(this.coverLightboxButtonSelector);
    this.lightbox = page.locator(this.lightboxSelector);
    this.lightboxLoading = page.locator(this.lightboxLoadingSelector);
    this.lightboxImage = page.locator(this.lightboxImageSelector);
    this.lightboxRetryButton = page.getByRole('button', { name: /retry full-size cover/i });
    this.lightboxCloseButton = page.locator(this.lightboxCloseButtonSelector);
    this.lightboxPreviousButton = page.locator('#image-lightbox-prev');
    this.lightboxNextButton = page.locator('#image-lightbox-next');
    this.header = this.dialog.locator('.album-details-header');
    this.headerTags = this.header.locator('.album-details-header__tag');
    this.headerReleaseType = this.header.locator('.album-details-header__release-type');
    this.headerGenrePills = this.header.locator('.album-details-header__genres > .ui-metadata-pill--genre:visible');
    // The release pages under the album art (MusicBrainz, Discogs).
    this.releasePageLinks = this.dialog.locator('.album-details-service-links .ui-external-link');
    this.headerActions = this.dialog.locator('.album-details-header__actions .action-button');
    this.missingAlert = this.dialog.locator('[data-on-page-alert="error"]');
    this.removeMissingAlbumButton = this.dialog.locator('[data-remove-missing-album="1"]');
    this.rescanMissingAlbumButton = this.dialog.getByRole('button', { name: 'Re-scan', exact: true });
    this.missingAlertMessage = this.missingAlert.locator('.on-page-alert__message');
    this.missingAlertActions = this.missingAlert.locator('.on-page-alert__actions button');
    this.rescanFoundAlert = this.dialog.locator('#track-modal-missing-warning [data-on-page-alert="success"]');
    this.rescanFoundMessage = this.rescanFoundAlert.locator('.on-page-alert__message');
    this.searchMatchDisc = this.dialog.locator('[data-disc-search-match="true"]');
    this.artbox = this.dialog.locator('#track-modal-cover .album-artbox');
    this.artboxOverlay = this.artbox.locator('.album-artbox__overlay');
    this.artboxCoverTools = this.artbox.locator('.track-modal-cover-tool');
    this.mobileArtworkActions = this.mobilePage.locator('.album-artbox__overlay');
    this.body = this.dialog.locator('.track-modal-body');
    this.cover = this.dialog.locator('.track-modal-cover');
    this.main = this.dialog.locator('.track-modal-main');
    this.missingEditButton = this.dialog.getByRole('button', { name: 'Edit album tags unavailable while album is missing' });
    this.missingFolderButton = this.dialog.getByRole('button', { name: 'Open album folder unavailable while album is missing' });
    this.appConfirmDialog = new AppConfirmDialog(page);
    this.folderButton = this.dialog.locator('#track-modal-folder');
    this.mobilePageTitle = this.albumSurface.locator('#mobile-page-title');
    // The album cover's artbox and the optional second artbox beside it.
    this.mainCoverShell = page.locator('#track-modal-cover .track-modal-cover-shell:not(.track-modal-additional-artbox)');
    this.additionalCoverShell = page.locator('#track-modal-cover .track-modal-additional-artbox');
  }

  coverShellArtbox(shell) { return shell.locator('.album-artbox'); }
  coverShellLookupButton(shell) { return shell.locator('[data-open-track-modal-cover-lookup="1"]'); }
  coverShellAdditionalArtboxButton(shell) { return shell.locator('[data-open-additional-artbox="1"]'); }
  // The + Add art button of an empty second artbox.
  coverShellAddArtButton(shell) { return shell.locator('.album-artbox--add .album-artbox__add'); }
  // Every picture an artbox holds, and the second artbox's quick cover search tool.
  coverShellImages(shell) { return shell.locator('img'); }
  coverShellQuickSearchButton(shell) { return shell.locator('[data-additional-artbox-quick-search="1"]'); }
  coverShellCoverButton(shell) { return shell.locator('.track-modal-cover-button'); }
  coverShellImage(shell) { return shell.locator('img').first(); }
  // The picture an artbox shows at its front (never a rear card's, nor the stand-in a shuffle lends it).
  coverShellFrontImage(shell) {
    return shell.locator('.track-modal-cover-button img:not(.album-details-cover-stack__stand-in)');
  }
  // The stack of an album's saved covers; it carries their count.
  coverShellCoverStack(shell) { return shell.locator('.album-details-cover-stack'); }
  // The covers stacked behind the front one, and their pictures.
  coverShellCoverStackRears(shell) { return shell.locator('.album-details-cover-stack__rear'); }
  coverShellCoverStackRearPictures(shell) { return shell.locator('.album-details-cover-stack__rear img'); }
  // A rear card shows only its edge past the front cover, which takes a click on its middle. As a user does, the click
  // lands on the card's visible bottom-right edge, a few px in: the first point of its box, from the bottom-right
  // corner inwards, where the card itself is under the point and the 2 px around it (owner 2026-12-11,
  // FTC-COVERS-073). The stack tilts its rear cards toward the pointer, so the point is found again once the pointer
  // rests on it.
  async clickCoverStackRear(rear) {
    await rear.scrollIntoViewIfNeeded();
    // parity-check: allow-read-only-measurement-evaluate -- find the point of the rear card's visible edge to click
    const findEdge = () => rear.evaluate((card) => {
      const box = card.getBoundingClientRect();
      const onCard = (x, y) => [[0, 0], [-2, 0], [2, 0], [0, -2], [0, 2]]
        .every(([dx, dy]) => card.contains(document.elementFromPoint(x + dx, y + dy)));
      for (let up = 3; up < box.height / 2; up += 1) {
        for (let left = 3; left < box.width / 2; left += 3) {
          const x = box.right - left;
          const y = box.bottom - up;
          if (onCard(x, y)) return { x, y, position: { x: box.width - left, y: box.height - up } };
        }
      }
      return null;
    });
    const resting = await findEdge();
    if (!resting) throw new Error('The rear cover card shows no edge to click.');
    await this.page.mouse.move(resting.x, resting.y);
    const edge = await findEdge();
    if (!edge) throw new Error('The rear cover card shows no edge to click under the pointer.');
    await rear.click({ position: edge.position });
  }

  coverShellCoverStackStep(shell, direction) {
    return shell.locator(`.album-details-cover-nav--${direction > 0 ? 'next' : 'previous'}`);
  }

  // What a frame recorder reads in the first artbox's cover stack: the front cover's own picture (never the
  // leaving cover's copies), each rear card and its picture, and the leaving cover's copies while they swing.
  // Each artbox's shown picture, the modal, its active release tab and the page's toasts, for the artbox recorder.
  get artboxPictureFrameSelectors() {
    return {
      modal: '#track-modal',
      shells: '#track-modal-cover .track-modal-cover-shell',
      second: 'track-modal-additional-artbox',
      picture: '.track-modal-cover-visual > img:not(.album-details-cover-stack__stand-in), .track-modal-cover-button > img',
      activeTab: '#track-modal-tabs [aria-selected="true"]',
      toasts: '#toast-layer .toast',
      cards: '#artist-groups .album-card',
      cardTitle: '.album-title-button',
      cardYear: '.gallery-card__year, .album-year, .album-subtitle:not(.gallery-card__metadata)',
      cardImage: '.cover img',
      cardPlaceholder: '.cover .cover-placeholder',
    };
  }

  get coverStackFrameSelectors() {
    return {
      root: '#track-modal-cover',
      coverImage: '#track-modal-cover img',
      stack: '#track-modal-cover .album-details-cover-stack',
      // The first artbox's front picture, in a cover stack or alone; never a leaving ghost's or a stand-in.
      frontImage: '#track-modal-cover .track-modal-cover-shell:not(.track-modal-additional-artbox) .track-modal-cover-visual > img:not(.album-details-cover-stack__stand-in):not(.album-details-cover-stack__ghost *)',
      rear: '#track-modal-cover .album-details-cover-stack__rear',
      rearImage: 'img',
      ghost: '#track-modal-cover .album-details-cover-stack__ghost',
      // The leaving cover shows the front's picture drawn on a canvas.
      ghostImage: '.track-modal-cover-visual > img, .track-modal-cover-visual > canvas',
    };
  }

  // The full-size art every artbox opens: the front cover's and the second artbox's viewer addresses, and the
  // previews the rear covers show (a rear cover's viewer address is its preview's without the size).
  get artboxArtSelectors() {
    return {
      lightboxTrigger: '#track-modal-cover [data-open-lightbox="1"][data-cover-src]',
      rearImage: '#track-modal-cover .album-details-cover-stack__rear img',
    };
  }

  // DDT-DUPES-01 (owner, 2026-12-07): Album Details of a copied album draws its tracks once, with its copy tabs.
  // Armed before the click; every frame that shows a different track-row element than the last one shown (rows
  // replaced, or rows coming back after none) is one draw, recorded with the copy tabs it shows.
  async startTrackListDrawObservation() {
    // parity-check: allow-read-only-measurement-evaluate -- record rendered Album Details track-list draws
    return this.page.evaluateHandle((selectors) => {
      const startedAt = performance.now();
      const observation = { draws: [], shown: null, frame: 0 };
      observation.sample = () => {
        const firstRow = document.querySelector(selectors.trackRowSelector);
        if (!firstRow || firstRow === observation.shown) {
          observation.shown = firstRow;
          return;
        }
        observation.shown = firstRow;
        const tabs = Array.from(document.querySelectorAll(selectors.duplicateTabSelector));
        const activeTab = tabs.findIndex((tab) => tab.classList.contains('is-active'));
        observation.draws.push({
          atMs: Math.round(performance.now() - startedAt),
          rowCount: document.querySelectorAll(selectors.trackRowSelector).length,
          tabCount: tabs.length,
          activeTab,
          // A copy tab's tooltip names its folder.
          activeFolder: activeTab >= 0 ? String(tabs[activeTab].getAttribute('title') || '') : '',
        });
      };
      // Sampled once per frame, as the user sees it, never inside the app's mutating task.
      observation.observer = new MutationObserver(() => {
        if (!observation.frame) {
          observation.frame = requestAnimationFrame(() => { observation.frame = 0; observation.sample(); });
        }
      });
      observation.observer.observe(document.querySelector(selectors.dialogSelector), { childList: true, subtree: true });
      observation.sample();
      return observation;
    }, {
      trackRowSelector: this.trackRowSelector,
      duplicateTabSelector: '#track-modal-duplicate-tabs [data-track-duplicate-source-index]',
      dialogSelector: this.dialogSelector,
    });
  }

  async finishTrackListDrawObservation(handle) {
    try {
      // parity-check: allow-read-only-measurement-evaluate -- stop and read the armed track-list draw observer.
      return await handle.evaluate((observation) => {
        observation.observer.disconnect();
        if (observation.frame) {
          cancelAnimationFrame(observation.frame);
          observation.sample();
        }
        return observation.draws;
      });
    } finally {
      await handle.dispose();
    }
  }

  /** Samples the decoded image's centre-left pixel: 'loading' until decoded, else 'booklet' for solid red art. */
  async readCoverImageTone(image) {
    // parity-check: allow-read-only-measurement-evaluate -- sample the decoded Album Details artwork's color
    return image.evaluate((node) => {
      if (!node.complete || !node.naturalWidth) return 'loading';
      const context = new OffscreenCanvas(4, 4).getContext('2d');
      context.drawImage(node, 0, 0, 4, 4);
      const [red, green, blue] = context.getImageData(1, 1, 1, 1).data;
      return red > 180 && green < 80 && blue < 80 ? 'booklet' : `other:${red},${green},${blue}`;
    });
  }

  get dialogSelector() {
    return '#track-modal';
  }

  // Every picture the dialog shows: covers, rear covers, the second artbox.
  get pictureSelector() {
    return '#track-modal img';
  }

  get loadingRowSelector() {
    return '#track-modal .track-modal-loading-row';
  }

  get trackRowSelector() {
    return '#track-modal [data-track-row-path]';
  }

  get closeButtonSelector() {
    return '#track-modal-close';
  }

  get titleSelector() {
    return '#track-modal-title';
  }

  /** One click on the dimmed backdrop beside the dialog. */
  async clickBackdropOnce() {
    await this.dialog.click({ position: { x: 6, y: 6 } });
  }

  /** The open Album Details header: its height, the Close button's box, and whether the title is clipped with an ellipsis. */
  async readHeaderGeometry() {
    // parity-check: allow-read-only-measurement-evaluate -- measure the rendered Album Details header and its Close button
    return this.page.evaluate((selectors) => {
      const box = (node) => {
        const rect = node.getBoundingClientRect();
        return { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom, width: rect.width, height: rect.height };
      };
      const title = document.querySelector(selectors.title);
      const titleStyle = getComputedStyle(title);
      const titleText = document.createRange();
      titleText.selectNodeContents(title);
      // The words a fitted title leaves out are drawn without size and are no line of it.
      const rest = title.querySelector('.album-details-header__rest');
      if (rest) titleText.setEndBefore(rest);
      return {
        header: box(title.closest(selectors.header)),
        dialog: box(document.querySelector(selectors.dialogBox)),
        close: box(document.querySelector(selectors.close)),
        title: {
          clipped: title.hasAttribute('data-text-shortened') || title.scrollWidth > title.clientWidth,
          ellipsis: titleStyle.textOverflow,
          lineBoxes: new Set([...titleText.getClientRects()].filter((rect) => rect.width > 0)
            .map((rect) => Math.round(rect.top))).size,
        },
      };
    }, {
      header: 'header, .track-modal-header',
      dialogBox: '#track-modal .track-modal-dialog',
      close: this.closeButtonSelector,
      title: this.titleSelector,
    });
  }

  // Records, on every frame until the open dialog has loaded, its header layout and whether details were loading.
  // finish() returns the frames; stop() ends the frame loop when the dialog never loaded: call it in a finally.
  async startAlbumDetailsLayoutFrameObservation() {
    // parity-check: allow-read-only-measurement-evaluate -- records the open dialog's header layout and loading state on each frame; reads only
    const handle = await this.page.evaluateHandle((selectors) => {
      const frames = [];
      let stopped = false;
      const read = () => {
        if (stopped) return;
        const dialog = document.querySelector(selectors.openDialog);
        const header = dialog?.querySelector(selectors.headerWithinDialog);
        const subtitle = document.querySelector(selectors.subtitle)?.textContent?.trim() || '';
        if (dialog) {
          const entry = `${header?.getAttribute('data-album-details-layout') || 'none'}|${subtitle === 'Loading album details...' ? 'loading' : 'loaded'}`;
          if (frames.at(-1) !== entry) frames.push(entry);
        }
        if (!(dialog && frames.at(-1)?.endsWith('|loaded')) && frames.length < 50) requestAnimationFrame(read);
      };
      requestAnimationFrame(read);
      return { frames, stop: () => { stopped = true; } };
    }, {
      openDialog: '#track-modal:not([hidden]) .track-modal-dialog',
      headerWithinDialog: ':scope > .track-modal-header > .album-details-header',
      subtitle: '#track-modal-subtitle',
    });
    return {
      finish: async () => {
        // parity-check: allow-read-only-measurement-evaluate -- read the recorded header-layout frames
        const frames = await handle.evaluate((observation) => [...observation.frames]);
        await stopPageRecorder(handle);
        return frames;
      },
      stop: () => stopPageRecorder(handle),
    };
  }

  async readPlayingRowVisualState(row) {
    // parity-check: allow-read-only-measurement-evaluate -- inspect the rendered playing outline and pseudo-element animation
    return row.evaluate((element, spectrumSelector) => ({
      outlineColor: getComputedStyle(element).outlineColor,
      beforeAnimation: getComputedStyle(element.querySelector(spectrumSelector), '::before').animationName,
      afterAnimation: getComputedStyle(element.querySelector(spectrumSelector), '::after').animationName,
    }), '.album-track-table__spectrum');
  }

  async readCanonicalAlbumIdentity() {
    // parity-check: allow-read-only-measurement-evaluate -- read semantic album identity across the approved header layouts
    return this.header.evaluate(header => {
      const primary = header.querySelector('.album-details-header__primary')?.textContent.trim() || '';
      const values = Array.from(header.querySelectorAll('.album-details-header__secondary > span:not([aria-hidden]):not([class])'), node => node.textContent.trim());
      const layout = header.getAttribute('data-album-details-layout');
      if (layout === 'editorial_canvas') return [values[0], primary, values[1]].filter(Boolean).join(' • ');
      if (layout === 'stacked_bar') return [primary, values[0]].filter(Boolean).join(' • ');
      return primary;
    });
  }

  async readExactAlbumDetailsSnapshot(options = {}) {
    // parity-check: allow-read-only-measurement-evaluate -- one atomic rendered album-details observation
    return this.dialog.evaluate((dialog, selectors) => {
      const header = dialog.querySelector('.album-details-header');
      const primary = header?.querySelector('.album-details-header__primary')?.textContent.trim() || '';
      const values = Array.from(
        header?.querySelectorAll('.album-details-header__secondary > span:not([aria-hidden]):not([class])') || [],
        (node) => node.textContent.trim(),
      );
      const layout = header?.getAttribute('data-album-details-layout');
      const title = layout === 'editorial_canvas'
        ? [values[0], primary, values[1]].filter(Boolean).join(' • ')
        : (layout === 'stacked_bar'
          ? [primary, values[0]].filter(Boolean).join(' • ')
          : primary);
      const rows = Array.from(dialog.querySelectorAll('[data-track-row-path]'));
      const snapshot = {
        title,
        trackRowCount: rows.length,
        trackTitles: rows.map((row) => String(
          row.querySelector('[data-track-title]')?.getAttribute('data-track-title') || '',
        ).trim()),
        displayedTrackNumbers: rows.map((row) => {
          const text = String(
            row.querySelector('[data-cdt-column="number"]')?.textContent || '',
          ).trim();
          return Number.parseInt(text.replace(/\.$/u, ''), 10);
        }),
      };
      if (!selectors) return snapshot;
      const visible = (element) => Boolean(element && !element.hidden
        && element.getBoundingClientRect().width > 0
        && element.getBoundingClientRect().height > 0
        && getComputedStyle(element).visibility !== 'hidden');
      const text = (selector) => String(document.querySelector(selector)?.textContent || '').trim();
      const coverLoaded = Array.from(document.querySelectorAll(selectors.coverImage)).some(
        (image) => image instanceof HTMLImageElement && visible(image)
          && image.complete && image.naturalWidth > 0,
      );
      const coverPlaceholderVisible = visible(document.querySelector(selectors.coverPlaceholder))
        || visible(document.querySelector(selectors.missingArtbox));
      return {
        ...snapshot,
        visible: visible(dialog),
        loading: Boolean(dialog.querySelector('.track-modal-loading-row')),
        summary: {
          title: text(selectors.title),
          subtitle: dialog.classList.contains('is-mobile-page')
            ? String(dialog.closest('.shell-main-surface')?.querySelector('#mobile-page-summary')?.textContent || '').trim()
            : text(selectors.subtitle),
          footer: text(selectors.footer),
          total: String(dialog.querySelector('.album-track-table__total')?.textContent || '').trim(),
          playButtons: document.querySelectorAll(selectors.playButtons).length,
          trackRows: rows.length,
          coverLoaded,
          coverPlaceholderVisible,
          coverReady: coverLoaded || coverPlaceholderVisible,
        },
      };
    }, options.includeSummary ? {
      title: this.titleSelector,
      subtitle: this.subtitleSelector,
      footer: this.footerSelector,
      playButtons: this.playButtonSelector,
      coverImage: this.detailedCoverImageSelector,
      coverPlaceholder: this.coverPlaceholderSelector,
      missingArtbox: this.missingArtboxSelector,
    } : null);
  }

  async startVisibleContentObservation() {
    // parity-check: allow-read-only-measurement-evaluate -- records samples of the dialog's visible content; reads only
    const observation = await this.dialog.evaluateHandle((dialog) => {
      const samples = [];
      const inspect = (phase) => {
        if (dialog.hidden || getComputedStyle(dialog).display === 'none') return;
        const coverImage = dialog.querySelector('#track-modal-cover img');
        samples.push({
          cover: coverImage
            ? { src: coverImage.currentSrc || coverImage.src, decoded: coverImage.complete && coverImage.naturalWidth > 0 }
            : { src: '', decoded: false },
          phase,
          observedAt: Date.now(),
          title: String(dialog.querySelector('#track-modal-title')?.textContent || '').trim(),
          subtitle: String(dialog.querySelector('#track-modal-subtitle')?.textContent || '').trim(),
          loading: Boolean(dialog.querySelector('.track-modal-loading-row')),
          tracks: Array.from(
            dialog.querySelectorAll('[data-track-row-path] .album-track-table__title'),
            (node) => String(node.textContent || '').trim(),
          ).filter(Boolean),
        });
      };
      const observer = new MutationObserver(() => inspect('mutation'));
      observer.observe(dialog, {
        attributes: true,
        childList: true,
        characterData: true,
        subtree: true,
      });
      return {
        finish() {
          if (observer.takeRecords().length) inspect('pending-mutation');
          inspect('final');
          observer.disconnect();
          return samples;
        },
      };
    });
    let finished = false;
    return {
      async finish() {
        if (finished) return [];
        finished = true;
        // parity-check: allow-read-only-measurement-evaluate -- finalize the owned DOM observation and return samples
        return observation.evaluate((ownedObservation) => ownedObservation.finish());
      },
    };
  }

  get subtitleSelector() {
    return '#track-modal-subtitle';
  }

  get footerSelector() {
    return '#track-modal-footer';
  }

  get coverImageSelector() {
    return '#track-modal-cover .track-modal-cover-visual > img';
  }

  get detailedCoverImageSelector() {
    return this.coverImageSelector;
  }

  get artQualityAlertSelector() {
    return '#track-modal .album-details-art-quality-alert';
  }

  // COV-009: records, in every painted frame, whether Album Details shows the poor-art alert and which cover it shows.
  async startArtQualityAlertObservation() {
    // parity-check: allow-read-only-measurement-evaluate -- record the rendered Album Details alert per frame.
    return this.page.evaluateHandle((selectors) => {
      let running = true;
      const observation = { samples: [], stop: () => { running = false; } };
      const frame = () => {
        if (!running) return;
        const alert = document.querySelector(selectors.alert);
        const image = document.querySelector(selectors.cover);
        const entry = {
          alert: Boolean(alert && alert.getClientRects().length),
          coverSrc: String(image?.getAttribute('data-production-cover-src') || image?.getAttribute('src') || ''),
        };
        const previous = observation.samples.at(-1);
        if (!previous || previous.alert !== entry.alert || previous.coverSrc !== entry.coverSrc) {
          observation.samples.push(entry);
        }
        requestAnimationFrame(frame);
      };
      requestAnimationFrame(frame);
      return observation;
    }, { alert: this.artQualityAlertSelector, cover: this.detailedCoverImageSelector });
  }

  async finishArtQualityAlertObservation(handle) {
    try {
      // parity-check: allow-read-only-measurement-evaluate -- stop and read the Album Details alert frames.
      return await handle.evaluate((observation) => {
        observation.stop();
        return observation.samples;
      });
    } finally {
      await handle.dispose();
    }
  }

  get coverPlaceholderSelector() {
    return '#track-modal-cover .album-artbox[data-album-artbox-state="empty"]';
  }

  get missingArtboxSelector() {
    return '#track-modal-cover [data-album-artbox-state="empty"], #track-modal-cover [data-album-artbox-state="missing"]';
  }

  get playButtonSelector() {
    return '#track-modal .play-track-button';
  }

  get coverLookupButtonSelector() {
    return '#track-modal [data-open-track-modal-cover-lookup="1"]';
  }

  get fastCoverFetchButtonSelector() {
    return '#track-modal [data-track-modal-fast-cover-fetch="1"]';
  }

  get coverLightboxButtonSelector() {
    return '#track-modal-cover [data-open-lightbox="1"]';
  }

  get lightboxSelector() {
    return '#image-lightbox';
  }

  get lightboxImageSelector() {
    return '#image-lightbox-image';
  }

  get lightboxLoadingSelector() {
    return '#image-lightbox-loading';
  }

  get lightboxCloseButtonSelector() {
    return '#image-lightbox-close';
  }

  get globalPlayerSelector() {
    return '.global-player';
  }

  trackRowAt(index) {
    return this.trackRows.nth(index);
  }

  playButtonAt(index) {
    return this.trackRowAt(index).locator('.play-track-button').first();
  }

  async readStackingCheckpoint(appBar) {
    const modalHandle = await this.dialog.elementHandle();
    const appBarHandle = await appBar.root.elementHandle();
    if (!modalHandle || !appBarHandle) {
      await modalHandle?.dispose();
      await appBarHandle?.dispose();
      throw new Error('Album Details and app bar must both be mounted for stacking inspection.');
    }
    try {
      // parity-check: allow-read-only-measurement-evaluate -- verify real overlay hit testing
      return await this.page.evaluate(({ modal, appBarElement }) => {
        const appBarBounds = appBarElement.getBoundingClientRect();
        const topmost = document.elementFromPoint(
          appBarBounds.left + (appBarBounds.width / 2),
          appBarBounds.top + (appBarBounds.height / 2),
        );
        return {
          modalZIndex: Number(getComputedStyle(modal).zIndex) || 0,
          appBarZIndex: Number(getComputedStyle(appBarElement).zIndex) || 0,
          appBarCoveredByAlbumDetails: Boolean(topmost?.closest('#track-modal')),
        };
      }, { modal: modalHandle, appBarElement: appBarHandle });
    } finally {
      await modalHandle.dispose();
      await appBarHandle.dispose();
    }
  }

  trackTitleAt(index) {
    return this.trackRowAt(index).locator('.album-track-table__title').first();
  }

  trackNumberAt(index) {
    return this.trackRowAt(index).locator('[data-cdt-column="number"]').first();
  }

  async readDisplayedTrackNumbers() {
    const trackCount = await this.trackRows.count();
    return Promise.all(Array.from({ length: trackCount }, async (_, index) => {
      const text = String(await this.trackNumberAt(index).textContent() || '').trim();
      return Number.parseInt(text.replace(/\.$/u, ''), 10);
    }));
  }

  async readReleaseTabLabels() {
    return (await this.releaseTabs.allTextContents())
      .map((label) => String(label || '').trim())
      .filter(Boolean);
  }

  async readFooterLines() {
    const childLines = (await this.footer.locator(':scope > *').allTextContents())
      .map((line) => String(line || '').trim())
      .filter(Boolean);
    if (childLines.length) return childLines;
    const footerText = String(await this.footer.textContent() || '').trim();
    return footerText ? [footerText] : [];
  }

  async readDiscGroupPresentation() {
    const normalize = (values) => values
      .map((value) => String(value || '').trim())
      .filter(Boolean);
    return {
      headers: normalize(await this.discHeaders.allTextContents()),
      totals: normalize(await this.albumTrackTable.summaryLines.allTextContents()),
    };
  }

  // One read of the rendered title: separate title and credit queries could straddle a table re-render and
  // see the new title with the old credit missing (title "Track 1feat. Partner", credit "").
  async readTrackTitleTextsAt(index) {
    // parity-check: allow-read-only-measurement-evaluate -- atomically read one rendered track title and its credit
    return this.trackTitleAt(index).evaluate((title) => ({
      fullTitle: String(title.textContent || '').trim(),
      secondaryArtist: String(title.querySelector('.album-track-table__secondary')?.textContent || '').trim(),
    }));
  }

  secondaryArtistAt(index) {
    return this.trackRowAt(index).locator('.album-track-table__secondary').first();
  }

  async readTrackCreditColorsAt(index) {
    const title = this.trackTitleAt(index);
    const secondaryArtist = this.secondaryArtistAt(index);
    return {
      // parity-check: allow-read-only-measurement-evaluate -- read the rendered track-title color
      title: await title.evaluate((element) => getComputedStyle(element).color),
      // parity-check: allow-read-only-measurement-evaluate -- read the rendered secondary-artist color
      secondaryArtist: await secondaryArtist.evaluate((element) => getComputedStyle(element).color),
    };
  }

  trackRowByTitle(trackTitle) {
    return this.trackRows.filter({
      has: this.page.locator('.album-track-table__title').filter({ hasText: exactNormalizedText(trackTitle) }),
    }).first();
  }

  playButtonByTrackTitle(trackTitle) {
    return this.trackRowByTitle(trackTitle).locator('.play-track-button').first();
  }

  async readAlbumTrackTableTotal() {
    return String(await this.albumTrackTable.aggregateTotal.textContent() || '').trim();
  }

  problemButtonByTrackTitle(trackTitle) {
    return this.trackRowByTitle(trackTitle)
      .getByRole('button', { name: 'Open this track in Problematic Files', exact: true });
  }

  // The songs' Problematic Files icons whose message holds ``text``.
  problemButtonsReading(text) {
    return this.problemButtons.and(this.dialog.locator(`[title*=${JSON.stringify(text)}]`));
  }

  problemCellByTrackTitle(trackTitle) {
    return this.trackRowByTitle(trackTitle).locator('[data-cdt-column="problem"]');
  }

  durationCellByTrackTitle(trackTitle) {
    return this.trackRowByTitle(trackTitle).locator('[data-cdt-column="duration"]');
  }

  async readEditorialTableAlignment() {
    const titleHandle = await this.title.elementHandle();
    const tableHandle = await this.albumTrackTable.tables.first().elementHandle();
    if (!titleHandle || !tableHandle) {
      await titleHandle?.dispose();
      await tableHandle?.dispose();
      throw new Error('Expected the Album Details title and track table for alignment measurement.');
    }
    try {
      // parity-check: allow-read-only-measurement-evaluate -- compare real Editorial title and table geometry
      return await this.page.evaluate(({ title, table }) => {
        const titleBounds = title.getBoundingClientRect();
        const tableBounds = table.getBoundingClientRect();
        return {
          titleLeft: titleBounds.left,
          tableLeft: tableBounds.left,
          delta: Math.abs(titleBounds.left - tableBounds.left),
        };
      }, { title: titleHandle, table: tableHandle });
    } finally {
      await titleHandle.dispose();
      await tableHandle.dispose();
    }
  }

  async readArtworkReleasedWidth() {
    // parity-check: allow-read-only-measurement-evaluate -- measure the actual grid content box, excluding padding, borders and any scrollbar
    return this.dialog.evaluate((dialog) => {
      const body = dialog.querySelector('.track-modal-body');
      const cover = dialog.querySelector('.track-modal-cover');
      const main = dialog.querySelector('.track-modal-main');
      if (!body || !cover || !main) throw new Error('Expected the Album Details artwork and main layout.');
      const owner = getComputedStyle(body).display === 'contents' ? body.parentElement : body;
      const ownerBounds = owner.getBoundingClientRect();
      const mainBounds = main.getBoundingClientRect();
      return {
        contentRight: ownerBounds.left + owner.clientLeft + owner.clientWidth
          - parseFloat(getComputedStyle(owner).paddingRight),
        mainRight: mainBounds.right,
        mainLeft: mainBounds.left,
        coverRight: cover.getBoundingClientRect().right,
      };
    });
  }

  async readCoverLightboxSources() {
    return {
      full: String(await this.coverLightboxButton.getAttribute('data-cover-src') || ''),
      preview: String(await this.coverLightboxButton.getAttribute('data-cover-preview-src') || ''),
    };
  }

  async readFullCoverLayerCheckpoint() {
    // parity-check: allow-read-only-measurement-evaluate -- reads viewport/layer geometry and hit-testing only
    return this.lightbox.evaluate((lightbox, expectedPlayerSelector) => {
      const player = document.querySelector(expectedPlayerSelector);
      if (!(player instanceof HTMLElement)) {
        throw new Error('Expected the global player while measuring the full-cover layer.');
      }
      const lightboxBounds = lightbox.getBoundingClientRect();
      const playerBounds = player.getBoundingClientRect();
      const playerCenterX = playerBounds.left + (playerBounds.width / 2);
      const playerCenterY = playerBounds.top + (playerBounds.height / 2);
      const topmost = document.elementFromPoint(playerCenterX, playerCenterY);
      return {
        viewport: { width: window.innerWidth, height: window.innerHeight },
        lightbox: {
          left: lightboxBounds.left,
          top: lightboxBounds.top,
          right: lightboxBounds.right,
          bottom: lightboxBounds.bottom,
          width: lightboxBounds.width,
          height: lightboxBounds.height,
        },
        player: {
          left: playerBounds.left,
          top: playerBounds.top,
          right: playerBounds.right,
          bottom: playerBounds.bottom,
          width: playerBounds.width,
          height: playerBounds.height,
        },
        playerCenterCoveredByLightbox: Boolean(topmost?.closest('#image-lightbox')),
      };
    }, this.globalPlayerSelector);
  }

  toastWithText(text) {
    return this.page.locator('#toast-layer .toast', { hasText: text });
  }

  // The search-matched CD and its first matched rows: where they sit, and what is painted over them.
  // Before layout has given the CD a scrollable ancestor and a heading, the read returns NaN positions
  // instead of throwing: NaN never compares equal, so a settle poll that compares two reads keeps waiting
  // rather than aborting on a thrown callback.
  async readSearchMatchDiscPlacement({ rows = 2 } = {}) {
    // parity-check: allow-read-only-measurement-evaluate -- read-only layout geometry and hit-testing of the matched CD
    return this.searchMatchDisc.evaluate((disc, rowCount) => {
      let scroller = disc.parentElement;
      while (scroller && !(/(auto|scroll)/.test(getComputedStyle(scroller).overflowY) && scroller.scrollHeight > scroller.clientHeight)) {
        scroller = scroller.parentElement;
      }
      const heading = disc.querySelector('.album-track-table__disc-heading');
      if (!scroller || !heading) return { scrollTop: Number.NaN, headingTop: Number.NaN };
      const box = node => node.getBoundingClientRect();
      const uncovered = (node) => {
        const rect = box(node);
        return [rect.top + 1, rect.top + rect.height / 2, rect.bottom - 1]
          .every(y => node.contains(document.elementFromPoint(rect.left + Math.min(24, rect.width / 2), y)));
      };
      const view = box(scroller);
      return {
        scrollTop: scroller.scrollTop,
        maxScrollTop: scroller.scrollHeight - scroller.clientHeight,
        viewTop: view.top,
        viewBottom: view.bottom,
        headingText: heading.textContent.trim(),
        headingTop: box(heading).top,
        headingUncovered: uncovered(heading),
        rows: [...disc.querySelectorAll('[data-track-search-match="true"]')].slice(0, rowCount).map(row => ({
          title: row.querySelector('.album-track-table__title')?.textContent.trim() || '',
          top: box(row).top,
          bottom: box(row).bottom,
          uncovered: uncovered(row),
        })),
      };
    }, rows);
  }

  async readDetailedCoverImageCheckpoint() {
    // parity-check: allow-read-only-measurement-evaluate -- actual modal image source and intrinsic dimensions only
    return this.detailedCoverImage.evaluate((image) => ({
      complete: image.complete,
      currentSrc: String(image.currentSrc || image.src || ''),
      productionSrc: String(
        image.getAttribute('data-production-cover-src')
        || image.getAttribute('src')
        || '',
      ),
      naturalWidth: Number(image.naturalWidth || 0),
      naturalHeight: Number(image.naturalHeight || 0),
    }));
  }
}
