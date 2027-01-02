"""Row 11: an Edit Tags save that would make an album found in neither the band's
MusicBrainz nor Discogs releases asks first, offering the closest known releases."""
from __future__ import annotations

from music_app.services.musicbrainz_new_album_check import new_album_check

KNOWN = [{"title": "Signal Atlas", "year": "2003", "source": "musicbrainz", "id": "rg-1"},
         {"title": "Signal Atlas Tour", "year": "2005", "source": "musicbrainz", "id": "rg-2"},
         {"title": "Harbor Lights", "year": "2009", "source": "discogs", "id": "77"},
         {"title": "Quiet Engines", "year": "2012", "source": "musicbrainz", "id": "rg-4"}]
FACTS = {"album_title": "Signal Atlas", "artist_name": "Brackenfold Choir", "artist_mbid": "a-1", "matched": True,
         "local_titles": ["Signal Atlas", "Harbor Lights"], "known": KNOWN}


class _Mirror:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def __call__(self, artist_mbid, title):
        self.calls.append((artist_mbid, title))
        return self.answer


def test_a_title_among_the_band_s_stored_releases_is_no_new_album_and_asks_no_mirror():
    mirror = _Mirror({"classification": "complete", "titles": []})
    assert new_album_check(FACTS, "Quiet Engines", mirror)["new_album"] is False
    assert new_album_check(FACTS, "Quiet Engine", mirror)["new_album"] is False, "a near spelling gets only the hint"
    assert mirror.calls == []


def test_a_title_the_mirror_knows_is_no_new_album():
    mirror = _Mirror({"classification": "complete", "titles": ["Northern Rooms", "Absent Light"]})
    assert new_album_check(FACTS, "Northern Rooms", mirror)["new_album"] is False
    assert mirror.calls == [("a-1", "Northern Rooms")]


def test_a_title_known_nowhere_is_a_new_album_with_the_closest_known_releases():
    mirror = _Mirror({"classification": "complete", "titles": ["Absent Light"]})
    answer = new_album_check(FACTS, "Signal Atlas Demos", mirror)
    assert answer["new_album"] is True
    assert (answer["artist_name"], answer["title"]) == ("Brackenfold Choir", "Signal Atlas Demos")
    assert [item["title"] for item in answer["suggestions"]] == ["Signal Atlas", "Signal Atlas Tour"], "only titles that share a word"
    assert answer["suggestions"][0] == KNOWN[0]


def test_a_mirror_that_is_down_or_times_out_falls_back_to_the_stored_answer():
    for classification in ("mirror_unavailable", "timeout", "canceled", "rate_limited"):
        mirror = _Mirror({"classification": classification, "titles": []})
        answer = new_album_check(FACTS, "Signal Atlas Demos", mirror)
        assert answer["new_album"] is True, classification
        assert answer["checked"] == "stored", classification


def test_a_title_that_is_another_album_of_the_band_says_the_songs_join_it():
    mirror = _Mirror({"classification": "complete", "titles": []})
    assert new_album_check(FACTS, "Harbor Lights", mirror)["joins_album"] is True
    assert new_album_check(FACTS, "harbor lights", mirror)["joins_album"] is True, "however it is cased"
    assert new_album_check(FACTS, "Signal Atlas", mirror)["joins_album"] is False, "its own title joins nothing"
    assert new_album_check(FACTS, "Quiet Engines", mirror)["joins_album"] is False, "a release the library lacks"
    assert new_album_check(FACTS, "Signal Atlas Demos", mirror)["joins_album"] is False, "a new album"
    assert new_album_check(FACTS, "  ", mirror)["joins_album"] is False


def test_no_check_without_a_match_an_unchanged_title_or_an_album_the_band_already_has():
    mirror = _Mirror({"classification": "complete", "titles": []})
    assert new_album_check({**FACTS, "matched": False}, "Signal Atlas Demos", mirror)["new_album"] is False
    assert new_album_check(FACTS, "Signal Atlas", mirror)["new_album"] is False
    assert new_album_check(FACTS, "Harbor Lights", mirror)["new_album"] is False
    assert new_album_check(FACTS, "  ", mirror)["new_album"] is False
    assert mirror.calls == []


def test_a_band_with_no_musicbrainz_artist_uses_the_stored_answer():
    mirror = _Mirror({"classification": "complete", "titles": ["Signal Atlas Demos"]})
    assert new_album_check({**FACTS, "artist_mbid": None}, "Signal Atlas Demos", mirror)["new_album"] is True
    assert mirror.calls == []


def test_the_mirror_browse_gives_up_at_its_deadline(monkeypatch):
    from music_app.services import musicbrainz_new_album_check as check

    clock = [100.0]
    seen = []

    def slow_get_json(url, user_agent, **options):
        seen.append(options)
        clock[0] += 1.5  # each page takes 1.5 s
        if options["should_cancel"]():
            return None, {"status": "canceled"}
        return {"release-groups": [{"title": "Absent Light"}], "release-group-count": 1000}, {"status": "ok"}

    monkeypatch.setattr(check.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(check, "get_json", slow_get_json)

    found = check.mirror_browse({"MUSICBRAINZ_BASE_URL": "http://127.0.0.1:5000/ws/2"})("3f8a1b2c-0d4e-4f5a-9b6c-7d8e9f0a1b2c", "Signal Atlas Demos")

    assert found["classification"] != "complete", "a browse past its deadline never claims the title is unknown"
    assert len(seen) == 2 and all(options["timeout"] <= check.MIRROR_DEADLINE_SECONDS for options in seen)
    assert new_album_check(FACTS, "Signal Atlas Demos", lambda *_: found)["checked"] == "stored"
