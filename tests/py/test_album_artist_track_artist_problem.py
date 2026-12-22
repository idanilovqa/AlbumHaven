"""Owner (2026-12-06): an album whose every track names one artist while the album artist is another ("ДДТ •
Прекрасная Любовь", every track by Юрий Шевчук) is listed in Problematic Files as "Album artist does not match
track artist". Compilations, Various Artists and featured or collaborating credits are not."""
from __future__ import annotations

import pytest

from music_app.services.library_browse_postgres import (
    ALBUM_ARTIST_TRACK_ARTIST_REASON,
    _problem_reason_identity_code,
    _problematic_album_reasons,
    _problematic_album_scope_reasons,
)


def _album(album_artist, *track_artists, tracks=3, **overrides):
    entries = [
        {"path": f"A/{number:02d}.flac", "title": f"Song {number}", "album": "Прекрасная Любовь",
         "album_artist": album_artist, "artist": track_artists[(number - 1) % len(track_artists)],
         "year": 2007, "track_number": number}
        for number in range(1, tracks + 1)
    ]
    return {"key": "album", "name": "Прекрасная Любовь", "album_artist": album_artist, "year": 2007,
            "cover_path": "cover.jpg", "tracks": [{"path": entry["path"]} for entry in entries],
            "_file_entries": entries, "_ignored_repair_keys": set(), **overrides}


@pytest.mark.parametrize("reasons", [_problematic_album_reasons, _problematic_album_scope_reasons])
def test_an_album_whose_tracks_all_name_another_artist_is_listed(reasons):
    assert ALBUM_ARTIST_TRACK_ARTIST_REASON in reasons(_album("ДДТ", "Юрий Шевчук"))
    assert ALBUM_ARTIST_TRACK_ARTIST_REASON in reasons(_album("ДДТ", "Юрий Шевчук & Others"))


@pytest.mark.parametrize("album", [
    pytest.param(_album("Юрий Шевчук", "Юрий Шевчук"), id="the same artist"),
    pytest.param(_album("ЮРИЙ  шевчук", "Юрий Шевчук"), id="the same artist spelled in another case"),
    pytest.param(_album("ДДТ", "Юрий Шевчук", "ДДТ"), id="tracks by several artists"),
    pytest.param(_album("Various Artists", "Юрий Шевчук"), id="Various Artists"),
    pytest.param(_album("ДДТ", "Юрий Шевчук", is_compilation=True), id="a compilation"),
    pytest.param(_album("ДДТ", "ДДТ feat. Юрий Шевчук"), id="the album artist leads a featured credit"),
    pytest.param(_album("ДДТ", "Юрий Шевчук & ДДТ"), id="the album artist collaborates"),
    pytest.param(_album("Юрий Шевчук & ДДТ", "ДДТ"), id="the track artist is in the album credit"),
    pytest.param(_album("ДДТ", ""), id="no track artist"),
    pytest.param(_album("ДДТ", "Юрий Шевчук", tracks=1), id="one track"),
])
def test_an_album_that_does_not_credit_another_artist_is_not_listed(album):
    assert ALBUM_ARTIST_TRACK_ARTIST_REASON not in _problematic_album_reasons(album)


def test_the_problem_has_a_stable_identity_code():
    assert _problem_reason_identity_code(ALBUM_ARTIST_TRACK_ARTIST_REASON) == "album-artist-track-artist-mismatch"
