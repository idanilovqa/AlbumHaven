// What the page itself recorded of its requests, long tasks and long frames, attached when a timed step has already
// failed: a slow step names the request or task that took the time, and the script or drawing inside that task. Read
// after the fact only, so nothing is added to a measured interval and a passing test never touches the page.

// A browser keeps 250 requests unless the page asks for more.
const PAGE_REQUEST_RECORD_SIZE = 250;
// And its first 200 long tasks.
export const PAGE_LONG_TASK_RECORD_SIZE = 200;

// Runs in the page. Long tasks and frames are only handed to an observer, in a task of their own: one short turn
// collects them. Long frames are read only on request: another caller reads long tasks inside a running case.
export async function readPageTimings({ longFrames: withLongFrames = false } = {}) {
  const recorded = (type) => new Promise((resolve) => {
    if (!PerformanceObserver.supportedEntryTypes.includes(type)) {
      resolve(null);
      return;
    }
    const found = [];
    const observer = new PerformanceObserver((list) => { found.push(...list.getEntries()); });
    observer.observe({ type, buffered: true });
    setTimeout(() => {
      found.push(...observer.takeRecords());
      observer.disconnect();
      resolve(found);
    }, 100);
  });
  const [longTasks, longFrames] = await Promise.all([
    recorded('longtask'), withLongFrames ? recorded('long-animation-frame') : undefined,
  ]);
  return {
    origin: location.origin,
    timeOrigin: performance.timeOrigin,
    now: performance.now(),
    resources: performance.getEntriesByType('resource').map(({
      name, initiatorType, startTime, duration, requestStart, responseStart,
    }) => ({ name, initiatorType, startTime, duration, requestStart, responseStart })),
    longTasks: longTasks && longTasks.map(({ startTime, duration }) => ({ startTime, duration })),
    longFrames: longFrames && longFrames.map(({
      startTime, duration, renderStart, styleAndLayoutStart, scripts,
    }) => ({
      startTime, duration, renderStart, styleAndLayoutStart,
      scripts: scripts.map((script) => ({
        startTime: script.startTime,
        duration: script.duration,
        invokerType: script.invokerType,
        sourceURL: script.sourceURL,
        sourceFunctionName: script.sourceFunctionName,
        sourceCharPosition: script.sourceCharPosition,
        forcedStyleAndLayoutDuration: script.forcedStyleAndLayoutDuration,
      })),
    })),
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

// Only the app's own scripts are named: by file, function and place in the file, never by address.
function scriptSource({ sourceURL, sourceFunctionName, sourceCharPosition }, origin) {
  let url;
  try {
    url = new URL(sourceURL);
  } catch {
    return 'a script without a file';
  }
  if (url.origin !== origin || !url.pathname.startsWith('/static/')) return "a script outside the app's files";
  const name = /^[\w$.# ]+$/u.test(sourceFunctionName || '') ? sourceFunctionName : 'unnamed function';
  const place = sourceCharPosition >= 0 ? ` at character ${sourceCharPosition}` : '';
  return `${name} in ${url.pathname.split('/').pop()}${place}`;
}

function formatLongFrames(longFrames, at, origin) {
  if (longFrames === undefined) return [];
  if (!longFrames) return ['Long frames: not reported by this browser'];
  return [
    `Long frames: ${longFrames.length}`,
    ...longFrames.flatMap((frame) => {
      // A frame that drew nothing has no drawing start.
      const after = (ms) => `after ${Math.round(ms - frame.startTime)} ms`;
      const drawing = frame.renderStart > 0
        ? `drawing began ${after(frame.renderStart)}${frame.styleAndLayoutStart > 0 ? `, its style and layout ${after(frame.styleAndLayoutStart)}` : ''}`
        : 'nothing drawn';
      return [
        `${at(frame.startTime)} ${Math.round(frame.duration)} ms long frame (${drawing})`,
        ...frame.scripts.map((script) => `  ${at(script.startTime)} ${Math.round(script.duration)} ms ${script.invokerType}: ${
          scriptSource(script, origin)}, forced style and layout ${Math.round(script.forcedStyleAndLayoutDuration)} ms`),
      ];
    }),
  ];
}

function formatPageTimings({ origin, timeOrigin, now, resources, longTasks, longFrames }) {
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
    ...formatLongFrames(longFrames, at, origin),
  ].join('\n');
}

// Call from the catch of a step that already failed, then rethrow: a page that cannot be read attaches why instead.
export async function attachPageTimings(testInfo, page, name) {
  try {
    // parity-check: allow-read-only-measurement-evaluate: reads the page's own performance record after a failure.
    const timings = await page.evaluate(readPageTimings, { longFrames: true });
    await testInfo.attach(`${name}-page-timings.txt`, { body: formatPageTimings(timings), contentType: 'text/plain' });
  } catch (error) {
    await testInfo.attach(`${name}-page-timings-error.txt`, {
      body: `Failed to read page timings: ${error?.message || error}`, contentType: 'text/plain',
    });
  }
}
