"""A write separates the albums it changed in its own transaction, on real isolated PostgreSQL (0464).

The first state anyone reads after a scan batch or a save is the decided one: two folders of other songs on the
same positions are two albums as soon as the write commits, with no journal drain and no background pass run.
Only a family MusicBrainz or Discogs is still matching waits for the pass, and so does a write that queued more
albums than ``OWN_MARKS_LIMIT``.
"""
from __future__ import annotations

import time

from tests.e2e.support import isolatedPostgres
from tests.py.test_album_separation_postgres import _family, library  # noqa: F401 - fixture
from tests.py.test_album_separation_release_order_postgres import MATCHING_ON, _job
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


def _length(title):
    return 150 + sum(map(ord, title)) % 200


def _songs(fixture, folder, prefix, count, album="Marrowind"):
    entries = []
    for number in range(1, count + 1):
        entry = fixture.entry(f"Library/{folder}/{number:02}.flac", album=album)
        entry.update(title=f"{prefix} song {number}", track_number=number,
                     duration_seconds=_length(f"{prefix} song {number}"))
        entries.append(entry)
    return entries


def _folders_by_album(connection, title="marrowind"):
    rows = connection.execute(
        """select albums.album_key, files.private_path
           from library.local_albums albums
           join library.local_tracks tracks on tracks.album_id = albums.id
           join library.local_track_files files on files.track_id = tracks.id
           where lower(albums.title) = %(title)s""", {"title": title}).fetchall()
    albums: dict[str, set[str]] = {}
    for row in rows:
        albums.setdefault(row["album_key"], set()).add(row["private_path"].replace("\\", "/").rsplit("/", 2)[-2])
    return sorted(sorted(folders) for folders in albums.values())


def _due(connection):
    return connection.execute(
        "select album_id, bool_and(waiting) as waiting from library.album_separation_due group by album_id order by album_id").fetchall()


def _scan(fixture, *entries):
    """A full scan's save of these files, alone: no journal drain and no separation pass after it (seed runs
    both, as after a first build)."""
    fixture.adapter.save_snapshot({entry["path"]: entry for entry in entries}, "watcher-repair", 2.0,
                                  observed_library_root_ids={root["id"] for root in fixture.roots})


def test_live_a_scan_batch_publishes_two_folders_of_other_songs_as_two_albums_without_the_pass(
        watcher_repair_inventory):
    fixture = watcher_repair_inventory
    north = _songs(fixture, "Marrowind (North)", "North", 3)
    fixture.seed(*north)
    _scan(fixture, *north, *_songs(fixture, "Marrowind (South)", "South", 4))
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _folders_by_album(connection) == [["Marrowind (North)"], ["Marrowind (South)"]]
        assert _due(connection) == [], "nothing left for the background pass"


def test_live_a_watcher_save_separates_and_rejoins_in_its_own_transaction(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    north = _songs(fixture, "Marrowind (North)", "North", 3)
    fixture.seed(*north)
    save = fixture.adapter.persist_targeted_inventory_mutation

    # No drain_journaled_relations and no pass: what the save committed is what any read sees.
    save(root_id="repair-main", active_file_entries={entry["path"]: entry for entry in
                                                     _songs(fixture, "Marrowind (South)", "South", 4)})
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _folders_by_album(connection) == [["Marrowind (North)"], ["Marrowind (South)"]]
        assert _due(connection) == []

    # The second folder retagged with the first folder's songs: one album again, at once.
    same = [{**entry, "title": f"North song {entry['track_number']}", "mtime": entry["mtime"] + 10,
             "duration_seconds": _length(f"North song {entry['track_number']}")}
            for entry in _songs(fixture, "Marrowind (South)", "South", 3)]
    save(root_id="repair-main", active_file_entries={entry["path"]: entry for entry in same})
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _folders_by_album(connection) == [["Marrowind (North)", "Marrowind (South)"]]
        assert _due(connection) == []


def test_live_a_family_still_being_matched_is_left_waiting_for_the_pass(library):  # noqa: F811
    from music_app.services.album_separation_drain import decide_own_marks

    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        _job(connection, library_id, solenium["id"], "queued")
        # A write of the family's songs while its matching job is queued: its own marks.
        connection.execute("update library.local_tracks set title = title || ' ' where album_id = %s",
                           (solenium["id"],))
        write_xid = connection.execute("select pg_current_xact_id()::text as xid").fetchone()["xid"]
        assert decide_own_marks(connection, MATCHING_ON) == ()
        connection.commit()
        assert len(_family(connection, library_id, solenium["album_key"])) == 1, "not split while matched"
        queued = "select waiting, marked_xid::text as xid from library.album_separation_due where library_id = %s and album_id = %s"
        marks = [dict(row) for row in connection.execute(queued, (library_id, solenium["id"])).fetchall()]
        assert {"waiting": True, "xid": write_xid} in marks, "queued again as the write's own, waiting for the match"
        # The match arrives: the family is due again for the pass.
        connection.execute("update ops.metadata_enrichment_jobs set state = 'succeeded', completed_at = now()"
                           " where library_id = %s", (library_id,))
        connection.commit()
        assert not all(row["waiting"] for row in connection.execute(queued, (library_id, solenium["id"])).fetchall())
        earlier = {row["xid"] for row in connection.execute(
            "select marked_xid::text as xid from library.album_separation_due").fetchall()}
        # Decided without matching: the same write separates it at once.
        connection.execute("update library.local_tracks set title = rtrim(title) where album_id = %s",
                           (solenium["id"],))
        assert decide_own_marks(connection, {"MUSICBRAINZ_ENRICHMENT_ENABLED": False})
        connection.commit()
        assert sorted(_family(connection, library_id, solenium["album_key"]).values()) == [9, 10]
        assert connection.execute(
            """select count(*) as due from library.album_separation_due due
               join library.local_albums albums on albums.id = due.album_id
               where due.library_id = %s and split_part(albums.album_key, '::part::', 1) = %s
                 and due.marked_xid::text <> all(%s)""", (library_id, solenium["album_key"], sorted(earlier))
            ).fetchone()["due"] == 0, "the split's own moves queue nothing for the pass"


def test_live_a_write_takes_only_the_marks_it_made_itself(library):  # noqa: F811
    from music_app.services.album_separation_drain import decide_own_marks

    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.album_separation_due where library_id = %s", (library_id,))
        connection.execute("""insert into library.album_separation_due (library_id, album_id, marked_xid)
                              values (%s, %s, '3'::xid8), (%s, %s, '4'::xid8)""",
                           (library_id, solenium["id"], library_id, solenium["id"]))
        connection.commit()
        connection.execute("update library.local_tracks set title = title || ' ' where album_id = %s",
                           (solenium["id"],))
        assert decide_own_marks(connection, {"MUSICBRAINZ_ENRICHMENT_ENABLED": False})
        connection.commit()
        left = connection.execute("""select marked_xid::text as xid from library.album_separation_due
                                     where library_id = %s and album_id = %s order by 1""",
                                  (library_id, solenium["id"])).fetchall()
        assert [row["xid"] for row in left] == ["3", "4"], "another writer's marks stay for the pass"


def test_live_a_write_that_queued_more_albums_than_the_limit_leaves_them_to_the_pass(
        watcher_repair_inventory, monkeypatch):
    from music_app.services import album_separation_drain

    fixture = watcher_repair_inventory
    fixture.seed(*_songs(fixture, "Marrowind (North)", "North", 3), *_songs(fixture, "Marrowind (South)", "South", 4))
    monkeypatch.setattr(album_separation_drain, "OWN_MARKS_LIMIT", 1)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        album_ids = [row["id"] for row in connection.execute(
            "select id from library.local_albums where lower(title) = 'marrowind' order by id").fetchall()]
        assert len(album_ids) == 2
        # A write that marks both albums (their songs' lengths by a millisecond, which decides nothing): more
        # than the limit, so it decides none of them itself.
        connection.execute("update library.local_tracks set duration_seconds = duration_seconds + 0.001"
                           " where album_id = any(%s)", (album_ids,))
        assert album_separation_drain.decide_own_marks(connection, fixture.config) == ()
        connection.commit()
        assert [row["album_id"] for row in _due(connection)] == album_ids, "left queued for the pass"
    album_separation_drain.drain(fixture.config, connect=isolatedPostgres._connect)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _due(connection) == [], "the pass decided them"
        assert _folders_by_album(connection) == [["Marrowind (North)"], ["Marrowind (South)"]]


def test_live_one_statement_finds_no_one_the_limit_and_one_over_the_limit_of_own_marks(
        watcher_repair_inventory, monkeypatch):
    """decide_own_marks's single read (_own_families_sql) on PostgreSQL: no marks, one, exactly OWN_MARKS_LIMIT
    and one more. Up to the limit the marks are decided and cleared; past it they stay queued for the pass."""
    from music_app.services import album_separation_drain

    fixture = watcher_repair_inventory
    fixture.seed(*(entry for index in range(3)
                   for entry in _songs(fixture, f"Limit {index}", f"L{index}", 2, album=f"Limit {index}")))
    monkeypatch.setattr(album_separation_drain, "OWN_MARKS_LIMIT", 2)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        ids = [row["id"] for row in connection.execute(
            "select id from library.local_albums where title like 'Limit %' order by id").fetchall()]
        assert len(ids) == 3
        connection.commit()
        assert album_separation_drain.decide_own_marks(connection, fixture.config) == ()
        assert _due(connection) == []
        connection.rollback()
        for count in (1, 2, 3):
            connection.execute("update library.local_tracks set title = title || ' ' where album_id = any(%s)",
                               (ids[:count],))
            assert [row["album_id"] for row in _due(connection)] == ids[:count]
            assert album_separation_drain.decide_own_marks(connection, fixture.config) == ()
            assert [row["album_id"] for row in _due(connection)] == ([] if count <= 2 else ids), count
            connection.rollback()


def test_live_a_failing_separation_read_leaves_the_write_committed_and_its_albums_queued(
        watcher_repair_inventory, monkeypatch):
    from music_app.services import album_separation_drain

    fixture = watcher_repair_inventory
    fixture.seed(*_songs(fixture, "Failing Read", "Failing", 2, album="Failing Read"))
    monkeypatch.setattr(album_separation_drain, "_own_families_sql", lambda: "select 1 / 0 as own_marks")
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        album_id = connection.execute(
            "select id from library.local_albums where title = 'Failing Read'").fetchone()["id"]
        connection.execute("update library.local_tracks set title = title || ' edited' where album_id = %s",
                           (album_id,))
        assert album_separation_drain.decide_own_marks(connection, fixture.config) == ()
        connection.commit()
        assert connection.execute(
            "select count(*) as edited from library.local_tracks where album_id = %s and title like '%% edited'",
            (album_id,)).fetchone()["edited"] == 2, "the write committed"
        assert [row["album_id"] for row in _due(connection)] == [album_id], "queued for the pass"


_XACT_ROWS = """select coalesce(sum(seq_tup_read + coalesce(idx_tup_fetch, 0)), 0)::bigint as read,
                         coalesce(sum(n_tup_ins + n_tup_upd + n_tup_del), 0)::bigint as written
                  from pg_stat_xact_user_tables"""


def test_live_the_decision_s_added_rows_for_one_20_and_1000_albums(watcher_repair_inventory, capsys):
    """The rows a write's own decision adds (this transaction's table statistics), for the common case of
    albums that do not separate: reported, and growing with the albums queued, never with the library."""
    from music_app.services.album_separation_drain import decide_own_marks

    fixture = watcher_repair_inventory
    sizes = (1, 20, 1000)
    entries = [entry for size in sizes for index in range(size)
               for entry in _songs(fixture, f"Size {size} Album {index}", f"S{size}A{index}", 2,
                                   album=f"Size {size} Album {index}")]
    fixture.seed(*entries)
    report = {}
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        connection.commit()
        before = connection.execute(_XACT_ROWS).fetchone()
        started = time.perf_counter()
        assert decide_own_marks(connection, {}) == ()
        nothing = connection.execute(_XACT_ROWS).fetchone()
        report[0] = (nothing["read"] - before["read"], nothing["written"] - before["written"],
                     round((time.perf_counter() - started) * 1000))
        connection.rollback()
        for size in sizes:
            ids = [row["id"] for row in connection.execute(
                "select id from library.local_albums where title like %(prefix)s order by id",
                {"prefix": f"Size {size} Album %"}).fetchall()]
            assert len(ids) == size
            # Queue exactly these albums in this transaction, as a write's triggers do.
            connection.execute("""update library.local_tracks set title = title || ' '
                                  where album_id = any(%(ids)s::bigint[])""", {"ids": ids})
            before = connection.execute(_XACT_ROWS).fetchone()
            started = time.perf_counter()
            assert decide_own_marks(connection, {}) == ()
            elapsed = time.perf_counter() - started
            after = connection.execute(_XACT_ROWS).fetchone()
            assert _due(connection) == []
            connection.rollback()
            report[size] = (after["read"] - before["read"], after["written"] - before["written"], round(elapsed * 1000))
    with capsys.disabled():
        print("\nseparation in the write (rows read, rows written, ms): "
              + "; ".join(f"{size} albums: {read}, {written}, {ms}" for size, (read, written, ms) in report.items()))
    total_albums = 1 + 20 + 1000
    assert report[0][0] <= 5, "nothing queued: one indexed read"
    # Per album: its family's tracks and files, and its marks: far below the library's 1,021 albums each.
    assert report[1][0] < 100 and report[20][0] < 20 * 100 and report[1000][0] < 1000 * 100
    assert report[20][0] < total_albums * 2, "20 albums never read the library"
