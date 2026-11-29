import { BasePage } from './basePage.js';
import { AlbumCard } from './albumCard.js';

// Each distinct Gallery structure drawn after the click that confirms a save: the page's artist, and per
// artist section its kind, its name, its subsection titles and its cards with their track counts.
export class GalleryStructureFrames extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.albumCard = new AlbumCard(page, testInfo);
  }

  async start() {
    // parity-check: allow-read-only-measurement-evaluate -- sample the rendered gallery structure per animation frame after the confirming click
    this.observation = await this.page.evaluateHandle((selectors) => {
      const seen = [];
      let clickedAt = null;
      let running = true;
      const text = node => String(node?.textContent || '').replace(/\s+/gu, ' ').trim();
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
      document.addEventListener('click', (event) => {
        const button = event.target.closest?.(selectors.confirmButton);
        if (clickedAt === null && text(button) === 'Yes, apply tags') {
          clickedAt = event.timeStamp;
          seen.push({ at: 0, ...read() });
        }
      }, { capture: true });
      const sample = () => {
        if (!running) return;
        if (clickedAt !== null) {
          const frame = read();
          const last = seen.at(-1);
          if (JSON.stringify([frame.context, frame.sections]) !== JSON.stringify([last.context, last.sections])) {
            seen.push({ at: performance.now() - clickedAt, ...frame });
          }
        }
        requestAnimationFrame(sample);
      };
      requestAnimationFrame(sample);
      return {
        read: () => ({ elapsed: clickedAt === null ? 0 : performance.now() - clickedAt, frames: seen }),
        finish() {
          running = false;
          return seen;
        },
      };
    }, {
      section: '#artist-groups .artist-section',
      card: '.album-card',
      title: this.albumCard.titleButtonSelector,
      trackCount: this.albumCard.trackCountWithinCardSelector,
      context: '[data-gallery-bar-instance="gallery"] [data-gallery-context-name]',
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
