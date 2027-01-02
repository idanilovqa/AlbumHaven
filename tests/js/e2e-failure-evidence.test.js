const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const { EventEmitter } = require('node:events');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.resolve(__dirname, '..', '..');
const source = fs.readFileSync(path.join(repoRoot, 'tests/e2e/support/baseFixtures.js'), 'utf8');
const between = (start, end) => {
  const from = source.indexOf(start);
  const to = source.indexOf(end, from);
  assert.ok(from >= 0 && to > from, `baseFixtures.js keeps ${JSON.stringify(start)} before ${JSON.stringify(end)}`);
  return source.slice(from, to);
};

// The browser's side of a long-task record: its clock and the observer the page function creates.
const browserClock = { timeOrigin: Date.UTC(2026, 0, 2, 3, 4, 5), at: 1000, now: () => browserClock.at };
const liveObservers = [];
class StandInObserver {
  static supportedEntryTypes = ['longtask'];
  constructor(callback) { this.callback = callback; }
  observe(options) { this.options = options; liveObservers.push(this); }
  report(...entries) { this.callback({ getEntries: () => entries }); }
}
const longTask = (startTime, duration, name) => ({ startTime, duration, attribution: name ? [{ name }] : [] });
const settled = () => new Promise((resolve) => setImmediate(resolve));
// A document finished parsing in [page]: the fixture installs its observer, which this returns.
async function loadDocument(page) {
  page.emit('domcontentloaded');
  await settled();
  return page.observer;
}

// The record of long document waits is a module of its own; the fixture gets the real one.
let documentWaits = null;
test.before(async () => { documentWaits = await import('../e2e/helpers/firstDocumentGap.js'); });

// The real fixture and the real helpers it calls, run against stand-in pages: no browser.
function loadTestArtifacts() {
  const helpers = between('const ANSI = ', '\nconst functionalBrowserWarmupFixtures');
  const quiet = { log() {}, error() {} };
  const helper = (name) => vm.runInNewContext(`${helpers}\n${name}`, {
    URL, createHash, console: quiet, setTimeout, clearTimeout, performance: browserClock, PerformanceObserver: StandInObserver,
    ...documentWaits,
  });
  const declared = helper(`({${between('  testArtifacts: ', '\n  stepLogger:')}}).testArtifacts`);
  const [fixture, options = {}] = Array.isArray(declared) ? declared : [declared];
  return {
    fixture, options, formatRuntimeLogs: helper('formatRuntimeLogs'),
    stepLogger: helper(`({${between('  stepLogger: ', '\n});')}}).stepLogger`),
    stateChangePath: helper('stateChangePath'), NAME_PATH_PREFIXES: helper('NAME_PATH_PREFIXES'),
  };
}

const ORIGIN = 'http://localhost:5000';
function standInPage(url) {
  const page = new EventEmitter();
  return Object.assign(page, {
    url: () => url,
    isClosed: () => false,
    view: '',
    screenshot: async () => Buffer.from(`screenshot of ${url}${page.view}`),
    locator: () => ({ ariaSnapshot: async () => `- link "Album":\n  - /url: /albums?artist=Private%20Artist${page.view}` }),
    // The page function runs here as it would in the document; the handle holds what it returned.
    installs: 0,
    reads: 0,
    observer: null,
    evaluateHandle: async (pageFunction, argument) => {
      page.installs += 1;
      if (page.installFailure) throw page.installFailure;
      const held = pageFunction(argument);
      page.observer = liveObservers.at(-1);
      return { evaluate: async (read) => { page.reads += 1; return (page.read || read)(held); } };
    },
  });
}
function standInContext() {
  const context = new EventEmitter();
  const page = standInPage(`${ORIGIN}/`);
  return { context: Object.assign(context, { pages: () => [page] }), page };
}
const consoleError = (text) => ({ type: () => 'error', text: () => text, location: () => null });
const listenerCount = (emitter) => emitter.eventNames().reduce((sum, name) => sum + emitter.listenerCount(name), 0);

// Runs the fixture around [body] the way Playwright does, and returns what the test attached.
async function runTest({ failed, body = async () => {}, timeout = 0, steps = false, longTaskEvidence = true }) {
  const { fixture, stepLogger } = loadTestArtifacts();
  const { context, page } = standInContext();
  const attachments = new Map();
  const testInfo = {
    status: 'passed',
    expectedStatus: 'passed',
    errors: [],
    project: { use: { baseURL: ORIGIN } },
    title: 'stand-in test',
    timeout,
    attach: async (name, { body: content }) => { attachments.set(name, String(content)); },
  };
  let collector = null;
  await fixture({ context, page, longTaskEvidence }, async (provided) => {
    collector = provided;
    // The step logger of a test that asks for one, around the body as Playwright nests it: its teardown runs first.
    const asked = steps ? stepLogger : (_fixtures, use) => use(null);
    await asked({ testArtifacts: provided }, async (logger) => {
      try {
        await body({ context, page, collector, logger });
      } catch (error) {
        // A failing stand-in test swallows what its body throws, as the test under it failed; never an assertion
        // of this file, which would then be unable to fail.
        if (!failed || error instanceof assert.AssertionError) throw error;
      }
      if (failed) {
        testInfo.status = 'failed';
        testInfo.errors = [{ stack: 'Error: the unreachable view never appeared' }];
      }
    }, testInfo);
  }, testInfo);
  return { attachments, context, page, collector };
}

test('the failure evidence fixture runs for every test, asked for or not', () => {
  assert.equal(loadTestArtifacts().options.auto, true);
});

test('a failing test that asks for no step logger keeps its log, stack and screenshot', async () => {
  const { attachments } = await runTest({
    failed: true,
    body: async ({ page }) => {
      page.emit('console', consoleError('view data refused'));
      page.emit('pageerror', new Error('boot failed'));
    },
  });
  assert.deepEqual([...attachments.keys()].sort(), ['failure-screenshot.png', 'long-tasks.txt', 'requests.txt', 'runtime-log.txt', 'stacktrace.txt']);
  assert.equal(attachments.get('requests.txt'), 'No state-changing requests recorded.');
  assert.match(attachments.get('runtime-log.txt'), /console\/error: view data refused/);
  assert.match(attachments.get('runtime-log.txt'), /pageerror\/error: Error: boot failed/);
  assert.match(attachments.get('stacktrace.txt'), /the unreachable view never appeared/);
});

test('another tab of the test keeps its own log and screenshot, apart from the log specs read', async () => {
  const { attachments, collector } = await runTest({
    failed: true,
    body: async ({ context, page }) => {
      const tab = standInPage(`${ORIGIN}/artist/1`);
      context.emit('page', page);
      context.emit('page', tab);
      page.emit('console', consoleError('first tab'));
      tab.emit('console', consoleError('second tab'));
      tab.emit('response', {
        status: () => 503, url: () => `${ORIGIN}/view-data`, request: () => ({ method: () => 'GET' }),
      });
    },
  });
  assert.deepEqual(Array.from(collector.getRuntimeLogs(), (entry) => entry.text), ['first tab']);
  assert.doesNotMatch(attachments.get('runtime-log.txt'), /second tab/);
  const tabLog = attachments.get('tab-2-runtime-log.txt');
  assert.match(tabLog, /^Tab: http:\/\/localhost:5000\/artist\/1\n/);
  assert.match(tabLog, /console\/error: second tab/);
  assert.match(tabLog, /httpresponse\/503: GET 503 http:\/\/localhost:5000\/view-data/);
  assert.equal(attachments.get('tab-2-failure-screenshot.png'), `screenshot of ${ORIGIN}/artist/1`);
});

test('an assertion inside the body of a failing stand-in test fails the test that made it', async () => {
  await assert.rejects(
    runTest({ failed: true, body: async () => { assert.equal(1, 2, 'seeded'); } }),
    (error) => error instanceof assert.AssertionError && error.message.startsWith('seeded'),
  );
  // What the body throws as the test's own failure is still the stand-in test's failure, not this file's.
  const { attachments } = await runTest({ failed: true, body: async () => { throw new Error('the view never appeared'); } });
  assert.ok(attachments.has('runtime-log.txt'));
});

test('the evidence stays bounded: 200 lines a tab, four other tabs, and a closed tab is not photographed', async () => {
  const listeners = [];
  const { attachments } = await runTest({
    failed: true,
    body: async ({ context }) => {
      const tabs = Array.from({ length: 6 }, (_, index) => standInPage(`${ORIGIN}/tab/${index}`));
      for (const tab of tabs) context.emit('page', tab);
      for (let line = 0; line < 250; line += 1) tabs[0].emit('console', consoleError(`line ${line}`));
      tabs[1].isClosed = () => true;
      tabs[5].emit('console', consoleError('past the limit'));
      listeners.push(listenerCount(tabs[0]), listenerCount(tabs[5]));
    },
  });
  assert.deepEqual(listeners, [7, 0], 'seven listeners on a recorded tab, none on a tab past the limit');
  const logs = [...attachments.keys()].filter((name) => /^tab-\d-runtime-log\.txt$/.test(name)).sort();
  assert.deepEqual(logs, ['tab-2-runtime-log.txt', 'tab-3-runtime-log.txt', 'tab-4-runtime-log.txt', 'tab-5-runtime-log.txt']);
  const lines = attachments.get('tab-2-runtime-log.txt').split('\n').slice(1);
  assert.equal(lines.length, 200);
  assert.match(lines[0], /line 50$/);
  assert.equal(attachments.has('tab-3-failure-screenshot.png'), false);
  assert.match(attachments.get('tab-3-runtime-log.txt'), /^Tab \(closed\): /);
  assert.match(attachments.get('tabs-not-recorded.txt'), /^2 more tabs/);
});

test('a passing test attaches nothing, and every listener is removed', async () => {
  let duringTest = null;
  let tab = null;
  const { attachments, context, page } = await runTest({
    failed: false,
    body: async ({ context: testContext, page: testPage }) => {
      tab = standInPage(`${ORIGIN}/artist/1`);
      testContext.emit('page', tab);
      testPage.emit('console', consoleError('noise'));
      duringTest = [listenerCount(testPage), listenerCount(testContext), listenerCount(tab)];
    },
  });
  assert.deepEqual(duringTest, [7, 1, 7], 'seven listeners a page, one on the context');
  assert.equal(attachments.size, 0);
  assert.deepEqual([listenerCount(page), listenerCount(context), listenerCount(tab)], [0, 0, 0]);
});

// The blob report is a public artifact: a session, download or stream token in a query must never reach it.
const TOKEN_URL = `${ORIGIN}/playback/stream?token=s3cret-value&offset=12`;
const failedRequest = (url) => ({
  method: () => 'GET', url: () => url, headers: () => ({}), failure: () => ({ errorText: 'net::ERR_FAILED' }),
});

test('attached logs keep the path and the names of query parameters, never their values', async () => {
  const { attachments, collector } = await runTest({
    failed: true,
    body: async ({ context, page }) => {
      const tab = standInPage(`${ORIGIN}/albums?artist=Private%20Artist&q=secret+search`);
      context.emit('page', tab);
      page.emit('requestfailed', failedRequest(TOKEN_URL));
      page.emit('response', { status: () => 500, url: () => TOKEN_URL, request: () => ({ method: () => 'GET' }) });
      page.emit('console', {
        type: () => 'error',
        text: () => 'Failed to load /downloads/file?token=s3cret-value',
        location: () => ({ url: `${ORIGIN}/static/js/app.js?v=s3cret-value`, lineNumber: 1, columnNumber: 2 }),
      });
      tab.emit('requestfailed', failedRequest(TOKEN_URL));
      page.emit('pageerror', { stack: `Error: boom\n    at boot (${ORIGIN}/static/js/app.js?v=s3cret-value:10:5)` });
      tab.emit('requestfailed', failedRequest(`${ORIGIN}/cover/7?at=12:30:05&size=2`));
    },
  });
  const attached = [...attachments].filter(([name]) => name.endsWith('.txt')).map(([, text]) => text).join('\n');
  assert.doesNotMatch(attached, /s3cret|Private|secret\+search/);
  assert.match(attachments.get('runtime-log.txt'), /GET http:\/\/localhost:5000\/playback\/stream\?token&offset$/m);
  assert.match(attachments.get('runtime-log.txt'), /GET 500 http:\/\/localhost:5000\/playback\/stream\?token&offset$/m);
  assert.match(attachments.get('runtime-log.txt'), /Failed to load \/downloads\/file\?token @ .*app\.js\?v:1:2$/m);
  assert.match(attachments.get('runtime-log.txt'), /at boot \(http:\/\/localhost:5000\/static\/js\/app\.js\?v:10:5\)$/m);
  assert.match(attachments.get('tab-2-runtime-log.txt'), /GET http:\/\/localhost:5000\/cover\/7\?at&size$/m);
  assert.match(attachments.get('tab-2-runtime-log.txt'), /^Tab: http:\/\/localhost:5000\/albums\?artist&q\n/);
  // What a spec reads is untouched: performance specs match failed cover requests by their full address.
  assert.equal(collector.getRuntimeLogs().find((entry) => entry.kind === 'requestfailed').url, TOKEN_URL);
});

test('the first failed step is photographed before the test\'s own cleanup changes the page', async () => {
  const boom = new Error('the dialog never opened');
  let thrown = null;
  const { attachments } = await runTest({
    failed: true,
    steps: true,
    body: async ({ context, page, logger }) => {
      const tab = standInPage(`${ORIGIN}/settings`);
      context.emit('page', tab);
      try {
        await logger.step('opens the dialog', () => logger.substep('waits for the dialog', async () => {
          page.view = ' with the broken dialog';
          throw boom;
        }));
      } catch (error) {
        thrown = error;
        throw error;
      } finally {
        // The test's own cleanup: by the time the fixture's teardown looks, the failure is off the page.
        page.view = ' after cleanup';
        await logger.step('restores settings', async () => { throw new Error('cleanup failed too'); }).catch(() => {});
      }
    },
  });
  assert.equal(thrown, boom, 'the step rethrows the same error');
  assert.equal(attachments.get('first-error-screenshot.png'), `screenshot of ${ORIGIN}/ with the broken dialog`);
  assert.equal(attachments.get('failure-screenshot.png'), `screenshot of ${ORIGIN}/ after cleanup`);
  assert.equal(attachments.get('tab-2-first-error-screenshot.png'), `screenshot of ${ORIGIN}/settings`);
  // The page as a reader's text, with the same cut as the logs.
  assert.equal(attachments.get('first-error-page.txt'), '- link "Album":\n  - /url: /albums?artist with the broken dialog');
  // The innermost failed step, once: the outer step and the cleanup's failure do not replace it.
  assert.match(attachments.get('first-error.txt'), /^First failed step: waits for the dialog\nAt: \d{4}-[^\n]+Z\n/);
  const transcript = attachments.get('step-transcript.txt').split('\n');
  assert.equal(transcript.filter((line) => /first-error evidence captured \(\d+ ms\)/.test(line)).length, 1);
});

test('a failed step a test catches and passes leaves nothing, and a capture that fails never replaces the error', async () => {
  const caught = await runTest({
    failed: false,
    steps: true,
    body: async ({ logger }) => { await logger.step('probes', async () => { throw new Error('expected'); }).catch(() => {}); },
  });
  assert.equal(caught.attachments.size, 0);
  const boom = new Error('the real failure');
  let thrown = null;
  const broken = await runTest({
    failed: true,
    steps: true,
    body: async ({ page, logger }) => {
      page.screenshot = async () => { throw new Error('browser closed'); };
      page.locator = () => { throw new Error('browser closed'); };
      await logger.step('fails', async () => { throw boom; }).catch((error) => { thrown = error; throw error; });
    },
  });
  assert.equal(thrown, boom);
  assert.match(broken.attachments.get('first-error-screenshot-error.txt'), /browser closed/);
  assert.match(broken.attachments.get('first-error-page-error.txt'), /browser closed/);
});

test('with little of the test\'s time left the first-error capture is skipped, so the failure stays the test\'s own', async () => {
  const { attachments } = await runTest({
    failed: true,
    steps: true,
    timeout: 1000,
    body: async ({ logger }) => { await logger.step('fails late', async () => { throw new Error('late'); }); },
  });
  assert.equal(attachments.has('first-error-screenshot.png'), false);
  assert.match(attachments.get('first-error.txt'), /not captured: less than 8000 ms of the test's time was left/);
  assert.match(attachments.get('step-transcript.txt'), /first-error evidence not captured \(\d+ ms\)/);
});

const response = (method, status, url) => ({ status: () => status, url: () => url, request: () => ({ method: () => method }) });

test('a failing test keeps its state-changing requests: time, method, status and path, a successful one too', async () => {
  const { attachments, collector } = await runTest({
    failed: true,
    body: async ({ context, page }) => {
      const tab = standInPage(`${ORIGIN}/settings`);
      context.emit('page', tab);
      page.emit('response', response('GET', 200, `${ORIGIN}/view-data`));
      page.emit('response', response('HEAD', 200, `${ORIGIN}/view-data`));
      page.emit('response', response('OPTIONS', 204, `${ORIGIN}/view-data`));
      page.emit('response', response('POST', 202, `${ORIGIN}/utilities/full-rescan?token=s3cret-value`));
      page.emit('response', response('DELETE', 500, `${ORIGIN}/playlists/42`));
      page.emit('response', response('POST', 200, 'https://provider.example/scrobble'));
      tab.emit('response', response('POST', 202, `${ORIGIN}/utilities/full-rescan`));
    },
  });
  const lines = attachments.get('requests.txt').split('\n');
  assert.equal(lines.length, 2);
  assert.match(lines[0], /^\[\d{4}-[^\]]+Z\] POST 202 \/utilities\/full-rescan$/);
  assert.match(lines[1], /^\[[^\]]+\] DELETE 500 \/playlists\/~[0-9a-f]{8}$/);
  // The second start of the same action, in the other tab, under that tab's name.
  assert.match(attachments.get('tab-2-requests.txt'), /^\[[^\]]+\] POST 202 \/utilities\/full-rescan$/);
  // The log specs read gains nothing but what it had: the failed response.
  assert.deepEqual(Array.from(collector.getRuntimeLogs(), (entry) => entry.kind), ['httpresponse']);
});

test('the request log is bounded on its own: 200 a tab, and console noise does not push a request out', async () => {
  let listeners = null;
  const { attachments } = await runTest({
    failed: true,
    body: async ({ page }) => {
      page.emit('response', response('POST', 200, `${ORIGIN}/first`));
      for (let line = 0; line < 250; line += 1) page.emit('console', consoleError(`line ${line}`));
      listeners = listenerCount(page);
    },
  });
  assert.equal(listeners, 7, 'no listener of its own');
  assert.match(attachments.get('requests.txt'), /POST 200 \/first$/);
  const many = await runTest({
    failed: true,
    body: async ({ page }) => {
      for (let index = 0; index < 250; index += 1) page.emit('response', response('PUT', 200, `${ORIGIN}/item/${index}`));
    },
  });
  assert.equal(many.attachments.get('requests.txt').split('\n').length, 200);
});

test('a request path keeps its route words and never a name, an id or a query', () => {
  const { stateChangePath } = loadTestArtifacts();
  const hashed = /^~[0-9a-f]{8}$/;
  assert.equal(stateChangePath(`${ORIGIN}/utilities/cover-lookup/start?q=Private`), '/utilities/cover-lookup/start');
  const album = stateChangePath(`${ORIGIN}/api/library/albums/someband/somealbum/rescan`).split('/');
  // A lower-case name inside an album key looks like a route word: everything between the prefix and the action is cut.
  assert.deepEqual([album.slice(0, 4).join('/'), album.at(-1)], ['/api/library/albums', 'rescan']);
  assert.ok(album.slice(4, -1).length === 2 && album.slice(4, -1).every((segment) => hashed.test(segment)));
  const [, , ref, items, item] = stateChangePath(`${ORIGIN}/playlists/Road%20Trip/items/17`).split('/');
  assert.match(ref, hashed);
  assert.equal(items, 'items');
  assert.match(item, hashed);
  // The same target reads the same, so a repeated action on it shows.
  assert.equal(stateChangePath(`${ORIGIN}/playlists/42`), stateChangePath(`${ORIGIN}/playlists/42?x=1`));
});

test('every state-changing route that carries a path of names is one the request log cuts', () => {
  const { NAME_PATH_PREFIXES } = loadTestArtifacts();
  const boundary = fs.readFileSync(path.join(repoRoot, 'music_app/services/private_route_boundary.py'), 'utf8');
  const routes = [...boundary.matchAll(/"(POST|PUT|PATCH|DELETE)",\s*"([^"]*\{[a-z_]+:path\}[^"]*)"/g)].map((match) => match[2]);
  // The table names two such routes since the keep-missing route was removed with its button.
  assert.ok(routes.length >= 2, 'the route table still names its path-carrying routes');
  for (const route of routes) {
    assert.ok(NAME_PATH_PREFIXES.some((prefix) => route.startsWith(`${prefix}{`)), `${route}: add its prefix to NAME_PATH_PREFIXES`);
  }
});

test('a fresh browser session formats its log through the same cut', () => {
  const text = loadTestArtifacts().formatRuntimeLogs([{
    timestamp: 't', kind: 'requestfailed', type: 'net::ERR_FAILED', text: `GET ${TOKEN_URL}`,
  }]);
  assert.equal(text, `[t] requestfailed/net::ERR_FAILED: GET ${ORIGIN}/playback/stream?token&offset`);
});

const ISO = String.raw`\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z`;

test('a failing test keeps each tab\'s long tasks per document: from when the record is valid, start, duration and source', async () => {
  let observed = null;
  const { attachments } = await runTest({
    failed: true,
    body: async ({ context, page }) => {
      const tab = standInPage(`${ORIGIN}/artist/1`);
      context.emit('page', tab);
      browserClock.at = 1000;
      const first = await loadDocument(page);
      observed = { ...first.options };
      first.report(longTask(1500, 912.4, 'self'), longTask(4000, 61));
      browserClock.at = 9000;
      const second = await loadDocument(page);
      second.report(longTask(9500, 75, 'same-origin-descendant'));
      (await loadDocument(tab)).report(longTask(2000, 300, 'self'));
    },
  });
  assert.deepEqual(observed, { type: 'longtask', buffered: true });
  const lines = attachments.get('long-tasks.txt').split('\n');
  assert.match(lines[0], /50 ms or more/);
  assert.deepEqual(lines.slice(-5), [
    'Document 1: observer installed at 2026-01-02T03:04:06.000Z',
    '  [2026-01-02T03:04:06.500Z] 912 ms self',
    '  [2026-01-02T03:04:09.000Z] 61 ms',
    'Document 2: observer installed at 2026-01-02T03:04:14.000Z',
    '  [2026-01-02T03:04:14.500Z] 75 ms same-origin-descendant',
  ]);
  assert.deepEqual(attachments.get('tab-2-long-tasks.txt').split('\n').slice(-2), [
    'Document 1: observer installed at 2026-01-02T03:04:14.000Z',
    '  [2026-01-02T03:04:07.000Z] 300 ms self',
  ]);
});

test('the long-task record stays bounded: the last 100 tasks a document, the last 10 documents a tab', async () => {
  const { attachments } = await runTest({
    failed: true,
    body: async ({ page }) => {
      for (let index = 0; index < 11; index += 1) await loadDocument(page);
      page.observer.report(...Array.from({ length: 130 }, (_, index) => longTask(index * 100, 50 + index)));
    },
  });
  const lines = attachments.get('long-tasks.txt').split('\n');
  assert.equal(lines.filter((line) => /^Document \d+:/.test(line)).length, 10);
  assert.ok(lines.includes('1 earlier documents are not kept: only the last 10 are.'));
  assert.match(lines.find((line) => /^Document 2:/.test(line)), new RegExp(`installed at ${ISO}$`));
  const tasks = lines.filter((line) => line.startsWith('  ['));
  assert.equal(tasks.length, 100);
  assert.match(tasks[0], / 80 ms$/);
  assert.equal(lines[lines.indexOf(tasks[0]) - 1].startsWith('Document 11:'), true);
  assert.ok(lines.includes('  no long task recorded'), 'a document without one says so');
});

test('an install that loses to a navigation or a closed page is one line, and never fails or waits for the test', async () => {
  let wentOn = false;
  const { attachments, page } = await runTest({
    failed: true,
    body: async ({ context, page: testPage }) => {
      testPage.installFailure = new TypeError('Execution context was destroyed: http://localhost:5000/albums?artist=Private%20Artist');
      await loadDocument(testPage);
      testPage.installFailure = null;
      // A document that is gone when the evidence is read.
      await loadDocument(testPage);
      testPage.read = async () => { throw new RangeError('Target page, context or browser has been closed'); };
      // An install that never answers: the event returns at once and the read does not wait for it.
      const tab = standInPage(`${ORIGIN}/settings`);
      context.emit('page', tab);
      tab.evaluateHandle = () => new Promise(() => {});
      await loadDocument(tab);
      wentOn = true;
    },
  });
  assert.ok(wentOn, 'the install is fired, not awaited');
  const lines = attachments.get('long-tasks.txt').split('\n').slice(-2);
  assert.deepEqual(lines, [
    'Document 1: no long-task record for this document: TypeError (Execution context was destroyed: http://localhost:5000/albums?artist)',
    'Document 2: no long-task record for this document: RangeError (Target page, context or browser has been closed)',
  ]);
  assert.match(attachments.get('tab-2-long-tasks.txt'), /Document 1: no long-task record for this document: the install had not answered$/);
  assert.equal(page.installs, 2);
});

test('a read the page does not answer is given up after its bound, as a line', async () => {
  const { attachments } = await runTest({
    failed: true,
    body: async ({ page }) => {
      await loadDocument(page);
      page.read = () => new Promise(() => {});
    },
  });
  assert.match(attachments.get('long-tasks.txt'), /Document 1: no long-task record for this document: RangeError \(no answer in 2000 ms\)$/);
});

test('a passing test reads no long-task record: the observer exists and nothing more', async () => {
  const { attachments, page } = await runTest({
    failed: false,
    body: async ({ page: testPage }) => { (await loadDocument(testPage)).report(longTask(10, 500, 'self')); },
  });
  assert.equal(page.installs, 1);
  assert.equal(page.reads, 0);
  assert.equal(attachments.size, 0);
  assert.equal(listenerCount(page), 0);
});

test('with long-task evidence switched off no observer is installed and no file is written', async () => {
  const seen = [];
  const { attachments, page } = await runTest({
    failed: true,
    longTaskEvidence: false,
    body: async ({ context, page: testPage }) => {
      const tab = standInPage(`${ORIGIN}/settings`);
      context.emit('page', tab);
      seen.push(listenerCount(testPage), listenerCount(tab));
      await loadDocument(testPage);
      await loadDocument(tab);
      seen.push(tab.installs);
    },
  });
  assert.deepEqual(seen, [6, 6, 0]);
  assert.equal(page.installs, 0);
  assert.deepEqual([...attachments.keys()].filter((name) => name.includes('long-tasks')), []);
});

// An observer in a measured page is a changed measurement.
test('no measured performance target runs with the long-task observer', () => {
  const read = (file) => fs.readFileSync(path.join(repoRoot, file), 'utf8');
  assert.match(source, /\n  longTaskEvidence: \[true, \{ option: true \}\],/);
  const off = /\blongTaskEvidence: (?:\[false, \{ option: true \}\]|false)[,\s]/;
  assert.match(read('tests/e2e/support/performanceFixtures.js'), /\n  longTaskEvidence: \[false, \{ option: true \}\],/);
  const measured = new Set(read('tests/ci/performance-targets.json').match(/tests\/e2e\/[\w./-]+\.spec\.js/g));
  for (const entry of fs.readdirSync(path.join(repoRoot, 'tests/e2e/productionRealData'))) {
    if (entry.endsWith('.spec.js')) measured.add(`tests/e2e/productionRealData/${entry}`);
  }
  assert.ok(measured.size >= 30, 'the target list still names its specs');
  for (const spec of measured) {
    const text = read(spec);
    const fixtures = [...text.matchAll(/from '([^']*support\/[A-Za-z]+Fixtures\.js)'/g)].map((match) => path.basename(match[1]));
    assert.ok(fixtures.length, `${spec}: names the fixtures it runs with`);
    if (fixtures.every((name) => name === 'performanceFixtures.js')) continue;
    assert.deepEqual(fixtures, ['baseFixtures.js'], `${spec}: runs with fixtures this guard knows`);
    assert.match(text, off, `${spec}: runs with the base fixtures, so it switches longTaskEvidence off itself`);
  }
});

test('a fresh browser session keeps its long tasks as the test\'s own page does', () => {
  const session = between('  freshBrowserSession: ', '\n  startupRelationProjectionReadiness:');
  assert.match(session, /observePageRuntimeLogs\(page, configuredOrigin, longTaskEvidence\)/);
  assert.match(session, /queueLongTasks\(testArtifacts, session\.runtimeLogObserver, `\$\{artifactPrefix\}-long-tasks\.txt`\)/);
  assert.ok(session.indexOf('queueLongTasks(') > session.indexOf('if (didTestFail(testInfo))'), 'read only for a failing test');
});
