import { AsyncLocalStorage } from 'node:async_hooks';

// Playwright's own waits look again after 100, 250, 500 and 1000 ms (expect.poll) or 0, 20, 50, 100, 100 and 500 ms
// (a locator assertion, locator.waitFor), so a clock that ends on one of them can read up to that much later than the
// page was ready. While a clock runs, the shared waits look once per frame of the page instead: the same condition at
// the same place, only noticed sooner. Outside a clock they wait as they always did.
const clocks = new AsyncLocalStorage();

// Everything `run` awaits, however deep, belongs to the clock; what runs beside it does not.
export function whileClockRuns(run) {
  return clocks.run(true, run);
}

export function clockIsRunning() {
  return clocks.getStore() === true;
}

function rejectAfter(remainingMs, message) {
  let timer;
  const expired = new Promise((resolve, reject) => {
    timer = setTimeout(() => reject(new Error(message)), Math.max(0, remainingMs));
  });
  return { expired, clear: () => clearTimeout(timer) };
}

// The page's next frame. A document replaced meanwhile has no such frame, and the next look asks the new one, as
// Playwright's own waits do; any other failure is the caller's to see.
async function nextFrame(page) {
  try {
    // parity-check: allow-read-only-measurement-evaluate -- waits for the page's next frame; reads and changes nothing
    await page.evaluate(() => new Promise((resolve) => { requestAnimationFrame(() => resolve()); }));
  } catch (error) {
    if (!/Execution context was destroyed|Cannot find context with specified id/u.test(String(error?.message))) throw error;
  }
}

// Ends when `look` first gives true, and looks again at each next frame of `page`. A page too busy to paint is not
// asked again before its next frame, so looking never queues up work behind a long task.
export async function waitAtEachFrame(page, look, { timeout = 30000, message = 'The awaited condition did not hold' } = {}) {
  const deadline = rejectAfter(timeout, `${message} (looked once per frame for ${timeout} ms)`);
  const beforeDeadline = (promise) => Promise.race([promise, deadline.expired]);
  try {
    while (!await beforeDeadline(Promise.resolve().then(look))) {
      await beforeDeadline(nextFrame(page));
    }
  } finally {
    deadline.clear();
  }
}
