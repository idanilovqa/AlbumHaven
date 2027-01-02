'use strict';
// A run keeps what its Chrome trace says, not the trace (tests/e2e/helpers/chromeTraceSummary.js).
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const load = () => import('../e2e/helpers/chromeTraceSummary.js');

const TRACE = JSON.stringify({
  traceEvents: [
    { ph: 'M', pid: 1, tid: 7, name: 'thread_name', args: { name: 'CrBrowserMain' } },
    { ph: 'M', pid: 2, tid: 9, name: 'thread_name', args: { name: 'CrRendererMain' } },
    { ph: 'X', pid: 1, tid: 7, ts: 1000, dur: 1525000, cat: 'toplevel', name: 'ThreadPool_RunTask', args: { src_file: 'components/some/database_service.cc', src_func: 'LoadDatabase', url: 'https://example.invalid/page?who=someone' } },
    { ph: 'X', pid: 2, tid: 9, ts: 2000, dur: 4000, cat: 'devtools.timeline', name: 'ParseHTML', args: { src_file: 'C:\\Users\\secret\\place.cc', src_func: 'secret call', data: { url: 'https://example.invalid/' } } },
    { ph: 'X', pid: 2, tid: 9, ts: 9000, dur: 6000, cat: 'devtools.timeline', name: 'ParseHTML', args: { chrome_mojo_event_info: { mojo_interface_tag: 'storage.mojom.Directory', data_num_bytes: 328 } } },
    { ph: 'B', pid: 2, tid: 9, ts: 20000, cat: 'v8', name: 'V8.GC', args: { src_file: '/home/secret/place.cc' } },
    { ph: 'E', pid: 2, tid: 9, ts: 23500 },
    { ph: 'I', pid: 2, tid: 9, ts: 30000, cat: 'loading', name: 'firstPaint' },
  ],
});

test('the summary keeps names, counts and durations, the longest events with their thread and Chrome source, and no other argument', async () => {
  const { summarizeChromeTrace } = await load();
  const summary = summarizeChromeTrace(Buffer.from(TRACE));
  assert.deepEqual(summary, {
    events: 8,
    timed: 4,
    names: 3,
    tasks: [
      { name: 'ThreadPool_RunTask', category: 'toplevel', count: 1, totalMs: 1525, longestMs: 1525 },
      { name: 'ParseHTML', category: 'devtools.timeline', count: 2, totalMs: 10, longestMs: 6 },
      { name: 'V8.GC', category: 'v8', count: 1, totalMs: 3.5, longestMs: 3.5 },
    ],
    longest: [
      { name: 'ThreadPool_RunTask', category: 'toplevel', thread: 'CrBrowserMain', startedMs: 0, durationMs: 1525, source: 'components/some/database_service.cc LoadDatabase' },
      { name: 'ParseHTML', category: 'devtools.timeline', thread: 'CrRendererMain', startedMs: 8, durationMs: 6, source: 'storage.mojom.Directory' },
      { name: 'ParseHTML', category: 'devtools.timeline', thread: 'CrRendererMain', startedMs: 1, durationMs: 4 },
      { name: 'V8.GC', category: 'v8', thread: 'CrRendererMain', startedMs: 19, durationMs: 3.5 },
    ],
  });
  assert.doesNotMatch(JSON.stringify(summary), /secret|example\.invalid|someone/);
});

test('a trace given as a bare array of events reads the same', async () => {
  const { summarizeChromeTrace } = await load();
  assert.deepEqual(summarizeChromeTrace(JSON.stringify(JSON.parse(TRACE).traceEvents)), summarizeChromeTrace(TRACE));
});

// The one target that traces Chrome keeps only summaries: no raw trace file is written or attached.
test('the gallery artwork target writes and attaches trace summaries, never a raw trace', () => {
  const spec = fs.readFileSync(path.resolve(__dirname, '../e2e/syntheticLargeLibrary/longSessionGalleryMemory.spec.js'), 'utf8');
  assert.equal(spec.match(/stopTracing\(\)/g).length, 2);
  assert.equal(spec.match(/summarizeChromeTrace\(await (?:browser|traceBrowser)\.stopTracing\(\)\)/g).length, 2);
  assert.doesNotMatch(spec, /trace\.json(?!\.gz)['"`]|trace\.json\.gz|gzipSync/);
  assert.doesNotMatch(spec, /startTracing\([^)]*\bpath\b/s);
});
