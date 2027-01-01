"""foobar2000 statistics read from its live databases and its exports. All songs and plays here are made up."""
from __future__ import annotations

import base64
import shutil
import sqlite3
import struct
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from music_app.services import foobar_database, foobar_files
from music_app.services.foobar_database import read_foobar_folder, read_index_file, read_song_files
from music_app.services.foobar_exports import read_text_export, read_xml_export
from music_app.services.foobar_statistics import FoobarBusyError, FoobarFile, FoobarFormatError, FoobarLove
from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
from tests.py.filesystem_operation_counting import count_filesystem_and_media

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

    [song] = read_foobar_folder(profile.folder, DENVER).songs

    assert song.record_id == "fffffffffffffffb"
    assert set(song.files) == {FoobarFile("M:\\Группа\\01 雨.flac"), FoobarFile("M:\\Old\\01 雨.flac")}
    assert (song.play_count, song.first_played, song.last_played, song.rating) == (3, FIRST, LAST, 4)
    assert song.play_times == (FIRST, LAST)
    assert song.lastfm_times == (FIRST + timedelta(seconds=9),)


def test_songs_of_one_cue_file_keep_their_own_number(profile):
    profile.add(STATISTICS, 1, statistics(1, FIRST, FIRST), location("M:\\Live.cue", 1))
    profile.add(STATISTICS, 2, statistics(2, FIRST, LAST), location("M:\\Live.cue", 2))
    songs = read_foobar_folder(profile.folder, DENVER).songs
    assert {(song.files[0].subsong, song.play_count) for song in songs} == {(1, 1), (2, 2)}


def test_songs_without_plays_or_rating_are_left_out_but_exact_times_alone_are_kept(profile):
    profile.add(STATISTICS, 1, statistics(0), location("M:\\never.flac"))
    profile.add(STATISTICS, 2, statistics(0, rating=63), location("M:\\rated.flac"))
    profile.add(STATISTICS, 3, statistics(0), location("M:\\timed.flac"))
    profile.add(PLAY_TIMES, 9, play_times([FIRST]), location("M:\\timed.flac"))
    songs = {song.files[0].path: song for song in read_foobar_folder(profile.folder, DENVER).songs}
    assert set(songs) == {"M:\\rated.flac", "M:\\timed.flac"}
    assert songs["M:\\rated.flac"].rating == 1
    assert songs["M:\\timed.flac"].play_times == (FIRST,)


def test_times_that_name_no_single_song_are_reported_and_given_to_none(profile):
    both = [location("M:\\a.flac"), location("M:\\b.flac")]
    profile.add(STATISTICS, 1, statistics(1, FIRST, FIRST), both[0])
    profile.add(STATISTICS, 2, statistics(1, LAST, LAST), both[1])
    profile.add(PLAY_TIMES, 9, play_times([FIRST, LAST]), *both)
    source = read_foobar_folder(profile.folder, DENVER)
    assert [song.play_times for song in source.songs] == [(), ()]
    assert source.unassigned_play_times == 2


def test_every_song_is_read_across_batches_including_the_extreme_keys(profile, monkeypatch):
    monkeypatch.setattr("music_app.services.foobar_database.BATCH_ROWS", 2)
    keys = [-(2**63), -1, 0, 1, 2**63 - 1]
    for key in keys:
        profile.add(STATISTICS, key, statistics(1, FIRST, FIRST), location(f"M:\\{key}.flac"))
    assert len(read_foobar_folder(profile.folder, DENVER).songs) == len(keys)


def test_loves_and_play_counts_are_named_by_artist_album_and_title(profile):
    profile.loves(
        ("anightrain;;A Night;;Rain;;Дождь", "FAVORITE_DB", "1"),
        ("x;;A Night;;Rain;;Unloved", "FAVORITE_DB", "0"),
        ("x;;A Night;;Rain;;Played", "PLAY_COUNT_DB", "3"),
        ("x;;A Night;;Rain;;Played", "FIRST_PLAYED_DB", "2024-07-01 12:00:05"),
        ("x;;A Night;;Rain;;Played", "LAST_PLAYED_DB", "not a time"),
        ("x;;A Night;;?;;No album", "PLAY_COUNT_DB", "1"),
        ("x;;?;;Rain;;No artist", "PLAY_COUNT_DB", "4"),
        ("x;;A Night;;Rain;;Never played", "PLAY_COUNT_DB", "0"),
        ("no names here", "FAVORITE_DB", "1"),
    )
    source = read_foobar_folder(profile.folder, DENVER)
    assert source.loves == (FoobarLove("A Night", "Rain", "Дождь"),)
    assert source.unreadable_loves == 1
    # A song the plugin counts keeps its names; it has no number and no file of foobar2000's own.
    assert [(song.tags, song.play_count, song.record_id, song.files) for song in source.songs] == [
        ({"artist": "A Night", "album": "Rain", "title": "Played"}, 3, None, ()),
        ({"artist": "A Night", "album": "", "title": "No album"}, 1, None, ())]
    assert (source.songs[0].first_played, source.songs[0].last_played) == (FIRST, None)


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
        read_foobar_folder(profile.folder, DENVER)


@pytest.mark.parametrize("value", [
    play_times([FIRST], version=2), play_times([FIRST])[:-1], play_times([FIRST]) + b"\0"])
def test_damaged_or_newer_play_times_are_refused(profile, value):
    profile.add(PLAY_TIMES, 1, value, location("M:\\a.flac"))
    with pytest.raises(FoobarFormatError):
        read_foobar_folder(profile.folder, DENVER)


def test_an_unknown_rating_or_loves_version_is_refused(profile):
    profile.loves(version=2)
    with pytest.raises(FoobarFormatError):
        read_foobar_folder(profile.folder, DENVER)
    (profile.folder / "customdb_sqlite.db").unlink()
    profile.add(STATISTICS, 1, statistics(1, FIRST, FIRST, 7), location("M:\\a.flac"))
    with pytest.raises(FoobarFormatError, match="rating"):
        read_foobar_folder(profile.folder, DENVER)


def test_a_folder_without_foobar_and_a_broken_file_are_refused(tmp_path):
    with pytest.raises(FoobarFormatError):
        read_foobar_folder(tmp_path, DENVER)
    assert list(tmp_path.iterdir()) == []
    (tmp_path / "metadb.sqlite").write_bytes(b"not a database" * 100)
    with pytest.raises(FoobarFormatError):
        read_foobar_folder(tmp_path, DENVER)


def test_play_times_are_optional(profile):
    profile.main.execute(f"DROP TABLE {PLAY_TIMES}")
    profile.main.execute(f"DROP TABLE {PLAY_TIMES}_data")
    profile.add(STATISTICS, 1, statistics(1, FIRST, FIRST), location("M:\\a.flac"))
    [song] = read_foobar_folder(profile.folder, DENVER).songs
    assert song.play_times == ()


def test_reading_while_foobar_writes_says_busy_and_changes_nothing(profile, monkeypatch):
    monkeypatch.setattr("music_app.services.foobar_database.BUSY_SECONDS", 0.05)
    profile.add(STATISTICS, 1, statistics(1, FIRST, FIRST), location("M:\\a.flac"))
    before = (profile.folder / "metadb.sqlite").read_bytes()
    profile.main.execute("BEGIN EXCLUSIVE")
    with pytest.raises(FoobarBusyError):
        read_foobar_folder(profile.folder, DENVER)
    profile.main.rollback()
    assert len(read_foobar_folder(profile.folder, DENVER).songs) == 1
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
    songs = read_foobar_folder(profile.folder, DENVER).songs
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
        read_foobar_folder(crashed, DENVER)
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
    assert read_foobar_folder(profile.folder, DENVER).songs == ()


def test_an_endless_field_is_refused_by_row(tmp_path):
    with pytest.raises(FoobarFormatError, match="row"):
        read_text_export(write_text(tmp_path / "x.tsv", {**STANDARD, "title": "x" * 200_000}), DENVER)


def index_file(folder, name, entries):
    path = folder / name
    path.write_bytes(b"".join(struct.pack("<IqQ", len(value), key, 0) + value for key, value in entries) + bytes(4))
    return path


def test_the_statistics_file_of_foobar_1x_holds_songs_by_number(profile):
    chosen = index_file(profile.folder, foobar_database.STATISTICS_ID, [
        (-5, statistics(4, FIRST, LAST, 191)), (6, statistics(2)), (7, statistics(0))])
    rated, played = read_index_file(chosen, profile.folder).songs
    assert (rated.record_id, rated.play_count, rated.first_played, rated.last_played, rated.rating) == (
        "fffffffffffffffb", 4, FIRST, LAST, 4)
    assert (played.record_id, played.play_count, played.rating) == ("0000000000000006", 2, None)


@pytest.mark.parametrize("damage", [lambda data: data[:-9], lambda data: b"", lambda data: data + b"more bytes"])
def test_a_damaged_statistics_file_of_foobar_1x_is_refused(tmp_path, damage):
    chosen = index_file(tmp_path, foobar_database.STATISTICS_ID, [(1, statistics(4))])
    chosen.write_bytes(damage(chosen.read_bytes()))
    with pytest.raises(FoobarFormatError):
        read_index_file(chosen, None)


def test_a_chosen_file_says_what_it_is_or_why_it_cannot_be_used(profile, tmp_path):
    profile.loves()
    folder = profile.folder
    assert foobar_files.database_kind(folder / "metadb.sqlite") == ("folder", folder)
    assert foobar_files.database_kind(folder / "customdb_sqlite.db") == ("customdb", folder / "customdb_sqlite.db")
    renamed = tmp_path / "copy.sqlite"
    shutil.copy(folder / "metadb.sqlite", renamed)
    export = tmp_path / "stats.xml"
    export.write_text("<a/>")
    for file, reason in ((renamed, "is named metadb.sqlite"), (export, "not a foobar2000 database"),
                         (tmp_path / "none.sqlite", "was not found")):
        with pytest.raises(foobar_files.FoobarSourceError, match=reason):
            foobar_files.database_kind(file)
    assert foobar_files.statistics_kind(export) == ("xml", export)
    with pytest.raises(foobar_files.FoobarSourceError, match="XML export"):
        foobar_files.statistics_kind(renamed)


def test_the_file_the_browser_chose_is_found_only_when_its_bytes_are_the_same(tmp_path):
    data = bytes(range(256)) * 20
    (tmp_path / "stats.tsv").write_bytes(data)

    def samples(content):
        return [base64.b64encode(content[start:start + 1024]).decode()
                for start in (0, len(content) // 2, len(content) - 1024)]

    def located(name, content):
        return foobar_files.locate(name, len(content), samples(content), [tmp_path])

    assert located("stats.tsv", data) == tmp_path / "stats.tsv"
    assert located("stats.tsv", data[:-1] + b"x") is None
    assert located("../stats.tsv", data) is None
    assert located("notes.docx", data) is None


def test_looking_for_the_chosen_file_does_the_same_work_beside_few_and_many_files(tmp_path, monkeypatch):
    """Bounded interaction: the file is looked up by its name in each folder, whatever else lies there."""
    monkeypatch.setattr(foobar_files, "_fixed_drives", list)
    for name in ("APPDATA", "ProgramFiles", "ProgramFiles(x86)"):
        monkeypatch.delenv(name, raising=False)

    def look_among(files: int) -> OperationCounts:
        folder = tmp_path / str(files)
        folder.mkdir()
        for number in range(files):
            (folder / f"{number}.tsv").write_bytes(b"x")
        sample = base64.b64encode(b"x").decode()
        counts = OperationCounts()
        with count_filesystem_and_media(monkeypatch, counts):
            assert foobar_files.locate("7.tsv", 1, [sample] * 3, [folder]) == folder / "7.tsv"
        return counts

    measure_scale_pair(
        interaction_id="py:routes/api_wave_b_asgi_routes.py#utilities_foobar_source_locate", small=20, large=1000,
        run=look_among, budgets={"filesystem_enumerations": 0, "open_calls": 1, "stat_calls": 12},
        growth=("stat_calls", 0))


def test_an_uploaded_file_is_put_together_from_its_parts_in_order(tmp_path):
    foobar_files.save_part(tmp_path, "Export 2026.tsv", 0, b"one")
    foobar_files.save_part(tmp_path, "Export 2026.tsv", 3, b"two")
    role, file = foobar_files.uploaded_file(tmp_path, "Export 2026.tsv")
    assert (role, file.read_bytes()) == ("statistics", b"onetwo")
    with pytest.raises(foobar_files.FoobarSourceError, match="interrupted"):
        foobar_files.save_part(tmp_path, "Export 2026.tsv", 99, b"three")
    foobar_files.save_part(tmp_path, "Export 2026.tsv", 0, b"new")
    assert file.read_bytes() == b"new"
    with pytest.raises(foobar_files.FoobarSourceError, match="cannot read"):
        foobar_files.save_part(tmp_path, "song.exe", 0, b"x")
