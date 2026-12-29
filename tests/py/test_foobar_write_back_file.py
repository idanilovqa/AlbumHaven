"""Backward sync writes plays into a closed foobar2000 database, and the reader sees exactly those plays."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from music_app.services import foobar_write_back as write_back
from music_app.services.foobar_database import read_foobar_folder
from tests.py.test_foobar_sources import FIRST, LAST, PLAY_TIMES, STATISTICS, Profile, location, play_times, statistics

PATH = "M:\\Группа\\01 雨.flac"
NEW = datetime(2026, 12, 24, 3, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def profile(tmp_path):
    made = Profile(tmp_path)
    made.add(STATISTICS, -5, statistics(2, FIRST, LAST, 191), location(PATH))
    made.add(PLAY_TIMES, 77, play_times([FIRST, LAST], [FIRST + timedelta(seconds=9)]), location(PATH))
    made.main.close()
    return tmp_path


def second(value):
    return int(value.timestamp())


def write(profile, *plays):
    write_back.write_plays(profile / "metadb.sqlite", [("fffffffffffffffb", second(time), [PATH]) for time in plays])


def test_a_written_play_raises_the_count_moves_last_played_and_adds_its_exact_time(profile):
    write(profile, NEW)
    [song] = read_foobar_folder(profile, timezone.utc).songs
    assert (song.play_count, song.first_played, song.last_played, song.rating) == (3, FIRST, NEW, 4)
    assert song.play_times == (FIRST, LAST, NEW)
    assert song.lastfm_times == (FIRST + timedelta(seconds=9),)


def test_several_plays_of_one_song_are_written_together_and_an_older_play_keeps_last_played(profile):
    older = FIRST + timedelta(hours=1)
    write(profile, NEW, older)
    [song] = read_foobar_folder(profile, timezone.utc).songs
    assert (song.play_count, song.last_played) == (4, NEW)
    assert song.play_times == (FIRST, older, LAST, NEW)


def test_a_song_never_played_gets_its_first_play(tmp_path):
    made = Profile(tmp_path)
    made.add(STATISTICS, -5, statistics(0), location(PATH))
    made.main.close()
    write(tmp_path, NEW)
    [song] = read_foobar_folder(tmp_path, timezone.utc).songs
    assert (song.play_count, song.first_played, song.last_played, song.play_times) == (1, NEW, NEW, ())


def test_a_song_foobar_keeps_no_statistics_of_yet_gets_them_with_its_first_play(tmp_path):
    made = Profile(tmp_path)
    made.main.execute(f"INSERT INTO {STATISTICS} VALUES (-5, ?)", (location(PATH),))
    made.main.commit()
    made.main.close()
    write(tmp_path, NEW)
    [song] = read_foobar_folder(tmp_path, timezone.utc).songs
    assert (song.play_count, song.first_played, song.last_played, song.rating) == (1, NEW, NEW, None)


def test_a_song_foobar_does_not_have_is_refused(tmp_path):
    Profile(tmp_path).main.close()
    with pytest.raises(write_back.WriteBackRefused):
        write(tmp_path, NEW)


def test_nothing_is_written_while_foobar_is_open(profile):
    before = (profile / "metadb.sqlite").read_bytes()
    (profile / "running").touch()
    with pytest.raises(sqlite3.OperationalError):
        write(profile, NEW)
    assert (profile / "metadb.sqlite").read_bytes() == before


@pytest.mark.parametrize("change", [
    "UPDATE config SET value = '2'",
    f"UPDATE {STATISTICS}_data SET value = x'0102'",
    f"UPDATE {PLAY_TIMES}_data SET value = x'02000000020000000100000000000000'",
])
def test_an_unknown_database_is_refused_and_left_unchanged(profile, change):
    with sqlite3.connect(profile / "metadb.sqlite") as foobar:
        foobar.execute(change)
    foobar.close()
    before = (profile / "metadb.sqlite").read_bytes()
    with pytest.raises(write_back.WriteBackRefused):
        write(profile, NEW)
    assert (profile / "metadb.sqlite").read_bytes() == before


def test_a_failed_read_back_undoes_every_play(profile, monkeypatch):
    before = (profile / "metadb.sqlite").read_bytes()
    original = write_back._one
    calls = []

    def changed_under_us(foobar, table, key):
        calls.append(table)
        value = original(foobar, table, key)
        return value[:-1] + b"\xff" if len(calls) > 2 else value

    monkeypatch.setattr(write_back, "_one", changed_under_us)
    with pytest.raises(write_back.WriteBackRefused, match="read back"):
        write(profile, NEW)
    assert (profile / "metadb.sqlite").read_bytes() == before


def test_the_database_is_backed_up_once_a_day_and_three_copies_are_kept(profile, monkeypatch):
    database = profile / "metadb.sqlite"
    write_back._back_up(database)
    write_back._back_up(database)
    folder = profile / write_back.BACKUP_FOLDER
    assert len(list(folder.iterdir())) == 1
    # Negative: a copy's file time can be a moment ahead of the clock that is compared with it.
    monkeypatch.setattr(write_back, "BACKUP_EVERY", timedelta(days=-1))
    for day in range(1, 5):
        # Copies are named by the second; the newest is renamed to an older day so the next gets its own name.
        sorted(folder.iterdir())[-1].rename(folder / f"metadb-2000010{day}-000000.sqlite")
        write_back._back_up(database)
    assert len(list(folder.iterdir())) == write_back.BACKUPS_KEPT
    assert database.read_bytes() == sorted(folder.iterdir())[-1].read_bytes()
