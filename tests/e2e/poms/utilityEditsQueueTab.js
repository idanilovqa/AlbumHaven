import { BasePage } from './basePage.js';
import { StartupProgress } from './startupProgress.js';

const ROW = '[data-edits-queue-row]';
const KIND_GROUP = '[data-edits-queue-kind-group]';
const MANUAL_EDIT = { selector: '.ui-status-badge', hasText: /^Manual edit$/ };

// Settings → Edits Queue (MusicBrainz Delivery 2): one page, a table per Data Correction kind under the controls line.
export class UtilityEditsQueueTab extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.rows = page.locator(ROW);
    this.controls = page.locator('.edits-queue-controls');
    // The Flat view: its one table, and the line above it with the number of its changes.
    this.flatRows = page.locator(`#edits-queue-flat ${ROW}`);
    this.flatCount = page.locator('[data-edits-queue-flat-count]');
    this.body = page.locator('.edits-queue-body');
    // Rows of the user's own Edit Tags saves, which the server never answered.
    this.manualEditRows = page.locator(ROW).filter({ has: page.locator(MANUAL_EDIT.selector, { hasText: MANUAL_EDIT.hasText }) });
    this.openKindGroups = page.locator(`${KIND_GROUP}[open]`);
    this.kindGroups = page.locator(KIND_GROUP);
    this.writeButton = page.locator('[data-edits-queue-write]');
    // The search box in the controls line (the shared search field), and the tables it filters.
    this.searchInput = this.controls.locator('input[type="search"]');
    this.searchClearButton = this.controls.locator('[data-search-clear]');
    this.tables = page.locator('.edits-queue-tables');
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
      row: ROW,
      controls: '.edits-queue-controls',
      // What names a change in the Flat view: its artist, its album and its new value.
      nameCells: ['artist', 'album', 'change'].map((column) => `[data-cdt-column="${column}"]`),
      filledCells: ['artist', 'album', 'field', 'change'].map((column) => `[data-cdt-column="${column}"]`),
    };
  }

  kindGroup(kind) {
    return this.page.locator(`${KIND_GROUP}[data-edits-queue-kind-group="${kind}"]`);
  }

  kindRows(kind) {
    return this.kindGroup(kind).locator(ROW);
  }

  // A kind's rows from the user's own Edit Tags saves.
  manualEditRowsIn(kind) {
    return this.kindRows(kind).filter({ has: this.page.locator(MANUAL_EDIT.selector, { hasText: MANUAL_EDIT.hasText }) });
  }

  // A row's state badge beside its buttons (Applied, Undone).
  rowStateBadge(row) {
    return row.locator('[data-cdt-column="actions"] .ui-status-badge');
  }

  // Where a row takes a press for the selection: a cell without a button.
  rowSelectionCell(row) {
    return row.locator('[data-cdt-column="field"], [data-cdt-column="summary"]').filter({ visible: true }).first();
  }

  kindRowActions(kind) {
    return this.kindGroup(kind).locator('[data-edits-queue-row-action]');
  }

  kindSummary(kind) {
    return this.kindGroup(kind).locator(':scope > summary');
  }

  rowSelector(id) {
    return `${ROW}[data-edits-queue-row="${String(id).replace(/["\\]/g, '\\$&')}"]`;
  }

  viewButton(name) {
    return this.controls.getByRole('button', { name, exact: true });
  }
}
