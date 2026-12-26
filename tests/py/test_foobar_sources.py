"""foobar2000 statistics read from its live databases and its exports. All songs and plays here are made up."""
from __future__ import annotations

import shutil
import sqlite3
import struct
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from music_app.services import foobar_database
from music_app.services.foobar_database import read_foobar_folder, read_song_files
from music_app.services.foobar_exports import read_text_export, read_xml_export
from music_app.services.foobar_statistics import FoobarBusyError, FoobarFile, FoobarFormatError, FoobarLove

STATISTICS = "metadb_index_C653739F_14B3_4EF2_819B_A3E2883230AE"
PLAY_TIMES = "metadb_index_0C1BD000_43E7_4078_B885_48EE4249DEC3"
DENVER = ZoneInfo("America/Denver")
FIRST = datetime(2024, 7, 1, 18, 0, 5, tzinfo=timezone.utc)
LAST = datetime(2024, 7, 3, 18, 0, 5, tzinfo=timezone.utc)


def filetime(value):
    return 0 if value is None else (value - datetime(1601, 1, 1, tzinfo=timezone.utc)) // timedelta(microseconds=1) * 10


def statistics(count, first=None, last=None, rating=-1):
    return struct.pack("<IIQQQii", count, 0, filetime(first), filetime(last), filetime(FIRST), rating, 0)


def play_times(own, lastfm=(), version=1):
    times = [*own, *lastfm]
    return struct.pack(f"<IIII{len(times)}Q", version, len(own), len(lastfm), 0, *map(filetime, times))


def location(path, subsong=0):
    return f"{subsong}+file://{path}"


class Profile:
    """A foobar2000 folder with the tables of version 2.25."""

    def __init__(self, folder):
        self.folder = folder
        self.main = sqlite3.connect(folder / "metadb.sqlite")
        self.main.execute("CREATE TABLE config (key TEXT UNIQUE NOT NULL, value TEXT NOT NULL)")
        self.main.execute("INSERT INTO config VALUES ('version', '1')")
        for table in (STATISTICS, PLAY_TIMES):
            self.main.execute(f"CREATE TABLE {table}_data (key INTEGER NOT NULL PRIMARY KEY UNIQUE, value BLOB)")
            self.main.execute(f"CREATE TABLE {table} (key INTEGER NOT NULL, filename TEXT NOT NULL UNIQUE PRIMARY KEY)")
            self.main.execute(f"CREATE INDEX {table}_key ON {table} (key)")
        self.main.commit()

    def add(self, table, key, value, *locations):
        self.main.execute(f"INSERT INTO {table}_data VALUES (?, ?)", (key, value))
        self.main.executemany(f"INSERT INTO {table} VALUES (?, ?)", [(key, item) for item in locations])
        self.main.commit()

    def loves(self, *rows, version=1):
        with sqlite3.connect(self.folder / "customdb_sqlite.db") as custom:
            custom.execute("CREATE TABLE database_version (ver integer(8) NOT NULL default '0')")
            custom.execute("INSERT INTO database_version VALUES (?)", (version,))
            custom.execute("CREATE TABLE quicktag (url TEXT, subsong INT, fieldname TEXT, value TEXT)")
            custom.executemany("INSERT INTO quicktag VALUES (?, -1, ?, ?)", rows)
        custom.close()


@pytest.fixture
def profile(tmp_path):
    made = Profile(tmp_path)
    yield made
    made.main.close()


def test_database_song_joins_counts_exact_times_rating_and_every_file(profile):
    paths = [location("M:\\Группа\\01 雨.flac"), location("M:\\Old\\01 雨.flac")]
    profile.add(STATISTICS, -5, statistics(3, FIRST, LAST, 191), *paths)
    profile.add(PLAY_TIMES, 77, play_times([FIRST, LAST], [FIRST + timedelta(seconds=9)]), paths[0])

    [song] = read_foobar_folder(profile.folder).songs

    assert song.record_id == "fffffffffffffffb"
    assert set(song.files) == {FoobarFile("M:\\Группа\\01 雨.flac"), FoobarFile("M:\\Old\\01 雨.flac")}
    assert (song.play_count, song.first_played, song.last_played, song.rating) == (3, FIRST, LAST, 4)
    assert song.play_times == (FIRST, LAST)
    assert song.lastfm_times == (FIRST + timedelta(seconds=9),)


def test_songs_of_one_cue_file_keep_their_own_number(profile):
    profile.add(STATISTICS, 1, statistics(1, FIRST, FIRST), location("M:\\Live.cue", 1))
    profile.add(STATISTICS, 2, statistics(2, FIRST, LAST), location("M:\\Live.cue", 2))
    songs = read_foobar_folder(profile.folder).songs
    assert {(song.files[0].subsong, song.play_count) for song in songs} == {(1, 1), (2, 2)}


def test_songs_without_plays_or_rating_are_left_out_but_exact_times_alone_are_kept(profile):
    profile.add(STATISTICS, 1, statistics(0), location("M:\\never.flac"))
    profile.add(STATISTICS, 2, statistics(0, rating=63), location("M:\\rated.flac"))
    profile.add(STATISTICS, 3, statistics(0), location("M:\\timed.flac"))
    profile.add(PLAY_TIMES, 9, play_times([FIRST]), location("M:\\timed.flac"))
    songs = {song.files[0].path: song for song in read_foobar_folder(profile.folder).songs}
    assert set(songs) == {"M:\\rated.flac", "M:\\timed.flac"}
    assert songs["M:\\rated.flac"].rating == 1
    assert songs["M:\\timed.flac"].play_times == (FIRST,)


def test_times_that_name_no_single_song_are_reported_and_given_to_none(profile):
    both = [location("M:\\a.flac"), location("M:\\b.flac")]
    profile.add(STATISTICS, 1, statistics(1, FIRST, FIRST), both[0])
    profile.add(STATISTICS, 2, statistics(1, LAST, LAST), both[1])
    profile.add(PLAY_TIMES, 9, play_times([FIRST, LAST]), *both)
    source = read_foobar_folder(profile.folder)
    assert [song.play_times for song in source.songs] == [(), ()]
    assert source.unassigned_play_times == 2


def test_every_song_is_read_across_batches_including_the_extreme_keys(profile, monkeypatch):
    monkeypatch.setattr("music_app.services.foobar_database.BATCH_ROWS", 2)
    keys = [-(2**63), -1, 0, 1, 2**63 - 1]
    for key in keys:
        profile.add(STATISTICS, key, statistics(1, FIRST, FIRST), location(f"M:\\{key}.flac"))
    assert len(read_foobar_folder(profile.folder).songs) == len(keys)


def test_loves_are_named_by_artist_album_and_title(profile):
    profile.loves(
        ("anightrain;;A Night;;Rain;;Дождь", "FAVORITE_DB", "1"),
        ("x;;A Night;;Rain;;Unloved", "FAVORITE_DB", "0"),
        ("x;;A Night;;Rain;;Played", "PLAY_COUNT_DB", "1"),
        ("no names here", "FAVORITE_DB", "1"),
    )
    source = read_foobar_folder(profile.folder)
    assert source.loves == (FoobarLove("A Night", "Rain", "Дождь"),)
    assert source.unreadable_loves == 1


@pytest.mark.parametrize("change", [
    "UPDATE config SET value = '2'",
    "DELETE FROM config",
    f"DROP TABLE {STATISTICS}_data",
    f"INSERT INTO {STATISTICS}_data VALUES (1, x'0102')",
    f"INSERT INTO {PLAY_TIMES}_data VALUES (1, x'0102')",
])
def test_an_unknown_database_layout_is_refused(profile, change):
    profile.main.execute(change)
    profile.main.commit()
    with pytest.raises(FoobarFormatError):
        read_foobar_folder(profile.folder)


@pytest.mark.parametrize("value", [
    play_times([FIRST], version=2), play_times([FIRST])[:-1], play_times([FIRST]) + b"\0"])
def test_damaged_or_newer_play_times_are_refused(profile, value):
    profile.add(PLAY_TIMES, 1, value, location("M:\\a.flac"))
    with pytest.raises(FoobarFormatError):
        read_foobar_folder(profile.folder)


def test_an_unknown_rating_or_loves_version_is_refused(profile):
    profile.loves(version=2)
    with pytest.raises(FoobarFormatError):
        read_foobar_folder(profile.folder)
    (profile.folder / "customdb_sqlite.db").unlink()
    profile.add(STATISTICS, 1, statistics(1, FIRST, FIRST, 7), location("M:\\a.flac"))
    with pytest.raises(FoobarFormatError, match="rating"):
        read_foobar_folder(profile.folder)


def test_a_folder_without_foobar_and_a_broken_file_are_refused(tmp_path):
    with pytest.raises(FoobarFormatError):
        read_foobar_folder(tmp_path)
    assert list(tmp_path.iterdir()) == []
    (tmp_path / "metadb.sqlite").write_bytes(b"not a database" * 100)
    with pytest.raises(FoobarFormatError):
        read_foobar_folder(tmp_path)


def test_play_times_are_optional(profile):
    profile.main.execute(f"DROP TABLE {PLAY_TIMES}")
    profile.main.execute(f"DROP TABLE {PLAY_TIMES}_data")
    profile.add(STATISTICS, 1, statistics(1, FIRST, FIRST), location("M:\\a.flac"))
    [song] = read_foobar_folder(profile.folder).songs
    assert song.play_times == ()


def test_reading_while_foobar_writes_says_busy_and_changes_nothing(profile, monkeypatch):
    monkeypatch.setattr("music_app.services.foobar_database.BUSY_SECONDS", 0.05)
    profile.add(STATISTICS, 1, statistics(1, FIRST, FIRST), location("M:\\a.flac"))
    before = (profile.folder / "metadb.sqlite").read_bytes()
    profile.main.execute("BEGIN EXCLUSIVE")
    with pytest.raises(FoobarBusyError):
        read_foobar_folder(profile.folder)
    profile.main.rollback()
    assert len(read_foobar_folder(profile.folder).songs) == 1
    assert (profile.folder / "metadb.sqlite").read_bytes() == before


def test_foobar_can_save_between_two_batches(profile, monkeypatch):
    monkeypatch.setattr("music_app.services.foobar_database.BATCH_ROWS", 1)
    for key in (1, 2, 3):
        profile.add(STATISTICS, key, statistics(1, FIRST, FIRST), location(f"M:\\{key}.flac"))
    saved = []
    original = foobar_database._song_values

    def save_during_read(value):
        profile.main.execute(f"UPDATE {STATISTICS}_data SET value = ? WHERE key = 3", (statistics(2, FIRST, LAST),))
        profile.main.commit()  # Raises "database is locked" if the reader still holds the file.
        saved.append(True)
        return original(value)

    profile.main.execute("PRAGMA busy_timeout = 0")
    monkeypatch.setattr(foobar_database, "_song_values", save_during_read)
    songs = read_foobar_folder(profile.folder).songs
    assert saved and sorted(song.play_count for song in songs) == [1, 1, 2]


def test_a_save_foobar_never_finished_says_busy_and_is_left_for_foobar(profile, tmp_path_factory):
    for key in range(200):
        profile.add(STATISTICS, key, statistics(1, FIRST, FIRST), location(f"M:\\{key}.flac"))
    profile.main.execute("PRAGMA cache_size = 1")
    profile.main.execute(f"UPDATE {STATISTICS} SET filename = filename || 'x'")
    crashed = tmp_path_factory.mktemp("crashed")
    for name in ("metadb.sqlite", "metadb.sqlite-journal"):
        shutil.copyfile(profile.folder / name, crashed / name)
    profile.main.rollback()
    before = {item.name: item.read_bytes() for item in crashed.iterdir()}
    with pytest.raises(FoobarBusyError):
        read_foobar_folder(crashed)
    assert {item.name: item.read_bytes() for item in crashed.iterdir()} == before


XML = ('<PlaybackStatistics Version="{version}" Mapping="{mapping}">\n'
       '  <Entry ID="fffffffffffffffb" Count="2" FirstPlayed="{first}" LastPlayed="{last}" Added="{first}" Rating="234" />\n'
       '  <Entry ID="0000000000000002" Count="0" Added="{first}" />\n</PlaybackStatistics>\n')


def write_xml(path, version="3.0", mapping="C653739F-14B3-4EF2-819B-A3E2883230AE"):
    path.write_text(XML.format(version=version, mapping=mapping, first=filetime(FIRST), last=filetime(LAST)), encoding="utf-8")
    return path


def test_xml_export_has_ids_that_the_foobar_folder_turns_into_files(profile):
    [song] = read_xml_export(write_xml(profile.folder / "stats.xml")).songs
    assert (song.record_id, song.play_count, song.first_played, song.last_played, song.rating) == (
        "fffffffffffffffb", 2, FIRST, LAST, 5)
    assert song.files == ()
    profile.add(STATISTICS, -5, statistics(2, FIRST, LAST), location("M:\\a.flac"))
    assert read_song_files(profile.folder, [song.record_id, "0000000000000009"]) == {
        song.record_id: (FoobarFile("M:\\a.flac"),)}


@pytest.mark.parametrize("change", [{"version": "4.0"}, {"mapping": "00000000-0000-0000-0000-000000000000"}])
def test_xml_of_another_version_or_song_numbering_is_refused(tmp_path, change):
    with pytest.raises(FoobarFormatError):
        read_xml_export(write_xml(tmp_path / "stats.xml", **change))


@pytest.mark.parametrize("text", ["", "<PlaybackStatistics", "<Other/>",
    '<PlaybackStatistics Version="3.0" Mapping="C653739F-14B3-4EF2-819B-A3E2883230AE"><Entry ID="1" Count="many"/></PlaybackStatistics>'])
def test_damaged_xml_is_refused(tmp_path, text):
    path = tmp_path / "stats.xml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(FoobarFormatError):
        read_xml_export(path)


def milliseconds(*times):
    return "[" + ", ".join(str(int(time.timestamp() * 1000)) for time in times) + "]"


def write_text(path, *rows, encoding="utf-8"):
    columns = list(rows[0])
    lines = ["\t".join(columns), *("\t".join(row[column] for column in columns) for row in rows)]
    path.write_text("\r\n".join(lines) + "\r\n", encoding=encoding, newline="")
    return path


STANDARD = {"path": "M:\\a.flac", "artist": "Группа", "album": "雨", "title": '"Heroes"', "rating": "4", "play_count": "2",
            "first_played": "2024-07-01 12:00:05", "last_played": "2024-07-03 12:00:05"}
UNPLAYED = {**STANDARD, "path": "M:\\b.flac", "rating": "?", "play_count": "0", "first_played": "N/A", "last_played": "N/A"}


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_standard_text_export_reads_local_times_in_the_chosen_zone(tmp_path, encoding):
    source = read_text_export(write_text(tmp_path / "x.tsv", STANDARD, UNPLAYED, encoding=encoding), DENVER)
    [song] = source.songs
    assert song.files == (FoobarFile("M:\\a.flac"),)
    assert (song.tags["artist"], song.tags["album"], song.tags["title"]) == ("Группа", "雨", '"Heroes"')
    assert (song.play_count, song.rating, song.first_played, song.last_played) == (2, 4, FIRST, LAST)
    assert song.record_id is None and not song.loved


def test_enhanced_text_export_reads_exact_times_without_a_zone(tmp_path):
    row = {**STANDARD, "played_times_js": milliseconds(FIRST, LAST), "lastfm_played_times_js": milliseconds(LAST)}
    [song] = read_text_export(write_text(tmp_path / "x.tsv", row), ZoneInfo("Asia/Tokyo")).songs
    assert song.play_times == (FIRST, LAST)
    assert song.lastfm_times == (LAST,)


def test_text_times_written_with_one_fixed_offset_are_read_with_that_offset(tmp_path):
    winter = datetime(2024, 1, 5, 18, 0, tzinfo=timezone.utc)
    row = {**STANDARD, "first_played": "2024-01-05 12:00:00", "last_played": "2024-07-01 12:00:05",
           "played_times": '["2024-01-05 12:00:00", "2024-07-01 12:00:05"]', "played_times_js": milliseconds(winter, FIRST)}
    source = read_text_export(write_text(tmp_path / "x.tsv", row), DENVER)
    assert (source.songs[0].first_played, source.songs[0].last_played) == (winter, FIRST)
    assert source.clock == timezone(timedelta(hours=-6))


def test_text_times_that_fit_the_chosen_zone_keep_it(tmp_path):
    winter = datetime(2024, 1, 5, 18, 0, tzinfo=timezone.utc)
    row = {**STANDARD, "played_times": '["2024-01-05 11:00:00", "2024-07-01 12:00:05"]',
           "played_times_js": milliseconds(winter, FIRST)}
    assert read_text_export(write_text(tmp_path / "x.tsv", row), DENVER).clock == DENVER


def test_exact_times_without_the_exact_column_use_the_local_column(tmp_path):
    row = {**STANDARD, "played_times": '["2024-07-01 12:00:05"]'}
    assert read_text_export(write_text(tmp_path / "x.tsv", row), DENVER).songs[0].play_times == (FIRST,)


def test_export_written_with_quoted_fields_reads_the_same_as_a_raw_one(tmp_path):
    quoted = {**STANDARD, "title": '"""Heroes"""', "played_times": '"[""2024-07-01 12:00:05""]"',
              "played_times_js": milliseconds(FIRST)}
    raw = {**STANDARD, "played_times": '["2024-07-01 12:00:05"]', "played_times_js": milliseconds(FIRST)}
    [from_quoted] = read_text_export(write_text(tmp_path / "quoted.tsv", quoted), DENVER).songs
    [from_raw] = read_text_export(write_text(tmp_path / "raw.tsv", raw), DENVER).songs
    assert from_quoted.tags["title"] == from_raw.tags["title"] == '"Heroes"'
    assert from_quoted.play_times == from_raw.play_times == (FIRST,)


@pytest.mark.parametrize(("value", "loved"), [("1", True), ("♥", True), ("0", False), ("$if($ifequal(", False), ("", False), ("?", False)])
def test_any_love_column_marks_the_song_loved(tmp_path, value, loved):
    row = {**STANDARD, "favorite": "", "loved": value}
    assert read_text_export(write_text(tmp_path / "x.tsv", row), DENVER).songs[0].loved is loved


@pytest.mark.parametrize(("change", "message"), [
    ({"play_count": "two"}, "row 2.*play_count"), ({"rating": "9"}, "row 2.*rating"),
    ({"first_played": "yesterday"}, "row 2.*first_played"), ({"played_times_js": "[1, oops"}, "row 2.*played_times_js"),
    ({"title": "A\tB"}, "row 2.*columns")])
def test_damaged_text_rows_are_named(tmp_path, change, message):
    row = {**STANDARD, "played_times_js": "", **change}
    with pytest.raises(FoobarFormatError, match=message):
        read_text_export(write_text(tmp_path / "x.tsv", row), DENVER)


@pytest.mark.parametrize("header", ["", "artist\ttitle", "path\ttitle", "path\tplay_count\tplay_count"])
def test_text_without_the_needed_columns_is_refused(tmp_path, header):
    path = tmp_path / "x.tsv"
    path.write_text(header + "\n", encoding="utf-8")
    with pytest.raises(FoobarFormatError):
        read_text_export(path, DENVER)


def test_a_file_that_is_not_text_is_refused(tmp_path):
    path = tmp_path / "x.tsv"
    path.write_bytes(b"path\tplay_count\n\xff\xfe\x00\x81\t1\n")
    with pytest.raises(FoobarFormatError):
        read_text_export(path, DENVER)


def test_a_song_known_only_from_downloaded_scrobbles_is_left_out(profile):
    profile.add(STATISTICS, 1, statistics(0), location("M:\\a.flac"))
    profile.add(PLAY_TIMES, 9, play_times([], [FIRST]), location("M:\\a.flac"))
    assert read_foobar_folder(profile.folder).songs == ()


def test_an_endless_field_is_refused_by_row(tmp_path):
    with pytest.raises(FoobarFormatError, match="row"):
        read_text_export(write_text(tmp_path / "x.tsv", {**STANDARD, "title": "x" * 200_000}), DENVER)
