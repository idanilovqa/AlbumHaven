import { NavigationFrames } from '../poms/navigationFrames.js';

// Page loads whose painted frames are recorded from the moment the new document exists.
export class NavigationFrameActions {
  constructor(page, testInfo = null) {
    this.page = page;
    this.frames = new NavigationFrames(page, testInfo);
  }

  record() {
    return this.frames.start();
  }

  async reloadAndRecord() {
    await this.page.reload({ waitUntil: 'domcontentloaded' });
    return this.frames.start();
  }

  async gotoAndRecord(pathname) {
    await this.page.goto(pathname, { waitUntil: 'domcontentloaded' });
    return this.frames.start();
  }

  readSummarySeparatorGaps() {
    return this.frames.readSummarySeparatorGaps();
  }

  readTreeHeaderTop() {
    return this.frames.readTreeHeaderTop();
  }

  // Takes the browser offline for `ms`, as a dropped connection or a stopped server would, then back online.
  async dropConnectionFor(ms) {
    const context = this.page.context();
    await context.setOffline(true);
    try {
      await this.page.waitForTimeout(ms);
    } finally {
      await context.setOffline(false);
    }
  }

  async holdStill(ms) {
    await this.page.waitForTimeout(ms);
  }

  // Waits until the recording has painted nothing new for `quietMs`, then returns its frames.
  async finishWhenQuiet(recording, { quietMs = 1500, timeout = 30000 } = {}) {
    const deadline = Date.now() + timeout;
    let count = -1;
    let quietSince = Date.now();
    while (Date.now() < deadline) {
      const frames = await recording.read();
      if (frames.length !== count) {
        count = frames.length;
        quietSince = Date.now();
      } else if (Date.now() - quietSince >= quietMs) {
        return recording.finish();
      }
      await this.page.waitForTimeout(100);
    }
    const frames = await recording.finish();
    throw new Error(`Navigation surfaces kept repainting for ${timeout} ms (${frames.length} frames).`);
  }

  // The navigation surfaces as they settle now.
  async readSettled(options = {}) {
    return (await this.finishWhenQuiet(await this.record(), options)).at(-1);
  }
}
