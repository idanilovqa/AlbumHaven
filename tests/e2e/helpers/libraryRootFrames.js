// Read-only frame recorders for library-root changes. Each samples on every animation frame and on
// every DOM mutation, so a wrong state shown for a single frame is still recorded.

function recordFrames({ kind, albumName, warningText, selectors }) {
  const visible = (node) => Boolean(node) && !node.hidden && node.getClientRects().length > 0;
  const normalize = (value) => String(value || '').replace(/\s+/gu, ' ').trim();
  const samples = [];
  const sample = (source) => {
    if (kind === 'album-card') {
      const cards = [...document.querySelectorAll(selectors.card)]
        .filter((card) => normalize(card.querySelector(selectors.title)?.textContent) === albumName);
      samples.push({
        at: performance.now(),
        source,
        cards: cards.length,
        sources: cards.map((card) => card.getAttribute('data-library-sources') || ''),
        artboxStates: cards.map((card) => card.querySelector(selectors.artbox)?.getAttribute('data-album-artbox-state') || ''),
        missingAlerts: cards.filter((card) => card.querySelector(selectors.missingAlert)).length,
      });
    } else if (kind === 'scan-indicator') {
      const title = String(document.querySelector(selectors.indicator)?.getAttribute('title') || '');
      samples.push({ at: performance.now(), source, scanning: /^(?:Discovering music files|Library scan:)/mu.test(title) });
    } else {
      const warnings = [...document.querySelectorAll(selectors.warning)]
        .filter((node) => normalize(node.textContent).includes(warningText) && visible(node));
      samples.push({ at: performance.now(), source, warnings: warnings.length });
    }
  };
  let frame = requestAnimationFrame(function tick() { sample('frame'); frame = requestAnimationFrame(tick); });
  const observer = new MutationObserver(() => sample('mutation'));
  observer.observe(document.body, { subtree: true, childList: true, attributes: true, characterData: true });
  sample('start');
  return {
    finish() {
      cancelAnimationFrame(frame);
      observer.disconnect();
      sample('finish');
      return samples;
    },
  };
}

async function startRecording(page, options) {
  // parity-check: allow-read-only-measurement-evaluate -- install a read-only frame and mutation sampler
  const handle = await page.evaluateHandle(recordFrames, options);
  let finished = null;
  return {
    async finish() {
      if (finished) return finished;
      try {
        // parity-check: allow-read-only-measurement-evaluate -- collect the sampler's frames and stop it
        finished = await handle.evaluate((recorder) => recorder.finish());
      } finally {
        await handle.dispose();
      }
      return finished;
    },
  };
}

/** Every frame's cards titled `albumName`: count, source categories, artbox state, missing alerts. */
export function recordAlbumCardFrames(albumCard, albumName) {
  return startRecording(albumCard.page, { kind: 'album-card', albumName, selectors: albumCard.frameSelectors });
}

/** Every frame's count of visible system warnings containing `warningText`. */
export function recordWatcherWarningFrames(page, selectors, warningText) {
  return startRecording(page, { kind: 'watcher-warning', warningText, selectors });
}

/** Every frame: whether the Library status indicator says a scan is running. */
export function recordScanIndicatorFrames(appBar) {
  return startRecording(appBar.page, { kind: 'scan-indicator', selectors: { indicator: appBar.scanIndicatorSelector } });
}

/** How many separate scans the frames show (each run of scanning frames counts once). */
export function countScanCycles(frames) {
  return frames.filter((frame, index) => frame.scanning && !frames[index - 1]?.scanning).length;
}

/** When (page clock) the last response for `pathname` finished arriving, from Resource Timing. */
export async function readResponseEnd(page, pathname) {
  // parity-check: allow-read-only-measurement-evaluate -- read the browser's own resource timing entry
  return page.evaluate((wanted) => {
    const entries = performance.getEntriesByType('resource')
      .filter((entry) => new URL(entry.name).pathname === wanted);
    return entries.length ? entries.at(-1).responseEnd : null;
  }, pathname);
}
