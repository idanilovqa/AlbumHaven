import { BasePage } from './basePage.js';

// Settings → Edits Queue (MusicBrainz Delivery 2): a table per Data Correction kind, and the controls line above them.
export class UtilityEditsQueueTab extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.rows = page.locator('[data-edits-queue-row]');
    this.controls = page.locator('.edits-queue-controls');
  }

  kindGroup(kind) {
    return this.page.locator(`[data-edits-queue-kind-group="${kind}"]`);
  }

  viewButton(name) {
    return this.controls.getByRole('button', { name, exact: true });
  }
}
