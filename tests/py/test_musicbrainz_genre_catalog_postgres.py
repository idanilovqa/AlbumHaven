"""MusicBrainz's genre list and per-tag classification (0412) on real isolated PostgreSQL.

The list is stored as rows by an explicit refresh job; each tag is classified once, by key, when an
enrichment write first stores it, and a reviewed class always beats the computed one. Nothing here
calls MusicBrainz: the refresh job reads a fake mirror.
"""
from __future__ import annotations

from datetime import datetime, timezone
import uuid

import pytest

from music_app.services.musicbrainz_genre_catalog_postgres import MusicBrainzGenreCatalogPostgres
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_artist_migration_postgres import (
    _apply_pre_delivery_migrations,
    _dedicated_database_urls_or_skip,
    _drop_application_schemas,
    apply_delivery_migrations,
    leave_setup_database_migrated,  # noqa: F401 - module fixture
)

pytestmark = pytest.mark.usefixtures("leave_setup_database_migrated")

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
GENRES = [
    ("jazz", None), ("rock", None), ("pop rock", None), ("progressive rock", None), ("jazz fusion", "fusion"),
    ("blues", None), ("hip hop", None), ("synth-pop", None), ("central asian throat singing", None),
]


def _mbid(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"genre:{name}"))


class FakeMirror:
    """Answers genre/all pages and each genre's aliases from GENRES."""

    def __init__(self, genres=GENRES, page_size=4):
        self.genres = genres
        self.page_size = page_size
        self.pages = 0

    def list_genres(self, *, offset, limit):
        self.pages += 1
        rows = self.genres[offset:offset + min(limit, self.page_size)]
        return {"classification": "complete", "count": len(self.genres), "genres": [
            {"id": _mbid(name), "name": name, "disambiguation": "", "aliases": [alias] if alias else []}
            for name, alias in rows
        ]}


def _setup(monkeypatch):
    setup_url, _runtime = _dedicated_database_urls_or_skip(monkeypatch)
    _drop_application_schemas(setup_url)
    _apply_pre_delivery_migrations(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        apply_delivery_migrations(connection)
    catalog = MusicBrainzGenreCatalogPostgres(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    return setup_url, catalog


def _classify(setup_url, tag):
    with isolatedPostgres._connect(setup_url) as connection:
        row = connection.execute("select * from integration.classify_musicbrainz_tag(%s)", (tag,)).fetchone()
    return row["tag_class"], row["genre_name"], row["rule"]


def _store_artist_tags(setup_url, artist_name, tags):
    artist = str(uuid.uuid5(uuid.NAMESPACE_URL, f"artist:{artist_name}"))
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
            " values (%s, %s, %s) on conflict do nothing", (artist, artist_name, NOW))
        connection.execute("delete from integration.musicbrainz_artist_tags where artist_mbid = %s", (artist,))
        connection.execute(
            "insert into integration.musicbrainz_artist_tags (artist_mbid, tag_name, tag_normalized, vote_count, is_genre,"
            " provenance, observed_at) select %s, name, name, 1, false, 'musicbrainz', %s from unnest(%s::text[]) name",
            (artist, NOW, tags))


def _classes(setup_url):
    """The classes of the tags a test stored: 0412's reviewed seed rows are left out unless stored."""
    with isolatedPostgres._connect(setup_url) as connection:
        return {row["tag_normalized"]: (row["tag_class"], row["genre_name"]) for row in connection.execute(
            "select tag_normalized, tag_class, genre_name from integration.musicbrainz_tag_classes classes"
            " where classes.reviewed_class is null or exists (select 1 from integration.musicbrainz_artist_tags tags"
            " where tags.tag_normalized = classes.tag_normalized)").fetchall()}


def test_the_refresh_job_stores_the_list_as_rows_and_drops_genres_musicbrainz_no_longer_lists(monkeypatch):
    setup_url, catalog = _setup(monkeypatch)
    progress = []

    result = catalog.refresh(FakeMirror(), now=NOW, progress=progress.append)

    assert result["genres"] == len(GENRES)
    with isolatedPostgres._connect(setup_url) as connection:
        names = [row["name"] for row in connection.execute(
            "select name from integration.musicbrainz_genres order by name").fetchall()]
        aliases = connection.execute("select alias from integration.musicbrainz_genre_aliases").fetchall()
        state = connection.execute("select * from integration.musicbrainz_genre_catalog_state").fetchone()
    assert names == sorted(name for name, _ in GENRES)
    assert [row["alias"] for row in aliases] == ["fusion"]
    assert state["genre_count"] == len(GENRES) and state["genres_refreshed_at"] == NOW
    assert progress and progress[-1]["phase"] == "done"

    catalog.refresh(FakeMirror(GENRES[1:]), now=NOW, progress=progress.append)
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select count(*) from integration.musicbrainz_genres where name = 'jazz'").fetchone()["count"] == 0


@pytest.mark.parametrize(("tag", "expected"), [
    ("Jazz", ("genre", "jazz", "official")),
    ("Pop/Rock", ("genre", "pop rock", "official")),
    ("synthpop", ("genre", "synth-pop", "official")),
    ("prog rock", ("genre", "progressive rock", "official")),
    ("fusion", ("genre", "jazz fusion", "alias")),
    ("jazz and blues", ("genre", None, "compound")),
    ("russian rock", ("genre", None, "genre word")),
    ("2008 universal fire victim", ("junk", None, "year")),
    ("united kingdom", ("junk", None, "place")),
    ("film composer", ("junk", None, "role")),
    ("melancholic", ("mood", None, "mood")),
    ("qzx-unheard-tag", ("unclassified", None, None)),
])
def test_each_rule_classifies_a_tag_by_key(monkeypatch, tag, expected):
    setup_url, catalog = _setup(monkeypatch)
    catalog.refresh(FakeMirror(), now=NOW)

    assert _classify(setup_url, tag) == expected


def test_a_stored_artist_tag_is_classified_once_by_key_and_a_review_survives_writes_and_refreshes(monkeypatch):
    setup_url, catalog = _setup(monkeypatch)
    catalog.refresh(FakeMirror(), now=NOW)

    _store_artist_tags(setup_url, "Amberline", ["jazz", "british", "qzx-unheard-tag"])
    assert _classes(setup_url) == {
        "jazz": ("genre", "jazz"), "british": ("junk", None), "qzx-unheard-tag": ("unclassified", None)}

    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "update integration.musicbrainz_tag_classes set reviewed_class = 'genre' where tag_normalized = 'qzx-unheard-tag'")
    # The artist's tags are replaced on its next refresh, and another artist stores one of them.
    _store_artist_tags(setup_url, "Amberline", ["jazz", "qzx-unheard-tag"])
    _store_artist_tags(setup_url, "Harborfield", ["qzx-unheard-tag", "fusion"])
    catalog.refresh(FakeMirror(), now=NOW)

    assert _classes(setup_url) == {
        "jazz": ("genre", "jazz"), "british": ("junk", None), "qzx-unheard-tag": ("genre", None),
        "fusion": ("genre", "jazz fusion")}


def test_the_refresh_job_reclassifies_every_stored_tag_against_the_new_list_with_progress(monkeypatch):
    setup_url, catalog = _setup(monkeypatch)
    # Before any list is stored, only the word map applies: both are genres, named by no official genre.
    _store_artist_tags(setup_url, "Amberline", ["jazz", "fusion"])
    assert _classes(setup_url) == {"jazz": ("genre", None), "fusion": ("genre", None)}
    progress = []

    with isolatedPostgres._connect(setup_url) as connection:
        seeded = connection.execute(
            "select count(*) from integration.musicbrainz_tag_classes where reviewed_class is not null").fetchone()["count"]

    result = catalog.refresh(FakeMirror(), now=NOW, progress=progress.append, batch_size=100)

    # Every stored tag, the two stored here and 0412's reviewed seed rows, in keyed batches.
    assert result["tags"] == seeded + 2
    assert _classes(setup_url) == {"jazz": ("genre", "jazz"), "fusion": ("genre", "jazz fusion")}
    steps = [step["done"] for step in progress if step["phase"] == "tags"]
    assert steps == sorted(steps) and steps[-1] == seeded + 2 and len(steps) == -(-(seeded + 2) // 100)
    with isolatedPostgres._connect(setup_url) as connection:
        state = connection.execute("select * from integration.musicbrainz_genre_catalog_state").fetchone()
    assert state["tag_count"] == seeded + 2 and state["tags_classified_at"] == NOW


def test_release_group_tags_are_classified_by_key_when_inserted_or_changed(monkeypatch):
    setup_url, catalog = _setup(monkeypatch)
    catalog.refresh(FakeMirror(), now=NOW)
    group = str(uuid.uuid5(uuid.NAMESPACE_URL, "group:Cedar Lines"))
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into integration.musicbrainz_release_groups (mbid, title, tags, refreshed_at)"
            " values (%s, 'Cedar Lines', %s::jsonb, %s)",
            (group, '[{"name": "Jazz", "count": 3}, {"name": "Melancholic", "count": 1}]', NOW))
    assert _classes(setup_url) == {"jazz": ("genre", "jazz"), "melancholic": ("mood", None)}

    with isolatedPostgres._connect(setup_url) as connection:
        # An update that leaves the tags as they were classifies nothing new.
        connection.execute("delete from integration.musicbrainz_tag_classes where tag_normalized = 'jazz'")
        connection.execute("update integration.musicbrainz_release_groups set title = 'Cedar Lines.' where mbid = %s",
                           (group,))
    assert _classes(setup_url) == {"melancholic": ("mood", None)}

    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update integration.musicbrainz_release_groups set tags = %s::jsonb where mbid = %s",
                           ('[{"name": "Jazz", "count": 3}, {"name": "British", "count": 1}]', group))
    assert _classes(setup_url) == {
        "jazz": ("genre", "jazz"), "melancholic": ("mood", None), "british": ("junk", None)}


def test_a_reviewed_seed_row_decides_its_tag_and_survives_the_refresh_job(monkeypatch):
    setup_url, catalog = _setup(monkeypatch)
    # Seeded by 0412: "neoprog" is a reviewed genre, "introspective" a reviewed mood, and "vocal music",
    # which the rules call a role, is overridden to genre.
    _store_artist_tags(setup_url, "Amberline", ["neoprog", "introspective", "vocal music"])
    catalog.refresh(FakeMirror(), now=NOW)

    classes = _classes(setup_url)
    assert {tag: classes[tag] for tag in ("neoprog", "introspective", "vocal music")} == {
        "neoprog": ("genre", None), "introspective": ("mood", None), "vocal music": ("genre", None)}
    with isolatedPostgres._connect(setup_url) as connection:
        row = connection.execute(
            "select computed_class from integration.musicbrainz_tag_classes where tag_normalized = 'vocal music'"
        ).fetchone()
    assert row["computed_class"] == "junk"
