// What the page itself recorded of its requests and long tasks, attached when a timed step has already failed: a
// slow step names the request or task that took the time. Read after the fact only, so nothing is added to a
// measured interval and a passing test never touches the page.

// A browser keeps 250 requests unless the page asks for more.
const PAGE_REQUEST_RECORD_SIZE = 250;
// And its first 200 long tasks.
export const PAGE_LONG_TASK_RECORD_SIZE = 200;

// Runs in the page. Long tasks are only handed to an observer, in a task of their own: one short turn collects them.
export async function readPageTimings() {
  const longTasks = await new Promise((resolve) => {
    const found = [];
    let observer = null;
    try {
      observer = new PerformanceObserver((list) => { found.push(...list.getEntries()); });
      observer.observe({ type: 'longtask', buffered: true });
    } catch {
      resolve(null);
      return;
    }
    setTimeout(() => {
      found.push(...observer.takeRecords());
      observer.disconnect();
      resolve(found.map(({ startTime, duration }) => ({ startTime, duration })));
    }, 100);
  });
  return {
    timeOrigin: performance.timeOrigin,
    now: performance.now(),
    resources: performance.getEntriesByType('resource').map(({
      name, initiatorType, startTime, duration, requestStart, responseStart,
    }) => ({ name, initiatorType, startTime, duration, requestStart, responseStart })),
    longTasks,
  };
}

// The attachment is read outside this machine (a CI artifact): an address keeps its path and the names of its
// query parameters and loses their values, so no token and no searched name is written.
export function addressWithoutQueryValues(address) {
  let url;
  try {
    url = new URL(address);
  } catch {
    return 'unreadable address';
  }
  if (!/^https?:$/.test(url.protocol)) return url.protocol;
  const names = [...new Set(url.searchParams.keys())];
  return `${url.origin}${url.pathname}${names.length ? `?${names.join('&')}` : ''}`;
}

function formatPageTimings({ timeOrigin, now, resources, longTasks }) {
  const at = (ms) => new Date(timeOrigin + ms).toISOString();
  const full = resources.length >= PAGE_REQUEST_RECORD_SIZE
    ? ` (the page records ${PAGE_REQUEST_RECORD_SIZE} unless told otherwise: later requests may be missing)`
    : '';
  return [
    `Read at ${at(now)}. Each line: start, duration, what.`,
    `Requests: ${resources.length}${full}`,
    ...resources.map((entry) => {
      // Another origin exposes its phases only when it allows it; the start and the duration are always there.
      const answer = entry.requestStart > 0 && entry.responseStart > 0
        ? `answer began after ${Math.round(entry.responseStart - entry.requestStart)} ms`
        : 'answer time not exposed';
      return `${at(entry.startTime)} ${Math.round(entry.duration)} ms (${answer}) ${entry.initiatorType} ${addressWithoutQueryValues(entry.name)}`;
    }),
    longTasks ? `Long tasks: ${longTasks.length}` : 'Long tasks: not reported by this browser',
    ...(longTasks || []).map((task) => `${at(task.startTime)} ${Math.round(task.duration)} ms long task`),
  ].join('\n');
}

// Call from the catch of a step that already failed, then rethrow: a page that cannot be read attaches why instead.
export async function attachPageTimings(testInfo, page, name) {
  try {
    // parity-check: allow-read-only-measurement-evaluate: reads the page's own performance record after a failure.
    const timings = await page.evaluate(readPageTimings);
    await testInfo.attach(`${name}-page-timings.txt`, { body: formatPageTimings(timings), contentType: 'text/plain' });
  } catch (error) {
    await testInfo.attach(`${name}-page-timings-error.txt`, {
      body: `Failed to read page timings: ${error?.message || error}`, contentType: 'text/plain',
    });
  }
}
