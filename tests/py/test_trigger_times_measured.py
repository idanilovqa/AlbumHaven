"""Test-only measurement, never merged: what the triggers of a file or song update cost, by the number of rows and by
what the session updated first (a session keeps the plans of its first call). Printed, never judged."""
import re
from pathlib import Path

from tests.e2e.support import isolatedPostgres
from tests.py.test_correction_marks_per_statement_postgres import _former_triggers
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_save_cost_before_and_after import _say

SONGS, ROUNDS = 3000, 3
FILE_FUNCTIONS = ("capture_relation_file_updates", "capture_loose_track_file_updates", "capture_album_separation_changes",
                  "sync_track_file_text_correction_updates", "mark_file_identity_alias_albums")
FILES = "update library.local_track_files set metadata = metadata || jsonb_build_object('turn', {turn}) where id = any(%s)"
TITLES = "update library.local_tracks set title = title || '.' where id = any(%s)"
UNCHANGED = "update library.local_tracks set last_seen_at = now() where id = any(%s)"


def _measure(url, label, prepare, statement, ids, count, first):
    """The triggers' times of one update of ``count`` rows, in a session that first updated ``first`` rows."""
    taken = []
    for turn in range(ROUNDS):
        with isolatedPostgres._connect(url) as connection:
            for change in prepare:
                connection.execute(change)
            if first:
                connection.execute(statement.format(turn=turn), (ids[-first:],))
            row = connection.execute("explain (analyze, format json) " + statement.format(turn=100 + turn),
                                     (ids[:count],)).fetchone()
            document = (row["QUERY PLAN"] if isinstance(row, dict) else row[0])[0]
            taken.append((document["Execution Time"], {t["Trigger Name"]: t["Time"] for t in document["Triggers"]}))
            connection.rollback()
    whole, triggers = sorted(taken, key=lambda one: one[0])[ROUNDS // 2]
    _say(f"TRIGGERS {label} | {count} rows, first {first or 'nothing'} | whole {whole:.1f} ms | "
         + ", ".join(f"{name} {ms:.1f}" for name, ms in sorted(triggers.items(), key=lambda one: -one[1])[:7]))


def test_the_triggers_of_a_file_and_a_song_update(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Harbour Band/Copper Morning/01.flac", artist="Harbour Band", album="Copper Morning"))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("insert into library.local_tracks (library_id, album_id, artist_id, track_key, title,"
                           " disc_number, track_number, duration_seconds) select library_id, album_id, artist_id,"
                           " 'measured-' || n, 'Song ' || n, 1, n, 200 from library.local_tracks, generate_series(1, %s) n",
                           (SONGS,))
        connection.execute("insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
                           " select tracks.id, seeded.library_root_id, seeded.private_path || tracks.track_key,"
                           " seeded.metadata || jsonb_build_object('text', repeat(md5(tracks.id::text), 60))"
                           " from library.local_track_files seeded, library.local_tracks tracks"
                           " where tracks.track_key like 'measured-%%'")
        group = "00000000-0000-4000-8000-0000000000c1"
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Copper Morning', now())", (group,))
        connection.execute("insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                           " release_group_mbid, matcher_version, observed_at) select library_id, album_key,"
                           " 'release_group', %s, 1, now() from library.local_albums", (group,))
        connection.commit()
        connection.autocommit = True
        connection.execute("analyze")
        connection.autocommit = False
        songs = [row["id"] for row in connection.execute(
            "select id from library.local_tracks where track_key like 'measured-%' order by id")]
        files = [row["id"] for row in connection.execute(
            "select id from library.local_track_files where private_path like '%measured-%' order by id")]
        names = connection.execute("select oid::regprocedure::text as name from pg_proc where proname = any(%s)",
                                   (list(FILE_FUNCTIONS),)).fetchall()
    assert len(songs) == len(files) == SONGS and len(names) == len(FILE_FUNCTIONS)
    no_loops = [f"alter function {row['name']} set enable_nestloop = off" for row in names]
    url = fixture.setup_url
    for count in (1, 150, SONGS):
        for first in (0, 1):
            _measure(url, "files, as they are", [], FILES, files, count, first)
            _measure(url, "files, no nested loops", no_loops, FILES, files, count, first)
    former = [part + ";" for part in re.split(r";\s*", _former_triggers()) if part.strip()]
    for name, statement in (("titles", TITLES), ("nothing changed", UNCHANGED)):
        for count in (1, 12, 150, SONGS):
            for first in (0, 1):
                _measure(url, f"songs, {name}, once per song", former, statement, songs, count, first)
                _measure(url, f"songs, {name}, once per statement", [], statement, songs, count, first)
