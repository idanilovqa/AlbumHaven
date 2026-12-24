"""A bonus-only join through real scans on isolated PostgreSQL: the pass applies it and publishes it at once (the
bonus songs are the main album's in the gallery, the empty bonus album row stays and is listed nowhere), a full
scan keeps it, a join the user took apart stays apart through the pass and a full scan, and a main album retagged
to another title ends the join with a Log History line."""
from __future__ import annotations

from tests.e2e.support import isolatedPostgres
from tests.py.test_album_bonus_join_apply_live import _logged, _on, _songs, _stored
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from music_app.services.album_bonus_joins import songs_signature
from music_app.services.album_separation_drain import drain


def _entries(fixture, album, count, *, folder=None, mtime=0.0):
    entries = []
    for number in range(1, count + 1):
        entry = fixture.entry(f"Library/{folder or album}/{number:02}.flac", album=album)
        entry.update(title=f"{album} song {number}", track_number=number, duration_seconds=200 + number)
        entry["mtime"] += mtime
        entries.append(entry)
    return entries


def _rescan(fixture, *changed, mtime=3.0):
    """A full rescan as the scanner makes it: from the stored scan cache (load_snapshot), with the changed files
    read again."""
    loaded, _last_scan, _relations, _built_at, error = fixture.adapter.load_snapshot("watcher-repair")
    assert error is None
    entries = {**loaded, **{entry["path"]: entry for entry in changed}}
    fixture.adapter.save_snapshot(entries, "watcher-repair", mtime,
                                  observed_library_root_ids={root["id"] for root in fixture.roots})


def _albums(connection, *titles):
    return {row["title"]: {"id": row["id"], "album_key": row["album_key"], "library_id": row["library_id"],
                           "track_ids": [int(value) for value in row["track_ids"] or []]}
            for row in connection.execute(
                "select albums.id, albums.album_key, albums.library_id, albums.title,"
                " array_agg(tracks.id order by tracks.id) filter (where tracks.id is not null) as track_ids"
                " from library.local_albums albums left join library.local_tracks tracks on tracks.album_id = albums.id"
                " where albums.title = any(%s) group by albums.id", (list(titles),)).fetchall()}


def _join(fixture):
    """The two albums scanned and a decided join between them, applied by the pass."""
    main_entries, bonus_entries = _entries(fixture, "Solenium", 3), _entries(fixture, "Solenium Extras", 2)
    fixture.seed(*main_entries, *bonus_entries)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        albums = _albums(connection, "Solenium", "Solenium Extras")
        main, bonus = albums["Solenium"], albums["Solenium Extras"]
        library_id = main["library_id"]
        connection.execute("""insert into library.album_bonus_joins (library_id, bonus_album_key, state,
              main_album_key, release_mbid, bonus_track_ids, bonus_signature, main_signature)
            values (%s, %s, 'joined', %s, gen_random_uuid(), %s, %s, %s)""",
            (library_id, bonus["album_key"], main["album_key"], bonus["track_ids"],
             songs_signature(_songs(connection, bonus["track_ids"])),
             songs_signature(_songs(connection, main["track_ids"]))))
        connection.commit()
    drain(fixture.config, connect=isolatedPostgres._connect)
    return main_entries, bonus_entries, library_id, main, bonus


def _gallery(connection, library_id, *keys):
    return {row["album_key"] for row in connection.execute(
        "select distinct album_key from library.gallery_membership_entries where library_id = %s"
        " and album_key = any(%s)", (library_id, list(keys))).fetchall()}


def test_live_a_join_is_published_at_once_and_a_full_scan_keeps_it(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, bonus["track_ids"]) == {main["album_key"]}
        assert _albums(connection, "Solenium Extras")["Solenium Extras"]["id"] == bonus["id"], "the row stays"
        assert _gallery(connection, library_id, main["album_key"], bonus["album_key"]) == {main["album_key"]}
        assert len(_logged(connection, library_id, "album_bonus_join")) == 1

    _rescan(fixture)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, bonus["track_ids"]) == {main["album_key"]}, "a full scan keeps the join"
        assert _gallery(connection, library_id, main["album_key"], bonus["album_key"]) == {main["album_key"]}
        assert _albums(connection, "Solenium")["Solenium"]["id"] == main["id"]


def test_live_a_join_taken_apart_stays_apart_through_the_pass_and_a_full_scan(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        connection.execute("update library.album_bonus_joins set state = 'apart', reason = 'user_apart'"
                           " where library_id = %s and bonus_album_key = %s", (library_id, bonus["album_key"]))
        connection.commit()
    drain(fixture.config, connect=isolatedPostgres._connect)
    _rescan(fixture)
    drain(fixture.config, connect=isolatedPostgres._connect)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        assert _albums(connection, "Solenium Extras")["Solenium Extras"]["id"] == bonus["id"], "same album id"
        assert _gallery(connection, library_id, main["album_key"], bonus["album_key"]) == {
            main["album_key"], bonus["album_key"]}
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["reason"], stored["applied_at"]) == ("apart", "user_apart", None)


def test_live_a_main_album_retagged_to_another_title_ends_the_join_with_a_log_line(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)
    retagged = [{**entry, "album": "Solenium (Remaster)", "mtime": entry["mtime"] + 10} for entry in main_entries]

    _rescan(fixture, *retagged)
    drain(fixture.config, connect=isolatedPostgres._connect)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        assert _albums(connection, "Solenium Extras")["Solenium Extras"]["id"] == bonus["id"]
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["reason"]) == ("apart", "album_changed")
        (ended,) = _logged(connection, library_id, "album_bonus_join_ended")
        assert ended["album"] == "Solenium Extras" and "renamed or removed" in ended["message"]
