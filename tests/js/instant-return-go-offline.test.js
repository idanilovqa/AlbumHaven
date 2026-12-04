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
