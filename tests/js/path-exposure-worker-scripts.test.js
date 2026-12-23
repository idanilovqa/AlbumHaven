import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import test from 'node:test';

import { observePathExposure, observeStreamedBodies, observeWorkerBlobScripts } from '../e2e/helpers/pathExposureEvidence.js';

const RELAY = 'blob:http://127.0.0.1:1/relay';

/**
 * A DevTools session with one worker that parsed `scripts` ({ url: source }); `failEnable` refuses its debugger.
 * `lostSessions` names worker sessions that end before their script is read; attaching the worker again opens
 * the next session (`w2`, ...) unless `failAttach`.
 */
function fakeSession(scripts, { failEnable = false, lostSessions = [], failAttach = false } = {}) {
  const session = new EventEmitter();
  session.sent = [];
  let sessions = 1;
  const attach = (sessionId) => setImmediate(() => session.emit('Target.attachedToTarget', {
    sessionId, targetInfo: { type: 'worker', url: RELAY, targetId: 'relay-target' },
  }));
  const reply = (sessionId, message) => setImmediate(() => session.emit('Target.receivedMessageFromTarget', {
    sessionId, message: JSON.stringify(message),
  }));
  session.send = async (method, params) => {
    session.sent.push(method === 'Target.sendMessageToTarget' ? JSON.parse(params.message).method : method);
    if (method === 'Target.setAutoAttach') {
      attach('w1');
      return {};
    }
    if (method === 'Target.attachToTarget') {
      assert.equal(params.targetId, 'relay-target');
      if (failAttach) throw new Error('No target with given id found');
      const sessionId = `w${++sessions}`;
      attach(sessionId);
      return { sessionId };
    }
    const { sessionId } = params;
    const { id, method: inner, params: innerParams } = JSON.parse(params.message);
    if (inner === 'Debugger.enable') {
      if (failEnable) return reply(sessionId, { id, error: { message: 'refused' } });
      reply(sessionId, { id, result: {} });
      Object.keys(scripts).forEach((url, index) => reply(sessionId, {
        method: 'Debugger.scriptParsed', params: { url, scriptId: String(index) },
      }));
      return {};
    }
    if (inner === 'Debugger.getScriptSource') {
      if (lostSessions.includes(sessionId)) throw new Error('Protocol error (Target.sendMessageToTarget): No session with given id');
      return reply(sessionId, { id, result: { scriptSource: Object.values(scripts)[Number(innerParams.scriptId)] } });
    }
    throw new Error(`unexpected ${inner}`);
  };
  return session;
}

test("a worker's revoked blob: script is read from the source its debugger parsed", async () => {
  const session = fakeSession({ [RELAY]: 'self.onmessage = () => {};', 'http://127.0.0.1:1/static/x.js': 'x' });
  const scripts = await observeWorkerBlobScripts(session, { waitMs: 1000 });

  assert.equal(await scripts.read(RELAY), 'self.onmessage = () => {};');
  assert.deepEqual(session.sent, ['Target.setAutoAttach', 'Debugger.enable', 'Debugger.getScriptSource'],
    'the worker is never paused or changed: it is only asked for what it parsed');
  scripts.stop();
});

test('a blob: script no worker parsed, or a worker whose debugger refused, stays unread with the reason', async () => {
  const unparsed = await observeWorkerBlobScripts(fakeSession({}), { waitMs: 50 });
  await assert.rejects(unparsed.read(RELAY), /no worker parsed this blob: script/);

  const refused = await observeWorkerBlobScripts(fakeSession({ [RELAY]: 'x' }, { failEnable: true }), { waitMs: 50 });
  await assert.rejects(refused.read(RELAY), /Debugger\.enable failed: refused/);
});

test("a worker whose session ended before its blob: script was read is attached again and read there", async () => {
  const session = fakeSession({ [RELAY]: 'self.onmessage = () => {};' }, { lostSessions: ['w1'] });
  const scripts = await observeWorkerBlobScripts(session, { waitMs: 1000 });

  assert.equal(await scripts.read(RELAY), 'self.onmessage = () => {};');
  assert.deepEqual(session.sent, ['Target.setAutoAttach', 'Debugger.enable', 'Debugger.getScriptSource',
    'Target.attachToTarget', 'Debugger.enable', 'Debugger.getScriptSource']);
  scripts.stop();
});

test('a blob: script whose worker cannot be attached again, or is lost twice, stays unread with both reasons', async () => {
  const gone = await observeWorkerBlobScripts(fakeSession({ [RELAY]: 'x' }, { lostSessions: ['w1'], failAttach: true }),
    { waitMs: 1000 });
  await assert.rejects(gone.read(RELAY),
    /No session with given id; attaching the worker again failed: No target with given id found/);

  const twice = fakeSession({ [RELAY]: 'x' }, { lostSessions: ['w1', 'w2', 'w3'] });
  const lost = await observeWorkerBlobScripts(twice, { waitMs: 1000 });
  await assert.rejects(lost.read(RELAY), /No session with given id/);
  assert.equal(twice.sent.filter((method) => method === 'Target.attachToTarget').length, 1, 'attached again only once');
});

// A page whose responses are given as { url, contentType, resourceType }; `bodyCalls` lists each body read.
function fakePage(origin) {
  const page = new EventEmitter();
  const session = new EventEmitter();
  session.send = async () => ({});
  session.detach = async () => {};
  page.bodyCalls = [];
  page.context = () => ({ newCDPSession: async () => session });
  page.session = session;
  page.respond = ({ url, contentType, resourceType = 'fetch', body = '{}' }) => page.emit('response', {
    url: () => `${origin}${url}`,
    headers: () => ({ 'content-type': contentType }),
    status: () => 200,
    request: () => ({ method: () => 'GET', resourceType: () => resourceType }),
    body: () => {
      page.bodyCalls.push(url);
      return Promise.resolve(Buffer.from(body, 'utf8'));
    },
  });
  return page;
}

test('a live event stream is never read as a body: its messages are scanned as they arrive (FTC-PATH-VIS-002)', async () => {
  const origin = 'http://127.0.0.1:1';
  const page = fakePage(origin);
  const exposure = await observePathExposure(page, { origin, markers: [] });
  page.respond({ url: '/view-data', contentType: 'application/json' });
  // An EventSource is known by its request type whatever its response says it is.
  page.respond({ url: '/api/live/library-events?since=6', contentType: 'text/plain', resourceType: 'eventsource' });
  page.respond({ url: '/api/live/library-events?since=7', contentType: 'text/event-stream; charset=utf-8' });
  page.session.emit('Network.requestWillBeSent', { requestId: '1', request: { url: `${origin}/api/live/library-events?since=6` } });
  page.session.emit('Network.eventSourceMessageReceived', { requestId: '1', data: '{"revision":7}' });

  const received = await exposure.stop();
  assert.deepEqual(page.bodyCalls, ['/view-data']);
  assert.deepEqual(received.filter((entry) => entry.readError), []);
  assert.deepEqual(exposure.carrying('revision'), ['/api/live/library-events']);
});

test('a blob: script run by several workers is read from any of them when the first is freed before its read', async () => {
  // The audio decoders start a worker per stream from one cached blob: URL and free it when the stream ends.
  const DECODER = 'blob:http://127.0.0.1:1/decoder';
  const session = new EventEmitter();
  const reply = (sessionId, message) => setImmediate(() => session.emit('Target.receivedMessageFromTarget', {
    sessionId, message: JSON.stringify(message),
  }));
  session.send = async (method, params) => {
    if (method === 'Target.setAutoAttach') {
      ['freed', 'running'].forEach((sessionId) => setImmediate(() => session.emit('Target.attachedToTarget', {
        sessionId, targetInfo: { type: 'worker', url: DECODER, targetId: `${sessionId}-target` },
      })));
      return {};
    }
    if (method === 'Target.attachToTarget') throw new Error('No target with given id found');
    const { sessionId } = params;
    const { id, method: inner } = JSON.parse(params.message);
    if (inner === 'Debugger.enable') {
      reply(sessionId, { id, result: {} });
      reply(sessionId, { method: 'Debugger.scriptParsed', params: { url: DECODER, scriptId: '1' } });
      return {};
    }
    if (sessionId === 'freed') throw new Error('Protocol error (Target.sendMessageToTarget): No session with given id');
    return reply(sessionId, { id, result: { scriptSource: 'decode();' } });
  };
  const scripts = await observeWorkerBlobScripts(session, { waitMs: 1000 });

  assert.equal(await scripts.read(DECODER), 'decode();');
  assert.equal(await scripts.read(DECODER), 'decode();', 'every response for that URL is the same body');
  scripts.stop();
});

const ORIGIN = 'http://127.0.0.1:1';
const WAVEFORM = `${ORIGIN}/playback/waveform?progressive=1`;
const WITH_PATH = '{"peaks":[1]}\n{"source":"X:/Music/Artist/song.mp3"}\n';

/** A DevTools session that streams one answer; `play` sends its events, `buffered` is what Chrome already had. */
async function streamedAnswer({ buffered = '', refuse = false, whole = null, markers = [], waitMs = 200, play }) {
  const session = new EventEmitter();
  session.asked = [];
  session.send = async (method) => {
    session.asked.push(method);
    if (method === 'Network.streamResourceContent') {
      if (refuse) throw new Error('already finished loading');
      return { bufferedData: Buffer.from(buffered).toString('base64') };
    }
    if (whole === null) throw new Error('No data found for resource with given identifier');
    return { body: whole, base64Encoded: false };
  };
  const received = [];
  const bodies = new Map();
  const streams = observeStreamedBodies(session, {
    origin: ORIGIN, markers, requests: new Map([['1', { url: WAVEFORM, method: 'GET' }]]), record: (entry) => received.push(entry), waitMs,
  });
  session.emit('Network.responseReceived', { requestId: '1', response: { url: WAVEFORM, status: 200, mimeType: 'application/x-ndjson' } });
  play({
    // `had`: a piece Chrome counted before the stream was asked for; its data comes with the buffered part.
    had: (text) => session.emit('Network.dataReceived', { requestId: '1', dataLength: Buffer.byteLength(text) }),
    piece: (bytes) => session.emit('Network.dataReceived', { requestId: '1', dataLength: bytes.length, data: Buffer.from(bytes).toString('base64') }),
    finish: () => session.emit('Network.loadingFinished', { requestId: '1' }),
    fail: () => session.emit('Network.loadingFailed', { requestId: '1', errorText: 'net::ERR_ABORTED', canceled: true }),
  });
  await streams.stop(bodies);
  return { entry: received[0], text: [...bodies.values()][0], asked: session.asked };
}

test('a streamed answer is scanned from its pieces as they arrive, a path split between two of them included (FTC-PATH-VIS-002)', async () => {
  const bytes = Buffer.from(WITH_PATH);
  const { entry, text, asked } = await streamedAnswer({
    buffered: bytes.subarray(0, 5),
    play: ({ had, piece, finish }) => { had(bytes.subarray(0, 5)); piece(bytes.subarray(5, 32)); piece(bytes.subarray(32)); finish(); },
  });
  assert.equal(text, WITH_PATH);
  assert.equal(entry.readError, undefined);
  assert.deepEqual(entry.findings, [{ kind: 'path-value', field: '$.source' }]);
  assert.deepEqual(asked, ['Network.streamResourceContent'], 'its body is never asked for afterwards');
});

test('a streamed answer whose bytes are not all recorded, or that cannot be read at all, stays unread with the reason', async () => {
  const missing = await streamedAnswer({ play: ({ had, piece, finish }) => { had('{"peaks":[1]}\n'); piece('{}\n'); finish(); } });
  assert.match(missing.entry.readError, /3 bytes of the streamed answer were recorded, but the page received 17/);
  assert.equal(missing.entry.findings, undefined);

  const refused = await streamedAnswer({ refuse: true, play: ({ had, finish }) => { had('{}\n'); finish(); } });
  assert.match(refused.entry.readError, /streamResourceContent: already finished loading; Network\.getResponseBody: No data found/);

  const open = await streamedAnswer({ waitMs: 20, play: ({ piece }) => piece('{}\n') });
  assert.match(open.entry.readError, /still open 20 ms after the recording stopped/);
});

test('a streamed answer that ended before it could be streamed is read whole', async () => {
  const { entry } = await streamedAnswer({ refuse: true, whole: WITH_PATH, play: ({ had, finish }) => { had(WITH_PATH); finish(); } });
  assert.deepEqual(entry.findings, [{ kind: 'path-value', field: '$.source' }]);
});

test('a streamed answer the page ended inside a line is scanned as far as it arrived', async () => {
  const clean = await streamedAnswer({ play: ({ piece, fail }) => { piece('{"peaks":[1]}\n{"pea'); fail(); } });
  assert.deepEqual([clean.entry.readError, clean.entry.findings], [undefined, []]);
  const leak = await streamedAnswer({ markers: ['artist/song'], play: ({ piece, fail }) => { piece('{"a":1}\n{"source":"X:/Music/Artist/so'); fail(); } });
  assert.deepEqual(leak.entry.findings, [{ kind: 'path-value', field: '$ (cut line)' }]);
});

test('a streamed answer the DevTools session never recorded fails the evidence instead of passing unseen', async () => {
  const page = fakePage(ORIGIN);
  const exposure = await observePathExposure(page, { origin: ORIGIN, markers: [] });
  page.respond({ url: '/playback/waveform', contentType: 'application/x-ndjson' });
  const [entry] = await exposure.stop();
  assert.deepEqual(page.bodyCalls, []);
  assert.match(entry.readError, /did not record this streamed answer/);
});
