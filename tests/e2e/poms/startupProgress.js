// One read-only snapshot of the startup progress overlay as rendered now.
function readOverlaySnapshot() {
  const root = document.querySelector('[data-startup-progress]');
  const path = window.location.pathname;
  if (!root) return { path, overlayPresent: false, overlayVisible: false };
  const bar = root.querySelector('[role="progressbar"]');
  const fill = root.querySelector('.progress-fill');
  const label = root.querySelector('[data-startup-percent]');
  // The parser has inserted the overlay but not yet its bar: no frame to judge until it has.
  if (!bar || !fill || !label) return { path, overlayPresent: true, parsing: true };
  const overlayVisible = !root.hidden && getComputedStyle(root).display !== 'none';
  const rendered = (element) => {
    if (!overlayVisible || !element) return false;
    const box = element.getBoundingClientRect();
    return box.width > 0 && box.height > 0 && getComputedStyle(element).visibility !== 'hidden';
  };
  const message = root.querySelector('[data-startup-error-message]');
  const failureMessageVisible = rendered(message);
  const barBox = bar.getBoundingClientRect();
  const fillBox = fill.getBoundingClientRect();
  const colored = (element) => {
    const color = getComputedStyle(element).backgroundColor;
    return color !== 'transparent' && !/rgba\([^)]*,\s*0\)$/.test(color);
  };
  return {
    path,
    overlayPresent: true,
    overlayVisible,
    percent: Number.parseInt(label.textContent, 10),
    barVisible: overlayVisible && !bar.hidden && barBox.width > 0 && barBox.height > 0,
    trackColored: colored(bar),
    fillColored: colored(fill),
    fillPercent: barBox.width > 0 ? (fillBox.width / barBox.width) * 100 : 0,
    failureMessage: failureMessageVisible ? message.textContent.trim() : '',
    reloadVisible: rendered(root.querySelector('[data-startup-retry]')),
  };
}

const NAVIGATION_RACE = /Execution context was destroyed|Cannot find context|frame was detached|navigat/i;
const PARSE_WAIT_MS = 5000;

export class StartupProgress {
  constructor(page) {
    this.page = page;
    this.overlay = page.locator('[data-startup-progress]');
  }

  // Reads one complete frame. A document still parsing its overlay is read again until its bar
  // exists; an overlay that never gets one fails here.
  async readSample() {
    const deadline = Date.now() + PARSE_WAIT_MS;
    for (;;) {
      const sample = await this.readSnapshot();
      if (!sample.parsing) return sample;
      if (Date.now() > deadline) {
        throw new Error(`The startup overlay on ${sample.path} had no progress bar, fill or percent label for ${PARSE_WAIT_MS} ms.`);
      }
    }
  }

  async readSnapshot() {
    try {
      // parity-check: allow-read-only-measurement-evaluate -- reads the rendered overlay without driving it
      return await this.page.evaluate(readOverlaySnapshot);
    } catch (error) {
      if (!NAVIGATION_RACE.test(String(error?.message || error))) throw error;
      return { path: 'navigating', overlayPresent: false, overlayVisible: false };
    }
  }

  // Samples the overlay back to back, across document navigations, until [outcome] settles, and
  // returns the frames with the outcome's own result (or throws its error).
  async sampleWhile(outcome) {
    const samples = [];
    let settled = false;
    const done = outcome.finally(() => { settled = true; });
    while (!settled) samples.push(await this.readSample());
    await done;
    return samples;
  }

  // Samples the overlay back to back, across document navigations, until the
  // app document has shown the overlay and then released it.
  async sampleUntilAppReleasesOverlay({ timeout = 60000 } = {}) {
    const samples = [];
    const deadline = Date.now() + timeout;
    let appOverlaySeen = false;
    while (Date.now() < deadline) {
      const sample = await this.readSample();
      samples.push(sample);
      const onApp = sample.overlayPresent && sample.path !== '/login';
      if (onApp && sample.overlayVisible) appOverlaySeen = true;
      if (onApp && appOverlaySeen && !sample.overlayVisible) return samples;
    }
    throw new Error(`Startup progress overlay was not released within ${timeout} ms (${samples.length} samples).`);
  }
}
