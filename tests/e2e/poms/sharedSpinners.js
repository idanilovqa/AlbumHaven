import { BasePage } from './basePage.js';

// Every spinner the production shell mounts: the library loader, the library status
// indicator, repair progress and the image lightbox, plus any spinner a surface adds.
export class SharedSpinners extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.spinners = page.locator('[class*="spinner"]');
  }

  async readAll() {
    // parity-check: allow-read-only-measurement-evaluate -- read each mounted spinner's classes and computed animation
    return this.spinners.evaluateAll(nodes => nodes.map(node => {
      const style = getComputedStyle(node);
      return {
        classes: [...node.classList].join(' '),
        shared: node.classList.contains('ui-spinner'),
        animation: style.animationName, timing: style.animationTimingFunction, iterations: style.animationIterationCount,
        roundness: style.borderTopLeftRadius,
      };
    }));
  }
}
