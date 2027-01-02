"""A release found by sound as a row of the Edits Queue, and what saving an approved one does. Names invented."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from music_app.services import musicbrainz_loose_track_edits as loose_edits
from music_app.services import sound_lookups
from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

GROUP = "33333333-3333-4333-8333-333333333333"
BAND = "55555555-5555-4555-8555-555555555555"
NOW = datetime(2026, 12, 28, 3, 0, tzinfo=timezone.utc)


def _stored(**row):
    return {"state": None, "title": "Untitled", "artist_name": "Copper Tide", "tracks": [], "sound_release": GROUP, **row}


def test_an_undecided_album_waits_with_the_release_found_alone():
    [row] = compare_stored_album(_stored())["rows"]
    assert (row["kind"], row["field"], row["mode"], row["proposed_value"]) == ("sound_release", "release", "review", GROUP)
    assert row["shown_only"] is True  # Never written into files.
    assert compare_stored_album(_stored(sound_release=None, rename_from="Copper Tide", rename_to="The Copper Tide"))[
        "rows"][0]["kind"] == "artist_rename"


def test_one_removed_from_the_queue_for_good_is_not_listed():
    change = ("release", 0, 0, "", GROUP)
    assert compare_stored_album(_stored(), {change: "confirmed_edit"})["rows"] == []


def test_a_loose_tracks_change_found_by_sound_says_so():
    change = {"field": "title", "current_value": "", "proposed_value": "Harbour Glass", "certain": False, "state": "pending"}
    stored = {"track_id": 7, "compared_title": "Track 07"}
    named, heard = (loose_edits.queue_item({**stored, "changes": [{**change, "found_by": by}]})["rows"][0]
                    for by in ("names", "sound"))
    assert "found_by" not in named and heard["found_by"] == "sound"


class _Info:
    def __init__(self, *, known=True, outcome="saved", album=True):
        self.known, self.outcome, self.album, self.saved = known, outcome, album, []

    def read(self, **_):
        return {"revision": "r1"} if self.album else None

    def verify_context(self, **_):
        return {"album": {"title": "Untitled", "year": None, "tracks": []}}

    def known_artist(self, _mbid):
        return self.known

    def save(self, **named):
        self.saved.append(named)
        return self.outcome


class _MusicBrainz:
    def __init__(self, artist):
        self.artist = artist

    def lookup_artist(self, _mbid):
        return self.artist


@pytest.mark.parametrize("info, status, credits, artist, outcome, saves", [
    ({}, "ok", [BAND], {}, "saved", 1),
    ({"outcome": "unchanged"}, "ok", [BAND], {}, "saved", 1),
    ({"outcome": "changed"}, "ok", [BAND], {}, "later", 1),
    ({"outcome": "withdrawn"}, "ok", [BAND], {}, "withdrawn", 1),
    ({"album": False}, "ok", [BAND], {}, "refused", 0),
    ({}, "unavailable", [], {}, "later", 0),
    ({}, "not_found", [], {}, "refused", 0),
    ({}, "ok", [], {}, "refused", 0),
    ({"known": False}, "ok", [BAND], {"classification": "matched", "artist": {"id": BAND}}, "saved", 1),
    ({"known": False}, "ok", [BAND], {"classification": "unavailable"}, "later", 0),
])
def test_an_approved_release_is_saved_as_musicbrainz_info_saves_one(
        monkeypatch, info, status, credits, artist, outcome, saves):
    from music_app.services import gallery_projection_postgres, musicbrainz_album_info

    drained, asked = [], []
    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain", drained.append)
    monkeypatch.setattr(musicbrainz_album_info, "verify_reference", lambda value, **_: asked.append(value) or {
        "status": status, "credits": [{"artist_mbid": mbid} for mbid in credits]})
    repository = _Info(**info)
    assert sound_lookups.save_release({}, library_id=1, album_key="k", actor_account_id=7, release_group_mbid=GROUP, now=NOW,
                                      client=_MusicBrainz(artist), repository=repository) == outcome
    assert len(repository.saved) == saves and len(drained) == (repository.outcome == "saved") * saves
    assert all(value == f"https://musicbrainz.org/release-group/{GROUP}" for value in asked)
    assert all((named["revision"], named["actor_account_id"]) == ("r1", 7) for named in repository.saved)
