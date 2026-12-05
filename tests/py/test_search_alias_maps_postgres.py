"""Search reads artist aliases by key (owner, 2026-12-04): the aliases its query can match, then those of the names
its rows, family and chips show. These live cases hold it to the answers the whole alias map gave."""
from __future__ import annotations

import json

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

COMPARED_KEYS = (
    "artist_groups", "primary_artist_groups", "family_artist_groups", "selected_artist",
    "artists_sidebar", "album_count", "artist_count", "search_context", "exact_artist_match",
)


@pytest.fixture
def library(watcher_repair_inventory):
    from music_app.services import library_browse_postgres as browse
    from music_app.services import relation_projection_postgres as relations

    fixture = watcher_repair_inventory
    entries = []
    for path, artist, album in (
        # Alias family: spelling variants of one artist.
        ("Owner/First/01.flac", "Owner", "First Record"),
        ("Owner/Second/01.flac", "OWNER.", "Second Record"),
        # Accents fold.
        ("Sigur Ros/Takk/01.flac", "Sigur Rós", "Takk"),
        ("Sigur Ros/Agaetis/01.flac", "Sigur Ros", "Agaetis Byrjun"),
        # A family: a project of one artist shares its folder.
        ("Rhapsody/Era/Joint/01.flac", "Luca Turilli's Rhapsody", "Joint"),
        ("Rhapsody/Era/Solo/01.flac", "Rhapsody", "Solo"),
        # Multi-family chips: a collaboration of two artists who also record alone.
        ("Alpha/Alone/01.flac", "Alpha", "Alpha Alone"),
        ("Beta/Alone/01.flac", "Beta", "Beta Alone"),
        ("Alpha/Together/01.flac", "Alpha & Beta", "Together"),
        ("Unrelated/Third/01.flac", "Unrelated", "Third"),
    ):
        entry = fixture.entry(path, artist=artist, album=album)
        entry["album_artist"] = artist
        entries.append(entry)
    fixture.seed(*entries)
    assert relations.ensure_relation_projection_ready(fixture.config, connect=isolatedPostgres._connect).get("ready")
    fixture.repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    return fixture


def _compared(payload):
    return json.dumps({key: payload.get(key) for key in COMPARED_KEYS}, sort_keys=True, default=str)


@pytest.mark.parametrize("query", [
    "owner", "OWNER.", "sigur ros", "Sigur Rós", "rós", "rhapsody", "luca turilli", "rapsody",
    "alpha", "beta", "alpha & beta", "Together", "First Record", "stream of poassion", "%", "be_a",
])
def test_live_a_search_with_keyed_aliases_answers_as_the_whole_alias_map_did(library, monkeypatch, query):
    repository = library.repository
    keyed = repository.build_search_payload(query_params={"q": query, "surface": "albums"})
    with monkeypatch.context() as whole:
        whole.setattr(
            repository, "_load_search_alias_maps",
            lambda _query, **kwargs: repository._load_relation_alias_maps(**kwargs),
        )
        expected = repository.build_search_payload(query_params={"q": query, "surface": "albums"})
    assert _compared(keyed) == _compared(expected)


def test_live_a_search_reads_only_the_aliases_it_shows(library, monkeypatch):
    """Counted: a search never loads the whole map, and reads the names it needs in a bounded number of keyed reads."""
    from music_app.services import search_alias_maps

    repository = library.repository
    monkeypatch.setattr(repository, "_load_relation_alias_maps",
                        lambda **_kwargs: pytest.fail("a search loaded the whole alias map"))
    loaded = []
    original = repository._load_search_alias_maps

    def recording(query, **kwargs):
        maps = original(query, **kwargs)
        loaded.append(maps)
        return maps

    monkeypatch.setattr(repository, "_load_search_alias_maps", recording)
    reads = []
    original_read = search_alias_maps.KeyedAliasMaps._read
    monkeypatch.setattr(search_alias_maps.KeyedAliasMaps, "_read",
                        lambda self, **kwargs: reads.append(kwargs) or original_read(self, **kwargs))

    repository.build_search_payload(query_params={"q": "sigur ros", "surface": "albums"})

    with isolatedPostgres._connect(library.setup_url) as connection:
        whole = connection.execute(
            """select count(*) as names from library.local_relation_projection_entries
               where section in ('alias_to_canonical', 'canonical_to_aliases')"""
        ).fetchone()["names"]
    assert loaded and all("keyed_alias_maps" in maps for maps in loaded), "search took the whole-map path"
    held = {name for maps in loaded for name in (*maps["alias_to_canonical"], *maps["canonical_to_aliases"])}
    assert len(held) < whole, (held, whole)
    assert len(reads) <= 8, reads
