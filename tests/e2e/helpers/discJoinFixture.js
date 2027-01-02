import { execFile } from 'node:child_process';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

import { isRetryableStatusProbeError } from '../actions/appBarActions.js';
import { authenticatedPageGet } from './authenticatedPageRequest.js';
import { resolveIsolatedE2ESetupConnection } from './isolatedPostgresConnection.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');
const REPOSITORY_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..');

// Two folders that are the two discs of one release the fixture MusicBrainz lists (isolatedLibraryApp.py,
// MUSICBRAINZ_DISC_JOIN_RELEASES), tagged with the disc in the album title and with nothing else that names it.
const ARTIST = 'Halvard Quince';
const TITLE = 'Slate Harbour Nocturnes';
export const TWO_DISCS = {
  artist: ARTIST,
  title: TITLE,
  release: '0e2e0001-0000-4000-8000-000000000290',
  albums: [
    { artist: ARTIST, album: `${TITLE} (CD 1)`, folder: 'Slate Harbour Early', year: '1998',
      songs: [['Anchor Bell', 20], ['The Tin Meridian', 26], ['Heron Weather', 32]] },
    { artist: ARTIST, album: `${TITLE} (CD 2)`, folder: 'Slate Harbour Late', year: '1998',
      songs: [['Lamp Oil Hymn', 23], ['Farewell to Oster Quay', 29]] },
  ],
};

// One album each of four more artists the fixture MusicBrainz lists: their matching jobs wait behind the join's.
export const BEHIND = [
  ['Ivo Tarnwick', 'Gravel Almanac', [['Ditch Lily', 20], ['Second Hand Moon', 24]]],
  ['Jonna Reefling', 'Kelp and Copper', [['Undertow Letter', 21], ['Low Glass', 25]]],
  ['Kester Valemont', 'The Milk Train', [['Platform Nine Frost', 22], ['Churn', 26]]],
  ['Lumi Strandvik', 'Birch Telegraph', [['White Relay', 23], ['Snowed Under Ada', 27]]],
].map(([artist, album, songs]) => ({ artist, album, songs, year: '1998' }));

const CONNECT = `
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
import psycopg
from music_app.services.musicbrainz_release_identity_postgres import JOB_KIND, enqueue_artists
behind = json.loads(sys.argv[2])
def connect():
    return psycopg.connect(os.environ["ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL"], autocommit=True,
                           row_factory=psycopg.rows.dict_row)
WAITING = """select count(*) as jobs from ops.metadata_enrichment_jobs jobs
             join library.local_artists artists on artists.id = jobs.local_artist_id
             where artists.name = any(%s) and jobs.job_kind = %s and jobs.state in ('queued', 'leased')"""
`;

// Returns once the matcher waits to store its answer, with the four other artists' jobs queued behind it.
const QUEUE_BEHIND = `${CONNECT}
from datetime import datetime, timezone
# A connection that writes the joins and waits for another transaction to end: the matcher, for the held records.
HELD = """select 1 from pg_locks waits join pg_locks writes on writes.pid = waits.pid
          where waits.locktype = 'transactionid' and not waits.granted and writes.granted
            and writes.relation = 'library.album_bonus_joins'::regclass and writes.mode = 'RowExclusiveLock'
            and writes.database = (select oid from pg_database where datname = current_database())"""
with connect() as connection:
    deadline = time.time() + float(sys.argv[3])
    while connection.execute(HELD).fetchone() is None:
        if time.time() > deadline:
            raise RuntimeError("The matcher never came to store a join")
        time.sleep(0.1)
    # An artist MusicBrainz has not been asked about yet has no job of its own to wait with.
    artists = [row["id"] for row in connection.execute("""
        select distinct artists.id from library.local_artists artists
        join library.local_albums albums on albums.artist_id = artists.id where artists.name = any(%s)""", (behind,))]
    enqueue_artists(connection, artists, reason="test_queued_behind", observed_at=datetime.now(timezone.utc))
    print(json.dumps(connection.execute(WAITING, (behind, JOB_KIND)).fetchone()))
`;

// When the join of the release is first seen stored, and first seen applied, by the computer's clock in milliseconds,
// and how many of the jobs behind it are not done by then. Read every few milliseconds, so each is late by one read.
const WATCH = `${CONNECT}
read = """select joins.applied_at is not null as applied from library.album_bonus_joins joins
          where joins.state = 'joined' and joins.release_mbid = %s::uuid"""
seen, deadline = {}, time.time() + float(sys.argv[4])
with connect() as connection:
    if connection.execute(read, (sys.argv[3],)).fetchall():
        raise RuntimeError("The join was decided before it was watched")
    print("WATCHING", flush=True)
    while "applied" not in seen and time.time() < deadline:
        rows = connection.execute(read, (sys.argv[3],)).fetchall()
        now = time.time() * 1000
        if rows:
            seen.setdefault("decided", now)
        if rows and all(row["applied"] for row in rows):
            seen["applied"] = now
            seen["behind"] = connection.execute(WAITING, (behind, JOB_KIND)).fetchone()["jobs"]
        time.sleep(0.005)
if "applied" not in seen:
    raise RuntimeError(f"The join was not applied while it was watched; seen: {seen}")
print(json.dumps(seen))
`;

// Holds the matcher's answer for the two albums: as soon as the scan has stored them, an uncommitted record of each
// is written, so that the matcher, which asks MusicBrainz first, waits with its own answer for just these two. A lock
// on the whole table would hold up the scan as well. It looks until it holds both or is told the scan has ended, and
// then looks once more. Taken back when it is told to release, or when its input closes.
const HOLD = `${CONNECT}
import threading
told = []
def listen():
    for line in sys.stdin:
        told.append(line.strip())
    told.append("release")
threading.Thread(target=listen, daemon=True).start()
artist, wanted = sys.argv[3], int(sys.argv[4])
with connect() as connection:
    connection.execute("begin")
    while True:
        ended = "ended" in told
        held = connection.execute("""
            insert into library.album_bonus_joins (library_id, bonus_album_key, state, reason, bonus_track_ids,
                                                   bonus_signature)
            select albums.library_id, albums.album_key, 'apart', 'uncertain_match', '{}'::bigint[], 'held by a test'
            from library.local_albums albums join library.local_artists artists on artists.id = albums.artist_id
            where artists.name = %s""", (artist,)).rowcount
        if held == wanted:
            break
        if held or ended or "release" in told:
            connection.execute("rollback")
            raise RuntimeError(f"The scan stored {held} of the {wanted} albums of the two folders")
        time.sleep(0.02)
    print("HELD", flush=True)
    while "release" not in told:
        time.sleep(0.02)
    connection.execute("rollback")
`;

// How the scan ended, or null while it runs, by the status the page's scan indicator follows and the rescan itself
// is waited for with.
async function scanEnd(page) {
  let response;
  try {
    response = await authenticatedPageGet(page, '/status');
  } catch (error) {
    if (!isRetryableStatusProbeError(error)) throw error;
    return null;
  }
  if (!response.ok()) throw new Error(`The scan stopped reporting its status: HTTP ${response.status()}.`);
  const status = await response.json();
  if (status.scan_in_progress || status.relations_in_progress || status.roots_reconciling) return null;
  return [status.scan_outcome, status.last_error].filter(Boolean).join(': ') || 'ended';
}

// Started while the scan runs; returns once the two albums are stored and held. It follows the scan itself: when
// the scan has ended without both albums, it fails saying how many were stored and how the scan ended.
export async function holdJoinDecision(page) {
  const holder = startOnLibrary(HOLD, [ARTIST, String(TWO_DISCS.albums.length)]);
  const { child } = holder;
  let failure = null;
  const exited = holder.then(() => {}, (error) => {
    failure = String(error.stderr || '').trim().split(/\r?\n/u).at(-1) || error.message;
  });
  const held = new Promise((resolve) => {
    child.stdout.on('data', (chunk) => { if (String(chunk).includes('HELD')) resolve('held'); });
  });
  // The holder ends by itself once told; a write to one that has ended is nothing to report.
  child.stdin.on('error', () => {});
  const close = async () => { child.stdin.end('release\n'); await exited; };
  const release = async () => {
    await close();
    if (failure) throw new Error(`The matcher's answer was not held to its release: ${failure}.`);
  };
  let end = null;
  try {
    for (;;) {
      const state = await Promise.race([held, exited.then(() => 'exited'),
        new Promise((resolve) => { setTimeout(resolve, 250, 'running'); })]);
      if (state === 'held') return { release, dispose: release };
      if (state === 'exited') {
        throw new Error(`The matcher's answer was not held: ${failure}${end ? `; the scan's outcome: ${end}` : ''}.`);
      }
      if (end === null && (end = await scanEnd(page)) !== null) child.stdin.write('ended\n');
    }
  } catch (error) {
    await close();
    throw error;
  }
}

function startOnLibrary(script, args) {
  resolveIsolatedE2ESetupConnection(String(process.env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL || '').trim());
  return promisify(execFile)(resolvePlaywrightPython(process.env),
    ['-c', script, REPOSITORY_ROOT, JSON.stringify(BEHIND.map(({ artist }) => artist)), ...args],
    { encoding: 'utf8', windowsHide: true });
}

const lastLine = ({ stdout }) => JSON.parse(stdout.trim().split(/\r?\n/u).at(-1));

export async function queueJobsBehindTheHeldJoin({ seconds = 180 } = {}) {
  return lastLine(await startOnLibrary(QUEUE_BEHIND, [String(seconds)])).jobs;
}

// Resolves once the watcher looks. `failIfItEnded` throws the watcher's own error when it has failed by then, and
// `seen` waits for it and gives what it saw, or throws that error.
export async function watchJoin(release, { seconds = 150 } = {}) {
  const watcher = startOnLibrary(WATCH, [release, String(seconds)]);
  let failure = null;
  // Kept until the case asks: a rejection nobody waits for yet would end the run without naming the case.
  const ended = watcher.then(lastLine).then(undefined, (error) => {
    const reason = String(error.stderr || '').trim().split(/\r?\n/u).at(-1) || error.message;
    failure = new Error(`The watcher of the join failed: ${reason}`);
  });
  const failIfItEnded = () => { if (failure) throw failure; };
  await Promise.race([ended, new Promise((resolve) => { watcher.child.stdout.once('data', resolve); })]);
  failIfItEnded();
  return { failIfItEnded, seen: async () => { const saw = await ended; failIfItEnded(); return saw; } };
}
