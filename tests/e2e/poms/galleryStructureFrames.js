import { BasePage } from './basePage.js';
import { AlbumCard } from './albumCard.js';

// Each distinct Gallery structure drawn after the click that confirms a save, or from the start with `atOnce`:
// the page's artist, and per artist section its kind, its name, its subsection titles and its cards with their
// track counts. The Artist Tree's names and the open Album Details' title are timed on their own, since they
// change at the click while the page may wait.
export class GalleryStructureFrames extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.albumCard = new AlbumCard(page, testInfo);
  }

  async start({ atOnce = false } = {}) {
    // parity-check: allow-read-only-measurement-evaluate -- sample the rendered gallery structure per animation frame after the confirming click
    this.observation = await this.page.evaluateHandle((selectors) => {
      const seen = [];
      const trees = [];
      const details = [];
      // ALBUM-MOVE-IN-PLACE (owner, 11-29): the Gallery's scroll position and the furthest it can scroll, so a
      // jump is caught.
      const scrolls = [];
      const readScroll = () => {
        const scroll = document.querySelector(selectors.scroll);
        return scroll ? { top: Math.round(scroll.scrollTop), max: Math.round(scroll.scrollHeight - scroll.clientHeight) } : {};
      };
      const readDetails = () => text(document.querySelector(selectors.details));
      let clickedAt = null;
      let startedAt = null;
      let running = true;
      const text = node => String(node?.textContent || '').replace(/\s+/gu, ' ').trim();
      const readTree = () => {
        const list = document.querySelector(selectors.tree);
        const source = list?.getAttribute('data-sidebar-virtualized') === 'true' ? list.albumHavenSidebarArtistsSource : null;
        return Array.isArray(source)
          ? source.map(item => String(item?.artist || '').trim()).filter(Boolean)
          : [...(list?.querySelectorAll('[data-sidebar-artist]') || [])]
            .map(row => String(row.getAttribute('data-sidebar-artist') || '').trim()).filter(Boolean);
      };
      // What the Gallery holds in a frame that shows no card, to tell why.
      const readWithoutCards = () => {
        const gallery = document.querySelector(selectors.gallery);
        const count = selector => document.querySelectorAll(selector).length;
        return { shown: Boolean(gallery?.getClientRects().length), sections: count(selectors.section),
          cards: count(`${selectors.gallery} ${selectors.card}`),
          markup: String(gallery?.innerHTML || '').slice(0, 600) };
      };
      const read = () => ({
        context: text(document.querySelector(selectors.context)),
        sections: [...document.querySelectorAll(selectors.section)].filter(node => node.getClientRects().length)
          .map((section) => {
            const blocks = [{ title: null, albums: [] }];
            for (const block of section.querySelector('.artist-rows')?.children || []) {
              const heading = block.querySelector('.artist-subsection-title');
              if (heading) blocks.push({ title: text(heading), albums: [] });
              else {
                block.querySelectorAll(selectors.card).forEach(card => blocks.at(-1).albums.push([
                  text(card.querySelector(selectors.title)),
                  Number(text(card.querySelector(selectors.trackCount)).match(/\d+/u)?.[0] ?? -1),
                ]));
              }
            }
            return {
              kind: [...section.classList].filter(name => name !== 'artist-section').join(' '),
              name: text(section.querySelector('.artist-name')),
              blocks: blocks.filter(block => block.title !== null || block.albums.length),
            };
          }),
      });
      const begin = (at) => {
        clickedAt = at;
        startedAt = Date.now() - (performance.now() - at);
        seen.push({ at: 0, ...read() });
        trees.push({ at: 0, names: readTree() });
        details.push({ at: 0, title: readDetails() });
        scrolls.push({ at: 0, ...readScroll() });
      };
      if (selectors.atOnce) begin(performance.now());
      document.addEventListener('click', (event) => {
        const button = event.target.closest?.(selectors.confirmButton);
        if (clickedAt === null && text(button) === 'Yes, apply tags') begin(event.timeStamp);
      }, { capture: true });
      const sample = () => {
        if (!running) return;
        if (clickedAt !== null) {
          const frame = read();
          const last = seen.at(-1);
          if (JSON.stringify([frame.context, frame.sections]) !== JSON.stringify([last.context, last.sections])) {
            const withoutCards = frame.sections.every(({ blocks }) => blocks.every(({ albums }) => !albums.length));
            seen.push({ at: performance.now() - clickedAt, ...frame,
              ...(withoutCards ? { withoutCards: readWithoutCards() } : {}) });
          }
          const names = readTree();
          if (JSON.stringify(names) !== JSON.stringify(trees.at(-1).names)) {
            trees.push({ at: performance.now() - clickedAt, names });
          }
          const title = readDetails();
          if (title !== details.at(-1).title) details.push({ at: performance.now() - clickedAt, title });
          const scroll = readScroll();
          if (scroll.top !== scrolls.at(-1).top || scroll.max !== scrolls.at(-1).max) {
            scrolls.push({ at: performance.now() - clickedAt, ...scroll });
          }
        }
        requestAnimationFrame(sample);
      };
      requestAnimationFrame(sample);
      return {
        // `startedAt` is the computer's clock, to set beside a time another process recorded.
        read: () => ({
          startedAt, elapsed: clickedAt === null ? 0 : performance.now() - clickedAt, frames: seen, trees, details, scrolls,
        }),
        finish() {
          running = false;
          return { startedAt, frames: seen, trees, details, scrolls };
        },
      };
    }, {
      atOnce,
      gallery: '#artist-groups',
      section: '#artist-groups .artist-section',
      card: '.album-card',
      title: this.albumCard.titleButtonSelector,
      trackCount: this.albumCard.trackCountWithinCardSelector,
      context: '[data-gallery-bar-instance="gallery"] [data-gallery-context-name]',
      tree: '#sidebar-list',
      details: '#track-modal-title',
      scroll: '#albums-scroll',
      confirmButton: '#tag-edit-confirm-modal button',
    });
  }

  async read() {
    // parity-check: allow-read-only-measurement-evaluate -- read the recorded structures
    return this.observation.evaluate(observation => observation.read());
  }

  async stop() {
    // parity-check: allow-read-only-measurement-evaluate -- stop the sampler and read it
    return this.observation.evaluate(observation => observation.finish());
  }
}
