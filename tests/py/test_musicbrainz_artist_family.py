"""First-level Artist Family rules, the page reader and the read-time cards (Delivery 7). Every name is invented."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from music_app.services import artist_family_cards as cards
from music_app.services.musicbrainz_artist_family import (
    MAX_RELATIONSHIPS,
    ArtistFamilyProcessor,
    family_members,
    is_group,
    own_bands,
    read_family_page,
)

NOW = datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc)


def mbid(number: int) -> str:
    return f"00000000-0000-4000-8000-{number:012d}"


def relation(number, kind="member of band", *, forward=False, begin=None, end=None, ended=False, attributes=()):
    return {"related_mbid": mbid(number), "type": kind, "forward": forward, "begin_date": begin, "end_date": end,
            "ended": ended, "attributes": list(attributes)}


def page(*relationships, kind="Group", begin=None, end=None, ended=False):
    return {"mbid": mbid(1), "artist_kind": kind, "begin_date": begin, "end_date": end, "ended": ended,
            "relationships": list(relationships)}


def members(*relationships, **band):
    return {member["mbid"][-1]: member for member in family_members(page(*relationships, **band))}


def test_an_active_band_keeps_its_original_and_current_members_only():
    found = members(
        relation(2, begin="1980", end="1990", ended=True),
        relation(3, begin="1995-03"),
        relation(4, begin="1985", end="1988", ended=True),
        relation(5, begin="1986", end="1987", ended=True, attributes=["original"]),
        begin="1980-05")
    assert {key: member["roles"] for key, member in found.items()} == {
        "2": ["first_lineup"], "3": ["current"], "5": ["original"]}
    assert not any(member["uncertain"] for member in found.values())


def test_a_dissolved_bands_final_line_up_is_who_its_dates_put_there():
    found = members(
        relation(2, begin="1962-08", end="1970", ended=True),
        relation(3, begin="1961", end="1962", ended=True),
        relation(4, begin="1960", end="1970-04", ended=True),
        begin="1960", end="1970", ended=True)
    assert {key: member["roles"] for key, member in found.items()} == {
        "2": ["final_lineup"], "4": ["first_lineup", "final_lineup"]}


def test_ended_alone_proves_nothing_and_missing_dates_are_said():
    found = members(relation(2, ended=True), relation(3, begin="1985", ended=True), begin="1980")
    assert found["2"] == {"mbid": mbid(2), "roles": [], "uncertain": True, "instruments": [],
                          "spans": [{"begin": None, "end": None, "ended": True}]}
    assert "3" not in found, "a later start in a band that goes on is neither original nor final"
    dissolved = members(relation(2, begin="1985", ended=True), begin="1980", end="1999", ended=True)
    assert dissolved["2"]["uncertain"], "they may have been there at the end"
    unknown_band = members(relation(2, begin="1985", end="1990", ended=True))
    assert unknown_band["2"]["uncertain"], "without the band's own start nobody is proved a later member"


@pytest.mark.parametrize("attribute", ["additional", "guest", "Session"])
def test_guest_and_session_members_are_not_family(attribute):
    assert members(relation(2, attributes=[attribute, "guitar"]), begin="1980") == {}
    assert own_bands(page(relation(2, forward=True, attributes=[attribute]), kind="Person")) == []


def test_several_stints_of_one_member_are_one_card():
    found = members(relation(2, begin="1980", end="1985", ended=True), relation(2, begin="1999"), begin="1980")
    assert found["2"]["roles"] == ["first_lineup", "current"]
    assert [span["begin"] for span in found["2"]["spans"]] == ["1980", "1999"]


def test_founders_and_the_parts_of_a_collaboration_are_members():
    found = members(relation(2, "founder"), relation(3, "collaboration"))
    assert {key: member["roles"] for key, member in found.items()} == {"2": ["founder"], "3": ["collaborator"]}


def test_a_persons_bands_projects_and_other_names():
    bands = own_bands(page(
        relation(2, forward=True, begin="1980", end="1989", ended=True), relation(3, forward=True, begin="1994"),
        relation(3, "founder", forward=True), relation(4, "collaboration", forward=True),
        relation(5, "is person"), relation(6, "founder", forward=True), relation(7), kind="Person"))
    assert [(band["mbid"][-1], band["role"], band["founder"], band["former"]) for band in bands] == [
        ("2", "band", False, True), ("3", "band", True, False), ("4", "project", False, False),
        ("5", "own_name", False, False), ("6", "founded", True, False)]


def test_a_band_is_what_musicbrainz_says_or_what_has_members():
    assert is_group(page()) and not is_group(page(relation(2), kind="Person"))
    assert is_group(page(relation(2), kind="Other")) and is_group(page(relation(2), kind=None)) and not is_group(page(relation(2, forward=True), kind=None))


# --- The page reader --------------------------------------------------------------------------------------------------

class Client:
    base_url, user_agent = "https://mb.test/ws/2", "test"

    def __init__(self, payload, status=None):
        self.payload, self.status, self.urls = payload, status, []

    def get_json(self, url, _agent):
        self.urls.append(url)
        return self.payload, {"http_status": self.status}


def wire(number, kind, direction, name="Other", **facts):
    return {"target-type": "artist", "type": kind, "direction": direction,
            "artist": {"id": mbid(number), "name": name, "type": "Person"}, **facts}


@pytest.mark.parametrize("country, native", [("US", None), (None, None), ("SE", None), ("KR", "벨나르")])
def test_a_name_in_another_script_is_kept_only_in_a_language_of_the_artists_country(country, native):
    client = Client({"id": mbid(1), "name": "Velnar", "type": "Group", "country": country, "relations": [],
                     "aliases": [{"name": "벨나르", "primary": True, "locale": "ko"}]})
    page = read_family_page(client, mbid(1))["page"]
    assert (page["name"], page["native_name"]) == ("Velnar", native)


def test_one_request_reads_the_page_and_keeps_only_family_relationships():
    client = Client({
        "id": mbid(1), "name": "Velnar", "type": "Group", "country": "RU", "disambiguation": "folk band",
        "aliases": [{"name": "Вельнар", "primary": True, "locale": "ru"}],
        "life-span": {"begin": "1980", "end": "????", "ended": True},
        "relations": [
            wire(2, "member of band", "backward", "Ada Birk", begin="1980", end="", ended=True,
                 attributes=["original", "bass"]),
            wire(3, "instrumental supporting musician", "backward"), wire(4, "tribute", "backward"),
            wire(5, "artist rename", "forward"), wire(1, "collaboration", "backward"),
            {"target-type": "artist", "type": "founder", "direction": "backward", "artist": {"id": "bad"}},
            {"type": "wikipedia", "url": {"resource": "https://sv.wikipedia.org/wiki/Velnar"}},
            {"type": "wikidata", "url": {"resource": "https://www.wikidata.org/wiki/Q42"}},
            {"type": "discogs", "url": {"resource": "https://www.discogs.com/artist/77"}}]})
    found = read_family_page(client, mbid(1))
    assert len(client.urls) == 1 and "artist-rels" in client.urls[0] and "url-rels" in client.urls[0]
    result = found["page"]
    assert (result["name"], result["native_name"], result["country_code"]) == ("Velnar", "Вельнар", "RU")
    assert (result["begin_date"], result["end_date"], result["ended"]) == ("1980", None, True)
    assert (result["wikipedia_urls"], result["wikidata_item"], result["discogs_artist_id"]) == (
        ["https://sv.wikipedia.org/wiki/Velnar"], "Q42", 77)
    assert [(item["related"]["name"], item["type"], item["forward"], item["end_date"], item["attributes"])
            for item in result["relationships"]] == [("Ada Birk", "member of band", False, None, ["original", "bass"])]
    assert result["complete"]


def test_a_merged_artist_answers_as_the_one_it_was_merged_into_and_a_long_page_is_incomplete():
    found = read_family_page(Client({"id": mbid(9), "name": "Velnar", "relations": [
        wire(100 + number, "member of band", "backward") for number in range(MAX_RELATIONSHIPS + 1)]}), mbid(1))
    assert (found["requested"], found["page"]["mbid"]) == (mbid(1), mbid(9))
    assert len(found["page"]["relationships"]) == MAX_RELATIONSHIPS and not found["page"]["complete"]


class Repository:
    def __init__(self):
        self.calls = []

    def claim_due(self, *, now):
        return mbid(1)

    def __getattr__(self, name):
        return lambda **values: self.calls.append((name, values))


def test_a_page_that_cannot_be_stored_rests_and_unwanted_artists_do_not_end_the_step():
    class Broken(Repository):
        def store_page(self, **_values):
            raise ValueError("no")

    repository = Broken()
    reader = ArtistFamilyProcessor(repository=repository, musicbrainz=Client({"id": mbid(1), "name": "Velnar"}),
                                   now=lambda: NOW)
    with pytest.raises(ValueError):
        reader.process_next(worker_id="lane")
    assert [name for name, _values in repository.calls] == ["store_failure"]

    repository.claim_due = lambda *, now: ""
    assert reader.process_next(worker_id="lane")["processed"], "more may be due behind those taken off the list"


@pytest.mark.parametrize("payload,status,stored,processed,classification", [
    ({"id": mbid(1), "name": "Velnar"}, 200, "store_page", True, None),
    (None, 404, "store_missing", True, None),
    (None, 503, "store_failure", False, "provider_unavailable"),
    (None, 429, "store_failure", True, "rate_limited"),
])
def test_the_reader_stores_an_answer_and_rests_on_an_outage(payload, status, stored, processed, classification):
    repository = Repository()
    result = ArtistFamilyProcessor(repository=repository, musicbrainz=Client(payload, status), now=lambda: NOW) \
        .process_next(worker_id="lane")
    assert [name for name, _values in repository.calls] == [stored]
    assert (result["processed"], result.get("classification")) == (processed, classification)


def test_the_worker_reads_families_then_biographies_after_all_older_steps_but_before_the_long_track_backlog():
    from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain

    calls = []

    class Step:
        def __init__(self, name):
            self.name = name

        def process_next(self, *, worker_id):
            calls.append(self.name)
            return {"processed": False}

        def process_asked(self, **_options):
            return None

    MusicBrainzEnrichmentChain(
        Step("artists"), Step("albums"), series_processor=Step("series"), track_identity_processor=Step("tracks"),
        family_processor=Step("family"), biography_processor=Step("biography"),
        discogs_rests=lambda: True).process_next(worker_id="w")
    assert calls == ["artists", "albums", "series", "family", "biography", "tracks"]


def test_family_links_are_kept_before_the_backlog_and_a_failure_stops_nothing_else():
    from music_app.services.musicbrainz_artist_family_postgres import ArtistFamilyLinks
    from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain

    calls = []

    class Step:
        def __init__(self, name, processed):
            self.name, self.processed = name, processed

        def process_next(self, *, worker_id):
            calls.append(self.name)
            return {"processed": self.processed, "state": "succeeded" if self.processed else "idle"}

    def chain(links):
        return MusicBrainzEnrichmentChain(Step("artists", True), Step("albums", False), family_links=links)

    assert chain(Step("links", True)).process_next(worker_id="w")["processed"] and calls == ["links"]
    down = ArtistFamilyLinks({}, connect=lambda _url: (_ for _ in ()).throw(RuntimeError("down")))
    assert down.process_next(worker_id="w") == {"processed": False, "state": "idle"}
    chain(down).process_next(worker_id="w")
    assert calls == ["links", "artists"]


def test_an_artist_whose_links_fail_goes_to_the_end_of_the_queue():
    from music_app.services import musicbrainz_artist_family_postgres as postgres

    statements = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_error):
            return False

        def transaction(self):
            return self

        def execute(self, sql, params=None):
            statements.append((sql, params))
            if sql == postgres._CLAIM_LINKS:
                return type("Rows", (), {"fetchone": lambda _self: {"library_id": 1, "local_artist_id": 7}})()
            if sql != postgres._MOVE_TO_THE_END:
                raise RuntimeError("bad facts")

    step = postgres.ArtistFamilyLinks({}, connect=lambda _url: Connection())
    assert step.process_next(worker_id="w") == {"processed": False, "state": "idle"}
    assert statements[-1] == (postgres._MOVE_TO_THE_END, {"library_id": 1, "local_artist_id": 7})


# --- Cards ------------------------------------------------------------------------------------------------------------

def test_reasons_name_the_role_and_the_years_and_missing_dates_are_listed():
    member = {"roles": ["original"], "spans": [{"begin": "1980-02", "end": "1989", "ended": True},
                                               {"begin": "1995", "end": None, "ended": False}]}
    assert cards._member_reason(member) == "Original member, 1980–1989, since 1995"
    assert cards._member_reason({"roles": [], "spans": [{"begin": None, "end": None, "ended": True}]}) == "Member"
    assert cards._missing([{"begin": None, "end": None, "ended": True}]) == ["start date unknown", "end date unknown"]
    assert cards._missing([{"begin": "1980", "end": None, "ended": False}]) == []
    band = {"role": "band", "founder": True, "former": True, "spans": [{"begin": "1980", "end": None, "ended": True}]}
    assert cards._band_reason(band) == "founder, former member, from 1980"


def test_a_relation_names_what_the_member_plays_in_the_band():
    since, closed, open_end = ({"begin": "2004", "end": None, "ended": False}, {"begin": "2010", "end": "2013", "ended": True},
                               {"begin": None, "end": None, "ended": True})
    band = {"role": "band", "founder": False, "former": False, "spans": [since]}
    assert cards._band_reason({**band, "instruments": ["drums"]}) == "drums, since 2004"
    assert cards._band_reason({**band, "instruments": ["bass guitar", "backing vocals"]}) == \
        "bass guitar, backing vocals, since 2004"
    assert cards._band_reason({**band, "instruments": []}) == "member, since 2004"
    former = {**band, "former": True}
    assert cards._band_reason({**former, "instruments": ["bass"], "spans": [closed]}) == "bass, 2010–2013", \
        "closed years say that they left"
    assert cards._band_reason({**former, "instruments": ["bass"], "spans": [open_end]}) == "bass, former member"
    assert cards._band_reason({**former, "instruments": [], "spans": [closed]}) == "former member, 2010–2013"
    assert cards._band_reason({**band, "founder": True, "instruments": ["drums"]}) == "founder, drums, since 2004"
    assert cards._member_reason({"roles": ["original"], "instruments": ["lead vocals"], "spans": [closed]}) == \
        "Original member, lead vocals, 2010–2013"
    assert cards._member_reason({"roles": [], "instruments": ["drums"], "spans": [since]}) == "Drums, since 2004"
    # The attributes that say something else of a membership are no instrument, and only two are named.
    found = own_bands(page(relation(2, forward=True, begin="2004", attributes=[
        "original", "drums (drum set)", "founder", "drums", "percussion", "backing vocals"]), kind="Person"))
    assert found[0]["instruments"] == ["drums", "percussion"] and found[0]["founder"]
    assert members(relation(2, begin="1980", attributes=["original", "lead vocals"]), begin="1980")["2"]["instruments"] == [
        "lead vocals"]


def test_the_payload_names_only_the_gallerys_own_filters_and_none_when_it_could_not_be_read():
    family = {"cards": [{"name": "Ada Birk", "local_names": ["ADA BIRK", "Ada B."], "in_library": True},
                        {"name": "Bo Falk", "local_names": [], "in_library": False}], "pending": False, "cut": False}
    payload = cards.artist_family_payload(family, "Velnar", ["Ada Birk"],
                                          lambda name: {"ADA BIRK": "Ada Birk"}.get(name, name))
    assert payload["artist"] == "Velnar"
    assert [card["artists"] for card in payload["cards"]] == [["Ada Birk"], []]
    assert "local_names" not in payload["cards"][0]
    assert cards.artist_family_payload(None, "Velnar", [], str) is None

def test_a_bands_albums_follow_the_members_own_lineups_and_its_card_says_so(monkeypatch):
    family = cards._Family()
    person, band, by_hand = mbid(1), mbid(2), mbid(3)
    stint = {"mbid": band, "role": "band", "founder": False, "former": False,
             "spans": [{"begin": None, "end": None, "ended": False}]}
    family._add_band(stint, member=person)
    family._add_band({**stint, "mbid": by_hand}, member=person)
    # A project or another name claims no place in a lineup.
    family._add_band({**stint, "mbid": mbid(4), "role": "project", "spans": []}, member=person)
    family._cards[band]["local_artist_ids"] = [7]
    family._cards[by_hand]["local_artist_ids"] = [8]
    family._cards[by_hand]["local_names"] = ["Handmade"]
    family.add_manual(["Handmade"])
    assert family._cards[by_hand]["reasons"][-1] == cards._BY_HAND
    asked = []

    def stored(_connection, *, library_id, pairs):
        asked.append((library_id, pairs))
        return [{"artist_id": 7, "album_key": "early", "state": "on"},
                {"artist_id": 7, "album_key": "later", "state": "not_on"},
                {"artist_id": 7, "album_key": "undated", "state": "unknown"}]

    monkeypatch.setattr(cards, "_album_presence", stored)
    assert family.album_lineups(None, 1) == {"early": "on", "later": "not_on", "undated": "unknown"}
    # A band linked by hand as well keeps all its albums.
    assert asked == [(1, [(7, person)])]
    card = family._cards[band]
    assert (card["albums_on"], card["albums_total"]) == (2, 3), "an album nobody can tell of counts as theirs"
    assert not [reason for reason in card["reasons"] if "albums" in reason]
    # A band's page: two members of it are in one other band, and that band's albums are asked for both of them.
    shared = cards._Family()
    shared._add_band(stint, member=mbid(6), of="Ada Birk")
    shared._add_band(stint, member=mbid(5), of="Bo Falk")
    shared._cards[band]["local_artist_ids"] = [7]
    del asked[:]
    assert shared.album_lineups(None, 1) == {"early": "on", "later": "not_on", "undated": "unknown"}
    assert asked == [(1, [(7, mbid(5)), (7, mbid(6))])] and shared._cards[band]["albums_total"] == 3
    assert not [note for note in card["missing"] if "lineup" in note], "an album whose lineup is not known says nothing"
    payload = cards.artist_family_payload({"cards": [], "pending": False, "cut": False, "album_lineups": {"a": "on"}},
                                          "Ada Birk", [], str)
    assert "album_lineups" not in payload


def test_family_albums_a_member_is_not_on_are_left_out_and_unknown_ones_stay(monkeypatch):
    from music_app.services import library_browse_postgres as browse

    payloads = [{"key": key, "album_ref": key, "name": key} for key in ("early", "later", "undated", "unjudged")]
    monkeypatch.setattr(browse, "_root_album_browse_album_payloads", lambda *_args, **_kwargs: payloads)
    seen = []

    def groups(albums, *_args, album_serializer, **_kwargs):
        seen.extend(album_serializer(album) for album in albums)
        return []

    monkeypatch.setattr(browse, "_membership_build_artist_membership_groups", groups)
    browse._selected_artist_family_groups_from_preview_rows(
        ["Tidewater"], [object()], alias_to_canonical={}, canonical_to_aliases={},
        album_lineups={"early": "on", "later": "not_on", "undated": "unknown"})
    assert [album["key"] for album in seen] == ["early", "undated", "unjudged"]


# --- A person the library has no artist of -----------------------------------------------------------------------------

def _stored_person(monkeypatch, *, read, own=(), named_by_bands=()):
    """Bo Falk, known only as a member of bands: his stored page, and what the bands' pages say of him."""
    person, asked = mbid(3), []
    stored_page = {"mbid": person, "name": "Bo Falk", "native_name": None, "artist_kind": "Person", "begin_date": None,
                   "end_date": None, "ended": False, "complete": read, "read": read, "relationships": list(own)}
    monkeypatch.setattr(cards, "find_gallery_artist", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(cards, "find_person", lambda _connection, name: asked.append(("person", name)) or {
        "library_id": 1, "local_artist_id": None, "state": "matched", "mbid": person, "person": True})
    monkeypatch.setattr(cards, "_pages", lambda _connection, mbids: {person: stored_page} if person in mbids else {})
    monkeypatch.setattr(cards, "_named_by_bands",
                        lambda _connection, asked_mbid: asked.append(("bands", asked_mbid)) or list(named_by_bands))
    monkeypatch.setattr(cards, "_facts", lambda _connection, _library_id, mbids: {key: {
        "name": f"Band {key[-1]}", "native_name": None, "disambiguation": None, "discogs_artist_id": None,
        "local_names": [f"Band {key[-1]}"] if key[-1] in "12" else [],
        "local_artist_ids": [int(key[-1])] if key[-1] in "12" else [], "filed_names": [], "filed_ids": [],
        "has_albums": False, "unidentified_namesake": False} for key in mbids})
    monkeypatch.setattr(cards, "_split_labels", lambda *_args: [])
    monkeypatch.setattr(cards, "_all", lambda *_args: [])
    monkeypatch.setattr(cards, "load_discogs_artist_relationships",
                        lambda *_args, **_kwargs: pytest.fail("a person without a local artist has no Discogs identity"))
    monkeypatch.setattr(cards, "_album_presence", lambda _connection, *, library_id, pairs: asked.append(
        ("albums", sorted(pairs))) or [{"artist_id": 1, "album_key": "with", "state": "on"},
                                       {"artist_id": 1, "album_key": "without", "state": "not_on"}])
    return person, asked


def test_a_person_the_library_has_no_artist_of_has_a_page_of_their_bands_albums(monkeypatch):
    person, asked = _stored_person(monkeypatch, read=True, own=[
        relation(1, forward=True, begin="1999"), relation(2, forward=True, begin="1990", end="1995", ended=True),
        relation(4, forward=True)])
    family = cards.load_artist_family(None, "Bo Falk")
    assert [(card["name"], card["reasons"], card["in_library"]) for card in family["cards"]] == [
        ("Band 1", ["Member, since 1999"], True),
        ("Band 4", ["Member"], False), ("Band 2", ["Former member, 1990–1995"], True)]
    assert family["album_lineups"] == {"with": "on", "without": "not_on"} and not family["pending"]
    assert [(card["albums_on"], card["albums_total"]) for card in family["cards"]] == [(1, 2), (None, None), (None, None)]
    assert asked == [("person", "Bo Falk"), ("albums", [(1, person), (2, person)])], \
        "his own page was read: the bands' pages are not asked"


def test_a_person_whose_own_page_nobody_read_is_known_through_the_bands_that_name_them(monkeypatch):
    # Nobody reads the page of a member who is neither original nor current: the band's page still names them.
    person, asked = _stored_person(monkeypatch, read=False, named_by_bands=[
        relation(1, forward=True, begin="1985", end="1987", ended=True)])
    family = cards.load_artist_family(None, "Bo Falk")
    assert [(card["name"], card["reasons"][0]) for card in family["cards"]] == [("Band 1", "Former member, 1985–1987")]
    assert not family["pending"], "what the library's bands say is all there is to show"
    assert ("bands", person) in asked


def _facts_of(**changed):
    return {"name": "Old Harbour", "native_name": None, "disambiguation": None, "discogs_artist_id": None,
            "local_names": [], "local_artist_ids": [], "filed_names": [], "filed_ids": [], "has_albums": False,
            "unidentified_namesake": False, **changed}


@pytest.mark.parametrize("facts, names, in_library", [
    (_facts_of(), [], False),
    (_facts_of(filed_names=["Dahl/Eder"], filed_ids=[7], has_albums=True), ["Dahl/Eder"], True),
    # The name is another act's too: the band is in the library, and none of the name's albums is shown as its own.
    (_facts_of(has_albums=True), [], True)])
def test_a_band_filed_under_another_name_is_in_the_library(facts, names, in_library):
    family = cards._Family()
    family._card(mbid(2), "band")
    family.describe({mbid(2): facts})
    assert family.linked_artists() == {}, "a name it is only filed under gets no stored link"
    card = family.result(own_names=("Velnar",))["cards"][0]
    assert (card["name"], card["local_names"], card["in_library"]) == ("Old Harbour", names, in_library)
    assert not {"filed_ids", "has_albums", "local_artist_ids"} & set(card)


@pytest.mark.parametrize("kind", ["collaboration", "member of band", "founder"])
def test_a_project_a_band_has_an_equal_part_in_is_its_family_with_every_album_and_a_guest_part_is_not(monkeypatch, kind):
    monkeypatch.setattr(cards, "_pages", lambda *_args: {})
    family = cards._Family()
    seed = page(relation(4, kind, forward=True), relation(5, kind, forward=True, attributes=["guest"]))
    family.add_musicbrainz(None, {**seed, "complete": True})
    assert list(family._cards) == [mbid(4)] and family._cards[mbid(4)]["section"] == "band"
    # The band is no person of a lineup: no album of the project is left out.
    family._cards[mbid(4)]["local_artist_ids"] = [7]
    monkeypatch.setattr(cards, "_album_presence", lambda _connection, *, library_id, pairs: pairs)
    assert family.album_lineups(None, 1) == {}


def test_a_duo_is_the_family_of_both_and_a_guest_on_it_of_neither():
    duo = page(relation(2, "collaboration"), relation(3, "collaboration"), relation(4, "collaboration", attributes=["guest"]))
    assert [member["mbid"] for member in family_members(duo)] == [mbid(2), mbid(3)]
    for own, expected in ((relation(9, "collaboration", forward=True), ["project"]),
                          (relation(9, "collaboration", forward=True, attributes=["guest"]), [])):
        assert [band["role"] for band in own_bands(page(own, kind="Person"))] == expected


def test_a_member_without_an_artist_of_their_own_says_when_their_albums_can_be_opened(monkeypatch):
    family = cards._Family()
    with_albums, without, local, band = mbid(2), mbid(3), mbid(4), mbid(5)
    for key in (with_albums, without, local):
        family._card(key, "member")
    family._card(band, "band")
    family._cards[local]["local_artist_ids"] = [9]
    asked = []
    monkeypatch.setattr(cards, "_people_on_albums",
                        lambda _connection, library_id, people: asked.append((library_id, people)) or [with_albums])
    family.add_album_pages(None, 1)
    assert asked == [(1, [with_albums, without])], "only members the library has no artist of are asked about"
    assert [key for key, card in family._cards.items() if card["albums_page"]] == [with_albums]
    # Without such a member nothing is read.
    quiet = cards._Family()
    quiet._card(band, "band")
    monkeypatch.setattr(cards, "_people_on_albums", lambda *_args: pytest.fail("nobody to ask about"))
    quiet.add_album_pages(None, 1)


def _discogs_item(number, name, *, active=True, local=()):
    return {"discogs_artist_id": number, "name": name, "active": active, "local_artist_ids": list(local)}


def _bands_on_discogs(monkeypatch, *rows):
    """What the stored Discogs pages say: (person, id, name, active) each. Returns whom the family asks about."""
    asked = []
    monkeypatch.setattr(cards, "load_bands_of_people", lambda _connection, *, library_id, people: asked.append(
        list(people)) or [{"person": person, **_discogs_item(number, name, active=active)}
                          for person, number, name, active in rows if person in people])
    return asked


def test_discogs_does_not_add_a_band_musicbrainz_names_under_another_spelling_or_an_older_name(monkeypatch):
    """MusicBrainz names "The Harbour Band" (in the library also as "Old Harbour"): Discogs' pages of the same band
    under its own spelling and its older name are no new artists. Nor is the band named after the artist."""
    family = cards._Family()
    named = mbid(2)
    family._card(named, "band")
    facts = {named: {"name": "The Harbour Band", "native_name": None, "discogs_artist_id": 21,
                     "local_names": ["The Harbour Band", "Old Harbour"], "local_artist_ids": [5], "filed_ids": []}}
    discogs = {"certain": True, "discogs_artist_id": 20, "name": "Bo Falk", "members": [], "groups": [],
               "aliases": [_discogs_item(26, "Night Falk", active=None)]}
    seed = {"artist_kind": "Person", "relationships": []}
    asked = _bands_on_discogs(monkeypatch, (20, 22, "Harbour Band (2)", False), (20, 23, "Old Harbour", True),
                              (20, 25, "Bo Falk (3)", True), (20, 24, "Harbour Lights", True), (20, 27, "Lowtide", False))
    known = cards._Known.of(facts.values(), seed, discogs)
    family.add_discogs(discogs, known, seed)
    family.add_discogs_bands(None, 1, discogs, known, seed)
    assert asked == [[20]] and family.discogs_people == [], "the artist's own page is read with its identity"
    assert [(card["name"], card["reasons"], card["former"]) for card in family._cards.values()
            if card["source"] == "discogs"] == [
        ("Night Falk", ["Also performs as"], False), ("Harbour Lights", ["Current member"], False),
        ("Lowtide", ["Former member"], True)]


def _band_with_members(monkeypatch, *guest_of):
    """Velnar (Discogs 77) with Ada (81) and Bo (82); MusicBrainz's page of Bo names ``guest_of`` as well."""
    velnar = page(relation(2, begin="1980"), relation(3, begin="1980"), begin="1980")
    seed = {**velnar, "name": "Velnar", "native_name": None, "discogs_artist_id": 77, "complete": True, "read": True}
    member = {"native_name": None, "read": True, "complete": True, "artist_kind": "Person"}
    pages = {mbid(2): {**member, "name": "Ada Birk", "discogs_artist_id": 81, "relationships": []},
             mbid(3): {**member, "name": "Bo Falk", "discogs_artist_id": 82, "relationships": list(guest_of)}}
    monkeypatch.setattr(cards, "_pages", lambda _connection, asked: {key: pages[key] for key in asked})
    family = cards._Family()
    family.add_musicbrainz(None, seed)
    facts = {key: {"name": pages[key]["name"], "native_name": None, "discogs_artist_id": pages[key]["discogs_artist_id"],
                   "local_names": [], "local_artist_ids": [], "filed_ids": []} for key in pages}
    return family, seed, cards._Known.of(facts.values(), seed, None)


def test_a_band_on_a_members_discogs_page_is_family_and_names_every_member_that_connects_it(monkeypatch):
    family, seed, known = _band_with_members(monkeypatch)
    asked = _bands_on_discogs(
        monkeypatch, (81, 77, "Velnar", True), (81, 90, "Harbour Lights", False), (81, 91, "Birk & Falk", None),
        (82, 90, "Harbour Lights", True), (82, 92, "Velnar (4)", True))
    family.add_discogs_bands(None, 1, None, known, seed)
    assert asked == [[81, 82]] == [family.discogs_people]
    found = [card for card in family._cards.values() if card["section"] == "band"]
    assert [(card["name"], card["reasons"], card["former"], card["missing"]) for card in found] == [
        ("Harbour Lights", ["Ada Birk: former member", "Bo Falk: member"], False, ["Discogs gives no years"] * 2),
        ("Birk & Falk", ["Ada Birk: member"], False, ["Discogs gives no years"])], \
        "a duo counts; the opened band under any spelling does not"
    assert {card["name"] for card in family.result(own_names=("Velnar",))["cards"] if not card["in_library"]} >= {
        "Harbour Lights", "Birk & Falk"}


def test_a_band_the_members_musicbrainz_page_names_as_guest_work_stays_out_though_discogs_lists_it(monkeypatch):
    guest = {**relation(5, forward=True, attributes=["guest"]), "name": "Old Harbour", "native_name": None,
             "discogs_artist_id": 95}
    by_name = {**relation(6, forward=True, attributes=["session"]), "name": "The Low Tides", "native_name": None,
               "discogs_artist_id": None}
    family, seed, known = _band_with_members(monkeypatch, guest, by_name)
    _bands_on_discogs(monkeypatch, (82, 95, "Harbour, Old", True), (82, 96, "Low Tides", True))
    family.add_discogs_bands(None, 1, None, known, seed)
    assert [card["name"] for card in family._cards.values() if card["source"] == "discogs"] == []


def _of_kind(item, kind):
    return {**item, "artist_kind": kind, "name": f"Harbour {kind}", "native_name": None, "discogs_artist_id": None}


@pytest.mark.parametrize("kind", ["Orchestra", "Choir"])
@pytest.mark.parametrize("role", ["member of band", "founder", "collaboration"])
def test_what_musicbrainz_calls_an_orchestra_or_a_choir_is_no_family_of_its_players_or_of_their_bands(
        monkeypatch, kind, role):
    ensemble = _of_kind(relation(5, role, forward=True), kind)
    # A band whose kind MusicBrainz does not give is not guessed to be one by its name.
    unknown = {**_of_kind(relation(6, role, forward=True), None), "name": "Harbour Symphony Orchestra"}
    group = _of_kind(relation(7, role, forward=True), "Group")
    band, seed, known = _band_with_members(monkeypatch, ensemble, unknown, group)
    assert set(band._cards) == {mbid(2), mbid(3), mbid(6), mbid(7)}
    # Discogs does not bring back what MusicBrainz's page names, whatever its name says.
    _bands_on_discogs(monkeypatch, (82, 95, f"Harbour {kind}", True))
    band.add_discogs_bands(None, 1, None, known, seed)
    assert set(band._cards) == {mbid(2), mbid(3), mbid(6), mbid(7)}

    player = cards._Family()
    player.add_musicbrainz(None, {**page(ensemble, unknown, group, kind="Person"), "complete": True})
    assert set(player._cards) == {mbid(6), mbid(7)}
    # Linked by hand it is family all the same.
    for number in "67":
        player._cards[mbid(int(number))]["name"] = f"Band {number}"
    player.add_manual([f"Harbour {kind}"])
    assert f"Harbour {kind}" in {card["name"] for card in player.result(own_names=("Bo Falk",))["cards"]}


def test_an_opened_orchestra_names_its_members_and_none_of_their_bands(monkeypatch):
    monkeypatch.setattr(cards, "_pages", lambda *_args: pytest.fail("no member's page is needed"))
    family = cards._Family()
    family.add_musicbrainz(None, {**page(relation(2, begin="1980"), kind="Orchestra", begin="1980"), "complete": True})
    assert list(family._cards) == [mbid(2)] and not family.pending


def test_a_person_without_an_artist_of_their_own_still_has_the_albums_of_their_orchestra(monkeypatch):
    _stored_person(monkeypatch, read=True, own=[_of_kind(relation(1, forward=True), "Orchestra")])
    assert [card["name"] for card in cards.load_artist_family(None, "Bo Falk")["cards"]] == ["Band 1"]


def test_the_members_of_an_orchestra_bring_no_band_and_nobody_is_asked_about(monkeypatch):
    family, seed, known = _band_with_members(monkeypatch)
    asked = _bands_on_discogs(monkeypatch, (81, 90, "Harbour Lights", True))
    family.add_discogs_bands(None, 1, None, known, {**seed, "artist_kind": "Orchestra"})
    assert asked == [] and family.discogs_people == []


@pytest.mark.parametrize("name, kinds, ensemble", [
    ("Velnar Symphony Orchestra", (), True), ("Orquesta del Puerto", (), True), ("Velnar Philharmonic", (), True),
    ("Harbour Boys Choir", (), True), ("Velnar", ("Orchestra",), True), ("Velnar", ("Choir",), True),
    # MusicBrainz's word is worth more than the name.
    ("Electric Harbour Orchestra", ("Group",), False), ("Orchestral Harbour", (), False),
    ("Choirboys of Velnar", (), False), ("Symphony V", (), False), ("Harbour Lights", (), False)])
def test_an_orchestra_or_a_choir_is_told_by_musicbrainz_or_else_by_its_name(name, kinds, ensemble):
    from music_app.services.artist_family_discogs import is_ensemble

    assert is_ensemble(name, kinds) is ensemble


# --- The Discogs pages of members ---------------------------------------------------------------------------------------

class _Pages:
    def __init__(self, due=(82,), progress=None):
        self.due, self.done, self.progress = list(due), [], progress

    def claim_due(self, *, now):
        return self.due.pop(0) if self.due else None

    def fill_progress(self):
        return self.progress

    def __getattr__(self, name):
        return lambda **options: self.done.append((name, options["artist_id"], options.get("artist")))


@pytest.mark.parametrize("answer, rests, kept, processed", [
    ({"classification": "complete", "artist": {"id": 82}}, False, ("store", 82, {"id": 82}), True),
    ({"classification": "not_found"}, False, ("store", 82, None), True),
    ({"classification": "provider_unavailable"}, False, ("store_failure", 82, None), False),
    ({"classification": "rate_limited"}, True, ("store_rest", 82, None), True)])
def test_a_members_discogs_page_is_read_once_and_a_resting_discogs_is_no_failure(answer, rests, kept, processed):
    from music_app.services.artist_family_discogs_pages import FamilyDiscogsPagesProcessor

    asked, pages = [], _Pages()
    discogs = type("Discogs", (), {"artist": lambda _self, artist_id: asked.append(artist_id) or answer})()
    reader = FamilyDiscogsPagesProcessor(repository=pages, discogs=discogs, now=lambda: NOW, rests=lambda: rests)
    assert reader.process_next(worker_id="w")["processed"] is processed
    assert asked == [82] and pages.done == [kept]
    assert reader.process_next(worker_id="w") == {"processed": False, "state": "idle"} and asked == [82]


def test_the_fill_of_members_pages_reports_until_it_is_over_and_is_then_not_read_again(monkeypatch):
    from music_app.services import artist_family_discogs_pages as module

    clock, reported, pages = [1000.0], [], _Pages(due=(), progress={"looking": True, "total": 50, "waiting": 30})
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    reader = module.FamilyDiscogsPagesProcessor(repository=pages, discogs=None, progress=reported.append)
    for _step in range(2):
        reader.process_next(worker_id="w")
    assert reported == [{"family_discogs_fill_in_progress": True, "family_discogs_fill_checked": 20,
                         "family_discogs_fill_total": 50}], "not after every step"
    pages.progress = None
    for _step in range(2):
        clock[0] += module.PROGRESS_EVERY_SECONDS
        reader.process_next(worker_id="w")
    assert reported[1:] == [{"family_discogs_fill_in_progress": False, "family_discogs_fill_checked": 0,
                             "family_discogs_fill_total": 0}]


def test_members_pages_are_read_after_the_backlog_and_not_while_discogs_rests():
    from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain

    for rests, expected in ((False, ["artists", "albums", "family", "biography", "pages"]),
                            (True, ["artists", "albums", "family", "biography"])):
        calls = []

        def step(name):
            return type("Step", (), {"process_next": lambda _self, *, worker_id: calls.append(name) or {
                "processed": False}})()

        MusicBrainzEnrichmentChain(step("artists"), step("albums"), family_processor=step("family"),
                                   biography_processor=step("biography"), family_discogs_processor=step("pages"),
                                   discogs_rests=lambda rests=rests: rests).process_next(worker_id="w")
        assert calls == expected


def test_one_name_in_two_spellings_is_one_artist_and_a_name_that_begins_like_the_article_keeps_it():
    assert cards._band_name_key("Tomáš Novák") == cards._band_name_key("Tomas Novak (4)")
    assert cards._band_name_key("The Harbour Band") == cards._band_name_key("Harbour Band")
    assert cards._band_name_key("Them") != cards._band_name_key("M") and cards._band_name_key("The") != ""
    assert cards._band_name_key("Theo") != cards._band_name_key("O")


def test_all_albums_drops_the_lineups_and_the_counts_and_keeps_the_family():
    from music_app.services.artist_family_cards import family_with_all_albums
    from music_app.services.library_browse_postgres import _family_all_albums

    family = {"cards": [{"key": "a", "name": "Tidewater", "albums_on": 2, "albums_total": 5},
                        {"key": "b", "name": "Velnar", "albums_on": None, "albums_total": None}],
              "pending": False, "cut": False, "album_lineups": {"k1": "not_on", "k2": "on"}}
    shown = family_with_all_albums(family)

    assert shown["album_lineups"] == {}
    assert [(card["key"], card["name"], card["albums_on"], card["albums_total"]) for card in shown["cards"]] == [
        ("a", "Tidewater", None, None), ("b", "Velnar", None, None)]
    assert (shown["pending"], shown["cut"]) == (False, False)
    assert family["album_lineups"] == {"k1": "not_on", "k2": "on"} and family["cards"][0]["albums_on"] == 2
    assert family_with_all_albums(None) is None
    assert [_family_all_albums(params) for params in (None, {}, {"family_albums": "connected"}, {"family_albums": " ALL "})] == [
        False, False, False, True]
