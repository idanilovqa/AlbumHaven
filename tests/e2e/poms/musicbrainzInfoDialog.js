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

  // Another session's saves of the album while this window is open: ``reference`` is saved, then taken away again.
  // Each is the app's own request; the statuses are returned.
  async saveAndUnlinkElsewhere(albumKey, reference) {
    return this.page.evaluate(async ({ key, value }) => {
      const address = '/api/musicbrainz/albums/identity';
      const headers = { 'Content-Type': 'application/json', Accept: 'application/json' };
      const statuses = [];
      for (const change of [{ reference: value }, { clear: true }]) {
        const info = await (await fetch(`${address}?album_key=${encodeURIComponent(key)}`, { headers })).json();
        const answer = await fetch(address, { method: 'PUT', headers,
          body: JSON.stringify({ album_key: key, revision: info.revision, ...change }) });
        statuses.push(answer.status);
      }
      return statuses;
    }, { key: albumKey, value: reference });
  }

  // A line's words and links, each its own element.
  lineParts(line) {
    return line.locator(':scope > *');
  }
}
