"""Whose album a release is: a renamed artist, the same act under a contained name, its band or member, or
a compilation listing it. Each fixture is named for the library album whose shape it copies, with invented
names."""
from __future__ import annotations

from music_app.services.musicbrainz_release_identity import accept_credit, artist_rename

KALE = "00000000-0000-4000-8000-0000000000e1"
OTHER_OBK = "00000000-0000-4000-8000-0000000000e2"
VESTRA = "00000000-0000-4000-8000-0000000000e3"


class _ArtistSearch:
    def __init__(self, hits, aliases=()):
        self.hits, self.aliases, self.calls = hits, aliases, []

    def call(self, method, *args, **_kwargs):
        self.calls.append((method, args))
        if method == "lookup_artist":
            return {"classification": "matched",
                    "artist": {"mbid": args[0], "aliases": [{"name": name} for name in self.aliases]}}
        return {"classification": "complete",
                "candidates": [{"canonical_name": name, "mbid": mbid} for name, mbid in self.hits]}


def _credit(name, mbid):
    return [{"name": name, "artist_mbid": mbid, "artist_name": name, "join_phrase": ""}]


def _certain(album_id, release):
    return {"local_album_id": album_id, "state": "release", "release_mbid": release,
            "signals": ["durations", "track_count", "track_list"]}


# album_1837: an artist named by initials; MusicBrainz has another act named exactly so, and the act the album
# is decided to goes by the initials as an alias.
def test_album_1837_the_credited_act_going_by_the_name_renames_even_beside_an_act_named_exactly_so():
    releases = {"rel": {"id": "rel", "artist_credit": _credit("Orin Barrow Kale", KALE)}}
    search = _ArtistSearch([("OBK", OTHER_OBK)], aliases=("OBK",))
    assert artist_rename("OBK", [_certain(7, "rel")], releases, search)["artist_mbid"] == KALE
    assert [method for method, _args in search.calls] == ["search_artists", "lookup_artist"]


def test_album_1837_negative_an_act_named_exactly_so_and_no_initials_hit_or_alias_renames_nothing():
    releases = {"rel": {"id": "rel", "artist_credit": _credit("Orin Barrow Kale", KALE)}}
    assert artist_rename("OBK", [_certain(7, "rel")], releases, _ArtistSearch([("OBK", OTHER_OBK)])) is None
    others = _ArtistSearch([("OBK", OTHER_OBK)], aliases=("Kale Trio",))
    assert artist_rename("OBK", [_certain(7, "rel")], releases, others) is None


# album_416189 / album_416188: an artist MusicBrainz does not know, two of whose albums are decided by their
# tracklists to releases of one other act: the artist's name was wrong; that act is its name.
def test_album_416189_two_albums_decided_to_one_other_act_rename_an_artist_musicbrainz_lacks():
    releases = {"one": {"id": "one", "artist_credit": _credit("Vestra", VESTRA)},
                "two": {"id": "two", "artist_credit": _credit("Vestra", VESTRA)}}
    results = [_certain(5, "one"), _certain(6, "two")]
    search = _ArtistSearch([])
    assert artist_rename("Northland", results, releases, search, artist_known=False) == {
        "local_name": "Northland", "credit_name": "Vestra", "artist_mbid": VESTRA, "confirmed_by_album_id": 5}
    assert search.calls == []


def test_album_416189_negative_one_album_or_a_known_artist_or_a_second_act_renames_nothing():
    releases = {"one": {"id": "one", "artist_credit": _credit("Vestra", VESTRA)},
                "two": {"id": "two", "artist_credit": _credit("Vestra", VESTRA)},
                "three": {"id": "three", "artist_credit": _credit("Orin Barrow Kale", KALE)}}
    quiet = _ArtistSearch([])
    assert artist_rename("Northland", [_certain(5, "one")], releases, quiet, artist_known=False) is None
    assert artist_rename("Northland", [_certain(5, "one"), _certain(6, "two")], releases, quiet) is None
    assert artist_rename("Northland", [_certain(5, "one"), _certain(6, "two"), _certain(7, "three")], releases,
                         quiet, artist_known=False) is None
    uncertain = {**_certain(6, "two"), "signals": ["durations", "track_list"]}
    assert artist_rename("Northland", [_certain(5, "one"), uncertain], releases, quiet, artist_known=False) is None
    # The act's own name already, or Various Artists (a compilation album artist), renames nothing.
    two = [_certain(5, "one"), _certain(6, "two")]
    assert artist_rename("Vestra", two, releases, quiet, artist_known=False) is None
    assert artist_rename("Various Artists", two, releases, quiet, artist_known=False) is None


# album_1054 / album_1515 / album_4376: a release accepted as the artist's (its band's credit, a contained name,
# a compilation listing it) is the artist's album, never credited elsewhere; the names it went by are kept.
def test_album_1515_an_accepted_credit_is_the_artists_and_keeps_the_name_it_went_by():
    found = {"state": "release", "signals": ["artist_differs", "durations", "track_count", "track_list"]}
    accept_credit(found, {"related_artist"}, [{"name": "Manning Ensemble", "kind": "member_of", "mbid": KALE}])
    assert found["signals"] == ["durations", "related_artist", "track_count", "track_list"]
    assert found["artist_names"] == [{"name": "Manning Ensemble", "kind": "member_of", "mbid": KALE}]


def test_album_4376_negative_an_accepted_compilation_names_no_other_artist():
    found = {"state": "release", "signals": ["artist_differs", "track_list"]}
    accept_credit(found, {"track_artist"}, [])
    assert found["signals"] == ["track_artist", "track_list"] and found["artist_names"] == []


def test_album_1515_the_names_an_accepted_album_went_by_are_stored_with_its_decision():
    from datetime import datetime, timezone

    from music_app.services.musicbrainz_release_identity_postgres import _album_row

    names = [{"name": "Manning Ensemble", "kind": "member_of", "mbid": KALE}]
    found = {"local_album_id": 5, "state": "release", "release_mbid": "rel", "signals": ["related_artist"],
             "artist_names": names}
    observed = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert _album_row(found, {}, {}, observed)["artist_names"] == names
    assert _album_row({**found, "artist_names": None}, {}, {}, observed)["artist_names"] == []
