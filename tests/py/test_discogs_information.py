"""What the information surfaces say of Discogs: an album's edition, an artist's relationships, the worker's
Discogs steps (Delivery 4). Invented data; no provider, no database."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from music_app.services import discogs_artist_relationships as relationships
from music_app.services.discogs_artist_identity import named_like_artist
from music_app.services.discogs_edition_display import edition_info, edition_labels
from music_app.services.discogs_metadata import DiscogsMetadataClient
from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain

STORED = {"state": "matched", "fit": "exact", "score": 92, "reasons": [], "disc_position": None, "others": [],
          "id": 600, "title": "Tidewater", "year": "1998", "country": "UK",
          "released": "1998-03-09", "barcodes": [" 0600000000017 ", "0600000000024"],
          "formats": [{"name": "CD", "qty": 2, "descriptions": ["Album", "Reissue", "Limited Edition"], "text": "Blue"},
                      {"name": "DVD", "qty": 1}, {"name": "DVD", "qty": "1", "descriptions": ["Repress"]}],
          "labels": [{"id": 31, "name": "Quiet Label", "catno": "QL-1"}, {"id": 31, "name": "Quiet Label", "catno": "QL-2"},
                     {"id": 32, "name": "Own", "catno": "none"}],
          "credits": [{"name": "Ada North", "role": "Written-By"}, {"name": "Bo Lind", "role": "Written-By"},
                      {"name": "Ada North", "role": "Written-By"}, {"name": "Bo Lind", "role": None}]}


def test_an_edition_shows_its_formats_labels_and_credits_once_each():
    info = edition_info(json.dumps(STORED))
    # The medium and how many; nothing Discogs says of the pressing.
    assert info["release"]["formats"] == ["2 × CD", "DVD"]
    assert not {"Reissue", "Limited Edition", "Blue", "Repress", "Album"} & set(json.dumps(info).replace('"', " ").replace(",", " ").split())
    assert (info["release"]["barcode"], info["release"]["released"], info["release"]["country"]) == (
        "0600000000017", "1998-03-09", "UK")
    assert edition_labels(STORED) == [{"id": 31, "name": "Quiet Label", "catno": "QL-1"},
                                      {"id": 32, "name": "Own", "catno": None}]
    assert edition_labels({"labels": [{"id": 1, "name": "Not On Label (Vela Coast Self-released)", "catno": "none"}]}) == []
    assert info["credits"] == [{"role": "Written-By", "names": ["Ada North", "Bo Lind"], "more": 0}]


@pytest.mark.parametrize("names,shown", [
    # Discogs's number, the company word, case, accents, punctuation and a leading "The" make no second label.
    ([("Pier Records (5)", "none"), ("PIER", "PR 7"), ("The Piér Recordings Ltd.", "PR 8")], [("Pier Records", "PR 7")]),
    ([("Pier Music", "A 1"), ("Pier", "A 2")], [("Pier Music", "A 1"), ("Pier", "A 2")]),
    # A name of company words alone is still a name.
    ([("Records", "R 1"), ("Recordings", "R 2")], [("Records", "R 1"), ("Recordings", "R 2")]),
])
def test_a_label_under_slightly_different_names_is_shown_once_under_its_first(names, shown):
    labels = edition_labels({"labels": [{"id": at, "name": name, "catno": catno} for at, (name, catno) in enumerate(names, 1)]})
    assert [(label["name"], label["catno"]) for label in labels] == shown


@pytest.mark.parametrize("decision,fit,note", [
    ({"state": None}, "strong", "discogs_only"), ({"state": "unresolved"}, "exact", "discogs_only"),
    ({"state": "release_group"}, "exact", "names_edition"), ({"state": "release_group"}, "strong", None),
    ({"state": "release", "exact": False}, "exact", "fits_better"), ({"state": "release", "exact": True}, "exact", None),
    ({"state": "release", "exact": None}, "exact", None), ({"state": "release", "exact": False}, "strong", None),
    ({"state": "release", "exact": False, "source": "manual"}, "exact", None),
])
def test_how_an_edition_stands_to_the_musicbrainz_match(decision, fit, note):
    assert edition_info({**STORED, "fit": fit}, decision=decision)["note"] == note
    held = [{"key": "tracks", "agrees": False, "text": "3 of your 4 tracks are on it", "songs": {"agreeing": 3, "files": 4}}]
    assert edition_info({**STORED, "fit": "partial", "state": "partial", "reasons": held}, decision=decision)["note"] is None


RELEASE = {"id": 600, "title": "Tidewater", "year": "1998"}
REASONS = [{"key": "tracks", "agrees": True, "text": "All 9 tracks agree"},
           {"key": "missing", "agrees": False, "text": "It lists 1 track you do not have"},
           {"key": "country", "agrees": False, "text": "Released in UK"}]
LABELS = [{"id": 31, "name": "Quiet Label", "catno": "QL-1"}, {"id": 32, "name": "Own", "catno": None}]


@pytest.mark.parametrize("known,shown", [
    # A barcode or date that differs is not one MusicBrainz's release lacks.
    ({"date": "1998-03-10", "barcode": "0999999999990"}, {"barcode": None, "released": None}),
    ({}, {"barcode": "0600000000017", "released": "1998-03-09"}),
    # Only the year is known there: the day is new. Another year is a difference, not a missing fact.
    ({"date": "1998"}, {"barcode": "0600000000017", "released": "1998-03-09"}),
    ({"date": "1999"}, {"barcode": "0600000000017", "released": None}),
])
def test_a_settled_musicbrainz_release_leaves_out_its_own_date_and_barcode_and_the_other_editions(known, shown):
    stored = {**STORED, "reasons": REASONS, "others": [{"id": 601, "title": "Tidewater"}]}
    info = edition_info(stored, decision={"state": "release", "exact": True, "release": known})
    # Label, format and country always: the sheet reads the same for every album.
    assert info["release"] == {**RELEASE, "labels": LABELS, "country": "UK", "formats": ["2 × CD", "DVD"], **shown}
    assert (info["matches_on"], info["differs"], info["notes"], info["others"]) == (["Track titles"], [], [], [])


def test_an_edition_matches_only_on_what_of_the_files_was_compared():
    def said(*reasons):
        info = edition_info({**STORED, "reasons": [dict(zip(("key", "agrees", "text"), reason)) for reason in reasons]})
        return info["matches_on"], info["differs"], info["notes"]

    tracks, lengths = ("tracks", True, "All 9 tracks agree"), ("lengths", True, "Track lengths agree")
    whole = ["Track titles", "Number of tracks", "Track lengths"]
    assert said(tracks, lengths) == (whole, [], [])
    # MusicBrainz's facts about an edition: files tell none of them.
    assert said(tracks, lengths, *((key, agrees, key) for key in ("barcode", "year", "country", "format", "linked")
                                   for agrees in (True, False))) == (whole, [], [])
    assert said(tracks, ("catno", True, "in your folder name"), ("label", True, "in your folder name")) == (
        ["Track titles", "Number of tracks", "Catalogue number", "Label"], [], [])
    # The lengths alone proved the tracks; tracks are missing; karaoke copies or bonus tracks were not counted.
    assert said(tracks, ("titles", None, "Titled otherwise"), lengths) == (
        ["Number of tracks", "Track lengths"], [], ["Titled otherwise"])
    assert said(tracks, ("missing", False, "It lists 2 more"))[:2] == (["Track titles"], ["It lists 2 more"])
    assert said(tracks, ("copies", None, "1 copy is not counted")) == (["Track titles"], [], ["1 copy is not counted"])
    assert said(tracks, ("bonus", None, "1 more is a bonus track")) == (["Track titles"], [], [])
    assert said(("tracks", False, "7 of 9 are on it"), ("lengths", None, "No lengths"), ("joined", True, "Parts are one file")) == (
        [], ["7 of 9 are on it"], ["No lengths", "Parts are one file"])


def test_a_year_alone_is_no_release_date_and_an_unsettled_album_keeps_its_marks_and_editions():
    others = [{"id": 601, "title": "Tidewater"}]
    stored = {**STORED, "released": "1998", "reasons": REASONS, "others": others}
    known = {"date": "1998-03-10", "barcode": "0999999999990"}
    for state in (None, "release_group", "unresolved"):
        info = edition_info(stored, decision={"state": state, "release": known})
        assert info["release"] == {**RELEASE, "labels": LABELS, "barcode": "0600000000017", "released": None,
                                   "country": "UK", "formats": ["2 × CD", "DVD"]}
        assert (info["differs"], info["others"]) == (["It lists 1 track you do not have"], others)


def test_an_album_without_an_answer_waits_only_when_its_comparison_is_queued():
    assert edition_info(None, waits=True) == {"state": "waiting"}
    assert edition_info(None) is None
    assert edition_info({"state": "not_found"}) == {"state": "not_found", "reasons": []}
    going = [{"key": "unclear", "agrees": None, "text": "Not every release of this title was compared"}]
    assert edition_info({"state": "not_found", "reasons": going})["reasons"] == going


def _reasons(tracks, lengths, *more):
    return [{"key": "tracks", "agrees": False, "text": tracks}, {"key": "lengths", **lengths}, *more]


AGREE, UNKNOWN = {"agrees": True, "text": "Track lengths agree"}, {"agrees": None, "text": "Discogs lists no track lengths"}
MISSING = {"key": "missing", "agrees": False, "text": "It lists 1 track you do not have"}
LATER = {"key": "not_compared", "agrees": None, "text": "2 other editions are not compared yet"}


# The reasons of a closest edition, and whether its songs support it; the SQL of 0549 is held to the same.
EDITION_REASONS = [
    ([{"key": "tracks", "agrees": True, "text": "All 9 tracks agree", "songs": {"agreeing": 2, "files": 9}}], False),
    ([{"key": "tracks", "agrees": False, "text": "6 of your 9 tracks are on it", "songs": {"agreeing": 6, "files": 9}}], True),
    # Stored before the counts were: read from what the reasons say.
    (_reasons("6 of your 9 tracks are on it", AGREE), True), (_reasons("5 of your 9 tracks are on it", AGREE), False),
    (_reasons("All 9 tracks agree", {"agrees": False, "text": "Lengths agree on 3 of 9 tracks"}), False),
    (_reasons("All 9 tracks agree", {"agrees": False, "text": "Lengths agree on 6 of 9 tracks"}), True),
    (_reasons("All 9 tracks agree", UNKNOWN), True), (_reasons("All 9 tracks agree", UNKNOWN, MISSING), False),
    (_reasons("8 of your 9 tracks are on it", UNKNOWN), False), (_reasons("Its track agrees", AGREE), True), ([], False),
    (_reasons("1 of your 1 track are on it", AGREE), True), (_reasons("Something else", AGREE), False),
    (_reasons("All 9 tracks agree", UNKNOWN, {"key": "order", "agrees": False, "text": "Its tracks are in another order"}), False),
]


@pytest.mark.parametrize("reasons,shown", EDITION_REASONS)
def test_the_closest_edition_is_shown_only_when_its_songs_support_it(reasons, shown):
    info = edition_info({**STORED, "fit": "partial", "state": "partial", "reasons": [*reasons, LATER]})
    assert ("release" in info) is shown
    if not shown:
        assert info == {"state": "not_found", "reasons": [LATER]}


def test_the_other_editions_that_only_partly_fit_need_their_songs_too():
    others = [{"id": 601, "fit": "strong"}, {"id": 602, "fit": "partial"},
              {"id": 603, "fit": "partial", "songs": {"agreeing": 3, "files": 9}},
              {"id": 604, "fit": "partial", "songs": {"agreeing": 6, "files": 9}}]
    assert [other["id"] for other in edition_info({**STORED, "others": others})["others"]] == [601, 604]


def test_long_credits_are_cut_and_counted():
    many = [{"name": f"Player {number}", "role": f"Role {number % 30}"} for number in range(900)]
    info = edition_info({**STORED, "credits": many})
    assert (len(info["credits"]), info["credits_more"]) == (20, 10)
    assert (len(info["credits"][0]["names"]), info["credits"][0]["more"]) == (12, 18)


def test_a_discogs_artist_lists_members_and_bands_with_their_state():
    payload = {"name": "Vela Coast (2)", "members": [
        {"id": 5, "name": "Ada North", "active": True}, {"id": 6, "name": "Bo Lind (3)", "active": False},
        {"id": 7, "name": "Cy Moor"}, {"name": "No id"}], "groups": [{"id": 8, "name": "The Tides", "active": False}]}
    artist = DiscogsMetadataClient(lambda path, params: payload).artist(42)["artist"]
    assert artist["members"] == [{"id": 5, "name": "Ada North", "active": True},
                                 {"id": 6, "name": "Bo Lind", "active": False}, {"id": 7, "name": "Cy Moor", "active": None}]
    assert artist["groups"] == [{"id": 8, "name": "The Tides", "active": False}]


class Connection:
    def __init__(self, *answers):
        self.answers, self.statements = list(answers), []

    def __enter__(self):
        return self

    def __exit__(self, *_details):
        return False

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        rows = self.answers.pop(0) if self.answers else []

        class Result:
            fetchone = staticmethod(lambda: rows[0] if rows else None)
            fetchall = staticmethod(lambda: rows)
        return Result()


def related(kind, artist_id, name, active=None, local=()):
    return {"kind": kind, "discogs_artist_id": artist_id, "name": name, "active": active, "local_artist_ids": list(local)}


ROW = {"local_artist_id": 3, "discogs_artist_id": 42, "source": "album_matches", "certainty_tier": "cautious",
       "name": "Vela Coast", "real_name": None, "name_variations": ["Vela-Coast"], "aliases": [],
       "relationships_read_at": None,
       "related": [related("member", 5, "Ada North", True, [9]), related("member", 6, "Bo Lind", False),
                   related("group", 8, "The Tides"), related("alias", 11, "Coast")]}


def test_the_relationship_service_answers_by_local_artist_with_one_statement():
    connection = Connection([ROW])
    found = relationships.load_discogs_artist_relationships(connection, library_id=1, local_artist_ids=[3, 3, 4])
    assert len(connection.statements) == 1 and connection.statements[0][1]["local_artist_ids"] == [3, 4]
    artist = found[3]
    assert set(found) == {3} and (artist["certain"], artist["complete"]) == (False, False)
    assert artist["members"] == [
        {"discogs_artist_id": 5, "name": "Ada North", "active": True, "local_artist_ids": [9]},
        {"discogs_artist_id": 6, "name": "Bo Lind", "active": False, "local_artist_ids": []}]
    assert [item["name"] for item in artist["groups"] + artist["aliases"]] == ["The Tides", "Coast"]
    assert relationships.load_discogs_artist_relationships(connection, library_id=1, local_artist_ids=[]) == {}
    assert len(connection.statements) == 1, "no artist, no statement"


def test_the_artist_panel_parts_former_members_and_leaves_empty_lists_out():
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}
    connection = Connection([{"library_id": 1, "id": 3}], [ROW])
    panel = relationships.read_artist_panel(config, "Vela Coast", connect=lambda _url: connection)
    assert panel["lists"] == [
        {"kind": "members", "names": ["Ada North"], "more": 0}, {"kind": "former_members", "names": ["Bo Lind"], "more": 0},
        {"kind": "groups", "names": ["The Tides"], "more": 0}, {"kind": "aliases", "names": ["Coast"], "more": 0},
        {"kind": "name_variations", "names": ["Vela-Coast"], "more": 0}]
    assert relationships.read_artist_panel(config, "Nobody", connect=lambda _url: Connection([])) is None


def test_storing_relationships_leaves_the_artist_itself_out_and_keeps_a_bounded_list():
    connection = Connection()
    members = [{"id": 42, "name": "Vela Coast", "active": True}] + [
        {"id": 100 + number, "name": f"Player {number}", "active": None} for number in range(900)]
    relationships.store_discogs_relationships(connection, {"id": 42, "members": members, "groups": []},
                                              datetime(2026, 12, 22, tzinfo=timezone.utc))
    [(_sql, params)] = connection.statements
    assert 42 not in params["related"] and len(params["related"]) == relationships.RELATIONSHIPS_KEPT - 1


def test_of_several_credited_artists_the_one_named_like_the_local_one_is_it():
    credited = [{"id": 12, "name": "Vela Coast", "albums": 3}, {"id": 13, "name": "Guest", "albums": 1}]
    assert named_like_artist(credited, "Vela Coast") == 12
    assert named_like_artist(credited, "Somebody") is None
    assert named_like_artist([credited[0], {"id": 14, "name": "Vela Coast", "albums": 3}], "Vela Coast") is None
    assert named_like_artist([{**credited[0], "albums": 1}, {**credited[1], "albums": 4}], "Vela Coast") is None


class Step:
    def __init__(self, result=None):
        self.result, self.calls, self.queued = result, 0, []

    def process_next(self, *, worker_id):
        self.calls += 1
        return self.result or {"processed": False, "state": "idle"}

    def queue_artist(self, artist_id, **_options):
        self.queued.append(("artist", artist_id))

    def queue_album(self, album_id, **_options):
        self.queued.append(("album", album_id))


def chain(albums=None, **steps):
    idle = Step()
    idle.match_from_album_credits = lambda **_options: False
    return MusicBrainzEnrichmentChain(idle, albums or Step(), **steps)


def test_the_edition_check_runs_last_and_names_the_artist_when_it_found_something():
    series, identity = Step({"processed": True, "state": "succeeded"}), Step()
    editions = Step({"processed": True, "state": "succeeded", "found": 2, "local_artist_id": 3})
    chain(series_processor=series, discogs_editions_processor=editions).process_next(worker_id="w")
    assert editions.calls == 0
    chain(discogs_identity_processor=identity, discogs_editions_processor=editions).process_next(worker_id="w")
    assert editions.calls == 1 and identity.queued == [("artist", 3)]


def test_decided_albums_are_compared_by_artist_or_alone_without_one():
    for decided, queued in (({"local_artist_id": 3}, ("artist", 3)), ({"local_album_id": 7}, ("album", 7))):
        editions = Step()
        chain(Step({"processed": True, "state": "succeeded", **decided}),
              discogs_editions_processor=editions).process_next(worker_id="w")
        assert editions.queued == [queued]


def test_a_discogs_limit_never_makes_musicbrainz_wait():
    limited = {"processed": True, "state": "retry_wait", "classification": "rate_limited", "found": 1,
               "local_artist_id": 3}
    resting = [False]

    class Limited(Step):
        def process_next(self, *, worker_id):
            resting[0] = True
            return super().process_next(worker_id=worker_id)

    editions, series, identity = Limited(limited), Step(), Step()
    worker = chain(series_processor=series, discogs_identity_processor=identity, discogs_editions_processor=editions,
                   discogs_rests=lambda: resting[0])
    assert worker.process_next(worker_id="w")["classification"] == "discogs_rate_limited"
    assert identity.queued == [("artist", 3)], "albums found before the limit still name the artist"
    assert worker.process_next(worker_id="w")["processed"] is False
    assert (editions.calls, series.calls) == (1, 2), "Discogs is left alone, the other steps go on"
    musicbrainz_limited = chain(discogs_editions_processor=Step(limited))
    assert musicbrainz_limited.process_next(worker_id="w")["classification"] == "rate_limited"
