"""Albums built from the scan cache keep a separated part's own album (0429): a track the separation pass put on
``<key>::part::<digest>`` stays there, a part key of another album is ignored, and every other track is grouped
under its tag album's key as before."""
from __future__ import annotations

from pathlib import Path

from music_app.services.library import build_albums_from_file_cache


def _entry(folder, number, **extra):
    path = f"C:/Music/{folder}/{number:02d}.flac"
    return path, {"path": path, "mtime": 1.0, "size": 1, "album": "Solenium", "album_artist": "Vessel Choir",
                  "artist": "Vessel Choir", "title": f"{folder} {number}", "track_number": number,
                  "disc_number": 1, "disc_number_raw": "1", "year": 2020, "duration_seconds": 100, **extra}


def test_a_track_on_its_parts_album_stays_there_when_albums_are_built_from_the_cache():
    plain = build_albums_from_file_cache(dict([_entry("Tampa", 1)]))
    (key,) = [album.key for album in plain]
    part = f"{key}::part::0123456789ab"
    cache = dict([_entry("Tampa", 1), _entry("Tampa", 2),
                  _entry("Polish", 1, album_part_key=part), _entry("Polish", 2, album_part_key=part),
                  _entry("Other", 3, album_part_key="someone::else::part::0123456789ab")])

    albums = {album.key: sorted(Path(track.path).parent.name for track in album.tracks)
              for album in build_albums_from_file_cache(cache)}

    assert albums == {key: ["Other", "Tampa", "Tampa"], part: ["Polish", "Polish"]}
