/** The places a gallery names an artist: its header, the headings over groups of cards, the cards, the artist list. */
export class GalleryArtistNames {
  constructor(page) {
    this.page = page;
    this.header = page.locator('[data-gallery-bar-instance="gallery"] [data-gallery-context-name]');
    this.headings = page.locator('#artist-groups .family-artist-header .artist-name');
    this.cards = page.locator('#artist-groups .album-card');
    this.cardArtists = this.cards.locator('.gallery-card__artist');
  }

  card(title) {
    return this.cards.filter({ has: this.page.locator('.album-title-button').getByText(title, { exact: true }) }).first();
  }

  cardArtist(card) {
    return card.locator('.gallery-card__artist');
  }

  /** The headings that read exactly this name. */
  headingsNamed(name) {
    return this.headings.filter({ hasText: new RegExp(`^\\s*${name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*$`) });
  }

  /** The artist list's entries for this artist. */
  listEntries(artist) {
    return this.page.locator(`#sidebar-list [data-sidebar-artist=${JSON.stringify(artist)}]`);
  }
}
