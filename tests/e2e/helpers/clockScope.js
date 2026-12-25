import { AsyncLocalStorage } from 'node:async_hooks';

// Playwright's own waits look again after 100, 250, 500 and 1000 ms (expect.poll) or 0, 20, 50, 100, 100 and 500 ms
// (a locator assertion, locator.waitFor), so a clock that ends on one of them can read up to that much later than the
// page was ready. While a clock runs, the shared waits look once per frame of the page instead: the same condition at
// the same place, only noticed sooner. Outside a clock they wait as they always did.
const clocks = new AsyncLocalStorage();

const newClock = () => ({ running: true, verdicts: [], waits: [] });

// Ends a clock: what it still awaits waits as it always did, and every verdict asked for while it ran must agree.
// Gives its waits: what each waited for, how many looks it took, and how late its end can be at most.
async function endClock(clock) {
  const failed = (await Promise.all(clock.verdicts)).find(Boolean);
  if (failed) throw failed;
  return clock.waits;
}

// Everything `run` awaits, however deep, belongs to the clock; what runs beside it does not. `readEnd` reads the
// clock at its end, before the verdicts are awaited.
export async function whileClockRuns(run, readEnd = () => undefined) {
  const clock = newClock();
  await clocks.run(clock, run);
  clock.running = false;
  const end = await readEnd();
  return { end, waits: await endClock(clock) };
}

// For a clock a spec reads by hand: marks it running from here in the calling function and gives its start.
export function startClock() {
  clocks.enterWith(newClock());
  return performance.now();
}

// Awaited after the last reading of a hand-read clock.
export async function stopClock() {
  const clock = clocks.getStore();
  if (!clock?.running) throw new Error('No clock is running here.');
  clock.running = false;
  return endClock(clock);
}

// Keeps a verdict for the clock's end; its failure is thrown there.
export function askAfterClock(verdict) {
  clocks.getStore().verdicts.push(verdict.then(() => null, (error) => error));
}

export function clockIsRunning() {
  return clocks.getStore()?.running === true;
}

export class FrameWaitTimeout extends Error {}

function rejectAfter(remainingMs, message) {
  let timer;
  const expired = new Promise((resolve, reject) => {
    timer = setTimeout(() => reject(new FrameWaitTimeout(message)), Math.max(0, remainingMs));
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
// asked again before its next frame, so looking never queues up work behind a long task. Records how many looks it
// took and `latestMs`: the time from the start of the last look that failed to the end, which is the most the end can be
// late. It is 0 when the first look held.
export async function waitAtEachFrame(page, look, { timeout = 30000, message = 'The awaited condition did not hold' } = {}) {
  const deadline = rejectAfter(timeout, `${message} (looked once per frame for ${timeout} ms)`);
  const beforeDeadline = (promise) => Promise.race([promise, deadline.expired]);
  let looks = 0;
  let missedAt = null;
  try {
    for (;;) {
      const lookedAt = performance.now();
      looks += 1;
      if (await beforeDeadline(Promise.resolve().then(look))) {
        const wait = { what: message, looks, latestMs: missedAt === null ? 0 : performance.now() - missedAt };
        clocks.getStore()?.waits.push(wait);
        return wait;
      }
      missedAt = lookedAt;
      await beforeDeadline(nextFrame(page));
    }
  } finally {
    deadline.clear();
  }
}
