'use strict';
// What the app's log and its database connections say of the time a slow measure took: read after the case only.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const helper = import('../e2e/helpers/slowMeasureServer.js');
// The app stamps its log in the machine's own time zone.
const began = new Date(2027, 0, 1, 1, 36, 54, 500).getTime();
const stamp = (afterMs) => {
  const at = new Date(began + afterMs);
  const two = (value) => String(value).padStart(2, '0');
  return `${at.getFullYear()}-${two(at.getMonth() + 1)}-${two(at.getDate())} ${two(at.getHours())}:${two(at.getMinutes())}:${two(at.getSeconds())},${String(at.getMilliseconds()).padStart(3, '0')}`;
};
const LOG = [
  `${stamp(-400)} [INFO] music_app: {"action": "Index request completed", "album_count": 9, "elapsed_ms": 90.0, "query": ""}`,
  `${stamp(239)} [INFO] music_app.routes.api_read_asgi_routes: Loose Tracks response prepared {"elapsed_ms": 114.54, "phase_ms": {"build": 113.42}, "body_bytes": 2150}`,
  `${stamp(243)} [INFO] music_app.services.library_browse_postgres: Search payload preparation completed {"album_count": 13, "elapsed_ms": 912.4}`,
  `${stamp(252)} [INFO] music_app: {"action": "View data request completed", "album_count": 13, "elapsed_ms": 129.46, "query": "a searched name"}`,
  `${stamp(300)} [WARNING] music_app.services.postgres_connections: Slow Postgres lease workload=browse wait_ms=612 borrower=GET /view-data pool_size=3 pool_max=8 waiting=0 not_logged_since_last=0 held_by=[]`,
  `${stamp(5000)} [INFO] music_app: {"action": "View data request completed", "elapsed_ms": 900.5, "query": ""}`,
  '',
].join('\r\n');

test('a stretch gets its slowest request, its slow leases, and each connection placed against that request\'s start', async () => {
  const { serverDuring } = await helper;
  const stretch = { fromMs: began, toMs: began + 911 };
  assert.deepEqual(serverDuring({ log: LOG, connections: [began - 9000, began + 180, began + 400] }, stretch), {
    slowestRequest: { what: 'View data request completed', serverMs: 129.5, beganAfterStartMs: 122.5 },
    slowLeases: [{ workload: 'browse', waitMs: 612, endedAfterStartMs: 300 }],
    connectionsOpened: [
      { afterStartMs: 180, afterSlowestRequestBeganMs: 57.5 }, { afterStartMs: 400, afterSlowestRequestBeganMs: 277.5 },
    ],
  });
  // One opened shortly before the stretch is named too, and stands before the request.
  assert.deepEqual(serverDuring({ log: LOG, connections: [began - 300] }, stretch).connectionsOpened, [
    { afterStartMs: -300, afterSlowestRequestBeganMs: -422.5 },
  ]);
  // A stretch in which the app finished nothing says so, and no searched name is ever in the record.
  assert.deepEqual(serverDuring({ log: LOG, connections: [] }, { fromMs: began + 1000, toMs: began + 1100 }), {
    slowestRequest: null, slowLeases: [], connectionsOpened: [],
  });
  assert.doesNotMatch(JSON.stringify(serverDuring({ log: LOG, connections: [] }, stretch)), /searched/u);
});

test('without the runner\'s copy of the log nothing is asked, and a failed read names no address', async (t) => {
  const { readServerRecord, serverDuring } = await helper;
  assert.equal(await readServerRecord({ logPath: '', readConnections: () => assert.fail('asked') }), null);
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'slow-measure-'));
  t.after(() => fs.rmSync(folder, { recursive: true }));
  const logPath = path.join(folder, 'app.log');
  const refused = async () => { throw Object.assign(new Error('Command failed: postgresql://someone:secret@127.0.0.1/db'), { code: 1 }); };
  assert.deepEqual(await readServerRecord({ logPath, readConnections: refused }), {
    log: null, logUnavailable: 'ENOENT', connections: null, connectionsUnavailable: 1,
  });
  fs.writeFileSync(logPath, LOG);
  const record = await readServerRecord({ logPath, readConnections: async () => [began + 180] });
  assert.equal(record.log, LOG);
  assert.equal(serverDuring(record, { fromMs: began, toMs: began + 911 }).connectionsOpened.length, 1);
  assert.deepEqual(serverDuring({ log: null, logUnavailable: 'ENOENT', connections: null, connectionsUnavailable: 1 }, { fromMs: 0, toMs: 1 }), {
    logUnavailable: 'ENOENT', connectionsUnavailable: 1,
  });
});

test('the line carries the server\'s part, read after the case and only when a measure was slow', async () => {
  const { noteTimingCheckpoint, resetClockDisturbances, writeSlowMeasures } = await import('../e2e/helpers/interactionDisturbance.js');
  resetClockDisturbances();
  let reads = 0;
  const readServer = async () => { reads += 1; return { log: '', connections: [Date.now() - 100] }; };
  const page = { evaluate: async () => ({ now: 1e6, longTasks: [] }) };
  noteTimingCheckpoint('open', 200);
  const row = { metricId: 'a.b', key: 'open', actual: 200, hardCeiling: 900, units: 'ms' };
  assert.deepEqual(await writeSlowMeasures(page, [{ ...row, targetMaximum: 300 }], () => {}, readServer), []);
  assert.equal(reads, 0);
  const [entry] = await writeSlowMeasures(page, [{ ...row, targetMaximum: 100 }], () => {}, readServer);
  assert.equal(reads, 1);
  assert.equal(entry.slowestRequest, null);
  assert.equal(entry.connectionsOpened.length, 1);
  assert.ok(Math.abs(entry.connectionsOpened[0].afterStartMs - 100) < 60, JSON.stringify(entry));
  resetClockDisturbances();
});
