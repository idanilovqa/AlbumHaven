"""An artist's other names on its release (G10): a credited name contained in the local artist's or holding it
whole ("Calloway" for "Rhys Calloway"), or an alias the credit records, is the same artist. The Edits Queue proposes
no rename to it, and Album Details lists it as one of the artist's alternative names. Each fixture copies one library
album's shape (named by its album id); every name is invented. Hand-built tracklists; nothing calls MusicBrainz.
"""
from __future__ import annotations

from music_app.services.library_browse_postgres import _album_musicbrainz_release
from music_app.services.artist_credits import alternative_names
from music_app.services.musicbrainz_correction_kinds import compare_album

ORDER_EXACT = {"match_quality": "order_exact", "pairing": {}}


OWN = "00000000-0000-4000-8000-000000000006"


def _part(name, artist_name=None, aliases=None):
    return {"name": name, "artist_name": artist_name or name, "artist_mbid": "00000000-0000-4000-8000-000000000005",
            "join_phrase": "", **({"aliases": aliases} if aliases else {})}


def _album(local_artist, credit, mbid=OWN):
    return {"title": "Window", "artist_name": local_artist, "artist_mbid": mbid, "release_title": "Window",
            "release_credit": credit[0]["name"], "release_credit_parts": credit, "pairing": ORDER_EXACT,
            "media": [{"position": 1, "tracks": [{"position": 1, "title": "Rut", "artist_credit": credit}]}],
            "tracks": [{"disc_number": 1, "track_number": 1, "title": "Rut", "artist": local_artist}]}


def _artist_rows(album):
    return [(row["field"], row["proposed_value"]) for row in compare_album(album)["rows"]
            if row["field"] in ("artist", "album_artist")]


def test_1514_1515_a_family_name_credit_is_the_artists_other_name_and_never_a_rename():
    # The local artist is matched to its own MusicBrainz artist; the release credits another one, its family name.
    credit = [_part("Calloway")]
    assert alternative_names("Rhys Calloway", credit, local_mbid=OWN) == ["Calloway"]
    assert _artist_rows(_album("Rhys Calloway", credit)) == []


def test_a_contained_name_of_the_same_or_an_unknown_artist_is_a_spelling_and_still_proposed():
    # "Calloway Project" credited as its own artist "Calloway", or with no match yet: corrected to its credit.
    same = [{**_part("Calloway"), "artist_mbid": OWN}]
    assert alternative_names("Calloway Project", same, local_mbid=OWN) == []
    assert alternative_names("Calloway Project", [_part("Calloway")]) == []
    assert ("album_artist", "Calloway") in _artist_rows(_album("Calloway Project", [_part("Calloway")], mbid=None))


def test_a_credit_holding_the_local_name_whole_is_its_other_name():
    credit = [_part("Rhys Calloway Band")]
    assert alternative_names("Rhys Calloway", credit, local_mbid=OWN) == ["Rhys Calloway Band"]
    assert _artist_rows(_album("Rhys Calloway", credit)) == []


def test_1054_an_alias_the_credit_records_is_the_artists_other_name():
    credit = [_part("Quillmoor", aliases=["Tomas Verran Project", "Tomas Verran"])]
    assert alternative_names("Tomas Verran", credit) == ["Quillmoor"]
    assert _artist_rows(_album("Tomas Verran", credit)) == []


def test_the_same_name_an_unrelated_name_or_a_part_word_is_no_other_name():
    assert alternative_names("Rhys Calloway", [_part("Rhys Calloway")], local_mbid=OWN) == []
    assert alternative_names("Rhys Calloway", [_part("Mara Dune")], local_mbid=OWN) == []
    # A shared word is not a contained name: "Calloway Hill" holds neither name whole.
    assert alternative_names("Rhys Calloway", [_part("Calloway Hill")], local_mbid=OWN) == []
    assert alternative_names("Various Artists", [_part("Various")], local_mbid=OWN) == []
    # An unrelated credit is still proposed as a rename.
    assert _artist_rows(_album("Rhys Calloway", [_part("Mara Dune")])) == [
        ("album_artist", "Mara Dune"), ("artist", "Mara Dune")]


def _details(credit, state="release", mbid=OWN, signals=(), local_artist="Rhys Calloway", artist_names=None):
    detail = {"artist": {"mbid": mbid}, "release": {
        "state": state, "release_group_mbid": "00000000-0000-4000-8000-000000000007", "artist_credit": credit,
        "local_artist": local_artist, "local_title": "Window", "release_title": "Window",
        "signals": list(signals), **({"artist_names": artist_names} if artist_names is not None else {})}}
    return _album_musicbrainz_release(None, 1515, [], detail=detail)


def test_album_details_list_the_artists_alternative_names_from_its_release_credit():
    assert _details([_part("Calloway")])["artist_alternative_names"] == ["Calloway"]
    assert _details([_part("Mara Dune")])["artist_alternative_names"] == []
    # Only a release decision credits the album; a release group alone names no credit.
    assert _details([_part("Calloway")], state="release_group")["artist_alternative_names"] == []


def test_1054_a_band_credit_by_membership_shows_the_local_name_as_its_aka_and_is_still_proposed():
    # The release credits the band the local artist plays in ("member of band", the decision's related_artist):
    # the tags take the band, and Album Details shows "Hedgehog Choir [a.k.a. Rhys Calloway]", display only.
    band = [_part("Hedgehog Choir")]
    assert _details(band, signals=("related_artist", "track_list"))["artist_alternative_names"] == ["Rhys Calloway"]
    assert _artist_rows(_album("Rhys Calloway", band)) == [("album_artist", "Hedgehog Choir"),
                                                           ("artist", "Hedgehog Choir")]
    # Without that relationship the local name is no a.k.a. of an unrelated credit.
    assert _details(band)["artist_alternative_names"] == []
    # Once the tags name the band, the credit is the artist's own name: nothing more to show.
    assert _details(band, signals=("related_artist",), local_artist="Hedgehog Choir")["artist_alternative_names"] == []


def _named(name, kind):
    return {"name": name, "kind": kind, "mbid": "00000000-0000-4000-8000-000000000005"}


def test_1515_album_details_show_the_names_the_matcher_stored_with_the_decision():
    # Matcher 12 keeps the names a release accepted as the artist's went by (0458): the tags keep the local name,
    # and Album Details shows "Rhys Calloway [a.k.a. Hedgehog Choir]". Display only.
    band = [_part("Hedgehog Choir")]
    names = [_named("Hedgehog Choir", "member_of")]
    assert _details(band, signals=("related_artist",), artist_names=names)["artist_alternative_names"] == [
        "Hedgehog Choir"]
    # 416188: an act renamed, and a name holding the artist's whole, read the same way, each name once.
    assert _details([_part("Vanishing Lines")], artist_names=[
        _named("Vanishing Lines", "renamed"), _named("Rhys Calloway Trio", "contained"),
        _named("Vanishing Lines", "alias")])["artist_alternative_names"] == ["Vanishing Lines", "Rhys Calloway Trio"]
    # A stored name the local artist already holds is its own name, not another one.
    assert _details(band, artist_names=[_named("Rhys Calloway", "alias")])["artist_alternative_names"] == []
    # A release group alone credits no one, so it names nothing.
    assert _details(band, state="release_group", artist_names=names)["artist_alternative_names"] == []
