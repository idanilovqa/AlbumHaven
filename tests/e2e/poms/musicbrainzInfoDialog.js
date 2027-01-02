import { BasePage } from './basePage.js';

// MusicBrainz Info (MusicBrainz Delivery 2, U8): the album menu's shared form dialog.
export class MusicBrainzInfoDialog extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.dialog = page.locator('#app-form-modal');
    this.title = this.dialog.locator('#app-form-title');
    this.save = this.dialog.locator('#app-form-submit');
    this.close = this.dialog.locator('#app-form-close');
    // Why a save was refused, in the shared dialog's own place for it.
    this.saveError = this.dialog.locator('#app-form-error');
    this.reference = this.dialog.locator('[data-musicbrainz-info-reference]');
    this.openPage = this.dialog.locator('[data-musicbrainz-info-action] [data-open-musicbrainz-url]');
    this.helper = this.dialog.locator('[data-musicbrainz-info-helper]');
    this.result = this.dialog.locator('[data-musicbrainz-info-result]');
    this.headings = this.dialog.locator('.utility-section-heading');
    this.lines = this.dialog.locator('.musicbrainz-info__line');
    this.alerts = this.dialog.locator('.on-page-alert');
    this.candidateRows = this.dialog.locator('#musicbrainz-info-candidates .compact-data-table-row');
    this.savedToast = page.locator('#toast-layer .toast').filter({ hasText: 'MusicBrainz Info saved.' });
  }

  candidateChoice(name) {
    return this.candidateRows.getByRole('radio', { name: `Select ${name}`, exact: true });
  }

  // The window's laid-out width, and every part of it wider than its own box: a cut field or line, a table or the
  // window itself scrolling sideways.
  async measureFit() {
    // parity-check: allow-read-only-measurement-evaluate -- the shared dialog's width and its parts' overflow
    return this.dialog.evaluate((modal) => {
      const box = modal.querySelector('.confirm-modal-dialog');
      const parts = [box, modal.querySelector('#app-form-content'), ...modal.querySelectorAll(
        '[data-musicbrainz-info-reference], .musicbrainz-info__line, .on-page-alert, .compact-data-table')];
      return {
        width: Math.round(box.getBoundingClientRect().width),
        overflowing: parts.filter((part) => part && part.scrollWidth > part.clientWidth + 1)
          .map((part) => part.id || String(part.className)),
      };
    });
  }

  // A line's words and links, each its own element.
  lineParts(line) {
    return line.locator(':scope > *');
  }
}
