"""Every request reads artist aliases by key (owner, 2026-12-04, "this round": no request path loads or caches the
whole alias map; BI-18). Each path is held to the answer the whole alias map gave, and counted: it never loads it."""
from __future__ import annotations

import json

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

_ROWS = (
    # Alias family: spelling variants of one artist, one of them on a file with problems to suggest from.
    ("Owner/First/01.flac", "Owner", "First Record"),
    ("Owner/Second/01.flac", "OWNER.", "Second Record"),
    # Accents fold.
    ("Sigur Ros/Takk/01.flac", "Sigur Rós", "Takk"),
    ("Sigur Ros/Agaetis/01.flac", "Sigur Ros", "Agaetis Byrjun"),
    # A family: a project of one artist shares its folder.
    ("Rhapsody/Era/Joint/01.flac", "Luca Turilli's Rhapsody", "Joint"),
    ("Rhapsody/Era/Solo/01.flac", "Rhapsody", "Solo"),
    # A collaboration of two artists who also record alone (multi-family chips; root browse drops the alias).
    ("Alpha/Alone/01.flac", "Alpha", "Alpha Alone"),
    ("Beta/Alone/01.flac", "Beta", "Beta Alone"),
    ("Alpha/Together/01.flac", "Alpha & Beta", "Together"),
    ("Unrelated/Third/01.flac", "Unrelated", "Third"),
    # Loose tracks of aliased artists.
    ("Owner/Loose/Demo.flac", "OWNER.", ""),
    ("Sigur Ros/Loose/Rarity.flac", "Sigur Rós", ""),
)


@pytest.fixture
def library(watcher_repair_inventory):
    from music_app.services import gallery_projection_postgres as gallery
    from music_app.services import library_browse_postgres as browse
    from music_app.services import loose_track_store
    from music_app.services import relation_projection_postgres as relations

    fixture = watcher_repair_inventory
    entries = []
    for path, artist, album in _ROWS:
        entry = fixture.entry(path, artist=artist, album=album)
        entry["album_artist"] = artist
        entries.append(entry)
    fixture.seed(*entries)
    fixture.paths = {path: entry["path"] for (path, _artist, _album), entry in zip(_ROWS, entries)}
    assert relations.ensure_relation_projection_ready(fixture.config, connect=isolatedPostgres._connect).get("ready")
    gallery.ensure_gallery_projection_ready(fixture.config, connect=isolatedPostgres._connect)
    fixture.repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    loose_track_store.prepare(fixture.repository._inventory_repository, fixture.repository._owned_connection_context)
    return fixture


def _whole_maps(monkeypatch, repository):
    """The answer before this round: every request read the whole alias map."""
    from music_app.services import library_browse_postgres as browse

    def whole(connection, query=""):
        return repository._read_relation_alias_maps(connection)

    monkeypatch.setattr(browse, "load_keyed_alias_maps", whole)


def _refusal(request):
    with pytest.raises(ValueError) as refused:
        request()
    return str(refused.value)


def _requests(library):
    repository = library.repository
    first_problem = library.paths["Owner/Second/01.flac"]
    return {
        "root counts": lambda: repository.build_root_counts_payload(query_params={}),
        "root sidebar": lambda: repository.build_root_sidebar_payload(query_params={}),
        # The tree has one page (audit 2026-12-09 H2): a later page is refused before any read.
        "root sidebar later page": lambda: _refusal(
            lambda: repository.build_root_sidebar_payload(query_params={"gallery_offset": 1})),
        "root startup preview": lambda: repository.build_root_startup_preview_payload(
            query_params={"gallery_page_size": 50}),
        "root album browse": lambda: repository.build_root_album_browse_payload(query_params={}),
        **{
            f"artist view {artist}": (lambda artist=artist: repository.build_selected_artist_payload(
                query_params={"artist": artist}))
            for artist in ("Owner", "OWNER.", "Sigur Ros", "Rhapsody", "Alpha", "Alpha & Beta")
        },
        "canonical gallery artist names": lambda: repository.canonical_gallery_artist_names(
            ["OWNER.", "Sigur Rós", "Alpha & Beta", "Nobody"]),
        "library Loose Tracks": lambda: repository.build_library_loose_tracks_payload(query_params={}),
        "artist Loose Tracks": lambda: repository.build_library_loose_tracks_payload(query_params={"artist": "Owner"}),
        "searched Loose Tracks": lambda: repository.build_library_loose_tracks_payload(query_params={"q": "rarity"}),
        "Problematic Files detail by track": lambda: repository.build_problematic_file_detail_payload_for_track_path(
            first_problem),
        "Problematic Files album by tracks": lambda: repository.build_problematic_album_payload_by_track_paths(
            {first_problem}),
    }


def _comparable(payload):
    return json.dumps(payload, sort_keys=True, default=str)


@pytest.mark.parametrize("request_name", [
    "root counts", "root sidebar", "root sidebar later page", "root startup preview", "root album browse",
    "artist view Owner", "artist view OWNER.", "artist view Sigur Ros", "artist view Rhapsody", "artist view Alpha",
    "artist view Alpha & Beta", "canonical gallery artist names", "library Loose Tracks", "artist Loose Tracks",
    "searched Loose Tracks", "Problematic Files detail by track", "Problematic Files album by tracks",
])
def test_live_a_request_with_keyed_aliases_answers_as_the_whole_alias_map_did(library, monkeypatch, request_name):
    keyed = _requests(library)[request_name]()
    with monkeypatch.context() as whole:
        _whole_maps(whole, library.repository)
        expected = _requests(library)[request_name]()
    assert _comparable(keyed) == _comparable(expected)


def test_live_no_request_loads_the_whole_alias_map(library, monkeypatch):
    """Counted (BI-18): across every request path, no whole-map load, and keyed reads only."""
    from music_app.services import library_browse_postgres as browse
    from music_app.services import search_alias_maps

    for loader in ("_load_relation_alias_maps", "_read_relation_alias_maps"):
        monkeypatch.setattr(browse.PostgresLibraryBrowseRepository, loader,
                            lambda *_a, _loader=loader, **_k: pytest.fail(f"a request called {_loader}"))
    reads = []
    original_read = search_alias_maps.KeyedAliasMaps._read
    monkeypatch.setattr(search_alias_maps.KeyedAliasMaps, "_read",
                        lambda self, **kwargs: reads.append(kwargs) or original_read(self, **kwargs))

    for name, request in _requests(library).items():
        reads.clear()
        request()
        names = {name for read in reads for name in read["folded_names"]}
        assert len(reads) <= 12, (name, len(reads))
        assert len(names) <= 2 * len(_ROWS) + 4, (name, sorted(names))
