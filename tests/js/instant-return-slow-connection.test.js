const test = require('node:test');
const assert = require('node:assert/strict');

// FTC-IAR-W11 (PR Gates run 51662938559) stopped inside slowConnection for 235 s and reported only the test's own
// timeout: a command sent to the copy worker got no reply, and nothing waited for it with a limit.
const WORKER = { targetId: 'w1', type: 'service_worker', url: 'http://127.0.0.1:5850/app-copy-worker.js?mode=web', attached: false };
const TAB = { targetId: 'p1', type: 'page', url: 'http://127.0.0.1:5850/albums?artist=Private%20Artist', attached: true };

// A browser whose worker answers every command except those in [silent]; [refused] names one whose send is rejected.
function fakeBrowser({ silent = [], refused = '', neverAttaches = false, targetsLater = null, silentPage = false } = {}) {
  const listeners = [];
  const sent = [];
  let listings = 0;
  const browserSession = {
    on(event, listener) { listeners.push(listener); },
    async detach() { sent.push('browser:detach'); },
    send(method, params) {
      if (method === 'Target.getTargets') {
        listings += 1;
        return Promise.resolve({ targetInfos: listings > 1 && targetsLater ? targetsLater : [TAB, WORKER] });
      }
      if (method === 'Target.attachToTarget') {
        return neverAttaches ? new Promise(() => {}) : Promise.resolve({ sessionId: 's1' });
      }
      const command = JSON.parse(params.message);
      sent.push(`worker:${command.method}`);
      if (command.method === refused) return Promise.reject(new Error('Session closed'));
      if (!silent.includes(command.method)) {
        setImmediate(() => listeners.forEach(listener => listener({ message: JSON.stringify({ id: command.id, result: {} }) })));
      }
      return Promise.resolve({});
    },
  };
  const pageSession = {
    send(method) { sent.push(`page:${method}`); return silentPage ? new Promise(() => {}) : Promise.resolve({}); },
    async detach() { sent.push('page:detach'); },
  };
  const page = { context: () => ({ newCDPSession: async () => pageSession, browser: () => ({ newBrowserCDPSession: async () => browserSession }) }) };
  return { page, sent };
}
const helpers = () => import('../e2e/helpers/instantReturnHelpers.js');

// The reply limit runs on the test's own clock, which moves only by tick(): a busy machine cannot use it up.
// setImmediate stays real; it is how the fake worker answers, and how the steps before the open command finish.
async function onOwnClock(t) {
  const loaded = await helpers();
  t.mock.timers.enable({ apis: ['setTimeout'] });
  return { ...loaded, tick: ms => t.mock.timers.tick(ms) };
}
async function stepsFinish() {
  for (let round = 0; round < 20; round += 1) await new Promise(resolve => { setImmediate(resolve); });
}
// The command that gets no reply is still waited for 1 ms before its limit, and is given up at the limit.
async function failsAtItsLimit(tick, connection, replyMs, expected) {
  let settled = false;
  const outcome = connection.finally(() => { settled = true; });
  const rejected = assert.rejects(outcome, expected);
  await stepsFinish();
  tick(replyMs - 1);
  await stepsFinish();
  assert.equal(settled, false, 'not given up before its limit');
  tick(1);
  await rejected;
}

test('a worker that answers is throttled and restored as before', async (t) => {
  const { slowConnection } = await onOwnClock(t);
  const { page, sent } = fakeBrowser();
  const restore = await slowConnection(page, 2000, { replyMs: 50 });
  await restore();
  assert.deepEqual(sent, [
    'page:Network.enable', 'worker:Network.enable',
    'page:Network.emulateNetworkConditions', 'worker:Network.emulateNetworkConditions',
    'page:Network.emulateNetworkConditions', 'worker:Network.emulateNetworkConditions',
    'page:detach', 'browser:detach',
  ]);
});

test('a worker command that gets no reply fails by name, with the worker targets then and now', async (t) => {
  const { slowConnection, tick } = await onOwnClock(t);
  const { page, sent } = fakeBrowser({
    silent: ['Network.emulateNetworkConditions'],
    targetsLater: [TAB, { ...WORKER, targetId: 'w2', attached: true }, { ...WORKER, targetId: 'w3', type: 'worker', url: 'http://127.0.0.1:5850/static/js/other.js' }],
  });
  await failsAtItsLimit(tick, slowConnection(page, 2000, { replyMs: 20 }), 20, (error) => {
    assert.match(error.message, /^The copy worker did not answer Network\.emulateNetworkConditions within 20 ms\./);
    assert.match(error.message, /Worker targets when the command was sent: \[\{"type":"service_worker","url":"http:\/\/127\.0\.0\.1:5850\/app-copy-worker\.js\?mode","attached":false\}\]/);
    assert.match(error.message, /Worker targets now: \[\{"type":"service_worker","url":"[^"]+\?mode","attached":true\},\{"type":"worker","url":"http:\/\/127\.0\.0\.1:5850\/static\/js\/other\.js","attached":false\}\]/);
    assert.doesNotMatch(error.message, /Private|"page"/, 'only worker targets, and no query value');
    return true;
  });
  assert.equal(sent.filter(entry => entry === 'worker:Network.emulateNetworkConditions').length, 1, 'the command is not sent again');
});

test('a worker command whose send is refused fails with the command and the reason', async () => {
  const { slowConnection } = await helpers();
  const { page } = fakeBrowser({ refused: 'Network.enable' });
  await assert.rejects(
    slowConnection(page, 2000, { replyMs: 5000 }),
    /^Error: The copy worker's Network\.enable could not be sent: Session closed/,
  );
});

test('attaching to the worker is bounded the same way', async (t) => {
  const { slowConnection, tick } = await onOwnClock(t);
  const { page } = fakeBrowser({ neverAttaches: true });
  await failsAtItsLimit(
    tick,
    slowConnection(page, 2000, { replyMs: 20 }),
    20,
    /^Error: The copy worker did not answer Target\.attachToTarget within 20 ms\./,
  );
});

test('a page command that gets no reply fails by name too', async (t) => {
  const { slowConnection, tick } = await onOwnClock(t);
  const { page } = fakeBrowser({ silentPage: true });
  await failsAtItsLimit(
    tick,
    slowConnection(page, 2000, { replyMs: 20 }),
    20,
    /^Error: The page did not answer Network\.enable within 20 ms\. Worker targets when the command was sent: \[\{"type":"service_worker"/,
  );
});
