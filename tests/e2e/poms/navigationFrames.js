import { BasePage } from './basePage.js';
import { AlbumCard } from './albumCard.js';
import { NavigationPanel } from './navigationPanel.js';

// Every distinct state the navigation surfaces paint between start() and finish(): the Artist Tree
// (its whole list, the selected row, All artists), the Gallery header (name, summary and where the
// summary sits), the library loader, the gallery's card nodes and titles, each artist section's
// subsections, both scroll positions, and the Sources switches. It samples on every animation frame and on every DOM
// mutation, so a state that lasts one frame is still recorded.
function recordNavigationFrames(selectors) {
  const text = node => String(node?.textContent || '').replace(/\s+/gu, ' ').trim();
  const visible = (node) => {
    if (!(node instanceof Element) || node.hidden || !node.getClientRects().length) return false;
    const style = getComputedStyle(node);
    return style.display !== 'none' && style.visibility !== 'hidden' && Number(style.opacity || 1) > 0;
  };
  const nodeIds = new WeakMap();
  let nextNodeId = 1;
  const nodeId = (node) => {
    if (!nodeIds.has(node)) nodeIds.set(node, nextNodeId++);
    return nodeIds.get(node);
  };
  const readTree = () => {
    const list = document.querySelector(selectors.tree);
    const source = list?.getAttribute('data-sidebar-virtualized') === 'true' ? list.albumHavenSidebarArtistsSource : null;
    return Array.isArray(source)
      ? source.map(item => String(item?.artist || '').trim()).filter(Boolean)
      : [...(list?.querySelectorAll(selectors.treeArtist) || [])]
        .map(row => String(row.getAttribute('data-sidebar-artist') || '').trim()).filter(Boolean);
  };
  const readSections = () => [...document.querySelectorAll(selectors.section)].filter(visible).map((section) => {
    const blocks = [{ title: null, albums: [] }];
    for (const block of section.querySelector('.artist-rows')?.children || []) {
      const heading = block.querySelector(selectors.subsectionTitle);
      if (heading) blocks.push({ title: text(heading), albums: [] });
      else block.querySelectorAll(selectors.card).forEach(card => blocks.at(-1).albums.push(text(card.querySelector(selectors.cardTitle))));
    }
    return { name: text(section.querySelector(selectors.sectionName)), blocks: blocks.filter(block => block.title !== null || block.albums.length) };
  });
  const read = () => {
    const scroll = document.querySelector(selectors.galleryScroll);
    const cards = scroll ? [...scroll.querySelectorAll(selectors.card)].filter(visible) : [];
    const summary = document.querySelector(selectors.summary);
    const summaryBox = visible(summary) ? summary.getBoundingClientRect() : null;
    const loader = document.querySelector(selectors.loader);
    return {
      tree: readTree(),
      activeArtist: String(document.querySelector(selectors.activeTreeRow)?.getAttribute('data-sidebar-artist') || '').trim(),
      allArtistsActive: Boolean(document.querySelector(selectors.activeAllArtists)),
      treeScrollTop: Math.round(Math.max(0, ...[...document.querySelectorAll(selectors.treeScroll)].map(node => Number(node.scrollTop || 0)))),
      contextName: visible(document.querySelector(selectors.contextName)) ? text(document.querySelector(selectors.contextName)) : null,
      summary: summaryBox ? text(summary) : null,
      summaryBox: summaryBox ? { x: Math.round(summaryBox.x), y: Math.round(summaryBox.y) } : null,
      loaderVisible: visible(loader),
      loaderTitle: visible(loader) ? text(document.querySelector(selectors.loaderTitle)) : '',
      galleryVisible: visible(scroll),
      galleryScrollTop: Math.round(Number(scroll?.scrollTop || 0)),
      cardNodes: cards.map(nodeId),
      cardTitles: cards.map(card => text(card.querySelector(selectors.cardTitle))),
      sections: readSections(),
      sources: Object.fromEntries([...document.querySelectorAll(selectors.sourceSwitch)]
        .map(node => [node.getAttribute('data-gallery-source'), node.getAttribute('aria-checked') === 'true'])),
    };
  };
  const started = performance.now();
  const frames = [];
  let lastKey = '';
  let running = true;
  const sample = () => {
    const frame = read();
    const key = JSON.stringify(frame);
    if (key === lastKey) return;
    lastKey = key;
    frames.push({ at: Math.round(performance.now() - started), ...frame });
  };
  const observer = new MutationObserver(() => { if (running) sample(); });
  observer.observe(document.documentElement, { attributes: true, characterData: true, childList: true, subtree: true });
  const onFrame = () => {
    if (!running) return;
    sample();
    requestAnimationFrame(onFrame);
  };
  sample();
  requestAnimationFrame(onFrame);
  return {
    read: () => frames.slice(),
    finish() {
      if (running) sample();
      running = false;
      observer.disconnect();
      return frames;
    },
  };
}

export class NavigationFrames extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.albumCard = new AlbumCard(page, testInfo);
    this.navigationPanel = new NavigationPanel(page, testInfo);
  }

  get selectors() {
    return {
      tree: this.navigationPanel.sidebarListSelector,
      treeArtist: '[data-sidebar-artist]',
      treeScroll: `#shell-navigation-rail, ${this.navigationPanel.sidebarScrollContainerSelector}`,
      activeTreeRow: this.navigationPanel.activeSidebarLinkSelector,
      activeAllArtists: this.navigationPanel.activeAllArtistsSelector,
      contextName: '[data-gallery-bar-instance="gallery"] [data-gallery-context-name]',
      summary: '[data-gallery-bar-instance="gallery"] [data-gallery-context-summary]',
      loader: this.navigationPanel.libraryLoaderSelector,
      loaderTitle: '#library-loader-title',
      galleryScroll: '#albums-scroll',
      card: '.album-card',
      cardTitle: this.albumCard.titleButtonSelector,
      section: '#artist-groups .artist-section',
      sectionName: '.artist-name',
      subsectionTitle: '.artist-subsection-title',
      sourceSwitch: '#gallery-sources-menu [data-gallery-source]',
    };
  }

  // Starts recording in the current document. A recording does not survive a navigation, so a
  // caller recording a load starts it once the new document exists.
  async start() {
    // parity-check: allow-read-only-measurement-evaluate -- sample the rendered navigation surfaces per frame and per mutation without changing them
    const handle = await this.page.evaluateHandle(recordNavigationFrames, this.selectors);
    let finished = null;
    return {
      // parity-check: allow-read-only-measurement-evaluate -- read the frames recorded so far
      read: () => handle.evaluate(recording => recording.read()),
      finish: async () => {
        if (finished) return finished;
        try {
          // parity-check: allow-read-only-measurement-evaluate -- stop the sampler and collect its frames
          finished = await handle.evaluate(recording => recording.finish());
        } finally {
          await handle.dispose();
        }
        return finished;
      },
    };
  }

  // The rendered space before and after each "·" in the Gallery header summary.
  async readSummarySeparatorGaps() {
    // parity-check: allow-read-only-measurement-evaluate -- measure the rendered separator spacing in the header summary
    return this.page.locator(this.selectors.summary).evaluate((summary) => {
      const gaps = [];
      const walker = document.createTreeWalker(summary, NodeFilter.SHOW_TEXT);
      const characterBox = (node, offset) => {
        const range = document.createRange();
        range.setStart(node, offset);
        range.setEnd(node, offset + 1);
        return range.getBoundingClientRect();
      };
      for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        const value = node.textContent;
        for (let index = value.indexOf('·'); index >= 0; index = value.indexOf('·', index + 1)) {
          const before = value.slice(0, index).search(/\S\s*$/u);
          const after = index + 1 + value.slice(index + 1).search(/\S/u);
          if (before < 0 || after <= index) continue;
          const dot = characterBox(node, index);
          gaps.push({
            before: Math.round((dot.left - characterBox(node, before).right) * 10) / 10,
            after: Math.round((characterBox(node, after).left - dot.right) * 10) / 10,
          });
        }
      }
      return gaps;
    });
  }

  async readTreeHeaderTop() {
    return (await this.navigationPanel.navigationTreeHeader.boundingBox())?.y ?? null;
  }
}
