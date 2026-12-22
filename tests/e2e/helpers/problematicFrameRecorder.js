// Every frame of the Settings > Problematic Files surface from an action to its settled state: one record per
// DOM change (MutationObserver) and one per painted frame (requestAnimationFrame). A wrong state that shows
// for a single frame is therefore recorded, which a retrying poll can miss (owner, 2026-11-29). Read-only.
export async function startProblematicFrameRecorder(tab) {
  // parity-check: allow-read-only-measurement-evaluate -- read-only MutationObserver and frame sampling
  const handle = await tab.page.evaluateHandle((selectors) => {
    const frames = [];
    const text = (element) => String(element?.textContent || '').replace(/\s+/g, ' ').trim();
    const sample = (source) => {
      const list = document.querySelector(selectors.list);
      const detail = document.querySelector(selectors.detail);
      const rows = Array.from(list?.querySelectorAll(selectors.row) || []);
      frames.push({
        source,
        at: performance.now(),
        tab: String(document.querySelector(selectors.activeTab)?.getAttribute('data-utility-tab') || ''),
        keys: rows.map((row) => String(row.getAttribute('data-problematic-album-key') || '')),
        titles: rows.map((row) => text(row.querySelector(selectors.title))),
        subtitles: rows.map((row) => text(row.querySelector(selectors.subtitle))),
        years: rows.map((row) => text(row.querySelector(selectors.year))),
        ruleRows: list?.querySelectorAll(selectors.ruleRow).length || 0,
        listEmpty: Array.from(list?.querySelectorAll(selectors.emptyState) || []).map(text),
        footer: Boolean(list?.querySelector(selectors.footer)),
        count: text(document.querySelector(selectors.count)),
        activeKey: String(list?.querySelector(selectors.active)?.getAttribute('data-problematic-album-key') || ''),
        detailTitle: text(detail?.querySelector(selectors.detailTitle)),
        detailEmpty: Array.from(detail?.querySelectorAll(selectors.detailEmpty) || []).map(text),
        filters: Array.from(document.querySelectorAll(selectors.selectedFilter))
          .map((option) => String(option.getAttribute('data-problem-filter-value') || '')),
        filterLabel: String(document.querySelector(selectors.filterButton)?.getAttribute('aria-label') || ''),
        scrollTop: Number(list?.scrollTop || 0),
        // The list is scrolled to its last row.
        atEnd: Boolean(list) && list.scrollTop + list.clientHeight >= list.scrollHeight - 2,
        search: String(document.querySelector(selectors.search)?.value || ''),
      });
    };
    const observer = new MutationObserver(() => sample('mutation'));
    const modal = document.querySelector(selectors.modal);
    if (modal) observer.observe(modal, { childList: true, subtree: true, characterData: true, attributes: true });
    // A click is recorded as it starts, before the page handles it, so "handled by the next frame" is measurable.
    const onClick = () => sample('click');
    document.addEventListener('click', onClick, true);
    let running = true;
    const tick = () => {
      if (!running) return;
      sample('frame');
      requestAnimationFrame(tick);
    };
    sample('start');
    requestAnimationFrame(tick);
    return {
      frames,
      stop() {
        running = false;
        observer.disconnect();
        document.removeEventListener('click', onClick, true);
        sample('end');
      },
    };
  }, tab.frameRecorderSelectors);
  return {
    // Every record from the start to now; the recorder stops.
    async finish() {
      // parity-check: allow-read-only-measurement-evaluate -- stop the read-only recorder and read its records
      const frames = await handle.evaluate((recorder) => {
        recorder.stop();
        return recorder.frames.map((frame) => ({ ...frame }));
      });
      await handle.dispose();
      return frames;
    },
  };
}

// The Problematic Files requests the page makes from now on: list pages and searches (summary) and details,
// and the summary responses as they complete.
export function recordProblematicRequests(page, { summaryPathname, detailPathname }) {
  const summary = [];
  const detail = [];
  const summaryResponses = [];
  const onRequest = (request) => {
    const url = new URL(request.url());
    if (url.pathname === summaryPathname) summary.push(url);
    if (url.pathname === detailPathname) detail.push(url);
  };
  const onResponse = (response) => {
    if (new URL(response.url()).pathname === summaryPathname) summaryResponses.push(response);
  };
  page.on('request', onRequest);
  page.on('response', onResponse);
  return {
    summary,
    detail,
    summaryResponses,
    stop() {
      page.off('request', onRequest);
      page.off('response', onResponse);
      return { summary: [...summary], detail: [...detail], summaryResponses: [...summaryResponses] };
    },
  };
}

// Frames in which the given predicate failed, with their index, for a readable assertion message.
export function framesWhere(frames, predicate) {
  return frames
    .map((frame, index) => ({ index, frame }))
    .filter(({ frame }) => predicate(frame))
    .map(({ index, frame }) => ({ index, ...frame }));
}
