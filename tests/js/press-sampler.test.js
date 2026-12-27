const assert = require('node:assert/strict');
const test = require('node:test');

const SESSION_COOKIE = { name: '__Host-album_haven_session', value: 'session', domain: '127.0.0.1', path: '/' };

function fakePage(answer) {
  const requests = [];
  let cookieReads = 0;
  return {
    requests,
    cookieReads: () => cookieReads,
    url: () => 'http://127.0.0.1:4810/',
    context: () => ({ cookies: async () => { cookieReads += 1; return [SESSION_COOKIE]; } }),
    request: {
      get: async (target, options) => {
        requests.push({ target, options });
        const status = await answer(requests.length);
        return { ok: () => status === 200, status: () => status, body: async () => Buffer.alloc(0) };
      },
    },
  };
}

const sampler = () => import('../e2e/helpers/pressSampler.js');
const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

test('samplePresses sends a bounded number of signed-in reads and reports their times', async () => {
  const { samplePresses } = await sampler();
  // The fast answers wait for no timer: on a full computer a 1 ms one comes a whole held-up round of the event loop later.
  const page = fakePage(async (index) => { if (index === 7) await delay(40); return 200; });

  const presses = await samplePresses(page, { count: 20, intervalMs: 5 });

  assert.equal(page.requests.length, 20);
  assert.equal(presses.count, 20);
  assert.equal(page.cookieReads(), 1, 'the signed-in request is built once, before the first timed read');
  assert.ok(page.requests.every((request) => (
    request.target === 'http://127.0.0.1:4810/app-copy/account'
    && request.options.headers.Cookie === '__Host-album_haven_session=session'
  )));
  assert.ok(presses.p50Ms <= presses.p95Ms && presses.p95Ms <= presses.maxMs);
  assert.ok(presses.maxMs >= 35, `the one slow read is the maximum, got ${presses.maxMs}`);
  assert.ok(presses.p50Ms < 35, `the median is a fast read, got ${presses.p50Ms}`);
});

test('samplePresses fails on an answer that is not a success instead of timing it', async () => {
  const { samplePresses } = await sampler();
  for (const status of [401, 503]) {
    const page = fakePage(async (index) => (index === 3 ? status : 200));
    await assert.rejects(
      samplePresses(page, { count: 6, intervalMs: 2 }),
      new RegExp(`GET /app-copy/account answered ${status}\\.`),
    );
    assert.equal(page.requests.length, 6, 'every read is sent and settled before the failure is thrown');
  }
});

test('samplePresses fails when a read cannot be sent', async () => {
  const { samplePresses } = await sampler();
  const page = fakePage(async () => { throw new Error('socket hang up'); });
  await assert.rejects(samplePresses(page, { count: 3, intervalMs: 2 }), /socket hang up/);
});
