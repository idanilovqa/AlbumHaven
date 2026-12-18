import { BasePage } from './basePage.js';
import { UtilityMainBody } from './utilityMainBody.js';

const ROW = '[data-edits-queue-row]';
const KIND_GROUP = '[data-edits-queue-kind-group]';

// Settings → Edits Queue (MusicBrainz Delivery 2): a table per Data Correction kind, and the controls line above them;
// the MusicBrainz Look Up tab lists the waiting look ups.
export class UtilityEditsQueueTab extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.rows = page.locator(ROW);
    this.controls = page.locator('.edits-queue-controls');
    this.body = page.locator('.edits-queue-body');
    this.lookups = page.locator('.edits-queue-body .edits-queue-entry[data-edits-queue-lookup]');
    this.openKindGroups = page.locator(`${KIND_GROUP}[open]`);
    this.kindGroups = page.locator(KIND_GROUP);
    this.writeButton = page.locator('[data-edits-queue-write]');
    this.player = page.locator('.global-player');
    // The Settings detail pane the queue scrolls in.
    this.scrollArea = new UtilityMainBody(page, testInfo).detail;
    // For read-only measurements in the page: a row, and the cells every row fills in.
    this.selectors = {
      row: ROW,
      controls: '.edits-queue-controls',
      filledCells: ['artist', 'album', 'field', 'change'].map((column) => `[data-cdt-column="${column}"]`),
    };
  }

  tab(name) {
    return this.page.getByRole('tab', { name, exact: true });
  }

  // Applied automatically / Waiting for approval.
  section(name) {
    return this.page.getByRole('tab', { name, exact: true });
  }

  kindGroup(kind) {
    return this.page.locator(`${KIND_GROUP}[data-edits-queue-kind-group="${kind}"]`);
  }

  kindRows(kind) {
    return this.kindGroup(kind).locator(ROW);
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

  removeLookUpButton(title) {
    return this.body.getByRole('button', { name: `Remove ${title} from the queue` });
  }

  viewButton(name) {
    return this.controls.getByRole('button', { name, exact: true });
  }
}
