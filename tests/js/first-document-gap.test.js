'use strict';
// A document whose first byte took long says in the run's log where the time went, with what Chrome's
// processes had done by then (tests/e2e/helpers/firstDocumentGap.js). Nothing is read for an ordinary wait.
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const load = () => import('../e2e/helpers/firstDocumentGap.js');

const ASKED_AT = Date.UTC(2026, 0, 2, 3, 4, 5);

function fakePage() {
  const page = new EventEmitter();
  const frame = {};
  page.mainFrame = () => frame;
  // `inChromeMs`: from Chrome wanting the document to its network part taking the request.
  page.document = (url, timing, { navigation = true, ownFrame = true, inChromeMs = 0 } = {}) => {
    const request = {
      isNavigationRequest: () => navigation,
      frame: () => (ownFrame ? frame : {}),
      url: () => url,
      timing: () => ({ startTime: ASKED_AT + inChromeMs, connectStart: -1, connectEnd: -1, secureConnectionStart: -1, ...timing }),
    };
    const clock = Date.now;
    Date.now = () => ASKED_AT;
    try {
      page.emit('request', request);
    } finally {
      Date.now = clock;
    }
    page.emit('requestfinished', request);
  };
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
  assert.deepEqual([page.listenerCount('request'), page.listenerCount('requestfinished')], [0, 0]);
});

test('a long wait is one line with its parts and the processes by kind, and the numbers as a file', async () => {
  const { observeDocumentWaits, reportLongDocumentWaits, takeDocumentWaits, totalsByKind } = await load();
  takeDocumentWaits();
  const page = fakePage();
  observeDocumentWaits(page);
  page.document('http://127.0.0.1:5000/?surface=albums&q=anything', { requestStart: 5.6, responseStart: 52.2, connectStart: 1, connectEnd: 3 }, { inChromeMs: 1648 });
  const kinds = totalsByKind([
    { kind: 'renderer', processorMs: 40, readBytes: 10, writtenBytes: 2, reads: 3, writes: 1, aliveMs: 1900 },
    { kind: 'browser', processorMs: 6, readBytes: 4096, writtenBytes: 8192, reads: 7, writes: 9, aliveMs: 2100 },
    { kind: 'renderer', processorMs: 60, readBytes: 5, writtenBytes: 1, reads: 2, writes: 1, aliveMs: 800 },
  ]);
  assert.deepEqual(kinds.map((kind) => [kind.kind, kind.processes, kind.processorMs, kind.aliveMs]), [['browser', 1, 6, 2100], ['renderer', 2, 100, 1900]]);
  const testInfo = attachments();
  const lines = [];
  const chrome = { read: true, readAt: ASKED_AT + 1900, kinds };
  const long = await reportLongDocumentWaits(testInfo, { read: async () => chrome, log: (line) => lines.push(line) });
  assert.deepEqual(long, [{
    path: '/', askedAt: '2026-01-02T03:04:05.000Z', sentAt: '2026-01-02T03:04:06.653Z', firstByteMs: 1700,
    parts: { beforeNetworkMs: 1648, beforeConnectMs: 1, tcpMs: 2, tlsMs: null, beforeSendMs: 3, appMs: 47 },
  }]);
  assert.deepEqual(lines, [
    '[first-document-wait] / first byte after 1700 ms: in Chrome before its network part took it 1648, there before connecting 1, '
    + 'TCP 2, TLS -, connected but not sent 3, sent, waiting for the app 47; asked for at 2026-01-02T03:04:05.000Z, '
    + 'sent at 2026-01-02T03:04:06.653Z; browser 200 ms old; '
    + 'Chrome since each process started: browser x1 alive 2100 ms, processor 6 ms, read 4096 bytes in 7, written 8192 bytes in 9; '
    + 'renderer x2 alive 1900 ms, processor 100 ms, read 15 bytes in 5, written 3 bytes in 2',
  ]);
  assert.deepEqual(testInfo.kept, [['first-document-wait', { waits: long, chrome }]]);
  assert.deepEqual(takeDocumentWaits(), [], 'a test starts with no wait of the one before');
});

test('each place a document can wait has its own number, and any of them alone makes a wait long', async () => {
  const { observeDocumentWaits, takeDocumentWaits, reportLongDocumentWaits } = await load();
  const elsewhere = async () => ({ read: false, why: 'read only on a hosted Windows runner' });
  const secure = { connectStart: 2, secureConnectionStart: 4, connectEnd: 30, requestStart: 31, responseStart: 60 };
  for (const [part, timing, inChromeMs] of [
    ['beforeNetworkMs', secure, 900],
    ['beforeConnectMs', { connectStart: 902, secureConnectionStart: 904, connectEnd: 930, requestStart: 931, responseStart: 960 }, 0],
    ['tcpMs', { ...secure, secureConnectionStart: 904, connectEnd: 930, requestStart: 931, responseStart: 960 }, 0],
    ['tlsMs', { ...secure, connectEnd: 930, requestStart: 931, responseStart: 960 }, 0],
    ['beforeSendMs', { ...secure, requestStart: 931, responseStart: 960 }, 0],
    ['appMs', { ...secure, responseStart: 960 }, 0],
  ]) {
    takeDocumentWaits();
    const page = fakePage();
    observeDocumentWaits(page);
    page.document('https://127.0.0.1:5000/', timing, { inChromeMs });
    const [wait] = await reportLongDocumentWaits(attachments(), { read: elsewhere, log: () => {} });
    assert.equal(wait.firstByteMs, 960);
    assert.equal(Object.values(wait.parts).reduce((sum, ms) => sum + ms, 0), 960, 'the parts are the whole wait');
    assert.equal(Object.entries(wait.parts).sort((a, b) => b[1] - a[1])[0][0], part);
  }
});

test('the processes are read only on a hosted Windows runner, and a wait still says so elsewhere', async () => {
  const { chromeTotals, waitLine } = await load();
  const elsewhere = { read: false, why: 'read only on a hosted Windows runner' };
  assert.deepEqual(await chromeTotals({ GITHUB_ACTIONS: 'true' }, 'linux'), elsewhere);
  assert.deepEqual(await chromeTotals({}, 'win32'), elsewhere);
  const wait = {
    path: '/', askedAt: null, sentAt: null, firstByteMs: 1200,
    parts: { beforeNetworkMs: null, beforeConnectMs: 1100, tcpMs: null, tlsMs: null, beforeSendMs: null, appMs: 100 },
  };
  assert.equal(waitLine(wait, elsewhere),
    '[first-document-wait] / first byte after 1200 ms: in Chrome before its network part took it -, there before connecting 1100, '
    + "TCP -, TLS -, connected but not sent -, sent, waiting for the app 100; asked for at -, sent at -; browser of unknown age; "
    + "Chrome's processes: read only on a hosted Windows runner");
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
