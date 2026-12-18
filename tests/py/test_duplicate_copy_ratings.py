"""Duplicate copies with different ratings: each copy's rating is the album rating its files' tags carry. When
two copies carry different ratings, Problematic Files flags the album "Different ratings" beside "Duplicate files"
(no chooser)."""
from music_app.services.library_browse_postgres import (
    _problematic_album_reasons,
    _problematic_album_scope_reasons,
    duplicate_copy_ratings,
)


def _copy(folder, rating, titles=("One", "Two")):
    return {"folder_path": folder, "tracks": [
        {"path": f"{folder}/{number:02d}.flac", "title": title, "album_rating": rating}
        for number, title in enumerate(titles, 1)
    ]}


def _album(*copies, **overrides):
    return {"key": "artist::album", "name": "Album", "album_artist": "Artist", "year": 2001,
            "cover_path": "cover.jpg", "has_duplicate_files": True, "duplicate_sources": list(copies),
            "_ignored_repair_keys": set(), **overrides}


def test_each_copy_rating_is_the_rating_its_files_carry():
    assert duplicate_copy_ratings([_copy("A", 9), _copy("B", 7), _copy("C", 0)]) == [9, 7, None]


def test_a_copy_whose_files_disagree_takes_its_first_rated_file():
    copy = _copy("A", 0)
    copy["tracks"][1]["album_rating"] = 6
    assert duplicate_copy_ratings([copy]) == [6]


def test_copies_with_different_ratings_are_flagged_beside_duplicate_files():
    album = _album(_copy("A", 9), _copy("B", 7))
    for reasons in (_problematic_album_reasons(album), _problematic_album_scope_reasons(album)):
        assert "Duplicate files" in reasons
        assert "Different ratings" in reasons


def test_copies_with_one_rating_or_an_unrated_copy_are_not_flagged():
    # An unrated copy has no rating to differ from: the other copy's rating stands.
    for album in (_album(_copy("A", 8), _copy("B", 8)), _album(_copy("A", 8), _copy("B", 0))):
        assert "Different ratings" not in _problematic_album_reasons(album)
        assert "Different ratings" not in _problematic_album_scope_reasons(album)


def test_a_deferred_listing_is_read_through_its_materializer():
    album = _album(duplicate_sources=None, _duplicate_source_materializer=lambda: [_copy("A", 9), _copy("B", 7)])
    assert "Different ratings" in _problematic_album_scope_reasons(album)


def test_an_album_without_copies_is_never_flagged():
    album = _album(_copy("A", 9), has_duplicate_files=False)
    assert "Different ratings" not in _problematic_album_scope_reasons(album)


def _cache_entry(path, rating, category):
    return {"path": path, "mtime": 1.0, "size": 1, "album": "Album", "album_artist": "Artist", "artist": "Artist",
            "title": path.rsplit("/", 1)[-1], "track_number": 1, "year": 2001, "album_rating": rating,
            "library_root_id": category, "library_root_category": category}


def test_the_album_rating_is_the_first_one_read_with_main_library_copies_first():
    from music_app.services.library import build_albums_from_file_cache

    # The hoard copy is read first, but a Main Music Library copy's rating comes first.
    cache = {entry["path"]: entry for entry in (
        _cache_entry("H:/Hoard/Album/01.flac", 7, "hoard"),
        _cache_entry("M:/Main/Album/01.flac", 9, "main_library"),
        _cache_entry("M:/Main/Album (2)/01.flac", 6, "main_library"),
    )}
    [album] = build_albums_from_file_cache(cache)
    assert album.album_rating == 9


def test_without_a_main_library_rating_the_first_rating_read_stands():
    from music_app.services.library import build_albums_from_file_cache

    cache = {entry["path"]: entry for entry in (
        _cache_entry("M:/Main/Album/01.flac", 0, "main_library"),
        _cache_entry("H:/Hoard/Album/01.flac", 7, "hoard"),
        _cache_entry("A:/Arrivals/Album/01.flac", 5, "new_arrivals"),
    )}
    [album] = build_albums_from_file_cache(cache)
    assert album.album_rating == 7


def test_the_stored_file_tag_rating_takes_a_main_library_copy_first():
    from types import SimpleNamespace

    from music_app.services.scan_cache_persistence import _raw_tag_album_rating_from_file_entries

    entries = {path: {"album_rating": rating, "library_root_category": category} for path, rating, category in (
        ("H:/Hoard/01.flac", 7, "hoard"), ("M:/Main/01.flac", 9, "main_library"), ("M:/Main (2)/01.flac", 6, "main_library"),
    )}
    album = SimpleNamespace(tracks=[SimpleNamespace(path=path) for path in entries], album_rating=7)
    assert _raw_tag_album_rating_from_file_entries(album, entries) == 9
    entries["M:/Main/01.flac"]["album_rating"] = entries["M:/Main (2)/01.flac"]["album_rating"] = 0
    assert _raw_tag_album_rating_from_file_entries(album, entries) == 7
