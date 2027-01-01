import { BasePage } from './basePage.js';

// MusicBrainz Info (MusicBrainz Delivery 2, U8): the album menu's shared form dialog.
export class MusicBrainzInfoDialog extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.dialog = page.locator('#app-form-modal');
    this.title = this.dialog.locator('#app-form-title');
    this.save = this.dialog.locator('#app-form-submit');
    this.close = this.dialog.locator('#app-form-close');
    this.reference = this.dialog.locator('[data-musicbrainz-info-reference]');
    this.openPage = this.dialog.locator('[data-detail-link-field="musicbrainz-album"] [data-detail-link-open] a');
    this.helper = this.dialog.locator('[data-detail-link-field="musicbrainz-album"] [data-detail-link-helper]');
    this.result = this.dialog.locator('[data-musicbrainz-info-result]');
    this.headings = this.dialog.locator('.utility-section-heading');
    this.lines = this.dialog.locator('.musicbrainz-info__line');
    this.factRows = this.dialog.locator('.fact-sheet .compact-data-table-row');
    this.alerts = this.dialog.locator('.on-page-alert');
    this.candidateRows = this.dialog.locator('#musicbrainz-info-candidates .compact-data-table-row');
    this.savedToast = page.locator('#toast-layer .toast').filter({ hasText: 'MusicBrainz Info saved.' });
  }

  // One row of a release's sheet: what it tells, and its value.
  factParts(row) {
    return { name: row.locator('.fact-sheet__name'), value: row.locator('.fact-sheet__value') };
  }

  // A line's words and links, each its own element.
  lineParts(line) {
    return line.locator(':scope > *');
  }
}
