"""What is certain for one loose track, given that a title and a length alone can fit many releases.

``decide_loose_track`` answers a state ("certain", "review" or "none") with the title and the album to write, each
None when it stays as it is. It gets the recordings of the artist with the track's title, or, when the file names an
album, that album's editions. It reads nothing itself.
"""
from __future__ import annotations

import pytest

ALBUM, SINGLE, COLLECTION = ({"id": f"group-{kind}-{secondary}", "type": kind, "secondary_types": secondary}
                             for kind, secondary in (("Album", ()), ("Single", ()), ("Album", ("Compilation",))))


def _decide(track, **evidence):
    from music_app.services.musicbrainz_loose_tracks import decide_loose_track

    decision = decide_loose_track(track, **evidence)
    return decision["state"], decision["title"], decision["album"]


def _track(title="Harbour Glass", seconds=200, album=""):
    return {"title": title, "artist": "Copper Tide", "album": album, "duration_seconds": seconds}


def _on(title, group, status="Official"):
    return {"title": title, "status": status, "release_group": {**group, "title": title}}


def _recording(title="Harbour Glass", seconds=200, releases=(_on("Salt Roads", ALBUM),)):
    return {"title": title, "length": seconds * 1000 if seconds else None, "releases": list(releases)}


def _edition(*songs):
    return {"title": "Salt Roads", "tracks": [{"title": title, "length": seconds * 1000} for title, seconds in songs]}


# -- no album tag: the artist's recording ------------------------------------------------------------------------------
def test_a_misspelt_title_is_corrected_and_the_one_album_filled():
    assert _decide(_track("Harbuor Glass"), recordings=[_recording()]) == ("certain", "Harbour Glass", "Salt Roads")


def test_a_right_title_only_gets_its_album():
    assert _decide(_track(), recordings=[_recording()]) == ("certain", None, "Salt Roads")


def test_a_song_on_two_albums_gets_no_album_but_keeps_its_title_correction():
    recording = _recording(releases=(_on("Salt Roads", ALBUM), _on("Second Tide", {**ALBUM, "id": "another"})))
    assert _decide(_track("Harbuor Glass"), recordings=[recording]) == ("certain", "Harbour Glass", None)


def test_the_album_is_taken_before_a_single_and_a_compilation():
    recording = _recording(releases=(_on("Harbour Glass", SINGLE), _on("Best of Tides", COLLECTION),
                                     _on("Salt Roads", ALBUM)))
    assert _decide(_track(), recordings=[recording])[2] == "Salt Roads"


def test_a_song_only_on_a_single_gets_the_single():
    assert _decide(_track(), recordings=[_recording(releases=(_on("Harbour Glass", SINGLE),))])[2] == "Harbour Glass"


@pytest.mark.parametrize("release", [_on("Best of Tides", COLLECTION), _on("Salt Roads", ALBUM, "Bootleg")])
def test_a_compilation_or_a_bootleg_is_never_filled(release):
    assert _decide(_track(), recordings=[_recording(releases=(release,))])[2] is None


def test_recordings_spelled_differently_correct_no_title():
    recordings = [_recording("Harbour Glass"), _recording("Harbour Glasz")]
    assert _decide(_track("Harbuor Glass"), recordings=recordings)[1] is None


@pytest.mark.parametrize(("seconds", "state"), [(203, "certain"), (210, "review"), (215, "review"), (216, "none"),
                                                (0, "none")])
def test_the_length_decides_how_sure_the_title_is(seconds, state):
    assert _decide(_track(seconds=seconds), recordings=[_recording()])[0] == state


@pytest.mark.parametrize(("local", "remote"), [("Harbour Glass", "Harbour Glass (live)"),
                                               ("Harbour Glass (live)", "Harbour Glass"),
                                               ("Harbour Glass", "Harbour Glass (instrumental)")])
def test_another_version_is_another_song(local, remote):
    assert _decide(_track(local), recordings=[_recording(remote)]) == ("none", None, None)


def test_another_title_of_the_same_length_is_no_match():
    assert _decide(_track("Low Water"), recordings=[_recording()]) == ("none", None, None)


# -- an album tag: that album's track ----------------------------------------------------------------------------------
def test_a_track_of_its_named_album_gets_the_albums_spelling():
    editions = [_edition(("First Light", 180), ("Harbour Glass", 200)), _edition(("Harbour Glass", 201))]
    assert _decide(_track("Harbuor Glass", album="Salt Roads"), editions=editions) == ("certain", "Harbour Glass", None)


def test_editions_spelling_the_song_differently_correct_no_title():
    editions = [_edition(("Harbour Glass", 200)), _edition(("Harbour Glasz", 200))]
    assert _decide(_track("Harbuor Glass", album="Salt Roads"), editions=editions)[1] is None


def test_two_songs_of_one_edition_that_both_fit_decide_nothing():
    editions = [_edition(("Harbour Glass", 200), ("Harbour Glass", 201))]
    assert _decide(_track("Harbuor Glass", album="Salt Roads"), editions=editions) == ("none", None, None)


def test_a_named_album_without_the_song_decides_nothing():
    assert _decide(_track(album="Salt Roads"), editions=[_edition(("Low Water", 200))]) == ("none", None, None)


@pytest.mark.parametrize(("seconds", "state"), [(203, "certain"), (204, "review"), (215, "review"), (216, "none")])
def test_a_song_some_seconds_off_on_its_named_album_waits_for_a_person(seconds, state):
    editions = [_edition(("Harbour Glass", 200), ("Low Water", 210))]
    assert _decide(_track(seconds=seconds, album="Salt Roads"), editions=editions)[0] == state


def test_an_album_named_nearly_right_is_corrected_with_its_song_only_where_the_length_agrees():
    near = {**_edition(("Harbour Glass", 200)), "near": "Salt Roads"}
    assert _decide(_track("Harbuor Glass", album="Salt Raods"), editions=[near]) == (
        "certain", "Harbour Glass", "Salt Roads")
    assert _decide(_track("Harbour Glass", 209, album="Salt Raods"), editions=[near]) == ("none", None, None)
    other = {**near, "near": "Salt Rods"}
    assert _decide(_track(album="Salt Raods"), editions=[near, other]) == ("certain", None, None), "two albums, no name"


def test_a_song_its_named_album_does_not_hold_is_looked_for_among_the_artists_recordings():
    editions = [_edition(("Low Water", 200))]
    elsewhere = _recording(releases=(_on("Second Tide", ALBUM),))
    assert _decide(_track("Harbuor Glass", album="Salt Roads"), editions=editions, recordings=[elsewhere]) == (
        "certain", "Harbour Glass", None), "the album tag stays"
    both = [_recording("Harbour Glasz", releases=(_on("Second Tide", ALBUM),)), _recording()]
    assert _decide(_track("Harbuor Glass", album="Salt Raods"), recordings=both) == (
        "certain", "Harbour Glass", "Salt Roads"), "the recording on the album the tag nearly names"


def test_two_fitting_songs_of_the_named_album_are_not_settled_by_a_recording():
    editions = [_edition(("Harbour Glass", 200), ("Harbour Glass", 201))]
    assert _decide(_track("Harbuor Glass", album="Salt Roads"), editions=editions, recordings=[_recording()]) == (
        "none", None, None)


# -- the search keeps what the decision needs --------------------------------------------------------------------------
def test_a_recording_search_keeps_lengths_and_what_its_releases_are(monkeypatch):
    from music_app.services.musicbrainz_client import MusicBrainzClient

    group = "11111111-1111-4111-8111-111111111111"
    client = MusicBrainzClient.__new__(MusicBrainzClient)
    client.base_url, client.user_agent = "http://mirror.test/ws/2", "test"
    client.get_json = lambda url, agent: ({"recordings": [{
        "id": "22222222-2222-4222-8222-222222222222", "title": "Harbour Glass", "length": 200000,
        "artist-credit": [{"artist": {"id": "33333333-3333-4333-8333-333333333333", "name": "Copper Tide"}}],
        "releases": [{"id": "44444444-4444-4444-8444-444444444444", "title": "Salt Roads", "status": "Official",
                      "release-group": {"id": group, "title": "Salt Roads", "primary-type": "Album",
                                        "secondary-types": ["Live"]}}]}]}, {})

    found = client.search_recordings("Harbour Glass", ["33333333-3333-4333-8333-333333333333"])["recordings"][0]

    assert found.get("length") == 200000
    assert found.get("releases") == [{"title": "Salt Roads", "status": "Official", "release_group": {
        "id": group, "title": "Salt Roads", "type": "Album", "secondary_types": ["Live"]}}]


# -- the lane -----------------------------------------------------------------------------------------------------------
class _Jobs:
    def __init__(self, track):
        self.track, self.stored, self.finished, self.steps, self.changes = track, [], [], [], {}
        self.queued, self.due = True, False

    def claim_due_job(self, **_claim):
        self.steps.append("claim")
        return {"id": 7, "attempt_count": 1} if self.queued else None

    def queue_due(self, *, observed_at):
        self.steps.append("queue due")
        self.queued = self.due
        return int(self.due)

    def asked(self, track, *, observed_at):
        self.steps.append("asked")

    def load(self, **_job):
        return self.track

    def store(self, track, decision, changes, *, reason, observed_at):
        self.changes.update({change["field"]: change["proposed_value"] for change in changes})
        self.stored.append((decision["state"], decision["title"], decision["album"], reason))

    def finish(self, **finished):
        self.finished.append((finished["state"], finished["classification"]))


class _Client:
    def __init__(self, **answers):
        self.answers = {"lookup_release_group": {"classification": "complete", "release_group": {}},
                        "search_artists": {"classification": "not_found", "candidates": []}, **answers}
        self.asked = []

    def __getattr__(self, method):
        def call(*args, **_options):
            self.asked.append(method)
            return self.answers[method]
        return call


def _process(track, **answers):
    from datetime import datetime, timezone

    from music_app.services.musicbrainz_loose_tracks import LooseTrackProcessor

    jobs, client = _Jobs(track), _Client(**answers)
    LooseTrackProcessor(jobs=jobs, client=client, now=lambda: datetime(2026, 12, 26, tzinfo=timezone.utc)
                        ).process_next(worker_id="w")
    return jobs.stored, jobs.finished, client.asked


ARTIST = "33333333-3333-4333-8333-333333333333"


def _stored_track(**changes):
    return {"library_id": 1, "track_id": 5, "loose": True, "compared": False, "known_copy": False, "set_apart": False,
            "artist_mbid": ARTIST, **_track("Harbuor Glass"), **changes}


def test_a_track_without_an_album_is_asked_by_its_artists_recordings_and_its_match_stored():
    stored, finished, asked = _process(_stored_track(), search_recordings={
        "classification": "complete", "recordings": [_recording()]})
    assert stored == [("certain", "Harbour Glass", "Salt Roads", "matched")]
    assert finished == [("succeeded", "certain")] and asked == ["search_recordings", "lookup_release_group"]


def test_a_track_naming_its_album_is_asked_by_that_albums_one_release_group():
    group = {"id": "group", "title": "Salt roads", "credits": [{"artist_mbid": ARTIST}]}
    other = {"id": "other", "title": "Salt Roads Live", "credits": [{"artist_mbid": ARTIST}]}
    stored, _finished, asked = _process(
        _stored_track(album="Salt Roads"),
        search_release_groups={"classification": "complete", "release_groups": [group, other]},
        release_group_editions={"classification": "complete", "releases": [{"title": "Salt Roads", "media": [
            {"tracks": [{"title": "First Light", "length": 180000}]},
            {"tracks": [{"title": "Harbour Glass", "length": 200000}]}]}]})
    assert stored == [("certain", "Harbour Glass", None, "matched")]
    assert asked == ["search_release_groups", "release_group_editions"]


def _groups(*titles):
    return {"classification": "complete", "release_groups": [
        {"id": title, "title": title, "credits": [{"artist_mbid": ARTIST}]} for title in titles]}


HELD = {"classification": "complete", "releases": [{"title": "Salt Roads", "media": [
    {"tracks": [{"title": "Harbour Glass", "length": 200000}]}]}]}


def test_two_release_groups_of_the_named_title_are_both_read():
    """An album and its single of one name: the song is on both, spelled alike."""
    stored, _finished, asked = _process(
        _stored_track(album="Salt Roads"), search_release_groups=_groups("Salt Roads", "Salt roads"),
        release_group_editions=HELD)
    assert stored == [("certain", "Harbour Glass", None, "matched")]
    assert asked == ["search_release_groups", "release_group_editions", "release_group_editions"]


def test_a_misspelt_album_tag_finds_its_album_and_at_most_three_are_read():
    stored, _finished, asked = _process(
        _stored_track(album="Salt Raods"), search_release_groups=_groups("Salt Roads", "Low Water"),
        release_group_editions=HELD)
    assert stored == [("certain", "Harbour Glass", "Salt Roads", "matched")]
    assert asked == ["search_release_groups", "release_group_editions"]
    many = _groups(*["Salt Roads"] * 7)
    asked = _process(_stored_track(album="Salt Roads"), search_release_groups=many, release_group_editions={
        "classification": "complete", "releases": []}, search_recordings={"classification": "not_found"})[2]
    assert asked == ["search_release_groups", *["release_group_editions"] * 3, *["search_recordings"] * 2]


@pytest.mark.parametrize("groups", [{"classification": "not_found", "release_groups": []}, _groups("Low Water")])
def test_a_named_album_that_is_not_found_goes_on_to_the_artists_recordings(groups):
    stored, finished, asked = _process(
        _stored_track(album="Lost Tape"), search_release_groups=groups,
        search_recordings={"classification": "complete", "recordings": [_recording()]})
    assert stored == [("certain", "Harbour Glass", None, "matched")]
    assert finished == [("succeeded", "certain")] and asked == ["search_release_groups", "search_recordings"]


@pytest.mark.parametrize(("changes", "reason"), [
    ({"known_copy": True}, "known_copy"), ({"set_apart": True}, "set_apart"),
    ({"known_copy": True, "set_apart": True, "originals": [{"title": "Harbour Glass"}]}, "set_apart"), ({"artist": ""}, "missing_tags"),
    ({"artist_mbid": None}, "artist_not_matched")])
def test_a_track_that_is_not_asked_about_keeps_its_reason_and_costs_no_request(changes, reason):
    stored, finished, asked = _process(_stored_track(**changes))
    assert stored == [("none", None, None, reason)] and finished == [("succeeded", reason)] and asked == []


def _named_by_its_file(name, *recordings, title=None, **changes):
    """What is stored for a file without an artist tag: its state and the changes of its tags."""
    track = _stored_track(**{"artist": "Unknown Artist", "artist_mbid": None, "file_name": name,
                             "title": title or name.rsplit(".", 1)[0], **changes})
    from datetime import datetime, timezone

    from music_app.services.musicbrainz_loose_tracks import LooseTrackProcessor

    jobs, client = _Jobs(track), _Client(search_recordings={"classification": "complete", "recordings": [
        {**_recording(), "artist_mbids": [mbid], "artist_names": [artist], **more}
        for mbid, artist, more in recordings]})
    LooseTrackProcessor(jobs=jobs, client=client, now=lambda: datetime(2026, 12, 28, tzinfo=timezone.utc)
                        ).process_next(worker_id="w")
    [(state, _title, _album, reason)] = jobs.stored
    return state, reason, jobs.changes, client.asked


OTHER = "44444444-4444-4444-8444-444444444444"


@pytest.mark.parametrize("name", ["Copper Tide - Harbour Glass.flac", "07 - Copper Tide - Harbour Glass.flac",
                                  "Copper Tide - 07 - Harbour Glass.flac", "copper tide - Harbour glass.flac"])
def test_a_file_without_an_artist_tag_is_the_song_its_name_gives(name):
    assert _named_by_its_file(name, (ARTIST, "Copper Tide", {}))[:3] == (
        "certain", "matched", {"title": "Harbour Glass", "album": "Salt Roads", "artist": "Copper Tide"})


def test_a_file_names_artist_counts_beside_a_title_tag_of_its_own_that_agrees():
    song = (ARTIST, "Copper Tide", {})
    assert _named_by_its_file("Copper Tide - Harbour Glass.flac", song, title="Harbour glass")[2]["artist"] == (
        "Copper Tide")
    assert _named_by_its_file("Copper Tide - Harbour Glass.flac", song, title="Low Water") == (
        "none", "artist_not_matched", {}, [])


@pytest.mark.parametrize("songs", [
    [(ARTIST, "Copper Tide", {}), (OTHER, "Copper Tide", {})], [(ARTIST, "Copper Tide Trio", {})],
    [(ARTIST, "Copper Tide", {"length": 260000})], [(ARTIST, "Copper Tide", {"title": "Low Water"})], []])
def test_a_file_name_that_fits_several_artists_or_no_song_of_that_length_changes_nothing(songs):
    assert _named_by_its_file("Copper Tide - Harbour Glass.flac", *songs)[:3] == ("none", "no_certain_song", {})


def test_a_misspelt_title_in_a_file_name_waits_for_a_person():
    state, _reason, changes, _asked = _named_by_its_file(
        "Copper Tide - Harbour Glas.flac", (ARTIST, "Copper Tide", {}))
    assert state == "review" and changes["title"] == "Harbour Glass"


def test_a_file_name_a_few_seconds_off_waits_for_a_person():
    state, _reason, changes, _asked = _named_by_its_file(
        "Copper Tide - Harbour Glass.flac", (ARTIST, "Copper Tide", {"length": 210000}))
    assert state == "review" and changes["artist"] == "Copper Tide"


@pytest.mark.parametrize("name", ["Track 05.flac", "Copper Tide - Track 05.flac", "05.flac"])
def test_a_file_name_that_gives_no_title_asks_nothing(name):
    assert _named_by_its_file(name)[3] == []


def _original(**changes):
    return {"title": "Harbour Glass", "album": "Salt Roads", "local_album": "Salt Roads", "year": 1994, "certain": True,
            "group": "group", "release": "release", "artists": [ARTIST], **changes}


def _copy(*originals, **tags):
    """What is stored for a copy of ``originals``, its match and its changes; it asks nothing."""
    track = _stored_track(**{"known_copy": True, "originals": list(originals), "artist_name": "Copper Tide",
                             "artist": "Copper Tide", "title": "Harbour Glass", "album": "Salt Roads", "year": "1994",
                             **tags})
    from datetime import datetime, timezone

    from music_app.services.musicbrainz_loose_tracks import LooseTrackProcessor

    jobs, client = _Jobs(track), _Client()
    LooseTrackProcessor(jobs=jobs, client=client, now=lambda: datetime(2026, 12, 27, tzinfo=timezone.utc)
                        ).process_next(worker_id="w")
    assert client.asked == [], "a copy costs no request"
    [(state, _title, _album, reason)] = jobs.stored
    return state, reason, jobs.changes


def test_a_copy_takes_the_song_and_release_of_its_original():
    assert _copy(_original()) == ("certain", "original_matched", {})
    assert _copy(_original(), title="Harbuor Glass", year="2003", artist="copper tide") == (
        "certain", "original_matched", {"title": "Harbour Glass", "year": "1994", "artist": "Copper Tide"})


def test_a_copy_asked_before_is_compared_again_as_its_original_may_have_changed():
    assert _copy(_original(), title="Harbuor Glass", compared=True)[2] == {"title": "Harbour Glass"}


@pytest.mark.parametrize("changes", [{"certain": False}, {"title": "Low Water"}, {"title": "Harbour Glass (live)"},
                                     {"title": "Harbour Glass and the Long Way Home"}])
def test_a_copy_waits_for_a_person_where_its_original_is_less_than_certain_or_named_otherwise(changes):
    state, reason, _changes = _copy(_original(**changes))
    assert (state, reason) == ("review", "original_matched")


def test_a_copy_without_an_album_takes_the_one_its_original_is_on():
    assert _copy(_original(), album="", year="")[2] == {"album": "Salt Roads", "year": "1994"}
    hits = _original(album="Copper Tide Hits", local_album="Copper Tide Hits", group="hits", year=2001)
    assert _copy(_original(), hits, album="", year="")[2] == {}, "which of two albums is not known"


def test_a_copy_keeps_the_album_it_names_and_takes_the_original_there():
    hits = _original(title="Harbour glass", album="Copper Tide Hits", local_album="Copper Tide Hits", group="hits",
                     year=2001)
    assert _copy(hits, _original(), year="") [2] == {"year": "1994"}
    assert _copy(hits, album="Salt Roads", year="")[2] == {"title": "Harbour glass"}, "another album's year is not its"
    assert _copy(_original(), album="Salt Raods")[2] == {"album": "Salt Roads"}


def test_a_copy_whose_original_carries_the_same_local_album_name_is_of_that_release():
    """The album is matched under another title than its tags say: the copy's year is that release's."""
    assert _copy(_original(album="Sea Music", local_album="Salt Roads"), year="")[2] == {"year": "1994"}


@pytest.mark.parametrize(("changes", "classification"), [({"compared": True}, "unchanged"), ({"loose": False}, "not_loose")])
def test_a_track_asked_before_with_these_values_or_no_longer_loose_is_left_alone(changes, classification):
    stored, finished, asked = _process(_stored_track(**changes))
    assert stored == [] and finished == [("succeeded", classification)] and asked == []


def test_an_unanswered_search_is_asked_again_later_and_stores_nothing():
    stored, finished, _asked = _process(_stored_track(), search_recordings={
        "classification": "rate_limited", "recordings": []})
    assert stored == [] and finished == [("retry_wait", "rate_limited")]


@pytest.mark.parametrize(("due", "steps", "processed"), [
    (True, ["claim", "queue due", "claim"], True), (False, ["claim", "queue due"], False)])
def test_an_empty_queue_asks_the_oldest_tracks_again(due, steps, processed):
    from datetime import datetime, timezone

    from music_app.services.musicbrainz_loose_tracks import LooseTrackProcessor

    jobs = _Jobs(_stored_track())
    jobs.queued, jobs.due = False, due
    client = _Client(search_recordings={"classification": "complete", "recordings": [_recording()]})
    result = LooseTrackProcessor(jobs=jobs, client=client, now=lambda: datetime(2026, 12, 26, tzinfo=timezone.utc)
                                 ).process_next(worker_id="w")
    assert jobs.steps == steps and result["processed"] is processed and len(jobs.stored) == int(processed)


@pytest.mark.parametrize(("changes", "answer"), [
    ({"loose": False}, {}), ({}, {"classification": "invalid_response", "recordings": []})])
def test_a_track_whose_match_is_not_stored_again_still_counts_as_asked(changes, answer, monkeypatch):
    """Otherwise it stays the oldest, and every idle step queues it again."""
    from datetime import datetime, timezone

    from music_app.services import musicbrainz_enrichment
    from music_app.services.musicbrainz_loose_tracks import LooseTrackProcessor

    monkeypatch.setattr(musicbrainz_enrichment, "retry_delay", lambda *_args, **_options: None)
    jobs = _Jobs(_stored_track(**changes))
    LooseTrackProcessor(jobs=jobs, client=_Client(search_recordings=answer),
                        now=lambda: datetime(2026, 12, 26, tzinfo=timezone.utc)).process_next(worker_id="w")
    assert jobs.steps == ["claim", "asked"] and jobs.stored == []


# -- the tags a match corrects -----------------------------------------------------------------------------------------
MBID = "11111111-1111-4111-8111-111111111111"


def _changes(track, **evidence):
    from music_app.services.musicbrainz_loose_tracks import decide_loose_track, tag_changes

    track = {**_track(), "artist_mbid": MBID, "artist_name": "Copper Tide", "year": "2001", **track}
    return {change["field"]: (change["proposed_value"], change["state"])
            for change in tag_changes(track, decide_loose_track(track, **evidence))}


def _dated(*songs, year="1998", **changes):
    return {**_edition(*songs), "year": year, "credited": [MBID], **changes}


def test_every_wrong_tag_of_a_track_is_corrected_from_the_album_it_names():
    near = _dated(("Harbour Glass", 200), near="Salt Roads")
    assert _changes({"title": "Harbuor Glass", "album": "Salt Raods", "artist": "copper tide"}, editions=[near]) == {
        "title": ("Harbour Glass", "certain"), "album": ("Salt Roads", "certain"), "year": ("1998", "certain"),
        "artist": ("Copper Tide", "certain")}


def test_right_tags_are_left_alone_and_an_empty_year_is_filled():
    edition = _dated(("Harbour Glass", 200))
    assert _changes({"album": "Salt Roads", "year": "1998"}, editions=[edition]) == {}
    assert _changes({"album": "Salt Roads", "year": ""}, editions=[edition]) == {"year": ("1998", "certain")}


def test_an_album_and_its_single_of_other_years_correct_no_year():
    held = [_dated(("Harbour Glass", 200)), _dated(("Harbour Glass", 200), year="1997")]
    assert _changes({"album": "Salt Roads"}, editions=held) == {}


def test_a_song_some_seconds_off_waits_with_every_change():
    assert _changes({"title": "Harbuor Glass", "album": "Salt Roads", "duration_seconds": 210},
                    editions=[_dated(("Harbour Glass", 200))]) == {
        "title": ("Harbour Glass", "review"), "year": ("1998", "review")}


def test_a_title_in_other_capitals_applies_also_where_the_song_waits_for_a_person():
    assert _changes({"title": "harbour glass", "album": "Salt Roads", "duration_seconds": 210},
                    editions=[_dated(("Harbour Glass", 200))]) == {
        "title": ("Harbour Glass", "certain"), "year": ("1998", "review")}


@pytest.mark.parametrize(("artist", "credited", "change"), [
    ("Coper Tide", [MBID], ("Copper Tide", "review")),       # misspelt: a person looks
    ("Tide of Copper", [MBID], None),                        # another name of the act stays
    ("Copper Tide & Mira Vale", [MBID], None),
    ("copper tide", [MBID, "someone else"], None),           # the song is not theirs alone
    ("Copper Tidé", [MBID], None),                           # no tag loses an accent
])
def test_an_artist_is_corrected_only_in_its_spelling(artist, credited, change):
    edition = _dated(("Harbour Glass", 200), year=None, credited=credited)
    assert _changes({"album": "Salt Roads", "artist": artist}, editions=[edition]).get("artist") == change


def test_the_year_of_the_one_album_a_recording_is_on_is_read_once():
    from datetime import datetime, timezone

    from music_app.services.musicbrainz_loose_tracks import LooseTrackProcessor

    jobs = _Jobs(_stored_track(year=""))
    client = _Client(search_recordings={"classification": "complete", "recordings": [_recording()]},
                     lookup_release_group={"classification": "complete", "release_group": {
                         "title": "Salt Roads", "first_release_date": "1998-04-01"}})
    LooseTrackProcessor(jobs=jobs, client=client, now=lambda: datetime(2026, 12, 26, tzinfo=timezone.utc)
                        ).process_next(worker_id="w")
    assert client.asked == ["search_recordings", "lookup_release_group"]
    assert jobs.changes == {"title": "Harbour Glass", "album": "Salt Roads", "year": "1998"}


def test_a_year_that_cannot_be_read_now_is_asked_again():
    stored, finished, _asked = _process(
        _stored_track(), search_recordings={"classification": "complete", "recordings": [_recording()]},
        lookup_release_group={"classification": "provider_unavailable"})
    assert stored == [] and finished[0][0] == "retry_wait"


# -- a wrong artist tag ------------------------------------------------------------------------------------------------
OTHER = "22222222-2222-4222-8222-222222222222"


def _by(name="Mira Vale", mbid=OTHER, **recording):
    return {**_recording(**recording), "artist_mbids": [mbid], "artist_names": [name]}


def _another(track, *recordings):
    from music_app.services.musicbrainz_loose_tracks import match_loose_track, tag_changes

    client = _Client(search_recordings={"classification": "complete", "recordings": list(recordings)})
    track = {**_track(album="Salt Roads"), "artist": "Low Water", "artist_mbid": None, "year": "", **track}
    _classification, decision = match_loose_track(track, client)
    return [(change["field"], change["proposed_value"], change["state"]) for change in tag_changes(track, decision)]


def test_the_exact_album_title_and_length_name_a_wrong_artist_for_a_person_to_approve():
    assert _another({}, _by()) == [("artist", "Mira Vale", "review")]
    assert _another({"artist": "Unknown Artist"}, _by()) == [("artist", "Mira Vale", "review")]


@pytest.mark.parametrize(("track", "recordings"), [
    ({}, [_by(), _by("Tidal Four", ALBUM["id"])]),                                 # two artists have such a song
    ({}, [_by(seconds=204)]),                                                      # another length
    ({}, [_by("Mira Vale", title="Harbour Glasz")]),                               # not the very title
    ({}, [_by(releases=(_on("Salt Road", ALBUM),))]),                              # not the very album
    ({"artist": "Mira Vale & Low Water"}, [_by()]),                                # the tag names them already
    ({"album": ""}, [_by()]), ({"album": "Unknown Album"}, [_by()]), ({"duration_seconds": 0}, [_by()])])
def test_less_than_that_names_no_other_artist(track, recordings):
    assert _another(track, *recordings) == []


def test_an_artist_without_the_song_is_asked_by_its_album_last():
    stored, _finished, asked = _process(
        _stored_track(title="Harbour Glass", album="Salt Roads"), search_release_groups=_groups("Low Water"),
        search_recordings={"classification": "not_found", "recordings": []})
    assert asked == ["search_release_groups", "search_recordings", "search_recordings"]
    assert stored == [("none", None, None, "no_certain_song")]


def test_a_matched_artists_waiting_loose_tracks_are_queued_by_the_chain():
    from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain

    queued = []

    class Artists:
        def process_next(self, **_options):
            return {"processed": True, "state": "succeeded", "local_artist_id": 7}

    class Albums:
        def queue_artist(self, _artist):
            pass

    class Loose:
        def queue_artist(self, artist):
            queued.append(artist)

    MusicBrainzEnrichmentChain(Artists(), Albums(), loose_tracks_processor=Loose()).process_next(worker_id="w")
    assert queued == [7]


@pytest.mark.parametrize(("done", "expected"), [
    ({"local_artist_id": 7}, [("artist", 7)]), ({"local_album_id": 9}, [("album", 9)])])
def test_copies_are_compared_again_once_their_originals_albums_are_decided(done, expected):
    from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain

    queued = []

    class Artists:
        def process_next(self, **_options):
            return {"processed": False}

        def match_from_album_credits(self, **_artist):
            return False

    class Albums:
        def process_next(self, **_options):
            return {"processed": True, "state": "succeeded", **done}

    class Loose:
        def queue_artist(self, artist):
            queued.append(("artist", artist))

        def queue_album(self, album):
            queued.append(("album", album))

    MusicBrainzEnrichmentChain(Artists(), Albums(), loose_tracks_processor=Loose()).process_next(worker_id="w")
    assert queued == expected


def test_a_manual_only_claim_of_loose_tracks_queues_nothing():
    from datetime import datetime, timezone

    from music_app.services.musicbrainz_loose_tracks import LooseTrackProcessor

    claims = []

    class Jobs:
        def claim_due_job(self, **claim):
            claims.append(claim["min_priority"])

        def queue_due(self, **_due):
            raise AssertionError("a look up never queues the tracks asked longest ago")

    assert LooseTrackProcessor(jobs=Jobs(), client=None, now=lambda: datetime.now(timezone.utc)).process_next(
        worker_id="w", min_priority=100) == {"processed": False}
    assert claims == [100]


@pytest.mark.parametrize("words", ["(Live)", "(Demo)", "(Acoustic Version)", "(Instrumental)"])
def test_a_tag_with_version_words_that_stays_is_no_change(words):
    from music_app.services.musicbrainz_loose_tracks import tag_changes

    track = _stored_track(title=f"Harbour Glass {words}", album=f"Salt Roads {words}")
    decision = {"state": "certain", "title": None, "album": None, "year": None, "group": None, "credited": False}
    assert tag_changes(track, decision) == []
