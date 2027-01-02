/** What an album shows on its gallery card and in Album Details, on desktop and on a phone. Locators only. */
export class ShownAlbums {
  constructor(page) {
    this.page = page;
    this.cards = page.locator('#artist-groups .album-card');
    // The start-up screen, which fades out over the loaded page.
    this.startUp = page.locator('[data-startup-progress]');
    // Album Details names its album in the dialog's header on desktop, in the page's header or beside the cover on a phone.
    this.detailsTitle = page.locator(':is(#track-modal-title, #mobile-page-title, #mobile-album-identity-title):visible').first();
    this.table = page.locator('#track-modal .album-track-table');
    this.discs = this.table.locator('.album-track-table__disc').filter({ has: page.locator('.album-track-table__row') });
    this.discHeadings = this.table.locator('.album-track-table__disc-heading');
    this.rows = this.table.locator('.album-track-table__row');
    this.editionTabs = page.locator('#track-modal-tabs [role="tab"]');
    this.selectedEditionTab = page.locator('#track-modal-tabs [role="tab"][aria-selected="true"]');
    this.otherEditionTab = page.locator('#track-modal-tabs [role="tab"][aria-selected="false"]');
    // The app's own small label for a name its box cuts.
    this.nameLabel = page.locator('.hover-label');
    this.pageTitle = page.locator('#mobile-page-title');
    this.headerCover = page.locator('#mobile-page-cover');
    this.headerLine = page.locator('#mobile-page-summary');
  }

  /** The parts of the open album that are scrolled away from their start; none when it stands at its top. */
  albumScrolled() {
    // parity-check: allow-read-only-measurement-evaluate -- which scrollers of the open album are away from their start
    return this.page.evaluate(() => [...document.querySelectorAll('#mobile-page-outlet, #track-modal, #track-modal *')]
      .filter((node) => node.scrollTop > 0).map((node) => `${node.localName}#${node.id}.${node.className}: ${Math.round(node.scrollTop)}`));
  }

  /** Where a phone page's header has its small cover and the line under its title end, in whole pixels. */
  async headerCoverAndLine() {
    const [cover, line] = await Promise.all([this.headerCover.boundingBox(), this.headerLine.boundingBox()]);
    return { coverEnd: Math.round(cover.y + cover.height), lineEnd: Math.round(line.y + line.height) };
  }

  /** Whether the element's box cuts its own text. */
  cutsItsText(locator) {
    // parity-check: allow-read-only-measurement-evaluate -- compare an element's text width with its box
    return locator.evaluate((node) => node.scrollWidth > node.clientWidth + 1 || node.scrollHeight > node.clientHeight + 1);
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

  /** Where a card's title and edition stand: the title's box, the lines of the title's name that show and how many
   * lines the whole name needs, each line the edition takes, and the width the edition and a space need on one line. */
  cardEditionPlacement(card) {
    // parity-check: allow-read-only-measurement-evaluate -- read the boxes of a card's title and edition
    return card.locator('.album-title-button').evaluate((button) => {
      const name = button.querySelector('.gallery-card__title-name');
      const edition = button.querySelector('.gallery-card__edition');
      const rect = ({ left, right, top, bottom }) => ({ left, right, top, bottom });
      const editionLines = [...edition.getClientRects()].map(rect);
      // The name's text line by line; a name cut at two lines keeps its further lines laid out under the cut.
      const text = document.createRange();
      text.selectNodeContents(name);
      const lines = [];
      for (const piece of text.getClientRects()) {
        const line = lines.find((known) => Math.abs(known.top - piece.top) < 2);
        if (line) [line.left, line.right] = [Math.min(line.left, piece.left), Math.max(line.right, piece.right)];
        else lines.push(rect(piece));
      }
      const cut = Math.min(name.getBoundingClientRect().bottom, button.getBoundingClientRect().bottom);
      const nameLines = lines.filter((line) => line.top < cut - 2);
      return {
        title: rect(button.getBoundingClientRect()),
        nameLines,
        nameLineCount: lines.length,
        nameLastLine: nameLines.at(-1),
        editionLines,
        // Its pieces' widths together; a space is about three tenths of the font's size.
        editionWidth: editionLines.reduce((width, line) => width + line.right - line.left, 0),
        spaceWidth: parseFloat(getComputedStyle(edition).fontSize) * 0.3,
      };
    });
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

  /** What is drawn on and just under a credited name: its box, four pixels deeper, as a picture. */
  async drawnName(name) {
    const box = await name.boundingBox();
    return this.page.screenshot({ clip: { x: box.x, y: box.y, width: box.width, height: box.height + 4 } });
  }

  /** What is drawn in the gap between a credited name's two words, as a picture two pixels wide, over every pixel
   *  row its credit line touches and one more: the line's box ends inside its last row, where the underline is.
   *  An underline crosses the gap, and nothing else is drawn there. */
  async drawnWordGap(row, name) {
    const line = await this.credit(row).boundingBox();
    // parity-check: allow-read-only-measurement-evaluate -- read where the space between a name's two words is drawn
    const gap = await name.evaluate((node) => {
      const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
      for (let text = walker.nextNode(); text; text = walker.nextNode()) {
        const at = text.data.indexOf(' ');
        if (at < 0) continue;
        const range = document.createRange();
        range.setStart(text, at);
        range.setEnd(text, at + 1);
        const rect = range.getBoundingClientRect();
        return rect.x + rect.width / 2;
      }
      return null;
    });
    const top = Math.floor(line.y);
    return this.page.screenshot({ clip: { x: Math.round(gap) - 1, y: top, width: 2, height: Math.ceil(line.y + line.height) - top + 1 } });
  }

  /** What is drawn on a credited name's top or bottom edge: the two pixel rows of its box there, as a picture. */
  async drawnEdge(name, edge) {
    const box = await name.boundingBox();
    const y = edge === 'top' ? Math.floor(box.y) : Math.ceil(box.y + box.height) - 2;
    return this.page.screenshot({ clip: { x: box.x, y, width: box.width, height: 2 } });
  }

  /** Puts a finger on the middle of a credited name and keeps it there. Returns what takes the finger away as a
   *  touch the page cancels, which presses nothing. */
  async touchHold(name) {
    const box = await name.boundingBox();
    const session = await this.page.context().newCDPSession(this.page);
    const point = { x: Math.round(box.x + box.width / 2), y: Math.round(box.y + box.height / 2), id: 0 };
    await session.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [point] });
    return async () => {
      await session.send('Input.dispatchTouchEvent', { type: 'touchCancel', touchPoints: [] });
      await session.detach();
    };
  }

  /** A credited name that opens its gallery. */
  creditLink(row, name) {
    return this.credit(row).getByRole('button', { name, exact: true });
  }
}
