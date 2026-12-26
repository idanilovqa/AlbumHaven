"""The Problematic Files payload looks up copies and builds items only for the albums it was asked for."""
from __future__ import annotations

from types import SimpleNamespace

from music_app.services import library_browse_postgres as browse


def _row(album_id, key, path):
    return {"album_id": album_id, "album_key": key, "file_private_path": path}


def _album(key, *paths, persisted=None):
    return {"key": key, "_persisted_album_key": persisted or key, "_duplicate_candidate": True,
            "tracks": [{"path": path} for path in paths]}


def _build(monkeypatch, rows, albums, **options):
    looked_up, summarized = [], []
    monkeypatch.setattr(browse, "_problematic_album_projection_payloads", lambda _rows: list(albums))
    monkeypatch.setattr(browse, "_problematic_album_summary_payload", lambda album: (
        summarized.append(album["key"]), {"key": album["key"], "name": album["key"]})[1])
    repository = SimpleNamespace(
        _attach_duplicate_sources=lambda found, **_options: looked_up.extend(album["key"] for album in found))
    payload = browse.PostgresLibraryBrowseRepository._build_problematic_files_payload_from_rows(
        repository, connection=object(), rows=rows, missing_rows=[], include_initial_detail=False, **options)
    return [item["key"] for item in payload["items"]], looked_up, summarized


def test_an_asked_albums_folder_neighbours_are_neither_looked_up_nor_summarized(monkeypatch):
    neighbours = range(2, 142)
    rows = [_row(album_id, f"album-{album_id}", f"/shared/{album_id}.flac") for album_id in (1, *neighbours)]
    albums = [_album(row["album_key"], row["file_private_path"]) for row in rows]

    items, looked_up, summarized = _build(monkeypatch, rows, albums, album_ids=[1])

    assert items == looked_up == summarized == ["album-1"]


def test_a_loose_group_is_kept_and_a_payload_without_asked_albums_keeps_every_album(monkeypatch):
    rows = [_row(None, "loose", "/shared/stray.flac"), _row(2, "album-2", "/shared/2.flac")]
    albums = [_album("loose", "/shared/stray.flac"), _album("album-2", "/shared/2.flac")]

    assert _build(monkeypatch, rows, albums, album_ids=[])[0] == ["loose"]
    assert sorted(_build(monkeypatch, rows, albums)[0]) == ["album-2", "loose"]


def test_a_separate_release_that_starts_with_a_neighbours_row_is_kept_for_the_asked_albums_files(monkeypatch):
    rows = [_row(2, "album-2", "/shared/2.flac"), _row(1, "album-1", "/shared/1.flac")]
    release = _album("release::year::2004", "/shared/2.flac", "/shared/1.flac", persisted="album-2")

    assert _build(monkeypatch, rows, [release], album_ids=[1])[0] == ["release::year::2004"]
