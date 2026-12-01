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

/**
 * Records every same-origin response body and WebSocket text frame the page receives until `stop`.
 * `carrying(text)` names the scanned bodies that held `text`, so a scenario can prove what it read was scanned.
 */
export function observePathExposure(page, { origin, markers }) {
  const pending = [];
  const received = [];
  const bodies = new Map();
  const onResponse = (response) => {
    const url = new URL(response.url());
    // A blob: URL keeps its page's origin, but the page made it from what it had already received (the
    // player's worklet source in its own script), and Playwright cannot read its body: nothing the server sent.
    if (url.protocol === 'blob:' || url.origin !== origin) return;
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
    pending.push(response.body().then(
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
