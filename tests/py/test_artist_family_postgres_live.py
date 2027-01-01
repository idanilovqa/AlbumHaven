"""Artist Family from MusicBrainz and artists' biographies on real isolated PostgreSQL (0620, 0621, 0623, 0630,
0633, 0634, 0635), from the match to the page's payload. Every artist is invented."""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor, TimeoutError as StillWaiting
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest

from music_app.services.album_lineup_postgres import AlbumMemberPresence, store_release_performers
from music_app.services.artist_biography import ArtistBiographyProcessor
from music_app.services.artist_biography_postgres import ArtistBiographyPostgresRepository, read_artist_biography
from music_app.services.artist_family_cards import _FACTS, _FIND_PERSON, load_artist_family
from music_app.services.artist_family_discogs import _BANDS
from music_app.services.artist_family_discogs_pages import (
    _CLAIM as _CLAIM_PAGE,
    FamilyDiscogsPagesProcessor,
    FamilyDiscogsPagesRepository,
)
from music_app.services.artist_family_postgres import load_selected_artist_family_projection
from music_app.services.musicbrainz_artist_family import ArtistFamilyProcessor
from music_app.services.musicbrainz_artist_family_postgres import ArtistFamilyLinks, ArtistFamilyPostgresRepository
from tests.e2e.support.artistFamilyLinks import link_artist_families
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_musicbrainz_artist_family import mbid, wire

BAND, ADA, BO, TIDE, HARBOUR, GUEST = (mbid(number) for number in range(1, 7))
_ROWS = (
    ("Folk/Velnar/First/01.flac", "Velnar", "First Record"),
    # A project in the band's own folder, which no MusicBrainz relationship names: never family.
    ("Folk/Velnar/Side/01.flac", "Velnar Folder Project", "Side Record"),
    ("Ada Birk/Solo/01.flac", "Ada Birk", "Solo Record"),
    ("Tidewater/Calm/01.flac", "Tidewater", "Calm"),
    ("Hand Linked/Own/01.flac", "Hand Linked", "Own Record"),
    ("Unheard/Own/01.flac", "Unheard", "Unheard Record"),
    # Two spellings of one artist, and another act that carries its name.
    ("Quill/One/01.flac", "Quill", "One"),
    ("Quill/Two/01.flac", "QUILL.", "Two"),
    ("Quill/Both/01.flac", "Quill & Friend", "Both"),
)
PAGES = {
    BAND: {"id": BAND, "name": "Velnar", "type": "Group", "country": "SE", "life-span": {"begin": "1980"}, "relations": [
        wire(2, "member of band", "backward", "Ada Birk", begin="1980", end="1989", ended=True),
        wire(3, "member of band", "backward", "Bo Falk"),
        wire(6, "member of band", "backward", "Gil Guest", attributes=["guest"]),
        {"type": "wikidata", "url": {"resource": "https://www.wikidata.org/wiki/Q42"}},
        {"type": "discogs", "url": {"resource": "https://www.discogs.com/artist/77"}}]},
    ADA: {"id": ADA, "name": "Ada Birk", "type": "Person", "relations": [
        wire(1, "member of band", "forward", "Velnar", begin="1980", end="1989", ended=True)]},
    BO: {"id": BO, "name": "Bo Falk", "type": "Person", "relations": [
        wire(1, "member of band", "forward", "Velnar"),
        wire(4, "member of band", "forward", "Tidewater", begin="1999"),
        wire(5, "member of band", "forward", "Old Harbour", begin="1990", end="1995", ended=True)]},
    TIDE: {"id": TIDE, "name": "Tidewater", "type": "Group", "life-span": {"begin": "1990"}, "relations": [
        wire(3, "member of band", "backward", "Bo Falk", begin="1999")]},
}


class MusicBrainz:
    base_url, user_agent = "https://mb.test/ws/2", "test"

    def __init__(self):
        self.asked, self.down = [], False

    def get_json(self, url, _agent):
        asked = url.split("/artist/")[1].split("?")[0]
        self.asked.append(asked)
        return (None, {"http_status": 503}) if self.down else (PAGES.get(asked), {"http_status": 404})


class Family:
    def __init__(self, fixture):
        from music_app.services import gallery_projection_postgres as gallery
        from music_app.services import library_browse_postgres as browse
        from music_app.services import relation_projection_postgres as relations

        self.config = fixture.config
        self.connect = isolatedPostgres._connect
        self.url = fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"]
        self.setup_url = fixture.setup_url
        entries = []
        for path, artist, album in _ROWS:
            entry = fixture.entry(path, artist=artist, album=album)
            entry["album_artist"] = artist
            entries.append(entry)
        fixture.seed(*entries)
        self.fixture, self.entries = fixture, entries
        assert relations.ensure_relation_projection_ready(self.config, connect=self.connect).get("ready")
        gallery.ensure_gallery_projection_ready(self.config, connect=self.connect)
        self.browse = browse.PostgresLibraryBrowseRepository(self.config, connect=self.connect)
        self.musicbrainz = MusicBrainz()
        self.reader = ArtistFamilyProcessor(
            repository=ArtistFamilyPostgresRepository(self.config, connect=self.connect),
            musicbrainz=self.musicbrainz, now=lambda: self.now)
        # The database's own clock makes artists due: the worker's runs ahead of it for the whole test.
        self.start = self.now = datetime.now(timezone.utc) + timedelta(hours=1)
        self.ids = {row["name"]: row["id"] for row in self.sql("select id, name from library.local_artists")}
        self.library_id = self.sql("select library_id from library.local_artists limit 1")[0]["library_id"]

    def sql(self, statement, params=None, *, url=None):
        with self.connect(url or self.url) as connection:
            cursor = connection.execute(statement, params)
            rows = cursor.fetchall() if cursor.description else []
            connection.commit()
        return rows

    def match(self, artist, artist_mbid, state="matched"):
        if artist_mbid:
            self.sql("insert into integration.musicbrainz_artists (mbid, canonical_name, sort_name, refreshed_at)"
                     " values (%s, %s, %s, %s) on conflict do nothing", (artist_mbid, artist, artist, self.start))
        self.sql("""insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, state,
                      artist_mbid, decision_source, confidence, evidence_summary, matcher_version, first_observed_at,
                      last_observed_at, created_at, updated_at)
                    values (%s, %s, %s, %s, 'automatic', %s, 'x', 5, now(), now(), now(), now())
                    on conflict (library_id, local_artist_id) do update
                    set state = excluded.state, artist_mbid = excluded.artist_mbid, confidence = excluded.confidence""",
                 (self.library_id, self.ids[artist], state, artist_mbid, 1 if artist_mbid else 0))

    def read_all(self):
        for _step in range(20):
            if not self.reader.process_next(worker_id="lane")["processed"]:
                return
        raise AssertionError("the queue never empties")

    def keep_links(self):
        """The worker's step until nobody waits: the links between local artists it leaves, by name and source."""
        step = ArtistFamilyLinks(self.config, connect=self.connect)
        for _step in range(60):
            if not step.process_next(worker_id="lane")["processed"]:
                break
        assert self.queued() == set()
        return {(row["artist"], row["related"], row["source_family"]) for row in self.sql("""
            select own.name as artist, other.name as related, links.source_family
            from library.local_artist_family_links_current links
            join library.local_artists own on own.id = links.artist_id
            join library.local_artists other on other.id = links.related_artist_id""")}

    def queued(self):
        names = {local_id: name for name, local_id in self.ids.items()}
        return {names[row["local_artist_id"]] for row in self.sql(
            "select local_artist_id from library.artist_family_link_queue")}

    def due(self):
        return {str(row["mbid"]) for row in self.sql(
            "select mbid from integration.musicbrainz_family_artists where due_at <= %s", (self.now,))}

    def view(self, artist="Velnar", **config):
        self.config.update(config)
        return self.browse.build_selected_artist_payload(query_params={"artist": artist})


@pytest.fixture
def family(watcher_repair_inventory):
    return Family(watcher_repair_inventory)


@pytest.fixture
def matched(family):
    for artist, artist_mbid in (("Velnar", BAND), ("Ada Birk", ADA), ("Tidewater", TIDE)):
        family.match(artist, artist_mbid)
    return family


def _cards(payload):
    return {card["name"]: card for card in payload["artist_family"]["cards"]}


def test_a_match_queues_the_artist_and_the_worker_reads_its_members_but_nobody_further(matched):
    assert matched.due() == {BAND, ADA, TIDE}
    matched.read_all()
    assert sorted(matched.musicbrainz.asked) == sorted([BAND, ADA, TIDE, BO])
    assert matched.due() == set()
    named = matched.sql("select mbid::text, name, read_at, due_at from integration.musicbrainz_family_artists"
                        " where mbid = any(%s::uuid[]) order by mbid", ([HARBOUR, GUEST],))
    assert [(row["name"], row["read_at"], row["due_at"]) for row in named] == [
        ("Old Harbour", None, None), ("Gil Guest", None, None)]
    # A page is read again 90 days later, and only the artist whose match changed at once.
    matched.now = matched.start + timedelta(days=91)
    assert matched.due() == {BAND, ADA, TIDE, BO}


def test_the_payload_has_one_card_per_artist_with_its_reasons_and_only_local_albums(matched):
    before = matched.view()
    assert before["artist_family"]["cards"] == [] and before["artist_family"]["pending"]
    assert before["related_artists"] == [] and before["family_artist_groups"] == [], \
        "FTC-ARTIST-FAMILY-002: nobody is guessed from the folder before MusicBrainz was read"
    matched.read_all()
    payload = matched.view()
    cards = _cards(payload)
    assert list(cards) == ["Bo Falk", "Ada Birk", "Tidewater", "Old Harbour"], "no guest, no folder project"
    assert cards["Ada Birk"]["reasons"] == ["Member from the start, 1980–1989"]
    assert (cards["Ada Birk"]["artists"], cards["Ada Birk"]["missing"]) == (["Ada Birk"], [])
    assert cards["Bo Falk"]["reasons"] == ["Current member"] and cards["Bo Falk"]["missing"] == ["start date unknown"]
    assert not cards["Bo Falk"]["in_library"] and cards["Bo Falk"]["musicbrainz_url"].endswith(BO)
    assert cards["Tidewater"]["reasons"] == ["Bo Falk: member, since 1999"] and cards["Tidewater"]["in_library"]
    assert cards["Old Harbour"]["reasons"] == ["Bo Falk: former member, 1990–1995"] and cards["Old Harbour"]["former"]
    assert payload["related_artists"] == ["Ada Birk", "Tidewater"]
    assert [group["artist"] for group in payload["family_artist_groups"]] == ["Tidewater", "Ada Birk"], \
        "the groups follow the gallery's album order: Calm, then Solo Record"
    assert not payload["artist_family"]["pending"]
    # From the person's side: the band only, not the band's other members.
    assert list(_cards(matched.view("Ada Birk"))) == ["Velnar"]


def test_links_made_by_hand_stay_and_an_unmatched_artist_has_only_those(matched):
    for artist, related in (("Velnar", "Hand Linked"), ("Velnar", "Ada Birk"), ("Unheard", "Hand Linked")):
        matched.sql("insert into library.local_artist_family_links (library_id, artist_id, related_artist_id,"
                    " source_family) values (%s, %s, %s, 'manual')",
                    (matched.library_id, matched.ids[artist], matched.ids[related]))
    matched.read_all()
    cards = _cards(matched.view())
    assert (cards["Hand Linked"]["source"], cards["Hand Linked"]["reasons"]) == ("manual", ["Linked in your library"])
    assert cards["Ada Birk"]["reasons"] == ["Member from the start, 1980–1989", "Linked in your library"]
    for state in (None, "not_found"):
        if state:
            matched.match("Unheard", None, state=state)
        unheard = matched.view("Unheard")
        assert list(_cards(unheard)) == ["Hand Linked"] and unheard["related_artists"] == ["Hand Linked"]
        assert unheard["artist_family"]["pending"] is (state is None)


def test_the_test_libraries_families_are_linked_both_ways_and_a_missing_artist_is_an_error(matched):
    link_artist_families(matched.setup_url, [("Velnar", "hand  linked")])
    assert list(_cards(matched.view("Hand Linked"))) == ["Velnar"]
    with pytest.raises(RuntimeError, match="nobody"):
        link_artist_families(matched.setup_url, [("Velnar", "Nobody")])


def test_the_migration_drops_the_folder_sections_and_leaves_links_and_the_other_sections_alone(matched):
    links = "select id, source_family, xmin::text as version from library.local_artist_family_links order by id"
    entries = ("select section, entry_key, xmin::text as version from library.local_relation_projection_entries"
               " where section <> all(%s) order by section, entry_key")
    folder = ["family_to_artists", "folder_related", "sidebar_families"]
    matched.sql("insert into library.local_artist_family_links (library_id, artist_id, related_artist_id, source_family)"
                " values (%s, %s, %s, 'manual')", (matched.library_id, matched.ids["Velnar"], matched.ids["Hand Linked"]))
    for table in ("local_relation_projection_entries", "local_relation_compatibility_entries"):
        matched.sql(f"""insert into library.{table} (library_id, section, entry_key, payload, sort_key, artist_names,
                      connection_keys, low_value_keys)
                    select library_id, unnest(%s::text[]), 'Velnar', payload, sort_key, artist_names, connection_keys,
                      low_value_keys from library.{table} limit 3""", (folder,), url=matched.setup_url)
    before = matched.sql(links), matched.sql(entries, (folder,))
    migration = isolatedPostgres.ROOT / "migrations/postgres/0622_remove_folder_family_sections.sql"
    matched.sql(migration.read_text(encoding="utf-8"), url=matched.setup_url)
    assert (matched.sql(links), matched.sql(entries, (folder,))) == before
    views = matched.sql("select library.local_relation_views(%s) as current,"
                        " library.local_relation_compatibility_views(%s) as legacy", (matched.library_id,) * 2)[0]
    for contract in views.values():
        assert sorted(contract) == ["alias_to_canonical", "artists", "artists_sidebar", "canonical_to_aliases"]


def _discogs_identity(family, artist, discogs_id, *, certain=True):
    family.sql("insert into integration.discogs_artists (id, name, refreshed_at) values (%s, %s, now())"
               " on conflict do nothing", (discogs_id, artist))
    family.sql("""insert into library.local_artist_discogs_identities (library_id, local_artist_id, state,
                    discogs_artist_id, source, certainty_tier, uncertain_evidence, observed_at)
                  values (%s, %s, 'found', %s, %s, %s, %s, now())
                  on conflict (library_id, local_artist_id) do update set certainty_tier = excluded.certainty_tier,
                    uncertain_evidence = excluded.uncertain_evidence""",
               (family.library_id, family.ids[artist], discogs_id,
                "musicbrainz_relationship" if certain else "album_matches", None if certain else "cautious",
                None if certain else ["album credits"]))


def test_discogs_adds_only_whom_musicbrainz_does_not_name(matched):
    matched.read_all()
    _discogs_identity(matched, "Velnar", 77)
    for position, (discogs_id, name, active) in enumerate((
            (81, "Ada Birk", True), (82, "Gil Guest", True), (83, "Cai Dahl", True), (84, "Dee Frost", False)), start=1):
        matched.sql("insert into integration.discogs_artist_relationships values (77, 'member', %s, %s, %s, %s)",
                    (discogs_id, name, active, position))
    cards = _cards(matched.view())
    assert "Gil Guest" not in cards and "Dee Frost" not in cards
    assert cards["Ada Birk"]["reasons"] == ["Member from the start, 1980–1989"], "MusicBrainz's word stands"
    added = cards["Cai Dahl"]
    assert (added["source"], added["reasons"], added["discogs_url"]) == (
        "discogs", ["Current member"], "https://www.discogs.com/artist/83")
    _discogs_identity(matched, "Velnar", 77, certain=False)
    assert "Cai Dahl" not in _cards(matched.view()), "an uncertain identity proves nobody"


MUSICBRAINZ_LINKS = {("Velnar", "Ada Birk", "musicbrainz_family"), ("Ada Birk", "Velnar", "musicbrainz_family"),
                     ("Velnar", "Tidewater", "musicbrainz_family"), ("Tidewater", "Velnar", "musicbrainz_family")}


def test_the_worker_keeps_the_links_the_family_shows_and_follows_a_match(matched):
    assert matched.keep_links() == set(), "nobody is family before MusicBrainz was read"
    matched.read_all()
    assert matched.keep_links() == MUSICBRAINZ_LINKS
    cards = _cards(matched.view())
    assert cards["Ada Birk"]["reasons"] == ["Member from the start, 1980–1989"], "a derived link was not made by hand"
    # Bo Falk is matched later: whoever's page names him, or names one that does, is worked out again.
    matched.match("Unheard", None, state="not_found")
    matched.keep_links()
    matched.match("Hand Linked", BO)
    assert matched.queued() == {"Hand Linked", "Velnar", "Tidewater", "Ada Birk"}, "and not Unheard"
    added = matched.keep_links() - MUSICBRAINZ_LINKS
    assert added == {(one, other, "musicbrainz_family") for one, other in (
        ("Hand Linked", "Velnar"), ("Velnar", "Hand Linked"), ("Hand Linked", "Tidewater"), ("Tidewater", "Hand Linked"))}
    matched.match("Hand Linked", None, state="not_found")
    assert matched.keep_links() == MUSICBRAINZ_LINKS
    # An artist that stops being matched takes its links with it, from both sides.
    matched.sql("delete from library.local_artist_musicbrainz_matches where local_artist_id = %s",
                (matched.ids["Velnar"],), url=matched.setup_url)
    assert matched.keep_links() == set()


def test_unchanged_links_are_not_written_again(matched):
    matched.read_all()
    matched.keep_links()
    rows = "select id, xmin::text as version from library.local_artist_family_links_current order by id"
    before = matched.sql(rows)
    matched.now = matched.start + timedelta(days=91)
    matched.read_all()
    assert matched.queued() == {"Velnar", "Ada Birk", "Tidewater"}
    matched.keep_links()
    assert matched.sql(rows) == before


def test_a_discogs_addition_is_a_link_of_its_own_source_that_goes_with_its_fact(matched):
    matched.read_all()
    _discogs_identity(matched, "Velnar", 77)
    _discogs_identity(matched, "Hand Linked", 83)
    assert matched.keep_links() == MUSICBRAINZ_LINKS
    matched.sql("insert into integration.discogs_artist_relationships values (77, 'member', 83, 'Cai Dahl', true, 1)")
    assert matched.queued() == {"Velnar", "Hand Linked"}, "both ends of the relationship"
    # Hand Linked itself is not settled by MusicBrainz yet, so only the band's page has it.
    assert matched.keep_links() - MUSICBRAINZ_LINKS == {("Velnar", "Hand Linked", "discogs_family")}
    matched.sql("update integration.discogs_artist_relationships set active = false")
    assert matched.keep_links() == MUSICBRAINZ_LINKS, "the family shows no former member Discogs adds"
    matched.sql("update integration.discogs_artist_relationships set active = true")
    assert len(matched.keep_links()) == 5
    matched.sql("delete from integration.discogs_artist_relationships")
    assert matched.queued() == {"Velnar", "Hand Linked"}
    assert matched.keep_links() == MUSICBRAINZ_LINKS


def test_the_bands_on_a_members_discogs_page_are_family_once_the_worker_has_read_it(matched, monkeypatch):
    """Bo Falk, a member of Velnar and of Tidewater, is of two more bands only Discogs knows of. One is in the library."""
    monkeypatch.setitem(PAGES, BO, {**PAGES[BO], "relations": [
        *PAGES[BO]["relations"], {"type": "discogs", "url": {"resource": "https://www.discogs.com/artist/82"}}]})
    listed = {"id": 82, "name": "Bo Falk", "aliases": [], "members": [], "groups": [
        {"id": 90, "name": "Unheard", "active": True}, {"id": 91, "name": "Harbour Lights", "active": False},
        {"id": 92, "name": "Old Harbour (2)", "active": False}, {"id": 93, "name": "Harbour Symphony Orchestra", "active": True}]}
    asked = []

    class Discogs:
        def artist(self, artist_id):
            asked.append(artist_id)
            return {"classification": "complete", "artist": listed}

    pages = FamilyDiscogsPagesRepository(matched.config, connect=matched.connect)
    reader = FamilyDiscogsPagesProcessor(repository=pages, discogs=Discogs(), now=lambda: matched.now, rests=lambda: False)
    matched.sql("insert into integration.discogs_family_people_fill (last_queue_id) values (0)", url=matched.setup_url)
    matched.read_all()
    _discogs_identity(matched, "Unheard", 90)
    assert matched.keep_links() == MUSICBRAINZ_LINKS, "nothing is known of his other bands yet"
    assert pages.fill_progress() == {"looking": False, "total": 1, "waiting": 1}

    assert reader.process_next(worker_id="w")["processed"] and asked == [82]
    assert not reader.process_next(worker_id="w")["processed"] and asked == [82]
    assert pages.fill_progress() is None
    assert matched.sql("select completed_at from integration.discogs_family_people_fill")[0]["completed_at"]
    assert matched.queued() == {"Velnar", "Tidewater", "Unheard"}, "MusicBrainz's pages of the bands name him"
    cards = _cards(matched.view())
    assert (cards["Unheard"]["reasons"], cards["Unheard"]["artists"]) == (["Bo Falk: member"], ["Unheard"])
    assert (cards["Harbour Lights"]["reasons"], cards["Harbour Lights"]["in_library"]) == (["Bo Falk: former member"], False)
    assert cards["Old Harbour"]["source"] == "musicbrainz" and "Harbour Symphony Orchestra" not in cards
    assert len([name for name in cards if name.startswith("Old Harbour")]) == 1
    assert matched.keep_links() - MUSICBRAINZ_LINKS == {
        ("Velnar", "Unheard", "discogs_family"), ("Tidewater", "Unheard", "discogs_family")}
    assert not matched.sql("select 1 from integration.discogs_family_people where due_at is not null"), \
        "a page just read is not asked for again"

    # A band the library comes to know later: the other bands of its members are worked out again too.
    _discogs_identity(matched, "Quill", 91)
    assert matched.queued() == {"Quill", "Unheard", "Velnar", "Tidewater"}
    assert ("Velnar", "Quill", "discogs_family") in matched.keep_links()

    # By key. A library of one identity is read as fast by its own key: the plan is asked of one with many.
    with matched.connect(matched.setup_url) as connection:
        connection.execute("""with artists as (
                                insert into library.local_artists (library_id, artist_key, name, sort_name)
                                select %s, 'filler ' || n, 'Filler ' || n, 'Filler ' || n from generate_series(1, 1000) n
                                returning id
                              ), numbered as (
                                select id, 100000 + row_number() over (order by id) as discogs_id from artists
                              ), remote as (
                                insert into integration.discogs_artists (id, name, refreshed_at)
                                select discogs_id, 'Filler', now() from numbered returning id)
                              insert into library.local_artist_discogs_identities (library_id, local_artist_id, state,
                                discogs_artist_id, source, certainty_tier, uncertain_evidence, observed_at)
                              select %s, numbered.id, 'found', remote.id, 'album_matches', 'cautious',
                                     array['album credits'], now()
                              from numbered join remote on remote.id = numbered.discogs_id""",
                           (matched.library_id, matched.library_id))
        connection.execute("analyze library.local_artist_discogs_identities")
        connection.execute("set local enable_seqscan = off")
        bands = str(connection.execute("explain (format json) " + _BANDS,
                                       {"people": [82], "library_id": matched.library_id}).fetchone())
        due = str(connection.execute("explain (format json) " + _CLAIM_PAGE,
                                     {"now": matched.now, "until": matched.now}).fetchone())
        connection.rollback()
    for index in ("discogs_artist_relationships_related_idx", "local_artist_discogs_identities_artist_idx",
                  "musicbrainz_family_artists_discogs_idx"):
        assert index in bands, (index, bands)
    assert "discogs_family_people_due_idx" in due


def test_a_membership_musicbrainz_lacks_is_a_problematic_files_entry_until_musicbrainz_has_it(matched, monkeypatch):
    """Discogs lists Ada Birk as a former member of Velnar, which MusicBrainz knows, and of Tidewater, which it does not."""
    from music_app.services import library_browse_postgres as browse, missing_relationships, problematic_index
    from music_app.services.musicbrainz_contributions import build_draft
    from music_app.services.musicbrainz_contributions_postgres import MusicBrainzContributionsPostgresRepository
    from tests.py.test_problematic_albums import _ready_problematic_index

    def links_discogs(artist, discogs_id, *more):
        page = PAGES[artist]
        monkeypatch.setitem(PAGES, artist, {**page, "relations": [*page["relations"], *more, {
            "type": "discogs", "url": {"resource": f"https://www.discogs.com/artist/{discogs_id}"}}]})

    def marked():
        return {row["source_identity"] for row in matched.sql(
            "select source_identity from library.problematic_dirty_cue_sources where source_kind = 'artist_relationship'")}

    def lists(owner=True):
        page = repository.build_problematic_files_page(limit=50, musicbrainz_owner=owner)
        assert page["projection_cache_status"] == "indexed"
        return ([item for item in page["items"] if item.get("entity_kind") == "musicbrainz_relationship"],
                "MBID: Missing relationship" in page["problem_reason_types"])

    def discogs_says(*bands):
        matched.sql("delete from integration.discogs_artist_relationships where discogs_artist_id = 82", url=matched.setup_url)
        for position, (band, name) in enumerate(bands, start=1):
            matched.sql("insert into integration.discogs_artist_relationships (discogs_artist_id, kind,"
                        " related_discogs_artist_id, name, active, position) values (82, 'group', %s, %s, false, %s)",
                        (band, name, position), url=matched.setup_url)

    links_discogs(ADA, 82)
    links_discogs(TIDE, 90)
    _ready_problematic_index(matched.url)
    problematic_index.wait_for_background_work()
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: None)
    repository = browse.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": matched.url, problematic_index.ENABLED_KEY: "1"})
    matched.sql("insert into integration.discogs_artists (id, name, refreshed_at) values (82, 'Ada Birk', now())",
                url=matched.setup_url)
    edits = MusicBrainzContributionsPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": matched.url})
    bands = ((77, "Velnar"), (90, "Tidewater"))
    discogs_says(*bands)
    assert marked() == set(), "no MusicBrainz page is read yet"
    matched.read_all()
    assert marked() == {"90:82"}, "the pages mark the pair they leave open, and no other"

    assert lists() == ([], False) and marked() == set(), "held back: the mark goes and nothing is listed"
    assert edits.relationship(90, 82) is None, "nor is its edit prepared"
    monkeypatch.setattr(missing_relationships, "LISTED", True)
    discogs_says(*bands)
    assert marked() == {"90:82"}
    [item], filtered = lists()
    assert filtered and marked() == set()
    assert (item["key"], item["name"], item["album_artist"], item["problem_reasons"]) == (
        "missing-relationship::90:82", "Tidewater", "Ada Birk", ["MBID: Missing relationship"])
    assert item["relationship"] == {
        "band": {"name": "Tidewater", "musicbrainz_url": f"https://musicbrainz.org/artist/{TIDE}",
                 "discogs_url": "https://www.discogs.com/artist/90"},
        "member": {"name": "Ada Birk", "musicbrainz_url": f"https://musicbrainz.org/artist/{ADA}",
                   "discogs_url": "https://www.discogs.com/artist/82"}, "former": True}
    assert lists(owner=False) == ([], False), "the library owner's alone"
    with matched.connect(matched.url) as connection:
        [filled] = missing_relationships.relationship_items(connection, matched.library_id)
    assert filled["key"] == item["key"], "the backfill finds it too"
    # Its edit adds the member on the band's own page; the pair MusicBrainz knows has none.
    draft = build_draft("artist_relationship", edits.relationship(90, 82))
    assert draft["form"]["url"] == f"https://musicbrainz.org/artist/{TIDE}/edit"
    assert ["rels.0.target", ADA] in draft["fields"][0]["inputs"] and ["rels.0.ended", "1"] in draft["fields"][0]["inputs"]
    assert edits.relationship(77, 82) is None

    def read_again(artist):
        matched.sql("update integration.musicbrainz_family_artists set due_at = %s where mbid = %s", (matched.now, artist))
        matched.read_all()

    # A second MusicBrainz artist with the same Discogs page: which of the two is meant is no longer certain.
    matched.sql("insert into integration.musicbrainz_family_artists (mbid, name, discogs_artist_id, read_at, complete)"
                " values (%s, 'Another Ada', 82, now(), true)", (mbid(60),), url=matched.setup_url)
    assert marked() == {"90:82"} and lists() == ([], False)
    matched.sql("delete from integration.musicbrainz_family_artists where mbid = %s", (mbid(60),), url=matched.setup_url)
    read_again(ADA)
    assert [found["key"] for found in lists()[0]] == [item["key"]]

    # Somebody adds it to MusicBrainz: the next read of the page takes the entry away.
    links_discogs(ADA, 82, wire(4, "member of band", "forward", "Tidewater"))
    read_again(ADA)
    assert marked() == {"90:82"} and lists() == ([], False)
    assert edits.relationship(90, 82) is None


def test_a_band_musicbrainz_comes_to_call_an_orchestra_is_no_card_and_no_link_any_more(matched, monkeypatch):
    """Tidewater, which Bo Falk plays in too, turns out to be an orchestra on MusicBrainz."""
    matched.read_all()
    assert "Tidewater" in _cards(matched.view()) and ("Velnar", "Tidewater", "musicbrainz_family") in matched.keep_links()
    monkeypatch.setitem(PAGES, TIDE, {**PAGES[TIDE], "type": "Orchestra"})
    matched.sql("update integration.musicbrainz_family_artists set due_at = %s where mbid = %s", (matched.now, TIDE))
    matched.read_all()
    assert "Tidewater" not in _cards(matched.view())
    linked = {frozenset(link[:2]) for link in matched.keep_links()}
    assert frozenset(("Velnar", "Tidewater")) not in linked


def _joined_again_per_row(plan, inner=False):
    """The transition tables a plan reads once for each row of something else."""
    found = [plan["Tuplestore Name"]] if inner and plan["Node Type"] == "Named Tuplestore Scan" else []
    for child in plan.get("Plans", ()):
        again = plan["Node Type"] == "Nested Loop" and child.get("Parent Relationship") == "Inner"
        found += _joined_again_per_row(child, inner or again)
    return found


def test_many_discogs_relationships_after_one_in_a_session_are_each_read_once(matched):
    """0633: a session keeps the plan the trigger made for its first update. Made for one row, it must do for 600."""
    _discogs_identity(matched, "Velnar", 77)
    _discogs_identity(matched, "Hand Linked", 83)
    names = {local_id: name for name, local_id in matched.ids.items()}
    with matched.connect(matched.setup_url) as connection:
        body = connection.execute("select prosrc from pg_proc where oid ="
                                  " 'library.discogs_family_relationships_changed()'::regprocedure").fetchone()["prosrc"]
        compared = re.search(r"\n  else\n(.*?);\n  end if;", body, re.S)[1].replace(" into changed ", " ")
        connection.execute("create temporary table kept_plans (plan json)")
        # Asked inside the same statement, where the two transition tables are: what the trigger's own query plans.
        connection.execute(f"""create function pg_temp.explain_compared() returns trigger language plpgsql as $explain$
            declare made json;
            begin
              execute $compared$explain (format json) {compared}$compared$ into made;
              insert into pg_temp.kept_plans values (made);
              return null;
            end $explain$""")
        connection.execute("""create trigger explain_compared after update on integration.discogs_artist_relationships
            referencing old table as old_relationships new table as new_relationships
            for each statement execute function pg_temp.explain_compared()""")
        connection.execute("""insert into integration.discogs_artist_relationships
            select 77, kind, case when kind = 'member' and n = 1 then 83 else 1000 + n end, 'Name ' || n, true, n
            from generate_series(1, 300) n, unnest(array['member', 'group']) kind""")

        def queued_by(changes, where="true"):
            connection.execute("delete from library.artist_family_link_queue")
            connection.execute(f"update integration.discogs_artist_relationships set {changes} where {where}")
            return {names[row["local_artist_id"]] for row in connection.execute(
                "select local_artist_id from library.artist_family_link_queue").fetchall()}

        assert queued_by("active = null", "related_discogs_artist_id = 83") == {"Velnar", "Hand Linked"}
        assert queued_by("active = false") == {"Velnar", "Hand Linked"}
        assert queued_by("name = name || ' (2)', position = position + 1") == set(), "a new spelling changes no family"
        plans = [row["plan"][0]["Plan"] for row in connection.execute("select plan from pg_temp.kept_plans").fetchall()]
        connection.rollback()
    assert len(plans) == 3
    assert [_joined_again_per_row(plan) for plan in plans] == [[], [], []], plans


def test_the_link_step_takes_a_fixed_number_of_statements_and_one_lane_at_a_time(matched):
    """Data volume: a band whose 60 members are in the library, among 5,000 unrelated ones, costs what the small one does."""
    matched.read_all()

    def count():
        statements = []

        @contextmanager
        def counting(url):
            with matched.connect(url) as connection:
                execute = connection.execute

                class Counting:
                    transaction = connection.transaction

                    @staticmethod
                    def execute(sql, params=None):
                        statements.append(sql)
                        return execute(sql, params)

                yield Counting()

        matched.sql("delete from library.artist_family_link_queue")
        matched.sql("select library.queue_artist_family_links(%s, %s)", (matched.library_id, [matched.ids["Velnar"]]))
        assert ArtistFamilyLinks(matched.config, connect=counting).process_next(worker_id="lane")["processed"]
        return len(statements)

    small = count()
    matched.sql("""with artists as (
                     insert into library.local_artists (library_id, artist_key, name, sort_name)
                     select %s, 'filler ' || n, 'Filler ' || n, 'Filler ' || n from generate_series(1, 5000) n
                     returning id, name
                   ), remote as (
                     insert into integration.musicbrainz_artists (mbid, canonical_name, sort_name, refreshed_at)
                     select ('00000000-0000-4000-9000-' || lpad(n::text, 12, '0'))::uuid, 'Filler ' || n, 'x', now()
                     from generate_series(1, 5000) n returning mbid, canonical_name)
                   insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, state, artist_mbid,
                     decision_source, confidence, evidence_summary, matcher_version)
                   select %s, artists.id, 'matched', remote.mbid, 'automatic', 1, 'x', 5
                   from artists join remote on remote.canonical_name = artists.name""",
                (matched.library_id, matched.library_id), url=matched.setup_url)
    matched.sql("""insert into integration.musicbrainz_artist_relationships (artist_mbid, position, related_mbid,
                     relationship_type, forward, ended)
                   select %s, 100 + n, ('00000000-0000-4000-9000-' || lpad(n::text, 12, '0'))::uuid, 'member of band',
                          false, false from generate_series(1, 60) n""", (BAND,))
    assert count() == small <= 10
    linked = matched.sql("select count(*) as linked from library.local_artist_family_links_current"
                         " where artist_id = %s", (matched.ids["Velnar"],))[0]["linked"]
    assert linked == 62
    matched.sql("select library.queue_artist_family_links(%s, %s)", (matched.library_id, [matched.ids["Velnar"]]))
    with matched.connect(matched.url) as other_lane:
        other_lane.execute("select pg_advisory_xact_lock(hashtext('album-haven:artist-family-links'))")
        assert not ArtistFamilyLinks(matched.config, connect=matched.connect).process_next(worker_id="b")["processed"]
        other_lane.rollback()
    assert matched.queued() == {"Velnar"}


def test_the_switch_checks_the_albums_the_folder_links_joined_again(matched):
    """0623 on a library that has folder links and read families: each is taken up once, and no link is changed."""
    matched.read_all()
    matched.sql("update library.local_albums set title = 'First Record' where artist_id = %s",
                (matched.ids["Velnar Folder Project"],))
    matched.sql("insert into library.local_artist_family_links_current (library_id, artist_id, related_artist_id,"
                " source_family) values (%s, %s, %s, 'folder_derived_current_v11')",
                (matched.library_id, matched.ids["Velnar"], matched.ids["Velnar Folder Project"]))
    matched.sql("delete from library.artist_family_link_queue")
    matched.sql("delete from library.problematic_index_dirty_albums", url=matched.setup_url)
    migration = isolatedPostgres.ROOT / "migrations/postgres/0623_follow_artist_family_in_duplicate_check.sql"
    matched.sql(migration.read_text(encoding="utf-8"), url=matched.setup_url)
    marked = matched.sql("select albums.artist_id from library.problematic_index_dirty_albums dirty"
                         " join library.local_albums albums on albums.id = dirty.album_id")
    assert {row["artist_id"] for row in marked} == {matched.ids["Velnar"], matched.ids["Velnar Folder Project"]}
    assert matched.queued() == {"Velnar", "Ada Birk", "Tidewater"}
    assert matched.keep_links() == MUSICBRAINZ_LINKS | {
        ("Velnar", "Velnar Folder Project", "folder_derived_current_v11")}


def test_only_the_links_guessed_from_folders_are_removed(matched):
    """0624: both folder sources go from both tables; hand-made links and the family's own stay."""
    matched.read_all()
    family = matched.keep_links()
    assert family == MUSICBRAINZ_LINKS
    for table, source, related in (
            ("local_artist_family_links", "folder_derived_runtime", "Velnar Folder Project"),
            ("local_artist_family_links_current", "folder_derived_current_v11", "Velnar Folder Project"),
            ("local_artist_family_links", "manual", "Hand Linked"),
            ("local_artist_family_links_current", "manual_current", "Unheard")):
        matched.sql(f"insert into library.{table} (library_id, artist_id, related_artist_id, source_family)"
                    " values (%s, %s, %s, %s)", (matched.library_id, matched.ids["Velnar"], matched.ids[related], source))
    migration = isolatedPostgres.ROOT / "migrations/postgres/0624_remove_folder_family_links.sql"
    matched.sql(migration.read_text(encoding="utf-8"), url=matched.setup_url)
    kept = {(row["name"], row["source_family"]) for row in matched.sql("""
        select other.name, links.source_family
        from (select * from library.local_artist_family_links
              union all select * from library.local_artist_family_links_current) links
        join library.local_artists other on other.id = links.related_artist_id
        where links.artist_id = %s""", (matched.ids["Velnar"],))}
    assert kept == {("Hand Linked", "manual"), ("Unheard", "manual_current")} | {
        (related, source) for artist, related, source in family if artist == "Velnar"}
    matched.sql(migration.read_text(encoding="utf-8"), url=matched.setup_url)  # a second run changes nothing


def test_an_outage_keeps_the_facts_and_the_artist_rests(matched):
    matched.read_all()
    before = _cards(matched.view())
    matched.musicbrainz.down, matched.now = True, matched.start + timedelta(days=91)
    result = matched.reader.process_next(worker_id="lane")
    assert (result["processed"], result["state"]) == (False, "retry_wait")
    assert len(matched.due()) == 3, "one artist rests, the others wait"
    assert _cards(matched.view()) == before


def test_an_artist_that_left_the_library_is_not_read_again(matched):
    matched.read_all()
    matched.sql("delete from library.local_artist_musicbrainz_matches", url=matched.setup_url)
    matched.now = matched.start + timedelta(days=91)
    asked = len(matched.musicbrainz.asked)
    assert matched.reader.process_next(worker_id="lane") == {"processed": False, "state": "idle"}
    assert len(matched.musicbrainz.asked) == asked and matched.due() == set()


def test_an_artist_musicbrainz_has_no_page_of_has_an_empty_family_and_nothing_more_elsewhere(matched):
    matched.match("Unheard", mbid(77))
    matched.read_all()
    family = matched.view("Unheard")["artist_family"]
    assert (family["pending"], family["cut"]) == (False, False)


def test_a_merged_artist_is_followed_and_two_spellings_are_one_card(matched):
    old = mbid(40)
    matched.match("Hand Linked", old)
    matched.sql("insert into integration.musicbrainz_artist_relationships (artist_mbid, position, related_mbid,"
                " relationship_type, forward, ended) values (%s, 1, %s, 'member of band', true, false)", (old, TIDE))
    # An id merged into the old one earlier follows it to where the old one went.
    matched.sql("insert into integration.musicbrainz_family_artists (mbid, name, merged_into) values (%s, 'A. Birk', %s)",
                (mbid(41), old))
    PAGES[old] = {"id": ADA, "name": "Ada Birk", "type": "Person", "relations": PAGES[ADA]["relations"]}
    try:
        matched.read_all()
    finally:
        del PAGES[old]
    assert [str(row["merged_into"]) for row in matched.sql(
        "select merged_into from integration.musicbrainz_family_artists where mbid = any(%s::uuid[])",
        ([old, mbid(41)],))] == [ADA, ADA]
    card = _cards(matched.view())["Ada Birk"]
    assert sorted(card["artists"]) == ["Ada Birk", "Hand Linked"]
    assert not matched.sql("select 1 from integration.musicbrainz_artist_relationships where artist_mbid = %s", (old,)), \
        "what was stored for the merged id goes with it"
    # A relationship to an id since merged into the artist itself is no card.
    matched.sql("insert into integration.musicbrainz_artist_relationships (artist_mbid, position, related_mbid,"
                " relationship_type, forward, ended) values (%s, 90, %s, 'is person', true, false)", (ADA, old))
    assert list(_cards(matched.view("Ada Birk"))) == ["Velnar"]


@pytest.mark.parametrize("matched_name,has_family", [("QUILL.", True), ("Quill", True), ("Quill & Friend", False)])
def test_another_spelling_may_be_the_matched_one_but_never_a_collaboration(family, matched_name, has_family):
    quill = mbid(60)
    family.match(matched_name, quill)
    PAGES[quill] = {"id": quill, "name": "Quill", "type": "Group", "life-span": {"begin": "1990"}, "relations": [
        wire(61, "member of band", "backward", "Eli Moor", begin="1990"),
        {"type": "wikipedia", "url": {"resource": "https://en.wikipedia.org/wiki/Quill"}}]}
    try:
        family.read_all()
    finally:
        del PAGES[quill]
    shown = family.view("Quill")
    assert shown["selected_artist"] == "Quill"
    assert list(_cards(shown)) == (["Eli Moor"] if has_family else [])
    from tests.py.test_artist_biography import summary, url
    ArtistBiographyProcessor(
        repository=ArtistBiographyPostgresRepository(family.config, connect=family.connect),
        get_json=lambda address: {url("en", "Quill"): summary("en", "Quill")}[address], now=lambda: family.now,
    ).process_next(worker_id="lane")
    assert bool(read_artist_biography(family.config, "Quill", connect=family.connect)) == has_family


def test_artists_that_share_a_name_have_their_own_families(matched):
    first, second = mbid(51), mbid(52)
    for artist_mbid, country in ((first, "PL"), (second, "FI")):
        matched.sql("insert into integration.musicbrainz_artists (mbid, canonical_name, sort_name, artist_kind,"
                    " refreshed_at) values (%s, 'Unheard', 'Unheard', 'Group', %s)", (artist_mbid, matched.start))
        matched.sql("insert into integration.musicbrainz_artist_countries (artist_mbid, country_code, provenance,"
                    " observed_at) values (%s, %s, 'test', now())", (artist_mbid, country))
    matched.match("Unheard", None, state="per_album")
    matched.sql("insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, matcher_version)"
                " select library_id, album_key, %s, 5 from library.local_albums where artist_id = %s",
                (first, matched.ids["Unheard"]))
    assert first in matched.due() and second not in matched.due()
    PAGES[first] = {"id": first, "name": "Unheard", "type": "Group", "life-span": {"begin": "1990"}, "relations": [
        wire(2, "member of band", "backward", "Ada Birk", begin="1990")]}
    PAGES[ADA]["relations"].append(wire(51, "member of band", "forward", "Unheard", begin="1990"))
    try:
        matched.read_all()
    finally:
        del PAGES[first]
        PAGES[ADA]["relations"].pop()
    with matched.connect(matched.url) as connection:
        assert [card["name"] for card in load_artist_family(connection, "Unheard (Poland)")["cards"]] == [
            "Ada Birk", "Velnar"]
        assert load_artist_family(connection, "Unheard (Finland)")["cards"] == []
    card = _cards(matched.view("Ada Birk"))["Unheard"]
    assert card["artists"] == ["Unheard (Poland)"]


def test_a_band_filed_under_a_name_nobody_matched_is_in_the_library_by_its_album(matched):
    """Old Harbour's one album is filed under "Unheard", a name MusicBrainz does not match. The album's own certain
    artist says whose it is."""
    matched.read_all()
    links = matched.keep_links()
    card = _cards(matched.view())["Old Harbour"]
    assert (card["in_library"], card["artists"]) == (False, [])
    matched.sql("insert into integration.musicbrainz_artists (mbid, canonical_name, sort_name, refreshed_at)"
                " values (%s, 'Old Harbour', 'Old Harbour', %s)", (HARBOUR, matched.start))
    matched.sql("insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, matcher_version)"
                " select library_id, album_key, %s, 5 from library.local_albums where artist_id = %s",
                (HARBOUR, matched.ids["Unheard"]))

    shown = matched.view()
    card = _cards(shown)["Old Harbour"]
    assert (card["in_library"], card["artists"]) == (True, ["Unheard"])
    assert card["reasons"] == ["Bo Falk: former member, 1990–1995"]
    assert {group["artist"]: [album["name"] for album in group["albums"]] for group in shown["family_artist_groups"]}[
        "Unheard"] == ["Unheard Record"]
    assert matched.keep_links() == links, "the duplicate check's links are the matched names' only"

    def loaded():
        with matched.connect(matched.url) as connection:
            return next(card for card in load_artist_family(connection, "Velnar")["cards"] if card["name"] == "Old Harbour")

    # Another act's album under the same name: the band is still in the library, but the name is not its own.
    matched.sql("update library.local_albums set artist_id = %s where artist_id = %s",
                (matched.ids["Unheard"], matched.ids["Hand Linked"]), url=matched.setup_url)
    assert (loaded()["in_library"], loaded()["local_names"]) == (True, [])
    # A name matched to somebody else is that artist's.
    matched.sql("update library.local_albums set artist_id = %s where artist_id = %s and title = 'Own Record'",
                (matched.ids["Hand Linked"], matched.ids["Unheard"]), url=matched.setup_url)
    assert loaded()["local_names"] == ["Unheard"]
    matched.match("Unheard", GUEST)
    assert (loaded()["in_library"], loaded()["local_names"]) == (True, [])


def _album_of_a_shared_name(matched):
    """The one album of an artist whose name several MusicBrainz artists share, and a function that gives it its artist."""
    artist = mbid(51)
    matched.sql("insert into integration.musicbrainz_artists (mbid, canonical_name, sort_name, artist_kind,"
                " refreshed_at) values (%s, 'Unheard', 'Unheard', 'Group', %s)", (artist, matched.start))
    matched.match("Unheard", None, state="per_album")

    def assign():
        matched.sql("delete from library.local_album_artist_identities where artist_mbid = %s", (artist,))
        matched.sql("insert into library.local_album_artist_identities (library_id, album_key, artist_mbid,"
                    " matcher_version) select library_id, album_key, %s, 5 from library.local_albums"
                    " where artist_id = %s", (artist, matched.ids["Unheard"]))
    return artist, assign


def test_an_album_leaves_a_family_that_is_already_due_as_it_is_and_asks_for_one_put_aside(matched):
    """0630: the usual album of an artist costs no write to its family; one nobody waits for is asked for again."""
    artist, assign = _album_of_a_shared_name(matched)
    assign()
    assert artist in matched.due(), "the artist's first album"
    row = "select xmin::text as version, due_at from integration.musicbrainz_family_artists where mbid = %s"
    first = matched.sql(row, (artist,))
    assign()
    assert matched.sql(row, (artist,)) == first
    matched.sql("update integration.musicbrainz_family_artists set due_at = null where mbid = %s", (artist,))
    assign()
    assert artist in matched.due()


def test_an_album_stored_while_the_worker_puts_its_artist_aside_still_asks_for_the_family(matched):
    artist, assign = _album_of_a_shared_name(matched)
    assign()
    with ThreadPoolExecutor(1) as pool:
        with matched.connect(matched.url) as worker:
            worker.execute("update integration.musicbrainz_family_artists set due_at = null where mbid = %s", (artist,))
            stored = pool.submit(assign)
            with pytest.raises(StillWaiting):
                stored.result(timeout=2)
            worker.commit()
        stored.result(timeout=30)
    assert artist in matched.due()


def test_the_family_read_takes_a_fixed_number_of_statements(matched):
    """Data volume: 5,000 other artists and a family of 60 members cost the same statements as the small one."""
    matched.read_all()

    def count(artist):
        with matched.connect(matched.url) as connection:
            statements = []

            class Counting:
                def execute(self, sql, params=None):
                    statements.append(sql)
                    return connection.execute(sql, params)

            loaded = load_artist_family(Counting(), artist)
        return len(statements), len(loaded["cards"])

    small, _shown = count("Velnar")
    matched.sql("""insert into integration.musicbrainz_family_artists (mbid, name, read_at, due_at, complete)
                   select ('00000000-0000-4000-9000-' || lpad(n::text, 12, '0'))::uuid, 'Filler ' || n, now(), now(), true
                   from generate_series(1, 5000) n""")
    matched.sql("""insert into integration.musicbrainz_artist_relationships (artist_mbid, position, related_mbid,
                     relationship_type, forward, ended)
                   select %s, 100 + n, ('00000000-0000-4000-9000-' || lpad(n::text, 12, '0'))::uuid, 'member of band',
                          false, false from generate_series(1, 60) n""", (BAND,))
    large, shown = count("Velnar")
    # The keyed read of the family bands' albums, and the one of which members without an artist have a page.
    assert large == small <= 10 and shown == 64
    plan = matched.sql("explain (format json) select mbid from integration.musicbrainz_family_artists"
                       " where due_at <= now() order by due_at, mbid limit 1")[0]["QUERY PLAN"]
    assert "musicbrainz_family_artists_due_idx" in str(plan)


def test_the_cards_look_up_a_same_named_artist_by_key_and_never_scan_the_artists(matched):
    matched.read_all()
    with matched.connect(matched.setup_url) as connection:
        connection.execute("set local enable_seqscan = off")
        plan = connection.execute("explain (format json) " + _FACTS,
                                  {"mbids": [ADA], "library_id": matched.library_id}).fetchone()
        connection.rollback()
    conditions = re.findall(r"'Index Cond': [^{}]*artist_key[^{}]*", str(plan))
    assert conditions, plan


def test_a_failed_read_on_the_callers_connection_is_reported_and_on_its_own_is_an_empty_family(matched):
    broken = lambda _url: (_ for _ in ()).throw(RuntimeError("down"))  # noqa: E731
    assert load_selected_artist_family_projection(matched.config, "Velnar", connect=broken)["loaded"] is False


def test_a_biography_waits_for_the_artists_page_is_stored_with_its_source_and_read_by_name(matched):
    from tests.py.test_artist_biography import PROFILE, Discogs, sitelinks, summary, url
    from music_app.services.musicbrainz_series_wikipedia import NOT_FOUND, wikidata_url

    answers = {wikidata_url("Q42"): sitelinks("en"), url("en"): summary("en")}
    discogs = Discogs(PROFILE)
    reader = ArtistBiographyProcessor(
        repository=ArtistBiographyPostgresRepository(matched.config, connect=matched.connect), discogs=discogs,
        get_json=lambda address: answers.get(address, NOT_FOUND), now=lambda: matched.now, rests=lambda: False)
    assert reader.process_next(worker_id="lane")["state"] == "idle"
    matched.read_all()
    _discogs_identity(matched, "Hand Linked", 90)
    _discogs_identity(matched, "Unheard", 91, certain=False)
    while reader.process_next(worker_id="lane")["processed"]:
        pass
    assert discogs.asked == [90], "only the artist MusicBrainz lacks, and only a certain identity"

    def read(artist):
        return read_artist_biography(matched.config, artist, connect=matched.connect)

    stored = read("Velnar")
    assert (stored["text"], stored["source"], stored["license"], stored["language"]) == (
        "Velnar is a folk band.", "wikipedia", "CC BY-SA 4.0", "en")
    assert datetime.fromisoformat(stored["read_at"]) == matched.now
    assert read("Hand Linked")["source"] == "discogs"
    assert read("Tidewater") is None and read("Unheard") is None and read("Nobody") is None
    # Wikipedia does not answer 90 days later: the text and its date stay.
    answers[wikidata_url("Q42")] = None
    matched.now = matched.start + timedelta(days=91)
    for _artist in range(5):
        reader.process_next(worker_id="lane")
    assert read("Velnar") == stored
    discogs.asked.clear()

    # A matched artist's Discogs identity queues nothing: its text comes with its MusicBrainz page. Once the match
    # ends, the artist waits for its Discogs profile (0629).
    waiting = "select due_at from integration.artist_biographies where subject_kind = 'discogs' and subject_id = '92'"
    _discogs_identity(matched, "Tidewater", 92)
    assert matched.sql(waiting) == []
    matched.match("Tidewater", None, "not_found")
    assert matched.sql(waiting)[0]["due_at"] is not None
    matched.now += timedelta(hours=1)
    reader.process_next(worker_id="lane")
    assert discogs.asked == [92] and read("Tidewater")["source"] == "discogs"

    # A matched artist without a text is looked up again once its certain Discogs identity is found (0629).
    again = "select due_at from integration.artist_biographies where subject_kind = 'musicbrainz' and subject_id = %s"
    assert matched.sql(again, (ADA,))[0]["due_at"] > datetime.now(timezone.utc) + timedelta(days=30)
    _discogs_identity(matched, "Ada Birk", 93)
    assert matched.sql(again, (ADA,))[0]["due_at"] < datetime.now(timezone.utc) + timedelta(minutes=1)


def _with_a_member_of_its_own(monkeypatch, *more):
    """Tidewater's page names Cy Drum, who is no member of Velnar: a web page that names Cy Drum gives Tidewater's
    lineup, and says of the members it leaves out that they are not on the album. ``more``: further members."""
    monkeypatch.setitem(PAGES, TIDE, {**PAGES[TIDE], "relations": [
        *PAGES[TIDE]["relations"], *more, wire(8, "member of band", "backward", "Cy Drum", begin="1999")]})
    monkeypatch.setitem(PAGES, mbid(8), {"id": mbid(8), "name": "Cy Drum", "type": "Person", "relations": [
        wire(4, "member of band", "forward", "Tidewater", begin="1999")]})


def _keep_lineups(family):
    """The worker's step until no album waits: (album, member) -> (state, source)."""
    step = AlbumMemberPresence(family.config, connect=family.connect)
    for _step in range(20):
        if not step.process_next(worker_id="lane")["processed"]:
            break
    assert family.sql("select 1 from library.album_member_presence_queue") == []
    return {(row["album_key"], str(row["artist_mbid"])): (row["state"], row["source"]) for row in family.sql(
        "select album_key, artist_mbid, state, source from library.album_member_presence")}


def test_the_albums_own_lineup_decides_who_of_the_band_is_on_it(matched):
    matched.read_all()
    album = matched.sql("select album_key from library.local_albums where artist_id = %s",
                        (matched.ids["Velnar"],))[0]["album_key"]
    kept = _keep_lineups(matched)
    assert {person for key, person in kept if key == album} == {ADA, BO}, "no guest, and nobody of another band"
    assert {source for _state, source in kept.values()} <= {"membership_years", "none"}
    assert kept[(album, BO)] == ("unknown", "none"), "a membership without years says nothing of an album"

    # A web page proven to be the album names its lineup: who is not in it is not on the album.
    matched.sql("""insert into library.web_release_pages (library_id, album_key, url, site, lineup, proves_album,
                     observed_at) values (%s, %s, 'https://pages.invalid/first', 'pages.invalid', %s::jsonb, true, now())""",
                (matched.library_id, album, json.dumps([{"name": "BO FALK", "role": "bass"}, {"name": "Cy Drum", "role": "drums"}])), url=matched.setup_url)
    kept = _keep_lineups(matched)
    assert (kept[(album, ADA)], kept[(album, BO)]) == (("not_on", "web_lineup"), ("on", "web_lineup"))
    shown = matched.view("Ada Birk")
    assert album not in {item["key"] for group in shown["family_artist_groups"] for item in group["albums"]}
    assert (_cards(shown)["Velnar"]["albums_on"], _cards(shown)["Velnar"]["albums_total"]) == (0, 1)

    # The release's own performer credits outrank the page.
    group, release = mbid(70), mbid(71)
    matched.sql("insert into integration.musicbrainz_release_groups (mbid, title, first_release_date, refreshed_at)"
                " values (%s, 'First Record', '1985', now())", (group,), url=matched.setup_url)
    matched.sql("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
                " values (%s, %s, 'First Record', now())", (release, group), url=matched.setup_url)
    matched.sql("""insert into library.local_album_musicbrainz_releases (library_id, album_key, state,
                     release_group_mbid, release_mbid, matcher_version, observed_at)
                   values (%s, %s, 'release', %s, %s, 1, now())
                   on conflict (library_id, album_key) do update set state = 'release', diagnostic = null,
                     release_group_mbid = excluded.release_group_mbid, release_mbid = excluded.release_mbid""",
                (matched.library_id, album, group, release), url=matched.setup_url)
    def read(performers, lineup_credits, taken_roles=()):
        """What the track identity reader stores with a release it has read."""
        with matched.connect(matched.url) as connection:
            store_release_performers(connection, release=release, taken_roles=taken_roles,
                                     lineup_credits=lineup_credits, now=datetime.now(timezone.utc), performers=[
                                         {"mbid": person, "guest": False, "tracks": 3} for person in performers])
            connection.commit()

    assert _keep_lineups(matched)[(album, ADA)] == ("not_on", "web_lineup"), "an unread release decides nothing"
    # One member credited is on it; one credit is no lineup, so the page still answers for the other.
    read([ADA], 1)
    kept = _keep_lineups(matched)
    assert (kept[(album, ADA)], kept[(album, BO)]) == (("on", "musicbrainz_credits"), ("on", "web_lineup"))
    shown = matched.view("Ada Birk")
    assert album in {item["key"] for group in shown["family_artist_groups"] for item in group["albums"]}

    # A release without a lineup hands the answer back; with no page left, the years decide (1985, in 1980-1989).
    read([], 0)
    matched.sql("delete from library.web_release_pages where album_key = %s", (album,), url=matched.setup_url)
    kept = _keep_lineups(matched)
    assert (kept[(album, ADA)], kept[(album, BO)]) == (("on", "membership_years"), ("unknown", "none"))

    # The album's original year is its release group's: a changed year is compared again (0628), a day within the
    # same year is not.
    def original(date):
        matched.sql("update integration.musicbrainz_release_groups set first_release_date = %s where mbid = %s",
                    (date, group), url=matched.setup_url)
        return [row["album_key"] for row in matched.sql("select album_key from library.album_member_presence_queue")]

    assert original("1985-06-01") == []
    assert original("1991") == [album]
    assert _keep_lineups(matched)[(album, ADA)] == ("not_on", "membership_years"), "she left in 1989"


@pytest.mark.parametrize("title", ["Second Name", "Later Record"], ids=["a new title", "onto another album"])
def test_a_renamed_albums_lineup_is_worked_out_again_for_the_row_its_files_go_to(matched, title):
    """The rows of the emptied album go with it (empty_local_album_retirement.ALBUM_CHILD_TABLES); the album the files
    are in now has its own, from stored facts."""
    later = {**matched.fixture.entry("Folk/Velnar/Later/01.flac", artist="Velnar", album="Later Record"),
             "album_artist": "Velnar"}
    matched.fixture.seed(*matched.entries, later)
    matched.read_all()

    def rows():
        kept = {}
        for (album, person), answer in _keep_lineups(matched).items():
            kept.setdefault(album, {})[person] = answer
        return kept

    def key(name):
        found = matched.sql("select album_key from library.local_albums where title = %s", (name,))
        return found[0]["album_key"] if found else None

    old, before = key("First Record"), rows()
    assert before[old] and set(before[old]) == set(before[key("Later Record")])
    [entry] = [entry for entry in matched.entries if entry["album"] == "First Record"]
    matched.fixture.adapter.persist_structural_tag_edit(
        changed_paths={entry["path"]}, previous_file_entries={entry["path"]: dict(entry)},
        updated_file_entries={entry["path"]: {**entry, "album": title}},
        changed_field_names={"album"}, rebuild_relation_projection=True)
    after = rows()
    assert key("First Record") is None and old not in after
    assert after[key(title)] == before[old]


def test_a_person_only_inside_bands_opens_like_an_artist_with_the_albums_they_are_on(matched):
    """Bo Falk has no album of his own: he is of Velnar (no years) and Tidewater (since 1999), and was of a band
    the library does not have."""
    matched.read_all()
    assert matched.view("Bo Falk")["artist_family"]["cards"] == [], "no lineup is worked out yet: nobody to open"
    _keep_lineups(matched)
    band = _cards(matched.view())
    assert band["Bo Falk"]["albums_page"] and not band["Bo Falk"]["in_library"]
    assert not band["Ada Birk"]["albums_page"], "an artist of the library is opened as that artist"

    page = matched.view("bo falk")
    assert page["selected_artist"] == "bo falk" and page["primary_artist_groups"] == []
    assert page["artist_family"]["person"] is True and matched.view()["artist_family"]["person"] is False
    cards = _cards(page)
    assert list(cards) == ["Tidewater", "Velnar", "Old Harbour"]
    assert (cards["Tidewater"]["reasons"], cards["Velnar"]["reasons"]) == (["Member, since 1999"], ["Member"])
    assert not cards["Old Harbour"]["in_library"] and cards["Old Harbour"]["reasons"] == ["Former member, 1990–1995"]
    assert sorted(page["related_artists"]) == ["Tidewater", "Velnar"]
    albums = {group["artist"]: [album["name"] for album in group["albums"]] for group in page["family_artist_groups"]}
    assert albums == {"Tidewater": ["Calm"], "Velnar": ["First Record"]}, "no years and no lineup: the album stays"

    # A lineup that does not name him takes the album off his page, and the band's card says so.
    album = matched.sql("select album_key from library.local_albums where artist_id = %s",
                        (matched.ids["Velnar"],))[0]["album_key"]
    matched.sql("""insert into library.web_release_pages (library_id, album_key, url, site, lineup, proves_album,
                     observed_at) values (%s, %s, 'https://pages.invalid/first', 'pages.invalid', %s::jsonb, true, now())""",
                (matched.library_id, album, json.dumps([{"name": "Ada Birk", "role": "voice"}, {"name": "Cy Drum", "role": "drums"}])), url=matched.setup_url)
    _keep_lineups(matched)
    page = matched.view("Bo Falk")
    assert [group["artist"] for group in page["family_artist_groups"]] == ["Tidewater"]
    assert (_cards(page)["Velnar"]["albums_on"], _cards(page)["Velnar"]["albums_total"]) == (0, 1)
    assert _cards(page)["Velnar"]["reasons"] == ["Member"]

    # Somebody whose own page was never read is known through the bands that name him: no band beyond the library's.
    matched.sql("delete from integration.musicbrainz_artist_relationships where artist_mbid = %s", (BO,),
                url=matched.setup_url)
    matched.sql("update integration.musicbrainz_family_artists set read_at = null where mbid = %s", (BO,),
                url=matched.setup_url)
    unread = matched.view("Bo Falk")
    assert list(_cards(unread)) == ["Tidewater", "Velnar"] and not unread["artist_family"]["pending"]

    # A member whose name an artist of the library has, or another person on its albums, has no link: the name
    # would open somebody else.
    matched.sql("insert into library.local_artists (library_id, artist_key, name, sort_name) values (%s, 'bo falk', 'bo falk', 'bo falk')",
                (matched.library_id,), url=matched.setup_url)
    assert not _cards(matched.view())["Bo Falk"]["albums_page"]
    matched.sql("delete from library.local_artists where library_id = %s and artist_key = 'bo falk'",
                (matched.library_id,), url=matched.setup_url)
    assert _cards(matched.view())["Bo Falk"]["albums_page"]
    matched.sql("""with namesake as (
                     insert into integration.musicbrainz_family_artists (mbid, name, complete)
                     values ('00000000-0000-4000-9000-00000000b0b0', 'BO FALK', false) returning mbid)
                   insert into library.album_member_presence (library_id, album_key, artist_mbid, state, source)
                   select %s, %s, mbid, 'unknown', 'none' from namesake""", (matched.library_id, album),
                url=matched.setup_url)
    assert not _cards(matched.view())["Bo Falk"]["albums_page"]
    matched.sql("delete from integration.musicbrainz_family_artists where mbid = '00000000-0000-4000-9000-00000000b0b0'",
                url=matched.setup_url)
    matched.sql("delete from library.album_member_presence where artist_mbid = '00000000-0000-4000-9000-00000000b0b0'",
                url=matched.setup_url)

    # A guest is of no band, and a name nobody has is nobody.
    for name in ("Gil Guest", "Nobody At All"):
        assert matched.view(name)["artist_family"]["cards"] == []
    # Once the library has an artist matched to him, that artist is the page.
    matched.match("Unheard", BO)
    owned = matched.view("Bo Falk")["artist_family"]
    assert owned["cards"] == [] and owned["person"] is False


def test_a_person_is_found_by_the_name_and_member_indexes(matched):
    matched.read_all()
    _keep_lineups(matched)
    with matched.connect(matched.setup_url) as connection:
        connection.execute("set local enable_seqscan = off")
        plan = str(connection.execute("explain (format json) " + _FIND_PERSON, {"keys": ["bo falk"]}).fetchone())
        connection.rollback()
    for index in ("musicbrainz_family_artists_name_idx", "musicbrainz_family_artists_native_name_idx",
                  "album_member_presence_member_idx"):
        assert index in plan, (index, plan)

    def statements(artist):
        with matched.connect(matched.url) as connection:
            asked = []

            class Counting:
                def execute(self, sql, params=None):
                    asked.append(sql)
                    return connection.execute(sql, params)

            load_artist_family(Counting(), artist)
        return len(asked)

    small = statements("Bo Falk")
    matched.sql("""insert into integration.musicbrainz_family_artists (mbid, name, read_at, due_at, complete)
                   select ('00000000-0000-4000-9000-' || lpad(n::text, 12, '0'))::uuid, 'Filler ' || n, now(), now(), true
                   from generate_series(1, 5000) n""")
    assert statements("Bo Falk") == small <= 8, "the same reads whatever the number of known artists"


def test_the_lineup_step_reads_one_album_by_key_and_takes_one_lane_at_a_time(matched):
    matched.read_all()
    _keep_lineups(matched)
    album = matched.sql("select album_key from library.local_albums where artist_id = %s",
                        (matched.ids["Velnar"],))[0]["album_key"]
    matched.sql("select library.queue_album_member_presence(%s, %s)", (matched.library_id, [album, album]))
    assert len(matched.sql("select 1 from library.album_member_presence_queue")) == 1
    with matched.connect(matched.url) as other:
        other.execute("select pg_advisory_xact_lock(hashtext('album-haven:album-member-presence'))")
        busy = AlbumMemberPresence(matched.config, connect=matched.connect).process_next(worker_id="second")
        assert busy == {"processed": False, "state": "idle", "job_kind": "album_member_presence"}
        other.rollback()
    assert len(matched.sql("select 1 from library.album_member_presence_queue")) == 1
    # A scan or a save that writes the album's row back as it was queues nothing; a changed year does.
    _keep_lineups(matched)
    matched.sql("update library.local_albums set artist_id = artist_id, release_year = release_year",
                url=matched.setup_url)
    assert matched.sql("select 1 from library.album_member_presence_queue") == []
    matched.sql("update library.local_albums set release_year = coalesce(release_year, 1990) + 1 where album_key = %s",
                (album,), url=matched.setup_url)
    assert [row["album_key"] for row in matched.sql("select album_key from library.album_member_presence_queue")] \
        == [album]


def test_an_album_that_cannot_be_worked_out_is_tried_again_then_left_until_its_evidence_changes(matched, monkeypatch):
    from music_app.services import album_lineup_postgres as lineups

    matched.read_all()
    kept = _keep_lineups(matched)
    album = matched.sql("select album_key from library.local_albums where artist_id = %s",
                        (matched.ids["Velnar"],))[0]["album_key"]
    queue = "select library.queue_album_member_presence(%s, %s)"
    waiting = "select attempts from library.album_member_presence_queue order by id"
    keep_album = lineups.keep_album

    def broken(connection, *, album_key, **rest):
        if album_key == album:
            connection.execute("select 1 / 0")
        keep_album(connection, album_key=album_key, **rest)

    monkeypatch.setattr(lineups, "keep_album", broken)
    step = AlbumMemberPresence(matched.config, connect=matched.connect)
    matched.sql(queue, (matched.library_id, [album]))
    attempts = []
    for _attempt in range(lineups.MAX_ATTEMPTS):
        step.process_next(worker_id="lane")
        attempts.append([row["attempts"] for row in matched.sql(waiting)])
    assert attempts == [[1], [2], []], "behind the others twice, then left as it was"
    # A change made since a failed attempt is new evidence: the attempts start again.
    matched.sql("insert into library.album_member_presence_queue (library_id, album_key, attempts) values (%s, %s, 2)",
                (matched.library_id, album), url=matched.setup_url)
    matched.sql(queue, (matched.library_id, [album]))
    step.process_next(worker_id="lane")
    assert [row["attempts"] for row in matched.sql(waiting)] == [1]
    monkeypatch.undo()
    assert _keep_lineups(matched) == kept, "what was stored stayed, and the album is worked out once it can be"


def test_the_first_fill_of_the_lineups_is_counted_and_closes(matched):
    albums = matched.sql("select count(*) as albums from library.local_albums")[0]["albums"]
    # The migration's own statement, as on a library that has albums when it is applied.
    matched.sql("delete from library.album_member_presence_queue", url=matched.setup_url)
    matched.sql("""with queued as (
                     insert into library.album_member_presence_queue (library_id, album_key)
                     select library_id, album_key from library.local_albums returning id, library_id)
                   insert into library.album_member_presence_fill (library_id, total, last_queue_id)
                   select library_id, count(*), max(id) from queued group by library_id
                   on conflict (library_id) do update set total = excluded.total,
                     last_queue_id = excluded.last_queue_id, completed_at = null""", url=matched.setup_url)
    reported = []
    step = AlbumMemberPresence(matched.config, connect=matched.connect, progress=reported.append)
    from music_app.services.album_lineup_postgres import ALBUMS_PER_STEP

    assert albums <= ALBUMS_PER_STEP
    step.process_next(worker_id="lane")
    assert reported[-1] == {"album_lineup_fill_in_progress": False, "album_lineup_fill_checked": 0,
                            "album_lineup_fill_total": 0}
    assert matched.sql("select total, completed_at is not null as done from library.album_member_presence_fill") \
        == [{"total": albums, "done": True}]


def test_a_band_page_keeps_an_album_any_shared_member_is_on_and_all_albums_shows_the_rest(matched, monkeypatch):
    # Two of the band's members also play in Tidewater.
    monkeypatch.setitem(PAGES, ADA, {**PAGES[ADA], "relations": [
        *PAGES[ADA]["relations"], wire(4, "member of band", "forward", "Tidewater", begin="1999")]})
    _with_a_member_of_its_own(monkeypatch, wire(2, "member of band", "backward", "Ada Birk", begin="1999"))
    matched.read_all()
    calm = matched.sql("select album_key from library.local_albums where artist_id = %s",
                       (matched.ids["Tidewater"],))[0]["album_key"]

    def lineup(page, *names):
        """A web page proven to be the album names its whole lineup."""
        matched.sql("delete from library.web_release_pages where album_key = %s", (calm,), url=matched.setup_url)
        matched.sql("""insert into library.web_release_pages (library_id, album_key, url, site, lineup, proves_album,
                         observed_at) values (%s, %s, %s, 'pages.invalid', %s::jsonb, true, now())""",
                    (matched.library_id, calm, f"https://pages.invalid/{page}",
                     json.dumps([{"name": name, "role": "bass"} for name in names])), url=matched.setup_url)
        kept = _keep_lineups(matched)
        return kept[(calm, ADA)][0], kept[(calm, BO)][0]

    def page(**choice):
        shown = matched.browse.build_selected_artist_payload(query_params={"artist": "Velnar", **choice})
        card = _cards(shown)["Tidewater"]
        return (calm in {item["key"] for group in shown["family_artist_groups"] for item in group["albums"]},
                (card["albums_on"], card["albums_total"]))

    assert lineup("one", "Bo Falk", "Cy Drum") == ("not_on", "on")
    assert page() == (True, (None, None)), "one of the two shared members is on it"
    assert lineup("two", "Cy Drum", "Di Keys") == ("not_on", "not_on")
    assert page() == (False, (0, 1)), "neither is on it"
    assert page(family_albums="all") == (True, (None, None)), "every album, and nothing to count"
    assert page() == (False, (0, 1)), "the choice is the request's, not a stored state"


def test_albums_an_artist_is_only_a_guest_on_are_never_family_and_never_counted(matched, monkeypatch):
    """Tidewater is family of Velnar. It is a guest on an album of Unheard by a corrected credit, which stores nothing,
    and on one of Hand Linked by a stored one: both are on its own page, and nowhere in a family."""
    _with_a_member_of_its_own(monkeypatch)
    matched.read_all()
    links = matched.keep_links()

    def page(artist):
        shown = matched.view(artist)
        return {
            "own": sorted(album["name"] for group in shown["primary_artist_groups"] for album in group["albums"]),
            "family": {group["artist"]: sorted(album["name"] for album in group["albums"])
                       for group in shown["family_artist_groups"]},
            "related": sorted(shown["related_artists"]), "cards": _cards(shown), "count": shown["album_count"]}

    others = ("Velnar", "Unheard", "Hand Linked", "Ada Birk")
    before = {artist: page(artist) for artist in (*others, "Tidewater")}
    assert before["Velnar"]["family"]["Tidewater"] == ["Calm"]
    assert before["Tidewater"]["own"] == ["Calm"]

    corrected = matched.sql("""update library.local_tracks set corrected_artist = 'Unheard feat. Tidewater'
                               where album_id in (select id from library.local_albums where artist_id = %s) returning id""",
                            (matched.ids["Unheard"],), url=matched.setup_url)
    assert len(corrected) == 1
    matched.sql("""insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind)
                   select library_id, id, %s, 'featured_track_artist' from library.local_albums where artist_id = %s""",
                (matched.ids["Tidewater"], matched.ids["Hand Linked"]), url=matched.setup_url)

    guest = page("Tidewater")
    assert guest["own"] == ["Calm", "Own Record", "Unheard Record"], "its own page shows where it is a guest"
    assert guest["count"] == before["Tidewater"]["count"] + 2
    for part in ("family", "related", "cards"):
        assert guest[part] == before["Tidewater"][part], "whom it is a guest of is no family of its"
    assert {artist: page(artist) for artist in others} == {artist: before[artist] for artist in others}
    assert matched.keep_links() == links

    # With no album of its own left for the band's members, the guest albums neither show nor count.
    calm = matched.sql("select album_key from library.local_albums where artist_id = %s",
                       (matched.ids["Tidewater"],))[0]["album_key"]
    matched.sql("""insert into library.web_release_pages (library_id, album_key, url, site, lineup, proves_album,
                     observed_at) values (%s, %s, 'https://pages.invalid/calm', 'pages.invalid', %s::jsonb, true, now())""",
                (matched.library_id, calm, json.dumps([{"name": name, "role": "bass"} for name in ("Cy Drum", "Di Keys")])),
                url=matched.setup_url)
    _keep_lineups(matched)
    band = page("Velnar")
    assert "Tidewater" not in band["family"] and "Tidewater" not in band["related"]
    assert (band["cards"]["Tidewater"]["albums_on"], band["cards"]["Tidewater"]["albums_total"]) == (0, 1)
    every = matched.browse.build_selected_artist_payload(query_params={"artist": "Velnar", "family_albums": "all"})
    assert {group["artist"]: [album["name"] for album in group["albums"]] for group in every["family_artist_groups"]}[
        "Tidewater"] == ["Calm"], "\"All albums\" adds the band's own albums, never one it is a guest on"
    assert every["album_count"] == before["Velnar"]["count"]
