"""A bonus-only join through real scans on isolated PostgreSQL: the pass applies it and publishes it at once (the
bonus songs are the main album's in the gallery, the empty bonus album row stays and is listed nowhere), a full
scan keeps it, a join the user took apart stays apart through the pass and a full scan, a main album retagged
to another title, by Edit Tags or outside the app, keeps its joined songs, one whose files are gone ends the join with
a Log History line, and Undo from Log History puts the songs back on their own album in one published change that
stays apart."""
from __future__ import annotations

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_album_bonus_join_apply_live import _logged, _on, _songs, _stored
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation,
    _finish_live_startup,
    watcher_repair_inventory,
)
from music_app.services.album_bonus_joins import songs_signature
from music_app.services.album_separation_drain import drain


def _entries(fixture, album, count, *, folder=None, mtime=0.0, songs=None, seconds=200):
    entries = []
    for number in range(1, count + 1):
        entry = fixture.entry(f"Library/{folder or album}/{number:02}.flac", album=album)
        entry.update(title=f"{songs or album} song {number}", track_number=number, duration_seconds=seconds + number)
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


def _join(fixture, *others, bonus_title="Solenium Extras", bonus_disc=None, bonus_songs=None, bonus_seconds=200):
    """The two albums scanned (with any ``others``) and a decided join between them, applied by the pass. The bonus
    songs are named after their album, or after ``bonus_songs``."""
    main_entries = _entries(fixture, "Solenium", 3)
    bonus_entries = _entries(fixture, bonus_title, 2, songs=bonus_songs, seconds=bonus_seconds)
    fixture.seed(*main_entries, *bonus_entries, *others)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        albums = _albums(connection, "Solenium", bonus_title)
        main, bonus = albums["Solenium"], albums[bonus_title]
        library_id = main["library_id"]
        _decide(connection, main, bonus, bonus_disc)
    drain(fixture.config, connect=isolatedPostgres._connect)
    return main_entries, bonus_entries, library_id, main, bonus


def _decide(connection, main, bonus, bonus_disc=None):
    connection.execute("""insert into library.album_bonus_joins (library_id, bonus_album_key, state,
          main_album_key, release_mbid, bonus_track_ids, bonus_signature, main_signature, bonus_disc)
        values (%s, %s, 'joined', %s, gen_random_uuid(), %s, %s, %s, %s)""",
        (main["library_id"], bonus["album_key"], main["album_key"], bonus["track_ids"],
         songs_signature(_songs(connection, bonus["track_ids"])),
         songs_signature(_songs(connection, main["track_ids"])), bonus_disc))
    connection.commit()


def _part_albums(connection, main):
    return [row["album_key"] for row in connection.execute(
        "select album_key from library.local_albums where library_id = %s and starts_with(album_key, %s)",
        (main["library_id"], f"{main['album_key']}::part::")).fetchall()]


def _save_changed(fixture, entry):
    """The save of one changed file, as the watcher makes it."""
    changed = {**entry, "mtime": entry["mtime"] + 1}
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={changed["path"]: changed})


def _split_off(fixture, library_id, main, bonus):
    """The joined songs on a part album of the main album, as the folder rule left them while it did not know the
    songs of a join; returns that album's key."""
    part_key = f"{main['album_key']}::part::0123456789ab"
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        connection.execute("select library.move_album_part_tracks(%s, %s::bigint[], %s::text[])",
                           (library_id, bonus["track_ids"], [part_key] * len(bonus["track_ids"])))
        connection.commit()
        assert _on(connection, bonus["track_ids"]) == {part_key}
    return part_key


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


def test_live_a_scan_that_read_its_files_before_the_join_keeps_it(watcher_repair_inventory):
    """The app's scan saves again from the file entries it holds in memory, read before the pass applied the join:
    the songs are the main album's when that save is done, and Log History holds the join's one line."""
    fixture = watcher_repair_inventory
    before = _entries(fixture, "Solenium", 3) + _entries(fixture, "Solenium Extras", 2)
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)
    assert all("album_join_bonus_key" not in entry for entry in before), "the scan knows nothing of the join"

    fixture.adapter.save_snapshot({entry["path"]: entry for entry in before}, "watcher-repair", 3.0,
                                  observed_library_root_ids={root["id"] for root in fixture.roots})

    for step in ("the save itself", "the pass after it"):
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            assert _on(connection, bonus["track_ids"]) == {main["album_key"]}, step
            stored = _stored(connection, library_id, bonus)
            assert stored["state"] == "joined" and stored["applied_at"] is not None, step
            assert len(_logged(connection, library_id, "album_bonus_join")) == 1, step
            assert _logged(connection, library_id, "album_bonus_join_ended") == [], step
        drain(fixture.config, connect=isolatedPostgres._connect)
        _finish_live_reconciliation(fixture.config)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _gallery(connection, library_id, main["album_key"], bonus["album_key"]) == {main["album_key"]}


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


@pytest.mark.parametrize("bonus_seconds", [200, 300], ids=["songs as long as the album's", "songs of other lengths"])
def test_live_a_main_album_retagged_outside_the_app_keeps_its_joined_songs(watcher_repair_inventory, bonus_seconds):
    """A rescan finds the main album's files under another album title: the join follows it in the scan's own save,
    and the join's Undo still works on the album under its new title."""
    fixture = watcher_repair_inventory
    main_entries, _bonus_entries, library_id, main, bonus = _join(
        fixture, bonus_title="Night Ferry", bonus_disc=2, bonus_seconds=bonus_seconds)
    retagged = [{**entry, "album": "Solenium Harbour", "mtime": entry["mtime"] + 10} for entry in main_entries]

    _rescan(fixture, *retagged)
    drain(fixture.config, connect=isolatedPostgres._connect)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        albums = _albums(connection, "Solenium", "Solenium Harbour")
        assert set(albums) == {"Solenium Harbour"}, "the album its songs left is no empty row"
        renamed = albums["Solenium Harbour"]
        assert _on(connection, [*main["track_ids"], *bonus["track_ids"]]) == {renamed["album_key"]}
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["main_album_key"], stored["bonus_disc"]) == ("joined", renamed["album_key"], 2)
        (joined,) = _logged(connection, library_id, "album_bonus_join")
        assert _logged(connection, library_id, "album_bonus_join_ended") == []
    _finish_live_startup(fixture.config)  # the scan's own publication of its changed inventory
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _gallery(connection, library_id, main["album_key"], renamed["album_key"], bonus["album_key"]) == {
            renamed["album_key"]}, "one card, under the new title"

    assert _undo(fixture, joined["undo_ref"]) == {"undone": True}
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        (undone,) = _logged(connection, library_id, "album_bonus_join_undo")
        assert undone["count"] == 2

    # Renamed once more, the album does not take back what the user separated.
    _rescan(fixture, *({**entry, "album": "Solenium Dock", "mtime": entry["mtime"] + 10} for entry in retagged))
    drain(fixture.config, connect=isolatedPostgres._connect)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        assert _stored(connection, library_id, bonus)["reason"] == "user_apart"


@pytest.mark.parametrize("bonus_files_too", [True, False], ids=["every file", "its own files"])
def test_live_an_edit_tags_rename_of_the_joined_album_takes_the_bonus_songs_with_it(
        watcher_repair_inventory, bonus_files_too):
    """Through the real save, the album under its new title still holds its joined songs, whether or not their files
    got the title too (an extra disc without a name of its own does), and the join stands."""
    from music_app.services.gallery_projection_postgres import drain_journaled_relations

    fixture = watcher_repair_inventory
    main_entries, bonus_entries, library_id, main, bonus = _join(fixture)
    listed = [*main_entries, *(bonus_entries if bonus_files_too else ())]
    renamed = {entry["path"]: {**entry, "album": "Solenium II"} for entry in listed}

    fixture.adapter.persist_structural_tag_edit(
        changed_paths=set(renamed), previous_file_entries={entry["path"]: entry for entry in listed},
        updated_file_entries=renamed, changed_field_names={"album"})
    drain_journaled_relations(fixture.config)
    drain(fixture.config, connect=isolatedPostgres._connect)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        albums = _albums(connection, "Solenium", "Solenium Extras", "Solenium II")
        assert set(albums) == {"Solenium II", "Solenium Extras"}, "no empty row of the old title"
        assert albums["Solenium Extras"]["track_ids"] == [], "the joined album's row, kept for its Undo"
        assert sorted(albums["Solenium II"]["track_ids"]) == sorted([*main["track_ids"], *bonus["track_ids"]])
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["main_album_key"]) == ("joined", albums["Solenium II"]["album_key"])
        assert stored["applied_at"] is not None and _logged(connection, library_id, "album_bonus_join_ended") == []
        assert _gallery(connection, library_id, main["album_key"], bonus["album_key"],
                        albums["Solenium II"]["album_key"]) == {albums["Solenium II"]["album_key"]}

    _rescan(fixture)
    drain(fixture.config, connect=isolatedPostgres._connect)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        albums = _albums(connection, "Solenium", "Solenium Extras", "Solenium II")
        assert "Solenium" not in albums and albums["Solenium Extras"]["track_ids"] == []
        assert _stored(connection, library_id, bonus)["state"] == "joined"


@pytest.mark.parametrize("songs_retitled_first", [False, True])
def test_live_a_join_stands_through_new_song_titles_and_the_albums_new_title_in_saves_of_changed_files(
        watcher_repair_inventory, songs_retitled_first):
    """The save of the files that changed, as the watcher makes it. A joined album whose songs got new titles since the
    decision keeps its joined songs, in each of those saves and under its own new title."""
    fixture = watcher_repair_inventory
    main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)
    everything = sorted([*main["track_ids"], *bonus["track_ids"]])
    for entry in main_entries if songs_retitled_first else ():
        entry.update(title=f"{entry['title']} again", mtime=entry["mtime"] + 1)
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id="repair-main", active_file_entries={entry["path"]: entry})
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            assert _stored(connection, library_id, bonus)["applied_at"] is not None, entry["title"]
            assert _on(connection, everything) == {main["album_key"]}, entry["title"]

    fixture.adapter.persist_targeted_inventory_mutation(root_id="repair-main", active_file_entries={
        entry["path"]: {**entry, "album": "Solenium Harbour", "mtime": entry["mtime"] + 1} for entry in main_entries})

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        albums = _albums(connection, "Solenium", "Solenium Extras", "Solenium Harbour")
        assert sorted(albums["Solenium Harbour"]["track_ids"]) == everything, "in the save itself, no pass run"
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["main_album_key"]) == ("joined", albums["Solenium Harbour"]["album_key"])
        assert stored["applied_at"] is not None and _logged(connection, library_id, "album_bonus_join_ended") == []


def test_live_a_joined_disc_numbered_like_its_album_with_songs_of_other_lengths_stays_through_a_save(
        watcher_repair_inventory):
    """A bonus disc numbered from 1, as its album is, whose songs share no title and no length with the album's: two
    folders that would be two albums by the folder rule. Joined, they stay one through the save of a changed file."""
    fixture = watcher_repair_inventory
    main_entries, _bonus_entries, library_id, main, bonus = _join(fixture, bonus_seconds=300)
    everything = sorted([*main["track_ids"], *bonus["track_ids"]])
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, everything) == {main["album_key"]}, "joined"

    _save_changed(fixture, main_entries[0])

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, everything) == {main["album_key"]}, "no part album for the joined songs"
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["applied_at"] is not None) == ("joined", True)
        assert _logged(connection, library_id, "album_bonus_join_ended") == []


def test_live_a_disc_joined_to_an_album_that_is_itself_a_part_album_stays_on_it(watcher_repair_inventory):
    """Two folders tagged as one album hold different songs, so one of them is a part album. A bonus disc joined to
    that part album, numbered as it is and with other songs, stays on it through the pass and a save."""
    fixture = watcher_repair_inventory
    first = _entries(fixture, "Solenium", 3)
    second = _entries(fixture, "Solenium", 3, folder="Solenium Harbour Session", songs="Harbour", seconds=400)
    extras = _entries(fixture, "Solenium Extras", 2, seconds=300)
    fixture.seed(*first, *second, *extras)
    drain(fixture.config, connect=isolatedPostgres._connect)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        rows = connection.execute(
            "select albums.id, albums.album_key, albums.library_id, albums.title,"
            " array_agg(tracks.id order by tracks.id) as track_ids"
            " from library.local_albums albums join library.local_tracks tracks on tracks.album_id = albums.id"
            " where albums.title = any(%s) group by albums.id", (["Solenium", "Solenium Extras"],)).fetchall()
        (main,) = [row for row in rows if "::part::" in row["album_key"]]
        (bonus,) = [row for row in rows if row["title"] == "Solenium Extras"]
        assert len(rows) == 3, "the two folders are two albums"
        own = second if "Harbour" in _songs(connection, main["track_ids"])[0]["title"] else first
        _decide(connection, main, bonus)
    drain(fixture.config, connect=isolatedPostgres._connect)
    everything = sorted([*main["track_ids"], *bonus["track_ids"]])

    for step in ("the pass", "a save of one of its files"):
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            assert _on(connection, everything) == {main["album_key"]}, step
            stored = _stored(connection, main["library_id"], bonus)
            assert (stored["state"], stored["applied_at"] is not None) == ("joined", True), step
            assert _logged(connection, main["library_id"], "album_bonus_join_ended") == [], step
        _save_changed(fixture, own[0])


@pytest.mark.parametrize("by", ["a save of a file of the album", "a full rescan"])
def test_live_joined_songs_found_on_a_part_album_of_their_main_album_go_back_onto_it(watcher_repair_inventory, by):
    """The state the folder rule left before it knew a join's songs: the join applied, its songs on a part album of
    the main album. The next save of the album, or a full rescan, puts them on the main album again; the part album
    is gone and the join was never ended."""
    fixture = watcher_repair_inventory
    main_entries, _bonus_entries, library_id, main, bonus = _join(fixture, bonus_seconds=300)
    _split_off(fixture, library_id, main, bonus)

    if by == "a full rescan":
        _rescan(fixture)
    else:
        _save_changed(fixture, main_entries[0])
    drain(fixture.config, connect=isolatedPostgres._connect)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, [*main["track_ids"], *bonus["track_ids"]]) == {main["album_key"]}
        assert _part_albums(connection, main) == [], "the part album left empty is no album"
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["applied_at"] is not None) == ("joined", True)
        assert len(_logged(connection, library_id, "album_bonus_join")) == 1
        assert _logged(connection, library_id, "album_bonus_join_ended") == []


def _one_time_pass(fixture, monkeypatch):
    """The one-time pass over the stored joins, run once more, then the separation pass it wakes."""
    from music_app.services import album_bonus_join_queue_pass as queue_pass
    from music_app.services import album_separation_drain

    monkeypatch.setattr(album_separation_drain, "queue_drain", lambda _config: None)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        connection.execute("delete from library.one_time_grouping_passes where pass = 'bonus_joins'")
        result = queue_pass.apply(connection, fixture.config, report=lambda _line: None)
    drain(fixture.config, connect=isolatedPostgres._connect)
    return result


def _end(fixture, library_id, bonus, reason):
    """The record as it is after the join ended."""
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        connection.execute(
            "update library.album_bonus_joins set state = 'apart', reason = %s, applied_at = null,"
            " main_album_id = null, main_track_ids = null where library_id = %s and bonus_album_key = %s",
            (reason, library_id, bonus["album_key"]))
        connection.commit()


def test_live_the_one_time_pass_puts_split_off_songs_of_an_applied_join_on_their_main_album(
        watcher_repair_inventory, monkeypatch):
    """No save and no rescan: the one-time pass queues the applied join whose songs are on a part album."""
    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture, bonus_seconds=300)
    _split_off(fixture, library_id, main, bonus)

    result = _one_time_pass(fixture, monkeypatch)

    assert (result["ready"], result["queued"]) == (True, 1)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, [*main["track_ids"], *bonus["track_ids"]]) == {main["album_key"]}
        assert _part_albums(connection, main) == [], "the part album left empty is no album"
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["applied_at"] is not None) == ("joined", True)
        assert _logged(connection, library_id, "album_bonus_join_ended") == []
    # A join standing as it should is not queued again.
    assert _one_time_pass(fixture, monkeypatch)["queued"] == 0


def test_live_the_one_time_pass_restores_a_join_the_split_ended(watcher_repair_inventory, monkeypatch):
    """A join the split ended as "album changed", all its songs still on the part album: the one-time pass makes it
    the applied join it was, and its songs are on the main album again, the part album gone."""
    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture, bonus_seconds=300)
    _split_off(fixture, library_id, main, bonus)
    _end(fixture, library_id, bonus, "album_changed")

    assert _one_time_pass(fixture, monkeypatch)["queued"] == 1

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, [*main["track_ids"], *bonus["track_ids"]]) == {main["album_key"]}
        assert _part_albums(connection, main) == [], "the part album left empty is no album"
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["reason"], stored["applied_at"] is not None) == ("joined", None, True)
        assert stored["main_album_id"] == main["id"]


@pytest.mark.parametrize("case", ["the user took it apart", "apart for another reason", "one song is elsewhere",
                                  "its songs changed since", "its main album is gone"])
def test_live_the_one_time_pass_leaves_every_other_join_that_is_apart_as_it_is(
        watcher_repair_inventory, monkeypatch, case):
    """Only the fault's own trace is restored. A join the user took apart, one apart for another reason, one with a
    song that is not on the part album, one whose songs are no longer those decided, and one whose main album no
    longer exists keep their record, and their songs stay where they are."""
    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture, bonus_seconds=300)
    _split_off(fixture, library_id, main, bonus)
    reason = {"the user took it apart": "user_apart", "apart for another reason": "songs_overlap"}.get(
        case, "album_changed")
    _end(fixture, library_id, bonus, reason)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        if case == "one song is elsewhere":
            connection.execute("select library.move_album_part_tracks(%s, %s::bigint[], %s::text[])",
                               (library_id, bonus["track_ids"][:1], [bonus["album_key"]]))
        elif case == "its songs changed since":
            connection.execute("update library.local_tracks set title = 'Another Title' where id = %s",
                               (bonus["track_ids"][0],))
        elif case == "its main album is gone":
            connection.execute("update library.album_bonus_joins set main_album_key = main_album_key || ' gone'"
                               " where library_id = %s and bonus_album_key = %s", (library_id, bonus["album_key"]))
        connection.commit()

    def places(connection):
        # The folder rule names the part album after its folders, so only "a part album of the main album" is told.
        return sorted("a part album" if key.startswith(f"{main['album_key']}::part::") else key
                      for key in _on(connection, bonus["track_ids"]))

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        before = places(connection)
        assert "a part album" in before and main["album_key"] not in before

    assert _one_time_pass(fixture, monkeypatch)["queued"] == 0

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert places(connection) == before
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["reason"], stored["applied_at"]) == ("apart", reason, None)


def test_live_songs_of_a_join_the_split_ended_are_their_own_album_again_after_a_full_rescan(watcher_repair_inventory):
    """The split also ended joins as "album changed", their songs left on the part album. A full rescan groups those
    songs by their tags, on their own album; the stored record stays as it is until matching decides it again."""
    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture, bonus_seconds=300)
    _split_off(fixture, library_id, main, bonus)
    _end(fixture, library_id, bonus, "album_changed")

    _rescan(fixture)
    drain(fixture.config, connect=isolatedPostgres._connect)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        assert _on(connection, main["track_ids"]) == {main["album_key"]}
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["reason"], stored["source"]) == ("apart", "album_changed", "musicbrainz")


def test_live_a_main_album_whose_own_files_are_gone_gives_the_bonus_songs_their_album_back(watcher_repair_inventory):
    """The main album's files removed while joined: the bonus songs do not stay under its title. The scan that
    finds them gone ends the join in the same change. The main album is then an album whose files are missing, as
    any other: the gallery keeps it only as that."""
    fixture = watcher_repair_inventory
    main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)
    loaded, _last_scan, _relations, _built_at, error = fixture.adapter.load_snapshot("watcher-repair")
    assert error is None
    gone = {entry["path"] for entry in main_entries}

    fixture.adapter.save_snapshot({path: entry for path, entry in loaded.items() if path not in gone},
                                  "watcher-repair", 3.0, observed_library_root_ids={root["id"] for root in fixture.roots})
    drain(fixture.config, connect=isolatedPostgres._connect)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        assert _albums(connection, "Solenium Extras")["Solenium Extras"]["id"] == bonus["id"], "the same album"
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["reason"], stored["applied_at"]) == ("apart", "album_changed", None)
        (ended,) = _logged(connection, library_id, "album_bonus_join_ended")
        assert ended["album"] == "Solenium Extras" and "on their own album again" in ended["message"]
    _finish_live_reconciliation(fixture.config)  # the scan's own publication of its changed inventory
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert {(row["album_key"], row["missing"]) for row in connection.execute(
            "select distinct album_key, payload ? 'missing_album_key' as missing"
            " from library.gallery_membership_entries where library_id = %s and album_key = any(%s)",
            (library_id, [main["album_key"], bonus["album_key"]])).fetchall()} == {
                (bonus["album_key"], False), (main["album_key"], True)}


def test_live_undo_from_log_history_puts_the_songs_back_at_once_and_they_stay_apart(watcher_repair_inventory):
    import asyncio

    from music_app.services.musicbrainz_history_undo import HistoryUndo

    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        (joined,) = _logged(connection, library_id, "album_bonus_join")
    undo = HistoryUndo(fixture.config, connect=isolatedPostgres._connect)

    shown = undo.assess(joined["undo_ref"])
    assert (shown["state"], shown["questions"]) == ("ready", []), "no question: it moves no file"
    assert asyncio.run(undo.undo(joined["undo_ref"], actor_account_id=None)) == {"undone": True}

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}, "back at once, no pass run"
        assert _albums(connection, "Solenium Extras")["Solenium Extras"]["id"] == bonus["id"], "the same album"
        assert _gallery(connection, library_id, main["album_key"], bonus["album_key"]) == {
            main["album_key"], bonus["album_key"]}, "published in the same change"
        (undone,) = _logged(connection, library_id, "album_bonus_join_undo")
        assert undone["album"] == "Solenium Extras" and undone["count"] == 2
        assert _logged(connection, library_id, "album_bonus_join_ended") == [], "one line for one undo"
    assert undo.assess(joined["undo_ref"])["state"] == "undone"
    assert asyncio.run(undo.undo(joined["undo_ref"], actor_account_id=None)) == {"undone": True}

    drain(fixture.config, connect=isolatedPostgres._connect)
    _rescan(fixture)
    drain(fixture.config, connect=isolatedPostgres._connect)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        assert _stored(connection, library_id, bonus)["reason"] == "user_apart"


@pytest.mark.parametrize("lost", [False, True], ids=["the scan keeps its credits", "an earlier scan took them"])
def test_live_undo_after_a_full_scan_puts_the_album_back_on_its_artist(watcher_repair_inventory, lost):
    """A full scan names only the albums that hold files. The joined album holds none, and lost its credits: after
    Undo it had its songs and was on no artist in the Gallery."""
    from music_app.services import gallery_membership_catch_up, relation_projection_postgres
    from tests.py.live_route_scans import settle_background_writes

    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)

    def credits(connection):
        return {(row["artist_id"], row["featured_kind"]) for row in connection.execute(
            "select artist_id, featured_kind from library.local_album_featured_artists where album_id = %s",
            (bonus["id"],)).fetchall()}

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        before = credits(connection)
        (joined,) = _logged(connection, library_id, "album_bonus_join")
        assert before
    _rescan(fixture)
    relation_projection_postgres.ensure_relation_projection_ready(fixture.config, connect=isolatedPostgres._connect)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert credits(connection) == before, "the scan leaves the joined album's credits"
        if lost:
            connection.execute("delete from library.local_album_featured_artists where album_id = %s", (bonus["id"],))
            connection.commit()

    assert _undo(fixture, joined["undo_ref"]) == {"undone": True}
    settle_background_writes()
    gallery_membership_catch_up.wait_for_background_work()

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert credits(connection) == before
        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        assert _gallery(connection, library_id, main["album_key"], bonus["album_key"]) == {
            main["album_key"], bonus["album_key"]}


def test_live_undo_of_a_join_whose_songs_already_left_says_that_nothing_moved(watcher_repair_inventory):
    """The bonus songs' tracks are gone while the join still reads applied: Undo takes the join apart, the record
    stops being applied, and its Log History line counts no song as put back."""
    import asyncio

    from music_app.services.musicbrainz_history_undo import HistoryUndo

    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, _main, bonus = _join(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        (joined,) = _logged(connection, library_id, "album_bonus_join")
    # The app's own role never deletes a track itself: the removals run in functions of the migration role.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("delete from library.local_tracks where id = any(%s)", (bonus["track_ids"],))
        connection.commit()
    undo = HistoryUndo(fixture.config, connect=isolatedPostgres._connect)

    assert asyncio.run(undo.undo(joined["undo_ref"], actor_account_id=None)) == {"undone": True}

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        stored = _stored(connection, library_id, bonus)
        assert (stored["state"], stored["reason"]) == ("apart", "user_apart")
        assert (stored["applied_at"], stored["carried"]) == (None, None), "no longer applied"
        (undone,) = _logged(connection, library_id, "album_bonus_join_undo")
        assert undone["count"] == 0 and " again, apart" not in undone["message"], "no song is said to be back"
        assert "nothing was moved" in undone["message"].casefold()


def test_live_undo_is_refused_when_the_bonus_album_row_is_gone_and_changes_nothing(watcher_repair_inventory):
    """The bonus songs are on the joined album and their own album's row is gone: there is no album to give them
    back to, so Undo says so and leaves the join, the songs and Log History as they are."""
    import asyncio

    from music_app.services import musicbrainz_history_undo
    from music_app.services.musicbrainz_history_undo import HistoryUndo

    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        (joined,) = _logged(connection, library_id, "album_bonus_join")
        connection.execute("delete from library.local_albums where id = %s", (bonus["id"],))
        connection.commit()
    undo = HistoryUndo(fixture.config, connect=isolatedPostgres._connect)

    refused = asyncio.run(undo.undo(joined["undo_ref"], actor_account_id=None))

    assert refused != {"undone": True}
    assert musicbrainz_history_undo.BONUS_ALBUM_GONE in str(refused)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        stored = _stored(connection, library_id, bonus)
        assert stored["state"] == "joined" and stored["applied_at"] is not None, "the join is as it was"
        assert _on(connection, bonus["track_ids"]) == {main["album_key"]}
        assert _logged(connection, library_id, "album_bonus_join_undo") == []


def _undo(fixture, undo_ref):
    import asyncio

    from music_app.services.musicbrainz_history_undo import HistoryUndo

    return asyncio.run(HistoryUndo(fixture.config, connect=isolatedPostgres._connect).undo(
        undo_ref, actor_account_id=None))


def test_live_undo_is_refused_for_songs_without_file_rows_when_the_bonus_album_row_is_gone(watcher_repair_inventory):
    """The refusal goes by the songs, not by their files: bonus songs on the joined album with no file row are
    still songs with no album to go back to."""
    from music_app.services import musicbrainz_history_undo

    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        (joined,) = _logged(connection, library_id, "album_bonus_join")
        connection.execute("delete from library.local_track_files where track_id = any(%s)", (bonus["track_ids"],))
        connection.execute("delete from library.local_albums where id = %s", (bonus["id"],))
        connection.commit()

    assert _undo(fixture, joined["undo_ref"]) == {"refused": musicbrainz_history_undo.BONUS_ALBUM_GONE}

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _stored(connection, library_id, bonus)["state"] == "joined"
        assert _on(connection, bonus["track_ids"]) == {main["album_key"]}
        assert _logged(connection, library_id, "album_bonus_join_undo") == []


def test_live_undo_counts_songs_not_files(watcher_repair_inventory):
    """A bonus song held in two files is one song in the Undo's line."""
    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, _main, bonus = _join(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        (joined,) = _logged(connection, library_id, "album_bonus_join")
        connection.execute("""insert into library.local_track_files (track_id, library_root_id, private_path, metadata)
            select track_id, library_root_id, private_path || '.copy.flac', metadata
            from library.local_track_files where track_id = %s limit 1""", (bonus["track_ids"][0],))
        connection.commit()

    assert _undo(fixture, joined["undo_ref"]) == {"undone": True}

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        (undone,) = _logged(connection, library_id, "album_bonus_join_undo")
        assert undone["count"] == 2 and undone["message"].startswith("2 bonus songs are on")
        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}


def test_live_undo_gives_the_songs_back_from_a_main_album_that_got_another_key(watcher_repair_inventory):
    """The main album was re-keyed and the pass has not run since: Undo still moves the songs back, and says so."""
    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        (joined,) = _logged(connection, library_id, "album_bonus_join")
        connection.execute("update library.local_albums set album_key = album_key || ' (canonical)' where id = %s",
                           (main["id"],))
        connection.commit()

    assert _undo(fixture, joined["undo_ref"]) == {"undone": True}

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        (undone,) = _logged(connection, library_id, "album_bonus_join_undo")
        assert undone["count"] == 2
        stored = _stored(connection, library_id, bonus)
        assert (stored["reason"], stored["applied_at"]) == ("user_apart", None)
    drain(fixture.config, connect=isolatedPostgres._connect)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}, "the queued pass leaves them there"


def test_live_undo_after_the_joined_album_was_renamed_names_the_album_the_songs_are_on(watcher_repair_inventory):
    """Edit Tags renamed the joined album, the bonus songs with it: they are that album's songs now. Undo moves
    none, and its line names the album they are on instead of saying they left the joined album."""
    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        (joined,) = _logged(connection, library_id, "album_bonus_join")
        renamed = connection.execute("""insert into library.local_albums (library_id, artist_id, album_key, title)
            select library_id, artist_id, album_key || ' ii', 'Solenium II' from library.local_albums where id = %s
            returning id, album_key""", (main["id"],)).fetchone()
        connection.execute("update library.local_tracks set album_id = %s where album_id = %s",
                           (renamed["id"], main["id"]))
        connection.execute("""update library.local_track_files set metadata = jsonb_set(
              metadata, '{scan_cache,file_entry,album}', '"Solenium II"')
            where track_id = any(%s)""", (bonus["track_ids"],))
        connection.commit()

    assert _undo(fixture, joined["undo_ref"]) == {"undone": True}

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, bonus["track_ids"]) == {renamed["album_key"]}, "where their tags put them"
        (undone,) = _logged(connection, library_id, "album_bonus_join_undo")
        assert undone["count"] == 0
        assert "Solenium II" in undone["message"] and "any more" not in undone["message"]


@pytest.mark.parametrize("entry", ["the earlier join", "the later join"])
@pytest.mark.parametrize("ended", [False, True], ids=["before the pass", "after the pass"])
def test_live_songs_joined_twice_go_back_for_good_from_either_log_history_entry(watcher_repair_inventory, entry, ended):
    """The same songs were joined before under another album title. Undo of either entry puts them on the album their
    tags name, and neither the pass nor a scan joins them again."""
    import asyncio

    from music_app.services.musicbrainz_history_undo import HistoryUndo
    from tests.py.test_album_bonus_join_apply_live import _joined_before

    fixture = watcher_repair_inventory
    _main_entries, _bonus_entries, library_id, main, bonus = _join(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        earlier = _joined_before(connection, library_id, main, bonus)
        if ended:
            connection.execute("insert into library.album_separation_due (library_id, album_id) values (%s, %s)"
                               " on conflict do nothing", (library_id, main["id"]))
        else:
            connection.execute("delete from library.album_separation_due where library_id = %s", (library_id,))
        connection.commit()
        later_id = _stored(connection, library_id, bonus)["id"]
    if ended:
        drain(fixture.config, connect=isolatedPostgres._connect)
    refs = {"the earlier join": f"bonus_join:{earlier['join_id']}", "the later join": f"bonus_join:{later_id}"}
    undo = HistoryUndo(fixture.config, connect=isolatedPostgres._connect)

    assert undo.assess(refs[entry])["state"] == "ready"
    assert asyncio.run(undo.undo(refs[entry], actor_account_id=None)) == {"undone": True}
    drain(fixture.config, connect=isolatedPostgres._connect)
    _rescan(fixture)
    drain(fixture.config, connect=isolatedPostgres._connect)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _on(connection, bonus["track_ids"]) == {bonus["album_key"]}
        assert _stored(connection, library_id, bonus)["reason"] == "user_apart"
        assert _stored(connection, library_id, earlier)["state"] == "apart"
        (undone,) = _logged(connection, library_id, "album_bonus_join_undo")
        assert (undone["album"], undone["count"]) == ("Solenium Extras", 2)
        assert _logged(connection, library_id, "album_bonus_join_ended") == [], "one line for one undo"
    assert undo.assess(refs[entry])["state"] == "undone"
    assert undo.assess(next(ref for name, ref in refs.items() if name != entry))["state"] in ("undone", "refused")
