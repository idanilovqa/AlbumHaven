import { BasePage } from './basePage.js';

export class UtilityTabBar extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.tabs = page.locator('[data-utility-tab]');
    this.activeTab = page.locator(this.activeTabSelector);
  }

  tabByKey(tabKey) {
    return this.page.locator(`[data-utility-tab="${tabKey}"]`).first();
  }

  get activeTabSelector() {
    return '[data-utility-tab][aria-selected="true"]';
  }

  get tabSelector() {
    return '[data-utility-tab]';
  }

  // In-page timing (FTC-SETTINGS-TABS-001): page time from the next click on a Settings tab, read from the page's
  // own clock, so the test's probes never add to it.
  async startTabClickTiming() {
    // parity-check: allow-read-only-measurement-evaluate -- record the page-clock time of the next Settings tab click
    const observation = await this.page.evaluateHandle((tabSelector) => {
      let clickedAt = null;
      const onClick = (event) => {
        if (clickedAt === null && event.target instanceof Element && event.target.closest(tabSelector)) {
          clickedAt = event.timeStamp;
        }
      };
      document.addEventListener('click', onClick, { capture: true });
      return {
        finish() {
          document.removeEventListener('click', onClick, { capture: true });
          return clickedAt === null ? null : performance.now() - clickedAt;
        },
      };
    }, this.tabSelector);
    return {
      async elapsedMs() {
        // parity-check: allow-read-only-measurement-evaluate -- page time since the recorded Settings tab click
        try {
          return await observation.evaluate((owned) => owned.finish());
        } finally {
          await observation.dispose();
        }
      },
    };
  }
}
