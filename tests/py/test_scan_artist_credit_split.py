"""A scan splits a multi-artist track tag exactly as a tag edit does (owner, 2026-12-15).

Both paths use track_artist_credit_members(value, album owner): a scan reads the
tag into the file entry's "artists", an edit derives them from the edited
"artist" text in _structural_file_entry_delta. The same file must persist the
same track artist credits either way.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from music_app.services import metadata, scan_cache_persistence
from music_app.services.library import build_albums_from_file_cache

OWNER = "Transatlantic"

CASES = [
    pytest.param("Transatlantic; Neal Morse", OWNER, ["Transatlantic", "Neal Morse"], id="semicolon"),
    pytest.param("Neal Morse; Transatlantic", OWNER, ["Transatlantic", "Neal Morse"], id="semicolon-owner-first"),
    pytest.param("Transatlantic feat. Neal Morse", OWNER, ["Transatlantic", "Neal Morse"], id="feat-owner"),
    pytest.param("Neal Morse feat. Mike Portnoy", OWNER, ["Neal Morse feat. Mike Portnoy"], id="feat-not-owner"),
    pytest.param("Transatlantic / Neal Morse", OWNER, ["Transatlantic", "Neal Morse"], id="slash-with-owner"),
    pytest.param("Jordsjø / Breidablik", OWNER, ["Jordsjø / Breidablik"], id="slash-without-owner"),
    pytest.param(
        "Ария; Guest One; Guest Two; Guest One", "Ария", ["Ария", "Guest One", "Guest Two"], id="duplicates",
    ),
]


def _scanned_entry(monkeypatch, tmp_path, credit: str | list[str], owner: str | None) -> tuple[str, dict[str, object]]:
    path = tmp_path / "01 - Track.mp3"
    path.touch()
    tags = {
        "album": SimpleNamespace(text=["Bridge Across Forever"]),
        "artist": SimpleNamespace(text=credit if isinstance(credit, list) else [credit]),
        "title": SimpleNamespace(text=["Track"]),
        "tracknumber": SimpleNamespace(text=["1"]),
    }
    if owner is not None:
        tags["albumartist"] = SimpleNamespace(text=[owner])
    monkeypatch.setattr(metadata, "read_tags", lambda _path: tags)
    return str(path), metadata.read_metadata_for_file(path)


def _persisted_track_credits(path: str, entry: dict[str, object]) -> tuple[list[str], set[str]]:
    cache = {path: entry}
    artist_rows, _albums, _featured, track_rows, _files = scan_cache_persistence._inventory_rows_from_albums(
        cache, build_albums_from_file_cache(cache),
    )
    return list(track_rows[0]["metadata"].obj["artists"]), {row["name"] for row in artist_rows}


@pytest.mark.parametrize(("credit", "owner", "expected"), CASES)
def test_a_scanned_multi_artist_tag_persists_separate_artists(monkeypatch, tmp_path, credit, owner, expected):
    path, entry = _scanned_entry(monkeypatch, tmp_path, credit, owner)

    assert entry["artist"] == credit, "the displayed credit text is the tag as written"
    assert entry["artists"] == expected
    track_artists, artist_names = _persisted_track_credits(path, entry)
    assert track_artists == expected
    assert set(expected) <= artist_names
    assert credit not in artist_names or credit in expected


@pytest.mark.parametrize(("credit", "owner", "expected"), CASES)
def test_scan_and_tag_edit_give_one_file_identical_artist_credits(monkeypatch, tmp_path, credit, owner, expected):
    path, scanned = _scanned_entry(monkeypatch, tmp_path, credit, owner)
    before_edit = {**scanned, "artist": owner, "artists": [owner]}
    edited = {**before_edit, "artist": credit}

    delta = scan_cache_persistence._structural_file_entry_delta(before_edit, edited)
    edited_entry = {**before_edit, **delta}

    assert delta["artists"] == scanned["artists"] == expected
    assert _persisted_track_credits(path, edited_entry) == _persisted_track_credits(path, scanned)


@pytest.mark.parametrize(("credit", "expected"), [
    ("Transatlantic; Neal Morse", ["Transatlantic", "Neal Morse"]),
    # The owner is the whole credit here, so no owner-led feat. is recognised.
    ("Transatlantic feat. Neal Morse", ["Transatlantic feat. Neal Morse"]),
    ("Transatlantic / Neal Morse", ["Transatlantic", "Neal Morse"]),
])
@pytest.mark.parametrize("album_artist", [None, ""], ids=["no-album-artist-tag", "empty-album-artist-tag"])
def test_without_an_album_artist_tag_scan_and_edit_use_one_owner(monkeypatch, tmp_path, credit, expected, album_artist):
    # The owner both paths pass is the entry's album_artist, which falls back to the track artist.
    path, scanned = _scanned_entry(monkeypatch, tmp_path, credit, album_artist)
    before_edit = {**scanned, "artist": "Earlier", "artists": ["Earlier"]}
    edited = {**before_edit, "artist": credit}
    delta = scan_cache_persistence._structural_file_entry_delta(before_edit, edited)

    assert scanned["album_artist"] == credit
    assert delta["artists"] == scanned["artists"] == expected
    assert _persisted_track_credits(path, {**before_edit, **delta}) == _persisted_track_credits(path, scanned)


@pytest.mark.parametrize(("values", "owner"), [
    (["Neal Morse", "Mike Portnoy feat. Transatlantic"], OWNER),
    (["Neal Morse", "Transatlantic"], OWNER),
    (["Brian Eno", "David Byrne"], "Brian Eno & David Byrne"),
    (["Jordsjø", "Breidablik"], "Jordsjø / Breidablik"),
])
def test_a_multi_value_artist_tag_without_separators_keeps_its_values(monkeypatch, tmp_path, values, owner):
    path, entry = _scanned_entry(monkeypatch, tmp_path, values, owner)

    assert entry["artists"] == values
    assert _persisted_track_credits(path, entry)[0] == values


def test_each_value_of_a_multi_value_tag_follows_the_rule(monkeypatch, tmp_path):
    _path, entry = _scanned_entry(
        monkeypatch, tmp_path, ["Transatlantic feat. Neal Morse", "Roine Stolt; Neal Morse"], OWNER)

    assert entry["artists"] == ["Transatlantic", "Neal Morse", "Roine Stolt"]


def test_a_name_repeated_across_values_is_credited_once_in_first_order(monkeypatch, tmp_path):
    _path, entry = _scanned_entry(
        monkeypatch, tmp_path, ["Neal Morse; Roine Stolt", "roine stolt", "Neal Morse"], OWNER)

    assert entry["artists"] == ["Neal Morse", "Roine Stolt"]
