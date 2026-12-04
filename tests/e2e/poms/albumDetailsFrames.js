import { BasePage } from './basePage.js';

// Every distinct state the open Album Details draws, sampled once per animation frame from start() until
// stop(): its title, whether it shows loading rows, and each track row's displayed number, title and the
// artist shown under the title, and when a save was confirmed (``clickAt``). A state that lasts a single frame is recorded, so a brief wrong track list,
// number or artist is caught, not only the settled one.
export class AlbumDetailsFrames extends BasePage {
  async start() {
    // parity-check: allow-read-only-measurement-evaluate -- sample the rendered Album Details per animation frame
    this.observation = await this.page.evaluateHandle((selectors) => {
      const startedAt = performance.now();
      const seen = [];
      let running = true;
      // When a save is confirmed during the recording: the time its frames are measured from.
      let clickAt = null;
      document.addEventListener('click', (event) => {
        const button = event.target.closest?.(selectors.confirmButton);
        if (clickAt === null && String(button?.textContent || '').trim() === 'Yes, apply tags') {
          clickAt = event.timeStamp - startedAt;
        }
      }, { capture: true });
      const text = node => String(node?.textContent || '').replace(/\s+/gu, ' ').trim();
      const read = () => {
        const dialog = document.querySelector(selectors.dialog);
        const visible = Boolean(dialog && !dialog.hidden && dialog.getClientRects().length
          && getComputedStyle(dialog).visibility !== 'hidden');
        if (!visible) return { visible: false };
        return {
          visible: true,
          title: text(dialog.querySelector(selectors.title)),
          loading: Boolean(dialog.querySelector(selectors.loadingRow)),
          rows: [...dialog.querySelectorAll(selectors.row)].map(row => ({
            number: Number.parseInt(text(row.querySelector(selectors.number)).replace(/\.$/u, ''), 10),
            title: String(row.querySelector(selectors.trackTitle)?.getAttribute('data-track-title') || '').trim(),
            artist: text(row.querySelector(selectors.secondary)),
          })),
        };
      };
      const sample = () => {
        if (!running) return;
        const frame = read();
        const last = seen.at(-1);
        const { at: _at, ...lastState } = last || {};
        if (!last || JSON.stringify(lastState) !== JSON.stringify(frame)) {
          seen.push({ at: performance.now() - startedAt, ...frame });
        }
        requestAnimationFrame(sample);
      };
      sample();
      return {
        read: () => ({ frames: seen, clickAt }),
        finish() {
          running = false;
          return { frames: seen, clickAt };
        },
      };
    }, {
      dialog: '#track-modal',
      title: '#track-modal-title',
      loadingRow: '.track-modal-loading-row',
      row: '[data-track-row-path]',
      number: '[data-cdt-column="number"]',
      trackTitle: '[data-track-title]',
      secondary: '.album-track-table__secondary',
      confirmButton: '#tag-edit-confirm-modal button',
    });
  }

  async read() {
    // parity-check: allow-read-only-measurement-evaluate -- read the recorded Album Details states
    return this.observation.evaluate(observation => observation.read());
  }

  async stop() {
    // parity-check: allow-read-only-measurement-evaluate -- stop the sampler and read it
    const frames = await this.observation.evaluate(observation => observation.finish());
    await this.observation.dispose();
    return frames;
  }
}
