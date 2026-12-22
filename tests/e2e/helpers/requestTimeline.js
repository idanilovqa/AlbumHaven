// Read-only diagnostics: the same-origin app requests a timed interaction waited on, with their timing, so an
// over-budget measurement shows whether the server or the page spent the time.
export function startRequestTimeline(page, { paths = ['/library/loose-tracks', '/view-data', '/home-data'] } = {}) {
  const startedAt = Date.now();
  const origin = new URL(page.url()).origin;
  const records = new Map();
  const finished = [];
  const onRequest = (request) => {
    const url = new URL(request.url());
    if (url.origin !== origin || !paths.some((path) => url.pathname.startsWith(path))) return;
    records.set(request, {
      path: url.pathname,
      queryKeys: [...url.searchParams.keys()],
      startedMs: Date.now() - startedAt,
    });
  };
  const finish = (request, state) => {
    const record = records.get(request);
    if (!record) return;
    records.delete(request);
    const timing = request.timing();
    finished.push({
      ...record,
      state,
      endedMs: Date.now() - startedAt,
      waitingMs: Math.round(timing.responseStart - timing.requestStart),
      downloadMs: Math.round(timing.responseEnd - timing.responseStart),
    });
  };
  const onFinished = (request) => finish(request, 'finished');
  const onFailed = (request) => finish(request, 'failed');
  page.on('request', onRequest);
  page.on('requestfinished', onFinished);
  page.on('requestfailed', onFailed);
  return {
    stop() {
      page.off('request', onRequest);
      page.off('requestfinished', onFinished);
      page.off('requestfailed', onFailed);
      return [...finished, ...[...records.values()].map((record) => ({ ...record, state: 'pending' }))];
    },
  };
}
