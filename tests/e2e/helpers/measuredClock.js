import { performance } from 'node:perf_hooks';

// How often a wait that ends a measured clock looks again. Playwright's own waits look again after 100, 250, 500
// and 1000 ms (expect.poll) or 20, 50, 100, 100 and 500 ms (a locator assertion), so a clock that ends on one of
// them can only stop at those steps and reads up to that much later than the app was ready. A measured clock ends
// on this interval instead: the same condition, seen once a frame.
export const MEASURED_CLOCK_PROBE_INTERVALS_MS = Object.freeze([16]);

// Waits until `probe` gives `expected`, looking again every MEASURED_CLOCK_PROBE_INTERVALS_MS, and says what the
// looking cost: how many times it looked and how long one look took on average.
export async function waitForMeasuredClockEnd(expect, probe, { timeout, expected = true, message } = {}) {
  let probes = 0;
  let probeMs = 0;
  await expect.poll(async () => {
    const startedAt = performance.now();
    try {
      return await probe();
    } finally {
      probes += 1;
      probeMs += performance.now() - startedAt;
    }
  }, { timeout, intervals: [...MEASURED_CLOCK_PROBE_INTERVALS_MS], message }).toBe(expected);
  return { probes, meanProbeMs: probeMs / probes };
}

// The cost of several waits that ended one clock in turn.
export function combinedMeasuredClockProbes(...waits) {
  const probes = waits.reduce((sum, wait) => sum + wait.probes, 0);
  return { probes, meanProbeMs: waits.reduce((sum, wait) => sum + (wait.meanProbeMs * wait.probes), 0) / probes };
}
