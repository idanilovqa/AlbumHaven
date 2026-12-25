"""Stored album separation parts (migration 0422) on real isolated PostgreSQL.

Each test owns its own library rows (a unique token), in the freshly prepared isolated database.
"""
from __future__ import annotations

import os
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from music_app.services.album_separation_postgres import refresh_album_separation_parts
from music_app.services.album_part_carry_over import _CARRY_STATEMENTS
from tests.e2e.support import isolatedPostgres
from tests.py.test_album_disc_split_displays_postgres import CountingConnection

# Matching switched off: the folder rule decides at once, never waiting on the match a split queues.
OFF = {"MUSICBRAINZ_ENRICHMENT_ENABLED": False}
OTHER_ALBUMS = 400  # production-calibration: many albums around the few the refresh is asked about


@pytest.fixture
def library():
    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    token = "separation-" + uuid4().hex
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("""select libraries.id from app.bootstrap_owners owners
            join library.libraries libraries on libraries.owner_account_id=owners.account_id
            where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
              and libraries.library_kind='local'""").fetchone()["id"]
        root_id = connection.execute("""insert into library.library_roots
            (library_id,root_path,root_kind,is_active) values(%s,%s,'main_library',true) returning id""",
            (library_id, "/" + token)).fetchone()["id"]
        artist_id = connection.execute("""insert into library.local_artists (library_id,artist_key,name)
            values(%s,%s,%s) returning id""", (library_id, token, "Avlen")).fetchone()["id"]
        albums: dict[str, dict[str, object]] = {}

        def album(name: str, folders: dict[str, list[tuple[int, str]]]) -> None:
            row = connection.execute("""insert into library.local_albums (library_id,artist_id,album_key,title)
                values(%s,%s,%s,%s) returning id, album_key""",
                (library_id, artist_id, f"{token}-{name}", name)).fetchone()
            albums[name] = dict(row)
            for folder, songs in folders.items():
                for number, title in songs:
                    track_id = connection.execute("""insert into library.local_tracks
                        (library_id,album_id,artist_id,track_key,title,disc_number,track_number)
                        values(%s,%s,%s,%s,%s,1,%s) returning id""",
                        (library_id, row["id"], artist_id, f"{token}-{name}-{folder}-{number}", title,
                         number)).fetchone()["id"]
                    connection.execute("""insert into library.local_track_files
                        (track_id,library_root_id,private_path,metadata) values(%s,%s,%s,%s)""",
                        (track_id, root_id, f"/{token}/{folder}/{number:02d}.flac", Jsonb({"scan_cache": {}})))

        album("Solenium", {"Solenium (Tampa)": [(n, f"Tampa {n}") for n in range(1, 10)],
                            "Solenium (Polish)": [(n, f"Polish {n}") for n in range(1, 11)]})
        album("Interleaved", {"Interleaved a": [(1, "One"), (3, "Three")], "Interleaved b": [(2, "Two"), (4, "Four")]})
        for index in range(OTHER_ALBUMS):
            album(f"Other {index:03d}", {f"Other {index:03d}": [(1, "Song")]})
    yield setup_url, library_id, root_id, albums


def _family(connection, library_id, base_key):
    """The base album and its part albums: key -> number of tracks."""
    return {row["album_key"]: row["tracks"] for row in connection.execute(
        """select albums.album_key, count(tracks.id) as tracks from library.local_albums albums
           left join library.local_tracks tracks on tracks.album_id = albums.id
           where albums.library_id = %s and split_part(albums.album_key, '::part::', 1) = %s
           group by albums.album_key""", (library_id, base_key)).fetchall()}


def _rows(connection, library_id, album_key):
    return [(row["folder"].rsplit("/", 1)[-1], row["part_index"], row["part_count"], row["decided_by"])
            for row in connection.execute("""select folder, part_index, part_count, decided_by
                from library.album_separation_parts where library_id = %s and album_key = %s order by folder""",
                (library_id, album_key)).fetchall()]


def test_only_a_separating_album_gets_rows_and_the_refresh_is_keyed_and_idempotent(library):
    setup_url, library_id, _root_id, albums = library
    solenium, interleaved = albums["Solenium"], albums["Interleaved"]
    with isolatedPostgres._connect(setup_url) as connection:
        counting = CountingConnection(connection)
        changed = refresh_album_separation_parts(counting, library_id, [solenium["id"], interleaved["id"]])
        # The tracks, one write, one read of which part albums exist, one move and one statement per kind of
        # choice the new Polish part takes from the album (carry-over): however many albums the library holds.
        # The split empties no album, so nothing is retired or carried for a join.
        assert counting.statements == 4 + len(_CARRY_STATEMENTS)
        # Tampa holds the earliest track and keeps the key; the Polish part is its own album.
        family = _family(connection, library_id, solenium["album_key"])
        (part_key,) = set(family) - {solenium["album_key"]}
        assert family == {solenium["album_key"]: 9, part_key: 10}
        assert changed == tuple(sorted((solenium["album_key"], part_key)))
        # Parts in path order: "(Polish)" sorts before "(Tampa)"; a POSIX-style folder key keeps its case.
        assert _rows(connection, library_id, solenium["album_key"]) == [
            ("Solenium (Polish)", 0, 2, "folder_rule"), ("Solenium (Tampa)", 1, 2, "folder_rule")]
        assert _rows(connection, library_id, interleaved["album_key"]) == []
        assert refresh_album_separation_parts(connection, library_id, [solenium["id"], interleaved["id"]]) == ()
        # A batch whose albums neither separate nor had parts is one read and no write.
        idle = CountingConnection(connection)
        assert refresh_album_separation_parts(idle, library_id, [interleaved["id"]]) == ()
        assert idle.statements == 1
        assert connection.execute("select count(*) as n from library.album_separation_parts where library_id = %s",
                                  (library_id,)).fetchone()["n"] == 2


def test_an_album_that_stops_separating_loses_its_rows(library):
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
        (part_key,) = set(_family(connection, library_id, solenium["album_key"])) - {solenium["album_key"]}
        # The Polish folder's songs, now on their part album, are retagged to the Tampa titles: the same songs
        # twice, one album. The refresh reads the family through the base album alone.
        connection.execute("""update library.local_tracks set title = 'Tampa ' || track_number
            where track_key like %s""", (f"{solenium['album_key']}-Solenium (Polish)-%",))
        assert refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF) == tuple(
            sorted((solenium["album_key"], part_key)))
        assert _rows(connection, library_id, solenium["album_key"]) == []
        # Every track is back on the key and the emptied part album is retired.
        assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 19}


def test_the_track_read_uses_the_album_index_not_the_library(library):
    setup_url, library_id, _root_id, albums = library
    from music_app.services.album_separation_postgres import _TRACKS_SQL, matching_parameters
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("analyze library.local_track_files, library.local_tracks, library.local_albums")
        connection.execute("set local enable_seqscan = off")
        plan = "\n".join(str(row["QUERY PLAN"]) for row in connection.execute(
            "explain " + _TRACKS_SQL, {"library_id": library_id, "album_ids": [albums["Solenium"]["id"]],
                                     **matching_parameters(None)}).fetchall())
    assert "Seq Scan" not in plan, plan


def test_the_family_reads_find_release_decisions_by_album_key_at_a_thousand_decisions(library):
    """Both statements that read a family (the pass's and a write's own marks) look each album's release
    decision up by (library_id, album_key), with the planner's own settings: at 1,000 stored decisions neither
    reads the table through."""
    setup_url, library_id, _root_id, albums = library
    from music_app.services.album_separation_drain import _own_families_sql
    from music_app.services.album_separation_postgres import _TRACKS_SQL, matching_parameters
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            """insert into library.local_albums (library_id, album_key, title)
               select %s, 'vessel::decided-' || n, 'Decided ' || n from generate_series(1, 1000) n""", (library_id,))
        connection.execute(
            """insert into library.local_album_musicbrainz_releases
                 (library_id, album_key, state, diagnostic, matcher_version, observed_at)
               select %s, 'vessel::decided-' || n, 'unresolved', 'no_title_match', 1, now()
               from generate_series(1, 1000) n""", (library_id,))
        connection.execute("analyze library.local_album_musicbrainz_releases, library.local_albums")
        plans = {
            "the pass": ("explain " + _TRACKS_SQL, {"library_id": library_id, "album_ids": [albums["Solenium"]["id"]]}),
            "a write's own marks": ("explain " + _own_families_sql(), {"limit": 1001}),
        }
        for name, (sql, parameters) in plans.items():
            plan = "\n".join(str(row["QUERY PLAN"]) for row in connection.execute(
                sql, {**parameters, **matching_parameters(None)}).fetchall())
            assert "Seq Scan on local_album_musicbrainz_releases" not in plan, f"{name}\n{plan}"
        connection.rollback()


def _family_track(track_id, folder, current_key, album_id, number, title):
    return {"album_key": "a::solenium", "current_key": current_key, "album_id": album_id, "track_id": track_id,
            "folder": folder, "disc_number": 1, "track_number": number, "title": title, "stored": False}


def test_the_part_with_the_keys_earliest_track_keeps_the_key_and_every_other_part_gets_a_digest_key():
    from music_app.services.album_separation_postgres import _part_moves, part_album_key

    tracks = [
        _family_track(10, "1/tampa", "a::solenium", 5, 1, "Tampa one"),
        *(_family_track(20 + n, "1/polish", "a::solenium", 5, n, f"Polish {n}") for n in (1, 2, 3)),
    ]
    decided = {"album_keys": ["a::solenium"] * 2, "folders": ["1/polish", "1/tampa"], "indexes": [0, 1],
               "counts": [2, 2]}
    part = part_album_key("a::solenium", "1/polish")
    assert part.startswith("a::solenium::part::") and "polish" not in part
    assert _part_moves({"a::solenium": tracks}, decided) == [(21, part, 5, None), (22, part, 5, None), (23, part, 5, None)]


def test_a_family_that_is_one_album_again_moves_its_part_tracks_back_to_the_key():
    from music_app.services.album_separation_postgres import _part_moves, part_album_key

    part = part_album_key("a::solenium", "1/polish")
    tracks = [_family_track(10, "1/tampa", "a::solenium", 5, 1, "Tampa one"),
              _family_track(21, "1/polish", part, 6, 1, "Tampa one")]
    empty = {"album_keys": [], "folders": [], "indexes": [], "counts": []}
    assert _part_moves({"a::solenium": tracks}, empty) == [(21, "a::solenium", 6, 5)]


def test_an_album_whose_parts_are_already_in_place_moves_nothing():
    from music_app.services.album_separation_postgres import _part_moves, part_album_key

    part = part_album_key("a::solenium", "1/polish")
    tracks = [_family_track(10, "1/tampa", "a::solenium", 5, 1, "Tampa one"),
              _family_track(21, "1/polish", part, 6, 1, "Polish one")]
    decided = {"album_keys": ["a::solenium"] * 2, "folders": ["1/polish", "1/tampa"], "indexes": [0, 1],
               "counts": [2, 2]}
    assert _part_moves({"a::solenium": tracks}, decided) == []
    assert _part_moves({"a::solenium": tracks[:1]}, {"album_keys": [], "folders": [], "indexes": [], "counts": []}) == []


def _retag_polish_to_tampa(connection, base_key):
    connection.execute("""update library.local_tracks set title = 'Tampa ' || track_number
        where track_key like %s""", (f"{base_key}-Solenium (Polish)-%",))


def _ratings(connection, library_id, base_key):
    return sorted((row["album_key"], row["rating"]) for row in connection.execute(
        "select album_key, rating from app.album_ratings where library_id = %s and album_key like %s",
        (library_id, base_key + "%")).fetchall())


def test_a_rating_carried_unchanged_to_a_part_goes_with_its_row_when_the_parts_are_one_album_again(library):
    from tests.py.test_album_separation_drain_postgres import _rate

    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        _rate(connection, library_id, solenium["album_key"], 8)
        refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
        (part_key,) = set(_family(connection, library_id, solenium["album_key"])) - {solenium["album_key"]}
        assert _ratings(connection, library_id, solenium["album_key"]) == [(solenium["album_key"], 8), (part_key, 8)]
        _retag_polish_to_tampa(connection, solenium["album_key"])
        refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
        assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 19}
        assert _ratings(connection, library_id, solenium["album_key"]) == [(solenium["album_key"], 8)]


def test_a_rating_changed_on_one_part_after_the_split_keeps_the_parts_apart(library):
    from tests.py.test_album_separation_drain_postgres import _rate

    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        _rate(connection, library_id, solenium["album_key"], 8)
        refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
        (part_key,) = set(_family(connection, library_id, solenium["album_key"])) - {solenium["album_key"]}
        _rate(connection, library_id, part_key, 6)
        _retag_polish_to_tampa(connection, solenium["album_key"])
        refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
        assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 9, part_key: 10}
        assert _ratings(connection, library_id, solenium["album_key"]) == sorted([(solenium["album_key"], 8), (part_key, 6)])


def _separating_albums(connection, library_id, root_id, like_album_id, count):
    """`count` more albums of two folders of different songs each, beside the fixture's: every one separates."""
    artist_id = connection.execute("select artist_id from library.local_albums where id = %s",
                                   (like_album_id,)).fetchone()["artist_id"]
    ids = []
    for index in range(count):
        key = f"duo-{uuid4().hex}"
        album_id = connection.execute("""insert into library.local_albums (library_id,artist_id,album_key,title)
            values(%s,%s,%s,%s) returning id""", (library_id, artist_id, key, f"Duo {index:03d}")).fetchone()["id"]
        for folder, prefix in ((f"{key} (East)", "East"), (f"{key} (West)", "West")):
            for number in (1, 2, 3):
                track_id = connection.execute("""insert into library.local_tracks
                    (library_id,album_id,artist_id,track_key,title,disc_number,track_number)
                    values(%s,%s,%s,%s,%s,1,%s) returning id""",
                    (library_id, album_id, artist_id, f"{key}-{folder}-{number}", f"{prefix} {number}",
                     number)).fetchone()["id"]
                connection.execute("""insert into library.local_track_files
                    (track_id,library_root_id,private_path,metadata) values(%s,%s,%s,%s)""",
                    (track_id, root_id, f"/{key}/{folder}/{number:02d}.flac", Jsonb({"scan_cache": {}})))
        ids.append(album_id)
    return ids


def test_a_split_sends_as_many_statements_for_one_album_as_for_many_in_one_batch(library):
    setup_url, library_id, root_id, albums = library
    with isolatedPostgres._connect(setup_url) as connection:
        one, *many = _separating_albums(connection, library_id, root_id, albums["Solenium"]["id"], 41)
        single = CountingConnection(connection)
        assert len(refresh_album_separation_parts(single, library_id, [one], OFF)) == 2
        batch = CountingConnection(connection)
        assert len(refresh_album_separation_parts(batch, library_id, many, OFF)) == 2 * len(many)
        assert batch.statements == single.statements


def test_a_split_that_empties_no_album_sends_none_of_the_joins_carry_statements(library, monkeypatch):
    from music_app.services import album_separation_postgres

    setup_url, library_id, _root_id, albums = library
    calls = []
    monkeypatch.setattr(album_separation_postgres, "carry_on_join", lambda _connection, moves: calls.append(moves))
    with isolatedPostgres._connect(setup_url) as connection:
        assert refresh_album_separation_parts(connection, library_id, [albums["Solenium"]["id"]])
    assert calls == []


def test_with_matching_on_the_retagged_parts_wait_for_the_artists_job_and_rejoin_once_it_has_ended(library):
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        refresh_album_separation_parts(connection, library_id, [solenium["id"]])
        family = _family(connection, library_id, solenium["album_key"])
        assert len(family) == 2
        _retag_polish_to_tampa(connection, solenium["album_key"])
        # The split queued the artist's match: the folder rule waits for it.
        assert refresh_album_separation_parts(connection, library_id, [solenium["id"]]) == ()
        assert _family(connection, library_id, solenium["album_key"]) == family
        connection.execute("""update ops.metadata_enrichment_jobs set state = 'succeeded', completed_at = now()
            where library_id = %s and state in ('queued', 'leased', 'retry_wait')""", (library_id,))
        assert refresh_album_separation_parts(connection, library_id, [solenium["id"]])
        assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 19}


# --- Each family album's tracks are read once ------------------------------------------------------------------------
def test_the_family_read_names_the_tracks_of_its_albums_once():
    """The waiting test, its song count, the album's last change and the listed tracks answer from one read. The
    artist's own identity test reads other albums' tracks and is not the family's."""
    from music_app.services.album_separation_postgres import _TRACKS_SQL
    from music_app.services.musicbrainz_release_identity_postgres import _ARTIST_WITH_IDENTITY_SQL

    own = _TRACKS_SQL.replace(_ARTIST_WITH_IDENTITY_SQL, "")
    assert own != _TRACKS_SQL and own.count("library.local_tracks ") == 1


def _songless_and_joint_albums(connection, library_id, songs):
    """One album without an artist per number of songs; its id by that number."""
    ids = {}
    for count in songs:
        ids[count] = connection.execute(
            """insert into library.local_albums (library_id, album_key, title)
               values (%s, %s, 'Joint') returning id""", (library_id, f"joint::{count}-songs")).fetchone()["id"]
        connection.execute(
            """insert into library.local_tracks (library_id, album_id, track_key, title, disc_number, track_number,
                                                 duration_seconds)
               select %s, %s, 'joint-' || %s::text || '-' || n, 'Song ' || n, 1, n, 200 + n
               from generate_series(1, %s) n""", (library_id, ids[count], count, count))
    return ids


def test_an_album_with_no_tracks_has_its_row_and_waits_for_nothing(library):
    setup_url, library_id, _root_id, _albums = library
    from music_app.services.album_separation_postgres import _TRACKS_SQL, matching_parameters
    with isolatedPostgres._connect(setup_url) as connection:
        ids = _songless_and_joint_albums(connection, library_id, (0, 1, 2))
        rows = connection.execute(_TRACKS_SQL, {"library_id": library_id, "album_ids": list(ids.values()),
                                                **matching_parameters(None)}).fetchall()
        found = {count: [(row["track_number"], row["title"], row["waiting"]) for row in rows
                         if row["album_id"] == album_id] for count, album_id in ids.items()}
        connection.rollback()
    assert found == {0: [(None, None, False)], 1: [(1, "Song 1", False)],
                     2: [(1, "Song 1", True), (2, "Song 2", True)]}


def test_250_families_read_each_track_once_and_spill_nothing(library):
    setup_url, library_id, _root_id, _albums = library
    from music_app.services.album_separation_postgres import _TRACKS_SQL, matching_parameters
    families, songs = 250, 12
    with isolatedPostgres._connect(setup_url) as connection:
        ids = [row["id"] for row in connection.execute(
            """insert into library.local_albums (library_id, album_key, title, metadata)
               select %s, 'joint::' || n, 'Joint ' || n, jsonb_build_object('notes', repeat('x', 4000))
               from generate_series(1, %s) n returning id""", (library_id, families)).fetchall()]
        connection.execute(
            """insert into library.local_tracks (library_id, album_id, track_key, title, disc_number, track_number,
                                                 duration_seconds, metadata)
               select %s, album_id, 'joint-' || album_id || '-' || n, 'Song ' || n, 1, n, 200,
                      jsonb_build_object('notes', repeat('y', 4000))
               from unnest(%s::bigint[]) album_id, generate_series(1, %s) n""", (library_id, ids, songs))
        plan = connection.execute(
            "explain (analyze, buffers, format json) " + _TRACKS_SQL,
            {"library_id": library_id, "album_ids": ids, **matching_parameters(None)}).fetchone()["QUERY PLAN"][0]
        connection.rollback()

    def nodes(node):
        yield node
        for child in node.get("Plans", ()):
            yield from nodes(child)

    every = list(nodes(plan["Plan"]))
    read = sum(node["Actual Rows"] * node["Actual Loops"] for node in every
               if node.get("Relation Name") == "local_tracks")
    print(f"track rows read {read}, time {plan['Execution Time']:.0f} ms")
    assert round(read) == families * songs
    assert plan["Plan"].get("Temp Written Blocks", 0) == 0
    assert not [node["Node Type"] for node in every if node.get("Sort Space Type") == "Disk"]
