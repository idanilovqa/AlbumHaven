// One read-only snapshot of the startup progress overlay as rendered now.
function readOverlaySnapshot() {
  const root = document.querySelector('[data-startup-progress]');
  const path = window.location.pathname;
  // The document this frame belongs to, and whether that document showed the startup screen:
  // startup-progress.js marks the first time its bar shows, even when no sample ran meanwhile.
  const documentId = window.performance.timeOrigin;
  const startupShown = (window.__ALBUM_HAVEN_STARTUP_MARKS__ || [])
    .some((mark) => mark?.name === 'startup_ui_feedback_visible');
  if (!root) return { path, documentId, startupShown, overlayPresent: false, overlayVisible: false };
  const bar = root.querySelector('[role="progressbar"]');
  const fill = root.querySelector('.progress-fill');
  const label = root.querySelector('[data-startup-percent]');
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
    documentId,
    startupShown,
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

export class StartupProgress {
  constructor(page) {
    this.page = page;
    this.overlay = page.locator('[data-startup-progress]');
  }

  async readSample() {
    try {
      // parity-check: allow-read-only-measurement-evaluate -- reads the rendered overlay without driving it
      return await this.page.evaluate(readOverlaySnapshot);
    } catch (error) {
      if (!NAVIGATION_RACE.test(String(error?.message || error))) throw error;
      return { path: 'navigating', overlayPresent: false, overlayVisible: false };
    }
  }

  // Read before a reload: the document whose finished overlay must not count as the new load's release.
  async currentDocumentId() {
    return (await this.readSample()).documentId;
  }

  // Samples the overlay back to back, across document navigations, until an app document other than
  // `earlierDocumentId` has shown the overlay and then released it. A page the device copy answers can
  // show and release its overlay while its own scripts hold the page, before any sample runs; the
  // document's startup mark still proves the overlay showed.
  async sampleUntilAppReleasesOverlay({ timeout = 60000, earlierDocumentId } = {}) {
    const samples = [];
    const deadline = Date.now() + timeout;
    let appOverlaySeen = false;
    while (Date.now() < deadline) {
      const sample = await this.readSample();
      samples.push(sample);
      const onApp = sample.overlayPresent && sample.path !== '/login' && sample.documentId !== earlierDocumentId;
      if (onApp && (sample.overlayVisible || sample.startupShown)) appOverlaySeen = true;
      if (onApp && appOverlaySeen && !sample.overlayVisible) return samples;
    }
    throw new Error(`Startup progress overlay was not released within ${timeout} ms (${samples.length} samples).`);
  }
}
