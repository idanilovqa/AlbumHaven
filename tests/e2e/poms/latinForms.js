/** The Latin forms drawn beside a name or a title in its own script: on the album card and in Album Details. */
export class LatinForms {
  constructor(page) {
    this.detailsHeader = page.locator('#track-modal .album-details-header');
  }

  cardArtist(card) {
    return card.locator('.gallery-card__artist');
  }

  cardTitle(card) {
    return card.locator('.gallery-card__title-latin-inline');
  }

  // On a desktop the artist's Latin name is the name's hover text.
  detailsArtistName(artist) {
    return this.detailsHeader.locator('span[title]', { hasText: artist });
  }

  trackTitle(row) {
    return row.locator('.album-track-table__transliteration');
  }
}
