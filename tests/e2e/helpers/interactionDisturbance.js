// What else was going on while one timed interaction ran: a diagnosis, never a measure. It starts no clock and
// ends none, and nothing here is judged; the record says whether a slow interaction met a long task of the page's
// own main thread, or work the test itself was doing at that moment.
import { performance } from 'node:perf_hooks';

// Listens for the page's long main-thread tasks (50 ms and longer). Call it before the interaction's own start.
export async function startMainThreadTaskWatch(page) {
  // parity-check: allow-read-only-measurement-evaluate -- listens for long tasks; changes nothing in the page
  return page.evaluateHandle(() => {
    const tasks = [];
    const observer = typeof PerformanceObserver === 'function'
      && PerformanceObserver.supportedEntryTypes?.includes('longtask')
      ? new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) tasks.push({ startMs: entry.startTime, durationMs: entry.duration });
      })
      : null;
    observer?.observe({ type: 'longtask', buffered: false });
    return { tasks, supported: Boolean(observer), stop: () => observer?.disconnect() };
  });
}

// Stops the listener and says what it saw, with the page's clock and the test's clock read together so that a
// task's start can be placed against the test's own stamps (to within this one round trip).
export async function stopMainThreadTaskWatch(watch) {
  try {
    // parity-check: allow-read-only-measurement-evaluate -- reads what the listener kept and disconnects it
    const seen = await watch.evaluate((record) => {
      record.stop();
      return { tasks: record.tasks, supported: record.supported, pageNowMs: performance.now() };
    });
    return { ...seen, testNowMs: performance.now() };
  } finally {
    await watch.dispose();
  }
}

const round = (value) => Math.round(value * 10) / 10;
const overlaps = (startMs, endMs, window) => startMs < window.endMs && endMs > window.startMs;

// One interaction's record. All stamps are on the test's clock (performance.now() of the test process):
// startedAtMs and endedAtMs are the interaction's own start and end, as its clock took them.
export function interactionDisturbance({ seen, startedAtMs, endedAtMs, bodyReads = [], collectionEndedAtMs = null }) {
  const window = { startMs: startedAtMs, endMs: endedAtMs };
  const toTestClock = seen.testNowMs - seen.pageNowMs;
  const tasks = seen.tasks
    .map((task) => ({ startMs: task.startMs + toTestClock, durationMs: task.durationMs }))
    .filter((task) => overlaps(task.startMs, task.startMs + task.durationMs, window));
  const longest = tasks.reduce((best, task) => (best && best.durationMs >= task.durationMs ? best : task), null);
  const reads = bodyReads.filter((read) => overlaps(read.startedAtMs, read.endedAtMs, window));
  return {
    interactionMs: round(endedAtMs - startedAtMs),
    // The page's own main thread.
    longTasksSupported: seen.supported,
    longTasks: tasks.length,
    longestTaskMs: longest ? round(longest.durationMs) : 0,
    longestTaskStartAfterStartMs: longest ? round(longest.startMs - startedAtMs) : null,
    // The test's own work in the same window: reads of cover image bodies over the browser's protocol.
    bodyReads: reads.length,
    longestBodyReadMs: reads.length ? round(Math.max(...reads.map((read) => read.endedAtMs - read.startedAtMs))) : 0,
    // How long before the interaction's start the last forced garbage collection ended (null: none forced).
    collectionEndedBeforeStartMs: collectionEndedAtMs === null ? null : round(startedAtMs - collectionEndedAtMs),
  };
}

// Stops the listener and gives the interaction's record. It is read in a finally, so it never fails: a page that is
// gone leaves a record that says so, and the case keeps the error it already has.
export async function readInteractionDisturbance(watch, window) {
  try {
    return interactionDisturbance({ seen: await stopMainThreadTaskWatch(watch), ...window });
  } catch (error) {
    return { interactionMs: round(window.endedAtMs - window.startedAtMs), unavailable: error.message, longestTaskMs: 0 };
  }
}

// The forced garbage collections of one test and the clocks timed around them. Kept in the test's own process and
// written with its report (rawMetrics.clockDisturbances); nothing here is judged, and noting takes no page call.
const noImageResponses = () => ({ seen: 0, bodiesRead: 0, bodyReadMs: 0 });
const disturbances = { lastCollectionEndedAtMs: null, forcedCollections: 0, clocks: [], checkpoints: [], imageResponses: noImageResponses() };
// A test without a performance report never drains its list: it is kept short instead of growing with the run.
const KEPT_NOTES = 2000;
const keep = (list, note) => {
  if (list.length >= KEPT_NOTES) list.shift();
  list.push(note);
};

// Called by every place that forces a collection, right after it.
export function noteForcedCollectionEnd() {
  disturbances.lastCollectionEndedAtMs = performance.now();
  disturbances.forcedCollections += 1;
}

export const lastForcedCollectionEndedAtMs = () => disturbances.lastCollectionEndedAtMs;

// How long ago the last forced collection ended (null: none in this test yet).
export function sinceForcedCollectionEndMs() {
  return disturbances.lastCollectionEndedAtMs === null ? null : round(performance.now() - disturbances.lastCollectionEndedAtMs);
}

// A clock a shared helper timed: { kind, collectionEndedBeforeStartMs, durationMs, ... }.
export function noteMeasuredClock(clock) {
  keep(disturbances.clocks, clock);
}

// A timing checkpoint as it is written. It knows its value, not its clock's start: the time from the collection's
// end to this moment, less the value, is the most the collection can have ended before that start (it is less by
// whatever passed between the clock's end and this call, and negative when a collection ran after the start).
export function noteTimingCheckpoint(key, timingMs) {
  const sinceMs = sinceForcedCollectionEndMs();
  keep(disturbances.checkpoints, {
    key,
    timingMs,
    collectionEndedBeforeStartAtMostMs: sinceMs === null || !Number.isFinite(timingMs) ? null : round(sinceMs - timingMs),
  });
}

// The image responses the cover-lookup actions saw, and the bodies of them the test read over the protocol.
export function noteImageResponseSeen() {
  disturbances.imageResponses.seen += 1;
}

export function noteImageBodyRead(durationMs) {
  disturbances.imageResponses.bodiesRead += 1;
  disturbances.imageResponses.bodyReadMs = round(disturbances.imageResponses.bodyReadMs + durationMs);
}

export function resetClockDisturbances() {
  Object.assign(disturbances, {
    lastCollectionEndedAtMs: null, forcedCollections: 0, clocks: [], checkpoints: [], imageResponses: noImageResponses(),
  });
}

// The test's list, for its report; the next test starts empty.
export function drainClockDisturbances() {
  const { forcedCollections, clocks, checkpoints, imageResponses } = disturbances;
  resetClockDisturbances();
  return { forcedCollections, clocks, checkpoints, imageResponses };
}
