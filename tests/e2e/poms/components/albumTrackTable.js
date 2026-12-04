export class AlbumTrackTable {
  constructor(root) {
    this.root = root.locator('.album-track-table');
    this.tables = this.root.locator('.compact-data-table');
    this.rows = this.root.locator('.album-track-table__row');
    this.discHeadings = this.root.locator('.album-track-table__disc-heading');
    this.totals = this.root.locator('.album-track-table__total');
    this.summaryLines = this.totals.locator(':scope > *');
    this.total = this.root.locator('.album-track-table__frame > .album-track-table__total');
    this.aggregateTotal = this.root.locator('.album-track-table__aggregate-total');
    this.mainTotal = this.root.locator('.album-track-table__main-total');
    this.mainTotalDisc = this.root.locator('.album-track-table__disc:has(> .album-track-table__total)');
    this.mainTotalDiscHeadings = this.mainTotalDisc.locator('.album-track-table__disc-heading');
    this.bonusTotal = this.root.locator('.album-track-table__bonus-total');
    this.playButtons = this.root.locator('.album-track-table__play');
    this.playingRows = this.root.locator('.album-track-table__row--playing');
    this.rowNumbers = this.rows.locator('.album-track-table__number');
    this.problemHeaders = this.tables.locator('.compact-data-table-header [data-cdt-column="problem"][aria-hidden="true"]');
    this.problemCells = this.rows.locator('[data-cdt-column="problem"]');
    this.durationCells = this.rows.locator('[data-cdt-column="duration"]');
    this.secondTableHeaders = this.tables.nth(1).locator('[role="columnheader"]');
    this.discHeadingsInsideTables = this.tables.locator('.album-track-table__disc-heading');
  }

  // A row's height and the gap between its title text and its second line (artist • year), when it has one.
  async readRowGeometry(row) {
    // parity-check: allow-read-only-measurement-evaluate -- read the settled geometry of one rendered row
    return row.evaluate((node) => {
      const rowHeight = node.getBoundingClientRect().height;
      const title = node.querySelector('.album-track-table__title');
      const secondary = node.querySelector('.album-track-table__secondary > span');
      if (!title?.firstChild || !secondary) return { rowHeight, gap: null };
      const titleText = document.createRange();
      titleText.selectNodeContents(title.firstChild);
      const secondaryText = document.createRange();
      secondaryText.selectNodeContents(secondary);
      return { rowHeight, gap: secondaryText.getBoundingClientRect().top - titleText.getBoundingClientRect().bottom };
    });
  }

  /**
   * The table in reading order: each disc heading, each track row (title and length) and each summary line,
   * so a test can assert where a disc's length sits relative to its own rows.
   */
  async readSequence() {
    // parity-check: allow-read-only-measurement-evaluate -- read the rendered headings, rows and summary lines in document order
    return this.root.first().evaluate((table, selectors) => [...table.querySelectorAll(selectors.items)].map((node) => {
      const text = (value) => String(value || '').trim().replace(/\s+/g, ' ');
      if (node.matches(selectors.heading)) return { kind: 'heading', text: text(node.textContent) };
      if (node.matches(selectors.row)) {
        return {
          kind: 'row',
          title: text(node.querySelector(selectors.title)?.textContent),
          length: text(node.querySelector(selectors.duration)?.textContent),
        };
      }
      return { kind: 'total', text: text(node.textContent) };
    }), {
      items: '.album-track-table__disc-heading, .album-track-table__row, .album-track-table__total > *',
      heading: '.album-track-table__disc-heading',
      row: '.album-track-table__row',
      title: '.album-track-table__title',
      duration: '[data-cdt-column="duration"]',
    });
  }

  /** Each summary line's text and how many rendered line boxes its text occupies. */
  async readSummaryLineBoxes() {
    // parity-check: allow-read-only-measurement-evaluate -- count the rendered line boxes of each summary line
    return this.summaryLines.evaluateAll((lines) => lines.map((line) => {
      const range = document.createRange();
      range.selectNodeContents(line);
      const tops = new Set([...range.getClientRects()].filter((rect) => rect.width > 0).map((rect) => Math.round(rect.top)));
      return { text: line.textContent.trim(), lineBoxes: tops.size, overflows: line.scrollWidth > line.clientWidth };
    }));
  }

  /** Each per-track credit: its text, whether it overflows its row, and its running-line animation. */
  /** How a row looks at rest: its fill, outline, number and Play button (PHONE-PLAYED-ROW-TINT). */
  async readRowLook(index) {
    // parity-check: allow-read-only-measurement-evaluate -- read one rendered row's tint, outline, number and Play visibility
    return this.rows.nth(index).evaluate((row) => {
      const style = getComputedStyle(row);
      return {
        background: style.backgroundColor,
        outline: style.outlineStyle,
        boxShadow: style.boxShadow,
        number: getComputedStyle(row.querySelector('.album-track-table__number')).visibility,
        play: getComputedStyle(row.querySelector('.album-track-table__play')).opacity,
      };
    });
  }

  async readRowPlacement() {
    // parity-check: allow-read-only-measurement-evaluate -- read each rendered row's path and place
    return this.rows.evaluateAll((rows) => rows.map((row) => ({
      path: row.getAttribute('data-track-row-path'),
      top: row.getBoundingClientRect().top,
      height: row.getBoundingClientRect().height,
    })));
  }

  async readCreditMotion() {
    // parity-check: allow-read-only-measurement-evaluate -- read each credit's overflow and its running animation
    return this.rows.locator('.album-track-table__secondary').evaluateAll((credits) => credits.map((credit) => {
      const text = credit.firstElementChild;
      return {
        text: credit.textContent.trim(),
        overflows: text.scrollWidth > credit.clientWidth + 1,
        overflowingClass: credit.classList.contains('is-credit-overflowing'),
        animationName: getComputedStyle(text).animationName,
        running: text.getAnimations().filter((animation) => animation.playState === 'running').length,
      };
    }));
  }

  async readPlayingSpectra(rowIndex = 0) {
    // parity-check: allow-read-only-measurement-evaluate -- inspect both rendered spectra without changing playback or preferences
    // The spectra are the playing row's perimeter-spectrum element's pseudo-elements (4e4d0b36b).
    return this.rows.nth(rowIndex).evaluate((row) => {
      const spectrum = row.querySelector('.album-track-table__spectrum');
      if (!spectrum) throw new Error('Expected the playing row to carry its perimeter spectrum.');
      const hidden = getComputedStyle(spectrum).display === 'none';
      return ['::before', '::after'].map((pseudo) => {
        const style = getComputedStyle(spectrum, pseudo);
        return { animation: style.animationName, display: hidden ? 'none' : style.display, opacity: style.opacity };
      });
    });
  }

  async readFinalEdgeHandoff() {
    // parity-check: allow-read-only-measurement-evaluate -- inspect the rendered final-table edge and footer border
    return this.tables.last().evaluate((table) => {
      const root = table.closest('.album-track-table');
      const total = root?.querySelector('.album-track-table__total');
      if (!(total instanceof HTMLElement)) throw new Error('Expected an AlbumTrackTable total footer.');
      const edge = getComputedStyle(table, '::after');
      const footer = getComputedStyle(total);
      return {
        edgeWidth: edge.width,
        edgeRight: edge.right,
        edgeBackground: edge.backgroundImage,
        footerBorderRightWidth: footer.borderRightWidth,
        footerCornerLayer: getComputedStyle(total, '::after').content,
      };
    });
  }

  async readRunningAnimationCount(rowIndex = 0) {
    // parity-check: allow-read-only-measurement-evaluate -- measure running animations on the real playing row and its pseudo-elements
    return this.rows.nth(rowIndex).evaluate((row) => row.getAnimations({ subtree: true })
      .filter((animation) => animation.playState === 'running').length);
  }
}
