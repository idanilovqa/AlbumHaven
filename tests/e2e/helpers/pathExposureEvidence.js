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
  const eventStreamUrls = new Map();
  const onRequestWillBeSent = ({ requestId, request }) => { eventStreamUrls.set(requestId, request.url); };
  const onEventSourceMessage = ({ requestId, data }) => {
    const url = eventStreamUrls.get(requestId);
    if (!url || new URL(url).origin !== origin) return;
    const payload = String(data ?? '');
    const entry = { source: 'event-stream', url, findings: findPathExposures(payload, 'application/json', markers) };
    bodies.set(entry, payload);
    received.push(entry);
  };
  session.on('Network.requestWillBeSent', onRequestWillBeSent);
  session.on('Network.eventSourceMessageReceived', onEventSourceMessage);
  await session.send('Network.enable');
  const onResponse = (response) => {
    if (new URL(response.url()).origin !== origin) return;
    const contentType = String(response.headers()['content-type'] || '');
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
