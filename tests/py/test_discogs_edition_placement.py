"""The edition of an album that only Discogs knows (0777): compared with its MusicBrainz group's stored releases, else
with the main release of its Discogs master, asked for once and only while no lookup is due."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from music_app.services.discogs_metadata import NOT_FOUND, DiscogsMetadataClient
from music_app.services.musicbrainz_album_discogs_lookup import AlbumDiscogsLookupProcessor, place_edition

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
MAIN = ("Harbor", "Field", "Lantern")


def _tracks(*discs):
    return [{"disc": disc, "title": title} for disc, titles in enumerate(discs, start=1) for title in titles]


def _match(*discs, master=501, **changed):
    """An album paired song for song with the Discogs release of these discs."""
    pairing = [{"disc_number": disc, "track_number": place, "release_disc": disc, "release_position": place}
               for disc, titles in enumerate(discs, start=1) for place, _title in enumerate(titles, start=1)]
    return {"source": "lookup", "album_key": "deluxe", "discogs_release_id": 600, "disc_position": None,
            "match_quality": "order_exact", "track_pairing": pairing, "tracks": _tracks(*discs), "master_id": master,
            "group_releases": None, **changed}


def _group(*releases):
    return [{"release_mbid": f"mbid-{number}", "title": title, "tracks": {
        f"1:{place}": [f"recording-{song}", song] for place, song in enumerate(songs, start=1)}}
        for number, (title, songs) in enumerate(releases)]


def _discogs(*main_discs, main_release=700, broken=()):
    calls = []

    def get_json(path, params):
        calls.append(path)
        if path in broken:
            return None
        if path.startswith("/masters/"):
            return {"main_release": main_release} if main_release else {NOT_FOUND: True}
        return {"title": "Harbor Field", "master_id": 501, "year": 1993, "tracklist": [
            {"position": f"{track['disc']}-{number}", "title": track["title"], "type_": "track"}
            for number, track in enumerate(_tracks(*main_discs), start=1)]}

    client = DiscogsMetadataClient(get_json)
    client.calls = calls
    return client


def _placed(match, discogs, masters=None):
    result = place_edition(match, discogs=discogs, masters={} if masters is None else masters)
    return result["placement"], result["own_tracks"]


@pytest.mark.parametrize(("discs", "expected"), [
    ((MAIN + ("Bonus",),), ("after", [(1, 4)])),
    ((MAIN, ("Demo", "Live Song")), ("after", [(2, 1), (2, 2)])),
    ((("Harbor", "Bonus", "Field", "Lantern"),), ("inside", [(1, 2)])),
    ((MAIN,), ("none", [])),
])
def test_an_edition_is_compared_with_the_main_release_of_its_master(discs, expected):
    discogs = _discogs(MAIN)
    assert _placed(_match(*discs), discogs) == expected
    assert discogs.calls == ["/masters/501", "/releases/700"]


def test_a_known_release_group_answers_without_a_request():
    discogs = _discogs()
    group = _group(("Harbor Field", MAIN), ("Harbor Field (Expanded Edition)", MAIN + ("Bonus",)))
    assert _placed(_match(MAIN + ("Bonus",), group_releases=group), discogs) == ("after", [(1, 4)])
    assert discogs.calls == []


def test_a_release_group_that_leaves_it_open_is_settled_by_the_master():
    group = _group(("Harbor Field", MAIN), ("Harbor Field", MAIN + ("Bonus",)))
    discogs = _discogs(MAIN)
    assert _placed(_match(MAIN + ("Bonus",), group_releases=group), discogs) == ("after", [(1, 4)])
    assert len(discogs.calls) == 2


@pytest.mark.parametrize("changed", [
    {"match_quality": "ambiguous"}, {"track_pairing": []}, {"master_id": None}])
def test_nothing_is_asked_or_guessed_for(changed):
    discogs = _discogs(MAIN)
    assert _placed(_match(MAIN + ("Bonus",), **changed), discogs) == (None, [])
    assert discogs.calls == []


def test_a_master_discogs_no_longer_has_leaves_its_editions_unplaced():
    discogs, masters = _discogs(main_release=None), {}
    assert _placed(_match(MAIN), discogs, masters) == (None, [])
    assert _placed(_match(MAIN), discogs, masters) == (None, [])
    assert masters == {501: None} and discogs.calls == ["/masters/501"]


class _Repository:
    def __init__(self, *matches, masters=None):
        self.matches, self.masters, self.stored = list(matches), masters or {}, []

    def claim_due_job(self, **_options):
        return {}

    def outdated_targets(self, *, after, limit):
        return [], None

    def unplaced_editions(self, *, limit):
        return {"matches": self.matches[:limit], "masters": self.masters}

    def store_edition_placements(self, placed, *, masters, observed_at):
        self.stored.append(([(match["album_key"], match["placement"]) for match in placed],
                            {key: release and release["id"] for key, release in masters.items()}))
        self.matches = self.matches[len(placed):]
        return len(self.matches)


def _processor(repository, discogs, clock):
    return AlbumDiscogsLookupProcessor(repository=repository, discogs=discogs, now=lambda: clock[0])


def test_the_idle_step_places_matches_and_asks_for_each_master_once():
    deluxe, remaster = _match(MAIN + ("Bonus",)), _match(MAIN, album_key="remaster")
    repository, discogs = _Repository(deluxe, remaster), _discogs(MAIN)
    processor = _processor(repository, discogs, [NOW])
    assert processor.process_next(worker_id="worker")["placed"] == 2
    assert repository.stored == [([("deluxe", "after"), ("remaster", "none")], {501: 700})]
    assert len(discogs.calls) == 2
    assert processor.process_next(worker_id="worker") == {"processed": False, "state": "idle"}


def test_a_stored_main_release_is_not_asked_for_again():
    repository, discogs = _Repository(_match(MAIN + ("Bonus",)), masters={501: {"tracks": _tracks(MAIN)}}), _discogs()
    assert _processor(repository, discogs, [NOW]).process_next(worker_id="worker")["processed"]
    assert repository.stored == [([("deluxe", "after")], {})] and discogs.calls == []


def test_an_outage_keeps_what_was_placed_and_rests_the_step():
    broken = ["/masters/502"]
    first, second = _match(MAIN), _match(MAIN, master=502, album_key="second")
    repository, discogs, clock = _Repository(first, second), _discogs(MAIN, broken=broken), [NOW]
    processor = _processor(repository, discogs, clock)
    processor.process_next(worker_id="worker")
    assert repository.stored == [([("deluxe", "none")], {501: 700})]
    asked = len(discogs.calls)
    assert not processor.process_next(worker_id="worker")["processed"] and len(discogs.calls) == asked
    broken.clear()
    clock[0] += timedelta(minutes=10)
    assert processor.process_next(worker_id="worker")["placed"] == 1
