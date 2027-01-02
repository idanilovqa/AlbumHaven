"""Cover credits (MusicBrainz Delivery 2): a track whose recording is a cover of a work names the band of the
work's original recording, "(Ironvale cover)". Mirror payloads only; every name here is invented."""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from music_app.services import musicbrainz_client as api

RELEASE = "00000000-0000-4000-8000-0000000000c1"
WORK = "00000000-0000-4000-8000-0000000000d1"
OTHER_WORK = "00000000-0000-4000-8000-0000000000d2"
COVER_RECORDING = "00000000-0000-4000-8000-0000000000e1"
PLAIN_RECORDING = "00000000-0000-4000-8000-0000000000e2"
ORIGINAL_BAND = "00000000-0000-4000-8000-0000000000f1"
LATER_BAND = "00000000-0000-4000-8000-0000000000f2"
COVER_BAND = "00000000-0000-4000-8000-0000000000f3"


def _client(answer):
    asked = []

    def get_json(url, _agent, **_kwargs):
        asked.append(url)
        return answer(url), {"status": "network"}

    return api.MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="AlbumHaven/test",
                                 get_json=get_json), asked


def _performance(work, *attributes):
    return {"type": "performance", "target-type": "work", "direction": "forward", "attributes": list(attributes),
            "work": {"id": work, "title": "Steel Gate"}}


def _track(title, recording, *relations):
    return {"title": title, "length": 200000, "artist-credit": [],
            "recording": {"id": recording, "title": title, "relations": list(relations)}}


def test_a_release_tracklist_names_each_tracks_recording_and_the_work_it_covers():
    payload = {"id": RELEASE, "title": "Tributes", "media": [{"position": 1, "format": "CD", "track-count": 3, "tracks": [
        _track("Steel Gate", COVER_RECORDING, _performance(WORK, "cover")),
        _track("Own Song", PLAIN_RECORDING, _performance(OTHER_WORK)),
        _track("Medley", "00000000-0000-4000-8000-0000000000e3", _performance(WORK, "cover"),
               _performance(OTHER_WORK, "cover")),
    ]}]}
    client, asked = _client(lambda _url: payload)

    tracks = client.lookup_release_recording_works(RELEASE)["release"]["media"][0]["tracks"]

    assert "recording-level-rels" in parse_qs(urlparse(asked[0]).query)["inc"][0]
    assert "work-rels" in parse_qs(urlparse(asked[0]).query)["inc"][0]

    assert [(track["recording_id"], track["cover_of_work"]) for track in tracks] == [
        (COVER_RECORDING, WORK),
        (PLAIN_RECORDING, None),
        # A recording of two works covers no single one: nothing is named for it.
        ("00000000-0000-4000-8000-0000000000e3", None),
    ]


def _recording(recording, band, date, *relations):
    return {"id": recording, "first-release-date": date,
            "artist-credit": [{"name": band[1], "joinphrase": "", "artist": {"id": band[0], "name": band[1]}}],
            "relations": list(relations)}


def _browse(*pages, count=None):
    def answer(url):
        offset = int(parse_qs(urlparse(url).query).get("offset", ["0"])[0])
        page = pages[offset // 100] if offset // 100 < len(pages) else []
        return {"recording-count": count if count is not None else sum(map(len, pages)), "recordings": page}
    return answer


def test_the_original_band_is_the_earliest_released_recording_that_is_no_cover():
    client, asked = _client(_browse([
        _recording(COVER_RECORDING, (COVER_BAND, "Copper Choir"), "1979-01-01", _performance(WORK, "cover")),
        _recording("00000000-0000-4000-8000-0000000000e4", (LATER_BAND, "Night Ferry"), "1990", _performance(WORK)),
        _recording("00000000-0000-4000-8000-0000000000e5", (ORIGINAL_BAND, "Ironvale"), "1983-10", _performance(WORK)),
        _recording("00000000-0000-4000-8000-0000000000e6", (LATER_BAND, "Night Ferry"), "", _performance(WORK)),
    ]))

    found = client.work_original_artist(WORK)

    query = parse_qs(urlparse(asked[0]).query)
    assert urlparse(asked[0]).path.endswith("/recording") and query["work"] == [WORK]
    assert "artist-credits" in query["inc"][0] and "work-rels" in query["inc"][0]
    # An earlier cover (a release dated before the original's) never names the original band.
    assert found == {"classification": "complete", "state": "found",
                     "original_recording_mbid": "00000000-0000-4000-8000-0000000000e5",
                     "original_artist_credit": [{"name": "Ironvale", "artist_mbid": ORIGINAL_BAND,
                                                 "artist_name": "Ironvale", "join_phrase": ""}]}


def test_a_recording_as_early_under_a_credit_led_by_the_same_band_is_no_other_artist():
    guest = {"name": "Ada North", "joinphrase": "", "artist": {"id": LATER_BAND, "name": "Ada North"}}
    with_guest = _recording("00000000-0000-4000-8000-0000000000e4", (ORIGINAL_BAND, "Ironvale"), "1983-10",
                            _performance(WORK))
    with_guest["artist-credit"] = [{**with_guest["artist-credit"][0], "joinphrase": " feat. "}, guest]
    alone = _recording("00000000-0000-4000-8000-0000000000e5", (ORIGINAL_BAND, "Ironvale"), "1983", _performance(WORK))
    client, _asked = _client(_browse([with_guest, alone]))

    found = client.work_original_artist(WORK)

    # The earliest of them is named, as it is credited.
    assert (found["state"], found["original_recording_mbid"]) == ("found", "00000000-0000-4000-8000-0000000000e5")
    assert [part["name"] for part in found["original_artist_credit"]] == ["Ironvale"]

    # A credit the band only guests on is another artist's: it leads with somebody else.
    led_by_the_guest = _recording("00000000-0000-4000-8000-0000000000e6", (LATER_BAND, "Ada North"), "1983",
                                  _performance(WORK))
    led_by_the_guest["artist-credit"] = [
        {**led_by_the_guest["artist-credit"][0], "joinphrase": " feat. "},
        {"name": "Ironvale", "joinphrase": "", "artist": {"id": ORIGINAL_BAND, "name": "Ironvale"}}]
    client, _asked = _client(_browse([alone, led_by_the_guest]))
    assert client.work_original_artist(WORK)["state"] == "undetermined"


def _mirror_of(recordings, works=None, artists=None):
    """A mirror answering a work's recordings, a work's relations and an artist's relations, each by id."""
    def answer(url):
        parsed = urlparse(url)
        if parsed.path.endswith("/recording"):
            page = recordings.get(parse_qs(parsed.query)["work"][0], [])
            return {"recording-count": len(page), "recordings": page}
        kind, mbid = parsed.path.rsplit("/", 2)[-2:]
        known = (works if kind == "work" else artists) or {}
        return {"id": mbid, "relations": known[mbid]} if mbid in known else None
    return answer


def _wrote(artist, kind="composer"):
    return {"type": kind, "target-type": "artist", "direction": "backward", "artist": {"id": artist, "name": "Writer"}}


def _member(artist):
    return {"type": "member of band", "target-type": "artist", "direction": "backward",
            "artist": {"id": artist, "name": "Member"}}


def _version(work, direction="backward", kind="other version"):
    return {"type": kind, "target-type": "work", "direction": direction, "work": {"id": work, "title": "Earlier"}}


PERSON = "00000000-0000-4000-8000-0000000000f7"
TIE = [_recording("00000000-0000-4000-8000-0000000000e4", (LATER_BAND, "Night Ferry"), "1983", _performance(WORK)),
       _recording("00000000-0000-4000-8000-0000000000e5", (ORIGINAL_BAND, "Ironvale"), "1983-10", _performance(WORK)),
       _recording("00000000-0000-4000-8000-0000000000e6", (ORIGINAL_BAND, "Ironvale"), "1991", _performance(WORK))]


def test_a_tie_is_the_band_that_wrote_the_work():
    client, asked = _client(_mirror_of({WORK: TIE}, works={WORK: [_wrote(ORIGINAL_BAND, "lyricist")]}))

    found = client.work_original_artist(WORK)

    assert (found["state"], found["original_recording_mbid"]) == ("found", "00000000-0000-4000-8000-0000000000e5")
    assert [part["name"] for part in found["original_artist_credit"]] == ["Ironvale"] and "tied" not in found
    assert [urlparse(url).path.split("/")[3] for url in asked] == ["recording", "work"], "one read more, of the work"


def test_a_tie_is_the_band_one_of_whose_members_wrote_the_work():
    client, asked = _client(_mirror_of({WORK: TIE}, works={WORK: [_wrote(PERSON)]},
                                       artists={LATER_BAND: [], ORIGINAL_BAND: [_member(PERSON)]}))

    found = client.work_original_artist(WORK)

    assert (found["state"], found["original_recording_mbid"]) == ("found", "00000000-0000-4000-8000-0000000000e5")
    assert len(asked) == 4, "the recordings, the work, and each of the two tied artists once"


def test_a_tie_no_writer_settles_stays_a_tie():
    undetermined = {"classification": "complete", "state": "undetermined", "way": "tie",
                    "original_recording_mbid": None, "original_artist_credit": None}
    for works, artists in (
            # Nobody is named as its writer.
            ({WORK: []}, {}),
            # Both tied bands wrote it.
            ({WORK: [_wrote(ORIGINAL_BAND), _wrote(LATER_BAND)]}, {}),
            # Its writer is a member of both, or of neither.
            ({WORK: [_wrote(PERSON)]}, {LATER_BAND: [_member(PERSON)], ORIGINAL_BAND: [_member(PERSON)]}),
            ({WORK: [_wrote(PERSON)]}, {LATER_BAND: [], ORIGINAL_BAND: []}),
            # An arranger or a translator wrote nothing.
            ({WORK: [_wrote(ORIGINAL_BAND, "arranger"), _wrote(ORIGINAL_BAND, "translator")]}, {})):
        client, _asked = _client(_mirror_of({WORK: TIE}, works=works, artists=artists))
        assert client.work_original_artist(WORK) == undetermined

    # More tied artists than are read stay a tie, and none of them is read.
    many = [_recording(f"00000000-0000-4000-8000-0000000001{index:02d}",
                       (f"00000000-0000-4000-8000-0000000002{index:02d}", f"Band {index}"), "1983", _performance(WORK))
            for index in range(api.TIED_ARTISTS_READ + 1)]
    client, asked = _client(_mirror_of({WORK: many}, works={WORK: [_wrote(PERSON)]}))
    assert client.work_original_artist(WORK) == undetermined and len(asked) == 2


def test_a_work_with_no_original_of_its_own_takes_the_band_of_the_work_it_is_a_version_of():
    covers_only = [_recording(COVER_RECORDING, (COVER_BAND, "Copper Choir"), "1995", _performance(WORK, "cover"))]
    earlier = [_recording("00000000-0000-4000-8000-0000000000e5", (ORIGINAL_BAND, "Ironvale"), "1979",
                          _performance(OTHER_WORK))]
    recordings = {WORK: covers_only, OTHER_WORK: earlier}
    client, asked = _client(_mirror_of(recordings, works={WORK: [_version(OTHER_WORK, kind="based on")]}))

    found = client.work_original_artist(WORK)

    assert (found["state"], found["original_recording_mbid"]) == ("found", "00000000-0000-4000-8000-0000000000e5")
    assert [part["name"] for part in found["original_artist_credit"]] == ["Ironvale"]
    assert len(asked) == 3, "its recordings, the work, the earlier work's recordings"

    unchanged = {"classification": "complete", "state": "undetermined", "way": "all_covers",
                 "original_recording_mbid": None, "original_artist_credit": None}
    third = "00000000-0000-4000-8000-0000000000d9"
    for relations in (
            # A later version of this work is no original of it.
            [_version(OTHER_WORK, direction="forward")],
            # Two earlier works name no single original; a medley or a part is no version.
            [_version(OTHER_WORK), _version(third)],
            [_version(OTHER_WORK, kind="medley")], [_version(OTHER_WORK, kind="parts")],
            []):
        client, _asked = _client(_mirror_of({**recordings, third: earlier}, works={WORK: relations}))
        assert client.work_original_artist(WORK) == unchanged
    # The earlier work has no original either: nothing is named, and it is followed no further.
    client, asked = _client(_mirror_of({WORK: covers_only, OTHER_WORK: []},
                                       works={WORK: [_version(OTHER_WORK)], OTHER_WORK: [_version(third)]}))
    assert client.work_original_artist(WORK) == unchanged and len(asked) == 3


def test_a_work_whose_relations_the_mirror_does_not_answer_for_is_not_stored_as_undetermined():
    client, _asked = _client(_mirror_of({WORK: TIE}))

    assert client.work_original_artist(WORK)["classification"] != "complete"


def test_no_original_band_is_named_when_it_cannot_be_told():
    tie = [_recording("00000000-0000-4000-8000-0000000000e4", (LATER_BAND, "Night Ferry"), "1983", _performance(WORK)),
           _recording("00000000-0000-4000-8000-0000000000e5", (ORIGINAL_BAND, "Ironvale"), "1983-10",
                      _performance(WORK))]
    undated = [_recording("00000000-0000-4000-8000-0000000000e5", (ORIGINAL_BAND, "Ironvale"), "", _performance(WORK))]
    covers_only = [_recording(COVER_RECORDING, (COVER_BAND, "Copper Choir"), "1979", _performance(WORK, "cover"))]

    # Each names the way it ended, which is stored with the work.
    for pages, way in (([tie], "tie"), ([undated], "none_dated"), ([covers_only], "all_covers"), ([[]], "none_dated")):
        client, _asked = _client(_browse(*pages))
        assert client.work_original_artist(WORK) == {
            "classification": "complete", "state": "undetermined", "way": way,
            "original_recording_mbid": None, "original_artist_credit": None}


def test_a_work_with_more_recordings_than_the_pages_read_names_no_original_band():
    page = [_recording(f"00000000-0000-4000-8000-{index:012x}", (ORIGINAL_BAND, "Ironvale"), "1983",
                       _performance(WORK)) for index in range(100)]
    client, asked = _client(_browse(*[page] * api.WORK_RECORDING_PAGES, count=100 * api.WORK_RECORDING_PAGES + 1))

    found = client.work_original_artist(WORK)

    assert len(asked) == api.WORK_RECORDING_PAGES, "the pages are bounded"
    assert (found["state"], found["way"]) == ("undetermined", "too_many_recordings")


# A work with more recordings than one look-up reads, read further on a configured mirror (0998).
import json  # noqa: E402

FIRST_RECORDING = "00000000-0000-4000-8000-0000000000e9"


def _large_work(pages, special=None, count=None, fail_at=None):
    """A work of ``pages`` full pages: later recordings by one band, and ``special`` recordings by page."""
    def answer(url):
        if "/recording?" not in url:
            return {"relations": []}
        page = int(parse_qs(urlparse(url).query)["offset"][0]) // 100
        if page == fail_at:
            return None
        found = [] if page >= pages else [
            _recording(f"00000000-0000-4000-8000-{page * 100 + index:012x}", (LATER_BAND, "Night Ferry"), "1990",
                       _performance(WORK)) for index in range(100 - len((special or {}).get(page, [])))
        ] + list((special or {}).get(page, []))
        return {"recording-count": pages * 100 if count is None else count, "recordings": found}
    return answer


def _read_further(client, progress=None):
    """Passes, each going on from the stored progress of the last, as the idle step stores it."""
    answers = []
    while not answers or answers[-1].get("state") == "reading":
        answers.append(client.work_original_artist_further(WORK, progress))
        progress = json.loads(json.dumps(answers[-1].get("progress")))
    return answers


def _pages_asked(asked):
    return [int(parse_qs(urlparse(url).query)["offset"][0]) // 100 for url in asked if "/recording?" in url]


def test_on_a_mirror_a_work_with_many_recordings_is_read_further_and_goes_on_from_its_stored_page():
    special = {2: [_recording(COVER_RECORDING, (COVER_BAND, "Copper Choir"), "1950", _performance(WORK, "cover"))],
               37: [_recording(FIRST_RECORDING, (ORIGINAL_BAND, "Ironvale"), "1962-03", _performance(WORK))]}
    client, asked = _client(_large_work(50, special))
    assert client.reads_mirror
    assert client.work_original_artist(WORK)["way"] == "too_many_recordings", "one look-up still names none"
    del asked[:]

    answers = _read_further(client)

    # 5,000 recordings: fifty pages, each asked once, twenty a pass.
    assert _pages_asked(asked) == list(range(50))
    assert [answer["progress"]["page"] for answer in answers[:-1]] == [20, 40]
    # What is stored between passes does not grow with the work.
    assert [len(answer["progress"]["earliest"]) for answer in answers[:-1]] == [1, 1]
    assert answers[-1]["state"] == "found"
    assert answers[-1]["original_recording_mbid"] == FIRST_RECORDING
    assert [credit["name"] for credit in answers[-1]["original_artist_credit"]] == ["Ironvale"]


def test_a_work_read_further_ties_when_another_band_has_the_earliest_date_pages_apart():
    special = {3: [_recording(FIRST_RECORDING, (ORIGINAL_BAND, "Ironvale"), "1962-03", _performance(WORK))],
               31: [_recording(COVER_RECORDING, (COVER_BAND, "Copper Choir"), "1962", _performance(WORK))]}
    client, _asked = _client(_large_work(40, special))

    last = _read_further(client)[-1]

    assert (last["state"], last["way"]) == ("undetermined", "tie") and "tied" not in last


def test_musicbrainz_org_is_never_read_further():
    asked = []
    client = api.MusicBrainzClient(base_url="https://musicbrainz.org/ws/2", user_agent="AlbumHaven/test",
                                   get_json=lambda url, _agent, **_kwargs: asked.append(url))

    found = client.work_original_artist_further(WORK, None)

    assert not client.reads_mirror and asked == []
    assert (found["state"], found["way"]) == ("undetermined", "too_many_recordings")


def test_a_work_beyond_the_mirrors_pages_keeps_its_reason_and_is_read_no_further():
    pages = api.MIRROR_WORK_RECORDING_PAGES
    client, asked = _client(_large_work(pages + 1))

    answers = _read_further(client)

    assert _pages_asked(asked) == list(range(pages)), "the pages are bounded on a mirror too"
    assert (answers[-1]["state"], answers[-1]["way"]) == ("undetermined", "too_many_recordings")
    assert "progress" not in answers[-1]


def test_a_read_the_mirror_cuts_short_keeps_the_pages_it_has_and_goes_on_from_them():
    special = {30: [_recording(FIRST_RECORDING, (ORIGINAL_BAND, "Ironvale"), "1962-03", _performance(WORK))]}
    client, asked = _client(_large_work(32, special, fail_at=25))
    first = client.work_original_artist_further(WORK, None)
    cut = client.work_original_artist_further(WORK, first["progress"])

    assert cut["classification"] != "complete" and cut["progress"]["page"] == 25
    assert _pages_asked(asked) == list(range(26))

    healed, again = _client(_large_work(32, special))
    last = _read_further(healed, json.loads(json.dumps(cut["progress"])))[-1]

    assert _pages_asked(again) == list(range(25, 32)), "no page read before the cut is asked again"
    assert last["original_recording_mbid"] == FIRST_RECORDING


def test_a_work_the_mirror_does_not_answer_for_is_not_stored_as_undetermined():
    client, _asked = _client(lambda _url: None)

    assert client.work_original_artist(WORK)["classification"] != "complete"
    assert client.work_original_artist("not-an-mbid")["classification"] == "invalid_request"


# The idle step (musicbrainz_cover_credits): keyed batches only, one read per release and one browse per work.
from datetime import datetime, timezone  # noqa: E402

from music_app.services.musicbrainz_cover_credits import store_cover_credits  # noqa: E402
from music_app.services.musicbrainz_cover_credits_postgres import recording_work_rows  # noqa: E402
from music_app.services.musicbrainz_release_identity import display_track_recordings  # noqa: E402

NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)
SECOND_RELEASE = "00000000-0000-4000-8000-0000000000c2"


def _release(mbid, *tracks):
    return {"id": mbid, "media": [{"position": 1, "tracks": [
        {"position": index, "title": title, "recording_id": recording, "cover_of_work": work}
        for index, (title, recording, work) in enumerate(tracks, start=1)]}]}


class Repository:
    def __init__(self, albums=(), works=(), waiting=None):
        self.albums, self.works = list(albums), list(works)
        self.waiting = len(self.albums) if waiting is None else waiting
        self.stored, self.originals = [], []

    def track_recordings_batch(self, **_kwargs):
        return {"albums": self.albums, "waiting": self.waiting, "total": getattr(self, "total", 0)}

    def store_track_recordings(self, **kwargs):
        self.stored.append(kwargs)

    def claim_work_originals(self, **_kwargs):
        return self.works

    def store_work_originals(self, *, works, observed_at):
        self.originals.extend(works)

    def reread_undetermined_works(self, **_kwargs):
        return getattr(self, "reread", None)


class Mirror:
    def __init__(self, releases=None, works=None):
        self.releases, self.works, self.asked = releases or {}, works or {}, []

    def lookup_release_recording_works(self, mbid):
        self.asked.append(("release", mbid))
        return self.releases.get(mbid, {"classification": "not_found"})

    def work_original_artist(self, mbid):
        self.asked.append(("work", mbid))
        return self.works[mbid]


def _album(key, release, *titles):
    return {"library_id": 1, "album_key": key, "release_mbid": release, "track_pairing": [],
            "tracks": [{"title": title, "disc_number": None, "track_number": number}
                       for number, title in enumerate(titles, start=1)]}


def test_a_track_takes_the_recording_its_release_pairs_it_with():
    release = _release(RELEASE, ("Steel Gate", COVER_RECORDING, WORK), ("Own Song", PLAIN_RECORDING, None))
    tracks = [{"title": "Steel Gate", "disc_number": None, "track_number": 1},
              {"title": "Something Else", "disc_number": None, "track_number": 2}]

    assert display_track_recordings(tracks, release) == [
        {"disc_number": 1, "track_number": 1, "recording_mbid": COVER_RECORDING}], "titles that differ pair nothing"
    # A reordered album's stored pairing decides, as it does for track artists.
    pairing = [{"disc_number": 1, "track_number": 2, "release_disc": 1, "release_position": 1}]
    assert display_track_recordings([tracks[1]], release, pairing=pairing) == [
        {"disc_number": 1, "track_number": 2, "recording_mbid": COVER_RECORDING}]


def test_one_pass_reads_each_release_once_and_stores_its_albums_recordings_and_covered_works():
    release = _release(RELEASE, ("Steel Gate", COVER_RECORDING, WORK), ("Own Song", PLAIN_RECORDING, None))
    repository = Repository([_album("a", RELEASE, "Steel Gate", "Own Song"), _album("b", RELEASE, "Steel Gate"),
                             _album("c", SECOND_RELEASE, "Gone")], waiting=40)
    mirror = Mirror({RELEASE: {"classification": "complete", "release": release}})

    result = store_cover_credits(repository, mirror, observed_at=NOW)

    assert mirror.asked == [("release", RELEASE), ("release", SECOND_RELEASE)]
    stored = repository.stored[0]
    assert [(row["album_key"], row["track_recordings"]) for row in stored["albums"]] == [
        ("a", [{"disc_number": 1, "track_number": 1, "recording_mbid": COVER_RECORDING},
               {"disc_number": 1, "track_number": 2, "recording_mbid": PLAIN_RECORDING}]),
        ("b", [{"disc_number": 1, "track_number": 1, "recording_mbid": COVER_RECORDING}]),
        # A release MusicBrainz no longer has: no recordings, and the album waits no more.
        ("c", []),
    ]
    assert recording_work_rows(stored["releases"]) == [
        {"recording_mbid": COVER_RECORDING, "cover_of_work_mbid": WORK},
        {"recording_mbid": PLAIN_RECORDING, "cover_of_work_mbid": None}]
    assert result["cover_credits"] == {"stored": 3, "waiting": 37}
    assert repository.originals == [], "works wait until no album does"


def test_a_release_the_mirror_does_not_answer_for_ends_the_pass_with_what_it_read():
    release = _release(RELEASE, ("Steel Gate", COVER_RECORDING, WORK))
    repository = Repository([_album("a", RELEASE, "Steel Gate"), _album("c", SECOND_RELEASE, "Gone")])
    mirror = Mirror({RELEASE: {"classification": "complete", "release": release},
                     SECOND_RELEASE: {"classification": "rate_limited"}})

    store_cover_credits(repository, mirror, observed_at=NOW)

    assert [row["album_key"] for row in repository.stored[0]["albums"]] == ["a"], "album c is asked again later"


def test_with_no_album_waiting_each_claimed_work_is_looked_up_once():
    credit = [{"name": "Ironvale", "artist_mbid": ORIGINAL_BAND, "artist_name": "Ironvale", "join_phrase": ""}]
    repository = Repository(works=[WORK, OTHER_WORK, "00000000-0000-4000-8000-0000000000d3"])
    mirror = Mirror(works={
        WORK: {"classification": "complete", "state": "found", "original_recording_mbid": PLAIN_RECORDING,
               "original_artist_credit": credit},
        OTHER_WORK: {"classification": "complete", "state": "undetermined", "original_recording_mbid": None,
                     "original_artist_credit": None},
        "00000000-0000-4000-8000-0000000000d3": {"classification": "rate_limited"},
    })

    result = store_cover_credits(repository, mirror, observed_at=NOW)

    assert [(row["work_mbid"], row["state"], row["original_artist_credit"]) for row in repository.originals] == [
        (WORK, "found", "Ironvale"), (OTHER_WORK, "undetermined", None)]
    assert result["cover_credits"] == {"works": 2}


def test_with_nothing_waiting_the_step_does_nothing():
    assert store_cover_credits(Repository(), Mirror(), observed_at=NOW) == {"processed": False, "state": "idle"}


def test_with_nothing_else_waiting_a_running_pass_makes_undetermined_works_wait_again():
    repository = Repository()
    repository.reread = {"done": 500, "total": 1391, "completed": False}

    result = store_cover_credits(repository, Mirror(), observed_at=NOW)

    assert result == {"processed": True, "state": "succeeded", "cover_credits": {"reread": 500, "total": 1391}}
    # The batch that finds no work ends the pass: the step is idle again.
    repository.reread = {"done": 1391, "total": 1391, "completed": True}
    assert store_cover_credits(repository, Mirror(), observed_at=NOW) == {"processed": False, "state": "idle"}

    # Works waiting for their band come first: the pass takes no batch beside them.
    busy = Repository(works=[WORK])
    busy.reread = {"done": 500, "total": 1391, "completed": False}
    found = {"classification": "complete", "state": "undetermined", "way": "tie",
             "original_recording_mbid": None, "original_artist_credit": None}
    assert store_cover_credits(busy, Mirror(works={WORK: found}), observed_at=NOW)["cover_credits"] == {"works": 1}
    assert [(row["state"], row["undetermined_way"]) for row in busy.originals] == [("undetermined", "tie")]


class LargeWorks(Repository):
    """Works with too many recordings for one look-up, each claimed once a pass."""
    def __init__(self, *claims):
        super().__init__()
        self.claims, self.progress, self.ended = list(claims), [], []

    def claim_work_recording_browse(self, **_kwargs):
        return self.claims.pop(0) if self.claims else None

    def store_work_recording_browse(self, **kwargs):
        self.progress.append(kwargs)

    def end_work_recording_browse(self, *, work, observed_at):
        self.ended.append(work)


class ReadingMirror(Mirror):
    reads_mirror = True

    def __init__(self, *answers):
        super().__init__()
        self.answers = list(answers)

    def work_original_artist_further(self, mbid, progress):
        self.asked.append(("further", mbid, progress))
        return self.answers.pop(0)


def test_with_nothing_else_waiting_one_large_work_is_read_some_pages_further_and_its_progress_stored(caplog):
    caplog.set_level("INFO", logger="music_app.services.musicbrainz_cover_credits")
    stored = {"page": 20, "seen": 2000, "uncovered": True, "earliest": []}
    further = {"page": 40, "seen": 4000, "uncovered": True, "earliest": []}
    repository = LargeWorks({"work_mbid": WORK, "progress": stored}, {"work_mbid": OTHER_WORK, "progress": None})
    mirror = ReadingMirror({"classification": "complete", "state": "reading", "progress": further})

    result = store_cover_credits(repository, mirror, observed_at=NOW)

    assert mirror.asked == [("further", WORK, stored)], "one work a pass, from its stored page"
    assert result == {"processed": True, "state": "succeeded", "cover_credits": {"work_pages": 40}}
    assert repository.progress == [{"work_mbid": WORK, "progress": further, "rests": False, "observed_at": NOW}]
    assert repository.ended == [] and repository.originals == []
    # The pass says how far it came and how long it took, and names no work.
    assert "is read to page 40 (4000 recordings), this pass in" in caplog.text and WORK not in caplog.text


def test_a_large_work_read_to_its_end_is_stored_with_its_band_or_with_its_reason():
    band = {"classification": "complete", "state": "found", "original_recording_mbid": PLAIN_RECORDING,
            "original_artist_credit": [{"name": "Ironvale", "artist_mbid": ORIGINAL_BAND, "artist_name": "Ironvale",
                                        "join_phrase": ""}]}
    beyond = {"classification": "complete", "state": "undetermined", "way": "too_many_recordings",
              "original_recording_mbid": None, "original_artist_credit": None}
    repository = LargeWorks({"work_mbid": WORK, "progress": None}, {"work_mbid": OTHER_WORK, "progress": None})
    mirror = ReadingMirror(band, beyond)

    assert store_cover_credits(repository, mirror, observed_at=NOW)["cover_credits"] == {"works": 1}
    assert store_cover_credits(repository, mirror, observed_at=NOW)["cover_credits"] == {"works": 1}

    assert [(row["work_mbid"], row["state"], row["original_artist_credit"], row["undetermined_way"])
            for row in repository.ended] == [(WORK, "found", "Ironvale", None),
                                            (OTHER_WORK, "undetermined", None, "too_many_recordings")]
    assert repository.progress == []


def test_a_large_work_the_mirror_cuts_short_keeps_its_pages_and_rests():
    read = {"page": 25, "seen": 2500, "uncovered": True, "earliest": []}
    repository = LargeWorks({"work_mbid": WORK, "progress": None})
    mirror = ReadingMirror({"classification": "transient_failure", "progress": read})

    assert store_cover_credits(repository, mirror, observed_at=NOW) == {"processed": False, "state": "idle"}
    assert repository.progress == [{"work_mbid": WORK, "progress": read, "rests": True, "observed_at": NOW}]
    assert repository.ended == []


def test_large_works_wait_while_the_source_is_musicbrainz_org_or_other_work_is_due():
    public = LargeWorks({"work_mbid": WORK, "progress": None})
    # Mirror, the stand-in of the other tests, names no mirror: as the client of musicbrainz.org.
    assert store_cover_credits(public, Mirror(), observed_at=NOW) == {"processed": False, "state": "idle"}
    assert len(public.claims) == 1, "nothing was claimed"

    busy = LargeWorks({"work_mbid": WORK, "progress": None})
    busy.reread = {"done": 500, "total": 1391, "completed": False}
    mirror = ReadingMirror()
    assert store_cover_credits(busy, mirror, observed_at=NOW)["cover_credits"] == {"reread": 500, "total": 1391}
    assert mirror.asked == [] and len(busy.claims) == 1


def test_album_details_names_each_covered_tracks_original_band_by_disc_and_track():
    from music_app.services.library_browse_postgres import _ALBUM_RELEASE_COLUMN, _apply_musicbrainz_track_covers

    album = {"musicbrainz_release": {"track_covers": [{"disc_number": "1", "track_number": "2",
                                                       "original_artist": "Ironvale"}]},
             "track_rows": [{"disc_number": None, "track_number": 1, "title": "Own Song"},
                            {"disc_number": None, "track_number": 2, "title": "Steel Gate"}]}

    rows = _apply_musicbrainz_track_covers(album)["track_rows"]

    assert [row.get("cover_of_artist") for row in rows] == [None, "Ironvale"]
    assert _apply_musicbrainz_track_covers({"track_rows": [{"track_number": 1}]})["track_rows"] == [{"track_number": 1}]
    # Read by key in the album's one release statement: its track recordings, their works, those works' bands.
    assert "musicbrainz_recording_covers works" in _ALBUM_RELEASE_COLUMN
    assert "works.recording_mbid = (item ->> 'recording_mbid')::uuid" in _ALBUM_RELEASE_COLUMN


def test_a_band_playing_its_own_song_is_never_shown_as_a_cover_of_itself():
    from music_app.services.album_details import _attach_album_detail_track_rows
    from music_app.services.library_browse_postgres import _apply_musicbrainz_track_covers

    def bands_shown(album_artist, *track_artists, band="Ironvale"):
        """The band after each track's title, on the rows Album Details itself makes of the album's tracks."""
        numbers = range(1, len(track_artists) + 1)
        album = _attach_album_detail_track_rows({
            "album_artist": album_artist,
            "tracks": [{"path": f"{number}.flac", "title": f"Song {number}", "artist": artist, "disc_number": 1,
                        "track_number": number} for number, artist in zip(numbers, track_artists)],
            "musicbrainz_release": {"track_covers": [
                {"disc_number": "1", "track_number": str(number), "original_artist": band} for number in numbers]},
        })
        return [row.get("cover_of_artist") for row in _apply_musicbrainz_track_covers(album)["track_rows"]]

    assert bands_shown("Ironvale", "Ironvale", "Ironvale feat. Harrow Lane", None) == [None, None, None]
    assert bands_shown("Harrow Lane", "Harrow Lane") == ["Ironvale"]
    # On a compilation each track's own artist tells.
    assert bands_shown("Various Artists", "ironvale", "Ironvale feat. Harrow Lane", "Harrow Lane") == [
        None, None, "Ironvale"]
    # Its name spelled with other accents or punctuation is the same band; a name of signs alone is read as it is.
    assert bands_shown("Iron-Vale", "Iron-Vale", band="Írónvále") == [None]
    assert bands_shown("+/-", "+/-", band="!!!") == ["!!!"]
    assert bands_shown("!!!", "!!!", band="!!!") == [None]


def test_status_reads_the_first_pass_from_this_process_and_opens_no_connection(monkeypatch):
    from music_app.services import musicbrainz_cover_credits, musicbrainz_release_identity_postgres

    def refuse(_config):
        raise AssertionError("/status opened a repository in a process that runs the pass itself")

    monkeypatch.setattr(musicbrainz_release_identity_postgres, "MusicBrainzReleaseIdentityPostgresRepository", refuse)
    monkeypatch.setattr(musicbrainz_cover_credits, "_PROGRESS", {})
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated/first-pass"}
    assert musicbrainz_cover_credits.backfill_progress(config) is None, "no batch ran yet"

    release = _release(RELEASE, ("Steel Gate", COVER_RECORDING, WORK))
    repository = Repository([_album("a", RELEASE, "Steel Gate"), _album("b", RELEASE, "Steel Gate")], waiting=40)
    repository.database_url, repository.total = config["ALBUM_HAVEN_APP_DATABASE_URL"], 60
    store_cover_credits(repository, Mirror({RELEASE: {"classification": "complete", "release": release}}),
                        observed_at=NOW)
    assert musicbrainz_cover_credits.backfill_progress(config) == {"done": 22, "total": 60}

    repository.albums = []
    store_cover_credits(repository, Mirror(), observed_at=NOW)
    assert musicbrainz_cover_credits.backfill_progress(config) is None, "a batch that finds no album ends the pass"


def test_in_worker_mode_status_reads_the_first_pass_row_until_it_ends_and_then_asks_no_more(monkeypatch):
    from music_app.services import musicbrainz_cover_credits, musicbrainz_release_identity_postgres

    answers = [None, {"done": 25, "total": 60, "completed": False}, {"done": 60, "total": 60, "completed": True}]

    class Stored:
        def __init__(self, _config):
            pass

        def cover_credit_backfill(self):
            return answers.pop(0)

    monkeypatch.setattr(musicbrainz_release_identity_postgres, "MusicBrainzReleaseIdentityPostgresRepository", Stored)
    monkeypatch.setattr(musicbrainz_cover_credits, "_BACKFILL_ENDED", set())
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated/first-pass",
              "ALBUM_HAVEN_BACKGROUND_MODE": "worker"}
    seen = [musicbrainz_cover_credits.backfill_progress(config) for _ in range(5)]
    assert seen == [None, {"done": 25, "total": 60}, None, None, None]
    assert answers == [], "each read asked once, none after the end"
