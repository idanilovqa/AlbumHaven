// "Presses during a scan": one trivial signed-in read, sent at a
// fixed interval and a bounded number of times, while a scan runs. The reads go out from the test process with
// the page's session, not through the page, so a busy page takes no part in a sample: what is measured is
// whether the server still answers a press. A sample is the time from sending a read to its complete answer.

import { authenticatedPageGetRequest } from './authenticatedPageRequest.js';

// The account the device copy belongs to: one keyed session read, no library data.
const PRESS_SAMPLE_PATH = '/app-copy/account';
export const PRESS_SAMPLE_INTERVAL_MS = 100;
export const PRESS_SAMPLE_COUNT = 100;

function percentile(sorted, fraction) {
  return sorted[Math.min(sorted.length - 1, Math.ceil(sorted.length * fraction) - 1)];
}

// Sends PRESS_SAMPLE_COUNT reads, one every PRESS_SAMPLE_INTERVAL_MS whether or not the one before it has been
// answered, and returns how long the answers took. `until`, asked before each read, ends the sampling earlier.
// A read that fails or is refused fails the sampling. The signed-in request is built once, before the first
// timed read.
export async function samplePresses(page, {
  count = PRESS_SAMPLE_COUNT, intervalMs = PRESS_SAMPLE_INTERVAL_MS, until = () => false,
} = {}) {
  // Each read opens its own connection (the helper's Connection: close), as a first press does.
  const request = await authenticatedPageGetRequest(page, PRESS_SAMPLE_PATH, { headers: { 'Cache-Control': 'no-store' } });
  const pending = [];
  await new Promise((resolve) => {
    const timer = setInterval(() => {
      if (until()) {
        clearInterval(timer);
        resolve();
        return;
      }
      const sentAt = performance.now();
      const at = new Date().toISOString();
      pending.push(
        page.request.get(request.target, request.options)
          .then(async (response) => {
            await response.body();
            if (!response.ok()) throw new Error(`GET ${PRESS_SAMPLE_PATH} answered ${response.status()}.`);
            return { at, ms: performance.now() - sentAt };
          })
          // Held until every read has settled, then thrown below: a failure must not go unhandled meanwhile.
          .then((sample) => sample, (error) => ({ error })),
      );
      if (pending.length >= count) {
        clearInterval(timer);
        resolve();
      }
    }, intervalMs);
  });
  const samples = await Promise.all(pending);
  const failed = samples.find((sample) => sample.error);
  if (failed) throw failed.error;
  // Each read's sending time and duration, to find what the server's log says of the same moment.
  return summarizePresses(samples.map(({ at, ms }) => [at, Math.round(ms * 10) / 10]));
}

export function summarizePresses(timeline) {
  const sorted = timeline.map(([, ms]) => ms).sort((a, b) => a - b);
  return {
    count: sorted.length,
    p50Ms: percentile(sorted, 0.5),
    p95Ms: percentile(sorted, 0.95),
    maxMs: sorted[sorted.length - 1],
    timeline,
  };
}
