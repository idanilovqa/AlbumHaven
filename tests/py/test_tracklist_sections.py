"""Tracklist sub-sections (MusicBrainz Delivery 2, S8): one test per rule, with negatives.

One local disc of 13 tracks, of which tracks 9-13 sit under a Discogs heading. Providers are
replayed from a hand-built fixture; nothing calls MusicBrainz or Discogs.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from music_app.services import musicbrainz_release_identity as release_identity
from music_app.services.discogs_metadata import DiscogsMetadataClient, duration_ms
from music_app.services.library_browse_postgres import _apply_disc_names, _apply_edition_section, _apply_track_sections, _leftover_placement
from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_discogs_fallback import resolve_with_discogs
from music_app.services.musicbrainz_release_identity import MusicBrainzAlbumReleaseProcessor
from music_app.services.tracklist_sections import (
    discogs_sections,
    local_discs,
    musicbrainz_disc_names,
    section_retry_at,
    wants_discogs_sections,
)
from tests.py.musicbrainz_test_mirror import OK

FIXTURE = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "musicbrainz"
                      / "delivery-2-discogs-release-990181.json").read_text(encoding="utf-8"))
VELMORA_TITLE = "Harbour of the Night's Ember / Where Pale Lanterns Sleep"
MB_RELEASE = "7d1f4c2e-0b8a-4f53-9c51-6c3d2a6e6631"
SECTION = "Where Pale Lanterns Sleep"
NOW = datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc)
VELMORA_SECTIONS = [{"disc_number": 1, "track_number": number, "section": SECTION} for number in range(9, 14)]


def _tracks(count: int, *, disc: int = 1, prefix: str = "Track") -> list[dict[str, object]]:
    return [{"title": f"{prefix} {number}", "duration_seconds": 200, "disc_number": disc, "track_number": number}
            for number in range(1, count + 1)]


def _discogs_release_payload() -> dict[str, object]:
    return FIXTURE["discogs"]["/releases/990181"]


def _discogs(calls: list[str] | None = None, *, fail: bool = False,
             searches: list[dict[str, object]] | None = None) -> DiscogsMetadataClient:
    """Replays the fixture; a search answers the recorded entry whose parameters it sends."""
    def get_json(path, params):
        if calls is not None:
            calls.append(path if path != "/database/search" else
                         f"search {params.get('barcode') or (params.get('artist'), params.get('release_title'))}")
        if fail:
            return None
        if path == "/database/search":
            sent = {key: value for key, value in params.items() if key != "per_page"}
            entries = FIXTURE["discogs_searches"] if searches is None else searches
            return {"results": next((entry["results"] for entry in entries if entry["params"] == sent), [])}
        return FIXTURE["discogs"].get(path)
    return DiscogsMetadataClient(get_json)


def _musicbrainz(calls: list[str]) -> MusicBrainzClient:
    def get_json(url, _user_agent):
        parsed = urlparse(url)
        path = parsed.path.removeprefix("/ws/2") + (f"?{parsed.query}" if parsed.query else "")
        calls.append(path)
        payload = FIXTURE["musicbrainz"].get(path)
        return (payload, OK) if payload else (None, {"status": "network", "http_status": 404})
    return MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)


def _medium(count: int, *, title: str | None = None, position: int = 1) -> dict[str, object]:
    return {"position": position, "title": title, "track_count": count,
            "tracks": [{"position": number, "title": f"Track {number}"} for number in range(1, count + 1)]}


# Discogs headings ------------------------------------------------------------------------

def test_a_discogs_release_names_each_tracks_heading_and_headings_are_not_tracks():
    release = _discogs().release(990181)["release"]
    assert len(release["tracks"]) == 13
    assert [track["section"] for track in release["tracks"]] == [None] * 8 + [SECTION] * 5


def test_velmora_tracks_9_to_13_sit_under_the_discogs_heading():
    tracks = _discogs().release(990181)["release"]["tracks"]
    assert discogs_sections(local_discs(_tracks(13)), tracks) == VELMORA_SECTIONS


def _opening_sections(name: str, count: int) -> list[dict[str, object]]:
    return [{"disc_number": 1, "track_number": number, "section": name} for number in range(1, count + 1)]


def test_the_heading_a_disc_opens_with_is_a_section_when_another_follows():
    """A disc of "Act One" (tracks 1-7) and "Act Two" (8-12) showed only Act Two;
    the first heading was taken for the disc's name. Only a heading over the whole disc is."""
    tracks = [{"disc": 1, "section": "Harbour of the Night's Ember"}] * 8 + [{"disc": 1, "section": SECTION}] * 5
    assert discogs_sections(local_discs(_tracks(13)), tracks) == (
        _opening_sections("Harbour of the Night's Ember", 8) + VELMORA_SECTIONS)
    assert discogs_sections(local_discs(_tracks(13)), [{"disc": 1, "section": "Whole Album"}] * 13) == []


def test_a_heading_that_names_a_cd_is_never_a_section():
    tracks = [{"disc": 1, "section": None}] * 8 + [{"disc": 1, "section": "CD 2: Where Pale Lanterns Sleep"}] * 5
    assert discogs_sections(local_discs(_tracks(13)), tracks) == []


def test_alien_style_cd_names_on_a_real_multi_disc_release_stay_discs():
    # Two local discs; Discogs heads each disc with its CD name, MusicBrainz titles each medium.
    local = local_discs(_tracks(10, disc=1) + _tracks(8, disc=2, prefix="Live"))
    discogs = ([{"disc": 1, "section": "CD 1: Alien"}] * 10 + [{"disc": 2, "section": "CD 2: Alien Live"}] * 8)
    assert discogs_sections(local, discogs) == []
    release = {"media": [_medium(10, title="Alien"), _medium(8, title="Alien Live", position=2)]}
    assert musicbrainz_disc_names(release) == [{"position": 1, "name": "Alien"}, {"position": 2, "name": "Alien Live"}]


def test_tracks_that_differ_from_the_release_get_no_sections():
    tracks = _discogs().release(990181)["release"]["tracks"]
    assert discogs_sections(local_discs(_tracks(12)), tracks) == []


# MusicBrainz medium titles ---------------------------------------------------------------

def test_medium_titles_of_a_multi_medium_release_are_its_disc_names_the_first_included():
    # "CD: Verse" and "CD: Chorus" are CD names, never sub-sections, whatever the local discs.
    release = {"media": [_medium(13, title="Verse"), _medium(10, title="Chorus", position=2)]}
    assert musicbrainz_disc_names(release) == [{"position": 1, "name": "Verse"}, {"position": 2, "name": "Chorus"}]
    assert musicbrainz_disc_names({"media": [_medium(7, title="Act One"), _medium(5, position=2)]}) == [
        {"position": 1, "name": "Act One"}]


def test_a_single_medium_or_a_bare_cd_number_names_no_disc():
    assert musicbrainz_disc_names({"media": [_medium(13, title="Verse")]}) == []
    assert musicbrainz_disc_names({"media": [_medium(8, title="CD 1"), _medium(5, title="Disc 2", position=2)]}) == []
    assert musicbrainz_disc_names(None) == []


# When Discogs is asked ------------------------------------------------------------------

def test_a_slash_title_asks_discogs_unless_musicbrainz_names_its_media():
    assert wants_discogs_sections(VELMORA_TITLE, {"media": [_medium(13)]})
    assert not wants_discogs_sections(VELMORA_TITLE, {"media": [_medium(13, title="Harbour")]})
    assert not wants_discogs_sections("Harbour of the Night's Ember", {"media": [_medium(13)]})
    # "AC/DC" style slashes without spaces are names, not two albums.
    assert not wants_discogs_sections("Live/Dead", {"media": [_medium(13)]})


def _velmora_tracks() -> list[dict[str, object]]:
    """A library's files: one disc, tracks 1-13 at the release's lengths, local spellings with curly apostrophes."""
    songs = [item for item in _discogs_release_payload()["tracklist"] if item["type_"] == "track"]
    return [{"title": song["title"].replace("'", "’"), "duration_seconds": duration_ms(song["duration"]) / 1000,
             "disc_number": 1, "track_number": number} for number, song in enumerate(songs, start=1)]


class _Repository:
    def __init__(self, title: str, tracks: list[dict[str, object]]):
        self.title = title
        self.tracks = tracks
        self.recorded = None

    def claim_due_job(self, **_kwargs):
        return {"id": 1, "attempt_count": 0}

    def enqueue(self, **_kwargs):
        return 0

    def load_context(self, **_kwargs):
        return [{"artist_mbid": "b5c6e1ad-4f5a-4b1a-9a1e-0123456789ab", "local_name": "Velmora",
                 "albums": [{"id": 5, "title": self.title, "tracks": self.tracks}]}]

    def record(self, *, outcomes, **_kwargs):
        self.recorded = outcomes

    def finish(self, **_kwargs):
        pass

    def unsized_series(self, **_kwargs):
        return []


def _process(monkeypatch, *, title=VELMORA_TITLE, media=None, discogs=None, release_mbid=MB_RELEASE,
             barcode=None, tracks=None, result_of=None):
    release = {"id": release_mbid, "barcode": barcode, "media": media or [_medium(13)]}
    monkeypatch.setattr(release_identity, "resolve_album_releases", lambda context, client: {
        "classification": "complete", "release_groups": {}, "releases": {release_mbid: release},
        "albums": [{"local_album_id": 5, "local_title": title, "state": "release", "release_mbid": release_mbid,
                    "track_sections": []}]})
    repository, mb_calls = _Repository(title, tracks or _tracks(13)), []
    MusicBrainzAlbumReleaseProcessor(repository=repository, client=_musicbrainz(mb_calls), discogs=discogs,
                                     now=lambda: NOW).process_next(worker_id="w")
    album = repository.recorded[0]["albums"][0]
    if result_of is not None:
        result_of.update(album)
    return album["track_sections"], mb_calls


def test_velmora_resolves_end_to_end_through_the_musicbrainz_discogs_link(monkeypatch):
    discogs_calls = []
    sections, mb_calls = _process(monkeypatch, discogs=_discogs(discogs_calls))
    assert sections == VELMORA_SECTIONS
    assert mb_calls == [f"/release/{MB_RELEASE}?inc=url-rels&fmt=json"]
    assert discogs_calls == ["/releases/990181"]


# The matched release has one untitled medium and no Discogs link.
SANDBOX_RELEASE = "5a1e0c3d-7b2f-4e6a-9c41-00000990a1b2"
CURLY_TITLE = VELMORA_TITLE.replace("'", "’")


def _search(monkeypatch, *, barcode="0000009901816", searches=None):
    calls = []
    sections, mb_calls = _process(monkeypatch, title=CURLY_TITLE, release_mbid=SANDBOX_RELEASE, barcode=barcode,
                                  tracks=_velmora_tracks(), discogs=_discogs(calls, searches=searches))
    assert mb_calls == [f"/release/{SANDBOX_RELEASE}?inc=url-rels&fmt=json"]  # the link is asked first
    return sections, calls


def test_without_a_musicbrainz_link_the_barcode_search_finds_the_certain_release(monkeypatch):
    sections, calls = _search(monkeypatch)
    assert sections == VELMORA_SECTIONS
    assert calls == ["search 0000009901816", "/releases/990181"]


def test_without_a_barcode_answer_the_artist_and_title_search_finds_it(monkeypatch):
    # The 1995 eight-track album is listed first and rejected on its tracks.
    sections, calls = _search(monkeypatch, barcode=None)
    assert sections == VELMORA_SECTIONS
    assert calls == ["search ('Velmora', \"Harbour of the Night's Ember / Where Pale Lanterns Sleep\")",
                     "/releases/1995001", "/releases/990181"]


def test_a_search_that_finds_only_another_release_stores_no_sections(monkeypatch):
    only_1995 = [{"params": entry["params"], "results": [{"id": 1995001, "title": "Harbour Of The Night's Ember"}]}
                 for entry in FIXTURE["discogs_searches"]]
    sections, calls = _search(monkeypatch, searches=only_1995)
    assert sections == []
    assert calls.count("/releases/1995001") == 2 and "/releases/990181" not in calls


def test_the_curly_apostrophe_title_is_searched_and_agrees_as_a_straight_one(monkeypatch):
    # Covered end to end above (CURLY_TITLE and curly track titles); the sent title is straight.
    _sections, calls = _search(monkeypatch, barcode=None)
    assert "’" not in calls[0] and "Night's" in calls[0]


def test_musicbrainz_medium_names_or_a_plain_title_never_ask_discogs(monkeypatch):
    discogs_calls = []
    named = [_medium(13, title="Harbour of the Night's Ember")]
    assert _process(monkeypatch, media=named, discogs=_discogs(discogs_calls)) == ([], [])
    assert _process(monkeypatch, title="Harbour of the Night's Ember", discogs=_discogs(discogs_calls)) == ([], [])
    assert discogs_calls == []


def test_without_a_discogs_key_or_answer_the_album_has_no_sections(monkeypatch):
    assert _process(monkeypatch, discogs=None) == ([], [])
    assert _process(monkeypatch, discogs=_discogs(fail=True))[0] == []


# The Discogs fallback -------------------------------------------------------------------

class _NoMusicBrainz:
    def search_releases_by_barcode(self, _barcode):
        return {"classification": "complete", "releases": []}

    def search_artists(self, _name):
        return {"classification": "complete", "candidates": []}


def test_a_discogs_fallback_album_keeps_the_releases_headings():
    payload = _discogs_release_payload()

    def get_json(path, _params):
        if path == "/database/search":
            return {"results": [{"id": 990523, "title": "Velmora"}]}
        if path == "/artists/990523/releases":
            return {"pagination": {"pages": 1}, "releases": [
                {"id": 990181, "type": "release", "title": payload["title"], "year": 2002, "role": "Main"}]}
        if path == "/artists/990523":
            return {"name": "Velmora", "namevariations": [], "aliases": []}
        return FIXTURE["discogs"][path]

    outcome = resolve_with_discogs(
        {"local_name": "Velmora", "albums": [{"id": 5, "title": VELMORA_TITLE, "year": 2002,
                                               "tracks": _velmora_tracks()}]},
        discogs=DiscogsMetadataClient(get_json), musicbrainz=_NoMusicBrainz())
    assert outcome["albums"][0]["track_sections"] == VELMORA_SECTIONS


# Album details ---------------------------------------------------------------------------

def test_album_details_name_the_heading_on_each_track_row_only():
    album = {"track_rows": [{"disc_number": 1, "track_number": number} for number in (8, 9, 13)]}
    rows = _apply_track_sections(album, VELMORA_SECTIONS)["track_rows"]
    assert [row.get("section") for row in rows] == [None, SECTION, SECTION]
    assert _apply_track_sections({"track_rows": [{"track_number": 9}]}, [])["track_rows"] == [{"track_number": 9}]


def _edition_album(sections=(), discs=(None,) * 4, **album):
    rows = [{"disc_number": disc, "track_number": number} for number, disc in enumerate(discs, start=1)]
    for row, section in zip(rows, sections):
        row.update({"section": section} if section else {})
    return {"name": "Quiet Harbour", "edition": "Deluxe Edition", "track_rows": rows, **album}


def _edition_headings(album, own, release="edition-mbid"):
    shown = _apply_edition_section(album, {"edition_own_tracks": own, "state": "release", "release_mbid": release})
    return ([(row.get("section"), row.get("edition_release_mbid")) for row in shown["track_rows"]],
            shown["edition_on_tracks"])


def test_an_editions_own_songs_after_the_main_ones_stand_under_its_name_and_link():
    bonus = ("Deluxe Edition bonus tracks", "edition-mbid")
    assert _edition_headings(_edition_album(), [[1, 3], [1, 4]]) == ([(None, None)] * 2 + [bonus] * 2, True)
    # The edition a corrected title lost is the shown one, and a bare heading gets the edition's name.
    named = ("2011 Remaster bonus tracks", "edition-mbid")
    assert _edition_headings(_edition_album((None, None, "Bonus Tracks", "Bonus Tracks:"), display_edition="2011 Remaster"),
                             "[[1, 3], [1, 4]]") == ([(None, None)] * 2 + [named] * 2, True)
    # Untagged songs beside a tagged disc 1 are disc 0, never disc 1.
    assert _edition_headings(_edition_album(discs=(1, 1, None, None)), [[0, 3], [0, 4]])[0] == [(None, None)] * 2 + [bonus] * 2


def test_an_edition_only_discogs_knows_links_its_release_there():
    shown = _apply_edition_section(_edition_album((None, None, None, "Bonus EP")), {
        "edition_own_tracks": [[1, 3], [1, 4]], "state": "release_group", "release_mbid": None, "discogs_release_id": 600})
    assert [(row.get("section"), row.get("edition_discogs_release_id")) for row in shown["track_rows"]] == [
        (None, None)] * 2 + [("Deluxe Edition bonus tracks", 600), ("Bonus EP", 600)]
    assert not any("edition_release_mbid" in row for row in shown["track_rows"]) and shown["edition_on_tracks"]


def test_a_heading_that_names_the_songs_stays_and_the_header_keeps_the_edition():
    assert _edition_headings(_edition_album((None, None, "Bonus EP", "Bonus EP")), [[1, 3], [1, 4]]) == (
        [(None, None)] * 2 + [("Bonus EP", "edition-mbid")] * 2, False)
    # One heading over main songs too stays one heading.
    assert _edition_headings(_edition_album((None, "Side B", "Side B", "Side B")), [[1, 3], [1, 4]]) == (
        [(None, None)] + [("Side B", None)] * 3, False)


def test_the_header_keeps_the_edition_where_its_own_songs_are_not_known_for_certain():
    plain = ([(None, None)] * 4, False)
    assert _edition_headings(_edition_album(), None) == plain
    assert _edition_headings(_edition_album(edition=""), [[1, 3]]) == plain
    assert _edition_headings(_edition_album(), [[1, 3], [1, 9]]) == plain  # A song renumbered since.
    twice = _edition_album()
    twice["track_rows"][3]["track_number"] = 3
    assert _edition_headings(twice, [[1, 3]]) == plain
    assert _edition_headings(twice, [[1, 3], [1, 4]]) == plain


def test_album_details_ignore_stored_sections_on_a_disc_that_repeats_a_track_number():
    """Regression: sections stored before the repeated-number rule (12 album songs and a
    5-song live CD, none disc-tagged) put the live CD's title over album songs 8-12. A disc that
    repeats a track number is two discs, so its stored by-position sections are ignored on read."""
    album_songs = [{"disc_number": None, "track_number": number, "title": f"Song {number}"} for number in range(1, 13)]
    live_songs = [{"disc_number": None, "track_number": number, "title": f"Live {number}"} for number in range(1, 6)]
    stale = [{"disc_number": 1, "track_number": number, "section": "Live at Kestova Hall"} for number in range(8, 13)]
    rows = _apply_track_sections({"track_rows": album_songs + live_songs}, stale)["track_rows"]
    assert [row.get("section") for row in rows] == [None] * 17
    # The negative: only that disc. A clean tagged disc beside it keeps its sections.
    clean = [{"disc_number": 1, "track_number": number} for number in range(1, 14)]
    doubled = [{"disc_number": 2, "track_number": number} for number in (1, 2, 1, 2)]
    rows = _apply_track_sections({"track_rows": clean + doubled},
                                 VELMORA_SECTIONS + [{"disc_number": 2, "track_number": 2, "section": "Stale"}])["track_rows"]
    assert [row.get("section") for row in rows] == [None] * 8 + [SECTION] * 5 + [None] * 4


VERSE_CHORUS = [{"position": 1, "name": "Verse"}, {"position": 2, "name": "Chorus"}]


def test_a_flat_album_of_a_two_disc_release_names_each_row_by_its_paired_release_disc():
    # "CD: Verse" 1-13 and "CD: Chorus" 1-12 in one untagged folder of 25 tracks.
    rows = [{"disc_number": None, "track_number": number} for number in range(1, 26)]
    pairing = [{"disc_number": 1, "track_number": number, "release_disc": 1 if number <= 13 else 2,
                "release_position": number if number <= 13 else number - 13} for number in range(1, 26)]
    shown = _apply_disc_names({"track_rows": rows}, VERSE_CHORUS, pairing, [13, 12])["track_rows"]
    assert [(row["release_disc"], row["disc_name"]) for row in shown] == [(1, "Verse")] * 13 + [(2, "Chorus")] * 12


def test_without_a_stored_pairing_a_flat_album_of_the_same_length_is_split_by_medium_size():
    rows = [{"disc_number": None, "track_number": number} for number in range(1, 13)]
    shown = _apply_disc_names({"track_rows": rows}, [{"position": 1, "name": "Act One"},
                                                     {"position": 2, "name": "Act Two"}], [], [7, 5])["track_rows"]
    assert [row["disc_name"] for row in shown] == ["Act One"] * 7 + ["Act Two"] * 5
    # The negative: another length is not split by guess.
    rows = [{"disc_number": None, "track_number": number} for number in range(1, 12)]
    assert all("disc_name" not in row for row in _apply_disc_names(
        {"track_rows": rows}, VERSE_CHORUS, [], [7, 5])["track_rows"])


def test_a_tagged_multi_disc_album_names_each_disc_by_its_number():
    rows = [{"disc_number": disc, "track_number": number} for disc in (1, 2) for number in (1, 2)]
    shown = _apply_disc_names({"track_rows": rows}, VERSE_CHORUS, [], [2, 2])["track_rows"]
    assert [row["disc_name"] for row in shown] == ["Verse", "Verse", "Chorus", "Chorus"]
    assert _apply_disc_names({"track_rows": rows}, [], [], [2, 2])["track_rows"] == rows
    # A song set placed apart (LOCAL EXTRAS, another edition's disc) keeps its own heading.
    extra = {"disc_number": 2, "track_number": 3, "section": "LOCAL EXTRAS", "local_extra": True}
    edition = {"disc_number": 2, "track_number": 4, "edition_disc": {"number": 3, "title": "Live"}}
    shown = _apply_disc_names({"track_rows": [dict(extra), dict(edition)] + rows}, VERSE_CHORUS, [], [2, 2])
    assert "disc_name" not in shown["track_rows"][0] and "disc_name" not in shown["track_rows"][1]


# Discogs unavailable: hourly retries ----------------------------------

FAILED = datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc)


def test_retries_are_hourly_for_a_day_then_daily_and_stop_after_a_week():
    assert section_retry_at(FAILED, FAILED) == FAILED + timedelta(hours=1)
    assert section_retry_at(FAILED, FAILED + timedelta(hours=23)) == FAILED + timedelta(hours=24)
    assert section_retry_at(FAILED, FAILED + timedelta(hours=24)) == FAILED + timedelta(hours=48)
    assert section_retry_at(FAILED, FAILED + timedelta(days=6)) == FAILED + timedelta(days=7)
    assert section_retry_at(FAILED, FAILED + timedelta(days=7)) is None


def test_a_discogs_outage_marks_a_slash_album_for_retry(monkeypatch):
    album = {}
    assert _process(monkeypatch, discogs=_discogs(fail=True), result_of=album)[0] == []
    assert album["discogs_sections_unavailable"] is True


def test_a_missing_release_or_a_definitive_miss_is_never_retried(monkeypatch):
    # The link leads to a release Discogs no longer has (404).
    gone = DiscogsMetadataClient(lambda path, params: {"__not_found__": True})
    album = {}
    _process(monkeypatch, discogs=gone, result_of=album)
    assert not album.get("discogs_sections_unavailable")
    # No link and no certain match: a definitive miss.
    only_1995 = [{"params": entry["params"], "results": [{"id": 1995001, "title": "Harbour Of The Night's Ember"}]}
                 for entry in FIXTURE["discogs_searches"]]
    album = {}
    _process(monkeypatch, title=CURLY_TITLE, release_mbid=SANDBOX_RELEASE, barcode="0000009901816",
             tracks=_velmora_tracks(), discogs=_discogs(searches=only_1995), result_of=album)
    assert not album.get("discogs_sections_unavailable")


class _RetryRepository(_Repository):
    def __init__(self, first_failed_at):
        super().__init__(CURLY_TITLE, _velmora_tracks())
        self.first_failed_at = first_failed_at
        self.stored = []

    def claim_due_job(self, **_kwargs):
        return None

    def claim_section_retry(self, *, now):
        return {"library_id": 1, "album_key": "velmora", "local_album_id": 5, "title": CURLY_TITLE,
                "local_name": "Velmora", "release_mbid": SANDBOX_RELEASE, "barcode": "0000009901816",
                "media": [_medium(13)], "tracks": _velmora_tracks(), "first_failed_at": self.first_failed_at}

    def store_section_retry(self, **kwargs):
        self.stored.append(kwargs)


def _retry(first_failed_at, now, discogs):
    repository = _RetryRepository(first_failed_at)
    result = MusicBrainzAlbumReleaseProcessor(repository=repository, client=_musicbrainz([]), discogs=discogs,
                                              now=lambda: now).process_next(worker_id="w")
    return result, repository.stored


def test_a_due_retry_after_a_5xx_stores_the_headings_once_discogs_answers():
    result, stored = _retry(FAILED, FAILED + timedelta(hours=1), _discogs())
    assert result["state"] == "succeeded"
    assert stored == [{"row": stored[0]["row"], "track_sections": VELMORA_SECTIONS, "retry_at": None,
                       "observed_at": FAILED + timedelta(hours=1)}]


def test_a_due_retry_that_fails_again_backs_off_and_stops_after_a_week():
    _result, stored = _retry(FAILED, FAILED + timedelta(hours=2), _discogs(fail=True))
    assert (stored[0]["track_sections"], stored[0]["retry_at"]) == (None, FAILED + timedelta(hours=3))
    _result, stored = _retry(FAILED, FAILED + timedelta(days=2), _discogs(fail=True))
    assert stored[0]["retry_at"] == FAILED + timedelta(days=3)
    _result, stored = _retry(FAILED, FAILED + timedelta(days=7), _discogs(fail=True))
    assert (stored[0]["track_sections"], stored[0]["retry_at"]) == (None, None)


def test_a_retry_that_ends_in_a_definitive_miss_stops_retrying():
    only_1995 = [{"params": entry["params"], "results": [{"id": 1995001, "title": "Harbour Of The Night's Ember"}]}
                 for entry in FIXTURE["discogs_searches"]]
    _result, stored = _retry(FAILED, FAILED + timedelta(hours=1), _discogs(searches=only_1995))
    assert (stored[0]["track_sections"], stored[0]["retry_at"]) == ([], None)


def test_local_extras_rows_are_named_and_marked_by_file():
    album = {"track_rows": [{"path": "a/1", "track_number": 1}, {"path": "b/1", "track_number": 1}]}
    rows = _apply_track_sections(album, [{"path": "b/1", "section": "LOCAL EXTRAS", "local_extra": True},
                                         {"disc_number": 1, "track_number": 1, "section": "Bonus EP"}])["track_rows"]
    # The position heading never lands on an extra; the table moves the marked rows last.
    assert [(row["path"], row.get("section"), row.get("local_extra")) for row in rows] == [
        ("a/1", "Bonus EP", None), ("b/1", "LOCAL EXTRAS", True)]


def test_an_edition_disc_row_is_marked_with_its_disc_and_gets_no_position_heading():
    album = {"track_rows": [{"path": "live/1", "track_number": 1}]}
    rows = _apply_track_sections(album, [{"path": "live/1", "edition_disc": {"number": 2, "title": "Live"}},
                                         {"disc_number": 1, "track_number": 1, "section": "Bonus EP"}])["track_rows"]
    assert rows == [{"path": "live/1", "track_number": 1, "edition_disc": {"number": 2, "title": "Live"}}]


def test_a_set_of_another_release_is_named_by_that_release_and_marked_by_file():
    album = {"track_rows": [{"path": "single/1", "track_number": 1}]}
    rows = _apply_track_sections(album, [{"path": "single/1", "section": "Breathe • Single", "release_set": True}])
    assert rows["track_rows"] == [{"path": "single/1", "track_number": 1, "section": "Breathe • Single",
                                   "release_set": True}]


def test_the_songs_to_match_leave_out_disc_images_beside_their_split_tracks_and_pregap_tracks():
    # One folder: two whole-disc images (CUE sources) and the songs split from them, untagged,
    # each disc numbered from 1 again after a one-second hidden pregap track.
    from music_app.services.tracklist_sections import matchable_tracks

    images = [{"id": 1, "title": "Album CD1", "duration_seconds": 900.0, "disc_number": 1, "image": True},
              {"id": 2, "title": "Album CD2", "duration_seconds": 700.0, "disc_number": 2, "image": True}]
    split = [{"id": 10 + index, "title": title, "duration_seconds": seconds, "disc_number": None, "track_number": number}
             for index, (title, seconds, number) in enumerate([
                 ("Hidden Track One Audio", 0.44, 0), ("Overture", 300.0, 1), ("Waltz", 600.0, 2),
                 ("Hidden Track One Audio", 0.43, 0), ("Scene", 400.0, 1), ("Finale", 300.0, 2)])]
    songs = matchable_tracks(images + split)
    assert [(track["title"], track["disc_number"], track["track_number"]) for track in songs] == [
        ("Overture", 1, 1), ("Waltz", 1, 2), ("Scene", 2, 1), ("Finale", 2, 2)]
    # Images alone are the album's only copy; tagged tracks keep their own numbers.
    assert matchable_tracks(images) == images
    tagged = [{"id": 5, "title": "A", "duration_seconds": 200.0, "disc_number": 1, "track_number": 1},
              {"id": 6, "title": "B", "duration_seconds": 200.0, "disc_number": 2, "track_number": 1}]
    assert matchable_tracks(tagged) == tagged


def test_a_pairing_over_renumbered_discs_names_each_file_by_its_own_tag_place():
    # Matching numbers the untagged CUE discs 1 and 2; the stored pairing names the files as their
    # tags do (untagged: disc 1), so two files sharing a place propose no move.
    from music_app.services.musicbrainz_track_order import track_order_proposals
    from music_app.services.tracklist_sections import matchable_tracks, tag_places

    tracks = matchable_tracks([
        {"id": 1, "title": "Album CD1", "duration_seconds": 900.0, "disc_number": None, "track_number": None, "image": True},
        {"id": 2, "title": "Overture", "duration_seconds": 300.0, "disc_number": None, "track_number": 1},
        {"id": 3, "title": "Waltz", "duration_seconds": 600.0, "disc_number": None, "track_number": 2},
        {"id": 4, "title": "Scene", "duration_seconds": 400.0, "disc_number": None, "track_number": 1}])
    edition = {"track_pairing": [
        {"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 2},
        {"disc_number": 1, "track_number": 2, "release_disc": 1, "release_position": 1},
        {"disc_number": 2, "track_number": 1, "release_disc": 2, "release_position": 1}],
        "unpaired_release_positions": [{"release_disc": 2, "release_position": 2, "disc_number": 2, "track_number": 1}]}
    tag_places(tracks, {"edition": edition})
    assert [(item["disc_number"], item["track_number"]) for item in edition["track_pairing"]] == [(1, 1), (1, 2), (1, 1)]
    assert edition["unpaired_release_positions"][0]["disc_number"] == 1
    assert track_order_proposals(edition["track_pairing"], one_disc=False) == []
    tagged = [{"id": 5, "title": "A", "duration_seconds": 200.0, "disc_number": 1, "track_number": 1}]
    untouched = {"track_pairing": [{"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 1}]}
    tag_places(matchable_tracks(tagged), {"edition": untouched})
    assert untouched["track_pairing"][0]["disc_number"] == 1


def test_a_set_on_another_edition_is_a_bonus_from_that_edition_linking_it():
    edition = "00000000-0000-4000-8000-0000000000c4"
    placed = _leftover_placement({"path": "a/12", "outcome": "other_edition", "release_mbid": edition})
    assert placed == {"path": "a/12", "section": "BONUS FROM ANOTHER EDITION", "release_set": True,
                      "edition_release_mbid": edition}
    album = {"track_rows": [{"path": "a/12", "track_number": 12}]}
    assert _apply_track_sections(album, [placed])["track_rows"] == [
        {"path": "a/12", "track_number": 12, "section": "BONUS FROM ANOTHER EDITION", "release_set": True,
         "edition_release_mbid": edition}]


def test_a_set_on_the_albums_discogs_release_is_an_extra_headed_by_that_release_and_linking_it():
    placed = _leftover_placement({"path": "a/13", "outcome": "other_release", "discogs_release_id": 900006,
                                  "discogs_title": "Live at Lantern Hall"})
    assert placed == {"path": "a/13", "section": "EXTRA - Discogs (Live at Lantern Hall)", "release_set": True,
                      "edition_discogs_release_id": 900006}
    album = {"track_rows": [{"path": "a/13", "track_number": 13}]}
    assert _apply_track_sections(album, [placed])["track_rows"] == [
        {"path": "a/13", "track_number": 13, "section": "EXTRA - Discogs (Live at Lantern Hall)", "release_set": True,
         "edition_discogs_release_id": 900006}]
    # A release no longer stored keeps the heading without its title.
    untitled = _leftover_placement({"path": "a/14", "outcome": "other_release", "discogs_release_id": 900006,
                                    "discogs_title": None})
    assert untitled["section"] == "EXTRA - Discogs"
