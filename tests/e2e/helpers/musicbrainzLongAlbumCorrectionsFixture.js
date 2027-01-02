import { execFile } from 'node:child_process';
import path from 'node:path';
import { promisify } from 'node:util';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { resolveIsolatedE2ESetupConnection } from './isolatedPostgresConnection.js';
import { runIsolatedSetupStatement } from './postgresProjectionFixture.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');
const execFileAsync = promisify(execFile);
const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..');

// Albums of 10 to 20 songs, every song with one stored change: a page of the Edits Queue then holds 50 albums and
// hundreds of changes, in eight kinds applied by themselves and four that wait. The application compares each album with
// its release and stores the queue's groups; the song rows themselves are written directly, as the comparison would.
const SEED = String.raw`
import json, sys, uuid
import psycopg
from psycopg.rows import dict_row
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

database_url, applied_albums, waiting_albums = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
namespace = uuid.UUID("5d1e4c0a-0000-4000-8000-0000000010a6")
# Unanalysed, the statements below plan the thousands of new rows as a few.
def analyse():
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute("analyze")


with psycopg.connect(database_url, row_factory=dict_row) as connection:
    library_id = connection.execute(
        "select library.libraries.id from app.bootstrap_owners join library.libraries"
        " on library.libraries.owner_account_id = app.bootstrap_owners.account_id"
        " and library.libraries.name = 'Local Library' and library.libraries.library_kind = 'local'"
        " where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'").fetchone()["id"]
    connection.execute(
        "insert into library.local_artists (library_id, artist_key, name, metadata)"
        " select %s, 'long-album-artist-' || n, 'Long Album Artist ' || n, '{}'::jsonb from generate_series(1, 100) n",
        (library_id,))
    albums = connection.execute(
        "insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
        " select %(library)s, artists.id, 'long-album::' || lpad(n::text, 5, '0'),"
        "        'Long Fixture Album ' || lpad(n::text, 5, '0'), 1970 + n %% 50, '{}'::jsonb"
        " from generate_series(1, %(count)s) n"
        " join library.local_artists artists on artists.library_id = %(library)s"
        "  and artists.artist_key = 'long-album-artist-' || (1 + n %% 100)"
        " returning id, album_key, title", {"library": library_id, "count": applied_albums + waiting_albums}).fetchall()
    connection.execute(
        "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
        " track_number, metadata)"
        " select albums.library_id, albums.id, albums.artist_id, albums.album_key || '-' || n, 'track ' || n, 1, n,"
        "        '{}'::jsonb"
        " from library.local_albums albums"
        " cross join lateral generate_series(1, 10 + substr(albums.album_key, 13)::int %% 11) n"
        " where albums.library_id = %s and albums.album_key like 'long-album::%%'", (library_id,))
    # A certain match of the same title and a release group of its own: only the songs differ.
    matches = json.dumps([{"album_key": row["album_key"], "title": row["title"],
                           "release": str(uuid.uuid5(namespace, row["album_key"])),
                           "release_group": str(uuid.uuid5(namespace, "group::" + row["album_key"]))} for row in albums])
    connection.execute(
        "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
        " select rows.release_group, rows.title, now()"
        " from jsonb_to_recordset(%s::jsonb) as rows(release_group uuid, title text)", (matches,))
    connection.execute(
        "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
        " select rows.release, rows.release_group, rows.title, now()"
        " from jsonb_to_recordset(%s::jsonb) as rows(release uuid, release_group uuid, title text)", (matches,))
    connection.execute(
        "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
        " release_mbid, matcher_version, observed_at)"
        " select %s, rows.album_key, 'release', rows.release_group, rows.release, 2, now()"
        " from jsonb_to_recordset(%s::jsonb) as rows(album_key text, release_group uuid, release uuid)",
        (library_id, matches))
analyse()
repository = MusicBrainzCorrectionsPostgresRepository(
    {"ALBUM_HAVEN_APP_DATABASE_URL": database_url},
    connect=lambda url: psycopg.connect(url, row_factory=dict_row))
ids = sorted(row["id"] for row in albums)
for start in range(0, len(ids), 500):
    repository.refresh(album_ids=ids[start:start + 500])
with psycopg.connect(database_url, row_factory=dict_row) as connection:
    connection.execute("delete from library.musicbrainz_correction_refresh_marks where album_id = any(%s)", (ids,))
    connection.execute(
        "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field, disc_number,"
        " track_number, current_value, proposed_value, kind, mode)"
        " select stored.library_id, stored.album_key, 'title', 1, tracks.track_number, tracks.title,"
        "        'Track ' || tracks.track_number,"
        "        case when own.n <= %(applied)s then (array['case', 'spacing', 'case_spacing', 'punctuation', 'accents',"
        "          'small_edit', 'leading_the', 'part_number'])[1 + own.n %% 8]"
        "          else (array['track_title', 'placeholder', 'sequence_title', 'suite_part'])[1 + own.n %% 4] end,"
        "        case when own.n <= %(applied)s then 'auto' else 'review' end"
        " from library.local_album_musicbrainz_corrections stored"
        " cross join lateral (select substr(stored.album_key, 13)::int as n) own"
        " join library.local_albums albums on albums.library_id = stored.library_id and albums.album_key = stored.album_key"
        " join library.local_tracks tracks on tracks.album_id = albums.id"
        " where stored.album_key like 'long-album::%%'", {"applied": applied_albums})
    connection.execute(
        "update library.local_album_musicbrainz_corrections stored"
        " set auto_count = counted.applied, review_count = counted.waiting, correction_count = counted.every"
        " from (select library_id, album_key, count(*) filter (where mode = 'auto') as applied,"
        "              count(*) filter (where mode = 'review') as waiting, count(*) as every"
        "       from library.local_album_musicbrainz_correction_rows where album_key like 'long-album::%%'"
        "       group by library_id, album_key) counted"
        " where stored.library_id = counted.library_id and stored.album_key = counted.album_key")
analyse()
# Rows written directly: the application stores those albums' groups and totals.
repository.refresh(album_ids=ids)
analyse()
with psycopg.connect(database_url, row_factory=dict_row) as connection:
    print(json.dumps(connection.execute(
        "select count(distinct album_key) as albums, count(*) filter (where mode = 'auto') as applied,"
        " count(*) filter (where mode = 'review') as waiting"
        " from library.local_album_musicbrainz_correction_rows where album_key like 'long-album::%'").fetchone()))
`;

/** The albums whose relations the server has still to replay: storing the fixture marks every one of its albums. */
export const relationJournalAlbumsLeft = async () => Number(await runIsolatedSetupStatement(
  'select count(*) from library.local_relation_dirty_albums'));

/** Store long albums' changes in the isolated performance database; returns its albums, applied and waiting changes. */
export async function seedLongAlbumCorrections({ appliedAlbums = 4667, waitingAlbums = 1000 } = {}) {
  const databaseUrl = String(process.env.DATABASE_MIGRATOR_URL || '').trim();
  resolveIsolatedE2ESetupConnection(databaseUrl);
  const { stdout } = await execFileAsync(
    resolvePlaywrightPython(process.env),
    ['-c', SEED, databaseUrl, String(appliedAlbums), String(waitingAlbums)],
    { cwd: repoRoot, encoding: 'utf8', windowsHide: true, maxBuffer: 1024 * 1024 },
  );
  return JSON.parse(stdout.trim().split(/\r?\n/).at(-1));
}
