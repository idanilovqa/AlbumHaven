"""Problematic Files' "Album in multiple folders": one album whose tracks sit in folders
that are not one album folder is listed with that reason, which Combine joins. Copies of one album are
"Duplicate files" instead, and an album in one folder (with its disc folders) is never listed for it."""
import pytest

from music_app.services.library_browse_postgres import _problematic_album_reasons, _problematic_album_scope_reasons

REASON = "Album in multiple folders"


def _track(path, number, title, disc=None):
    return {"path": path, "track_number": number, "disc_number": disc, "title": title}


def _album(tracks, **overrides):
    return {"key": "artist::album", "name": "Album", "album_artist": "Artist", "year": 2001,
            "cover_path": "cover.jpg", "tracks": tracks, "_ignored_repair_keys": set(), **overrides}


SPLIT = [_track("M:/Band/Album/01.flac", 1, "One"), _track("M:/Band/Album/03.flac", 3, "Three"),
         _track("N:/Elsewhere/Album/02.flac", 2, "Two"), _track("N:/Elsewhere/Album/04.flac", 4, "Four")]


@pytest.mark.parametrize("reasons", [_problematic_album_reasons, _problematic_album_scope_reasons])
def test_one_album_in_two_unrelated_folders_is_listed(reasons):
    assert REASON in reasons(_album(SPLIT))


@pytest.mark.parametrize("reasons", [_problematic_album_reasons, _problematic_album_scope_reasons])
def test_disc_folders_of_one_album_folder_are_not_listed(reasons):
    tracks = [_track("M:/Band/Album/CD1/01.flac", 1, "One", 1), _track("M:/Band/Album/CD2/01.flac", 1, "Two", 2)]
    assert REASON not in reasons(_album(tracks))
    assert REASON not in reasons(_album(SPLIT[:2]))


@pytest.mark.parametrize("reasons", [_problematic_album_reasons, _problematic_album_scope_reasons])
def test_copies_of_one_album_are_duplicate_files_not_this(reasons):
    album = _album(SPLIT, has_duplicate_files=True, duplicate_sources=[])
    assert REASON not in reasons(album)
    assert "Duplicate files" in reasons(album)


def test_the_detail_lists_each_album_folder_with_its_tracks_for_combine():
    from music_app.services.library_browse_postgres import _problematic_album_detail_payload

    tracks = [*SPLIT, _track("N:/Elsewhere/Album/CD2/01.flac", 1, "Five", 2)]
    detail = _problematic_album_detail_payload(_album(tracks, _file_entries=[dict(track) for track in tracks]))
    sources = detail["folder_sources"]
    assert [source["folder_path"] for source in sources] == ["M:/Band/Album", "N:/Elsewhere/Album"]
    assert [[track["path"] for track in source["tracks"]] for source in sources] == [
        ["M:/Band/Album/01.flac", "M:/Band/Album/03.flac"],
        ["N:/Elsewhere/Album/02.flac", "N:/Elsewhere/Album/04.flac", "N:/Elsewhere/Album/CD2/01.flac"]]


def test_the_detail_gives_each_folders_files_their_own_album_rating_for_combine():
    """The album's tracks carry no rating; its files' entries do. Combine compares the folders' ratings."""
    from music_app.services.library_browse_postgres import _problematic_album_detail_payload
    from music_app.services.rating_choice import copies_of_one_album

    entries = [{**track, "album_rating": 4 if track["path"].startswith("M:") else 9} for track in SPLIT]
    sources = _problematic_album_detail_payload(_album(SPLIT, _file_entries=entries))["folder_sources"]
    assert [[track["album_rating"] for track in source["tracks"]] for source in sources] == [[4, 4], [9, 9]]
    assert [copy["rating"] for copy in copies_of_one_album(sources)] == [4, 9]


def test_an_album_in_one_folder_has_no_folder_sources():
    from music_app.services.library_browse_postgres import _problematic_album_detail_payload

    tracks = [_track("M:/Band/Album/01.flac", 1, "One"), _track("M:/Band/Album/02.flac", 2, "Two", )]
    album = _album(tracks, _file_entries=[{**track, "album": "Album"} for track in tracks], cover_path=None)
    assert _problematic_album_detail_payload(album)["folder_sources"] == []


@pytest.mark.parametrize("reasons", [_problematic_album_reasons, _problematic_album_scope_reasons])
def test_an_album_with_files_in_a_mixed_folder_is_left_to_that_problem(reasons):
    # A folder holding several albums' files is its own problem; Combine never joins into or out of it.
    entries = [{**track, "_mixed_album_folder": track["path"].startswith("N:")} for track in SPLIT]
    assert REASON not in reasons(_album(SPLIT, _file_entries=entries))


def test_the_songs_of_an_album_in_one_folder_are_not_compared(monkeypatch):
    from music_app.services import album_local_membership, album_separation

    asked, place = [], album_local_membership.physical_album_folder
    monkeypatch.setattr(album_local_membership, "physical_album_folder",
                        lambda path: asked.append(path) or place(path))
    monkeypatch.setattr(album_separation, "album_folder_groups", lambda _tracks: pytest.fail("songs compared"))
    album = _album([_track(f"M:/Band/Album/{number:03}.flac", number, f"Song {number}") for number in range(1, 151)])
    assert REASON not in _problematic_album_reasons(album)
    assert asked == ["M:/Band/Album/150.flac"], "one song names the folder of them all"
