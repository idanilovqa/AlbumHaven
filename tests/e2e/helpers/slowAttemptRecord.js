// What a measure over its target leaves behind: who did the work while its clock ran. A diagnosis: nothing is judged by it.
// Every part is a running total read before the clock starts and again after it has ended, or a list the browser keeps by
// itself, so nothing is read while a clock runs. ALBUM_HAVEN_E2E_SLOW_RECORD=off leaves it out.
//
// A hosted machine that was held up looks like slow work of whoever ran: the cycles are counted by a clock that normally
// runs on while the hypervisor holds a processor, so that time is charged to the process, or the idle one, that was on it.
// No total read here shows it, and none may be read as ruling it out.
import { spawn } from 'node:child_process';
import path from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';

const READER = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../scripts/ci/processor_totals.py');
// It is asked outside the clocks only. A full computer answers late, and that is the one the record is for.
const READER_TIMEOUT_MS = 5000;
// Its first answer waits for the program to start, before the test begins.
const READER_START_MS = 15000;
const KEPT_CLOCKS = 400;
const KEPT_FRAMES = 3;
// Some measures are read from the wall clock, in whole milliseconds.
const ROUNDING_MS = 2;
// Where the words below begin. They choose a sentence, never a verdict on the case.
const MOSTLY = 0.5;
const FULL = 0.85;

const round = (value) => Math.round(value * 10) / 10;
// A part that cannot be read is left out, and every record of the test says why. It never fails the case.
const unread = new Set();
async function readPart(read) {
  try {
    return await read();
  } catch (error) {
    unread.add(String(error.message).split('\n')[0]);
    return null;
  }
}

// The program that reads the processor totals: one per test process, asleep between two questions. One that is late or
// gone is not asked again, and the records say that its part is missing.
function startReader() {
  let child = null;
  const waiting = [];
  const end = (why) => {
    if (child) unread.add(`processor totals: ${why}`);
    child?.kill();
    child = null;
    while (waiting.length) waiting.shift()(null);
  };
  child = spawn(process.env.PLAYWRIGHT_PYTHON || 'python', ['-I', READER], { stdio: ['pipe', 'pipe', 'ignore'], windowsHide: true });
  child.on('error', () => end('not started')).on('exit', () => end('ended'));
  child.stdin.on('error', () => end('ended'));
  createInterface({ input: child.stdout }).on('line', (line) => waiting.shift()?.(JSON.parse(line)));
  for (const held of [child, child.stdin, child.stdout]) held.unref();
  return (question, timeoutMs = READER_TIMEOUT_MS) => new Promise((resolve) => {
    if (!child) {
      resolve(null);
      return;
    }
    const late = setTimeout(() => end('no answer in time'), timeoutMs);
    waiting.push((answer) => { clearTimeout(late); resolve(answer); });
    child.stdin.write(`${question}\n`);
  });
}

let ask = null;
let watched = null;
let clocks = [];
const overTarget = new Map();

export async function watchPage(page, { port, env = process.env } = {}) {
  clocks = [];
  overTarget.clear();
  unread.clear();
  watched = null;
  if (env.ALBUM_HAVEN_E2E_SLOW_RECORD === 'off') return;
  if (process.platform === 'win32' && !ask) {
    ask = startReader();
    await ask('read', READER_START_MS);
  }
  const session = await readPart(() => page.context().newCDPSession(page));
  await readPart(() => session.send('Performance.enable'));
  watched = { page, session, port };
}

function keep(clock) {
  clocks.push(clock);
  if (clocks.length > KEPT_CLOCKS) clocks.shift();
}

// The page's main thread: seconds of work since the document's process began.
async function pageTotals() {
  const answer = await readPart(() => watched.session.send('Performance.getMetrics'));
  if (!answer) return null;
  const of = Object.fromEntries(answer.metrics.map(({ name, value }) => [name, value]));
  return {
    workMs: of.TaskDuration * 1000, scriptMs: of.ScriptDuration * 1000,
    layoutMs: (of.LayoutDuration + of.RecalcStyleDuration) * 1000,
  };
}

export async function readTotals() {
  if (!watched) return null;
  const [reading, page] = await Promise.all([ask?.('read') ?? null, pageTotals()]);
  return { readingId: reading?.id ?? null, page, runner: performance.eventLoopUtilization() };
}

// The browser's own list of frames over 50 ms, those that overlap the clock: how long, and each one's longest script. The
// browser keeps the first 200 of a document; `listFull` says that later ones can be missing.
const longFrames = (startedAtEpoch, endedAtEpoch) => readPart(() => (
  // parity-check: allow-read-only-measurement-evaluate -- reads the browser's own list after the clock has ended
  watched.page.evaluate(({ from, to, kept }) => {
    const observer = new PerformanceObserver(() => {});
    observer.observe({ type: 'long-animation-frame', buffered: true });
    const listed = observer.takeRecords();
    observer.disconnect();
    const frames = listed.filter(({ startTime, duration }) => (
      performance.timeOrigin + startTime < to && performance.timeOrigin + startTime + duration > from
    ));
    return {
      count: frames.length,
      listFull: listed.length >= 200,
      longest: frames.sort((a, b) => b.duration - a.duration).slice(0, kept).map((frame) => {
        const script = [...frame.scripts].sort((a, b) => b.duration - a.duration)[0];
        return {
          startMs: Math.round(performance.timeOrigin + frame.startTime - from),
          durationMs: Math.round(frame.duration),
          script: script ? {
            durationMs: Math.round(script.duration),
            name: script.sourceFunctionName,
            file: script.sourceURL.split(/[?#]/u)[0].split('/').pop(),
            position: script.sourceCharPosition,
          } : null,
        };
      }),
    };
  }, { from: startedAtEpoch, to: endedAtEpoch, kept: KEPT_FRAMES })
));

// One ended clock, with what was read before it. `ms` is the clock's own length.
export async function keepClock({ at, before, startedAt, endedAt }) {
  if (!watched || !before) return;
  const after = await readTotals();
  const frames = await longFrames(performance.timeOrigin + startedAt, performance.timeOrigin + endedAt);
  keep({ at, ms: endedAt - startedAt, before, after, frames });
}

// A series whose samples follow each other: each sample between the reading after the one before it and its own.
export function keepSample({ at, ms, before, after }) {
  if (watched && before && after) keep({ at, ms, before, after, frames: null });
}

// Called for every judged time. A measure judged again (a running maximum) keeps its longest.
export function noteOverTarget({ metricId, actualMs, targetMaximum, targetMet }) {
  if (!watched || targetMet || !Number.isFinite(actualMs)) return;
  if (actualMs > (overTarget.get(metricId)?.actualMs ?? 0)) overTarget.set(metricId, { metricId, actualMs, targetMaximum });
}

function pageWork({ before, after }) {
  if (!before.page || !after.page) return null;
  const work = Object.fromEntries(Object.keys(after.page).map((key) => [key, round(after.page[key] - before.page[key])]));
  // A page that was replaced by one in another process counts from there.
  return Object.values(work).some((ms) => !(ms >= 0)) ? null : work;
}

// The sentences that hold, or that none does. Totals show who used the processors, not who waited for whom.
export function inWords({ ms, page, frames, runnerShare, machine }) {
  const said = [];
  if (page?.workMs >= ms * MOSTLY) {
    const script = frames?.longest[0]?.script;
    // The browser times a task by the wall clock, so a page that waited for a processor inside one counts that too.
    const ranMs = machine?.browser?.renderer;
    said.push(ranMs < page.workMs * MOSTLY
      ? `the page's tasks lasted ${page.workMs} ms, but it had a processor for only ${ranMs} ms`
      : `the page's own work took ${page.workMs} ms`
        + (script ? `, longest script ${script.name || '(unnamed)'} in ${script.file}:${script.position}` : ''));
  }
  if (machine) {
    const { byRole, machineMs, wallMs, others } = machine;
    const used = Object.values(byRole).reduce((sum, part) => sum + part, 0);
    if (used >= machineMs * FULL) {
      const [largest, largestMs] = Object.entries(byRole).sort((a, b) => b[1] - a[1])[0];
      // The reader names them on a hosted runner only.
      const first = others.length ? `, first of them ${others[0][0]}` : '';
      const whose = largest === 'others' ? `programs beside the test${first}` : `the ${largest}`;
      said.push(`the processors were full, most of it ${whose} (${largestMs} ms in all)`);
    }
    for (const role of ['server', 'worker', 'database']) {
      if (byRole[role] >= wallMs * MOSTLY) said.push(`the ${role} had a processor for ${byRole[role]} ms`);
    }
  }
  if (runnerShare >= MOSTLY) said.push('the test runner was busy, so the end can have been read late');
  return said.length ? said.join('; ') : 'not explained';
}

// The record's line in the log: a passing run keeps no attachment.
export const recordLine = ({ metricId, actualMs, targetMs, clockAt, clockMs, inWords: words }) => (
  `[slow-attempt] ${metricId} ${actualMs} ms (target ${targetMs}), clock ${clockAt} ${clockMs} ms: ${words}`);

async function browserTypes() {
  const session = await watched.page.context().browser().newBrowserCDPSession();
  try {
    const { processInfo } = await session.send('SystemInfo.getProcessInfo');
    return Object.fromEntries(processInfo.map(({ id, type }) => [id, type]));
  } finally {
    await session.detach();
  }
}

async function machineBetween(before, after) {
  if (before.readingId === null || after.readingId === null) return null;
  const answer = await ask(`between ${before.readingId} ${after.readingId} ${watched.port} ${process.pid}`);
  return answer?.byRole ? answer : null;
}

// One record for each measure over its target, from the shortest clock that can hold it: a measure ends no later than its
// clock does. Both lengths are kept. A measure that began before its clock has none. Ends the watching.
export async function takeSlowRecords() {
  if (!watched) return [];
  const records = [];
  try {
    const types = overTarget.size && clocks.length ? await readPart(browserTypes) : null;
    for (const measure of overTarget.values()) {
      const [clock] = clocks.filter(({ ms }) => ms >= measure.actualMs - ROUNDING_MS).sort((a, b) => a.ms - b.ms);
      if (!clock) continue;
      const answer = await machineBetween(clock.before, clock.after);
      const { browserByPid = {}, ...machine } = answer ?? {};
      const browser = {};
      for (const [pid, used] of Object.entries(browserByPid)) {
        const type = types?.[pid] ?? 'other';
        browser[type] = round((browser[type] ?? 0) + used);
      }
      const seen = {
        ms: round(clock.ms),
        page: pageWork(clock),
        frames: clock.frames,
        runnerShare: Math.round(performance.eventLoopUtilization(clock.after.runner, clock.before.runner).utilization * 100) / 100,
        machine: answer && { ...machine, browser },
      };
      records.push({
        metricId: measure.metricId, actualMs: round(measure.actualMs), targetMs: measure.targetMaximum,
        clockAt: clock.at, clockMs: seen.ms, page: seen.page, frames: seen.frames, runnerShare: seen.runnerShare,
        machine: seen.machine, inWords: inWords(seen),
        ...(unread.size ? { unread: [...unread] } : {}),
      });
    }
    await readPart(() => watched.session.detach());
  } finally {
    watched = null;
  }
  return records;
}
