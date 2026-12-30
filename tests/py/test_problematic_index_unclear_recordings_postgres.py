"""An album with tracks whose recording is unclear is labelled "MBID: Recordings unclear" in the persisted
Problematic Files index (real Postgres), with each track and why; a stored track identity that becomes, changes or
stops being such a case marks its album, and one stored again unchanged marks nothing (0564)."""
from __future__ import annotations

from music_app.services import musicbrainz_problem_labels as labels
from tests.py.test_problematic_index_musicbrainz_labels_postgres import (  # noqa: F401 (live fixtures)
    _album,
    _by_name,
    _clear_marks,
    _marked,
    _page,
    _sql,
    labelled_library,
    watcher_repair_inventory,
)

_STORE = ("insert into library.local_track_identities (track_id, library_id, state, reason, matcher_version,"
          " observed_at) select tracks.id, tracks.library_id, 'unresolved', %(reason)s, 1, now()"
          " from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id"
          " where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s"
          " on conflict (track_id) do update set reason = excluded.reason, observed_at = excluded.observed_at")


def test_live_tracks_with_an_unclear_recording_label_their_album_and_only_a_change_marks_it(labelled_library):
    fixture = labelled_library
    album = _album(fixture, "Plain Album")
    _clear_marks(fixture)
    _sql(fixture, _STORE, {**album, "reason": "album_undecided"})
    assert not _marked(fixture, album), "an undecided album is no unclear recording"
    _sql(fixture, _STORE, {**album, "reason": "length_conflict"})
    assert _marked(fixture, album)

    found = _by_name(_page(fixture))["Plain Album"]
    assert labels.UNCLEAR_RECORDINGS_LABEL in found["problem_reasons"]
    tracks = found["musicbrainz_unclear_recordings"]["tracks"]
    assert tracks and {track["reason"] for track in tracks} == {"length_conflict"} and all(
        track["track_id"] and track["title"] for track in tracks)
    assert "musicbrainz_unclear_recordings" not in _by_name(_page(fixture, owner=False)).get("Plain Album", {})

    # 0567 and 0568: another artist at the place is such a case too.
    _clear_marks(fixture)
    _sql(fixture, _STORE, {**album, "reason": "credit_conflict"})
    assert _marked(fixture, album)
    assert {track["reason"] for track in _by_name(_page(fixture))["Plain Album"]["musicbrainz_unclear_recordings"][
        "tracks"]} == {"credit_conflict"}
    _sql(fixture, _STORE, {**album, "reason": "length_conflict"})

    _clear_marks(fixture)
    _sql(fixture, _STORE, {**album, "reason": "length_conflict"})
    assert not _marked(fixture, album), "the same result stored again marks nothing"
    _sql(fixture, "delete from library.local_track_identities identity using library.local_tracks tracks,"
                  " library.local_albums albums where tracks.id = identity.track_id and albums.id = tracks.album_id"
                  " and albums.album_key = %(album_key)s", album)
    assert _marked(fixture, album)
    assert labels.UNCLEAR_RECORDINGS_LABEL not in _by_name(_page(fixture)).get("Plain Album", {}).get(
        "problem_reasons", [])
