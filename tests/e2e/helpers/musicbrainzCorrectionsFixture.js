import { execFile } from 'node:child_process';
import path from 'node:path';
import { promisify } from 'node:util';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { resolveIsolatedE2ESetupConnection } from './isolatedPostgresConnection.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');
const execFileAsync = promisify(execFile);
const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..');

// MusicBrainz Delivery 2, S4, at large-library scale (about 14,500 albums with corrections, 3,900 of them
// waiting for review, and 91,000 stored correction rows, as measured on a full library under compare rules
// version 12). Synthetic only: listed fixture albums and synthetic albums get release decisions (held back for
// the listed albums and about 1 in 38 synthetic ones, certain for the rest), then the application's own refresh compares them and stores each album's counts and groups.
// Idempotent for a reused prepared fixture.
const SEED = String.raw`
import json, sys, uuid
import psycopg
from psycopg.rows import dict_row
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

database_url, listed_count, synthetic_count = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
namespace = uuid.UUID("5d1e4c0a-0000-4000-8000-00000000c0de")
with psycopg.connect(database_url, row_factory=dict_row) as connection:
    library_id = connection.execute(
        "select library.libraries.id from app.bootstrap_owners join library.libraries"
        " on library.libraries.owner_account_id = app.bootstrap_owners.account_id"
        " and library.libraries.name = 'Local Library' and library.libraries.library_kind = 'local'"
        " where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'").fetchone()["id"]
    connection.execute(
        "insert into library.local_artists (library_id, artist_key, name, metadata)"
        " select %s, 's4-correction-artist-' || n, 'Correction Fixture Artist ' || n, '{}'::jsonb"
        " from generate_series(1, 100) n on conflict (library_id, artist_key) do nothing", (library_id,))
    connection.execute(
        "insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
        " select %(library)s, artists.id, 's4-correction::' || lpad(n::text, 5, '0'),"
        "        'Correction Fixture Album ' || lpad(n::text, 5, '0'), 1970 + n %% 50, '{}'::jsonb"
        " from generate_series(1, %(count)s) n"
        " join library.local_artists artists on artists.library_id = %(library)s"
        "  and artists.artist_key = 's4-correction-artist-' || (1 + n %% 100)"
        " on conflict (library_id, album_key) do nothing", {"library": library_id, "count": synthetic_count})
    # One song each, without a file: an album that holds no song is never compared.
    connection.execute(
        "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
        " track_number, metadata)"
        " select albums.library_id, albums.id, albums.artist_id, albums.album_key, 'track 1', 1, 1, '{}'::jsonb"
        " from library.local_albums albums"
        " where albums.library_id = %s and albums.album_key like 's4-correction::%%'"
        "   and not exists (select 1 from library.local_tracks held where held.album_id = albums.id)", (library_id,))
    albums = connection.execute(
        "(select album_key, title from library.local_albums where library_id = %(library)s"
        "  and album_key not like 's4-correction::%%' order by album_key limit %(listed)s)"
        " union all (select album_key, title from library.local_albums where library_id = %(library)s"
        "  and album_key like 's4-correction::%%' order by album_key limit %(count)s)",
        {"library": library_id, "listed": listed_count, "count": synthetic_count}).fetchall()
    # The measured shape of a full library's stored corrections, by a synthetic album's number:
    #   1 .. applied_end        a certain match whose title differs: the title applies by itself, with song rows
    #   .. held_end             a match held back on (about 1 in 38 matches): its title waits for review
    #   .. synthetic_count      a certain match with the same title: only song rows wait
    applied_end = round(synthetic_count * 11030 / 14200)
    held_end = round(synthetic_count * 11400 / 14200)
    both_end = round(synthetic_count * 700 / 14200)        # applied albums that also have song rows waiting
    more_applied_end = round(synthetic_count * 8700 / 14200)  # applied albums with one more applied song row
    fifth_end = held_end + round(synthetic_count * 600 / 14200)  # waiting albums with a fifth waiting song row

    def number(album_key):
        return int(album_key.rsplit("::", 1)[1]) if album_key.startswith("s4-correction::") else 0

    # Each album has a release group of its own, as albums do: the database marks a group's other albums on every
    # match stored, so one group shared by every album would cost a pass over all of them per album.
    rows = [{"album_key": row["album_key"], "release": str(uuid.uuid5(namespace, row["album_key"])),
             "release_group": str(uuid.uuid5(namespace, "group::" + row["album_key"])),
             "title": row["title"] if number(row["album_key"]) > held_end else f"{row['title']} (Remastered)",
             # A listed fixture album (number 0) is held back too: its title waits for review, so a Problematic
             # Files album carries the corrections label.
             "tier": "cautious" if number(row["album_key"]) == 0 or applied_end < number(row["album_key"]) <= held_end
             else None} for row in albums]
    connection.execute(
        "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
        " select rows.release_group, 'Fixture', now()"
        " from jsonb_to_recordset(%s::jsonb) as rows(release_group uuid) on conflict (mbid) do nothing",
        (json.dumps(rows),))
    connection.execute(
        "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
        " select rows.release, rows.release_group, rows.title, now()"
        " from jsonb_to_recordset(%s::jsonb) as rows(release uuid, release_group uuid, title text)"
        " on conflict (mbid) do nothing", (json.dumps(rows),))
    connection.execute(
        "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
        " release_mbid, matcher_version, observed_at, certainty_tier, uncertain_evidence)"
        " select %s, rows.album_key, 'release', rows.release_group, rows.release, 2, now(), rows.tier,"
        "        case when rows.tier is not null then array['closest_edition'] end"
        " from jsonb_to_recordset(%s::jsonb) as rows(album_key text, release_group uuid, release uuid, tier text)"
        " on conflict (library_id, album_key) do nothing", (library_id, json.dumps(rows)))
repository = MusicBrainzCorrectionsPostgresRepository(
    {"ALBUM_HAVEN_APP_DATABASE_URL": database_url},
    connect=lambda url: psycopg.connect(url, row_factory=dict_row))
# The application's own compare, 500 albums a call: left to its marks it takes ten albums a transaction, 1,450
# of them. The marks of the albums compared here are then spent.
with psycopg.connect(database_url, row_factory=dict_row) as connection:
    matched_ids = [row["id"] for row in connection.execute(
        "select id from library.local_albums where library_id = %s and album_key = any(%s) order by id",
        (library_id, [row["album_key"] for row in rows])).fetchall()]
for start in range(0, len(matched_ids), 500):
    repository.refresh(album_ids=matched_ids[start:start + 500])
with psycopg.connect(database_url, row_factory=dict_row) as connection:
    connection.execute(
        "delete from library.musicbrainz_correction_refresh_marks where album_id = any(%s)", (matched_ids,))
with psycopg.connect(database_url, row_factory=dict_row) as connection:
    # About 91,000 stored rows, about 75,000 applied and 16,000 waiting. Song rows are written directly (anew on a
    # reused fixture; no further tracks and no files added): an applied album gets five automatic track-title case changes (one more for most),
    # a waiting album four track titles to review (a fifth for some).
    song_rows = (
        "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field, disc_number,"
        " track_number, current_value, proposed_value, kind, mode)"
        " select stored.library_id, stored.album_key, 'title', 1, n, %(current)s::text || n, %(proposed)s::text || n,"
        "        %(kind)s::text, %(mode)s::text"
        " from library.local_album_musicbrainz_corrections stored cross join generate_series(%(first)s::int, %(last)s::int) n"
        " where stored.album_key like 's4-correction::%%'"
        "   and substr(stored.album_key, 16)::int between %(from)s::int and %(to)s::int")
    # Idempotent: the synthetic albums' song rows are written anew.
    connection.execute(
        "delete from library.local_album_musicbrainz_correction_rows"
        " where album_key like 's4-correction::%%' and track_number > 0")
    applied = {"current": "track ", "proposed": "Track ", "kind": "case", "mode": "auto"}
    waiting = {"current": "Trakc ", "proposed": "Track ", "kind": "track_title", "mode": "review"}
    connection.execute(song_rows, {**applied, "first": 1, "last": 5, "from": 1, "to": applied_end})
    connection.execute(song_rows, {**applied, "first": 8, "last": 8, "from": 1, "to": more_applied_end})
    connection.execute(song_rows, {**waiting, "first": 11, "last": 14, "from": 1, "to": both_end})
    connection.execute(song_rows, {**waiting, "first": 11, "last": 14, "from": applied_end + 1, "to": synthetic_count})
    connection.execute(song_rows, {**waiting, "first": 15, "last": 15, "from": held_end + 1, "to": fifth_end})
    # Two short applied kinds listed after the long one ("case"): the first three synthetic albums get one
    # punctuation and one spacing change each, so a kind's heading can be reached below the long kind.
    connection.execute(
        "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field, disc_number,"
        " track_number, current_value, proposed_value, kind, mode)"
        " select stored.library_id, stored.album_key, 'title', 1, short.n, short.current, short.proposed, short.kind,"
        "        'auto'"
        " from library.local_album_musicbrainz_corrections stored cross join (values"
        "   (6, 'Track 6 - Coda', 'Track 6: Coda', 'punctuation'), (7, 'Track  7', 'Track 7', 'spacing'))"
        "   as short(n, current, proposed, kind)"
        " where stored.album_key in ('s4-correction::00001', 's4-correction::00002', 's4-correction::00003')")
    # Each album's totals, counted from its rows.
    connection.execute(
        "update library.local_album_musicbrainz_corrections stored"
        " set auto_count = counted.applied, review_count = counted.waiting, correction_count = counted.every"
        " from (select library_id, album_key, count(*) filter (where mode = 'auto') as applied,"
        "              count(*) filter (where mode = 'review') as waiting, count(*) as every"
        "       from library.local_album_musicbrainz_correction_rows where album_key like 's4-correction::%%'"
        "       group by library_id, album_key) counted"
        " where stored.library_id = counted.library_id and stored.album_key = counted.album_key")
    synthetic_ids = [row["id"] for row in connection.execute(
        "select id from library.local_albums where album_key like 's4-correction::%%'").fetchall()]
# Rows written directly: store those albums' Edits Queue groups and totals (0260). This one call covers every
# synthetic album, far more than the application ever refreshes at once (a job's albums, or 200 marks), so the rows
# just written are analysed first: unanalysed, the groups statement rescans its whole list once per album.
with psycopg.connect(database_url, autocommit=True) as connection:
    connection.execute("analyze")
repository.refresh(album_ids=synthetic_ids)
with psycopg.connect(database_url, row_factory=dict_row) as connection:
    connection.execute("analyze")
    stored = connection.execute(
        "select count(*) filter (where review_count > 0 or review_whole) as needing,"
        " count(*) filter (where (review_count > 0 or review_whole) and album_key not like 's4-correction::%%')"
        " as listed,"
        " count(*) filter (where correction_count > 0) as corrected,"
        " count(*) filter (where auto_count > 0) as applied,"
        " (select count(*) from library.local_album_musicbrainz_correction_rows) as rows,"
        " (select count(*) from library.local_album_musicbrainz_correction_rows where mode = 'review') as waiting_rows"
        " from library.local_album_musicbrainz_corrections").fetchone()
print(json.dumps({"albums": stored["needing"], "fixtureAlbums": stored["listed"], "rows": stored["rows"],
                  "correctedAlbums": stored["corrected"], "appliedAlbums": stored["applied"],
                  "waitingRows": stored["waiting_rows"]}))
`;

/** Store a full library's data corrections in the isolated performance database; `albums` is those waiting. */
export async function seedMusicBrainzCorrections({ listedAlbums = 300, syntheticAlbums = 14200 } = {}) {
  const databaseUrl = String(process.env.DATABASE_MIGRATOR_URL || '').trim();
  resolveIsolatedE2ESetupConnection(databaseUrl);
  const { stdout } = await execFileAsync(
    resolvePlaywrightPython(process.env),
    ['-c', SEED, databaseUrl, String(listedAlbums), String(syntheticAlbums)],
    { cwd: repoRoot, encoding: 'utf8', windowsHide: true, maxBuffer: 1024 * 1024 },
  );
  return JSON.parse(stdout.trim().split(/\r?\n/).at(-1));
}

// One waiting MusicBrainz look up for the first synthetic correction album (the Look Up tab's populated state).
// Idempotent: a waiting look up for that album is kept.
const QUEUE_LOOKUP = String.raw`
import json, sys
import psycopg
from psycopg.rows import dict_row

with psycopg.connect(sys.argv[1], row_factory=dict_row) as connection:
    album = connection.execute(
        "select library_id, artist_id, album_key, title from library.local_albums"
        " where album_key like 's4-correction::%' order by album_key limit 1").fetchone()
    connection.execute(
        "insert into ops.musicbrainz_lookup_requests (library_id, target_kind, local_artist_id, album_key, mode,"
        " state, requested_at)"
        " select %(library_id)s, 'album', %(artist_id)s, %(album_key)s, 'queue', 'queued', now()"
        " where not exists (select 1 from ops.musicbrainz_lookup_requests where library_id = %(library_id)s"
        "  and album_key = %(album_key)s and state = 'queued')", album)
print(json.dumps({"albumTitle": album["title"]}))
`;

/** Queue one MusicBrainz look up in the isolated database; returns its album's title. */
export async function queueMusicBrainzLookup() {
  const databaseUrl = String(process.env.DATABASE_MIGRATOR_URL || '').trim();
  resolveIsolatedE2ESetupConnection(databaseUrl);
  const { stdout } = await execFileAsync(resolvePlaywrightPython(process.env), ['-c', QUEUE_LOOKUP, databaseUrl],
    { cwd: repoRoot, encoding: 'utf8', windowsHide: true, maxBuffer: 1024 * 1024 });
  return JSON.parse(stdout.trim().split(/\r?\n/).at(-1));
}
