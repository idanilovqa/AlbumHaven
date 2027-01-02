// What else was going on while one timed interaction ran: a diagnosis, never a measure. It starts no clock and
// ends none, and nothing here is judged; the record says whether a slow interaction met a long task of the page's
// own main thread, or work the test itself was doing at that moment.
import os from 'node:os';
import { performance } from 'node:perf_hooks';

import { endedClocksSoFar } from './clockScope.js';
import { PAGE_LONG_TASK_RECORD_SIZE, readPageTimings } from './pageTimings.js';
import { connectionsAround, readConnectionStarts } from './slowMeasureServer.js';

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
const disturbances = {
  lastCollectionEndedAtMs: null, forcedCollections: 0, clocks: [], checkpoints: [], imageResponses: noImageResponses(),
  places: [], slowMeasures: [],
};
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
  keep(disturbances.places, { key, timingMs, ...placeOfNote(timingMs) });
  const sinceMs = sinceForcedCollectionEndMs();
  keep(disturbances.checkpoints, {
    key,
    timingMs,
    collectionEndedBeforeStartAtMostMs: sinceMs === null || !Number.isFinite(timingMs) ? null : round(sinceMs - timingMs),
  });
}

// One sample of a measure whose slowest is judged at the end of the case: by then seconds have passed and the app may
// have been started anew. Call it as soon as the sample is taken.
export function noteSample(key, timingMs) {
  keep(disturbances.places, { key, timingMs, ...placeOfNote(timingMs) });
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
    places: [], slowMeasures: [],
  });
}

// The test's list, for its report; the next test starts empty.
export function drainClockDisturbances() {
  const { forcedCollections, clocks, checkpoints, imageResponses, slowMeasures } = disturbances;
  resetClockDisturbances();
  return { forcedCollections, clocks, checkpoints, imageResponses, slowMeasures };
}

// What the processors and the test's own process did all through a test, so that any stretch of it can be looked up
// afterwards. It asks the page nothing. A tick is late by as long as this process computed or stood still.
const TICK_MS = 20;
const LATE_MS = 25;
const PROCESSORS_EVERY_MS = 100;
let currentWatch = null;

export function startMomentWatch({ now = () => performance.now(), cpus = os.cpus, usage = process.cpuUsage, programs = null } = {}) {
  const readProcessors = () => {
    const times = cpus().map((processor) => processor.times);
    const idle = times.reduce((sum, each) => sum + each.idle, 0);
    const busy = times.reduce((sum, each) => sum + each.user + each.nice + each.sys + each.irq, 0);
    return { at: now(), processors: times.length, busy, all: busy + idle };
  };
  const readings = [readProcessors()];
  const pauses = [];
  let last = now();
  let used = usage();
  const tick = () => {
    const at = now();
    const spent = usage();
    const lateMs = at - last - TICK_MS;
    if (lateMs >= LATE_MS) {
      pauses.push({ from: at - lateMs, to: at, computedMs: (spent.user + spent.system - used.user - used.system) / 1000 });
    }
    last = at;
    used = spent;
    if (at - readings.at(-1).at >= PROCESSORS_EVERY_MS) readings.push(readProcessors());
  };
  const timer = setInterval(tick, TICK_MS);
  timer.unref();
  const watch = {
    tick,
    programs,
    during({ startedAtMs, endedAtMs }) {
      tick(); // a pause still under way counts
      if (readings.at(-1).at < endedAtMs) readings.push(readProcessors());
      // The readings around the stretch: it is known no finer than they lie apart.
      const before = readings.findLast((reading) => reading.at <= startedAtMs) || readings[0];
      const after = readings.find((reading) => reading.at >= endedAtMs) || readings.at(-1);
      const all = after.all - before.all;
      const longest = pauses.filter((pause) => overlaps(pause.from, pause.to, { startMs: startedAtMs, endMs: endedAtMs }))
        .reduce((best, pause) => (best && best.to - best.from >= pause.to - pause.from ? best : pause), null);
      return {
        processors: after.processors,
        busyPercent: all > 0 ? Math.round(100 * (after.busy - before.busy) / all) : null,
        busyOverMs: round(after.at - before.at),
        testPauseMs: longest ? round(longest.to - longest.from) : 0,
        testPauseStartAfterStartMs: longest ? round(longest.from - startedAtMs) : null,
        testComputedMs: longest ? round(longest.computedMs) : null,
      };
    },
    // The busy share of the whole case so far: whether a measure's own share is high shows only beside it.
    busyPercentOfCase() {
      const all = readings.at(-1).all - readings[0].all;
      return all > 0 ? Math.round(100 * (readings.at(-1).busy - readings[0].busy) / all) : null;
    },
    caseSoFar() {
      tick();
      return {
        processor: cpus()[0]?.model.trim(), processors: readings.at(-1).processors,
        busyPercent: watch.busyPercentOfCase(), busyOverMs: round(readings.at(-1).at - readings[0].at),
      };
    },
    stop() {
      clearInterval(timer);
      if (currentWatch === watch) currentWatch = null;
    },
  };
  currentWatch = watch;
  return watch;
}

// When a measure ran. Its clock is the last one that took as long as its value. A value read inside a longer clock, or by
// the page, gets that whole clock, for where in it the value lies is not known; one without a clock, the time before its note.
const clockOf = (timingMs) => endedClocksSoFar().filter((clock) => Math.abs(clock.endedAtMs - clock.startedAtMs - timingMs) <= 2);

function placeOfNote(timingMs) {
  if (!Number.isFinite(timingMs)) return { placedBy: null };
  const own = clockOf(timingMs).at(-1);
  if (own) return { startedAtMs: own.startedAtMs, endedAtMs: own.endedAtMs, placedBy: 'its clock' };
  const notedAtMs = performance.now();
  const around = endedClocksSoFar().at(-1);
  if (!(around?.endedAtMs > notedAtMs - timingMs)) return { startedAtMs: notedAtMs - timingMs, endedAtMs: notedAtMs, placedBy: 'its note' };
  const startedAtMs = Math.min(around.startedAtMs, around.endedAtMs - timingMs);
  return { startedAtMs, endedAtMs: around.endedAtMs, placedBy: 'the clock around it' };
}

function placeOfRow({ checkpointKey, key, metricId, actual }) {
  const names = [checkpointKey, key, metricId].filter(Boolean);
  // Of the same value noted more than once the first note lies nearest its clock; another sample's value can be close.
  const off = (place) => Math.abs(place.timingMs - actual);
  const noted = disturbances.places.filter((place) => names.includes(place.key) && off(place) < 1)
    .reduce((best, place) => (best && off(best) <= off(place) ? best : place), null);
  if (noted) return noted;
  // A row noted nowhere has a place only if one clock alone can be meant.
  const [clock, another] = clockOf(actual);
  return clock && !another ? { startedAtMs: clock.startedAtMs, endedAtMs: clock.endedAtMs, placedBy: 'its clock' } : { placedBy: null };
}

// The page's long tasks from its own record, read once after the case: no listener runs while anything is timed.
async function readKeptLongTasks(page) {
  try {
    // parity-check: allow-read-only-measurement-evaluate -- reads the page's own performance record after the case
    const { now, longTasks } = await page.evaluate(readPageTimings);
    return {
      pageNowMs: now, testNowMs: performance.now(), supported: longTasks !== null,
      tasks: (longTasks || []).map(({ startTime, duration }) => ({ startMs: startTime, durationMs: duration })),
    };
  } catch (error) {
    // Its first line, cut: the rest can carry addresses and file paths, and this goes into a log.
    return { unavailable: String(error?.message || error).split(/\r?\n/u)[0].slice(0, 200) };
  }
}

function pageDuring(seen, { startedAtMs, endedAtMs }) {
  if (seen.unavailable) return { pageUnavailable: seen.unavailable };
  const { longTasksSupported, longTasks, longestTaskMs, longestTaskStartAfterStartMs } = interactionDisturbance({ seen, startedAtMs, endedAtMs });
  // A page opened during the measure knows nothing of the time before it, and a full record nothing of what came later.
  const pageBeganAfterStartMs = round(seen.testNowMs - seen.pageNowMs - startedAtMs);
  return {
    ...(longTasksSupported ? { longTasks, longestTaskMs, longestTaskStartAfterStartMs } : { longTasks: null }),
    ...(pageBeganAfterStartMs > 0 ? { pageBeganAfterStartMs } : {}),
    ...(seen.tasks.length >= PAGE_LONG_TASK_RECORD_SIZE ? { longTaskRecordFull: true } : {}),
  };
}

// One line for every case, slow or not: how busy the machine was all through it, and with what. A slow case's figures say
// little without those of a good one on the same kind of processor.
export async function writeCaseLoad(reportId, log = console.log) {
  if (!currentWatch) return;
  const load = { reportId, ...currentWatch.caseSoFar(), ...await currentWatch.programs?.duringCase() };
  log(`[case-load] ${JSON.stringify(load)}`);
}

// One line, in the log and in the report, for each judged time of a case that is over its target, whether or not it is
// within its limit. `rows` are the report's own. It judges nothing, and within the targets it does not touch the page.
export async function writeSlowMeasures(page, rows, log = console.log, readConnections = readConnectionStarts) {
  const slow = rows.filter((row) => row.units === 'ms' && row.actual > row.targetMaximum);
  if (!slow.length) return [];
  const seen = await readKeptLongTasks(page);
  const connections = await readConnections();
  const sinceEpochMs = Date.now() - performance.now();
  const entryOf = async (row) => {
    const { startedAtMs, endedAtMs, placedBy } = placeOfRow(row);
    return {
      metricId: row.metricId || row.key,
      actualMs: round(row.actual), targetMs: row.targetMaximum, limitMs: row.hardCeiling, placedBy,
      ...(placedBy ? {
        lookedOverMs: round(endedAtMs - startedAtMs),
        ...pageDuring(seen, { startedAtMs, endedAtMs }),
        ...currentWatch?.during({ startedAtMs, endedAtMs }),
        ...(currentWatch ? { busyPercentOfCase: currentWatch.busyPercentOfCase() } : {}),
        // The runner looks up the app's log for this stretch once the start has ended (slow-measure-app-log.cjs).
        startedAt: round(startedAtMs + sinceEpochMs),
        ...connectionsAround(connections, { startedAt: startedAtMs + sinceEpochMs, lastedMs: endedAtMs - startedAtMs }),
        ...await currentWatch?.programs?.during({ startedAt: startedAtMs + sinceEpochMs, lastedMs: endedAtMs - startedAtMs }),
      } : {}),
    };
  };
  const entries = [];
  for (const row of slow) entries.push(await entryOf(row));
  disturbances.slowMeasures = entries;
  for (const entry of entries) log(`[slow-measure] ${JSON.stringify(entry)}`);
  return disturbances.slowMeasures;
}
