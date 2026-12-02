// The Offline line's own way back on a page the copy showed after no answer (inline in index.html):
// it hides the line at the server's first answer even when app-copy.js never loaded.
const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const { watchOfflineLine } = require(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'inline', 'app-copy-offline-line.js'));

function setup({ marker = 'cache', unanswered = true, answer = async () => { throw new TypeError('Failed to fetch'); } } = {}) {
  const notice = { hidden: false };
  const timers = [];
  const probes = [];
  const env = { appCopy: null };
  const document = {
    querySelector: selector => (selector === 'meta[name=album-haven-app-copy]' && marker
      ? { getAttribute: name => ({ content: marker, ...(unanswered ? { 'data-unanswered': '1' } : {}) })[name] } : null),
    getElementById: id => (id === 'app-copy-offline-notice' ? notice : null),
  };
  const watching = watchOfflineLine({
    document,
    fetch: async (url, options) => { probes.push({ url, options }); return answer(url); },
    setTimeout: (callback, delay) => { timers.push({ callback, delay, cleared: false }); return timers.length; },
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].cleared = true; },
    appCopy: () => env.appCopy,
  });
  // The next retry: the latest timer that is not a check's own limit.
  const nextRetry = () => timers.filter(timer => timer.delay === 2000 && !timer.cleared).at(-1);
  return { watching, notice, timers, probes, env, nextRetry };
}

test('a page from the network, or a copy the server did answer, is left alone', () => {
  for (const options of [{ marker: 'network', unanswered: false }, { marker: 'cache', unanswered: false }, { marker: null }]) {
    const { watching, timers, probes } = setup(options);
    assert.equal(watching, false);
    assert.deepEqual(timers, []);
    assert.deepEqual(probes, []);
  }
});

test('IAR-W14: without app-copy.js the line stays while the server is away and goes at its first answer', async () => {
  let up = false;
  const { notice, probes, timers, nextRetry } = setup({
    answer: async () => (up ? { status: 200 } : { status: 530 }),
  });
  assert.equal(nextRetry().delay, 2000, 'the first check waits a retry, the page having just waited 10 s');

  await nextRetry().callback();
  await nextRetry().callback();
  assert.equal(notice.hidden, false, 'a gateway error is still no answer');
  assert.deepEqual(probes.map(probe => probe.url), ['/health', '/health']);
  assert.equal(probes[0].options.cache, 'no-store');

  up = true;
  const scheduled = timers.length;
  await nextRetry().callback();
  assert.equal(notice.hidden, true, 'the first answer takes the line away');
  assert.equal(timers.slice(scheduled).filter(timer => timer.delay === 2000).length, 0, 'no check after an answer');
});

test('each check is given up after 3 s, so a held request never stalls the way back', async () => {
  const { probes, timers, nextRetry } = setup({ answer: () => new Promise(() => {}) });
  void nextRetry().callback();
  await new Promise(resolve => setImmediate(resolve));
  const limit = timers.at(-1);
  assert.equal(limit.delay, 3000);
  assert.equal(probes[0].options.signal.aborted, false);
  limit.callback();
  assert.equal(probes[0].options.signal.aborted, true);
});

test('a request that fails or is given up retries after 2 s', async () => {
  const { notice, timers, nextRetry } = setup();
  const before = timers.length;
  await nextRetry().callback();
  assert.equal(notice.hidden, false);
  assert.equal(timers.slice(before).filter(timer => timer.delay === 2000).length, 1);
});

test('once app-copy.js runs, the line is its own and the check stops', async () => {
  const { env, notice, probes, timers, nextRetry } = setup({ answer: async () => ({ status: 200 }) });
  env.appCopy = {};
  const before = timers.length;
  await nextRetry().callback();
  assert.deepEqual(probes, []);
  assert.equal(notice.hidden, false);
  assert.equal(timers.length, before);
});

test('bounded interaction: the Offline line checks once per retry after 1,000 checks with no answer', async () => {
  const { createInteractionCounter } = require('../helpers/bounded-interaction-counter.js');
  const { measureInteractionContract } = require('../helpers/request-capture');
  await measureInteractionContract('js:inline/app-copy-offline-line.js#check', {
    async setup(failedChecks) {
      const counter = createInteractionCounter();
      const session = { counter, ...setup({ answer: async () => { counter.count('requests'); throw new TypeError('Failed to fetch'); } }) };
      for (let check = 0; check < failedChecks; check += 1) await session.nextRetry().callback();
      return session;
    },
    // Ten more retry ticks.
    async act(session) {
      const { counter, notice, probes, timers, nextRetry } = session;
      const before = probes.length;
      const scheduled = timers.length;
      const metrics = await counter.measure(async () => {
        for (let check = 0; check < 10; check += 1) await nextRetry().callback();
        counter.count('timers', timers.length - scheduled);
      });
      assert.equal(notice.hidden, false);
      return { requests: probes.slice(before).map(probe => probe.url), metrics };
    },
  });
});
