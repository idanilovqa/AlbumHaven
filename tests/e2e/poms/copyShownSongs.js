/** Album Details' copy tabs and the songs the shown copy lists, read as drawn. */
export class CopyShownSongs {
  constructor(page) {
    this.page = page;
    this.tabs = page.locator('#track-modal-duplicate-tabs [data-track-duplicate-source-index]');
    this.rows = page.locator('#track-modal [data-track-row-path]');
    this.coverTexts = page.locator('#track-modal .album-track-table__cover-of');
    this.guestLines = page.locator('#track-modal .album-track-table__secondary');
    // The loading screen a page load shows: while it is up it covers the whole page, and clicks pass through it.
    this.startUp = page.locator('[data-startup-progress]');
  }

  tab(index) {
    return this.tabs.nth(index);
  }

  // The folder a copy's tab names: its tooltip. A listed file is named by a reference, not by its place on disk.
  async folderOf(index) {
    return (await this.tab(index).getAttribute('title')) || '';
  }

  // Each listed song in order: its file's reference, the title's own text, the cover text and the guest line.
  async readSongs() {
    // parity-check: allow-read-only-measurement-evaluate -- read the drawn track rows' titles, cover texts and guests
    return this.rows.evaluateAll((rows) => rows.map((row) => {
      const title = row.querySelector('.album-track-table__title');
      const text = (element) => (element?.textContent || '').replace(/\s+/g, ' ').trim();
      return {
        path: row.getAttribute('data-track-row-path') || '',
        title: ((title?.querySelector('.album-track-table__title-text') || title)?.firstChild?.textContent || '').trim(),
        cover: text(title?.querySelector('.album-track-table__cover-of')),
        guest: text(title?.querySelector('.album-track-table__secondary')),
      };
    }));
  }
}
