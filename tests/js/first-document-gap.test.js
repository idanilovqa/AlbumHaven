'use strict';
// A document that waited long in Chrome before its request left says so in the run's log, with what Chrome's
// processes had done by then (tests/e2e/helpers/firstDocumentGap.js). Nothing is read for an ordinary wait.
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const load = () => import('../e2e/helpers/firstDocumentGap.js');

function fakePage() {
  const page = new EventEmitter();
  const frame = {};
  page.mainFrame = () => frame;
  page.document = (url, timing, { navigation = true, ownFrame = true } = {}) => page.emit('requestfinished', {
    isNavigationRequest: () => navigation,
    frame: () => (ownFrame ? frame : {}),
    url: () => url,
    timing: () => ({ startTime: Date.UTC(2026, 0, 2, 3, 4, 5), connectStart: -1, connectEnd: -1, ...timing }),
  });
  return page;
}

const attachments = () => {
  const kept = [];
  return { kept, attach: async (name, { body }) => kept.push([name, JSON.parse(body)]) };
};

test('an ordinary wait reads no process and leaves nothing', async () => {
  const { observeDocumentWaits, reportLongDocumentWaits, takeDocumentWaits } = await load();
  takeDocumentWaits();
  const page = fakePage();
  const stop = observeDocumentWaits(page);
  page.document('http://127.0.0.1:5000/?surface=albums', { requestStart: 12.4, responseStart: 40 });
  page.document('http://127.0.0.1:5000/frame', { requestStart: 5000, responseStart: 5001 }, { ownFrame: false });
  page.document('http://127.0.0.1:5000/api/view', { requestStart: 5000, responseStart: 5001 }, { navigation: false });
  const testInfo = attachments();
  const lines = [];
  let reads = 0;
  assert.deepEqual(await reportLongDocumentWaits(testInfo, { read: async () => { reads += 1; return { read: false, why: '' }; }, log: (line) => lines.push(line) }), []);
  assert.deepEqual([reads, lines, testInfo.kept], [0, [], []]);
  stop();
  assert.equal(page.listenerCount('requestfinished'), 0);
});

test('a long wait is one line with the wait and the processes by kind, and the numbers as a file', async () => {
  const { observeDocumentWaits, reportLongDocumentWaits, takeDocumentWaits, totalsByKind } = await load();
  takeDocumentWaits();
  const page = fakePage();
  observeDocumentWaits(page);
  page.document('http://127.0.0.1:5000/?surface=albums&q=anything', { requestStart: 1653.6, responseStart: 1700.2, connectStart: 1, connectEnd: 3 });
  const kinds = totalsByKind([
    { kind: 'renderer', processorMs: 40, readBytes: 10, writtenBytes: 2, reads: 3, writes: 1, aliveMs: 1900 },
    { kind: 'browser', processorMs: 6, readBytes: 4096, writtenBytes: 8192, reads: 7, writes: 9, aliveMs: 2100 },
    { kind: 'renderer', processorMs: 60, readBytes: 5, writtenBytes: 1, reads: 2, writes: 1, aliveMs: 800 },
  ]);
  assert.deepEqual(kinds.map((kind) => [kind.kind, kind.processes, kind.processorMs, kind.aliveMs]), [['browser', 1, 6, 2100], ['renderer', 2, 100, 1900]]);
  const testInfo = attachments();
  const lines = [];
  const long = await reportLongDocumentWaits(testInfo, { read: async () => ({ read: true, kinds }), log: (line) => lines.push(line) });
  assert.deepEqual(long, [{ path: '/', startedAt: '2026-01-02T03:04:05.000Z', beforeSendMs: 1654, connectMs: 2, answerMs: 46 }]);
  assert.deepEqual(lines, [
    '[first-document-wait] / waited 1654 ms in Chrome before its request left (connecting 2 ms, answer after 46 ms); '
    + 'Chrome since each process started: browser x1 alive 2100 ms, processor 6 ms, read 4096 bytes in 7, written 8192 bytes in 9; '
    + 'renderer x2 alive 1900 ms, processor 100 ms, read 15 bytes in 5, written 3 bytes in 2',
  ]);
  assert.deepEqual(testInfo.kept, [['first-document-wait', { waits: long, chrome: { read: true, kinds } }]]);
  assert.deepEqual(takeDocumentWaits(), [], 'a test starts with no wait of the one before');
});

test('the processes are read only on a hosted Windows runner, and a wait still says so elsewhere', async () => {
  const { chromeTotals, waitLine } = await load();
  const elsewhere = { read: false, why: 'read only on a hosted Windows runner' };
  assert.deepEqual(await chromeTotals({ GITHUB_ACTIONS: 'true' }, 'linux'), elsewhere);
  assert.deepEqual(await chromeTotals({}, 'win32'), elsewhere);
  const wait = { path: '/', beforeSendMs: 1200, connectMs: null, answerMs: null };
  assert.equal(waitLine(wait, elsewhere),
    "[first-document-wait] / waited 1200 ms in Chrome before its request left (connecting - ms, answer after - ms); Chrome's processes: read only on a hosted Windows runner");
  assert.match(waitLine(wait, { read: true, kinds: [] }), /; Chrome's processes had ended$/);
});

test('the reader never lets a command line out, and every observed page is watched', () => {
  const helper = fs.readFileSync(path.resolve(__dirname, '../e2e/helpers/firstDocumentGap.js'), 'utf8');
  assert.equal(helper.match(/CommandLine/g).length, 1, 'the command line is read once, for the process kind only');
  assert.match(helper, /\$kind = if \(\$_\.CommandLine -match '--type=\(\[a-z-\]\+\)'\)/);
  const fixtures = fs.readFileSync(path.resolve(__dirname, '../e2e/support/baseFixtures.js'), 'utf8');
  assert.match(fixtures, /function observePageRuntimeLogs\([^)]*\) \{\r?\n[^\n]*\r?\n {2}const stopDocumentWaits = observeDocumentWaits\(page\);/);
  assert.match(fixtures, /otherTabs\.stop\(\);\r?\n[^\n]*\r?\n {4}await reportLongDocumentWaits\(testInfo\);/);
});
