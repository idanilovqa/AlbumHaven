"""The read-only EP folder list (ep_folder_dry_run): which folders the numbering condition catches, and whether a
stored release has exactly their songs by title and length. Writes nothing; folder names only."""
from __future__ import annotations

from music_app.services import ep_folder_dry_run as dry

ALBUM = {"id": 4, "album_key": "lantern coast::harbour lights", "title": "Harbour Lights", "artist": "Lantern Coast",
         "artist_mbid": "00000000-0000-4000-8000-00000000000a"}


def _song(folder, number, title, seconds):
    return {"album_id": 4, "title": title, "disc_number": None, "track_number": number, "duration_seconds": seconds,
            "private_path": f"X:/Music/Lantern Coast/{folder}/{number:02} {title}.flac"}


ALBUM_SONGS = [_song("Harbour Lights", n, title, 200 + n) for n, title in
               enumerate(["Tidewater", "Salt Road", "Beacon", "Driftline", "Undertow"], start=1)]
EP_SONGS = [_song("Beacon EP", 1, "Beacon", 203), _song("Beacon EP", 2, "Undertow", 205),
            _song("Beacon EP", 3, "Night Ferry", 190)]


def test_a_folder_numbered_one_to_n_with_a_song_at_another_position_is_caught_with_both_positions():
    [folder] = dry.caught_folders(ALBUM, ALBUM_SONGS + EP_SONGS)
    assert (folder["folder"], folder["main_folder"]) == ("Beacon EP", "Harbour Lights")
    assert [(song["title"], song["position"], song["album_position"]) for song in folder["songs"]] == [
        ("Beacon", 1, 3), ("Undertow", 2, 5), ("Night Ferry", 3, None)]
    assert "X:/" not in dry.describe({**folder, "verdict": "none"}), "folder names only, never a path"


def test_a_copy_at_the_same_positions_or_with_a_gap_is_not_caught():
    copy = [_song("Harbour Lights (copy)", n, song["title"], song["duration_seconds"])
            for n, song in enumerate(ALBUM_SONGS[:2], start=1)]
    gap = [_song("Loose", 1, "Beacon", 203), _song("Loose", 3, "Undertow", 205)]
    assert dry.caught_folders(ALBUM, ALBUM_SONGS + copy + gap) == []
    assert dry.caught_folders(ALBUM, ALBUM_SONGS) == [], "one folder: nothing to compare"


def test_a_stored_release_with_exactly_those_songs_by_title_and_length_is_named():
    [folder] = dry.caught_folders(ALBUM, ALBUM_SONGS + EP_SONGS)
    musicbrainz = [{"mbid": "m1", "title": "Beacon", "media": [{"tracks": [
        {"title": "Beacon", "length": 204000}, {"title": "Undertow", "length": 206500},
        {"title": "Night Ferry", "length": 188000}]}]}]
    assert dry._verdict(folder, musicbrainz, []) == 'MusicBrainz release "Beacon" (m1)'

    off = [{**musicbrainz[0], "media": [{"tracks": [
        {"title": "Beacon", "length": 204000}, {"title": "Undertow", "length": 230000},
        {"title": "Night Ferry", "length": 188000}]}]}]
    assert dry._verdict(folder, off, []).startswith("titles only"), "a length off by more than the tolerance"

    discogs = [{"id": 77, "title": "Beacon EP", "tracks": [
        {"position": "", "title": "Side A"}, {"position": "A1", "title": "Beacon", "length": "3:23"},
        {"position": "A2", "title": "Undertow", "length": "3:25"}, {"position": "B1", "title": "Night Ferry",
                                                                    "length": "3:10"}]}]
    assert dry._verdict(folder, off, discogs) == 'Discogs release "Beacon EP" (77)', "a heading is no track"
    assert dry._verdict(folder, [], []) == "none"


class _Connection:
    def __init__(self):
        self.statements = []
        self.rolled_back = False

    def execute(self, sql, params=None):
        text = " ".join(sql.split())
        self.statements.append(text)
        if "from app.bootstrap_owners" in text:
            rows = [{"library_id": 1}]
        elif "from library.local_albums" in text:
            rows = [ALBUM] if params["after"] < ALBUM["id"] else []
        elif "from library.local_tracks" in text:
            rows = ALBUM_SONGS + EP_SONGS
        else:
            rows = []
        return type("Rows", (), {"fetchone": lambda _s: rows[0] if rows else None, "fetchall": lambda _s: rows})()

    def rollback(self):
        self.rolled_back = True


def test_the_dry_run_reads_in_keyed_batches_writes_nothing_and_reads_the_releases_once():
    connection = _Connection()
    lines = []
    caught = dry.dry_run(connection, report=lines.append)
    assert len(caught) == 1 and lines[-1] == "Folders caught: 1; with a stored release of exactly those songs: 0"
    assert not any(statement.split(" ", 1)[0].lower() in {"insert", "update", "delete"}
                   for statement in connection.statements)
    assert sum("integration.musicbrainz_releases" in s for s in connection.statements) == 1
    assert sum("integration.discogs_releases" in s for s in connection.statements) == 1
    assert connection.rolled_back


def test_two_songs_of_one_title_against_a_release_track_without_a_length_agree_by_title():
    songs = [{"title": "Lantern Tide", "seconds": 201.0}, {"title": "Lantern Tide", "seconds": None}]
    tracks = [{"title": "Lantern Tide", "length": None}, {"title": "Lantern Tide", "length": 201000}]
    assert dry._same_songs(songs, tracks) == "titles"
    assert dry._same_songs([{"title": "Lantern Tide", "seconds": 201.0}] * 2,
                           [{"title": "Lantern Tide", "length": 201000}] * 2) == "exact"
