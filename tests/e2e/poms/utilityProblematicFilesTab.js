import { expect } from '../helpers/clockExpect.js';
import { BasePage } from './basePage.js';
import { trackFileNames } from '../helpers/trackReferences.js';
import { UtilityMainBody } from './utilityMainBody.js';
import { UtilitySearchSection } from './utilitySearchSection.js';
import { UtilitySidebarSection } from './utilitySidebarSection.js';

function exactNormalizedText(value) {
  const escaped = String(value || '').trim().replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return new RegExp(`^\\s*${escaped.replace(/\\s+/g, '\\s+')}\\s*$`, 'u');
}

function albumTitleWithOptionalYear(value) {
  const escaped = String(value || '').trim().replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const normalized = escaped.replace(/\s+/g, '\\s+');
  return new RegExp(`^\\s*${normalized}(?:\\s+\\/\\s+.+)?\\s*$`, 'u');
}

function cssAttributeValue(value) {
  return String(value || '').replace(/\\/g, '\\\\').replace(/"/g, '\\"');
}

export class UtilityProblematicFilesTab extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.sidebar = new UtilitySidebarSection(page, testInfo);
    this.searchSection = new UtilitySearchSection(page, testInfo);
    this.mainBody = new UtilityMainBody(page, testInfo);
    this.listItems = page.locator(this.listItemSelector);
    this.sidebarListItems = page.locator(`${this.sidebarListSelector} ${this.listItemSelector}`);
    this.sidebarList = page.locator(this.sidebarListSelector);
    // "Loading more results…" under the last row while more pages follow.
    this.listFooter = page.locator(`${this.sidebarListSelector} [data-problematic-list-footer]`);
    // Albums listed only for a MusicBrainz data correction (Delivery 2, S4).
    this.musicBrainzCorrectionListItems = page.locator('[data-problematic-album-key^="musicbrainz-correction:"]');
    this.activeListItem = page.locator(this.activeListItemSelector);
    this.listEmptyState = page.locator(this.listEmptyStateSelector).first();
    this.detailEmptyState = page.locator('#utility-problematic-detail .utility-empty-state').first();
    this.detailTitle = page.locator(this.detailTitleSelector).first();
    this.detailAlert = page.locator(`${this.detailScrollerSelector} .on-page-alert`);
    this.detailProblemList = page.locator(`${this.detailScrollerSelector} .utility-album-problem-list`);
    this.artistDetailSelector = '#utility-problematic-detail [data-musicbrainz-artist-problem]';
    this.detailScroller = page.locator(this.detailScrollerSelector).first();
    this.detailArtist = page.locator('#utility-problematic-detail .utility-detail-meta').first();
    this.detailCoverButton = this.mainBody.detailCover.locator('[data-open-lightbox]');
    this.detailCoverPicture = this.detailCoverButton.locator('img');
    this.lightbox = page.locator('#image-lightbox');
    this.lightboxImage = page.locator('#image-lightbox-image');
    this.detailLinks = this.mainBody.detail.locator(
      'a[href], [data-open-musicbrainz-url]',
    );
    this.detailProblemChips = page.locator('#utility-problematic-detail .alert-label[data-problem-exclusion-scope="file"]');
    this.detailProblemReasons = page.locator(
      '#utility-problematic-detail .alert-label[data-problem-exclusion-reason], '
      + '#utility-problematic-detail .utility-album-problem-content .alert-label, '
      + '#utility-problematic-detail .musicbrainz-artist-problem .utility-album-problem-labels .alert-label, '
      + '#utility-problematic-detail [data-cue-sheet-problem] ~ .utility-album-problem-labels .alert-label',
    );
    // An album's undone data corrections: their one Redo.
    this.redoCorrectionButton = this.mainBody.detail.getByRole('button', { name: 'Redo', exact: true });
    this.detailCueSheetProblemMessage = page.locator('#utility-problematic-detail [data-cue-sheet-problem-message]');
    this.detailCueSheetSummary = page.locator('#utility-problematic-detail [data-cue-sheet-problem] .utility-detail-summary');
    this.detailTrackRows = page.locator(this.problematicTrackRowSelector);
    this.detailFileTypeChips = page.locator('#utility-problematic-detail .utility-file-type-chip');
    this.detailFolderRows = page.locator('#utility-problematic-detail [data-problematic-detail-folders]');
    this.noTrackProblems = page.locator('#utility-problematic-detail .utility-detail-meta').filter({
      hasText: /^(Only album-level problems found\. )?No per-track problems( found| match the selected filters)?\.$/u,
    });
    this.suggestedEditChoices = page.locator('#utility-problematic-detail [data-problem-suggestion-id]');
    this.suggestedEditRows = this.suggestedEditChoices;
    this.suggestedEditsApplyButton = page.locator('#utility-problematic-detail [data-apply-problem-suggestions]');
    this.detailOpenInExplorerButton = page.locator('[data-open-problematic-album-folder="1"]').first();
    this.detailEditTagsButton = page.locator('[data-open-tag-editor="1"]').first();
    this.detailDiscogsButton = page.locator('[data-find-on-discogs="1"]').first();
    this.detectedProblemsHeading = page.getByRole('heading', { name: 'Detected problems', exact: true });
    this.trackProblemsTable = page.locator('#utility-problematic-detail [data-cdt-frame="outline"][role="table"]');
    this.trackProblemHeaders = this.trackProblemsTable.locator('[role="columnheader"]');
    this.trackProblemReasonCells = this.trackProblemsTable.locator('[role="cell"][data-cdt-column="reason"]');
    this.trackProblemRows = this.trackProblemsTable.locator('[role="row"][data-cdt-row-key]');
    this.albumProblemPills = page.locator(this.albumProblemPillSelector);
    this.selectedProblemPills = page.locator(this.selectedProblemPillSelector);
    this.forbiddenDetectedProblemElements = page.locator(this.forbiddenDetectedProblemSelector);
    this.excludeProblemButton = page.locator('#utility-problematic-detail').getByRole('button', { name: 'Create Exception', exact: true });
    this.exclusionConfirmDialog = page.locator('#repair-confirm-modal');
    this.exclusionConfirmText = page.locator('#repair-confirm-text');
    this.exclusionCancelButton = this.exclusionConfirmDialog.getByRole('button', { name: 'Cancel', exact: true });
    this.exclusionAcceptButton = this.exclusionConfirmDialog.getByRole('button', { name: 'Create Exception', exact: true });
    this.repairConfirmDialog = page.getByRole('dialog', { name: 'Apply suggested edits?', exact: true });
    this.repairConfirmAcceptButton = page.locator('#repair-confirm-accept');
    this.repairProgressOverlay = page.locator('#repair-progress-overlay');
    this.mutationOverlay = page.locator('#utility-problematic-detail .problematic-mutation-overlay');
    this.mutationSpinners = this.mutationOverlay.locator(this.mutationSpinnerSelector);
    this.errorToasts = page.locator('#toast-layer .toast.is-error');
    this.musicBrainzManualArtistInput = this.mainBody.detail.getByLabel('MusicBrainz artist URL or MBID', { exact: true });
    this.musicBrainzManualStatus = this.mainBody.detail.locator('.musicbrainz-manual-helper');
    this.musicBrainzOpenEnteredArtistButton = this.mainBody.detail.getByRole('button', {
      name: 'Open entered artist on MusicBrainz', exact: true,
    });
    this.musicBrainzFindManuallyButton = this.mainBody.detail.getByRole('button', { name: 'Find manually', exact: true });
    this.musicBrainzAssignButton = this.mainBody.detail.getByRole('button', { name: 'Assign MBID', exact: true });
    this.musicBrainzKeepCurrentButton = this.mainBody.detail.getByRole('button', { name: 'Keep current MBID', exact: true });
    this.musicBrainzRetryButton = this.mainBody.detail.getByRole('button', { name: 'Retry now', exact: true });
    this.musicBrainzRetryStatus = this.mainBody.detail.locator('.musicbrainz-retry-status');
    this.musicBrainzIdentityTable = this.mainBody.detail.locator('#musicbrainz-artist-identities');
    this.musicBrainzIdentityRows = this.musicBrainzIdentityTable.locator('.compact-data-table-row');
    this.musicBrainzAssignedToast = page.locator('#toast-layer .toast').filter({ hasText: 'MBID assigned.' });
    this.musicBrainzKeptToast = page.locator('#toast-layer .toast').filter({ hasText: 'Current MBID kept.' });
    // "MBID: Artist undecided" files one album under the chosen artist.
    this.musicBrainzAssignAlbumArtistButton = this.mainBody.detail.getByRole('button', { name: 'Assign artist', exact: true });
    this.musicBrainzAlbumArtistAssignedToast = page.locator('#toast-layer .toast').filter({ hasText: 'Artist assigned.' });
    this.duplicateCopies = page.locator('.duplicate-copy-review__copy');
    // Combine: an album's folders, the choice of the folder to keep, and its confirmation.
    this.albumCombineStartButton = page.locator('#utility-problematic-detail [data-album-combine-start]');
    this.albumCombineKeepChoices = page.locator('#problematic-folder-combine [data-album-combine-keep]');
    // What the user clicks to keep a folder: the drawn ring beside its name. The radio itself is not drawn.
    this.albumCombineKeepRings = page.locator(
      '#problematic-folder-combine .compact-data-table-choice:has([data-album-combine-keep]) .compact-data-table-check');
    this.albumCombineConfirmButton = page.locator('#utility-problematic-detail [data-album-combine-confirm]');
    this.albumCombineCancelButton = page.locator('#utility-problematic-detail [data-album-combine-cancel]');
    this.albumCombineDialog = page.getByRole('dialog', { name: 'Combine album folders?' });
    this.albumCombineAcceptButton = this.albumCombineDialog.getByRole('button', { name: 'Combine', exact: true });
    this.albumFoldersCombinedToast = page.locator('#toast-layer .toast').filter({ hasText: 'Album folders combined.' });
    this.deleteDuplicateCopyDialog = page.getByRole('dialog', { name: 'Delete duplicate copy?' });
    this.deleteDuplicateCopyConfirmButton = this.deleteDuplicateCopyDialog.getByRole('button', { name: 'Delete copy' });
    this.duplicateCopyDeletedToast = page.locator('#toast-layer .toast').filter({ hasText: 'Duplicate copy deleted.' });
    this.duplicateCopyRemovalPending = page.locator('#utility-problematic-detail .utility-duplicate-removal-pending');
  }

  duplicateCopyByText(pattern) {
    return this.duplicateCopies.filter({ hasText: pattern });
  }

  deleteDuplicateCopyButton(copy) {
    return copy.locator('[data-delete-duplicate-copy]');
  }

  musicBrainzIdentityChoice(name) {
    return this.mainBody.detail.getByRole('radio', { name, exact: true });
  }

  musicBrainzArtistLink(name) {
    return this.musicBrainzIdentityTable.getByRole('link', { name: `Open ${name} on MusicBrainz`, exact: true });
  }

  async readMusicBrainzIdentityPresentation() {
    const tableBox = await this.musicBrainzIdentityTable.boundingBox();
    const assignBox = await this.musicBrainzAssignButton.boundingBox();
    return {
      selection: await this.musicBrainzIdentityTable.getAttribute('data-cdt-selection'),
      mobile: await this.musicBrainzIdentityTable.getAttribute('data-cdt-mobile'),
      // parity-check: allow-read-only-measurement-evaluate -- measure rendered table structure and cell geometry
      rows: await this.musicBrainzIdentityRows.evaluateAll((elements) => elements.map((row) => {
        const cells = [...row.querySelectorAll(':scope > [role="cell"]')];
        const action = cells[2];
        const rowBox = row.getBoundingClientRect();
        const actionBox = action?.getBoundingClientRect();
        return {
          cellCount: cells.length,
          cellLines: cells.slice(1).every((cell) => parseFloat(getComputedStyle(cell).borderLeftWidth) > 0),
          radioInIdentity: Boolean(cells[0]?.querySelector('input[type="radio"]')),
          iconOnlyAction: Boolean(action?.querySelector('a.ui-external-link--icon-only')) && !(action?.textContent || '').trim(),
          fullHeightAction: Boolean(actionBox)
            && Math.abs(actionBox.top - rowBox.top) <= 1
            && Math.abs(actionBox.bottom - rowBox.bottom) <= 1,
        };
      })),
      assignBelowTable: Boolean(tableBox && assignBox && assignBox.y >= tableBox.y + tableBox.height),
      // parity-check: allow-read-only-measurement-evaluate -- read the shared Button presentation class
      assignPrimary: await this.musicBrainzAssignButton.evaluate(
        (button) => button.classList.contains('ui-button--primary'),
      ),
      keepCurrentHollow: await this.musicBrainzKeepCurrentButton.count()
        // parity-check: allow-read-only-measurement-evaluate -- read the shared hollow Button presentation class
        ? await this.musicBrainzKeepCurrentButton.evaluate((button) => button.classList.contains('ui-button--secondary'))
        : null,
    };
  }

  titleForListItem(item) {
    return item.locator(this.listItemTitleSelector);
  }

  metaForListItem(item) {
    return item.locator(this.listItemMetaSelector);
  }

  issuesForListItem(item) {
    return item.locator(this.listItemIssuesSelector);
  }

  listItemsWithArtwork(state) {
    return this.listItems.filter({ has: this.page.locator(`[data-album-artbox-state=${JSON.stringify(state)}]`) });
  }

  get listItemSelector() {
    return '[data-problematic-album-key]';
  }

  get modalSelector() { return '#utility-modal'; }

  get activeTabSelector() { return '[data-utility-tab][aria-selected="true"]'; }

  get detailEmptyStateSelector() { return '#utility-problematic-detail .utility-empty-state'; }

  // What a search or filter that matches nothing says, in the list and in the detail.
  get nothingFoundText() { return 'Nothing found.'; }

  get frameRecorderSelectors() {
    return {
      modal: this.modalSelector,
      activeTab: this.activeTabSelector,
      list: this.sidebarListSelector,
      row: this.listItemSelector,
      title: this.listItemTitleSelector,
      subtitle: this.listItemSubtitleSelector,
      year: this.listItemYearSelector,
      ruleRow: '[data-utility-rule-key]',
      emptyState: '.utility-empty-state',
      footer: '[data-problematic-list-footer]',
      count: '#utility-problematic-count',
      active: this.activeListItemSelector,
      detail: this.detailScrollerSelector,
      detailTitle: '.utility-detail-title',
      detailEmpty: '.utility-empty-state',
      selectedFilter: `${this.searchSection.problemFilterOptionSelector}[aria-selected="true"]`,
      filterButton: '#utility-problem-filter-button',
      search: '#utility-problematic-search',
    };
  }

  // Tags shown converted or as stored, for an album with encoding repairs.
  get tagDisplayToggle() { return this.page.locator('#utility-problematic-detail [data-toggle-problematic-display-repair]'); }

  get detailTrackLabels() { return this.page.locator(`${this.problematicTrackRowSelector} .utility-track-problem-file`); }

  get detailTrackCount() {
    return this.page.locator('#utility-problematic-detail .utility-detail-summary .utility-detail-meta')
      .filter({ hasText: /^Tracks: \d+$/u }).first();
  }

  get detailSearchMarks() { return this.page.locator('#utility-problematic-detail mark'); }

  get detailEditTagsIcon() { return this.detailEditTagsButton.locator('.album-details-header__action-icon').first(); }

  // The missing album's alert actions in reading order, with where each one ends on screen.
  async readMissingAlbumActions() {
    // parity-check: allow-read-only-measurement-evaluate -- read the alert's action labels and their positions
    return this.page.locator('#utility-problematic-detail .on-page-alert__actions button').evaluateAll((buttons) => (
      buttons.map((button) => ({
        label: String(button.textContent || '').replace(/\s+/g, ' ').trim(),
        right: button.getBoundingClientRect().right,
      }))));
  }

  missingAlbumAction(label) {
    return this.page.locator('#utility-problematic-detail .on-page-alert__actions').getByRole('button', { name: label, exact: true });
  }

  // The line under a MusicBrainz tag, and the album's MusicBrainz look up.
  get detailMetaLines() { return this.page.locator('#utility-problematic-detail p.utility-detail-meta'); }

  // A phone's way back from an album's details to the list: there the two are pages of their own.
  get phoneBackButton() { return this.page.locator('#mobile-back-button'); }

  // The releases suggested for an album its look-up left undecided, each with its services' pages.
  get releaseCandidateRows() {
    return this.page.locator('#problematic-musicbrainz-release-candidates .compact-data-table-row');
  }

  releaseCandidateLinks(row) { return row.getByRole('link'); }

  // Every label the opened album's details carry.
  get detailAlertLabels() { return this.page.locator('#utility-problematic-detail .alert-label'); }

  // The rows of one table under an edition's label: the tracks its files lack on a disc, the tracks the files add
  // up to, or the tracks several files hold as parts.
  missingTrackRows(disc) { return this.page.locator(`#problematic-musicbrainz-missing-tracks-${Number(disc)} .compact-data-table-row`); }

  get editionMappingRows() { return this.page.locator('#problematic-musicbrainz-edition-mapping .compact-data-table-row'); }

  get tracksToCombineRows() { return this.page.locator('#problematic-musicbrainz-tracks-to-combine .compact-data-table-row'); }

  // The releases suggested for an album unlinked by hand, each with its choice.
  get unlinkedSuggestionRows() {
    return this.page.locator('#problematic-musicbrainz-unlinked-suggestions .compact-data-table-row');
  }

  suggestionChoice(row) { return row.getByRole('radio'); }

  // The pick of a suggested release in the album's own details: what saving it would do, its Save and its toast.
  get releasePickLines() {
    return this.page.locator('#utility-problematic-detail .musicbrainz-info__result .musicbrainz-info__line');
  }

  releasePickLineParts(line) { return line.locator(':scope > *'); }

  get saveReleaseButton() { return this.page.locator('#utility-problematic-detail [data-musicbrainz-save-release]'); }

  get releaseSavedToast() { return this.page.locator('#toast-layer .toast').filter({ hasText: 'MusicBrainz Info saved.' }); }

  // Any button here that names MusicBrainz Info: the pick is made in the details, so none opens the window.
  get musicBrainzInfoButtons() {
    return this.page.locator('#utility-problematic-detail').getByRole('button', { name: /MusicBrainz Info/ });
  }

  get musicBrainzAlbumLookupButton() {
    return this.page.locator('#utility-problematic-detail').getByRole('button', { name: 'Search MusicBrainz for the album', exact: true });
  }

  // The first album-level problem label, the height the tag display toggle matches.
  get firstAlbumProblemPill() { return this.page.locator(this.albumProblemPillSelector).first(); }

  // The rows the list wants loaded at its current place: the product's own read-ahead extent for this list.
  async readListReadAheadExtent() {
    // parity-check: allow-read-only-measurement-evaluate -- the product's read-ahead rule for the list's own viewport
    return this.page.locator(this.sidebarListSelector).evaluate((list) => (
      window.ProblematicFilesVirtualList.readAheadExtent({ offset: list.scrollTop, viewport: list.clientHeight })
    ));
  }

  async readDetectedTrackTable() {
    // parity-check: allow-read-only-measurement-evaluate -- one atomic snapshot of the rendered problem table
    return this.page.locator('#utility-problematic-detail').evaluate((detail, selectors) => {
      const text = (element) => String(element?.textContent || '').replace(/\s+/g, ' ').trim();
      const tables = Array.from(detail.querySelectorAll(selectors.table));
      return {
        tableCount: tables.length,
        headers: Array.from(tables[0]?.querySelectorAll(selectors.header) || []).map(text),
        rows: Array.from(detail.querySelectorAll(selectors.row)).map((row) => ({
          path: String(row.getAttribute('data-problematic-track-path') || ''),
          neighborAlbumKey: row.getAttribute('data-problematic-folder-neighbor'),
          label: text(row.querySelector('.utility-track-problem-file')),
          reasons: Array.from(row.querySelectorAll('[data-cdt-column="reason"] .alert-label')).map(text),
          values: text(row.querySelector('[data-cdt-column="suggested"]')),
          reasonLabelWidths: Array.from(row.querySelectorAll('[data-cdt-column="reason"] .alert-label'))
            .map((label) => label.getBoundingClientRect().width),
        })),
      };
    }, {
      table: this.trackProblemTableSelector,
      header: this.columnHeaderSelector,
      row: this.problematicTrackRowSelector.replace('#utility-problematic-detail ', ''),
    });
  }

  // A short search result keeps the list at its end, so behind it the page loads the search's own pages and the
  // artists, one page after another; without a search it loads the whole list. Read-only: nothing is left to load and
  // no page is on its way.
  async waitForRemainingPagesLoaded(options = {}) {
    await this.waitForPageCondition(() => {
      const utility = typeof state === 'undefined' ? null : state.utility;
      if (!utility || typeof problematicServerQuery !== 'function') return false;
      const query = problematicServerQuery().key;
      const listRead = query
        ? utility.problematicServerSearchSettledQuery === query && !utility.problematicServerSearchHasMore
        : utility.problematicFilesComplete === true;
      return listRead && utility.problematicArtistHasMore === false
        && !utility.problematicPageLoadPromise && !utility.problematicArtistLoadPromise;
    }, { timeout: options.timeout || 60000 });
  }

  async waitForSearchProjection(term, options = {}) {
    // Read-only: query state can change before the debounced DOM projection commits.
    await this.waitForPageCondition((expected) => {
      if (typeof state === 'undefined' || (state.utility?.searchQuery || '') !== expected.term) return false;
      if (typeof getFilteredProblematicAlbums !== 'function') return false;
      const keys = getFilteredProblematicAlbums().map(item => String(item.key));
      const list = document.querySelector(expected.listSelector);
      const count = document.querySelector('#utility-problematic-count');
      if (!list || !count || !keys.length || Number(count.textContent) !== keys.length) return false;
      const start = Number(list.dataset.problematicVirtualStart);
      const end = Number(list.dataset.problematicVirtualEnd);
      const mountedCount = Number(list.dataset.problematicMountedCount);
      if (!Number.isInteger(start) || !Number.isInteger(end)
        || start < 0 || end <= start || end > keys.length || mountedCount !== end - start) return false;
      const items = Array.from(list.querySelectorAll(expected.listItemSelector));
      if (expected.requireSettledRange) {
        const horizontal = list.dataset.problematicVirtualAxis === 'horizontal';
        const stride = horizontal && items.length > 1
          ? items[1].getBoundingClientRect().left - items[0].getBoundingClientRect().left
          : undefined;
        const range = window.ProblematicFilesVirtualList.calculateRange({
          count: keys.length,
          offset: horizontal ? list.scrollLeft : list.scrollTop,
          viewport: horizontal ? list.clientWidth : list.clientHeight,
          ...(stride > 0 ? { stride } : {}),
        });
        if (start !== range.start || end !== range.end) return false;
      }
      return items.length === mountedCount
        && items.every((item, index) => item.getAttribute('data-problematic-album-key') === keys[start + index]);
    }, { timeout: options.timeout || 60000 }, {
      term,
      requireSettledRange: Boolean(options.requireSettledRange),
      listSelector: this.sidebarListSelector,
      listItemSelector: this.listItemSelector,
    });
  }

  get sidebarListSelector() {
    return '#utility-problematic-list';
  }

  get activeListItemSelector() {
    return '[data-problematic-album-key].is-active';
  }

  get detailTitleSelector() {
    return '#utility-problematic-detail .utility-detail-title';
  }

  get detailScrollerSelector() {
    return '#utility-problematic-detail';
  }

  // What the details of an entry hold, for one read of them at a single moment.
  get detailPartSelectors() {
    return {
      alert: '.on-page-alert', title: '.utility-detail-title', folder: '[data-problematic-detail-folder]',
      labelRow: '.utility-album-problem-labels', label: '.utility-album-problem-labels .alert-label', button: 'button',
      errorToast: '#toast-layer .toast.is-error',
    };
  }

  get problematicTrackRowSelector() {
    return '#utility-problematic-detail [role="row"][data-cdt-row-key][data-problematic-track-path]';
  }

  get listEmptyStateSelector() {
    return '#utility-problematic-list .utility-empty-state';
  }

  get listItemTitleSelector() {
    return '.utility-list-item-title';
  }

  get listItemMetaSelector() {
    return '.utility-list-item-meta';
  }

  get listItemSubtitleSelector() {
    return '.utility-list-item-subtitle';
  }

  get listItemYearSelector() {
    return '.utility-list-item-year';
  }

  async readListItemMeta(item) {
    // parity-check: allow-read-only-measurement-evaluate -- read artist and always-visible year as distinct semantic fields
    return item.evaluate((element, selectors) => selectors
      .map(selector => String(element.querySelector(selector)?.textContent || '').trim())
      .filter(Boolean).join(' · '), [this.listItemSubtitleSelector, this.listItemYearSelector]);
  }

  get listItemIssuesSelector() {
    return '.utility-list-item-issues';
  }

  async waitForMutationRemovalWithoutSelection(expected, options = {}) {
    await this.waitForPageCondition((value) => {
      const list = document.querySelector(value.listSelector);
      if (!list || typeof list.querySelectorAll !== 'function') return false;
      const items = Array.from(list.querySelectorAll(value.itemSelector));
      const removed = items.find((item) => (
        item.getAttribute('data-problematic-album-key') === value.removedKey
      ));
      const previous = items.find((item) => (
        item.getAttribute('data-problematic-album-key') === value.previousKey
      ));
      const previousTop = previous
        ? previous.getBoundingClientRect().top - list.getBoundingClientRect().top : Number.NaN;
      const emptyDetail = document.querySelector(value.detailEmptyStateSelector);
      return !removed
        && !list.querySelector(value.activeSelector)
        && Boolean(emptyDetail?.offsetParent)
        && Math.abs(previousTop - Number(value.previousTop || 0)) <= 1
        && Math.abs(Number(list.scrollTop || 0) - Number(value.scrollTop || 0)) <= 1;
    }, { timeout: options.timeout || 90000 }, {
      ...expected,
      listSelector: this.sidebarListSelector,
      itemSelector: this.listItemSelector,
      activeSelector: this.activeListItemSelector,
      detailEmptyStateSelector: this.detailEmptyStateSelector,
    });
  }

  problematicTrackRowByTitle(trackTitle) {
    return this.page.locator(this.problematicTrackRowSelector).filter({
      hasText: String(trackTitle || '').trim(),
    }).first();
  }

  problematicTrackRowByPath(trackPath) {
    return this.page.locator(
      `${this.problematicTrackRowSelector}[data-problematic-track-path="${cssAttributeValue(trackPath)}"]`,
    ).first();
  }

  filenameForTrackRow(row) {
    return row.locator('[role="cell"][data-cdt-column="filename"]');
  }

  async readDetailFolders() {
    // parity-check: allow-read-only-measurement-evaluate -- one atomic snapshot of the rendered folder rows
    const rendered = await this.detailFolderRows.evaluateAll(rows => Object.fromEntries(rows.map(row => {
      const label = row.firstElementChild;
      const values = Array.from(row.querySelectorAll('[data-problematic-detail-folder]'));
      // Where the drawn text starts: an indent may be the value's padding, which leaves its box where the label's is.
      const textLeft = (node) => {
        const range = document.createRange();
        range.selectNodeContents(node);
        return range.getBoundingClientRect().left;
      };
      const labelLeft = label ? textLeft(label) : 0;
      return [row.getAttribute('data-problematic-detail-folders'), {
        label: String(label?.textContent || '').trim(),
        folders: values.map(folder => String(folder.textContent || '')),
        valuesIndented: values.length > 0 && values.every(folder => (
          textLeft(folder) > labelLeft
          && folder.getBoundingClientRect().top >= (label?.getBoundingClientRect().bottom ?? 0) - 1)),
        // Each folder starts below the one before it.
        onOwnLines: values.every((folder, index) => index === 0
          || folder.getBoundingClientRect().top >= values[index - 1].getBoundingClientRect().bottom - 1),
      }];
    })));
    // parity-check: allow-read-only-measurement-evaluate -- the selected entry's payload as the server sent it
    const payload = await this.page.evaluate(() => {
      // Not a pure read: this calls the app's own selection getter, which may fill the app's memo earlier than the app would.
      const album = typeof getSelectedProblematicAlbum === 'function' ? getSelectedProblematicAlbum() : null;
      return { hasAlbumFolders: Boolean(album && 'album_folders' in album),
        hasDuplicateFolders: Boolean(album && 'duplicate_folders' in album), allowed: album?.allowed_actions || {} };
    });
    return { rendered, payload };
  }

  /** Where a CUE sheet entry's info block, its Path label and its problem label start, in pixels. */
  async readCueSheetDetailLefts() {
    const left = async (locator) => (await locator.boundingBox())?.x ?? null;
    const folderRow = this.detailFolderRows.first();
    return {
      summary: await left(this.detailCueSheetSummary),
      pathLabel: await left(folderRow.locator('.utility-detail-meta-label')),
      problemLabel: await left(this.detailProblemReasons.first()),
    };
  }

  async readDetectedTrackRows() {
    // parity-check: allow-read-only-measurement-evaluate -- read one atomic snapshot of rendered track identities and reasons
    const rows = await this.detailTrackRows.evaluateAll(rendered => rendered.map(row => ({
      path: String(row.getAttribute('data-problematic-track-path') || ''),
      reasons: Array.from(row.querySelectorAll(
        '[role="cell"][data-cdt-column="reason"] [data-problem-exclusion-scope="file"]',
      )).map(reason => String(reason.textContent || '').trim()).filter(Boolean),
    })));
    // A row names its file by reference; its file name is that of the fixture file it names.
    const names = await trackFileNames(rows.map(row => row.path));
    return rows.map(row => ({ filename: names.get(row.path) || '', ...row }));
  }

  reasonsForTrackRow(row) {
    return row
      .locator('[role="cell"][data-cdt-column="reason"]')
      .locator('[data-problem-exclusion-scope="file"]');
  }

  get albumProblemPillSelector() {
    return '[data-album-problem-type]';
  }

  get albumProblemSectionSelector() {
    return '.utility-album-problem-labels';
  }

  get sectionHeadingSelector() {
    return 'h4';
  }

  get detectedProblemActionsSelector() {
    return '.utility-detected-actions';
  }

  get trackProblemSectionSelector() {
    return '.utility-detected-table';
  }

  get selectedProblemPillSelector() {
    return '.utility-problem-exclusion-pill[aria-pressed="true"]';
  }

  get mutationOverlaySelector() {
    return '#utility-problematic-detail .problematic-mutation-overlay';
  }

  get mutationSpinnerSelector() {
    return '.problematic-mutation-spinner';
  }

  get trackProblemTableSelector() {
    return '[data-cdt-frame="outline"][role="table"]';
  }

  get columnHeaderSelector() {
    return '[role="columnheader"]';
  }

  get reasonCellSelector() {
    return '[role="cell"][data-cdt-column="reason"]';
  }

  get keyedTableRowSelector() {
    return '[role="row"][data-cdt-row-key]';
  }

  get directTableCellSelector() {
    return ':scope > [role="cell"]';
  }

  get forbiddenDetectedProblemSelector() {
    return '.utility-file-type-chip, [data-cdt-column="number"], [data-cdt-action], [data-problem-row-menu], [data-row-exclude]';
  }

  albumProblemPill(reason) {
    const canonicalReason = this.page.locator(
      `[data-album-problem-type][data-problem-exclusion-reason="${cssAttributeValue(reason)}"]`,
    );
    const visibleReason = this.page.locator(this.albumProblemPillSelector).filter({
      hasText: exactNormalizedText(reason),
    });
    return canonicalReason.or(visibleReason).first();
  }

  // A row names its file by reference: find the rendered row whose reference names [filename].
  async fileProblemPill(filename, reason, { timeout = 60000 } = {}) {
    let reference = '';
    await expect.poll(async () => {
      reference = (await this.readDetectedTrackRows()).find(row => row.filename === filename)?.path || '';
      return reference;
    }, { timeout, intervals: [100, 250, 500] }).not.toBe('');
    return this.page.locator(`${this.problematicTrackRowSelector}[data-problematic-track-path="${cssAttributeValue(reference)}"]`)
      .locator('[data-problem-exclusion-scope="file"]')
      .filter({ hasText: exactNormalizedText(reason) })
      .first();
  }

  suggestedEditRowByKey(rowKey) {
    return this.page.locator(`#utility-problematic-detail [data-problem-suggestion-id="${cssAttributeValue(rowKey)}"]`);
  }

  async readRenderedSuggestions() {
    // parity-check: allow-read-only-measurement-evaluate -- observe actual proposal labels and their owning track rows
    return this.suggestedEditRows.evaluateAll(labels => labels.map(label => ({
      rowKey: label.getAttribute('data-problem-suggestion-id'),
      path: label.closest('[data-cdt-row-key]')?.getAttribute('data-problematic-track-path') || '',
      label: String(label.textContent || '').trim(),
      selected: label.getAttribute('aria-pressed') === 'true',
    })));
  }

  listItemByKey(key) {
    return this.page.locator(`${this.sidebarListSelector} [data-problematic-album-key="${cssAttributeValue(key)}"]`).first();
  }

  listItemByTitle(albumTitle) {
    return this.listItems.filter({
      has: this.page.locator(this.listItemTitleSelector).filter({ hasText: albumTitleWithOptionalYear(albumTitle) }),
    }).first();
  }

  listItemByKey(key) {
    return this.page.locator(`[data-problematic-album-key="${key}"]`).first();
  }

  // Every label of the selected album, MusicBrainz's too (``albumProblemPills`` are only those with an exception).
  get detailAlbumLabels() {
    return this.page.locator(['.utility-album-problem-labels', '.utility-album-problem-content']
      .map((place) => `#utility-problematic-detail ${place} .alert-label`).join(', '));
  }

  // The selected album's "MBID: Album not found" label (S5); list rows carry no issue line.
  get detailMusicBrainzHasNoInfoLabel() {
    return this.detailAlbumLabels.filter({ hasText: 'MBID: Album not found' });
  }
}
