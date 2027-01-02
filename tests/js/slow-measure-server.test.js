'use strict';
// What the app's log and its database connections say of the time a slow measure took: read after the
// case, the log once its start has ended.
const assert = require('node:assert/strict');
const test = require('node:test');

const { slowMeasuresInAppLog } = require('../../scripts/ci/slow-measure-app-log.cjs');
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

const measured = (entry) => `[slow-measure] ${JSON.stringify({ metricId: 'a.b', startedAt: began, lookedOverMs: 911, ...entry })}\n`;

test('a stretch gets its slowest request, its slow leases, and each connection placed against that request\'s start', () => {
  const found = {
    metricId: 'a.b',
    slowestRequest: { what: 'View data request completed', serverMs: 129.5, beganAfterStartMs: 122.5 },
    slowLeases: [{ workload: 'browse', waitMs: 612, endedAfterStartMs: 300 }],
  };
  assert.deepEqual(slowMeasuresInAppLog(measured({ connectionsOpened: [-300, 180] }) + LOG), [
    { ...found, connectionsAfterSlowestRequestBeganMs: [-422.5, 57.5] },
  ]);
  // Where Playwright starts the app, its lines carry a name first; the two streams come one after the other.
  assert.deepEqual(slowMeasuresInAppLog(LOG.replace(/^(?=\d)/gmu, '[WebServer] ') + measured({})), [found]);
  // A stretch in which the app finished nothing says so, and no searched name is ever in an entry.
  assert.deepEqual(slowMeasuresInAppLog(measured({ startedAt: began + 1000, lookedOverMs: 100, connectionsOpened: [5] }) + LOG), [
    { metricId: 'a.b', slowestRequest: null, slowLeases: [] },
  ]);
  assert.doesNotMatch(JSON.stringify(slowMeasuresInAppLog(measured({}) + LOG)), /searched|borrower|view-data/u);
});

test('output without a slow measure, with one whose stretch is unknown, or with a cut line gives no entry', () => {
  assert.deepEqual(slowMeasuresInAppLog(LOG), []);
  assert.deepEqual(slowMeasuresInAppLog(`[slow-measure] {"metricId":"a.b","placedBy":null}\n[slow-measure] {"metricId":}\n${LOG}`), []);
});

test('without an isolated database nothing is asked, and a failed read names no address', async () => {
  const { connectionsAround, readConnectionStarts } = await import('../e2e/helpers/slowMeasureServer.js');
  const stretch = { startedAt: began, lastedMs: 911 };
  const none = await readConnectionStarts({ databaseUrl: '', ask: () => assert.fail('asked') });
  assert.deepEqual(connectionsAround(none, stretch), {});
  const refused = async () => { throw Object.assign(new Error('Command failed: postgresql://someone@127.0.0.1/db'), { code: 1 }); };
  assert.deepEqual(connectionsAround(await readConnectionStarts({ databaseUrl: 'x', ask: refused }), stretch), { connectionsUnavailable: 1 });
  const read = await readConnectionStarts({ databaseUrl: 'x', ask: async () => [began - 9000, began - 300, began + 180, began + 912] });
  assert.deepEqual(connectionsAround(read, stretch), { connectionsOpened: [-300, 180] });
  const anew = await readConnectionStarts({ databaseUrl: 'x', ask: async () => [began + 15000, began + 15400] });
  assert.deepEqual(connectionsAround(anew, stretch), { connectionsUnavailable: 'restarted' });
});

test('the line carries when its stretch began and the connections around it, asked only when a measure was slow', async () => {
  const { noteTimingCheckpoint, resetClockDisturbances, writeSlowMeasures } = await import('../e2e/helpers/interactionDisturbance.js');
  resetClockDisturbances();
  let reads = 0;
  const readConnections = async () => { reads += 1; return { starts: [Date.now() - 100] }; };
  const page = { evaluate: async () => ({ now: 1e6, longTasks: [] }) };
  noteTimingCheckpoint('open', 200);
  const row = { metricId: 'a.b', key: 'open', actual: 200, hardCeiling: 900, units: 'ms' };
  assert.deepEqual(await writeSlowMeasures(page, [{ ...row, targetMaximum: 300 }], () => {}, readConnections), []);
  assert.equal(reads, 0);
  const written = [];
  const [entry] = await writeSlowMeasures(page, [{ ...row, targetMaximum: 100 }], (line) => written.push(line), readConnections);
  assert.equal(reads, 1);
  assert.ok(Math.abs(Date.now() - 200 - entry.startedAt) < 60, JSON.stringify(entry));
  assert.ok(Math.abs(entry.connectionsOpened[0] - 100) < 60, JSON.stringify(entry));
  // The runner's reader takes the line as it is written.
  assert.equal(slowMeasuresInAppLog(written.join('\n')).length, 1);
  resetClockDisturbances();
});
