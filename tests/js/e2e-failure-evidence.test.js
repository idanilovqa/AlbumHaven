const assert = require('node:assert/strict');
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

// The real fixture and the real helpers it calls, run against stand-in pages: no browser.
function loadTestArtifacts() {
  const helpers = [
    between('function createAttachmentCollector', '\nfunction createStepLogger'),
    between('function didTestFail', '\nconst functionalBrowserWarmupFixtures'),
  ].join('\n');
  const declared = vm.runInNewContext(
    `${helpers}\n({${between('  testArtifacts: ', '\n  stepLogger:')}}).testArtifacts`,
    { URL },
  );
  const [fixture, options = {}] = Array.isArray(declared) ? declared : [declared];
  return { fixture, options };
}

const ORIGIN = 'http://localhost:5000';
function standInPage(url) {
  const page = new EventEmitter();
  return Object.assign(page, {
    url: () => url,
    isClosed: () => false,
    screenshot: async () => Buffer.from(`screenshot of ${url}`),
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
async function runTest({ failed, body = async () => {} }) {
  const { fixture } = loadTestArtifacts();
  const { context, page } = standInContext();
  const attachments = new Map();
  const testInfo = {
    status: 'passed',
    expectedStatus: 'passed',
    errors: [],
    project: { use: { baseURL: ORIGIN } },
    attach: async (name, { body: content }) => { attachments.set(name, String(content)); },
  };
  let collector = null;
  await fixture({ context, page }, async (provided) => {
    collector = provided;
    await body({ context, page, collector });
    if (failed) {
      testInfo.status = 'failed';
      testInfo.errors = [{ stack: 'Error: the unreachable view never appeared' }];
    }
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
  assert.deepEqual([...attachments.keys()].sort(), ['failure-screenshot.png', 'runtime-log.txt', 'stacktrace.txt']);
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

test('the evidence stays bounded: 200 lines a tab, four other tabs, and a closed tab is not photographed', async () => {
  const { attachments } = await runTest({
    failed: true,
    body: async ({ context }) => {
      const tabs = Array.from({ length: 6 }, (_, index) => standInPage(`${ORIGIN}/tab/${index}`));
      for (const tab of tabs) context.emit('page', tab);
      for (let line = 0; line < 250; line += 1) tabs[0].emit('console', consoleError(`line ${line}`));
      tabs[1].isClosed = () => true;
      tabs[5].emit('console', consoleError('past the limit'));
      assert.equal(listenerCount(tabs[0]), 4);
      assert.equal(listenerCount(tabs[5]), 0);
    },
  });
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
  assert.deepEqual(duringTest, [4, 1, 4], 'four listeners a page, one on the context');
  assert.equal(attachments.size, 0);
  assert.deepEqual([listenerCount(page), listenerCount(context), listenerCount(tab)], [0, 0, 0]);
});
