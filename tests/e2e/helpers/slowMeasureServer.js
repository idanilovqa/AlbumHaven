// What the app was doing while a slow measure ran, for the line interactionDisturbance.js writes: its slowest request,
// its slow waits for a database connection, and the connections it opened. All of it is read after the case, from the
// runner's copy of the app's log and from the database's own list of connections; while a measure runs nothing is asked.
import { execFile } from 'node:child_process';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import { promisify } from 'node:util';

import { assertIsolatedE2EDatabase } from './managedAppLifecycle.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');

const MOST_LOG_BYTES = 8 * 1024 * 1024;
// A connection opened this long before the stretch can still be at its first reads in it.
const OPENED_BEFORE_MS = 1000;
const MOST_NAMED = 5;
const round = (value) => Math.round(value * 10) / 10;

// The app's role sees when its own connections began. One closed since then is no longer listed; the app keeps an idle
// one for two minutes.
const CONNECTION_STARTS = `
import json, os
import psycopg
with psycopg.connect(os.environ["ALBUM_HAVEN_FAKE_E2E_DATABASE_URL"], connect_timeout=5) as connection:
    rows = connection.execute(
        "select extract(epoch from backend_start)::double precision * 1000 from pg_stat_activity"
        " where datname = current_database() and usename = current_user and pid <> pg_backend_pid()"
        " and backend_type = 'client backend' order by backend_start").fetchall()
print(json.dumps([row[0] for row in rows]))
`;

async function readConnectionStarts() {
  assertIsolatedE2EDatabase(process.env.ALBUM_HAVEN_FAKE_E2E_DATABASE_URL);
  const { stdout } = await promisify(execFile)(
    resolvePlaywrightPython(process.env), ['-c', CONNECTION_STARTS], { encoding: 'utf8', timeout: 15000, windowsHide: true },
  );
  return JSON.parse(stdout);
}

function readEnd(file) {
  const handle = fs.openSync(file, 'r');
  try {
    const { size } = fs.fstatSync(handle);
    const end = Buffer.alloc(Math.min(size, MOST_LOG_BYTES));
    fs.readSync(handle, end, 0, end.length, size - end.length);
    return end.toString('utf8');
  } finally {
    fs.closeSync(handle);
  }
}

// Null where the runner keeps no copy of the log. What cannot be read is named by its error's code alone: a message
// can carry a path or the database's address.
export async function readServerRecord({
  logPath = process.env.ALBUM_HAVEN_SCAN_APP_LOG_PATH, readConnections = readConnectionStarts,
} = {}) {
  if (!logPath) return null;
  const record = { log: null, connections: null };
  try {
    record.log = readEnd(logPath);
  } catch (error) {
    record.logUnavailable = error?.code || error?.name;
  }
  try {
    record.connections = await readConnections();
  } catch (error) {
    record.connectionsUnavailable = error?.code || error?.name;
  }
  return record;
}

// The log's lines with their times since 1970. The app stamps them in the machine's own time zone, which is the test's.
function* linesOf(log) {
  for (const [, year, month, day, hour, minute, second, ms, text] of log.matchAll(
    /^(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d),(\d{3}) \[\w+\] (.*)$/gmu,
  )) yield { at: new Date(year, month - 1, day, hour, minute, second, ms).getTime(), text };
}

// A whole request the app logs as it ends, by the log's own words, never with what was asked for.
function requestOf({ at, text }) {
  const what = /\b((?:View data|Index) request completed|Loose Tracks response prepared)\b/u.exec(text)?.[1];
  const serverMs = Number(/"elapsed_ms": ([\d.]+)/u.exec(text)?.[1]);
  return what && Number.isFinite(serverMs) ? { what, serverMs, beganAt: at - serverMs, endedAt: at } : null;
}

function slowLeaseOf({ at, text }) {
  const [, workload, waited] = /\bSlow Postgres lease workload=([\w-]+) wait_ms=(\d+)/u.exec(text) || [];
  return workload ? { workload, waitMs: Number(waited), beganAt: at - Number(waited), endedAt: at } : null;
}

// The record's part for one stretch, in milliseconds since 1970. Each connection is placed against the start of the
// slowest request: one opened before that request began was not opened because the request was slow.
export function serverDuring(record, { fromMs, toMs }) {
  const { log, logUnavailable, connections, connectionsUnavailable } = record;
  const inStretch = (each) => each && each.beganAt < toMs && each.endedAt > fromMs;
  const lines = log === null ? [] : [...linesOf(log)];
  const slowest = lines.map(requestOf).filter(inStretch).reduce((best, each) => (best && best.serverMs >= each.serverMs ? best : each), null);
  return {
    ...(log === null ? { logUnavailable } : {
      slowestRequest: slowest && { what: slowest.what, serverMs: round(slowest.serverMs), beganAfterStartMs: round(slowest.beganAt - fromMs) },
      slowLeases: lines.map(slowLeaseOf).filter(inStretch).slice(0, MOST_NAMED)
        .map(({ workload, waitMs, endedAt }) => ({ workload, waitMs, endedAfterStartMs: round(endedAt - fromMs) })),
    }),
    ...(connections === null ? { connectionsUnavailable } : {
      connectionsOpened: connections.filter((at) => at >= fromMs - OPENED_BEFORE_MS && at <= toMs).slice(0, MOST_NAMED).map((at) => ({
        afterStartMs: round(at - fromMs),
        ...(slowest ? { afterSlowestRequestBeganMs: round(at - slowest.beganAt) } : {}),
      })),
    }),
  };
}
