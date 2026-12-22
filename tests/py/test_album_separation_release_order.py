"""Album separation's order: a stored MusicBrainz release first, then a Discogs release, and the folder rule only
when neither says anything. A family whose release's tracks cover all its tracks stays one album."""
from __future__ import annotations

from music_app.services.album_separation_postgres import decide_album_separation

BASE = "harbor field::tidal atlas"


def _rows(*, musicbrainz=None, discogs=None):
    """separation_tracks_sql's rows: two folders the folder rule separates (different songs at every position)."""
    rows = []
    for folder, prefix, count, first in (("7/X:/Music/Tidal Atlas (Remaster)", "Remaster", 9, 100),
                                         ("7/X:/Music/Tidal Atlas (Live)", "Live", 10, 200)):
        for number in range(1, count + 1):
            rows.append({"album_key": BASE, "current_key": BASE, "album_id": 5, "track_id": first + number,
                         "title": f"{prefix} {number}", "disc_number": 1, "track_number": number,
                         "duration_seconds": 100.0 * (first // 100) + number, "folder": folder,
                         "stored": False, "kept": False,
                         "musicbrainz_tracks": musicbrainz, "discogs_tracks": discogs})
    return rows


def _parts(rows):
    _tracks, _stored, decided, moves = decide_album_separation(rows)
    return sorted(set(zip(decided["album_keys"], decided["indexes"]))), len(moves)


def test_with_no_release_the_folder_rule_separates():
    parts, moves = _parts(_rows())
    assert parts == [(BASE, 0), (BASE, 1)] and moves == 10


def test_a_musicbrainz_release_covering_every_track_keeps_the_family_one_album():
    assert _parts(_rows(musicbrainz=19)) == ([], 0)


def test_a_musicbrainz_release_holding_fewer_tracks_leaves_it_to_the_folder_rule():
    parts, _moves = _parts(_rows(musicbrainz=16, discogs=19))
    assert len(parts) == 2, "MusicBrainz said which release it is; Discogs is not asked"


def test_a_discogs_release_covering_every_track_keeps_it_one_album_when_musicbrainz_says_nothing():
    assert _parts(_rows(discogs=19)) == ([], 0)
    assert len(_parts(_rows(discogs=12))[0]) == 2
