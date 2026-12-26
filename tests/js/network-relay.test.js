const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const relayUrl = pathToFileURL(path.join(__dirname, '..', 'e2e', 'helpers', 'networkRelay.js')).href;

const net = require('node:net');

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

test('a held request reaches the app only when released, also after its page has gone', async () => {
  const reached = [];
  const closed = [];
  const app = http.createServer((request, response) => {
    reached.push(`${request.method} ${request.url}`);
    request.socket.once('close', () => closed.push(request.url));
    request.resume().on('end', () => response.end('ok'));
  });
  await new Promise((resolve) => { app.listen(0, '127.0.0.1', resolve); });
  const { startNetworkRelay } = await import(relayUrl);
  const relay = await startNetworkRelay(app.address().port, { holdsRequests: true });
  // Each on a connection of its own that stays open, as a browser keeps it.
  const send = (method, pathname, body = '') => {
    const agent = new http.Agent({ keepAlive: true });
    const request = http.request(`${relay.origin}${pathname}`, {
      method, agent, headers: { 'Content-Length': body.length },
    });
    const answered = new Promise((resolve, reject) => {
      request.on('response', (response) => { response.resume().on('end', () => resolve(response.statusCode)); });
      request.on('error', reject);
    });
    request.end(body);
    return { request, answered, leave: () => { request.destroy(); agent.destroy(); } };
  };
  const until = async (ready) => { while (!ready()) await new Promise((resolve) => { setTimeout(resolve, 5); }); };
  try {
    relay.holdRequests('DELETE /playback/state');
    const gone = send('DELETE', '/playback/state', 'given back');
    const kept = send('DELETE', '/playback/state', 'given back');
    assert.equal(await settledWithin(kept.answered, 200), false);
    gone.leave();
    await assert.rejects(gone.answered);
    const read = send('GET', '/playback/state?client_id=x');
    assert.equal(await read.answered, 200, 'other requests pass');
    read.leave();
    await new Promise((resolve) => { read.request.once('close', resolve); setTimeout(resolve, 100); });
    assert.deepEqual(reached, ['GET /playback/state?client_id=x']);
    assert.deepEqual(closed, [], 'the app has not learned of a closed connection');

    relay.releaseRequests();
    assert.equal(await kept.answered, 200);
    await until(() => reached.length === 3 && closed.length === 2);
    assert.equal(await send('DELETE', '/playback/state').answered, 200, 'nothing is held any more');
  } finally {
    relay.close();
    app.closeAllConnections();
    await new Promise((resolve) => { app.close(resolve); });
  }
});

test('while requests are held, a playback socket open by then says nothing more to the app, its close included', async () => {
  const connections = [];
  const app = net.createServer((socket) => {
    const connection = { text: '', closed: false };
    connections.push(connection);
    socket.on('data', (chunk) => { connection.text += chunk; });
    socket.on('close', () => { connection.closed = true; });
    socket.on('error', () => {});
  });
  await new Promise((resolve) => { app.listen(0, '127.0.0.1', resolve); });
  const { startNetworkRelay } = await import(relayUrl);
  const relay = await startNetworkRelay(app.address().port, { holdsRequests: true });
  const until = async (ready) => { while (!ready()) await new Promise((resolve) => { setTimeout(resolve, 5); }); };
  const open = async (request) => {
    const index = connections.length;
    const socket = net.connect(Number(new URL(relay.origin).port), '127.0.0.1');
    socket.on('error', () => {});
    socket.write(request);
    await until(() => connections[index]?.text === request);
    return { socket, app: connections[index] };
  };
  try {
    const old = await open('GET /playback/pcm?old');
    relay.holdRequests('DELETE /playback/state');
    old.socket.end('goodbye');
    const next = await open('GET /playback/pcm?next');
    next.socket.write(' plays');
    await until(() => next.app.text.endsWith(' plays'));
    await new Promise((resolve) => { setTimeout(resolve, 100); });
    assert.deepEqual(old.app, { text: 'GET /playback/pcm?old', closed: false });

    relay.releaseRequests();
    await until(() => old.app.closed);
    assert.equal(old.app.text, 'GET /playback/pcm?oldgoodbye');
    assert.equal(next.app.closed, false);
    next.socket.destroy();
  } finally {
    relay.close();
    await new Promise((resolve) => { app.close(resolve); });
  }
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
