import { isRootGalleryContinuationUrl } from './productionViewObserver.js';

// Records the application's own GET requests for the given paths while it runs. Read-only: it
// observes the production request path and never routes or answers a request. The root gallery's
// own next-page requests are not navigation and are left out unless asked for.
export function recordAppRequests(page, paths = ['/view-data'], { includeRootContinuation = false } = {}) {
  const watched = new Set(paths);
  const requests = [];
  const listener = (request) => {
    if (request.method() !== 'GET') return;
    const url = request.url();
    if (!watched.has(new URL(url).pathname)) return;
    if (!includeRootContinuation && isRootGalleryContinuationUrl(url)) return;
    requests.push(url);
  };
  page.on('request', listener);
  let stopped = false;
  return {
    read: () => requests.slice(),
    stop() {
      if (!stopped) page.off('request', listener);
      stopped = true;
      return requests.slice();
    },
  };
}
