"""Test-only measurement, never merged: what the triggers of a file or song update cost, by the number of rows and by
what the session updated first (a session keeps the plans of its first call). Printed, never judged."""
import re
import statistics
from pathlib import Path

from tests.e2e.support import isolatedPostgres
from tests.py.test_correction_marks_per_statement_postgres import _former_triggers
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_save_cost_before_and_after import _say

SONGS = 3000
MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations" / "postgres"
# 0982 changed the join of these, and wrote the two of WHOLE anew.
JOINS = ("capture_relation_file_updates", "capture_loose_track_file_updates", "mark_file_identity_alias_albums",
         "mark_broken_file_companions", "capture_relation_album_statement", "capture_album_separation_changes")
WHOLE = {"0321_mark_track_file_updates_per_statement.sql": "sync_track_file_text_correction_updates",
         "0431_retire_leftover_library_rows.sql": "mark_left_local_artists"}
FILES = "update library.local_track_files set metadata = metadata || jsonb_build_object('turn', {turn}) where id = any(%s)"
TITLES = "update library.local_tracks set title = title || '.' where id = any(%s)"
UNCHANGED = "update library.local_tracks set last_seen_at = now() where id = any(%s)"


def _before(connection):
    """What takes the database back to before 0979 and 0982, for one transaction."""
    changes = [part + ";" for part in re.split(r";\s*", _former_triggers()) if part.strip()]
    for name in JOINS:
        text = connection.execute("select pg_get_functiondef(%s::regprocedure) as text",
                                  (f"library.{name}()",)).fetchone()["text"]
        plain = re.sub(r"full (join\s+\w+\s+\w\s+(?:using \(id\)|on o\.id = n\.id))", r"\1", text)
        assert plain != text, name
        changes.append(plain)
    for migration, name in WHOLE.items():
        source = (MIGRATIONS / migration).read_text(encoding="utf-8")
        changes.append(re.search(rf"create or replace function library\.{name}\(\).*?\$\$.*?\$\$;", source, re.S)[0])
    return changes


def _measure(url, kinds, statement, name, ids, count, rounds):
    """One update of ``count`` rows after the session's update of one row, each kind in turn, in changing order."""
    taken = {kind: [] for kind in kinds}
    for turn in range(rounds):
        for kind in list(kinds)[::1 if turn % 2 else -1]:
            with isolatedPostgres._connect(url) as connection:
                for change in kinds[kind]:
                    connection.execute(change)
                connection.execute(statement.format(turn=turn), (ids[-1:],))
                row = connection.execute("explain (analyze, format json) " + statement.format(turn=100 + turn),
                                         (ids[:count],)).fetchone()
                document = row["QUERY PLAN"][0]
                taken[kind].append((document["Execution Time"], sum(t["Time"] for t in document["Triggers"])))
                connection.rollback()
    for kind, rows in taken.items():
        whole, triggers = zip(*rows)
        _say(f"UPDATE {name} | {count} rows | {kind} | whole median {statistics.median(whole):.2f} ms"
             f" [{min(whole):.2f} to {max(whole):.2f}] | triggers {statistics.median(triggers):.2f} ms | {rounds} rounds")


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
        before = _before(connection)
        connection.rollback()
    assert len(songs) == len(files) == SONGS
    kinds = {"before 0979 and 0982": before, "with both": []}
    for name, statement, ids in (("files", FILES, files), ("songs, titles", TITLES, songs),
                                 ("songs, nothing changed", UNCHANGED, songs)):
        for count, rounds in ((1, 30), (12, 30), (150, 10), (SONGS, 2)):
            _measure(fixture.setup_url, kinds, statement, name, ids, count, rounds)
