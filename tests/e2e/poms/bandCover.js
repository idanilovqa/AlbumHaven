/** The "(Band cover)" text of Album Details' track rows, read as drawn. */
export class BandCover {
  constructor(page) {
    this.page = page;
    this.rows = page.locator('#track-modal [data-track-row-path]');
    this.credits = page.locator('#track-modal .album-track-table__cover-of');
    this.coveredRows = this.rows.filter({ has: page.locator('.album-track-table__cover-of') });
  }

  // A row by the whole text its title shows (a covered row's includes the cover text).
  rowShowing(text) {
    const whole = new RegExp(`^\\s*${text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*$`);
    return this.rows.filter({ has: this.page.locator('.album-track-table__title', { hasText: whole }) });
  }

  creditsIn(row) {
    return row.locator('.album-track-table__cover-of');
  }

  // A covered row as drawn: its title's own text and box, the cover text, its lines and colour, and the boxes
  // that hold them.
  async readCoveredRow(row) {
    // parity-check: allow-read-only-measurement-evaluate -- read one drawn track row's title and cover text
    return row.evaluate((element) => {
      const box = (rect) => ({ top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right, height: rect.height });
      const title = element.querySelector('.album-track-table__title');
      const credit = title.querySelector('.album-track-table__cover-of');
      const text = (title.querySelector('.album-track-table__title-text') || title).firstChild;
      const range = document.createRange();
      range.selectNodeContents(text);
      return {
        title: text.textContent.trim(),
        titleBox: box(range.getBoundingClientRect()),
        titleCell: box(title.getBoundingClientRect()),
        titleColor: getComputedStyle(title).color,
        credit: credit.textContent.trim(),
        // A line holding only the space a wrapped text broke at draws nothing.
        creditLines: [...credit.getClientRects()].filter((line) => line.width > 1).map(box),
        creditColor: getComputedStyle(credit).color,
        row: box(element.getBoundingClientRect()),
      };
    });
  }
}
