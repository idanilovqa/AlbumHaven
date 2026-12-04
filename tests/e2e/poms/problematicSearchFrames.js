import { BasePage } from './basePage.js';
import { UtilityProblematicFilesTab } from './utilityProblematicFilesTab.js';

// Every distinct state the Problematic Files list paints while a search runs: its rows and the
// message it shows in their place. Sampled on every animation frame and on every DOM mutation.
function recordProblematicSearchFrames(selectors) {
  const text = node => String(node?.textContent || '').replace(/\s+/gu, ' ').trim();
  const started = performance.now();
  const frames = [];
  let lastKey = '';
  let running = true;
  const sample = () => {
    const frame = {
      rows: document.querySelectorAll(selectors.listItem).length,
      message: text(document.querySelector(selectors.listMessage)),
    };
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

export class ProblematicSearchFrames extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.tab = new UtilityProblematicFilesTab(page, testInfo);
  }

  async start() {
    // parity-check: allow-read-only-measurement-evaluate -- sample the Problematic Files list per frame and per mutation without changing it
    const handle = await this.page.evaluateHandle(recordProblematicSearchFrames, {
      listItem: this.tab.listItemSelector,
      listMessage: this.tab.listEmptyStateSelector,
    });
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
}
