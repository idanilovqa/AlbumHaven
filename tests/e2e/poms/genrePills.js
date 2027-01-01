/** Genre pill lists on gallery cards and in Album Details, read as drawn. */
export class GenrePills {
  constructor(page) {
    this.page = page;
    this.cards = page.locator('#artist-groups .album-card');
    this.albumDetailsHeaderGenres = page.locator('#track-modal .album-details-header__genres');
    this.albumDetailsCoverGenres = page.locator('#track-modal [data-album-details-genres]');
    this.mobilePageSummary = page.locator('#mobile-page-summary');
    this.cardsWithoutGenres = this.cards.filter({ hasNot: page.locator('[data-metadata-pill-list]') });
    this.mobilePageSummaryGenres = this.mobilePageSummary.locator('[data-metadata-pill-list]');
  }

  card(title) {
    return this.cards.filter({ has: this.page.locator('.album-title-button').getByText(title, { exact: true }) }).first();
  }

  // The scope's pill list: the scope itself (the Album Details header list) or the one inside it.
  list(scope) {
    return scope.locator('xpath=self::*[@data-metadata-pill-list] | .//*[@data-metadata-pill-list]').first();
  }

  more(scope) {
    return this.list(scope).locator(':scope > [data-metadata-pill-more]');
  }

  // A card's label that names its first genre and opens the list of all.
  counted(scope) {
    return this.list(scope).locator(':scope > [data-metadata-pill-counted]');
  }

  // The card's track count, on the same line as its genre label.
  trackCount(card) {
    return card.locator('.track-count');
  }

  popover(scope) {
    return this.list(scope).locator(':scope > .ui-metadata-pill-popover');
  }

  // The card's first keyboard stop; its genre label is the next.
  artwork(card) {
    return card.locator('.album-card__artbox-trigger');
  }

  // A card's open genre list as drawn: its box, its label's, the card's, the boxes of the card's own details (artwork,
  // title, artist line, track count, length), whether every genre is on top where it is drawn, and the page's scroll.
  async readOpenCardList(card) {
    // parity-check: allow-read-only-measurement-evaluate -- read where one card's open genre list is drawn
    return card.evaluate((element) => {
      const box = (node) => {
        const rect = node.getBoundingClientRect();
        return { top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right };
      };
      const popover = element.querySelector('[data-metadata-pill-list] > .ui-metadata-pill-popover');
      return {
        list: box(popover),
        label: box(element.querySelector('[data-metadata-pill-counted]')),
        card: box(element),
        details: [...element.querySelectorAll('.album-artbox, .album-title, .album-subtitle, .track-count, .album-length')]
          .filter((node) => node.getClientRects().length).map(box),
        inSight: [...popover.children].every((pill) => {
          const rect = pill.getBoundingClientRect();
          return pill.contains(document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2));
        }),
        window: { width: document.documentElement.clientWidth, height: window.innerHeight },
        scroll: [...document.querySelectorAll('html, .shell-main-surface, #artist-groups')].map((node) => node.scrollTop),
      };
    });
  }

  // The pills a list shows on its line, the "…" pill's state, and the names its popover holds when open.
  // Playwright finds the list and measures it in two calls. Album Details can redraw its header between them, and a
  // replaced list measures as empty, so the list is found again only then: a drawn list with no pill reads as empty.
  async readList(scope) {
    let read;
    do read = await this.readConnectedList(scope); while (!read);
    return read;
  }

  // The list as drawn, or null when it was replaced before it was measured.
  async readConnectedList(scope) {
    // parity-check: allow-read-only-measurement-evaluate -- read the drawn pills of one genre list
    return this.list(scope).evaluate((list) => {
      if (!list.isConnected) return null;
      const shown = (element) => !element.hidden && element.getBoundingClientRect().width > 0;
      // The text as drawn: innerText follows a style's capitals, textContent does not.
      const drawnText = (element) => element.innerText.replace(/\s+/g, ' ').trim();
      const pills = [...list.querySelectorAll(':scope > .ui-metadata-pill:not([data-metadata-pill-more])')].filter(shown);
      const more = list.querySelector(':scope > [data-metadata-pill-more]');
      const popover = list.querySelector(':scope > .ui-metadata-pill-popover');
      const box = (element) => {
        const rect = element.getBoundingClientRect();
        return { top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right, height: rect.height };
      };
      return {
        pills: pills.map(drawnText),
        tops: pills.map((pill) => Math.round(pill.getBoundingClientRect().top)),
        compact: pills.every((pill) => pill.classList.contains('ui-metadata-pill--compact')),
        // Album Details: the size of the header's own labels.
        label: pills.every((pill) => pill.classList.contains('ui-metadata-pill--label')),
        // Each drawn pill shows its whole name and ends inside the list's line.
        whole: pills.every((pill) => pill.scrollWidth <= pill.clientWidth
          && pill.getBoundingClientRect().left >= list.getBoundingClientRect().left - 0.5
          && pill.getBoundingClientRect().right <= list.getBoundingClientRect().right + 0.5),
        hasMore: Boolean(more),
        more: more && shown(more) ? more.textContent.trim() : null,
        popover: popover ? [...popover.querySelectorAll('.ui-metadata-pill')].map(drawnText) : null,
        popoverBox: popover ? box(popover) : null,
        box: box(list),
      };
    });
  }

  // A card's box, its text block's box, its genre row's box, its first shown pill's box and the boxes of the track
  // count and the length.
  async readCardLayout(card) {
    // parity-check: allow-read-only-measurement-evaluate -- read one card's genre row geometry
    return card.evaluate((element) => {
      const box = (node) => {
        if (!node) return null;
        const rect = node.getBoundingClientRect();
        return { top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right, height: rect.height };
      };
      return {
        card: box(element),
        info: box(element.querySelector('.gallery-card-info')),
        genre: box(element.querySelector('.gallery-card__genre')),
        pill: box(element.querySelector('.gallery-card__genre [data-metadata-pill-list] > .ui-metadata-pill:not([hidden])')),
        tracks: box(element.querySelector('.track-count')),
        length: box(element.querySelector('.album-length')),
        rating: box([...element.querySelectorAll('.rating-text')].find((node) => node.getClientRects().length)),
      };
    });
  }

  // The Album Details header's line of labels as drawn: the year's text (where the layout puts it on this line),
  // the type and edition labels, each genre label and "…", each with its box's height and centre and its text's.
  async readAlbumDetailsLabelLine() {
    // parity-check: allow-read-only-measurement-evaluate -- read the drawn boxes of one header line's labels
    return this.page.locator('#track-modal .album-details-header').evaluate((header) => {
      const line = header.querySelector('.album-details-header__secondary, .album-details-header__tags');
      const read = (node, kind) => {
        const box = node.getBoundingClientRect();
        const range = document.createRange();
        range.selectNodeContents(node);
        const text = range.getBoundingClientRect();
        return { kind, height: box.height, centre: box.top + box.height / 2, textCentre: text.top + text.height / 2 };
      };
      const items = [];
      for (const node of line.children) {
        if (node.matches('[data-metadata-pill-list]')) {
          for (const pill of node.querySelectorAll(':scope > .ui-metadata-pill:not([hidden])')) {
            items.push(read(pill, pill.matches('[data-metadata-pill-more]') ? 'more' : 'genre'));
          }
        } else if (node.matches('.album-details-header__release-type')) items.push(read(node, 'type'));
        else if (node.matches('.album-details-header__tag')) items.push(read(node, 'edition'));
        else if (!node.className && node.textContent.trim()) items.push(read(node, 'year'));
      }
      return items;
    });
  }
}
