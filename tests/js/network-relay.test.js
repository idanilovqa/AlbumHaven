const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const relayUrl = pathToFileURL(path.join(__dirname, '..', 'e2e', 'helpers', 'networkRelay.js')).href;

const PLAYBACK_BODY = 'x'.repeat(20_000);

async function withApp(run, relayOptions = {}) {
  const app = http.createServer((request, response) => response.end(
    request.url.startsWith('/playback/pcm') ? PLAYBACK_BODY : `app ${request.url}`,
  ));
  await new Promise((resolve) => app.listen(0, '127.0.0.1', resolve));
  const { startNetworkRelay } = await import(relayUrl);
  const relay = await startNetworkRelay(app.address().port, relayOptions);
  const agent = new http.Agent({ keepAlive: true, maxSockets: 1 });
  // On the keep-alive connection, or with [fresh] on a new one.
  const get = (pathname, { fresh = false } = {}) => new Promise((resolve, reject) => {
    http.get(`${relay.origin}${pathname}`, { agent: fresh ? false : agent }, (response) => {
      let body = '';
      response.on('data', (chunk) => { body += chunk; });
      response.on('end', () => resolve({ status: response.statusCode, body }));
    }).on('error', reject);
  });
  try {
    await run({ relay, get });
  } finally {
    agent.destroy();
    relay.close();
    await new Promise((resolve) => app.close(resolve));
  }
}

const settledWithin = (promise, ms) => Promise.race([
  promise.then(() => true, () => true),
  new Promise((resolve) => setTimeout(() => resolve(false), ms)),
]);

test('hang takes requests and answers none until restore lets each reach the app', async () => {
  await withApp(async ({ relay, get }) => {
    assert.deepEqual(await get('/before'), { status: 200, body: 'app /before' });
    await relay.hang();
    // One on the open keep-alive connection, one on a new connection.
    const kept = get('/kept');
    const fresh = get('/fresh', { fresh: true });
    assert.equal(await settledWithin(Promise.all([kept, fresh]), 500), false, 'nothing answers while the server holds them');
    await relay.restore();
    assert.deepEqual(await kept, { status: 200, body: 'app /kept' });
    assert.deepEqual(await fresh, { status: 200, body: 'app /fresh' });
  });
});

test('gateway answers every request with the tunnel page until restore', async () => {
  await withApp(async ({ relay, get }) => {
    assert.equal((await get('/before')).status, 200);
    await relay.gateway(502);
    // The open connection is reset, as the tunnel's to the stopped server breaks.
    const down = await get('/down', { fresh: true });
    assert.equal(down.status, 502);
    assert.match(down.body, /Bad gateway/);
    assert.equal((await get('/still-down', { fresh: true })).status, 502);
    await relay.restore();
    assert.deepEqual(await get('/after', { fresh: true }), { status: 200, body: 'app /after' });
    await assert.rejects(relay.gateway(504), /no tunnel page/);
  });
});

test('the playback rate holds for a playback request on a keep-alive connection that served others first', async () => {
  await withApp(async ({ get }) => {
    let started = Date.now();
    assert.deepEqual(await get('/view-data'), { status: 200, body: 'app /view-data' });
    assert.ok(Date.now() - started < 500, 'other answers pass at full speed');
    started = Date.now();
    assert.equal((await get('/playback/pcm?stream=1')).body, PLAYBACK_BODY);
    // The first 10 000 bytes go at once, the rest at 10 000 bytes a second.
    assert.ok(Date.now() - started >= 800, `the playback answer took ${Date.now() - started} ms`);
  }, { playbackBytesPerSecond: 10_000 });
});

test('at full speed the playback socket is no longer throttled', async () => {
  await withApp(async ({ relay, get }) => {
    relay.fullSpeed();
    const started = Date.now();
    assert.equal((await get('/playback/pcm?stream=1')).body, PLAYBACK_BODY);
    assert.ok(Date.now() - started < 500, `the playback answer took ${Date.now() - started} ms`);
  }, { playbackBytesPerSecond: 10_000 });
});
