import { AsyncLocalStorage } from 'node:async_hooks';

import { keepClock, readTotals } from './slowAttemptRecord.js';

// Playwright's own waits look again after 100, 250, 500 and 1000 ms (expect.poll) or 0, 20, 50, 100, 100 and 500 ms
// (a locator assertion, locator.waitFor), so a clock that ends on one of them can read up to that much later than the
// page was ready. While a clock runs, the shared waits look once per frame of the page instead: the same condition at
// the same place, only noticed sooner. Outside a clock they wait as they always did.
const clocks = new AsyncLocalStorage();

// Every clock that runs now, in whatever part of the test. The totals of a slow attempt's record are read only while none
// does, so a clock beside another one has no record of its own.
let runningClocks = 0;
let readBefore = null;

// Awaited right before a clock starts: reads the totals its record begins with. Leave it out where the measured time
// began before the clock does.
export async function readyClock() {
  readBefore = null;
  if (runningClocks === 0) readBefore = await readTotals();
}

// `missedAt` is the start of the last look that failed, in any of the clock's waits.
function newClock() {
  const clock = { at: callerOfClock(), running: true, verdicts: [], waits: [], missedAt: null, before: readBefore, startedAt: performance.now() };
  readBefore = null;
  runningClocks += 1;
  return clock;
}

async function keepRecord(clock) {
  runningClocks -= 1;
  const endedAt = performance.now();
  if (runningClocks === 0) await keepClock({ ...clock, endedAt });
}

// The spec line that started a clock, as `file:line`.
function callerOfClock() {
  const frame = String(new Error().stack).split('\n').slice(1)
    .find((line) => !/clockScope\.js|performanceHelpers\.js/u.test(line));
  return /([^\\/]+\.[cm]?js:\d+):\d+\)?$/u.exec(frame || '')?.[1] ?? null;
}

// The clocks ended since the last call, for the test's report. `latestMs` is how late the end that was read can be at
// most: the page can have been ready since the last look that failed. Whatever else the clock did after that look is in
// it too, the start of Playwright's verdict among it. It is null when no look failed: the looks then say nothing.
let endedClocks = [];
function noteEnd({ at, waits, missedAt }) {
  endedClocks.push({ at, latestMs: missedAt === null ? null : performance.now() - missedAt, waits });
}

// Called as each test begins and ends, so a clock that a failure left running does not count for the next test.
export function takeEndedClocks() {
  runningClocks = 0;
  const taken = endedClocks;
  endedClocks = [];
  return taken;
}

// Ends a clock: what it still awaits waits as it always did, and every verdict asked for while it ran must agree.
// Gives its waits: what each waited for, how many looks it took, and how late it can have noticed.
async function endClock(clock) {
  const failed = (await Promise.all(clock.verdicts)).find(Boolean);
  if (failed) throw failed;
  return clock.waits;
}

// Everything `run` awaits, however deep, belongs to the clock; what runs beside it does not. `readEnd` reads the
// clock at its end, before the verdicts are awaited. Inside another running clock the verdicts wait for that one's end,
// so they never lengthen it.
export async function whileClockRuns(run, readEnd = () => undefined) {
  const outer = clocks.getStore();
  const clock = newClock();
  await clocks.run(clock, run);
  clock.running = false;
  const end = await readEnd();
  noteEnd(clock);
  await keepRecord(clock);
  if (!outer?.running) return { end, waits: await endClock(clock) };
  outer.verdicts.push(...clock.verdicts);
  outer.waits.push(...clock.waits);
  outer.missedAt = clock.missedAt ?? outer.missedAt;
  return { end, waits: clock.waits };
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
  noteEnd(clock);
  await keepRecord(clock);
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

// The looks of one wait. `latestMs` is the time from the start of the last look that failed to the one that held, which is
// the most this wait can have noticed late; it is 0 when the first look held. A wait on the server alone has no `page`.
const FRAME_MS = 16;

export function startLooks(page, what) {
  let looks = 0;
  let lookedAt = performance.now();
  let missedAt = null;
  const began = () => {
    looks += 1;
    lookedAt = performance.now();
  };
  const missed = () => {
    missedAt = lookedAt;
    if (clockIsRunning()) clocks.getStore().missedAt = lookedAt;
  };
  return {
    // For a wait that times its looks itself.
    began,
    missed,
    // After a look that failed: until the next one. While a clock runs that is the page's next frame, or `timeout` if
    // the page never paints, or one frame's time when there is no page; outside a clock it is `pauseMs`.
    async next(pauseMs, timeout) {
      if (looks === 0) looks = 1;
      missed();
      let timer;
      const pause = (ms) => new Promise((resolve) => { timer = setTimeout(resolve, ms); });
      if (!clockIsRunning()) await pause(pauseMs);
      else if (page) await Promise.race([nextFrame(page), pause(timeout)]).finally(() => clearTimeout(timer));
      else await pause(FRAME_MS);
      began();
    },
    held() {
      const wait = { what, looks: Math.max(1, looks), latestMs: missedAt === null ? 0 : performance.now() - missedAt };
      if (clockIsRunning()) clocks.getStore().waits.push(wait);
      return wait;
    },
  };
}

// Ends when `look` first gives true, and looks again at each next frame of `page`. A page too busy to paint is not
// asked again before its next frame, so looking never queues up work behind a long task.
export async function waitAtEachFrame(page, look, { timeout = 30000, message = 'The awaited condition did not hold' } = {}) {
  const deadline = rejectAfter(timeout, `${message} (looked once per frame for ${timeout} ms)`);
  const beforeDeadline = (promise) => Promise.race([promise, deadline.expired]);
  const looks = startLooks(page, message);
  try {
    for (;;) {
      looks.began();
      if (await beforeDeadline(Promise.resolve().then(look))) return looks.held();
      looks.missed();
      await beforeDeadline(nextFrame(page));
    }
  } finally {
    deadline.clear();
  }
}

// Playwright refuses a locator that matches several elements in every state; isVisible does so too, count does not.
async function isAttached(locator) {
  if (await locator.count() === 0) return false;
  await locator.isVisible();
  return true;
}

const STATE_LOOKS = {
  attached: isAttached,
  detached: async (locator) => !await isAttached(locator),
  visible: (locator) => locator.isVisible(),
  hidden: async (locator) => !await locator.isVisible(),
};

// locator.waitFor, once per frame while a clock runs.
export async function waitForState(locator, { state = 'visible', timeout } = {}) {
  if (!clockIsRunning()) {
    await locator.waitFor({ state, timeout });
    return;
  }
  await waitAtEachFrame(locator.page(), () => STATE_LOOKS[state](locator), { timeout, message: `Expected ${locator} to be ${state}` });
}
