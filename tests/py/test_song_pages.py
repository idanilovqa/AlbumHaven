"""Album sections, English titles, version kinds and the song routes (Delivery 5). No database."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain
from music_app.services.private_route_boundary import private_action_for_route
from music_app.services.track_songs_postgres import (
    apply_english_titles,
    recording_candidates,
    same_recording,
    version_kind,
    with_work_sections,
)
from tests.py.musicbrainz_songs_mirror import SongsMirror, recording, recording_id
from tests.py.test_musicbrainz_enrichment_asgi import actor_with, app_for
from tests.py.test_musicbrainz_lookup_asgi import Service as LookupService
from tests.py.test_musicbrainz_lookup_asgi import request

REQUEST = "catalogue.enrichment.request"
REVIEW = "library.metadata_matches.review"
READ = "library.browse.read"


def rows(*numbers, disc=1):
    return [{"disc_number": disc, "track_number": number} for number in numbers]


def song(number, section=None, disc=1, title=None):
    return {"disc_number": disc, "track_number": number, "section": section, "translated_title": title}


def test_works_head_their_disc_and_the_other_discs_keep_their_headings():
    kept = [{"disc_number": 1, "track_number": 1, "section": "Side A"},
            {"disc_number": 2, "track_number": 1, "section": "Bonus"}]
    sections = with_work_sections(kept, [song(2, "Symphony"), song(3, "Symphony")],
                                  [*rows(1, 2, 3, 4), *rows(1, disc=2)])
    assert [(row["disc_number"], row["track_number"], row["section"]) for row in sections] == [
        (2, 1, "Bonus"), (1, 2, "Symphony"), (1, 3, "Symphony"), (1, 4, "Other tracks")]


def test_other_tracks_follow_the_order_corrections_show_the_tracks_in():
    shown = [{**rows(1)[0], "display_track_number": 3}, *rows(2), {**rows(3)[0], "display_track_number": 1}]
    sections = with_work_sections([], [song(2, "Symphony"), song(3, "Symphony")], shown)
    # Named by the tags' places; the tag's first track is shown last, so it is what follows the symphony.
    assert {(row["track_number"], row["section"]) for row in sections} == {
        (3, "Symphony"), (2, "Symphony"), (1, "Other tracks")}


def test_an_album_without_works_keeps_its_headings_untouched():
    kept = [{"disc_number": 1, "track_number": 1, "section": "Side A"}]
    assert with_work_sections(kept, None, rows(1)) is kept
    assert with_work_sections(kept, [song(1, title="Harbour")], rows(1)) is kept


def test_an_english_title_fills_only_an_empty_translation_at_its_own_place():
    album = {"track_rows": [{**rows(1)[0], "title_translation": "Edition's"}, *rows(2), *rows(3), *rows(3)]}
    apply_english_titles(album, [song(number, title=f"English {number}") for number in (1, 2, 3)])
    assert [row.get("title_translation") for row in album["track_rows"]] == ["Edition's", "English 2", None, None]
    assert apply_english_titles(None, [song(1, title="x")]) is None


@pytest.mark.parametrize("first, second, answer", [
    ("rec-a", "rec-a", "same"), ("rec-a", "rec-b", "different"), ("rec-a", None, "unknown"), (None, None, "unknown")])
def test_two_tracks_are_the_same_recording_another_or_not_known(first, second, answer):
    class Connection:
        def execute(self, sql, params):
            self.asked = params
            return self

        def fetchone(self):
            return {"first": first, "second": second}

    connection = Connection()
    assert same_recording(connection, 5, 9, second_song=2) == answer
    assert connection.asked == {"first": 5, "first_song": None, "second": 9, "second_song": 2}


def test_an_unresolved_track_is_offered_the_recordings_its_release_has_for_it():
    def listed(position, title, seconds, mbid):
        return {"medium_position": 1, "track_position": position, "title": title, "length_ms": seconds * 1000,
                "recording_mbid": mbid, "artist_credit": "Amberline"}

    release = [listed(1, "Glass Harbour", 420, "at-place"), listed(2, "Paper Boats", 300, "other"),
               listed(3, "Glass Harbour (single edit)", 201, "titled-and-timed"), listed(4, "Night Ferry", 204, "timed"),
               *(listed(number, "Filler", 900, f"far-{number}") for number in range(5, 30))]
    track = {"title": "Glass Harbour", "file_title": "Track 01", "duration_seconds": 200, "release_disc": 1,
             "release_position": 1}
    found = recording_candidates(track, release)
    # What agrees most comes first; the recording at the file's place is always offered; nothing else is.
    assert [row["mbid"] for row in found] == ["titled-and-timed", "at-place", "timed"]
    assert found[0] == {"mbid": "titled-and-timed", "title": "Glass Harbour (single edit)", "artist_credit": "Amberline",
                        "disc": 1, "position": 3, "duration_seconds": 201.0,
                        "url": "https://musicbrainz.org/recording/titled-and-timed"}
    assert recording_candidates({**track, "release_disc": None, "release_position": None}, []) == []
    assert len(recording_candidates(track, [listed(number, "Glass Harbour", 200, f"same-{number}")
                                            for number in range(1, 30)])) == 5


@pytest.mark.parametrize("known, kind", [
    ({"attributes": ["live"]}, "live"), ({"title": "Harbour (live)"}, "live"), ({"disambiguation": "demo"}, "demo"),
    ({"release_types": ["Live"]}, "live"), ({"title": "Harbour (Night Remix)", "release_types": ["Live"]}, "remix"),
    # A word of the song's own name is no version of it.
    ({"title": "Alive and Olive"}, "studio"), ({"title": "Live by the Harbour"}, "studio"),
    ({"title": "Live by the Harbour - Demo"}, "demo"), ({}, "studio")])
def test_version_kinds(known, kind):
    assert version_kind(**{"attributes": [], "title": "Harbour", "disambiguation": "", "release_types": [],
                           **known}) == kind


class Pages:
    page = {"track": {"track_id": 5}}

    def __init__(self):
        self.calls = []

    def read(self, track_id, song=None):
        self.calls.append(("read", track_id, song) if song else ("read", track_id))
        if track_id == 13:
            raise RuntimeError("C:/secret/path")
        return self.page if track_id == 5 else None

    def request_details(self, *, track_id, now, song=None):
        self.calls.append(("lookup", track_id, song) if song else ("lookup", track_id))
        return True


class Identities:
    def __init__(self):
        self.calls = []

    def assign_recording(self, *, track_id, answer, observed_at):
        self.calls.append(("assign", track_id, answer["recording"]["mbid"] if "recording" in answer else answer))
        return track_id == 5

    def has_track(self, track_id):
        return track_id == 5

    def clear_assignment(self, *, track_id, observed_at):
        self.calls.append(("clear", track_id))
        return track_id == 5

    def request_tag_proposals(self, *, track_id, actor_account_id, observed_at):
        self.calls.append(("tags", track_id, actor_account_id))
        return track_id == 5


def app(*actions):
    made = app_for(actor_with(*actions), LookupService())
    mirror = SongsMirror()
    mirror.add("recording", recording(9, "Glass Harbour"))
    made.state.song_pages_repository = Pages()
    made.state.track_identity_repository = Identities()
    made.state.song_pages_client = mirror.client
    made.mirror = mirror
    return made


def test_reading_and_asking_are_a_listeners_and_the_choice_is_a_reviewers():
    assert private_action_for_route("GET", "/api/songs/{track_id}") not in (None, REVIEW)
    assert private_action_for_route("POST", "/api/songs/{track_id}/lookup") == REQUEST
    for method, path in (("PUT", "recording"), ("POST", "tag-proposals")):
        assert private_action_for_route(method, f"/api/songs/{{track_id}}/{path}") == REVIEW


def test_song_pages_and_the_track_lane_are_turned_off_by_one_setting():
    from music_app.services.track_identity_worker import track_identity_enabled

    assert track_identity_enabled({}) and track_identity_enabled({"MUSICBRAINZ_TRACK_IDENTITY_ENABLED": True})
    assert not track_identity_enabled({"MUSICBRAINZ_TRACK_IDENTITY_ENABLED": False})
    off = app(READ, REVIEW, REQUEST)
    off.state.config = {**off.state.config, "MUSICBRAINZ_TRACK_IDENTITY_ENABLED": False}
    for method, path, body in (("GET", "/api/songs/5", None), ("POST", "/api/songs/5/lookup", None),
                               ("PUT", "/api/songs/5/recording", {"clear": True}),
                               ("POST", "/api/songs/5/tag-proposals", None)):
        status, answer = request(off, method, path, json_body=body)
        assert (status, answer["detail"]) == (404, "Song info is turned off on this server."), (method, path)
    assert off.mirror.requests == []


def test_a_page_says_what_its_reader_may_do():
    status, page = request(app(READ, REVIEW), "GET", "/api/songs/5")
    assert status == 200 and (page["can_request"], page["can_review"]) == (False, True)


def test_a_song_inside_a_file_is_read_and_asked_about_by_its_number():
    made = app(READ, REQUEST)
    assert request(made, "GET", "/api/songs/5?song=2")[0] == 200
    assert request(made, "POST", "/api/songs/5/lookup?song=2") == (200, {"requested": True})
    assert made.state.song_pages_repository.calls == [("read", 5, 2), ("lookup", 5, 2)]
    assert request(made, "GET", "/api/songs/5?song=0")[0] == 404
    assert request(made, "GET", "/api/songs/5?song=501")[0] == 404


def test_unknown_tracks_and_failures_answer_without_details():
    made = app(READ, REVIEW)
    assert request(made, "GET", "/api/songs/6")[0] == 404
    assert request(made, "GET", f"/api/songs/{2 ** 70}")[0] == 404
    status, page = request(made, "GET", "/api/songs/13")
    assert status == 503 and "secret" not in str(page)


def test_a_named_recording_is_read_from_musicbrainz_before_it_is_kept():
    made = app(REVIEW)
    path = "/api/songs/5/recording"
    url = f"https://musicbrainz.org/recording/{recording_id(9)}"
    assert request(made, "PUT", path, json_body={"recording": url})[0] == 200
    assert request(made, "PUT", path, json_body={"clear": True})[0] == 200
    assert [call[0] for call in made.state.track_identity_repository.calls] == ["assign", "clear"]

    made.state.track_identity_repository.calls.clear()
    for body, status in (({"recording": recording_id(8)}, 422), ({"recording": "a song"}, 400), ({}, 400),
                         ({"recording": f"https://example.test/recording/{recording_id(9)}"}, 400)):
        assert request(made, "PUT", path, json_body=body)[0] == status, body
    made.mirror.down = True
    assert request(made, "PUT", path, json_body={"recording": recording_id(9)})[0] == 503
    assert made.state.track_identity_repository.calls == []
    # A track there is not costs MusicBrainz no question: with the mirror down, asking would answer 503.
    assert request(made, "PUT", "/api/songs/6/recording", json_body={"recording": recording_id(9)})[0] == 404


def test_tag_proposals_are_asked_for_by_the_signed_in_reviewer():
    made = app(REVIEW)
    assert request(made, "POST", "/api/songs/5/tag-proposals")[0] == 200
    assert request(made, "POST", "/api/songs/6/tag-proposals")[0] == 404
    assert made.state.track_identity_repository.calls == [("tags", 5, 7), ("tags", 6, 7)]


def test_the_worker_answers_an_open_song_page_first_and_works_through_albums_last():
    class Step:
        def __init__(self, name, asked=None):
            self.name, self.asked = name, asked

        def process_next(self, **_kwargs):
            order.append(self.name)
            return {"processed": False, "state": "idle"}

        def process_asked(self):
            order.append("asked")
            return self.asked

    order: list[str] = []
    MusicBrainzEnrichmentChain(Step("artists"), Step("albums"), series_processor=Step("series"),
                               track_identity_processor=Step("tracks")).process_next(worker_id="w")
    assert (order[0], order[-2:]) == ("asked", ["series", "tracks"])

    order.clear()
    answered = {"processed": True, "state": "succeeded"}
    assert MusicBrainzEnrichmentChain(Step("artists"), Step("albums"), track_identity_processor=Step("tracks", answered)
                                      ).process_next(worker_id="w") is answered
    assert order == ["asked"]
