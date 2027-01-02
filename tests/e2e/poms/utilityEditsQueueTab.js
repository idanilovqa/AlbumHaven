import { BasePage } from './basePage.js';
import { StartupProgress } from './startupProgress.js';

const ROW = '[data-edits-queue-row]';
const KIND_GROUP = '[data-edits-queue-kind-group]';
// A kind's line while its first changes are being read.
const KIND_LOADING = '[data-edits-queue-kind-loading]:not([hidden])';
const MANUAL_EDIT = { selector: '.ui-status-badge', hasText: /^Manual edit$/ };

// Settings → Edits Queue (MusicBrainz Delivery 2): one page, a table per Data Correction kind under the controls line.
export class UtilityEditsQueueTab extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.rows = page.locator(ROW);
    this.controls = page.locator('.edits-queue-controls');
    this.body = page.locator('.edits-queue-body');
    // The queue's own line while it is being read as a whole.
    this.loadingLine = this.body.locator('.utility-empty-state:not([data-edits-queue-kind-loading])')
      .filter({ hasText: 'Loading the Edits Queue' });
    // Rows of the user's own Edit Tags saves, which the server never answered.
    this.manualEditRows = page.locator(ROW).filter({ has: page.locator(MANUAL_EDIT.selector, { hasText: MANUAL_EDIT.hasText }) });
    this.openKindGroups = page.locator(`${KIND_GROUP}[open]`);
    this.kindGroups = page.locator(KIND_GROUP);
    this.writeButton = page.locator('[data-edits-queue-write]');
    // The search box in the controls line (the shared search field), and the tables it filters.
    this.searchInput = this.controls.locator('input[type="search"]');
    this.searchClearButton = this.controls.locator('[data-search-clear]');
    this.tables = page.locator('.edits-queue-tables');
    // The filter: its button in the controls line and its menu of states and sections. No line over the list repeats it.
    this.filterButton = this.controls.getByRole('button', { name: 'Filters', exact: true });
    this.filterMenu = page.getByRole('listbox', { name: 'Filters' });
    this.filteredLine = page.locator('[data-edits-queue-filtered]');
    this.filterClearButton = page.getByRole('button', { name: 'Clear filter', exact: true });
    // What a search says when it lists only a part of what it found.
    this.searchPartialNotice = page.locator('[data-edits-queue-partial]');
    this.stateBadges = page.locator(`${ROW} [data-cdt-column="actions"] .ui-status-badge`);
    this.clearAppliedButton = page.locator('[data-edits-queue-clear-applied]');
    // Undo in the controls line: the whole queue, or the selection with its number.
    this.undoSelectionButton = page.locator('[data-edits-queue-top-action="undo"]');
    // The progress of a decision over changes the page has not read.
    this.decidingProgress = page.locator('[data-edits-queue-deciding]');
    // An album in one file's Split dialog (the shared app form dialog), and its table of new files.
    this.splitDialog = page.locator('#app-form-modal');
    this.splitDialogFiles = this.splitDialog.locator('[data-cdt-column="file"]');
    // The write run's notification card and the run's closing toast.
    this.writeCard = page.locator('[data-open-musicbrainz-write-run]');
    this.toasts = page.locator('#toast-layer .toast');
    this.player = page.locator('.global-player');
    // What the queue scrolls in: the Settings detail pane or, on a phone, the page outlet Settings opens in. There
    // that pane is as tall as its list and never scrolls itself.
    this.scrollArea = page.locator('#mobile-page-outlet:has(> #utility-modal), '
      + ':not(#mobile-page-outlet) > #utility-modal #utility-problematic-detail');
    this.startupCover = new StartupProgress(page).overlay;
    // For read-only measurements in the page: a row, and the cells every row fills in.
    this.selectors = {
      shownTab: '#utility-modal[data-active-tab="edits-queue"]',
      row: ROW,
      kindGroup: KIND_GROUP,
      kindLoading: KIND_LOADING,
      controls: '.edits-queue-controls',
      filledCells: ['artist', 'album', 'field', 'change'].map((column) => `[data-cdt-column="${column}"]`),
    };
  }

  kindGroup(kind) {
    return this.page.locator(`${KIND_GROUP}[data-edits-queue-kind-group="${kind}"]`);
  }

  // A choice of the filter's menu, by the name it starts with (its number follows).
  filterOption(name) {
    return this.filterMenu.getByRole('option', { name: new RegExp(`^${name.replace(/[.*+?^${}()|[\]\\]/gu, '\\$&')}`, 'u') });
  }

  filterNumber(name) {
    return this.filterOption(name).locator('.utility-problem-filter-count');
  }

  kindRows(kind) {
    return this.kindGroup(kind).locator(ROW);
  }

  // A kind's rows from the user's own Edit Tags saves.
  manualEditRowsIn(kind) {
    return this.kindRows(kind).filter({ has: this.page.locator(MANUAL_EDIT.selector, { hasText: MANUAL_EDIT.hasText }) });
  }

  // A row's cell naming its song and what the app shows and the file holds.
  rowTrackCell(row) {
    return row.locator('[data-cdt-column="track"]');
  }

  // A row's state badge beside its buttons (Applied, Undone).
  rowStateBadge(row) {
    return row.locator('[data-cdt-column="actions"] .ui-status-badge');
  }

  // The state badges of a kind's rows.
  kindStateBadges(kind) {
    return this.rowStateBadge(this.kindGroup(kind));
  }

  // The heading a track order row once opened its moves with: none, as they show at once.
  trackOrderSummary(row) {
    return row.locator('.edits-queue-order summary');
  }

  // The moves a track order row lists: those of the layout on screen. Nothing opens them.
  trackOrderMoves(row) {
    return row.locator('.edits-queue-order__moves > li').filter({ visible: true });
  }

  // Where a row takes a press for the selection: a cell without a button.
  rowSelectionCell(row) {
    return row.locator('[data-cdt-column="field"], [data-cdt-column="summary"]').filter({ visible: true }).first();
  }

  kindRowActions(kind) {
    return this.kindGroup(kind).locator('[data-edits-queue-row-action]');
  }

  // Under a kind whose changes could not be read.
  kindReadAgainButton(kind) {
    return this.kindGroup(kind).getByRole('button', { name: 'Try again', exact: true });
  }

  kindSummary(kind) {
    return this.summaryOf(this.kindGroup(kind));
  }

  kindTitle(kind) {
    return this.kindSummary(kind).locator('.album-track-table__disc-title');
  }

  summaryOf(section) {
    return section.locator(':scope > summary');
  }

  rowById(id) {
    return this.page.locator(this.rowSelector(id));
  }

  rowSelector(id) {
    return `${ROW}[data-edits-queue-row="${String(id).replace(/["\\]/g, '\\$&')}"]`;
  }

  viewButton(name) {
    return this.controls.getByRole('button', { name, exact: true });
  }
}
