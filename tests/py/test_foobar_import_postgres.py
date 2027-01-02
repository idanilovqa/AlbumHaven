"""The foobar2000 import against real Postgres (migration 0750): what foobar2000 holds is stored once, each record
finds its library song, a play another source also saw is counted once in every import order, ratings and loves
follow the account's own choices, and backward sync writes each listen once. Each test owns its account and
library and asserts only on their rows. All songs and plays are made up."""
from __future__ import annotations

import itertools
import logging
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from music_app.services import foobar_import, foobar_write_back, saved_lists
from music_app.services.foobar_database import read_foobar_folder
from music_app.services.foobar_statistics import PLAY_TIMES_ID
from music_app.services.foobar_track_numbers import plays_and_taste
from music_app.services.lastfm import LastfmScrobble
from music_app.services.lastfm_track_numbers import plays_of_numbers
from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
from tests.py.filesystem_operation_counting import count_filesystem_and_media
from tests.py.test_background_jobs_postgres import connect, runtime_url  # noqa: F401 (live fixtures)
from tests.py.test_foobar_sources import PLAY_TIMES, STATISTICS, Profile, index_file, location, play_times, statistics
from tests.py.test_lastfm_history_import_postgres import _add_album, _start, library  # noqa: F401 (live fixture)
from tests.py.test_lastfm_history_import_postgres import _run as run_lastfm

ZONE = "America/Denver"
SUMMER = datetime(2025, 7, 1, 18, 0, 0, tzinfo=timezone.utc)
MINUTE = timedelta(minutes=1)


@pytest.fixture
def foobar(library, tmp_path, monkeypatch):  # noqa: F811
    """A library album with files, and a foobar2000 folder that knows the same files."""
    # A file just saved counts as quiet, also one that Windows dates a little ahead of the clock.
    monkeypatch.setattr(foobar_import, "QUIET_SECONDS", -3600)
    folder = tmp_path / "foobar"
    folder.mkdir()
    profile = Profile(folder)
    tracks = _add_album(library, "Northern Lights", "Dawn", ["Arrival", "Harbour", "Lanterns"])
    paths = [str(tmp_path / "Music" / "Northern Lights" / "Dawn" / f"0{number} song.flac") for number in (1, 2, 3)]
    with library.owner_connect() as connection:
        for track_id, path in zip(tracks, paths):
            connection.execute(
                "insert into library.local_track_files (track_id, private_path) values (%s, %s)", (track_id, path))
        connection.commit()
    yield SimpleNamespace(library=library, profile=profile, folder=folder, tracks=tracks, paths=paths, key=0)
    profile.main.close()
    with library.owner_connect() as connection:
        connection.execute("delete from integration.foobar_sources where account_id = %s", (library.account_id,))
        connection.execute("delete from app.track_preferences where account_id = %s", (library.account_id,))
        connection.execute("delete from integration.listen_history where account_id = %s", (library.account_id,))
        connection.commit()


def add_song(foobar, song: int, count: int, times=(), rating=-1, first=None, last=None, lastfm=()):
    """One foobar2000 record of the library song with that index."""
    key = song + 1
    times = sorted(times)
    foobar.profile.add(STATISTICS, key, statistics(
        count, first or (times[0] if times else None), last or (times[-1] if times else None), rating),
        location(foobar.paths[song]))
    if times:
        foobar.profile.add(PLAY_TIMES, 100 + key, play_times(times, lastfm), location(foobar.paths[song]))


def run(foobar) -> None:
    foobar_import.run_sync_job(SimpleNamespace(
        payload={"account_id": foobar.library.account_id}, config=foobar.library.config,
        checkpoint=lambda: None, progress=lambda **_fields: None, show=lambda **_fields: None, wait=lambda _seconds: False,
        logger=logging.getLogger(__name__)))


def choose(foobar, statistics_=None, *, database=True) -> None:
    """Chooses foobar2000's database, or a statistics file; with both, a second argument keeps the database."""
    foobar_import.choose_source(
        foobar.library.config, foobar.library.account_id, foobar.library.library_id, ZONE,
        database=str(foobar.folder / "metadb.sqlite") if database is True and not statistics_ or database == "too" else "",
        statistics=str(statistics_ or ""))
    run(foobar)


def remove(foobar) -> None:
    foobar_import.remove_source(foobar.library.config, foobar.library.account_id)
    run(foobar)


def accept(foobar, *, sync: bool = True) -> None:
    source = foobar.library.config, foobar.library.account_id
    assert foobar_import.change_source(*source, imported_at=datetime.now(timezone.utc))
    assert foobar_import.change_source(*source, sync_enabled=sync)
    run(foobar)


_SAVES = itertools.count(1)


def save_foobar(foobar) -> None:
    """foobar2000 saves its database. The file's time is moved on by hand: a database held open can keep its
    old time, and a source whose files look unchanged is not read again."""
    foobar.profile.main.commit()
    database = foobar.folder / "metadb.sqlite"
    # Each save gets a time of its own, in the past so the source still counts as quiet.
    moved = database.stat().st_mtime - next(_SAVES)
    os.utime(database, (moved, moved))


def shown(foobar) -> dict[int, dict]:
    """What a page would show for each song index."""
    plays = foobar_import.combined_track_plays(
        foobar.library.config, foobar.library.account_id, foobar.library.library_id, foobar.paths)
    # A playlist's page reads the same numbers with its songs.
    with foobar.library.connect() as connection:
        library_id = foobar.library.library_id
        saved = saved_lists.create_list(connection, foobar.library.account_id, library_id, saved_lists.PLAYLIST, "Shown")
        songs = saved_lists.songs_of_files(connection, library_id, foobar.paths)
        saved_lists.add_songs(connection, saved, list(songs.values()))
        for row in saved_lists.read_songs(connection, saved)[0]:
            found = plays.get(row["path"]) or {}
            foobars, taste = plays_and_taste(row["reader_foobar"])
            assert (plays_of_numbers(row["reader_lastfm"]), foobars or None, taste or None) == (
                found.get("lastfm"), found.get("foobar"), found.get("taste"))
        connection.rollback()
    return {index: plays[path] for index, path in enumerate(foobar.paths) if path in plays}


def rows(foobar, query: str) -> list[dict]:
    with foobar.library.connect() as connection:
        return connection.execute(query, (foobar.library.account_id,)).fetchall()


def scrobble(time: datetime, title: str) -> LastfmScrobble:
    return LastfmScrobble(timestamp=int(time.timestamp()), artist="Northern Lights", track=title, album="Dawn")


def import_lastfm(foobar, *scrobbles) -> None:
    foobar.library.lastfm.plays = list(scrobbles)
    _start(foobar.library)
    run_lastfm(foobar.library)


def preference(foobar, song: int) -> dict:
    with foobar.library.connect() as connection:
        return connection.execute(
            "select rating, love_tier from app.track_preferences where account_id = %s and track_key = %s",
            (foobar.library.account_id, foobar.paths[song])).fetchone() or {"rating": None, "love_tier": None}


def set_preference(foobar, song: int, **values) -> None:
    """The account's own save, as the app's preference write stores it."""
    with foobar.library.owner_connect() as connection:
        connection.execute(
            """insert into app.track_preferences (account_id, library_id, track_key, rating, love_tier, metadata)
               values (%(account)s, %(library)s, %(path)s, %(rating)s, %(love_tier)s,
                       '{"source":"runtime_track_preferences_adapter"}')
               on conflict (account_id, track_key) do update
                 set rating = excluded.rating, love_tier = excluded.love_tier,
                     metadata = app.track_preferences.metadata || excluded.metadata""",
            {"account": foobar.library.account_id, "library": foobar.library.library_id, "path": foobar.paths[song],
             "rating": values.get("rating", preference(foobar, song)["rating"]),
             "love_tier": values.get("love_tier", preference(foobar, song)["love_tier"] or "off")})
        connection.commit()


def test_nothing_is_shown_before_the_preview_is_accepted_and_the_plays_count_after(foobar):
    add_song(foobar, 0, 3, [SUMMER, SUMMER + 5 * MINUTE], rating=191)
    add_song(foobar, 1, 1, [SUMMER + 10 * MINUTE])
    choose(foobar)

    status = foobar_import.source_status(foobar.library.config, foobar.library.account_id)
    assert (status["phase"], status["imported"]) == ("preview", False)
    assert {name: status["preview"][name] for name in ("songs", "matched", "rated",
                                                       "only_foobar", "undated", "shared")} == {
        "songs": 2, "matched": 2, "rated": 1, "only_foobar": 4, "undated": 1, "shared": 0}
    assert shown(foobar) == {} and preference(foobar, 0)["rating"] is None

    accept(foobar)

    assert shown(foobar)[0]["foobar"] == {
        "foobar_plays": 3, "undated": 1, "only_foobar": 3, "uncertain": 0, "own_plays": 0}
    assert shown(foobar)[1]["foobar"]["only_foobar"] == 1 and 2 not in shown(foobar)
    assert preference(foobar, 0)["rating"] == 4


def test_a_play_last_fm_also_saw_is_one_play_in_either_import_order_and_when_imported_twice(foobar):
    add_song(foobar, 0, 2, [SUMMER + MINUTE, SUMMER + 60 * MINUTE])
    scrobbles = [scrobble(SUMMER, "Arrival"), scrobble(SUMMER + 200 * MINUTE, "Arrival")]

    choose(foobar)
    accept(foobar)
    assert shown(foobar)[0]["foobar"]["only_foobar"] == 2
    import_lastfm(foobar, *scrobbles)
    after_foobar_first = shown(foobar)[0]

    remove(foobar)
    choose(foobar)
    accept(foobar)
    run(foobar)

    for plays in (after_foobar_first, shown(foobar)[0]):
        # Last.fm saw two plays, foobar2000 two, and one of them is the same play: three plays.
        assert plays["lastfm"][0] == 2 and plays["foobar"]["foobar_plays"] == 2
        assert plays["foobar"]["only_foobar"] == 1
    [paired] = rows(foobar, "select lastfm_played_at from integration.foobar_plays "
                            "where account_id = %s and lastfm_played_at is not null")
    assert paired["lastfm_played_at"] == int(SUMMER.timestamp())


@pytest.mark.parametrize("sync", [True, False])
def test_both_import_orders_end_with_the_same_numbers_without_reading_foobar_again(foobar, sync):
    """Owner (2026-12-26): the cross-check works regardless of what is imported first."""
    _add_album(foobar.library, "Northern Lights", "Dusk", ["Arrival"])
    add_song(foobar, 0, 4, [SUMMER + MINUTE, SUMMER + 60 * MINUTE])
    add_song(foobar, 1, 1, [SUMMER + 300 * MINUTE])
    scrobbles = [
        LastfmScrobble(timestamp=int(SUMMER.timestamp()), artist="Northern Lights", track="Arrival", album=""),
        scrobble(SUMMER + 200 * MINUTE, "Arrival"), scrobble(SUMMER + 301 * MINUTE, "Harbour")]

    def numbers():
        preview = foobar_import.source_status(foobar.library.config, foobar.library.account_id)["preview"]
        return shown(foobar), preview, rows(
            foobar, "select played_at, track_id, evidence from integration.lastfm_plays where account_id = %s "
                    "order by played_at")

    choose(foobar)
    accept(foobar, sync=sync)
    assert numbers()[1]["shared"] == 0
    # foobar2000's folder is away while Last.fm imports: the plays already stored are enough.
    away = foobar.folder.with_name("away")
    foobar.profile.main.close()
    foobar.folder.rename(away)
    import_lastfm(foobar, *scrobbles)
    foobar_first = numbers()
    run(foobar)
    assert numbers() == foobar_first

    away.rename(foobar.folder)
    remove(foobar)
    choose(foobar)
    accept(foobar, sync=sync)
    assert numbers() == foobar_first
    assert foobar_first[1]["shared"] == 2


def test_with_sync_off_a_change_in_foobar_waits_until_sync_is_on(foobar):
    add_song(foobar, 0, 1, [SUMMER])
    choose(foobar)
    accept(foobar, sync=False)
    foobar.profile.main.execute(f"UPDATE {STATISTICS}_data SET value = ? WHERE key = 1",
                                (statistics(3, SUMMER, SUMMER + 90 * MINUTE),))
    save_foobar(foobar)
    import_lastfm(foobar, scrobble(SUMMER, "Arrival"))
    run(foobar)
    assert shown(foobar)[0]["foobar"]["foobar_plays"] == 1

    assert foobar_import.change_source(foobar.library.config, foobar.library.account_id, sync_enabled=True)
    run(foobar)
    assert shown(foobar)[0]["foobar"]["foobar_plays"] == 3


def test_a_foobar_play_settles_a_last_fm_play_left_between_two_albums_and_removal_hands_it_back(foobar):
    # The same title on a second album: Last.fm's play without an album could be either song.
    _add_album(foobar.library, "Northern Lights", "Dusk", ["Arrival"])
    heard = LastfmScrobble(timestamp=int(SUMMER.timestamp()), artist="Northern Lights", track="Arrival", album="")
    add_song(foobar, 0, 1, [SUMMER + MINUTE])
    import_lastfm(foobar, heard)

    def placed() -> list[tuple]:
        return [(row["track_id"], row["evidence"]) for row in rows(
            foobar, "select track_id, evidence from integration.lastfm_plays where account_id = %s")]

    assert placed() == [(None, "ambiguous")]
    choose(foobar)
    assert placed() == [(None, "ambiguous")], "a preview changes nothing"

    accept(foobar)

    # foobar2000 played the Dawn file at that minute, so the play is Dawn's: one exact play, no estimate.
    assert placed() == [(foobar.tracks[0], "foobar")]
    plays = shown(foobar)[0]
    assert plays["lastfm"][:2] == (1, False) and plays["foobar"]["only_foobar"] == 0
    import_lastfm(foobar, heard)
    run(foobar)
    assert placed() == [(foobar.tracks[0], "foobar")], "a later Last.fm import keeps it"

    remove(foobar)

    assert placed() == [(None, "ambiguous")]


def test_winter_times_stored_an_hour_early_are_corrected_before_they_are_compared(foobar):
    winter = [datetime(2025, 1, day, 18, 0, 0, tzinfo=timezone.utc) for day in range(5, 9)]
    hour = timedelta(hours=1)
    # Each song's only play is stored an hour before foobar2000's own exact first and last play.
    add_song(foobar, 0, 1, [winter[0]], first=winter[0] + hour, last=winter[0] + hour)
    add_song(foobar, 1, 1, [winter[1]], first=winter[1] + hour, last=winter[1] + hour)
    add_song(foobar, 2, 2, [winter[2], winter[3]], first=winter[2] + hour, last=winter[3] + hour)
    import_lastfm(foobar, scrobble(winter[0] + hour, "Arrival"), scrobble(winter[1] + hour, "Harbour"))
    choose(foobar)
    accept(foobar)

    status = foobar_import.source_status(foobar.library.config, foobar.library.account_id)
    assert status["preview"]["corrected"] == 4
    assert [shown(foobar)[song]["foobar"]["only_foobar"] for song in (0, 1, 2)] == [0, 0, 2]
    stored = rows(foobar, "select stored_at, played_at from integration.foobar_plays where account_id = %s")
    assert all(row["played_at"] - row["stored_at"] == 3600 for row in stored)

    # The same times in a foobar2000 1.x file name no first or last play: the corrected ones stay.
    older = index_file(foobar.folder, PLAY_TIMES_ID, [(101, play_times([winter[0]])), (102, play_times([winter[1]]))])
    choose(foobar, older)
    assert foobar_import.source_status(foobar.library.config, foobar.library.account_id)["statistics"]
    assert rows(foobar, "select stored_at, played_at from integration.foobar_plays where account_id = %s") == stored
    assert [shown(foobar)[song]["foobar"]["only_foobar"] for song in (0, 1, 2)] == [0, 0, 2]


def test_plays_without_a_time_use_the_larger_number_inside_their_range(foobar):
    add_song(foobar, 0, 5, [], first=SUMMER, last=SUMMER + timedelta(days=30))
    import_lastfm(foobar, *(scrobble(SUMMER + timedelta(days=day), "Arrival") for day in (1, 2, 40)))
    choose(foobar)
    accept(foobar)
    plays = shown(foobar)[0]
    # Five undated plays and two scrobbles inside their range: three are foobar2000's alone. Total 3 + 3.
    assert plays["lastfm"][0] == 3 and plays["foobar"] == {
        "foobar_plays": 5, "undated": 5, "only_foobar": 3, "uncertain": 0, "own_plays": 0}


def test_a_second_read_stores_only_what_changed(foobar, monkeypatch):
    add_song(foobar, 0, 1, [SUMMER])
    add_song(foobar, 1, 1, [SUMMER + 10 * MINUTE])
    choose(foobar)
    accept(foobar)
    before = {row["record_key"]: row["changed_at"] for row in rows(
        foobar, "select record_key, changed_at from integration.foobar_records where account_id = %s")}
    reads = []
    original = foobar_import.read_foobar_folder
    monkeypatch.setattr(foobar_import, "read_foobar_folder",
                        lambda folder, *how: reads.append(folder) or original(folder, *how))

    run(foobar)
    assert reads == []

    foobar.profile.main.execute(f"UPDATE {STATISTICS}_data SET value = ? WHERE key = 2",
                                (statistics(2, SUMMER + 10 * MINUTE, SUMMER + 90 * MINUTE),))
    foobar.profile.main.execute(f"UPDATE {PLAY_TIMES}_data SET value = ? WHERE key = 102",
                                (play_times([SUMMER + 10 * MINUTE, SUMMER + 90 * MINUTE]),))
    save_foobar(foobar)
    run(foobar)

    after = {row["record_key"]: row["changed_at"] for row in rows(
        foobar, "select record_key, changed_at from integration.foobar_records where account_id = %s")}
    assert len(reads) == 1 and [key for key in after if after[key] != before[key]] == ["0000000000000002"]
    assert [shown(foobar)[song]["foobar"]["foobar_plays"] for song in (0, 1)] == [1, 2]
    # The numbers on the settings page follow, counted from the changed record alone.
    preview = foobar_import.source_status(foobar.library.config, foobar.library.account_id)["preview"]
    assert [preview[name] for name in ("songs", "matched", "foobar_plays", "only_foobar")] == [2, 2, 3, 3]


def test_a_rating_follows_foobar_until_the_account_changes_it_here(foobar):
    add_song(foobar, 0, 1, [SUMMER], rating=149)
    add_song(foobar, 1, 1, [SUMMER], rating=149)
    choose(foobar)
    accept(foobar)
    assert (preference(foobar, 0)["rating"], preference(foobar, 1)["rating"]) == (3, 3)

    set_preference(foobar, 0, rating=5)
    for key in (1, 2):
        foobar.profile.main.execute(f"UPDATE {STATISTICS}_data SET value = ? WHERE key = ?",
                                    (statistics(1, SUMMER, SUMMER, 63), key))
    save_foobar(foobar)
    run(foobar)

    # The song changed here keeps the account's rating; the untouched one follows foobar2000.
    assert (preference(foobar, 0)["rating"], preference(foobar, 1)["rating"]) == (5, 1)
    assert shown(foobar)[0]["taste"]["rating"] == 1 and shown(foobar)[1]["taste"] is None

    # A rating removed here stays removed, and clearing one in foobar2000 clears nothing here.
    set_preference(foobar, 1, rating=None)
    foobar.profile.main.execute(f"UPDATE {STATISTICS}_data SET value = ? WHERE key = 1", (statistics(1, SUMMER, SUMMER),))
    foobar.profile.main.execute(f"UPDATE {STATISTICS}_data SET value = ? WHERE key = 2",
                                (statistics(1, SUMMER, SUMMER, 234),))
    save_foobar(foobar)
    run(foobar)
    assert (preference(foobar, 0)["rating"], preference(foobar, 1)["rating"]) == (5, None)
    # foobar2000 says nothing about the first song any more, so there is nothing to note on it.
    assert shown(foobar)[1]["taste"]["rating"] == 5 and shown(foobar)[0]["taste"] is None


def test_a_rating_set_before_the_import_is_the_accounts_own(foobar):
    set_preference(foobar, 0, rating=2)
    add_song(foobar, 0, 1, [SUMMER], rating=234)
    choose(foobar)
    accept(foobar)
    assert preference(foobar, 0)["rating"] == 2 and shown(foobar)[0]["taste"]["rating"] == 5


def test_loves_add_up_and_a_love_removed_here_or_in_foobar_changes_nothing_else(foobar):
    add_song(foobar, 0, 1, [SUMMER])
    foobar.profile.loves(("northernlightsdawnarrival;;Northern Lights;;Dawn;;Arrival", "FAVORITE_DB", "1"),
                         ("northernlightsdawnharbour;;Northern Lights;;Dawn;;Harbour", "FAVORITE_DB", "1"),
                         ("nobodynothingnone;;Nobody;;Nothing;;None", "FAVORITE_DB", "1"))
    set_preference(foobar, 1, love_tier="obsessed")
    choose(foobar)
    accept(foobar)
    assert [preference(foobar, song)["love_tier"] for song in (0, 1)] == ["loved", "obsessed"]

    set_preference(foobar, 0, love_tier="off")
    run(foobar)
    assert preference(foobar, 0)["love_tier"] == "off" and shown(foobar)[0]["taste"] == {"loved": True}

    import sqlite3
    with sqlite3.connect(foobar.folder / "customdb_sqlite.db") as custom:
        custom.execute("UPDATE quicktag SET value = '0'")
    custom.close()
    run(foobar)
    assert [preference(foobar, song)["love_tier"] for song in (0, 1)] == ["off", "obsessed"]
    assert shown(foobar)[1]["taste"] == {"love_removed": True}


def test_undoing_the_import_takes_back_only_what_nobody_changed(foobar):
    add_song(foobar, 0, 1, [SUMMER], rating=149)
    add_song(foobar, 1, 1, [SUMMER], rating=149)
    choose(foobar)
    # Nothing is switched on before the preview is accepted, and an accepted import is not accepted again.
    source = (foobar.library.config, foobar.library.account_id)
    assert not foobar_import.change_source(*source, sync_enabled=True)
    accept(foobar, sync=False)
    assert not foobar_import.change_source(*source, imported_at=datetime.now(timezone.utc))
    assert not foobar_import.change_source(*source, write_back_enabled=True)
    set_preference(foobar, 1, rating=4)
    # A file chosen in place of the imported one is taken, to be read in its turn (owner 2027-01-01: the path stays
    # usable). What the import wrote stays the import's, and goes with it.
    foobar_import.choose_source(
        *source, foobar.library.library_id, ZONE, database=str(foobar.folder / "metadb.sqlite"))

    remove(foobar)

    assert (preference(foobar, 0)["rating"], preference(foobar, 1)["rating"]) == (None, 4)
    assert shown(foobar) == {}
    assert foobar_import.source_status(foobar.library.config, foobar.library.account_id) == {"phase": "not_chosen"}


def text_export(foobar, name: str, *rows_: dict) -> object:
    columns = ["path", "artist", "album", "title", "rating", "play_count", "first_played", "last_played",
               "played_times_js"]
    lines = ["\t".join(columns), *("\t".join(str(row.get(column, "")) for column in columns) for row in rows_)]
    path = foobar.folder / name
    path.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8", newline="")
    return path


def test_a_text_export_matches_by_name_and_counts_listed_copies_once(foobar):
    stamp = f"[{int(SUMMER.timestamp() * 1000)}]"
    row = {"artist": "Northern Lights", "album": "Dawn", "title": "Arrival", "play_count": 1, "played_times_js": stamp}
    # The same song listed once by a path the library has, and once by a path it does not have.
    export = text_export(foobar, "export.tsv", {**row, "path": foobar.paths[0]}, {**row, "path": "Z:\\elsewhere\\a.flac"},
                         {"path": "Z:\\elsewhere\\b.flac", "artist": "Nobody", "title": "None", "play_count": 2})
    choose(foobar, export)
    accept(foobar)
    status = foobar_import.source_status(foobar.library.config, foobar.library.account_id)
    assert status["statistics"]["name"] == "export.tsv" and not status["can_write_back"]
    # Two copies the library knows as one song are one song.
    assert (status["preview"]["songs"], status["preview"]["matched"]) == (2, 1)
    assert shown(foobar)[0]["foobar"] == {
        "foobar_plays": 1, "undated": 0, "only_foobar": 1, "uncertain": 0, "own_plays": 0}


def test_a_synced_export_folder_reads_a_newer_file_once(foobar, monkeypatch):
    first = text_export(foobar, "2026-01-01 export.tsv", {"path": foobar.paths[0], "play_count": 1})
    choose(foobar, first)
    accept(foobar)
    assert foobar_import.change_source(foobar.library.config, foobar.library.account_id, sync_enabled=True)
    # An export file cannot be written to.
    assert not foobar_import.change_source(foobar.library.config, foobar.library.account_id, write_back_enabled=True)
    import os
    import time
    newer = text_export(foobar, "2026-01-02 export.tsv", {"path": foobar.paths[0], "play_count": 4})
    os.utime(newer, (time.time() + 60, time.time() + 60))
    run(foobar)
    assert shown(foobar)[0]["foobar"]["foobar_plays"] == 4
    # A copy of the same content under another name is not read as something new.
    copy = text_export(foobar, "latest.tsv", {"path": foobar.paths[0], "play_count": 4})
    os.utime(copy, (time.time() + 120, time.time() + 120))
    reads = []
    original = foobar_import.read_text_export
    monkeypatch.setattr(foobar_import, "read_text_export", lambda *arguments: reads.append(1) or original(*arguments))
    run(foobar)
    assert reads == [] and foobar.library.queued[-1][1]["delay_seconds"] == foobar_import.SYNC_SECONDS


def listen(foobar, song: int, time: datetime) -> int:
    with foobar.library.owner_connect() as connection:
        listen_id = connection.execute(
            """insert into integration.listen_history (library_id, account_id, track_id, track_key, played_at,
                                                        scrobble_status)
               values (%s, %s, %s, %s, %s, 'scrobbled') returning id""",
            (foobar.library.library_id, foobar.library.account_id, foobar.tracks[song], foobar.paths[song], time)
        ).fetchone()["id"]
        connection.commit()
    return listen_id


def enable_write_back(foobar) -> None:
    assert foobar_import.change_source(
        foobar.library.config, foobar.library.account_id, sync_enabled=True, write_back_enabled=True,
        write_back_since=datetime.now(timezone.utc) - timedelta(hours=1))


def test_backward_sync_writes_each_listen_once_and_it_comes_back_as_the_same_play(foobar):
    add_song(foobar, 0, 1, [SUMMER])
    choose(foobar)
    accept(foobar)
    listen(foobar, 0, datetime.now(timezone.utc) - timedelta(days=2))
    enable_write_back(foobar)
    heard = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=5)
    # foobar2000 has the second song in its library but never played it, and does not have the third.
    foobar.profile.main.execute(f"INSERT INTO {STATISTICS} VALUES (2, ?)", (location(foobar.paths[1]),))
    foobar.profile.main.commit()
    for song in (0, 1, 2):
        listen(foobar, song, heard)

    (foobar.folder / "running").touch()
    run(foobar)
    status = foobar_import.source_status(foobar.library.config, foobar.library.account_id)
    assert status["write_back_waiting"] == 3 and read_foobar_folder(foobar.folder, timezone.utc).songs[0].play_count == 1

    (foobar.folder / "running").unlink()
    run(foobar)
    run(foobar)
    run(foobar)

    song, first_play = sorted(read_foobar_folder(foobar.folder, timezone.utc).songs, key=lambda song: -song.play_count)
    assert song.play_count == 2 and song.play_times == (SUMMER, heard + timedelta(seconds=60))
    assert (first_play.play_count, first_play.last_played) == (1, heard + timedelta(seconds=60))
    # The play written to the never-played song is Album Haven's own: it adds no foobar2000 play to it.
    assert 1 not in shown(foobar) or not shown(foobar)[1].get("foobar")
    states = {row["state"] for row in rows(foobar, "select state from integration.foobar_write_back where account_id = %s")}
    assert states == {"written", "skipped"}
    # foobar2000's counter says two, but one is Album Haven's own listen: one foobar2000 play, nothing added twice.
    assert {**shown(foobar)[0]["foobar"], "own_plays": None} == {
        "foobar_plays": 1, "undated": 0, "only_foobar": 1, "uncertain": 0, "own_plays": None}
    assert len(list((foobar.folder / foobar_write_back.BACKUP_FOLDER).iterdir())) == 1


def test_a_run_that_stopped_after_writing_foobar_confirms_the_play_instead_of_writing_it_again(foobar, monkeypatch):
    add_song(foobar, 0, 1, [SUMMER])
    choose(foobar)
    accept(foobar)
    enable_write_back(foobar)
    heard = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=5)
    listen(foobar, 0, heard)

    def stop(*_arguments):
        raise KeyboardInterrupt

    monkeypatch.setattr(foobar_write_back, "_confirm", stop)
    with pytest.raises(KeyboardInterrupt):
        run(foobar)
    monkeypatch.undo()
    monkeypatch.setattr(foobar_import, "QUIET_SECONDS", -3600)
    assert rows(foobar, "select state from integration.foobar_write_back where account_id = %s") == [{"state": "writing"}]

    run(foobar)
    run(foobar)

    assert read_foobar_folder(foobar.folder, timezone.utc).songs[0].play_count == 2
    assert rows(foobar, "select state from integration.foobar_write_back where account_id = %s") == [{"state": "written"}]
    assert shown(foobar)[0]["foobar"]["foobar_plays"] == 1


def test_a_folder_that_is_not_foobar_is_refused_with_a_reason(foobar, tmp_path):
    with pytest.raises(foobar_import.FoobarSourceError):
        foobar_import.choose_source(foobar.library.config, foobar.library.account_id, foobar.library.library_id,
                                    ZONE, database=str(tmp_path / "Music"))
    with pytest.raises(foobar_import.FoobarSourceError):
        foobar_import.choose_source(foobar.library.config, foobar.library.account_id, foobar.library.library_id,
                                    "Not/A_Zone", database=str(foobar.folder))


def test_a_run_that_finds_nothing_new_does_the_same_work_in_a_small_and_a_large_import(foobar, monkeypatch):
    """Bounded interaction: with sync on, each minute's look at an unchanged export lists its folder once, opens
    no file and asks the database the same few questions, however many songs were imported."""
    import os
    import time

    from music_app.services import postgres_connections

    def unchanged_run(songs: int) -> OperationCounts:
        remove(foobar)
        export = text_export(foobar, "export.tsv", *(
            {"path": f"Z:\\music\\{number}.flac", "artist": "Nobody", "title": f"Song {number}", "play_count": 1}
            for number in range(songs)))
        os.utime(export, (time.time() - 3600, time.time() - 3600))
        choose(foobar, export)
        accept(foobar)
        assert foobar_import.change_source(foobar.library.config, foobar.library.account_id, sync_enabled=True)
        run(foobar)
        assert foobar_import.source_status(foobar.library.config, foobar.library.account_id)["preview"]["songs"] == songs
        counts = OperationCounts()
        lease = postgres_connections.leased_connection

        def counted_lease(*arguments, **options):
            counts.count("pool_leases")
            return lease(*arguments, **options)

        with monkeypatch.context() as patch, count_filesystem_and_media(monkeypatch, counts):
            patch.setattr(postgres_connections, "leased_connection", counted_lease)
            run(foobar)
        return counts

    measure_scale_pair(
        interaction_id="py:services/foobar_import.py#run_sync_job", small=20, large=1000, run=unchanged_run,
        budgets={"filesystem_enumerations": 1, "open_calls": 0, "stat_calls": 6, "pool_leases": 1},
        growth=("stat_calls", 0))


def test_a_later_last_fm_update_compares_only_the_songs_of_the_artists_it_heard(foobar, monkeypatch):
    recent = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=3)
    add_song(foobar, 0, 1, [recent + 61 * MINUTE])
    add_song(foobar, 1, 1, [recent + 70 * MINUTE])
    import_lastfm(foobar, scrobble(recent, "Lanterns"))
    choose(foobar)
    accept(foobar)
    preview = foobar_import.source_status(foobar.library.config, foobar.library.account_id)["preview"]
    assert (preview["shared"], preview["only_foobar"]) == (0, 2)

    foobar.library.lastfm.plays.append(scrobble(recent + 60 * MINUTE, "Arrival"))
    compared = []
    original = foobar_import._reconcile
    monkeypatch.setattr(foobar_import, "_reconcile", lambda connection, account, library_, tracks, **how: (
        compared.append(tracks), original(connection, account, library_, tracks, **how))[1])
    run_lastfm(foobar.library)
    run(foobar)

    # One comparison, of this artist's foobar2000 songs, and none when nothing changed.
    assert [sorted(tracks) for tracks in compared if tracks] == [sorted(foobar.tracks[:2])]
    assert [shown(foobar)[song]["foobar"]["only_foobar"] for song in (0, 1)] == [0, 1]
    preview = foobar_import.source_status(foobar.library.config, foobar.library.account_id)["preview"]
    assert (preview["shared"], preview["only_foobar"], preview["foobar_plays"]) == (1, 1, 2)


def played(foobar, song: int) -> int:
    return shown(foobar)[song]["foobar"]["foobar_plays"]


@pytest.mark.parametrize("together", [True, False])
def test_a_play_in_the_database_and_in_the_statistics_file_counts_once(foobar, together):
    """Chosen together or the file added later: a song both name is one record with the larger number, and only a
    song the database no longer has brings plays of its own."""
    add_song(foobar, 0, 3, [SUMMER], rating=191)
    stamp = f"[{int(SUMMER.timestamp() * 1000)}]"
    export = text_export(
        foobar, "export.tsv", {"path": foobar.paths[0], "play_count": 3, "played_times_js": stamp},
        {"path": foobar.paths[1], "play_count": 2})
    if together:
        choose(foobar, export, database="too")
        accept(foobar)
    else:
        choose(foobar)
        accept(foobar)
        assert played(foobar, 0) == 3 and 1 not in shown(foobar)
        choose(foobar, export, database=False)
    assert (played(foobar, 0), played(foobar, 1)) == (3, 2)
    status = foobar_import.source_status(foobar.library.config, foobar.library.account_id)
    assert (status["preview"]["songs"], status["preview"]["foobar_plays"]) == (2, 5)
    assert (status["database"]["name"], status["statistics"]["name"]) == ("metadb.sqlite", "export.tsv")
    assert preference(foobar, 0)["rating"] == 4


def test_plays_kept_under_song_names_fill_in_what_the_statistics_lost_and_are_never_added_to_them(foobar):
    add_song(foobar, 0, 3, [SUMMER])
    foobar.profile.loves(
        ("x;;Northern Lights;;Dawn;;Arrival", "PLAY_COUNT_DB", "2"),
        ("x;;Northern Lights;;Dawn;;Harbour", "PLAY_COUNT_DB", "4"),
        # The same song under its earlier spelling: played before the tag was corrected.
        ("x;;Northern Lights;;Dawn (Remastered);;Harbour", "PLAY_COUNT_DB", "3"),
        ("x;;Nobody;;Nowhere;;Gone", "PLAY_COUNT_DB", "6"))
    choose(foobar)
    accept(foobar)
    assert (played(foobar, 0), played(foobar, 1)) == (3, 7)
    account = foobar.library.config, foobar.library.account_id
    preview = foobar_import.source_status(*account)["preview"]
    assert (preview["songs"], preview["matched"], preview["foobar_plays"]) == (3, 2, 10)
    assert foobar_import.missing_songs(*account) == [
        {"title": "Gone", "detail": "Nobody • Nowhere", "plays": 6, "rating": None}]
    assert foobar_import.missing_item(*account)["song_count"] == 1


def test_an_uploaded_database_is_read_once_and_then_deleted(foobar):
    add_song(foobar, 0, 2)
    foobar.profile.main.commit()
    account = foobar.library.config, foobar.library.account_id
    foobar_import.save_upload(*account, "metadb.sqlite", 0, (foobar.folder / "metadb.sqlite").read_bytes())
    foobar_import.choose_source(*account, foobar.library.library_id, ZONE, uploads=["metadb.sqlite"])
    run(foobar)
    status = foobar_import.source_status(*account)
    assert status["preview"]["foobar_plays"] == 2 and status["database"]["uploaded"]
    assert not status["can_sync"] and not status["can_write_back"]
    accept_only = foobar_import.change_source(*account, imported_at=datetime.now(timezone.utc))
    run(foobar)
    from music_app.services.foobar_files import upload_folder
    from music_app.worker import database_url
    assert accept_only and played(foobar, 0) == 2
    assert not upload_folder(database_url(foobar.library.config), foobar.library.account_id).exists()
    assert not foobar_import.change_source(*account, sync_enabled=True)
    # The file is gone and the import stays.
    run(foobar)
    assert played(foobar, 0) == 2


def test_a_preview_can_be_discarded(foobar):
    add_song(foobar, 0, 2)
    choose(foobar)
    remove(foobar)
    assert foobar_import.source_status(foobar.library.config, foobar.library.account_id) == {"phase": "not_chosen"}


def test_removing_the_connection_keeps_what_was_imported_and_the_database_can_be_chosen_again(foobar):
    add_song(foobar, 0, 2)
    choose(foobar)
    accept(foobar)
    account = foobar.library.config, foobar.library.account_id
    foobar_import.disconnect_source(*account)
    run(foobar)
    status = foobar_import.source_status(*account)
    assert "database" not in status
    assert (status["phase"], status["imported"], status["sync_enabled"]) == ("ready", True, False)
    assert played(foobar, 0) == 2
    # Connected again, the same database adds nothing a second time.
    choose(foobar)
    status = foobar_import.source_status(*account)
    assert "database" in status and (status["phase"], status["error"]) == ("ready", "")
    assert played(foobar, 0) == 2


def test_removing_the_history_says_how_far_it_is(foobar, monkeypatch):
    add_song(foobar, 0, 2)
    add_song(foobar, 1, 1)
    choose(foobar)
    accept(foobar)
    account = foobar.library.config, foobar.library.account_id
    monkeypatch.setattr(foobar_import, "REMOVE_BATCH", 1)
    foobar_import.remove_source(*account)
    shown_steps = []
    foobar_import.run_sync_job(SimpleNamespace(
        payload={"account_id": foobar.library.account_id}, config=foobar.library.config, checkpoint=lambda: None,
        show=lambda **fields: shown_steps.append(fields), logger=logging.getLogger(__name__)))
    assert list(dict.fromkeys(step["step"] for step in shown_steps)) == [
        "removing_taste", "removing_lastfm", "removing_plays"]
    counted = [step["processed"] for step in shown_steps if step["step"] == "removing_plays"]
    assert counted == sorted(counted) and counted[0] == 0 and counted[-1] == shown_steps[-1]["total"] > 1
    assert foobar_import.source_status(*account) == {"phase": "not_chosen"}
    assert 0 not in shown(foobar)


def test_a_read_the_account_cancels_ends_at_once_and_the_removal_follows(foobar, monkeypatch):
    add_song(foobar, 0, 2)
    foobar.profile.main.commit()
    account = foobar.library.config, foobar.library.account_id
    monkeypatch.setattr(foobar_import, "CHOICE_CHECK_SECONDS", 0)
    original = foobar_import.read_foobar_folder

    def read(folder, *how):
        foobar_import.remove_source(*account)
        return original(folder, *how)

    def store_nothing(*_arguments):
        raise AssertionError("a cancelled read stores nothing")

    monkeypatch.setattr(foobar_import, "read_foobar_folder", read)
    monkeypatch.setattr(foobar_import, "_store_records", store_nothing)
    choose(foobar)
    assert foobar.library.queued[-1][1]["delay_seconds"] == 1, "the removal is taken up at once"
    run(foobar)
    assert foobar_import.source_status(*account) == {"phase": "not_chosen"}


@pytest.mark.parametrize("meanwhile", ["discard", "another file"])
def test_what_the_account_does_during_a_read_wins_over_that_read(foobar, monkeypatch, meanwhile):
    add_song(foobar, 0, 2)
    foobar.profile.main.commit()
    account = foobar.library.config, foobar.library.account_id
    export = text_export(foobar, "export.tsv", {"path": foobar.paths[1], "play_count": 5})
    original = foobar_import.read_foobar_folder

    def read(folder, *how):
        monkeypatch.setattr(foobar_import, "read_foobar_folder", original)
        if meanwhile == "discard":
            foobar_import.remove_source(*account)
        else:
            foobar_import.choose_source(*account, foobar.library.library_id, ZONE, statistics=str(export))
        return original(folder, *how)

    monkeypatch.setattr(foobar_import, "read_foobar_folder", read)
    choose(foobar)
    assert foobar.library.queued[-1][1]["delay_seconds"] == 1, "looked at again at once"
    run(foobar)
    status = foobar_import.source_status(*account)
    if meanwhile == "discard":
        assert status == {"phase": "not_chosen"}
    else:
        assert "database" not in status and (status["phase"], status["preview"]["foobar_plays"]) == ("preview", 5)


def test_export_rows_of_one_counter_are_one_record_and_another_drive_is_not_counted_again(foobar):
    add_song(foobar, 0, 11)
    foobar.profile.main.execute(f"INSERT INTO {STATISTICS} (key, filename) VALUES (1, ?)", (location("Q:\\copy.flac"),))
    foobar.profile.main.commit()
    export = text_export(
        foobar, "export.tsv", {"path": foobar.paths[0], "play_count": 10}, {"path": "Q:\\copy.flac", "play_count": 10},
        # From before a drive change: the names say which song it is.
        {"path": "Y:\\old\\arrival.flac", "artist": "Northern Lights", "album": "Dawn", "title": "Arrival", "play_count": 9})
    choose(foobar, export, database="too")
    accept(foobar)
    assert played(foobar, 0) == 11


def test_a_damaged_file_added_to_an_import_is_let_go_and_the_import_goes_on(foobar):
    add_song(foobar, 0, 2)
    choose(foobar)
    accept(foobar)
    damaged = foobar.folder / "export.xml"
    damaged.write_text("<PlaybackStatistics", encoding="utf-8")
    choose(foobar, damaged)
    account = foobar.library.config, foobar.library.account_id
    status = foobar_import.source_status(*account)
    assert status["error"] and "statistics" not in status
    run(foobar)
    status = foobar_import.source_status(*account)
    assert (status["phase"], status["error"]) == ("ready", "") and played(foobar, 0) == 2


def test_stars_taken_away_in_foobar_go_also_when_an_export_was_read_with_it(foobar):
    add_song(foobar, 0, 2, rating=191)
    export = text_export(foobar, "export.tsv", {"path": foobar.paths[0], "play_count": 2})
    choose(foobar, export, database="too")
    accept(foobar)
    assert preference(foobar, 0)["rating"] == 4
    foobar.profile.main.execute(f"UPDATE {STATISTICS}_data SET value = ? WHERE key = 1", (statistics(2),))
    save_foobar(foobar)
    run(foobar)
    assert rows(foobar, "select rating from integration.foobar_records where account_id = %s") == [{"rating": None}]


def test_a_deleted_song_known_by_its_file_and_its_names_is_missing_once(foobar):
    foobar.profile.add(STATISTICS, 9, statistics(4), location("Q:\\Nobody\\Nowhere\\03 - Gone.flac"))
    foobar.profile.loves(("x;;Nobody;;Nowhere;;Gone", "PLAY_COUNT_DB", "4"), ("x;;Nobody;;Nowhere;;Lost", "PLAY_COUNT_DB", "1"))
    choose(foobar)
    account = foobar.library.config, foobar.library.account_id
    assert [song["title"] for song in foobar_import.missing_songs(*account)] == ["03 - Gone.flac", "Lost"]
    preview = foobar_import.source_status(*account)["preview"]
    assert preview["songs"] - preview["matched"] == 2


def test_backward_sync_never_takes_an_exports_record_for_foobars_own(foobar):
    add_song(foobar, 0, 1)
    export = text_export(foobar, "export.tsv", {
        "path": "Y:\\old\\arrival.flac", "artist": "Northern Lights", "album": "Dawn", "title": "Arrival", "play_count": 1})
    choose(foobar, export, database="too")
    accept(foobar)
    enable_write_back(foobar)
    listen(foobar, 0, datetime.now(timezone.utc))
    run(foobar)
    status = foobar_import.source_status(foobar.library.config, foobar.library.account_id)
    assert (status["error"], status["write_back_waiting"]) == ("", 0)


def test_a_removal_pressed_while_last_fm_is_compared_is_done(foobar, monkeypatch):
    add_song(foobar, 0, 1, [SUMMER])
    choose(foobar)
    accept(foobar)
    import_lastfm(foobar, scrobble(SUMMER, "Arrival"))
    account = foobar.library.config, foobar.library.account_id
    with foobar.library.owner_connect() as connection:
        # As when Last.fm finished without having told this import yet.
        connection.execute("update integration.foobar_sources set lastfm_counted_at = null where account_id = %s",
                           (foobar.library.account_id,))
        connection.commit()
    original = foobar_import._compare_with_lastfm

    def compare(*arguments):
        monkeypatch.setattr(foobar_import, "_compare_with_lastfm", original)
        foobar_import.remove_source(*account)
        return original(*arguments)

    monkeypatch.setattr(foobar_import, "_compare_with_lastfm", compare)
    run(foobar)
    run(foobar)
    assert foobar_import.source_status(*account) == {"phase": "not_chosen"}


def test_a_song_first_played_after_the_import_is_found_where_the_library_names_files_another_way(foobar, monkeypatch):
    other = [f"/mnt/library/Northern Lights/Dawn/0{number} song.flac" for number in (1, 2, 3)]
    with foobar.library.owner_connect() as connection:
        for track_id, path in zip(foobar.tracks, other):
            connection.execute("update library.local_track_files set private_path = %s where track_id = %s", (path, track_id))
        connection.commit()
    add_song(foobar, 0, 1)
    choose(foobar)
    accept(foobar)
    add_song(foobar, 1, 2)
    save_foobar(foobar)

    def every_path(*_arguments):
        raise AssertionError("a later read looked at every file of the library")

    monkeypatch.setattr(foobar_import.store, "every_track_path", every_path)
    run(foobar)
    assert {row["track_id"]: row["play_count"] for row in rows(
        foobar, "select track_id, play_count from integration.foobar_records where account_id = %s")} == {
        foobar.tracks[0]: 1, foobar.tracks[1]: 2}


def test_another_file_beside_an_added_export_is_never_read_for_it(foobar):
    add_song(foobar, 0, 2)
    choose(foobar)
    accept(foobar)
    export = text_export(foobar, "export.tsv", {"path": foobar.paths[1], "play_count": 5})
    os.utime(export, (1_700_000_000, 1_700_000_000))
    (foobar.folder / "notes.txt").write_text("not an export", encoding="utf-8")
    choose(foobar, export)
    run(foobar)
    status = foobar_import.source_status(foobar.library.config, foobar.library.account_id)
    assert (status["error"], status["statistics"]["name"], played(foobar, 1)) == ("", "export.tsv", 5)


def test_an_added_file_that_is_gone_is_let_go(foobar):
    add_song(foobar, 0, 2)
    choose(foobar)
    accept(foobar)
    export = text_export(foobar, "export.tsv", {"path": foobar.paths[1], "play_count": 5})
    foobar_import.choose_source(
        foobar.library.config, foobar.library.account_id, foobar.library.library_id, ZONE, statistics=str(export))
    export.unlink()
    run(foobar)
    run(foobar)
    status = foobar_import.source_status(foobar.library.config, foobar.library.account_id)
    assert (status["phase"], status["error"], "statistics" in status) == ("ready", "", False)


def test_backward_sync_switched_off_during_a_run_writes_nothing(foobar, monkeypatch):
    add_song(foobar, 0, 1)
    choose(foobar)
    accept(foobar)
    enable_write_back(foobar)
    listen(foobar, 0, datetime.now(timezone.utc))
    add_song(foobar, 1, 1)
    save_foobar(foobar)
    original = foobar_import.read_foobar_folder

    def read(*arguments):
        foobar_import.change_source(foobar.library.config, foobar.library.account_id, write_back_enabled=False)
        return original(*arguments)

    monkeypatch.setattr(foobar_import, "read_foobar_folder", read)
    run(foobar)
    assert not (foobar.folder / foobar_write_back.BACKUP_FOLDER).exists()


@pytest.mark.parametrize("becomes", ["gone", "damaged"])
def test_an_export_that_was_read_never_stops_the_databases_sync(foobar, becomes):
    add_song(foobar, 0, 2)
    export = text_export(foobar, "export.tsv", {"path": foobar.paths[1], "play_count": 5})
    choose(foobar, export, database="too")
    accept(foobar)
    if becomes == "gone":
        export.unlink()
    else:
        export.write_text("not an export", encoding="utf-8")
    foobar.profile.main.execute(f"UPDATE {STATISTICS}_data SET value = ? WHERE key = 1", (statistics(3),))
    save_foobar(foobar)
    run(foobar)
    status = foobar_import.source_status(foobar.library.config, foobar.library.account_id)
    assert (status["error"], played(foobar, 0), played(foobar, 1)) == ("", 3, 5)


@pytest.mark.parametrize(("numbers", "files", "names", "echoes", "plays"), [
    (17, 20, 0, 5, 25), (17, 0, 10, 5, 17), (17, 0, 14, 5, 19), (17, 0, 0, 5, 17), (0, 0, 0, 5, 0)])
def test_only_foobars_own_record_holds_the_plays_written_back(numbers, files, names, echoes, plays):
    records = [{"named": False, "record_key": "0" * 16, "play_count": numbers},
               {"named": False, "record_key": "Q:/old.flac#0", "play_count": files},
               {"named": True, "record_key": "names:{}", "play_count": names}]
    assert foobar_import._counted_once(records, echoes) == plays
