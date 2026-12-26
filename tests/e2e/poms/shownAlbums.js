/** What an album shows on its gallery card and in Album Details, on desktop and on a phone. Locators only. */
export class ShownAlbums {
  constructor(page) {
    this.page = page;
    this.cards = page.locator('#artist-groups .album-card');
    // Album Details names its album in the dialog's header on desktop, in the page's header or beside the cover on a phone.
    this.detailsTitle = page.locator(':is(#track-modal-title, #mobile-page-title, #mobile-album-identity-title):visible').first();
    this.table = page.locator('#track-modal .album-track-table');
    this.discs = this.table.locator('.album-track-table__disc').filter({ has: page.locator('.album-track-table__row') });
    this.discHeadings = this.table.locator('.album-track-table__disc-heading');
    this.rows = this.table.locator('.album-track-table__row');
  }

  /** The card whose title line reads exactly `text` ("Title" or "Title (Edition)"). */
  card(text) {
    const whole = new RegExp(`^\\s*${text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*$`);
    return this.cards.filter({ has: this.page.locator('.album-title-button').filter({ hasText: whole }) });
  }

  cardTitleName(card) {
    return card.locator('.gallery-card__title-name');
  }

  cardEdition(card) {
    return card.locator('.gallery-card__edition');
  }

  discNumbers(index) {
    return this.discs.nth(index).locator('.album-track-table__row .album-track-table__number');
  }

  discTitles(index) {
    return this.discs.nth(index).locator('.album-track-table__row .album-track-table__title');
  }

  rowTitles() {
    return this.rows.locator('.album-track-table__title');
  }

  credit(row) {
    return row.locator('.album-track-table__secondary');
  }

  rowTitle(row) {
    return row.locator('.album-track-table__title');
  }

  /** A credited name with no artist in the library: plain text that says so. */
  creditOutside(row, name) {
    return this.credit(row).locator('span[title="Not in your library"]', { hasText: name });
  }

  creditGuests(row) {
    return this.credit(row).locator('.album-track-table__credit-guest');
  }
}
