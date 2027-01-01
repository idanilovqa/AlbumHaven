"""MusicBrainz Info: verifying a typed or picked reference for one album (no storage)."""
from __future__ import annotations

from music_app.services.musicbrainz_album_info import artist_line, verify_reference

GROUP = "11111111-1111-4111-8111-111111111111"
RELEASE = "22222222-2222-4222-8222-222222222222"
OTHER_RELEASE = "33333333-3333-4333-8333-333333333333"
MERGED = "44444444-4444-4444-8444-444444444444"
BAND = "55555555-5555-4555-8555-555555555555"
GUEST = "66666666-6666-4666-8666-666666666666"
PREVIOUS = "77777777-7777-4777-8777-777777777777"
TITLES = ["Harbour Lights", "Tidewater", "Cold Front"]
LOCAL = [{"disc_number": 1, "track_number": index, "title": title, "duration_seconds": 200 + index}
         for index, title in enumerate(TITLES, start=1)]
CREDIT = [{"name": "Harbourline", "artist_mbid": BAND, "artist_name": "Harbourline", "join_phrase": ""}]


def _media(titles):
    return [{"position": 1, "track_count": len(titles), "tracks": [
        {"position": index, "title": title, "length": (200 + index) * 1000}
        for index, title in enumerate(titles, start=1)]}]


def _release(mbid=RELEASE, titles=TITLES, credit=CREDIT):
    return {"id": mbid, "canonical_id": mbid, "title": "Harbour Lights", "date": "1998-05-01", "status": "Official",
            "release_group_id": GROUP, "artist_credit": credit, "media": _media(titles)}


def _group(mbid=GROUP, credit=CREDIT, canonical=None):
    return {"id": mbid, "canonical_id": canonical or mbid, "title": "Harbour Lights", "primary_type": "Album",
            "secondary_types": [], "first_release_date": "1998-05-01", "artist_credit": credit}


class Client:
    def __init__(self, *, groups=None, releases=None, editions=None, down=False):
        self.groups, self.releases, self.editions, self.down = groups or {}, releases or {}, editions or {}, down
        self.calls = []

    def _answer(self, kind, mbid, table, key):
        self.calls.append((kind, mbid))
        if self.down:
            return {"classification": "provider_unavailable"}
        if mbid not in table:
            return {"classification": "not_found"}
        return {"classification": "complete", key: table[mbid]}

    def lookup_release_group(self, mbid, *, artist_credit=False):
        assert artist_credit
        return self._answer("group", mbid, self.groups, "release_group")

    def lookup_release_tracklist(self, mbid):
        return self._answer("release", mbid, self.releases, "release")

    def release_group_editions(self, mbid):
        self.calls.append(("editions", mbid))
        if self.down:
            return {"classification": "provider_unavailable"}
        return {"classification": "complete", "releases": self.editions.get(mbid, [])}


def _verify(text, client, *, tracks=LOCAL):
    return verify_reference(text, client=client, album={"title": "Harbour Lights", "year": "1998", "tracks": tracks})


def test_an_invalid_value_or_another_entity_asks_nothing():
    client = Client()
    assert _verify("not an id", client) == {"status": "invalid"}
    assert _verify(f"https://musicbrainz.org/artist/{BAND}", client) == {"status": "wrong_entity", "entity": "artist"}
    assert _verify(f"https://musicbrainz.org/recording/{BAND}", client)["status"] == "wrong_entity"
    assert client.calls == []


def test_a_release_link_pins_that_edition_with_its_own_credit_and_pairing():
    client = Client(groups={GROUP: _group()}, releases={RELEASE: _release()})
    result = _verify(f"https://musicbrainz.org/release/{RELEASE}", client)

    assert result["status"] == "ok" and result["entity"] == "release"
    assert result["decision"]["state"] == "release"
    assert (result["decision"]["release_group_mbid"], result["decision"]["release_mbid"]) == (GROUP, RELEASE)
    assert result["decision"]["edition"]["match_quality"] != "ambiguous"
    assert result["credits"] == CREDIT
    assert result["tracklist"] == {"local_count": 3, "remote_count": 3, "agrees": True}
    assert (result["title"], result["year"]) == ("Harbour Lights", 1998)
    assert ("editions", GROUP) not in client.calls, "a release is the edition: no browse"


def test_a_bare_id_is_tried_as_a_group_then_as_a_release():
    client = Client(groups={GROUP: _group()}, releases={RELEASE: _release()})
    result = _verify(RELEASE, client)

    assert result["entity"] == "release" and result["decision"]["release_mbid"] == RELEASE
    assert client.calls[:2] == [("group", RELEASE), ("release", RELEASE)]


def test_a_group_pins_the_edition_whose_tracklist_fits_and_otherwise_stays_a_group():
    fitting = Client(groups={GROUP: _group()}, releases={RELEASE: _release()},
                     editions={GROUP: [_release(OTHER_RELEASE, ["Elsewhere", "Nowhere"]), _release()]})
    pinned = _verify(f"https://musicbrainz.org/release-group/{GROUP}", fitting)
    assert pinned["entity"] == "release_group"
    assert pinned["decision"]["state"] == "release" and pinned["decision"]["release_mbid"] == RELEASE

    unsure = Client(groups={GROUP: _group()}, editions={GROUP: [_release(OTHER_RELEASE, ["Elsewhere", "Nowhere"])]})
    group = _verify(GROUP, unsure)
    assert group["decision"] == {"state": "release_group", "release_group_mbid": GROUP, "release_mbid": None,
                                 "edition": None}
    assert group["credits"] == CREDIT, "a group without a pinned edition shows the group's own credit"


def test_a_merged_id_stores_its_canonical_target():
    client = Client(groups={MERGED: _group(MERGED, canonical=GROUP)}, editions={GROUP: []})
    result = _verify(MERGED, client)
    assert result["decision"]["release_group_mbid"] == GROUP


def test_a_different_tracklist_warns_with_both_counts_and_still_decides():
    client = Client(groups={GROUP: _group()}, releases={RELEASE: _release(titles=[*TITLES, "Bonus Swell"])})
    result = _verify(RELEASE, client, tracks=LOCAL[:2])
    assert result["status"] == "ok"
    assert result["tracklist"] == {"local_count": 2, "remote_count": 4, "agrees": False}
    assert result["decision"]["state"] == "release"


def test_not_found_and_provider_down_are_their_own_answers():
    assert _verify(GROUP, Client())["status"] == "not_found"
    assert _verify(GROUP, Client(down=True))["status"] == "unavailable"


def test_the_artist_line_names_the_change_for_this_album_only():
    guest = [*CREDIT[:1], {"name": "Guest Swell", "artist_mbid": GUEST, "artist_name": "Guest Swell", "join_phrase": ""}]
    CREDIT[0]["join_phrase"] = ""
    assert artist_line(CREDIT, current=None) == {"case": "will_belong", "previous": None}
    assert artist_line(CREDIT, current={"artist_mbid": BAND, "name": "Harbourline"}) == {
        "case": "belongs", "previous": None}
    assert artist_line(CREDIT, current={"artist_mbid": PREVIOUS, "name": "Harbourline (UK)"}) == {
        "case": "will_change", "previous": {"artist_mbid": PREVIOUS, "name": "Harbourline (UK)"}}
    assert artist_line(guest, current={"artist_mbid": BAND, "name": "Harbourline"})["case"] == "belongs", \
        "the album's identity is the first credited artist"
    assert artist_line([], current=None) == {"case": "no_artist", "previous": None}


def test_a_release_of_another_artist_that_is_not_these_files_album_changes_no_owner():
    previous = {"artist_mbid": PREVIOUS, "name": "Harbourline (UK)"}
    assert artist_line(CREDIT, current=previous, matches=False) == {"case": "stays", "previous": previous}
    assert artist_line(CREDIT, current=previous, matches=True)["case"] == "will_change"
    assert artist_line(CREDIT, current={"artist_mbid": BAND, "name": "Harbourline"}, matches=False)["case"] == "belongs"
    assert artist_line(CREDIT, current=None, matches=False)["case"] == "will_belong"
