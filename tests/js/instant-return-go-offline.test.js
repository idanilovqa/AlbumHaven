const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

// FTC-IAR-W12 went offline and opened a new tab at once; in one run the service worker's own
// fetch still reached the server 0.45 s after context.setOffline(true) returned.
function fakeContext(workerAnswers) {
  const calls = [];
  return {
    calls,
    async setOffline(value) { calls.push(`offline:${value}`); },
    serviceWorkers() {
      return [{ evaluate: async () => { const answer = workerAnswers.shift() ?? 'offline'; calls.push(answer); return answer; } }];
    },
  };
}

test('going offline waits until the service worker itself cannot reach the server', async () => {
  const { goOffline } = await import('../e2e/helpers/instantReturnHelpers.js');
  const context = fakeContext(['online', 'online', 'offline']);
  await goOffline(context, { pollMs: 0 });
  assert.deepEqual(context.calls, ['offline:true', 'online', 'online', 'offline']);

  const stuck = fakeContext(Array.from({ length: 1000 }, () => 'online'));
  await assert.rejects(goOffline(stuck, { pollMs: 0, timeoutMs: 5 }), /service worker still reached the server/);
});

test('FTC-IAR-W12 opens its offline tab only after the worker is offline', () => {
  const source = fs.readFileSync(path.join(__dirname, '..', 'e2e', 'specs', 'instantReturnSignIn.spec.js'), 'utf8');
  assert.doesNotMatch(source, /context\.setOffline\(true\)/);
  const offline = source.indexOf('await goOffline(context);');
  const tab = source.indexOf('await page.context().newPage();');
  assert.ok(offline > 0 && tab > offline);
});

// FTC-IAR-W10's failure-only read, run against a stand-in document: what it reports, and that a read that fails
// (a closed tab) is reported instead of replacing the failure being explained.
test('the applied-view evidence names the copy mark, the applied views and the view answers', async () => {
  const { readAppliedViewEvidence } = await import('../e2e/helpers/instantReturnHelpers.js');
  const marker = { content: 'cache', 'data-view-missing': '1' };
  const document = { body: { hasAttribute: () => false } };
  const resources = [
    { name: 'http://localhost:5000/static/app.js', startTime: 3, duration: 4 },
    { name: 'http://localhost:5000/view-data?artist=Kept', startTime: 41.6, duration: 9.2, responseStatus: 200, transferSize: 0, workerStart: 40 },
  ];
  const sandbox = {
    document,
    window: { location: { href: 'http://localhost:5000/albums?artist=Unseen' }, AlbumHavenAppCopy: { viewMissing: true } },
    state: { ui: { viewStateRevision: 2 } },
    performance: { getEntriesByType: (type) => (type === 'resource' ? resources : []) },
  };
  const galleryPage = {
    appCopyMarker: { evaluateAll: async (read) => read([{ getAttribute: (name) => marker[name] ?? null }]) },
    page: { evaluate: async (read) => require('node:vm').runInNewContext(`(${read})()`, sandbox) },
  };
  assert.deepEqual(JSON.parse(JSON.stringify(await readAppliedViewEvidence(galleryPage))), {
    appCopyMarker: { content: 'cache', viewMissing: '1', unanswered: null },
    address: 'http://localhost:5000/albums?artist=Unseen',
    viewMissingAtBoot: true,
    unreachableViewApplied: false,
    viewStateRevision: 2,
    viewAnswers: [{
      url: 'http://localhost:5000/view-data?artist=Kept', startMs: 42, durationMs: 9, status: 200, transferSize: 0, throughWorker: true,
    }],
  });

  const closed = async () => { throw new Error('Target page, context or browser has been closed'); };
  assert.deepEqual(await readAppliedViewEvidence({ appCopyMarker: { evaluateAll: closed }, page: { evaluate: closed } }), {
    appCopyMarker: { readFailed: 'Target page, context or browser has been closed' },
    readFailed: 'Target page, context or browser has been closed',
  });
});
