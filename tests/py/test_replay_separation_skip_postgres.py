"""A published batch reads the separation tracks only of the albums that can separate (separable_albums_ctes), and
decides exactly what it decides from the tracks of every album, on real isolated PostgreSQL."""
from __future__ import annotations

import json

from music_app.services.album_separation_postgres import (
    decide_album_separation, matching_parameters, refresh_album_separation_parts, separable_albums_ctes)
from music_app.services.scoped_relation_projection import separation_tracks_select
from tests.e2e.support import isolatedPostgres
from tests.py.test_album_separation_postgres import OFF, library  # noqa: F401 - fixture

# The files as the publication's copy-link step reads them (copy_folder_links: mine_files).
_FILES = """files as materialized (
  select tracks.album_id, held.library_root_id, regexp_replace(held.private_path, '/[^/]*$', '') as folder_key,
    held.scan_cache_stale is false as live
  from library.local_tracks tracks left join library.local_track_files held on held.track_id = tracks.id
  where tracks.album_id = any(%(album_ids)s::bigint[]))"""


def _separable(connection, library_id, album_ids) -> set[int]:
    return {row["id"] for row in connection.execute(
        f"with {_FILES}, {separable_albums_ctes('%(album_ids)s::bigint[]', 'files')} select id from separable",
        {"library_id": library_id, "album_ids": album_ids}).fetchall()}


def _decision(connection, library_id, album_ids):
    rows = connection.execute(
        f"select {separation_tracks_select('%(album_ids)s::bigint[]', whole_journal=False)} as tracks",
        {"library_id": library_id, "album_ids": sorted(album_ids), **matching_parameters(OFF)}).fetchone()["tracks"]
    outcome: dict[str, object] = {}
    _tracks, stored, decided, moves = decide_album_separation(rows, outcome)
    return json.loads(json.dumps([sorted(stored), decided, sorted(moves), outcome], default=str))


def test_only_albums_that_can_separate_are_read_and_the_decision_is_the_one_from_all(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    ids = {name: album["id"] for name, album in albums.items()}
    with isolatedPostgres._connect(setup_url) as connection:
        every = sorted(ids.values())
        # Before anything is stored: the two albums of two folders, one of which separates.
        assert _separable(connection, library_id, every) == {ids["Solenium"], ids["Interleaved"]}
        undecided = _decision(connection, library_id, every)
        assert undecided[1]["album_keys"], "an album separates, or the test compares nothing"
        assert _decision(connection, library_id, _separable(connection, library_id, every)) == undecided

        # Separated: each of its albums now lies in one folder and is read because of its family.
        refresh_album_separation_parts(connection, library_id, [ids["Solenium"]], OFF)
        part = connection.execute("select id from library.local_albums where library_id = %s and album_key like %s",
                                  (library_id, albums["Solenium"]["album_key"] + "::part::%")).fetchone()["id"]
        every.append(part)
        assert {ids["Solenium"], part} <= _separable(connection, library_id, every)
        # A stored join of an album in one folder, whose files changed since: the decision drops the join.
        joined = albums["Other 007"]["album_key"]
        connection.execute("insert into library.album_separation_joins (library_id, album_key, source, release,"
                           " files_signature) values (%s, %s, 'musicbrainz', 'a release', repeat('0', 40))",
                           (library_id, joined))
        separable = _separable(connection, library_id, every)
        assert separable == {ids["Solenium"], part, ids["Interleaved"], ids["Other 007"]}
        stored = _decision(connection, library_id, every)
        assert stored[3]["unjoins"] == [joined]
        assert _decision(connection, library_id, separable) == stored

        # The base album's part alone in a batch still brings its family.
        assert _separable(connection, library_id, [part]) == {part}


def test_an_album_whose_files_the_caller_did_not_read_is_looked_at(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    with isolatedPostgres._connect(setup_url) as connection:
        wanted = [albums["Other 001"]["id"], albums["Other 002"]["id"]]
        unread = _FILES.replace("any(%(album_ids)s::bigint[])", "any((%(album_ids)s::bigint[])[1:1])")
        found = connection.execute(
            f"with {unread}, {separable_albums_ctes('%(album_ids)s::bigint[]', 'files')} select id from separable",
            {"library_id": library_id, "album_ids": wanted}).fetchall()
        assert [row["id"] for row in found] == wanted[1:]
