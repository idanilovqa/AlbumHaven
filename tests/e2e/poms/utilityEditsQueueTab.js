import { BasePage } from './basePage.js';

// Settings → Edits Queue (MusicBrainz Delivery 2): a table per Data Correction kind, and the controls line above them;
// the MusicBrainz Look Up tab lists the waiting look ups.
export class UtilityEditsQueueTab extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.rows = page.locator('[data-edits-queue-row]');
    this.controls = page.locator('.edits-queue-controls');
    this.body = page.locator('.edits-queue-body');
    this.lookups = page.locator('.edits-queue-body .edits-queue-entry[data-edits-queue-lookup]');
  }

  tab(name) {
    return this.page.getByRole('tab', { name, exact: true });
  }

  kindGroup(kind) {
    return this.page.locator(`[data-edits-queue-kind-group="${kind}"]`);
  }

  viewButton(name) {
    return this.controls.getByRole('button', { name, exact: true });
  }
}
