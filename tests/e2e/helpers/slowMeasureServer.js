// The database connections the app opened around a slow measure, for the line interactionDisturbance.js writes. The app
// does not log them, so the database is asked for its own list, after the case only; while a measure runs nothing is asked.
import { execFile } from 'node:child_process';
import { createRequire } from 'node:module';
import { promisify } from 'node:util';

import { assertIsolatedE2EDatabase } from './managedAppLifecycle.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');

// A connection opened this long before the stretch can still be at its first reads in it.
const OPENED_BEFORE_MS = 1000;
const MOST_NAMED = 5;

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

async function askTheDatabase() {
  assertIsolatedE2EDatabase(process.env.ALBUM_HAVEN_FAKE_E2E_DATABASE_URL);
  const { stdout } = await promisify(execFile)(
    resolvePlaywrightPython(process.env), ['-c', CONNECTION_STARTS], { encoding: 'utf8', timeout: 15000, windowsHide: true },
  );
  return JSON.parse(stdout);
}

// When the app's connections began, in milliseconds since 1970; null where the case has no isolated database. A failed
// read is named by its error's code alone: a message can carry a path or the database's address.
export async function readConnectionStarts({
  databaseUrl = process.env.ALBUM_HAVEN_FAKE_E2E_DATABASE_URL, ask = askTheDatabase,
} = {}) {
  if (!databaseUrl) return null;
  try {
    return { starts: await ask() };
  } catch (error) {
    return { unavailable: error?.code || error?.name };
  }
}

// The entry's part for a stretch that began at [startedAt] (since 1970): each connection's time after that start.
export function connectionsAround(read, { startedAt, lastedMs }) {
  if (!read) return {};
  if (!read.starts) return { connectionsUnavailable: read.unavailable };
  // All younger than the stretch: the app was started anew since, and those of its time are gone.
  if (read.starts.length && read.starts.every((at) => at > startedAt + lastedMs)) return { connectionsUnavailable: 'restarted' };
  return {
    connectionsOpened: read.starts.filter((at) => at >= startedAt - OPENED_BEFORE_MS && at <= startedAt + lastedMs)
      .slice(0, MOST_NAMED).map((at) => Math.round((at - startedAt) * 10) / 10),
  };
}
