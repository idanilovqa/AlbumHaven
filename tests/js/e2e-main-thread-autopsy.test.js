import assert from 'node:assert/strict';
import test from 'node:test';

import { summarizeMainThread } from '../e2e/helpers/mainThreadAutopsy.js';

const MAIN = { pid: 7, tid: 1 };
const ms = (value) => value * 1000;
const event = (name, start, duration, cpu, args = {}, thread = MAIN) => (
  { ...thread, ph: 'X', cat: 'x', name, ts: ms(start), dur: ms(duration), tdur: ms(cpu), args });
const named = (pid, tid, name) => ({ pid, tid, ph: 'M', name: 'thread_name', args: { name } });
const MARK = { ...MAIN, ph: 'I', cat: 'blink.user_timing', name: 'autopsy-end', ts: ms(900), args: {} };
const summary = (events, options = {}) => summarizeMainThread(
  [named(7, 1, 'CrRendererMain'), named(7, 2, 'ThreadPoolForegroundWorker'), MARK, ...events],
  { mark: 'autopsy-end', windows: [{ label: 'the step', startUs: ms(100), endUs: ms(400) }], samples: [], ...options },
).windows[0];

test('a long task is split into its parts by innermost event, each with its own and its processor time', () => {
  const [task] = summary([
    event('RunTask', 120, 200, 198),
    event('FunctionCall', 125, 150, 149, { data: { url: 'http://127.0.0.1:1/static/js/runtime-bundle.js?v=1', functionName: 'draw', lineNumber: 12 } }),
    event('UpdateLayoutTree', 130, 90, 90, { elementCount: 4000 }),
    event('Layout', 220, 40, 39),
    event('V8.GC_SCAVENGER', 262, 10, 10),
    event('Paint', 280, 20, 20),
    event('Document::recalcStyle', 300, 5, 5),
  ]).longTasks;
  assert.equal(task.startMs, 20);
  assert.equal(task.durationMs, 200);
  assert.equal(task.verdict, 'running');
  assert.deepEqual(Object.fromEntries(task.parts.map((part) => [part.kind, part.ms])), {
    style: 95, layout: 40, other: 25, paint: 20, script: 10, 'garbage collection': 10,
  });
  assert.deepEqual(task.scripts, [{ file: 'runtime-bundle.js', name: 'draw', line: 12, ms: 150 }]);
  assert.equal(task.elements, 4000);
});

test('a task that did not run says whether it waited or the machine had no processor for it', () => {
  const stalled = [event('RunTask', 120, 200, 20), event('UpdateLayoutTree', 125, 190, 15)];
  const samples = (idle, gap) => [150, 200, 250, 300].map((at) => ({ atUs: ms(at), gapMs: gap, idle }));
  const verdict = (list) => summary(stalled, { samples: list }).longTasks[0].verdict;
  assert.equal(verdict(samples(0.6, 12)), 'waiting: processors were idle');
  assert.equal(verdict(samples(0.01, 12)), 'not scheduled: no processor was idle');
  assert.equal(verdict(samples(0.6, 80)), 'not scheduled: the watcher was late too');
  assert.equal(verdict(samples(0.15, 12)), 'undecided');
  assert.equal(verdict(samples(null, 12)), 'undecided', 'no reading of the processors is not a busy machine');
  assert.equal(verdict([]), 'undecided');
});

test('time outside every task is idle, and what other threads did then is named', () => {
  const window = summary([
    event('RunTask', 100, 30, 30),
    event('RunTask', 380, 100, 100),
    event('Decode Image', 150, 60, 55, {}, { pid: 7, tid: 2 }),
  ]);
  assert.equal(window.idleMs, 250);
  assert.equal(window.taskMs, 50);
  assert.deepEqual(window.otherThreads, [{ thread: 'ThreadPoolForegroundWorker', ms: 60, top: ['Decode Image 60'] }]);
});

test('begin and end pairs count like complete events, and an event without processor time is said to have none', () => {
  const pair = (ph, at) => ({ ...MAIN, ph, cat: 'x', name: 'Layout', ts: ms(at), args: {} });
  const [task] = summary([
    { ...event('RunTask', 120, 100, 0), tdur: undefined }, pair('B', 130), pair('E', 200),
  ]).longTasks;
  assert.equal(task.parts.find((part) => part.kind === 'layout').ms, 70);
  assert.equal(task.cpuMs, null);
  assert.equal(task.verdict, 'undecided');
});

test('a decoded or painted picture is named by its size and by who asked for it, never by its file', () => {
  const key = 'frame_key[content_id: 4]\nsrc_rect[0,0 2600x2600]\ntarget_size[360x360]\nhash[1]';
  const decode = (at, asked) => [
    event('SoftwareImageDecodeTaskImpl::RunOnWorkerThread', at, 80, 80, { mode: 'software', source_prepare_tiles_id: asked }, { pid: 7, tid: 2 }),
    event('SoftwareImageDecodeCache::DecodeImageInTask', at + 1, 78, 78, { key }, { pid: 7, tid: 2 }),
  ];
  const paint = (at, url) => event('PaintImage', at, 1, 1, { data: { nodeId: 5, srcWidth: 2600, srcHeight: 2600, width: 360, height: 360, url } });
  const window = summary([
    ...decode(120, 0), ...decode(220, 9),
    paint(210, 'http://h/cover?path=private.jpg&size=480'), paint(230, 'http://h/cover?path=private.jpg&size=480'), paint(240, 'blob:http://h/private'),
  ]);
  assert.deepEqual(window.pictures, [
    '20 decode 80 ms, 2600x2600 to 360x360, asked by decode()',
    '110 paint element 5, 2600x2600 on 360x360, /cover size 480',
    '120 decode 80 ms, 2600x2600 to 360x360, asked by drawing',
    '140 paint element 5, 2600x2600 on 360x360, blob',
  ]);
  assert.doesNotMatch(JSON.stringify(window), /private/u);
});

test('nothing private reaches the summary: no path, no query, no title', () => {
  const text = JSON.stringify(summary([
    event('RunTask', 120, 200, 200, { src_file: 'D:/a/secret/place.cc' }),
    event('FunctionCall', 121, 90, 90, { data: { url: 'file:///C:/Users/someone/tool.js?key=1', functionName: 'run' } }),
    event('ResourceReceiveResponse', 230, 1, 1, { data: { requestId: '1', url: 'http://h/view-data/a/private-cover?q=private' } }),
  ]));
  assert.match(text, /130 \/view-data\/a answered/u);
  assert.doesNotMatch(text, /secret|someone|private|key=|C:\//u);
  assert.match(text, /tool\.js/u);
});
