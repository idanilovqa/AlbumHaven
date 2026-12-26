// Diagnosis only, for a branch that is never merged. Records a Chrome performance trace around a step and prints what
// the page's main thread did in it. The trace itself stays in memory: it holds command lines, paths and process data.
import os from 'node:os';
import { Worker } from 'node:worker_threads';

const MARK = 'autopsy-end';
const LONG_TASK_MS = 50;
const CATEGORIES = [
  '-*', 'toplevel', 'blink', 'blink.user_timing', 'cc', 'gpu', 'input', 'loading', 'v8', 'v8.execute',
  'devtools.timeline', 'disabled-by-default-devtools.timeline', 'disabled-by-default-v8.compile', 'disabled-by-default-v8.gc',
];
// The first that fits names the part.
const KINDS = [
  ['garbage collection', /GC|Scavenge|^CppHeap|^ThreadState::/u],
  ['image decoding', /Decode/u],
  ['raster', /Raster/u],
  ['hit test', /HitTest|MouseHover|FakeMouse/iu],
  ['style', /UpdateLayoutTree|RecalculateStyles|[Uu]pdateStyle|[Rr]ecalcStyle|StyleRecalc|StyleEngine/u],
  ['layout', /Layout(?!Shift)|ShapeText/u],
  ['paint', /Paint|Layerize|UpdateLayer|Composit|CullRect|^Commit/u],
  ['compile', /[Cc]ompile|v8\.parse|V8\.Parse/u],
  ['html parsing', /ParseHTML/u],
  ['script', /FunctionCall|EvaluateScript|^v8\.|^V8\.|TimerFire|FireAnimationFrame|FireIdleCallback|EventDispatch|RunMicrotasks/u],
];
const SCRIPT = /^(?:FunctionCall|EvaluateScript)$/u;
const kindOf = (name) => KINDS.find(([, pattern]) => pattern.test(name))?.[0] ?? 'other';
const rounded = (us) => Math.round(us / 1000);
const fileOf = (url) => String(url || '').split(/[?#]/u)[0].split(/[\\/]/u).pop() || 'no file';

// Complete events, begin/end pairs joined, in order, each with its children; `self` is what no child covers.
function nested(events) {
  const complete = [];
  const open = [];
  for (const event of events) {
    if (event.ph === 'X') complete.push({ ...event, dur: event.dur || 0 });
    else if (event.ph === 'B') open.push(event);
    else if (event.ph === 'E' && open.length) {
      const begun = open.pop();
      const cpu = Number.isFinite(event.tts) && Number.isFinite(begun.tts) ? event.tts - begun.tts : undefined;
      complete.push({ ...begun, args: { ...begun.args, ...event.args }, dur: event.ts - begun.ts, tdur: cpu });
    }
  }
  complete.sort((a, b) => a.ts - b.ts || b.dur - a.dur);
  const roots = [];
  const stack = [];
  for (const event of complete) {
    const node = { ...event, end: event.ts + event.dur, children: [] };
    while (stack.length && stack.at(-1).end < node.end) stack.pop();
    while (stack.length && stack.at(-1).end <= node.ts) stack.pop();
    (stack.at(-1)?.children ?? roots).push(node);
    stack.push(node);
  }
  return roots;
}

const overlap = (node, from, to) => Math.max(0, Math.min(node.end, to) - Math.max(node.ts, from));

function walk(node, visit) {
  visit(node);
  node.children.forEach((child) => walk(child, visit));
}

function partsOf(node, from, to) {
  const parts = new Map();
  walk(node, (item) => {
    const covered = item.children.reduce((total, child) => total + overlap(child, from, to), 0);
    const self = overlap(item, from, to) - covered;
    if (self <= 0) return;
    const part = parts.get(kindOf(item.name)) ?? { us: 0, names: new Map() };
    part.us += self;
    part.names.set(item.name, (part.names.get(item.name) || 0) + self);
    parts.set(kindOf(item.name), part);
  });
  return [...parts].map(([kind, { us, names }]) => ({
    kind,
    ms: rounded(us),
    top: [...names].sort((a, b) => b[1] - a[1]).slice(0, 4).filter(([, spent]) => rounded(spent) > 0).map(([name, spent]) => `${name} ${rounded(spent)}`),
  })).filter((part) => part.ms > 0).sort((a, b) => b.ms - a.ms);
}

// The outermost page scripts, by file and function.
function scriptsOf(node) {
  const found = [];
  const look = (item) => {
    if (!SCRIPT.test(item.name)) { item.children.forEach(look); return; }
    const data = item.args?.data || {};
    if (rounded(item.dur) > 0) {
      found.push({ file: fileOf(data.url), name: data.functionName || '(anonymous)', line: data.lineNumber ?? null, ms: rounded(item.dur) });
    }
  };
  look(node);
  return found.sort((a, b) => b.ms - a.ms).slice(0, 5);
}

// A request by its first two path segments only: no file, no query.
const REQUEST = { ResourceSendRequest: 'asked', ResourceReceiveResponse: 'answered', ResourceFinish: 'complete' };
function requestsOf(events, from, to) {
  const paths = new Map();
  const found = [];
  for (const event of events) {
    const data = event.args?.data;
    if (!REQUEST[event.name] || !data?.requestId) continue;
    if (data.url) paths.set(data.requestId, `/${data.url.split(/[?#]/u)[0].split('/').slice(3, 5).join('/')}`);
    if (event.ts < from || event.ts > to) continue;
    const path = paths.get(data.requestId) ?? 'unknown';
    if (!/^\/(?:static|cover)/u.test(path)) found.push(`${rounded(event.ts - from)} ${path} ${REQUEST[event.name]}`);
  }
  return found.slice(0, 24);
}

const DECODES = /^(?:Software|Gpu)ImageDecodeTaskImpl::RunOnWorkerThread$/u;
const addressOf = (url) => {
  if (!/^https?:/u.test(url || '')) return String(url || 'no address').split(':')[0];
  const { pathname, searchParams } = new URL(url);
  const size = Number(searchParams.get('size'));
  return `/${pathname.split('/')[1]}${size ? ` size ${size}` : ''}`;
};
// Every picture decoded in the window and the first time each was painted there. `source_prepare_tiles_id` 0 is a
// script's decode(); any other number is a drawing that needed the picture.
function picturesOf(trees, from, to) {
  const found = [];
  const painted = new Set();
  const look = (node) => walk(node, (item) => {
    if (overlap(item, from, to) <= 0) return;
    if (DECODES.test(item.name)) {
      let key = '';
      walk(item, (child) => { key ||= String(child.args?.key || ''); });
      const source = /src_rect\[\S+ (\d+x\d+)\]/u.exec(key)?.[1] ?? '?';
      const target = /target_size\[(\d+x\d+)\]/u.exec(key)?.[1] ?? '?';
      const asked = item.args?.source_prepare_tiles_id ? 'drawing' : 'decode()';
      found.push([item.ts, `${rounded(item.ts - from)} decode ${rounded(item.dur)} ms, ${source} to ${target}, asked by ${asked}`]);
    }
    const data = item.name === 'PaintImage' && item.args?.data;
    if (!data) return;
    const text = `paint element ${data.nodeId}, ${data.srcWidth}x${data.srcHeight} on ${Math.round(data.width)}x${Math.round(data.height)}, ${addressOf(data.url)}`;
    if (painted.has(text)) return;
    painted.add(text);
    found.push([item.ts, `${rounded(item.ts - from)} ${text}`]);
  });
  for (const roots of trees.values()) roots.forEach(look);
  return found.sort((a, b) => a[0] - b[0]).map(([, text]) => text).slice(0, 60);
}

function machineDuring(samples, from, to) {
  const near = samples.filter(({ atUs, gapMs }) => atUs >= from && atUs - gapMs * 1000 <= to);
  if (!near.length) return { idle: null, lateMs: null };
  // The processors' own counters move in steps, so a sample can hold no reading of them.
  const read = near.filter((sample) => sample.idle !== null);
  const total = read.reduce((sum, sample) => sum + sample.gapMs, 0);
  return {
    idle: read.length ? read.reduce((sum, sample) => sum + sample.idle * sample.gapMs, 0) / total : null,
    lateMs: Math.max(...near.map((sample) => sample.gapMs)),
  };
}

function verdictOf(wallMs, cpuMs, { idle, lateMs }) {
  if (cpuMs === null) return 'undecided';
  if (cpuMs >= wallMs * 0.9) return 'running';
  if (cpuMs >= wallMs * 0.5 || idle === null) return 'undecided';
  if (lateMs > 50) return 'not scheduled: the watcher was late too';
  if (idle < 0.05) return 'not scheduled: no processor was idle';
  return idle > 0.25 ? 'waiting: processors were idle' : 'undecided';
}

// `windows` and `samples` are in the trace's own microseconds.
export function summarizeMainThread(events, { mark = MARK, windows, samples }) {
  const marked = events.find((event) => event.name === mark && /user_timing/u.test(event.cat || ''));
  if (!marked) return { error: 'the trace holds no mark of this page', windows: [] };
  const names = new Map(events.filter((event) => event.name === 'thread_name' && event.ph === 'M')
    .map((event) => [`${event.pid}:${event.tid}`, event.args.name]));
  const requests = events.filter((event) => REQUEST[event.name] && event.pid === marked.pid).sort((a, b) => a.ts - b.ts);
  const byThread = new Map();
  for (const event of events) {
    if (!['X', 'B', 'E'].includes(event.ph)) continue;
    const key = `${event.pid}:${event.tid}`;
    if (!byThread.has(key)) byThread.set(key, []);
    byThread.get(key).push(event);
  }
  const mainKey = `${marked.pid}:${marked.tid}`;
  const trees = new Map([...byThread].map(([key, list]) => [key, nested(list.sort((a, b) => a.ts - b.ts))]));
  return {
    markUs: marked.ts,
    windows: windows.map(({ label, wallMs = null, startUs, endUs }) => {
      const inside = (trees.get(mainKey) || []).filter((task) => overlap(task, startUs, endUs) > 0);
      const task = (node) => {
        let elements = 0;
        walk(node, (item) => { elements = Math.max(elements, Number(item.args?.elementCount || 0)); });
        const cpuMs = Number.isFinite(node.tdur) ? rounded(node.tdur) : null;
        const machine = machineDuring(samples, node.ts, node.end);
        return {
          startMs: rounded(node.ts - startUs),
          durationMs: rounded(node.dur),
          cpuMs,
          idleProcessors: machine.idle === null ? null : `${Math.round(machine.idle * 100)} %`,
          watcherLateMs: machine.lateMs === null ? null : Math.round(machine.lateMs),
          verdict: verdictOf(rounded(node.dur), cpuMs, machine),
          parts: partsOf(node, node.ts, node.end),
          scripts: scriptsOf(node),
          elements,
        };
      };
      const taskUs = inside.reduce((total, node) => total + overlap(node, startUs, endUs), 0);
      const otherThreads = [...trees].filter(([key]) => key !== mainKey).map(([key, roots]) => {
        const spent = new Map();
        let us = 0;
        for (const node of roots) {
          const share = overlap(node, startUs, endUs);
          if (!share) continue;
          us += share;
          walk(node, (item) => {
            const self = overlap(item, startUs, endUs) - item.children.reduce((sum, child) => sum + overlap(child, startUs, endUs), 0);
            if (self > 0) spent.set(item.name, (spent.get(item.name) || 0) + self);
          });
        }
        return {
          thread: names.get(key) || 'unnamed',
          ms: rounded(us),
          top: [...spent].sort((a, b) => b[1] - a[1]).slice(0, 3).map(([name, value]) => `${name} ${rounded(value)}`),
        };
      }).filter((thread) => thread.ms >= 5).sort((a, b) => b.ms - a.ms).slice(0, 6);
      return {
        label,
        wallMs,
        lengthMs: rounded(endUs - startUs),
        taskMs: rounded(taskUs),
        idleMs: rounded(endUs - startUs - taskUs),
        longTasks: inside.filter((node) => node.dur >= LONG_TASK_MS * 1000).map(task),
        shortTasks: inside.filter((node) => node.dur >= 5000 && node.dur < LONG_TASK_MS * 1000).slice(0, 30).map(task),
        otherThreads,
        pictures: picturesOf(trees, startUs, endUs),
        requests: requestsOf(requests, startUs, endUs),
      };
    }),
  };
}

// The watcher: a thread of the test, outside the browser, that asks to wake every 10 ms.
const WATCHER = `
const { parentPort, workerData } = require('node:worker_threads');
const os = require('node:os');
const flag = new Int32Array(workerData);
const processors = () => os.cpus().reduce((sum, { times }) => {
  const all = times.user + times.nice + times.sys + times.idle + times.irq;
  return { idle: sum.idle + times.idle, all: sum.all + all };
}, { idle: 0, all: 0 });
const samples = [];
let at = process.hrtime.bigint();
let before = processors();
while (Atomics.wait(flag, 0, 0, 10) === 'timed-out') {
  const now = process.hrtime.bigint();
  const read = processors();
  const all = read.all - before.all;
  samples.push({ atUs: Number(now / 1000n), gapMs: Number(now - at) / 1e6, idle: all ? (read.idle - before.idle) / all : null });
  at = now;
  if (all) before = read;
}
parentPort.postMessage(samples);
`;

const nowUs = () => Number(process.hrtime.bigint() / 1000n);

// Starts the recording. `note(label)` opens a window at this moment without asking the page anything, so it changes no
// clock; `finish` closes it all and prints. Chrome and Node read the same system counter; `finish` checks that.
export async function startAutopsy(page) {
  const browser = page.context().browser();
  const flag = new SharedArrayBuffer(4);
  const watcher = new Worker(WATCHER, { eval: true, workerData: flag });
  watcher.unref();
  const watched = new Promise((resolve, reject) => { watcher.once('message', resolve); watcher.once('error', reject); });
  await browser.startTracing(undefined, { categories: CATEGORIES });
  const windows = [];
  return {
    note(label, lengthMs = null) {
      const startUs = nowUs();
      // The wall clock joins a window to the calls in Playwright's own trace, the test's reads of response bodies among them.
      windows.push({ label, wallMs: Date.now(), startUs, endUs: lengthMs === null ? null : startUs + lengthMs * 1000 });
    },
    end(label) { windows.find((window) => window.label === label).endUs = nowUs(); },
    async finish() {
      const before = nowUs();
      // parity-check: allow-read-only-measurement-evaluate -- names the page's thread in the trace, after every clock
      await page.evaluate((name) => { performance.mark(name); }, MARK);
      const after = nowUs();
      const trace = JSON.parse((await browser.stopTracing()).toString('utf8'));
      Atomics.store(new Int32Array(flag), 0, 1);
      Atomics.notify(new Int32Array(flag), 0);
      const samples = await watched;
      const closed = windows.map((window) => ({ ...window, endUs: window.endUs ?? before }));
      const summary = summarizeMainThread(trace.traceEvents, { windows: closed, samples });
      print(summary, { before, after, events: trace.traceEvents.length });
      return summary;
    },
  };
}

function print(summary, { before, after, events }) {
  const say = (line) => console.log(`[autopsy] ${line}`);
  if (summary.error) { say(summary.error); return; }
  const aligned = summary.markUs >= before - 2000 && summary.markUs <= after + 2000;
  say(`events ${events}, processors ${os.cpus().length}, clocks ${aligned ? 'agree' : `DIFFER by ${rounded(summary.markUs - before)} ms: windows are wrong`}`);
  const task = (kind, item) => {
    say(`  ${kind} at ${item.startMs}: ${item.durationMs} ms, processor ${item.cpuMs ?? '?'} ms, idle processors ${item.idleProcessors ?? '?'},`
      + ` watcher at most ${item.watcherLateMs ?? '?'} ms apart -> ${item.verdict}${item.elements ? `, style of ${item.elements} elements` : ''}`);
    for (const part of item.parts.slice(0, 8)) say(`    ${part.kind} ${part.ms}: ${part.top.join(', ')}`);
    for (const script of item.scripts) say(`    script ${script.ms}: ${script.file} ${script.name}:${script.line}`);
  };
  for (const window of summary.windows) {
    say(`${window.label}: from ${window.wallMs}, ${window.lengthMs} ms, main thread in tasks ${window.taskMs}, outside every task ${window.idleMs}`);
    window.longTasks.forEach((item) => task('LONG TASK', item));
    window.shortTasks.forEach((item) => task('task', item));
    if (window.requests.length) say(`  requests: ${window.requests.join('; ')}`);
    window.pictures.forEach((picture) => say(`  picture at ${picture}`));
    for (const thread of window.otherThreads) say(`  other thread ${thread.thread} ${thread.ms}: ${thread.top.join(', ')}`);
  }
}
