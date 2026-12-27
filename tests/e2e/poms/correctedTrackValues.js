/** Album Details' track rows that show a corrected title or a corrected artist's credit line, read as drawn. */
export class CorrectedTrackValues {
  constructor(page) {
    this.page = page;
    this.rows = page.locator('#track-modal [data-track-row-path]');
    this.matchedRows = page.locator('#track-modal [data-track-row-path][data-track-search-match="true"]');
  }

  // A row by the title its title span shows: the title is a text of its own, before any credit line in the same span.
  rowShowing(title) {
    return this.rows.filter({ has: this.page.locator('.album-track-table__title').locator(`text=${JSON.stringify(title)}`) });
  }

  creditLine(row) {
    return row.locator('.album-track-table__secondary');
  }

  // A credited name that opens its gallery.
  creditLink(row, name) {
    return this.creditLine(row).getByRole('button', { name, exact: true });
  }

  // A credited name the library has no gallery for: text with a tooltip.
  creditOutsideLibrary(row, name) {
    return this.creditLine(row).locator('span[title="Not in your library"]', { hasText: name });
  }

  // The line's box against its title's: under the title, inside the row.
  async readCreditPlace(row) {
    // parity-check: allow-read-only-measurement-evaluate -- read one drawn track row's title and credit line boxes
    return row.evaluate((element) => {
      const box = (rect) => ({ top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right });
      const title = element.querySelector('.album-track-table__title');
      const text = (title.querySelector('.album-track-table__title-text') || title).firstChild;
      const range = document.createRange();
      range.selectNodeContents(text);
      return {
        title: box(range.getBoundingClientRect()),
        credit: box(element.querySelector('.album-track-table__secondary').getBoundingClientRect()),
        row: box(element.getBoundingClientRect()),
      };
    });
  }
}
