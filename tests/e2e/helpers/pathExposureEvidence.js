// Read-only evidence that a library path reached a browser: every same-origin response body and WebSocket text
// frame the page receives is recorded and scanned. Nothing here changes a request or the page.

// The application's own definition of path fields and path values (music_app/services/app_copy.py).
const PATH_FIELDS = new Set([
  'path', 'paths', 'track_path', 'trackPath', 'track_paths', 'file_paths', 'problematic_track_paths',
  'open_directory_paths', 'display_path', 'folder', 'folder_path', 'source_path', 'file_private_path',
  'scan_current_path',
]);
const PATH_VALUE = new RegExp(
  String.raw`^(?:[A-Za-z]:/(?!/)`
  + String.raw`|/(?:home|mnt|media|Users|Volumes|srv|data|music|var|opt|tmp|run|net|nas|share|storage|library)/[^/?#\s]+/)`
  + String.raw`|[?&](?:track_)?path=[^&]`
  + String.raw`|(?:^|[\s("'=])(?:[A-Za-z]:\\|\\\\[\w.$-]+\\)`,
);
// An answer read line by line while it arrives; Chrome may drop its body before anyone can ask for it whole.
const STREAMED_TYPE = /ndjson/iu;
const TEXT_TYPE = /json|javascript|ecmascript|html|xml|svg|css|^text\//iu;

function namesPath(text) {
  return (text.includes('/') || text.includes('\\') || text.includes('path=')) && PATH_VALUE.test(text);
}

/**
 * Every spelling of a library location a body can carry: as written, with either separator, escaped in JSON
 * and encoded in an address. `locations` are absolute roots and library-relative folders (with a separator
 * after them, so a bare artist name that equals a folder name is not a path).
 */
export function pathMarkers(locations) {
  const markers = new Set();
  for (const location of locations) {
    const text = String(location || '');
    if (!text) continue;
    for (const spelling of new Set([text, text.replaceAll('\\', '/'), text.replaceAll('/', '\\')])) {
      for (const form of [spelling, JSON.stringify(spelling).slice(1, -1), encodeURIComponent(spelling)]) {
        markers.add(form.toLowerCase());
      }
    }
  }
  return [...markers];
}

function scanJson(value, pointer, findings) {
  if (Array.isArray(value)) {
    value.forEach((item) => scanJson(item, `${pointer}[]`, findings));
    return;
  }
  if (!value || typeof value !== 'object') return;
  for (const [key, item] of Object.entries(value)) {
    const where = `${pointer}.${key}`;
    const values = Array.isArray(item) ? item.filter((entry) => typeof entry === 'string') : [item];
    for (const text of values) {
      if (typeof text !== 'string' || !text) continue;
      if ((PATH_FIELDS.has(key) && (text.includes('/') || text.includes('\\'))) || namesPath(text)) {
        findings.push({ kind: 'path-value', field: where });
      }
    }
    if (item && typeof item === 'object') scanJson(item, where, findings);
  }
}

export function findPathExposures(text, contentType, markers) {
  const findings = [];
  const lowered = text.toLowerCase();
  for (const marker of markers) {
    if (lowered.includes(marker)) findings.push({ kind: 'library-location', marker });
  }
  if (/json/iu.test(contentType) || /^[[{]/u.test(text.trim())) {
    // A streamed (NDJSON) body is one JSON document per line.
    const chunks = /ndjson/iu.test(contentType) ? text.split('\n').filter((line) => line.trim()) : [text];
    for (const chunk of chunks) {
      let parsed;
      try {
        parsed = JSON.parse(chunk);
      } catch (error) {
        if (/json/iu.test(contentType)) findings.push({ kind: 'unreadable-json', error: String(error.message) });
      }
      if (parsed !== undefined) scanJson(parsed, '$', findings);
    }
  }
  return findings;
}

// How long a blob: worker script may take to be parsed after its response, before it counts as unread.
const WORKER_SCRIPT_WAIT_MS = 15000;

/**
 * The source of every blob: script a dedicated worker of `page` runs, read through the DevTools protocol: the
 * session attaches to each worker as it starts (without pausing it) and asks its debugger for each blob: script
 * it parsed. Playwright cannot read a blob: response body once the page revoked the URL, as the player does with
 * its silence relay worker right after starting it. Exported for its unit test, which drives a fake session.
 *
 * A worker's DevTools session can end while the worker still runs (run 47097010034: `No session with given id`
 * for the long-lived relay worker), so a failed read attaches to that worker once more by its target id and reads
 * the script from the new session. A worker that is gone cannot be attached again, so its read fails.
 *
 * A blob: URL names one immutable body, and several workers can run it: the audio decoders start a worker per
 * stream from one cached blob: URL and free it when the stream ends, sometimes before its script was read (runs
 * 47634065029, 47580658052). So one worker's source is the text of every response for that URL, and a failed
 * read leaves the URL unread only when no worker that ran it was read before `waitMs` ends.
 */
export async function observeWorkerBlobScripts(session, { waitMs = WORKER_SCRIPT_WAIT_MS } = {}) {
  // url -> { settled: Promise<{ text }>, settle, failures }: the first worker read settles the URL; a failed read
  // is kept, named by `read` when no read succeeds, and never lost as an unhandled rejection.
  const sources = new Map();
  const workerFailures = [];
  const calls = new Map();
  // sessionId -> the worker's target id, and the target ids already attached again once.
  const targets = new Map();
  const reattached = new Set();
  let nextId = 1;
  const sourceFor = (url) => {
    if (!sources.has(url)) {
      let settle;
      const settled = new Promise((resolve) => { settle = resolve; });
      sources.set(url, { settled, settle, failures: [] });
    }
    return sources.get(url);
  };
  const ask = (sessionId, method, params = {}) => new Promise((resolve, reject) => {
    const id = nextId++;
    calls.set(`${sessionId}:${id}`, { resolve, reject });
    session.send('Target.sendMessageToTarget', { sessionId, message: JSON.stringify({ id, method, params }) })
      .then(undefined, reject);
  });
  // Attaches the worker behind `sessionId` once more; its new session's Debugger.enable reports every script it
  // parsed again, and their sources are read from there. Calls `fail` when it was attached again already or the
  // attach fails.
  const attachAgain = (sessionId, error, fail) => {
    const targetId = targets.get(sessionId);
    if (!targetId || reattached.has(targetId)) return fail(error);
    reattached.add(targetId);
    session.send('Target.attachToTarget', { targetId, flatten: false }).then(undefined, (again) => {
      fail(new Error(`${error.message}; attaching the worker again failed: ${again.message}`));
    });
  };
  const onAttached = ({ sessionId, targetInfo }) => {
    if (targetInfo?.type !== 'worker') return;
    targets.set(sessionId, targetInfo.targetId);
    ask(sessionId, 'Debugger.enable').then(undefined, (error) => attachAgain(sessionId, error, (failure) => {
      workerFailures.push(`worker ${targetInfo.url}: Debugger.enable failed: ${failure.message}`);
    }));
  };
  const onMessage = ({ sessionId, message }) => {
    const data = JSON.parse(message);
    const call = data.id === undefined ? null : calls.get(`${sessionId}:${data.id}`);
    if (call) {
      calls.delete(`${sessionId}:${data.id}`);
      if (data.error) call.reject(new Error(data.error.message || 'protocol error'));
      else call.resolve(data.result || {});
      return;
    }
    const url = data.method === 'Debugger.scriptParsed' ? String(data.params?.url || '') : '';
    if (!url.startsWith('blob:')) return;
    const { settle, failures } = sourceFor(url);
    ask(sessionId, 'Debugger.getScriptSource', { scriptId: data.params.scriptId })
      .then(({ scriptSource }) => settle({ text: String(scriptSource) }),
        (error) => attachAgain(sessionId, error, (failure) => failures.push(failure.message)));
  };
  session.on('Target.attachedToTarget', onAttached);
  session.on('Target.receivedMessageFromTarget', onMessage);
  await session.send('Target.setAutoAttach', { autoAttach: true, waitForDebuggerOnStart: false, flatten: false });
  return {
    /** The script's text; rejects when no worker that ran it was read within `waitMs`, naming each failure. */
    async read(url) {
      let timer;
      const { failures } = sourceFor(url);
      const late = new Promise((resolve) => {
        timer = setTimeout(() => resolve({ error: new Error((failures.length ? failures
          : ['no worker parsed this blob: script', ...workerFailures]).join('; ')) }), waitMs);
      });
      const outcome = await Promise.race([sourceFor(url).settled, late]);
      clearTimeout(timer);
      if (outcome.error) throw outcome.error;
      return outcome.text;
    },
    stop() {
      session.off('Target.attachedToTarget', onAttached);
      session.off('Target.receivedMessageFromTarget', onMessage);
    },
  };
}

// How long a streamed answer may stay open once the recording stops, before it counts as unread.
const STREAM_END_WAIT_MS = 15000;

// The findings of a streamed answer that ended inside a line: its whole lines as usual, and the strings of the
// cut line, which is no JSON document any more.
function findCutStreamExposures(text, contentType, markers) {
  const wholeLines = text.slice(0, text.lastIndexOf('\n') + 1);
  const cutLine = text.slice(wholeLines.length);
  const findings = findPathExposures(wholeLines, contentType, markers);
  const lowered = cutLine.toLowerCase();
  for (const marker of markers) if (lowered.includes(marker)) findings.push({ kind: 'library-location', marker });
  for (const [, value] of cutLine.matchAll(/"((?:[^"\\]|\\.)*)/gu)) {
    if (namesPath(value.replaceAll('\\\\', '\\'))) findings.push({ kind: 'path-value', field: '$ (cut line)' });
  }
  return findings;
}

/**
 * Records the body of every same-origin streamed answer (STREAMED_TYPE) as it arrives: Chrome sends what it
 * already received, then each further piece with its data. Asking for such a body once it has ended failed with
 * "No data found" (run 51035660632, GET /playback/waveform). Every byte the page received must be there: a
 * piece without data, a refused stream whose body cannot be read whole either, or a stream still open at the end
 * leaves its entry with a `readError`. A stream the page or the network ended early counts by what arrived.
 */
export function observeStreamedBodies(session, { origin, markers, requests, record, waitMs = STREAM_END_WAIT_MS }) {
  const streams = new Map();
  const onResponseReceived = ({ requestId, response }) => {
    const contentType = String(response.mimeType || '');
    if (!STREAMED_TYPE.test(contentType) || new URL(response.url).origin !== origin) return;
    const entry = {
      source: 'response', method: requests.get(requestId)?.method || '', url: response.url, status: response.status, contentType,
    };
    const stream = { entry, pieces: [], receivedBytes: 0 };
    stream.ended = new Promise((resolve) => { stream.end = resolve; });
    stream.started = session.send('Network.streamResourceContent', { requestId })
      .then(({ bufferedData }) => ({ buffered: Buffer.from(bufferedData || '', 'base64') }), (error) => ({ error }));
    // An answer that ended before its stream could be asked for is read whole, at once.
    stream.whole = Promise.all([stream.started, stream.ended]).then(([{ error }]) => (
      error ? session.send('Network.getResponseBody', { requestId }) : null)).catch((error) => ({ error }));
    streams.set(requestId, stream);
    record(entry);
  };
  const onDataReceived = ({ requestId, dataLength, data }) => {
    const stream = streams.get(requestId);
    if (!stream) return;
    stream.receivedBytes += dataLength;
    if (data) stream.pieces.push(Buffer.from(data, 'base64'));
  };
  const onFinished = ({ requestId }) => streams.get(requestId)?.end({ cut: false });
  const onFailed = ({ requestId }) => streams.get(requestId)?.end({ cut: true });
  session.on('Network.responseReceived', onResponseReceived);
  session.on('Network.dataReceived', onDataReceived);
  session.on('Network.loadingFinished', onFinished);
  session.on('Network.loadingFailed', onFailed);

  const read = async (stream) => {
    let timer;
    const late = new Promise((resolve) => { timer = setTimeout(resolve, waitMs, null); });
    const end = await Promise.race([stream.ended, late]);
    clearTimeout(timer);
    if (!end) throw new Error(`the streamed answer was still open ${waitMs} ms after the recording stopped`);
    const { buffered, error } = await stream.started;
    let body;
    if (error) {
      const whole = await stream.whole;
      if (whole.error) {
        throw new Error(`Network.streamResourceContent: ${error.message}; Network.getResponseBody: ${whole.error.message}`);
      }
      body = Buffer.from(whole.body, whole.base64Encoded ? 'base64' : 'utf8');
    } else {
      body = Buffer.concat([buffered, ...stream.pieces]);
    }
    if (body.length !== stream.receivedBytes) {
      throw new Error(`${body.length} bytes of the streamed answer were recorded, but the page received ${stream.receivedBytes}`);
    }
    return { text: body.toString('utf8'), cut: end.cut };
  };
  return {
    /** Reads every stream's text into its entry; `bodies` gets each text. Answers the entries by address. */
    async stop(bodies) {
      session.off('Network.responseReceived', onResponseReceived);
      await Promise.all([...streams.values()].map(async (stream) => {
        const { entry } = stream;
        try {
          const { text, cut } = await read(stream);
          bodies.set(entry, text);
          entry.findings = (cut ? findCutStreamExposures : findPathExposures)(text, entry.contentType, markers);
        } catch (error) {
          entry.readError = String(error?.message || error);
        }
      }));
      session.off('Network.dataReceived', onDataReceived);
      session.off('Network.loadingFinished', onFinished);
      session.off('Network.loadingFailed', onFailed);
      return [...streams.values()].map(({ entry }) => entry);
    },
  };
}

/**
 * Records every same-origin response body, WebSocket text frame and live event-stream message the page
 * receives until `stop`.
 * `carrying(text)` names the scanned bodies that held `text`, so a scenario can prove what it read was scanned.
 */
export async function observePathExposure(page, { origin, markers }) {
  const session = await page.context().newCDPSession(page);
  const workerScripts = await observeWorkerBlobScripts(session);
  const pending = [];
  const received = [];
  const bodies = new Map();
  // A live event stream never ends, so its body cannot be read whole: each message it delivers is scanned
  // as it arrives, as a WebSocket frame is.
  const requests = new Map();
  const onRequestWillBeSent = ({ requestId, request }) => { requests.set(requestId, { url: request.url, method: request.method }); };
  const onEventSourceMessage = ({ requestId, data }) => {
    const url = requests.get(requestId)?.url;
    if (!url || new URL(url).origin !== origin) return;
    const payload = String(data ?? '');
    const entry = { source: 'event-stream', url, findings: findPathExposures(payload, 'application/json', markers) };
    bodies.set(entry, payload);
    received.push(entry);
  };
  session.on('Network.requestWillBeSent', onRequestWillBeSent);
  session.on('Network.eventSourceMessageReceived', onEventSourceMessage);
  const streamedBodies = observeStreamedBodies(session, { origin, markers, requests, record: (entry) => received.push(entry) });
  // Every streamed answer the page saw, held against those the DevTools session recorded.
  const streamedResponses = [];
  await session.send('Network.enable');
  const onResponse = (response) => {
    if (new URL(response.url()).origin !== origin) return;
    const contentType = String(response.headers()['content-type'] || '');
    if (STREAMED_TYPE.test(contentType)) {
      streamedResponses.push({ source: 'response', method: response.request().method(), url: response.url(), status: response.status(), contentType });
      return;
    }
    const entry = {
      source: 'response',
      method: response.request().method(),
      url: response.url(),
      status: response.status(),
      contentType,
    };
    received.push(entry);
    if (response.status() >= 300 && response.status() < 400) return;
    if (!TEXT_TYPE.test(contentType)) return;
    // An EventSource is known by its request type, and its stream by its content type.
    if (response.request().resourceType() === 'eventsource'
      || contentType.toLowerCase().startsWith('text/event-stream')) return;
    // A blob: URL keeps its page's origin; its text is the source the worker that ran it parsed.
    const body = response.url().startsWith('blob:')
      ? workerScripts.read(response.url()).then((text) => Buffer.from(text, 'utf8'))
      : response.body();
    pending.push(body.then(
      (body) => {
        const text = body.toString('utf8');
        bodies.set(entry, text);
        entry.findings = findPathExposures(text, contentType, markers);
      },
      (error) => { entry.readError = String(error?.message || error); },
    ));
  };
  const onWebSocket = (socket) => {
    if (new URL(socket.url()).host !== new URL(origin).host) return;
    socket.on('framereceived', ({ payload }) => {
      if (typeof payload !== 'string') return;
      const entry = { source: 'websocket', url: socket.url(), findings: findPathExposures(payload, 'application/json', markers) };
      bodies.set(entry, payload);
      received.push(entry);
    });
  };
  page.on('response', onResponse);
  page.on('websocket', onWebSocket);
  return {
    async stop() {
      page.off('response', onResponse);
      page.off('websocket', onWebSocket);
      await Promise.all(pending);
      const recorded = (await streamedBodies.stop(bodies)).map(({ url }) => url);
      for (const entry of streamedResponses) {
        const at = recorded.indexOf(entry.url);
        if (at >= 0) recorded.splice(at, 1);
        else received.push({ ...entry, readError: 'the DevTools session did not record this streamed answer' });
      }
      session.off('Network.requestWillBeSent', onRequestWillBeSent);
      session.off('Network.eventSourceMessageReceived', onEventSourceMessage);
      workerScripts.stop();
      await session.detach();
      return received;
    },
    carrying(text) {
      return [...bodies].filter(([, body]) => body.includes(text)).map(([entry]) => new URL(entry.url).pathname);
    },
  };
}

/** One line per endpoint and field that carried a path, for a readable failure and the leak inventory. */
export function summarizePathExposures(received) {
  const inventory = new Map();
  for (const entry of received) {
    for (const finding of entry.findings || []) {
      const url = new URL(entry.url);
      const where = `${entry.source} ${entry.method || ''} ${url.pathname}`.replace(/\s+/gu, ' ');
      const what = finding.field || finding.marker || finding.error || finding.kind;
      const key = `${where} | ${finding.kind} | ${what}`;
      inventory.set(key, (inventory.get(key) || 0) + 1);
    }
  }
  return [...inventory].map(([key, count]) => `${key} (x${count})`).sort();
}
